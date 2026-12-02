"""Fixed persistent Downloads filesystem for selected B.

This is guest resource setup, not a host reservation or a tenant boundary.
All mutable data remains in the existing encrypted workspace disk.
"""
import argparse
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import uuid

try:
    from browser_download_contract import checked_budget, budget_mapping, budget_digest, decode_budget
except ImportError:
    from workspaces.browser_download_capacity_contract import checked_budget, budget_mapping, budget_digest, decode_budget


PRIVATE = '.browser-downloads'
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NOATIME
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOATIME
STATUS = Path('/run/browser-downloads.json')


class Refused(RuntimeError):
    pass


def run(command, *, pass_fds=()):
    return subprocess.check_output(command, pass_fds=pass_fds, stderr=subprocess.DEVNULL,
                                   env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C'}, timeout=120).decode().strip()


def identity(path):
    details = path.lstat()
    return {'inode': details.st_ino, 'size': details.st_size}


def sync_dir(path):
    descriptor = os.open(path, DIR_FLAGS)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def require_directory(path):
    descriptor = os.open(path, DIR_FLAGS)
    os.close(descriptor)


def private_read(path, limit=16384):
    descriptor = os.open(path, FILE_FLAGS)
    try:
        details = os.fstat(descriptor)
        if (not stat.S_ISREG(details.st_mode) or details.st_uid != os.geteuid()
                or stat.S_IMODE(details.st_mode) != 0o600 or details.st_nlink != 1):
            raise Refused('ambiguous-layout')
        body = os.read(descriptor, limit + 1)
        if len(body) > limit:
            raise Refused('ambiguous-layout')
        result = json.loads(body)
        os.fsync(descriptor)
        return result
    finally:
        os.close(descriptor)


def write_record(folder, value):
    temporary = folder / 'record.pending'
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    details = os.fstat(descriptor)
    if not stat.S_ISREG(details.st_mode) or details.st_uid != os.geteuid() or details.st_nlink != 1:
        os.close(descriptor)
        raise Refused('ambiguous-layout')
    os.fchmod(descriptor, 0o600)
    os.ftruncate(descriptor, 0)
    with os.fdopen(descriptor, 'w') as stream:
        json.dump(value, stream, sort_keys=True, separators=(',', ':'))
        stream.flush(); os.fsync(stream.fileno())
    os.replace(temporary, folder / 'record.json')
    sync_dir(folder)


def rename_exclusive(source, target):
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(source), -100, os.fsencode(target), 1) != 0:
        raise OSError(ctypes.get_errno(), 'Download source switch refused')
    sync_dir(source.parent); sync_dir(target.parent)


def inventory(root, byte_limit, inode_limit):
    """Read safe regular content without following links; return metadata and byte hashes."""
    require_directory(root)
    entries = []; total = 0; seen = {}
    def visit(path, relative):
        nonlocal total
        details = path.lstat()
        if details.st_mode & (stat.S_ISUID | stat.S_ISGID):
            raise Refused('unsafe-layout')
        if not (stat.S_ISDIR(details.st_mode) or stat.S_ISREG(details.st_mode)):
            raise Refused('unsafe-layout')
        if len(entries) >= inode_limit - 16:
            raise Refused('existing-downloads-exceed-budget')
        entry = {'path': relative, 'mode': stat.S_IMODE(details.st_mode), 'uid': details.st_uid, 'gid': details.st_gid,
                 'atime_ns': details.st_atime_ns, 'mtime_ns': details.st_mtime_ns,
                 'kind': 'directory' if stat.S_ISDIR(details.st_mode) else 'file'}
        attrs = {}
        descriptor = os.open(path, FILE_FLAGS if stat.S_ISREG(details.st_mode) else DIR_FLAGS)
        try:
            for name in os.listxattr(descriptor):
                if name.startswith(('security.', 'trusted.')):
                    raise Refused('unsafe-layout')
                attrs[name] = os.getxattr(descriptor, name).hex()
        finally:
            os.close(descriptor)
        entry['xattrs'] = attrs
        if stat.S_ISREG(details.st_mode):
            key = (details.st_dev, details.st_ino)
            total += 0 if key in seen else details.st_size
            if total > byte_limit:
                raise Refused('existing-downloads-exceed-budget')
            descriptor = os.open(path, FILE_FLAGS)
            try:
                opened = os.fstat(descriptor)
                if (opened.st_ino, opened.st_dev) != (details.st_ino, details.st_dev):
                    raise Refused('busy-or-changed')
                with os.fdopen(os.dup(descriptor), 'rb') as stream:
                    entry['sha256'] = hashlib.file_digest(stream, 'sha256').hexdigest()
                after = os.fstat(descriptor)
                if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (details.st_size, details.st_mtime_ns, details.st_ctime_ns):
                    raise Refused('busy-or-changed')
            finally:
                os.close(descriptor)
            seen.setdefault(key, [details.st_nlink, 0, relative])[1] += 1
            entry['link_group'] = seen[key][2]
            entry['size'] = details.st_size
        entries.append(entry)
        if stat.S_ISDIR(details.st_mode):
            descriptor = os.open(path, DIR_FLAGS)
            try:
                names = sorted(os.listdir(descriptor))
            finally:
                os.close(descriptor)
            for name in names:
                visit(path / name, name if not relative else relative + '/' + name)
    visit(root, '')
    if any(links != count for links, count, _ in seen.values()):
        raise Refused('unsafe-layout')
    return entries


