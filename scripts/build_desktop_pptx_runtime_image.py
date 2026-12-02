#!/usr/bin/env python3
"""Add pinned Impress and its required packages to the qualified desktop image.

This offline image derivation does not read workspaces or deploy services.
APT downloads use the existing signed Ubuntu snapshot configuration.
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
else:
    import desktop_snapshot_apt as snapshot_apt

BASE_SHA = '2838a8ae2acf74ba7eeb1e48c8b50e6ec52076e4da348911b6fc92aeb1ad39d3'
KERNEL = 'vmlinux-6.18.44'
KERNEL_SHA = 'd0fa6b694b32c9d12c5b1575180c888d9c83ff8955d21fe74debb4fe4832db22'
SNAPSHOT = '20261002T235100Z'
IMPRESS_VERSION = '4:24.2.7-0ubuntu0.24.04.6'
PROTECTED = ('opt', 'etc/systemd', 'etc/sudoers', 'etc/sudoers.d', 'etc/apparmor.d',
             'etc/sysctl.d', 'etc/polkit-1', 'etc/apt', 'etc/resolv.conf', 'usr/local/bin',
             'usr/share/keyrings/ubuntu-archive-keyring.gpg')
SOURCES_FILE = '/tmp/agent-platform-pptx.sources'
CACHE_DIR = '/tmp/agent-platform-pptx-cache'


def snapshot_sources():
    return snapshot_apt.snapshot_sources(SNAPSHOT)


def apt_arguments():
    return snapshot_apt.apt_arguments(SOURCES_FILE, CACHE_DIR)


def check_download_origins(log):
    return snapshot_apt.check_download_origins(log, SNAPSHOT)


def sha(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def protected_files(root):
    result = {}
    for name in PROTECTED:
        path = root / name
        paths = [path, *path.rglob('*')] if path.is_dir() and not path.is_symlink() else [path]
        for item in paths:
            if not item.exists() and not item.is_symlink():
                continue
            info = item.lstat()
            value = dict(mode=info.st_mode, uid=info.st_uid, gid=info.st_gid)
            if item.is_symlink():
                value['link'] = os.readlink(item)
            elif item.is_file():
                value['sha256'] = sha(item)
            result[str(item.relative_to(root))] = value
    return result


def package_delta(before, after):
    removed = sorted(set(before) - set(after))
    changed = {name: [version, after[name]] for name, version in before.items()
               if name in after and version != after[name]}
    if removed or changed:
        raise ValueError('Existing package removal or upgrade refused: ' + json.dumps(dict(removed=removed, changed=changed)))
    added = {name: version for name, version in after.items() if name not in before}
    if added.get('libreoffice-impress') != IMPRESS_VERSION or added.get('libreoffice-draw') != IMPRESS_VERSION:
        raise ValueError('Matching Impress and its required Draw package are required.')
    return added


def build(base, work, output):
    builder_sha = sha(__file__)
    helper_sha = sha(snapshot_apt.__file__)
    base, work, output = map(Path, (base, work, output))
    manifest = json.loads((base / 'manifest.json').read_text())
    if manifest['root_sha256'] != BASE_SHA or sha(base / 'desktop.squashfs') != BASE_SHA:
        raise ValueError('The qualified base image is required.')
    if manifest['kernel_sha256'] != KERNEL_SHA or sha(base / KERNEL) != KERNEL_SHA:
        raise ValueError('The pinned kernel is required.')
    work.mkdir(mode=0o700)
    output.mkdir(mode=0o755)
    root = work / 'root'
    subprocess.run(['unsquashfs', '-processors', '2', '-d', str(root), str(base / 'desktop.squashfs')], check=True)
    protected = protected_files(root)
    env = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8', 'DEBIAN_FRONTEND': 'noninteractive'}
    def inside(*args, capture=False):
        return subprocess.run(['chroot', str(root), '/usr/bin/env', '-i',
            *(key+'='+value for key, value in env.items()), *args], check=True,
            text=True, capture_output=capture)
    def inventory():
        return dict(line.split('\t', 1) for line in inside('dpkg-query', '-W',
            '-f=${binary:Package}\t${Version}\n', capture=True).stdout.splitlines())
    before = inventory()
    (work / 'packages-before.json').write_text(json.dumps(before, indent=2)+'\n')
    resolver = root / 'etc/resolv.conf'
    if resolver.is_symlink() or not resolver.is_file():
        raise ValueError('A regular image resolver file is required.')
    lists = root / 'var/lib/apt/lists'
    saved_lists = work / 'apt-lists.base'
    lists.rename(saved_lists); lists.mkdir(); (lists / 'partial').mkdir()
    original_resolver = resolver.read_bytes()
    resolver.write_bytes(Path('/etc/resolv.conf').read_bytes())
    source_path = root/SOURCES_FILE.lstrip('/')
    if source_path.exists():
        raise ValueError('The private build source path already exists.')
    source_text = snapshot_sources()
    source_path.write_text(source_text)
    (work/'apt-sources.sources').write_text(source_text)
    (work/'apt-options.json').write_text(json.dumps(apt_arguments(),indent=2)+'\n')
    cache_path = root/CACHE_DIR.lstrip('/')
    cache_path.mkdir(mode=0o755)
    (cache_path/'archives').mkdir(mode=0o755)
    mounted = False
    try:
        subprocess.run(['mount', '-t', 'proc', 'proc', str(root / 'proc')], check=True); mounted = True
        apt = apt_arguments()
        requested = ['-y', '--no-install-recommends', 'libreoffice-impress='+IMPRESS_VERSION]
        with (work / 'apt.log').open('w') as log:
            for arguments in (['update'], ['--simulate', 'install', *requested],
                              ['--download-only', 'install', *requested]):
                subprocess.run(['chroot', str(root), '/usr/bin/env', '-i',
                    *(key+'='+value for key, value in env.items()), *apt, *arguments],
                    stdout=log, stderr=subprocess.STDOUT, check=True)
            archives = snapshot_apt.archive_records(cache_path/'archives')
            (work / 'package-archives.json').write_text(json.dumps(archives, indent=2)+'\n')
            subprocess.run(['chroot', str(root), '/usr/bin/env', '-i',
                *(key+'='+value for key, value in env.items()), *apt, '--no-download', 'install', *requested],
                stdout=log, stderr=subprocess.STDOUT, check=True)
        after = inventory()
        added = package_delta(before, after)
        (work / 'packages-after.json').write_text(json.dumps(after, indent=2)+'\n')
        (work / 'packages.txt').write_text(''.join(name+'\t'+version+'\n' for name, version in sorted(after.items())))
        (work / 'package-delta.json').write_text(json.dumps(added, indent=2)+'\n')
        # Check the actual presentation component, not only soffice --version.
        package_files = inside('dpkg-query', '-L', 'libreoffice-impress',
                               'libreoffice-draw', capture=True).stdout.splitlines()
        components = {}
        for filename in ('libsdlo.so', 'impress.xcd'):
            matches = [name for name in package_files if name.endswith('/'+filename) and (root/name.lstrip('/')).is_file()]
            if len(matches) != 1:
                raise ValueError('Installed Impress component is absent or ambiguous: '+filename)
            components[matches[0]] = sha(root/matches[0].lstrip('/'))
        origins = check_download_origins((work/'apt.log').read_text())
    finally:
        if mounted:
            subprocess.run(['umount', str(root / 'proc')], check=True)
        resolver.write_bytes(original_resolver)
        source_path.unlink(missing_ok=True)
        shutil.rmtree(cache_path)
        shutil.rmtree(lists); saved_lists.rename(lists)
    if protected_files(root) != protected:
        raise ValueError('The package layer changed protected guest or launch files.')
    if sha(__file__) != builder_sha or sha(snapshot_apt.__file__) != helper_sha:
        raise ValueError('The builder changed during the image derivation.')
    (work / 'protected-files.json').write_text(json.dumps(protected, indent=2)+'\n')
    subprocess.run(['mksquashfs', str(root), str(output / 'desktop.squashfs'), '-noappend',
        '-processors', '2', '-mem', '512M', '-comp', 'zstd', '-Xcompression-level', '15',
        '-all-time', '0', '-mkfs-time', '0', '-wildcards', '-e', 'proc/*', 'sys/*'], check=True)
    shutil.copyfile(base / KERNEL, output / KERNEL)
    manifest['root_sha256'] = sha(output / 'desktop.squashfs')
    manifest['packages_sha256'] = sha(work / 'packages.txt')
    manifest['packages'].update({name.split(':',1)[0]: version for name, version in added.items()})
    if sha(__file__) != builder_sha or sha(snapshot_apt.__file__) != helper_sha:
        raise ValueError('The builder changed before manifest publication.')
    manifest['pptx_runtime_derivation'] = dict(base_root_sha256=BASE_SHA, apt_snapshot=SNAPSHOT,
        requested={'libreoffice-impress': IMPRESS_VERSION}, added_packages=added,
        package_archives=archives, builder_sha256=builder_sha, apt_helper_sha256=helper_sha,
        protected_files_sha256=sha(work / 'protected-files.json'),
        presentation_components=components,
        apt_sources_sha256=sha(work/'apt-sources.sources'), apt_options_sha256=sha(work/'apt-options.json'), apt_origins=origins,
        package_inventory_format='sorted binary-package-tab-version lines',
        package_inventory_sha256=sha(work / 'packages.txt'))
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')
    print('ROOT_SHA='+manifest['root_sha256'], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('base', 'build', 'output'):
        parser.add_argument('--'+name, type=Path, required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('Root is required to preserve image ownership.')
    if os.environ.get('PPTX_BUILD_NAMESPACE') != '1':
        os.execvp('unshare', ['unshare', '--mount', '--propagation', 'private', 'env',
            'PPTX_BUILD_NAMESPACE=1', sys.executable, __file__, *sys.argv[1:]])
    build(args.base, args.build, args.output)


if __name__ == '__main__':
    main()
