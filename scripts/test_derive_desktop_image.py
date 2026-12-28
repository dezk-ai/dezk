"""The desktop image derivation tool installs only named guest files into a pinned base.

The squashfs tools are replaced by a JSON stand-in, so these tests run without root
and never touch a real image.
"""
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from scripts import build_desktop_hermes_runtime_image
from scripts.check_guest_image_pins import outdated
from scripts.derive_desktop_image import (
    DerivationError, derive, guest_files, locate, refresh_packages, replace_browser)
from unittest import TestCase
from scripts.build_desktop_bytecode_image import build, KERNEL

HERMES_ROOT = 'opt/agent-platform/guest/hermes'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fake_squashfs(command, check):
    """Pack and unpack a root as JSON so the derivation logic runs unprivileged."""
    if command[0] == 'unsquashfs':
        root, image = Path(command[command.index('-d') + 1]), Path(command[-1])
        for relative, (text, mode) in json.loads(image.read_text()).items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            path.chmod(mode)
    else:
        root, image = Path(command[1]), Path(command[2])
        tree = {p.relative_to(root).as_posix(): [p.read_text(), p.stat().st_mode & 0o7777]
                for p in sorted(root.rglob('*')) if p.is_file()}
        image.write_text(json.dumps(tree, sort_keys=True))


