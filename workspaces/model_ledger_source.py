"""Cooperating model source exclusion; independent writer census is still required."""
import os
from pathlib import Path

from .alert_source import AlertSourceGuard, private as private
from .errors import ProviderDenied

REFUSAL = 'Model ledger source unavailable, selected or in transition.'


def prepared_path(path):
    return Path(str(path) + '.model-transfer-prepared.json')


class ModelLedgerSourceGuard:
    """Use the shared private-file lock primitive without alert service authority."""
    def __init__(self, path, *, service_uid=None, exclusive=False, allow_selected=False, allow_prepared=False, require_existing_lock=False):
        self.guard = None
        try:
            if (type(allow_prepared) is not bool or allow_prepared
                    and (exclusive is not True or allow_selected is not True)):
                raise ValueError
            self.guard = AlertSourceGuard(path,service_uid=service_uid,exclusive=exclusive,allow_selected=allow_selected,require_existing_lock=require_existing_lock)
            self.path, self.uid = self.guard.path, self.guard.uid
            if (os.path.lexists(prepared_path(self.path)) and not allow_prepared
                    or allow_prepared and os.path.lexists(str(self.path) + '.postgresql-selected.json')):
                raise ValueError
        except (OSError, ValueError, TypeError, ProviderDenied):
            self.close()
            raise ProviderDenied(REFUSAL) from None

    def close(self):
        if self.guard is not None:
            self.guard.close()
            self.guard = None
    def __enter__(self): return self
    def __exit__(self,*_): self.close()
    def __del__(self): self.close()
