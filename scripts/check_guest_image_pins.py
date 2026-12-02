"""Check the guest image and kernel pins against the package record in the public checkout."""
import json
from pathlib import Path

from release_bundle import pinned_hash


def main():
    record = Path('guest/image-sbom/desktop.json')
    listed = json.loads(record.read_text())
    for field, constant in (('root_sha256', 'COMMUNITY_ROOT_SHA'), ('kernel_sha256', 'KERNEL_SHA')):
        if listed.get(field) != pinned_hash(Path('.'), 'workspaces/desktop_provider.py', constant):
            raise SystemExit(f'{record}: {field} must match {constant}. Regenerate the guest image package list.')


if __name__ == '__main__':
    main()
