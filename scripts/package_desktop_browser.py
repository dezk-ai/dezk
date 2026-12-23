"""Package the current relay without enabling automated browser activation.

The desktop owns disk mounting and network setup. A separate exclusive-window
bootstrap is still required before this disabled service may be activated.
"""
import argparse
import hashlib
from pathlib import Path, PurePosixPath
import re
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
HUNK = re.compile(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@')


def repository_commercial(repository):
    """Whether the tree is commercial by its own files (``workspaces.edition.repository_edition``): its
    ``pyproject.toml`` declares a ``dezk.settings`` entry point, or the tree has no open marker. A dezk export declares
    no plugin and holds the marker; any other tree counts as commercial, so its build refuses without the patches of
    its guest overlays. A project that declares another ``dezk.*`` group without ``dezk.settings``, or that is
    malformed, refuses (``EditionRefused``)."""
    from workspaces.edition import COMMERCIAL, repository_edition
    return repository_edition(repository) == COMMERCIAL


def overlay_patch(repository, component, commercial=None):
    """The text of the patch that the guest overlay of ``component`` adds in the image of the tree's edition, or
    None. All or none: a commercial tree reads the overlays of the commercial edition (``registry('guest_overlays')``)
    and refuses when the overlay or its patch file is missing; a tree that is not commercial refuses when it has the
    patch file of an overlay of this process. ``commercial`` None or True decides by the tree
    (:func:`repository_commercial`); a test of the open edition gives False and gets None."""
    if commercial is False:
        return None
    from workspaces.edition import COMMERCIAL, EDITION_ENVIRONMENT
    from workspaces.extensions import registry
    repository, tree_commercial = Path(repository), repository_commercial(repository)
    entry = registry('guest_overlays', {EDITION_ENVIRONMENT: COMMERCIAL} if tree_commercial else None).get(component)
    patch = entry.get('patch') if entry is not None else None
    if patch is not None:
        relative = PurePosixPath(patch) if type(patch) is str else None
        if relative is None or relative.is_absolute() or '..' in relative.parts or not relative.parts:
            raise ValueError(f'The {component} guest overlay names an invalid patch path.')
        patch = repository / relative
    if not tree_commercial:
        if patch is not None and patch.exists():
            raise ValueError(f'A tree that is not commercial has the patch of the {component} guest overlay.')
        return None
    if patch is None or not patch.is_file():
        raise ValueError(f'The commercial tree has no patch of the {component} guest overlay.')
    return patch.read_text()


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
    data = (Path(repository) / RELAY).read_bytes()
    if commercial is False:
        return data
    from workspaces.edition import COMMERCIAL, EDITION_ENVIRONMENT
    from workspaces.extensions import registry
    tree_commercial = repository_commercial(repository)
    entry = registry('guest_overlays', {EDITION_ENVIRONMENT: COMMERCIAL} if tree_commercial else None).get(COMPONENT)
    if entry is not None and 'patch' in entry:
        patch = overlay_patch(repository, COMPONENT, commercial)
        return data if patch is None else patched(data.decode(), patch).encode()
    overlay_files(repository, COMPONENT, commercial)
    return data


def desktop_patches(text):
    """{source: one-file patch} of the multi-file unified diff ``text`` of the desktop guest overlay. Each file
    header must name the same file of :data:`DESKTOP_FILES` on both sides, and each file only once."""
    patches, current = {}, None
    lines = text.splitlines(keepends=True)
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith('--- '):
            if index + 1 >= len(lines) or not lines[index + 1].startswith('+++ '):
                raise ValueError('The desktop patch has an invalid file header.')
            old, new = line[4:].strip(), lines[index + 1][4:].strip()
            source = old[2:] if old.startswith('a/') else None
            if source not in DESKTOP_FILES or new != 'b/' + source or source in patches:
                raise ValueError('The desktop patch names a file that it may not change.')
            current = patches[source] = [line, lines[index + 1]]
            index += 2
            continue
        if current is None:
            raise ValueError('The desktop patch has no file header.')
        current.append(line)
        index += 1
    if not patches:
        raise ValueError('The desktop patch has no file header.')
    return {source: ''.join(part) for source, part in patches.items()}


def desktop_files(repository, commercial=None):
    """{source: bytes} of the desktop files of :data:`DESKTOP_FILES`."""
    repository = Path(repository)
    files = {source: (repository / source).read_bytes() for source in DESKTOP_FILES}
    if commercial is False:
        return files
    from workspaces.edition import COMMERCIAL, EDITION_ENVIRONMENT
    from workspaces.extensions import registry
    tree_commercial = repository_commercial(repository)
    entry = registry('guest_overlays', {EDITION_ENVIRONMENT: COMMERCIAL} if tree_commercial else None).get(DESKTOP_COMPONENT)
    if entry is not None and 'patch' in entry:
        patch = overlay_patch(repository, DESKTOP_COMPONENT, commercial)
        if patch is not None:
            for source, part in desktop_patches(patch).items():
                files[source] = patched(files[source].decode(), part).encode()
        return files
    overlay_files(repository, DESKTOP_COMPONENT, commercial)
    return files


def source_bytes(repository, source):
    """The bytes that the image gets for the repository file ``source``: the edition's relay or desktop file, or
    the file."""
    if source == RELAY:
        return relay_bytes(repository)
    if source in DESKTOP_FILES:
        return desktop_files(repository)[source]
    return (Path(repository) / source).read_bytes()


def patched(text, patch):
    """``text`` with the one-file unified diff ``patch`` applied. Each hunk must match at its own line, so a guest
    file that changed under a hunk refuses: then make the patch again from the changed file."""
    old, lines, out = text.splitlines(keepends=True), patch.splitlines(keepends=True), []
    position = 0
    if len(lines) < 3 or not lines[0].startswith('--- ') or not lines[1].startswith('+++ '):
        raise ValueError('The guest patch has no file header.')
    index = 2
    while index < len(lines):
        found = HUNK.match(lines[index])
        if found is None:
            raise ValueError('The guest patch has an invalid hunk header.')
        start = int(found[1]) - (0 if found[2] == '0' else 1)
        if start < position:
            raise ValueError('The guest patch hunks are out of order.')
        out += old[position:start]
        position = start
        index += 1
        while index < len(lines) and not lines[index].startswith('@@'):
            kind, line = lines[index][:1], lines[index][1:]
            if kind in (' ', '-'):
                if position >= len(old) or old[position] != line:
                    raise ValueError('The guest file changed under its patch.')
                position += 1
            if kind in (' ', '+'):
                out.append(line)
            elif kind != '-':
                raise ValueError('The guest patch has an invalid line.')
            index += 1
    return ''.join(out + old[position:])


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
