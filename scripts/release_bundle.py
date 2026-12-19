#!/usr/bin/env python3
"""Build, verify, and stage a Dezk release bundle without switching service state (docs/editions.md).

This is the open release tool: it uses only the Python standard library, and it runs alone as one file.
An edition adds its own parts through an `Edition` object; the open edition adds none.
Another edition's builder gives its own `Edition` and keeps its own commands.
This tool does not enroll users, migrate state, or admit a release, and it is packaging, not a security boundary.
"""

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
# Rollback for one release: an edition builder of an earlier release runs this module from the source it
# names and takes this name from it. The current builders import it themselves.
from types import MappingProxyType  # noqa: F401


FILES = ('source.tar.gz', 'python.tar.gz', 'wheels.tar.gz',
         'desktop.squashfs', 'vmlinux-6.18.44', 'operations.json')
MANIFEST_FIELDS = {'schema', 'release_commit', 'python_version', 'files'}
# Schema 2 adds the calendar version and the build time; schema 1 bundles still verify,
# because a rollback stages an earlier release.
MANIFEST_FIELDS_2 = MANIFEST_FIELDS | {'version', 'built_at'}
# ADR 0279 release amendment: schema 3 has the fields of schema 2 and also lists the free-threaded
# interpreter and the wheels of the content service. Readers take it before a build writes it.
FILES_FT = ('python-ft.tar.gz', 'wheels-ft.tar.gz')
PYTHON_FT_DIR = 'cpython-3.14.7-linux-x86_64-gnu-freethreaded'
# The python-build-standalone freethreaded archive (owner answer 1), pinned as ROOT_SHA pins the guest image.
PYTHON_FT_ARCHIVE = 'cpython-3.14.7+20260901-x86_64-unknown-linux-gnu-freethreaded-install_only_stripped.tar.gz'
PYTHON_FT_ARCHIVE_SHA = '0b3b601668f43582f6cdb1c49664a328ea4c48619fe0fd246416b56420965b92'
CONTENT_REQUIREMENTS = 'scripts/content_runtime_requirements.txt'
CONTENT_BUILD_REQUIREMENTS = 'scripts/content_build_requirements.txt'
# Ubuntu 24.04, the system of the install hosts, so that psycopg-c links their glibc. Its libpq-dev comes
# from noble-pgdg, as the PostgreSQL 18 of the install hosts does.
CONTENT_BUILD_IMAGE = 'ubuntu@sha256:534baea6a22c03a63003dbc8dbe78fe34bc0d7e595d9a9dc9834884ff530eb55'
PGDG_KEY_FINGERPRINT = 'B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8'
BUILDER_IMAGE_REPOSITORY = 'dezk-release-builder'
BUILDER_SCHEMA = 1
# Bump this date to rebuild cached builder images with refreshed OS/libpq apt packages and security updates.
BUILDER_IMAGE_REFRESH = '2026-12-19'
BUILDER_APT_PACKAGES = ('ca-certificates', 'curl', 'gnupg', 'gcc', 'libc6-dev', 'binutils')
BUILDER_PGDG_PACKAGES = ('libpq-dev',)
BUILDER_CONTENT_BUILD_WHEELS = '/opt/dezk-release-builder/content-build-wheels'


def pgdg_key_check(path):
    """The shell test that a key file holds the PGDG signing key and no other key."""
    return (f"test \"$(gpg --show-keys --with-colons {path} | awk -F: '$1 == \"pub\" {{getline; print $10}}')\" "
            f"= {PGDG_KEY_FINGERPRINT}")
CONTENT_LIBPQ_VERSION = 180000
# What the content service imports; the build refuses an environment that cannot import each of them.
# ADR 0279 release amendment decision 4 has the same list.
CONTENT_IMPORTS = ('ssl', 'hashlib', 'sqlite3', 'ctypes', 'cryptography', 'aiohttp', 'django', 'yaml', 'psycopg')
# A calendar version. An edition may mark its versions with a short label of lower-case letters, from a registry of
# its own (Edition.version_registry); the open edition marks none.
VERSION = re.compile(r'(20[0-9]{2})\.(1[0-2]|[1-9])\.(3[01]|[12][0-9]|[1-9])(?:\.([2-9]|[1-9][0-9]+))?(?:-([a-z]{1,16}))?\Z')
BUILT_AT = re.compile(r'(20[0-9]{2})-([0-9]{2})-([0-9]{2})T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z')
VERSION_REGISTRY = Path.home() / '.local/state/agent-platform/release-versions.json'
# The source archive holds this list in place of `.git`.
SOURCE_FILES = 'release-files.json'
# A release goes into customer accounts (ADR 0234), whose owners can read every file. It ships
# only what an install runs or reads: no documents, tests, CI configuration or development scripts.
UNSHIPPED = ('docs/', '.gitlab/', '.claude/', 'testing/', 'HANDOFF.md')
# The documents under docs/ that run time reads. The open edition reads none; an edition adds its own
# (Edition.shipped_documents).
SHIPPED_DOCUMENTS = frozenset()
IMPORTED = re.compile(r'^[ \t]*(?:from|import)[ \t]+([A-Za-z_][\w.]*)', re.MULTILINE)
HEX64 = re.compile(r'[0-9a-f]{64}\Z')
HEX40 = re.compile(r'[0-9a-f]{40}\Z')
PYTHON_DIR = 'cpython-3.14.7-linux-x86_64-gnu'
# The normalized uv install of python-build-standalone 20260901 (install_only_stripped).
# The pin includes the relocatable sysconfig module and the BUILD and EXTERNALLY-MANAGED files.
PYTHON_TREE_SHA = 'b572f23f7976e9859331c0fc6b66a44666b5b3254cd53b3024942b1fbf92d9dc'
PYTHON_SYSCONFIG = 'lib/python3.14/_sysconfigdata__linux_x86_64-linux-gnu.py'
PYTHON_PREFIX_TOKEN = '@DEZK_PYTHON_PREFIX@'
# Bytecode that a run of the tree writes. It is not part of the digest, so the release leaves it out.
BYTECODE = '__pycache__'
# The extras of the project wheel that the open edition builds and installs.
EXTRAS = '[desktop-test]'


def fail(message):
    raise SystemExit(message)


def digest(path):
    hash_value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            hash_value.update(chunk)
    return hash_value.hexdigest()


def encoded(value):
    return (json.dumps(value, sort_keys=True, separators=(',', ':'),
                       ensure_ascii=False) + '\n').encode()


def no_duplicate_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            fail('Duplicate release manifest field.')
        result[key] = value
    return result


def install_desktop_client(source):
    subprocess.run([sys.executable, str(source / 'scripts/install_desktop_client.py'),
                    '--root', str(source / '.artifacts/desktop-client')], cwd=source, check=True)
    check_desktop_client(source)


# The open edition marker that the export writes (scripts/dezk_export.py GENERATED, workspaces.edition.OPEN_MARKER):
# an open tree runs the open edition only with these exact bytes.
OPEN_MARKER = 'workspaces/open_edition.json'
OPEN_MARKER_BYTES = b'{"edition": "open"}\n'


def check_open_marker(source):
    """The open release source holds the open edition marker with its exact bytes, so a release without it refuses
    here, at stage, and does not start as a tree with extensions that lacks its plugins."""
    try:
        marker = (source / OPEN_MARKER).read_bytes()
    except OSError:
        marker = None
    if marker != OPEN_MARKER_BYTES:
        fail('The open edition marker of the release source is missing or changed.')


