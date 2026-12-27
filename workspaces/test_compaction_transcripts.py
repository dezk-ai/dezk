"""Unit tests for searchable compaction transcripts, anti-snowball queries, and integer thresholds."""
from pathlib import Path
import tempfile
import unittest

from workspaces.compaction_transcript import (
    INDEX_FILENAME,
    transcript_hint,
    write_compaction_segment,
)
from workspaces.conversation_compaction import (
    USER_QUERIES_OPEN,
    assemble_user_queries_preamble,
    attach_user_queries,
    over_threshold,
    prompt,
    separate_prior_user_queries,
    threshold_tokens,
)


class CompactionTranscriptsTest(unittest.TestCase):
    def test_integer_threshold_checks(self):
        self.assertEqual(threshold_tokens(100_000, 75), 75_000)
        self.assertEqual(threshold_tokens(500_000, 75), 256_000)
        self.assertFalse(over_threshold(74_999, 100_000, 75))
        self.assertTrue(over_threshold(75_000, 100_000, 75))
        self.assertTrue(over_threshold(74_500, 100_000, 75, headroom=500))
        self.assertFalse(over_threshold(74_499, 100_000, 75, headroom=500))
        self.assertFalse(over_threshold(10, 0, 75))

    def test_anti_snowball_across_three_recompactions(self):
        summary = '## Goal\nBuild a todo app.'
        prior: list[str] = []
        for idx in range(1, 4):
            msgs = [{'role': 'user', 'content': f'Requirement {idx}: add feature {idx}'}]
            extracted, clean = separate_prior_user_queries(summary)
            if idx > 1:
                self.assertEqual(len(extracted), idx - 1)
                self.assertNotIn(USER_QUERIES_OPEN, clean)
            # prompt() must strip the block from PREVIOUS SUMMARY.
            built_prompt = prompt(summary if idx > 1 else None, msgs, context_tokens=100_000, percent=75)
            if idx > 1:
                self.assertNotIn(USER_QUERIES_OPEN, built_prompt)
            block = assemble_user_queries_preamble(extracted, msgs)
            summary = attach_user_queries(f'## Goal\nIteration {idx}', block)
            self.assertEqual(summary.count(USER_QUERIES_OPEN), 1)
            prior, _ = separate_prior_user_queries(summary)
        self.assertEqual(
            prior,
            [
                'Requirement 1: add feature 1',
                'Requirement 2: add feature 2',
                'Requirement 3: add feature 3',
            ],
        )

    def test_write_segments_index_cap_and_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            comp_dir = Path(tmp) / 'compaction'
            m1 = write_compaction_segment(
                comp_dir,
                [
                    {'role': 'user', 'content': 'Fix workspaces/app_relay.py startup crash'},
                    {'role': 'assistant', 'content': 'Patched app_relay.py error handling'},
                ],
            )
            self.assertEqual(m1.segment_number, 1)
            self.assertEqual(m1.filename, 'segment_001.md')
            self.assertIn('app_relay.py', m1.keywords)
            self.assertIn('segment_001.md', transcript_hint(m1))
            self.assertIn(INDEX_FILENAME, transcript_hint(m1))

            m2 = write_compaction_segment(
                comp_dir,
                [{'role': 'user', 'content': 'X' * 500}],
                max_bytes=200,
            )
            self.assertEqual(m2.segment_number, 2)
            self.assertEqual(m2.filename, 'segment_002.md')
            seg2_text = (comp_dir / m2.filename).read_text(encoding='utf-8')
            self.assertLessEqual(len(seg2_text.encode('utf-8')), 200)
            self.assertIn('truncated', seg2_text)

            index_text = (comp_dir / INDEX_FILENAME).read_text(encoding='utf-8')
            self.assertIn('| 001 | segment_001.md |', index_text)
            self.assertIn('| 002 | segment_002.md |', index_text)


if __name__ == '__main__':
    unittest.main()
