"""Reserved service identities and per-root locks for concurrent live fixtures.

Live fixtures give each host service a distinct unprivileged uid and rely on
kernel peer credentials to tell services apart. Choosing a uid by scanning the
process table is racy when two fixtures start together, which is why one global
lifetime lock used to serialise every desktop and chat fixture. This module
replaces that with a short global allocation lock, durable reservations that
outlive the scan, and a lifetime lock per fixture root. Reservations are
tmpfs files under /run/lock, so a reboot clears them; a reservation whose
owning process has exited is reclaimed. Optional retained host identities are
excluded from unrelated fixtures across a stop or reboot.

These are application guards on a single host. They do not make uids a
security boundary between fixtures, and they do not budget memory or the GPU.
"""
import fcntl
import grp
import hashlib
import os
from pathlib import Path
import pwd
import re
import stat

from workspaces.errors import ProviderDenied

# Per effective uid, so an unprivileged test run never claims the root fixtures' directory.
RESERVATIONS = Path(f'/run/lock/agent-platform-identities-{os.geteuid()}')
LOCKS = Path('/run/lock')
UID_EXCLUSION_ENV = 'DEZK_PRIVATE_UID_EXCLUSION'
_UID_RANGE = re.compile(r'([0-9]+)-([0-9]+)')


def _normalize_uid_range(low, high):
    if (type(low) is not int or type(high) is not int
            or not 0 < low <= high < 2**31):
        raise ProviderDenied('Invalid uid exclusion range.')
    return low, high


def normalize_uid_exclusions(ranges):
    """Validate and return a tuple of inclusive ``(low, high)`` uid ranges."""
    if ranges is None:
        return ()
    if isinstance(ranges, (str, bytes)):
        raise ProviderDenied('Invalid uid exclusion range.')
    normalized = []
    for entry in ranges:
        if not isinstance(entry, (tuple, list)) or len(entry) != 2:
            raise ProviderDenied('Invalid uid exclusion range.')
        normalized.append(_normalize_uid_range(entry[0], entry[1]))
    return tuple(normalized)


def parse_uid_exclusion_env(raw):
    """Parse comma-separated inclusive ``LOW-HIGH`` uid ranges from ``DEZK_PRIVATE_UID_EXCLUSION``."""
    if raw is None or raw == '':
        return ()
    if type(raw) is not str:
        raise ProviderDenied('Malformed DEZK_PRIVATE_UID_EXCLUSION.')
    ranges = []
    for item in raw.split(','):
        match = _UID_RANGE.fullmatch(item)
        if not match:
            raise ProviderDenied('Malformed DEZK_PRIVATE_UID_EXCLUSION.')
        ranges.append(_normalize_uid_range(int(match.group(1)), int(match.group(2))))
    return tuple(ranges)


def format_uid_exclusions(ranges):
    """Validate and format inclusive ``(low, high)`` uid ranges for ``DEZK_PRIVATE_UID_EXCLUSION``."""
    return ','.join(f'{low}-{high}' for low, high in normalize_uid_exclusions(ranges))


