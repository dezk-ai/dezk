"""Closed signed APT inputs for offline desktop image derivations."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import urlsplit

SOURCES_FILE = '/tmp/agent-platform-snapshot.sources'
CACHE_DIR = '/tmp/agent-platform-snapshot-cache'


def sha(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def snapshot_sources(snapshot, suite='noble'):
    """`suite` names the image's Ubuntu release; the 26.04 images use `resolute`."""
    if not re.fullmatch(r'\d{8}T\d{6}Z', snapshot):
        raise ValueError('A fixed Ubuntu snapshot timestamp is required.')
    if suite not in ('noble', 'resolute'):
        raise ValueError('A known Ubuntu release is required.')
    return ('Types: deb\nURIs: https://snapshot.ubuntu.com/ubuntu/'+snapshot+'\n'
            'Suites: '+suite+' '+suite+'-updates '+suite+'-security\n'
            'Components: main restricted universe multiverse\nArchitectures: amd64\n'
            'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\nSnapshot: disable\n')


def apt_arguments(sources_file, cache_dir):
    return ['apt-get', '--no-remove', '--no-upgrade',
            '-o', 'Dir::Etc::sourcelist='+sources_file, '-o', 'Dir::Etc::sourceparts=-',
            '-o', 'Dir::Cache::pkgcache='+cache_dir+'/pkgcache.bin',
            '-o', 'Dir::Cache::srcpkgcache='+cache_dir+'/srcpkgcache.bin',
            '-o', 'Dir::Cache::archives='+cache_dir+'/archives',
            '-o', 'Dpkg::Options::=--force-confold']


def check_download_origins(log, snapshot):
    origins = re.findall(r'^(?:Get|Hit|Ign|Err):\d+\s+(https?://\S+)', log, re.MULTILINE)
    prefix = '/ubuntu/'+snapshot
    def selected(origin):
        url = urlsplit(origin)
        return (url.scheme == 'https' and url.hostname == 'snapshot.ubuntu.com'
                and url.port in (None, 443) and not url.username and not url.password
                and (url.path == prefix or url.path.startswith(prefix+'/'))
                and not url.query and not url.fragment)
    if not origins or not all(selected(origin) for origin in origins):
        raise ValueError('APT used a source outside the selected HTTPS Ubuntu snapshot.')
    return sorted(set(origins))


def archive_records(directory):
    records = {}
    for path in sorted(Path(directory).glob('*.deb')):
        control = subprocess.run(['dpkg-deb', '-f', str(path), 'Package', 'Version',
            'Depends', 'Pre-Depends'], text=True, capture_output=True, check=True).stdout
        records[path.name] = {'sha256': sha(path), 'bytes': path.stat().st_size, 'control': control}
    return records


def install_packages(root, work, snapshot, requested, *, download_only=False, suite='noble'):
    """Use a private root; keep receipts and restore its inherited APT inputs.

    The caller owns the root and its private mount namespace, including /proc.
    download_only performs the same metadata, solver, and archive checks without installation.
    """
    root, work = Path(root), Path(work)
    sources = snapshot_sources(snapshot, suite)
    apt = apt_arguments(SOURCES_FILE, CACHE_DIR)
    resolver, lists = root/'etc/resolv.conf', root/'var/lib/apt/lists'
    source_path, cache = root/SOURCES_FILE.lstrip('/'), root/CACHE_DIR.lstrip('/')
    saved_lists = work/'apt-lists.base'
    if resolver.is_symlink() or not resolver.is_file() or lists.is_symlink() or not lists.is_dir():
        raise ValueError('Regular resolver and package-list directory are required.')
    if any(path.exists() or path.is_symlink() for path in (source_path, cache, saved_lists)):
        raise ValueError('Fresh private APT source, cache, and saved-list paths are required.')
    env = ['PATH=/usr/sbin:/usr/bin:/sbin:/bin', 'LANG=C.UTF-8', 'DEBIAN_FRONTEND=noninteractive']
    inside = ['chroot', str(root), '/usr/bin/env', '-i', *env]
    def inventory():
        result = subprocess.run([*inside, 'dpkg-query', '-W', '-f=${binary:Package}\t${Version}\n'],
                                check=True, text=True, capture_output=True)
        return dict(line.split('\t', 1) for line in result.stdout.splitlines())
    before = inventory()
    for pin in requested:
        name, version = pin.split('=', 1)
        existing = before.get(name, before.get(name+':amd64'))
        if existing is not None and existing != version:
            raise ValueError('Pinned request conflicts with an existing package: '+pin)
    (work/'packages-before.json').write_text(json.dumps(before, indent=2)+'\n')
    original_resolver = resolver.read_bytes()
    lists.rename(saved_lists)
    try:
        lists.mkdir(); (lists/'partial').mkdir()
        resolver.write_bytes(Path('/etc/resolv.conf').read_bytes())
        source_path.write_text(sources)
        cache.mkdir(mode=0o755); (cache/'archives').mkdir(mode=0o755)
        (work/'apt-sources.sources').write_text(sources)
        (work/'apt-options.json').write_text(json.dumps(apt, indent=2)+'\n')
        install = ['install', '-y', '--no-install-recommends', *requested]
        with (work/'apt.log').open('w') as log:
            for arguments in (['update'], ['--simulate', *install], ['--download-only', *install]):
                subprocess.run([*inside, *apt, *arguments], stdout=log, stderr=subprocess.STDOUT, check=True)
                log.flush()
                check_download_origins((work/'apt.log').read_text(), snapshot)
            archives = archive_records(cache/'archives')
            (work/'package-archives.json').write_text(json.dumps(archives, indent=2)+'\n')
            if not download_only:
                subprocess.run([*inside, *apt, '--no-download', *install],
                               stdout=log, stderr=subprocess.STDOUT, check=True)
        origins = check_download_origins((work/'apt.log').read_text(), snapshot)
        if not download_only:
            after = inventory()
            if any(after.get(name) != version for name, version in before.items()):
                raise ValueError('Existing package removal or upgrade refused.')
            for pin in requested:
                name, version = pin.split('=', 1)
                if after.get(name, after.get(name+':amd64')) != version:
                    raise ValueError('Requested package version not installed: '+pin)
            (work/'packages.txt').write_text(''.join(name+'\t'+version+'\n' for name, version in sorted(after.items())))
        receipt = dict(apt_snapshot=snapshot, requested=requested, apt_origins=origins,
            apt_sources_sha256=sha(work/'apt-sources.sources'), apt_options_sha256=sha(work/'apt-options.json'),
            package_archives=archives, download_only=download_only)
        (work/'apt-receipt.json').write_text(json.dumps(receipt, indent=2)+'\n')
        return receipt
    finally:
        resolver.write_bytes(original_resolver)
        source_path.unlink(missing_ok=True)
        if cache.exists():
            shutil.rmtree(cache)
        if lists.exists():
            shutil.rmtree(lists)
        saved_lists.rename(lists)
