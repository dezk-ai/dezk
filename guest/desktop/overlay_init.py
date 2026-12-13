#!/usr/bin/python3
"""Build the guest OverlayFS root before starting systemd."""

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import time


MARKER = ".agent-platform-overlay.json"
MARKER_BYTES = b'{"format":"overlayfs-v1","schema":1}\n'
MARKER_LIMIT = 256
REPAIR_KEY = "agent_platform.repair"
REPAIR_MODE = "system-v1"
# The host names the lower image digest on each boot. A changed image
# clears the writable system layer, so no upper file hides a patched lower file.
LOWER_KEY = "agent_platform.lower"
LOWER_RECORD = "lower"
PRESERVE_MANIFEST = Path("/etc/agent-platform/overlay-preserve.json")
PRESERVE_MANIFEST_LIMIT = 16384
PRESERVE_ENTRY_LIMIT = 16
PRESERVE_PRIMARY_LIMIT = 1024 * 1024
PRESERVE_OPTIONAL_LIMIT = 65536
RESERVED_WORKSPACE_NAMES = frozenset({MARKER, "system", "home", "profile", "lost+found"})
WORKSPACE = Path("/mnt/agent-platform/workspace")
LOWER = Path("/mnt/agent-platform/lower")
NEWROOT = Path("/mnt/agent-platform/newroot")
OLDROOT = Path("/.oldroot")
OVERLAY_OPTIONS = (
    "lowerdir=/mnt/agent-platform/lower,"
    "upperdir=/mnt/agent-platform/workspace/system/upper,"
    "workdir=/mnt/agent-platform/workspace/system/work,"
    "index=off,metacopy=off,redirect_dir=off,xino=off"
)
STAGES = (
    "preflight",
    "make_private",
    "mount_dev",
    "mount_proc",
    "mount_sys",
    "bind_lower",
    "mount_workspace",
    "prepare_workspace",
    "mount_overlay",
    "pivot_root",
    "mount_run",
    "move_dev",
    "move_proc",
    "move_sys",
    "move_lower",
    "move_workspace",
    "bind_home",
    "unmount_oldroot",
    "verify",
    "exec_init",
)


class OverlayBootstrapError(RuntimeError):
    """The immutable guest root could not be assembled safely."""


def repair_mode(command_line):
    """Return the one supported host-selected repair mode or normal boot."""
    if type(command_line) is not str:
        raise OverlayBootstrapError("kernel command line is invalid")
    values = [part for part in command_line.split()
              if part == REPAIR_KEY or part.startswith(REPAIR_KEY + "=")]
    if not values:
        return None
    expected = REPAIR_KEY + "=" + REPAIR_MODE
    if len(values) != 1 or values[0] != expected:
        raise OverlayBootstrapError("guest repair mode is invalid")
    return REPAIR_MODE


def lower_digest(command_line):
    """Return the host-named lower image digest, or None on an older host."""
    if type(command_line) is not str:
        raise OverlayBootstrapError("kernel command line is invalid")
    values = [part for part in command_line.split()
              if part == LOWER_KEY or part.startswith(LOWER_KEY + "=")]
    if not values:
        return None
    digest = values[0][len(LOWER_KEY) + 1:]
    if (len(values) != 1 or len(digest) != 64
            or any(character not in "0123456789abcdef" for character in digest)):
        raise OverlayBootstrapError("guest lower image digest is invalid")
    return digest


def _recorded_lower(path):
    """The digest of the image that last prepared this layer, or None."""
    try:
        details = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(details.st_mode) or details.st_size != 65:
        return None
    text = path.read_bytes().decode("ascii", "replace")
    return text[:64] if text.endswith("\n") else None


