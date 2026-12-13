"""Presentation layering refuses changed base bytes and unrelated package changes."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import build_desktop_calc_runtime_image as calc
from scripts import build_desktop_pptx_runtime_image as image
from scripts import desktop_snapshot_apt as apt


class PresentationImageTests(TestCase):
    def test_every_apt_source_is_closed_to_the_selected_signed_snapshot(self):
        sources = image.snapshot_sources()
        self.assertIn('URIs: https://snapshot.ubuntu.com/ubuntu/'+image.SNAPSHOT+'\n', sources)
        self.assertIn('Snapshot: disable\n', sources)
        self.assertIn('Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n', sources)
        arguments = image.apt_arguments()
        self.assertIn('Dir::Etc::sourcelist='+image.SOURCES_FILE, arguments)
        self.assertIn('Dir::Etc::sourceparts=-', arguments)
        self.assertNotIn('--snapshot', arguments)
        self.assertFalse(any('Acquire::Snapshots::URI' in value for value in arguments))
        for suffix in ('pkgcache.bin','srcpkgcache.bin','archives'):
            self.assertTrue(any(value.endswith(image.CACHE_DIR+'/'+suffix) for value in arguments))
        valid = 'Get:1 https://snapshot.ubuntu.com/ubuntu/'+image.SNAPSHOT+' noble InRelease'
        self.assertEqual(image.check_download_origins(valid), [valid.split()[1]])
        for log in ('', valid+'\nGet:2 https://archive.ubuntu.com/ubuntu noble-updates InRelease',
                    valid.replace(image.SNAPSHOT, '20260101T000000Z')):
            with self.subTest(log=log), self.assertRaises(ValueError):
                image.check_download_origins(log)
        # The Calc layer of a 26.04 image uses the same closed source for its own release.
        self.assertIn('Suites: resolute resolute-updates resolute-security\n', apt.snapshot_sources(calc.SNAPSHOT, calc.SUITE))
        with self.assertRaises(ValueError):
            apt.snapshot_sources(calc.SNAPSHOT, 'jammy')
        with TemporaryDirectory() as directory:
            base = Path(directory)
            (base/'desktop.squashfs').write_bytes(b'root'); (base/calc.KERNEL).write_bytes(b'kernel')
            digest, kernel = hashlib.sha256(b'root').hexdigest(), hashlib.sha256(b'kernel').hexdigest()
            good = dict(root_sha256=digest, kernel_sha256=kernel, apt_snapshot=calc.SNAPSHOT,
                        packages={'libreoffice-writer': calc.CALC_VERSION})
            with patch.object(calc, 'BASE_SHA', digest), patch.object(calc, 'KERNEL_SHA', kernel):
                (base/'manifest.json').write_text(json.dumps(good))
                self.assertEqual(calc.check_base(base), good)
                for changed in (dict(apt_snapshot='20261002T235100Z'), dict(packages={'libreoffice-writer': '1'})):
                    with self.subTest(changed=changed), self.assertRaises(ValueError):
                        (base/'manifest.json').write_text(json.dumps(good | changed))
                        calc.check_base(base)

    def test_package_layer_keeps_existing_versions_and_requires_impress_draw(self):
        before = {'libreoffice-core': image.IMPRESS_VERSION, 'existing': '1'}
        added = {'libreoffice-impress': image.IMPRESS_VERSION,
                 'libreoffice-draw': image.IMPRESS_VERSION, 'required-library:amd64': '2'}
        self.assertEqual(image.package_delta(before, before | added), added)
        for after in (added, before | added | {'existing': '2'},
                      before | {'libreoffice-impress': image.IMPRESS_VERSION}):
            with self.subTest(after=after), self.assertRaises(ValueError):
                image.package_delta(before, after)

    def test_bad_base_or_kernel_refuses_before_any_unpack_or_output(self):
        with TemporaryDirectory() as directory:
            root = Path(directory);base = root/'base';base.mkdir()
            (base/'desktop.squashfs').write_bytes(b'qualified root')
            (base/image.KERNEL).write_bytes(b'qualified kernel')
            digest = hashlib.sha256(b'qualified root').hexdigest()
            manifest = dict(root_sha256=digest, kernel_sha256=hashlib.sha256(b'qualified kernel').hexdigest())
            (base/'manifest.json').write_text(json.dumps(manifest))
            for mode in ('root', 'kernel', 'kernel-and-manifest'):
                if mode != 'root':(base/image.KERNEL).write_bytes(b'changed kernel')
                if mode == 'kernel-and-manifest':
                    (base/'manifest.json').write_text(json.dumps(manifest | dict(kernel_sha256=hashlib.sha256(b'changed kernel').hexdigest())))
                with patch.object(image, 'BASE_SHA', '0'*64 if mode == 'root' else digest), \
                        patch.object(image, 'KERNEL_SHA', manifest['kernel_sha256']), \
                        patch.object(image.subprocess, 'run') as command, self.assertRaises(ValueError):
                    image.build(base, root/'work', root/'output')
                command.assert_not_called()
                self.assertFalse((root/'work').exists())
                self.assertFalse((root/'output').exists())

    def snapshot_root(self, directory):
        root, work = Path(directory)/'root', Path(directory)/'work'
        for path in ('etc/apt/sources.list.d', 'var/lib/apt/lists', 'tmp'):
            (root/path).mkdir(parents=True, exist_ok=True)
        work.mkdir()
        (root/'etc/resolv.conf').write_text('original resolver')
        (root/'etc/apt/sources.list.d/live.sources').write_text('URIs: https://archive.ubuntu.com/ubuntu')
        (root/'var/lib/apt/lists/inherited').write_text('old index')
        return root, work

    def test_docx_snapshot_steps_keep_inherited_sources_out_and_record_downloaded_bytes(self):
        with TemporaryDirectory() as directory:
            root, work = self.snapshot_root(directory)
            commands = []
            pins = ['libreoffice-writer='+image.IMPRESS_VERSION, 'pandoc=3.1.3+ds-2']
            def command(args, **options):
                commands.append(args)
                if 'dpkg-query' in args:
                    installed = 'existing\t1\n'
                    if any('--no-download' in call for call in commands):
                        installed += 'libreoffice-writer\t'+image.IMPRESS_VERSION+'\npandoc\t3.1.3+ds-2\n'
                    return subprocess.CompletedProcess(args, 0, installed)
                if args[0] == 'dpkg-deb':
                    return subprocess.CompletedProcess(args, 0, 'Package: pandoc\nVersion: 3.1.3+ds-2\n')
                self.assertIn('Dir::Etc::sourceparts=-', args)
                self.assertIn('Dir::Etc::sourcelist='+apt.SOURCES_FILE, args)
                self.assertIn('--no-remove', args)
                self.assertIn('--no-upgrade', args)
                self.assertIn('-i', args)
                if 'update' in args:
                    self.assertFalse((root/'var/lib/apt/lists/inherited').exists())
                    self.assertFalse(list((root/apt.CACHE_DIR.lstrip('/')).rglob('*.deb')))
                    options['stdout'].write('Get:1 https://snapshot.ubuntu.com/ubuntu/'+image.SNAPSHOT+' noble InRelease\n')
                if '--download-only' in args:
                    (root/apt.CACHE_DIR.lstrip('/')/'archives/pandoc.deb').write_bytes(b'signed-archive-bytes')
                if '--no-download' in args:
                    self.assertTrue((work/'package-archives.json').is_file())
                return subprocess.CompletedProcess(args, 0)
            with patch.object(apt.subprocess, 'run', side_effect=command):
                receipt = apt.install_packages(root, work, image.SNAPSHOT, pins)
            phases = [next((value for value in ('update', '--simulate', '--download-only', '--no-download') if value in call), '')
                      for call in commands if 'apt-get' in call]
            self.assertEqual(phases, ['update', '--simulate', '--download-only', '--no-download'])
            self.assertEqual(receipt['package_archives']['pandoc.deb']['sha256'],
                             hashlib.sha256(b'signed-archive-bytes').hexdigest())
            self.assertEqual(receipt, json.loads((work/'apt-receipt.json').read_text()))
            self.assertEqual((root/'etc/resolv.conf').read_text(), 'original resolver')
            self.assertEqual((root/'var/lib/apt/lists/inherited').read_text(), 'old index')
            self.assertEqual((root/'etc/apt/sources.list.d/live.sources').read_text(), 'URIs: https://archive.ubuntu.com/ubuntu')
            self.assertFalse((root/apt.SOURCES_FILE.lstrip('/')).exists())
            self.assertFalse((root/apt.CACHE_DIR.lstrip('/')).exists())

    def test_mixed_or_insecure_origin_and_failed_metadata_stop_before_solver_and_restore_inputs(self):
        valid = 'Get:1 https://snapshot.ubuntu.com/ubuntu/'+image.SNAPSHOT+' noble InRelease\n'
        for output in (valid+'Get:2 https://archive.ubuntu.com/ubuntu noble-updates InRelease\n',
                       valid.replace('https:', 'http:'), valid.replace(image.SNAPSHOT, image.SNAPSHOT+'evil'), None):
            with self.subTest(output=output), TemporaryDirectory() as directory:
                root, work = self.snapshot_root(directory)
                calls = []
                def command(args, *, _calls=calls, _output=output, **options):
                    if 'dpkg-query' in args:
                        return subprocess.CompletedProcess(args, 0, 'existing\t1\n')
                    _calls.append(args)
                    if _output is None:
                        raise subprocess.CalledProcessError(100, args)
                    options['stdout'].write(_output)
                    return subprocess.CompletedProcess(args, 0)
                with patch.object(apt.subprocess, 'run', side_effect=command):
                    with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                        apt.install_packages(root, work, image.SNAPSHOT, ['pandoc=3.1.3+ds-2'])
                self.assertEqual(len(calls), 1)
                self.assertIn('update', calls[0])
                self.assertFalse((work/'apt-receipt.json').exists())
                self.assertEqual((root/'etc/resolv.conf').read_text(), 'original resolver')
                self.assertEqual((root/'var/lib/apt/lists/inherited').read_text(), 'old index')
                self.assertFalse((root/apt.SOURCES_FILE.lstrip('/')).exists())
                self.assertFalse((root/apt.CACHE_DIR.lstrip('/')).exists())

    def test_existing_package_pin_conflict_stops_before_apt_or_input_changes(self):
        with TemporaryDirectory() as directory:
            root, work = self.snapshot_root(directory)
            with patch.object(apt.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'pandoc\told\n')) as command:
                with self.assertRaisesRegex(ValueError, 'conflicts'):
                    apt.install_packages(root, work, image.SNAPSHOT, ['pandoc=3.1.3+ds-2'])
            self.assertEqual(command.call_count, 1)
            self.assertIn('dpkg-query', command.call_args.args[0])
            self.assertEqual((root/'var/lib/apt/lists/inherited').read_text(), 'old index')
            self.assertEqual((root/'etc/resolv.conf').read_text(), 'original resolver')

    def test_docx_manifest_refuses_builder_or_helper_drift_after_input_capture(self):
        script = Path(__file__).with_name('build_desktop_docx_runtime_image.sh').read_text()
        marker = 'python3 - "$base" "$build" "$output" "$project" "$snapshot" <<' + "'PY'\n"
        manifest_code = script.split(marker, 1)[1].split('\nPY', 1)[0]
        names = ('scripts/build_desktop_docx_runtime_image.sh', 'scripts/desktop_snapshot_apt.py')
        for changed in names:
            with self.subTest(changed=changed), TemporaryDirectory() as directory:
                root = Path(directory)
                for name in ('base', 'work', 'output', 'project/scripts'):
                    (root/name).mkdir(parents=True)
                inputs = {}
                for name in names:
                    (root/'project'/name).write_bytes(b'frozen builder input')
                    inputs[name] = hashlib.sha256(b'frozen builder input').hexdigest()
                (root/'work/source-hashes.json').write_text(json.dumps(inputs))
                (root/'project'/changed).write_bytes(b'changed after APT')
                result = subprocess.run([sys.executable, '-c', manifest_code,
                    str(root/'base'), str(root/'work'), str(root/'output'), str(root/'project'), image.SNAPSHOT],
                    text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Build input changed before manifest: '+changed, result.stderr)
                self.assertFalse((root/'output/manifest.json').exists())
