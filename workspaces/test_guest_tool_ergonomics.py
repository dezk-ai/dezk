"""Unit tests for guest tool ergonomics and head+tail / inline-base64 bridge bounds."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase, mock
from uuid import uuid4

from guest.hermes.bridge import OMITTED, _bounded_result
from guest.hermes.protocol import MAX_RECORD_BYTES, canonical_json
from guest.hermes.tool_runner import (
    HermesTools,
    _enrich_patch_error,
    _sanitize_path_arg,
    _self_matching_pkill_error,
)


class GuestToolErgonomicsTests(TestCase):
    def test_sanitize_path_arg(self):
        cases = (
            ('  "/run/workspace/home/foo.py\\n"  ', '/run/workspace/home/foo.py'),
            ("run/workspace/home/docs/a.md\\r\\n", '/run/workspace/home/docs/a.md'),
            ("'notes.txt\\t'", 'notes.txt'),
            ('/tmp/a.py\n\t', '/tmp/a.py'),
            ('src/app.py', 'src/app.py'),
            ("'", "'"),
            ('', ''),
            (123, 123),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(_sanitize_path_arg(raw), expected)

    def test_self_matching_pkill_guard(self):
        for dangerous in (
            'pkill -f myserver.py && python myserver.py',
            'pkill --full worker_app; ./worker_app',
            'pkill -9f "my worker" && start my worker',
            'pgrep -f worker.py && kill $(pgrep -f worker.py)',
            'sudo pkill -f daemon_svc; systemctl start daemon_svc',
        ):
            with self.subTest(dangerous=dangerous):
                err = _self_matching_pkill_error(dangerous)
                self.assertIsNotNone(err)
                self.assertIn('pkill -x', err)
                self.assertIn('PID file', err)

        for safe in (
            'pkill -x myserver && ./myserver',
            'pkill -f "[m]yserver.py" && python myserver.py',
            'pkill -f "$PATTERN" && python myserver.py',
            'pkill -f ab && ./ab',
            'pkill -f myserver.py',
            'echo "pkill -f foo && foo"',
        ):
            with self.subTest(safe=safe):
                self.assertIsNone(_self_matching_pkill_error(safe))

    def test_enrich_patch_error_nearest_match_confusable_and_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'sample.py'
            long_line = "def compute_billing_totals():  # " + ('z' * 400) + '\n'
            path.write_text("title = \u201chello\u201d \u2014 world\u00a0ok\n" + long_line, encoding='utf-8')
            err_json = json.dumps({'success': False, 'error': 'old_string not found in file'})

            # Nearest match + 200-byte cap + stale-file nudge.
            enriched = json.loads(_enrich_patch_error(
                err_json, {'path': str(path), 'old_string': 'def compute_billing_totals(): return 0'}
            ))
            self.assertIn('Nearest match: line 2:', enriched['error'])
            nearest_line = [ln for ln in enriched['error'].splitlines() if ln.startswith('Nearest match:')][0]
            snippet = nearest_line.split(': ', 2)[2]
            self.assertLessEqual(len(snippet.encode('utf-8')), 200)
            self.assertIn('The file may have changed since you last read it.', enriched['error'])

            # Confusable detection (ASCII quotes vs smart quotes/em-dash/NBSP).
            conf = json.loads(_enrich_patch_error(
                err_json, {'path': str(path), 'old_string': 'title = "hello" - world ok'}
            ))
            self.assertIn('Nearest match: line 1:', conf['error'])
            self.assertIn('confusables', conf['error'].lower())

            # Non-mismatch errors and missing files stay untouched / fail open.
            perm_err = json.dumps({'success': False, 'error': 'Permission denied'})
            self.assertEqual(_enrich_patch_error(perm_err, {'path': str(path), 'old_string': 'x'}), perm_err)
            missing = json.loads(_enrich_patch_error(
                err_json, {'path': str(Path(tmp) / 'missing.py'), 'old_string': 'anything'}
            ))
            self.assertIn('The file may have changed since you last read it.', missing['error'])

    def test_hermes_tools_call_wires_sanitization_and_pkill_guard(self):
        seen = []
        tools = HermesTools.__new__(HermesTools)
        tools.scope = SimpleNamespace(task=lambda c: 't-' + c, key='k')
        tools.own_note = True
        tools.stores = {}
        tools.enabled = []
        tools.budget = SimpleNamespace(resolve_threshold=lambda _n: 100_000)
        tools.model_tools = SimpleNamespace(
            handle_function_call=lambda name, arguments, **_: seen.append((name, arguments)) or '{"success": true}'
        )
        with mock.patch.dict('sys.modules', {
            'agent.tool_executor': SimpleNamespace(_ensure_file_checkpoint=None),
            'agent.turn_explainers': SimpleNamespace(_extract_landed_file_mutation_paths=None,
                                                     file_mutation_result_landed=None),
            'tools.terminal_tool_lifecycle': SimpleNamespace(get_active_env=lambda _t: None),
            'tools.tool_result_storage': SimpleNamespace(maybe_persist_tool_result=lambda content, **_: content),
        }):
            tools.call('read_file', {'path': ' "run/workspace/home/a.txt\\n" '}, task_id='t', call_id=str(uuid4()))
            self.assertEqual(seen, [('read_file', {'path': '/run/workspace/home/a.txt'})])

            blocked = json.loads(tools.call(
                'terminal', {'command': 'pkill -f myapp.py && python myapp.py'}, task_id='t', call_id=str(uuid4())
            ))
            self.assertFalse(blocked['success'])
            self.assertIn('pkill -x', blocked['error'])
            self.assertEqual(len(seen), 1)  # Never dispatched to terminal.

    def test_bridge_bounded_result_head_tail_and_base64_strip(self):
        # Head + tail preserves trailing error lines.
        big = {
            'role': 'tool',
            'tool_call_id': str(uuid4()),
            'name': 'terminal',
            'content': 'HEAD_LINE\n' + ('m' * 40_000) + '\nFINAL_ERROR: Boom!',
        }
        bounded = _bounded_result(big)
        self.assertTrue(bounded.startswith('HEAD_LINE\n'))
        self.assertIn(OMITTED.split('{omitted}')[0], bounded)
        self.assertTrue(bounded.endswith('\nFINAL_ERROR: Boom!'))
        self.assertLessEqual(len(canonical_json({**big, 'content': bounded}, limit=MAX_RECORD_BYTES)), MAX_RECORD_BYTES)

        # Oversized inline base64 image URI is stripped before hard clipping.
        b64_blob = 'data:image/png;base64,' + ('A' * 50_000)
        img_msg = {
            'role': 'tool',
            'tool_call_id': str(uuid4()),
            'name': 'terminal',
            'content': f'before {b64_blob} after',
        }
        stripped = _bounded_result(img_msg)
        self.assertIn('[inline base64 image stripped:', stripped)
        self.assertNotIn('A' * 200, stripped)
        self.assertTrue(stripped.startswith('before '))
        self.assertTrue(stripped.endswith(' after'))
        self.assertLessEqual(len(canonical_json({**img_msg, 'content': stripped}, limit=MAX_RECORD_BYTES)),
                             MAX_RECORD_BYTES)

        # Small result with inline base64 is left untouched.
        small = {**img_msg, 'content': 'ok data:image/png;base64,' + ('B' * 200)}
        self.assertEqual(_bounded_result(small), small['content'])
