#!/usr/bin/env python3
"""Write the Hermes guest files of the tree's edition (docs/editions.md amendments of 2026-11-25 and 2026-11-26).

``guest/hermes`` holds the Hermes guest files of the open image. The guest overlay of the ``hermes`` component
(``registry('guest_overlays')``, workspaces/extensions.py) can add a multi-file patch to these files, and only the
image builds of a commercial tree apply it. A dezk export has no overlay, so it installs the files byte for byte.

    python3 scripts/package_hermes_guest.py --output ROOT/opt/agent-platform/guest/hermes

Without ``--output`` it only makes the files, so a build can refuse before it starts.

This is a build check, not a security boundary.
"""
import argparse
import os
from pathlib import Path, PurePosixPath
import sys

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.package_desktop_browser import overlay_patch, patched  # noqa: E402

HERMES = 'guest/hermes'
COMPONENT = 'hermes'


def guest_sources(repository):
    """Each Hermes guest file that an image installs: the Python modules of ``guest/hermes`` and ``start.sh``."""
    base = Path(repository) / HERMES
    return sorted(f'{HERMES}/{path.name}' for path in base.iterdir()
                  if path.is_file() and (path.suffix == '.py' or path.name == 'start.sh'))


def file_patches(text):
    """{source: one-file patch} of the multi-file unified diff ``text``. Each file header must name the same Hermes
    guest file (a Python module of ``guest/hermes`` or its ``start.sh``, :func:`guest_sources`) on both sides, and each
    file only once. A commercial overlay can patch ``start.sh`` too."""
    patches, current = {}, None
    lines = text.splitlines(keepends=True)
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith('--- '):
            if index + 1 >= len(lines) or not lines[index + 1].startswith('+++ '):
                raise ValueError('The Hermes patch has an invalid file header.')
            old, new = line[4:].strip(), lines[index + 1][4:].strip()
            source = old[2:] if old.startswith('a/') else None
            pure = PurePosixPath(source or '')
            if (source is None or new != 'b/' + source or str(pure.parent) != HERMES
                    or (pure.suffix != '.py' and pure.name != 'start.sh') or source in patches):
                raise ValueError('The Hermes patch names a file that it may not change.')
            current = patches[source] = [line, lines[index + 1]]
            index += 2
            continue
        if current is None:
            raise ValueError('The Hermes patch has no file header.')
        current.append(line)
        index += 1
    if not patches:
        raise ValueError('The Hermes patch has no file header.')
    return {source: ''.join(part) for source, part in patches.items()}


def hermes_files(repository, commercial=None):
    """{source: bytes} of each Hermes guest file of the tree's edition. All or none: a commercial tree applies each
    hunk of the patch of its guest overlay or refuses, and a tree that has the patch but is not commercial refuses
    too (``overlay_patch``). ``commercial`` None decides by the tree; a test of the open edition gives False and
    gets the files unchanged."""
    repository = Path(repository)
    files = {source: (repository / source).read_bytes() for source in guest_sources(repository)}
    patch = overlay_patch(repository, COMPONENT, commercial)
    if patch is None:
        return files
    for source, part in file_patches(patch).items():
        if source not in files:
            raise ValueError('The Hermes overlay patch names a missing guest file: ' + source)
        try:
            files[source] = patched(files[source].decode(), part).encode()
        except ValueError as error:
            raise ValueError(f'{source}: {error}') from None
    return files


def hermes_bytes(repository, source):
    """The bytes that the image gets for the Hermes guest file ``source``."""
    files = hermes_files(repository)
    if source not in files:
        raise ValueError('Not a Hermes guest file: ' + source)
    return files[source]


def write(output, repository):
    """Write the files into the existing folder ``output``, as ``cp`` writes them: each file has the mode of its
    source, less the umask. Every file is made before the first write, so a refused patch writes nothing."""
    files, output = hermes_files(repository), Path(output)
    mask = os.umask(0)
    os.umask(mask)
    for source, data in files.items():
        target = output / PurePosixPath(source).name
        target.write_bytes(data)
        target.chmod((Path(repository) / source).stat().st_mode & 0o777 & ~mask)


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
