"""Notifier behavior through typed operations, on the PostgreSQL records."""
from uuid import uuid4

from .firecracker import ProviderDenied


class AlertStorageBehavior:
    def history(self, owner=None, before=None):
        return self.call({'action': 'alerts.history', 'owner': owner or self.owner, 'before': before})

    def test_owner_scope_history_paging_and_source_dedup_survive_reconnect(self):
        self.notifier.ingest()
        for i in range(1, 56):
            self.rows.append({'id': i, 'tenant': self.tenant, 'subject': self.subject,
                              'kind': 'bot-requested', 'text': f'Attention {i}', 'conversation': str(uuid4())})
        self.assertEqual(self.notifier.ingest(), 55)
        self.assertEqual(self.notifier.ingest(), 0)
        first = self.history()
        self.assertEqual(len(first['events']), 50)
        self.assertEqual(first['unread'], 55)
        self.assertEqual([e['text'] for e in self.history(before=first['before'])['events']],
                         [f'Attention {i}' for i in range(5, 0, -1)])
        own = first['events'][0]['event']
        for owner in ({'tenant': str(uuid4()), 'subject': self.subject},
                      {'tenant': self.tenant, 'subject': str(uuid4())}):
            self.assertEqual(self.history(owner)['events'], [])
            for action in ('alerts.read', 'alerts.delete', 'alerts.resolve'):
                with self.assertRaises(ProviderDenied):
                    self.call({'action': action, 'owner': owner, 'event': own})
        self.call({'action': 'alerts.read', 'owner': self.owner, 'event': own})
        self.assertEqual(self.history()['unread'], 54)
        self.call({'action': 'alerts.delete', 'owner': self.owner, 'event': own})
        self.assertEqual(self.history()['unread'], 54)

    def test_registration_cap_delivery_retry_and_expiry(self):
        devices = []
        for _ in range(11):
            devices.append(self.register()[2]); self.clock.now += 1
        self.notifier.ingest()
        self.rows.append({'id': 1, 'tenant': self.tenant, 'subject': self.subject,
                          'kind': 'bot-requested', 'text': 'Synthetic alert'})
        self.assertEqual(self.notifier.ingest(), 1)
        self.status = 503
        self.assertEqual(len(self.notifier.deliver()), 10)
        self.assertEqual(self.notifier.deliver(), [])
        self.clock.now += 60; self.status = 201
        self.assertEqual(len(self.notifier.deliver()), 10)
        self.assertEqual(self.notifier.deliver(), [])
        self.clock.now += 31 * 86400
        self.notifier.purge()
        self.assertEqual(self.history()['events'], [])
        with self.store.operations(readonly=True) as records:
            self.assertEqual(records.due(self.clock()), [])

    def test_page_transaction_rollback_preserves_cursor_and_events(self):
        self.notifier.ingest()
        self.rows.append({'id': 1, 'tenant': self.tenant, 'subject': self.subject,
                          'kind': 'bot-requested', 'text': 'Atomic alert'})
        original = self.notifier._record
        def fail_after_insert(*args):
            original(*args)
            raise RuntimeError('Synthetic transaction failure')
        self.notifier._record = fail_after_insert
        with self.assertRaises(RuntimeError):
            self.notifier.ingest()
        self.notifier._record = original
        self.assertEqual(self.history()['events'], [])
        with self.store.operations(readonly=True) as records:
            self.assertEqual(records.cursor('content:t'), 0)
        self.assertEqual(self.notifier.ingest(), 1)
        self.assertEqual(len(self.history()['events']), 1)

    def test_grant_and_routine_resolutions_retire_only_the_owner(self):
        grant, routine = str(uuid4()), str(uuid4())
        self.register(); self.notifier.ingest()
        self.rows.extend([
            {'id': 1, 'tenant': self.tenant, 'subject': self.subject, 'kind': 'reconnect-required', 'grant': grant},
            {'id': 2, 'tenant': self.tenant, 'subject': self.subject, 'kind': 'routine-paused',
             'routine': routine, 'text': 'Review routine'},
            {'id': 3, 'tenant': self.tenant, 'subject': self.other, 'kind': 'reconnect-required', 'grant': grant}])
        self.assertEqual(self.notifier.ingest(), 3)
        self.assertEqual(self.call({'action': 'alerts.resolve_grants', 'owner': self.owner, 'grants': [grant]}),
                         {'resolved': 1})
        self.rows.append({'id': 4, 'tenant': self.tenant, 'subject': self.subject,
                          'kind': 'routine-resolved', 'routine': routine})
        self.notifier.ingest()
        self.assertEqual(self.history()['events'], [])
        self.assertEqual(len(self.history({'tenant': self.tenant, 'subject': self.other})['events']), 1)
        self.assertEqual(self.notifier.deliver(), [])

    def test_assistant_replay_and_delete_all_keep_other_owner(self):
        request = {'action': 'alerts.post', 'owner': self.owner, 'kind': 'admin-routine',
                   'routine': str(uuid4()), 'run': 1, 'text': 'Synthetic completed routine', 'severity': 'info'}
        self.assertEqual(self.call(request), {'posted': True})
        self.assertEqual(self.call(request), {'posted': False})
        other = {'tenant': self.tenant, 'subject': self.other}
        # A sign-in policy change posts on the same path, as a warning.
        self.assertEqual(self.call({**request, 'owner': other, 'routine': str(uuid4()), 'kind': 'sign-in-policy',
                                    'severity': 'warning'}), {'posted': True})
        self.assertEqual(self.call({'action': 'alerts.delete_all', 'owner': self.owner}), {'deleted': 1})
        self.assertEqual([(event['kind'], event['severity']) for event in self.history(other)['events']],
                         [('sign-in-policy', 'warning')])
