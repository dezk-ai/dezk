#!/usr/bin/env python3
"""Write the Hermes guest files of the tree's edition (docs/editions.md).

``guest/hermes`` holds the open Hermes guest files. A commercial ``hermes`` guest
overlay (``registry('guest_overlays')``, ``workspaces/extensions.py``) may add whole files under
``opt/agent-platform/guest/hermes/`` via ``files`` without changing or colliding with open files.
A ``dezk`` export has no overlay, so it installs the open files byte for byte.

    python3 scripts/package_hermes_guest.py --output ROOT/opt/agent-platform/guest/hermes

Without ``--output`` it checks and counts the files, so a build can refuse before it starts.

This is a build check, not a security boundary.
"""
import argparse
import os
from pathlib import Path, PurePosixPath
import sys

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.package_desktop_browser import repository_commercial  # noqa: E402

HERMES = 'guest/hermes'
HERMES_TARGET = 'opt/agent-platform/guest/hermes'
COMPONENT = 'hermes'


def guest_sources(repository):
    """Each Hermes guest file that an image installs: the Python modules of ``guest/hermes`` and ``start.sh``."""
    base = Path(repository) / HERMES
    return sorted(f'{HERMES}/{path.name}' for path in base.iterdir()
                  if path.is_file() and (path.suffix == '.py' or path.name == 'start.sh'))


def _overlay_hermes_files(repository, commercial=None):
    """{guest/hermes/<name>: bytes} of added Hermes overlay files, or {}."""
    if commercial is False:
        return {}
    from workspaces.edition import COMMERCIAL, EDITION_ENVIRONMENT
    from workspaces.extensions import registry
    repository, tree_commercial = Path(repository), repository_commercial(repository)
    entry = registry('guest_overlays', {EDITION_ENVIRONMENT: COMMERCIAL} if tree_commercial else None).get(COMPONENT)
    if entry is None:
        return {}
    files = entry.get('files', {})
    listed = tuple(dict.fromkeys((*entry.get('requires', ()), *files, *entry.get('units', ()))))
    found = [path for path in listed if (repository / path).exists()]
    if not tree_commercial:
        if found:
            raise ValueError('A tree that is not commercial has files of the hermes guest overlay.')
        return {}
    if len(found) != len(listed):
        raise ValueError('Some files of the hermes guest overlay are missing.')
    open_names = {PurePosixPath(path).name for path in guest_sources(repository)}
    prefix = f'{HERMES_TARGET}/'
    added = {}
    for source, target in files.items():
        pure = PurePosixPath(target) if type(target) is str else None
        if pure is None or pure.is_absolute() or '..' in pure.parts or not pure.parts or str(pure) != target:
            raise ValueError('The hermes guest overlay names an invalid target path.')
        if target.startswith(prefix):
            rel = target[len(prefix):]
            if '/' in rel or not rel or rel in open_names or f'{HERMES}/{rel}' in added:
                raise ValueError(f'The hermes guest overlay replaces an open guest file: {target}')
            added[f'{HERMES}/{rel}'] = (repository / source).read_bytes()
    return added


def hermes_files(repository, commercial=None):
    """{source: bytes} of each open Hermes guest file and any added commercial overlay module."""
    repository = Path(repository)
    files = {source: (repository / source).read_bytes() for source in guest_sources(repository)}
    files.update(_overlay_hermes_files(repository, commercial))
    return files


def hermes_bytes(repository, source):
    """The bytes that the image gets for the Hermes guest file ``source``."""
    files = hermes_files(repository)
    if source not in files:
        raise ValueError('Not a Hermes guest file: ' + source)
    return files[source]


def write(output, repository):
    """Write the files into the existing folder ``output``. Every file is read before the first write."""
    repository_path = Path(repository)
    open_files = set(guest_sources(repository_path))
    files, output = hermes_files(repository_path), Path(output)
    mask = os.umask(0)
    os.umask(mask)
    for source, data in files.items():
        target = output / PurePosixPath(source).name
        target.write_bytes(data)
        mode = ((repository_path / source).stat().st_mode & 0o777 & ~mask) if source in open_files else 0o644
        target.chmod(mode)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--repository', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--output', type=Path, help='The existing Hermes folder of the image root')
    arguments = parser.parse_args()
    try:
        if arguments.output is None:
            print(f'HERMES_GUEST_FILES={len(hermes_files(arguments.repository))}')
        else:
            write(arguments.output, arguments.repository)
    except (OSError, UnicodeError, ValueError) as error:
        parser.exit(1, f'The Hermes guest files of the edition are refused: {error}\n')
