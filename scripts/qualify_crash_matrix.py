#!/usr/bin/env python3
"""Lifecycle crash-point matrix against a durable state root (M1 exit audit rows 4–7).

For each transition the demo is driven to that point, the whole controller
unit is killed with SIGKILL (controller, gateway, publishers and every host
service; guests keep running in their own cgroups, exactly as after a real
controller crash), the demo is started again against the same state root, and
the recovered world is checked:

- the previous run's generation is fenced: no guest process, no network
  namespace, no decrypted mapping of it remains, and the journal reads stopped;
- the owner's conversation is intact, and a turn that was in flight is retired as
  incomplete rather than replayed or duplicated;
- a fresh turn completes on a new generation.

Root only. Runs the demo the way the operator does (systemd-run with the same
environment files) so the matrix exercises the real start path, not a fixture.
A launch service can give the launch part ``crash_qualification``: its further transitions, their checks, the
checks of each recovered world, and the options and checks of its start inputs. The open edition has no such part.
"""
import argparse
import glob
import hashlib
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

TRANSITIONS = ('idle', 'desktop-attached', 'bot-boot', 'bot-turn', 'bot-held')


# ADR 0211 owner decision 7 (open decision 8): the persistent state roots of this host (state_root_guard).
from state_root_guard import host_state_roots, overlaps_guarded_root  # noqa: E402


class HarnessRefused(RuntimeError):
    """A harness input or readiness record that the matrix refuses (ADR 0211
    owner decisions 7 and 8, open decisions 8 and 9). An application guard in
    this root-run harness, not a boundary."""


