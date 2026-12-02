"""The fixed root-selected browser execution leaf profile; no enrollment or profile activation.

A subclass of :class:`LeafLauncher` gives the factory and the records of another member, and calls :func:`_configured`
with its class."""
from contextlib import contextmanager, ExitStack
import os

from workspaces.alert_selection import actor, sha
from workspaces.operator_records import canonical, digest
from workspaces.browser_execution_database import BrowserConnectionFactory
from workspaces.browser_execution_records import PostgreSQLBrowserBackend
from workspaces.firecracker import ProviderDenied
from workspaces.network_observation_selection import absolute_syntax
from workspaces.runtime_postgresql_profile import (
    read_root_record, protect_service_profile, service_profile_binding,
)
from workspaces.boot_identity import same_binding

REFUSAL = 'Exact current leaf database selection required.'


class LeafLauncher:
    """Finite browser adapter over the existing checked family factories."""
    def __init__(self, selection, *, service_uid):
        self.selection, self.uid = selection, service_uid

    def open_factory(self, descriptor, capability):
        return BrowserConnectionFactory(capability, expected_uid=self.uid)

    def open_records(self, factory):
        p = factory.profile
        return PostgreSQLBrowserBackend(factory, database_identity=p.database_identity,
            store=p.store, runtime_role=p.user, epoch=p.epoch)

    def check_records(self, records):
        with records.transaction(readonly=True):
            pass

    @contextmanager
    def exec_configuration(self):
        with ExitStack() as closing:
            try:
                if os.geteuid() != 0:
                    raise ValueError
                value = self.selection
                path = absolute_syntax(value['runtime_profile'])
                if path.resolve(strict=True) != path:
                    raise ValueError
                descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
                closing.callback(os.close, descriptor)
                capability = dict(profile_fd=descriptor, profile_sha256=value['profile_sha256'])
                protect_service_profile(capability)
                factory = self.open_factory(descriptor, capability)
                closing.callback(factory.close)
                if not same_binding(service_profile_binding(factory), value['binding']):
                    raise ValueError
                records = self.open_records(factory)
                try:
                    self.check_records(records)
                finally:
                    records.close()
            except (OSError, ValueError, TypeError, KeyError, ProviderDenied):
                raise ProviderDenied(REFUSAL) from None
            # Preserve caller body exceptions and run every registered close.
            yield capability


def _configured(state, service, *, service_uid, required, launcher=LeafLauncher):
    try:
        if (os.geteuid() != 0 or type(service_uid) is not int or not 0 <= service_uid < 2**31
                or type(required) is not bool or service == 'browser-execution' and service_uid != 0):
            raise ValueError
        state = absolute_syntax(str(state))
        pin = state / 'pins' / (service + '-database.json')
        marker = state / (service + '.postgresql-required.json')
        present = os.path.lexists(pin), os.path.lexists(marker)
        if present == (False, False) and not required:
            return None
        if present != (True, True):
            raise ValueError
        value = read_root_record(pin)
        fields = {'schema', 'service', 'runtime_profile', 'profile_sha256', 'binding', 'operator', 'service_uid'}
        if (type(value) is not dict or set(value) != fields or type(value['schema']) is not int
                or value['schema'] != 1 or value['service'] != service
                or type(value['service_uid']) is not int or value['service_uid'] != service_uid):
            raise ValueError
        actor(value['operator']); sha(value['profile_sha256'])
        absolute_syntax(value['runtime_profile'])
        if canonical(read_root_record(marker)) != canonical(dict(schema=1, service=service, launch_sha256=digest(value))):
            raise ValueError
        return launcher(value, service_uid=service_uid)
    except (OSError, ValueError, TypeError, KeyError, ProviderDenied):
        raise ProviderDenied(REFUSAL) from None


def configured_browser_launcher(state, *, service_uid, required=False):
    return _configured(state, 'browser-execution', service_uid=service_uid, required=required)
