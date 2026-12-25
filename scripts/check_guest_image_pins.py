"""Check the guest image and kernel pins against the package record, and name the guest files that the image does not hold.

A wrong pin fails. A guest file that changed after the image build gives a warning only, because a contributor cannot
build the image. The release tool refuses an image whose guest files differ from the source.
"""
import json
import os
from pathlib import Path
import sys

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.derive_desktop_image import guest_files  # noqa: E402
from scripts.release_bundle import pinned_hash  # noqa: E402

RECORD = Path('guest/image-sbom/desktop.json')


def outdated(recorded, current):
    """The guest files that were changed, added or removed since the image build."""
    return sorted(path for path in recorded.keys() | current.keys() if recorded.get(path) != current.get(path))


def main():
    listed = json.loads(RECORD.read_text())
    for field, constant in (('root_sha256', 'COMMUNITY_ROOT_SHA'), ('kernel_sha256', 'KERNEL_SHA')):
        if listed.get(field) != pinned_hash(Path('.'), 'workspaces/desktop_provider.py', constant):
            raise SystemExit(f'{RECORD}: {field} must match {constant}. Regenerate the guest image package list.')
    if not listed.get('guest_files'):
        raise SystemExit(f'{RECORD}: guest_files is missing. Regenerate the guest image package list.')
    changed = outdated(listed['guest_files'], guest_files(Path('.').resolve()))
    if changed:
        prefix = f'::warning file={RECORD},title=Desktop image is out of date::' if os.environ.get('GITHUB_ACTIONS') else ''
        print(f'{prefix}These guest files differ from the pinned desktop image ({len(changed)}): {", ".join(changed)}. '
              'A computer runs the files of the image. A maintainer must derive and pin a new image '
              'before the next release (scripts/derive_desktop_image.py).')


if __name__ == '__main__':
    main()
