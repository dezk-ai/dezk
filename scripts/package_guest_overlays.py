#!/usr/bin/env python3
"""The parts that the guest overlays of the tree's edition add to a desktop image (docs/editions.md).

An entry of ``registry('guest_overlays')`` (workspaces/extensions.py) can name, besides the patch of its component:

- ``requires``: its source files, all or none: a commercial tree with only some of them refuses, and so does a tree
  that is not commercial with one of them;
- ``packages``: Ubuntu packages that the full build installs;
- ``files``: {source: root path}, installed with mode 0644;
- ``units``: systemd units, installed into /etc/systemd/system and enabled;
- ``install``: a step that the full build runs on the image root;
- ``manifest``: {section: {key: root path}}, recorded in the image manifest with the SHA-256 of each file;
- ``kernel_symbols``: kernel configuration symbols that ``scripts/build_guest_kernel.py`` requires;
- ``browser``: the browser of the image in place of Chromium, a dict of ``inputs`` (pinned
  ``(file name, https URL, SHA-256)`` that ``scripts/fetch_desktop_image_inputs.sh`` fetches and the build checks),
  ``section`` (its section of the image manifest), ``install(root, inputs, build)`` and
  ``refresh(root, package, sha256, version, build)``, which return that section, and ``sbom(manifest)``, which
  returns the fields of the browser in ``desktop.json`` of the package list.

A tree without overlays gets none of them.

    python3 scripts/package_guest_overlays.py packages|units|browser|inputs
    python3 scripts/package_guest_overlays.py files|install ROOT
    python3 scripts/package_guest_overlays.py install-browser ROOT --inputs DIRECTORY --record FILE
    python3 scripts/package_guest_overlays.py sbom-record MANIFEST

This is a build check, not a security boundary.
"""
import argparse
import hashlib
import json
import re
from pathlib import Path, PurePosixPath
import sys

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.package_desktop_browser import repository_commercial  # noqa: E402

UNITS = 'etc/systemd/system'
# The Ubuntu packages that only a guest overlay installs. An image whose overlays do not add one of them refuses it,
# also when another package pulls it in.
OVERLAY_ONLY_PACKAGES = frozenset({'dnsmasq-base', 'iptables', 'openvpn'})


def _relative(path, component):
    pure = PurePosixPath(path) if type(path) is str else None
    if pure is None or pure.is_absolute() or '..' in pure.parts or not pure.parts or str(pure) != path:
        raise ValueError(f'The {component} guest overlay names an invalid path.')
    return path


def sources(entry):
    """Every source file of one overlay entry, in a fixed order and once."""
    component = entry['component']
    return [_relative(path, component) for path in dict.fromkeys(
        (*entry.get('requires', ()), *entry.get('files', {}), *entry.get('units', ())))]


def overlays(repository):
    """The overlay entries of the tree's edition (``repository_commercial``), checked against ``requires``."""
    from workspaces.edition import COMMERCIAL, EDITION_ENVIRONMENT
    from workspaces.extensions import registry
    repository, commercial = Path(repository), repository_commercial(repository)
    entries = registry('guest_overlays', {EDITION_ENVIRONMENT: COMMERCIAL} if commercial else None).entries()
    for entry in entries:
        listed = sources(entry)
        found = [path for path in listed if (repository / path).exists()]
        if not commercial and found:
            raise ValueError(f'A tree that is not commercial has files of the {entry["component"]} guest overlay.')
        if commercial and len(found) != len(listed):
            raise ValueError(f'Some files of the {entry["component"]} guest overlay are missing.')
    return entries if commercial else ()


def packages(repository):
    """The Ubuntu packages of the overlays, in overlay order."""
    return [name for entry in overlays(repository) for name in entry.get('packages', ())]


def kernel_symbols(repository):
    """The kernel configuration symbols of the overlays, in overlay order."""
    return [name for entry in overlays(repository) for name in entry.get('kernel_symbols', ())]


def refused_packages(repository, installed):
    """The installed packages of OVERLAY_ONLY_PACKAGES that no overlay of the tree's edition adds, sorted."""
    return sorted((OVERLAY_ONLY_PACKAGES & set(installed)) - set(packages(repository)))


def units(repository):
    """The systemd units of the overlays: their source files."""
    return [_relative(unit, entry['component']) for entry in overlays(repository) for unit in entry.get('units', ())]


def unit_target(source):
    """The root path of a unit that the build installs."""
    return f'{UNITS}/{PurePosixPath(source).name}'


def targets(repository):
    """{source: root path} of each file and unit of the overlays."""
    found = {}
    for entry in overlays(repository):
        for source, target in entry.get('files', {}).items():
            found[_relative(source, entry['component'])] = _relative(target, entry['component'])
        for source in entry.get('units', ()):
            found[_relative(source, entry['component'])] = unit_target(source)
    return found


def sections(repository):
    """{root path: (section, key)} of each file that the overlays record in the image manifest."""
    return {_relative(path, entry['component']): (section, key) for entry in overlays(repository)
            for section, files in entry.get('manifest', {}).items() for key, path in files.items()}


def install_files(root, repository):
    """Install the ``files`` of the overlays into ``root`` with mode 0644. Each file is read before the first write."""
    root, repository = Path(root), Path(repository)
    files = {_relative(target, entry['component']): (repository / _relative(source, entry['component'])).read_bytes()
             for entry in overlays(repository) for source, target in entry.get('files', {}).items()}
    for target, data in files.items():
        path = root / target
        path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o644)