def _private_directory(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ProviderDenied('Private identity reservation directory required.')
    return path


def _process_start(pid):
    try:
        with open(f'/proc/{pid}/stat', 'rb') as source:
            fields = source.read().rsplit(b')', 1)[1].split()
        return int(fields[19])
    except (OSError, ValueError, IndexError):
        return None


def _live_uids():
    used = {entry.pw_uid for entry in pwd.getpwall()} | {entry.gr_gid for entry in grp.getgrall()}
    for status in Path('/proc').glob('[0-9]*/status'):
        try:
            for line in status.read_text().splitlines():
                if line.startswith(('Uid:', 'Gid:')):
                    used.update(int(value) for value in line.split()[1:])
        except (OSError, ValueError):
            pass
    return used


def _installed_identities():
    """Return retained numeric UIDs from the launch part ``retained_identities``, or an empty dict in an open tree.
    A tree with extensions without the part refuses (``EditionRefused``): it never reserves a uid
    that its install keeps."""
    if os.geteuid() != 0:
        return {}
    from workspaces.extensions import required_launch_part
    retained = required_launch_part('retained_identities')
    return {} if retained is None else retained()


class IdentityReservations:
    """Reserve uids under one short lock; hold them until release or owner exit."""

    def __init__(self, directory=RESERVATIONS):
        self.directory = _private_directory(Path(directory))
        self.lock_path = self.directory / '.lock'

    def _locked(self):
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    def _reserved(self):
        """Current reservations, dropping any whose owner process has exited."""
        held = {}
        for path in self.directory.iterdir():
            if not path.name.isdigit():
                continue
            try:
                pid, start, tag = path.read_text().split('\n')[:3]
                pid, start = int(pid), int(start)
            except (OSError, ValueError):
                path.unlink(missing_ok=True)
                continue
            if _process_start(pid) != start:
                path.unlink(missing_ok=True)  # Owner exited; the reservation is stale.
                continue
            held[int(path.name)] = tag
        return held

    def reserve(self, candidates, count, *, tag, extra_used=()):
        """Return `count` uids from `candidates` that no process, account, or live fixture holds."""
        if count < 1:
            raise ProviderDenied('Invalid identity reservation count.')
        pid, start = os.getpid(), _process_start(os.getpid())
        fd = self._locked()
        try:
            candidates = list(candidates)
            live, reserved, retained = _live_uids(), self._reserved(), _installed_identities()
            installed = {uid: roots for uid, roots in retained.items()
                         if not any(tag.endswith(':' + root) for root in roots)}
            used = live | set(reserved) | set(installed) | set(extra_used)
            chosen = [uid for uid in candidates if uid not in used][:count]
            if len(chosen) < count:
                holders = []
                for uid in candidates:
                    if uid not in used:
                        continue
                    holder = reserved.get(uid)
                    if holder is None:
                        holder = ('installed-dev:' + ','.join(sorted(installed[uid])) if uid in installed
                                  else 'live process or account' if uid in live else 'explicit exclusion')
                    holders.append(f'{uid} ({holder})')
                    if len(holders) == 8:
                        break
                raise ProviderDenied('Identity range exhausted. Held IDs: ' + '; '.join(holders) + '.')
            for uid in chosen:
                descriptor = os.open(self.directory / str(uid),
                                     os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                with os.fdopen(descriptor, 'w') as handle:
                    handle.write(f'{pid}\n{start}\n{tag}\n')
            return chosen
        finally:
            os.close(fd)

    def release(self, uids):
        fd = self._locked()
        try:
            for uid in uids:
                (self.directory / str(int(uid))).unlink(missing_ok=True)
        finally:
            os.close(fd)

    def held(self):
        fd = self._locked()
        try:
            return self._reserved()
        finally:
            os.close(fd)


def _open_lock_file(path):
    """Open an existing lock without O_CREAT and create a missing one exclusively.

    /run/lock is sticky and world-writable. With fs.protected_regular, an O_CREAT open of an existing
    file that another account owns there fails with EACCES even for root, so only a missing file is created.
    """
    flags = os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW
    for _ in range(3):
        try:
            return os.open(path, flags)
        except FileNotFoundError:
            pass
        try:
            return os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
    raise ProviderDenied('Private fixture lock required.')


def fixture_root_lock_path(root, *, directory=LOCKS):
    """The same exact lock path for acquisition and inherited-descriptor checks."""
    digest = hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:24]
    return Path(directory) / f'agent-platform-fixture-{digest}.lock'


def fixture_root_lock(root, *, directory=LOCKS):
    """Hold one fixture per private root; concurrent roots proceed independently."""
    path = fixture_root_lock_path(root, directory=directory)
    fd = _open_lock_file(path)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ProviderDenied('Private fixture lock required.')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise ProviderDenied('Another fixture already owns this root.') from None
    except BaseException:
        os.close(fd)
        raise
    return fd
