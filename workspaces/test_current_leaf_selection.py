"""Fresh wire and fallback refusals; these synthetic profiles grant no SQL authority."""
from copy import deepcopy
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from scripts.test_current_database_creation import FakeFreshDatabasePreparation
from .current_leaf_selection import current_binding, check_current_profile, select_fresh_leaf_source, validate_fresh_receipt
from .firecracker import ProviderDenied
from .network_observation_database import ObservationDatabaseProfile
from .network_observation_fence import fresh_pending_path
from .network_observation_selection import open_observation_store


def leaf_profile(root, profile_class, *, suffix='', **extra):
    """A synthetic current leaf profile of ``profile_class`` with its own budget directory under ``root``."""
    identity, store = str(uuid4()), str(uuid4())
    budget = root/(identity+'-'+store+suffix)
    budget.mkdir(mode=0o700)
    for index in range(2): (budget/str(index)).touch(mode=0o600)
    return profile_class(database='fixture', user='runtime_leaf', password='x'*64, host='127.0.0.1',
        port=5432, sslrootcert='/unavailable-ca', database_identity=identity, store=store,
        budget_directory=str(budget), schema_version=2, **extra)


def check_wire(case, root, service, profile, legacy=None):
    """The fresh current wire of ``service`` keeps a ``legacy`` binding (when one is given) separate and pins exact
    bytes and budgets."""
    path = root/'profile'; path.write_bytes(b'non-credential synthetic profile bytes')
    descriptor = os.open(path,os.O_RDONLY)
    case.addCleanup(os.close,descriptor)
    source = root/'source.sqlite3'
    value = dict(schema=3, service=service, backend='postgresql', source=str(source),
        binding=current_binding(profile, service), operator='operator:wire-fixture',
        fresh=dict(profile_sha256=hashlib.sha256(os.pread(descriptor,16385,0)).hexdigest(),
            bootstrap=dict(attempt=str(root/'bootstrap'), request_sha256='a'*64, outcome_sha256='b'*64)))
    case.assertEqual(validate_fresh_receipt(value,Path(value['source']),service),value)
    check_current_profile(value,profile,descriptor,service)
    if legacy is not None:
        with case.assertRaises(ValueError): legacy(profile)
    for mutation in ('legacy-version','wrong-source','changed-budget','profile-digest'):
        changed=deepcopy(value)
        if mutation=='legacy-version': changed['binding']['schema_version']=1
        elif mutation=='wrong-source': changed['source']=str(root/'other')
        elif mutation=='changed-budget': changed['binding']['budget_identity'][1][1]+=1
        else: changed['fresh']['profile_sha256']='0'*64
        with case.subTest(mutation=mutation), case.assertRaises(ValueError):
            validate_fresh_receipt(changed,Path(value['source']),service)
            check_current_profile(changed,profile,descriptor,service)


class CurrentLeafWireTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_current_wire_keeps_legacy_versions_separate_and_pins_exact_bytes_and_budgets(self):
        check_wire(self, self.root, 'network-observation',
                   leaf_profile(self.root, ObservationDatabaseProfile, capacity=4096))


    def test_forged_creation_refuses_before_audit_or_a_profile_open(self):
        audit=Mock()
        with self.assertRaises(ProviderDenied):
            select_fresh_leaf_source(self.root,self.root/'missing',None,self.root/'attempt',
                service='network-observation',creation=FakeFreshDatabasePreparation(),audit=audit,
                bootstrap_attempt=self.root/'bootstrap')
        self.assertEqual(audit.mock_calls,[])
        # Note: a commercial tree without the record part, or with a part that gives None, refuses
        # (ProviderDenied) before any other check, and never sends the bare open fields.
        for target,value in (('workspaces.extensions.registry',{}),('workspaces.extensions.provided',None)):
            with self.subTest(target=target),patch('workspaces.edition.open_tree',return_value=False), \
                    patch(target,return_value=value), \
                    patch('workspaces.current_leaf_selection.os.geteuid',return_value=0) as euid, \
                    self.assertRaises(ProviderDenied):
                select_fresh_leaf_source(self.root,self.root/'missing',None,self.root/'attempt',
                    service='network-observation',creation=FakeFreshDatabasePreparation(),audit=audit,
                    bootstrap_attempt=self.root/'bootstrap')
            euid.assert_not_called()
        self.assertEqual(audit.mock_calls,[])