class DeriveDesktopImageTests(SimpleTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.repository = self.work / 'repository'
        self.base = self.work / 'base'
        self.base.mkdir()
        guest = {'bridge.py': 'bridge v1\n', 'protocol.py': 'protocol v1\n', 'start.sh': 'start\n'}
        self.write_repository(guest)
        # docs/editions.md amendment of 2026-11-25: an open tree, which installs its guest files byte for byte. A tree without
        # plugins is open only with the open marker of the export (workspaces.edition.files_edition).
        from workspaces.edition import OPEN_MARKER_TEXT
        (self.repository / 'pyproject.toml').write_text('[project]\nname = "dezk"\n')
        (self.repository / 'workspaces').mkdir()
        (self.repository / 'workspaces/open_edition.json').write_text(OPEN_MARKER_TEXT)
        tree = {f'{HERMES_ROOT}/{name}': [text, 0o755 if name == 'start.sh' else 0o644]
                for name, text in guest.items()}
        # Paths that a pruned derivation removes or keeps.
        tree.update({path: ['x\n', 0o644] for path in (
            'var/lib/apt/lists/lock', 'var/lib/apt/lists/archive_Packages',
            'usr/share/doc/pkg/copyright', 'usr/share/doc/pkg/changelog.gz', 'usr/share/man/man1/ls.1.gz',
            'opt/hermes-agent/tests/test_agent.py', 'opt/hermes-agent/run_agent.py')})
        image = json.dumps(tree, sort_keys=True).encode()
        (self.base / 'desktop.squashfs').write_bytes(image)
        (self.base / 'vmlinux-6.18.44').write_bytes(b'kernel')
        self.base_sha = digest(image)
        self.manifest = {
            'root_sha256': self.base_sha, 'kernel_sha256': digest(b'kernel'),
            'guest_files': {}, 'browser_guest_files': {},
            'hermes_guest_files': {name: digest(text.encode()) for name, text in guest.items()},
        }
        (self.base / 'manifest.json').write_text(json.dumps(self.manifest))
        for patcher in (patch('scripts.derive_desktop_image.subprocess.run', fake_squashfs),
                        patch('scripts.derive_desktop_image.os.chown')):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_repository(self, files):
        for name, text in files.items():
            path = self.repository / 'guest/hermes' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def derive(self, files, **options):
        return derive(self.base, self.base_sha, self.work / 'build', self.work / 'output',
                      'hermes_fix', files, repository=self.repository, **options)


    def test_overlay_unit_and_flat_wire_are_installed_with_source_hashes(self):
        # docs/editions.md: the files and units of a guest overlay of the tree's edition
        # (scripts/package_guest_overlays.py). An open tree has no overlay, so it refuses them.
        service = self.repository / 'guest/relay.service'
        service.write_text('[Service]\nUser=ubuntu\n')
        wire = self.repository / 'workspaces/wire.py'
        wire.parent.mkdir(exist_ok=True)
        wire.write_text('wire\n')
        sources = ['guest/relay.service', 'workspaces/wire.py']
        with self.assertRaisesRegex(DerivationError, 'Not a guest file the desktop image installs'):
            self.derive(sources)
        from workspaces.extensions import Registry
        self.enterContext(patch('workspaces.extensions.registry', return_value=Registry('guest_overlays', [
            {'component': 'extra', 'labels': (), 'requires': ('guest/hermes/extra.py', *sources),
             'files': {'workspaces/wire.py': HERMES_ROOT + '/wire.py'}, 'units': ('guest/relay.service',),
             'manifest': {'relay_files': {'relay.service': 'etc/systemd/system/relay.service',
                                          'wire.py': HERMES_ROOT + '/wire.py'}}}])))
        (self.repository / 'pyproject.toml').write_text('[project]\nname = "dezk"\n'
                                                        '[project.entry-points."dezk.settings"]\nenterprise = "a:b"\n')
        # All or none: a commercial tree without each file of the overlay refuses before it unpacks the image.
        with self.assertRaisesRegex(DerivationError, 'Some files of the extra guest overlay are missing'):
            self.derive(sources)
        self.assertFalse((self.work / 'build').exists())
        self.write_repository({'extra.py': 'extra\n'})
        self.assertEqual(locate('workspaces/wire.py', self.repository).family, 'relay')
        manifest, _ = self.derive(sources)
        root = self.work / 'build/root'
        self.assertEqual((root / HERMES_ROOT / 'wire.py').read_text(), 'wire\n')
        self.assertEqual((root / 'etc/systemd/system/multi-user.target.wants/relay.service').readlink(),
                         Path('../relay.service'))
        self.assertEqual(manifest['relay_files'], {'wire.py': digest(b'wire\n'),
                                                   'relay.service': digest(service.read_bytes())})
        # The build's Hermes section lists the same installed file.
        self.assertEqual(manifest['hermes_guest_files']['wire.py'], digest(b'wire\n'))

    def test_an_added_file_gets_its_missing_directories(self):
        """The Chrome policy goes in a directory the base image lacks."""
        policy = self.repository / 'guest/browser/chrome-policy.json'
        policy.parent.mkdir(parents=True)
        policy.write_text('{"EncryptedClientHelloEnabled": false}\n')
        # docs/editions.md: a commercial tree adds optional overlay modules through guest_overlays; missing overlay
        # files refuse before the image is unpacked.
        from workspaces.extensions import Registry
        self.enterContext(patch('workspaces.extensions.registry', return_value=Registry('guest_overlays', [
            {'component': 'browser', 'labels': (),
             'files': {'overlay/browser_relay_overlay.py': 'opt/browser_relay_overlay.py'},
             'manifest': {'browser_overlay_files': {'browser_relay_overlay.py': 'opt/browser_relay_overlay.py'}}},
            {'component': 'hermes', 'labels': (),
             'files': {'overlay/hermes_overlay.py': f'{HERMES_ROOT}/hermes_overlay.py'},
             'manifest': {'hermes_overlay_files': {'hermes_overlay.py': f'{HERMES_ROOT}/hermes_overlay.py'}}}])))
        (self.repository / 'pyproject.toml').write_text('[project]\nname = "dezk"\n'
                                                        '[project.entry-points."dezk.settings"]\nenterprise = "a:b"\n')
        (self.repository / 'guest/browser/relay.py').write_text('a\nb\n')
        with self.assertRaisesRegex(DerivationError, 'browser guest overlay are missing'):
            self.derive(['guest/browser/relay.py'], allow_drift=True)
        self.assertFalse((self.work / 'build').exists())
        browser_overlay = self.repository / 'overlay/browser_relay_overlay.py'
        browser_overlay.parent.mkdir(parents=True)
        browser_overlay.write_text('CHROME = "/opt/chrome/chrome"\n')
        with self.assertRaisesRegex(DerivationError, 'hermes guest overlay are missing'):
            self.derive(['guest/hermes/protocol.py'], allow_drift=True)
        self.assertFalse((self.work / 'build').exists())
        hermes_overlay = self.repository / 'overlay/hermes_overlay.py'
        hermes_overlay.write_text('EXTRA = 1\n')
        gone = ['guest/hermes/bridge.py']
        with self.assertRaisesRegex(DerivationError, 'still in the repository'):
            self.derive(['guest/browser/chrome-policy.json'], allow_drift=True, removed=gone)
        (self.repository / gone[0]).unlink()
        (self.repository / 'guest/hermes/protocol.py').write_text('protocol v2\n')
        manifest, changed = self.derive(['guest/browser/chrome-policy.json', 'guest/browser/relay.py',
                                         'guest/hermes/protocol.py', 'overlay/browser_relay_overlay.py',
                                         'overlay/hermes_overlay.py'], allow_drift=True, removed=gone)
        self.assertEqual(json.loads((self.work / 'output/desktop.squashfs').read_text())[f'{HERMES_ROOT}/protocol.py'],
                         ['protocol v2\n', 0o644])
        self.assertEqual(manifest['hermes_guest_files']['protocol.py'], digest(b'protocol v2\n'))
        self.assertEqual(json.loads((self.work / 'output/desktop.squashfs').read_text())['opt/browser-relay.py'],
                         ['a\nb\n', 0o644])
        self.assertEqual(manifest['browser_guest_files']['opt/browser-relay.py'], digest(b'a\nb\n'))
        self.assertEqual(manifest['hermes_overlay_files']['hermes_overlay.py'], digest(b'EXTRA = 1\n'))
        self.assertEqual(manifest['browser_overlay_files']['browser_relay_overlay.py'],
                         digest(b'CHROME = "/opt/chrome/chrome"\n'))
        self.assertNotIn(f'{HERMES_ROOT}/bridge.py', json.loads((self.work / 'output/desktop.squashfs').read_text()))
        self.assertNotIn('bridge.py', manifest['hermes_guest_files'])
        self.assertIsNone(changed[f'{HERMES_ROOT}/bridge.py']['after'])
        target = 'etc/opt/chrome/policies/managed/agent-platform.json'
        tree = json.loads((self.work / 'output/desktop.squashfs').read_text())
        self.assertEqual(tree[target], ['{"EncryptedClientHelloEnabled": false}\n', 0o644])
        self.assertIsNone(changed[target]['before'])
        self.assertEqual((self.work / 'build/root/etc/opt/chrome/policies/managed').stat().st_mode & 0o777, 0o755)

    def test_a_different_base_image_is_refused_before_unpacking(self):
        self.write_repository({'bridge.py': 'bridge v2\n'})
        with self.assertRaisesRegex(DerivationError, 'pinned base image'):
            derive(self.base, '0' * 64, self.work / 'build', self.work / 'output',
                   'hermes_fix', ['guest/hermes/bridge.py'], repository=self.repository)
        self.assertFalse((self.work / 'build').exists())
        # A tree without a browser guest overlay has the Chromium of the open build, which only a full
        # build changes, so a browser refresh refuses before it reads the package.
        with patch('scripts.package_guest_overlays.browser', return_value=None), \
                self.assertRaisesRegex(DerivationError, 'no browser guest overlay'):
            replace_browser(self.work, self.work / 'package.deb', '0' * 64, '1.0.0.0', self.work / 'build',
                            self.repository)
        with self.assertRaisesRegex(DerivationError, 'Name the browser package'):
            replace_browser(self.work, None, '0' * 64, '1.0.0.0', self.work / 'build', self.repository)

    def test_an_absent_change_is_refused_unless_allowed_or_pruned(self):
        with self.assertRaisesRegex(DerivationError, 'Expected guest change is absent'):
            self.derive(['guest/hermes/bridge.py'])
        _manifest, changed = derive(
            self.base, self.base_sha, self.work / 'build2', self.work / 'output2', 'hermes_fix',
            ['guest/hermes/bridge.py'], repository=self.repository, allow_unchanged=True)
        self.assertEqual(changed[f'{HERMES_ROOT}/bridge.py']['before'],
                         changed[f'{HERMES_ROOT}/bridge.py']['after'])
        with self.assertRaisesRegex(DerivationError, 'exactly once'):
            self.derive([])
        manifest, changed = derive(
            self.base, self.base_sha, self.work / 'build3', self.work / 'output3', 'slim', [],
            repository=self.repository, pruned=True)
        tree = json.loads((self.work / 'output3/desktop.squashfs').read_text())
        self.assertEqual(changed, {})
        self.assertEqual(sorted(path for path in tree if not path.startswith(HERMES_ROOT)),
                         ['opt/hermes-agent/run_agent.py', 'usr/share/doc/pkg/copyright',
                          'var/lib/apt/lists/lock'])
        self.assertEqual(manifest['slim_derivation']['pruned_bytes'],
                         {'var/lib/apt/lists': 2, 'opt/hermes-agent/tests': 2,
                          'usr/share/man': 2, 'usr/share/doc': 2})

    def test_a_new_package_comes_from_the_snapshot_and_removes_none(self):
        installed, commands = {'python3:amd64': '3.14'}, []

        def run(command, **_options):
            commands.append(command)
            if 'install' in command:
                installed.update({name: '1' for name in command[command.index('install') + 1:]})
            return SimpleNamespace(stdout=''.join(f'{name}\t{version}\n' for name, version in installed.items()))

        for path in ('etc', 'usr/sbin'):
            (self.work / path).mkdir(parents=True)
        with patch('scripts.derive_desktop_image.shutil.copyfile'):
            _text, after, changed = refresh_packages(
                self.work, '20261223T000000Z', run, packages=['python3-openpyxl'])
        install = next(command for command in commands if 'install' in command)
        self.assertEqual(install[install.index('--snapshot') + 1], '20261223T000000Z')
        self.assertIn('--no-remove', install)
        self.assertEqual(changed, {'python3-openpyxl': [None, '1']})
        self.assertIn('python3-openpyxl', after)
        for names in (['python3'], ['vim', 'vim'], ['--allow-downgrades']):
            with self.subTest(names=names), self.assertRaisesRegex(DerivationError, 'new package exactly once'):
                refresh_packages(self.work, '20261223T000000Z', run, packages=names)
        with self.assertRaisesRegex(DerivationError, 'needs --snapshot'):
            self.derive(['guest/hermes/bridge.py'], packages=['vim'])

    def test_unnamed_drift_in_a_touched_family_is_refused_unless_allowed(self):
        self.write_repository({'bridge.py': 'bridge v2\n', 'protocol.py': 'protocol v2\n'})
        with self.assertRaisesRegex(DerivationError, 'guest/hermes/protocol.py'):
            self.derive(['guest/hermes/bridge.py'])
        _manifest, changed = self.derive(['guest/hermes/bridge.py'], allow_drift=True)
        self.assertEqual(list(changed), [f'{HERMES_ROOT}/bridge.py'])
        # The pin check of CI names each file that was changed or added since the image build.
        with patch('scripts.derive_desktop_image.family_sources', lambda family, _repository: [
                f'guest/hermes/{name}' for name in ('added.py', 'bridge.py', 'protocol.py', 'start.sh') if family == 'hermes']):
            (self.repository / 'guest/hermes/added.py').write_text('added\n')
            held = guest_files(self.repository, self.manifest)
            self.assertEqual(outdated(held, guest_files(self.repository)),
                             ['guest/hermes/added.py', 'guest/hermes/bridge.py', 'guest/hermes/protocol.py'])
            self.assertEqual(outdated(held, held), [])

    def test_a_base_file_that_conflicts_with_its_manifest_is_refused(self):
        self.write_repository({'bridge.py': 'bridge v2\n'})
        self.manifest['hermes_guest_files']['bridge.py'] = digest(b'other')
        (self.base / 'manifest.json').write_text(json.dumps(self.manifest))
        with self.assertRaisesRegex(DerivationError, 'conflicts with the manifest'):
            self.derive(['guest/hermes/bridge.py'])
        self.assertFalse((self.work / 'output' / 'manifest.json').exists())

    def test_only_installed_guest_paths_are_accepted(self):
        for path in ('manage.py', 'guest/hermes/../../manage.py', '/guest/hermes/bridge.py',
                     'guest/hermes/hermes-worker.service', 'guest/desktop/test.txt'):
            with self.subTest(path=path), self.assertRaises(DerivationError):
                locate(path)
        self.assertEqual(locate('guest/desktop/labwc/rc.xml').target, 'opt/desktop/labwc/rc.xml')


    def test_runtime_builder_keeps_its_command_line_and_requires_root(self):
        argv = ['build', '--base', str(self.base), '--base-sha', self.base_sha, '--build', str(self.work / 'build'),
                '--output', str(self.work / 'output'), '--inputs', str(self.work), '--name', 'runtime']
        with patch('sys.argv', argv), patch.object(os, 'geteuid', return_value=1000), patch('sys.stderr') as stderr, \
                self.assertRaises(SystemExit):
            build_desktop_hermes_runtime_image.main()
        self.assertIn('Root is required', ''.join(call.args[0] for call in stderr.write.call_args_list))
        self.assertFalse((self.work / 'build').exists())


# --- Merged from scripts/test_desktop_bytecode_image.py ---

class BytecodeInputTests(TestCase):
    def test_wrong_image_or_kernel_is_refused_before_unpack(self):
        with TemporaryDirectory() as root:
            root = Path(root)
            base = root / 'base'
            base.mkdir()
            (base / 'desktop.squashfs').write_bytes(b'pinned image')
            (base / KERNEL).write_bytes(b'pinned kernel')
            image = hashlib.sha256(b'pinned image').hexdigest()
            kernel = hashlib.sha256(b'pinned kernel').hexdigest()
            (base / 'manifest.json').write_text(json.dumps(dict(root_sha256=image,kernel_sha256=kernel)))
            for requested, changed_kernel in (('0'*64, False), (image, True)):
                if changed_kernel: (base / KERNEL).write_bytes(b'corrupt')
                with self.assertRaises(ValueError): build(base, requested, root/'work', root/'output')
                self.assertFalse((root/'work').exists())
                self.assertFalse((root/'output').exists())
