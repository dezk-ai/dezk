"""Shared desktop adapter and private runtime installation for local worlds.

This module performs no qualification probes and grants no authority itself.
"""
from pathlib import Path
import shutil
import time
from uuid import UUID, uuid4
from workspaces.service_rpc import rpc
from workspaces.firecracker import LocalWorkspaceStore, Owner, ProviderDenied


def launch_records():
    """The record composer of the launch events: None in an open tree, whose sink (NullAudit) takes the outcome
    fields and records nothing; otherwise the named part ``launch_event_records``, which this call resolves, and
    refuses (``EditionRefused``) when the part is missing. The tree decides, not the environment. A launcher calls
    this before any effect (the start, the gateway, the preparation), so that a missing part refuses before a
    consumer starts, a survivor is killed or an attachment answers."""
    from workspaces.edition import COMMERCIAL, EditionRefused, open_tree
    if open_tree():
        return None
    from workspaces.extensions import provided
    records = provided('launch_event_records', {'DEZK_EDITION': COMMERCIAL})
    # A commercial tree also refuses a part without a callable ``launch_record``, so a missing composer never reads
    # as the open tree.
    if not callable(getattr(records, 'launch_record', None)):
        raise EditionRefused('The launch record part is malformed.')
    return records


def launch_record(kind, fields, records=None):
    """The audit record of the launch event ``kind`` from its outcome ``fields``:
    the fields in an open tree, and the record that the commercial part composes in a commercial tree. ``records``
    is the composer that :func:`launch_records` resolved before the effects; without it this call resolves it.
    The caller names the kind of its event and gives the fields to the audit sink before the effect. This call
    composes no authority."""
    from workspaces.edition import open_tree
    if open_tree():
        return dict(fields)
    # The tree decides, not the composer: a commercial tree never sends the bare fields.
    return (launch_records() if records is None else records).launch_record(kind, fields)


