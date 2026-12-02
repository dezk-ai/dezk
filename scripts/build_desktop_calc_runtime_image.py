#!/usr/bin/env python3
"""Add pinned LibreOffice Calc to the pinned Ubuntu 26.04 desktop image.

The image carries Writer and Impress but not Calc, so LibreOffice could not open,
recalculate or convert a spreadsheet. This offline derivation installs only
libreoffice-calc at the version of the image's other LibreOffice packages, from the
image's own signed Ubuntu snapshot. It refuses any removal or upgrade, and any change
to protected guest or launch files. It does not read workspaces or deploy services.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
if __package__:
    from . import desktop_snapshot_apt as snapshot_apt
    from .build_desktop_pptx_runtime_image import protected_files
else:
    import desktop_snapshot_apt as snapshot_apt
    from build_desktop_pptx_runtime_image import protected_files

BASE_SHA = '15de088bc04e6f42a7d7fa4d9841d1a32954b523608d89b1fc93ec5c30a9beaf'
KERNEL = 'vmlinux-6.18.44'
KERNEL_SHA = '9cf4a83eca98b5ce807cd350a07334f58d32177969069b2875bb134a84572fec'
SNAPSHOT = '20261030T000000Z'
SUITE = 'resolute'
CALC_VERSION = '4:26.2.6.3-0ubuntu0.26.04.2'
# The spreadsheet component itself, not only soffice --version.
COMPONENTS = ('libsclo.so', 'calc.xcd')


def sha(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def check_base(base):
    manifest = json.loads((base / 'manifest.json').read_text())
    if manifest['root_sha256'] != BASE_SHA or sha(base / 'desktop.squashfs') != BASE_SHA:
        raise ValueError('The pinned base image is required.')
    if manifest['kernel_sha256'] != KERNEL_SHA or sha(base / KERNEL) != KERNEL_SHA:
        raise ValueError('The pinned kernel is required.')
    if manifest.get('apt_snapshot') != SNAPSHOT or manifest['packages'].get('libreoffice-writer') != CALC_VERSION:
        raise ValueError('The base image must come from the same snapshot and LibreOffice version.')
    return manifest


def build(base, work, output):
    builder_sha, helper_sha = sha(__file__), sha(snapshot_apt.__file__)
    base, work, output = map(Path, (base, work, output))
    manifest = check_base(base)
    work.mkdir(mode=0o700)
    output.mkdir(mode=0o755)
    root = work / 'root'
    subprocess.run(['unsquashfs', '-processors', '2', '-d', str(root), str(base / 'desktop.squashfs')],
                   check=True, stdout=subprocess.DEVNULL)
    protected = protected_files(root)
    subprocess.run(['mount', '-t', 'proc', 'proc', str(root / 'proc')], check=True)
    try:
        receipt = snapshot_apt.install_packages(root, work, SNAPSHOT, ['libreoffice-calc=' + CALC_VERSION],
                                                suite=SUITE)
        listed = subprocess.run(['chroot', str(root), '/usr/bin/env', '-i', 'PATH=/usr/bin:/bin',
                                 'dpkg-query', '-L', 'libreoffice-calc'],
                                check=True, text=True, capture_output=True).stdout.splitlines()
    finally:
        subprocess.run(['umount', str(root / 'proc')], check=True)
    components = {}
    for filename in COMPONENTS:
        matches = [name for name in listed if name.endswith('/' + filename) and (root / name.lstrip('/')).is_file()]
        if len(matches) != 1:
            raise ValueError('Installed Calc component is absent or ambiguous: ' + filename)
        components[matches[0]] = sha(root / matches[0].lstrip('/'))
    if protected_files(root) != protected:
        raise ValueError('The package layer changed protected guest or launch files.')
    (work / 'protected-files.json').write_text(json.dumps(protected, indent=2) + '\n')
    before = json.loads((work / 'packages-before.json').read_text())
    after = dict(line.split('\t', 1) for line in (work / 'packages.txt').read_text().splitlines())
    added = {name: version for name, version in after.items() if name not in before}
    subprocess.run(['mksquashfs', str(root), str(output / 'desktop.squashfs'), '-noappend',
        '-processors', '2', '-mem', '512M', '-comp', 'zstd', '-Xcompression-level', '15',
        '-all-time', '0', '-mkfs-time', '0', '-wildcards', '-e', 'proc/*', 'sys/*'],
        check=True, stdout=subprocess.DEVNULL)
    shutil.copyfile(base / KERNEL, output / KERNEL)
    if sha(__file__) != builder_sha or sha(snapshot_apt.__file__) != helper_sha:
        raise ValueError('The builder changed during the image derivation.')
    manifest['root_sha256'] = sha(output / 'desktop.squashfs')
    manifest['packages_sha256'] = sha(work / 'packages.txt')
    manifest['packages'].update({name.split(':', 1)[0]: version for name, version in added.items()})
    manifest['calc_runtime_derivation'] = dict(
        base_root_sha256=BASE_SHA, added_packages=added,
        spreadsheet_components=components, builder_sha256=builder_sha, apt_helper_sha256=helper_sha,
        protected_files_sha256=sha(work / 'protected-files.json'), **receipt)
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print('ROOT_SHA=' + manifest['root_sha256'], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('base', 'build', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('Root is required to preserve image ownership.')
    if os.environ.get('CALC_BUILD_NAMESPACE') != '1':
        os.execvp('unshare', ['unshare', '--mount', '--propagation', 'private', 'env',
            'CALC_BUILD_NAMESPACE=1', sys.executable, __file__, *sys.argv[1:]])
    build(args.base, args.build, args.output)


if __name__ == '__main__':
    main()
