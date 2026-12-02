"""An open worker names no model audit target and takes NullAudit, which keeps no record; no external model calls."""
import os
from pathlib import Path
import time
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID, uuid4

from scripts.published_model_worker import configured_model_audit, model_audit_callback
from .service_rpc import rpc
from .edition import UNRECORDED, NullAudit, audit_accepted, audit_sink, serve_null_audit
from .firecracker import ProviderDenied
from testing.edition_test_support import model_audit_support


# docs/editions.md: the model audit of the tree; the open edition uses NullAudit.
class TokenUsageWriterTests(model_audit_support()[0], TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix='tu-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.socket = self.root / 'audit.sock'
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.metadata = {'operation': 'model.respond', 'schema': 2, 'owner': self.owner,
                         'run': str(uuid4()), 'model': 'synthetic', 'profile': 'test',
                         'request': str(uuid4()), 'round': 1, 'request_digest': 'a'*64,
                         'transcript_start': 0, 'transcript_end': 1, 'declarations_digest': 'b'*64,
                         'generation': 1, 'bot_version': str(uuid4()), 'statement_version': 1,
                         'alignment_digest': 'c'*64, 'payload_digest': 'd'*64}
        self.target = {'socket': str(self.socket), 'uid': os.getuid()}
        self.now = time.time()

    def test_an_open_worker_has_no_target_and_the_null_audit_is_closed(self):
        # docs/editions.md decision 5: only an open-edition worker has no target (it takes NullAudit);
        # an open worker that names a target, an unknown edition, and a callback without a target still refuse.
        # Only an open tree takes the open worker and NullAudit.
        self.enterContext(patch('workspaces.edition.declared_edition', return_value='open'))
        self.assertIsNone(configured_model_audit({'edition': 'open'}, self.root))
        for config in ({'edition': 'open', 'model_audit_target': self.target},
                       {'edition': 'open', 'retained_model_audit': True},
                       {'edition': 'community', 'retained_model_audit': True, 'model_audit_target': self.target}):
            with self.subTest(config=config), self.assertRaises(ProviderDenied):
                configured_model_audit(config, self.root)
        # docs/editions.md decision 2c: the open NullAudit refuses a round with a usage limit.
        null = audit_sink(None, edition='open')
        self.assertIsInstance(null, NullAudit)
        uncapped = {'caps': {'monthly': None, 'weekly': None, 'daily': None}, 'organization_monthly': None, 'reserve': 10}
        for budget in ({**uncapped, 'caps': {**uncapped['caps'], 'daily': 100}}, {**uncapped, 'organization_monthly': 100},
                       {'reserve': 10}):
            for action in ('reserve', 'admin-reserve'):
                with self.subTest(budget=budget, action=action), self.assertRaisesRegex(ProviderDenied, 'commercial'):
                    null({'action': action, 'metadata': self.metadata, 'budget': budget})
        event = null({'action': 'reserve', 'metadata': self.metadata, 'budget': uncapped})
        UUID(event)
        # An exact replay of a v2 round gets its first event; other metadata for the round refuses, and another round, or an evicted one, gets a new event.
        self.assertEqual(null({'action': 'reserve', 'metadata': self.metadata}), event)
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting model audit round'):
            null({'action': 'reserve', 'metadata': {**self.metadata, 'payload_digest': 'f'*64}})
        with patch('workspaces.edition.NULL_ROUND_MEMORY', 1):
            later = null({'action': 'reserve', 'metadata': {**self.metadata, 'round': 2}})
            self.assertNotIn(later, (event, null({'action': 'reserve', 'metadata': self.metadata})))
        # A closed action set, in process and on its socket. A record request gets UNRECORDED, never True
        # (True means recorded), a ping gets True, and a read of the audit or an unknown action is not offered.
        served = serve_null_audit(str(self.root / 'null.sock'))
        self.addCleanup(served.server_close)
        self.addCleanup(served.shutdown)
        for call in (null, lambda request: rpc(self.root / 'null.sock', request)):
            for action in ('finish', 'annotate', 'append', 'admin-finish', 'record-tool-review',
                           'hostname-window-total'):
                answer = call({'action': action, 'event': str(uuid4())})
                self.assertEqual(answer, UNRECORDED)
                # Only an open tree (its own declaration, not the environment) takes UNRECORDED; a commercial tree
                # wired to NullAudit refuses it, so the effect fails closed.
                for tree, taken in (('open', True), ('commercial', False)):
                    with patch('workspaces.edition.declared_edition', return_value=tree):
                        self.assertIs(audit_accepted(answer), taken)
                        self.assertTrue(audit_accepted(True))
            self.assertIs(call({'action': 'ping'}), True)
            for action in ('inspect', 'checkpoint', 'retired', 'export', 'reconcile', 'register', 'fleet.ping',
                           'device_file_recent', 'model-performance', 'operational-audit-metrics', 'record',
                           'review-usage', 'model-call-observation', 'turn-observation'):
                with self.subTest(action=action), self.assertRaises(ProviderDenied):
                    call({'action': action, 'event': str(uuid4())})
        with self.assertRaisesRegex(ProviderDenied, 'not offered in this edition'):
            null({'action': 'inspect', 'event': str(uuid4())})
        with patch('workspaces.edition.declared_edition', return_value='open'):
            for answer in (False, None, 'recorded', {'recorded': True}, {}, 1):
                self.assertFalse(audit_accepted(answer))
        with self.assertRaises(ProviderDenied):
            model_audit_callback(None)
