"""ADR 0018 packet fixture with opt-in ADR 0020 signed lease renewal.

Kernel packet admission is the OS control. Journal and peer checks are application
checks. This module does not implement internet policy or distributed leases.
"""
import hmac
import ipaddress
import json
import multiprocessing
import math
import os
import re
from pathlib import Path
import signal
import socket
import subprocess
import time
from uuid import UUID, uuid4

from .service_rpc import canonical, rpc
from .errors import FreshnessUnavailable, ProviderDenied
from .unix_peer import peer_uid
from .desktop_node_guardian import NodeDesktopGuardian


AUTOMATED_WINDOW_SECONDS = 180
# A held generation (ADR 0041) keeps a bot's guest between turns.
# Its deadline follows the owner's leases up to the hold's own cap, and the
# host retires it on idle or desktop request.
HOLD_SECONDS = 4 * 3600
# A stalled publisher (a loaded host or restart storm) need not cost the owner
# a boot: the held deadline is the lease plus this grace. The current hostname
# policy remains the authority during the grace. Logout still fences within
# the grace, and the hold's cap and journal check are unchanged.
HELD_LEASE_GRACE_SECONDS = 120
GUARDIAN_READINESS_TARGET_SECONDS = 5
GUARDIAN_READINESS_DEADLINE_SECONDS = 10
# A guardian that ignores SIGTERM for this long gets SIGKILL.
GUARDIAN_TERM_GRACE_SECONDS = 5


def barrier_pending(exc):
    return isinstance(exc, FreshnessUnavailable) and str(exc) == 'Restriction barrier pending.'


def guardian_denial(exc):
    """Preserve only the bounded freshness-retry signal across the guardian RPC."""
    return ({'ok': False, 'retry': True}
            if isinstance(exc, FreshnessUnavailable) else {'ok': False})


class GuardianReadinessUnavailable(ProviderDenied):
    """A spawned guardian failed to become ready within its bounded wait."""


FIXTURE_SITE = ('10.77.0.10', 8080)
FIXTURE_ROUTE = ('tcp', *FIXTURE_SITE)
ADDRESS_PROXY_PORT = 15001
# Plain http to a synthetic address is redirected here; port 80 itself stays free in the
# namespace, where the browser fixture site listens on 10.77.0.10:80.
PLAIN_HTTP_PORT = 15003
# ADR 0230: the connector route proxy listener on the guest's gateway address. The
# listener only relays to the connector service, which holds every token; the rule
# opens no upstream path and applies in every network policy mode, including none.
CONNECTOR_PROXY_PORT = 15005
HOSTNAME_RECOVERY_PORT = 15004


def mandatory_routes_checked(value):
    """Validate host-owned endpoints reserved to qualified mediation."""
    if value is None:
        return frozenset()
    if not isinstance(value, (list, tuple, set, frozenset)) or len(value) > 128:
        raise ProviderDenied('Invalid mandatory mediated route policy.')
    routes = set()
    for route in value:
        # Keep the original synthetic fixture input while requiring an explicit
        # protocol for every additional route.
        if isinstance(route, (list, tuple)) and len(route) == 2 and tuple(route) == FIXTURE_SITE:
            protocol, address, port = 'tcp', *route
        elif isinstance(route, (list, tuple)) and len(route) == 3:
            protocol, address, port = route
        else:
            raise ProviderDenied('Invalid mandatory mediated route policy.')
        if protocol != 'tcp':
            raise ProviderDenied('Unsupported mandatory mediated route protocol.')
        try:
            normalized = str(ipaddress.IPv4Address(address))
        except (ipaddress.AddressValueError, TypeError):
            raise ProviderDenied('Invalid mandatory mediated route policy.') from None
        if normalized != address or type(port) is not int or not 1 <= port <= 65535:
            raise ProviderDenied('Invalid mandatory mediated route policy.')
        routes.add((protocol, normalized, port))
    if len(routes) != len(value):
        raise ProviderDenied('Invalid mandatory mediated route policy.')
    return frozenset(routes)


def route_authority_checked(value):
    """Validate the complete host-owned set of routes a window may select."""
    routes = mandatory_routes_checked(value)
    if not routes:
        raise ProviderDenied('At least one browser route authority is required.')
    return routes


def route_request_checked(value):
    """Validate one closed route request and return its canonical binding."""
    if not isinstance(value, dict) or set(value) != {'protocol', 'address', 'port'}:
        raise ProviderDenied('Invalid browser route request.')
    try:
        routes = mandatory_routes_checked([
            (value['protocol'], value['address'], value['port'])
        ])
    except ProviderDenied as exc:
        raise ProviderDenied('Invalid browser route request.') from exc
    return next(iter(routes))


def site_rule(route, milliseconds):
    protocol, address, port = route
    if protocol != 'tcp':
        raise ProviderDenied('Unsupported browser route protocol.')
    return (f'add element inet browser sites {{ {address} . {port} '
            f'timeout {milliseconds}ms }}\n')


def namespace(state):
    workspace = str(UUID(state['owner']['workspace']))
    generation = state['generation']
    if type(generation) is not int or generation < 1:
        raise ProviderDenied('Invalid generation.')
    return f'apb-{workspace}-{generation}'


def command(*args, input=None, timeout=8):
    return subprocess.run(list(args), input=input, text=True, capture_output=True,
                          check=True, timeout=timeout).stdout


def nft(state, rules, timeout=8):
    command('/usr/sbin/ip', 'netns', 'exec', namespace(state), '/usr/sbin/nft', '-f', '-', input=rules, timeout=timeout)


def revoke_network_admission(state, timeout=1):
    """Remove all fixture packet authority in one nftables transaction."""
    nft(state, 'flush set inet browser sites\nflush set inet browser dns\n'
        'flush set inet browser address_clients\n'
        'flush set inet browser hostname_clients\n'
        'flush set ip hostname_dns clients\n', timeout=timeout)


