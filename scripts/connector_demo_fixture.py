"""Launch the connector chain beside the published chat world (ADR 0035).

The chain serves the MCP connectors and, when the launcher asks, the company web search.
The credential store of each key class resolves only for the connector identity.
The connector service admits the model worker for provider calls.
The registry identity holds the existing control-plane authority and endpoint lookup.
The web identity registers credentials and reads admitted call-log exports.
The launcher,
which is root and owns the admission store, answers the authority's one question
about it over a socket rather than handing the store to anyone. Every web world starts the chain.
docs/editions.md: this chain keeps its credentials in the open secret stores. A launch service can give a subclass
of this chain (its ``connector_chain`` part, :func:`chain_class`), which adds its own provider services, grants,
credential stores and start steps through the hooks of this class; the open chain has none of them.

Django receives only the credential store sockets.
"""
import json
import multiprocessing
import os
import subprocess
import sys
import threading

from host_support import private_file, wait_for, service_log
from control_plane import dezk_env
from workspaces.connector_endpoint_registry import MCPEndpoints, endpoint_options, registry_client
from workspaces.connector_grant_authority import AdmissionDispatches, AdmissionQuery
from workspaces.connector_host import connector_services_process
from workspaces.connector_proxy_stream import ROUTE_PROXY_SOCKET
from workspaces.service_rpc import require_endpoint_ready, rpc, serve
from workspaces.service_domain import broker_domain, selected_domains
from workspaces.errors import ProviderDenied


def isolated_connector_services(*args, **kwargs):
    """A spawned provider has its own capabilities, without control-plane secrets."""
    from scripts.demo_service_identities import strip_control_plane_environment
    strip_control_plane_environment(os.environ)
    return connector_services_process(*args, **kwargs)

# ADR 0077 step two: one request per remote MCP tool call, per owner and day.
MCP_DAILY_QUOTA = {'mcp': 2000}


# ADR 0230: proxy worker threads, each with its own quota and call-log handles.
ROUTE_PROXY_WORKERS = 4

def chain_class():
    """docs/editions.md: the connector chain class of this edition: the subclass that a launch service gives
    (its ``connector_chain`` part, called with this class), or this open class in an open tree. A tree with extensions
    without the part refuses (``EditionRefused``)."""
    from workspaces.extensions import required_launch_part
    part = required_launch_part('connector_chain')
    return ConnectorChain if part is None else part(ConnectorChain)


def uses_registry_mux(experiment, chain_cls=None):
    """Return whether connector authority, endpoint registry, and alerts share one process.

    ServiceDomains hosts node, broker, custody, and audit (never registry); ConnectorChain.start_registry_domain
    runs the registry services together in one scripts/registry_domain.py process when domains are enabled."""
    target_cls = ConnectorChain if chain_cls is None else chain_cls
    return (
        selected_domains(experiment) is not None
        and getattr(target_cls, 'start_registry_domain', None) is ConnectorChain.start_registry_domain
    )