def inventory_digest(entries):
    # A read may change access time without changing the retained data history.
    stable = [{key: value for key, value in entry.items() if key != 'atime_ns'} for entry in entries]
    return hashlib.sha256(json.dumps(stable, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def copy_verified(source, target, entries):
    for entry in entries:
        src, dst = source / entry['path'], target / entry['path']
        if entry['kind'] == 'directory':
            if entry['path']:
                dst.mkdir(mode=0o700)
        else:
            if entry['link_group'] != entry['path']:
                os.link(target / entry['link_group'], dst, follow_symlinks=False)
                continue
            source_fd = os.open(src, FILE_FLAGS)
            target_fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(os.dup(source_fd), 'rb') as incoming, os.fdopen(os.dup(target_fd), 'wb') as outgoing:
                    while block := incoming.read(1024 * 1024):
                        outgoing.write(block)
                    outgoing.flush(); os.fsync(outgoing.fileno())
                for name, value in entry['xattrs'].items():
                    os.setxattr(target_fd, name, bytes.fromhex(value))
                os.fchown(target_fd, entry['uid'], entry['gid']); os.fchmod(target_fd, entry['mode'])
                os.utime(target_fd, ns=(entry['atime_ns'], entry['mtime_ns']))
                os.fsync(target_fd)
            finally:
                os.close(source_fd); os.close(target_fd)
    for entry in reversed(entries):
        if entry['kind'] == 'directory':
            dst = target / entry['path']
            os.chown(dst, entry['uid'], entry['gid'], follow_symlinks=False)
            os.chmod(dst, entry['mode'], follow_symlinks=False)
            for name, value in entry['xattrs'].items():
                os.setxattr(dst, name, bytes.fromhex(value), follow_symlinks=False)
            os.utime(dst, ns=(entry['atime_ns'], entry['mtime_ns']), follow_symlinks=False)
            sync_dir(dst)


def verify_allocation(path, size):
    """Require complete written, unshared extents inside the workspace ext4."""
    descriptor = os.open(path, FILE_FLAGS)
    try:
        details = os.fstat(descriptor)
        if (not stat.S_ISREG(details.st_mode) or details.st_uid != 0 or details.st_nlink != 1
                or stat.S_IMODE(details.st_mode) != 0o600 or details.st_size != size):
            raise Refused('ambiguous-layout')
        position = 0
        while position < size:
            buffer = bytearray(32 + 56 * 128)
            struct.pack_into('=QQIIII', buffer, 0, position, size - position, 1, 0, 128, 0)
            fcntl.ioctl(descriptor, 0xC020660B, buffer, True)  # FS_IOC_FIEMAP, SYNC
            count = struct.unpack_from('=I', buffer, 20)[0]
            if not 0 < count <= 128:
                raise Refused('storage-unavailable')
            for index in range(count):
                logical, physical, length = struct.unpack_from('=QQQ', buffer, 32 + 56 * index)
                flags = struct.unpack_from('=I', buffer, 72 + 56 * index)[0]
                # LAST and MERGED are harmless. Unknown, delayed, unwritten,
                # encoded, inline and shared extents do not prove this layout.
                if logical != position or length <= 0 or flags & ~(1 | 0x1000):
                    raise Refused('storage-unavailable')
                position += length
        if position != size:
            raise Refused('storage-unavailable')
    finally:
        os.close(descriptor)


MATERIALIZE_CHUNK = 64 * 1024 * 1024


def materialize(path, size):
    # mke2fs may use a zero-range operation. Rewrite the existing bytes after
    # formatting so later payload writes cannot convert unwritten extents.
    # VM density: each rewritten range is written to disk and dropped from the page cache. The guest kept
    # the whole image cached after the first boot, and a microVM does not give touched memory back to its
    # host, so a 2 GiB image cost the host 2 GiB for the life of the computer.
    descriptor = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        offset = 0
        while offset < size:
            block = os.pread(descriptor, min(1024 * 1024, size - offset), offset)
            if not block:
                raise Refused('storage-unavailable')
            written = 0
            while written < len(block):
                count = os.pwrite(descriptor, block[written:], offset + written)
                if count <= 0:
                    raise Refused('storage-unavailable')
                written += count
            offset += len(block)
            if offset % MATERIALIZE_CHUNK == 0 or offset >= size:
                start = (offset - 1) // MATERIALIZE_CHUNK * MATERIALIZE_CHUNK
                os.fdatasync(descriptor)
                os.posix_fadvise(descriptor, start, offset - start, os.POSIX_FADV_DONTNEED)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    verify_allocation(path, size)


def disable_loop_discard(loop):
    # On pinned Linux 6.18 lo_fallocate rejects both DISCARD and
    # WRITE_ZEROES when the discard limit is zero. FITRIM cannot punch
    # holes in the fixed backing file, including a root trim timer.
    name = Path(loop).name
    if not name.startswith('loop') or not name[4:].isdigit():
        raise Refused('storage-unavailable')
    limit = Path('/sys/block') / name / 'queue/discard_max_bytes'
    limit.write_text('0')
    if limit.read_text().strip() != '0':
        raise Refused('storage-unavailable')


class LinuxStorage:
    """Fixed paths and commands. Tests substitute only owned fixture paths."""
    def __init__(self, workspace=Path('/run/workspace'), alias=Path('/home/ubuntu/Downloads'),
                 staging=Path('/run/browser-downloads-stage'), device=Path('/dev/vdb')):
        self.workspace, self.staging, self.device = map(Path, (workspace, staging, device))
        self.alias = Path(alias) if alias is not None else None
        self.target = self.workspace / 'home/Downloads'
        self.folder = self.workspace / PRIVATE
        self.image = self.folder / 'volume.ext4'

    def disk_identity(self, budget):
        descriptor = os.open(self.device, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            details = os.fstat(descriptor)
            if not stat.S_ISBLK(details.st_mode) or details.st_rdev != self.workspace.stat().st_dev:
                raise Refused('invalid-context')
            size = bytearray(8); fcntl.ioctl(descriptor, 0x80081272, size)
            if int.from_bytes(size, sys.byteorder) != budget.workspace_disk_bytes:
                raise Refused('invalid-context')
        finally:
            os.close(descriptor)
        value = run(['/usr/sbin/blkid', '-s', 'UUID', '-o', 'value', str(self.device)])
        return {'uuid': str(uuid.UUID(value)), 'bytes': budget.workspace_disk_bytes}

    def mount_image(self):
        self.staging.mkdir(mode=0o700, exist_ok=True); require_directory(self.staging)
        loop = run(['/usr/sbin/losetup', '--find', '--show', '--nooverlap', str(self.image)])
        try:
            disable_loop_discard(loop)
            run(['/usr/bin/mount', '-t', 'ext4', '-o', 'rw,nosuid,nodev,nodiscard', loop, str(self.staging)])
        except BaseException:
            run(['/usr/sbin/losetup', '-d', loop]); raise
        return loop

    def unmount_stage(self, loop):
        run(['/usr/bin/umount', str(self.staging)])
        run(['/usr/sbin/losetup', '-d', loop])

    def activate(self):
        if not os.path.lexists(self.target):
            self.target.mkdir(mode=0o700)
            sync_dir(self.target.parent)
        require_directory(self.target)
        if any(self.target.iterdir()):
            raise Refused('ambiguous-layout')
        run(['/usr/bin/mount', '--bind', str(self.staging), str(self.target)])
        if self.alias is not None:
            self.alias.mkdir(mode=0o700, exist_ok=True); require_directory(self.alias)
            run(['/usr/bin/mount', '--bind', str(self.staging), str(self.alias)])

    def allocate(self, budget):
        descriptor = os.open(self.image, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.posix_fallocate(descriptor, 0, budget.downloads_allocation_bytes)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        sync_dir(self.folder)

    def format(self, budget, fs_uuid):
        inodes = max(4096, budget.downloads_allocation_bytes // 65536)
        run(['/usr/sbin/mke2fs', '-q', '-t', 'ext4', '-b', '4096', '-m', '0', '-N', str(inodes),
             '-U', fs_uuid, '-E', 'nodiscard,lazy_itable_init=0,lazy_journal_init=0', str(self.image)])
        materialize(self.image, budget.downloads_allocation_bytes)
        return inodes


def grown_disk(record, disk):
    """Whether ``record`` is a ready B on this same filesystem before the host grew its disk."""
    recorded, budget = record.get('disk_identity'), record.get('budget')
    return (record.get('phase') == 'ready' and type(recorded) is dict and set(recorded) == {'uuid', 'bytes'}
            and recorded['uuid'] == disk['uuid'] and type(recorded['bytes']) is int
            and 0 < recorded['bytes'] < disk['bytes'] and type(budget) is dict
            and budget.get('workspace_disk_bytes') == recorded['bytes'])


def prepare(storage, budget):
    """Prepare B while no other workspace writer has started; never fall back."""
    budget = checked_budget(budget_mapping(budget))
    require_directory(storage.workspace); require_directory(storage.workspace / 'home')
    disk = storage.disk_identity(budget)
    try:
        storage.folder.mkdir(mode=0o700)
        sync_dir(storage.workspace)
    except FileExistsError:
        pass
    require_directory(storage.folder)
    details = storage.folder.stat()
    if details.st_uid != os.geteuid() or stat.S_IMODE(details.st_mode) != 0o700:
        raise Refused('ambiguous-layout')
    record_path = storage.folder / 'record.json'
    if os.path.lexists(record_path):
        record = private_read(record_path)
        sync_dir(storage.folder); sync_dir(storage.workspace)
        if grown_disk(record, disk):
            # ADR 0139: the host grew this disk offline after B was ready. B keeps its
            # allocation and budget; it is not resized. Before, each later start refused Chrome.
            budget = checked_budget(record['budget'])
            disk = record['disk_identity']
        if record.get('disk_identity') != disk:
            raise Refused('ambiguous-layout')
        if record.get('budget_digest') != budget_digest(budget):
            raise Refused('preparation-required')
        if (record.get('schema') != 1 or record.get('phase') not in ('copying', 'verified', 'ready')
                or record.get('budget') != budget_mapping(budget)
                or record.get('backing_identity') != identity(storage.image)):
            raise Refused('ambiguous-layout')
    else:
        if any(storage.folder.iterdir()):
            raise Refused('ambiguous-layout')
        source_exists = os.path.lexists(storage.target)
        entries = inventory(storage.target, budget.downloads_allocation_bytes,
                            max(4096, budget.downloads_allocation_bytes // 65536)) if source_exists else []
        free = os.statvfs(storage.workspace)
        if (free.f_bavail * free.f_frsize < budget.downloads_allocation_bytes + budget.minimum_protected_free_bytes
                or free.f_favail < (4096 if budget.workspace_disk_bytes == 1024**3 else 8192) + 8):
            raise Refused('protected-headroom-unavailable')
        record = {'schema': 1, 'phase': 'copying', 'disk_identity': disk, 'budget': budget_mapping(budget),
                  'budget_digest': budget_digest(budget), 'filesystem_uuid': str(uuid.uuid4()),
                  'source_identity': identity(storage.target) if source_exists else None,
                  'source_digest': inventory_digest(entries), 'inode_capacity': max(4096, budget.downloads_allocation_bytes // 65536)}
        write_record(storage.folder, record)
        storage.allocate(budget)
        record['backing_identity'] = identity(storage.image)
        write_record(storage.folder, record)
    if record['phase'] == 'copying':
        # Only the exact unpublished candidate can be rebuilt after interruption.
        source = inventory(storage.target, budget.downloads_allocation_bytes, record['inode_capacity']) if record['source_identity'] else []
        if ((record['source_identity'] is not None and identity(storage.target) != record['source_identity'])
                or inventory_digest(source) != record['source_digest']):
            raise Refused('busy-or-changed')
        storage.format(budget, record['filesystem_uuid'])
    if os.path.ismount(storage.target):
        raise Refused('busy-or-changed')
    verify_allocation(storage.image, budget.downloads_allocation_bytes)
    loop = storage.mount_image()
    try:
        if record['phase'] == 'copying':
            # mke2fs creates only this empty directory in a new candidate.
            lost = storage.staging / 'lost+found'
            lost.rmdir()
            entries = inventory(storage.target, budget.downloads_allocation_bytes, record['inode_capacity']) if record['source_identity'] else []
            if (record['source_identity'] is not None and identity(storage.target) != record['source_identity']) or inventory_digest(entries) != record['source_digest']:
                raise Refused('busy-or-changed')
            if entries:
                copy_verified(storage.target, storage.staging, entries)
                if inventory_digest(inventory(storage.staging, budget.downloads_allocation_bytes, record['inode_capacity'])) != record['source_digest']:
                    raise Refused('storage-unavailable')
            else:
                os.chown(storage.staging, 1000, 1000); os.chmod(storage.staging, 0o755)
            if entries and inventory_digest(inventory(storage.target, budget.downloads_allocation_bytes, record['inode_capacity'])) != record['source_digest']:
                raise Refused('busy-or-changed')
            descriptor = os.open(storage.staging, DIR_FLAGS)
            try:
                syncfs = ctypes.CDLL(None, use_errno=True).syncfs
                if syncfs(descriptor) != 0:
                    raise OSError(ctypes.get_errno(), 'Download candidate flush refused')
            finally:
                os.close(descriptor)
            with storage.image.open('rb') as stream:
                os.fsync(stream.fileno())
            free = os.statvfs(storage.workspace)
            if free.f_bavail * free.f_frsize < budget.minimum_protected_free_bytes or free.f_favail < 4096:
                raise Refused('protected-headroom-unavailable')
            record['phase'] = 'verified'; write_record(storage.folder, record)
        if record['phase'] == 'verified':
            original = storage.folder / 'original'
            if record['source_identity'] is not None:
                if os.path.lexists(storage.target):
                    if identity(storage.target) != record['source_identity']:
                        raise Refused('ambiguous-layout')
                    rename_exclusive(storage.target, original)
                elif not original.is_dir() or identity(original) != record['source_identity']:
                    raise Refused('ambiguous-layout')
                # A previous rename can be readable but not yet durable.
                sync_dir(storage.target.parent); sync_dir(storage.folder)
            elif os.path.lexists(storage.target):
                raise Refused('ambiguous-layout')
            record['phase'] = 'ready'; write_record(storage.folder, record)
        if run(['/usr/sbin/blkid', '-s', 'UUID', '-o', 'value', loop]) != record['filesystem_uuid']:
            raise Refused('ambiguous-layout')
        storage.activate()
        return {'outcome': 'ready', 'disk_identity': disk, 'budget_digest': budget_digest(budget),
                'layout_revision': budget.layout_revision}
    finally:
        storage.unmount_stage(loop)


def verify_before_chrome(status=STATUS, target=Path('/run/workspace/home/Downloads'), alias=Path('/home/ubuntu/Downloads')):
    descriptor = os.open(status, FILE_FLAGS & ~os.O_NOATIME)
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_uid != 0 or details.st_mode & 0o022:
            raise Refused('unsafe-layout')
        raw = os.read(descriptor, 16385)
        if len(raw) > 16384:
            raise Refused('unsafe-layout')
        data = json.loads(raw)
    finally:
        os.close(descriptor)
    if not isinstance(data, dict) or set(data) != {'result', 'layout'}:
        raise Refused('unsafe-layout')
    result, data = data['result'], data['layout']
    if (not isinstance(result, dict)
            or set(result) != {'outcome', 'disk_identity', 'budget_digest', 'layout_revision'}
            or result.get('outcome') != 'ready'):
        raise Refused('storage-unavailable')
    if (not isinstance(data, dict)
            or set(data) != {'desktop', 'budget', 'device', 'byte_capacity', 'inode_capacity'}
            or type(data.get('desktop')) is not bool
            or any(type(data.get(key)) is not int or data[key] <= 0 for key in ('device', 'byte_capacity', 'inode_capacity'))):
        raise Refused('unsafe-layout')
    budget = checked_budget(data['budget'])
    disk = result['disk_identity']
    if (not isinstance(disk, dict) or set(disk) != {'uuid', 'bytes'}
            or type(disk['bytes']) is not int or disk['bytes'] != budget.workspace_disk_bytes
            or str(uuid.UUID(disk['uuid'])) != disk['uuid']):
        raise Refused('unsafe-layout')
    if (result.get('budget_digest') != budget_digest(budget)
            or result.get('layout_revision') != budget.layout_revision
            or data['byte_capacity'] != budget.downloads_allocation_bytes
            or data['inode_capacity'] != max(4096, budget.downloads_allocation_bytes // 65536)):
        raise Refused('unsafe-layout')
    for path in [target, *([alias] if data.get('desktop') else [])]:
        require_directory(path)
        capacity = os.statvfs(path)
        queue = Path('/sys/dev/block') / f"{os.major(data['device'])}:{os.minor(data['device'])}" / 'queue/discard_max_bytes'
        if (path.stat().st_dev != data['device'] or not os.path.ismount(path)
                or capacity.f_blocks * capacity.f_frsize > data['byte_capacity']
                or capacity.f_files > data['inode_capacity']
                or queue.read_text().strip() != '0'):
            raise Refused('unsafe-layout')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('prepare', 'verify'))
    parser.add_argument('--desktop', action='store_true')
    args = parser.parse_args()
    if args.action == 'verify':
        try:
            verify_before_chrome()
            return 0
        except (OSError, ValueError, KeyError, Refused):
            print('Browser download storage unavailable.', file=sys.stderr)
            return 1
    if os.geteuid() != 0:
        return 1
    try:
        budget = decode_budget(Path('/proc/cmdline').read_text())
        if STATUS.exists():
            try:
                existing = verify_before_chrome()
                if existing['budget_digest'] == budget_digest(budget):
                    return 0
            except (OSError, ValueError, KeyError, Refused):
                pass
        # Desktop home is recursively bound only after this early setup.
        storage = LinuxStorage(alias=None)
        value = prepare(storage, budget)
        record = private_read(storage.folder / 'record.json')
        # The budget that B was prepared with: on a grown disk it is the budget of the former size.
        budget = checked_budget(record['budget'])
        value = {'result': value, 'layout': {'desktop': args.desktop, 'budget': budget_mapping(budget),
                 'device': storage.target.stat().st_dev, 'byte_capacity': budget.downloads_allocation_bytes,
                 'inode_capacity': record['inode_capacity']}}
    except (OSError, ValueError, KeyError, Refused, subprocess.SubprocessError) as exc:
        reason = str(exc) if isinstance(exc, (Refused, ValueError)) and str(exc) in {
            'invalid-context', 'busy-or-changed', 'unsafe-layout', 'existing-downloads-exceed-budget',
            'protected-headroom-unavailable', 'storage-unavailable', 'ambiguous-layout', 'preparation-required'} else 'storage-unavailable'
        result = ({'outcome': 'preparation-required'} if reason == 'preparation-required'
                  else {'outcome': 'refused', 'reason': reason})
        value = {'result': result, 'layout': {}}
    temporary = STATUS.with_suffix('.pending')
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
    details = os.fstat(descriptor)
    if not stat.S_ISREG(details.st_mode) or details.st_uid != 0 or details.st_nlink != 1:
        os.close(descriptor)
        return 1
    os.fchmod(descriptor, 0o644); os.ftruncate(descriptor, 0)
    with os.fdopen(descriptor, 'w') as stream:
        json.dump(value, stream, sort_keys=True); stream.flush(); os.fsync(stream.fileno())
    os.replace(temporary, STATUS)
    sync_dir(STATUS.parent)
    return 0 if value['result']['outcome'] == 'ready' else 1


if __name__ == '__main__':
    sys.exit(main())
