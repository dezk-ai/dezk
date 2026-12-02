"""Opt-in native resource proof on disposable images in a private mount namespace.

Run with BROWSER_DOWNLOAD_NATIVE=1 under root and unshare --mount.
This proves host-kernel filesystem accounting, not a guest image qualification.
"""
import errno
import fcntl
import struct
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, mock, skipUnless

from guest.browser import downloads
from .browser_download_capacity_contract import DownloadBudget, LAYOUT_REVISION, budget_mapping


@skipUnless(os.environ.get('BROWSER_DOWNLOAD_NATIVE') == '1', 'explicit private native fixture only')
class NativeDownloadCapacityTests(TestCase):
    def setUp(self):
        self.assertEqual(os.geteuid(), 0)
        self.assertNotEqual(os.readlink('/proc/self/ns/mnt'), os.readlink('/proc/1/ns/mnt'))
        self.temporary = TemporaryDirectory(prefix='276-B-native-')
        self.root = Path(self.temporary.name)
        self.image = self.root / 'workspace.ext4'
        self.workspace = self.root / 'workspace'; self.workspace.mkdir()
        self.staging = self.root / 'stage'
        self.loops = []; self.mounts = []
        self.addCleanup(self.cleanup_fixture)
        with self.image.open('wb') as stream:
            stream.truncate(128 * 1024**2)
        self.command('/usr/sbin/mke2fs', '-q', '-t', 'ext4', '-F', str(self.image))
        self.attach_outer(self.image)
        (self.workspace / 'home').mkdir()
        self.source = self.workspace / 'home/Downloads'; self.source.mkdir()
        (self.source / 'complete').write_bytes(b'complete')
        (self.source / 'partial.crdownload').write_bytes(b'partial')
        self.budget = DownloadBudget(1, 128 * 1024**2, 32 * 1024**2, 8 * 1024**2, LAYOUT_REVISION)

    @staticmethod
    def command(*command):
        return subprocess.check_output(command, stderr=subprocess.STDOUT, text=True).strip()

    def attach_outer(self, image):
        loop = self.command('/usr/sbin/losetup', '--find', '--show', str(image))
        self.loops.append(loop)
        self.command('/usr/bin/mount', loop, str(self.workspace))
        self.mounts.append(self.workspace)
        self.storage = downloads.LinuxStorage(self.workspace, None, self.staging, Path(loop))

    def cleanup_fixture(self):
        for target in (self.source, self.staging, self.workspace):
            if os.path.ismount(target):
                self.command('/usr/bin/umount', str(target))
        for loop in self.loops:
            self.command('/usr/sbin/losetup', '-d', loop)
        self.temporary.cleanup()

    def prepare(self):
        result = downloads.prepare(self.storage, self.budget)
        self.assertEqual(set(result), {'outcome', 'disk_identity', 'budget_digest', 'layout_revision'})
        self.assertEqual(result['outcome'], 'ready')
        return result

    def test_byte_and_inode_exhaustion_preserve_profile_and_restart_restore(self):
        result = self.prepare()
        image_blocks = self.storage.image.stat().st_blocks
        protected_free = os.statvfs(self.workspace).f_bfree
        record = downloads.private_read(self.storage.folder / 'record.json')
        alias = self.root / 'alias'; alias.mkdir()
        self.command('/usr/bin/mount', '--bind', str(self.source), str(alias))
        try:
            status = self.root / 'status'
            status.write_text(json.dumps({'result': result, 'layout': {'desktop': True,
                'budget': budget_mapping(self.budget), 'device': self.source.stat().st_dev,
                'byte_capacity': self.budget.downloads_allocation_bytes, 'inode_capacity': record['inode_capacity']}}))
            self.assertEqual(downloads.verify_before_chrome(status, self.source, alias), result)
            self.assertEqual(alias.stat().st_dev, self.source.stat().st_dev)
            with self.assertRaises(OSError) as caught:
                with (self.source / 'unknown-length.crdownload').open('wb', buffering=0) as stream:
                    for _ in range(128):
                        stream.write(b'x' * 1024**2)
            self.assertEqual(caught.exception.errno, errno.ENOSPC)
            downloads.verify_allocation(self.storage.image, self.budget.downloads_allocation_bytes)
            self.assertEqual(self.storage.image.stat().st_blocks, image_blocks)
            self.assertEqual(os.statvfs(self.workspace).f_bfree, protected_free)
            (self.workspace / 'home/profile-sentinel').write_bytes(b'profile remains writable')
            (self.source / 'unknown-length.crdownload').unlink()
            protected_free = os.statvfs(self.workspace).f_bfree
            for index in range(8192):
                try:
                    (self.source / f'inode-{index}').touch()
                except OSError as exc:
                    self.assertEqual(exc.errno, errno.ENOSPC)
                    break
            else:
                self.fail('inode allocation is not bounded')
            downloads.verify_allocation(self.storage.image, self.budget.downloads_allocation_bytes)
            self.assertEqual(self.storage.image.stat().st_blocks, image_blocks)
            self.assertEqual(os.statvfs(self.workspace).f_bfree, protected_free)
            fd = os.open(self.source, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with self.assertRaises(OSError) as trim:
                    fcntl.ioctl(fd, 0xC0185879, struct.pack('=QQQ', 0, 2**64 - 1, 0))
                self.assertIn(trim.exception.errno, (errno.EOPNOTSUPP, errno.ENOTTY))
            finally:
                os.close(fd)
            self.assertEqual(self.storage.image.stat().st_blocks, image_blocks)
            (self.workspace / 'home/inode-sentinel').write_bytes(b'protected inodes remain')
        finally:
            self.command('/usr/bin/umount', str(alias))
        self.command('/usr/bin/umount', str(self.source))
        with self.assertRaises(downloads.Refused):
            downloads.verify_before_chrome(status, self.source, alias)
        # Whole-disk copy models the existing stopped snapshot coverage.
        self.command('/usr/bin/umount', str(self.workspace))
        self.command('/usr/sbin/losetup', '-d', self.loops.pop())
        restored = self.root / 'restored.ext4'; shutil.copyfile(self.image, restored)
        self.attach_outer(restored)
        repeated = self.prepare()
        self.assertEqual(repeated, result)
        self.assertEqual((self.source / 'complete').read_bytes(), b'complete')
        self.assertEqual((self.source / 'partial.crdownload').read_bytes(), b'partial')
        self.assertEqual((self.storage.folder / 'original/complete').read_bytes(), b'complete')
        self.assertEqual(restored.stat().st_size, self.budget.workspace_disk_bytes)
        # 2026-11-26: the host grows a stopped disk offline (ADR 0139). B keeps its allocation
        # and budget on the grown disk; before, each later start refused Chrome as an ambiguous layout.
        self.command('/usr/bin/umount', str(self.source))
        self.command('/usr/bin/umount', str(self.workspace))
        self.command('/usr/sbin/losetup', '-d', self.loops.pop())
        os.truncate(restored, 2 * self.budget.workspace_disk_bytes)
        self.command('/usr/sbin/e2fsck', '-f', '-p', str(restored))
        self.command('/usr/sbin/resize2fs', str(restored))
        self.attach_outer(restored)
        grown = DownloadBudget(1, 2 * self.budget.workspace_disk_bytes, 2 * self.budget.downloads_allocation_bytes,
                               self.budget.minimum_protected_free_bytes, LAYOUT_REVISION)
        self.assertEqual(downloads.prepare(self.storage, grown), result)
        self.assertEqual((self.source / 'complete').read_bytes(), b'complete')

    def test_candidate_copy_failure_retains_original_and_exact_retry(self):
        with mock.patch.object(downloads, 'copy_verified', side_effect=OSError(errno.ENOSPC, 'fixture')):
            with self.assertRaises(OSError):
                downloads.prepare(self.storage, self.budget)
        self.assertEqual((self.source / 'complete').read_bytes(), b'complete')
        self.assertFalse(os.path.ismount(self.source))
        self.assertEqual(downloads.private_read(self.storage.folder / 'record.json')['phase'], 'copying')
        self.prepare()
        self.assertEqual((self.source / 'partial.crdownload').read_bytes(), b'partial')

    def test_rename_flush_failure_retries_flush_before_ready(self):
        real_sync = downloads.sync_dir
        failed = False
        def fail_after_rename(path):
            nonlocal failed
            if path == self.source.parent and not self.source.exists() and not failed:
                failed = True
                raise OSError(errno.EIO, 'fixture')
            real_sync(path)
        with mock.patch.object(downloads, 'sync_dir', side_effect=fail_after_rename):
            with self.assertRaises(OSError):
                downloads.prepare(self.storage, self.budget)
        self.assertTrue(failed)
        self.assertFalse(self.source.exists())
        events = []
        real_write = downloads.write_record
        with mock.patch.object(downloads, 'sync_dir', side_effect=lambda path: (events.append(('flush', path)), real_sync(path))[1]), \
                mock.patch.object(downloads, 'write_record', side_effect=lambda folder, record: (events.append(('record', record['phase'])), real_write(folder, record))[1]):
            self.prepare()
        ready = events.index(('record', 'ready'))
        self.assertLess(events.index(('flush', self.source.parent)), ready)
        self.assertLess(events.index(('flush', self.storage.folder)), ready)

    def test_zeroout_cannot_unmap_fixed_backing(self):
        self.storage.folder.mkdir(mode=0o700)
        self.storage.allocate(self.budget)
        self.storage.format(self.budget, 'ecb0f540-c176-4e29-9b23-6b8ca80fa847')
        # Host memory: the rewrite leaves no part of the image in the page cache, which the microVM's host
        # would otherwise hold for the computer's life.
        resident = int(self.command('/usr/bin/fincore', '--bytes', '--noheadings', '--raw', '--output', 'RES',
                                    str(self.storage.image)))
        self.assertLess(resident, 1024 * 1024)
        before = self.storage.image.stat().st_blocks
        free = os.statvfs(self.workspace).f_bfree
        loop = self.command('/usr/sbin/losetup', '--find', '--show', str(self.storage.image))
        try:
            downloads.disable_loop_discard(loop)
            descriptor = os.open(loop, os.O_RDWR)
            try:
                # This unpublished disposable candidate will never be mounted.
                # BLKZEROOUT falls back to ordinary zero writes when unsupported.
                fcntl.ioctl(descriptor, 0x127F, struct.pack('=QQ', 0, 1024 * 1024))
            finally:
                os.close(descriptor)
            downloads.verify_allocation(self.storage.image, self.budget.downloads_allocation_bytes)
            self.assertEqual(self.storage.image.stat().st_blocks, before)
            self.assertEqual(os.statvfs(self.workspace).f_bfree, free)
        finally:
            self.command('/usr/sbin/losetup', '-d', loop)

    @skipUnless(os.environ.get('BROWSER_DOWNLOAD_CHROME'), 'explicit pinned Chrome fixture path only')
    def test_pinned_chrome_concurrent_unknown_length_enospc_without_fallback(self):
        from contextlib import ExitStack, closing
        import http.server
        import sqlite3
        import threading
        import time
        from types import SimpleNamespace
        from testing import browser_chrome_test_support as support

        self.prepare()
        image_blocks = self.storage.image.stat().st_blocks
        policy_root = self.root / 'policy'; policy_root.mkdir()
        repository = Path(__file__).resolve().parents[1]
        policy = json.loads((repository / 'guest/browser/chrome-policy.json').read_text())
        # Only the fixed fixture target is remapped. No CDP download directory,
        # production policy value or member permission is overridden.
        policy['DownloadDirectory'] = str(self.source)
        for name in ('chrome', 'chrome_for_testing', 'chromium'):
            folder = policy_root / name / 'policies/managed'; folder.mkdir(parents=True)
            (folder / 'agent-platform.json').write_text(json.dumps(policy))
        self.command('/usr/bin/mount', '--bind', str(policy_root), '/etc/opt')
        barrier = threading.Barrier(2); requests = []; events = []
        markers = {name: ('CAP276_' + name.upper().replace('-', '_') + '_PAYLOAD').encode().ljust(32, b'=')
                   for name in ('stream-one', 'stream-two')}
        class Download(http.server.BaseHTTPRequestHandler):
            def do_GET(handler):
                requests.append(handler.path)
                if handler.path == '/favicon.ico':
                    handler.send_response(204); handler.end_headers(); return
                if handler.path == '/index':
                    handler.send_response(200); handler.send_header('Content-Type', 'text/html')
                    handler.end_headers(); handler.wfile.write(b'<html>Owned fixture</html>'); return
                body = b'finite-complete' if handler.path == '/small' else None
                handler.send_response(200); handler.send_header('Content-Type', 'application/octet-stream')
                filename = 'small.bin' if body else handler.path[1:] + '.bin'
                handler.send_header('Content-Disposition', 'attachment; filename="' + filename + '"')
                if body:
                    handler.send_header('Content-Length', str(len(body)))
                handler.send_header('Cache-Control', 'no-store')
                handler.send_header('Connection', 'close'); handler.end_headers()
                try:
                    if body:
                        handler.wfile.write(body)
                    else:
                        marker = markers[handler.path[1:]]
                        chunk = marker * (1024**2 // len(marker))
                        handler.wfile.write(chunk[:65536])
                        barrier.wait(timeout=10)
                        for _ in range(128):
                            handler.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            def log_message(handler, *arguments):
                pass
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Download)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        profile = self.workspace / 'home/pinned-chrome-fixture'; profile.mkdir()
        original_spawn = support.subprocess.Popen
        original_loads = json.loads
        original_cdp = support.ChromePipe.cdp.__func__
        def capture(message, *arguments, **keywords):
            value = original_loads(message, *arguments, **keywords)
            if isinstance(value, dict) and value.get('method', '').startswith('Browser.download'):
                events.append(value)
            return value
        def recorded(cls, *arguments, **keywords):
            with mock.patch.object(support.json, 'loads', side_effect=capture):
                return original_cdp(cls, *arguments, **keywords)
        def spawn(command, **keywords):
            # Root-only host-kernel fixture. This is not sandbox qualification.
            flags = ['--no-sandbox', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']
            trace = ['/usr/bin/strace', '-f', '-qq', '-s', '96', '-yy', '-e',
                     'trace=write,pwrite64,writev,pwritev,pwritev2,fallocate', '-o', str(self.root / 'chrome.trace')]
            runtime = self.root / 'chrome-runtime'; runtime.mkdir(exist_ok=True)
            keywords['env'] = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8',
                               'HOME': str(self.workspace / 'home'), 'TMPDIR': str(runtime),
                               'XDG_CACHE_HOME': str(profile / '.cache'),
                               'XDG_CONFIG_HOME': str(profile / '.config')}
            return original_spawn([*trace, *command, *flags], **keywords)
        chrome = support.ChromePipe
        try:
            with ExitStack() as stack:
                stack.enter_context(mock.patch.object(chrome, 'cdp', classmethod(recorded)))
                stack.enter_context(mock.patch.object(support, 'CHROME_FOR_TESTS', os.environ['BROWSER_DOWNLOAD_CHROME']))
                stack.enter_context(mock.patch.object(support, 'TemporaryDirectory',
                    return_value=SimpleNamespace(name=str(profile), cleanup=lambda: None)))
                stack.enter_context(mock.patch.object(support.subprocess, 'Popen', side_effect=spawn))
                try:
                    chrome.start_chrome()
                except StopIteration:
                    target = chrome.cdp('Target.createTarget', {'url': 'about:blank'})['targetId']
                    chrome.session = chrome.cdp('Target.attachToTarget', {'targetId': target, 'flatten': True})['sessionId']
                self.assertEqual(chrome.cdp('Browser.getVersion')['product'], 'Chrome/152.0.7977.82')
                chrome.cdp('Browser.setDownloadBehavior', {'behavior': 'default', 'eventsEnabled': True})
                origin = f'http://127.0.0.1:{server.server_port}'
                chrome.cdp('Page.navigate', {'url': origin + '/index'}, session=True)
                for name in ('small', 'stream-one', 'stream-two'):
                    chrome.cdp('Runtime.evaluate', {'expression': f'location.href={origin + "/" + name!r}',
                                                    'userGesture': True}, session=True)
                    time.sleep(.3)
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    chrome.cdp('Target.getTargets')
                    begins = {e['params']['guid']: e['params']['suggestedFilename']
                              for e in events if e['method'].endswith('WillBegin')}
                    final = {e['params']['guid']: e['params']['state']
                             for e in events if e['method'].endswith('Progress')}
                    streams = [key for key, name in begins.items() if name.startswith('stream-')]
                    small = [key for key, name in begins.items() if name == 'small.bin']
                    if (len(streams) == 2 and all(final.get(key) == 'canceled' for key in streams)
                            and len(small) == 1 and final.get(small[0]) == 'completed'):
                        break
                    time.sleep(.1)
                self.assertEqual(len(streams), 2)
                self.assertTrue(all(final.get(key) == 'canceled' for key in streams), final)
                for key in streams:
                    self.assertTrue(any(e['params'].get('guid') == key and e['params'].get('receivedBytes', 0) > 0
                                        and e['params'].get('totalBytes') == 0 for e in events))
                # The terminal cancellation must precede this deliberate close.
                chrome.cdp('Browser.close'); chrome.chrome.wait(timeout=10); chrome.stop_chrome()
            with closing(sqlite3.connect(f'file:{profile / "Default/History"}?mode=ro', uri=True)) as database:
                rows = database.execute('SELECT target_path,state FROM downloads').fetchall()
            self.assertIn((str(self.source / 'small.bin'), 1), rows)
            self.assertFalse(any('stream-' in path and state == 1 for path, state in rows))
            pending = {}; failures = []; payload_writes = []
            for line in (self.root / 'chrome.trace').read_text().splitlines():
                if any(marker.decode() in line for marker in markers.values()) and '<' in line:
                    destination = line.split('<', 1)[1].split('>', 1)[0]
                    # Pipes and sockets carry data between Chrome processes.
                    # A regular-file write must stay in the bounded target.
                    if destination.startswith('/') and not destination.startswith('/memfd:'):
                        payload_writes.append(destination)
                        self.assertTrue(destination.startswith(str(self.source) + '/'), line)
                pid = line.split(None, 1)[0]
                if 'pwrite64(' in line and '<unfinished ...>' in line:
                    pending[pid] = line
                started = pending.pop(pid, '') if '<... pwrite64 resumed>' in line else ''
                if 'ENOSPC' in line and ('pwrite64(' in line or '<... pwrite64 resumed>' in line):
                    joined = started + line
                    if str(self.source) in joined:
                        failures.append(joined)
            self.assertTrue(payload_writes, 'trace did not observe stream payload writes')
            failed_paths = {line.split('<', 1)[1].split('>', 1)[0] for line in failures}
            self.assertGreaterEqual(len(failed_paths), 2, failures)
            self.assertEqual(sorted(path for path in requests if path not in ('/index', '/favicon.ico')),
                             ['/small', '/stream-one', '/stream-two'])
            self.assertEqual((self.source / 'partial.crdownload').read_bytes(), b'partial')
            self.assertEqual((self.source / 'complete').read_bytes(), b'complete')
            self.assertEqual((self.source / 'small.bin').read_bytes(), b'finite-complete')
            # Chrome's normal profile/cache writes are outside this control.
            # A payload artifact or managed partial at another target is not.
            payloads = {'small.bin', 'stream-one.bin', 'stream-two.bin'}
            for path in self.root.rglob('*'):
                if path == self.storage.folder / 'original/partial.crdownload':
                    self.assertEqual(path.read_bytes(), b'partial')
                    continue
                if path.name in payloads or path.name.startswith('Unconfirmed ') or path.suffix == '.crdownload':
                    if path.is_file():
                        self.assertEqual(path.parent, self.source, str(path))
            # Detect a renamed or deleted-after-write fallback through both
            # the trace above and the retained protected files below.
            for path in self.workspace.rglob('*'):
                if self.source in path.parents or path == self.storage.image or path.is_symlink():
                    continue
                details = path.lstat()
                if not stat.S_ISREG(details.st_mode):
                    continue
                descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(descriptor, 'rb') as stream:
                    overlap = b''
                    while block := stream.read(1024 * 1024):
                        body = overlap + block
                        self.assertFalse(any(marker in body for marker in markers.values()), str(path))
                        overlap = body[-31:]
            self.assertEqual(self.storage.image.stat().st_blocks, image_blocks)
            downloads.verify_allocation(self.storage.image, self.budget.downloads_allocation_bytes)
            (self.workspace / 'home/chrome-profile-sentinel').write_bytes(b'protected')
        finally:
            chrome.stop_chrome()
            server.shutdown(); server.server_close()
            self.command('/usr/bin/umount', '/etc/opt')

    def test_oversize_legacy_refuses_without_moving_or_truncating(self):
        oversized = self.source / 'large.crdownload'
        with oversized.open('wb') as stream:
            stream.write(b'preserved')
            stream.truncate(self.budget.downloads_allocation_bytes + 1)
        before = downloads.identity(oversized)
        with self.assertRaisesRegex(downloads.Refused, 'existing-downloads-exceed-budget'):
            downloads.prepare(self.storage, self.budget)
        self.assertEqual(downloads.identity(oversized), before)
        with oversized.open('rb') as stream:
            self.assertEqual(stream.read(9), b'preserved')
        self.assertFalse(self.storage.image.exists())
        self.assertFalse((self.storage.folder / 'original').exists())
        self.assertFalse(os.path.ismount(self.source))
        self.assertEqual((self.source / 'partial.crdownload').read_bytes(), b'partial')

    def test_changed_disk_budget_refuses_before_layout_write(self):
        bad = DownloadBudget(1, self.budget.workspace_disk_bytes + 4096,
                             self.budget.downloads_allocation_bytes,
                             self.budget.minimum_protected_free_bytes, LAYOUT_REVISION)
        with self.assertRaisesRegex(downloads.Refused, 'invalid-context'):
            downloads.prepare(self.storage, bad)
        self.assertFalse(self.storage.folder.exists())
        self.assertEqual((self.source / 'complete').read_bytes(), b'complete')