def check_desktop_client(source):
    installer = ast.parse((source / 'scripts/install_desktop_client.py').read_text())
    constants = {target.id: ast.literal_eval(node.value)
                 for node in installer.body if isinstance(node, ast.Assign)
                 for target in node.targets if isinstance(target, ast.Name) and target.id in ('VERSION', 'SHA256')}
    version, expected = constants.get('VERSION'), constants.get('SHA256')
    if (type(version) is not str or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version)
            or type(expected) is not str or not HEX64.fullmatch(expected)):
        fail('Invalid pinned desktop client.')
    vendor = source / '.artifacts/desktop-client'
    archive = vendor / f'novnc-{version}.tar.gz'
    if not archive.is_file() or archive.is_symlink() or digest(archive) != expected:
        fail('Pinned desktop client archive is missing or changed.')
    with tarfile.open(archive) as client:
        members = client.getmembers()
        names = {member.name for member in members}
        if not {f'noVNC-{version}/core/rfb.js', f'noVNC-{version}/LICENSE.txt'} <= names:
            fail('Desktop client archive is incomplete.')
        for member in members:
            target = vendor / member.name
            if (not target.resolve().is_relative_to(vendor.resolve()) or target.is_symlink()
                    or not (member.isdir() or member.isfile())):
                fail('Invalid desktop client member.')
            if member.isdir():
                if not target.is_dir():
                    fail('Extracted desktop client directory is missing.')
            else:
                if not target.is_file() or target.stat().st_size != member.size:
                    fail('Extracted desktop client file is missing or changed.')
                with client.extractfile(member) as stream:
                    expected_file = hashlib.file_digest(stream, 'sha256').hexdigest()
                if digest(target) != expected_file:
                    fail('Extracted desktop client file changed.')


class Edition:
    """What an edition adds to the open release bundle (docs/editions.md). The open edition adds nothing.

    Another edition's builder gives a subclass. Each method runs at one fixed place of `build`,
    `stage` or `check_staged_release`, so an edition cannot change the order of the open steps."""

    # The edition that a process of the release runs (workspaces.edition); the operation catalog check names it.
    name = 'open'
    # The distribution name of the project wheel that the build makes and the stage installs (docs/editions.md decision 9).
    project = 'dezk'
    # The extras of the project wheel that the build makes and the stage installs.
    extras = EXTRAS
    # Requirement files of the source that the build adds to the wheels and the stage installs on top of the
    # project wheel: an edition's own dependencies, which the open pyproject.toml does not name.
    requirements = ()
    # Hashed requirement lock file of the source, matching pyproject.toml and edition.requirements.
    locked_requirements = 'scripts/release_requirements.txt'
    # The prefix of the build's temporary folder.
    build_prefix = 'dezk-release-build-'
    # The source files that a staged release must hold.
    required_source_files = ('manage.py',)
    # The documents under docs/ that the release ships.
    shipped_documents = SHIPPED_DOCUMENTS

    def add_build_arguments(self, builder):
        """Add options to the build command, after --output."""

    def version_registry(self, args):
        """The build host's registry of release versions and the label of a version (``-`` and lower-case letters,
        or empty). The open edition uses one registry and marks no version."""
        return VERSION_REGISTRY, ''

    def add_commands(self, commands):
        """Add commands after check-staged."""

    def run_command(self, args):
        """Run a command that `add_commands` added; False for a command of the open tool."""
        return False

    def prepare_source(self, source, args):
        """Change the build checkout after the frontend check, before the version and the file list.
        Every edition serves the desktop through the pinned noVNC client."""
        install_desktop_client(source)

    def compiled_modules(self, source, free_threaded):
        """The source files that the release ships compiled in place of their source; the open edition has none."""
        return ()

    def compile_modules(self, python, python_ft, source, names):
        """Compile `names` and remove their source; the open edition has none to compile."""

    def operation_probe(self):
        """The program that prints the operations of the source's launch services (`operation_catalog`)."""
        return OPERATION_PROBE

    def check_source(self, source):
        """Check the staged source after the frontend check: the pinned desktop client and the open edition
        marker."""
        check_desktop_client(source)
        check_open_marker(source)

    def check_staged_release(self, release, expected_sha256, **options):
        return check_staged_release(release, expected_sha256, edition=self, **options)

    def root_pin(self, source):
        """The source file and its constant that pin the root image of the source's edition."""
        return 'workspaces/desktop_provider.py', guest_root_constant(source)

    builder_wheels = ()


OPEN = Edition()


def release_git(source, *arguments, **options):
    """Run one read-only Git command in a release source against a private copy of its index.

    Git 2.47 can rewrite a racy index even with optional locks disabled.
    A check that runs as root under umask 077 then leaves the frozen release's index at mode 600.
    The copy keeps the release's index bytes and mode unchanged.
    """
    environment = {**options.pop('env', os.environ), 'GIT_OPTIONAL_LOCKS': '0'}
    # A worktree keeps its index outside `.git`; this lookup does not read the index.
    original = Path(source) / subprocess.run(['git', 'rev-parse', '--git-path', 'index'], cwd=source,
        env=environment, capture_output=True, text=True, check=True, timeout=30).stdout.strip()
    with tempfile.TemporaryDirectory(prefix='dezk-release-index-') as temporary:
        index = Path(temporary) / 'index'
        shutil.copyfile(original, index)
        index.chmod(0o600)
        return subprocess.run(['git', *arguments], cwd=source, env={**environment, 'GIT_INDEX_FILE': str(index)},
                              **options)


def git_blob(data):
    return hashlib.sha1(b'blob %d\0' % len(data) + data, usedforsecurity=False).hexdigest()


def test_module(path):
    return path.endswith('.py') and path.rsplit('/', 1)[-1].startswith('test_')


def shipped_paths(source, paths, documents=SHIPPED_DOCUMENTS):
    """The tracked paths that a release ships. A test module ships only while shipped code imports it,
    as some live-check scripts still import helpers from test modules."""
    kept = {path for path in paths
            if (not path.startswith(UNSHIPPED) or path in documents) and not test_module(path)}
    tests = {path for path in paths if test_module(path) and not path.startswith(UNSHIPPED)}
    names = {}
    for path in tests:
        module = path[:-3].replace('/', '.')
        names[module] = names[module.rsplit('.', 1)[-1]] = path
    scanned = set()
    while True:
        new = [path for path in kept if path.endswith('.py') and path not in scanned]
        if not new:
            return kept
        for path in new:
            scanned.add(path)
            try:
                text = (Path(source) / path).read_text()
            except (OSError, UnicodeDecodeError):
                continue
            for name in IMPORTED.findall(text):
                if name in names:
                    kept.add(names[name])


def source_files(source, commit, documents=SHIPPED_DOCUMENTS):
    """The list that stands for the Git directory in a release source.
    It names the commit and gives the Git mode and blob of each tracked file that the archive holds."""
    listed = subprocess.run(['git', '-C', str(source), 'ls-files', '--stage', '-z'], capture_output=True,
                            check=True, timeout=30).stdout.decode()
    entries = {}
    for record in filter(None, listed.split('\0')):
        fields, path = record.split('\t', 1)
        mode, blob, _stage = fields.split()
        if mode not in ('100644', '100755', '120000'):
            fail(f'A release source cannot list a {mode} entry: {path}')
        entries[path] = [mode, blob]
    kept = shipped_paths(source, set(entries), documents)
    return {'schema': 1, 'commit': commit, 'files': {path: entries[path] for path in sorted(kept)}}


def remove_unshipped(source, listed):
    """Remove the tracked files that the release does not ship, before the archive and the project wheel
    are made from the source; untracked build outputs stay."""
    tracked = subprocess.run(['git', '-C', str(source), 'ls-files', '-z'], capture_output=True, check=True,
                             timeout=30).stdout.decode().split('\0')
    for path in filter(None, tracked):
        if path not in listed['files']:
            item = Path(source) / path
            item.unlink(missing_ok=True)
            # A folder that held only unshipped files goes too.
            for folder in item.parents:
                if folder == Path(source) or any(folder.iterdir()):
                    break
                folder.rmdir()


def listed_release_commit(source):
    """The commit of a release source without `.git`, or None when a listed file differs.
    It compares what `git diff HEAD` compares: each tracked file's presence, kind, executable bit and bytes."""
    source = Path(source)
    try:
        document = json.loads((source / SOURCE_FILES).read_bytes(), object_pairs_hook=no_duplicate_fields)
        if (type(document) is not dict or set(document) != {'schema', 'commit', 'files'} or document['schema'] != 1
                or type(document['commit']) is not str or not HEX40.fullmatch(document['commit'])
                or type(document['files']) is not dict):
            return None
        for name, (mode, blob) in document['files'].items():
            path = Path(name)
            if path.is_absolute() or '..' in path.parts:
                return None
            item = source / path
            status = item.lstat()
            if mode == '120000':
                data = os.fsencode(os.readlink(item)) if stat.S_ISLNK(status.st_mode) else None
            elif stat.S_ISREG(status.st_mode) and bool(status.st_mode & stat.S_IXUSR) == (mode == '100755'):
                data = item.read_bytes()
            else:
                data = None
            if data is None or git_blob(data) != blob:
                return None
    except (FileNotFoundError, ValueError, TypeError):
        return None
    return document['commit']


