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
    except FileNotFoundError:
        if not create:
            raise OverlayBootstrapError("workspace directory is missing")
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


def _clear_directory(path):
    for entry in path.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def prepare_workspace(path=WORKSPACE, *, owner_uid=0, owner_gid=0,
                      user_uid=1000, user_gid=1000,
                      stat_function=os.stat, repair=None, lower=None):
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
    except FileNotFoundError:
        if repair == REPAIR_MODE:
            raise OverlayBootstrapError("repair requires an existing workspace layout")
        entries = list(path.iterdir())
        if any(entry.name != "lost+found" for entry in entries):
            raise OverlayBootstrapError("unformatted workspace is not empty")
        if entries:
            details = entries[0].lstat()
            if not stat.S_ISDIR(details.st_mode):
                raise OverlayBootstrapError("lost+found is not a directory")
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
