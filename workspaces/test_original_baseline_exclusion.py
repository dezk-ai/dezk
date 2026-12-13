"""Original exclusion call/failure checks: the provider lock and the held lease. The capture of a stopped run and its
Linux qualification are not in this module."""
from contextlib import contextmanager
import fcntl
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase,skipUnless
import os
import subprocess
import sys
from unittest.mock import patch

from .firecracker import LocalWorkspaceStore, ProviderDenied


class OriginalExclusionTests(TestCase):
    def test_existing_provider_lock_never_creates_a_missing_file_and_defaults_stay_compatible(self):
        with TemporaryDirectory() as root:
            store=LocalWorkspaceStore(root,SimpleNamespace())
            lock=Path(root)/'provider.lock';lock.unlink()
            with self.assertRaises(ProviderDenied):
                with store.locked(existing=True):pass
            self.assertFalse(lock.exists())
            with store.locked():pass
            self.assertTrue(lock.is_file())


@skipUnless(os.geteuid()==0, 'Actual root kernel lease checks require root.')
class HeldDescriptorKernelTests(TestCase):
    @contextmanager
    def actual_file(self, flags=os.O_RDWR):
        from workspaces.service_identities import fixture_root_lock_path
        with TemporaryDirectory(prefix='held-descriptor-test-') as directory:
            root=Path(directory)/'state';root.mkdir(mode=0o700)
            path=fixture_root_lock_path(root)
            descriptor=os.open(path,flags|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
            try:yield root,path,descriptor
            finally:
                os.close(descriptor)
                path.unlink()

    def test_actual_held_description_and_duplicate_survive_local_close(self):
        from .original_baseline_exclusion import HeldOriginalLease
        with self.actual_file() as (root,path,descriptor):
            fcntl.flock(descriptor,fcntl.LOCK_EX|fcntl.LOCK_NB)
            first=HeldOriginalLease(root,descriptor)
            second=HeldOriginalLease(root,first.descriptor)
            try:
                first.close();second.check()
                probe=os.open(path,os.O_RDWR|os.O_CLOEXEC)
                try:
                    with self.assertRaises(BlockingIOError):fcntl.flock(probe,fcntl.LOCK_EX|fcntl.LOCK_NB)
                finally:os.close(probe)
            finally:first.close();second.close()

    def test_actual_shared_and_released_descriptions_refuse_without_repair(self):
        from .original_baseline_exclusion import HeldOriginalLease
        with self.actual_file() as (root,path,descriptor):
            fcntl.flock(descriptor,fcntl.LOCK_EX|fcntl.LOCK_NB)
            lease=HeldOriginalLease(root,descriptor)
            try:
                fcntl.flock(descriptor,fcntl.LOCK_SH)
                with self.assertRaises(ProviderDenied):lease.check()
                shared=os.open(path,os.O_RDWR|os.O_CLOEXEC)
                try:fcntl.flock(shared,fcntl.LOCK_SH|fcntl.LOCK_NB)
                finally:os.close(shared)
                fcntl.flock(descriptor,fcntl.LOCK_UN)
                with self.assertRaises(ProviderDenied):lease.check()
                acquired=os.open(path,os.O_RDWR|os.O_CLOEXEC)
                try:fcntl.flock(acquired,fcntl.LOCK_EX|fcntl.LOCK_NB)
                finally:os.close(acquired)
            finally:lease.close()

    def test_actual_readonly_exclusive_description_refuses(self):
        from .original_baseline_exclusion import HeldOriginalLease
        with self.actual_file(os.O_RDONLY) as (root,path,descriptor):
            fcntl.flock(descriptor,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaises(ProviderDenied):HeldOriginalLease(root,descriptor)
            self.assertEqual(os.fstat(descriptor).st_ino,path.stat().st_ino)

    def test_actual_foreign_process_lock_is_not_our_authority(self):
        import select
        from .original_baseline_exclusion import HeldOriginalLease
        with self.actual_file() as (root,path,descriptor):
            program=('import fcntl,sys; fcntl.flock(int(sys.argv[1]),fcntl.LOCK_EX); '
                     'print("held",flush=True); sys.stdin.readline()')
            child=subprocess.Popen([sys.executable,'-c',program,str(descriptor)],pass_fds=(descriptor,),
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,close_fds=True)
            try:
                self.assertTrue(select.select([child.stdout],[],[],3)[0])
                self.assertEqual(child.stdout.readline(),'held\n')
                with self.assertRaises(ProviderDenied):HeldOriginalLease(root,descriptor)
                probe=os.open(path,os.O_RDWR|os.O_CLOEXEC)
                try:
                    with self.assertRaises(BlockingIOError):fcntl.flock(probe,fcntl.LOCK_EX|fcntl.LOCK_NB)
                finally:os.close(probe)
            finally:
                child.stdin.close()
                try:child.wait(timeout=3)
                except subprocess.TimeoutExpired:child.kill();child.wait(timeout=2)
                child.stdout.close()

    def test_missing_malformed_and_foreign_descriptor_records_refuse(self):
        from .original_baseline_exclusion import HeldOriginalLease
        with self.actual_file() as (root,path,descriptor):
            fcntl.flock(descriptor,fcntl.LOCK_EX|fcntl.LOCK_NB)
            lease=HeldOriginalLease(root,descriptor)
            original=Path.read_text
            try:
                actual=Path('/proc/self/fdinfo',str(lease.descriptor))
                valid=actual.read_text()
                variants=['pos: 0\n','lock: malformed\n',
                    valid.replace(' WRITE ',' READ '),valid.replace('FLOCK','UNKNOWN'),
                    valid.replace('lock:\t1:','lock:\tbad:'),
                    valid.replace(' WRITE '+str(os.getpid())+' ',' WRITE 0 ')]
                for value in variants:
                    with self.subTest(record=value),patch.object(Path,'read_text',
                            lambda target,*args,_value=value,**kwargs:_value if target==actual else original(target,*args,**kwargs)):
                        with self.assertRaises(ProviderDenied):lease.check()
                lease.check()
            finally:lease.close()
