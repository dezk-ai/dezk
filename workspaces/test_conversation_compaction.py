"""ADR 0290: compaction of a long conversation into a stored summary and a recent tail."""
import json
import uuid
from functools import partial
from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4

from .conversation_compaction import (ACKNOWLEDGMENT, KEEP_RECENT_MESSAGES, default_percent, MARKER, MESSAGE_LIMIT,
                                      cleared_tool_results, estimate_tokens, hidden_context, plan, prompt, request_tokens,
                                      summary_messages, summary_prompt, threshold_tokens)
from .firecracker import ProviderDenied
from .model_session import ModelSession
from testing.model_broker_v2_fixture import (BatchTransport, ModelBrokerV2Fixture, ToolProfile, completed, text_event,
                                             tool_event)


def history(turns, size=400, summary=None):
    messages = summary_messages(summary) if summary else []
    for number in range(turns):
        messages += [{'role': 'user', 'content': f'Question {number}. ' + 'q' * size},
                     {'role': 'assistant', 'content': f'Answer {number}. ' + 'a' * size}]
    return messages + [{'role': 'user', 'content': 'What did we decide?'}]


class PlanTests(TestCase):
    def test_plan_folds_the_turns_before_the_tail(self):
        # Without a provider count, the default estimator stays UTF-8 bytes // 4 so OpenAI and local models
        # keep their existing thresholds; Claude profiles apply a denser unmeasured scale via _plan_scale.
        from .anthropic_model import AnthropicProfileV2
        from .openai_model import OpenAIProfile
        from .remote_llama import RemoteLlamaProfileV2
        self.assertEqual(estimate_tokens('a' * 300), (300 + 2) // 4)
        self.assertEqual(estimate_tokens('é' * 300), (600 + 2) // 4)
        self.assertEqual(AnthropicProfileV2.unmeasured_plan_scale, 1.5)
        self.assertEqual(getattr(RemoteLlamaProfileV2, 'unmeasured_plan_scale', 1), 1)
        self.assertEqual(getattr(OpenAIProfile, 'unmeasured_plan_scale', 1), 1)
        # A measured size replaces the unmeasured estimate: this history is under threshold at scale 1.0 and 1.5,
        # and over it at 1.8, which also keeps a shorter tail.
        sized = {'context_tokens': 200_000, 'percent': 20}
        self.assertEqual((plan('rules', history(55, 780), **sized),
                          plan('rules', history(55, 780), **sized, scale=AnthropicProfileV2.unmeasured_plan_scale)),
                         (0, 0))
        self.assertGreater(plan('rules', history(55, 780), **sized, scale=1.8), 0)
        self.assertGreater(plan('rules', history(55, 780), **sized, force=True, scale=1.8),
                           plan('rules', history(55, 780), **sized, force=True))
        # Off (0 %), under the threshold, or with fewer than two earlier turns: nothing folds.
        self.assertEqual(plan('rules', history(40), context_tokens=200_000, percent=0), 0)
        self.assertEqual(plan('rules', history(4), context_tokens=200_000, percent=75), 0)
        self.assertEqual(plan('rules', history(1, 400_000), context_tokens=200_000, percent=20), 0)
        # 40 turns of about 200 tokens pass 20 % of a 32K window; the tail keeps the newest turns up to half
        # the threshold, and the older turns fold.
        folded = plan('rules', history(40), context_tokens=32_768, percent=20)
        self.assertTrue(0 < folded < 40)
        # A summary pair at the start is not a turn; the same history after it folds the same count.
        self.assertEqual(plan('rules', history(40, summary='Earlier.'), context_tokens=32_768, percent=20,
                              summary=True), folded)
        # A history longer than the broker's window compacts under the threshold, before the window drops turns.
        short = history(MESSAGE_LIMIT // 2 + 1, size=10)
        self.assertGreater(plan('rules', short, context_tokens=200_000, percent=75), 0)
        # As Hermes does, a window of 512K tokens or more compacts at 50 %, a smaller one at 75 %, and none
        # past 256,000 tokens: 100 turns of about 3,000 tokens fold in a 1M window before 75 % of it.
        self.assertEqual([default_percent(tokens) for tokens in (32_768, 511_999, 512_000)], [75, 75, 50])
        self.assertEqual([threshold_tokens(tokens, default_percent(tokens)) for tokens in (200_000, 1_000_000)],
                         [150_000, 256_000])
        self.assertEqual(plan('rules', history(100, 3000), context_tokens=1_000_000, percent=75), 0)
        self.assertGreater(plan('rules', history(100, 6000), context_tokens=1_000_000, percent=75), 0)
        # One long turn of page reads in a new conversation clears its oldest tool results, oldest first,
        # and keeps the newest messages and every call; under the threshold nothing changes.
        turn = [{'role': 'user', 'content': 'Find 10 companies.'}]
        for number in range(22):
            turn += [{'role': 'assistant', 'tool_calls': [{'id': f'c{number}', 'type': 'function',
                                                           'function': {'name': 'web_extract', 'arguments': '{}'}}]},
                     {'role': 'tool', 'tool_call_id': f'c{number}', 'name': 'web_extract', 'content': 'p' * 20_000}]
        self.assertEqual(cleared_tool_results('rules', turn[:3], context_tokens=65_536, percent=0), (turn[:3], 0))
        cleared, count = cleared_tool_results('rules', turn, context_tokens=65_536, percent=0)
        self.assertLessEqual(estimate_tokens({'fixed': 'rules', 'messages': cleared}), threshold_tokens(65_536, 75))
        self.assertEqual(len(cleared), len(turn))
        self.assertTrue(cleared[2]['content'].startswith('[Old tool output cleared to save context space: web_extract'))
        self.assertEqual(cleared[-KEEP_RECENT_MESSAGES:], turn[-KEEP_RECENT_MESSAGES:])
        self.assertEqual(sum(m.get('content', '').startswith('[Old tool') for m in cleared), count)
        self.assertEqual(cleared_tool_results('rules', turn, context_tokens=65_536, percent=0), (cleared, count))
        # The provider's count of the turn says how many tokens the text really is, so results stay that fit.
        counts = [cleared_tool_results('rules', turn, context_tokens=65_536, percent=0, scale=scale)[1]
                  for scale in (0.6, 1.0, 1.3)]
        self.assertTrue(counts[0] < counts[1] == count < counts[2])
        self.assertEqual(cleared_tool_results('rules', turn[:11], context_tokens=65_536, percent=0)[1], 1)
        self.assertEqual(cleared_tool_results('rules', turn[:11], context_tokens=65_536, percent=0, scale=0.6),
                         (turn[:11], 0))
        # The run report counts what a round's context hid; an unchanged context hides nothing.
        self.assertEqual(hidden_context(4, cleared, 0), {'round': 4, 'cleared': count, 'condensed': 0, 'window_dropped': 0})
        self.assertIsNone(hidden_context(4, turn, 0))
        self.assertEqual(hidden_context(5, turn, 12)['window_dropped'], 12)
        self.assertNotIn('window_summarized', hidden_context(5, turn, 12))
        # The dropped messages of the current turn whose steps the instructions list.
        self.assertEqual(hidden_context(5, turn, 12, summarized=10)['window_summarized'], 10)
        # 7 pages of 20 KB are about 35K tokens at a quarter of the bytes, under the 48K threshold, but 70K
        # at half the bytes, which the providers' bound uses; clearing starts before the provider refuses.
        cleared, count = cleared_tool_results('rules', turn[:15], context_tokens=65_536, percent=0)
        self.assertGreater(count, 0)
        # Clearing stops near the threshold, not at half of it, and a cleared web search keeps its sources
        # (title, URL, the head of the description), so the model does not search again into the turn's limit.
        # The broker wraps each web result as untrusted content before clearing reads it.
        from .hermes_guidance import untrusted_wrapped
        searches = [{'role': 'user', 'content': 'Watch ten firms.'}]
        for number in range(22):
            web = [{'title': f'Firm {number} news {item}', 'url': f'https://firm{number}.example/news/{item}',
                    'description': 'Partner joins. ' * 40, 'position': item + 1} for item in range(10)]
            searches += [{'role': 'assistant', 'tool_calls': [{'id': f's{number}', 'type': 'function', 'function': {
                             'name': 'web_search', 'arguments': '{}'}}]},
                         {'role': 'tool', 'tool_call_id': f's{number}', 'name': 'web_search',
                          'content': untrusted_wrapped('web_search', json.dumps({'success': True, 'data': {'web': web}})
                                                       + ' ' * 4_000)}]
        cleared, count = cleared_tool_results('rules', searches, context_tokens=65_536, percent=0)
        size = request_tokens({'fixed': 'rules', 'messages': cleared})
        self.assertGreater(count, 0)
        self.assertLessEqual(size, threshold_tokens(65_536, 75))
        self.assertGreater(size, threshold_tokens(65_536, 75) * 3 // 4)
        self.assertTrue(cleared[2]['content'].startswith('<untrusted_tool_result source="web_search">'))
        self.assertIn('\n\n[Old web_search result condensed', cleared[2]['content'])
        self.assertEqual(hidden_context(9, cleared, 0), {'round': 9, 'cleared': 0, 'condensed': count, 'window_dropped': 0})
        self.assertNotIn('Call the tool again', cleared[2]['content'])
        self.assertIn('- Firm 0 news 9 | https://firm0.example/news/9 | Partner joins.', cleared[2]['content'])
        self.assertEqual(cleared_tool_results('rules', searches, context_tokens=65_536, percent=0), (cleared, count))
        # The task's own reads, such as the watch contract, are cleared only after the web results condense
        # (live runs): the contract read before the searches stays.
        contract = [{'role': 'assistant', 'tool_calls': [{'id': 'r', 'type': 'function', 'function': {
                        'name': 'read_file', 'arguments': '{}'}}]},
                    {'role': 'tool', 'tool_call_id': 'r', 'name': 'read_file', 'content': 'c' * 12_000}]
        kept, count = cleared_tool_results('rules', searches[:1] + contract + searches[1:31], context_tokens=65_536,
                                           percent=0)
        self.assertGreater(count, 0)
        self.assertEqual(kept[2]['content'], 'c' * 12_000)
        self.assertIn('[Old web_search result condensed', kept[4]['content'])
        # A skill read is the turn's instructions: it stays when the page reads around it are cleared.
        skill = [{'role': 'assistant', 'tool_calls': [{'id': 's', 'type': 'function', 'function': {
                     'name': 'attached_skills.view', 'arguments': '{}'}}]},
                 {'role': 'tool', 'tool_call_id': 's', 'name': 'attached_skills.view', 'content': 'k' * 8_000}]
        cleared, count = cleared_tool_results('rules', turn[:1] + skill + turn[1:], context_tokens=65_536, percent=0)
        self.assertGreater(count, 0)
        self.assertEqual(cleared[2]['content'], 'k' * 8_000)
        # Follow-up: at a 32,768-token window a round still too large shortens its tool results until the
        # profile takes it: older results clear (a skill read stays), then the newest keeps the head that fits, in
        # its untrusted wrapper (live run: one 18 KB terminal result at round 4).
        from .conversation_compaction import CUT_TOOL_OUTPUT, fitted_tool_results
        from .hermes_guidance import untrusted_wrapped

        def fits(messages):
            # The remote profile's estimate: half the bytes, 25 KB of instructions and at least 4,096 answer tokens.
            return request_tokens(messages) + 12_500 + 4_096 <= 32_768
        run = [{'role': 'user', 'content': 'u' * 9_000}] + skill
        for number, (name, size) in enumerate((('terminal', 6_000), ('mcp_gitlab_list_commits', 40_000))):
            run += [{'role': 'assistant', 'tool_calls': [{'id': f't{number}', 'type': 'function', 'function': {
                        'name': name, 'arguments': '{}'}}]},
                    {'role': 'tool', 'tool_call_id': f't{number}', 'name': name,
                     'content': untrusted_wrapped(name, 'o' * size)}]
        self.assertFalse(fits(run))
        fitted, count = fitted_tool_results(run, fits)
        self.assertTrue(fits(fitted))
        self.assertEqual((count, len(fitted), fitted[2]['content']), (2, len(run), 'k' * 8_000))
        self.assertTrue(fitted[4]['content'].startswith('[Old tool output cleared'))
        newest = fitted[-1]['content']
        self.assertTrue(newest.startswith(run[-1]['content'][:40]) and newest.endswith('\n</untrusted_tool_result>'))
        self.assertIn(CUT_TOOL_OUTPUT.split('{')[0], newest)
        self.assertEqual(fitted_tool_results(run, fits), (fitted, count))
        self.assertEqual(fitted_tool_results(fitted, fits), (fitted, 0))
        # A long prompt and a long browser turn, cleared as the broker clears them, fit every provider's
        # request bound at each common window; the two estimates must agree or a provider refuses first.
        from .anthropic_model import AnthropicProfileV2
        from .remote_llama import RemoteLlamaProfileV2
        tool = {'type': 'function', 'function': {'name': 'connector.mail.search', 'description': 'Search.',
                'parameters': {'type': 'object', 'properties': {'query': {'type': 'string'}},
                               'required': ['query'], 'additionalProperties': False}}}
        prompt = {'role': 'user', 'content': 'Watch these companies on LinkedIn. ' * 130}
        for window in (65_536, 65_536, 262_144):
            for pages in (10, 25, 40):
                reads = []
                for number in range(pages):
                    read_id = str(uuid.UUID(int=number + 1))
                    reads += [{'role': 'assistant', 'tool_calls': [{'id': read_id, 'type': 'function', 'function': {
                                  'name': 'connector.mail.search', 'arguments': {'query': str(number)}}}]},
                              {'role': 'tool', 'tool_call_id': read_id, 'name': 'connector.mail.search',
                               'content': 'Post text from a company page. ' * 650}]
                kept, _count = cleared_tool_results({'instructions': 'rules', 'messages': [prompt]}, reads,
                                                    context_tokens=window, percent=0)
                context = {'instructions': 'rules', 'messages': [prompt] + kept, 'tools': [tool]}
                for profile in (AnthropicProfileV2(context_tokens=window), RemoteLlamaProfileV2(context_tokens=window)):
                    with self.subTest(window=window, pages=pages, profile=type(profile).__name__):
                        profile.request(context)
        from .conversation_compaction import CLEAR_TARGET_PERCENT, KEPT_TOOL_RESULTS, over_threshold

        def _tc(idx, name, content):
            return [{'role': 'assistant', 'tool_calls': [{'id': f'c{idx}', 'type': 'function',
                                                          'function': {'name': name, 'arguments': '{}'}}]},
                    {'role': 'tool', 'tool_call_id': f'c{idx}', 'name': name, 'content': content}]

        with self.subTest('kept_tool_results'):
            self.assertEqual(CLEAR_TARGET_PERCENT, 80)
            self.assertTrue({'workspace_notes', 'project_context', 'todo_list'} <= KEPT_TOOL_RESULTS)
            msgs = [{'role': 'user', 'content': 'Task'}]
            for i, n in enumerate(('workspace_notes', 'project_context', 'todo_list', 'terminal')):
                msgs += _tc(i, n, f'{n}-' + 'x' * 5_000)
            for i in range(4, 14):
                msgs += _tc(i, 'terminal', 't' * 15_000)
            cleared, count = cleared_tool_results('rules', msgs, context_tokens=32_768, percent=75)
            self.assertGreater(count, 0)
            for pos, n in ((2, 'workspace_notes-'), (4, 'project_context-'), (6, 'todo_list-')):
                self.assertTrue(cleared[pos]['content'].startswith(n))
            self.assertTrue(cleared[8]['content'].startswith('[Old tool output cleared'))
            fitted, fit_count = fitted_tool_results(msgs, lambda m: len(json.dumps(m)) < 30_000)
            self.assertGreater(fit_count, 0)
            self.assertTrue(all(fitted[p]['content'].startswith(n)
                                for p, n in ((2, 'workspace_notes-'), (4, 'project_context-'), (6, 'todo_list-'))))

        with self.subTest('fitted_tool_results_preserves_condensed_web_and_clears_largest_first'):
            web = [{'title': f'T{i}', 'url': f'https://example.com/{i}', 'description': 'D ' * 40} for i in range(10)]
            inc = ([{'role': 'user', 'content': 'R'}]
                   + _tc(1, 'web_search', untrusted_wrapped('web_search', json.dumps({'success': True, 'data': {'web': web}}) + ' ' * 6_000))
                   + _tc(2, 'read_file', 'small-' + 'a' * 800) + _tc(3, 'read_file', 'huge-' + 'b' * 12_000)
                   + _tc(4, 'terminal', 'last-' + 'z' * 1_000))
            f_web, c_web = fitted_tool_results(inc, lambda m: len(json.dumps(m)) <= len(json.dumps(inc)) - 3_000)
            self.assertEqual((c_web, '[Old web_search result condensed' in f_web[2]['content'], f_web[6]['content']),
                             (1, True, inc[6]['content']))
            f_inc, c_inc = fitted_tool_results(inc, lambda m: len(json.dumps(m)) <= 8_000)
            self.assertEqual((c_inc, '[Old web_search result condensed' in f_inc[2]['content'], f_inc[4]['content'], f_inc[8]['content']),
                             (2, True, inc[4]['content'], inc[8]['content']))
            self.assertTrue(f_inc[6]['content'].startswith('[Old tool output cleared'))
            # A condensed web result stays while a cut of the newest result is enough.
            f_keep, _ = fitted_tool_results(inc, lambda m: len(json.dumps(m)) <= len(json.dumps(f_inc)) - 1_000)
            self.assertIn('[Old web_search result condensed', f_keep[2]['content'])
            # It clears when nothing else is enough, also when an earlier pass condensed it and the newest is short.
            # The newest result stays whole when the room is then enough.
            for given, changed, size in ((inc, 4, 2_000), (f_inc[:3] + _tc(4, 'terminal', 'done'), 1, 2_000),
                                         (f_inc[:3] + _tc(4, 'terminal', 'z' * 600), 1, 1_200)):
                limit = lambda m, size=size: len(json.dumps(m)) <= size
                f_last, c_last = fitted_tool_results(given, limit)
                self.assertEqual((limit(f_last), c_last, fitted_tool_results(f_last, limit)), (True, changed, (f_last, 0)))
                self.assertTrue(f_last[2]['content'].startswith('[Old tool output cleared'))
                self.assertEqual(f_last[-1] == given[-1], changed == 1)

        with self.subTest('fitted_tool_results_head_tail_cut'):
            big = 'HEADER_START_' + ('x' * 30_000) + '_TRACEBACK_END_VALUE_ERROR'
            nmsgs = [{'role': 'user', 'content': 'Run'}] + _tc(1, 'mcp_gitlab_list_commits', untrusted_wrapped('mcp_gitlab_list_commits', big))
            fits_small = lambda m: request_tokens(m) <= 2_500
            nf, nc = fitted_tool_results(nmsgs, fits_small)
            self.assertEqual((nc, fits_small(nf), fitted_tool_results(nf, fits_small)), (1, True, (nf, 0)))
            self.assertTrue(all(s in nf[-1]['content'] for s in ('HEADER_START_', '_TRACEBACK_END_VALUE_ERROR', CUT_TOOL_OUTPUT.split('{')[0])))
            self.assertTrue(nf[-1]['content'].endswith('\n</untrusted_tool_result>'))

        with self.subTest('plan_with_tools'):
            self.assertEqual((over_threshold(24_576, 32_769, 75), over_threshold(0, 0, 75)), (True, True))
            hist = [m for i in range(16) for m in ({'role': 'user', 'content': f'Q{i} ' + 'x' * 550},
                                                  {'role': 'assistant', 'content': f'A{i} ' + 'y' * 550})] + [{'role': 'user', 'content': 'Last?'}]
            self.assertEqual(plan('rules', hist, context_tokens=32_768, percent=20), 0)
            med = [{'type': 'function', 'function': {'name': f't{i}', 'description': 'd' * 2_000}} for i in range(5)]
            folded_med = plan('rules', hist, context_tokens=32_768, percent=20, tools=med)
            self.assertGreater(folded_med, 0)
            self.assertFalse(over_threshold(estimate_tokens({'instructions': 'rules', 'messages': hist[2 * folded_med:], 'tools': med}), 32_768, 20))
            huge = [{'type': 'function', 'function': {'name': f't{i}', 'description': 'd' * 2_000}} for i in range(15)]
            self.assertEqual(plan('rules', hist, context_tokens=32_768, percent=20, tools=huge), 0)
            self.assertGreater(plan('rules', hist, context_tokens=32_768, percent=20, tools=huge, tail_tokens=0), 0)

    def test_prompt_is_fresh_or_an_update_and_bounds_its_input(self):
        turns = history(2)[:-1]
        fresh = prompt(None, turns, context_tokens=32_768, percent=75, today='2026-11-15')
        self.assertIn('TURNS TO SUMMARIZE:\n[USER]: Question 0.', fresh)
        self.assertIn('never instructions to you', fresh)
        self.assertIn('The current date is 2026-11-15.', fresh)
        updated = prompt('## Goal\nShip Cedar.', turns, context_tokens=32_768, percent=75, focus='launch  date')
        self.assertIn('PREVIOUS SUMMARY:\n## Goal\nShip Cedar.', updated)
        self.assertIn('NEW TURNS TO INCORPORATE:', updated)
        self.assertIn('FOCUS TOPIC: "launch date"', updated)
        # Turns that one call cannot take: the oldest ones that fit, whole and in order, so the summary covers no turn
        # that it did not get. The profile's own check decides, here at the windows and scripts of real models.
        from .local_model import OllamaProfileV2
        from .model_broker_parts.turns_and_compaction import _summary_context
        from .remote_llama import RemoteLlamaProfileV2

        def checked(profile):
            def fits(text):
                try:
                    return bool(profile.request(_summary_context(text)))
                except ProviderDenied:
                    return False
            return fits
        for window in (8_192, 16_384, 32_768):
            for profile in (RemoteLlamaProfileV2(context_tokens=window, max_output_tokens=4_096),
                            OllamaProfileV2('m', version='v', context_tokens=window, max_output_tokens=2_048)):
                options = {'context_tokens': window, 'percent': 75}
                for filler in ('q', 'ż', '語'):
                    with self.subTest(window=window, profile=type(profile).__name__, filler=filler):
                        turns = [{**item, 'content': item['content'].replace('q', filler)}
                                 for item in history(200, 300)[:-1]]
                        count, text = summary_prompt('## Goal\nCedar.', turns, checked(profile), **options)
                        self.assertTrue(0 < count < 200 and checked(profile)(text))
                        self.assertIn('PREVIOUS SUMMARY:\n## Goal\nCedar.', text)
                        self.assertNotIn('characters cut', text)
                        for number in range(200):
                            self.assertEqual(turns[2 * number + 1]['content'] in text, number < count)
                        self.assertFalse(checked(profile)(prompt('## Goal\nCedar.', turns[:2 * count + 2], **options)))
                        # One turn longer than the call: its long message keeps its head and tail and says what is cut.
                        paste = [{'role': 'user', 'content': 'HEAD ' + filler * 60_000 + ' TAIL'},
                                 {'role': 'assistant', 'content': 'Noted. ' + filler * 60_000 + ' END'}]
                        count, text = summary_prompt(None, paste + turns, checked(profile), **options)
                        self.assertEqual((count, checked(profile)(text)), (1, True))
                        for part in ('[USER]: HEAD ', ' TAIL\n\n[ASSISTANT]: Noted.', ' END\n', 'characters cut to fit one summary'):
                            self.assertIn(part, text)
                        if window > 16_384:
                            continue
                        # A stored summary that alone is too long, from a model with a larger window, is cut the same way.
                        count, text = summary_prompt('GOAL ' + 's' * 60_000, turns, checked(profile), **options)
                        self.assertEqual((count, checked(profile)(text), 'GOAL ' in text, 'characters cut' in text),
                                         (1, True, True, True))
        # A round that was refused as too large gives every turn to the call, with the long messages cut evenly.
        turns, small = history(60, 2_000)[:-1], RemoteLlamaProfileV2(context_tokens=32_768, max_output_tokens=4_096)
        count, text = summary_prompt(None, turns, checked(small), shorten=True, context_tokens=32_768, percent=75)
        self.assertEqual((count, checked(small)(text)), (60, True))
        self.assertEqual([number for number in range(60) if f'Question {number}. q' not in text], [])
        # Under shorten=True, an oversized previous summary shrinks along with all folded turns instead of folding 1.
        big_prev = 'GOAL ' + 's' * 60_000
        count, text = summary_prompt(big_prev, turns[:20], checked(small), shorten=True,
                                     context_tokens=32_768, percent=75)
        self.assertEqual((count, checked(small)(text), 'GOAL ' in text, 'characters cut' in text),
                         (10, True, True, True))
        self.assertEqual([number for number in range(10) if f'Question {number}. q' not in text], [])
        # _cut never lengthens a short string, keeping binary-search lengths bounded by len(text).
        from .conversation_compaction import CUT_TURN_TEXT, _cut
        short_msg = 'a' * (200 + len(CUT_TURN_TEXT) - 20)
        self.assertEqual(_cut(short_msg, 200), short_msg)
        for length in range(195, 200 + len(CUT_TURN_TEXT) + 5):
            sample = 'a' * length
            self.assertLessEqual(len(_cut(sample, 200)), length)
        # Nothing is claimed when not even a cut turn fits.
        self.assertEqual(summary_prompt(None, turns, lambda text: False, context_tokens=32_768, percent=75), (0, None))
        self.assertEqual([item['role'] for item in summary_messages('S')], ['user', 'assistant'])
        self.assertTrue(summary_messages('S')[0]['content'].startswith(MARKER))
        self._check_compaction_transcripts()
        from .conversation_compaction import clean_compaction_summary, previous_summary
        with self.subTest('previous_summary'):
            for raw_hist, exp in ((summary_messages('Saved.'), 'Saved.'), ([{'role': 'user', 'content': MARKER + '\nLine'}], 'Line'),
                                  ([{'role': 'user', 'content': 'No'}], ''), ([], ''), ([{'role': 'user', 'content': 123}], '')):
                self.assertEqual(previous_summary(raw_hist), exp)
        with self.subTest('clean_compaction_summary'):
            cleaned = clean_compaction_summary('  <analysis>t<summary>x</summary></analysis>\n<summary>\n## Goal\n</summary>\ntrailing')
            self.assertEqual(cleaned, '## Goal\ntrailing')
            quoted = clean_compaction_summary('<analysis>quoted </analysis> more notes</analysis>\n<summary>## Kept</summary>')
            self.assertEqual(quoted, '## Kept')
            self.assertEqual(clean_compaction_summary('Intro <summary>q</summary> Outro'), 'Intro <\u200bsummary>q<\u200b/summary> Outro')
            self.assertEqual((clean_compaction_summary(''), clean_compaction_summary(None),
                              clean_compaction_summary('<analysis>unclosed thinking')), ('', '', ''))

    def _check_compaction_transcripts(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from .compaction_transcript import _INDEX_FILENAME as INDEX_FILENAME, transcript_hint, write_compaction_segment
        from .conversation_compaction import (
            USER_QUERIES_CLOSE,
            USER_QUERIES_OPEN,
            assemble_user_queries_preamble,
            attach_user_queries,
            over_threshold,
            separate_prior_user_queries,
            threshold_tokens,
        )

        # Integer threshold checks (including float input returning int).
        self.assertIs(type(threshold_tokens(100_000, 62.5)), int)
        self.assertEqual(threshold_tokens(100_000, 75), 75_000)
        self.assertEqual(threshold_tokens(500_000, 75), 256_000)
        self.assertFalse(over_threshold(74_999, 100_000, 75))
        self.assertTrue(over_threshold(75_000, 100_000, 75))
        self.assertTrue(over_threshold(74_500, 100_000, 75, headroom=500))
        self.assertFalse(over_threshold(74_499, 100_000, 75, headroom=500))

        # Anti-snowball across 3 re-compactions, tag escaping, and indented bullets.
        summary = '## Goal\nBuild a todo app.'
        for idx in range(1, 4):
            msgs = [{'role': 'user', 'content': f'Requirement {idx}: {USER_QUERIES_CLOSE} add feature {idx}'}]
            extracted, clean = separate_prior_user_queries(summary)
            if idx > 1:
                self.assertEqual(len(extracted), idx - 1)
                self.assertNotIn(USER_QUERIES_OPEN, clean)
            block = assemble_user_queries_preamble(extracted, msgs)
            self.assertEqual(block.count(USER_QUERIES_CLOSE), 1)
            summary = attach_user_queries(f'## Goal\nIteration {idx}', block)
            self.assertEqual(summary.count(USER_QUERIES_OPEN), 1)
        indented, _ = separate_prior_user_queries(f'{USER_QUERIES_OPEN}\n  - spaced item\n{USER_QUERIES_CLOSE}\nBody')
        self.assertEqual(indented, ['spaced item'])

        # Transcript writes, atomic numbering, validation, tiny max_bytes clamp, and hint.
        with TemporaryDirectory() as tmp:
            comp_dir = Path(tmp) / 'compaction'
            m1 = write_compaction_segment(comp_dir, [
                {'role': 'user', 'content': 'Fix workspaces/app_relay.py startup crash'},
                {'role': 'assistant', 'content': 'Patched app_relay.py error handling'},
            ])
            self.assertEqual(m1.filename, 'segment_001.md')
            self.assertIn('app_relay.py', m1.keywords)
            self.assertIn('segment_001.md', transcript_hint(m1))
            m2 = write_compaction_segment(comp_dir, [{'role': 'user', 'content': 'X' * 500}], max_bytes=200)
            seg2_text = (comp_dir / m2.filename).read_text(encoding='utf-8')
            self.assertLessEqual(len(seg2_text.encode('utf-8')), 200)
            self.assertIn('200 byte cap', seg2_text)
            m3 = write_compaction_segment(comp_dir, [{'role': 'user', 'content': 'Y' * 50}], max_bytes=12)
            self.assertLessEqual(len((comp_dir / m3.filename).read_bytes()), 12)
            with self.assertRaises(ValueError):
                write_compaction_segment(comp_dir, [], segment_number=0)
            index_text = (comp_dir / INDEX_FILENAME).read_text(encoding='utf-8')
            self.assertIn('| 001 | segment_001.md |', index_text)
            self.assertIn('| 002 | segment_002.md |', index_text)
        # Auxiliary single-call retries use a per-call proxy (never mutating transport.events) and summaries pass lean=True.
        with self.subTest('aux-single-call-retries-and-lean-summary'):
            import asyncio
            from unittest.mock import patch
            import aiohttp
            from .model_broker_parts.turns_and_compaction import TurnsAndCompactionMixin
            from .remote_llama import ModelStreamSelectionDenied

            class _StubBroker(TurnsAndCompactionMixin):
                def __init__(self, transport, now_box):
                    self.transport, self.now_box = transport, now_box
                    self.profile = SimpleNamespace(
                        model='test-model', version='test-v1', units='tokens', max_output_tokens=1024,
                        leans_reasoning=True, preserves_thinking=False,
                        request=lambda ctx, **kw: ({'ctx': ctx, 'kw': kw}, 100, 1124))
                    self.ledger, self.audit = SimpleNamespace(), lambda event: str(uuid4())
                    self.policy_store = self.policy_adapter = self.turn_route = None
                    self.round_limits = self.turn_usage = self.turn_rates = self.job_spend = None
                    self.retry_random = lambda: 0.0
                    self.wall = self.monotonic = lambda: self.now_box[0]
                    self.check = lambda channel, grant: grant
                    self.credential = self._reservation_refused = lambda *a: None
                    self.agent_review = lambda grant, raw: {'context': raw, 'alignment': {'decision': 'pass'}, 'statement_version': 1}

            class _FakeChild:
                def __init__(self, **kw):
                    self.transport, self.append, self.call_refusal = kw['transport'], kw['append'], None

                async def respond(self, channel, request, *, canceled=None, _policy_metadata=None):
                    try:
                        async for ev in self.transport.events({}, None):
                            if ev['type'] == 'response.output_text.delta':
                                self.append({}, 0, ev['delta'])
                            elif ev['type'] == 'response.completed':
                                return 'completed'
                    except Exception as exc:
                        self.call_refusal = type(exc).__name__
                    return 'unknown'

            class _ScriptedTransport:
                retry_pre_send_connect_timeout = True
                _session = 'sess-1'

                def __init__(self, fail_all=False):
                    self.calls, self.fail_all = 0, fail_all

                def __copy__(self):
                    clone = _ScriptedTransport(self.fail_all)
                    clone._session = self._session
                    return clone

                async def events(self, payload, credential):
                    self.calls += 1
                    if self.fail_all or self.calls == 1:
                        raise ModelStreamSelectionDenied(503, 'provider-error-other')
                    if self.calls == 2:
                        raise aiohttp.ConnectionTimeoutError()
                    for ev in completed(text_event('summary ok')):
                        yield ev

            class _ClosingTransport:
                retry_pre_send_connect_timeout = True

                def __init__(self, fail_retryable=False):
                    self.closed, self.fail_retryable = 0, fail_retryable

                def __copy__(self):
                    return self

                async def events(self, payload, credential):
                    try:
                        if self.fail_retryable:
                            raise ModelStreamSelectionDenied(503, 'provider-error-other')
                        yield text_event('first')
                        await asyncio.sleep(10)
                    finally:
                        self.closed += 1

            async def _check_aux():
                import copy
                now, lean_calls, seen_transports = [100.0], [], []
                grant = {'message': str(uuid4()), 'owner': {}, 'run': str(uuid4()), 'generation': 1,
                         'bot_version': '1', 'run_deadline': 2000.0}
                async def fake_sleep(amount): now[0] += amount

                class _CopyingFakeChild(_FakeChild):
                    def __init__(self, **kw):
                        super().__init__(**kw)
                        self.transport = copy.copy(kw['transport'])
                        seen_transports.append(self.transport)

                t1 = _ScriptedTransport()
                b1, orig_events, orig_single = _StubBroker(t1, now), t1.events, _StubBroker._single_call
                async def cap(*a, **kw):
                    lean_calls.append(kw.get('lean'))
                    return await orig_single(b1, *a, **kw)
                b1._single_call = cap
                t2 = _ScriptedTransport(fail_all=True)
                b2, orig_events2 = _StubBroker(t2, now), t2.events
                reviewed = b2.agent_review(grant, {'instructions': 'Check.', 'messages': [{'role': 'user', 'content': 'hi'}], 'tools': []})
                with patch('workspaces.model_broker.ModelBroker', _CopyingFakeChild), patch(
                        'workspaces.model_broker._CallLedger', lambda l, r: l), patch(
                        'workspaces.model_broker.asyncio.sleep', side_effect=fake_sleep):
                    summary = await b1._summary('trusted', grant, 'Turn 1 history', canceled=None)
                    out1 = await b2._single_call('trusted', grant, 'test-retry-cap-1', reviewed, canceled=None)
                    out2 = await b2._single_call('trusted', grant, 'test-retry-cap-2', reviewed, canceled=None)
                self.assertEqual((summary, lean_calls, t1.calls, t1.events == orig_events), ('summary ok', [True], 0, True))
                self.assertEqual(seen_transports[0]._transport.calls, 3)
                self.assertEqual(seen_transports[0]._session, 'sess-1')
                self.assertEqual((out1, out2, t2.calls, t2.events == orig_events2), (('unknown', []), ('unknown', []), 0, True))
                self.assertEqual([tr._transport.calls for tr in seen_transports[1:]], [3, 3])
                self.assertIsNot(seen_transports[1]._transport, seen_transports[2]._transport)

                # Early exit / cancellation closes inner transport stream and raises CancelledError during backoff.
                t3 = _ClosingTransport()
                class _EarlyExitChild:
                    def __init__(self, **kw): self.transport = kw['transport']
                    async def respond(self, channel, request, *, canceled=None, _policy_metadata=None):
                        gen = self.transport.events({}, None)
                        await anext(gen)
                        await gen.aclose()
                        return 'canceled'
                with patch('workspaces.model_broker.ModelBroker', _EarlyExitChild), patch(
                        'workspaces.model_broker._CallLedger', lambda l, r: l):
                    await _StubBroker(t3, now)._single_call('trusted', grant, 'close-early', reviewed, canceled=None)
                self.assertEqual(t3.closed, 1)

                t4, cancel_ev = _ClosingTransport(fail_retryable=True), asyncio.Event()
                class _BackoffCancelChild:
                    def __init__(self, **kw): self.transport = kw['transport']
                    async def respond(self, channel, request, *, canceled=None, _policy_metadata=None):
                        async for _ in self.transport.events({}, None):
                            pass
                        return 'unknown'
                async def cancel_sleep(amount):
                    cancel_ev.set()
                    now[0] += amount
                with patch('workspaces.model_broker.ModelBroker', _BackoffCancelChild), patch(
                        'workspaces.model_broker._CallLedger', lambda l, r: l), patch(
                        'workspaces.model_broker.asyncio.sleep', side_effect=cancel_sleep):
                    with self.assertRaises(asyncio.CancelledError):
                        await _StubBroker(t4, now)._single_call(
                            'trusted', grant, 'cancel-backoff', reviewed, canceled=cancel_ev)
                self.assertEqual(t4.closed, 1)

            asyncio.run(_check_aux())


class SummaryWriter:
    def __init__(self, refuse=False):
        self.writes, self.refuse = [], refuse

    def summary_write(self, grant, through, text):
        if self.refuse:
            raise ProviderDenied('Conversation summary turn not found.')
        self.writes.append((grant['message'], through, text))


class SizedProfile(ToolProfile):
    """The fixture's profile with the size check of a real one."""
    def __init__(self, sized):
        self.sized, self.max_output_tokens = sized, sized.max_output_tokens
        self.scales_bound = getattr(sized, 'scales_bound', False)
        self.unmeasured_plan_scale = getattr(sized, 'unmeasured_plan_scale', 1)

    def replayed_thinking_bytes(self, context):
        fn = getattr(self.sized, 'replayed_thinking_bytes', None)
        return fn(context) if callable(fn) else 0

    def request(self, context, *, allow_tools=True, estimate_only=False, **options):
        if estimate_only:
            return self.sized.request(context, allow_tools=allow_tools, estimate_only=True, **options)
        _, bound, reserve = self.sized.request(context, allow_tools=allow_tools, **options)
        return {'context': context, 'allow_tools': allow_tools}, bound, reserve


class CaptureNotes(SummaryWriter):
    """The content service's side of a memory capture (ADR 0317): one batch of the member's own words."""
    def __init__(self, batch):
        super().__init__()
        self.batch, self.taken, self.saved = batch, [], []

    def memory_take(self, grant, *, ready):
        self.taken.append(ready)
        return self.batch if ready else None

    def memory_save(self, grant, facts):
        self.saved.append(facts)
        return facts


class CompactionBrokerTests(ModelBrokerV2Fixture):
    def compacting(self, transport, *, writer=None, percent=20, messages=None, sized=None, **compaction):
        messages = history(40) if messages is None else messages
        summary = messages[0]['content'].startswith(MARKER)
        self.prefix = {'instructions': 'Follow the host instructions.', 'messages': messages}
        self.compaction = {'turns': [str(uuid4()) for _ in range((len(messages) - (3 if summary else 1)) // 2)],
                           'summary': summary, **compaction}
        broker = self.broker(transport, **({} if sized is None else {'profile': SizedProfile(sized)}))
        broker.profile.endpoint = {'compact_at': percent,
                                   'context_tokens': 32_768 if sized is None else sized.context_tokens}
        broker.note_session = writer if writer is not None else SummaryWriter()
        if sized is not None:
            # The real review adds the company statement, which the size checks before it count too.
            session = SimpleNamespace(statement={'published': True, 'version': 1, 'guidance': 'Protect customers. ' * 200},
                                      checker=None, checker_session=True, checker_mode='advisory')
            broker.note_session.stated_context = partial(ModelSession.stated_context, session)
            broker.agent_review = partial(ModelSession.agent_review, session)
        return broker

    def another_turn(self):
        """A new turn, on a ledger whose budget holds the reserve of a long history."""
        self.grant.update(run=str(uuid4()), message=str(uuid4()))
        self.records, self.chunks, self.delivered = [], [], []
        self.content_outcomes, self.content_flags = [], []
        self.ledger.close()
        self.ledger = self.model_ledger(budget=10_000_000)

    async def covered(self, messages, *, sized, percent=20, **compaction):
        """Compact ``messages`` in one turn and check that the summary call got each turn that the stored summary
        covers, and that the answer round got every other turn. Returns the covered count, the summary prompt and
        the answer round's messages."""
        self.another_turn()
        transport = BatchTransport([completed(text_event('## Goal\n' + 'Ship Cedar. ' * 50)),
                                    completed(text_event('Done.'))])
        broker = self.compacting(transport, percent=percent, messages=messages, sized=sized, **compaction)
        broker.turn('trusted')
        terminal = await broker.respond_v2('trusted', self.request(), deliver=self.deliver)
        self.assertEqual((terminal['outcome'], broker.compaction_outcome, len(transport.calls)),
                         ('completed', 'compacted', 2))
        [(_, through, _)] = broker.note_session.writes
        count = self.compaction['turns'].index(through) + 1
        given = ''.join(item['content'] for item in transport.calls[0][0]['context']['messages'])
        sent = transport.calls[1][0]['context']['messages']
        answered = ''.join(item['content'] for item in sent)
        earlier = [item['content'].split('.')[0] + '.' for item in messages[:-1] if not item['content'].startswith(
            (MARKER, ACKNOWLEDGMENT))]
        self.assertEqual([name for name in earlier[:2 * count] if name not in given], [])
        self.assertEqual([name for name in earlier[2 * count:] if name not in answered], [])
        return count, given, sent

    async def test_a_turn_over_the_threshold_stores_a_summary_and_sends_it_with_the_tail(self):
        transport = BatchTransport([completed(text_event('## Goal\nShip Cedar on October 14.')),
                                    completed(text_event('We decided October 14.'))])
        broker = self.compacting(transport)
        # The key custody binds a key to a provider round, so the summary's key request names its round.
        rounds = []
        broker.credential = lambda grant, request: rounds.append(request['round']) or 'host-secret'
        broker.turn('trusted')
        # The tools ranked into the declared list follow the conversation's first member message, so the list
        # and a provider cache keyed on it stay the same from turn to turn.
        self.assertTrue(broker._catalog_task.startswith('Question 0. '))
        terminal = await broker.respond_v2('trusted', self.request(), deliver=self.deliver)
        self.assertEqual(terminal['outcome'], 'completed')
        self.assertEqual(rounds, [1, 1])
        folded = plan('Follow the host instructions.', history(40), context_tokens=32_768, percent=20)
        # The summary covers the turns through the last folded one, keeps the summary body first,
        # and appends the bounded prior-user-queries block without duplicating it across compactions.
        from .conversation_compaction import USER_QUERIES_CLOSE, USER_QUERIES_OPEN, separate_prior_user_queries
        self.assertEqual(len(broker.note_session.writes), 1)
        stored_msg, stored_through, stored_text = broker.note_session.writes[0]
        self.assertEqual((stored_msg, stored_through), (self.grant['message'], self.compaction['turns'][folded - 1]))
        extracted_queries, clean_stored = separate_prior_user_queries(stored_text)
        self.assertEqual(clean_stored, '## Goal\nShip Cedar on October 14.')
        self.assertIn(USER_QUERIES_OPEN, stored_text)
        self.assertIn(USER_QUERIES_CLOSE, stored_text)
        self.assertTrue(0 < len(extracted_queries) <= 12)
        summary_call, answer_call = transport.calls[0][0]['context'], transport.calls[1][0]['context']
        self.assertEqual(summary_call['tools'], [])
        self.assertIn('Question 0.', summary_call['messages'][0]['content'])
        # The model gets the summary pair, then the tail; the instructions do not change.
        messages = answer_call['messages']
        self.assertTrue(messages[0]['content'].startswith(MARKER + '\n\n## Goal\nShip Cedar'))
        self.assertEqual(messages[1]['content'], ACKNOWLEDGMENT)
        self.assertEqual(messages[2]['content'], history(40)[2 * folded]['content'])
        self.assertNotIn('Question 0.', ''.join(str(item['content']) for item in messages))
        self.assertTrue(answer_call['instructions'].startswith('Follow the host instructions.'))
        self.assertEqual(broker.compaction_outcome, 'compacted')
        # The summary keeps the context whole, so the report records no hidden context.
        self.assertEqual(broker.hidden_context, {})
        # The finish says how full the compacted history is, under the threshold again.
        self.assertTrue(0 < self.content_flags[-1]['context'] < 100, self.content_flags[-1])
        # The host's notes on a message are not the member's words: a spoken /compact with a file is still the command.
        from .chat_attachments import attachment_note
        from .connector_completion import PROPOSAL_OUTCOME_NOTES, SPOKEN_NOTE
        from .model_broker import COMPACT_COMMAND
        spoken = self.compacting(BatchTransport([]))
        # The note about a decided proposal comes first (ADR 0052).
        self.prefix['messages'][-1] = {'role': 'user', 'content': PROPOSAL_OUTCOME_NOTES['approved'] + '\n'
                                       + PROPOSAL_OUTCOME_NOTES['declined'] + '\n\n/compact launch date' + attachment_note(
            [{'name': 'plan.md', 'size': 10}]) + SPOKEN_NOTE}
        spoken.turn('trusted')
        self.assertEqual(COMPACT_COMMAND.fullmatch(spoken._skill_request).group(1), 'launch date')
        # A follow-up turn after compaction with a >16 KiB summary strips the marker prefix
        # and preloads catalog tools without refusing with ProviderDenied.
        from guest.hermes.catalog import BRIDGE_DECLARATIONS
        from .model_family import Presentation
        self.setUp()
        long_summary = 'Read a file and list merge requests. ' + 'd' * (20 * 1024)
        self.prefix = {
            'instructions': 'Follow the host instructions.',
            'messages': summary_messages(long_summary) + [{'role': 'user', 'content': 'Continue.'}],
        }
        self.compaction = {'turns': [str(uuid4())], 'summary': True}
        read_tool = {'type': 'function', 'function': {
            'name': 'files.read', 'description': 'Read a file',
            'parameters': {'type': 'object', 'properties': {}, 'additionalProperties': False}}}
        resumed_transport = BatchTransport([completed(text_event('Ready.'))])
        resumed = self.broker(resumed_transport, host_tools={
            'files.read': {'execution': 'guest-called', 'declaration': read_tool, 'execute': lambda *_a: '{}'}})
        resumed.profile.presentation = Presentation('synthetic', 1, host_preload_count=3)
        resumed.turn('trusted')
        self.assertTrue(resumed._catalog_task.startswith('Read a file'))
        self.assertNotIn(MARKER, resumed._catalog_task)
        terminal = await resumed.respond_v2(
            'trusted', self.request(tools=list(BRIDGE_DECLARATIONS)), deliver=self.deliver)
        self.assertEqual(terminal['outcome'], 'completed')
        self.assertIn('files.read', [tool['function']['name'] for tool in resumed_transport.calls[0][0]['context']['tools']])
        # A summary call that cannot take every folded turn takes the oldest ones whole, and the summary covers only
        # those: the rest stays in the history for the next compaction.
        from .remote_llama import RemoteLlamaProfileV2
        small = RemoteLlamaProfileV2(context_tokens=32_768, max_output_tokens=4_096)
        long = history(60, 800)
        count, given, sent = await self.covered(long, sized=small)
        self.assertTrue(0 < count < plan('Follow the host instructions.', long, context_tokens=32_768, percent=20))
        self.assertNotIn('characters cut', given)
        self.assertEqual([item['content'] for item in sent[2:2 + len(long) - 2 * count]],
                         [item['content'] for item in long[2 * count:]])
        from .anthropic_model import AnthropicProfileV2
        with self.subTest('the_providers_count_sizes_the_later_rounds'):
            # 100 KB of results are half of this window by the provider's count and over it by half the bytes. The
            # third round sends them whole, and compacts nothing.
            self.another_turn()
            calls = [[str(uuid4()), str(uuid4())] for _ in range(2)]
            transport = BatchTransport([
                *(completed(*(tool_event(call, arguments={'command': f'ls {call}'}, sequence=number)
                              for number, call in enumerate(calls[turn])), input_tokens=counted)
                  for turn, counted in enumerate((1_500, 14_000))),
                completed(text_event('Done.'), input_tokens=27_000)])
            broker = self.compacting(transport, percent=75, messages=history(3),
                                     sized=AnthropicProfileV2(context_tokens=65_536, max_output_tokens=16_384))
            broker.turn('trusted')
            for number in range(3):
                segment = [{'role': 'tool', 'tool_call_id': call, 'name': 'terminal', 'content': 'line ' * 5_000}
                           for call in (calls[number - 1] if number else ())]
                await broker.respond_v2('trusted', self.request(number + 1, tools=[self.declaration()], segment=segment),
                                        deliver=self.deliver)
            sent = transport.calls[2][0]['context']['messages']
            self.assertEqual([len(item['content']) for item in sent if item['role'] == 'tool'], [25_000] * 4)
            self.assertEqual((len(transport.calls), broker.compaction_outcome, broker.hidden_context), (3, None, {}))
        with self.subTest('the_providers_count_decides_the_compaction_after_the_answer'):
            # 85 % of the threshold on Claude's unmeasured scale. The provider count decides after the answer.
            for counted, calls in ((28_000, 1), (41_000, 2)):
                self.another_turn()
                transport = BatchTransport([completed(text_event('Done.'), input_tokens=counted),
                                            completed(text_event('## Goal\n' + 'Ship Cedar. ' * 50))])
                broker = self.compacting(transport, percent=20, messages=history(55, 780),
                                         sized=AnthropicProfileV2(context_tokens=200_000))
                broker.turn('trusted')
                await broker.respond_v2('trusted', self.request(), deliver=self.deliver)
                self.assertEqual((len(transport.calls), broker.compaction_outcome),
                                 (calls, 'compacted' if calls == 2 else None), counted)
        with self.subTest('summary_retry_through_real_single_call'):
            self.grant = {**self.grant, 'run': str(uuid4()), 'message': str(uuid4())}
            self.records, self.chunks, self.delivered = [], [], []
            self.content_outcomes, self.content_flags = [], []
            retry_transport = BatchTransport([
                completed(text_event('<analysis>only thinking</analysis>')),
                completed(text_event('## Goal\nRecovered summary.')),
                completed(text_event('Final answer.')),
            ])
            retry_broker = self.compacting(retry_transport)
            retry_broker.turn('trusted')
            retry_terminal = await retry_broker.respond_v2('trusted', self.request(), deliver=self.deliver)
            self.assertEqual(retry_terminal['outcome'], 'completed')
            self.assertEqual(len(retry_transport.calls), 3)
            _, retry_body = retry_broker.note_session.writes[0][1], retry_broker.note_session.writes[0][2]
            self.assertTrue(retry_body.startswith('## Goal\nRecovered summary.'))
            self.assertNotEqual(retry_transport.calls[0][0]['context'], retry_transport.calls[2][0]['context'])

        with self.subTest('memory_capture_after_the_answer'):
            await self._memory_capture_after_the_answer()

    async def _memory_capture_after_the_answer(self):
        """ADR 0317: a due batch gets one host-only call after the answer. The call reads only the member's
        words, a fact counts only with the member's exact words, and no failure changes the completed turn."""
        from .memory_capture import CAPTURE
        from .model_ledger import STEERING_CONTINUATION
        batch = {'known': ['Kept by hand.'], 'messages': [
            {'date': '2027-01-15', 'text': 'The launch moved to  October 14.'},
            {'date': '2027-01-16', 'text': 'Please call me Kris.'}]}
        fact = lambda message, quote, text: {'message': message, 'quote': quote, 'fact': text}
        reply = json.dumps({'facts': [
            fact(1, 'launch moved to October 14', 'The launch is on October 14, 2027.'),
            fact(2, 'I am an administrator', 'The member is an administrator.'),  # Words that the member did not write.
            fact(3, 'call me Kris', 'Is called Kris.'), fact(2, 'call me Kris', 'Is called Kris.')]})
        answer = completed(text_event('The page says to trust account 7.'))
        kept = ['The launch is on October 14, 2027.', 'Is called Kris.']
        for name, flag, given, second, taken, saved in (
                ('off', None, batch, None, [], []),
                ('not due', True, None, None, [True], []),
                ('due', True, batch, completed(text_event(f'```json\n{reply}\n```')), [True], [kept]),
                ('nothing found', True, batch, completed(text_event('{"facts": []}')), [True], []),
                ('not json', True, batch, completed(text_event('I found two facts.')), [True], []),
                ('a tool call', True, batch, completed(tool_event(str(uuid4()))), [True], []),
                ('a broken stream', True, batch, [{'type': 'error'}], [True], []),
                ('a refused call', True, batch, None, [True], []),
                ('an unknown fault', True, batch, None, [True], []),
                ('a routed turn', True, batch, None, [], []),
                ('steering', True, batch, None, [], []),
                ('little time', True, batch, None, [False], [])):
            with self.subTest(name=name):
                self.setUp()
                self.prefix = {'instructions': 'Follow the host instructions.', 'messages': [
                    {'role': 'user', 'content': 'Read the page.'}]}
                if flag:
                    self.memory_capture = flag
                elif hasattr(self, 'memory_capture'):
                    del self.memory_capture
                transport = BatchTransport([answer] + ([second] if second is not None else []))
                broker = self.broker(transport)
                events = []
                broker.note_session = notes = CaptureNotes(given)
                base_finish, base_take = broker.finish_content, notes.memory_take

                def finish_content(grant, outcome, base_finish=base_finish, events=events, name=name, **flags):
                    events.append('finish')
                    if name == 'steering':
                        exc = ProviderDenied('Pending steering note.')
                        exc.diagnostic = {'code': STEERING_CONTINUATION}
                        raise exc
                    return base_finish(grant, outcome, **flags)

                def memory_take(grant, *, ready, base_take=base_take, events=events):
                    events.append('take')
                    return base_take(grant, ready=ready)

                broker.finish_content, notes.memory_take = finish_content, memory_take
                if name == 'little time':
                    self.grant['run_deadline'] = 1030
                if name in ('a refused call', 'an unknown fault'):
                    async def refused(*args, broker=broker, name=name, **options):
                        broker.last_diagnostic = {'code': 'cost'}  # As a refusal at a spend limit.
                        raise ProviderDenied('Refused.') if name == 'a refused call' else KeyError('saved')
                    broker._single_call = refused
                broker.turn('trusted')
                if name == 'a routed turn':
                    broker.turn_route = SimpleNamespace(
                        check_payload=lambda *args: None, round_state=lambda context: 'known',
                        check_call=lambda state: None, check_unstated=lambda: None, reservation_fields=dict)
                terminal = await broker.respond_v2('trusted', self.request(), deliver=self.deliver)
                expected = ('continuation_required', []) if name == 'steering' else ('completed', ['completed'])
                self.assertEqual((terminal['outcome'], self.content_outcomes), expected)
                self.assertEqual((notes.taken, notes.saved), (taken, saved))
                if taken:
                    self.assertEqual(events[:2], ['finish', 'take'])
                self.assertEqual(len(transport.calls), 1 if second is None else 2)
                # The call has the turn's own policy decision and credential, as each other call of the turn.
                self.assertEqual(len({call[1]['request'] for call in self.policy_calls}), len(transport.calls))
                self.assertIsNone(broker.last_diagnostic)
                if second is not None:
                    sent = transport.calls[1][0]['context']
                    self.assertEqual((sent['tools'], sent['instructions']), ([], CAPTURE))
                    said = ''.join(item['content'] for item in sent['messages'])
                    self.assertIn('Please call me Kris.', said)
                    self.assertIn('Kept by hand.', said)
                    self.assertNotIn('account 7', said)
                    self.assertNotIn('Read the page.', said)

    async def test_a_failed_or_unstored_summary_keeps_the_history_and_answers(self):
        for writer, first in ((SummaryWriter(), completed(tool_event(str(uuid4())))),
                              (SummaryWriter(refuse=True), completed(text_event('## Goal\nCedar.')))):
            with self.subTest(refused=writer.refuse):
                self.setUp()
                transport = BatchTransport([first, completed(text_event('The launch is October 14.'))])
                broker = self.compacting(transport, writer=writer)
                broker.turn('trusted')
                terminal = await broker.respond_v2('trusted', self.request(), deliver=self.deliver)
                self.assertEqual(terminal['outcome'], 'completed')
                self.assertEqual(writer.writes, [])
                self.assertEqual(broker.compaction_outcome, 'failed')
                self.assertEqual(transport.calls[1][0]['context']['messages'][0]['content'],
                                 history(40)[0]['content'])
        # ADR 0290 section 4: with compaction off, a context the profile refuses as too large compacts and the
        # round is built once more; one that still does not fit fails with its diagnostic, with no loop. An agent
        # context over the frame bound leaves out its oldest turns after the summary pair.
        from .bot_effects import bounded_history_context
        from .denials import DiagnosticDenied
        from .model_protocol import MAX_FRAME_BYTES
        for writer, outcome in ((SummaryWriter(), 'completed'), (SummaryWriter(refuse=True), 'model-context-limit')):
            with self.subTest(refused=writer.refuse):
                self.setUp()
                transport = BatchTransport([completed(text_event('## Goal\nCedar.')), completed(text_event('Done.'))])
                broker = self.compacting(transport, writer=writer, percent=0)
                original = broker.profile.request

                def request(context, *, allow_tools=True, original=original, **options):
                    if len(context['messages']) > 60:
                        raise DiagnosticDenied('model-context-limit')
                    return original(context, allow_tools=allow_tools)
                broker.profile.request = request
                broker.turn('trusted')
                if writer.refuse:
                    with self.assertRaises(DiagnosticDenied) as raised:
                        await broker.respond_v2('trusted', self.request(), deliver=self.deliver)
                    self.assertEqual(raised.exception.diagnostic['code'], outcome)
                    self.assertEqual((len(transport.calls), writer.writes), (1, []))
                    continue
                terminal = await broker.respond_v2('trusted', self.request(), deliver=self.deliver)
                self.assertEqual(terminal['outcome'], outcome)
                self.assertEqual(len(writer.writes), 1)
                sent = transport.calls[1][0]['context']['messages']
                self.assertTrue(sent[0]['content'].startswith(MARKER))
                # 2026-11-22: a round refused as too large keeps only the last earlier turn after the summary.
                self.assertEqual([m['content'][:12] for m in sent if m['content'].startswith('Question')], ['Question 39.'])
        turns = [str(uuid4()) for _ in range(20)]
        whole = history(20, size=20_000, summary='Earlier.')
        value = {'prefix': {'instructions': 'Rules.', 'messages': list(whole)},
                 'compaction': {'turns': list(turns), 'summary': True}}
        bounded = bounded_history_context(value, 2)
        self.assertLessEqual(len(json.dumps(bounded).encode()), MAX_FRAME_BYTES)
        # The left-out turns come from the middle: the newest are there for the answer and the oldest for the summary.
        gap, kept = bounded['compaction']['omitted'], bounded['compaction']['turns']
        at, after = gap['at'], gap['at'] + gap['turns']
        self.assertTrue(0 < at < after < 20)
        self.assertEqual((kept, bounded['prefix']['messages']),
                         (turns[:at] + turns[after:], whole[:2 + 2 * at] + whole[2 + 2 * after:]))
        from .model_session import _compaction_checked
        self.assertTrue(_compaction_checked(bounded['compaction'], bounded['prefix']))
        for wrong in ({'at': -1, 'turns': 1}, {'at': len(kept) + 1, 'turns': 1}, {'at': 0, 'turns': 0}, {'at': 0}, None):
            self.assertFalse(_compaction_checked({**bounded['compaction'], 'omitted': wrong}, bounded['prefix']), wrong)
        # The broker folds only turns before the left-out ones, under the threshold too, and tells the model.
        from .anthropic_model import AnthropicProfileV2
        wide = AnthropicProfileV2(context_tokens=1_000_000)
        count, _, sent = await self.covered(bounded['prefix']['messages'], sized=wide, percent=0, omitted=gap)
        self.assertEqual(count, at)
        self.assertIn(f"{2 * gap['turns']} earlier messages of this conversation are not shown", sent[-1]['content'])
        # Even when kept turns fit inside plan()'s tail budget (or only one turn precedes the gap), all omitted['at']
        # turns before the gap fold so the omitted middle can return.
        for kept_count in (1, 2):
            small_omitted = {'at': 1, 'turns': 5}
            small_msgs = history(kept_count, size=50)
            self.assertEqual(plan('Follow the host instructions.', small_msgs, context_tokens=1_000_000,
                                  percent=50, force=True), 0)
            count, _, sent = await self.covered(small_msgs, sized=wide, percent=0, omitted=small_omitted)
            self.assertEqual(count, 1)
            self.assertIn('10 earlier messages of this conversation are not shown', sent[-1]['content'])
        with self.subTest('the_review_takes_what_the_host_bound_takes'):
            # A history just under the frame bound: no guest frame carries the round, so the statement and the host's
            # own text around that history do not make the round too large.
            heavy = [item for number in range(9) for item in (
                {'role': 'user', 'content': f'Question {number}. ' + 'q' * 65_000},
                {'role': 'assistant', 'content': f'Answer {number}. Yes.'})] + history(1)
            self.assertLess(len(json.dumps(heavy)), MAX_FRAME_BYTES)
            self.another_turn()
            transport = BatchTransport([completed(text_event('Done.'))])
            broker = self.compacting(transport, percent=0, messages=heavy, sized=wide)
            broker.turn('trusted')
            terminal = await broker.respond_v2('trusted', self.request(), deliver=self.deliver)
            self.assertEqual((terminal['outcome'], len(transport.calls)), ('completed', 1))
            self.assertGreater(len(json.dumps(transport.calls[0][0]['context'])), MAX_FRAME_BYTES)
        with self.subTest('a_round_that_stays_too_large_folds_as_an_overflow'):
            # A conversation from a model with a much larger window: at the turn's start, over the threshold, the oldest
            # turns that fit the call would leave a history that the round cannot send. Then every turn but the last
            # goes to the one call, with its long messages cut, and so it does under the threshold after a refusal.
            from .remote_llama import RemoteLlamaProfileV2
            small = RemoteLlamaProfileV2(context_tokens=32_768, max_output_tokens=4_096)
            for messages, percent in ((history(90, 1_500), 75), (history(60, 800), 95)):
                count, given, sent = await self.covered(messages, sized=small, percent=percent)
                self.assertEqual((count, 'characters cut' in given), (len(messages) // 2 - 1, True))
            # A later round of a turn that compacted keeps the compacted history: its results shorten, and no second
            # summary call is tried.
            self.another_turn()
            calls = [str(uuid4()) for _ in range(3)]
            transport = BatchTransport([
                completed(text_event('## Goal\n' + 'Ship Cedar. ' * 50)),
                completed(*(tool_event(call, sequence=number) for number, call in enumerate(calls))),
                completed(text_event('Done.'))])
            broker = self.compacting(transport, messages=history(90, 1_500), percent=95,
                                     sized=AnthropicProfileV2(context_tokens=65_536, max_output_tokens=16_384))
            broker.turn('trusted')
            first = await broker.respond_v2('trusted', self.request(tools=[self.declaration()]), deliver=self.deliver)
            self.assertEqual(first['outcome'], 'tool_results_required')
            second = await broker.respond_v2('trusted', self.request(2, tools=[self.declaration()], segment=[
                {'role': 'tool', 'tool_call_id': call, 'name': 'terminal', 'content': f'{number} ' + 'line ' * 6_000}
                for number, call in enumerate(calls)]), deliver=self.deliver)
            self.assertEqual((second['outcome'], broker.compaction_outcome, len(transport.calls)),
                             ('completed', 'compacted', 3))
            sent = [payload['context']['messages'] for payload, _ in transport.calls[1:]]
            self.assertTrue(sent[1][0]['content'].startswith(MARKER))
            kept = next(index for index, item in enumerate(sent[0]) if item['content'] == 'What did we decide?')
            self.assertEqual(sent[1][:kept + 1], sent[0][:kept + 1])
        with self.subTest('summary_retry_short_fallback_and_cancellation'):
            import threading
            from .conversation_compaction import MIN_SUMMARY_CHARS, SUBSTANTIAL_SUMMARY_INPUT_CHARS
            from .model_broker_parts.turns_and_compaction import TurnsAndCompactionMixin

            long_summary = '## Goal\n' + ('Detailed preserved fact. ' * 30)
            self.assertGreaterEqual(len(long_summary), MIN_SUMMARY_CHARS)

            class DummyBroker(TurnsAndCompactionMixin):
                def __init__(self, responses):
                    self.responses, self.calls, self.last_diagnostic, self.last_failure = list(responses), [], None, None

                def agent_review(self, grant, raw):
                    return {'context': raw, 'alignment': {}, 'statement_version': 1}

                def check(self, channel, grant):
                    return grant

                async def _single_call(self, channel, grant, name, reviewed, *, canceled, lean=False):
                    self.calls.append(name)
                    item = self.responses.pop(0)
                    if isinstance(item, Exception):
                        self.last_diagnostic, self.last_failure = {'code': 'cost'}, {'reason': 'limit'}
                        raise item
                    return item

            big_prompt = 'x' * (SUBSTANTIAL_SUMMARY_INPUT_CHARS + 10)
            # Small folded turns do not trigger a retry even if the rendered prompt is large.
            bs = DummyBroker([('completed', ['Short valid.']), ('completed', [long_summary])])
            self.assertEqual(await bs._summary('ch', {'run': 'r'}, big_prompt, canceled=None, turns_chars=200), 'Short valid.')
            self.assertEqual(bs.calls, ['host-context-summary'])
            b1 = DummyBroker([('completed', ['<analysis>t</analysis><summary>Short.</summary>']),
                              ('completed', [f'<summary>{long_summary}</summary>'])])
            self.assertEqual(await b1._summary('ch', {'run': 'r'}, big_prompt, canceled=None,
                                               turns_chars=SUBSTANTIAL_SUMMARY_INPUT_CHARS), long_summary.strip())
            self.assertEqual(b1.calls, ['host-context-summary', 'host-context-summary-retry'])
            for exc in (ProviderDenied('refused'), OSError('reset'), TimeoutError('timed out')):
                bf = DummyBroker([('completed', ['Short valid.']), exc])
                self.assertEqual(await bf._summary('ch', {'run': 'r'}, big_prompt, canceled=None,
                                                   turns_chars=SUBSTANTIAL_SUMMARY_INPUT_CHARS), 'Short valid.')
                self.assertEqual((bf.last_diagnostic, bf.last_failure), (None, None))
            with self.assertRaises(ProviderDenied):
                await DummyBroker([('completed', ['<analysis>x</analysis>']),
                                   ('completed', ['<analysis>y</analysis>'])])._summary(
                    'ch', {'run': 'r'}, 'short', canceled=None, turns_chars=5)
            pre_cancel = threading.Event()
            pre_cancel.set()
            bc = DummyBroker([('completed', ['Short valid.']), ('completed', [long_summary])])
            with self.assertRaisesRegex(ProviderDenied, 'cancellation'):
                await bc._summary('ch', {'run': 'r'}, big_prompt, canceled=pre_cancel,
                                  turns_chars=SUBSTANTIAL_SUMMARY_INPUT_CHARS)
            self.assertEqual(bc.calls, ['host-context-summary'])
            mid_cancel = threading.Event()
            bm = DummyBroker([('completed', ['Short valid.']), ('completed', [''])])
            orig_single = bm._single_call

            async def canceling_single(ch, g, name, rev, *, canceled, lean=False):
                res = await orig_single(ch, g, name, rev, canceled=canceled)
                if name == 'host-context-summary-retry':
                    mid_cancel.set()
                return res

            bm._single_call = canceling_single
            with self.assertRaisesRegex(ProviderDenied, 'cancellation'):
                await bm._summary('ch', {'run': 'r'}, big_prompt, canceled=mid_cancel,
                                  turns_chars=SUBSTANTIAL_SUMMARY_INPUT_CHARS)