def clean_release_commit(source):
    """Return the HEAD commit of a release source, or None when a tracked file differs from it.
    A release built after an internal issue has no `.git`; its file list stands for it. A rollback bundle still has `.git`."""
    if not (Path(source) / '.git').exists():
        return listed_release_commit(source)
    commit = release_git(source, 'rev-parse', 'HEAD', capture_output=True, text=True, check=True,
                         timeout=30).stdout.strip()
    clean = release_git(source, 'diff', '--quiet', 'HEAD', '--', stderr=subprocess.DEVNULL,
                        timeout=30).returncode == 0
    return commit if clean else None


def manifest_document(path, expected_sha256):
    if not HEX64.fullmatch(expected_sha256):
        fail('A lower-case SHA-256 of release.json is required.')
    if (not path.is_file() or path.is_symlink()
            or path.stat().st_size > 16 * 1024
            or digest(path) != expected_sha256):
        fail('Release manifest digest mismatch.')
    try:
        document = json.loads(path.read_bytes(), object_pairs_hook=no_duplicate_fields)
    except (OSError, UnicodeError, ValueError):
        fail('Invalid release manifest.')
    if type(document) is dict and document.get('schema') in (2, 3) and set(document) == MANIFEST_FIELDS_2:
        if not version_matches(document['version'], document['built_at']):
            fail('Invalid release version or build time.')
    elif (type(document) is not dict or set(document) != MANIFEST_FIELDS
            or type(document['schema']) is not int or document['schema'] != 1):
        fail('Invalid release manifest fields.')
    if (type(document['schema']) is not int
            or type(document['release_commit']) is not str
            or not HEX40.fullmatch(document['release_commit'])
            or document['python_version'] != '3.14.7'
            or type(document['files']) is not dict
            or set(document['files']) != set(FILES) | (set(FILES_FT) if document['schema'] == 3 else set())):
        fail('Invalid release manifest fields.')
    for name in document['files']:
        value = document['files'][name]
        if (type(value) is not dict or set(value) != {'sha256', 'bytes'}
                or type(value['sha256']) is not str
                or not HEX64.fullmatch(value['sha256'])
                or type(value['bytes']) is not int or value['bytes'] <= 0):
            fail(f'Invalid release file record: {name}.')
    return document


def version_matches(version, built_at):
    """A calendar version (``2026.11.3``, ``2026.11.3.2``, or either with a label) whose date is the UTC build date."""
    if type(version) is not str or type(built_at) is not str:
        return False
    named, built = VERSION.fullmatch(version), BUILT_AT.fullmatch(built_at)
    return bool(named and built and tuple(map(int, named.groups()[:3])) == tuple(map(int, built.groups())))


def assign_version(registry, commit, now, suffix=''):
    """The release's ``(version, built_at)`` from the build host's registry.

    A rebuild of a commit keeps its version. A new commit takes the build day's version; a later
    build on the same day adds a counter from 2. Each version carries ``suffix`` (``-`` and a label, or empty),
    and a registry entry with another label is malformed. The registry is replaced atomically."""
    if suffix and not re.fullmatch(r'-[a-z]{1,16}', suffix):
        fail('Invalid release version label.')
    registry = Path(registry)
    try:
        known = json.loads(registry.read_text())
    except FileNotFoundError:
        known = {}
    if type(known) is not dict:
        fail('The release version registry is malformed.')
    if commit in known:
        entry = known[commit]
        if (type(entry) is not dict or not version_matches(entry.get('version'), entry.get('built_at'))
                or (VERSION.fullmatch(entry['version']).group(5) or '') != suffix[1:]):
            fail('The release version registry is malformed.')
        return entry['version'], entry['built_at']
    built_at = now.strftime('%Y-%m-%dT%H:%M:%SZ')
    day = f'{now.year}.{now.month}.{now.day}'
    taken = {entry.get('version') for entry in known.values() if type(entry) is dict}
    version, counter = day + suffix, 1
    while version in taken:
        counter += 1
        version = f'{day}.{counter}{suffix}'
    known[commit] = {'version': version, 'built_at': built_at}
    registry.parent.mkdir(parents=True, exist_ok=True)
    temporary = registry.with_name(registry.name + '.new')
    temporary.write_text(json.dumps(known, indent=2, sort_keys=True) + '\n')
    os.replace(temporary, registry)
    return version, built_at


def release_manifest(directory, expected_sha256):
    document = manifest_document(directory / 'release.json', expected_sha256)
    for name, value in document['files'].items():
        item = directory / name
        if (not item.is_file() or item.is_symlink()
                or item.stat().st_size != value['bytes']
                or digest(item) != value['sha256']):
            fail(f'Release file digest mismatch: {name}.')
    return document


def archive_tree(source, archive, prefix, leave_out=(), leave_out_folders=()):
    """Archive a tree; `leave_out` names top paths, relative to the tree, that the archive does not hold, and
    `leave_out_folders` names folders that it does not hold at any depth."""
    skipped = tuple(f'{prefix}/{name}' for name in leave_out)
    def kept(member):
        if member.isdir() and member.name.rpartition('/')[2] in leave_out_folders:
            return None
        if member.name in skipped or member.name.startswith(tuple(name + '/' for name in skipped)):
            return None
        return member.replace(uid=0, gid=0, uname='root', gname='root', deep=False)
    with tarfile.open(archive, 'w:gz') as target:
        target.add(source, arcname=prefix, recursive=True, filter=kept)


def pinned_hash(source, filename, constant):
    tree = ast.parse((source / filename).read_text())
    values = [ast.literal_eval(node.value) for node in ast.walk(tree)
              if isinstance(node, ast.Assign) and any(
                  isinstance(target, ast.Name) and target.id == constant
                  for target in node.targets)]
    if len(values) != 1 or type(values[0]) is not str or not HEX64.fullmatch(values[0]):
        fail(f'Invalid release {constant}.')
    return values[0]


# Note: a source gives the ceiling of its edition's launch services (demo_runtime.catalog_operations).
OPERATION_PROBE = (
    'import json, sys\n'
    "sys.path.insert(0, 'scripts')\n"
    'import demo_runtime\n'
    'print(json.dumps(demo_runtime.catalog_operations()))\n'
)


