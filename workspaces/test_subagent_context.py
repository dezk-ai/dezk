"""Unit tests for subagent forked context normalization and tool capability attenuation."""
import unittest

from workspaces.subagent_context import (
    intersect_tool_capabilities,
    normalize_forked_context,
    strip_noise_tags,
)


class SubagentContextTest(unittest.TestCase):
    def test_strip_noise_tags(self):
        raw = (
            'Build the dashboard.\n'
            '<platform_runtime>round 3 of 50</platform_runtime>\n'
            '<system-reminder>internal note</system-reminder>\n'
            '<member_steering>use blue theme</member_steering>\n'
            'Keep charts responsive.'
        )
        cleaned = strip_noise_tags(raw)
        self.assertNotIn('platform_runtime', cleaned)
        self.assertNotIn('system-reminder', cleaned)
        self.assertNotIn('member_steering', cleaned)
        self.assertEqual(cleaned, 'Build the dashboard.\n\nKeep charts responsive.')

    def test_normalize_forked_context_groups_turns_and_summarizes_older(self):
        messages = [
            {'role': 'user', 'content': 'Turn one request'},
            {'role': 'assistant', 'content': 'Checking', 'tool_calls': [{'function': {'name': 'read_file'}}]},
            {'role': 'tool', 'name': 'read_file', 'content': 'file contents'},
            {'role': 'assistant', 'content': 'Turn one done'},
            {'role': 'user', 'content': 'Turn two request'},
            {'role': 'assistant', 'content': 'Turn two done'},
            {'role': 'user', 'content': 'Turn three request'},
            {'role': 'assistant', 'content': 'Turn three done'},
            {'role': 'user', 'content': 'Turn four request <platform_runtime>secret</platform_runtime>'},
            {'role': 'tool', 'name': 'terminal', 'content': 'X' * 900},
            {'role': 'assistant', 'content': 'Turn four done'},
        ]
        out = normalize_forked_context(messages, max_verbatim_turns=3)
        self.assertTrue(out.startswith('<background_context>\n'))
        self.assertTrue(out.endswith('\n</background_context>'))
        # Turn 1 summarized as metadata; turns 2-4 verbatim.
        self.assertIn('Turn 1: user="Turn one request" | tools=[read_file] | assistant="Turn one done"', out)
        self.assertIn('### Turn 2\nUSER: Turn two request', out)
        self.assertIn('### Turn 3\nUSER: Turn three request', out)
        self.assertIn('### Turn 4\nUSER: Turn four request', out)
        self.assertNotIn('platform_runtime', out)
        self.assertIn('[tool output truncated: terminal, 900 chars]', out)

    def test_normalize_forked_context_enforces_max_bytes_and_empty(self):
        self.assertEqual(normalize_forked_context([]), '')
        messages = [{'role': 'user', 'content': f'U{i} ' + 'a' * 120} for i in range(8)]
        capped = normalize_forked_context(messages, max_bytes=350)
        self.assertLessEqual(len(capped.encode('utf-8')), 350)
        self.assertTrue(capped.startswith('<background_context>\n'))
        self.assertTrue(capped.endswith('\n</background_context>'))

    def test_intersect_tool_capabilities(self):
        parent = {'read_file', 'write_file', 'terminal', 'delegate_task'}
        # Cannot escalate to 'browser_click'.
        self.assertEqual(
            intersect_tool_capabilities(parent, {'read_file', 'browser_click'}),
            frozenset({'read_file'}),
        )
        # requested_tools=None inherits parent minus blocked.
        self.assertEqual(
            intersect_tool_capabilities(parent, None, blocked_tools={'delegate_task'}),
            frozenset({'read_file', 'write_file', 'terminal'}),
        )
        # Blocked tools are always removed even when requested.
        self.assertEqual(
            intersect_tool_capabilities(parent, {'read_file', 'delegate_task'}, blocked_tools={'delegate_task'}),
            frozenset({'read_file'}),
        )


if __name__ == '__main__':
    unittest.main()
