"""Real local reviewer sockets with synthetic publication and review transport."""
from copy import deepcopy
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Thread
import time
from unittest import TestCase
from unittest.mock import patch, Mock
from uuid import uuid4

from scripts.reusable_reviewer import CONTROL_LIMIT, REVIEW_CAPACITY, configuration, serve_runtime
from scripts.published_reviewer_fixture import reviewer_binding
from .alignment import action_proposal
from .bot_dispatch import ROLES
from .firecracker import ProviderDenied
from .reviewer_store_memory import MemoryReviewerFactory
from .reviewer_transport import UnixActionChecker, _receive, _send


class ReusableReviewerTests(TestCase):
    def setUp(self):
        from .test_published_reviewer_fixture import checked_sessions
        checked_sessions(self)
        self.temp = TemporaryDirectory(prefix='review-')
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        (self.directory / 'private').mkdir(mode=0o700)
        now = time.time()
        grant = {'kind': 'bot-dispatch', 'schema': 1,
            'owner': {k: str(uuid4()) for k in ('tenant', 'subject', 'workspace')},
            'consumers': {r: {'id': r, 'incarnation': str(uuid4())} for r in ROLES},
            'session_digest': 'a' * 64, 'issued_at': now, 'expires_at': now + 25,
            'run_deadline': now + 100}
        grant.update({k: str(uuid4()) for k in ('run', 'bot_version', 'conversation', 'message', 'issuer_incarnation')})
        grant.update({k: 1 for k in ('generation', 'session_epoch', 'sequence', 'eligibility_revision',
            'permission_revision', 'manifest_revision', 'restriction_hwm', 'statement_version')})
        self.config = {'binding': grant, 'targets': {r: {'id': r, 'socket': r, 'uid': os.getuid()} for r in ROLES},
            'company_statement': {'published': True, 'version': 1, 'guidance': 'Protect trust.'},
            'uid': os.getuid(), 'gid': os.getgid(), 'reviewer_action_class': 'shell'}
        self.revoked, self.calls, self.errors = False, [], []
        self.publisher = patch('scripts.reusable_reviewer.rpc', side_effect=self.authorize)
        self.publisher.start()
        self.addCleanup(self.publisher.stop)
        # The in-process double stands for the PostgreSQL reviewer execution profile.
        self.factory = MemoryReviewerFactory()
        for target, value in (('workspaces.runtime_postgresql_profile.protect_service_profile', lambda value: value),
                              ('workspaces.reviewer_database.ReviewerConnectionFactory', lambda profile: self.factory)):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.control, service = socket.socketpair()
        def run():
            try:
                serve_runtime(service, self.directory, {'profile_fd': -1, 'profile_sha256': '0' * 64})
            except Exception as exc:
                self.errors.append(type(exc))
        self.thread = Thread(target=run, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.control.close()
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive())

    def authorize(self, path, request, **kwargs):
        self.calls.append(path)
        if self.revoked:
            raise ProviderDenied('Synthetic revocation.')
        self.assertEqual(request, {'action': 'check', 'run': self.config['binding']['run']})
        return deepcopy(self.config['binding'])

    def command(self, command):
        deadline = time.monotonic() + 2
        _send(self.control, command, CONTROL_LIMIT, deadline)
        return _receive(self.control, 1024, deadline)

    def begin(self):
        self.assertEqual(self.command({'operation': 'begin', 'config': configuration(self.config)}), {'ready': True})
        # A begin on a version 2 store checks the account's execution provenance.
        accounts = self.factory.accounts.values()
        self.assertTrue(accounts and all(callable(account.provenance) for account in accounts))

    def end(self):
        self.assertEqual(self.command({'operation': 'end', 'run': self.config['binding']['run']}), {'ready': True})

    def checker(self, config=None):
        return UnixActionChecker(str(self.directory / 'reviewer.sock'), service_uid=os.getuid(),
            binding=reviewer_binding(config or self.config), timeout=1)

    def review(self, checker=None):
        checker = checker or self.checker()
        return checker(self.config['company_statement'], subject=checker.binding['owner']['subject'],
            content=action_proposal('shell', 'terminal', {'command': 'true'}, authority=checker.binding),
            operation='action.propose', mode='required')

    def rows(self, run):
        (account,) = self.factory.accounts.values()
        return [(row['state'], row['terminal']) for row in account.reviews.values()]


    def test_selected_review_model_holds_required_and_records_unavailable_advisory(self):
        # ADR 0083 amendment (2026-10-02): a model review whose key cannot be
        # resolved (no custody listens here) is a recorded hold or unavailable
        # answer, never a pass, and no provider request is made.
        import workspaces.review_model as contract
        from .alignment import review
        from .test_review_model import published
        self.config['review_model'] = contract.launcher_review_model(published(), socket='/run/custody.sock', uid=990)
        self.begin()
        checker = self.checker()
        for mode, expected in (('required', 'hold'), ('advisory', 'unavailable')):
            result = review(self.config['company_statement'], subject=checker.binding['owner']['subject'],
                content=action_proposal('shell', 'terminal', {'command': 'true'}, authority=checker.binding),
                operation='action.propose', checker=checker, mode=mode)
            self.assertEqual(result['decision'], expected)
            self.assertIn('key could not be resolved', result['reason'])
        self.assertEqual(self.rows(self.config['binding']['run']), [('denied', 1), ('denied', 1)])
        self.end()


    def test_authority_revocation_still_denies_without_reservation(self):
        self.begin()
        self.revoked = True
        with self.assertRaises((ValueError, OSError)):
            self.review()
        self.assertEqual(self.rows(self.config['binding']['run']), [])
        self.end()

    def test_changed_workspace_cannot_rebind_process(self):
        self.begin()
        self.end()
        self.config['binding']['owner']['subject'] = str(uuid4())
        self.config['binding']['run'] = str(uuid4())
        with self.assertRaises((ValueError, OSError)):
            self.begin()
        self.thread.join(2)
        self.assertFalse(self.thread.is_alive())
        self.assertFalse((self.directory / 'reviewer.sock').exists())
        # ADR 0198: without the PostgreSQL profile no reviewer serves.
        other, service = socket.socketpair()
        with other, service, self.assertRaisesRegex(ProviderDenied, 'PostgreSQL profile required'):
            serve_runtime(service, self.directory / 'unprofiled', None)


    def test_completed_replay_endpoint_cannot_authorize_new_review(self):
        from scripts.reusable_reviewer import ReusableReviewer
        self.begin(); self.review(); self.end()
        run = self.config['binding']['run']
        wrapper = object.__new__(ReusableReviewer)
        wrapper.active = False; wrapper.directory = self.directory
        wrapper.child = Mock(); wrapper.child.poll.return_value = None
        wrapper.retired_binding = (reviewer_binding(self.config), self.config['uid'], self.config['gid'])
        (account,) = self.factory.accounts.values()
        before = (account.identity, account.available, account.capacity)
        with wrapper.replay(self.config):
            with self.assertRaises((ValueError, OSError)):
                self.review()
            with self.assertRaises(ProviderDenied):
                with wrapper.replay(self.config): pass
        self.assertEqual(self.rows(run), [('completed', 1)])
        self.assertEqual((account.identity, account.available, account.capacity), before)
        uid = self.config['uid']
        self.config['uid'] = uid+1
        with self.assertRaises(ProviderDenied):
            with wrapper.replay(self.config): pass
        self.config['uid'] = uid
        self.config['binding']['generation'] += 1
        with self.assertRaises(ProviderDenied):
            with wrapper.replay(self.config): pass


    def test_overlapping_begin_denies_without_second_ledger(self):
        self.begin()
        first = self.config['binding']['run']
        self.config['binding']['run'] = str(uuid4())
        with self.assertRaises((ValueError, OSError)):
            self.begin()
        self.assertEqual([p.name for p in (self.directory / 'private').iterdir()], [first])

    def test_wrong_end_does_not_acknowledge_retirement(self):
        self.begin()
        with self.assertRaises((ValueError, OSError)):
            self.command({'operation': 'end', 'run': str(uuid4())})
        self.thread.join(2)
        self.assertFalse(self.thread.is_alive())