def operation_catalog(source, python=sys.executable, edition=None):
    # The probe names the edition of the release before the source reads any part of its launch services, so
    # the operations of an edition never follow the plugins that the builder's own interpreter declares.
    program = (OPEN if edition is None else edition).operation_probe()
    named = {} if edition is None else {'DEZK_EDITION': edition.name}
    return json.loads(subprocess.check_output(
        [python, '-c', program], cwd=source, text=True,
        env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', **named}))


APT_MIRROR_ENVIRONMENT = 'DEZK_APT_MIRROR'


def apt_setup():
    """The first steps of each Ubuntu build container: retry each fetch, and use the Ubuntu mirror that
    ``DEZK_APT_MIRROR`` names in place of archive.ubuntu.com and security.ubuntu.com. On 2026-11-23 the
    Canonical servers did not answer from the build host while mirrors.edge.kernel.org did. apt still checks
    each package against the signed index, so a mirror changes only where the bytes come from."""
    steps = ['export DEBIAN_FRONTEND=noninteractive',
             # A dropped connection on the build host failed a release (2026-11-11); retry each fetch.
             'echo \'Acquire::Retries "5";\' > /etc/apt/apt.conf.d/80-retries']
    mirror = os.environ.get(APT_MIRROR_ENVIRONMENT, '')
    if mirror:
        if not re.fullmatch(r'https?://[A-Za-z0-9.-]+(/[A-Za-z0-9._~/-]*)?', mirror):
            raise SystemExit(f'{APT_MIRROR_ENVIRONMENT} must be an http or https URL of an Ubuntu mirror.')
        steps.append('sed -i ' + shlex.quote(f's|http://archive.ubuntu.com/ubuntu|{mirror}|g; '
                                             f's|http://security.ubuntu.com/ubuntu|{mirror}|g')
                     + ' /etc/apt/sources.list.d/ubuntu.sources')
    return steps


def licence_checker(source):
    """docs/editions.md decision 6: the release commit's licence check, or None for a commit without it.
    This file runs alone in some places, so it loads the check from the source tree, with no bytecode."""
    path = source / 'scripts/licence_check.py'
    if not path.is_file() or not (source / 'scripts/licence_approved.json').is_file():
        return None
    namespace = {'__file__': str(path), '__name__': 'release_licence_check'}
    exec(compile(path.read_text(), str(path), 'exec'), namespace)  # noqa: S102  # loads release tree check without bytecode
    return namespace


def build_frontend(source, checker=None):
    """The built frontend left git on 2026-10-11; build it from the release
    commit's lockfile. An older commit that tracks its bundle is left alone.
    Returns the licences of the shipped npm packages, read before `node_modules` is removed."""
    include = 'tenancy/templates/tenancy/chat_assets.html'
    if subprocess.run(['git', '-C', str(source), 'ls-files', '--error-unmatch', include],
                      capture_output=True).returncode == 0:
        return []
    npm = shutil.which('npm')
    if npm is None:
        fail('npm is required to build the release frontend.')
    frontend = str(source / 'frontend')
    subprocess.run([npm, '--prefix', frontend, 'ci', '--no-audit', '--no-fund'], check=True)
    subprocess.run([npm, '--prefix', frontend, 'run', 'build'], check=True)
    licences = list(checker['npm_licences'](source / 'frontend')) if checker else []
    shutil.rmtree(source / 'frontend' / 'node_modules')
    if not (source / include).is_file():
        fail('The frontend build wrote no include.')
    return licences


SEED_SCAN = 'seed-scan.json'


def include_seed_scan(source, given=None):
    """The scan of the release's platform skill seeds, as ``seed-scan.json`` in the source archive, which
    the release manifest covers. An install publishes a seed only when its digest and a `safe` verdict are in this
    file (``refresh_platform_seeds --release-skills``). ``given`` is a scan that the caller made of this commit
    (``scripts/seed_scan.py``); without it the build runs the release's own ``scripts/seed_scan.py`` here. A build
    host with no pinned skill scanner, or a scan that fails, stops the build; there is no option to build
    with no scan. Returns True. The scan is an application guard, not a boundary (ADR 0124)."""
    target = Path(source) / SEED_SCAN
    if given is not None:
        shutil.copyfile(given, target)  # An ignored file, so the source stays clean.
        return True
    code = subprocess.run([sys.executable, '-I', '-B', str(Path(source) / 'scripts/seed_scan.py'),
                           str(Path(source) / 'scripts/platform_skill_seeds'), str(target)],
                          cwd=source, timeout=1800).returncode
    if code == 3:  # The scan wrote the roots that it tried; a release with no scan publishes no seed.
        fail('This build host has no skill scanner, so the build stops: a release with no seed scan publishes no '
             'platform skill.')
    if code or not target.is_file():
        fail('The seed scan failed.')
    return True


def write_release_facts(source, repo, commit, version, built_at):
    """The facts the About box shows (control_plane/build_info.py), in the file that an install reads."""
    count = subprocess.run(['git', '-C', str(repo), 'rev-list', '--count', commit], capture_output=True, text=True,
                           check=True, timeout=30).stdout.strip()
    facts = source / 'control_plane/release-info.json'
    facts.write_text(json.dumps({'schema': 1, 'version': version, 'build': count, 'commit': commit[:9],
                                 'built_at': built_at}, sort_keys=True) + '\n')
    facts.chmod(0o644)  # The web service reads its runtime copy under its own identity.


PINNED_REQUIREMENT = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9._,-]+\])?==[A-Za-z0-9.+!_-]+')
LOCKED_REQUIREMENT = re.compile(r'([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9.+!_-]+)')
SHA256_HASH = re.compile(r'sha256:[0-9a-f]{64}\Z')


