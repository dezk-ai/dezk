#!/usr/bin/env python3
"""Reinstall the pinned Hermes runtime into a pinned desktop image.

Replaces /opt/hermes-agent and /opt/hermes-runtime of the base by running
``scripts/hermes_runtime.py install`` inside the image root, with the inputs that
``hermes_runtime.py prepare`` produced and no network. It then writes
checked-hash bytecode for the two runtime trees, as the
``hermes_checked_bytecode`` derivation did. Guest files, packages and the kernel
are unchanged. No credentials or workspace data enter the image.
Use it when the runtime pin changes without a Hermes version change, for
example a new wheel closure or a changed private patch.

Example:
  sudo python3 scripts/build_desktop_hermes_runtime_image.py --base OLD --base-sha SHA \\
      --inputs PREPARED --build WORK --output NEW --name hermes_runtime_reinstall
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
from scripts.build_desktop_bytecode_image import COMPILE  # noqa: E402
from scripts.derive_desktop_image import KERNEL, NAME, sha  # noqa: E402
from scripts.hermes_runtime import METADATA_ROOTS  # noqa: E402

RUNTIME_TREES = ('/opt/hermes-agent', '/opt/hermes-runtime/site-packages')
STAGING = 'run/hermes-runtime'


def build(base, base_sha, inputs, work, output, name):
    base, inputs, work, output = map(Path, (base, inputs, work, output))
    if not NAME.fullmatch(name):
        raise ValueError('The derivation name must be lowercase snake case.')
    manifest = json.loads((base / 'manifest.json').read_text())
    if sha(base / 'desktop.squashfs') != base_sha or manifest['root_sha256'] != base_sha:
        raise ValueError('The pinned base image is required.')
    if sha(base / KERNEL) != manifest['kernel_sha256']:
        raise ValueError('The pinned kernel is required.')
    work.mkdir(mode=0o700)
    output.mkdir(mode=0o755)
    root = work / 'root'
    subprocess.run(['unsquashfs', '-processors', '2', '-d', str(root), str(base / 'desktop.squashfs')], check=True)
    before = manifest['hermes']
    # The image's own series names its pin, so a 26.04 image keeps Hermes 0.22.5.
    metadata = METADATA_ROOTS[before['target']['os']]
    staging = root / STAGING
    staging.mkdir(mode=0o700)
    shutil.copytree(inputs, staging / 'inputs')
    shutil.copytree(metadata, staging / 'metadata')
    shutil.copyfile(REPOSITORY / 'scripts/hermes_runtime.py', staging / 'hermes_runtime.py')
    guest = '/' + STAGING
    subprocess.run(['unshare', '--net', 'chroot', str(root), '/usr/bin/env', '-i', 'PATH=/usr/bin:/bin',
                    '/usr/bin/python3', '-I', f'{guest}/hermes_runtime.py', '--metadata-root', f'{guest}/metadata',
                    'install', f'{guest}/inputs', '/'], check=True)
    shutil.rmtree(staging)
    installed = json.loads((root / 'opt/hermes-runtime/manifest.json').read_text())
    pinned = json.loads((metadata / 'offline-inputs.json').read_text())
    if installed['upstream'] != pinned['upstream'] or len(installed['wheels']) != pinned['target']['wheel_count']:
        raise ValueError('Installed Hermes runtime does not match the pinned inputs.')
    script = COMPILE.replace("('/opt/hermes-agent', '/opt/hermes-runtime/site-packages', '/opt/agent-platform')",
                             repr(RUNTIME_TREES))
    if script == COMPILE:
        raise ValueError('The checked bytecode roots changed; update this builder.')
    result = subprocess.run(['unshare', '--net', 'chroot', str(root), '/usr/bin/env', '-i', 'PATH=/usr/bin:/bin',
                             '/opt/hermes-venv/bin/python', '-I', '-'],
                            input=script, text=True, capture_output=True, check=True)
    report = json.loads(result.stdout)
    (work / 'compile-report.json').write_text(json.dumps(report, indent=2) + '\n')
    if not report['compiled'] or report['errors']:
        raise ValueError('Pinned compilation did not complete; inspect the private compile report.')
    bytecode = {}
    for compiled in report['compiled']:
        path = root / compiled.lstrip('/')
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError('A bytecode path leaves the image tree.')
        if path.read_bytes()[4:8] != b'\x03\0\0\0':
            raise ValueError('Checked-hash bytecode is required.')
        path.parent.chmod(0o755)
        os.chown(path.parent, 0, 0)
        path.chmod(0o644)
        os.chown(path, 0, 0)
        bytecode[compiled.lstrip('/')] = sha(path)
    subprocess.run(['mksquashfs', str(root), str(output / 'desktop.squashfs'), '-noappend',
                    '-processors', '2', '-comp', 'zstd', '-Xcompression-level', '15',
                    '-all-time', '0', '-mkfs-time', '0'], check=True)
    shutil.copyfile(base / KERNEL, output / KERNEL)
    manifest['root_sha256'] = sha(output / 'desktop.squashfs')
    manifest['hermes'] = installed
    manifest[name + '_derivation'] = {
        'base_root_sha256': base_sha, 'builder_sha256': sha(__file__),
        'from': {'metadata_sha256': before.get('metadata_sha256'), 'patches': before.get('patches'),
                 'wheels': len(before.get('wheels', ()))},
        'to': {'metadata_sha256': installed['metadata_sha256'], 'patches': installed['patches'],
               'wheels': len(installed['wheels'])},
        'python': report['python'], 'invalidation': 'checked-hash', 'bytecode_files': len(bytecode),
    }
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for option in ('base', 'base-sha', 'inputs', 'build', 'output', 'name'):
        parser.add_argument('--' + option, required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('Root is required to preserve guest ownership.')
    try:
        manifest = build(args.base, args.base_sha, args.inputs, args.build, args.output, args.name)
    except ValueError as error:
        parser.error(str(error))
    print('ROOT_SHA=' + manifest['root_sha256'])
    print('WHEELS=' + str(len(manifest['hermes']['wheels'])))


if __name__ == '__main__':
    main()