class GatewayBackend:
    """Attach prepared guests with optional admitted desktop preparation.

    The trusted controller provisions and boots each guest before starting this
    gateway adapter. Chat composition may opt into prepare_desktop only after
    durable admission. Placement comes from the authenticated journal.
    Every computer is on this host. docs/editions.md: an extension can add the mixins of its own computers
    (``workspaces.computer_host.host_class``, role ``desktop_adapter``); this document does not cover them.
    """

    def __new__(cls, *args, **kwargs):
        from workspaces.computer_host import host_class
        return object.__new__(host_class(cls, 'desktop_adapter') if cls is GatewayBackend else cls)

    def __init__(self, provider_root, artifacts, keys, audit_socket, *,
                 disk_root=None, require_disk_writeback_isolation=False, **store_options):
        # ``keys``: the disk keys of the computers that the start gives (the ``adapter_keys`` of its computers).
        from workspaces.desktop_provider import DesktopBackend
        if store_options:
            # docs/editions.md: the further options of the store come from a launch service (part
            # ``store_options``), which checks them; an edition with none refuses them.
            from workspaces.extensions import require_launch_part
            store_options = require_launch_part('store_options')(**store_options)
        # Note: the record composer is resolved before the gateway answers anything.
        self.launch_composer = launch_records()
        self.backend = DesktopBackend(
            Path(provider_root), Path(artifacts), keys, audit_socket,
            disk_root=disk_root,
            require_disk_writeback_isolation=require_disk_writeback_isolation)
        from workspaces.firecracker import open_store
        self.store = open_store(self.backend.root, self.backend, **store_options)
        self.audit_socket = str(audit_socket)

    def prepare_bound(self, binding, claim):
        return self.prepare_desktop(claim, binding=binding)

    def check_root(self):
        """Refuse a computer root that a part of another edition owns (``LocalWorkspaceStore``)."""
        if isinstance(self.store, LocalWorkspaceStore):
            self.store._managed_lifecycle()

    @staticmethod
    def owner(binding):
        fields = binding['owner']
        if set(fields) != {'tenant', 'subject', 'workspace'}:
            raise ProviderDenied('Invalid published desktop owner.')
        return Owner(*(UUID(fields[key]) for key in ('tenant', 'subject', 'workspace')))

    def admission_generation(self, owner):
        self.check_root()
        return self.admitted_generation(self.store.inspect(self.owner({'owner': owner})))

    @staticmethod
    def admitted_generation(state):
        """The generation that admission binds to, from the journal ``state``."""
        if state['state'] == 'stopped':
            return state.get('last_fenced_generation', 0)
        if state['state'] != 'running':
            raise ProviderDenied('Admission requires a running prepared workspace.')
        return state['generation']

    def first_desktop_boot(self, binding):
        self.check_root()
        owner = self.owner(binding)
        state = self.store.inspect(owner)
        if state['state'] != 'stopped' or state['generation'] != 0:
            raise ProviderDenied('First desktop boot requires a never-used workspace.')
        from demo_boot import boot_initial_desktop
        boot_initial_desktop(self.store, owner)

    def admission_fenced(self, proof):
        if proof['kind'] != 'desktop':
            return False  # Bot channel retirement needs its own host adapter.
        self.check_root()
        state = self.store.inspect(self.owner(proof))
        if state['state'] == 'running' and state['generation'] == proof['generation']:
            try:
                return rpc(self.backend.guard_socket(state), {
                    'action': 'channel_status', 'slot': proof['slot'],
                    'generation': proof['generation'], 'kind': proof['kind']})
            except ProviderDenied:
                return False
        return state['state'] == 'stopped' and self.backend.retirement_confirmed(state, proof['generation'])

    def coexisting_bot(self, claim):
        hosts = getattr(self, 'chat_hosts', {})
        host = hosts.get(claim.get('owner', {}).get('workspace'))
        return host is not None and host.coexisting_bot(claim) is True

    def preparation_fenced(self, proof):
        # Preparation may advance generation while the new guest runs. This
        # proof is only for the old generation, never admission retirement.
        state = self.store.inspect(self.owner(proof))
        return self.backend.retirement_confirmed(state, proof['generation'])

    def end_bot_session(self, state):
        """ADR 0041: a desktop request ends a held bot session, then reports the
        same not-ready denial as a retiring lease so the page retries; the
        attachment ticket is too short to wait through retirement and boot here."""
        hosts = getattr(self, 'chat_hosts', None)
        host = (hosts or {}).get(state.get('owner', {}).get('workspace')) if hosts else getattr(self, 'chat_host', None)
        if state.get('boot_mode') != 'automated' or host is None:
            raise ProviderDenied('Interactive desktop requires a desktop generation.')
        host.end_session('desktop-request', generation=state['generation'])
        raise ProviderDenied('Prepared desktop authority is not ready.')

    def prepare_desktop(self, claim, *, binding=None):
        owner = self.owner(claim)
        state = self.store.inspect(owner)
        self.check_root()
        return self.prepare_local(owner, state, claim)

    def prepare_local(self, owner, state, claim):
        """The desktop generation of the computer of ``owner`` from its journal ``state`` (``prepare_desktop``)."""
        if state['state'] == 'running':
            if state.get('boot_mode', 'desktop') != 'desktop':
                self.end_bot_session(state)
            return state['generation']
        if state['state'] != 'stopped':
            raise ProviderDenied('Workspace recovery is required before desktop preparation.')
        self.wait_prepared(owner, state)
        event = rpc(self.audit_socket, {'action': 'reserve', 'metadata': launch_record('desktop-preparation', {
            'owner': owner.fields(), 'slot': claim['slot'], 'previous_generation': claim['generation']}, getattr(self, 'launch_composer', None))})
        # A lost boot or audit reply leaves this reservation unresolved.
        # The gateway's independently reserved teardown still fences it.
        state = self.store.boot(owner, uuid4(), state['generation'])
        rpc(self.audit_socket, {'action': 'annotate', 'event': event,
            'metadata': {'observed': 'running', 'generation': state['generation']}})
        rpc(self.audit_socket, {'action': 'finish', 'event': event, 'outcome': 'created'})
        return state['generation']

    def wait_prepared(self, owner, state, *, timeout=12):
        """Check the owner's desktop enrollment before the boot journal changes.

        An internal issue removed prepared supervisors, so nothing is waited for. A node
        boot reads current authority itself; this check refuses an enrollment
        that does not serve the owner before any journal mutation. ``timeout``
        stays for the callers' shape.
        """
        from workspaces.desktop_provider import renewal_configuration
        renewal_configuration(self.backend.root, owner.fields())

    def abort_desktop(self, claim):
        self.check_root()
        owner = self.owner(claim)
        state = self.store.inspect(owner)
        if state['state'] != 'stopped':
            self.store.stop(owner, state['generation'])

    def recover_desktop(self, claim):
        owner = self.owner(claim)
        state = self.store.inspect(owner)
        self.check_root()
        return self.recover_local(owner, state, claim)

    def recover_local(self, owner, state, claim):
        """Recover the desktop generation of ``claim`` from its journal ``state`` (``recover_desktop``)."""
        if state['state'] == 'stopped':
            return  # Retirement still requires the independent resource proof.
        if state['generation'] != claim['generation'] or self.backend.running(state):
            raise ProviderDenied('Original desktop generation is still active or conflicts.')
        # The independent guardian may have emptied the cgroup without updating
        # the controller's journal. Finish cleanup of this exact reserved slot.
        self.store.stop(owner, state['generation'])

    def open(self, binding):
        state = self.store.inspect(self.owner(binding))
        self.check_running(binding, state)
        if (state['state'] != 'running'
                or state.get('boot_mode', 'desktop') != 'desktop'
                or time.time() >= binding['deadline']):
            raise ProviderDenied('A current prebooted desktop generation is required.')
        if rpc(self.backend.guard_socket(state), {'action': 'ping'}).get('opened'):
            raise ProviderDenied('The current workspace window is busy.')
        remaining = max(0, binding['deadline'] - time.time())
        # The guardian serializes admission. A lost or denied reply does not
        # establish ownership of a window; never fence an existing dispatch in
        # response. The independent deadline handles an uncertain grant.
        status = rpc(self.backend.guard_socket(state), {'action': 'open', 'mode': 'user-interactive',
                                                     'deadline': time.monotonic() + remaining})
        result = {'owner': state['owner'], 'generation': state['generation'],
                'window': status['window'], 'deadline': min(status['deadline'], time.monotonic() + remaining),
                'vsock_path': str(self.backend.jail(state) / 'browser.vsock')}
        if status.get('consumer') is not None:
            result['consumer'] = status['consumer']
        return result

    def check_running(self, binding, state):
        """Check the root before a window opens on the running generation ``state``."""
        self.check_root()

    def current(self, placement, binding):
        try:
            state = self.store.inspect(self.owner(binding))
            if (state['state'] != 'running' or state['owner'] != placement['owner']
                    or state['generation'] != placement['generation']
                    or time.time() >= binding['deadline'] or time.monotonic() >= placement['deadline']):
                return False
            status = rpc(self.backend.guard_socket(state), {'action': 'status'})
            return status.get('active') is True and status['window'] == placement['window']
        except (ProviderDenied, OSError, ValueError, KeyError):
            return False

    def close(self, placement):
        owner = self.owner(placement)
        self.check_root()
        return self.close_local(owner, placement)

    def close_local(self, owner, placement):
        """Stop the desktop generation of ``placement`` (``close``)."""
        state = self.store.inspect(owner)
        if state['generation'] != placement['generation']:
            return self.backend.retirement_confirmed(state, placement['generation'])
        stopped = self.store.stop(owner, state['generation'])
        return stopped['state'] == 'stopped' and not self.backend.running(state)

    def close_channel(self, placement, claim):
        if (claim.get('kind') != 'desktop' or claim.get('owner') != placement.get('owner')
                or claim.get('generation') != placement.get('generation')):
            raise ProviderDenied('Desktop channel retirement conflicts.')
        result = self.close_window(placement, claim)
        expected = {**{key: claim[key] for key in ('owner', 'generation', 'slot', 'kind')},
                    'scope': 'channel', 'fenced': True}
        if result != expected:
            raise ProviderDenied('Desktop channel retirement unconfirmed.')
        return expected

    def close_window(self, placement, claim):
        """The guardian's answer to the close of the channel ``claim`` of the window of ``placement``."""
        state = self.store.inspect(self.owner(placement))
        return rpc(self.backend.guard_socket(state), {
            'action': 'close_window', 'window': placement['window'],
            'generation': placement['generation'], 'slot': claim['slot'],
            'kind': claim['kind']})

    def reserve(self, binding):
        self.check_root()
        owner = self.owner(binding)
        state = self.store.inspect(owner)
        self.reserve_state(owner, state)
        return self.reserve_events(binding)

    def reserve_state(self, owner, state):
        """End a held agent session, and check readiness of a stopped computer, before a desktop reservation."""
        if state['state'] == 'running' and state.get('boot_mode', 'desktop') != 'desktop':
            self.end_bot_session(state)
        if state['state'] == 'stopped':
            # Check readiness before holding a dispatch transaction or reserving
            # effects. The browser can retry while the old lease retires.
            self.wait_prepared(owner, state, timeout=0)

    def reserve_events(self, binding):
        """The admission and termination audit reservations of a desktop attachment."""
        fields = {'owner': binding['owner'], 'login_epoch': binding['epoch'],
                  'policy_revisions': binding['policy_revisions'], 'request': str(uuid4()),
                  **({'node_revision': binding['node_revision']} if 'node_revision' in binding else {})}
        admission = rpc(self.audit_socket, {'action': 'reserve', 'metadata': launch_record(
            'desktop-attachment', {**fields, 'stage': 'admission'}, getattr(self, 'launch_composer', None))})
        try:
            termination = rpc(self.audit_socket, {'action': 'reserve', 'metadata': launch_record(
                'desktop-attachment', {**fields, 'stage': 'termination'}, getattr(self, 'launch_composer', None))})
        except BaseException:
            rpc(self.audit_socket, {'action': 'finish', 'event': admission, 'outcome': 'denied'})
            raise
        return {'admission': admission, 'termination': termination}

    def finish(self, reservation, stage, placement, confirmed):
        stage = {'admitted': 'admission', 'terminated': 'termination'}.get(stage, stage)
        event = reservation[stage]
        metadata = {'observed': 'confirmed' if confirmed else 'uncertain'}
        if placement:
            metadata.update({'owner': placement['owner'], 'generation': placement['generation'],
                             'window': placement['window']})
        rpc(self.audit_socket, {'action': 'annotate', 'event': event, 'metadata': metadata})
        rpc(self.audit_socket, {'action': 'finish', 'event': event, 'outcome': 'created' if confirmed else 'denied'})

    def reserve_renewal(self, binding, grant):
        return rpc(self.audit_socket, {'action': 'reserve', 'metadata': launch_record('desktop-renewal', {
            'owner': binding['owner'], 'attachment': grant['attachment'], 'window': grant['window'],
            'generation': grant['generation'], 'sequence': grant['sequence'],
            'expires_at': grant['expires_at'], 'eligibility_revision': grant['eligibility_revision']}, getattr(self, 'launch_composer', None))})

    def finish_renewal(self, event, grant, confirmed):
        rpc(self.audit_socket, {'action': 'annotate', 'event': event,
                               'metadata': {'observed': 'confirmed' if confirmed else 'uncertain'}})
        rpc(self.audit_socket, {'action': 'finish', 'event': event,
                               'outcome': 'created' if confirmed else 'denied'})

    def renew_node_desktop(self, placement, payload):
        state = self.store.inspect(self.owner(placement))
        if (state['state'] != 'running' or state['owner'] != placement['owner']
                or state['generation'] != placement['generation']):
            raise ProviderDenied('Desktop generation changed.')
        return rpc(self.backend.guard_socket(state), {'action': 'node_desktop_renew', **payload})


