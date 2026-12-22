"""Synthetic stopped-guest filesystem evidence; no live certificate data."""
import importlib.util
import os
import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from testing.browser_home_test_fake import BrowserHomeLayout


SOURCE = Path(__file__).resolve().parents[1] / 'guest/browser/home.py'
spec = importlib.util.spec_from_file_location('browser_home_upgrade', SOURCE)
upgrade = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upgrade)


class BrowserHomeUpgradeTests(TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.layout = BrowserHomeLayout(self.temporary.name)

    def prepare(self, **options):
        upgrade.prepare_home(self.layout.root, uid=os.geteuid(), gid=os.getegid(), **options)

    def test_old_only_both_stores_move_without_changing_profile_or_unrelated_files(self):
        for relative in upgrade.STORES:
            self.layout.store(relative, content=relative.encode())
        (self.layout.root / 'unrelated').write_bytes(b'keep unrelated old HOME file')
        self.prepare(standalone=True)
        for relative in upgrade.STORES:
            self.assertFalse((self.layout.root / relative).exists())
            self.assertEqual((self.layout.home / relative / 'cert9.db').read_bytes(), relative.encode())
        self.assertEqual((self.layout.root / 'unrelated').read_bytes(), b'keep unrelated old HOME file')
        self.assertEqual((self.layout.profile / 'preserved-profile').read_bytes(), b'synthetic profile state')
        self.prepare(standalone=True)
        self.assertTrue((self.layout.root / upgrade.JOURNAL / 'complete').is_file())

    def test_new_only_keeps_active_store_and_has_no_move_record(self):
        for relative in upgrade.STORES:
            self.layout.store(relative, old=False, content=b'new active trust')
        self.prepare()
        for relative in upgrade.STORES:
            self.assertEqual((self.layout.home / relative / 'cert9.db').read_bytes(), b'new active trust')
        self.assertFalse((self.layout.root / upgrade.JOURNAL).exists())

    def test_empty_standalone_home_is_created_and_repeated_start_is_safe(self):
        self.prepare(standalone=True)
        identity = self.layout.home.stat().st_ino
        self.prepare(standalone=True)
        self.assertEqual(self.layout.home.stat().st_ino, identity)
        self.assertEqual(self.layout.home.stat().st_mode & 0o777, 0o700)

    def test_home_file_and_links_are_preserved_without_following_target(self):
        for kind in ('file', 'directory-link', 'dangling-link'):
            with self.subTest(kind=kind), TemporaryDirectory() as temporary:
                layout = BrowserHomeLayout(temporary)
                target = layout.root / 'outside-target'
                if kind == 'file':
                    layout.home.write_bytes(b'original home entry')
                else:
                    if kind == 'directory-link':
                        target.mkdir(); (target / 'unchanged').write_bytes(b'outside bytes')
                    layout.home.symlink_to(target)
                upgrade.prepare_home(layout.root, standalone=True, uid=os.geteuid(), gid=os.getegid())
                archives = list(layout.root.glob('.browser-home-preserved-*/entry'))
                self.assertEqual(len(archives), 1)
                self.assertTrue(layout.home.is_dir())
                self.assertFalse(layout.home.is_symlink())
                if kind == 'file':
                    self.assertEqual(archives[0].read_bytes(), b'original home entry')
                else:
                    self.assertEqual(os.readlink(archives[0]), str(target))
                    if kind == 'directory-link':
                        self.assertEqual((target / 'unchanged').read_bytes(), b'outside bytes')
                    else:
                        self.assertFalse(target.exists())

    def test_desktop_refuses_absent_or_colliding_home_without_archiving(self):
        for exists in (False, True):
            with self.subTest(exists=exists):
                if exists:
                    self.layout.home.write_bytes(b'keep')
                with self.assertRaises(upgrade.BrowserHomeError):
                    self.prepare()
                self.assertEqual(list(self.layout.root.glob('.browser-home-preserved-*')), [])
                if exists:
                    self.assertEqual(self.layout.home.read_bytes(), b'keep')

    def test_same_path_and_cross_path_conflicts_keep_both_identities(self):
        for old_path in upgrade.STORES:
            for new_path in upgrade.STORES:
                with self.subTest(old_path=old_path, new_path=new_path), TemporaryDirectory() as temporary:
                    layout = BrowserHomeLayout(temporary)
                    old = layout.store(old_path, content=b'old identity')
                    new = layout.store(new_path, old=False, content=b'new identity')
                    with self.assertRaisesRegex(upgrade.BrowserHomeError, 'unsafe-layout'):
                        upgrade.prepare_home(layout.root)
                    self.assertEqual((old / 'cert9.db').read_bytes(), b'old identity')
                    self.assertEqual((new / 'cert9.db').read_bytes(), b'new identity')
                    self.assertFalse((layout.root / upgrade.JOURNAL).exists())

    def test_source_symlink_and_parent_symlink_are_not_followed(self):
        for path in ('.pki', '.pki/nssdb'):
            with self.subTest(path=path), TemporaryDirectory() as temporary:
                layout = BrowserHomeLayout(temporary)
                layout.home.mkdir()
                target = layout.root / 'outside'; target.mkdir()
                (target / 'cert9.db').write_bytes(b'outside bytes')
                link = layout.root / path; link.parent.mkdir(exist_ok=True); link.symlink_to(target)
                with self.assertRaises(upgrade.BrowserHomeError):
                    upgrade.prepare_home(layout.root)
                self.assertTrue(link.is_symlink())
                self.assertEqual((target / 'cert9.db').read_bytes(), b'outside bytes')
                self.assertFalse((layout.root / upgrade.JOURNAL).exists())

    def test_new_parent_symlink_keeps_old_store_and_link_target(self):
        old = self.layout.store('.pki/nssdb')
        self.layout.home.mkdir()
        target = self.layout.root / 'outside'; target.mkdir()
        (target / 'unchanged').write_bytes(b'outside')
        (self.layout.home / '.pki').symlink_to(target)
        with self.assertRaises(upgrade.BrowserHomeError):
            self.prepare()
        self.assertTrue(old.is_dir())
        self.assertEqual(list(target.iterdir()), [target / 'unchanged'])

    def test_interrupted_moves_resume_using_exact_directory_identity(self):
        def check(stop_after):
            with self.subTest(stop_after=stop_after), TemporaryDirectory() as temporary:
                layout = BrowserHomeLayout(temporary)
                for relative in upgrade.STORES:
                    layout.store(relative, content=relative.encode())
                rename = upgrade._rename
                moves = 0
                def interrupted(*args, **kwargs):
                    nonlocal moves
                    if moves == stop_after:
                        raise OSError('synthetic interrupted rename')
                    moves += 1
                    return rename(*args, **kwargs)
                if stop_after < 2:
                    with mock.patch.object(upgrade, '_rename', side_effect=interrupted):
                        with self.assertRaises(upgrade.BrowserHomeError):
                            upgrade.prepare_home(layout.root, standalone=True)
                else:
                    write = upgrade._write_private
                    def before_complete(parent, name, value):
                        if name == 'complete':
                            raise OSError('synthetic interrupted completion')
                        return write(parent, name, value)
                    with mock.patch.object(upgrade, '_write_private', side_effect=before_complete):
                        with self.assertRaises(upgrade.BrowserHomeError):
                            upgrade.prepare_home(layout.root, standalone=True)
                upgrade.prepare_home(layout.root, standalone=True)
                for relative in upgrade.STORES:
                    self.assertEqual((layout.home / relative / 'cert9.db').read_bytes(), relative.encode())
                self.assertTrue((layout.root / upgrade.JOURNAL / 'complete').is_file())

        for stop_after in (0, 1, 2):
            check(stop_after)

    def test_changed_recorded_source_and_unrecorded_store_refuse_resume(self):
        old = self.layout.store('.pki/nssdb')
        with mock.patch.object(upgrade, '_rename', side_effect=OSError('stop')):
            with self.assertRaises(upgrade.BrowserHomeError):
                self.prepare(standalone=True)
        old.rename(old.with_name('preserved-original'))
        old.mkdir(); (old / 'cert9.db').write_bytes(b'new occupant')
        with self.assertRaises(upgrade.BrowserHomeError):
            self.prepare(standalone=True)
        self.assertEqual((old / 'cert9.db').read_bytes(), b'new occupant')
        self.assertTrue(old.with_name('preserved-original').is_dir())

    def test_unrecorded_cross_path_store_refuses_resume(self):
        self.layout.store('.pki/nssdb')
        with mock.patch.object(upgrade, '_rename', side_effect=OSError('stop')):
            with self.assertRaises(upgrade.BrowserHomeError):
                self.prepare(standalone=True)
        new = self.layout.store('.local/share/pki/nssdb', old=False, content=b'new identity')
        with self.assertRaises(upgrade.BrowserHomeError):
            self.prepare(standalone=True)
        self.assertEqual((new / 'cert9.db').read_bytes(), b'new identity')

    def test_bad_record_or_link_is_refused_without_moving_store(self):
        old = self.layout.store('.pki/nssdb')
        self.layout.home.mkdir()
        journal = self.layout.root / upgrade.JOURNAL; journal.mkdir(mode=0o700)
        plan = journal / 'plan.json'; plan.write_text('{'); plan.chmod(0o600)
        with self.assertRaises(upgrade.BrowserHomeError):
            self.prepare()
        self.assertTrue(old.is_dir())
        plan.unlink()
        target = self.layout.root / 'outside-record'; target.write_bytes(b'unchanged')
        plan.symlink_to(target)
        with self.assertRaises(upgrade.BrowserHomeError):
            self.prepare()
        self.assertEqual(target.read_bytes(), b'unchanged')

    def test_existing_archive_name_is_not_overwritten(self):
        self.layout.home.write_bytes(b'home bytes')
        previous = self.layout.root / '.browser-home-preserved-first'
        previous.mkdir(); (previous / 'entry').write_bytes(b'previous archive')
        with mock.patch.object(upgrade.secrets, 'token_hex', side_effect=['first', 'second']):
            self.prepare(standalone=True)
        self.assertEqual((previous / 'entry').read_bytes(), b'previous archive')
        self.assertEqual((self.layout.root / '.browser-home-preserved-second/entry').read_bytes(), b'home bytes')

    def test_interrupted_home_archive_is_preserved_on_repeat(self):
        self.layout.home.symlink_to('absent-target')
        original = upgrade._directory
        def before_new_home(parent, name, **options):
            if name == 'home' and options.get('create'):
                raise OSError('synthetic stop after home archive')
            return original(parent, name, **options)
        with mock.patch.object(upgrade, '_directory', side_effect=before_new_home):
            with self.assertRaises(upgrade.BrowserHomeError):
                self.prepare(standalone=True)
        self.prepare(standalone=True)
        archives = list(self.layout.root.glob('.browser-home-preserved-*/entry'))
        self.assertEqual(len(archives), 1)
        self.assertEqual(os.readlink(archives[0]), 'absent-target')
        self.assertTrue(self.layout.home.is_dir())

    def test_both_launchers_require_successful_real_preparation_before_launch(self):
        repository = SOURCE.parents[2]
        for desktop in (False, True):
            for conflict in (False, True):
                with self.subTest(desktop=desktop, conflict=conflict), TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    disk = root / 'disk'; disk.mkdir()
                    layout = BrowserHomeLayout(disk)
                    layout.home.mkdir()
                    old = layout.store('.pki/nssdb', content=b'old identity')
                    if conflict:
                        new = layout.store('.local/share/pki/nssdb', old=False, content=b'new identity')
                    trace = root / 'trace'
                    stub = root / 'stub'
                    stub.write_text(f'#!{sys.executable}\nimport os,sys\n'
                                    'with open(os.environ["TRACE"], "a") as stream: '
                                    'stream.write(os.path.basename(sys.argv[0])+"\\n")\n')
                    stub.chmod(0o755)
                    for name in ('mkdir', 'mount', 'chown', 'chmod', 'ip', 'setpriv', 'install', 'mknod', 'systemd-run'):
                        (root / name).symlink_to(stub)
                    wrapper = root / 'prepare.py'
                    wrapper.write_text('import runpy\n'
                        + f'runpy.run_path({str(SOURCE)!r})["prepare_home"]({str(disk)!r}, standalone={not desktop!r}, uid={os.geteuid()}, gid={os.getegid()})\n')
                    script = (repository / ('guest/desktop/start.sh' if desktop else 'guest/browser/start.sh')).read_text()
                    call = '/usr/bin/python3 /opt/browser-home.py' + ('' if desktop else ' --standalone')
                    script = script.replace(call, shlex.quote(sys.executable) + ' ' + shlex.quote(str(wrapper)))
                    script = script.replace('/run/browser-resolv.conf', str(root / 'resolv'))
                    script = script.replace('/run/desktop-resolv.conf', str(root / 'resolv'))
                    script = script.replace('/proc/sys/vm/overcommit_memory', str(root / 'overcommit'))
                    script = script.replace('/usr/bin/mountpoint -q /run/workspace', 'true')
                    script = script.replace('test -d /run/workspace/home -a -d /run/workspace/profile', 'true')
                    script = script.replace('/usr/bin/python3 /opt/desktop/boot_mode.py', 'printf desktop')
                    # The absolute path passes the stubs: a run as root would make the timer on the test machine.
                    script = script.replace('/usr/bin/systemd-run', 'systemd-run')
                    result = subprocess.run(['/bin/sh', '-c', script], capture_output=True, text=True,
                                            env={**os.environ, 'PATH': str(root), 'TRACE': str(trace)}, timeout=30)
                    events = trace.read_text().splitlines() if trace.exists() else []
                    if conflict:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertNotIn('setpriv', events)
                        self.assertEqual((old / 'cert9.db').read_bytes(), b'old identity')
                        self.assertEqual((new / 'cert9.db').read_bytes(), b'new identity')
                    else:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(events.count('setpriv'), 1)
                        self.assertEqual(events.count('systemd-run'), int(desktop))
                        self.assertEqual((layout.home / '.pki/nssdb/cert9.db').read_bytes(), b'old identity')

    def test_target_created_after_preflight_is_never_overwritten(self):
        old = self.layout.store('.pki/nssdb', content=b'old identity')
        rename = upgrade._rename
        def concurrent_target(source, name, target, destination):
            os.mkdir(destination, dir_fd=target)
            return rename(source, name, target, destination)
        with mock.patch.object(upgrade, '_rename', side_effect=concurrent_target):
            with self.assertRaises(upgrade.BrowserHomeError):
                self.prepare(standalone=True)
        self.assertEqual((old / 'cert9.db').read_bytes(), b'old identity')
        self.assertTrue((self.layout.home / '.pki/nssdb').is_dir())
        self.assertEqual(list((self.layout.home / '.pki/nssdb').iterdir()), [])
        self.assertFalse((self.layout.root / upgrade.JOURNAL / 'complete').exists())

    def test_retry_flushes_a_plan_whose_original_flush_failed_before_any_move(self):
        old = self.layout.store('.pki/nssdb', content=b'preserved identity')
        plan = self.layout.root / upgrade.JOURNAL / 'plan.json'
        sync = upgrade.os.fsync
        def fail_plan_sync(descriptor):
            if plan.exists() and os.fstat(descriptor).st_ino == plan.stat().st_ino:
                raise OSError('synthetic plan persistence failure')
            return sync(descriptor)
        with mock.patch.object(upgrade.os, 'fsync', side_effect=fail_plan_sync):
            with self.assertRaisesRegex(upgrade.BrowserHomeError, 'storage-failed'):
                self.prepare(standalone=True)
        self.assertTrue(old.is_dir())
        self.assertFalse((self.layout.home / '.pki/nssdb').exists())
        events = []
        rename = upgrade._rename
        def observe_sync(descriptor):
            if os.fstat(descriptor).st_ino == plan.stat().st_ino:
                events.append('durable-plan')
            return sync(descriptor)
        def observe_move(*args):
            events.append('move')
            return rename(*args)
        with mock.patch.object(upgrade.os, 'fsync', side_effect=observe_sync), \
                mock.patch.object(upgrade, '_rename', side_effect=observe_move):
            self.prepare(standalone=True)
        self.assertEqual(events, ['durable-plan', 'move'])
        self.assertEqual((self.layout.home / '.pki/nssdb/cert9.db').read_bytes(), b'preserved identity')

    def test_completed_upgrade_keeps_deliberate_replacement_without_rediscovering_old_files(self):
        self.layout.store('.pki/nssdb', content=b'original migrated identity')
        self.prepare(standalone=True)
        active = self.layout.home / '.pki/nssdb'
        previous = active.with_name('previous-store')
        active.rename(previous)
        replacement = self.layout.store('.pki/nssdb', old=False, content=b'deliberate current identity')
        later_old = self.layout.store('.pki/nssdb', content=b'later old HOME state')
        replacement_inode = replacement.stat().st_ino
        self.prepare()
        self.assertEqual(replacement.stat().st_ino, replacement_inode)
        self.assertEqual((replacement / 'cert9.db').read_bytes(), b'deliberate current identity')
        self.assertEqual((later_old / 'cert9.db').read_bytes(), b'later old HOME state')
        self.assertEqual((previous / 'cert9.db').read_bytes(), b'original migrated identity')

    def test_target_only_resume_reflushes_both_parents_after_a_post_rename_flush_failure(self):
        def check(failed_parent):
            with self.subTest(failed_parent=failed_parent), TemporaryDirectory() as temporary:
                layout = BrowserHomeLayout(temporary)
                layout.store('.pki/nssdb', content=b'identity')
                source_parent = layout.root / '.pki'
                target_parent = layout.home / '.pki'
                renamed = False
                sync, rename, write = upgrade.os.fsync, upgrade._rename, upgrade._write_private
                def observe_rename(*args):
                    nonlocal renamed
                    result = rename(*args)
                    renamed = True
                    return result
                def first_parent_failure(descriptor):
                    parent = source_parent if failed_parent == 'source' else target_parent
                    if renamed and os.fstat(descriptor).st_ino == parent.stat().st_ino:
                        raise OSError('synthetic post-rename parent flush failure')
                    return sync(descriptor)
                with mock.patch.object(upgrade, '_rename', side_effect=observe_rename), \
                        mock.patch.object(upgrade.os, 'fsync', side_effect=first_parent_failure):
                    with self.assertRaises(upgrade.BrowserHomeError):
                        upgrade.prepare_home(layout.root, standalone=True)
                self.assertFalse((source_parent / 'nssdb').exists())
                self.assertTrue((target_parent / 'nssdb').is_dir())
                events = []
                def observe_sync(descriptor):
                    inode = os.fstat(descriptor).st_ino
                    if inode == source_parent.stat().st_ino:
                        events.append('source-parent')
                    elif inode == target_parent.stat().st_ino:
                        events.append('target-parent')
                    return sync(descriptor)
                def observe_complete(parent, name, value):
                    if name == 'complete':
                        events.append('complete')
                    return write(parent, name, value)
                with mock.patch.object(upgrade.os, 'fsync', side_effect=observe_sync), \
                        mock.patch.object(upgrade, '_write_private', side_effect=observe_complete):
                    upgrade.prepare_home(layout.root, standalone=True)
                self.assertEqual(events, ['source-parent', 'target-parent', 'complete'])
                self.assertEqual((target_parent / 'nssdb/cert9.db').read_bytes(), b'identity')

        for failed_parent in ('source', 'target'):
            check(failed_parent)

    def test_target_only_resume_refuses_a_missing_source_parent(self):
        self.layout.store('.pki/nssdb')
        write = upgrade._write_private
        def before_complete(parent, name, value):
            if name == 'complete':
                raise OSError('synthetic stop before completion')
            return write(parent, name, value)
        with mock.patch.object(upgrade, '_write_private', side_effect=before_complete):
            with self.assertRaises(upgrade.BrowserHomeError):
                self.prepare(standalone=True)
        (self.layout.root / '.pki').rmdir()
        with self.assertRaisesRegex(upgrade.BrowserHomeError, 'unsafe-layout'):
            self.prepare(standalone=True)
        self.assertFalse((self.layout.root / upgrade.JOURNAL / 'complete').exists())
        self.assertTrue((self.layout.home / '.pki/nssdb').is_dir())
