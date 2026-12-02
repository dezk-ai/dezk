"""Viewer sharing uses application guards and explicit identity test doubles."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.test import SimpleTestCase

from workspaces.conversation_service import ConversationService
from workspaces.firecracker import ProviderDenied
from testing.service_schema_test_support import content_database


class ViewerPublicationLoadTests(SimpleTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.tenant, self.other_tenant = str(uuid4()), str(uuid4())
        self.sources = {}
        self.subjects = {}
        # Conversations are only in the content database.
        database = content_database(self)
        for tenant, count in ((self.tenant, 1000), (self.other_tenant, 1)):
            subject = self.subjects[tenant] = str(uuid4())
            store = database.current_conversations(tenant, resolve_key=lambda *args: b'x' * 32)
            conversation = store.create(subject)
            store.record_activity(subject, 'turn.started', 'recorded', conversation, str(uuid4()))
            store.close()
            for index in range(count):
                self.sources[tenant + ':' + str(index)] = {'owner': {'tenant': tenant, 'subject': str(uuid4())},
                                                         'activity_view': True}
        self.consumer = SimpleNamespace(lookup=mock.Mock(side_effect=lambda cookie: cookie),
            check=mock.Mock(side_effect=self.check))
        self.service = ConversationService(self.consumer, publisher_uid=100, caller_uid=101, role='content')
        self.service.root, self.service.content_database = self.root, database.serve_content_database()
        self.clock = [time.time()]
        self.service.wall = lambda: self.clock[0]

    def check(self, cookie):
        source = self.sources.get(cookie)
        if source is None:
            raise ProviderDenied('Synthetic login is unavailable.')
        return deepcopy(source)

    def read(self, index=0, tenant=None):
        return self.service.activity_read({'action': 'activity_state',
            'cookie': (tenant or self.tenant) + ':' + str(index)})


    def test_cached_snapshot_still_checks_each_login_and_keeps_companies_separate(self):
        with mock.patch.object(self.service, 'activity_snapshot', wraps=self.service.activity_snapshot) as snapshot:
            first = self.read()
            first['bots'].append({'owner': 'caller mutation'})
            self.assertEqual([bot['owner'] for bot in self.read(1)['bots']], [self.subjects[self.tenant]])
            self.assertEqual(snapshot.call_count, 1)
            self.assertEqual([bot['owner'] for bot in self.read(tenant=self.other_tenant)['bots']],
                             [self.subjects[self.other_tenant]])
            self.assertEqual(snapshot.call_count, 2)
            self.sources[self.tenant + ':0']['activity_view'] = False
            with self.assertRaises(ProviderDenied):
                self.read()
            self.assertEqual([bot['owner'] for bot in self.read(1)['bots']], [self.subjects[self.tenant]])
            self.assertEqual(snapshot.call_count, 2)
