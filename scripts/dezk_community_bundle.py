#!/usr/bin/env python3
"""Build a Dezk Community Edition bundle from a release bundle (docs/editions.md decision 6).

Run it as the normal user, with no root:

    python3 scripts/dezk_community_bundle.py RELEASE_BUNDLE OUTPUT

RELEASE_BUNDLE is a directory that ``scripts/release_bundle.py build`` (or a commercial release build) wrote.
OUTPUT is a new directory. It holds the release bundle files (hard links where the file system permits), ``dezk_community_install.sh`` from the
release source, and ``community/`` with the host pieces that the install would otherwise download:

- ``firecracker/``: the Firecracker 1.17.0 and jailer binaries from the pinned GitHub release archive;
- ``smoke/``: the diagnostic guest root and kernel from the public Firecracker CI bucket;
- ``debs/``: the PostgreSQL 18 packages for Ubuntu 24.04 amd64 that only the PostgreSQL apt repository has.

Each piece is checked against the pins of the release source (``workspaces/firecracker.py``,
``scripts/install_firecracker.sh``, ``scripts/run_firecracker_smoke.sh``) or against the SHA-256 of the
repository's package index, which it fetched over HTTPS. ``community.json`` records the release manifest
digest and the size and SHA-256 of each added file; the operator checks the digest of ``community.json``.

The build fetches from the network; the install does not fetch these pieces. A dependency that an Ubuntu 24.04
repository (noble, noble-updates or noble-security; main or universe) can satisfy is not bundled: the
install takes it from Ubuntu. On a 26.04 host, APT selects PostgreSQL 18 from the host's configured sources.
The Ubuntu field in community.json describes the bundled PostgreSQL packages.
This is a packaging step, not a security boundary.
"""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

UBUNTU = 'https://archive.ubuntu.com/ubuntu'
UBUNTU_SUITES = ('noble', 'noble-updates', 'noble-security')
PGDG = 'https://apt.postgresql.org/pub/repos/apt'
PGDG_SUITE = 'noble-pgdg'
PG_VERSION = '18'
# The packages that the installer installs from the bundle; their dependencies follow.
PG_ROOTS = (f'postgresql-{PG_VERSION}', f'postgresql-client-{PG_VERSION}', 'postgresql-common')
FIRECRACKER = 'https://github.com/firecracker-microvm/firecracker/releases/download'
FIRECRACKER_CI = 'https://s3.amazonaws.com/spec.ccfc.min/firecracker-ci'
RELEASE_FILES = ('release.json', 'source.tar.gz', 'python.tar.gz', 'wheels.tar.gz', 'python-ft.tar.gz',
                 'wheels-ft.tar.gz', 'desktop.squashfs', 'vmlinux-6.18.44', 'operations.json')
HEX64 = re.compile(r'[0-9a-f]{64}')


def fail(message):
    raise SystemExit(f'dezk_community_bundle: {message}')


