#!/usr/bin/env python3
"""List the guest image and kernel that each computer of one provider root last recorded.

A computer on an older image starts on the current pins at its next cold boot (ADR 0294), so this
report names the computers that have not started since a pin changed. It reads the authenticated
provider journals through the existing-only reader, as root, and changes nothing: no lock, no
journal write, no guest contact. It names tenants, members and workspaces by identifier only.
This is an operations report, not a control.

    sudo .venv/bin/python -I -B scripts/computer_images.py --root /var/lib/agent-platform/state/<name>/provider
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def report(root):
    from workspaces.desktop_provider import DesktopBackend
    from workspaces.firecracker import LocalWorkspaceStore, Owner
    reader = LocalWorkspaceStore.open_existing(root, DesktopBackend.open_existing_retirement(root))
    pins = {'root': DesktopBackend.ROOT_SHA, 'kernel': DesktopBackend.KERNEL_SHA}
    computers = []
    for path in sorted(reader.root.glob('*.json')):
        try:
            if str(UUID(path.stem)) != path.stem:
                continue
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if type(record) is not dict or set(record) != {'mac', 'state'}:
            continue  # another record kept beside the computer journals
        try:
            fields = record['state']['owner']
            state = reader._load(Owner(UUID(fields['tenant']), UUID(fields['subject']), UUID(fields['workspace'])))
        except Exception as exc:  # noqa: BLE001 - one unreadable journal is reported, not fatal
            computers.append({'workspace': path.stem, 'image': 'unreadable', 'reason': type(exc).__name__})
            continue
        profile = state.get('storage_profile') or {}
        root_digest, kernel = profile.get('lower_digest'), profile.get('kernel_digest')
        current = root_digest == pins['root'] and kernel == pins['kernel']
        image = ('deleted' if state.get('state') == 'deleted' else 'current' if current
                 else 'older' if root_digest else 'none')
        computers.append({'tenant': fields['tenant'], 'member': fields['subject'], 'workspace': fields['workspace'],
                          'state': state.get('state'), 'root': root_digest, 'kernel': kernel, 'image': image})
    return {'pins': pins, 'counts': dict(Counter(item['image'] for item in computers)), 'computers': computers}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', type=Path, required=True, help='The provider root of this host')
    parser.add_argument('--older', action='store_true', help='List only computers not on the current pins')
    args = parser.parse_args(argv)
    result = report(args.root)
    if args.older:
        result['computers'] = [item for item in result['computers'] if item['image'] not in ('current', 'deleted')]
    print(json.dumps(result, indent=1, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