def install_steps(root, repository):
    """Run the ``install`` step of each overlay on ``root``."""
    for entry in overlays(repository):
        if 'install' in entry:
            entry['install'](Path(root))


# The sections of the image manifest that the build and the derivations write. A browser section must not replace one.
CORE_SECTIONS = frozenset({
    'root_sha256', 'kernel_sha256', 'kernel_version', 'base_series', 'guest_base_sha256', 'apt_snapshot',
    'packages_sha256', 'packages', 'sudoers_sha256', 'hosts_sha256', 'ubuntu_sources_sha256', 'guest_network_programs',
    'guest_files', 'guest_package_sha256', 'hermes_guest_files', 'workspace_file_files', 'browser_guest_files',
    'desktop_cursor_stack', 'hermes', 'hermes_venv', 'uv', 'docx_runtime', 'checked_bytecode_files', 'builder_sha256',
    'chromium',
})
INPUT_NAME = re.compile(r'[A-Za-z0-9._+~-]+')
SECTION = re.compile(r'[a-z][a-z0-9_]{0,63}')


def browser(repository):
    """The ``browser`` of the overlay that installs the image browser, or None: the image then has Chromium."""
    found = [entry['browser'] for entry in overlays(repository) if 'browser' in entry]
    if len(found) > 1:
        raise ValueError('Two guest overlays install the image browser.')
    if not found:
        return None
    section = found[0].get('section')
    if (type(section) is not str or not SECTION.fullmatch(section) or section in CORE_SECTIONS
            or section.endswith('_derivation')):
        raise ValueError('The browser guest overlay names an invalid manifest section.')
    return found[0]


def browser_inputs(repository):
    """The pinned input files of the overlay browser: [(file name, URL, SHA-256)]."""
    chosen = browser(repository)
    found = []
    for name, url, digest in (chosen or {}).get('inputs', ()):
        if (type(name) is not str or not INPUT_NAME.fullmatch(name) or name in ('.', '..') or type(url) is not str
                or not url.startswith('https://') or any(character.isspace() for character in url)
                or type(digest) is not str or len(digest) != 64
                or any(character not in '0123456789abcdef' for character in digest)):
            raise ValueError('The browser guest overlay names an invalid input.')
        found.append((name, url, digest))
    return found


def install_browser(root, repository, inputs, record):
    """Install the overlay browser into ``root`` from ``inputs`` and write its manifest section to ``record``."""
    chosen = browser(repository)
    if chosen is None:
        raise ValueError('The tree has no browser guest overlay; the build installs Chromium.')
    record, inputs = Path(record), Path(inputs)
    # Every input is checked against its pin just before the install, whatever the overlay checks itself.
    for name, _url, digest in browser_inputs(repository):
        with (inputs / name).open('rb') as source:
            if hashlib.file_digest(source, 'sha256').hexdigest() != digest:
                raise ValueError('A browser input does not match its pinned digest: ' + name)
    section = chosen['install'](Path(root), inputs, record.parent)
    record.write_text(json.dumps({chosen['section']: section}, indent=2) + '\n')


def manifest(root, repository):
    """The manifest sections of the overlays: {section: {key: SHA-256 of the root file}}."""
    root, recorded = Path(root), {}
    for entry in overlays(repository):
        for section, files in entry.get('manifest', {}).items():
            for key, path in files.items():
                with (root / _relative(path, entry['component'])).open('rb') as source:
                    recorded.setdefault(section, {})[key] = hashlib.file_digest(source, 'sha256').hexdigest()
    return recorded


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--repository', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('command', choices=('packages', 'units', 'browser', 'inputs', 'files', 'install',
                                            'install-browser', 'sbom-record'))
    parser.add_argument('root', type=Path, nargs='?',
                        help='The image root (files, install and install-browser), or the manifest (sbom-record)')
    parser.add_argument('--inputs', type=Path, help='install-browser: the fetched input directory')
    parser.add_argument('--record', type=Path, help='install-browser: the file for the manifest section')
    arguments = parser.parse_args()
    if (arguments.root is None) != (arguments.command in ('packages', 'units', 'browser', 'inputs')):
        parser.error('files, install, install-browser and sbom-record take a path; the others take none.')
    if (arguments.command == 'install-browser') != (arguments.inputs is not None and arguments.record is not None):
        parser.error('install-browser, and only it, takes --inputs and --record.')
    try:
        if arguments.command == 'packages':
            print(' '.join(packages(arguments.repository)))
        elif arguments.command == 'browser':
            chosen = browser(arguments.repository)
            # A commercial build never falls back to Chromium in silence.
            if chosen is None and repository_commercial(arguments.repository):
                raise ValueError('The commercial tree has no browser guest overlay.')
            print('chromium' if chosen is None else 'overlay')
        elif arguments.command == 'inputs':
            for name, url, digest in browser_inputs(arguments.repository):
                print(name, url, digest)
        elif arguments.command == 'install-browser':
            install_browser(arguments.root, arguments.repository, arguments.inputs, arguments.record)
        elif arguments.command == 'sbom-record':
            chosen = browser(arguments.repository)
            if chosen is None:
                raise ValueError('The tree has no browser guest overlay.')
            print(json.dumps(chosen['sbom'](json.loads(arguments.root.read_text()))))
        elif arguments.command == 'units':
            print(' '.join(units(arguments.repository)))
        elif arguments.command == 'files':
            install_files(arguments.root, arguments.repository)
        else:
            install_steps(arguments.root, arguments.repository)
    except (OSError, UnicodeError, ValueError) as error:
        parser.exit(1, f'The guest overlays of the edition are refused: {error}\n')