class ConnectorChain:
    def __init__(self, experiment, *, model, admission_path, database, publisher_uid, alerts_uid=None,
                 alert_prepare=None, host_inputs=None, service_identities=None, database_input=None,
                 require_current_databases=False):
        self.experiment, self.model = experiment, model
        # ADR 0097: the alert notifier's uid, admitted for its alert read only.
        self.alerts_uid = alerts_uid
        # ADR 0068 amendment 2026-11-02: the registry domain serves the alert notifier
        # under the registry account; this prepares its configuration and Django's environment.
        self.alert_prepare, self.alert_environment = alert_prepare, None
        # The launcher's host objects (the desktop backend, the session store, the node sessions, the source and
        # hosts of the router), for a subclass; the open chain reads none.
        self.host_inputs = dict(host_inputs or {})
        # ADR 0230: the MCP routes whose registrations go to the guest through the route proxy.
        self.native_routes = ('direct_host',)
        # ADR 0080: host-relayed web search with each company's key; off unless the launcher asks.
        self.web_search_enabled = bool(getattr(experiment.args, 'web_search', False))
        self.searxng = self._searxng() if self.web_search_enabled else None
        # docs/editions.md decision 2b: this chain starts the open secret stores and serves the route proxy beside the MCP
        # provider; a subclass may set its own value (``read_options``).
        self.open_edition = True
        self.admission_path, self.database = admission_path, database
        from scripts.demo_service_identities import ServiceIdentities
        if service_identities is not None and (type(service_identities) is not ServiceIdentities
                or service_identities.publisher != publisher_uid):
            raise ProviderDenied('Closed connector launch identities required.')
        from scripts.connector_database_launcher import configured_connector_delivery
        self.database_delivery = configured_connector_delivery(database_input,
            owner=experiment.state / 'connector', require_current=require_current_databases)
        self.publisher_uid = publisher_uid
        self.service_identities = service_identities
        self.web_uid = publisher_uid if service_identities is None else service_identities.web
        self.registry_uid = publisher_uid if service_identities is None else service_identities.registry
        self.connector_uid = publisher_uid if service_identities is None else service_identities.connector
        # The further launch options of a subclass, before the sockets; the open chain reads none.
        self.read_options()
        self.run = experiment.root / 'run/connector'
        self.registry_run = experiment.root / 'run/registry'
        self.broker_run = experiment.root / 'run/broker'
        self.launcher_run = experiment.root / 'run/launcher'
        # ADR 0075: the trust store and private-origin choices this launcher
        # offers the tenant's MCP registrations.
        self.endpoint_options = endpoint_options(os.environ)
        self.registry = None  # the endpoint registry client once it runs
        # ADR 0077 step two: the tenant's remote MCP connectors, offered per
        # subject at each turn's grant through the same registry.
        self.mcp_endpoints = None
        # Multiplex same-UID/GID RPC routes onto shared per-domain sockets when domain processes host them.
        # ConnectorChain.start_registry_domain launches scripts/registry_domain.py as one process.
        use_broker_mux = broker_domain(experiment) is not None
        use_registry_mux = uses_registry_mux(experiment, type(self))
        use_launcher_mux = selected_domains(experiment) is not None
        self.sockets = {'admission': str(self.launcher_run / 'domain.sock#admission') if use_launcher_mux else str(self.run / 'launcher/admission.sock'),
                        'audit': str(self.run / 'audit/audit.sock'),
                        'custody': str(self.run / 'custody/custody.sock'),
                        'service-mcp': str(self.broker_run / 'domain.sock#mcp') if use_broker_mux else str(self.run / 'service/mcp.sock'),
                        'custody-authority': str(self.registry_run / 'domain.sock#custody-authority') if use_registry_mux else str(self.run / 'authority/custody.sock'),
                        'connector-authority': str(self.registry_run / 'domain.sock#connector-authority') if use_registry_mux else str(self.run / 'authority/connector.sock'),
                        'lookup': str(self.registry_run / 'internal.sock#lookup') if use_registry_mux else str(self.run / 'authority/lookup.sock'),
                        'endpoint-registry': str(self.registry_run / 'domain.sock#endpoint-registry') if use_registry_mux else str(self.run / 'endpoint-registry/registry.sock'),
                        'search-custody': str(self.run / 'custody/search-custody.sock'),
                        'search-custody-authority': str(self.registry_run / 'domain.sock#search-custody-authority') if use_registry_mux else str(self.run / 'authority/search-custody.sock'),
                        'service-web-search': str(self.broker_run / 'domain.sock#web-search') if use_broker_mux else str(self.run / 'service/web-search.sock'),
                        'site-login-custody': str(self.run / 'custody/site-login-custody.sock'),
                        'site-login-custody-authority': str(self.registry_run / 'domain.sock#site-login-custody-authority') if use_registry_mux else str(self.run / 'authority/site-login-custody.sock'),
                        **self.further_sockets(),
                        # ADR 0230: the route proxy, beside the MCP provider in the open chain.
                        'proxy': str(experiment.root / ROUTE_PROXY_SOCKET)}
        self.configure_stores()

    def read_options(self):
        """Read the further launch options before the sockets are set; the open chain reads none."""

    def further_sockets(self):
        """The further sockets below ``self.run``; the open chain has none."""
        return {}

    def configure_stores(self):
        """Configure the credential stores once the sockets are known; the open secret stores need nothing here."""

    def store_authority(self, authority):
        """The credential store entries of the authority's configuration ``authority``: the open `site-login` store
        keeps the sign-in authenticator seeds and asks here (ADR 0245), and the open store keeps only
        members' pasted MCP keys, so the authority checks each label."""
        authority['sockets']['sign-in-custody'] = self.sockets['site-login-custody-authority']
        authority['sign_in_custody_uid'] = self.experiment.custody_uid
        authority['mcp_keys_only'] = True

    def start_stores(self):
        """Start the credential stores and the sink of the connector outcomes after the registry domain."""
        experiment = self.experiment
        # docs/editions.md decision 2b: a member's pasted plain MCP key, in the open store; no OAuth grant.
        self.start_open_secret_store('delegated-token', self.sockets['custody'],
                                     self.sockets['custody-authority'], registrar=True)
        # ADR 0245, an internal change: the open edition's `site-login` store holds only the seeds of the sign-in
        # authenticators. The page (web uid) creates, checks and retires them; nothing resolves a fill.
        self.start_open_secret_store('site-login', self.sockets['site-login-custody'],
                                     self.sockets['site-login-custody-authority'], registrar=True, resolver_uid=0)
        if self.web_search_enabled:
            self.start_open_secret_store('search-provider-key', self.sockets['search-custody'],
                                         self.sockets['search-custody-authority'], registrar=True)
        # docs/editions.md decisions 2b and 5: the connector call log stays; its audit is NullAudit, with no record.
        from workspaces.edition import serve_null_audit
        experiment.processes['connector-null-audit'] = serve_null_audit(self.sockets['audit'], uid=experiment.audit_uid, gid=experiment.custody_uid)

    def store_environment(self):
        """The web process's credential store settings: an open world's pages offer no OAuth grant flow,
        its MCP token form keeps a member's pasted key in the open store, and its sign-in authenticator
        seeds are in its open `site-login` store."""
        return {'MCP_TOKEN_CUSTODY_SOCKET': self.sockets['custody'],
                'SIGN_IN_FACTOR_CUSTODY_SOCKET': self.sockets['site-login-custody'],
                'SIGN_IN_FACTOR_CUSTODY_UID': str(self.experiment.custody_uid)}

    def mcp_provider_sections(self):
        """The further sections of the MCP provider's configuration; the open chain has none."""
        return {}

    def diagnostic_input(self):
        """The checked input that turns on the diagnostic operations of the chain, or None; the open chain has
        none."""
        return None

    def start(self):
        experiment = self.experiment
        # docs/editions.md: an environment marker of a launch service that this edition does not offer refuses
        # (``NotOffered``) before anything starts.
        from workspaces.extensions import check_launch_markers
        check_launch_markers(environment=os.environ)
        review = self.diagnostic_input()
        self.run.mkdir(mode=0o750)
        os.chown(self.run, 0, experiment.custody_uid)
        custody_uid = experiment.custody_uid
        for name, uid in (('launcher', 0), ('audit', experiment.audit_uid), ('custody', custody_uid),
                          ('service', self.connector_uid), ('authority', self.registry_uid),
                          ('endpoint-registry', self.registry_uid)):
            (self.run / name).mkdir(mode=0o750)
            os.chown(self.run / name, uid, experiment.custody_uid)
        registry_run = getattr(self, 'registry_run', experiment.root / 'run/registry')
        launcher_run = getattr(self, 'launcher_run', experiment.root / 'run/launcher')
        for directory, uid in ((registry_run, self.registry_uid), (launcher_run, 0)):
            directory.mkdir(mode=0o750, parents=True, exist_ok=True)
            os.chown(directory, uid, experiment.custody_uid)
        state = experiment.state / 'connector'
        state.mkdir(mode=0o700, exist_ok=True)
        from scripts.connector_database_launcher import own_connector_state
        own_connector_state(state, self.connector_uid)
        provider_state = self.provider_state(state)

        admission = serve(self.sockets['admission'],
                          AdmissionQuery(AdmissionDispatches(self.admission_path,
                              controller=getattr(experiment, 'controller_source', None)), self.registry_uid),
                          experiment.custody_uid)
        thread = threading.Thread(target=admission.serve_forever, kwargs={'poll_interval': .1}, daemon=True)
        thread.start()
        experiment.servers.append((admission, thread))

        from control_plane.database_profile import service_database_selection
        database_source, database_descriptors = service_database_selection()
        authority = {**database_source, 'admission': self.sockets['admission'],
                     'sockets': {'custody': self.sockets['custody-authority'],
                                 'connector': self.sockets['connector-authority'],
                                 'lookup': self.sockets['lookup']},
                     'custody_uid': experiment.custody_uid, 'connector_uid': self.connector_uid,
                     'group': experiment.custody_uid}
        if self.web_search_enabled:
            # ADR 0080: the secret store of the company web search key asks here.
            authority['sockets']['search-custody'] = self.sockets['search-custody-authority']
            authority['search_custody_uid'] = experiment.custody_uid
        self.store_authority(authority)
        # ADR 0068 amendment 2026-11-01: the authority and the
        # endpoint registry share one registry-uid process.
        self.start_registry_domain(authority, database_descriptors)

        self.start_stores()

        providers = self.provider_configurations(state, provider_state, review)
        from contextlib import nullcontext
        launcher = self.records_launcher()
        if self.database_delivery is None:
            # ADR 0198: the connector services keep their bookkeeping on PostgreSQL only.
            raise ProviderDenied('Connector bookkeeping databases are required.')
        broker = broker_domain(experiment)
        if broker is not None:
            broker_run = getattr(self, 'broker_run', experiment.root / 'run/broker')
            broker_run.mkdir(mode=0o750, parents=True, exist_ok=True)
            os.chown(broker_run, self.connector_uid, experiment.custody_uid)
        with self.database_delivery.turn(providers, service_uid=self.connector_uid) as provider_databases, \
             (launcher.turn() if launcher is not None else nullcontext(None)) as records_database:
            records = {} if records_database is None else {'records_database': records_database}
            if broker is not None:
                # ADR 0068 amendment 2026-11-02: an instance of the broker domain under the
                # same connector account. The launcher checks and pins the selections as root.
                from workspaces.connector_host import connector_selections
                from workspaces.web_search_cap_selection import selection_record
                checked = {name: dict(profile_fd=value.fd, profile_sha256=value.hash)
                           for name, value in provider_databases.items()}
                selections, _ = connector_selections(providers, self.connector_uid, checked)
                child = broker.start('broker', 'connector-services', (providers, self.connector_uid, experiment.custody_uid),
                                     {'selections': {name: selection_record(value) for name, value in selections.items()},
                                      **records, 'provider_databases': provider_databases})
            else:
                child = multiprocessing.get_context('spawn').Process(
                    target=isolated_connector_services,
                    args=(providers, self.connector_uid, experiment.custody_uid),
                    kwargs={'log': str(experiment.root / 'connector-services.log'), **records,
                            'provider_databases': provider_databases})
                child.start()
        experiment.processes['connector-service'] = child
        for config in providers.values():
            wait_for(lambda target=config['socket']: require_endpoint_ready(target))
        self.ready(providers, review)
        return self

    def provider_configurations(self, state, provider_state, review):
        """The provider table of the connector services, for the input of :meth:`diagnostic_input` (``review``)."""
        return self.service_configurations(state, provider_state)

    def provider_state(self, state):
        """The private state of the provider services of a launch service's chain, which it makes here under
        ``state``, or None. The open chain has none."""
        return None

    def records_launcher(self):
        """The launcher of the records database that the provider services of a launch service's chain keep, or
        None. The open chain has none, so its connector services get no records database."""
        return None

    def ready(self, providers, review):
        """Wait for the further sockets of the chain; the open chain has none."""

    def start_open_secret_store(self, key_class, socket, authority, *, registrar, resolver_uid=None):
        """docs/editions.md decision 4a: the open secret store of a key class."""
        from workspaces.secret_store import secret_store_config, start_secret_store
        experiment = self.experiment
        parent = experiment.state / 'secrets'
        parent.mkdir(mode=0o711, exist_ok=True)
        parent.chmod(0o711)  # Each key class directory below it stays private to its service (0700).
        config = secret_store_config(key_class, root=parent / key_class, socket=socket,
                                     authority=authority,
                                     resolver_uid=self.connector_uid if resolver_uid is None else resolver_uid,
                                     registrar_uid=self.web_uid if registrar and self.web_uid != (
                                         self.connector_uid if resolver_uid is None else resolver_uid) else None)
        child, _ = start_secret_store(config, experiment.custody_uid, experiment.custody_uid)
        experiment.processes[key_class + '-secret-store'] = child
        wait_for(lambda target=socket: require_endpoint_ready(target))

    def service_configurations(self, state, provider_state):
        """The closed provider service configuration for this host chain; ``provider_state`` is the value of
        :meth:`provider_state`."""
        experiment = self.experiment
        providers = self.provider_services(state, provider_state)
        # ADR 0077 step two: every remote MCP connector of every tenant behind
        # one service; its transports come from the catalog per call.
        providers['mcp'] = {'provider': 'mcp', 'socket': self.sockets['service-mcp'],
                            'audit': self.sockets['audit'], 'custody': self.sockets['custody'],
                            'authority': self.sockets['connector-authority'],
                            'quota': {'database': str(state / 'quota-mcp.db'), 'limits': MCP_DAILY_QUOTA},
                            'call_log': str(state / 'connector-calls-mcp.db'),
                            'call_log_export_uid': self.web_uid,
                            'allowed_uid': self.model.account.pw_uid,
                            'endpoints': {'registry': self.sockets['endpoint-registry'],
                                          'registry_uid': self.registry_uid, **self.endpoint_options}}
        if getattr(self, 'open_edition', False):
            # docs/editions.md decision 2b: the open edition has no OAuth provider, so the route proxy
            # serves beside the MCP provider, for MCP servers that need no OAuth.
            providers['mcp']['proxy'] = {'socket': self.sockets['proxy'], 'gateway_uid': 0,
                                         'workers': ROUTE_PROXY_WORKERS}
        providers['mcp'].update(self.mcp_provider_sections())
        # The amendment of ADR 0127: MCP tool writes wait for an inline
        # approval in a private store beside the service's other state.
        approval_root = state / 'mcp-write-approvals'
        approval_root.mkdir(mode=0o700, exist_ok=True)
        experiment.own(approval_root, self.connector_uid)
        providers['mcp']['approvals'] = {'root': str(approval_root), **(
            {'security_audit': dict(experiment.audit_sink)}
            if getattr(experiment, 'audit_sink', None) else {})}
        node, dispatch = getattr(self.model, 'node_sessions', None), getattr(self.model, 'node_dispatch', None)
        if getattr(self, 'open_edition', False) and node is not None and dispatch is not None:
            # The MCP writes of the route proxy bind the run authority of the model's node session
            # and dispatch.
            from copy import deepcopy
            providers['mcp']['approvals'].update(node=deepcopy(node), dispatch=deepcopy(dispatch))
        if self.web_search_enabled:
            providers['web-search'] = {
                'provider': 'web-search', 'socket': self.sockets['service-web-search'],
                'test_uid': self.web_uid,
                'audit': self.sockets['audit'], 'custody': self.sockets['search-custody'],
                'authority': self.sockets['connector-authority'],
                'quota': {'database': str(state / 'web-search-cap.db')},
                'call_log': str(state / 'connector-calls-web-search.db'),
                'call_log_export_uid': self.web_uid,
                'allowed_uid': self.model.account.pw_uid,
                'endpoints': {'registry': self.sockets['endpoint-registry'], 'registry_uid': self.registry_uid}}
            if self.searxng is not None:
                providers['web-search']['searxng'] = dict(self.searxng)
        if self.alerts_uid is not None:
            for config in providers.values():
                config['alerts_uid'] = self.alerts_uid
        return providers

    def provider_services(self, state, provider_state):
        """The provider services of a launch service's chain, before the MCP provider; the open chain has none."""
        return {}

    def alert_sources(self):
        """ADR 0097: the connector sockets the notifier reads, with what each answers."""
        if self.alerts_uid is None:
            return []
        return [{'socket': self.sockets['service-mcp'], 'uid': self.connector_uid,
                 'provider': 'mcp', 'sources': ['reconnects', 'write-approvals']}]

    def start_registry_domain(self, authority, database_descriptors):
        """ADR 0035, ADR 0075: the connector authority and the endpoint registry.

        ADR 0068 amendment 2026-11-01: one registry-uid process serves
        both, each on its own sockets with its own peer checks. Each keeps its entry in
        ``experiment.processes``; the two entries name one process.
        Provider and web callers keep their separate trusted identities.
        """
        experiment = self.experiment
        registry_socket = str(self.sockets['endpoint-registry'])
        config = {**{key: authority[key] for key in ('database_profile_fd',) if key in authority},
                  'socket': registry_socket,
                  # ADR 0092: the content service asks which company skills a subject receives.
                  'caller_uids': sorted({self.connector_uid, self.web_uid, os.getuid(),
                                         *[t['uid'] for r, t in getattr(self.model, 'targets', {}).items() if r == 'content']}),
                  'group': experiment.custody_uid}
        instances = {'connector-authority': authority, 'connector-endpoint-registry': config}
        alert_descriptors = ()
        if self.alert_prepare is not None:
            if self.alerts_uid != self.registry_uid:
                raise ProviderDenied('The registry domain serves the alert notifier under the registry account only.')
            alert, descriptor, self.alert_environment = self.alert_prepare(connectors=self.alert_sources())
            instances['alert-notifier'] = alert
            alert_descriptors = () if descriptor is None else (descriptor,)
        path = experiment.root / 'registry-domain.json'
        private_file(path, json.dumps(instances).encode())
        # ADR 0120: the registry's Django gives a bot's egress access
        # request to the audit sink as a policy-class outcome, so it needs
        # the audit sink socket the web process has; without it the emitter sends nothing
        # (iteration 452, 2026-10-01). The registry runs as an emitter uid.
        # The authority's Django reads the same settings in the same process.
        environment = dict(os.environ)
        audit = getattr(experiment, 'audit_sink', None)
        if audit:
            environment.update(SECURITY_AUDIT_SOCKET=str(audit['socket']), SECURITY_AUDIT_UID=str(audit['uid']))
        # ADR 0134 amendment 2026-10-08: the turn's route note asks the edge whether the
        # routed computer is connected (device.presence), as the web process does.
        # The separate registry peer is admitted only for device.presence.
        publication = experiment.root / 'run/desktop-authority.sock'
        environment['DESKTOP_AUTHORITY_SOCKET'] = str(publication)
        # A followed share's new version goes to the host share store.
        if getattr(experiment, 'share_store', None):
            dezk_env.put(environment, 'DEZK_SHARE_STORE_ROOT', str(experiment.share_store))
        # ADR 0138: an app request's answer names its approval page on the public origin.
        public_origin = getattr(getattr(experiment, 'args', None), 'public_origin', None)
        if public_origin:
            dezk_env.put(environment, 'DEZK_PUBLIC_ORIGIN', public_origin)
        with service_log(experiment.root / 'registry-domain.log') as log:
            process = subprocess.Popen(
                [self.model.python, 'scripts/registry_domain.py', '--config', str(path),
                 '--uid', str(self.registry_uid), '--gid', str(experiment.custody_uid)],
                cwd=self.model.runtime, stdout=log, stderr=log, stdin=subprocess.DEVNULL, env=environment,
                pass_fds=tuple(dict.fromkeys((*database_descriptors, *alert_descriptors))))
        experiment.processes['connector-authority'] = process
        experiment.processes['connector-endpoint-registry'] = process
        if 'alert-notifier' in instances:
            experiment.processes['alert-notifier'] = process
        wait_for(lambda: rpc(self.sockets['lookup'], {'action': 'ping'}))
        wait_for(lambda: require_endpoint_ready(registry_socket))
        if 'alert-notifier' in instances:
            wait_for(lambda: require_endpoint_ready(instances['alert-notifier']['socket']))
        self.registry = registry_client(registry_socket, self.registry_uid)
        self.mcp_endpoints = MCPEndpoints(self.registry, memberships=self.registry.memberships,
                                          catalog=self.registry.catalog, **self.endpoint_options)

    def mcp_offered(self, owner):
        """Per label, the tenant's remote MCP connectors offered to this
        subject now with their offered tools (ADR 0077 step two), or none."""
        if self.mcp_endpoints is None:
            return {}
        return self.mcp_endpoints.catalog_offered(owner['tenant'], owner['subject'])

    @staticmethod
    def _searxng():
        """The install's checked SearXNG entry, or None. A malformed entry offers no SearXNG."""
        from workspaces.web_search_contract import searxng_instance
        try:
            return searxng_instance(os.environ)
        except ValueError as error:
            print(f'Web search: no SearXNG instance is offered. {error}', file=sys.stderr, flush=True)
            return None

    def django_environment(self):
        """The secret store sockets, and the service sockets as call-log readers:
        the service admits the model worker for calls and the control plane's
        uid for the call listing (ADR 0069), after the further call-log sources
        (``call_log_sources``)."""
        sources = {**self.call_log_sources(), 'mcp': self.sockets['service-mcp'],
                   **({'web-search': self.sockets['service-web-search']} if getattr(self, 'web_search_enabled', False) else {})}
        result = {**self.store_environment(),
                  **({'WEB_SEARCH_CUSTODY_SOCKET': self.sockets['search-custody']} if getattr(self, 'web_search_enabled', False) else {}),
                  **({'WEB_SEARCH_SERVICE_SOCKET': self.sockets['service-web-search'],
                      'WEB_SEARCH_SERVICE_UID': str(self.connector_uid)} if getattr(self, 'web_search_enabled', False) else {}),
                  # The control plane offers SearXNG only when the install has an instance.
                  'WEB_SEARCH_SEARXNG_ORIGIN': (self.searxng or {}).get('origin', '')
                      if getattr(self, 'web_search_enabled', False) else '',
                  'CONNECTOR_CALL_LOG_SOCKETS': ','.join(f'{k}={v}' for k, v in sources.items()),
                  'CONNECTOR_CALL_LOG_UIDS': ','.join(f'{k}={self.connector_uid}' for k in sources)}
        return result

    def call_log_sources(self):
        """The further call-log sockets, before the MCP provider; the open chain has none."""
        return {}

    def provider_grants(self, owner):
        """The owner's active grants of a launch service's provider services, before the MCP connectors; the open
        chain has none."""
        return {}

    def grants(self, owner):
        """The owner's active grant per provider (handle and version), providers
        without one absent."""
        found = self.provider_grants(owner)
        # ADR 0077 step two: each offered remote MCP connector, keyed by its
        # label, with the subject's bearer token for it when the registration
        # needs one (a `per-user` connector without a token offers nothing) and
        # the offered tools, so a catalog change ends a held session too.
        for label, offered in self.mcp_offered(owner).items():
            grant = None
            if offered['credential_mode'] == 'per-user':
                grant = rpc(self.sockets['lookup'], {'action': 'grant', 'owner': dict(owner), 'provider': label})
                if grant is None:
                    continue
            elif offered['credential_mode'] != 'none':
                continue  # team credentials are not served in this profile
            found[label] = {'handle': grant['handle'] if grant else None,
                            'grant_version': grant['grant_version'] if grant else None,
                            'mcp': True, 'operations': offered['operations'], 'tools': offered['tools'],
                            'effects': offered['effects'], 'revision': offered['revision']}
        return found

    def grant_signature(self, owner):
        """What a held guest session was declared with: the owner's active grants
        per provider, or None. A change between turns means the session's tool
        table no longer applies and the session must end before the turn."""
        return self.grants(owner) or None

    def guest_web_search(self, binding):
        """ADR 0259: the company search provider of this member's host web tools, or None.
        The web search service asks again per request."""
        if not getattr(self, 'web_search_enabled', False) or self.registry is None:
            return None
        reader = getattr(self.registry, 'web_search', None)
        if not callable(reader):
            return None
        try:
            entry = reader(binding['owner']['tenant'], binding['owner']['subject'])
        except (ProviderDenied, OSError, ValueError):
            return None
        return None if entry is None else {'provider': entry['provider'],
                                           'socket': self.sockets['service-web-search']}

    def native_mcp_labels(self, binding):
        """ADR 0230: the offered MCP labels of a turn: a registration on one of the
        chain's native routes (a direct-host one, which the host calls, `host_mcp_labels`), with a
        per-user or no credential."""
        offered = self.mcp_offered(binding['owner'])
        grants = self.grants(binding['owner'])
        routes = getattr(self, 'native_routes', ('direct_host',))
        return sorted(label for label, entry in offered.items()
                      if entry.get('route') in routes and label in grants
                      and entry['credential_mode'] in ('per-user', 'none'))

    def host_mcp_labels(self, binding):
        """ADR 0263: the labels a turn calls from the host: the direct-host ones. Another route's relay runs
        in the member's computer (slice 4)."""
        offered = self.mcp_offered(binding['owner'])
        return sorted(label for label in self.native_mcp_labels(binding) if offered[label].get('route') == 'direct_host')

    def proxy_sources(self):
        """The host's proxy source reader of a launch service's chain (``model.host_proxy_sources``), or None; the
        open chain has none."""
        return None

    def worker_configuration(self, binding):
        """The closed connector tool configurations for one dispatch — one per
        provider the owner holds a grant for — or None without any."""
        entries = [self.tool_entry(key, grant, binding) for key, grant in self.grants(binding['owner']).items()]
        return entries or None

    def tool_entry(self, key, grant, binding):
        """The tool configuration of one grant: an MCP connector's here; a launch service's chain adds the grants
        of its provider services (``provider_grants``) and their tool configurations."""
        if not grant.get('mcp'):
            raise ProviderDenied('Connector provider is unavailable.')
        return {'enabled': True, 'provider': 'mcp', 'label': grant.get('provider', key),
                'socket': self.sockets['service-mcp'],
                'owner': dict(binding['owner']), 'generation': binding['generation'], 'run': binding['run'],
                'grant_handle': grant['handle'], 'grant_version': grant['grant_version'],
                'tools': list(grant['tools']), 'effects': dict(grant['effects'])}
