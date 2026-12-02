"""The conversation-key adapter over the open LocalKeys of docs/editions.md decision 4."""
import tempfile
from unittest import TestCase
from uuid import uuid4

from .conversation_custody import ConversationKeys
from .firecracker import ProviderDenied
from .local_keys import LocalKeys


class ConversationCustodyTests(TestCase):
    def setUp(self):
        self.tenant, self.subject, self.handle = (str(uuid4()) for _ in range(3))
        self.binding = {'class': 'conversation-key', 'owner': {'tenant': self.tenant, 'subject': self.subject},
                        'key_version': 1}
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.local = LocalKeys(root.name + '/keys')
        self.envelope = self.local.create(self.handle, self.binding)
        self.keys = ConversationKeys(self.local, self.envelope)

    def test_profiles_and_owners_cannot_be_substituted(self):
        # A key stays bound to its owner, retirement deletes it, and the custody-only features refuse.
        key = self.keys(self.tenant, self.subject)
        self.assertEqual((len(key), self.local.create(self.handle, self.binding)), (32, self.envelope))
        self.assertEqual(self.keys(self.tenant, self.subject), key)
        for tenant, subject in ((str(uuid4()), self.subject), (self.tenant, str(uuid4()))):
            with self.assertRaises(ProviderDenied):
                self.keys(tenant, subject)
        workspace = {'class': 'workspace-key', 'owner': {**self.binding['owner'], 'workspace': str(uuid4())},
                     'disk_generation': 1}
        with self.assertRaises(ProviderDenied):
            ConversationKeys(self.local, {'handle': self.handle, 'binding': workspace})
        for refused in (lambda: self.local.create(str(uuid4()), {'class': 'model-provider-key'}),
                        lambda: self.local.create(str(uuid4()), self.binding, restore={}),
                        lambda: self.local.hold(self.envelope, self.binding, {}),
                        lambda: self.local.resolve(self.envelope, self.binding, inspection={})):
            with self.assertRaises(ProviderDenied):
                refused()
        self.local.retire(self.envelope, self.binding)
        with self.assertRaises(ProviderDenied):
            self.keys(self.tenant, self.subject)