def dns_interception_rules(milliseconds):
    """Enable DNS and local cached-HTTPS recovery for one timed guest lease."""
    if type(milliseconds) is not int or milliseconds < 1:
        raise ProviderDenied('Invalid DNS interception lifetime.')
    return (f'add element ip hostname_dns clients {{ 10.77.0.2 timeout {milliseconds}ms }}\n'
            f'add element inet browser dns {{ 10.77.0.53 . 53 timeout {milliseconds}ms }}\n'
            f'add element inet browser hostname_clients {{ 10.77.0.2 timeout {milliseconds}ms }}\n')


def address_interception_rules(milliseconds):
    """Enable the bounded IPv4 TCP proxy for the assigned guest."""
    if type(milliseconds) is not int or milliseconds < 1:
        raise ProviderDenied('Invalid address interception lifetime.')
    return (f'add element inet browser address_clients '
            f'{{ 10.77.0.2 timeout {milliseconds}ms }}\n')


def namespace_rules():
    """The ruleset that the namespace of a generation loads, used by runtime and live fixtures.

    It is the deny-default ruleset (``RULESET``). A live DNS lease redirects
    synthetic HTTPS to the local recovery gateway. That application guard
    requires a checked live mapping before an upstream dial. Without local
    admission or a live site grant, only a header-only IPv4 reset and the ICMP
    refusal of a name lookup can leave; the refusal quotes only the guest's own
    packet. Without it each lookup of a guest without web access waits 10 seconds.
    No rule renews a mapping or a retired generation.

    The route part of the egress path (``egress_routes``) can add lines at the
    four anchors of ``RULESET_ANCHORS`` (``network_rules()``, a mapping of an
    anchor name to a tuple of lines). This module checks each line against the
    closed form of its anchor (``ADDED_RULES``) and inserts it before the
    anchor line itself; any other answer refuses. The check bounds what an
    added line can be: a timed set, a tap0 accept of one gateway port, or a
    redirect of a declared set to one port. It does not judge which ports or
    sets the part should use. The loaded nftables ruleset is the
    operating-system boundary; this check is an application guard.
    """
    from .extensions import part
    routes = part('tools', 'egress_routes')
    if routes is None:
        return RULESET
    rules = getattr(routes(), 'network_rules', None)
    if not callable(rules):
        raise ProviderDenied('Invalid added network rule.')
    added = rules()
    if type(added) is not dict or not set(added) <= set(RULESET_ANCHORS):
        raise ProviderDenied('Invalid added network rule.')
    sets = set()
    for name in ('sets', 'input', 'output', 'prerouting'):
        lines = added.get(name, ())
        if type(lines) is not tuple:
            raise ProviderDenied('Invalid added network rule.')
        for line in lines:
            found = _added_rule(name, line)
            if name == 'sets':
                if found[1] in RULESET_SETS or found[1] in sets:
                    raise ProviderDenied('Invalid added network rule.')
                sets.add(found[1])
            elif name == 'prerouting' and found[1] not in sets:
                raise ProviderDenied('Invalid added network rule.')
    result = []
    for line in RULESET.split('\n'):
        name = ANCHOR_NAMES.get(line)
        if name is not None:
            result.extend(added.get(name, ()))
        result.append(line)
    return '\n'.join(result)


def _added_rule(anchor, line):
    """The match of one added line in the closed form of its anchor, or a refusal."""
    if (type(line) is not str or any(character in line for character in '\n\r#\\')
            or (anchor != 'sets' and ';' in line)
            or FORBIDDEN_RULE_WORDS & set(re.findall(r'[a-z]+', line))):
        raise ProviderDenied('Invalid added network rule.')
    found = ADDED_RULES[anchor].fullmatch(line)
    ports = [int(group) for group in found.groups() if group.isdecimal()] if found else []
    if found is None or any(not 1 <= port <= 65535 for port in ports):
        raise ProviderDenied('Invalid added network rule.')
    return found


RULESET = '''table inet browser {
 set sites { type ipv4_addr . inet_service; flags timeout; }
 set dns { type ipv4_addr . inet_service; flags timeout; }
 set address_clients { type ipv4_addr; flags timeout; }
 set hostname_clients { type ipv4_addr; flags timeout; }
 chain input { type filter hook input priority 0; policy drop;
 iifname "lo" accept
 iifname "tap0" ip saddr @hostname_clients ip daddr 10.77.0.1 tcp dport 15004 accept
 iifname "tap0" ip saddr 10.77.0.2 ip daddr . tcp dport @sites accept
 iifname "tap0" ip saddr 10.77.0.2 ip daddr 198.18.0.0/15 tcp dport 443 reject with tcp reset
 iifname "tap0" ip saddr 10.77.0.2 ip daddr . udp dport @dns accept
 iifname "tap0" ip saddr 10.77.0.2 ip daddr . tcp dport @dns accept
 iifname "tap0" ip saddr @address_clients ip daddr 10.77.0.1 tcp dport 15001 accept
 iifname "tap0" ip saddr 10.77.0.2 ip daddr 10.77.0.1 tcp dport 15003 accept
 iifname "tap0" ip saddr 10.77.0.2 ip daddr 10.77.0.1 tcp dport 15005 accept
 iifname "tap0" ip saddr 10.77.0.2 ip daddr 10.77.0.53 udp dport 53 reject with icmp port-unreachable
 }
 chain output { type filter hook output priority 0; policy drop;
 oifname "lo" accept
 oifname "tap0" ip daddr @hostname_clients ip saddr 10.77.0.1 tcp sport 15004 accept
 oifname "tap0" ip daddr 10.77.0.2 ip saddr . tcp sport @sites accept
 oifname "tap0" ip daddr 10.77.0.2 ip saddr 198.18.0.0/15 tcp sport 443 tcp flags & rst == rst ip hdrlength 5 tcp doff 5 ip length 40 accept
 oifname "tap0" ip daddr 10.77.0.2 ip saddr . udp sport @dns accept
 oifname "tap0" ip daddr 10.77.0.2 ip saddr . tcp sport @dns accept
 oifname "tap0" ip daddr @address_clients ip saddr 10.77.0.1 tcp sport 15001 accept
 oifname "tap0" ip daddr 10.77.0.2 ip saddr 10.77.0.1 tcp sport 15003 accept
 oifname "tap0" ip daddr 10.77.0.2 ip saddr 10.77.0.1 tcp sport 15005 accept
 oifname "tap0" ip daddr 10.77.0.2 ip saddr 10.77.0.53 icmp type destination-unreachable icmp code port-unreachable accept
 }
 chain forward { type filter hook forward priority 0; policy drop; }
 chain direct_prerouting { type nat hook prerouting priority -90; policy accept;
  iifname "tap0" ip saddr @hostname_clients ip daddr 198.18.0.0/15 tcp dport 443 redirect to :15004
  iifname "tap0" ip saddr 10.77.0.2 ip daddr 198.18.0.0/15 tcp dport 80 redirect to :15003
  iifname "tap0" ip saddr @address_clients ip daddr 10.77.0.0/24 return
  iifname "tap0" ip saddr @address_clients ip daddr 198.18.0.0/15 return
  iifname "tap0" ip saddr @address_clients meta l4proto tcp redirect to :15001
 }
}
table ip hostname_dns {
 set clients { type ipv4_addr; flags timeout; }
 chain prerouting { type nat hook prerouting priority dstnat; policy accept;
  iifname "tap0" ip saddr @clients udp dport 53 dnat to 10.77.0.53:53
  iifname "tap0" ip saddr @clients tcp dport 53 dnat to 10.77.0.53:53
 }
}'''

