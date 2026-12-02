#!/usr/bin/env python3
"""Add checked-hash bytecode to verified image sources without importing them.

This build changes no source, package, kernel, credential, or workspace state.
It does not qualify a guest or measure a live response.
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
from scripts.derive_desktop_image import KERNEL, sha

COMPILE = r'''
import json, pathlib, py_compile, sys
roots = ('/opt/hermes-agent', '/opt/hermes-runtime/site-packages', '/opt/agent-platform')
compiled, errors = [], []
for name in roots:
    root = pathlib.Path(name)
    for source in sorted(root.rglob('*.py')):
        if source.is_symlink() or not source.resolve().is_relative_to(root):
            raise RuntimeError('A pinned source path leaves its image tree.')
        try:
            output = py_compile.compile(str(source), doraise=True,
                        invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
        except py_compile.PyCompileError:
            errors.append(str(source))
        else:
            compiled.append(output)
print(json.dumps({'python': sys.version.split()[0], 'compiled': compiled, 'errors': errors}))
'''


def build(base, base_sha, work, output):
    base, work, output = map(Path, (base, work, output))
    manifest = json.loads((base / 'manifest.json').read_text())
    if sha(base / 'desktop.squashfs') != base_sha or manifest['root_sha256'] != base_sha:
        raise ValueError('The pinned base image is required.')
    if sha(base / KERNEL) != manifest['kernel_sha256']:
        raise ValueError('The pinned kernel is required.')
    work.mkdir(mode=0o700)
    output.mkdir(mode=0o755)
    root = work / 'root'
    subprocess.run(['unsquashfs', '-processors', '2', '-d', str(root), str(base / 'desktop.squashfs')], check=True)
    result = subprocess.run(['unshare', '--net', 'chroot', str(root), '/usr/bin/env', '-i',
                             'PATH=/usr/bin:/bin', '/opt/hermes-venv/bin/python', '-I', '-'],
                            input=COMPILE, text=True, capture_output=True, check=True)
    report = json.loads(result.stdout)
    (work / 'compile-report.json').write_text(json.dumps(report, indent=2) + '\n')
    if not report['compiled'] or report['errors']:
        raise ValueError('Pinned compilation did not complete; inspect the private compile report.')
    bytecode = {}
    for name in report['compiled']:
        path = root / name.lstrip('/')
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError('A bytecode path leaves the image tree.')
        if path.read_bytes()[4:8] != b'\x03\0\0\0':
            raise ValueError('Checked-hash bytecode is required.')
        path.parent.chmod(0o755)
        os.chown(path.parent, 0, 0)
        path.chmod(0o644)
        os.chown(path, 0, 0)
        bytecode[name.lstrip('/')] = sha(path)
    subprocess.run(['mksquashfs', str(root), str(output / 'desktop.squashfs'), '-noappend',
                    '-processors', '2', '-comp', 'zstd', '-Xcompression-level', '15',
                    '-all-time', '0', '-mkfs-time', '0'], check=True)
    shutil.copyfile(base / KERNEL, output / KERNEL)
    manifest['root_sha256'] = sha(output / 'desktop.squashfs')
    manifest['hermes_checked_bytecode_derivation'] = dict(base_root_sha256=base_sha,
        builder_sha256=sha(__file__), python=report['python'], invalidation='checked-hash', bytecode_files=bytecode)
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print('ROOT_SHA=' + manifest['root_sha256'])
    print('BYTECODE_FILES=' + str(len(bytecode)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('base', 'base-sha', 'build', 'output'):
        parser.add_argument('--' + name, required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('Root is required to preserve guest ownership.')
    build(args.base, args.base_sha, args.build, args.output)


if __name__ == '__main__':
    main()
