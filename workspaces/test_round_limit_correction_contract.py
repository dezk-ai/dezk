"""Contract test for explicit paused-draft correction marking."""

from unittest import TestCase

from .firecracker import ProviderDenied


class PausedDraftCorrectionTests(TestCase):
    def test_explicit_mark_owns_correction_fact_while_legacy_layout_and_exact_text_stay(self):
        from .bot_effects import paused_draft, PAUSED_DRAFT
        records = [{'round': 1, 'origin': 'host-observed',
                    'record': {'type': 'message', 'role': 'assistant', 'content': 'Private draft'}}]
        turn = {'outcome': 'round_limit', 'chunks': ['Private draft']}
        self.assertIsNone(paused_draft(turn, records))
        self.assertEqual(paused_draft({**turn, 'corrected': False}, records), PAUSED_DRAFT + '\n\nPrivate draft')
        called = records + [{'round': 1, 'origin': 'host-observed', 'record': {'type': 'tool_call'}}]
        self.assertEqual(paused_draft(turn, called), PAUSED_DRAFT + '\n\nPrivate draft')
        # A synthetic correction with no earlier text is invisible to the old layout rule.
        self.assertIsNone(paused_draft({**turn, 'corrected': True}, called))
        self.assertIsNone(paused_draft({**turn, 'corrected': False}, []))
        self.assertIsNone(paused_draft({**turn, 'chunks': [], 'corrected': False}, []))
        for bad in (None, 0, 1, 'false'):
            with self.assertRaises(ProviderDenied):
                paused_draft({**turn, 'corrected': bad}, records)
