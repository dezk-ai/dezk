"""One checked record operation per public content store call."""
import functools
from .firecracker import ProviderDenied


class RefusedAfterCommit:
    """Keep an expired call terminal before returning its existing refusal."""
    def __init__(self, error):
        self.error = error


def stored_operation(*, readonly=False, label="Content", tenant=None):
    """Keep owner checks and state changes in one complete record operation.
    ``tenant(args, kwargs)`` names the one tenant whose rows a write changes (ADR 0276)."""
    def decorate(method):
        @functools.wraps(method)
        def operation(self, *args, **kwargs):
            read = readonly(args, kwargs) if callable(readonly) else readonly
            scope = {} if tenant is None or read else {'tenant': tenant(args, kwargs)}
            with self.lock:
                if self._records_active:
                    if self._records_readonly and not read:
                        raise ProviderDenied(label + ' mutation requires a write operation.')
                    # ADR 0276: a write inside one tenant's operation writes only that tenant's rows.
                    if not read and getattr(self, '_records_tenant', None) not in (None, scope.get('tenant')):
                        raise ProviderDenied(label + ' mutation requires the tenant of its operation.')
                    result = method(self, *args, **kwargs)
                    if isinstance(result, RefusedAfterCommit):
                        raise RuntimeError('A deferred refusal requires the root operation.')
                    return result
                with self.records.operation(readonly=read, **scope):
                    self._records_active, self._records_readonly = True, read
                    self._records_tenant = scope.get('tenant')
                    try:
                        result = method(self, *args, **kwargs)
                    finally:
                        self._records_active, self._records_tenant = False, None
                if not read and hasattr(self, 'write_mark'):
                    # Decision D: a committed write of this store. A reader that kept a value of
                    # the store under an earlier mark reads it again.
                    self.write_mark += 1
                if isinstance(result, RefusedAfterCommit):
                    raise result.error
                return result
        return operation
    return decorate