def _record_lower(path, digest):
    temporary = path.with_name(path.name + ".new")
    temporary.unlink(missing_ok=True)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        os.write(descriptor, (digest + "\n").encode("ascii"))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    os.replace(temporary, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _closed_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise OverlayBootstrapError("duplicate marker field")
        result[key] = value
    return result


def _read_marker(path, owner_uid, owner_gid):
    try:
        before = path.lstat()
    except OSError as error:
        raise OverlayBootstrapError("marker cannot be inspected safely") from error
    if not stat.S_ISREG(before.st_mode):
        raise OverlayBootstrapError("marker is not regular")
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        raise OverlayBootstrapError("marker cannot be opened safely") from error
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode):
            raise OverlayBootstrapError("marker is not regular")
        if (details.st_nlink != 1 or details.st_uid != owner_uid
                or details.st_gid != owner_gid):
            raise OverlayBootstrapError("marker ownership is invalid")
        if stat.S_IMODE(details.st_mode) != 0o600:
            raise OverlayBootstrapError("marker mode is invalid")
        if details.st_size > MARKER_LIMIT:
            raise OverlayBootstrapError("marker is too large")
        value = os.read(descriptor, MARKER_LIMIT + 1)
        if len(value) != details.st_size:
            raise OverlayBootstrapError("marker changed while read")
    finally:
        os.close(descriptor)
    try:
        parsed = json.loads(value, object_pairs_hook=_closed_object)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise OverlayBootstrapError("marker is malformed") from error
    if type(parsed) is not dict or set(parsed) != {"format", "schema"}:
        raise OverlayBootstrapError("marker schema is invalid")
    if parsed != {"format": "overlayfs-v1", "schema": 1}:
        raise OverlayBootstrapError("marker format is invalid")
    if value != MARKER_BYTES:
        raise OverlayBootstrapError("marker encoding is not canonical")


def _write_marker(path):
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o600,
    )
    try:
        written = 0
        while written < len(MARKER_BYTES):
            count = os.write(descriptor, MARKER_BYTES[written:])
            if count <= 0:
                raise OverlayBootstrapError("marker write failed")
            written += count
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _require_directory(path, uid, gid, mode, *, create):
    try:
        details = path.lstat()
    except FileNotFoundError as exc:
        if not create:
            raise OverlayBootstrapError("workspace directory is missing") from exc
        path.mkdir(mode=mode)
        os.chown(path, uid, gid)
        os.chmod(path, mode)
        details = path.lstat()
    if not stat.S_ISDIR(details.st_mode):
        raise OverlayBootstrapError("workspace entry is not a directory")
    if details.st_uid != uid or details.st_gid != gid:
        raise OverlayBootstrapError("workspace directory ownership is invalid")
    if stat.S_IMODE(details.st_mode) != mode:
        raise OverlayBootstrapError("workspace directory mode is invalid")


def _fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _read_owned_file(path, owner_uid, limit):
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return None
    try:
        details = os.fstat(descriptor)
        if (not stat.S_ISREG(details.st_mode) or details.st_uid != owner_uid
                or not 0 < details.st_size <= limit):
            return None
        chunks = []
        total = 0
        while total <= limit:
            chunk = os.read(descriptor, (limit + 1) - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total != details.st_size:
            return None
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(descriptor)


def _write_owned_file(path, data, owner_uid, owner_gid):
    temporary = path.with_name(path.name + ".new")
    temporary.unlink(missing_ok=True)
    descriptor = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o600,
    )
    try:
        os.fchown(descriptor, owner_uid, owner_gid)
        os.fchmod(descriptor, 0o600)
        written = 0
        while written < len(data):
            count = os.write(descriptor, data[written:])
            if count <= 0:
                raise OSError("short write")
            written += count
        os.fsync(descriptor)
    except BaseException:
        os.close(descriptor)
        temporary.unlink(missing_ok=True)
        raise
    os.close(descriptor)
    os.replace(temporary, path)


def _safe_segment(value):
    return (
        isinstance(value, str)
        and value not in ("", ".", "..")
        and "/" not in value
        and "\x00" not in value
    )