def _normalize_package_name(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def _parse_direct_pin(entry, label):
    """Parse one direct ``name([extras])?==version`` specifier (with optional ``; marker``)."""
    spec = entry.split(';', 1)[0].strip()
    if not PINNED_REQUIREMENT.fullmatch(spec):
        fail(f'{label}: pin each requirement to one version (name==version): {entry}')
    raw_name, _, version = spec.partition('==')
    package = raw_name.split('[', 1)[0]
    return _normalize_package_name(package), version


def _read_logical_lines(path):
    """Join trailing-backslash continuations and strip comments/blank lines."""
    lines, pending = [], []
    for raw in Path(path).read_text(encoding='utf-8').splitlines():
        stripped = raw.strip()
        if not pending and (not stripped or stripped.startswith('#')):
            continue
        if stripped.endswith('\\'):
            pending.append(stripped[:-1].strip())
        else:
            pending.append(stripped)
            lines.append(' '.join(part for part in pending if part))
            pending.clear()
    if pending:
        lines.append(' '.join(part for part in pending if part))
    return lines


def locked_requirement_file(source, edition=OPEN):
    """Validate and return the edition's hashed lock requirements path in ``source``."""
    source = Path(source)
    requirement_arguments(source, edition)
    locked_rel = getattr(edition, 'locked_requirements', None)
    if not locked_rel:
        fail('The edition defines no locked requirements file.')
    locked_path = source / locked_rel
    if not locked_path.is_file():
        fail(f'The release commit has no {locked_rel}.')
    locked_versions = {}
    for line in _read_logical_lines(locked_path):
        entry, *hash_parts = line.split(' --hash=')
        if not hash_parts:
            fail(f'{locked_rel}: every locked requirement must include --hash=sha256: {line}')
        for hash_value in hash_parts:
            if not SHA256_HASH.fullmatch(hash_value.strip()):
                fail(f'{locked_rel}: invalid requirement hash: {hash_value.strip()}')
        spec = entry.split(';', 1)[0].strip()
        match = LOCKED_REQUIREMENT.fullmatch(spec)
        if not match:
            fail(f'{locked_rel}: pin each requirement to one version (name==version): {entry}')
        locked_versions.setdefault(_normalize_package_name(match.group(1)), set()).add(match.group(2))
    pyproject_path = source / 'pyproject.toml'
    if not pyproject_path.is_file():
        fail('The release commit has no pyproject.toml.')
    project = tomllib.loads(pyproject_path.read_text(encoding='utf-8')).get('project', {})
    expected = [(entry, 'pyproject.toml') for entry in project.get('dependencies', ())]
    extras_raw = (edition.extras or '').strip()
    if extras_raw:
        if not (extras_raw.startswith('[') and extras_raw.endswith(']')):
            fail(f'Invalid edition extras specification: {edition.extras}')
        optional = project.get('optional-dependencies', {})
        for extra in (item.strip() for item in extras_raw[1:-1].split(',') if item.strip()):
            if extra not in optional:
                fail(f'pyproject.toml has no optional dependency extra {extra}.')
            expected.extend((entry, f'pyproject.toml[{extra}]') for entry in optional[extra])
    for name in edition.requirements:
        for line in (source / name).read_text(encoding='utf-8').splitlines():
            cleaned = line.split('#', 1)[0].strip()
            if cleaned:
                expected.append((cleaned, name))
    for entry, label in expected:
        package, version = _parse_direct_pin(entry, label)
        versions = locked_versions.get(package)
        if not versions or version not in versions:
            fail(f'{locked_rel} does not match {label} for {package}=={version} (found {sorted(versions or ())}).')
    return locked_path


def requirement_arguments(source, edition):
    """The pip arguments of the edition's requirement files in ``source``. Each file must exist, and each line that
    is not empty or a comment must pin one package to one version (``name==version``)."""
    arguments = []
    for name in edition.requirements:
        path = Path(source) / name
        if not path.is_file():
            fail(f'The release commit has no {name}.')
        for line in path.read_text().splitlines():
            line = line.split('#', 1)[0].strip()
            if line and not PINNED_REQUIREMENT.fullmatch(line):
                fail(f'{name}: pin each requirement to one version (name==version): {line}')
        arguments += ['-r', str(path)]
    return arguments


def build(args, edition=OPEN):
    if not HEX40.fullmatch(args.commit):
        fail('An exact lower-case release commit is required.')
    output = args.output.resolve()
    if output.exists():
        fail('Use a new release bundle directory.')
    python_input = args.python_tree.resolve()
    if python_input.name != PYTHON_DIR or not python_input.is_dir():
        fail('Expected portable Python 3.14.7 tree.')
    if output.is_relative_to(python_input):
        fail('The release output must be outside the Python input tree.')
    with tempfile.TemporaryDirectory(prefix=edition.build_prefix, dir=output.parent) as temporary:
        temporary = Path(temporary)
        python = temporary / PYTHON_DIR
        copy_portable_python(python_input, python)
        checked_python_tree(python)
        if subprocess.check_output([str(python / 'bin/python3.14'), '--version'],
                                   text=True).strip() != 'Python 3.14.7':
            fail('Expected portable Python 3.14.7 tree.')
        source = temporary / 'source'
        subprocess.run(['git', 'init', '-q', str(source)], check=True)
        subprocess.run(['git', '-C', str(source), 'fetch', '--depth=1',
                        args.repo.resolve().as_uri(), args.commit], check=True)
        subprocess.run(['git', '-C', str(source), 'checkout', '--detach', '-q',
                        'FETCH_HEAD'], check=True)
        if subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'],
                                   text=True).strip() != args.commit:
            fail('Cloned source commit changed.')
        checker = licence_checker(source)
        licences = build_frontend(source, checker)
        if checker:
            for record in sorted(source.glob('guest/hermes/runtime*/licenses.json')):
                licences += checker['hermes_licences'](record)
        check_frontend(source)
        edition.prepare_source(source, args)
        include_seed_scan(source, getattr(args, 'seed_scan', None))
        from datetime import datetime, timezone
        registry, suffix = edition.version_registry(args)
        version, built_at = assign_version(args.version_registry or registry, args.commit, datetime.now(timezone.utc),
                                           suffix)
        write_release_facts(source, args.repo.resolve(), args.commit, version, built_at)
        # The archive holds no `.git`; the file list stands for it. It holds only shipped files.
        if clean_release_commit(source) != args.commit:
            fail('The release build changed a tracked source file.')
        listed = source_files(source, args.commit, edition.shipped_documents)
        python_ft = (None if args.python_ft_archive is None
                     else checked_python_ft(args.python_ft_archive, temporary / 'python-ft'))
        compiled = edition.compiled_modules(source, python_ft is not None)
        # ADR 0301: a compiled module ships no source, so the file list does not name it.
        listed['files'] = {name: value for name, value in listed['files'].items() if name not in compiled}
        (source / SOURCE_FILES).write_bytes(encoded(listed))
        edition.compile_modules(python, python_ft, source, compiled)
        remove_unshipped(source, listed)
        output.mkdir(mode=0o700)
        archive_tree(source, output / 'source.tar.gz', 'source', ('.git',))
        checked_python_tree(python)  # again, as the build ran it
        archive_tree(python, output / 'python.tar.gz', PYTHON_DIR, leave_out_folders=(BYTECODE,))
        wheels = temporary / 'wheels'
        wheels.mkdir()
        locked = locked_requirement_file(source, edition)
        subprocess.run([sys.executable, '-m', 'pip', 'wheel', '--only-binary=:all:', '--require-hashes',
                        '--wheel-dir', str(wheels), '-r', str(locked)],
                       check=True)
        subprocess.run([sys.executable, '-m', 'pip', 'wheel', '--no-deps', '--only-binary=:all:',
                        '--wheel-dir', str(wheels), str(source)],
                       check=True)
        archive_tree(wheels, output / 'wheels.tar.gz', 'wheels')
        names = FILES
        if python_ft is not None:
            # ADR 0279 release amendment: the free-threaded interpreter and the content wheels.
            archive_tree(python_ft, output / 'python-ft.tar.gz', PYTHON_FT_DIR, leave_out_folders=(BYTECODE,))
            wheels_ft = temporary / 'wheels-ft'
            wheels_ft.mkdir()
            build_content_wheels(python_ft, source, wheels_ft, extra_wheels=getattr(edition, 'builder_wheels', ()))
            archive_tree(wheels_ft, output / 'wheels-ft.tar.gz', 'wheels-ft')
            names = FILES + FILES_FT
        if checker:
            # Refuse a shipped package whose licence the release commit's approved list does not permit.
            licences += [checker['wheel_licence'](path) for directory in (temporary / 'wheels', temporary / 'wheels-ft')
                         for path in sorted(directory.glob('*.whl'))]
            approved = json.loads((Path(checker['__file__']).with_name('licence_approved.json')).read_text())
            problems = checker['refused'](licences, approved, own=(edition.project,))
            if problems:
                fail('A shipped package has a licence that scripts/licence_approved.json does not permit:\n  '
                     + '\n  '.join(problems))
            print(f'{len(licences)} shipped package licences checked', file=sys.stderr)
        shutil.copyfile(args.guest_image, output / 'desktop.squashfs')
        shutil.copyfile(args.kernel, output / 'vmlinux-6.18.44')
        if pinned_hash(source, *edition.root_pin(source)) != digest(output / 'desktop.squashfs'):
            fail('Guest image does not match the release ROOT_SHA.')
        if pinned_hash(source, 'workspaces/desktop_provider.py', 'KERNEL_SHA') != digest(
                output / 'vmlinux-6.18.44'):
            fail('Kernel does not match the release KERNEL_SHA.')
        (output / 'operations.json').write_bytes(encoded(operation_catalog(source, edition=edition)))
        manifest = {
            'schema': 3 if names != FILES else 2,
            'release_commit': args.commit,
            'version': version,
            'built_at': built_at,
            'python_version': '3.14.7',
            'files': {name: {'sha256': digest(output / name),
                             'bytes': (output / name).stat().st_size}
                      for name in names},
        }
        (output / 'release.json').write_bytes(encoded(manifest))
        print(digest(output / 'release.json'))
        print(f'version {version} built {built_at}', file=sys.stderr)


def tree_digest(tree, *, ignore_bytecode=True):
    """The SHA-256 of a tree's listing in name order: each folder, each link with its target, and each file with
    its executable bit and its SHA-256. By default, omit interpreter bytecode caches."""
    hash_value = hashlib.sha256()
    def walk(folder, relative):
        for entry in sorted(os.scandir(folder), key=lambda entry: entry.name):
            name = relative + entry.name
            if entry.is_symlink():
                hash_value.update(encoded(['link', name, os.readlink(entry.path)]))
            elif entry.is_dir():
                if not ignore_bytecode or entry.name != BYTECODE:
                    hash_value.update(encoded(['folder', name]))
                    walk(entry.path, name + '/')
            elif entry.is_file():
                executable = bool(entry.stat(follow_symlinks=False).st_mode & 0o111)
                hash_value.update(encoded(['file', name, executable, digest(entry.path)]))
            else:
                fail(f'The Python tree holds a special file: {name}')
    walk(tree, '')
    return hash_value.hexdigest()


def copy_portable_python(source, target):
    """Copy the uv tree and make its sysconfig paths relative to the interpreter's installed tree."""
    module = source / PYTHON_SYSCONFIG
    try:
        if not module.is_file() or module.resolve() != module:
            raise ValueError
        assignment, = ast.parse(module.read_text(encoding='utf-8')).body
        if (type(assignment) is not ast.Assign or len(assignment.targets) != 1
                or type(assignment.targets[0]) is not ast.Name or assignment.targets[0].id != 'build_time_vars'):
            raise ValueError
        values = ast.literal_eval(assignment.value)
        if type(values) is not dict or any(type(key) is not str or type(value) not in (int, str)
                                           for key, value in values.items()):
            raise ValueError
        prefix = values['prefix']
        if (type(prefix) is not str or not Path(prefix).is_absolute() or not Path(prefix).name
                or any(PYTHON_PREFIX_TOKEN in value for value in values.values() if type(value) is str)):
            raise ValueError
    except (OSError, SyntaxError, ValueError, TypeError, KeyError):
        fail('Invalid portable Python sysconfig data.')

    lines = ['# Portable Python build configuration.', 'from pathlib import Path', '', 'build_time_vars = {']
    for key, value in sorted(values.items()):
        if type(value) is str:
            value = value.replace(prefix, PYTHON_PREFIX_TOKEN)
        lines.append(f'    {key!r}: {value!r},')
    lines.extend([
        '}', '',
        '_prefix = str(Path(__file__).resolve().parents[2])',
        'build_time_vars = {',
        f'    key: value.replace({PYTHON_PREFIX_TOKEN!r}, _prefix) if isinstance(value, str) else value',
        '    for key, value in build_time_vars.items()',
        '}', '',
    ])
    contents = '\n'.join(lines)

    def copy_file(path, destination):
        if Path(path) == module:
            Path(destination).write_text(contents, encoding='utf-8')
            shutil.copystat(path, destination)
        else:
            shutil.copy2(path, destination)

    def ignore_bytecode(folder, names):
        cache = Path(folder) / BYTECODE
        return {BYTECODE} if BYTECODE in names and not cache.is_symlink() and cache.is_dir() else set()

    shutil.copytree(source, target, symlinks=True, copy_function=copy_file, ignore=ignore_bytecode)


