"""Unit tests for Memory v2 manifest rendering, observation inbox, and optimistic splices."""
from pathlib import Path
import tempfile
import unittest

from guest.hermes.memory_v2 import (
    MAX_NOTE_DEFERRALS,
    MemoryConflictError,
    ObservationInbox,
    TopicSummary,
    apply_topic_splice,
    content_sha256,
    render_manifest,
)


class MemoryV2Test(unittest.TestCase):
    def test_render_manifest_small_and_budgeted(self):
        small = [
            TopicSummary(slug='apps', title='Apps', summary='SQLite web apps', filename='apps.md'),
            TopicSummary(slug='auth', title='Auth', summary='SSO setup notes', filename='auth.md'),
        ]
        rendered = render_manifest(small, byte_budget=1024)
        self.assertIn('**Apps** (apps.md): SQLite web apps', rendered)
        self.assertIn('**Auth** (auth.md): SSO setup notes', rendered)
        self.assertNotIn('More topics:', rendered)

        many = [
            TopicSummary(slug=f't{i}', title=f'Topic {i}', summary='S' * 40, filename=f'topic_{i}.md')
            for i in range(25)
        ]
        budget = 360
        capped = render_manifest(many, byte_budget=budget)
        self.assertLessEqual(len(capped.encode('utf-8')), budget)
        self.assertIn('More topics:', capped)
        self.assertIn('more)', capped)

    def test_observation_inbox_capture_defer_archive_and_consume(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox = ObservationInbox(Path(tmp))
            inbox.capture('obs-1', {'note': 'prefer pytest'})
            inbox.capture('obs-2', {'note': 'use dark theme'})
            self.assertEqual([item['obs_id'] for item in inbox.list_pending()], ['obs-1', 'obs-2'])

            # Uncounted capacity deferral must not advance the archive counter.
            res = inbox.defer('obs-1', 'batch_capacity', counted=False)
            self.assertFalse(res['archived'])
            self.assertEqual(res['deferrals'], 0)

            for attempt in range(1, MAX_NOTE_DEFERRALS):
                res = inbox.defer('obs-1', 'unplaceable', counted=True)
                self.assertFalse(res['archived'])
                self.assertEqual(res['deferrals'], attempt)

            final = inbox.defer('obs-1', 'unplaceable', counted=True)
            self.assertTrue(final['archived'])
            self.assertTrue((inbox.archived_dir / 'obs-1.json').exists())
            self.assertEqual([item['obs_id'] for item in inbox.list_pending()], ['obs-2'])

            self.assertTrue(inbox.consume('obs-2'))
            self.assertFalse(inbox.consume('obs-2'))
            self.assertEqual(inbox.list_pending(), [])

    def test_apply_topic_splice_optimistic_concurrency(self):
        with tempfile.TemporaryDirectory() as tmp:
            topic = Path(tmp) / 'apps.md'
            h1 = apply_topic_splice(topic, base_hash=None, new_content='# Apps\nv1\n')
            self.assertEqual(h1, content_sha256('# Apps\nv1\n'))
            with self.assertRaises(MemoryConflictError):
                apply_topic_splice(topic, base_hash=None, new_content='# Dup\n')
            with self.assertRaises(MemoryConflictError):
                apply_topic_splice(topic, base_hash='0' * 64, new_content='# Bad\n')
            h2 = apply_topic_splice(topic, base_hash=h1, new_content='# Apps\nv2\n')
            self.assertEqual(topic.read_text(encoding='utf-8'), '# Apps\nv2\n')
            self.assertNotEqual(h1, h2)


if __name__ == '__main__':
    unittest.main()
