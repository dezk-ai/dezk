"""Closed host-owned storage profile validation."""
import json

from .admission_owner import owner_checked
from .errors import ProviderDenied


FIELDS = {"schema", "format", "lower_digest", "architecture", "kernel_digest",
          "cpu_template", "owner", "disk_generation"}
FORMATS = {"immutable-root-v1", "overlayfs-v1"}
# ADR 0231: the guest base series of the lower image. A profile without the field
# is the original Ubuntu 24.04 base, so the canonical form omits that default and
# every profile recorded before the field stays byte-identical.
DEFAULT_BASE_SERIES = "ubuntu-24.04"
BASE_SERIES = {DEFAULT_BASE_SERIES, "ubuntu-26.04"}


# ADR 0055 amendment of 2026-11-18: the guest kernels by digest and stable series.
# A listed kernel may replace another listed kernel of the same series in place, as a new lower image
# does: the guest kernel has no modules, and a stable point release keeps the workspace disk's format.
# A kernel of another series, or an unlisted digest, still needs the exact kernel or Repair system.
# Add each new kernel pin here with its series.
KERNEL_SERIES = {
    "d0fa6b694b32c9d12c5b1575180c888d9c83ff8955d21fe74debb4fe4832db22": "6.18",  # vmlinux-6.18.44
    # vmlinux-6.18.44 with two further firewall features (a kernel that earlier images booted; a stored pin)
    "9cf4a83eca98b5ce807cd350a07334f58d32177969069b2875bb134a84572fec": "6.18",
    # vmlinux-6.18.62 with that configuration (scripts/build_guest_kernel.py)
    "414a5207f700886d2be65989714eb7ac5ebd70763685254cfac13485a5b28c38": "6.18",
    # vmlinux-6.18.65 with that configuration (the weekly refresh of 2026-12-08)
    "58c32295819cb0e1525762917741c34d345559ab23905e5f26096293fe700ae9": "6.18",
    # vmlinux-6.18.69 with that configuration (the weekly refresh of 2026-12-31)
    "dd1bc4d08d945806d4082ce0a39ec3e977c3de38338d8c7a159d56e022825bf9": "6.18",
}


def kernels_compatible(recorded, selected):
    """Whether a disk recorded with kernel `recorded` may start with kernel `selected`."""
    return recorded == selected or (recorded in KERNEL_SERIES
                                    and KERNEL_SERIES.get(selected) == KERNEL_SERIES[recorded])


class BaseSeriesChanged(ProviderDenied):
    """The pinned image has another base series; only Repair system moves the disk (ADR 0231)."""


def with_base_series(profile, series):
    """Return a backend profile that names `series` in its canonical form."""
    if series not in BASE_SERIES:
        raise ProviderDenied("Invalid storage profile.")
    return profile if series == DEFAULT_BASE_SERIES else {**profile, "base_series": series}


def base_series(profile):
    return profile.get("base_series", DEFAULT_BASE_SERIES)


def storage_profile_checked(value, *, owner=None, disk_generation=None):
    """Return a canonical closed profile or deny malformed and conflicting input."""
    try:
        if type(value) is not dict or set(value) - {"base_series"} != FIELDS or value["schema"] != 1:
            raise ValueError
        if value.get("base_series", DEFAULT_BASE_SERIES) not in BASE_SERIES:
            raise ValueError
        if value.get("base_series") == DEFAULT_BASE_SERIES:
            value = {key: item for key, item in value.items() if key != "base_series"}
        if value["format"] not in FORMATS:
            raise ValueError
        owner_checked(value["owner"])
        if type(value["disk_generation"]) is not int or not 1 <= value["disk_generation"] <= 2**63 - 1:
            raise ValueError
        for field in ("lower_digest", "kernel_digest"):
            candidate = value[field]
            if (type(candidate) is not str or len(candidate) != 64
                    or any(character not in "0123456789abcdef" for character in candidate)):
                raise ValueError
        for field in ("architecture", "cpu_template"):
            if type(value[field]) is not str or not 1 <= len(value[field]) <= 128:
                raise ValueError
        if owner is not None and value["owner"] != owner:
            raise ValueError
        if disk_generation is not None and value["disk_generation"] != disk_generation:
            raise ValueError
        return json.loads(json.dumps(value, sort_keys=True, separators=(",", ":")))
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise ProviderDenied("Invalid storage profile.") from None


def compatible_boot_profile(recorded, selected, *, owner, disk_generation):
    """Return the selected profile when a stopped disk can cold-boot with it."""
    recorded = storage_profile_checked(
        recorded, owner=owner, disk_generation=disk_generation)
    selected = storage_profile_checked(
        selected, owner=owner, disk_generation=disk_generation)
    if recorded == selected:
        return selected
    if recorded["format"] != "overlayfs-v1" or selected["format"] != "overlayfs-v1":
        raise ProviderDenied("Pinned image is incompatible with workspace storage.")
    if base_series(recorded) != base_series(selected):
        raise BaseSeriesChanged("Pinned image has another base series; the workspace moves only through Repair system.")
    for field in FIELDS - {"lower_digest", "kernel_digest"}:
        if recorded[field] != selected[field]:
            raise ProviderDenied("Pinned image is incompatible with workspace storage.")
    if not kernels_compatible(recorded["kernel_digest"], selected["kernel_digest"]):
        raise ProviderDenied("Pinned image is incompatible with workspace storage.")
    return selected
