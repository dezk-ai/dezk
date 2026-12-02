"""The guest memory budget of a fixed host; an application guard, not a cgroup limit.

The provider takes the budget of a host memory reserve from here (``SIZES``, ``fixed_memory_catalog`` and
``fixed_guest_memory_budget``).
"""
from .firecracker import ProviderDenied
from .identifiers import bounded_int

# ADR 0139's member sizes as [guest vCPUs, guest memory GiB].
SIZES = {"small": [4, 4], "medium": [4, 8], "large": [8, 16]}


def _deny():
    raise ProviderDenied("Resource admission unavailable.")


def fixed_memory_catalog():
    from .desktop_provider import MEMBER_SIZES
    catalog = {size: {key: limits[key] for key in ('guest_mib', 'host_mib', 'vcpus')}
               for size, limits in MEMBER_SIZES.items()}
    if set(catalog) != set(SIZES):
        _deny()
    for size, limits in catalog.items():
        for value in limits.values():
            bounded_int(value, _deny, minimum=1, maximum=2**20)
        if ([limits['vcpus'], limits['guest_mib'] / 1024] != SIZES[size]
                or limits['host_mib'] < limits['guest_mib']):
            _deny()
    return catalog


def fixed_guest_memory_budget(physical_gib):
    # Charge the worst catalog cgroup-to-guest ratio, including hypervisor
    # overhead. Rounding down is conservative for every mixed-size placement.
    from fractions import Fraction
    ratio = max(Fraction(size['host_mib'], size['guest_mib'])
                for size in fixed_memory_catalog().values())
    return int(Fraction(physical_gib) / ratio)
