"""Synthetic-data dm-crypt backend with an injected key-service interface.

The runner injects the key service. This does not implement a separate key service,
block integrity, automatic authority expiry, or the erasure of copies.
"""

import json
import array
import errno
import hashlib
import fcntl
import os
from pathlib import Path
import re
import stat
import subprocess
from uuid import UUID, uuid4, uuid5

from .desktop_authority import canonical_bytes
from .firecracker import JailerBackend, ProviderDenied, durable_json


class DiskGrowFailed(ProviderDenied):
    """A disk grow failed. rolled_back says whether the disk is again exactly
    its old bytes with its old filesystem, so the boot may use it."""

    def __init__(self, message, *, rolled_back):
        super().__init__(message)
        self.rolled_back = rolled_back


class EncryptedJailerBackend(JailerBackend):
    image_revision = JailerBackend.image_revision + ":dmcrypt-xts-v1"
    DISK_BYTES = 64 * 1024 * 1024
    REPAIR_CLONE_WINDOW_BYTES = 16 * 1024 * 1024
    # The steps that a launcher adds to a disk retirement, or None. ``before(backend, state)`` runs before the key
    # retirement and can refuse it; ``after(backend, state)`` runs after the key retirement.
    retirement = None

    def __init__(self, root, artifacts, keys, *, disk_root=None,
                 require_disk_writeback_isolation=False):
        super().__init__(root, artifacts, disk_root=disk_root,
                         require_disk_writeback_isolation=require_disk_writeback_isolation)
        self.keys = keys

    def disk(self, state):
        root = getattr(self, "disk_root", self.root / "disks")
        return root / f"{state['owner']['workspace']}-{state['disk_generation']}.crypt"

    def binding(self, state):
        return {"class": "workspace-key", "owner": state["owner"],
                "disk_generation": state["disk_generation"]}

    def envelope_path(self, state):
        return self.root / "wrapped-keys" / f"{state['owner']['workspace']}-{state['disk_generation']}.json"

    def envelope(self, state):
        try:
            envelope = json.loads(self.envelope_path(state).read_text())
            if envelope["binding"] != self.binding(state):
                raise ValueError
            return envelope
        except (OSError, KeyError, ValueError, TypeError) as exc:
            raise ProviderDenied("Owned key unavailable.") from exc

    @staticmethod
    def cryptsetup(arguments, key=None):
        # Never expose raw keys through arguments, environment, disk, or logs.
        result = subprocess.run(["/usr/sbin/cryptsetup", *arguments], input=key,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        if result.returncode:
            raise ProviderDenied("Host encryption operation failed.")
        return result.stdout

    def mapping_name(self, state, *, creating=False, growing=False):
        if growing:
            suffix = f"x{state['disk_generation']}"
        else:
            suffix = f"d{state['disk_generation']}" if creating else f"g{state['generation']}"
        return f"apm-{state['owner']['workspace']}-{suffix}"

    @staticmethod
    def repair_key_request(state, purpose):
        authority = state.get("repair_custody")
        if authority is None:
            return None
        if not isinstance(authority, dict):
            raise ProviderDenied("Repair key authority unavailable.")
        return {**authority, "purpose": purpose}

    @staticmethod
    def new_key_handle(state, repair):
        if repair is None:
            return str(uuid4())
        namespace = UUID(repair["command_id"])
        return str(uuid5(namespace, f"repair-disk-key:{state['disk_generation']}"))

    def open_mapping(self, state, *, creating=False, readonly=False, growing=False):
        name = self.mapping_name(state, creating=creating, growing=growing)
        target = Path("/dev/mapper") / name
        if target.exists():
            raise ProviderDenied("Mapping already exists; fence before recovery.")
        purpose = "clone-source-readonly" if readonly else "candidate-resolve"
        repair = self.repair_key_request(state, purpose)
        if repair is None:
            key = self.keys.resolve(self.envelope(state), self.binding(state))
        else:
            key = self.keys.resolve(self.envelope(state), self.binding(state), repair=repair)
        try:
            arguments = ["open"]
            if readonly:
                arguments.append("--readonly")
            if not (readonly or creating or growing):
                # ADR 0240: only the boot mapping passes the guest's discards to the
                # sparse host file; repair, grow and read-only mappings keep them off.
                arguments.append("--allow-discards")
            self.cryptsetup([*arguments, "--type", "plain", "--cipher", "aes-xts-plain64",
                            "--key-size", "512", "--hash", "plain", "--key-file", "-",
                            str(self.disk(state)), name], key)
        finally:
            del key
        try:
            # cryptsetup can inherit a stale read-only flag from a reused loop.
            # Never let a writable guest discover that only after its mount.
            with target.open('rb', buffering=0) as device:
                flag = array.array('i', [0])
                fcntl.ioctl(device.fileno(), 0x125E, flag, True)  # BLKROGET
            if bool(flag[0]) != readonly:
                raise ProviderDenied('Encrypted disk mapping access mode conflicts.')
        except Exception:
            self.close_mapping(name)
            raise
        return target

    def close_mapping(self, name):
        if (Path("/dev/mapper") / name).exists():
            self.cryptsetup(["close", name])

    def new_disk_bytes(self, state):
        """The bytes of a disk created for this state."""
        return self.DISK_BYTES

    def disk_sizes(self):
        """Every byte count a disk of this provider may have."""
        return frozenset({self.DISK_BYTES})

    def create_disk(self, state, size=None):
        self._check_disk_writeback()
        size = self.new_disk_bytes(state) if size is None else size
        if type(size) is not int or size not in self.disk_sizes():
            raise ProviderDenied("Invalid encrypted disk size.")
        path = self.envelope_path(state)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        if not path.exists():
            repair = self.repair_key_request(state, "candidate-create")
            if repair is None:
                envelope = self.keys.create(self.new_key_handle(state, repair), self.binding(state))
            else:
                envelope = self.keys.create(
                    self.new_key_handle(state, repair), self.binding(state), repair=repair
                )
            durable_json(path, envelope)
        # Existing ciphertext is adopted only after its host-owned completion record.
        complete = path.with_suffix(".complete")
        disk = self.disk(state)
        if complete.exists():
            return self.disk_identity(state)
        self.close_mapping(self.mapping_name(state, creating=True))
        with disk.open("wb") as out:
            # A sparse file: the host stores only the blocks the guest writes.
            out.truncate(size)
            out.flush()
            os.fsync(out.fileno())
        disk.chmod(0o600)
        mapping = self.open_mapping(state, creating=True)
        try:
            subprocess.run(["/usr/sbin/mkfs.ext4", "-q", "-F", str(mapping)], check=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        finally:
            self.close_mapping(self.mapping_name(state, creating=True))
        with disk.open("rb") as source:
            os.fsync(source.fileno())
        # No key bytes in the completion record or provider journal.
        durable_json(complete, {"key_handle": self.envelope(state)["handle"]})
        return self.disk_identity(state)

    def disk_identity(self, state):
        profile = self._check_disk_writeback()
        disk = self.disk(state)
        if not disk.is_file() or disk.is_symlink():
            raise ProviderDenied("Owned encrypted disk unavailable.")
        st = disk.stat()
        if st.st_uid != 0 or st.st_size not in self.disk_sizes() or st.st_mode & 0o077:
            raise ProviderDenied("Owned encrypted disk unavailable.")
        if profile is not None and f"{os.major(st.st_dev)}:{os.minor(st.st_dev)}" != profile["disk_device"]:
            raise ProviderDenied("Guest disk writeback isolation unavailable.")
        return {"device": st.st_dev, "inode": st.st_ino, "bytes": st.st_size,
                "key_handle": self.envelope(state)["handle"]}

    def repair_marker_path(self, state):
        return self.envelope_path(state).with_suffix(".repair-complete")

    @staticmethod
    def _identity_digest(identity):
        return hashlib.sha256(canonical_bytes(identity)).hexdigest()

    def _read_repair_marker(self, path):
        try:
            descriptor = os.open(
                path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
            )
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ProviderDenied("Repair clone marker unavailable.") from exc
        try:
            info = os.fstat(descriptor)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                    or info.st_size > 4096):
                raise ProviderDenied("Repair clone marker unavailable.")
            raw = os.read(descriptor, 4097)
            if len(raw) > 4096 or len(raw) != info.st_size:
                raise ProviderDenied("Repair clone marker unavailable.")
            def closed(pairs):
                value = {}
                for key, item in pairs:
                    if key in value:
                        raise ValueError
                    value[key] = item
                return value
            value = json.loads(raw, object_pairs_hook=closed)
            if canonical_bytes(value) != raw:
                raise ProviderDenied("Repair clone marker unavailable.")
            return value
        except (OSError, ValueError, TypeError) as exc:
            raise ProviderDenied("Repair clone marker unavailable.") from exc
        finally:
            os.close(descriptor)

    def clone_disk_for_repair(self, predecessor, candidate, binding_digest):
        """Re-encrypt one exact stopped disk into a distinct successor key."""
        if (type(binding_digest) is not str or len(binding_digest) != 64
                or any(character not in "0123456789abcdef" for character in binding_digest)
                or predecessor["owner"] != candidate["owner"]
                or predecessor["uid"] != candidate["uid"]
                or candidate["disk_generation"] <= predecessor["disk_generation"]):
            raise ProviderDenied("Repair clone binding unavailable.")
        self.reconcile_repair_clone(predecessor, candidate)
        source_identity = self.disk_identity(predecessor)
        size = source_identity["bytes"]
        candidate_identity = self.create_disk(candidate, size)
        if candidate_identity["bytes"] != size:
            raise ProviderDenied("Repair clone device size conflicts.")
        expected = {
            "schema": 1,
            "binding_digest": binding_digest,
            "source_identity_digest": self._identity_digest(source_identity),
            "candidate_identity_digest": self._identity_digest(candidate_identity),
            "bytes": size,
        }
        marker = self.repair_marker_path(candidate)
        retained = self._read_repair_marker(marker)
        if retained is not None:
            if retained != expected:
                raise ProviderDenied("Conflicting repair clone marker.")
            return candidate_identity

        source_name = self.mapping_name(predecessor)
        candidate_name = self.mapping_name(candidate, creating=True)
        source = target = None
        error = None
        try:
            source = self.open_mapping(predecessor, readonly=True)
            target = self.open_mapping(candidate, creating=True)
            source_fd = os.open(source, os.O_RDONLY | os.O_CLOEXEC)
            try:
                target_fd = os.open(target, os.O_WRONLY | os.O_CLOEXEC)
                try:
                    if (self.clone_device_size(source_fd) != size
                            or self.clone_device_size(target_fd) != size):
                        raise ProviderDenied("Repair clone device size conflicts.")
                    # Copy only what the source holds, so the successor stays
                    # sparse. A plain mapping has no header, so the regions of the source
                    # file that were ever written are the device regions to copy; a stopped
                    # computer is killed, so its ext4 block map is rarely trusted alone.
                    ranges = self.written_ranges(self.disk(predecessor), size)
                    used = self.used_block_ranges(source, size)
                    if used is not None:
                        ranges = self._intersect_ranges(ranges, used)
                    self._require_clone_space(candidate, sum(length for _, length in ranges))
                    self._copy_ranges(source_fd, target_fd, ranges)
                    os.fsync(target_fd)
                finally:
                    os.close(target_fd)
            finally:
                os.close(source_fd)
        except Exception as exc:
            error = exc
        finally:
            for name, opened in ((candidate_name, target), (source_name, source)):
                if opened is not None:
                    try:
                        self.close_mapping(name)
                    except Exception as exc:
                        if error is None:
                            error = exc
        if error is not None:
            from .volume_space import SpaceRefused
            if isinstance(error, SpaceRefused):
                raise error  # The operator sees the space it needs.
            raise ProviderDenied("Repair clone failed.") from error
        durable_json(marker, expected)
        return candidate_identity

    def _copy_ranges(self, source_fd, target_fd, ranges):
        """Copy byte ranges, keeping dirty device pages bounded during the copy."""
        pending = 0
        for start, length in ranges:
            offset, end = start, start + length
            while offset < end:
                block = os.pread(source_fd, min(1024 * 1024, end - offset), offset)
                if not block:
                    raise ProviderDenied("Repair clone ended early.")
                written = 0
                while written < len(block):
                    count = os.pwrite(target_fd, block[written:], offset + written)
                    if count <= 0:
                        raise ProviderDenied("Repair clone write failed.")
                    written += count
                offset += len(block)
                pending += len(block)
                if pending >= self.REPAIR_CLONE_WINDOW_BYTES:
                    self._clone_checkpoint(source_fd, target_fd)
                    pending = 0
        # The final fsync and marker still determine whether the clone is durable.
        self._clone_checkpoint(source_fd, target_fd)

    @staticmethod
    def _clone_checkpoint(source_fd, target_fd):
        os.fdatasync(target_fd)
        for descriptor in (source_fd, target_fd):
            os.posix_fadvise(descriptor, 0, 0, os.POSIX_FADV_DONTNEED)

    def _require_clone_space(self, candidate, needed):
        """Refuse a clone that would leave the disk volume without its reserve."""
        from .volume_space import require
        require(self.disk(candidate).parent, needed, "The repair clone")

    @staticmethod
    def written_ranges(path, size):
        """``[(offset, length)]`` of the regions of a sparse disk file that hold
        data, within ``size``. A hole was never written, so it holds no guest data.
        A file system without hole reports gives one range for the whole file."""
        descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            ranges, offset = [], 0
            while offset < size:
                try:
                    start = os.lseek(descriptor, offset, os.SEEK_DATA)
                except OSError as exc:
                    if exc.errno == errno.ENXIO:
                        break
                    return [(0, size)]
                if start >= size:
                    break
                end = min(os.lseek(descriptor, start, os.SEEK_HOLE), size)
                ranges.append((start, end - start))
                offset = end
            return ranges
        finally:
            os.close(descriptor)

    @staticmethod
    def _intersect_ranges(first, second):
        """The byte ranges that both sorted ``[(offset, length)]`` lists cover."""
        result, i, j = [], 0, 0
        while i < len(first) and j < len(second):
            low = max(first[i][0], second[j][0])
            high = min(first[i][0] + first[i][1], second[j][0] + second[j][1])
            if low < high:
                result.append((low, high - low))
            if first[i][0] + first[i][1] < second[j][0] + second[j][1]:
                i += 1
            else:
                j += 1
        return result

    @staticmethod
    def used_block_ranges(device, size):
        """``[(offset, length)]`` in bytes of the blocks a cleanly unmounted ext4
        filesystem on ``device`` uses, or None when the block map is not trusted."""
        try:
            output = subprocess.run(["/usr/sbin/dumpe2fs", str(device)], check=True, text=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        lines = output.splitlines()
        group = re.compile(r"Group \d+: \(Blocks ")
        first = next((index for index, line in enumerate(lines) if group.match(line)), None)
        if first is None:
            return None
        header = {}
        for line in lines[:first]:
            key, separator, value = line.partition(":")
            if separator:
                header[key.strip()] = value.strip()
        try:
            block, count, per_group = (int(header[key]) for key in ("Block size", "Block count", "Blocks per group"))
        except (KeyError, ValueError):
            return None
        # A journal that still needs recovery may hold blocks the bitmaps do not show yet.
        if (header.get("Filesystem state") != "clean" or "needs_recovery" in header.get("Filesystem features", "").split()
                or block <= 0 or count <= 0 or count * block > size):
            return None
        free, groups, expected = [], 0, None
        for line in lines[first:]:
            text = line.strip()
            if group.match(line):
                groups += 1
            counted = re.match(r"(\d+) free blocks,", text)
            if counted:
                expected = int(counted.group(1))
            elif text.startswith("Free blocks:"):
                listed = []
                for item in filter(None, (part.strip() for part in text.partition(":")[2].split(","))):
                    low, _, high = item.partition("-")
                    if not low.isdigit() or high and not high.isdigit():
                        return None
                    listed.append((int(low), int(high or low)))
                if expected is None or sum(high - low + 1 for low, high in listed) != expected:
                    return None
                free.extend(listed)
                expected = None
        if groups != -(-count // per_group):
            return None
        used, cursor = [], 0
        for low, high in sorted(free):
            if low < cursor or high >= count:
                return None
            if low > cursor:
                used.append((cursor * block, (low - cursor) * block))
            cursor = high + 1
        if cursor < count:
            used.append((cursor * block, (count - cursor) * block))
        return used

    @staticmethod
    def clone_device_size(descriptor):
        if not stat.S_ISBLK(os.fstat(descriptor).st_mode):
            raise ProviderDenied("Repair clone device unavailable.")
        try:
            return int.from_bytes(fcntl.ioctl(descriptor, 0x80081272, b"\0" * 8), "little")
        except OSError as exc:
            raise ProviderDenied("Repair clone device unavailable.") from exc

    def reconcile_repair_clone(self, predecessor, candidate):
        """Close only the two exact clone mappings retained by a crashed copy."""
        if (predecessor["owner"] != candidate["owner"]
                or candidate["disk_generation"] <= predecessor["disk_generation"]):
            raise ProviderDenied("Repair clone reconciliation unavailable.")
        for name in (
            self.mapping_name(candidate, creating=True),
            self.mapping_name(predecessor),
        ):
            self.close_mapping(name)

    GROW_TOOL_SECONDS = 300

    def _grow_tool(self, arguments, *, accept=(0,)):
        result = subprocess.run(arguments, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=self.GROW_TOOL_SECONDS)
        if result.returncode not in accept:
            raise ProviderDenied("Disk grow tool failed.")
        return result.stdout

    def filesystem_bytes(self, mapping):
        """The ext4 size its superblock records, not the device size."""
        fields = {}
        for line in self._grow_tool(["/usr/sbin/dumpe2fs", "-h", str(mapping)]).decode(
                errors="replace").splitlines():
            key, _, value = line.partition(":")
            fields[key.strip()] = value.strip()
        try:
            return int(fields["Block count"]) * int(fields["Block size"])
        except (KeyError, ValueError) as exc:
            raise ProviderDenied("Disk filesystem size unavailable.") from exc

    def _truncate_disk(self, disk, size):
        with disk.open("r+b") as out:
            out.truncate(size)
            out.flush()
            os.fsync(out.fileno())

    def grow_disk(self, state, old_bytes, new_bytes):
        """Grow one fenced disk offline: extend the sparse file, resize the
        dm-crypt mapping, check and grow ext4. The caller holds the workspace
        lock. A repeat after success or a crash finishes
        the same grow. A failure restores the old bytes when the filesystem
        still fits them; otherwise it is not rolled back and the boot is refused.
        This is host code acting on a host file; the guest takes no part."""
        if (type(old_bytes) is not int or type(new_bytes) is not int
                or not 0 < old_bytes < new_bytes or new_bytes not in self.disk_sizes()):
            raise ProviderDenied("Invalid disk grow.")
        self._check_disk_writeback()
        disk = self.disk(state)
        if not disk.is_file() or disk.is_symlink():
            raise ProviderDenied("Owned encrypted disk unavailable.")
        st = disk.stat()
        if st.st_uid != 0 or st.st_mode & 0o077 or st.st_size not in (old_bytes, new_bytes):
            raise ProviderDenied("Owned encrypted disk unavailable.")
        name = self.mapping_name(state, growing=True)
        # A crashed grow may have left its own mapping; nothing else uses this name.
        self.close_mapping(name)
        # On a repeated grow the file is already at new_bytes and ext4 may already
        # have grown in the earlier attempt, so rollback must verify filesystem size
        # before truncating back to old_bytes.
        resized = st.st_size > old_bytes
        if st.st_size < new_bytes:
            # The guest can fill the added bytes, so the volume must hold them and its reserve.
            # Nothing has changed yet, so the computer boots on its old disk.
            from .volume_space import SpaceRefused, require
            try:
                require(disk.parent, new_bytes - st.st_size, "The disk grow")
            except SpaceRefused as exc:
                raise DiskGrowFailed(str(exc), rolled_back=True) from exc
        try:
            if st.st_size < new_bytes:
                self._truncate_disk(disk, new_bytes)
            mapping = self.open_mapping(state, growing=True)
            try:
                self.cryptsetup(["resize", name])
                # resize2fs needs a freshly checked filesystem; 1 means errors were fixed.
                self._grow_tool(["/usr/sbin/e2fsck", "-f", "-p", str(mapping)], accept=(0, 1))
                resized = True
                self._grow_tool(["/usr/sbin/resize2fs", str(mapping)])
                if self.filesystem_bytes(mapping) != new_bytes:
                    raise ProviderDenied("Disk filesystem did not reach its size.")
            finally:
                self.close_mapping(name)
            with disk.open("rb") as source:
                os.fsync(source.fileno())
        except Exception as exc:
            raise DiskGrowFailed("Disk grow failed.",
                                 rolled_back=self._roll_back_grow(state, disk, name, old_bytes, resized)) from exc
        identity = self.disk_identity(state)
        if identity["bytes"] != new_bytes:
            raise DiskGrowFailed("Disk grow failed.", rolled_back=False)
        return identity

    def _roll_back_grow(self, state, disk, name, old_bytes, resized):
        """Truncate back to the old bytes only when ext4 still fits in them."""
        try:
            self.close_mapping(name)
            if resized:
                mapping = self.open_mapping(state, growing=True)
                try:
                    if self.filesystem_bytes(mapping) > old_bytes:
                        return False
                finally:
                    self.close_mapping(name)
            if disk.stat().st_size > old_bytes:
                self._truncate_disk(disk, old_bytes)
            return disk.stat().st_size == old_bytes
        except Exception:
            return False

    def attach_disk(self, state, target):
        mapping = self.open_mapping(state)
        st = mapping.stat()
        os.mknod(target, stat.S_IFBLK | 0o600, st.st_rdev)
        os.chown(target, state["uid"], state["uid"])

    def fence(self, state):
        # Compute must stop before its decryption mapping is removed.
        super().fence(state)
        self.close_mapping(self.mapping_name(state))

    def jail_resources_absent(self, state):
        mapping = Path('/dev/mapper') / self.mapping_name(state)
        return (super().jail_resources_absent(state)
                and not mapping.exists() and not mapping.is_symlink())

    def retire_disk(self, state):
        prefix = f"apm-{state['owner']['workspace']}-"
        if any(path.name.startswith(prefix) for path in Path("/dev/mapper").iterdir()):
            raise ProviderDenied("Active mapping prevents key retirement.")
        retirement = self.retirement
        if retirement is not None:
            retirement.before(self, state)
        repair = state.get("repair_custody")
        purpose = None
        if repair is not None:
            generation = state["disk_generation"]
            if generation == repair.get("source_disk_generation"):
                purpose = "predecessor-retire"
            elif generation == repair.get("candidate_disk_generation"):
                purpose = "candidate-retire"
            else:
                raise ProviderDenied("Repair key retirement unavailable.")
        if purpose is None:
            self.keys.retire(self.envelope(state), self.binding(state))
        else:
            self.keys.retire(
                self.envelope(state), self.binding(state),
                repair=self.repair_key_request(state, purpose),
            )
        if retirement is not None:
            retirement.after(self, state)
        # A backend without a retirement step (a diagnostic profile) retains bytes for forbidden-reopen tests.
