"""Actual reserved-identity CA reads; synthetic public files only, no live TLS."""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase,skipUnless
from unittest.mock import patch

from .firecracker import ProviderDenied
from workspaces.service_identities import IdentityReservations
from .model_ledger_database import require_service_ca_access


@skipUnless(os.geteuid()==0,'Separate root-only reserved-identity component tests.')
class NativeModelCAIdentityTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.reservations=IdentityReservations()
        cls.ids=cls.reservations.reserve(range(580000,590000),3,tag='397-ca-native-tests')
        cls.addClassCleanup(cls.reservations.release,cls.ids)

    def setUp(self):
        # The test runner's private TMPDIR cannot be traversed by reserved UIDs.
        temporary=TemporaryDirectory(prefix='397-ca-native-',dir='/tmp');self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name);self.root.chmod(0o755)
        self.ca=self.root/'ca';self.ca.write_bytes(b'Synthetic public CA bytes\n')
        self.uid,self.gid,self.other=self.ids
        os.chown(self.ca,0,self.gid);self.ca.chmod(0o640)

    def test_public_ca_retains_minimum_identity_compatibility(self):
        self.ca.chmod(0o644)
        require_service_ca_access(str(self.ca),expected_uid=self.uid)

    def test_different_primary_gid_and_supplementary_group_match_actual_workers(self):
        for gid,groups in ((self.gid,()),(self.uid,(self.gid,))):
            with self.subTest(gid=gid,groups=groups):
                worker=subprocess.run(['/usr/bin/python3','-I','-S','-c',
                    'import sys; f=open(sys.argv[1],"rb"); assert f.read(1); f.close()',str(self.ca)],
                    user=self.uid,group=gid,extra_groups=groups,close_fds=True,pass_fds=(),
                    env={'PATH':'/usr/bin:/bin','HOME':'/nonexistent'},stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5)
                self.assertEqual(worker.returncode,0)
                with self.assertRaises(ProviderDenied):
                    require_service_ca_access(str(self.ca),expected_uid=self.uid)
                require_service_ca_access(str(self.ca),expected_uid=self.uid,expected_gid=gid,
                                          supplementary_groups=groups)

    def test_group_outside_admitted_tuple_refuses_without_permissions_change(self):
        before=self.ca.stat()
        with self.assertRaises(ProviderDenied):
            require_service_ca_access(str(self.ca),expected_uid=self.uid,expected_gid=self.uid,
                                      supplementary_groups=(self.other,))
        after=self.ca.stat()
        self.assertEqual((after.st_mode,after.st_uid,after.st_gid),(before.st_mode,before.st_uid,before.st_gid))

    def test_unsafe_empty_and_replaced_ca_refuse(self):
        symlink=self.root/'link';symlink.symlink_to(self.ca)
        with self.assertRaises(ProviderDenied):
            require_service_ca_access(str(symlink),expected_uid=self.uid,expected_gid=self.gid)
        self.ca.chmod(0o660)
        with self.assertRaises(ProviderDenied):
            require_service_ca_access(str(self.ca),expected_uid=self.uid,expected_gid=self.gid)
        self.ca.chmod(0o640)
        linked=self.root/'hardlink';os.link(self.ca,linked)
        with self.assertRaises(ProviderDenied):
            require_service_ca_access(str(self.ca),expected_uid=self.uid,expected_gid=self.gid)
        linked.unlink();self.ca.write_bytes(b'')
        with self.assertRaises(ProviderDenied):
            require_service_ca_access(str(self.ca),expected_uid=self.uid,expected_gid=self.gid)
        self.ca.write_bytes(b'Synthetic public CA bytes\n')
        original_run=subprocess.run
        def replace_before_exec(*args,**kwargs):
            self.ca.rename(self.root/'retained-ca')
            self.ca.write_bytes(b'Replacement synthetic public CA\n')
            os.chown(self.ca,0,self.gid);self.ca.chmod(0o640)
            return original_run(*args,**kwargs)
        with patch('workspaces.model_ledger_database.subprocess.run',side_effect=replace_before_exec):
            with self.assertRaises(ProviderDenied):
                require_service_ca_access(str(self.ca),expected_uid=self.uid,expected_gid=self.gid)