def fetch(url, *, limit=512 * 1024 * 1024):
    if not url.startswith('https://'):
        fail(f'Refusing a non-HTTPS source: {url}')
    with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'dezk-community-bundle'}),
                                timeout=300) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        fail(f'{url} is larger than expected.')
    return data


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def file_sha256(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def source_text(release, name):
    with tarfile.open(release / 'source.tar.gz') as archive:
        return archive.extractfile(f'source/{name}').read().decode()


def pin(text, pattern, what):
    found = re.findall(pattern, text)
    if len(found) != 1:
        fail(f'The release source has no single pin for {what}.')
    return found[0]


def packages(text):
    """The stanzas of an apt Packages index, as dicts."""
    result = []
    for stanza in text.split('\n\n'):
        fields, key = {}, None
        for line in stanza.splitlines():
            if line.startswith((' ', '\t')) and key:
                fields[key] += '\n' + line
            elif ':' in line:
                key, value = line.split(':', 1)
                fields[key] = value.strip()
        if 'Package' in fields:
            result.append(fields)
    return result


def index(base, suite, component):
    data = gzip.decompress(fetch(f'{base}/dists/{suite}/{component}/binary-amd64/Packages.gz'))
    return packages(data.decode('utf-8', 'replace'))


def version_ok(candidate, relation, wanted):
    if relation is None:
        return True
    operator = {'>=': 'ge', '<=': 'le', '>>': 'gt', '<<': 'lt', '=': 'eq'}[relation]
    return subprocess.run(['dpkg', '--compare-versions', candidate, operator, wanted]).returncode == 0


def alternatives(field):
    """[[ (name, relation, version), ... ], ...] for a Depends or Pre-Depends field."""
    result = []
    for group in filter(None, (part.strip() for part in field.split(','))):
        options = []
        for option in group.split('|'):
            match = re.fullmatch(r'\s*([a-z0-9.+-]+)(?::any)?\s*(?:\(\s*(>=|<=|>>|<<|=)\s*([^)\s]+)\s*\))?\s*', option)
            if match:
                options.append(match.groups())
        result.append(options)
    return result


class Repository:
    def __init__(self, stanzas):
        self.by_name = {}
        for stanza in stanzas:
            self.by_name.setdefault(stanza['Package'], []).append(stanza)
            for provided in alternatives(stanza.get('Provides', '')):
                for name, _relation, version in provided:
                    self.by_name.setdefault(name, []).append(dict(stanza, _provided_version=version or ''))

    def satisfies(self, name, relation, version):
        return [stanza for stanza in self.by_name.get(name, ())
                if version_ok(stanza.get('_provided_version') or stanza['Version'], relation, version)]


def postgresql_closure(ubuntu, pgdg):
    """The PGDG packages to bundle: the roots, then each dependency that no Ubuntu package satisfies."""
    chosen, queue = {}, list(PG_ROOTS)
    while queue:
        name = queue.pop()
        if name in chosen:
            continue
        candidates = [stanza for stanza in pgdg.by_name.get(name, ()) if stanza['Package'] == name]
        if not candidates:
            fail(f'The PostgreSQL repository has no package {name}.')
        best = candidates[0]
        for stanza in candidates[1:]:
            if version_ok(stanza['Version'], '>>', best['Version']):
                best = stanza
        chosen[name] = best
        for field in ('Pre-Depends', 'Depends'):
            for options in alternatives(best.get(field, '')):
                if any(ubuntu.satisfies(*option) for option in options):
                    continue
                for option in options:
                    found = pgdg.satisfies(*option)
                    if found:
                        queue.append(found[0]['Package'])
                        break
                else:
                    fail(f'No repository satisfies {options} for {name}.')
    return sorted(chosen.values(), key=lambda stanza: stanza['Package'])


def place(source, target):
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


def build(release, output):
    release = release.resolve()
    manifest = json.loads((release / 'release.json').read_bytes())
    for name in manifest['files']:
        if name not in RELEASE_FILES:
            fail(f'The release manifest names an unknown file: {name}')
        if file_sha256(release / name) != manifest['files'][name]['sha256']:
            fail(f'{name} differs from the release manifest.')
    if output.exists():
        fail(f'{output} exists; give a new directory.')
    work = Path(tempfile.mkdtemp(prefix='.dezk-community-', dir=output.parent))
    added = {}

    def add(relative, data, source):
        path = work / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        added[relative] = {'bytes': len(data), 'sha256': sha256(data), 'source': source}

    firecracker = source_text(release, 'workspaces/firecracker.py')
    fc_sha = pin(firecracker, r'FC_SHA = "([0-9a-f]{64})"', 'Firecracker')
    jailer_sha = pin(firecracker, r'JAILER_SHA = "([0-9a-f]{64})"', 'jailer')
    root_sha = pin(firecracker, r'ROOT_SHA = "([0-9a-f]{64})"', 'the diagnostic guest root')
    kernel_sha = pin(firecracker, r'KERNEL_SHA = "([0-9a-f]{64})"', 'the diagnostic guest kernel')
    installer = source_text(release, 'scripts/install_firecracker.sh')
    version = pin(installer, r'FIRECRACKER_VERSION="([0-9.]+)"', 'the Firecracker version')
    archive_sha = pin(installer, r'FIRECRACKER_ARCHIVE_SHA256="([0-9a-f]{64})"', 'the Firecracker archive')
    url = f'{FIRECRACKER}/v{version}/firecracker-v{version}-x86_64.tgz'
    archive = fetch(url)
    if sha256(archive) != archive_sha:
        fail('The Firecracker archive differs from its pin.')
    with tarfile.open(fileobj=io.BytesIO(archive)) as members:
        for name, expected in (('firecracker', fc_sha), ('jailer', jailer_sha)):
            member = next(item for item in members.getmembers()
                          if item.isfile() and item.name.endswith(f'/{name}-v{version}-x86_64'))
            data = members.extractfile(member).read()
            if sha256(data) != expected:
                fail(f'The {name} binary differs from its pin.')
            add(f'community/firecracker/{name}', data, url)
    smoke = source_text(release, 'scripts/run_firecracker_smoke.sh')
    ci_build = pin(smoke, r'FIRECRACKER_CI_BUILD="([^"]+)"', 'the Firecracker CI build')
    for name, expected in (('ubuntu-24.04.squashfs', root_sha), ('vmlinux-6.18.44', kernel_sha)):
        url = f'{FIRECRACKER_CI}/{ci_build}/x86_64/{name}'
        data = fetch(url)
        if sha256(data) != expected:
            fail(f'{name} differs from its pin.')
        add(f'community/smoke/{name}', data, url)
    ubuntu = Repository([stanza for suite in UBUNTU_SUITES for component in ('main', 'universe')
                         for stanza in index(UBUNTU, suite, component)])
    pgdg = Repository(index(PGDG, PGDG_SUITE, 'main'))
    for stanza in postgresql_closure(ubuntu, pgdg):
        if not HEX64.fullmatch(stanza.get('SHA256', '')):
            fail(f'The index gives no SHA-256 for {stanza["Package"]}.')
        url = f'{PGDG}/{stanza["Filename"]}'
        data = fetch(url)
        if sha256(data) != stanza['SHA256']:
            fail(f'{stanza["Package"]} differs from the repository index.')
        add(f'community/debs/{Path(stanza["Filename"]).name}', data, url)
    for name in ('release.json', *manifest['files']):  # The manifest lists every file but itself.
        place(release / name, work / name)
    (work / 'dezk_community_install.sh').write_text(source_text(release, 'scripts/dezk_community_install.sh'))
    (work / 'dezk_community_install.sh').chmod(0o755)
    document = {'schema': 1, 'release_commit': manifest['release_commit'],
                'release_manifest_sha256': file_sha256(release / 'release.json'),
                'firecracker_version': version, 'postgresql_version': PG_VERSION,
                'ubuntu': '24.04 amd64', 'files': dict(sorted(added.items()))}
    (work / 'community.json').write_text(json.dumps(document, indent=1, sort_keys=True) + '\n')
    work.rename(output)
    return {'bundle': str(output), 'community_sha256': file_sha256(output / 'community.json'),
            'release_commit': manifest['release_commit'], 'added': len(added)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('release', type=Path, help='A release bundle directory from release_bundle.py build.')
    parser.add_argument('output', type=Path, help='A new output directory.')
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        parser.error('Build as a normal user, not as root.')
    print(json.dumps(build(args.release, args.output.absolute()), sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
