"""Retained launch candidates, never live PostgreSQL admission or repair."""
from .boot_identity import same_binding
import fcntl
import os
from pathlib import Path
import stat

from .alert_selection import profile_binding, read_private
from .operator_records import canonical, digest, identifier, read_record
from .admission_owner import owner_checked
from .model_allocation_reuse_contract import RetainedModelLaunchCandidate
from .model_ledger_database import read_model_ledger_profile
from .model_ledger_launch import (MODEL_ATTEMPT_LIMIT, MODEL_ATTEMPT_TOKEN_BUDGET,
                                checked_request, failure, root_directory)
from .model_ledger_source import ModelLedgerSourceGuard, prepared_path, private
from .model_ledger_namespace import namespace_for_run
from .network_observation_selection import absolute_syntax


class CheckedRetainedModelAllocation:
    def __init__(self, *, allocation_root, service_uid):
        self.allocation_root = absolute_syntax(str(allocation_root))
        self.uid = service_uid

    def checked_candidate(self, *, root, binding, profile_fd):
        with failure():
            if os.geteuid() != 0:
                raise ValueError
            owner, run = binding['owner'], binding['run']
            owner_checked(owner)
            identifier(run)
            root = absolute_syntax(str(root))
            source = root / 'runs' / run / 'model.db'
            marker = Path(str(source) + '.postgresql-selected.json')
            # A fenced source is never a normal new attachment, even when its
            # data and selection paths are absent. Do not invoke a creating guard.
            if (os.path.lexists(str(source) + '.recovery-pending.json')
                    or os.path.lexists(prepared_path(source))):
                raise ValueError
            if not os.path.lexists(source) and not os.path.lexists(marker):
                return None
            for directory in (root, source.parent.parent, source.parent):
                private(directory, self.uid, directory=True)
            with ModelLedgerSourceGuard(source, service_uid=self.uid, exclusive=True,
                                        allow_selected=True, require_existing_lock=True):
                profile = read_model_ledger_profile(profile_fd, expected_uid=self.uid)
                current = profile_binding(profile, self.uid)
                namespace = namespace_for_run(profile.store, owner, run)
                directory = root_directory(root_directory(self.allocation_root) / namespace)
                descriptor = os.open(directory / 'allocation.lock',
                                     os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
                try:
                    self._allocation_lock(descriptor, directory)
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self._allocation_lock(descriptor, directory)
                    value = self._selection(directory, source, owner, run, namespace, current)
                    return self._attachment(source, marker, value)
                finally:
                    os.close(descriptor)

    def _allocation_lock(self, descriptor, directory):
        info = os.fstat(descriptor)
        named = private(directory / 'allocation.lock', self.uid)
        if (info.st_uid != 0 or not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or (info.st_dev, info.st_ino) != (named.st_dev, named.st_ino)):
            raise ValueError

    @staticmethod
    def _selection(directory, source, owner, run, namespace, binding):
        if {p.name for p in directory.iterdir()} != {
                'allocation.lock', 'request.json', 'reserved-outcome.json', 'outcome.json'}:
            raise ValueError
        request = checked_request(read_record(directory / 'request.json'))
        stable = dict(schema=1, service='model-ledger', operation='allocate', owner=owner,
                      run=run, namespace=namespace, binding=binding,
                      budget=MODEL_ATTEMPT_TOKEN_BUDGET * MODEL_ATTEMPT_LIMIT,
                      units='tokens', attempt_limit=MODEL_ATTEMPT_LIMIT)
        # A binding recorded before a reboot names the old device numbers; its inodes still match.
        if (any(canonical(request[key]) != canonical(value) for key, value in stable.items() if key != 'binding')
                or not same_binding(binding, request['binding'])):
            raise ValueError
        unknown = dict(schema=1, state='unknown', request_sha256=digest(request))
        complete = dict(schema=1, state='complete', request_sha256=digest(request), namespace=namespace)
        if (canonical(read_record(directory / 'reserved-outcome.json')) != canonical(unknown)
                or canonical(read_record(directory / 'outcome.json')) != canonical(complete)):
            raise ValueError
        return dict(schema=1, service='model-ledger', backend='postgresql', source=str(source),
                    owner=owner, run=run, namespace=namespace, binding=binding,
                    allocation_sha256=digest(complete))

    def _attachment(self, source, marker, value):
        source_info = private(source, self.uid, directory=True)
        inner = source / 'selection.json'
        if {p.name for p in source.iterdir()} - {'selection.json'}:
            raise ValueError
        complete = source_info.st_uid == self.uid
        for path in (inner, marker):
            if not os.path.lexists(path):
                complete = False
                continue
            info = private(path, self.uid)
            if canonical(read_private(path, self.uid)) != canonical(value):
                raise ValueError
            complete = complete and info.st_uid == self.uid
        if not complete:
            # The helper alone completes its exact interrupted publication/chown.
            return None
        return RetainedModelLaunchCandidate(digest(value))
