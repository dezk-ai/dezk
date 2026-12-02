"""Closed preparation-fence fake; no runtime enforcement or native qualification."""

from copy import deepcopy
from unittest import TestCase

from .firecracker import ProviderDenied


class PreparedTransferFake:
    def __init__(self):
        self.request = None
        self.receipt = None
        self.source = ('inode-1', 'exact-source-bytes', 'all-seven-tables')
        self.original = deepcopy(self.source)
        self.intent = None
        self.layout = 'file'
        self.durable = False
        self.target = None
        self.complete = False
        self.target_writes = 0
        self.events = []

    def ordinary_open(self, *, allow_selected=False, allocate=False):
        if self.intent is not None or self.layout != 'file':
            raise ProviderDenied('Prepared source cannot be used by an ordinary guard.')
        return self.source

    def prepare(self, request, receipt, *, reconcile=False, fail=None):
        if (type(request) is not dict or set(request) != {'owner', 'run', 'operator', 'attempt'}
                or any(type(value) is not str or not value for value in request.values())):
            raise ProviderDenied('Missing checked identity.')
        if self.request is not None:
            if not reconcile or self.request != request or self.receipt != receipt:
                raise ProviderDenied('Only exact explicit reconciliation is allowed.')
        else:
            self.request, self.receipt = deepcopy(request), deepcopy(receipt)
            self.events += ['request', 'unknown', 'snapshot', 'receipt']
        if self.source != self.original:
            raise ProviderDenied('Retained source changed.')
        self.events += ['sync-request', 'sync-unknown', 'sync-snapshot', 'sync-receipt']
        if fail == 'attempt_sync':
            raise ProviderDenied('Retained attempt sync is unknown.')
        if self.intent is None:
            self.intent = (deepcopy(request), deepcopy(receipt), self.original)
            self.events.append('intent')
        if fail == 'intent_sync':
            raise ProviderDenied('Preparation intent sync is unknown.')
        self.events.append('sync-intent')
        self.layout = 'directory'
        self.events.append('exchange-or-verify')
        if fail == 'exchange_sync':
            raise ProviderDenied('Exchange sync is unknown.')
        self.durable = True
        self.events.append('sync-blocker-and-parent')
        if not self.durable or self.layout != 'directory':
            raise AssertionError('Target SQL before durable fence.')
        self.events.append('target-sql')
        if fail == 'target_identity':
            raise ProviderDenied('Target operator is unavailable.')
        if self.target is not None and self.target != self.original:
            raise ProviderDenied('Target conflicts.')
        if fail == 'rollback':
            raise ProviderDenied('Target transaction rolled back.')
        if self.target is None:
            self.target = deepcopy(self.original)
            self.target_writes += 1
        if fail == 'commit_ack':
            raise ProviderDenied('Target commit acknowledgement is unknown.')
        if self.source != self.original:
            raise ProviderDenied('Source changed before completion.')
        if fail == 'completion':
            raise ProviderDenied('Completion publication is unknown.')
        self.complete = True
        self.events.append('complete')
        return deepcopy(receipt)


class PreparedFenceContractTests(TestCase):
    def setUp(self):
        self.request = dict(owner='trusted-owner', run='original-run', operator='operator:fixture', attempt='attempt-1')
        self.receipt = {'snapshot': 'exact-snapshot', 'rows': 'all-seven-tables'}

    def test_success_fences_before_any_target_sql_and_refuses_every_ordinary_mode(self):
        fake = PreparedTransferFake()
        self.assertEqual(fake.ordinary_open(), fake.original)
        self.assertEqual(fake.prepare(self.request, self.receipt), self.receipt)
        self.assertLess(fake.events.index('sync-receipt'), fake.events.index('intent'))
        self.assertLess(fake.events.index('sync-blocker-and-parent'), fake.events.index('target-sql'))
        for mode in ({}, {'allow_selected': True}, {'allocate': True}):
            with self.assertRaises(ProviderDenied):
                fake.ordinary_open(**mode)
        self.assertEqual(fake.source, fake.original)


    def test_missing_identity_refuses_before_journal_or_fence(self):
        fake = PreparedTransferFake()
        with self.assertRaises(ProviderDenied):
            fake.prepare({**self.request, 'owner': ''}, self.receipt)
        self.assertEqual(fake.events, [])
        self.assertIsNone(fake.intent)