def checked_python_tree(tree):
    """The portable CPython tree that PYTHON_TREE_SHA pins."""
    if tree_digest(tree) != PYTHON_TREE_SHA:
        fail('The portable Python tree does not match PYTHON_TREE_SHA.')


def checked_python_ft(archive, target):
    """The python-build-standalone free-threaded tree of 3.14.7 (ADR 0279 release amendment, owner answer 1),
    from the archive that PYTHON_FT_ARCHIVE_SHA pins (review of an internal merge request)."""
    if digest(archive) != PYTHON_FT_ARCHIVE_SHA:
        fail('The free-threaded Python archive does not match PYTHON_FT_ARCHIVE_SHA.')
    extract(archive, target)
    tree = target / 'python'
    interpreter = tree / 'bin/python3.14t'
    if not interpreter.is_file():
        fail('The free-threaded Python archive has no bin/python3.14t.')
    run = subprocess.run([str(interpreter), '-I', '-B', '-c', 'import sys; print(sys.version.split()[0], sys._is_gil_enabled())'],
                         capture_output=True, text=True)
    if run.returncode:
        fail('The free-threaded Python interpreter did not run.')
    if run.stdout.split()[:1] != ['3.14.7']:
        fail('The free-threaded Python interpreter is not 3.14.7.')
    if run.stdout.split()[1:] != ['False']:
        fail('The free-threaded Python interpreter has the GIL on.')
    return tree


def _read_builder_requirements(source, relative, *, required):
    path = Path(source) / relative
    if path.is_file():
        return path.read_text()
    if required:
        fail(f'Release builder requirement file is missing: {relative}')
    return None


def builder_image_spec(source, *, require_content_build=True, extra_wheels=()):
    """Return the digest-addressed builder image tag, Dockerfile, and pinned requirement texts.

    ``extra_wheels`` is a sequence of ``(name, relative_path, wheel_dir, pip_flags, required)`` tuples
    for further pre-downloaded wheel caches required by an edition.
    """
    content_build_requirements = _read_builder_requirements(
        source, CONTENT_BUILD_REQUIREMENTS, required=require_content_build)
    extra_texts = {}
    copy_lines = []
    download_steps = []
    for name, relative_path, wheel_dir, pip_flags, required in extra_wheels:
        text = _read_builder_requirements(source, relative_path, required=required)
        extra_texts[name] = text
        if text is not None:
            copy_lines.append(f'COPY {name} /opt/dezk-release-builder/{name}')
            download_steps.append(
                f'python3 -m pip download -q --retries 5 --require-hashes --only-binary=:all: '
                f'{pip_flags} -d {wheel_dir} -r /opt/dezk-release-builder/{name}')
    if content_build_requirements is not None:
        copy_lines.append(
            'COPY content_build_requirements.txt /opt/dezk-release-builder/content_build_requirements.txt')
        download_steps.append(
            'python3 -m pip download -q --retries 5 --require-hashes --only-binary=:all: '
            '--implementation cp --python-version 3.14 --abi cp314t --abi abi3 --abi none '
            '--platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 --platform linux_x86_64 --platform any '
            f'-d {BUILDER_CONTENT_BUILD_WHEELS} -r /opt/dezk-release-builder/content_build_requirements.txt')
    need_pip = bool(download_steps)
    apt_packages = ' '.join((*BUILDER_APT_PACKAGES, *(('python3-pip',) if need_pip else ())))
    pgdg_packages = ' '.join(BUILDER_PGDG_PACKAGES)
    pgdg_check = pgdg_key_check('/tmp/pgdg.asc')
    dockerfile = '\n'.join([
        f'FROM {CONTENT_BUILD_IMAGE}',
        f'ARG {APT_MIRROR_ENVIRONMENT}=""',
        *copy_lines,
        'RUN set -eu; '
        + ' && '.join([
            'export DEBIAN_FRONTEND=noninteractive',
            'echo \'Acquire::Retries "5";\' > /etc/apt/apt.conf.d/80-retries',
            f'if [ -n "${{{APT_MIRROR_ENVIRONMENT}:-}}" ]; then '
            f'sed -i "s|http://archive.ubuntu.com/ubuntu|${{{APT_MIRROR_ENVIRONMENT}}}|g; '
            f's|http://security.ubuntu.com/ubuntu|${{{APT_MIRROR_ENVIRONMENT}}}|g" '
            '/etc/apt/sources.list.d/ubuntu.sources; fi',
            'apt-get update -qq',
            f'apt-get install -y -qq --no-install-recommends {apt_packages}',
            'install -d -m 755 /etc/apt/keyrings',
            "curl -fsSL --retry 5 --retry-all-errors --retry-delay 2 --proto '=https' --tlsv1.2 "
            'https://www.postgresql.org/media/keys/ACCC4CF8.asc -o /tmp/pgdg.asc',
            pgdg_check,
            'gpg --dearmor -o /etc/apt/keyrings/postgresql.gpg /tmp/pgdg.asc',
            'rm -f /tmp/pgdg.asc',
            'echo "deb [signed-by=/etc/apt/keyrings/postgresql.gpg] https://apt.postgresql.org/pub/repos/apt '
            'noble-pgdg main" > /etc/apt/sources.list.d/pgdg.list',
            'apt-get update -qq',
            f'apt-get install -y -qq --no-install-recommends {pgdg_packages}',
            *download_steps,
            *(('apt-get purge -y -qq --auto-remove python3-pip',) if need_pip else ()),
            'rm -rf /var/lib/apt/lists/*',
        ]),
        '',
    ])
    spec_digest = hashlib.sha256(encoded({
        'schema': BUILDER_SCHEMA,
        'refresh': BUILDER_IMAGE_REFRESH,
        'base_image': CONTENT_BUILD_IMAGE,
        'apt_packages': list(BUILDER_APT_PACKAGES),
        'pgdg_key_fingerprint': PGDG_KEY_FINGERPRINT,
        'pgdg_packages': list(BUILDER_PGDG_PACKAGES),
        'content_libpq_version': CONTENT_LIBPQ_VERSION,
        'dockerfile': dockerfile,
        'content_build_requirements': content_build_requirements,
        'extra_wheels': extra_texts,
    })).hexdigest()
    return (f'{BUILDER_IMAGE_REPOSITORY}:{spec_digest[:24]}', dockerfile,
            content_build_requirements, extra_texts)


def ensure_builder_image(source, runner=subprocess.run, *, require_content_build=True, extra_wheels=()):
    """Build or reuse the cached Ubuntu 24.04 release builder image on this host."""
    image, dockerfile, content_build_requirements, extra_texts = builder_image_spec(
        source, require_content_build=require_content_build, extra_wheels=extra_wheels)
    inspect_result = runner(['docker', 'image', 'inspect', image], capture_output=True, text=True)
    if inspect_result is not None and inspect_result.returncode == 0:
        return image
    # Validate DEZK_APT_MIRROR before building.
    apt_setup()
    mirror = os.environ.get(APT_MIRROR_ENVIRONMENT, '')
    build_args = ['--build-arg', f'{APT_MIRROR_ENVIRONMENT}={mirror}'] if mirror else []
    with tempfile.TemporaryDirectory(prefix='dezk-release-builder-') as context:
        context_path = Path(context)
        (context_path / 'Dockerfile').write_text(dockerfile)
        for name, text in extra_texts.items():
            if text is not None:
                (context_path / name).write_text(text)
        if content_build_requirements is not None:
            (context_path / 'content_build_requirements.txt').write_text(content_build_requirements)
        runner(['docker', 'build', '-t', image, *build_args, str(context_path)], check=True)
    return image