def harness():
    """The launch part ``crash_qualification`` of this edition, or None (docs/editions.md). The registry loads the
    registrations of the edition from the repository root, which a direct run of this script needs on its path."""
    root = str(Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.append(root)
    from workspaces.extensions import launch_part
    part = launch_part('crash_qualification')
    return None if part is None else part()


def transitions():
    """The transitions of this edition: the open ones, then the ones of the launch part."""
    part = harness()
    return TRANSITIONS + (() if part is None else part.TRANSITIONS)


def refuse_dev_state_root(state_root, dev_roots=None):
    """Refuse a state root that is a persistent state root of this host, is in one, or holds one.
    Both paths are resolved first, so a symlink or a `..` path does not get past."""
    roots = host_state_roots() if dev_roots is None else dev_roots
    if overlaps_guarded_root(state_root, roots=roots):
        raise HarnessRefused(f'The state root {state_root} is or overlaps a persistent state root of this host. '
                             'Give a private, throwaway state root.')


def refuse_untrusted_env_file(path, uid=None):
    """Refuse an environment file that is not an absolute path to a regular file,
    that is a symlink or is reached through one, that another user owns, or that is
    group- or world-writable, and refuse it when its directory has another owner or
    is group- or world-writable. The expected owner is this process's effective
    user, as `scripts/demo_update_entry.py` `trusted()` checks for a file and its
    directory; unlike that check, a group-writable file or directory is refused
    whatever its group. The systemd optional prefix `-` is not supported.

    systemd reads the file again when the world starts. The directory check stops
    another user from replacing the file; the check does not stop a change between
    the check and that read by the owner, or through a higher directory that the
    check does not read."""
    uid = os.geteuid() if uid is None else uid
    text = os.fspath(path)
    if text.startswith('-'):
        raise HarnessRefused(f'The environment file {text} has the optional prefix "-", which the harness does not '
                             'support. Give an absolute path to a file that exists.')
    if not os.path.isabs(text):
        raise HarnessRefused(f'The environment file {text} is not an absolute path.')
    try:
        info = os.lstat(text)
    except OSError as error:
        raise HarnessRefused(f'The environment file {text} cannot be read: {error.strerror}.') from None
    if stat.S_ISLNK(info.st_mode) or os.path.realpath(text) != os.path.normpath(text):
        raise HarnessRefused(f'The environment file {text} is a symlink or is reached through one.')
    if not stat.S_ISREG(info.st_mode):
        raise HarnessRefused(f'The environment file {text} is not a regular file.')
    if info.st_uid != uid:
        raise HarnessRefused(f'The environment file {text} is owned by uid {info.st_uid}, not uid {uid}.')
    if info.st_mode & 0o022:
        raise HarnessRefused(f'The environment file {text} is group- or world-writable.')
    parent = os.path.dirname(text)
    directory = os.lstat(parent)
    if directory.st_uid != uid:
        raise HarnessRefused(f'The directory {parent} of the environment file {text} is owned by uid '
                             f'{directory.st_uid}, not uid {uid}.')
    if directory.st_mode & 0o022:
        raise HarnessRefused(f'The directory {parent} of the environment file {text} is group- or world-writable.')


def check_inputs(args):
    """The harness input checks of ADR 0211 owner decisions 7 and 8 (open decisions 8 and 9)."""
    refuse_dev_state_root(args.state_root)
    part = harness()
    if part is None:
        for path in args.env_file:
            refuse_untrusted_env_file(path)
        return
    try:
        part.check_inputs(args, refuse_untrusted_env_file)
    except ValueError as exc:
        raise HarnessRefused(str(exc)) from None


def sh(*command, check=True, timeout=120):
    return subprocess.run(command, check=check, capture_output=True, text=True, timeout=timeout)


class Demo:
    """One demo run under systemd, as the operator starts it."""

    def __init__(self, args, label):
        self.args, self.label = args, label
        self.unit = f'agent-platform-crash-{label}-{uuid4().hex[:6]}'
        self.root = Path(f'/var/apc-{label}-{uuid4().hex[:6]}')

    def start(self, attempts=3):
        """Start, retrying a start that dies under host load (the CI runner
        shares this host); each attempt is a new unit and run root against the
        same state root, which is itself a reopen."""
        for attempt in range(1, attempts + 1):
            try:
                return self._start()
            except HarnessRefused:
                raise  # a refused input or readiness result is never retried
            except RuntimeError as exc:
                sh('systemctl', 'reset-failed', self.unit, check=False)
                if attempt == attempts or 'died during start' not in str(exc):
                    raise
                print(f'{self.unit}: start attempt {attempt} died, retrying when the host is quieter', flush=True)
                self.unit = f'agent-platform-crash-{self.label}-{uuid4().hex[:6]}'
                self.root = Path(f'/var/apc-{self.label}-{uuid4().hex[:6]}')
                deadline = time.monotonic() + 600
                while os.getloadavg()[0] > 6 and time.monotonic() < deadline:
                    time.sleep(15)

    def _start(self):
        # ADR 0211 owner decisions 7 and 8: refuse before any directory or unit exists.
        check_inputs(self.args)
        # The world's own stdout and stderr (the chat host's dispatch failures,
        # the guardians' journal lines) are kept beside the report: a turn that
        # ended Incomplete with no service denial had nothing else to read.
        logs = self.args.report.parent / (self.args.report.stem + '-worlds')
        logs.mkdir(parents=True, exist_ok=True)
        self.stdout_path, self.stderr_path = logs / (self.unit + '.out'), logs / (self.unit + '.err')
        command = ['systemd-run', '--unit', self.unit, '--description', f'crash matrix {self.label}',
                   *[arg for path in self.args.env_file for arg in ('-p', f'EnvironmentFile={path}')],
                   '-p', f'StandardOutput=file:{self.stdout_path}', '-p', f'StandardError=file:{self.stderr_path}',
                   '--working-directory', str(self.args.src), '/usr/bin/timeout', '--signal=TERM', '7200',
                   str(self.args.src / '.venv/bin/python'), '-u', str(self.args.src / 'scripts/chat_demo.py'), 'qualify-start',
                   '--root', str(self.root), '--state-root', str(self.args.state_root), '--port', str(self.args.port),
                   '--public-origin', self.args.public_origin,
                   '--desktop-artifacts', self.args.desktop_artifacts]
        part = harness()
        if part is not None:
            part.start_arguments(self.args, command)
        if getattr(self.args, 'guest_tools', True):
            command.append('--guest-tools')
        else:
            # Browser tools need guest tools, so both turn off together.
            command += ['--no-guest-tools', '--no-browser-tools']
        command += list(getattr(self.args, 'extra_start_args', []))  # a profile flag, for the harnesses that need one
        # ADR 0200 amendment 2026-10-21: the world registers the runner's fixture model.
        from fixture_model import passthrough
        command += passthrough(self.args)
        if getattr(self.args, 'owners', 1) > 1:
            # The multi-owner world: a shared PostgreSQL control plane, every
            # owner's computer booting on its first use, as the operator runs it.
            command += ['--owners', str(self.args.owners), '--control-plane-db', 'postgresql']
        started = subprocess.run(command, capture_output=True, text=True)
        if started.returncode:
            raise RuntimeError(f'systemd-run failed: {started.stderr.strip()[-300:]}')
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            if subprocess.run(['systemctl', 'is-active', '--quiet', self.unit]).returncode != 0:
                log = sh('journalctl', '-u', self.unit, '--no-pager', '-o', 'cat', check=False).stdout
                raise RuntimeError(f'{self.unit} died during start:\n' + '\n'.join(log.splitlines()[-8:]))
            probe = subprocess.run(['curl', '-sk', '--max-time', '5', '-o', '/dev/null', '-w', '%{http_code}',
                                    f'https://127.0.0.1:{self.args.port}/'], capture_output=True, text=True)
            if probe.stdout[:1] in ('2', '3') and (self.root / 'interactive.json').exists():
                access = json.loads((self.root / 'interactive.json').read_text())
                return self.accept_readiness(access)
            time.sleep(3)
        raise RuntimeError(f'{self.unit} did not come up')

    def accept_readiness(self, access):
        part = harness()
        try:
            if part is not None:
                part.readiness(self.args, access)
        except ValueError as exc:
            self.stop()
            raise HarnessRefused(str(exc)) from None
        return access

    def service_groups(self):
        """The cgroups the controller moved itself and its services into
        (``host_experiment.no_swap``): outside the systemd unit, so a kill of the
        unit alone reaches only the ``timeout`` wrapper. Found by the run root
        in the controller's command line; every child shares its group."""
        groups = []
        for group in Path('/sys/fs/cgroup/agent-platform-custody').glob('*/'):
            try:
                pids = (group / 'cgroup.procs').read_text().split()
            except OSError:
                continue
            for pid in pids:
                try:
                    cmdline = Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
                except OSError:
                    continue
                if str(self.root) in cmdline:
                    groups.append(group)
                    break
        return groups

    def kill(self):
        """SIGKILL every host process of this world at once: the service groups
        the controller lives in, then the unit's own cgroup. Each is one write
        to a cgroup kill file, milliseconds after the decision."""
        for group in self.service_groups():
            try:
                (group / 'cgroup.kill').write_text('1')
            except OSError:
                pass
        try:
            (Path('/sys/fs/cgroup/system.slice') / (self.unit + '.service') / 'cgroup.kill').write_text('1')
        except OSError:
            sh('systemctl', 'kill', '--signal=KILL', self.unit, check=False)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if (subprocess.run(['systemctl', 'is-active', '--quiet', self.unit]).returncode != 0
                    and not self.service_groups()):
                sh('systemctl', 'reset-failed', self.unit, check=False)
                return
            time.sleep(.2)
        raise RuntimeError('the world did not die: %r' % [str(g) for g in self.service_groups()])

    def stop(self):
        sh('systemctl', 'stop', self.unit, check=False, timeout=180)
        sh('systemctl', 'reset-failed', self.unit, check=False)
        # An orderly stop that did not finish leaves service groups behind.
        for group in self.service_groups():
            try:
                (group / 'cgroup.kill').write_text('1')
            except OSError:
                pass


DRIVEN_WORKSPACE = None  # the driven owner's workspace once the world names it (multi-owner runs)


def journal(state_root, workspace=None):
    workspace = workspace or DRIVEN_WORKSPACE
    for path in glob.glob(str(state_root / 'provider' / '*.json')):
        state = json.load(open(path)).get('state')
        if isinstance(state, dict) and 'generation' in state:
            if workspace is None or state.get('owner', {}).get('workspace') == workspace:
                return state
    return None


def leftovers(workspace, generation):
    """Every trace of a generation the host must have fenced: its guest cgroup
    (firecracker and the console/relay helpers), its network namespace, and the
    decrypted mapping of its disk."""
    found = {}
    group = Path('/sys/fs/cgroup/agent-platform-m1') / f'{workspace}-{generation}'
    if group.exists() and 'populated 1' in (group / 'cgroup.events').read_text():
        found['guest_cgroup'] = True
    netns = {line.split()[0] for line in sh('ip', 'netns', 'list', check=False).stdout.splitlines()}
    if f'apb-{workspace}-{generation}' in netns:
        found['netns'] = True
    if (Path('/dev/mapper') / f'apm-{workspace}-g{generation}').exists():
        found['mapping'] = True
    return found


# The page's hash also names the panes beside the chat (`&pane=...`, ADR 0178); a shown file opens one
# (ADR 0280), and the whole tail after `conversation=` then named no conversation (staging, 2026-11-10).
CONVERSATION_IN_HASH = "new URLSearchParams(location.hash.slice(1)).get('conversation') || ''"


def totp_code(secret, at=None):
    """The RFC 6238 code of a test member's authenticator secret, as an app shows it."""
    import base64, hashlib, hmac, struct
    key = base64.b32decode(secret.upper() + '=' * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack('>Q', int((time.time() if at is None else at) // 30)), hashlib.sha1).digest()
    offset = digest[-1] & 15
    return '%06d' % ((struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7fffffff) % 1000000)


STEP_RECORD = Path.home() / '.local/state/agent-platform/second-factor-steps.json'


def enter_second_factor(page, secret, *, clock=time.time, sleep=time.sleep, record=None):
    """Enter the authenticator code on the second-factor page (ADR 0245).

    Dezk accepts a code only for a time step after the last accepted one (tenancy/sign_in_factor.py),
    and records each refused code as a sign-in failure; ten in 15 minutes lock the username. So the
    driver keeps the last step it used for each secret on this host and waits for a later step before
    it enters a code. A refusal from another client's use of the step is retried once in the next step;
    a second refusal stays on the page for the caller's wait."""
    record = STEP_RECORD if record is None else record
    key = hashlib.sha256(secret.encode()).hexdigest()[:16]
    try:
        used = json.loads(record.read_text())
    except (OSError, ValueError):
        used = {}
    last = used.get(key) if type(used) is dict and type(used.get(key)) is int else -1
    if int(clock() // 30) <= last:
        sleep(max(0.0, (last + 1) * 30 - clock()) + 1)
    for attempt in range(2):
        step = int(clock() // 30)
        used = {**(used if type(used) is dict else {}), key: step}
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps(used))
        page.fill('input[name=code]', totp_code(secret, clock()))
        with page.expect_navigation(timeout=120000):
            page.click('button[type=submit]')
        if attempt or not page.locator('p.error[role=alert]').count():
            return
        sleep(max(0.0, (step + 1) * 30 - clock()) + 1)


class Driver:
    """The owner's browser, driven with Playwright."""

    def __init__(self, access, username=None, session=None):
        """Signs in with the password login, or, given ``session`` (a session
        key the control plane issued for an identity that has no password —
        an invitee bound by a provider sign-in), opens the page in that session."""
        from playwright.sync_api import sync_playwright
        self.playwright = sync_playwright().start()
        try:
            self.browser = self.playwright.chromium.launch()
            context = self.browser.new_context(ignore_https_errors=True)
            self.page = context.new_page()
            self.origin = access['origin']
            page = self.page
            if session is not None:
                context.add_cookies([{'name': 'sessionid', 'value': session, 'url': self.origin,
                                      'httpOnly': True, 'secure': True, 'sameSite': 'Lax'}])
                page.goto(self.origin + '/')
                page.wait_for_url(self.origin + '/', timeout=120000)
                if page.locator('input[name=password]').count():
                    raise RuntimeError('the issued session was not admitted (login page shown)')
                return
            page.goto(self.origin + '/accounts/login/')
            page.fill('input[name=username]', username or access['username'])
            page.fill('input[name=password]', access['password'])
            page.click('button[type=submit], input[type=submit]')
            if access.get('totp_secret'):
                # ADR 0245: a company on password and authenticator app asks for a code next.
                page.wait_for_url(self.origin + '/accounts/second-factor/**', timeout=120000)
                enter_second_factor(page, access['totp_secret'])
            # A world that has just started or recovered answers its first logins
            # slowly under several owners at once; the default thirty seconds cut
            # one bystander's sign-in short (2026-09-15).
            page.wait_for_url(self.origin + '/', timeout=120000)
        except BaseException:
            # A sign-in that failed must release Playwright, or every later
            # sync_playwright start in this process refuses ("inside the
            # asyncio loop"); one timeout took a whole matrix down.
            try:
                self.playwright.stop()
            finally:
                raise

    def open(self, conversation=None):
        if conversation:
            self.page.goto(f'{self.origin}/#conversation={conversation}')
        self.page.wait_for_selector('#chat-text:not([disabled])', timeout=120000)
        # The page names its conversation in the address once the first authorized
        # read has answered, which is when the login's publication has reached the
        # consumers; a fixed twelve seconds stood here before. The visible Saved
        # link this waited for was removed on 2026-10-19 (d07df260b).
        self.page.wait_for_function("location.hash.includes('conversation=')", timeout=120000)
        if conversation:
            # The saved conversation's history is on the page once its first
            # read answers; the checks below compare it.
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and not self.page.locator('.chat-turn').count():
                self.page.wait_for_timeout(500)
        self.page.wait_for_timeout(1000)
        return self.page.evaluate(CONVERSATION_IN_HASH)

    # The composer's control that starts a fresh conversation. It was
    # ``#new-conversation`` until the explicit bot context reset renamed
    # it and put a confirm dialog in front of it, which left every live check
    # waiting for a control that no longer exists (iteration 139, 2026-09-22).
    FRESH_CONTROL = '#reset-bot-context, #new-conversation'
    # Since #555, "New conversation" moved inside the Agent settings modal.
    AGENT_SETTINGS_CONTROL = '#agent-pill, #chat-agent-settings'

    def _accept_reset_confirm(self):
        """The reset control asks for confirmation; a driver answers it once."""
        if getattr(self, '_confirm_handler', False):
            return
        self.page.on('dialog', lambda dialog: dialog.accept())
        self._confirm_handler = True

    def fresh(self):
        """A new conversation for the next case: the page's own control, so the
        run measures the runtime rather than one conversation's accumulation."""
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        before = self.page.evaluate('location.hash')
        self._accept_reset_confirm()
        # One click in three hundred landed while the page was re-rendering
        # the finished turn and opened nothing (2026-09-18, seed 18, case 15);
        # the control is clicked again, and the page reloaded before the last try.
        for attempt in range(3):
            if attempt == 2:
                self.page.reload()
            # A drawer opened by a consent or revocation notice covers the
            # composer; the control under it is not actionable and one click
            # waited out its whole bound (seed 44 on iteration 56, 2026-09-19,
            # no request reached the server meanwhile). Close it first and
            # give the click its own bound, so a missed click is one attempt.
            if ((self.page.locator('#scrim').count() and self.page.locator('#scrim').is_visible())
                    or (self.page.locator('#agent-settings').count() and self.page.locator('#agent-settings').is_visible())):
                self.page.keyboard.press('Escape')
                self.page.wait_for_timeout(200)
            try:
                self.page.wait_for_selector(
                    f'{self.FRESH_CONTROL}, {self.AGENT_SETTINGS_CONTROL}',
                    timeout=30000 if attempt == 2 else 10000,
                )
                direct = self.page.locator(self.FRESH_CONTROL)
                used_direct = bool(direct.count() and direct.first.is_visible())
                if used_direct:
                    direct.first.click(timeout=10000)
                else:
                    self.page.locator(self.AGENT_SETTINGS_CONTROL).locator('visible=true').first.click(timeout=10000)
                    edit_panel = self.page.locator('#chat-bot-edit')
                    if not edit_panel.is_visible():
                        self.page.locator('#edit-bot-tab').click(timeout=10000)
                    edit_panel.wait_for(state='visible', timeout=10000)
                    edit_panel.get_by_role('button', name='New conversation', exact=True).first.click(timeout=10000)
                # Since the in-app confirmations (2026-10-11) the reset asks in the
                # page, not in a browser dialog: answer its Start button.
                start = self.page.get_by_role('button', name='Start new conversation', exact=True)
                if not used_direct:
                    start.first.wait_for(state='visible', timeout=10000)
                if start.count():
                    start.first.click(timeout=10000)
            except PlaywrightTimeoutError:
                continue
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                current = self.page.evaluate('location.hash')
                if current != before and 'conversation=' in current:
                    break
                self.page.wait_for_timeout(250)
            else:
                continue
            break
        else:
            raise RuntimeError('New conversation did not open.')
        if ((self.page.locator('#scrim').count() and self.page.locator('#scrim').is_visible())
                or (self.page.locator('#agent-settings').count() and self.page.locator('#agent-settings').is_visible())):
            self.page.keyboard.press('Escape')
            self.page.wait_for_timeout(200)
        self.page.wait_for_selector('#chat-text:not([disabled])', timeout=60000)
        self.page.wait_for_timeout(500)
        return self.page.evaluate(CONVERSATION_IN_HASH)

    def send(self, text):
        # The redesigned page opens the Plugins drawer over the composer after a
        # consent or revocation notice; a drawer in the way is closed first.
        if self.page.locator('#scrim').count() and self.page.locator('#scrim').is_visible():
            self.page.keyboard.press('Escape')
            self.page.wait_for_timeout(200)
        count = self.page.locator('.chat-turn').count()
        self.page.fill('#chat-text', text)
        self.page.click('#send-chat')
        # The turn is on the page before any status of it is read; otherwise a
        # status wait matches the previous turn.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and self.page.locator('.chat-turn').count() <= count:
            self.page.wait_for_timeout(200)

    def turns(self):
        items = self.page.locator('.chat-turn')
        return [(items.nth(i).inner_text().split('\n')[0], items.nth(i).locator('.chat-turn-status').inner_text())
                for i in range(items.count())]

    def wait_status(self, predicate, timeout=240):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            turns = self.turns()
            if turns and predicate(turns[-1][1]):
                return turns[-1]
            self.page.wait_for_timeout(2000)
        status = self.page.locator('#chat-status').inner_text() if self.page.locator('#chat-status').count() else ''
        raise RuntimeError('turn did not reach the expected status: %r (page: %r)' % (self.turns()[-1:], status))

    def release_desktop(self):
        """Hand the computer back if this page holds it; a bot turn waits otherwise."""
        button = self.page.locator('#release-desktop')
        if button.count() and button.first.is_visible():
            button.first.click()
            self.page.wait_for_timeout(3000)
            return True
        return False

    def close_failed(self):
        button = self.page.locator('button', has_text='Close failed turn')
        if button.count():
            button.first.click()
            self.page.wait_for_timeout(2000)

    def schedules(self):
        return self.page.locator('.chat-schedule:not(.muted)').all_inner_texts()

    def desktop(self):
        self.page.click('#connect-desktop')
        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            if 'You have control' in self.page.locator('#desktop-status').inner_text():
                return
            self.page.wait_for_timeout(1000)
        raise RuntimeError('desktop did not attach: %r' % self.page.locator('#desktop-status').inner_text())

    def close(self):
        self.browser.close()
        self.playwright.stop()


def wait_journal(state_root, predicate, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = journal(state_root)
        if state and predicate(state):
            return state
        time.sleep(1)
    raise RuntimeError('journal did not reach the expected state: %r' % journal(state_root))


def owners_turn(access, names, text):
    """One turn per named owner, one after another (Playwright's sync API and
    the world's login path both serve one browser at a time: three sign-ins
    at once timed out and broke the harness on 2026-09-15); {name: status}.
    A failure to reach a status is that owner's status."""
    statuses = {}
    for name in names:
        page = None
        try:
            page = Driver(access, username=name)
            page.open()
            page.send(text)
            statuses[name] = page.wait_status(lambda status: status.startswith(('Completed', 'Incomplete')))[1]
        except Exception as exc:  # noqa: BLE001 - recorded as the owner's outcome
            statuses[name] = 'Error: ' + type(exc).__name__ + ': ' + str(exc)[:80]
        finally:
            if page is not None:
                page.close()
    return statuses


def bystanders_before_crash(args, access, principals, result):
    """The other owners of a multi-owner world each complete one turn before
    the driven owner reaches the transition, so the crash lands on a world
    with several live generations; their journals are recorded for the
    recovery checks (exit audit row 5: no two writers, no cross-owner
    attachment)."""
    names = [name for name in principals if name != access['username']]
    if not names:
        return []
    # A live generation per bystander is what the crash needs; the owner's
    # computer boots on its first bot turn (the desktop button attaches only
    # to a running one), so each takes one short turn.
    turns = owners_turn(access, names, 'Reply with the single word: present')
    bystanders = []
    for name in names:
        workspace = principals[name]['workspace']
        state = journal(args.state_root, workspace) or {}
        bystanders.append({'name': name, 'workspace': workspace, 'turn': turns[name],
                           'generation': state.get('generation'), 'state': state.get('state')})
    result['bystanders_before'] = bystanders
    result['checks']['bystanders_served_before_crash'] = all(b['turn'].startswith('Completed') for b in bystanders)
    return bystanders


def bystanders_after_recovery(args, access, bystanders, result):
    """After the recovery start every other owner's crashed generation is
    fenced, its journal is its own and advanced, and a fresh turn completes on
    a generation of its own."""
    if not bystanders:
        return
    fenced, recovered, turns, generations = [], [], [], []
    for each in bystanders:
        fenced.append(not leftovers(each['workspace'], each['generation']))
        state = journal(args.state_root, each['workspace']) or {}
        recovered.append(state.get('state') in ('stopped', 'running')
                         and (state.get('generation', 0) > (each['generation'] or 0) or each['state'] == 'stopped'))
    result['checks']['bystander_generations_fenced'] = all(fenced)
    result['checks']['bystander_journals_recovered'] = all(recovered)
    # Every bystander's journal is checked; one of them (rotating with the
    # transition) also takes a fresh model turn, the others would only repeat
    # the model gate's latency.
    sample = bystanders[transitions().index(result['transition']) % len(bystanders)]
    completed = owners_turn(access, [sample['name']], 'Reply with the single word: recovered')
    for each in bystanders:
        state = journal(args.state_root, each['workspace']) or {}
        turns.append(completed.get(each['name'], 'not sampled'))
        generations.append((each['workspace'], state.get('generation')))
    result['bystanders_after'] = [
        {'name': b['name'], 'turn': t, 'generation': g[1]}
        for b, t, g in zip(bystanders, turns, generations, strict=True)
    ]
    result['checks']['bystander_fresh_turn_completes'] = completed[sample['name']].startswith('Completed')
    # Every owner's generation is its own: no two owners share one.
    result['checks']['no_cross_owner_generation'] = len({g for g in generations}) == len(generations)


def run_transition(args, transition, report, world=None):
    """Drive one transition and crash it; returns the recovered world so the
    next transition starts from it instead of starting another (one start per
    transition, not two). A transition of the launch part ``crash_qualification``
    drives and checks through that part, which can start the world again
    before the crash (docs/editions.md)."""
    result = {'transition': transition, 'passed': False, 'checks': {}}
    report.append(result)
    part = harness()
    added = part is not None and transition in part.TRANSITIONS
    if world is not None:
        demo, access = world
        demo.label = transition
    else:
        demo = Demo(args, transition)
        access = demo.start()
    # The world, page and turns of the drive; a transition of the part changes them.
    run = SimpleNamespace(demo=demo, access=access, driver=None, prior=[], killed=False, keep_prior=False)
    try:
        global DRIVEN_WORKSPACE
        principals = access.get('principals') or {}
        DRIVEN_WORKSPACE = (principals.get(access['username']) or {}).get('workspace')
        bystanders = bystanders_before_crash(args, access, principals, result)
        run.driver = driver = Driver(access)
        conversation = driver.open()
        if transition == 'desktop-attached':
            driver.desktop()
            wait_journal(args.state_root, lambda s: s['state'] == 'running' and s.get('boot_mode', 'desktop') == 'desktop')
        elif transition == 'bot-boot':
            driver.send('Reply with the single word: hello')
            wait_journal(args.state_root, lambda s: s.get('boot_mode') == 'automated' and s['state'] in ('starting', 'running'), timeout=120)
        elif transition == 'bot-turn':
            driver.send('Use the terminal to run: sleep 25; echo done. Then reply done.')
            wait_journal(args.state_root, lambda s: s.get('boot_mode') == 'automated' and s['state'] == 'running')
            driver.wait_status(lambda status: status.startswith('Answering'), timeout=120)
            time.sleep(8)  # into the model round, mid tool call
        elif transition == 'bot-held':
            driver.send('Reply with the single word: hello')
            driver.wait_status(lambda status: status.startswith('Completed'))
            time.sleep(5)
        elif added:
            part.drive(transition, args, run, conversation, result, Demo, Driver)
        if not run.keep_prior:
            run.prior = run.driver.turns()
        before = journal(args.state_root)
    except BaseException:
        run.demo.stop()  # the drive failed before the crash: never leave a run behind
        raise
    finally:
        if run.driver is not None:
            run.driver.close()
    demo, prior = run.demo, run.prior
    result['before'] = {'generation': before['generation'], 'state': before['state'], 'boot_mode': before.get('boot_mode')}
    if not run.killed:
        demo.kill()
    # A guest is its own cgroup: killing the controller leaves it running, which
    # is exactly the orphan the next start must fence. Recorded, not asserted.
    result['orphan_after_kill'] = leftovers(before['owner']['workspace'], before['generation'])

    # Recovery: start again against the same state root. The kill is verified
    # complete (no process of the world left), so nothing waits here.
    second = Demo(args, transition + '-recovered')
    try:
        access = second.start()
        after = journal(args.state_root)
        result['after'] = {'generation': after['generation'], 'state': after['state']}
        result['checks']['previous_generation_fenced'] = not leftovers(before['owner']['workspace'], before['generation'])
        result['checks']['journal_recovered'] = after['state'] in ('stopped', 'running') and (
            after['generation'] > before['generation'] or before['state'] == 'stopped')
        if part is not None:
            part.recovered(args, run, demo.root, result)
        bystanders_after_recovery(args, access, bystanders, result)
        driver = Driver(access)
        try:
            driver.open(conversation)
            # The page fills its history from the content service, behind the
            # other owners' first reads: wait for the turns known before the
            # crash instead of a fixed pause.
            deadline = time.monotonic() + 60
            recovered = driver.turns()
            while len(recovered) < len(prior) and time.monotonic() < deadline:
                driver.page.wait_for_timeout(1000)
                recovered = driver.turns()
            result['checks']['history_intact'] = [t[0] for t in recovered[:len(prior)]] == [t[0] for t in prior]
            if not result['checks']['history_intact']:
                result['history'] = {'before_crash': prior, 'after_recovery': recovered}
            if transition in ('bot-turn', 'bot-boot'):
                # The interrupted turn settles (retired incomplete, or dispatched
                # again if it was still queued); it is never duplicated or left
                # answering forever. Which of the two is recorded.
                settled = driver.wait_status(lambda status: status.startswith(('Completed', 'Incomplete', 'Canceled')), timeout=300)
                result['interrupted_turn'] = settled[1]
                result['checks']['interrupted_turn_settled'] = True
                result['checks']['no_duplicate_turn'] = len(driver.turns()) == len(prior)
                driver.close_failed()
            if added:
                part.settled(transition, args, run, driver, result)
            # The recovered page may hold the desktop again (an attached owner
            # reconnects); a bot turn waits for its release, so release it.
            result['desktop_released_before_fresh_turn'] = driver.release_desktop()
            driver.send('Reply with the single word: recovered')
            turn = driver.wait_status(lambda status: status.startswith(('Completed', 'Incomplete')))
            result['fresh_turn'] = turn[1]
            result['checks']['fresh_turn_completes'] = turn[1].startswith('Completed')
            if added:
                part.finished(transition, args, run, driver, result)
        finally:
            driver.close()
        result['passed'] = all(value is not False for value in result['checks'].values())
    except BaseException:
        second.stop()
        raise
    return second, access


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--state-root', type=Path, required=True, help='a fresh or existing state root; the matrix reopens it')
    parser.add_argument('--src', type=Path, required=True, help='detached worktree with .venv and .artifacts')
    parser.add_argument('--env-file', action='append', default=[])
    parser.add_argument('--port', type=int, default=8443)
    parser.add_argument('--public-origin', required=True, help='the HTTPS origin of the host')
    part = harness()
    offered = TRANSITIONS + (() if part is None else part.TRANSITIONS)
    if part is not None:
        part.arguments(parser)
    parser.add_argument('--desktop-artifacts', default='.artifacts/labwc-desktop-connector-v19')
    parser.add_argument('--transitions', default=','.join(offered))
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--owners', type=int, default=1,
                        help='owners of the world; above one, a shared PostgreSQL control plane and the other owners each complete a turn before the crash')
    parser.add_argument('--parallel', type=int, default=1,
                        help='run this many transitions at once, each on its own port (from --port up) and state root (suffix -N)')
    from fixture_model import add_arguments as add_fixture_model_arguments
    add_fixture_model_arguments(parser)
    args = parser.parse_args(argv)
    try:
        check_inputs(args)
    except HarnessRefused as refused:
        raise SystemExit(f'Refused: {refused}') from None
    if os.geteuid() != 0:
        raise SystemExit('root required')
    transitions = args.transitions.split(',')
    for transition in transitions:
        if transition not in offered:
            raise SystemExit(f'unknown transition {transition}')
    if args.parallel > 1:
        # Workers are this script again with disjoint transitions; the host can
        # run a few worlds at once and the model serves their turns in turn.
        from fixture_model import passthrough
        workers = max(1, min(args.parallel, len(transitions)))
        slices = [transitions[i::workers] for i in range(workers)]
        children = []
        for index, chunk in enumerate(slices):
            if index:
                # Worlds started together stall one another's first boots on
                # this host's one filesystem (the contention result); a stagger
                # keeps each worker's transition waits meaningful.
                time.sleep(45)
            command = [sys.executable, '-u', __file__, '--state-root', f'{args.state_root}-{index + 1}', '--src', str(args.src),
                       '--port', str(args.port + index), '--public-origin', args.public_origin,
                       *(() if part is None else part.worker_arguments(args)),
                       '--desktop-artifacts', args.desktop_artifacts, '--transitions', ','.join(chunk),
                       '--owners', str(args.owners),
                       '--report', str(args.report.with_suffix(f'.{index + 1}.json'))] + passthrough(args)
            for env_file in args.env_file:
                command += ['--env-file', env_file]
            children.append(subprocess.Popen(command))
        for child in children:
            child.wait()
        report = []
        for index in range(workers):
            path = args.report.with_suffix(f'.{index + 1}.json')
            if path.exists():
                report += json.loads(path.read_text())
        report.sort(key=lambda item: offered.index(item['transition']))
        args.report.write_text(json.dumps(report, indent=2))
        print('PASSED' if report and all(item.get('passed') for item in report) else 'FAILED', flush=True)
        return
    report = []
    world = None
    for transition in transitions:
        try:
            world = run_transition(args, transition, report, world)
        except Exception as exc:  # the matrix records the failure and goes on
            world = None
            if not report or report[-1]['transition'] != transition:
                report.append({'transition': transition, 'passed': False})
            report[-1]['error'] = f'{type(exc).__name__}: {str(exc)[-600:]}'
        args.report.write_text(json.dumps(report, indent=2))
        print(json.dumps(report[-1]), flush=True)
    if world is not None:
        world[0].stop()
    print('PASSED' if all(item['passed'] for item in report) else 'FAILED', flush=True)


if __name__ == '__main__':
    main()
