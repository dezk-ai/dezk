"""Offline relocation of stopped member computers' disks to another guest-disk root.

The provider journal names each disk by inode, bytes and key handle
(``same_disk``). A copy to another filesystem gets a new inode, so the copy and
the journal change belong together. :class:`DiskRelocation` makes both, for
each stopped computer, under the exclusive provider store lock. It reserves
with the audit sink before any effect and gives it the exact outcome after.

The caller holds the state root lock, so no world runs. Nothing here deletes a
disk: the source stays in place, a differing target is set aside under a new
name, and the only file rewritten is this module's own temporary copy.

Claims: the locks, the stopped-state check, the loop-device check and the
SHA-256 check are application guards. The journal MAC is tamper evidence
against a non-root writer, not a boundary against host root. This module
changes no isolation boundary.
"""

from dataclasses import dataclass
import errno
import hashlib
import hmac
import json
import os
from pathlib import Path
import shutil
import stat
import time
from uuid import UUID

from .firecracker import LocalWorkspaceStore, Owner, ProviderDenied

SUFFIX = '.crypt'
TEMPORARY = '.relocating'
CHUNK = 4 * 1024 * 1024
LOCK_SECONDS = 1.0


class RelocationRefused(ProviderDenied):
    """A precondition of the whole run failed before the first computer; nothing was changed."""


class AuditUnavailable(ProviderDenied):
    """A reservation was refused; the computer it names was not changed."""


class _Journal(LocalWorkspaceStore):
    """The provider journal's own lock, path and authenticated save, without
    the store's start-up reconciliation or any backend effect."""

    def __init__(self, root, key):  # noqa: the parent constructor performs effects
        self.root, self.key, self.backend = Path(root), key, None


@dataclass
class Computer:
    workspace: str
    owner: dict
    state: str
    path: Path
    record: dict
    source: Path
    target: Path
    action: str
    reason: str = ''
    logical: int = 0
    allocated: int = 0
    source_digest: str = ''

    def source_sha256(self):
        # One hash of the source for each planned computer (review finding 8).
        if not self.source_digest:
            self.source_digest = digest(self.source)
        return self.source_digest


def identity_of(path):
    info = os.stat(path, follow_symlinks=False)
    return {'device': info.st_dev, 'inode': info.st_ino, 'bytes': info.st_size}


def matches(recorded, path):
    """``same_disk`` without the device number: the same inode and bytes.
    The key handle is not read here; the relocation never changes it."""
    try:
        current = identity_of(path)
    except FileNotFoundError:
        return False
    return (type(recorded) is dict and recorded.get('inode') == current['inode']
            and recorded.get('bytes') == current['bytes'])


def digest(path):
    value = hashlib.sha256()
    with open(path, 'rb', opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW)) as handle:
        while chunk := handle.read(CHUNK):
            value.update(chunk)
    return value.hexdigest()


def sparse_copy(source, destination):
    """Copy only the data extents of ``source``; holes stay holes. The
    destination is created or truncated, owned like the source, and fsynced."""
    info = os.stat(source, follow_symlinks=False)
    src = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        dst = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            offset = 0
            while offset < info.st_size:
                try:
                    start = os.lseek(src, offset, os.SEEK_DATA)
                except OSError as exc:
                    if exc.errno == errno.ENXIO:
                        break
                    raise
                end = os.lseek(src, start, os.SEEK_HOLE)
                position = start
                while position < end:
                    length = min(CHUNK, end - position)
                    data = os.pread(src, length, position)
                    if not data:
                        raise ProviderDenied('Disk source shrank during copy.')
                    os.pwrite(dst, data, position)
                    position += len(data)
                offset = end
            os.ftruncate(dst, info.st_size)
            os.fchown(dst, info.st_uid, info.st_gid)
            os.fchmod(dst, stat.S_IMODE(info.st_mode))
            os.fsync(dst)
        finally:
            os.close(dst)
    finally:
        os.close(src)


def fsync_directory(path):
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def attached_files(sys_block=Path('/sys/block')):
    """Every file that backs a loop device now."""
    found = set()
    for device in sys_block.glob('loop*'):
        try:
            backing = (device / 'loop' / 'backing_file').read_text().strip()
        except OSError:
            continue
        if backing:
            found.add(backing.removesuffix(' (deleted)'))
    return found


def private_root(path, uid):
    path = Path(path)
    if not path.is_absolute() or path.is_symlink() or not path.is_dir():
        raise RelocationRefused('Guest disk roots must be existing absolute directories.')
    info = path.lstat()
    if info.st_uid != uid or stat.S_IMODE(info.st_mode) & 0o077:
        raise RelocationRefused('Guest disk roots must be private to the provider account.')
    return path