# The lines of RULESET before which the route part of the egress path can add its own lines (namespace_rules), by
# anchor name, and the closed form of a line at each anchor. Each anchor is a line of RULESET, found once.
RULESET_ANCHORS = {
    'sets': ' set hostname_clients { type ipv4_addr; flags timeout; }',
    'input': ' iifname "tap0" ip saddr 10.77.0.2 ip daddr 10.77.0.1 tcp dport 15003 accept',
    'output': ' oifname "tap0" ip daddr 10.77.0.2 ip saddr 10.77.0.1 tcp sport 15003 accept',
    'prerouting': '  iifname "tap0" ip saddr 10.77.0.2 ip daddr 198.18.0.0/15 tcp dport 80 redirect to :15003',
}
ANCHOR_NAMES = {line: name for name, line in RULESET_ANCHORS.items()}
if sorted(RULESET.split('\n').count(line) for line in ANCHOR_NAMES) != [1, 1, 1, 1]:
    raise RuntimeError('Each ruleset anchor must be one line of the ruleset.')
RULESET_SETS = frozenset(re.findall(r'^ set ([a-z_]+) ', RULESET, re.MULTILINE))
ADDED_RULES = {
    # (whole line, set name); a timed set of addresses or of address and port pairs.
    'sets': re.compile(r' set ([a-z_]{1,32}) \{ type ipv4_addr(?: \. inet_service)?; flags timeout; \}'),
    # (whole line, port); the guest reaches one port of its gateway address, and the answer returns.
    'input': re.compile(r' iifname "tap0" ip saddr 10\.77\.0\.2 ip daddr 10\.77\.0\.1 tcp dport ([0-9]{1,5}) accept'),
    'output': re.compile(r' oifname "tap0" ip daddr 10\.77\.0\.2 ip saddr 10\.77\.0\.1 tcp sport ([0-9]{1,5}) accept'),
    # (whole line, set name, port); the guest's pairs of one added set go to one local port.
    'prerouting': re.compile(
        r'  iifname "tap0" ip saddr 10\.77\.0\.2 ip daddr \. tcp dport @([a-z_]{1,32}) redirect to :([0-9]{1,5})'),
}
FORBIDDEN_RULE_WORDS = frozenset({'policy', 'flush', 'delete', 'table', 'chain', 'hook', 'jump', 'goto', 'include',
                                  'define'})


