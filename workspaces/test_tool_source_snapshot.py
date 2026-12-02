"""Retained labels are evidence for writes, not permission or provider qualification."""
from unittest import TestCase
from uuid import uuid4


from .conversations import ConversationStore
from .firecracker import ProviderDenied


class ToolSourceSnapshotTests(TestCase):
    def setUp(self):
        from testing.service_schema_test_support import content_database
        from .test_conversations import ConversationTests
        self.f = f = content_database(self, ConversationTests)
        f.setUp()
        self.owner = {'tenant': f.tenant, 'subject': f.subject, 'workspace': str(uuid4())}
        self.message = f.submit()
        f.store.begin_agent_turn(f.subject, f.conversation, self.message)

    def snapshot(self, message=None):
        f = self.f
        return f.store.tool_source_snapshot(f.subject, f.conversation, message or self.message)


    def test_unknown_position_or_revoked_reader_is_denied(self):
        with self.assertRaises(ProviderDenied): self.snapshot(str(uuid4()))
        self.f.allowed = False
        with self.assertRaises(ProviderDenied): self.snapshot()
