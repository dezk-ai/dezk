#!/usr/bin/env python3
"""Derive a desktop guest image from a pinned predecessor by replacing guest files.

The tool unpacks a pinned desktop.squashfs, installs the named repository guest
files, repacks the root, and records the derivation in the image manifest.
Without --snapshot it installs no packages and runs nothing inside the guest root.
With --snapshot it upgrades the installed packages to that Ubuntu snapshot
with apt inside the root, and --package adds a package from the same snapshot.
With --browser-package the browser guest overlay of the tree replaces its browser.
It never reads workspace data or provider credentials.

Example:
  sudo python3 scripts/derive_desktop_image.py --base OLD --base-sha SHA \\
      --build WORK --output NEW --name hermes_bridge_fix \\
      --file guest/hermes/bridge.py --file guest/hermes/protocol.py
"""

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys

REPOSITORY = Path(__file__).resolve().parents[1]
if str(REPOSITORY) not in sys.path:
    sys.path.insert(0, str(REPOSITORY))

from scripts.package_desktop_browser import FILES as BROWSER_FILES, source_bytes  # noqa: E402
from scripts.package_hermes_guest import hermes_files  # noqa: E402
from scripts import package_guest_overlays  # noqa: E402

KERNEL = 'vmlinux-6.18.44'
HERMES = ('guest/hermes', 'opt/agent-platform/guest/hermes', 'hermes_guest_files')
DESKTOP = ('guest/desktop', 'opt/desktop', 'guest_files')
BROWSER_SECTION = 'browser_guest_files'
DESKTOP_TOP_LEVEL = ('fuzzel.ini', 'sfwbar.config')
DESKTOP_TREES = ('labwc', 'xdg')
NAME = re.compile(r'[a-z][a-z0-9_]{0,63}')
SHA256 = re.compile(r'[0-9a-f]{64}')
SNAPSHOT = re.compile(r'[0-9]{8}T[0-9]{6}Z')
PACKAGE = re.compile(r'[a-z0-9][a-z0-9+.-]+')
# Guest paths with no runtime use. Each entry is a directory and the file names to keep in it;
# None removes the whole directory. guest/desktop/package_status.py opens the apt lists lock.
PRUNE = (
    ('var/lib/apt/lists', ('lock',)),
    ('opt/hermes-agent/tests', None),
    ('opt/hermes-agent/website', None),
    ('usr/share/man', ()),
    ('usr/share/doc', ('copyright',)),
)


class DerivationError(Exception):
    """The base image, the manifest, or the requested files refuse the derivation."""


@dataclass(frozen=True)
class Slot:
    """One repository guest file and the place the full image build installs it."""

    family: str
    source: str
    target: str
    section: str
    key: str