def build_content_wheels(python_ft, source, wheels, runner=subprocess.run, extra_wheels=()):
    """Build the free-threaded content wheels using the cached release builder image, and verify psycopg-c
    links libpq >= CONTENT_LIBPQ_VERSION."""
    image = ensure_builder_image(source, runner=runner, require_content_build=True, extra_wheels=extra_wheels)
    source = Path(source)
    requirements = source / CONTENT_REQUIREMENTS
    build_requirements = source / CONTENT_BUILD_REQUIREMENTS
    pins = [line.split()[0] for line in requirements.read_text().splitlines()
            if line and not line.startswith('#')]
    check = content_check(CONTENT_LIBPQ_VERSION)
    script = ' && '.join([
        '/opt/python/bin/python3.14t -m venv /tmp/content',
        f'/tmp/content/bin/pip install -q --no-index --find-links {BUILDER_CONTENT_BUILD_WHEELS} '
        '--require-hashes --only-binary=:all: -r /build-requirements.txt',
        # The interpreter names clang; the container has gcc.
        'CC=gcc LDSHARED="gcc -shared" /tmp/content/bin/pip wheel -q --retries 5 --require-hashes --only-binary=:all: '
        '--no-binary=psycopg-c --no-build-isolation --wheel-dir /wheels -r /requirements.txt',
        '/tmp/content/bin/pip install -q --no-index --find-links /wheels ' + ' '.join(map(shlex.quote, pins)),
        '/tmp/content/bin/python -I -c ' + shlex.quote(check),
        f'chown -R {os.getuid()}:{os.getgid()} /wheels'])
    runner(['docker', 'run', '--rm', '-v', f'{python_ft}:/opt/python:ro', '-v', f'{requirements}:/requirements.txt:ro',
            '-v', f'{build_requirements}:/build-requirements.txt:ro',
            '-v', f'{wheels}:/wheels', image, 'bash', '-c', script], check=True)


def extract(archive, target):
    with tarfile.open(archive, 'r:gz') as source:
        source.extractall(target, filter='data')


def stage_web_skill_hub(release, source, edition):
    """Use the verified desktop image's pinned Hermes Python modules for Public search."""
    image = release / 'artifacts/desktop.squashfs'
    if digest(image) != pinned_hash(source, *edition.root_pin(source)):
        fail('The desktop image does not match the Hermes source pin.')
    runtime = release / 'web-skill-hub'
    subprocess.run(['unsquashfs', '-no-xattrs', '-quiet', '-no-progress', '-processors', '2',
                    '-d', str(runtime), str(image),
                    'opt/hermes-agent', 'opt/hermes-runtime/site-packages'], check=True)
    # Record the extraction of the verified image during trusted staging. The web account cannot edit it.
    (release / 'web-skill-hub.sha256').write_text(tree_digest(runtime, ignore_bytecode=False) + '\n')


def check_staged_web_skill_hub(release):
    runtime = release / 'web-skill-hub'
    receipt = release / 'web-skill-hub.sha256'
    hub = runtime / 'opt'
    if (runtime.is_symlink() or receipt.is_symlink() or not receipt.is_file()
            or receipt.stat().st_uid != release.stat().st_uid or receipt.stat().st_size != 65
            or not (hub / 'hermes-agent/tools/skills_hub_search.py').is_file()
            or not (hub / 'hermes-runtime/site-packages/httpx/__init__.py').is_file()):
        fail('The staged Public Skills runtime is missing or incomplete.')
    if receipt.read_bytes() != (tree_digest(runtime, ignore_bytecode=False) + '\n').encode('ascii'):
        fail('The staged Public Skills runtime differs from the pinned extraction.')


def stage(args, edition=OPEN):
    if os.geteuid() != 0:
        fail('Trusted root invocation required for host installation.')
    bundle = args.bundle.resolve()
    manifest = release_manifest(bundle, args.manifest_sha256)
    root = args.root.resolve()
    if args.root.absolute() != root or not root.is_dir():
        fail('Existing release parent is required.')
    release = root / 'releases' / manifest['release_commit']
    if release.exists() or release.is_symlink():
        fail('Release directory already exists; stage never overwrites.')
    require_traversal(root)
    if not release.parent.exists():
        release.parent.mkdir(mode=0o755)
        release.parent.chmod(0o755)
    require_traversal(release.parent)
    release.mkdir(mode=0o755)
    extract(bundle / 'source.tar.gz', release)
    extract(bundle / 'python.tar.gz', release)
    extract(bundle / 'wheels.tar.gz', release)
    # A host with no computers keeps no guest image. The verified bundle covered both files.
    if args.guest_artifacts:
        artifacts = release / 'artifacts'
        artifacts.mkdir()
        for name in ('desktop.squashfs', 'vmlinux-6.18.44'):
            shutil.copyfile(bundle / name, artifacts / name)
    shutil.copyfile(bundle / 'operations.json', release / 'operations.json')
    source = release / 'source'
    python = release / PYTHON_DIR / 'bin/python3.14'
    if clean_release_commit(source) != manifest['release_commit']:
        fail('Installed source is not the pinned Git commit.')
    subprocess.run([str(python), '-m', 'venv', str(source / '.venv')], check=True)
    wheelhouse = release / 'wheels'
    wheels = sorted(wheelhouse.glob(re.sub(r'[-_.]+', '_', edition.project) + '-*.whl'))
    if len(wheels) != 1:
        fail('Expected exactly one application wheel.')
    locked_rel = getattr(edition, 'locked_requirements', None)
    if locked_rel and (source / locked_rel).is_file():
        locked = locked_requirement_file(source, edition)
        subprocess.run([str(source / '.venv/bin/python'), '-m', 'pip', 'install',
                        '--no-index', '--find-links', str(wheelhouse), '--only-binary=:all:',
                        '--require-hashes', '-r', str(locked)], check=True)
        subprocess.run([str(source / '.venv/bin/python'), '-m', 'pip', 'install',
                        '--no-index', '--no-deps', str(wheels[0])], check=True)
    else:
        subprocess.run([str(source / '.venv/bin/python'), '-m', 'pip', 'install',
                        '--no-index', '--find-links', str(wheelhouse), *requirement_arguments(source, edition),
                        str(wheels[0]) + edition.extras], check=True)
    if edition.name == 'open' and args.guest_artifacts:
        stage_web_skill_hub(release, source, edition)
    (release / 'release.json').write_bytes((bundle / 'release.json').read_bytes())
    content_ready = stage_content(bundle, release, manifest) if set(FILES_FT) <= set(manifest['files']) else False
    normalize_public_permissions(release)
    edition.check_staged_release(release, args.manifest_sha256, require_ready=False, guest_artifacts=args.guest_artifacts)
    if content_ready:
        (release / '.content-ready').write_text(args.manifest_sha256 + '\n')
        (release / '.content-ready').chmod(0o644)
    (release / '.ready').write_text(args.manifest_sha256 + '\n')
    (release / '.ready').chmod(0o644)
    print(release)


def stage_content(bundle, release, manifest):
    """ADR 0279 release amendment, decision 4: make source/.venv-content from the free-threaded
    interpreter and the content wheels with --no-index, then import what the content service imports with
    the GIL off and the C build of psycopg. True when the check passes. A failure is logged and stages
    the release without .content-ready, so only the free-threaded selection is refused on it."""
    source = release / 'source'
    try:
        extract(bundle / 'python-ft.tar.gz', release)
        extract(bundle / 'wheels-ft.tar.gz', release)
        python = release / PYTHON_FT_DIR / 'bin/python3.14t'
        environment = source / '.venv-content'
        subprocess.run([str(python), '-I', '-m', 'venv', str(environment)], check=True, capture_output=True, timeout=300)
        pins = [line.split()[0] for line in (source / CONTENT_REQUIREMENTS).read_text().splitlines()
                if line and not line.startswith('#')]
        subprocess.run([str(environment / 'bin/python'), '-I', '-m', 'pip', 'install', '-q', '--no-index',
                        '--find-links', str(release / 'wheels-ft'), *pins], check=True, capture_output=True, timeout=600)
        subprocess.run([str(environment / 'bin/python'), '-I', '-c', content_check()], check=True, capture_output=True,
                       env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}, timeout=120)
        return True
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, 'stderr', None)
        detail = detail.decode(errors='replace') if isinstance(detail, bytes) else detail or ''
        print(f'The free-threaded content environment of {manifest["release_commit"][:12]} failed its check, so '
              f'this release cannot select free-threaded: {type(exc).__name__}: {(detail or str(exc)).strip()[-400:]}',
              file=sys.stderr)
        return False


