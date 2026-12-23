"""Package the current relay without enabling automated browser activation.

The desktop owns disk mounting and network setup. A separate exclusive-window
bootstrap is still required before this disabled service may be activated.
"""
import argparse
import hashlib
from pathlib import Path, PurePosixPath
import sys

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


FILES = {
    'guest/browser/downloads.py': 'opt/browser-downloads.py',
    'workspaces/browser_download_capacity_contract.py': 'opt/browser_download_contract.py',
    'guest/browser/home.py': 'opt/browser-home.py',
    'guest/browser/relay.py': 'opt/browser-relay.py',
    'guest/browser/desktop-browser-relay.service': 'etc/systemd/system/browser-relay.service',
    # A managed Chrome policy: the egress gateways refuse a TLS handshake that
    # carries an encrypted client hello (ADR 0089), and Chrome sends one on
    # every connection unless this policy turns it off.
    'guest/browser/chrome-policy.json': 'etc/opt/chrome/policies/managed/agent-platform.json',
}


RELAY = 'guest/browser/relay.py'
# docs/editions.md amendment of 2026-11-26: guest/browser/relay.py is the relay of the open image. The guest overlay of this
# component (registry('guest_overlays'), workspaces/extensions.py) can add a patch to it, and only the image build of a
# commercial tree applies it. A dezk export has no overlay, so it installs the relay byte for byte.
COMPONENT = 'browser'
# These desktop files are the files of the open image; the guest overlay of the desktop component can add a
# multi-file patch to them in the same way, and only the image build of a commercial tree applies it. The full build
# copies guest/desktop into /opt/desktop first; :func:`install` then writes the edition's copy of each one.
DESKTOP_START = 'guest/desktop/start.sh'
DESKTOP_FILES = {
    DESKTOP_START: 'opt/desktop/start.sh',
    'guest/desktop/chromium.sh': 'opt/desktop/chromium.sh',
    'guest/desktop/launch-or-focus.sh': 'opt/desktop/launch-or-focus.sh',
    'guest/desktop/labwc/rc.xml': 'opt/desktop/labwc/rc.xml',
}
DESKTOP_COMPONENT = 'desktop'


def repository_commercial(repository):
    """Whether the tree is commercial by its own files (``workspaces.edition.repository_edition``): its
    ``pyproject.toml`` declares a ``dezk.settings`` entry point, or the tree has no open marker. A dezk export declares
    no plugin and holds the marker; any other tree counts as commercial, so its build refuses without the patches of
    its guest overlays. A project that declares another ``dezk.*`` group without ``dezk.settings``, or that is
    malformed, refuses (``EditionRefused``)."""
    from workspaces.edition import COMMERCIAL, repository_edition
    return repository_edition(repository) == COMMERCIAL


def overlay_files(repository, component, commercial=None):
    """{target: bytes} of the added files that the guest overlay of ``component`` installs, or {}."""
    if commercial is False:
        return {}
    from workspaces.edition import COMMERCIAL, EDITION_ENVIRONMENT
    from workspaces.extensions import registry
    repository, tree_commercial = Path(repository), repository_commercial(repository)
    entry = registry('guest_overlays', {EDITION_ENVIRONMENT: COMMERCIAL} if tree_commercial else None).get(component)
    if entry is None:
        return {}
    files = entry.get('files', {})
    listed = tuple(dict.fromkeys((*entry.get('requires', ()), *files, *entry.get('units', ()))))
    found = [path for path in listed if (repository / path).exists()]
    if not tree_commercial:
        if found:
            raise ValueError(f'A tree that is not commercial has files of the {component} guest overlay.')
        return {}
    if len(found) != len(listed):
        raise ValueError(f'Some files of the {component} guest overlay are missing.')
    open_targets = set(FILES.values()) | set(DESKTOP_FILES.values())
    extra = {}
    for source, target in files.items():
        pure = PurePosixPath(target) if type(target) is str else None
        if pure is None or pure.is_absolute() or '..' in pure.parts or not pure.parts or str(pure) != target:
            raise ValueError(f'The {component} guest overlay names an invalid target path.')
        if target in open_targets or target in extra:
            raise ValueError(f'The {component} guest overlay replaces an open guest file: {target}')
        extra[target] = (repository / source).read_bytes()
    return extra


def relay_bytes(repository, commercial=None):
    """The relay bytes for the tree; open guest relay stays unpatched once overlays use added modules."""
    overlay_files(repository, COMPONENT, commercial)
    return (Path(repository) / RELAY).read_bytes()


def desktop_files(repository, commercial=None):
    """{source: bytes} of the desktop files of :data:`DESKTOP_FILES`."""
    overlay_files(repository, DESKTOP_COMPONENT, commercial)
    repository = Path(repository)
    return {source: (repository / source).read_bytes() for source in DESKTOP_FILES}


def source_bytes(repository, source):
    """The bytes that the image gets for the repository file ``source``: the edition's relay or desktop file, or
    the file."""
    if source == RELAY:
        return relay_bytes(repository)
    if source in DESKTOP_FILES:
        return desktop_files(repository)[source]
    return (Path(repository) / source).read_bytes()


def installed_manifest(root):
    root = Path(root)
    return {target: hashlib.sha256((root / target).read_bytes()).hexdigest()
            for target in FILES.values()}


def install(root, repository):
    """Install the browser guest files, desktop files, and any browser/desktop overlay files.

    Each file is read before the first write, so a refused overlay installs nothing."""
    root, repository = Path(root), Path(repository)
    files = {target: source_bytes(repository, source) for source, target in FILES.items()}
    desktop = desktop_files(repository)
    browser_extra = overlay_files(repository, COMPONENT)
    desktop_extra = overlay_files(repository, DESKTOP_COMPONENT)
    overlap = sorted(set(browser_extra) & set(desktop_extra))
    if overlap:
        raise ValueError(f'Guest overlays conflict on target path: {overlap[0]}')
    extra = {**browser_extra, **desktop_extra}
    for target, data in files.items():
        path = root / target
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o644)
    # The full build copies guest/desktop into /opt/desktop first; this replaces each desktop file with the edition's.
    for source, data in desktop.items():
        path = root / DESKTOP_FILES[source]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o644 if source.endswith('.xml') else 0o755)
    for target, data in extra.items():
        path = root / target
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o644)
    # Remove the inherited standalone bootstrap: it would mount the workspace
    # again and cannot arbitrate the shared desktop browser profile.
    (root / 'opt/browser-start.sh').unlink(missing_ok=True)
    for directory in ('etc/systemd/system', 'usr/lib/systemd/system', 'lib/systemd/system'):
        parent = root / directory
        for pattern in ('*.wants/browser-relay.service', '*.requires/browser-relay.service'):
            for link in parent.glob(pattern):
                link.unlink()
    return installed_manifest(root)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, nargs='?')
    parser.add_argument('--repository', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--relay', type=Path, help='Write only the relay of the edition to this file')
    args = parser.parse_args()
    if (args.root is None) == (args.relay is None):
        parser.error('Give the image root or --relay, not both.')
    if args.relay is not None:
        args.relay.write_bytes(relay_bytes(args.repository))
    else:
        install(args.root, args.repository)
