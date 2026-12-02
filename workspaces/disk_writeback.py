"""Fail-closed host storage profile checks for guest disk writeback isolation."""

from dataclasses import dataclass
import os
from pathlib import Path

from .firecracker import ProviderDenied


@dataclass(frozen=True)
class Mount:
    identifier: int
    device: str
    root: str
    point: Path
    options: frozenset
    filesystem: str
    super_options: frozenset


def _unescape(value):
    for encoded, decoded in ((r"\040", " "), (r"\011", "\t"),
                             (r"\012", "\n"), (r"\134", "\\")):
        value = value.replace(encoded, decoded)
    return value


def parse_mountinfo(raw):
    """Parse only the mount fields needed by the closed storage profile."""
    if not isinstance(raw, str) or not raw:
        raise ProviderDenied("Host mount profile unavailable.")
    mounts = []
    try:
        for line in raw.splitlines():
            before, after = line.split(" - ", 1)
            fields = before.split()
            tail = after.split()
            if len(fields) < 6 or len(tail) < 3:
                raise ValueError
            identifier = int(fields[0])
            device = fields[2]
            major, minor = device.split(":", 1)
            if identifier < 1 or int(major) < 0 or int(minor) < 0:
                raise ValueError
            point = Path(_unescape(fields[4]))
            if not point.is_absolute():
                raise ValueError
            mounts.append(Mount(
                identifier=identifier,
                device=device,
                root=_unescape(fields[3]),
                point=point,
                options=frozenset(fields[5].split(",")),
                filesystem=tail[0],
                super_options=frozenset(tail[2].split(",")),
            ))
    except (ValueError, TypeError, IndexError) as exc:
        raise ProviderDenied("Host mount profile unavailable.") from exc
    if not mounts or len({mount.identifier for mount in mounts}) != len(mounts):
        raise ProviderDenied("Host mount profile unavailable.")
    return tuple(mounts)


def _covering_mount(path, mounts):
    candidates = [mount for mount in mounts
                  if path == mount.point or path.is_relative_to(mount.point)]
    if not candidates:
        raise ProviderDenied("Host mount profile unavailable.")
    return max(candidates, key=lambda mount: len(mount.point.parts))


def _device(path, stat_path):
    try:
        value = stat_path(path).st_dev
        return f"{os.major(value)}:{os.minor(value)}"
    except (OSError, TypeError, ValueError) as exc:
        raise ProviderDenied("Host mount profile unavailable.") from exc


def disk_writeback_profile(control_root, disk_root, *, mountinfo=None, stat_path=os.stat):
    """Return a closed profile or deny storage that shares ordered writeback."""
    control = Path(control_root).absolute()
    disks = Path(disk_root).absolute()
    if not control.is_absolute() or not disks.is_absolute() or control == disks:
        raise ProviderDenied("Guest disk writeback isolation unavailable.")
    if mountinfo is None:
        try:
            mountinfo = Path("/proc/self/mountinfo").read_text()
        except OSError as exc:
            raise ProviderDenied("Host mount profile unavailable.") from exc
    mounts = parse_mountinfo(mountinfo)
    control_mount = _covering_mount(control, mounts)
    disk_mount = _covering_mount(disks, mounts)
    if (_device(control, stat_path) != control_mount.device
            or _device(disks, stat_path) != disk_mount.device
            or "rw" not in disk_mount.options):
        raise ProviderDenied("Guest disk writeback isolation unavailable.")
    if (disk_mount.point == disks and disk_mount.device != control_mount.device
            and disk_mount.filesystem in {"ext4", "xfs"}):
        mode = "separate-filesystem-v1"
    elif (disk_mount.identifier == control_mount.identifier
          and disk_mount.filesystem == "ext4"
          and "data=writeback" in disk_mount.super_options):
        mode = "ext4-data-writeback-v1"
    else:
        raise ProviderDenied("Guest disk writeback isolation unavailable.")
    return {
        "schema": 1,
        "mode": mode,
        "control_mount": control_mount.identifier,
        "disk_mount": disk_mount.identifier,
        "disk_device": disk_mount.device,
        "filesystem": disk_mount.filesystem,
    }
