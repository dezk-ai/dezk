"""Stored file identities that stay true after a host reboot.

The kernel numbers block devices in the order that it finds them.
On EC2 the NVMe disks are found in a different order on each boot, so the device
number (``st_dev``) of the install state volume changes after a reboot, while the
inode of each file on it stays the same.
On one install it went from 66305 to 66304 and then to 66309 over two reboots, and the
install then refused to start.

Install records (service profiles, pins, admissions) keep the ``[device, inode]``
pairs that they recorded, so the record format does not change.
Readers compare a stored identity with these functions, by inode only.
A file that somebody replaced has a new inode, so the comparison still finds it.
``firecracker.same_disk`` made the same change for guest disks after the
2026-09-19 disk migration.

This is an application guard, as the device and inode check was before.
It is not a security boundary: root on the host can make any file match.
"""
import json


def same_file(info, inode):
    """True when the ``os.stat_result`` ``info`` is the file that a record pinned by ``inode``."""
    return type(inode) is int and info.st_ino == inode


def inodes(identity):
    """A stored budget identity ``[[device, inode], ...]`` as its list of inodes.

    A value of another shape stays as it is, so that a comparison with it fails."""
    if type(identity) is not list:
        return identity
    return [pair[1] if type(pair) is list and len(pair) == 2 else pair for pair in identity]


def stable_binding(binding):
    """A service binding with its ``budget_identity`` as inodes only."""
    if type(binding) is not dict or 'budget_identity' not in binding:
        return binding
    return {**binding, 'budget_identity': inodes(binding['budget_identity'])}


def same_binding(current, recorded):
    """True when a binding taken now equals a recorded binding, devices aside."""
    canonical = lambda value: json.dumps(stable_binding(value), sort_keys=True, separators=(',', ':'))
    return canonical(current) == canonical(recorded)
