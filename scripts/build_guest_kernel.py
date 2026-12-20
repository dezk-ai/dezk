#!/usr/bin/env python3
"""Build a newer point release of the pinned guest kernel with the same configuration.

The configuration is the one embedded in the pinned kernel. `make olddefconfig` on the new source
may give a value only to a symbol that the old configuration did not have; a changed value of an
existing symbol refuses the build, except compiler identification. Run it in the pinned builder
image (docker/guest-kernel-builder.Dockerfile) with no network. It does not select an image or
change workspace metadata; ADR 0055 (amendment of 2026-11-18) lets a kernel of the same series
replace the pinned one at a computer's next start. The guest overlays of the tree's edition can name kernel
symbols that the build requires (scripts/package_guest_overlays.py).
"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

BUILD_METADATA = {'CONFIG_CC_VERSION_TEXT', 'CONFIG_GCC_VERSION', 'CONFIG_PAHOLE_VERSION'}
BASE_REQUIRED_SYMBOLS = (
    'CONFIG_USER_NS',
    'CONFIG_SECCOMP',
    'CONFIG_SECCOMP_FILTER',
    'CONFIG_PID_NS',
    'CONFIG_NET_NS',
)


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def values(text):
    result = {}
    for line in text.splitlines():
        if line.startswith('CONFIG_') and '=' in line:
            key, value = line.split('=', 1)
            result[key] = value
        elif line.startswith('# CONFIG_') and line.endswith(' is not set'):
            result[line[2:-11]] = 'n'
    return result


def embedded_config(kernel):
    start = kernel.find(b'IKCFG_ST\x1f\x8b')
    if start < 0:
        raise ValueError('The pinned kernel has no embedded configuration.')
    end = kernel.find(b'IKCFG_ED', start + 8)
    if end < 0 or end - start > 1024 * 1024:
        raise ValueError('Invalid embedded kernel configuration.')
    return gzip.decompress(kernel[start + 8:end]).decode('ascii')



def check_update(original, candidate, required=()):
    """The symbols that the new source added, or refuse a changed existing symbol or an absent ``required`` one."""
    before, after = values(original), values(candidate)
    if any(after.get(key) != 'y' for key in required):
        raise ValueError('A required kernel symbol is absent.')
    changed = {key for key in before.keys() & after.keys() if before[key] != after[key]}
    unexpected = changed - BUILD_METADATA - {key for key in changed if key.startswith('CONFIG_RUSTC_')}
    if unexpected:
        raise ValueError('Changed kernel configuration: ' + ','.join(sorted(unexpected)))
    gone = {key for key in before.keys() - after.keys() if before[key] != 'n'}
    if gone:
        raise ValueError('Kernel configuration lost enabled symbols: ' + ','.join(sorted(gone)))
    return {key: after[key] for key in sorted(after.keys() - before.keys())}


def build(args):
    if sha(args.base_kernel) != args.base_kernel_sha:
        raise ValueError('The pinned base kernel is required.')
    if sha(args.source) != args.source_sha:
        raise ValueError('The named kernel source is required.')
    if not 1 <= args.jobs <= 8:
        raise ValueError('Use one to eight private build jobs.')
    from scripts.package_guest_overlays import kernel_symbols
    required = (*BASE_REQUIRED_SYMBOLS, *kernel_symbols(Path(__file__).resolve().parents[1]))
    original = embedded_config(args.base_kernel.read_bytes())
    root, output = args.build, args.output
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    with tarfile.open(args.source) as bundle:
        bundle.extractall(root / 'source', filter='data')
    source = root / 'source' / ('linux-' + args.version)
    objects = root / 'objects'
    objects.mkdir()
    (objects / '.config').write_text(original)
    environment = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'HOME': str(root), 'LANG': 'C.UTF-8',
        'KBUILD_BUILD_USER': 'agent-platform', 'KBUILD_BUILD_HOST': 'guest-kernel-builder',
        'KBUILD_BUILD_TIMESTAMP': 'Thu Jan 1 00:00:00 UTC 1970', 'KBUILD_BUILD_VERSION': '1',
        'SOURCE_DATE_EPOCH': '0'}
    command = ['make', '-C', str(source), 'O=' + str(objects), 'CC=gcc-13', 'HOSTCC=gcc-13', 'LOCALVERSION=+']
    subprocess.run([*command, 'olddefconfig'], env=environment, check=True)
    check_update(original, (objects / '.config').read_text(), required)
    subprocess.run([*command, '-j' + str(args.jobs), 'vmlinux'], env=environment, check=True)
    built = (objects / 'vmlinux').read_bytes()
    final = embedded_config(built)
    added = check_update(original, final, required)
    output.mkdir(mode=0o755, parents=True, exist_ok=False)
    kernel = output / ('vmlinux-' + args.version)
    kernel.write_bytes(built)
    (output / 'kernel.config').write_text(final)
    record = {'schema': 1, 'version': args.version, 'kernel_sha256': sha(kernel),
              'source_repository': args.repository, 'source_commit': args.commit,
              'source_archive_command': f'git archive --format=tar --prefix=linux-{args.version}/ {args.commit}',
              'source_sha256': args.source_sha, 'base_kernel_sha256': args.base_kernel_sha,
              'config_sha256': sha(output / 'kernel.config'), 'added_configuration': added,
              'builder_sha256': sha(Path(__file__)), 'native_qualification': False}
    (output / 'kernel.json').write_text(json.dumps(record, indent=1, sort_keys=True) + '\n')
    print(json.dumps({'kernel_sha256': record['kernel_sha256'], 'added': len(added)}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('base-kernel', 'source', 'build', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    for name in ('base-kernel-sha', 'source-sha', 'version', 'commit'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--repository', default='https://github.com/amazonlinux/linux')
    parser.add_argument('--jobs', type=int, default=4)
    build(parser.parse_args())