def _load_preserve_entries(manifest_path, owner_uid):
    if manifest_path is None:
        return ()
    raw = _read_owned_file(manifest_path, owner_uid, PRESERVE_MANIFEST_LIMIT)
    if raw is None:
        return ()
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return ()
    if not isinstance(parsed, list) or len(parsed) > PRESERVE_ENTRY_LIMIT:
        return ()
    entries = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        source, target, primary = item.get("source"), item.get("target"), item.get("primary")
        optional = item.get("optional", [])
        if not isinstance(source, str) or not _safe_segment(target) or not _safe_segment(primary):
            continue
        if not target.startswith(".") or target in RESERVED_WORKSPACE_NAMES:
            continue
        source_parts = tuple(source.split("/"))
        if not source_parts or not all(_safe_segment(part) for part in source_parts):
            continue
        if not isinstance(optional, list) or len(optional) > PRESERVE_ENTRY_LIMIT:
            continue
        optional_names = tuple(name for name in optional if _safe_segment(name) and name != primary)
        if len(optional_names) != len(optional):
            continue
        entries.append((source_parts, target, primary, optional_names))
    return tuple(entries)


def _preserve_declared_state(workspace, upper, owner_uid, owner_gid, manifest_path):
    """Migrate declared legacy state out of system/upper before an image clear."""
    created_target = False
    for source_parts, target, primary, optional_names in _load_preserve_entries(manifest_path, owner_uid):
        legacy_dir = upper
        valid_source = True
        for part in source_parts:
            legacy_dir = legacy_dir / part
            try:
                info = legacy_dir.lstat()
            except OSError:
                valid_source = False
                break
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner_uid:
                valid_source = False
                break
        if not valid_source:
            continue
        primary_bytes = _read_owned_file(legacy_dir / primary, owner_uid, PRESERVE_PRIMARY_LIMIT)
        if primary_bytes is None:
            continue
        target_dir = workspace / target
        try:
            info = target_dir.lstat()
        except FileNotFoundError:
            target_dir.mkdir(mode=0o700)
            os.chown(target_dir, owner_uid, owner_gid)
            os.chmod(target_dir, 0o700)
            created_target = True
        except OSError:
            continue
        else:
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != owner_uid
                    or info.st_gid != owner_gid or stat.S_IMODE(info.st_mode) != 0o700):
                continue
        target_primary = target_dir / primary
        try:
            target_primary.lstat()
            continue
        except FileNotFoundError:
            pass
        except OSError:
            continue
        wrote_optional = False
        for name in optional_names:
            dst = target_dir / name
            try:
                dst.lstat()
                continue
            except FileNotFoundError:
                pass
            except OSError:
                continue
            meta = _read_owned_file(legacy_dir / name, owner_uid, PRESERVE_OPTIONAL_LIMIT)
            if meta is not None:
                _write_owned_file(dst, meta, owner_uid, owner_gid)
                wrote_optional = True
        if wrote_optional:
            _fsync_directory(target_dir)
        # Write the primary file last so it acts as the commit marker across crashes.
        _write_owned_file(target_primary, primary_bytes, owner_uid, owner_gid)
        _fsync_directory(target_dir)
    if created_target:
        # Persist the new workspace directory entry before clearing system/upper.
        _fsync_directory(workspace)


def _clear_directory(path):
    for entry in path.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    _fsync_directory(path)


