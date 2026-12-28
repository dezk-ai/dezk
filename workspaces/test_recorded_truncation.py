"""Unit tests for recorded() JSON-size checking and head+tail truncation."""
import json

from django.test import SimpleTestCase

from workspaces.bot_turn_loop import recorded
from workspaces.model_protocol import MAX_RECORD_BYTES


class RecordedTruncationTests(SimpleTestCase):
    def test_heavy_json_escaping_fits_within_max_record_bytes(self):
        # Raw UTF-8 is under MAX_RECORD_BYTES (20 KiB), but JSON-encoded is ~40 KiB (> MAX_RECORD_BYTES).
        content = 'HEAD_MARKER\n' + ('"\\\n' * 7000) + '\nTAIL_TRACEBACK: BoomError'
        self.assertLessEqual(len(content.encode('utf-8')), MAX_RECORD_BYTES)
        self.assertGreater(len(json.dumps(content, ensure_ascii=False).encode('utf-8')), MAX_RECORD_BYTES)

        result = recorded(content, 'terminal')
        self.assertLessEqual(len(result.encode('utf-8')), MAX_RECORD_BYTES)
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False).encode('utf-8')), MAX_RECORD_BYTES)
        self.assertTrue(result.startswith('HEAD_MARKER\n'))
        self.assertTrue(result.endswith('TAIL_TRACEBACK: BoomError'))
        self.assertIn('[cut: the terminal result was ', result)

    def test_non_string_and_small_strings_pass_through(self):
        self.assertEqual(recorded({'ok': True}, 'tool'), {'ok': True})
        self.assertEqual(recorded('hello', 'tool'), 'hello')