def sha(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def _desktop_installed(relative):
    """Mirror the files scripts/build_desktop_image_2604.sh copies into /opt/desktop."""
    parts = relative.parts
    if len(parts) == 1:
        return relative.suffix in ('.sh', '.py') or relative.name in DESKTOP_TOP_LEVEL
    return parts[0] in DESKTOP_TREES


def _overlay_slots(repository):
    """docs/editions.md: {source: Slot} of the files and units of the guest overlays of the tree's edition
    (scripts/package_guest_overlays.py). The family of each one is named after its manifest section: the section
    ``<name>_files`` is the family ``<name>`` with each ``_`` written ``-``."""
    try:
        targets = package_guest_overlays.targets(repository)
        sections = package_guest_overlays.sections(repository)
    except (OSError, UnicodeError, ValueError) as exc:
        raise DerivationError(f'The guest overlays of the edition are refused: {exc}') from None
    slots = {}
    for source, target in targets.items():
        section, key = sections.get(target, (None, None))
        if section is None:
            raise DerivationError('A guest overlay file has no manifest section: ' + source)
        slots[source] = Slot(section.removesuffix('_files').replace('_', '-'), source, target, section, key)
    return slots


def locate(path, repository=REPOSITORY):
    """Map a repository path to its installed guest file, or refuse it."""
    pure = PurePosixPath(path)
    if pure.is_absolute() or '..' in pure.parts or str(pure) != path:
        raise DerivationError('A normalised repository-relative guest path is required: ' + path)
    if path in ('guest/workspace_files.py', 'guest/workspace-files.service'):
        target = ('opt/agent-platform/guest/workspace_files.py' if path.endswith('.py')
                  else 'etc/systemd/system/workspace-files.service')
        return Slot('workspace-files', path, target, 'workspace_file_files', pure.name)
    overlay = _overlay_slots(repository).get(path)
    if overlay is not None:
        return overlay
    if path in BROWSER_FILES:
        target = BROWSER_FILES[path]
        return Slot('browser', path, target, BROWSER_SECTION, target)
    hermes_source, hermes_target, hermes_section = HERMES
    if str(pure.parent) == hermes_source and (pure.suffix == '.py' or pure.name == 'start.sh'):
        return Slot('hermes', path, f'{hermes_target}/{pure.name}', hermes_section, pure.name)
    desktop_source, desktop_target, desktop_section = DESKTOP
    if pure.is_relative_to(desktop_source):
        relative = pure.relative_to(desktop_source)
        if _desktop_installed(relative):
            return Slot('desktop', path, f'{desktop_target}/{relative}', desktop_section, str(relative))
    raise DerivationError('Not a guest file the desktop image installs: ' + path)


def family_sources(family, repository=REPOSITORY):
    """Every repository file of one family that the full image build installs."""
    if family == 'workspace-files':
        return ['guest/workspace_files.py', 'guest/workspace-files.service']
    overlay = sorted(source for source, slot in _overlay_slots(repository).items() if slot.family == family)
    if overlay:
        return overlay
    if family == 'browser':
        return sorted(BROWSER_FILES)
    if family == 'hermes':
        base = repository / HERMES[0]
        return sorted(f'{HERMES[0]}/{p.name}' for p in base.iterdir()
                      if p.is_file() and (p.suffix == '.py' or p.name == 'start.sh'))
    base = repository / DESKTOP[0]
    return sorted(f'{DESKTOP[0]}/{p.relative_to(base).as_posix()}' for p in base.rglob('*')
                  if p.is_file() and _desktop_installed(p.relative_to(base)))


def edition_bytes(repository, sources):
    """{source: bytes} that the image gets for each repository file of ``sources``, in the tree's edition (docs/editions.md
    amendment of 2026-11-25): the edition's relay and Hermes guest files, and each other file unchanged. Every
    file is made first, so a refused overlay patch changes nothing."""
    try:
        hermes = (hermes_files(repository) if any(PurePosixPath(source).parent == PurePosixPath(HERMES[0])
                                                   for source in sources) else {})
        return {source: hermes[source] if source in hermes else source_bytes(repository, source)
                for source in sources}
    except (OSError, UnicodeError, ValueError) as exc:
        raise DerivationError(f'The guest file of the edition is refused: {exc}') from None


def check_drift(slots, manifest, repository=REPOSITORY):
    """Refuse when an unnamed file of a touched family differs from the base image."""
    named = {slot.source for slot in slots}
    for family in sorted({slot.family for slot in slots}):
        unnamed = [source for source in family_sources(family, repository) if source not in named]
        for source, data in edition_bytes(repository, unnamed).items():
            slot = locate(source, repository)
            recorded = manifest.get(slot.section, {}).get(slot.key)
            if recorded != hashlib.sha256(data).hexdigest():
                raise DerivationError('Unnamed guest file differs from the base image: ' + source)


def guest_files(repository=REPOSITORY, manifest=None):
    """{repository path: SHA-256} of each guest file that the image installs: the bytes of the tree, or with
    ``manifest`` the bytes that this image holds. A file that the image does not hold is left out."""
    sources = [source for family in ('browser', 'desktop', 'hermes', 'workspace-files')
               for source in family_sources(family, repository)]
    if manifest is None:
        return {source: hashlib.sha256(data).hexdigest() for source, data in edition_bytes(repository, sources).items()}
    slots = [locate(source, repository) for source in sources]
    return {slot.source: manifest[slot.section][slot.key] for slot in slots
            if slot.key in manifest.get(slot.section, {})}


def _inside(root, path):
    return path.parent.resolve().is_relative_to(root.resolve()) and not path.is_symlink()


def prune(root):
    """Remove the PRUNE paths from an unpacked root and return the bytes of each one."""
    removed = {}
    for relative, keep in PRUNE:
        directory = root / relative
        if not _inside(root, directory) or not directory.is_dir():
            continue
        total = 0
        if keep is None:
            for parent, _, names in os.walk(directory):
                total += sum(os.lstat(os.path.join(parent, item)).st_size for item in names)
            shutil.rmtree(directory)
        else:
            for parent, _, names in os.walk(directory):
                for item in names:
                    path = Path(parent, item)
                    if item not in keep and path.is_file() and not path.is_symlink():
                        total += path.stat().st_size
                        path.unlink()
        removed[relative] = total
    return removed


def installed_packages(root, run=subprocess.run):
    """The `dpkg-query -W` text of the root, and its {package: version} map."""
    text = run(['chroot', str(root), 'dpkg-query', '-W'], check=True, capture_output=True, text=True).stdout
    return text, dict(line.split('\t', 1) for line in text.splitlines())


def refresh_packages(root, snapshot, run=subprocess.run, *, packages=()):
    """Upgrade every installed package to one newer Ubuntu snapshot; no package is removed.
    ``packages`` names packages to add from the same snapshot, with only the packages that they need.

    apt runs inside the root with /dev and /proc mounted and no service start. The root's
    resolver file, the downloaded indexes and the package cache are restored or removed after."""
    if not SNAPSHOT.fullmatch(snapshot):
        raise DerivationError('The snapshot must be YYYYMMDDTHHMMSSZ.')
    _, before = installed_packages(root, run)
    present = {name.split(':', 1)[0] for name in before}
    if any(not PACKAGE.fullmatch(name) or name in present for name in packages) or len(set(packages)) != len(packages):
        raise DerivationError('Name each new package exactly once, and no package that the base has.')
    resolver, policy = root / 'etc/resolv.conf', root / 'usr/sbin/policy-rc.d'
    saved = os.readlink(resolver) if resolver.is_symlink() else resolver.read_bytes() if resolver.exists() else None
    if policy.exists() or policy.is_symlink():
        raise DerivationError('The base root already holds a service policy.')
    mounted = []
    try:
        for source, target, kind in (('/dev', 'dev', None), ('proc', 'proc', 'proc')):
            command = ['mount', '--bind', source, str(root / target)] if kind is None else [
                'mount', '-t', kind, source, str(root / target)]
            run(command, check=True)
            mounted.append(root / target)
        if resolver.is_symlink() or resolver.exists():
            resolver.unlink()
        shutil.copyfile('/etc/resolv.conf', resolver)
        policy.write_text('#!/bin/sh\nexit 101\n')
        policy.chmod(0o755)
        # The snapshot service answers some requests with a 5xx; one failed index fails `apt-get update`.
        apt = ['chroot', str(root), 'env', 'DEBIAN_FRONTEND=noninteractive', 'apt-get', '--snapshot', snapshot,
               '-o', 'Acquire::Retries=8']
        run([*apt, 'update'], check=True, capture_output=True)
        run([*apt, '-o', 'Dpkg::Options::=--force-confold', '-y', '--no-install-recommends',
             '--with-new-pkgs', 'upgrade'], check=True, capture_output=True)
        if packages:
            run([*apt, '-y', '--no-install-recommends', '--no-remove', 'install', *packages],
                check=True, capture_output=True)
        run([*apt, 'clean'], check=True)
    finally:
        policy.unlink(missing_ok=True)
        resolver.unlink(missing_ok=True)
        if isinstance(saved, str):
            resolver.symlink_to(saved)
        elif saved is not None:
            resolver.write_bytes(saved)
        for target in reversed(mounted):
            run(['umount', str(target)], check=True)
    for index in (root / 'var/lib/apt/lists').glob('snapshot.ubuntu.com_*'):
        index.unlink()
    text, after = installed_packages(root, run)
    if set(before) - set(after):
        raise DerivationError('The package refresh removed packages: ' + ', '.join(sorted(set(before) - set(after))))
    changed = {name: [before.get(name), version] for name, version in sorted(after.items())
               if before.get(name) != version}
    return text, after, changed


def replace_browser(root, package, package_sha, version, build, repository=REPOSITORY):
    """Replace the browser of the image with a checked newer package, through the browser guest
    overlay of the tree. Return its manifest section and value. An image with the Chromium of the open build has
    none: a full build with new Chromium pins refreshes it."""
    if package is None or not SHA256.fullmatch(package_sha or '') or not version:
        raise DerivationError('Name the browser package, its SHA-256 and its version.')
    try:
        chosen = package_guest_overlays.browser(repository)
    except ValueError as error:
        raise DerivationError(str(error)) from error
    if chosen is None:
        raise DerivationError('The tree has no browser guest overlay; build the image in full to change Chromium.')
    try:
        return chosen['section'], chosen['refresh'](root, Path(package), package_sha, version, build)
    except ValueError as error:
        raise DerivationError(str(error)) from error


def derive(base, base_sha, build, output, name, files, *, allow_unchanged=False,
           allow_drift=False, repository=REPOSITORY, builder=Path(__file__), removed=(),
           pruned=False, snapshot=None, browser=None, packages=()):
    """Derive one image and return its manifest and the changed guest files.

    ``removed`` names guest files that the repository no longer holds. Each one must be in
    the base manifest, unchanged, and its compiled copy goes with it.
    ``pruned`` also removes the PRUNE paths; then no guest file needs to change."""
    if not SHA256.fullmatch(base_sha):
        raise DerivationError('The base SHA-256 must be 64 lowercase hex digits.')
    if not NAME.fullmatch(name):
        raise DerivationError('The derivation name must be lowercase snake case.')
    if (not files and not pruned and snapshot is None and browser is None) or len(set(files)) != len(files):
        raise DerivationError('Name each changed guest file exactly once.')
    if packages and snapshot is None:
        raise DerivationError('A new package needs --snapshot.')
    slots = [locate(path, repository) for path in files]
    gone = [locate(path, repository) for path in removed]
    if len(set(removed)) != len(removed) or set(removed) & set(files):
        raise DerivationError('Name each removed guest file exactly once, and do not install it.')
    for slot in gone:
        if (repository / slot.source).exists():
            raise DerivationError('Removed guest file is still in the repository: ' + slot.source)
    for slot in slots:
        candidate = repository / slot.source
        if candidate.is_symlink() or not candidate.is_file():
            raise DerivationError('Repository guest file is missing: ' + slot.source)
    # docs/editions.md amendment of 2026-11-25: the relay and Hermes guest files of the tree's edition, made before the image
    # is unpacked, so a refused overlay patch changes nothing (registry('guest_overlays')).
    data = edition_bytes(repository, [slot.source for slot in slots])
    base, build, output = Path(base), Path(build), Path(output)
    manifest = json.loads((base / 'manifest.json').read_text())
    if sha(base / 'desktop.squashfs') != base_sha or manifest['root_sha256'] != base_sha:
        raise DerivationError('The pinned base image is required.')
    if sha(base / KERNEL) != manifest['kernel_sha256']:
        raise DerivationError('Kernel digest conflicts with the base manifest.')
    if not allow_drift:
        check_drift(slots, manifest, repository)
    build.mkdir(mode=0o700)
    output.mkdir(mode=0o755)
    root = build / 'root'
    subprocess.run(['unsquashfs', '-processors', '2', '-d', str(root),
                    str(base / 'desktop.squashfs')], check=True)
    changed = {}
    for slot in gone:
        installed = root / slot.target
        before = manifest.get(slot.section, {}).get(slot.key)
        if (before is None or not _inside(root, installed) or not installed.is_file()
                or sha(installed) != before):
            raise DerivationError('Base guest file conflicts with the manifest: ' + slot.target)
        installed.unlink()
        for compiled in installed.parent.glob(f'__pycache__/{installed.stem}.*.pyc'):
            compiled.unlink()
        del manifest[slot.section][slot.key]
        changed[slot.target] = {'before': before, 'after': None}
    for slot in slots:
        source = repository / slot.source
        installed = root / slot.target
        digest = hashlib.sha256(data[slot.source]).hexdigest()
        section = manifest.setdefault(slot.section, {})
        if not _inside(root, installed):
            raise DerivationError('Guest path leaves the image root: ' + slot.target)
        if slot.key in section:
            before = section[slot.key]
            if not installed.is_file() or sha(installed) != before:
                raise DerivationError('Base guest file conflicts with the manifest: ' + slot.target)
            if not allow_unchanged and digest == before:
                raise DerivationError('Expected guest change is absent: ' + slot.source)
            mode = installed.stat().st_mode & 0o7777
        else:
            if installed.exists():
                raise DerivationError('Added guest file already exists: ' + slot.target)
            # An added file may name a directory the base image lacks, such as
            # Chrome's managed policy directory; create it root-owned.
            missing = [parent for parent in installed.parents if not parent.exists()]
            for parent in reversed(missing):
                parent.mkdir(mode=0o755)
                os.chown(parent, 0, 0)
            before = None
            executable = source.suffix == '.sh' or os.access(source, os.X_OK)
            mode = 0o755 if executable else 0o644
        installed.write_bytes(data[slot.source])
        installed.chmod(mode)
        os.chown(installed, 0, 0)
        after = sha(installed)
        section[slot.key] = after
        hermes_target, hermes_section = HERMES[1], HERMES[2]
        if slot.section != hermes_section and slot.target.startswith(hermes_target + '/'):
            # The full build records every file under the Hermes
            # directory, also an overlay's file there, in both sections.
            manifest.setdefault(hermes_section, {})[slot.target[len(hermes_target) + 1:]] = after
        changed[slot.target] = {'before': before, 'after': after}
    # Each installed unit is enabled, as the full build enables it: the units of the guest overlays and the workspace
    # files unit.
    enabled = {*package_guest_overlays.units(repository), 'guest/workspace-files.service'}
    for slot in slots:
        if slot.source not in enabled:
            continue
        wants = root / 'etc/systemd/system/multi-user.target.wants'
        wants.mkdir(parents=True, exist_ok=True)
        link = wants / PurePosixPath(slot.source).name
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to('../' + PurePosixPath(slot.source).name)
    record = {'base_root_sha256': base_sha, 'guest_files': changed}
    if snapshot is not None:
        text, after, upgraded = refresh_packages(root, snapshot, packages=packages)
        (build / 'packages.txt').write_text(text)
        record['apt_snapshot'] = {'before': manifest.get('apt_snapshot'), 'after': snapshot}
        manifest['apt_snapshot'] = snapshot
        manifest['packages_sha256'] = sha(build / 'packages.txt')
        plain = {full.split(':', 1)[0]: version for full, version in after.items()}
        manifest['packages'] = {key: plain[key] for key in [*manifest['packages'], *packages]}
        record['packages_changed'] = upgraded
        if packages:
            record['packages_added'] = list(packages)
    if browser is not None:
        section, value = replace_browser(root, *browser, build, repository)
        record['browser_section'] = section
        record['browser_before'] = manifest.get(section)
        manifest[section] = record['browser_after'] = value
    if pruned:
        record['pruned_bytes'] = prune(root)
    output_image = output / 'desktop.squashfs'
    # Level 15 packs 12% smaller than level 3 and unpacks at the same speed as level 19.
    subprocess.run(['mksquashfs', str(root), str(output_image), '-noappend',
                    '-processors', '2', '-comp', 'zstd', '-Xcompression-level', '15',
                    '-all-time', '0', '-mkfs-time', '0'], check=True)
    shutil.copyfile(base / KERNEL, output / KERNEL)
    manifest['root_sha256'] = sha(output_image)
    manifest[name + '_derivation'] = {**record, 'builder_sha256': sha(builder)}
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    return manifest, changed


def arguments(parser):
    parser.add_argument('--base', type=Path, required=True,
                        help='Directory holding the base desktop.squashfs, kernel and manifest.json')
    parser.add_argument('--base-sha', required=True,
                        help='Pinned SHA-256 of the base desktop.squashfs')
    parser.add_argument('--build', type=Path, required=True,
                        help='New private work directory for the unpacked root')
    parser.add_argument('--output', type=Path, required=True,
                        help='New directory for the derived image')


def run(parser, args, name, files, **options):
    if os.geteuid() != 0:
        parser.error('Root is required to preserve guest file ownership.')
    try:
        manifest, changed = derive(args.base, args.base_sha, args.build, args.output,
                                   name, files, **options)
    except DerivationError as error:
        parser.error(str(error))
    print('ROOT_SHA=' + manifest['root_sha256'])
    print('CHANGED=' + ','.join(sorted(changed)))


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    arguments(parser)
    parser.add_argument('--name', required=True,
                        help='Manifest record name; the record is stored as <name>_derivation')
    parser.add_argument('--file', dest='files', action='append', default=[],
                        help='Repository guest file to install, for example guest/hermes/bridge.py')
    parser.add_argument('--remove', dest='removed', action='append', default=[],
                        help='Guest file that the repository no longer holds, to remove from the image')
    parser.add_argument('--prune', action='store_true',
                        help='Also remove the guest paths with no runtime use (PRUNE)')
    parser.add_argument('--allow-unchanged', action='store_true',
                        help='Install a named file even when it equals the base image copy')
    parser.add_argument('--allow-drift', action='store_true',
                        help='Skip the check that unnamed files of a touched family match the base')
    parser.add_argument('--snapshot', help='Upgrade the installed packages to this Ubuntu snapshot')
    parser.add_argument('--package', dest='packages', action='append', default=[],
                        help='Add this Ubuntu package from --snapshot, for example python3-openpyxl')
    parser.add_argument('--browser-package', type=Path,
                        help='Replace the browser of the browser guest overlay with this package')
    parser.add_argument('--browser-sha256', help='The SHA-256 of --browser-package')
    parser.add_argument('--browser-version', help='The version that the new browser reports')
    args = parser.parse_args()
    browser = None
    if args.browser_package is not None or args.browser_sha256 or args.browser_version:
        browser = (args.browser_package, args.browser_sha256, args.browser_version)
    run(parser, args, args.name, args.files,
        allow_unchanged=args.allow_unchanged, allow_drift=args.allow_drift, removed=args.removed,
        pruned=args.prune, snapshot=args.snapshot, browser=browser,
        packages=args.packages)


if __name__ == '__main__':
    main()
