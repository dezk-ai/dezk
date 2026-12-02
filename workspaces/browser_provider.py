"""Accepted ADR 0018 synthetic browser provider; no public network routes."""

from pathlib import Path
import time

from .service_rpc import rpc
from .encrypted_disks import EncryptedJailerBackend
from .firecracker import ProviderDenied
from . import browser_network


class BrowserBackend(EncryptedJailerBackend):
    # This class inherits the diagnostic JailerBackend pin and adds none; DesktopBackend sets its own.

    def __init__(self, root, artifacts, keys, audit_socket, mandatory_routes=(),
                 *, route_authority=(browser_network.FIXTURE_ROUTE,),
                 disk_root=None, require_disk_writeback_isolation=False,
                 hostname_egress=None):
        super().__init__(root, artifacts, keys, disk_root=disk_root,
                         require_disk_writeback_isolation=require_disk_writeback_isolation)
        (self.root.parent / 'run').mkdir(mode=0o711, exist_ok=True)
        self.audit_socket = str(audit_socket)
        self.mandatory_routes = browser_network.mandatory_routes_checked(mandatory_routes)
        self.route_authority = browser_network.route_authority_checked(route_authority)
        self.guardians = {}
        self.hostname_egress = hostname_egress

    def fixture_log(self, state):
        return self.jail(state).parent / 'fixture.jsonl'

    def jail_resources_absent(self, state):
        namespace = Path('/run/netns') / browser_network.namespace(state)
        guard = self.guard_socket(state)
        return (super().jail_resources_absent(state)
                and not namespace.exists() and not namespace.is_symlink()
                and not guard.exists() and not guard.is_symlink())

    def guard_socket(self, state):
        directory = self.root.parent / 'run'
        directory.mkdir(mode=0o711, exist_ok=True)
        return directory / f"guard-{state['uid']}-{state['generation']}.sock"

    def configure(self, state, config):
        from .browser_download_capacity_contract import add_budget_argument
        add_budget_argument(state, config)
        config['machine-config'] = {'vcpu_count': 2, 'mem_size_mib': 1024, 'smt': False}
        config['network-interfaces'] = [{'iface_id': 'eth0', 'host_dev_name': 'tap0',
                                         'guest_mac': '06:00:ac:10:00:02'}]
        config['vsock'] = {'guest_cid': 3, 'uds_path': '/browser.vsock'}

    def launch_prefix(self, state):
        return []

    def jailer_arguments(self, state):
        return ['--netns', '/run/netns/' + browser_network.namespace(state)]

    def resource_limits(self):
        return {'memory.max': str(1536 * 1024 * 1024), 'memory.swap.max': '0',
                'pids.max': '128', 'cpu.max': '200000 100000'}

    def start(self, state):
        self.jail(state).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fixture = Path(__file__).resolve().parents[1] / 'scripts/browser_fixture_site.py'
        browser_network.create_network(
            state,
            self.fixture_log(state),
            fixture,
            fixture_dns=getattr(self, 'hostname_egress', None) is None,
        )
        if getattr(self, 'hostname_egress', None) is not None:
            self.hostname_egress.start(state)
        super().start(state)
        self.wait_console(state, 'BROWSER_RELAY_READY', timeout=30)
        process = browser_network.start_guardian(state, self.root, self.audit_socket, self.guard_socket(state),
                                                  mandatory_routes=self.mandatory_routes,
                                                  route_authority=self.route_authority,
                                                  hostname_egress_config=(
                                                      self.hostname_egress.guardian_configuration(state)
                                                      if getattr(self, 'hostname_egress', None) is not None
                                                      else None))
        self.guardians[self.jail_id(state)] = process

    @staticmethod
    def guardian_gone(exc):
        return (getattr(exc, 'rpc_phase', None) == 'connect'
                and getattr(exc, 'rpc_error_class', None) == 'ConnectionRefusedError')

    def fence(self, state):
        path = self.guard_socket(state)
        errors = []
        if path.exists():
            try:
                rpc(path, {'action': 'retire'})
            except ProviderDenied:
                pass  # Always perform independent host fencing below.
        operations = []
        if getattr(self, 'hostname_egress', None) is not None:
            operations.append(lambda: self.hostname_egress.fence(state))
        operations.extend((lambda: super(BrowserBackend, self).fence(state),
                           lambda: browser_network.cleanup_network(state)))
        for operation in operations:
            try:
                operation()
            except Exception as exc:
                errors.append(exc)
        process = self.guardians.pop(self.jail_id(state), None)
        if process:
            process.terminate()
            process.join(timeout=5)
            if process.is_alive():
                process.kill()
                process.join(timeout=5)
            if process.is_alive():
                errors.append(ProviderDenied('Guardian termination unconfirmed.'))
            else:
                path.unlink(missing_ok=True)
        elif path.exists():
            # A replacement controller has no parent-owned Process handle.
            # The authenticated retirement request makes the guardian exit and
            # remove its own socket; never unlink an unconfirmed live channel.
            # Its first request can race independent resource teardown. Retry
            # retirement after our fencing pass before waiting for channel exit.
            # A guardian that died with a crashed controller (ADR 0043) leaves
            # its socket behind with nobody listening: the connection is
            # refused, which no live guardian can produce, and the independent
            # fencing above has already confirmed the generation's processes,
            # network and storage are gone. Only then is the dead socket removed.
            try:
                rpc(path, {'action': 'retire'})
            except ProviderDenied as exc:
                if not errors and self.guardian_gone(exc):
                    path.unlink(missing_ok=True)
            deadline = time.monotonic() + 5
            while path.exists() and time.monotonic() < deadline:
                time.sleep(.05)
            if path.exists():
                errors.append(ProviderDenied('Guardian retirement unconfirmed.'))
        if errors:
            raise ProviderDenied('Browser generation cleanup failed.') from errors[0]