def create_network(state, logfile, fixture_script, *, fixture_dns=True, on_started=None):
    if type(fixture_dns) is not bool:
        raise ProviderDenied('Invalid fixture DNS selection.')
    if on_started is not None and not callable(on_started):
        raise ProviderDenied('Invalid fixture lifecycle hook.')
    name = namespace(state)
    command('ip', 'netns', 'add', name)
    try:
        # Install denial before any interface is enabled. Each direction checks the
        # live timed set; established flows receive no independent exemption.
        nft(state, namespace_rules())
        # The kernel limits ICMP refusals to about one a second, and a lookup without one waits 10 seconds.
        # The refusals of this namespace go only to its own guest.
        command('ip', 'netns', 'exec', name, 'sysctl', '-q', '-w', 'net.ipv4.icmp_ratemask=0')
        command('ip', '-n', name, 'tuntap', 'add', 'dev', 'tap0', 'mode', 'tap', 'user', str(state['uid']))
        command('ip', '-n', name, 'addr', 'add', '10.77.0.1/24', 'dev', 'tap0')
        command('ip', '-n', name, '-6', 'addr', 'add', 'fd77::10/64', 'dev', 'tap0', 'nodad')
        for address in ('10.77.0.10', '10.77.0.11', '10.77.0.53'):
            command('ip', '-n', name, 'addr', 'add', address+'/32', 'dev', 'lo')
        # Synthetic hostname addresses terminate on the generation gateway in
        # this namespace. This route creates no uplink or forwarding path.
        command('ip', '-n', name, 'route', 'add', 'local',
                '198.18.0.0/15', 'dev', 'lo')
        command('ip', '-n', name, 'link', 'set', 'lo', 'up')
        command('ip', '-n', name, 'link', 'set', 'tap0', 'up')
        arguments = ['ip', 'netns', 'exec', name, '/usr/bin/python3',
                     str(fixture_script), str(logfile)]
        if not fixture_dns:
            arguments.append('--no-primary-dns')
        process = subprocess.Popen(arguments,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
        if on_started is not None:
            on_started(process)
        time.sleep(.2)
        if process.poll() is not None:
            raise ProviderDenied('Fixture startup failed.')
        return name
    except BaseException:
        teardown(state)
        raise


def teardown(state):
    """Attempt every independent fence even when an earlier cleanup step fails."""
    name, errors = namespace(state), []

    def attempt(operation):
        try:
            return operation()
        except (OSError, subprocess.SubprocessError, ProviderDenied) as exc:
            errors.append(exc)
            return None

    listing = attempt(lambda: command('ip', 'netns', 'list'))
    present = listing is None or name in {line.split()[0] for line in listing.splitlines()}
    if present:
        attempt(lambda: revoke_network_admission(state, timeout=8))
    group = Path('/sys/fs/cgroup/agent-platform-m1') / name.removeprefix('apb-')
    if group.exists():
        attempt(lambda: (group / 'cgroup.kill').write_text('1'))

    if present:
        pids = attempt(lambda: command('ip', 'netns', 'pids', name))
        for pid in (pids or '').split():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError as exc:
                errors.append(exc)

    def wait_empty():
        deadline = time.monotonic()+5
        while True:
            populated = group.exists() and 'populated 1' in (group / 'cgroup.events').read_text()
            net_pids = command('ip', 'netns', 'pids', name).split() if present else []
            if not populated and not net_pids:
                return True
            if time.monotonic() >= deadline:
                raise ProviderDenied('Compute or network process fencing unconfirmed.')
            time.sleep(.02)

    empty = attempt(wait_empty)
    mapping = f"apm-{state['owner']['workspace']}-g{state['generation']}"
    if empty and (Path('/dev/mapper') / mapping).exists():
        attempt(lambda: command('/usr/sbin/cryptsetup', 'close', mapping))
    if present:
        attempt(lambda: command('ip', 'netns', 'del', name))
    if (Path('/dev/mapper') / mapping).exists():
        errors.append(ProviderDenied('Storage closure unconfirmed.'))
    if errors:
        raise ProviderDenied('Generation cleanup had unconfirmed or failed steps.') from errors[0]


class Guardian(NodeDesktopGuardian):
    def __init__(self, state, providerroot, auditsocket, dispatch='fixture-dispatch', authority_config=None,
                 mandatory_routes=(), route_authority=(FIXTURE_ROUTE,), window_seconds=30,
                 hostname_egress_config=None, fleet_binding=None):
        if type(window_seconds) not in (int, float) or not math.isfinite(window_seconds) or not 1 <= window_seconds <= 180:
            raise ProviderDenied("Invalid browser window budget.")
        self.window_seconds = window_seconds
        from .desktop_node_guardian import channel_records
        # Note: the record composer of this guardian's audit records, resolved before any effect.
        self.records = channel_records()
        from .firecracker import journal_states
        # The journal states served as running: 'running', and those that the lifecycle part adds.
        self.running_states = ('running', *journal_states('running'))
        self.state, self.root, self.audit = state, Path(providerroot), auditsocket
        from .guardian_provider import provider_source_for
        self.fleet = None if fleet_binding is None else provider_source_for(self.root, fleet_binding)
        self.closed_bot_channel = None
        self.dispatch = dispatch
        self.window = None
        self.deadline = None
        self.fenced = False
        self.mode = None
        self.holding_on_barrier = False
        self.fence_event = None
        self.authority = None
        self.preboot_deadline = None
        self.window_deadline = None
        self.mandatory_routes = mandatory_routes_checked(mandatory_routes)
        self.route_authority = route_authority_checked(route_authority)
        self.route = None
        self.closed_channel = None
        self.bot_channel = None
        # The node world owns every generation's hostname network; the
        # guardian takes only its marker or no hostname configuration.
        if hostname_egress_config not in (None, {'network_owner': 'node'}):
            raise ProviderDenied('Node network ownership is required for hostname egress.')
        self.node_network = hostname_egress_config is not None
        self.node_authority = bool(authority_config and 'node_sessions' in authority_config)
        self.node_viewer = None
        if self.node_authority:
            from .desktop_node_authority import NodeGenerationAuthority
            if not self.node_network:
                raise ProviderDenied('Node desktop authority requires node networking.')
            self.authority = NodeGenerationAuthority(authority_config, state['owner'])
            self.preboot_deadline = self.node_generation_deadline()
            self.deadline = self.preboot_deadline
        elif authority_config is not None:
            # The old per-consumer guardian authority is retired.
            raise ProviderDenied('Node desktop authority is required.')

    def close(self):
        if self.authority is not None:
            self.authority.close()

    def record(self, kind, fields):
        """The reservation metadata of this guardian's audit event ``kind`` from its outcome ``fields``:
        the fields in an open tree, whose sink (NullAudit) records nothing, and the record that the
        composer resolved at the start (``records``) composes in a commercial tree. The reservation before each
        effect stays here."""
        from .desktop_node_guardian import channel_record
        return channel_record(self.records, kind, fields)

    def fence_record(self, uid):
        return self.record('browser-network-fence', {'owner': self.state['owner'],
                                                     'generation': self.state['generation'], 'operator_uid': uid})

    def current(self, preparing=False, *, expected_command=None):
        record = json.loads((self.root / f"{self.state['owner']['workspace']}.json").read_text())
        state = record['state']
        digest = hmac.digest((self.root / 'manifest.key').read_bytes(), canonical(state).encode(), 'sha256').hex()
        if not hmac.compare_digest(record['mac'], digest) or state['owner'] != self.state['owner'] or state['generation'] != self.state['generation'] or state['state'] not in (('starting',) if preparing else self.running_states):
            raise ProviderDenied('Current running authority required.')
        if expected_command is not None and (state.get('last_command') != expected_command
                                             or state['state'] != 'running'):
            raise ProviderDenied('Current wake command conflicts.')

    def fence(self):
        if self.fenced:
            return
        # Reserve this event before granting a window. Expiry and emergency
        # pre-open revocation never wait for audit availability before fencing.
        event = self.fence_event
        try:
            teardown(self.state)
        except Exception as exc:
            raise ProviderDenied('Generation network fencing is unconfirmed.') from exc
        self.fenced = True
        self.window = None
        self.bot_channel = None
        self.route = None
        if event:
            try:
                rpc(self.audit, {'action': 'annotate', 'event': event,
                                'metadata': {'observed': 'compute-storage-network-fenced'}})
                rpc(self.audit, {'action': 'finish', 'event': event, 'outcome': 'created'})
            except (OSError, ProviderDenied):
                pass  # Reservation remains unresolved; no audit completion claimed.

    def consumer_record(self):
        if self.authority is None:
            return None
        return {'id': self.authority.consumer_id, 'incarnation': self.authority.incarnation}

    def held_status(self):
        if self.fenced or time.monotonic() >= self.deadline:
            raise ProviderDenied('No active window.')
        return {'active': True, 'window': self.window, 'deadline': self.deadline,
                'window_deadline': self.window_deadline, 'mode': 'held',
                'owner': self.state['owner'], 'generation': self.state['generation'],
                'route': ({'protocol': self.route[0], 'address': self.route[1],
                           'port': self.route[2]} if self.route is not None else None),
                'dispatch': self.dispatch, 'renewable': False,
                'renewal_sequence': 0, 'consumer': self.consumer_record(),
                'renewal': None}

    def watchdog(self):
        """Fence an open generation when any host authority source ends."""
        if self.fenced:
            return
        if self.node_authority:
            return self.node_watchdog()
        if self.deadline is not None and time.monotonic() >= self.deadline:
            import logging
            logging.getLogger(__name__).warning(
                'Guardian deadline expired: generation=%s mode=%s',
                self.state['generation'], self.mode)
            self.fence()
            return
        # Every fence the watchdog decides is journaled with its cause: a
        # reopened world's guests were fenced seconds after boot with nothing
        # in any log to say by whom (2026-09-14).
        if self.window is not None or self.mode == 'held':
            try:
                self.current()
            except ProviderDenied as exc:
                self._fence_for('journal', exc)

    def _hold_on_barrier(self, source):
        import logging
        if not self.holding_on_barrier:
            self.holding_on_barrier = True
            logging.getLogger(__name__).warning(
                'Guardian holding on pending restriction barrier: generation=%s mode=%s source=%s remaining=%.1fs',
                self.state['generation'], self.mode, source,
                max(0.0, (self.deadline or time.monotonic()) - time.monotonic()))

    def _fence_for(self, source, exc):
        import logging
        logging.getLogger(__name__).warning(
            'Guardian fenced by watchdog: generation=%s mode=%s source=%s reason=%s:%s',
            self.state['generation'], self.mode, source, type(exc).__name__, str(exc)[:120])
        self.fence()

    def handle(self, req, uid):
        if type(uid) is not int or uid != 0 or type(req) is not dict:
            raise ProviderDenied('Operator peer denied.')
        action = req.get('action')
        # docs/editions.md: an extension may add guardian requests (workspaces.guardian_provider.guardian_requests).
        # One that names a provider source needs the pinned binding and runs under its shared lock; one that names
        # none runs before the binding. The open edition registers none, so the core below refuses each one.
        from .guardian_provider import GRANTS, guardian_requests
        added = guardian_requests().get(action) if type(action) is str else None
        if added is not None and 'source' not in added:
            return added['handler'](self)(req, None)
        if action == 'fleet.health':
            from .guardian_provider import health
            return health(self, req)
        if self.fleet is None:
            if added is not None:
                raise ProviderDenied('Guardian has no pinned fleet binding.')
            return self._handle(req, uid)
        if action in ('retire', 'revoke', 'close_window', 'close_bot_channel'):
            return self._handle(req, uid)  # Negative authority remains available.
        if action not in GRANTS and added is None:
            # Readiness is queried while the parent holds the provider lock.
            # This read grants no window; grant handlers below retain the gate.
            self.fleet.current()
            return self._handle(req, uid)
        with self.fleet.shared():
            current = self.fleet.current()
            if added is not None:
                return added['handler'](self)(req, current)
            if current['drain'] is not None:
                raise ProviderDenied('Guardian provider fleet is draining.')
            return self._handle(req, uid)

    def _handle_retire(self, req):
        if req != {'action': 'retire'}:
            raise ProviderDenied('Invalid guardian retirement.')
        self.fence()
        return {'retired': True}

    def _handle_ping(self):
        return {'ready': True, 'fenced': self.fenced,
                'expired': bool(self.deadline and time.monotonic() >= self.deadline),
                'opened': self.window is not None, 'consumer': self.consumer_record(),
                'renewal': None}

    def _handle_channel_status(self, req):
        if set(req) != {'action', 'slot', 'generation', 'kind'} or req['kind'] != 'desktop':
            raise ProviderDenied('Invalid channel retirement query.')
        expected = {
            'owner': self.state['owner'], 'generation': req['generation'],
            'slot': req['slot'], 'kind': 'desktop',
            'scope': 'channel', 'fenced': True,
        }
        return expected if self.closed_channel == expected else {'fenced': False}

    def _handle_bind_bot_channel(self, req):
        if (set(req) != {'action', 'slot', 'generation', 'kind'}
                or req['kind'] != 'bot' or req['generation'] != self.state['generation']
                or self.window is None or self.mode != 'user-interactive'):
            raise ProviderDenied('Bot coexistence requires the active desktop window.')
        from .conversations import identifier
        identifier(req['slot'])
        if type(req['generation']) is not int:
            raise ProviderDenied('Invalid bot channel generation.')
        channel = {'slot': req['slot'], 'generation': req['generation'], 'kind': 'bot'}
        if self.closed_bot_channel == channel:
            raise ProviderDenied('Bot channel is retired.')
        if self.bot_channel not in (None, channel):
            raise ProviderDenied('Workspace bot channel is busy.')
        self.bot_channel = channel
        # ADR 0110 (2026-11-14): the run shares this window; its browser steps name it.
        return {'bound': True, **channel, 'window': self.window}

    def _handle_close_bot_channel(self, req):
        expected = {'slot': req.get('slot'), 'generation': req.get('generation'), 'kind': 'bot'}
        from .conversations import identifier
        identifier(req.get('slot'))
        if (set(req) != {'action', 'slot', 'generation', 'kind'} or req['kind'] != 'bot'
                or type(req['generation']) is not int or req['generation'] != self.state['generation']):
            raise ProviderDenied('Bot channel retirement conflicts.')
        if self.closed_bot_channel == expected:
            return {**expected, 'fenced': True}
        if self.bot_channel != expected:
            raise ProviderDenied('Bot channel retirement conflicts.')
        self.bot_channel = None
        self.closed_bot_channel = expected
        return {**expected, 'fenced': True}

    def _handle_close_window(self, req):
        if set(req) != {'action', 'window', 'generation', 'slot', 'kind'}:
            raise ProviderDenied('Stale window or generation.')
        expected = {
            'owner': self.state['owner'], 'generation': req['generation'],
            'slot': req['slot'], 'kind': req['kind'],
            'scope': 'channel', 'fenced': True,
        }
        if self.closed_channel == expected:
            return expected
        if (req['kind'] != 'desktop'
                or req['window'] != self.window
                or req['generation'] != self.state['generation']
                or self.mode != 'user-interactive'):
            raise ProviderDenied('Stale window or generation.')
        try:
            if not self.node_network:
                nft(self.state, 'flush set inet browser sites\nflush set inet browser dns\n'
                    'flush set ip hostname_dns clients\n', timeout=1)
        except BaseException as exc:
            self._fence_for('window-close', exc)
            raise
        self.window = self.mode = self.route = None
        self.node_viewer = None
        self.window_deadline = None
        self.deadline = self.preboot_deadline
        self.closed_channel = expected
        return expected

    def _check_preboot_authority(self, action):
        if self.preboot_deadline is None or action == 'status':
            return
        # A status read grants nothing and answers through a barrier; the
        # host's hold check depends on it.
        try:
            self.authority.authority(self.state['owner']['tenant'])
        except ProviderDenied as exc:
            if self.node_authority and getattr(exc, 'retryable', False) is True:
                raise  # No new effect and no extension during node installation.
            if barrier_pending(exc):
                self._hold_on_barrier('request')
                raise  # no new authority for this request; the generation stands
            self._fence_for('request-tenant-authority', exc)
            raise

    def _handle_hold(self, req, uid):
        # Keep an automated generation alive between bot turns. Without
        # node networking the default-deny packet policy remains; with it,
        # the node world's generation binding stays the hostname authority.
        # Repeating the same hold never creates or extends authority.
        if (set(req) != {'action', 'mode', 'dispatch', 'deadline'} or req['mode'] != 'automated'
                or req['dispatch'] != self.dispatch):
            raise ProviderDenied('Invalid hold request.')
        if self.window and self.mode != 'held':
            raise ProviderDenied('Exclusive access window required.')
        cap = req['deadline']
        if type(cap) not in (int, float) or not math.isfinite(cap) or cap <= time.monotonic():
            raise ProviderDenied('Invalid desktop authority deadline.')
        if self.mode != 'held':
            cap = min(cap, time.monotonic() + HOLD_SECONDS)
            event = rpc(self.audit, {'action': 'reserve', 'metadata': self.record('browser-network-hold', {
                'operator_uid': uid, 'owner': self.state['owner'], 'generation': self.state['generation'],
                'mode': req['mode']})})
            try:
                if self.fence_event is None:
                    self.fence_event = rpc(self.audit, {'action': 'reserve', 'metadata': self.fence_record(uid)})
                self.current()
                if self.node_network:
                    # Node networking owns the generation's hostname binding;
                    # the hold still names one window, so a host tool can bind
                    # a run to it (ADR 0030). It grants no network authority.
                    self.window = str(uuid4())
                self.mode, self.window_deadline = 'held', cap
                self.deadline = cap if self.deadline is None else min(self.deadline + HELD_LEASE_GRACE_SECONDS, cap)
                rpc(self.audit, {'action': 'finish', 'event': event, 'outcome': 'created'})
            except BaseException as exc:
                self._fence_for('hold', exc)
                raise
        return self.held_status()

    def _validate_open_request(self, req):
        if (self.window or self.mode == 'held'
                or (self.bot_channel is not None and req.get('mode') != 'user-interactive')
                or req.get('mode') not in ('automated', 'user-interactive')):
            raise ProviderDenied('Exclusive access window required.')
        fields = {'action', 'mode', 'deadline'} if 'deadline' in req else {'action', 'mode'}
        if req['mode'] == 'automated':
            fields.add('dispatch')
        if 'route' in req:
            fields.add('route')
        if set(req) != fields:
            raise ProviderDenied('Invalid access window request.')
        if req['mode'] == 'automated' and req.get('dispatch') != self.dispatch:
            raise ProviderDenied('Fixture dispatch required.')
        route = FIXTURE_ROUTE if 'route' not in req else route_request_checked(req['route'])
        if route not in self.route_authority:
            raise ProviderDenied('Browser route authority denied.')
        if route in self.mandatory_routes:
            raise ProviderDenied('Destination requires qualified mediation.')
        requested_deadline = req.get('deadline')
        # An interactive window is bounded by this guardian's budget and renewed;
        # an automated window is one bot turn of up to eight provider rounds with
        # no renewal path, bounded by the channel's 120-second turn deadline, and
        # the guardian may have been prepared before the boot mode was known, so
        # its bound is fixed here rather than at guardian start.
        window_seconds = AUTOMATED_WINDOW_SECONDS if req['mode'] == 'automated' else self.window_seconds
        if 'deadline' in req:
            if type(requested_deadline) not in (int, float) or not math.isfinite(requested_deadline) or requested_deadline <= time.monotonic():
                raise ProviderDenied('Invalid desktop authority deadline.')
            requested_deadline = min(requested_deadline, time.monotonic()+window_seconds)
        return route, window_seconds, requested_deadline

    def _handle_open(self, req, uid):
        route, window_seconds, requested_deadline = self._validate_open_request(req)
        event = rpc(self.audit, {'action': 'reserve', 'metadata': self.record('browser-network-window', {
            'operator_uid': uid, 'owner': self.state['owner'], 'generation': self.state['generation'],
            'mode': req['mode'], 'route': {'protocol': route[0], 'address': route[1], 'port': route[2]}})})
        try:
            if self.fence_event is None:
                self.fence_event = rpc(self.audit, {'action': 'reserve', 'metadata': self.fence_record(uid)})
            self.current()
            self.window, self.mode, self.route = str(uuid4()), req['mode'], route
            rpc(self.audit, {'action': 'annotate', 'event': self.fence_event,
                            'metadata': {'window': self.window}})
            self.deadline = time.monotonic()+window_seconds if requested_deadline is None else requested_deadline
            self.window_deadline = self.deadline
            if self.preboot_deadline is not None:
                self.deadline = min(self.deadline, self.preboot_deadline)
            # A supplied upstream deadline includes admission work. Reserve
            # one second for the bounded nft subprocess so its relative
            # kernel timeout cannot consume that installation allowance.
            milliseconds = 30000 if requested_deadline is None and self.preboot_deadline is None else math.floor((self.deadline-time.monotonic()-1)*1000)
            if milliseconds <= 0:
                raise ProviderDenied('Desktop authority exhausted before packet admission.')
            if not self.node_network:
                nft(self.state, site_rule(route, milliseconds) +
                    dns_interception_rules(milliseconds), timeout=1)
            rpc(self.audit, {'action': 'annotate', 'event': event, 'metadata': {
                'window': self.window,
                'observed': ('channel-opened-node-network' if self.node_network else 'packet-policy-installed')}})
            rpc(self.audit, {'action': 'finish', 'event': event, 'outcome': 'created'})
        except BaseException as exc:
            self._fence_for('window', exc)
            raise
        return self._active_status(req)

    def _active_status(self, req):
        if ('window' in req and req['window'] != self.window) or ('generation' in req and req['generation'] != self.state['generation']):
            raise ProviderDenied('Stale window or generation.')
        if self.mode == 'held':
            return self.held_status()
        if not self.window or time.monotonic() >= self.deadline:
            raise ProviderDenied('No active window.')
        # ``deadline`` is the live bound (lease-clamped, moved by renewals);
        # ``window_deadline`` is the request's own cap the window may grow to.
        shared = self.mode == 'user-interactive' and self.bot_channel is not None
        return {'active': True, 'window': self.window, 'deadline': self.deadline,
                'window_deadline': self.window_deadline, 'mode': self.mode,
                'owner': self.state['owner'], 'generation': self.state['generation'],
                'route': {'protocol': self.route[0], 'address': self.route[1], 'port': self.route[2]},
                # ADR 0110 (2026-11-14): a bot channel bound beside the member's window
                # may automate the shared browser, one step at a time under the gateway's input lock.
                'dispatch': self.dispatch if self.mode == 'automated' or shared else None,
                **({'shared': True} if shared else {}),
                'renewable': False, 'renewal_sequence': 0,
                'consumer': self.consumer_record(), 'renewal': None}

    _EARLY_ACTIONS = {
        'channel_status': _handle_channel_status,
        'bind_bot_channel': _handle_bind_bot_channel,
        'close_bot_channel': _handle_close_bot_channel,
        'close_window': _handle_close_window,
    }

    def _handle(self, req, uid):
        if uid != 0:
            raise ProviderDenied('Operator peer denied.')
        action = req['action']
        if self.node_authority:
            self.node_watchdog()
            if action == 'node_desktop_renew':
                if self.fenced:
                    raise ProviderDenied('Generation fenced.')
                return self.renew_node_desktop(req)
        if action == 'retire':
            return self._handle_retire(req)
        if action == 'ping':
            return self._handle_ping()
        if action != 'status' and self.deadline is not None and time.monotonic() >= self.deadline and not self.fenced:
            self.fence()
        if action == 'revoke':
            self.fence()
            return {'fenced': self.fenced}
        if self.fenced:
            raise ProviderDenied('Generation fenced.')
        if (early := self._EARLY_ACTIONS.get(action)) is not None:
            return early(self, req)
        self._check_preboot_authority(action)
        self.current()
        if self.fenced:
            raise ProviderDenied('Generation fenced.')
        if action == 'hold':
            return self._handle_hold(req, uid)
        if action == 'open':
            return self._handle_open(req, uid)
        if action == 'status':
            return self._active_status(req)
        raise ProviderDenied('Unsupported guardian operation.')


def guardian_main(state, providerroot, auditsocket, socketpath, dispatch, authority_config=None,
                  mandatory_routes=(), route_authority=(FIXTURE_ROUTE,), window_seconds=30,
                  hostname_egress_config=None, fleet_binding=None):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    guardian = Guardian(state, providerroot, auditsocket, dispatch, authority_config,
                        mandatory_routes, route_authority, window_seconds,
                        hostname_egress_config, fleet_binding)
    decoder = json.loads
    if authority_config is not None:
        from .desktop_authority import decode_envelope
        decoder = decode_envelope
    path = Path(socketpath)
    if path.exists():
        # A socket nobody answers on is a dead guardian's (a previous run's
        # prepared guardian for this generation on a reopened state root,
        # ADR 0043); a live one still refuses the bind below.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            try:
                probe.connect(str(path))
            except ConnectionRefusedError:
                path.unlink()
            except OSError:
                pass
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
        path.chmod(0o600)
        server.listen(4)
        server.settimeout(.1)
        try:
            while True:
                guardian.watchdog()
                try:
                    connection, _ = server.accept()
                except TimeoutError:
                    continue
                with connection:
                    retire = False
                    decoded, uid = None, None
                    connection.settimeout(.2)
                    try:
                        uid = peer_uid(connection)
                        request = connection.makefile('rb').readline(65537)
                        if len(request) > 65536 or not request.endswith(b'\n'):
                            raise ProviderDenied('Invalid guardian request.')
                        decoded = decoder(request)
                        result = guardian.handle(decoded, uid)
                        retire = result == {'retired': True}
                        response = {'ok': True, 'result': result}
                    except Exception as exc:
                        import logging
                        reasons = {'Current running authority required.': 'journal',
                            'Generation fenced.': 'fenced', 'Exclusive access window required.': 'window-busy',
                            'Invalid desktop authority deadline.': 'deadline',
                            'Desktop authority exhausted before packet admission.': 'packet-deadline',
                            'Host service denied the operation.': 'host-denied',
                            'Host service unavailable.': 'host-unavailable',
                            'Consumer clock uncertainty prevents authority use.': 'clock',
                            'Current consumer freshness is unavailable.': 'freshness-missing',
                            'Restriction barrier pending.': 'barrier-pending',
                            'Consumer freshness expired or fell behind.': 'freshness-expired',
                            'This consumer incarnation has been replaced.': 'incarnation-replaced'}
                        action = decoded.get('action') if isinstance(decoded, dict) else None
                        logging.getLogger(__name__).warning(
                            'Guardian operation denied: %s:%s generation=%s mode=%s action=%s uid=%s',
                            type(exc).__name__, reasons.get(str(exc), 'denied'), guardian.state['generation'],
                            guardian.mode, str(action)[:32], uid)
                        response = guardian_denial(exc)
                    try:
                        connection.sendall((json.dumps(response)+'\n').encode())
                    except OSError:
                        pass
                if retire:
                    break  # Close the authenticated channel and remove its path.
        finally:
            try:
                guardian.fence()
            finally:
                guardian.close()
                path.unlink(missing_ok=True)


def start_guardian(state, providerroot, auditsocket, socketpath, dispatch='fixture-dispatch', authority_config=None,
                   on_started=None, mandatory_routes=(), route_authority=(FIXTURE_ROUTE,),
                   readiness_timeout=GUARDIAN_READINESS_DEADLINE_SECONDS,
                   readiness_target=GUARDIAN_READINESS_TARGET_SECONDS, window_seconds=30,
                   hostname_egress_config=None):
    if type(readiness_timeout) not in (int, float) or not math.isfinite(readiness_timeout) or not 0 < readiness_timeout <= 60:
        raise ProviderDenied('Invalid guardian readiness timeout.')
    if (type(readiness_target) not in (int, float) or not math.isfinite(readiness_target)
            or not 0 < readiness_target <= readiness_timeout):
        raise ProviderDenied('Invalid guardian readiness target.')
    if type(window_seconds) not in (int, float) or not math.isfinite(window_seconds) or not 1 <= window_seconds <= 180:
        raise ProviderDenied('Invalid browser window budget.')
    routes = mandatory_routes_checked(mandatory_routes)
    authority = route_authority_checked(route_authority)
    # ADR 0046 keeps five seconds as the p99 service target and ten seconds as
    # the cold-start maximum.  Count Process.start() because interpreter spawn
    # is part of readiness and is exactly the phase that contends during a
    # start storm.
    started = time.monotonic()
    process_kwargs = {'window_seconds': window_seconds}
    if type(state) is dict and 'owner' in state and 'generation' in state:
        from .guardian_provider import provider_source_for
        source = provider_source_for(providerroot)
        if source.current()['drain'] is not None:
            raise ProviderDenied('Guardian provider fleet is draining.')
        process_kwargs['fleet_binding'] = source.binding
    if hostname_egress_config is not None:
        process_kwargs['hostname_egress_config'] = hostname_egress_config
    process = multiprocessing.get_context('spawn').Process(
        target=guardian_main, args=(state, str(providerroot), str(auditsocket), str(socketpath), dispatch,
                                    authority_config, routes, authority),
        kwargs=process_kwargs)
    process.start()
    if on_started is not None:
        on_started(process)
    deadline = started + readiness_timeout
    last_probe = 'not-attempted'
    while time.monotonic() < deadline:
        try:
            reply = rpc(socketpath, {'action': 'ping'}, deadline=min(deadline, time.monotonic()+.25))
            if reply:
                if time.monotonic() < deadline:
                    elapsed = time.monotonic() - started
                    if elapsed > readiness_target:
                        import logging
                        logging.getLogger(__name__).warning(
                            'Guardian readiness target missed: elapsed=%.3f target=%.3f',
                            elapsed, readiness_target)
                    return process
                last_probe = 'late-reply'
                break
            last_probe = 'empty-reply'
        except (OSError, ProviderDenied) as exc:
            last_probe = 'transport-unavailable' if isinstance(exc, OSError) or isinstance(exc.__cause__, OSError) else 'denied'
        if not process.is_alive():
            break
        time.sleep(min(.05, max(0, deadline-time.monotonic())))
    import logging
    logging.getLogger(__name__).warning(
        'Guardian readiness failed: child_alive=%s exitcode=%s endpoint_present=%s probe=%s elapsed=%.3f',
        process.is_alive(), process.exitcode, Path(socketpath).exists(), last_probe, time.monotonic()-started)
    readiness = GuardianReadinessUnavailable('Guardian readiness unavailable.')
    errors = []
    try:
        process.terminate()
        process.join(GUARDIAN_TERM_GRACE_SECONDS)
    except Exception as exc:
        errors.append(exc)
    try:
        if process.is_alive():
            process.kill()
            process.join(5)
        if process.is_alive() or process.exitcode is None:
            raise ProviderDenied('Guardian process retirement unconfirmed.')
    except Exception as exc:
        errors.append(exc)
    # Attempt independent resource fencing even when child retirement failed.
    try:
        teardown(state)
    except Exception as exc:
        errors.append(exc)
    if errors:
        raise ProviderDenied('Guardian startup cleanup remains unconfirmed.') from ExceptionGroup(
            'Guardian readiness and cleanup failures', [readiness, *errors])
    # A narrow retry of the caller catches this type only after successful cleanup.
    raise readiness

# Failed-start cleanup uses the same generation-scoped idempotent fencing path.
cleanup_network = teardown