def _python_environment(path):
    if not path or not Path(path).is_absolute():
        raise ProviderDenied('Python environment path is unavailable.')
    return Path(path)


def prepare_runtime(experiment, *, source_venv=None, content_venv=None):
    """Readable code/binaries only; never relax access to the operator's home.

    ``content_venv`` is the content service's own environment (ADR 0279), copied
    to ``.venv-content``; without it the content service uses ``.venv``."""
    source_venv = Path('.venv') if source_venv is None else _python_environment(source_venv)
    selected = [(source_venv, '.venv')]
    if content_venv is not None:
        selected.append((_python_environment(content_venv), '.venv-content'))
    for venv, _ in selected:
        if venv.is_symlink() or not (venv / 'bin/python').is_file():
            raise ProviderDenied('Python environment is unavailable.')
    runtime = experiment.root / 'runtime'
    runtime.mkdir(mode=0o755)
    runtime.chmod(0o755)
    # docs/editions.md: every top-level Python package of the release, so a commercial release also stages its
    # own package; the open tree has none. Plus the script and guest trees.
    packages = sorted(path.name for path in Path('.').iterdir()
                      if path.is_dir() and not path.is_symlink() and (path / '__init__.py').is_file())
    for name in dict.fromkeys((*packages, 'scripts', 'guest')):
        shutil.copytree(Path(name), runtime / name, symlinks=True,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    for venv, name in selected:
        shutil.copytree(venv, runtime / name, symlinks=True,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    # docs/editions.md: pyproject.toml carries the dezk.* entry-point table (workspaces.plugins._declared). The content
    # environment (.venv-content) installs no application wheel, so without the table its process finds no plugin.
    # The open tree's table declares none, so a Community runtime still runs the open edition.
    for name in ('manage.py', 'pyproject.toml'):
        shutil.copyfile(name, runtime / name)
        (runtime / name).chmod(0o644)
    # ADR 0224: the page compiler that the model worker runs from this tree, as the
    # frontend build staged it. Without it, file.show refuses pages as unavailable.
    compiler = Path('.artifacts/page-compiler')
    if compiler.is_dir() and not compiler.is_symlink():
        staged = runtime / '.artifacts' / 'page-compiler'
        shutil.copytree(compiler, staged, symlinks=True)
        for path in (runtime / '.artifacts', staged, *staged.rglob('*')):
            # chmod follows a link, so a copied link keeps its mode and its target is never changed.
            if not path.is_symlink():
                path.chmod(0o755 if path.is_dir() or path == staged / 'tsc' / 'tsc' else 0o644)
    from control_plane.web_extensions import folders
    from control_plane.web_templates import publish_templates
    # docs/editions.md: the release also holds the template and static folders of the web registry.
    template_folders, static_folders = folders()
    publish_templates(Path('tenancy/templates'), experiment.root / 'web-templates',
                      static_source=Path('tenancy/static'), template_folders=template_folders,
                      static_folders=static_folders)