def prepare_workspace(path=WORKSPACE, *, owner_uid=0, owner_gid=0,
                      user_uid=1000, user_gid=1000,
                      stat_function=os.stat, repair=None, lower=None,
                      preserve_manifest=PRESERVE_MANIFEST):
    """Validate or initialize the guest-private, identity-free overlay layout.

    With ``lower``, a layer that another image prepared, or that has no record,
    is cleared before the new image's record is written."""
    if repair is not None and repair != REPAIR_MODE:
        raise OverlayBootstrapError("guest repair mode is invalid")
    path = Path(path)
    marker = path / MARKER
    initializing = False
    try:
        marker.lstat()
    except FileNotFoundError as exc:
        if repair == REPAIR_MODE:
            raise OverlayBootstrapError("repair requires an existing workspace layout") from exc
        entries = list(path.iterdir())
        if any(entry.name != "lost+found" for entry in entries):
            raise OverlayBootstrapError("unformatted workspace is not empty") from exc
        if entries:
            details = entries[0].lstat()
            if not stat.S_ISDIR(details.st_mode):
                raise OverlayBootstrapError("lost+found is not a directory") from exc
        _write_marker(marker)
        initializing = True
    _read_marker(marker, owner_uid, owner_gid)
    # OverlayFS permission checks still require guest processes to traverse the
    # root-owned upper path after the desktop drops to uid 1000.
    _require_directory(path / "system", owner_uid, owner_gid, 0o711,
                       create=initializing)
    _require_directory(path / "system" / "upper", owner_uid, owner_gid, 0o711,
                       create=initializing)
    _require_directory(path / "system" / "work", owner_uid, owner_gid, 0o700,
                       create=initializing)
    _require_directory(path / "home", user_uid, user_gid, 0o700,
                       create=initializing)
    _require_directory(path / "profile", user_uid, user_gid, 0o700,
                       create=initializing)
    upper = path / "system" / "upper"
    work = path / "system" / "work"
    workspace_device = stat_function(path).st_dev
    if stat_function(upper).st_dev != workspace_device:
        raise OverlayBootstrapError("overlay upper directory crosses filesystems")
    if stat_function(work).st_dev != workspace_device:
        raise OverlayBootstrapError("overlay work directory crosses filesystems")
    record = path / "system" / LOWER_RECORD
    changed = lower is not None and _recorded_lower(record) != lower
    if repair == REPAIR_MODE or changed:
        _preserve_declared_state(path, upper, owner_uid, owner_gid, preserve_manifest)
        _clear_directory(upper)
    if changed:
        # The record follows the clear, so a boot that stops between them clears again.
        _record_lower(record, lower)
    _clear_directory(work)
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class SystemOperations:
    """Fixed production operations for the guest PID-one bootstrap."""

    _environment = {
        "HOME": "/",
        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
        "TERM": "linux",
    }

    @staticmethod
    def _command(*arguments, capture=False):
        return subprocess.run(
            arguments,
            check=True,
            close_fds=True,
            env=SystemOperations._environment,
            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=capture,
        )

    @staticmethod
    def _existing_directory(path):
        details = path.lstat()
        if not stat.S_ISDIR(details.st_mode):
            raise OverlayBootstrapError("required path is not a directory")

    def preflight(self):
        if os.getpid() != 1 or os.geteuid() != 0:
            raise OverlayBootstrapError("bootstrap must be root PID one")
        for path in (LOWER, WORKSPACE, NEWROOT, OLDROOT):
            self._existing_directory(path)

    def make_private(self):
        self._command("/usr/bin/mount", "--make-rprivate", "/")

    def mount_dev(self):
        # CONFIG_DEVTMPFS_MOUNT mounted /dev before PID one was invoked.
        self._command("/usr/bin/mount", "-t", "devtmpfs", "-o", "remount,nosuid", "devtmpfs", "/dev")

    def mount_proc(self):
        self._command("/usr/bin/mount", "-t", "proc", "-o", "nosuid,nodev,noexec", "proc", "/proc")

    def mount_sys(self):
        self._command("/usr/bin/mount", "-t", "sysfs", "-o", "nosuid,nodev,noexec", "sysfs", "/sys")

    def bind_lower(self):
        self._command("/usr/bin/mount", "--bind", "/", str(LOWER))
        self._command("/usr/bin/mount", "-o", "remount,bind,ro", str(LOWER))

    def mount_workspace(self):
        details = os.stat("/dev/vdb", follow_symlinks=False)
        if not stat.S_ISBLK(details.st_mode):
            raise OverlayBootstrapError("workspace device is not a block device")
        self._command("/usr/bin/mount", "-t", "ext4", "-o", "rw,nodev", "/dev/vdb", str(WORKSPACE))

    def prepare_workspace(self):
        command_line = Path("/proc/cmdline").read_text()
        mode = repair_mode(command_line)
        self.repair = mode
        prepare_workspace(repair=mode, lower=lower_digest(command_line))

    def mount_overlay(self):
        self._command("/usr/bin/mount", "-t", "overlay", "overlay", "-o", OVERLAY_OPTIONS, str(NEWROOT))

    def pivot_root(self):
        put_old = NEWROOT / OLDROOT.relative_to("/")
        self._existing_directory(put_old)
        self._command("/usr/sbin/pivot_root", str(NEWROOT), str(put_old))
        os.chdir("/")

    def mount_run(self):
        self._existing_directory(Path("/run"))
        self._command("/usr/bin/mount", "-t", "tmpfs", "-o", "nosuid,nodev,mode=0755", "tmpfs", "/run")
        Path("/run/agent-platform/lower").mkdir(parents=True)
        Path("/run/workspace").mkdir()

    def _move(self, source, target):
        self._existing_directory(Path(source))
        self._existing_directory(Path(target))
        self._command("/usr/bin/mount", "--move", source, target)

    def move_dev(self):
        self._move("/.oldroot/dev", "/dev")

    def move_proc(self):
        self._move("/.oldroot/proc", "/proc")

    def move_sys(self):
        self._move("/.oldroot/sys", "/sys")

    def move_lower(self):
        self._move("/.oldroot/mnt/agent-platform/lower", "/run/agent-platform/lower")

    def move_workspace(self):
        self._move("/.oldroot/mnt/agent-platform/workspace", "/run/workspace")

    def bind_home(self):
        self._existing_directory(Path("/run/workspace/home"))
        self._existing_directory(Path("/home/ubuntu"))
        if not getattr(self, "repair", None):
            # PID one runs before systemd can start another workspace writer.
            # Refusal leaves desktop file access available for existing controls.
            subprocess.run(["/usr/bin/python3", "/opt/browser-downloads.py", "prepare", "--desktop"], check=False)
        self._command("/usr/bin/mount", "--rbind", "/run/workspace/home", "/home/ubuntu")

    def unmount_oldroot(self):
        # The running Python PID one was loaded from the old root, so the
        # kernel retains references until systemd replaces it.
        # Detach the old root from the namespace after every required mount
        # has moved out; the read-only lower bind remains at its fixed path.
        self._command("/usr/bin/umount", "--lazy", "/.oldroot")

    def _filesystem(self, target):
        result = self._command(
            "/usr/bin/findmnt", "--noheadings", "--output", "FSTYPE", "--target", target,
            capture=True,
        )
        return result.stdout.strip()

    def verify(self):
        if self._filesystem("/") != "overlay":
            raise OverlayBootstrapError("root filesystem is not overlay")
        if self._filesystem("/run/workspace") != "ext4":
            raise OverlayBootstrapError("workspace filesystem is not ext4")
        marker = b"OVERLAY_REPAIR_READY\n" if getattr(self, "repair", None) else b"OVERLAY_ROOT_READY\n"
        self._console(marker)

    def timing(self, seconds):
        """The slowest stages on the console, because this runs before any log."""
        slowest = sorted(seconds.items(), key=lambda pair: -pair[1])[:4]
        line = " ".join(f"{name}={value:.2f}" for name, value in slowest)
        self._console(f"OVERLAY_ROOT_TIMES total={sum(seconds.values()):.2f} {line}\n".encode("ascii"))

    def exec_init(self):
        os.execve("/sbin/init", ["/sbin/init"], self._environment)

    @staticmethod
    def _console(message):
        for candidate in ("/dev/console", "/.oldroot/dev/console"):
            try:
                descriptor = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CLOEXEC | os.O_NOCTTY | os.O_NOFOLLOW,
                )
            except OSError:
                continue
            try:
                try:
                    os.write(descriptor, message[:96])
                except OSError:
                    continue
            finally:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
            return

    def fail(self, stage):
        try:
            self._console(("OVERLAY_ROOT_FAILED stage=" + stage + "\n").encode("ascii"))
        except BaseException:
            pass
        try:
            os.sync()
        except BaseException:
            pass
        try:
            try:
                self._command("/usr/sbin/poweroff", "-f")
            except BaseException:
                pass
        finally:
            os._exit(127)


def run(operations):
    """Run the fixed state machine and stop before systemd after any failure."""
    seconds = {}
    for stage in STAGES:
        started = time.monotonic()
        try:
            if stage == "exec_init" and hasattr(operations, "timing"):
                try:
                    operations.timing(seconds)
                except Exception:
                    pass  # A diagnostic never stops a boot.
            getattr(operations, stage)()
        except BaseException:
            operations.fail(stage)
            return False
        seconds[stage] = time.monotonic() - started
    return True


def main():
    run(SystemOperations())


if __name__ == "__main__":
    main()
