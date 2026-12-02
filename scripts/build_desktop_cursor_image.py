#!/usr/bin/env python3
"""Derive a cursor-capable image from a pinned base and a private source build.

Build dependencies and source files never enter the output image.
The caller first uses build_desktop_cursor_stack.sh in a disposable unpacked root.
This does not read live workspace data or qualify the resulting guest.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY))
from scripts.derive_desktop_image import derive, sha  # noqa: E402

BASE_SHA = 'ca10cf0c3731939d9e46fe098bb26bace121a066dd410819ccfc669949cded12'
PREFIX = Path('opt/desktop-cursor')


def install_stack(root, stack_root):
    sources = json.loads((REPOSITORY / 'scripts/desktop_cursor_sources.json').read_text())
    for name in sources:
        info = stack_root / 'build-cursor' / name / 'build/meson-info/intro-projectinfo.json'
        if not info.is_file() or json.loads(info.read_text())['version'] != name.rsplit('-', 1)[1]:
            raise ValueError('A completed pinned source build is required: ' + name)
    prefix = root / PREFIX
    source = stack_root / PREFIX
    prefix.mkdir(parents=True)
    (prefix / 'bin').mkdir()
    for name in ('labwc', 'wayvnc', 'wayvncctl'):
        shutil.copy2(source / 'bin' / name, prefix / 'bin' / name)
    # Keep only shared runtime libraries, not headers, static archives or tools.
    (prefix / 'lib').mkdir()
    libraries = set()
    for name in sources:
        installed = json.loads((stack_root / 'build-cursor' / name
                                / 'build/meson-info/intro-installed.json').read_text())
        for target in installed.values():
            path = Path(target)
            if path.parent == Path('/opt/desktop-cursor/lib') and '.so' in path.name:
                libraries.add(path.name)
    for name in sorted(libraries):
        path = source / 'lib' / name
        if path.is_symlink():
            if '/' in os.readlink(path):
                raise ValueError('A runtime library link must name its local target.')
            (prefix / 'lib' / path.name).symlink_to(os.readlink(path))
        else:
            shutil.copy2(path, prefix / 'lib' / path.name)
    for name in ('labwc', 'themes', 'libinput'):
        path = source / 'share' / name
        if path.is_dir():
            shutil.copytree(path, prefix / 'share' / name)
    # The original guest library set must satisfy every new runtime dependency.
    for name in ('labwc', 'wayvnc'):
        result = subprocess.run(['chroot', str(root), 'ldd', '/opt/desktop-cursor/bin/' + name],
            capture_output=True, text=True, check=True)
        if 'not found' in result.stdout + result.stderr:
            raise ValueError('Original guest runtime dependency is missing: ' + name)
    licenses = prefix / 'share/licenses'
    for name in sources:
        directory = stack_root / 'build-cursor' / name
        for path in sorted(directory.iterdir()):
            if path.is_file() and path.name.upper().startswith(('COPYING', 'LICENSE')):
                target = licenses / name / path.name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
    installed = {str(p.relative_to(root)): sha(p) for p in prefix.rglob('*') if p.is_file()}
    metadata = {'sources': sources, 'runtime_files': installed,
        'build_dependencies': (stack_root / 'build-cursor/packages.txt').read_text().splitlines()}
    (prefix / 'manifest.json').write_text(json.dumps(metadata, indent=2) + '\n')
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stack-root', type=Path, required=True)
    parser.add_argument('--stage-root', type=Path)
    for name in ('base', 'build', 'output'):
        parser.add_argument('--' + name, type=Path)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('Root is required to preserve guest ownership.')
    if args.stage_root:
        if any((args.base, args.build, args.output)):
            parser.error('Stage mode does not accept image derivation arguments.')
        install_stack(args.stage_root, args.stack_root)
        return
    if not all((args.base, args.build, args.output)):
        parser.error('Image mode requires base, build, and output directories.')
    files = ['guest/desktop/start.sh', 'guest/desktop/session.sh',
             'guest/desktop/launch-or-focus.sh', 'guest/desktop/labwc/rc.xml']
    manifest, _ = derive(args.base, BASE_SHA, args.build, args.output,
                         'desktop_local_cursor', files, builder=Path(__file__))
    root = args.build / 'root'
    manifest['desktop_cursor_stack'] = install_stack(root, args.stack_root)
    subprocess.run(['mksquashfs', str(root), str(args.output / 'desktop.squashfs'),
        '-noappend', '-processors', '2', '-comp', 'zstd', '-Xcompression-level', '15',
        '-all-time', '0', '-mkfs-time', '0'], check=True)
    manifest['root_sha256'] = sha(args.output / 'desktop.squashfs')
    (args.output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print('ROOT_SHA=' + manifest['root_sha256'])


if __name__ == '__main__':
    main()