class DiskRelocation:
    def __init__(self, state_root, source_root, target_root, *, uid=None, attached=attached_files,
                 writeback_profile=None, claims=None):
        self.uid = os.geteuid() if uid is None else uid
        self.state = Path(state_root)
        self.provider = self.state / 'provider'
        self.source_root = private_root(source_root, self.uid)
        self.target_root = private_root(target_root, self.uid)
        if self.source_root.resolve() == self.target_root.resolve():
            raise RelocationRefused('The source and target guest disk roots are the same.')
        key_path = self.provider / 'manifest.key'
        key = key_path.read_bytes() if key_path.is_file() and not key_path.is_symlink() else b''
        if len(key) != 32:
            raise RelocationRefused('Existing provider journal key required.')
        self.journal = _Journal(self.provider, key)
        self.attached = attached
        self.writeback_profile = writeback_profile
        # Optional ``claims(provider_root, key)`` reader of workspaces with a held claim.
        self.claims = claims

    def check(self):
        """The run-wide preconditions that need no lock."""
        if os.path.lexists(self.state / 'computer-backups'):
            raise RelocationRefused('A state index of another edition exists; this command does not update it.')
        if self.writeback_profile is not None:
            self.writeback_profile(self.provider, self.target_root)
        # The kernel reports canonical backing paths; compare canonical roots (review finding 4).
        roots = (str(self.source_root.resolve()) + os.sep, str(self.target_root.resolve()) + os.sep)
        if any(os.path.realpath(path).startswith(roots) for path in self.attached()):
            raise RelocationRefused('A guest disk is attached; stop every computer first.')

    def _records(self):
        for path in sorted(self.provider.glob('*.json')):
            try:
                if str(UUID(path.stem)) != path.stem:
                    continue
            except ValueError:
                continue
            try:
                record = json.loads(path.read_text())
            except (OSError, ValueError):
                yield path, None
                continue
            # A UUID-named file is a provider journal. The provider reads one with
            # extra top-level keys too, so only a missing state or MAC refuses it.
            yield path, (record if type(record) is dict and {'state', 'mac'} <= set(record) else None)

    def _verified(self, path, record):
        if record is None:
            return None
        state = record['state']
        if type(state) is not dict:
            return None
        body = json.dumps(state, sort_keys=True, separators=(',', ':')).encode()
        if (type(record['mac']) is not str
                or not hmac.compare_digest(record['mac'], hmac.digest(self.journal.key, body, 'sha256').hex())):
            return None
        owner = state.get('owner') if type(state) is dict else None
        if type(owner) is not dict or owner.get('workspace') != path.stem:
            return None
        return state

    def plan(self):
        """Classify every journal by the decision table; change nothing."""
        computers = []
        claimed = self._root_claims()
        for path, record in self._records():
            state = self._verified(path, record)
            if state is None:
                computers.append(Computer(path.stem, {}, '', path, record, Path(), Path(),
                                          'refused', 'journal'))
                continue
            identity = state.get('disk_identity')
            generation = state.get('disk_generation')
            name = f"{state['owner']['workspace']}-{generation}{SUFFIX}"
            item = Computer(path.stem, state['owner'], str(state.get('state')), path, record,
                            self.source_root / name, self.target_root / name, '')
            if type(identity) is not dict or type(generation) is not int or state.get('state') == 'deleted':
                item.action = 'skipped'
            elif state.get('state') != 'stopped':
                item.action, item.reason = 'refused', 'not stopped'
            elif state.get('hold') is not None:
                item.action, item.reason = 'refused', 'held'
            elif self._claim_pending(state, claimed):
                # As LocalWorkspaceStore._require_root_settled refuses every lifecycle mutation.
                item.action, item.reason = 'refused', 'root claim pending'
            elif matches(identity, item.target) and matches(identity, item.source):
                # Two filesystems can reuse one inode number; never guess.
                item.action, item.reason = 'refused', 'ambiguous identity'
            elif matches(identity, item.target):
                item.action = 'done'
            elif matches(identity, item.source):
                info = os.stat(item.source, follow_symlinks=False)
                item.logical, item.allocated = info.st_size, info.st_blocks * 512
                if not os.path.lexists(item.target):
                    item.action = 'copy'
                elif os.path.islink(item.target) or not item.target.is_file():
                    item.action, item.reason = 'refused', 'target is not a file'
                elif digest(item.target) == item.source_sha256():
                    item.action = 'adopt'
                else:
                    item.action = 'set aside and copy'
            else:
                item.action, item.reason = 'refused', 'identity mismatch'
            computers.append(item)
        return computers

    def _root_claims(self):
        """Return workspaces with a held claim, read only; empty when none are held."""
        if self.claims is not None:
            return self.claims(self.provider, self.journal.key)
        from .firecracker import root_claims
        return root_claims().relocation_claims(self.provider, self.journal.key)

    @staticmethod
    def _claim_pending(state, claimed):
        # The stored field computer_restore keeps its spelling; any unsettled phase refuses.
        pending = state.get('computer_restore')
        if pending is not None and (type(pending) is not dict or pending.get('phase') not in ('completed', 'aborted')):
            return True
        return state['owner'].get('workspace') in claimed

    def required_bytes(self, computers):
        return sum(item.allocated for item in computers if item.action in ('copy', 'set aside and copy'))

    def run(self, audit, operator, compose=None):
        """Relocate every pending computer. The caller holds the state root
        lock and has called :meth:`check`. Returns one result per computer.
        ``compose`` makes the record of one computer's relocation from its
        outcome fields (the company and workspace identifiers of the computer and
        the ``operator`` that runs this); without it the record sink gets the
        fields."""
        results = []
        with self.journal.locked(deadline=time.monotonic() + LOCK_SECONDS):
            self.check()
            computers = self.plan()
            needed = self.required_bytes(computers)
            if shutil.disk_usage(self.target_root).free <= needed:
                raise RelocationRefused('The target guest disk root has too little free space.')
            audit_lost = False
            for item in computers:
                if item.action not in ('copy', 'adopt', 'set aside and copy'):
                    results.append({'workspace': item.workspace, 'result': item.action, 'reason': item.reason})
                elif audit_lost:
                    results.append({'workspace': item.workspace, 'result': 'refused', 'reason': 'audit reservation refused'})
                else:
                    try:
                        result = self._relocate(item, audit, operator, compose)
                        results.append(result)
                        if result['result'].endswith(', outcome unrecorded'):
                            audit_lost = True
                    except AuditUnavailable:
                        # No effect for this computer; the computers already moved keep their results.
                        audit_lost = True
                        results.append({'workspace': item.workspace, 'result': 'refused', 'reason': 'audit reservation refused'})
        return results

    def _relocate(self, item, audit, operator, compose=None):
        fields = {'company': item.owner['tenant'], 'operator': operator, 'workspace': item.workspace}
        try:
            record = fields if compose is None else compose(fields)
        except ValueError as exc:
            # A refused record stops the run before any effect, as a refused reservation does.
            raise AuditUnavailable('Audit record unavailable.') from exc
        # Step 1: reserve before any effect. A refused reservation stops the run.
        try:
            request = audit.reserve(record)
        except (ProviderDenied, OSError) as exc:
            raise AuditUnavailable('Audit reservation unavailable.') from exc
        stage = 'set aside'
        try:
            if item.action == 'set aside and copy':
                aside = item.target.with_name(item.target.name + '.superseded-' + request[:12])
                os.rename(item.target, aside)
                fsync_directory(self.target_root)
            if item.action != 'adopt':
                stage = 'copy'
                temporary = item.target.with_name(item.target.name + TEMPORARY)
                sparse_copy(item.source, temporary)
                stage = 'verify'
                source, copied = os.stat(item.source), os.stat(temporary)
                if (digest(temporary) != item.source_sha256() or copied.st_size != source.st_size
                        or copied.st_uid != source.st_uid or stat.S_IMODE(copied.st_mode) != stat.S_IMODE(source.st_mode)):
                    # The temporary copy is this command's own file (review finding 6).
                    temporary.unlink()
                    raise ProviderDenied('Copied disk differs from its source.')
                stage = 'publish'
                os.rename(temporary, item.target)
                fsync_directory(self.target_root)
            stage = 're-record'
            self._rerecord(item)
        except Exception as exc:
            cleanup_failed = False
            if stage in ('copy', 'verify'):
                # This attempt owns the temporary copy, including a partial copy.
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    cleanup_failed = True
            outcome = 'failed'
            if stage == 're-record':
                outcome = self._recorded_outcome(item)
            result = self._finish_outcome(audit, record, request, outcome)
            return {'workspace': item.workspace, 'result': result, 'reason': stage + ': ' + type(exc).__name__
                    + ('; temporary cleanup failed' if cleanup_failed else '')}
        result = self._finish_outcome(audit, record, request, 'succeeded')
        return {'workspace': item.workspace, 'result': result, 'reason': ''}

    @staticmethod
    def _finish_outcome(audit, record, request, outcome):
        try:
            recorded = audit.outcome(record, request, outcome) is True
        except (ProviderDenied, OSError):
            recorded = False
        return outcome if recorded else outcome + ', outcome unrecorded'

    def _rerecord(self, item):
        """Step 6: check the journal again and write the new identity with the
        provider's authenticated save. Only ``disk_identity`` changes."""
        current = json.loads(item.path.read_text())
        state = self._verified(item.path, current if type(current) is dict and {'state', 'mac'} <= set(current) else None)
        if state != item.record['state'] or not matches(state['disk_identity'], item.source):
            raise ProviderDenied('Provider journal changed during relocation.')
        identity = identity_of(item.target)
        updated = {**state, 'disk_identity': {**state['disk_identity'], **identity}}
        owner = Owner(*(UUID(state['owner'][name]) for name in ('tenant', 'subject', 'workspace')))
        self.journal._write_state(owner, updated)

    def _recorded_outcome(self, item):
        """After a failed re-record, report what the journal now names."""
        try:
            state = self._verified(item.path, json.loads(item.path.read_text()))
        except (OSError, ValueError, TypeError, KeyError):
            return 'unknown'
        if state is None:
            return 'unknown'
        if matches(state.get('disk_identity'), item.target):
            return 'succeeded'
        if matches(state.get('disk_identity'), item.source):
            return 'failed'
        return 'unknown'
