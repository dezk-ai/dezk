"""Pinned upstream blocks and host adaptation to the available tools."""
import ast
import os
import unittest
from pathlib import Path

from . import hermes_guidance as guidance
from .hermes_guidance import (HERMES_COMMIT, TOOL_USE_ENFORCEMENT_GUIDANCE, OPENAI_MODEL_EXECUTION_GUIDANCE,
                              DEFAULT_AGENT_IDENTITY, DEZK_AGENT_IDENTITY, hermes_guidance,
                              execution_guidance_text, turn_identity_guidance, without_strict_tool_rules)

# The blocks that match the pinned Hermes source (formerly hermes_guidance.PINNED).
PINNED = {name: getattr(guidance, name) for name in (
    'DEFAULT_AGENT_IDENTITY', 'TASK_COMPLETION_GUIDANCE', 'PARALLEL_TOOL_CALL_GUIDANCE', 'TOOL_USE_ENFORCEMENT_GUIDANCE',
    'OPENAI_MODEL_EXECUTION_GUIDANCE', 'TOOL_USE_ENFORCEMENT_MODELS', 'EXECUTION_GUIDANCE_MODELS')}
SOURCE = Path(os.environ.get('HERMES_SOURCE', '/tmp/agent-platform-hermes-source'))


class HermesGuidanceTests(unittest.TestCase):
    def test_pinned_blocks_match_the_vendored_hermes_source_when_present(self):
        builder = SOURCE / 'agent' / 'prompt_builder.py'
        if not builder.exists():
            self.skipTest(f'Hermes source checkout not present at {SOURCE}')
        head = SOURCE / '.git' / 'HEAD'
        if head.exists():
            ref = head.read_text().strip()
            commit = (SOURCE / '.git' / ref.split(' ', 1)[1]).read_text().strip() if ref.startswith('ref:') else ref
            self.assertTrue(commit.startswith(HERMES_COMMIT), f'checkout is {commit[:8]}, pinned {HERMES_COMMIT}')
        found = {}
        for node in ast.parse(builder.read_text()).body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and getattr(node.targets[0], 'id', None) in PINNED:
                found[node.targets[0].id] = ast.literal_eval(node.value)
        self.assertEqual(set(found), set(PINNED))
        for name, value in PINNED.items():
            self.assertEqual(found[name], value, name)

    def test_the_generic_lookup_lines_are_still_the_ones_the_host_maps(self):
        # Hermes 0.21.5 names no search tool; the host maps these two lines back
        # to the wording the platform used before the upgrade.
        from .hermes_guidance import GENERIC_FACTS_LINE, GENERIC_LOOKUP
        from .hermes_guidance import OPENAI_MODEL_EXECUTION_GUIDANCE as pinned
        self.assertIn(GENERIC_FACTS_LINE, pinned)
        self.assertIn(GENERIC_LOOKUP, pinned)
        for tools in ({'terminal'}, {'web_search'}, {'read_file'}):
            with self.subTest(tools=tools):
                text = execution_guidance_text(tools)
                self.assertNotIn(GENERIC_FACTS_LINE, text)
                self.assertNotIn(GENERIC_LOOKUP, text)

    def test_guidance_follows_hermes_gating_and_names_the_agent(self):
        self.assertTrue(DEFAULT_AGENT_IDENTITY.startswith('You are Hermes Agent, built by Nous Research.'))
        plain = hermes_guidance('claude-x', frozenset())
        self.assertEqual(plain, DEZK_AGENT_IDENTITY)
        qwen = hermes_guidance('qwen3-8b', frozenset({'terminal', 'read_file'}))
        self.assertTrue(qwen.startswith('You are a Dezk agent.'))
        self.assertNotIn('Hermes Agent', qwen)
        self.assertNotIn('Nous Research', qwen)
        identity = turn_identity_guidance(
            {'name': 'Daily   Brief\nAgent'},
            {'label': 'Grok 4.7', 'model': 'x-ai/grok-4.7'},
        )
        self.assertIn('Your agent name in Dezk is "Daily Brief Agent".', identity)
        self.assertIn('You are currently running on the Grok 4.7 (x-ai/grok-4.7) model.', identity)
        self.assertIn('Never claim to be Hermes or deny the model you are running on.', identity)
        self.assertIn('not available unless declared as tools here.', identity)
        with_x = turn_identity_guidance(
            {'name': 'Research'},
            {'label': 'Grok 4.7', 'model': 'xai/grok-4.7', 'x_search': True},
        )
        self.assertIn('Built-in X search (x_search) is enabled on this model', with_x)
        self.assertNotIn('(such as X search', with_x)
        deduped = turn_identity_guidance(None, {'label': 'grok-4.7', 'model': 'Grok-4.7'})
        self.assertIn('You are currently running on the grok-4.7 model.', deduped)
        self.assertNotIn('(Grok-4.7)', deduped)
        self.assertEqual(turn_identity_guidance(None, None), '')
        self.assertIn(TOOL_USE_ENFORCEMENT_GUIDANCE, qwen)
        self.assertIn('# Execution discipline', qwen)
        self.assertNotIn('web_search', qwen)  # no such tool in the session
        claude = hermes_guidance('claude-x', frozenset({'terminal'}))
        self.assertNotIn(TOOL_USE_ENFORCEMENT_GUIDANCE, claude)
        self.assertIn('# Finishing the job', claude)
        self.assertLess(len(qwen), 8000)
        # ADR 0289: an administrator turns the strict tool rules off per model; no model name decides.
        from types import SimpleNamespace
        from .model_broker import ModelBroker
        from .hermes_guidance import adapt_web_search_guidance
        published = qwen + '\n\n# This platform\nRules.'
        turn = lambda endpoint, web=False: ModelBroker._model_instructions(
            SimpleNamespace(profile=SimpleNamespace(endpoint=endpoint)), published, has_web_search=web)
        relaxed = turn({'model': 'qwen3.8-flash-next', 'strict_tools': False})
        self.assertEqual([turn({'model': 'gemma'}), turn(None)], [published, published])
        self.assertEqual((relaxed, len(published) - len(relaxed) > 4000),
                         (without_strict_tool_rules(published), True))
        self.assertTrue(relaxed.endswith('# Parallel tool calls\n' + qwen.split('# Parallel tool calls\n')[1].split('\n\n#')[0]
                                         + '\n\n# This platform\nRules.'))
        with_search = turn({'model': 'gemma'}, web=True)
        self.assertEqual(with_search, adapt_web_search_guidance(published))
        self.assertIn('Current facts (weather, news, versions) → use web_search', with_search)
        self.assertNotIn('curl or Python over HTTPS', with_search)
        self.assertEqual(turn({'model': 'qwen3.8-flash-next', 'strict_tools': False}, web=True), relaxed)
        # Strict-tool stripping matches the section heading rather than exact upstream prose,
        # and execution_guidance_text points clock queries to <platform_runtime>.
        tweaked = published.replace('You MUST use your tools to take action', 'Use tools to act')
        self.assertEqual(without_strict_tool_rules(tweaked), relaxed)
        self.assertIn('read the host clock in <platform_runtime>', qwen)
        self.assertNotIn("run `date` (don't guess)", qwen)
        self.assertNotIn('terminal date', execution_guidance_text({'read_file'}))
        self.assertIn('retry it once', guidance.CURRENT_TOOL_GUIDANCE)

    def test_current_facts_keep_a_real_lookup_path_without_web_search(self):
        terminal = execution_guidance_text({'terminal'})
        self.assertIn('Current public facts', terminal)
        self.assertIn('curl or Python over HTTPS', terminal)
        self.assertIn('workspace network policy', terminal)
        self.assertNotIn('web_search', terminal)
        # A refused or empty scripted fetch falls back to the browser tools; a
        # bot once gave up on Yahoo's HTTP 401 without trying them (iteration 499).
        self.assertIn('read a public page with the browser navigate and read tools', terminal)
        self.assertIn('never invent facts', terminal)
        # With the member's desktop open the turn has no browser tools; the
        # bot points to the Release computer control (ADR 0110, 2026-10-02).
        self.assertIn('without them, say Release computer lets you browse', terminal)
        # ADR 0080 slice C: browser search is the fallback without web_search.
        self.assertIn('With the browser tools, find an unknown page: navigate to a search engine', terminal)
        self.assertIn('press Enter', terminal)
        # ADR 0230 slice 10: the browser tools have two generations of names, so the text names none.
        self.assertNotRegex(terminal, r'browser[._](navigate|read|type|press)')
        self.assertIn('never solve one', terminal)
        adapted = execution_guidance_text({'web_search'})
        self.assertIn('Current facts (weather, news, versions) → use web_search', adapted)
        self.assertNotIn('navigate to a search engine', adapted)
        self.assertIn('outcome confirmed is evidence', adapted)
        self.assertNotIn('verify the effect by reading back', adapted)
        self.assertIn('verify the effect by reading back', OPENAI_MODEL_EXECUTION_GUIDANCE)
        files_only = execution_guidance_text({'read_file'})
        self.assertNotIn('curl', files_only)
        self.assertNotIn('search engine', files_only)
        self.assertNotIn('web_search', files_only)