def content_check(libpq=None):
    """The import check of the content environment, at build and at stage (decision 4)."""
    return ('import importlib, sys; [importlib.import_module(name) for name in %r]; import psycopg; '
            'sys.exit(0 if psycopg.pq.__impl__ == "c" %sand not sys._is_gil_enabled() else 1)'
            % (CONTENT_IMPORTS, '' if libpq is None else f'and psycopg.pq.__build_version__ >= {libpq} '))


def require_traversal(path):
    for item in (path, *path.parents):
        if not item.is_dir() or not item.stat().st_mode & stat.S_IXOTH:
            fail('Release parent is not traversable by the service user.')


def public_entries(root):
    yield root
    for directory, directories, files in os.walk(root, followlinks=False):
        for name in directories + files:
            item = Path(directory) / name
            if item.is_symlink():
                if not item.resolve().is_relative_to(root) or not item.exists():
                    fail('Public release link leaves the release or is unavailable.')
            elif not (item.is_file() or item.is_dir()):
                fail('Public release contains a special file.')
            yield item


def normalize_public_permissions(root):
    # The caller passes only its new public code/dependency tree, never state.
    for item in public_entries(root):
        if not item.is_symlink():
            mode = item.stat().st_mode
            item.chmod(0o755 if item.is_dir() or mode & 0o111 else 0o644)


def check_public_permissions(root):
    require_traversal(root)
    for item in public_entries(root):
        if item.is_symlink():
            continue
        mode = stat.S_IMODE(item.stat().st_mode)
        allowed = (0o755,) if item.is_dir() else (0o644, 0o755)
        if mode not in allowed:
            fail('Public release permissions do not permit service-user access.')


def check_frontend(source):
    names = ['chat_assets.html']
    if (source / 'frontend/vite.security.config.ts').is_file():
        names.append('security_assets.html')
    for name in names:
        include = source / 'tenancy/templates/tenancy' / name
        if not include.is_file():
            fail('Release frontend include is missing.')
        references = re.findall(r"\{%\s*static\s+['\"]([^'\"]+)['\"]\s*%\}", include.read_text())
        static = source / 'tenancy/static'
        if not references or any(not (static / ref).resolve().is_relative_to(static.resolve())
                                 or not (static / ref).is_file() for ref in references):
            fail('Release frontend asset is missing or invalid.')


def guest_root_constant(source):
    """The constant of ``workspaces/desktop_provider.py`` that pins the root image of an open source:
    ``COMMUNITY_ROOT_SHA``, or ``ROOT_SHA`` for an older source that pins no Community root."""
    tree = ast.parse((source / 'workspaces/desktop_provider.py').read_text())
    community = any(isinstance(node, ast.Assign) and any(
        isinstance(target, ast.Name) and target.id == 'COMMUNITY_ROOT_SHA' for target in node.targets)
        for node in ast.walk(tree))
    return 'COMMUNITY_ROOT_SHA' if community else 'ROOT_SHA'


def check_staged_release(release, expected_sha256, *, require_ready=True, guest_artifacts=True, edition=OPEN):
    release = Path(release).absolute()
    if release.resolve() != release or not release.is_dir():
        fail('A real staged release directory is required.')
    document = manifest_document(release / 'release.json', expected_sha256)
    if require_ready:
        marker = release / '.ready'
        if (marker.is_symlink() or not marker.is_file() or marker.stat().st_size != 65
                or marker.read_text() != expected_sha256 + '\n'):
            fail('Staged release ready digest mismatch.')
    content = release / '.content-ready'
    if (content.exists() or content.is_symlink()) and (
            content.is_symlink() or not content.is_file() or content.read_text() != expected_sha256 + '\n'
            or not (release / 'source/.venv-content/bin/python').is_file()):
        fail('Staged content environment mark mismatch.')
    check_public_permissions(release)
    source = release / 'source'
    for name in edition.required_source_files:
        if not (source / name).is_file():
            fail('Required release source file is missing.')
    if clean_release_commit(source) != document['release_commit']:
        fail('Staged source does not match the release commit.')
    check_frontend(source)
    edition.check_source(source)
    for filename, module, constant in (
            ('desktop.squashfs', *edition.root_pin(source)),
            ('vmlinux-6.18.44', 'workspaces/desktop_provider.py', 'KERNEL_SHA')):
        item = release / 'artifacts' / filename
        recorded = document['files'][filename]
        if (recorded['sha256'] != pinned_hash(source, module, constant)
                or guest_artifacts and (not item.is_file() or item.is_symlink()
                                        or item.stat().st_size != recorded['bytes']
                                        or digest(item) != recorded['sha256'])):
            fail('Staged pinned artifact is missing or changed.')
    if edition.name == 'open' and guest_artifacts:
        check_staged_web_skill_hub(release)
    operations = release / 'operations.json'
    if (not operations.is_file() or operations.stat().st_size != document['files']['operations.json']['bytes']
            or digest(operations) != document['files']['operations.json']['sha256']):
        fail('Staged operation catalog digest mismatch.')
    python = source / '.venv/bin/python'
    portable = release / PYTHON_DIR / 'bin/python3.14'
    if not python.is_file() or not portable.is_file() or not os.access(python, os.X_OK) or not os.access(portable, os.X_OK):
        fail('Staged Python executable is missing.')
    for executable in (portable, python):
        if subprocess.check_output([str(executable), '--version'], text=True).strip() != 'Python 3.14.7':
            fail('Staged Python version does not match the release.')
    subprocess.run([str(python), '-c',
                    'import django, aiohttp, psycopg; from cryptography.hazmat.primitives.ciphers.aead import AESGCM'],
                   env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}, check=True)
    if operation_catalog(source, str(python), edition) != json.loads(operations.read_bytes()):
        fail('Staged operation catalog changed.')
    return {'ok': True, 'release_commit': document['release_commit'], 'manifest_sha256': expected_sha256}


def main(edition=OPEN, description=__doc__):
    parser = argparse.ArgumentParser(description=description)
    sub = parser.add_subparsers(dest='action', required=True)
    builder = sub.add_parser('build')
    builder.add_argument('--repo', type=Path, required=True)
    builder.add_argument('--commit', required=True)
    builder.add_argument('--python-tree', type=Path, required=True)
    builder.add_argument('--python-ft-archive', type=Path,
                         help='ADR 0279 release amendment: the python-build-standalone archive PYTHON_FT_ARCHIVE.')
    builder.add_argument('--guest-image', type=Path, required=True)
    builder.add_argument('--kernel', type=Path, required=True)
    builder.add_argument('--output', type=Path, required=True)
    builder.add_argument('--seed-scan', type=Path,
                         help='The scripts/seed_scan.py result of this commit; without it the build scans.')
    edition.add_build_arguments(builder)
    builder.add_argument('--version-registry', type=Path,
                         help='The build host registry of release versions; default by the edition.')
    verifier = sub.add_parser('verify')
    verifier.add_argument('--bundle', type=Path, required=True)
    verifier.add_argument('--manifest-sha256', required=True)
    installer = sub.add_parser('stage')
    installer.add_argument('--bundle', type=Path, required=True)
    installer.add_argument('--manifest-sha256', required=True)
    installer.add_argument('--root', type=Path, required=True)
    installer.add_argument('--no-guest-artifacts', dest='guest_artifacts', action='store_false')
    checker = sub.add_parser('check-staged')
    checker.add_argument('--release', type=Path, required=True)
    checker.add_argument('--manifest-sha256', required=True)
    checker.add_argument('--no-guest-artifacts', dest='guest_artifacts', action='store_false')
    edition.add_commands(sub)
    args = parser.parse_args()
    if args.action == 'build':
        build(args, edition)
    elif args.action == 'verify':
        release_manifest(args.bundle.resolve(), args.manifest_sha256)
        print('Release bundle verified.')
    elif args.action == 'check-staged':
        print(json.dumps(edition.check_staged_release(args.release, args.manifest_sha256,
                                                      guest_artifacts=args.guest_artifacts), sort_keys=True))
    elif args.action == 'stage':
        stage(args, edition)
    elif not edition.run_command(args):
        fail(f'Unknown command: {args.action}')


if __name__ == '__main__':
    main()
