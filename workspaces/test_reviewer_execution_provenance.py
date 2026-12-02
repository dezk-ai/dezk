"""Driver-derived enrollment metadata does not infer provider absence from input flags."""
from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import patch
from scripts.reusable_reviewer import configuration
from scripts.reviewer_execution_provenance import execution_config,checked_execution_config,execution_provenance
from scripts.published_reviewer_fixture import scripted_review
from .firecracker import ProviderDenied
from testing.edition_test_support import as_open_edition
from .reviewer_execution_provenance import checked_execution_provenance
from .review_model import launcher_review_model
from .test_review_model import run_config,published


class ReviewerExecutionProvenanceTests(TestCase):
    def scripted(self):
        return configuration(run_config())

    def paid(self):
        config=run_config()
        config['review_model']=launcher_review_model(published(),socket='/fixture/custody.sock',uid=0)
        config['model_audit_target']=dict(socket='/fixture/audit.sock',uid=0)
        return configuration(config)

    def test_actual_scripted_driver_produces_only_canonical_bound_metadata(self):
        config=self.scripted()
        minimal=execution_config(config)
        self.assertEqual(set(minimal),{'binding','review_model','review_token_budget'})
        proof=execution_provenance(minimal,transport=scripted_review)
        self.assertEqual(proof['kind'],'scripted-no-provider')
        self.assertIsNone(proof['projection_digest'])
        encoded=json.dumps(proof,sort_keys=True,separators=(',',':'))
        self.assertEqual(checked_execution_provenance(encoded,proof['identity']),proof)
        for text in ('company_statement','targets','credential','api_key_handle','Protect trust.'):
            self.assertNotIn(text,encoded)
        other=self.scripted()
        self.assertNotEqual(execution_provenance(execution_config(other))['identity'],proof['identity'])

    def test_caller_flags_extra_config_and_arbitrary_drivers_cannot_claim_no_provider(self):
        minimal=execution_config(self.scripted())
        for key in ('scripted','no_provider','execution_provenance','api_key','company_statement','targets'):
            with self.subTest(key=key),self.assertRaises(ProviderDenied):
                checked_execution_config(minimal|{key:True})
        # docs/editions.md: the open edition refuses the target of a projection into the model audit.
        from .extensions import NotOffered
        with as_open_edition(), self.assertRaises(NotOffered):
            self.paid()
        with self.assertRaises(ProviderDenied):
            execution_provenance(minimal,transport=lambda *args,**kwargs:None)
        fake=deepcopy(minimal)
        fake['review_model']=dict(endpoint='scripted://local',price=0)
        with self.assertRaises(ProviderDenied):
            execution_provenance(fake)
        # In an open tree, a review model without a projection is a provider without one, never the scripted
        # driver, and its stored kind admits no projection digest. A commercial tree refuses it.
        config=run_config()
        config['review_model']=launcher_review_model(published(),socket='/fixture/custody.sock',uid=0)
        unprojected=execution_config(configuration(config))
        with patch('scripts.reviewer_execution_provenance.open_tree',return_value=False),self.assertRaises(ProviderDenied):
            execution_provenance(unprojected)
        with patch('scripts.reviewer_execution_provenance.open_tree',return_value=True):
            with self.assertRaises(ProviderDenied):
                execution_provenance(unprojected,transport=scripted_review)
            proof=execution_provenance(unprojected)
        self.assertEqual((proof['kind'],proof['driver'],proof['projection_digest']),
                         ('unprojected-provider','unprojected-model-review-v1',None))
        encoded=json.dumps(proof,sort_keys=True,separators=(',',':'))
        self.assertEqual(checked_execution_provenance(encoded,proof['identity']),proof)
        for change in (dict(projection_digest='0'*64),dict(driver='projected-model-review-v1'),
                       dict(kind='projected-provider')):
            with self.subTest(change=change),self.assertRaises(ProviderDenied):
                checked_execution_provenance(json.dumps(proof|change,sort_keys=True,separators=(',',':')),proof['identity'])

    def test_old_missing_and_conflicting_provenance_cannot_become_proof(self):
        proof=execution_provenance(execution_config(self.scripted()))
        self.assertIsNone(checked_execution_provenance(None,proof['identity']))
        encoded=lambda value:json.dumps(value,sort_keys=True,separators=(',',':'))
        for change in (dict(schema=True),dict(driver='local-zero-cost'),dict(kind='scripted'),dict(extra='secret')):
            with self.subTest(change=change),self.assertRaises(ProviderDenied):
                checked_execution_provenance(encoded(proof|change),proof['identity'])
        with self.assertRaises(ProviderDenied):
            checked_execution_provenance(encoded(proof),'0'*64)
