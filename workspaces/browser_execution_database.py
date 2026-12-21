"""Protected browser-only credential capability; no live profile activation."""
from dataclasses import dataclass
from .runtime_postgresql_profile import (
    ServiceDatabaseProfile, ServiceProfilePolicy, read_service_profile,
    BoundedServiceConnectionFactory, protect_service_profile,
)
from .browser_execution_records import (
    BrowserExecutionRecords,
    PostgreSQLBrowserBackend,
    UnifiedBrowserBackend,
    _browser_execution_is_unified,
)
from .browser_execution_schema import REFUSAL
from .errors import ProviderDenied

FIELDS = frozenset({'schema','service','database','user','password','host','port','sslrootcert',
                    'database_identity','store','epoch','budget_directory','schema_version'})


@dataclass(frozen=True)
class BrowserDatabaseProfile(ServiceDatabaseProfile):
    schema_version: int = 1


POLICY = ServiceProfilePolicy('browser-execution', FIELDS, BrowserDatabaseProfile, REFUSAL,
    lambda value, uid: type(value['schema_version']) is int and value['schema_version'] == 1)


def read_browser_profile(descriptor, *, expected_uid):
    return read_service_profile(descriptor, POLICY, expected_uid=expected_uid)


class BrowserConnectionFactory(BoundedServiceConnectionFactory):
    def __init__(self, configuration, *, expected_uid):
        try:
            descriptor = protect_service_profile(configuration)
            profile = read_browser_profile(descriptor, expected_uid=expected_uid)
        except (ValueError, OSError, TypeError):
            raise ProviderDenied(REFUSAL) from None
        super().__init__(profile, expected_uid=expected_uid,
            application_name='agent-platform-browser-execution', refusal=REFUSAL)
        self._unified = None

    def open_backend(self):
        p = self.profile
        if self._unified is None:
            self._unified = _browser_execution_is_unified(self)
        backend = UnifiedBrowserBackend if self._unified else PostgreSQLBrowserBackend
        return backend(self, database_identity=p.database_identity, store=p.store,
            runtime_role=p.user, epoch=p.epoch)

    def open_namespace(self, binding, *, enroll=False):
        records = BrowserExecutionRecords(self.open_backend(), binding)
        try:
            if enroll:
                records.enroll()
            else:
                with records.operation():
                    pass
            return records
        except BaseException:
            records.close()
            raise
