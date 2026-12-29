import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase, mock

from guest.hermes.file_undo import (
    WorkspaceCheckpointManager,
    bounded_file_undo,
    install_file_undo_tool,
)


CHECKPOINT = "a" * 40


class FakeCheckpointManager:
    enabled = True

    def __init__(self, root):
        self.root = root
        self.diff_text = "diff --git a/note.txt b/note.txt\n-old\n+new\n"
        self.plan = {
            "success": True,
            "restore": ["note.txt"],
            "skipped": ["edited-by-user.txt"],
            "ledger_empty": False,
        }
        self.restores = []

    def get_working_dir_for_path(self, _path):
        return str(self.root)

    def list_checkpoints(self, _workdir):
        return [{
            "hash": CHECKPOINT,
            "short_hash": CHECKPOINT[:8],
            "timestamp": "2026-09-22T19:00:00Z",
            "reason": "before write_file",
            "files_changed": 1,
            "insertions": 1,
            "deletions": 1,
        }]

    def diff(self, _workdir, _checkpoint):
        return {"success": True, "stat": "1 file changed", "diff": self.diff_text}

    def safe_restore_plan(self, _workdir, _checkpoint):
        return self.plan

    def restore(self, workdir, checkpoint, safe=False):
        self.restores.append((workdir, checkpoint, safe))
        return {
            "success": True,
            "restored_files": ["note.txt"],
            "skipped_user_edits": ["edited-by-user.txt"],
            "skipped_oversize": ["large.bin"],
        }


class HermesFileUndoTests(TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.manager = FakeCheckpointManager(self.root)
        checkpoint_module = SimpleNamespace(
            DEFAULT_EXCLUDES=[".env", ".git/", "*.zip"],
            store_status=lambda: {"total_size_bytes": 1234},
        )
        self.modules = {
            "tools": SimpleNamespace(),
            "tools.checkpoint_manager": checkpoint_module,
        }

    def call(self, arguments):
        with mock.patch.dict("sys.modules", self.modules):
            return json.loads(bounded_file_undo(
                arguments, manager=self.manager, root=self.root))

    def test_rejects_absolute_traversal_extra_and_incomplete_arguments(self):
        cases = (
            {"action": "list", "path": "/etc"},
            {"action": "list", "path": "../outside"},
            {"action": "list", "path": ".", "extra": True},
            {"action": "preview", "path": "."},
            {"action": "restore", "path": ".", "checkpoint": CHECKPOINT},
        )
        for arguments in cases:
            with self.subTest(arguments=arguments):
                self.assertFalse(self.call(arguments)["success"])

        original = self.manager.list_checkpoints
        self.manager.list_checkpoints = lambda workdir: [
            *original(workdir),
            {**original(workdir)[0], "hash": "a" * 39 + "b"},
        ]
        for prefix in ("a" * 8, "b" * 8):  # Ambiguous, then missing.
            self.assertFalse(self.call({
                "action": "preview", "path": ".", "checkpoint": prefix,
            })["success"])

    def test_a_folder_over_the_file_limit_uses_a_narrower_root_or_reports_the_gap(self):
        base = self.root / "checkpoints"
        workspace = self.root / "home"
        trip = workspace / "trip"
        trip.mkdir(parents=True)
        (trip / "plan.md").write_text("old\n")
        (workspace / "note.md").write_text("old\n")
        for number in range(3):
            (workspace / str(number)).touch()

        def count(directory):
            return sum(1 for _ in Path(directory).rglob("*"))

        self.modules["tools.checkpoint_manager"].__dict__.update(
            _MAX_FILES=4, _dir_file_count=count, CHECKPOINT_BASE=base,
            _resolve_checkpoint_base=lambda: base)
        inner = FakeCheckpointManager(workspace)
        inner._checkpointed_dirs = set()
        inner.taken = []
        inner.refuse = False

        def take(directory, _reason):
            inner.taken.append(directory)
            return not inner.refuse

        inner._take = take
        inner.diff_text = "changed"
        manager = WorkspaceCheckpointManager(inner, root=workspace)
        modules = {**self.modules, "tools.checkpoint_pruning": None}
        with mock.patch.dict("sys.modules", modules), mock.patch(
                "guest.hermes.file_undo.shutil.which", return_value="git"), mock.patch(
                "guest.hermes.file_undo._sync_workspace"):
            # A file in a subfolder gets a checkpoint in that folder.
            nested = manager.get_working_dir_for_path(str(trip / "plan.md"))
            self.assertEqual(nested, str(trip))
            self.assertTrue(manager.ensure_checkpoint(nested))
            self.assertEqual(inner.taken, [str(trip)])
            self.assertIsNone(manager.checkpoint_gap(trip))

            # A file directly in the folder has no narrower root: no snapshot, and list says why.
            direct = manager.get_working_dir_for_path(str(workspace / "note.md"))
            self.assertEqual(direct, str(workspace))
            self.assertFalse(manager.ensure_checkpoint(direct))
            self.assertEqual(inner.taken, [str(trip)])
            gap = json.loads(bounded_file_undo(
                {"action": "list", "path": "note.md"}, manager=manager, root=workspace))["checkpoint_gap"]
            self.assertEqual(gap["reason"], "file-limit")
            self.assertTrue(gap["since"])

            # A failed snapshot in a small folder is reported until one succeeds.
            manager._manager._checkpointed_dirs.clear()
            inner.refuse = True
            self.assertFalse(manager.ensure_checkpoint(str(trip)))
            self.assertEqual(manager.checkpoint_gap(trip)["reason"], "not-saved")
            inner.refuse = False
            self.assertTrue(manager.ensure_checkpoint(str(trip)))
            self.assertIsNone(manager.checkpoint_gap(trip))

    def test_restore_refuses_without_agent_write_history(self):
        self.manager.plan = {
            "success": True, "restore": [], "skipped": [], "ledger_empty": True,
        }
        preview = self.call({
            "action": "preview", "path": ".", "checkpoint": CHECKPOINT,
        })

        result = self.call({
            "action": "restore", "path": ".", "checkpoint": CHECKPOINT,
            "confirmation": preview["confirmation"],
        })

        self.assertFalse(result["success"])
        self.assertIn("No agent-write record", result["error"])
        self.assertEqual(self.manager.restores, [])


    def test_registers_a_closed_discovery_only_declaration(self):
        registered = {}

        class Registry:
            def register(self, **kwargs):
                registered.update(kwargs)

        with mock.patch.dict("sys.modules", {
                "tools": SimpleNamespace(),
                "tools.registry": SimpleNamespace(registry=Registry()),
        }):
            install_file_undo_tool()

        self.assertEqual(registered["name"], "file_undo")
        self.assertEqual(registered["toolset"], "file_undo")
        self.assertFalse(registered["schema"]["parameters"]["additionalProperties"])
        self._check_file_mutation_locks()
        self._check_hashline_edits()

    def _check_file_mutation_locks(self):
        from contextlib import contextmanager
        import os
        import sys
        import tempfile
        import threading
        import time
        import types
        from guest.hermes import tool_runner
        from guest.hermes.file_lock import (
            FileLockError,
            FileLockTimeout,
            extract_mutation_paths,
            file_mutation_lock,
            path_lock_key,
        )

        # Relative and absolute spellings resolve to one key under base_dir.
        with mock.patch.dict(os.environ, {"HOME": "/run/workspace/home"}):
            self.assertEqual(
                path_lock_key("src/a.py"),
                path_lock_key("/run/workspace/home/src/a.py"),
            )

        with tempfile.TemporaryDirectory() as lock_tmp:
            # Single-path mutual exclusion.
            lock_dir = Path(lock_tmp) / "locks"
            target = str(Path(lock_tmp) / "shared.txt")
            order = []
            first_entered = threading.Event()
            release_first = threading.Event()
            second_entered = threading.Event()

            def worker_one():
                with file_mutation_lock([target], lock_dir=lock_dir, timeout=2.0):
                    order.append("one_start")
                    first_entered.set()
                    release_first.wait(timeout=2.0)
                    order.append("one_end")

            def worker_two():
                first_entered.wait(timeout=2.0)
                with file_mutation_lock([target], lock_dir=lock_dir, timeout=2.0):
                    second_entered.set()
                    order.append("two_start")

            t1 = threading.Thread(target=worker_one)
            t2 = threading.Thread(target=worker_two)
            t1.start()
            t2.start()
            first_entered.wait(timeout=2.0)
            time.sleep(0.06)
            self.assertFalse(second_entered.is_set())
            release_first.set()
            t1.join(timeout=2.0)
            t2.join(timeout=2.0)
            self.assertEqual(order, ["one_start", "one_end", "two_start"])

            # Multi-path deadlock freedom.
            p1 = str(Path(lock_tmp) / "a.py")
            p2 = str(Path(lock_tmp) / "b.py")
            errors = []

            def run_pair(paths):
                try:
                    for _ in range(10):
                        with file_mutation_lock(paths, lock_dir=lock_dir, timeout=2.0):
                            time.sleep(0.001)
                except BaseException as exc:
                    errors.append(exc)

            t1 = threading.Thread(target=run_pair, args=([p1, p2],))
            t2 = threading.Thread(target=run_pair, args=([p2, p1],))
            t1.start()
            t2.start()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)
            self.assertEqual(errors, [])

            # Timeout releases partial locks.
            if path_lock_key(p1) > path_lock_key(p2):
                p1, p2 = p2, p1
            held = threading.Event()
            release = threading.Event()

            def holder():
                with file_mutation_lock([p2], lock_dir=lock_dir, timeout=1.0):
                    held.set()
                    release.wait(timeout=2.0)

            th = threading.Thread(target=holder)
            th.start()
            self.assertTrue(held.wait(timeout=2.0))
            try:
                with self.assertRaises(FileLockTimeout):
                    with file_mutation_lock([p1, p2], lock_dir=lock_dir, timeout=0.05, poll_interval=0.01):
                        self.fail("Should have timed out waiting for p2")
                with file_mutation_lock([p1], lock_dir=lock_dir, timeout=0.2):
                    pass
            finally:
                release.set()
                th.join(timeout=2.0)

            # Symlinked lock dir rejected.
            real_dir = Path(lock_tmp) / "real_lock_dir"
            real_dir.mkdir()
            link_dir = Path(lock_tmp) / "link_lock_dir"
            os.symlink(real_dir, link_dir)
            with self.assertRaises(FileLockError):
                with file_mutation_lock([target], lock_dir=link_dir):
                    pass

        # Path extraction (including bare unified diff headers).
        self.assertEqual(
            extract_mutation_paths("write_file", {"path": "src/app.py"}),
            ("src/app.py",),
        )
        self.assertEqual(
            extract_mutation_paths("patch", {"patch": "*** Update File: app.py\n*** Move to: new.py\n"}),
            ("app.py", "new.py"),
        )
        self.assertEqual(
            extract_mutation_paths("patch", {"diff": "--- a/foo.py\n+++ b/foo.py\n--- /dev/null\n+++ bar.py\n"}),
            ("foo.py", "bar.py"),
        )

        # HermesTools.call(): lock spans checkpoint + mutate; timeout returns task error; FileLockError fails open.
        events = []
        recorded_writes = []
        fake_modules = {
            "agent": types.ModuleType("agent"),
            "agent.tool_executor": types.SimpleNamespace(
                _ensure_file_checkpoint=lambda view, name, args, task_id: events.append(("checkpoint", name))
            ),
            "agent.turn_explainers": types.SimpleNamespace(
                file_mutation_result_landed=lambda name, result: '"success":true' in result,
                _extract_landed_file_mutation_paths=lambda name, args, result: [args.get("path", "")],
            ),
            "tools": types.ModuleType("tools"),
            "tools.terminal_tool_lifecycle": types.SimpleNamespace(get_active_env=lambda task_id: None),
            "tools.tool_result_storage": types.SimpleNamespace(maybe_persist_tool_result=lambda *, content, **kw: content),
        }

        def make_instance():
            inst = object.__new__(tool_runner.HermesTools)
            inst.own_note = True
            inst.enabled = ["write_file", "patch"]
            inst.agent_view = object()
            inst.checkpoints = types.SimpleNamespace(record_agent_write=recorded_writes.append)
            inst.scope = types.SimpleNamespace(key="scope-1", task=lambda cid: f"scoped-{cid}")
            inst.budget = types.SimpleNamespace(resolve_threshold=lambda name: float("inf"))
            inst.model_tools = types.SimpleNamespace(
                handle_function_call=lambda *a, **kw: events.append(("mutate", a[0])) or '{"success":true}'
            )
            inst.registry = types.SimpleNamespace(dispatch=lambda *a, **kw: '{"success":true}')
            inst.stores = {}
            return inst

        @contextmanager
        def tracking_lock(paths):
            events.append(("lock_enter", tuple(paths)))
            try:
                yield
            finally:
                events.append(("lock_exit", tuple(paths)))

        @contextmanager
        def timeout_lock(paths):
            raise FileLockTimeout("busy")
            yield  # pragma: no cover

        @contextmanager
        def broken_lock(paths):
            raise FileLockError("bad /tmp")
            yield  # pragma: no cover

        with mock.patch.dict(sys.modules, fake_modules):
            with mock.patch.object(tool_runner, "file_mutation_lock", side_effect=tracking_lock):
                out = make_instance().call("write_file", {"path": "/tmp/demo.py"}, task_id="t1", call_id="c1")
            self.assertEqual(json.loads(out), {"success": True})
            self.assertEqual(events, [
                ("lock_enter", ("/tmp/demo.py",)),
                ("checkpoint", "write_file"),
                ("mutate", "write_file"),
                ("lock_exit", ("/tmp/demo.py",)),
            ])
            with mock.patch.object(tool_runner, "file_mutation_lock", side_effect=timeout_lock):
                tout = json.loads(make_instance().call("patch", {"path": "/tmp/demo.py"}, task_id="t1", call_id="c2"))
            self.assertFalse(tout["success"])
            self.assertIn("another running task", tout["error"])
            with mock.patch.object(tool_runner, "file_mutation_lock", side_effect=broken_lock):
                fout = json.loads(make_instance().call("write_file", {"path": "/tmp/demo.py"}, task_id="t1", call_id="c3"))
            self.assertTrue(fout["success"])

    def _check_hashline_edits(self):
        import os
        import sys
        import tempfile
        import types
        from guest.hermes import tool_runner
        from guest.hermes.hashline_edit import (
            HashlineError,
            _HashlineEdit as HashlineEdit,
            _apply_hashline_edits as apply_hashline_edits,
            _detect_anchor_prefix_in_content as detect_anchor_prefix_in_content,
            _find_shifted as find_shifted,
            _find_with_confusables as find_with_confusables,
            _line_hash as line_hash,
            _normalize_confusables_with_map as normalize_confusables_with_map,
            _parse_anchor as parse_anchor,
            _seek_sequence as seek_sequence,
            augment_hashline_tool_definitions,
            format_hashlines,
            install_hashline_patch_wrapper,
            plan_hashline_patch,
        )

        # Core format (6-hex hashes), anchor parsing, and multi-edit bottom-up application.
        text = 'line1\nline2\nline3\nline4\nline5\n'
        lines = text.splitlines()
        self.assertEqual(len(line_hash('line1')), 6)
        self.assertEqual(format_hashlines(text).splitlines()[0], f'1:{line_hash("line1")}→line1')
        # Hermes read_file line-number prefixes are stripped cleanly so anchors match raw disk lines.
        prefixed = '     5|line1\n     6|line2\n'
        self.assertEqual(
            format_hashlines(prefixed, start_line=1, strip_prefixes=True),
            f'5:{line_hash("line1")}→line1\n6:{line_hash("line2")}→line2',
        )
        # Non-consecutive `N|` text is left untouched.
        raw_pipe = '1|alpha\n9|beta\n'
        self.assertEqual(
            format_hashlines(raw_pipe, start_line=1, strip_prefixes=True),
            f'1:{line_hash("1|alpha")}→1|alpha\n2:{line_hash("9|beta")}→9|beta',
        )
        self.assertEqual(parse_anchor(f'2:{line_hash("line2")}'), (2, line_hash('line2')))
        with self.assertRaises(HashlineError):
            parse_anchor('0:abcdef')

        updated, excerpt = apply_hashline_edits(
            text,
            [
                HashlineEdit(start_anchor=f'1:{line_hash(lines[0])}', replacement='NEW1a\nNEW1b'),
                HashlineEdit(start_anchor=f'4:{line_hash(lines[3])}', end_anchor=f'5:{line_hash(lines[4])}',
                             replacement='MERGED'),
            ],
        )
        self.assertEqual(updated, 'NEW1a\nNEW1b\nline2\nline3\nMERGED\n')
        self.assertIn(f'5:{line_hash("MERGED")}→MERGED', excerpt)

        # replace with '' produces one empty line; only op='delete' removes lines.
        out_blank, _ = apply_hashline_edits(
            'a\nb\nc\n',
            [HashlineEdit(start_anchor=f'2:{line_hash("b")}', op='replace', replacement='')],
        )
        self.assertEqual(out_blank, 'a\n\nc\n')
        out_del, _ = apply_hashline_edits(
            'a\nb\nc\n',
            [HashlineEdit(start_anchor=f'2:{line_hash("b")}', op='delete')],
        )
        self.assertEqual(out_del, 'a\nc\n')

        # Mixed endings, CRLF, and embedded Unicode line separators are preserved per line.
        crlf = 'alpha\r\nbeta\u2028kept\r\ngamma\r\n'
        crlf_lines = ['alpha\r', 'beta\u2028kept\r', 'gamma\r']
        out_crlf, _ = apply_hashline_edits(
            crlf,
            [HashlineEdit(start_anchor=f'1:{line_hash(crlf_lines[0])}', replacement='ALPHA')],
        )
        self.assertEqual(out_crlf, 'ALPHA\r\nbeta\u2028kept\r\ngamma\r\n')
        mixed = 'a\r\nb\nc\r\n'
        out_mixed, _ = apply_hashline_edits(
            mixed,
            [HashlineEdit(start_anchor=f'2:{line_hash("b")}', replacement='B')],
        )
        self.assertEqual(out_mixed, 'a\r\nB\nc\r\n')
        # Deleting the last line of a CRLF file with no trailing newline leaves no stray '\r'.
        out_del_last, _ = apply_hashline_edits(
            'a = 1\r\nb = 2',
            [HashlineEdit(start_anchor=f'2:{line_hash("b = 2")}', op='delete')],
        )
        self.assertEqual(out_del_last, 'a = 1')

        # insert_after overlapping replace is rejected in BOTH orders.
        a = 'x\ny\nz\n'
        xl = a.splitlines()
        ins = HashlineEdit(start_anchor=f'1:{line_hash(xl[0])}', op='insert_after', replacement='new')
        rep = HashlineEdit(start_anchor=f'1:{line_hash(xl[0])}', end_anchor=f'2:{line_hash(xl[1])}', replacement='R')
        for pair in ((ins, rep), (rep, ins)):
            with self.assertRaises(HashlineError) as ctx:
                apply_hashline_edits(a, list(pair))
            self.assertEqual(ctx.exception.code, 'overlapping_edits')
        with self.assertRaises(HashlineError) as ctx:
            apply_hashline_edits(a, [HashlineEdit(start_anchor=f'1:{line_hash(xl[0])}',
                                                  end_anchor=f'2:{line_hash(xl[1])}', op='insert_after',
                                                  replacement='new')])
        self.assertEqual(ctx.exception.code, 'invalid_anchor')

        # Shift recovery and anchor-prefix guard.
        self.assertEqual(find_shifted(['one', 'two', 'three'], 3, line_hash('two'), radius=2), ('found', 2))
        self.assertEqual(find_shifted(['dup', 'mid', 'dup'], 2, line_hash('dup'), radius=2), ('ambiguous', None))
        self.assertEqual(detect_anchor_prefix_in_content('22:abcdef:123456→return 1'), '22:abcdef:123456→')

        # Confusable matching remaps full ellipsis and skips partial matches inside expanded chars.
        hay = 'say \u201chello\u201d \u2014 wait\u2026\u00a0ok'
        norm, idx_map = normalize_confusables_with_map(hay)
        self.assertEqual(norm, 'say "hello" - wait... ok')
        self.assertEqual(idx_map[-1], len(hay))
        start, end = find_with_confusables(hay, '"hello" - wait...')
        self.assertEqual(hay[start:end], '\u201chello\u201d \u2014 wait\u2026')
        self.assertIsNone(find_with_confusables('wait\u2026ok', '..'))

        # 4-pass seek_sequence + eof.
        seq_lines = ['def alpha():', '    return \u201chi\u201d  ', 'other', 'def beta():', '    return 1']
        self.assertEqual(seek_sequence(seq_lines, ['def beta():', '    return 1']), 3)
        self.assertEqual(seek_sequence(seq_lines, ['    return \u201chi\u201d']), 1)
        self.assertEqual(seek_sequence(seq_lines, ['return 1']), 4)
        self.assertEqual(seek_sequence(seq_lines, ['return "hi"']), 1)
        self.assertEqual(seek_sequence(['x', 'y', 'x'], ['x'], eof=True), 2)

        # Expected fallback: seek_sequence, inline confusable, and multi-line insert_after at end_idx.
        old_s, new_s, _ = plan_hashline_patch(
            'def greet():\n    return \u201chi\u201d\n',
            [{'start_anchor': '1:000000', 'expected': 'return "hi"', 'replacement': '    return "bye"'}],
        )
        self.assertEqual(old_s, '    return \u201chi\u201d\n')
        self.assertEqual(new_s, '    return "bye"\n')
        old_i, new_i, _ = plan_hashline_patch(
            'say \u201chi\u201d ok\nother\n',
            [{'start_anchor': '1:000000', 'expected': '"hi"', 'replacement': '"bye"'}],
        )
        self.assertEqual(old_i, 'say \u201chi\u201d ok\n')
        self.assertEqual(new_i, 'say "bye" ok\n')
        out_ins_exp, excerpt_ins_exp = apply_hashline_edits(
            'head\nmid\ntail\n',
            [HashlineEdit(start_anchor='1:000000', op='insert_after', expected='head\nmid', replacement='AFTER')],
        )
        self.assertEqual(out_ins_exp, 'head\nmid\nAFTER\ntail\n')
        self.assertIn(f'3:{line_hash("AFTER")}→AFTER', excerpt_ins_exp)

        # Schema advertisement does not mutate input definitions.
        raw_defs = [
            {'type': 'function', 'function': {'name': 'read_file', 'parameters': {'properties': {'path': {}}, 'required': ['path']}}},
            {'type': 'function', 'function': {'name': 'patch', 'parameters': {'properties': {'path': {}, 'old_string': {}, 'new_string': {}}, 'required': ['path', 'old_string', 'new_string']}}},
        ]
        aug = augment_hashline_tool_definitions(raw_defs)
        self.assertIn('hashlines', aug[0]['function']['parameters']['properties'])
        self.assertNotIn('hashlines', raw_defs[0]['function']['parameters']['properties'])
        self.assertIn('hashline_edits', aug[1]['function']['parameters']['properties'])
        self.assertEqual(aug[1]['function']['parameters']['required'], ['path'])
        from .model_protocol import _schema
        for field, tool in (('hashlines', aug[0]), ('hashline_edits', aug[1])):
            _schema(tool['function']['parameters']['properties'][field])

        # Hermes-registered patch wrapper + HermesTools.call() delegation.
        with tempfile.TemporaryDirectory() as tmp:
            demo = Path(tmp) / 'demo.py'
            with open(demo, 'w', encoding='utf-8', newline='') as handle:
                handle.write('a = 1\r\nb = 2')
            outside = Path(tempfile.gettempdir()) / 'dezk-hashline-outside-symlink-target.txt'
            link = Path(tmp) / 'link.py'
            os.symlink(outside, link)
            orig_calls = []
            refuse = {'value': False}

            def orig_patch(args, **kw):
                orig_calls.append((args, kw))
                if refuse['value']:
                    return json.dumps({'success': False, 'error': 'blocked by write guard'})
                return json.dumps({'success': True, 'path': str(demo)})

            entry = types.SimpleNamespace(
                name='patch', toolset='file', schema={}, handler=orig_patch, description='patch',
                check_fn=None, requires_env=(), is_async=False, max_result_size_chars=None,
                emoji=None, dynamic_schema_overrides=None,
            )

            class FakeRegistry:
                def __init__(self):
                    self.entries = {'patch': entry}
                    self.registrations = 0

                def get_entry(self, name):
                    return self.entries.get(name)

                def register(self, **kwargs):
                    self.registrations += 1
                    self.entries[kwargs['name']] = types.SimpleNamespace(**kwargs)

            fake_registry = FakeRegistry()
            install_hashline_patch_wrapper(fake_registry, max_file_bytes=1024)
            install_hashline_patch_wrapper(fake_registry, max_file_bytes=1024)
            self.assertEqual(fake_registry.registrations, 1)  # idempotent
            wrapped = fake_registry.get_entry('patch').handler

            fake_modules = {
                'agent': types.ModuleType('agent'),
                'agent.tool_executor': types.SimpleNamespace(_ensure_file_checkpoint=lambda *a, **kw: None),
                'agent.turn_explainers': types.SimpleNamespace(
                    file_mutation_result_landed=lambda name, res: json.loads(res).get('success') is True,
                    _extract_landed_file_mutation_paths=lambda name, args, res: [str(demo)],
                ),
                'tools': types.ModuleType('tools'),
                'tools.terminal_tool_lifecycle': types.SimpleNamespace(
                    get_active_env=lambda task_id: types.SimpleNamespace(cwd=tmp),
                ),
                'tools.tool_result_storage': types.SimpleNamespace(maybe_persist_tool_result=lambda *, content, **kw: content),
            }
            with mock.patch.dict(sys.modules, fake_modules):
                # Normal patch passes straight through.
                plain = json.loads(wrapped({'path': 'demo.py', 'old_string': 'a', 'new_string': 'x'}, task_id='t1'))
                self.assertTrue(plain['success'])
                self.assertNotIn('anchors', plain)
                # Empty hashline_edits and no-op edits are rejected with no anchors leaked.
                for bad_edits in ([], [{'start_anchor': f'2:{line_hash("b = 2")}', 'replacement': 'b = 2'}]):
                    err = json.loads(wrapped({'path': 'demo.py', 'hashline_edits': bad_edits}, task_id='t1'))
                    self.assertFalse(err['success'])
                    self.assertNotIn('anchors', err)
                # Reject ~, .., and symlinks without touching targets.
                for bad_path in ('~/.bashrc', '../etc/passwd', 'link.py'):
                    err = json.loads(wrapped(
                        {'path': bad_path, 'hashline_edits': [{'start_anchor': '1:000000', 'replacement': 'x'}]},
                        task_id='t1',
                    ))
                    self.assertFalse(err['success'])
                    self.assertNotIn('anchors', err)
                # Editing line 1 of 'a\nb\r' leaves untouched line 2's trailing '\r' alone.
                out_untouched_cr, _ = apply_hashline_edits(
                    'a\nb\r',
                    [HashlineEdit(start_anchor=f'1:{line_hash("a")}', replacement='A')],
                )
                self.assertEqual(out_untouched_cr, 'A\nb\r')
                # insert_after at last line of CRLF file with no trailing newline keeps CRLF separator.
                out_eof_ins, _ = apply_hashline_edits(
                    'a = 1\r\nb = 2',
                    [HashlineEdit(start_anchor=f'2:{line_hash("b = 2")}', op='insert_after', replacement='c = 3')],
                )
                self.assertEqual(out_eof_ins, 'a = 1\r\nb = 2\r\nc = 3')
                # Mismatched shift offsets between start_anchor and end_anchor are rejected.
                shifted_text = 'p\nq\nr\ns\nt\n'
                with self.assertRaises(HashlineError) as ctx:
                    apply_hashline_edits(
                        shifted_text,
                        [HashlineEdit(start_anchor=f'1:{line_hash("q")}', end_anchor=f'2:{line_hash("s")}',
                                      replacement='X')],
                    )
                self.assertEqual(ctx.exception.code, 'anchor_not_found')
                # Inline confusable fallback rejects two matches on the same line.
                with self.assertRaises(HashlineError) as ctx:
                    apply_hashline_edits(
                        'say \u201chi\u201d and \u201chi\u201d\n',
                        [HashlineEdit(start_anchor='1:000000', expected='"hi"', replacement='"bye"')],
                    )
                self.assertEqual(ctx.exception.code, 'anchor_ambiguous')

                # Successful hashline edit re-dispatches converted {path, old_string, new_string}
                # through model_tools.handle_function_call with a distinct :hashline tool_call_id.
                redispatched = []
                def fake_model_handle(tool_name, args, **kw):
                    redispatched.append((tool_name, args, kw))
                    return wrapped(args, **kw)
                # Mixing hashline_edits with old_string/new_string/replace_all/mode is rejected.
                for mixed_key in ('old_string', 'new_string', 'replace_all', 'mode'):
                    mixed_err = json.loads(wrapped(
                        {'path': 'demo.py', mixed_key: 'x', 'hashline_edits': [
                            {'start_anchor': f'2:{line_hash("b = 2")}', 'replacement': 'b = 20'},
                        ]},
                        task_id='t1', tool_call_id='c-mix',
                    ))
                    self.assertFalse(mixed_err['success'])
                    self.assertNotIn('anchors', mixed_err)
                with mock.patch.dict(sys.modules, {'model_tools': types.SimpleNamespace(handle_function_call=fake_model_handle)}):
                    ok = json.loads(wrapped(
                        {'path': 'demo.py', 'hashline_edits': [
                            {'start_anchor': f'2:{line_hash("b = 2")}', 'replacement': 'b = 20'},
                        ]},
                        task_id='t1', tool_call_id='c-ok', session_id='sess-1',
                    ))
                    self.assertTrue(ok['success'])
                    self.assertIn(f'2:{line_hash("b = 20")}→b = 20', ok['anchors'])
                    self.assertEqual(redispatched[-1][0], 'patch')
                    self.assertEqual(redispatched[-1][1], {'path': 'demo.py', 'old_string': 'b = 2', 'new_string': 'b = 20'})
                    self.assertEqual(redispatched[-1][2]['tool_call_id'], 'c-ok:hashline')
                    self.assertEqual(redispatched[-1][2]['session_id'], 'sess-1')
                    self.assertEqual(orig_calls[-1][0], {'path': 'demo.py', 'old_string': 'b = 2', 'new_string': 'b = 20'})
                    # A full path under the workspace home works when the shell is in another folder; a symlink
                    # there and a file outside the home stay refused.
                    elsewhere = Path(tmp) / 'elsewhere'
                    elsewhere.mkdir()
                    shell = types.SimpleNamespace(get_active_env=lambda task_id: types.SimpleNamespace(cwd=str(elsewhere)))
                    edits = [{'start_anchor': f'2:{line_hash("b = 2")}', 'replacement': 'b = 20'}]
                    home = Path(tmp).resolve()
                    with (mock.patch.dict(sys.modules, {'tools.terminal_tool_lifecycle': shell}),
                          mock.patch('guest.hermes.hashline_edit.WORKSPACE_HOME', home)):
                        for path, accepted in ((home / 'demo.py', True), (home / 'link.py', False),
                                               (home.parent / 'demo.py', False)):
                            self.assertIs(json.loads(wrapped(
                                {'path': str(path), 'hashline_edits': edits}, task_id='t1'))['success'], accepted, path)
                    # Refusal from orig_handler propagates without anchors.
                    refuse['value'] = True
                    blocked = json.loads(wrapped(
                        {'path': 'demo.py', 'hashline_edits': [
                            {'start_anchor': f'2:{line_hash("b = 2")}', 'replacement': 'b = 30'},
                        ]},
                        task_id='t1', tool_call_id='c-deny', session_id='sess-1',
                    ))
                    self.assertFalse(blocked['success'])
                    self.assertNotIn('anchors', blocked)

                # HermesTools.call() dispatches patch directly into model_tools.handle_function_call
                # (never opening the file before the hook gate) and strips hashlines from read_file.
                dispatched = []
                writes = []
                inst = object.__new__(tool_runner.HermesTools)
                inst.own_note = True
                inst.enabled = ['read_file', 'patch']
                inst.agent_view = object()
                inst.checkpoints = types.SimpleNamespace(record_agent_write=writes.append)
                inst.scope = types.SimpleNamespace(key='s1', task=lambda cid: f's-{cid}')
                inst.budget = types.SimpleNamespace(resolve_threshold=lambda name: float('inf'))

                def fake_dispatch(tool_name, args, **kw):
                    dispatched.append((tool_name, args, kw))
                    if tool_name == 'read_file':
                        if args.get('error'):
                            return 'plain error string'
                        return json.dumps({'success': True, 'content': '     5|a = 1\n     6|b = 2\n'})
                    return json.dumps({'success': False, 'error': 'hook ran first'})

                inst.model_tools = types.SimpleNamespace(handle_function_call=fake_dispatch)
                inst.registry = fake_registry
                inst.stores = {}
                read_out = json.loads(inst.call('read_file', {'hashlines': True, 'offset': 5}, task_id='t1', call_id='c1'))
                self.assertNotIn('hashlines', dispatched[-1][1])
                self.assertIn(f'5:{line_hash("a = 1")}→a = 1', read_out['content'])
                self.assertIn(f'6:{line_hash("b = 2")}→b = 2', read_out['content'])
                # Non-JSON read_file errors are NOT hashline-formatted.
                err_out = inst.call('read_file', {'hashlines': True, 'error': True}, task_id='t1', call_id='c1e')
                self.assertEqual(err_out, 'plain error string')
                # Patch with hashline_edits reaches handle_function_call unchanged.
                raw_payload = {'path': '/nonexistent/hook-check', 'hashline_edits': [
                    {'start_anchor': '1:000000', 'replacement': 'x'},
                ]}
                hook_res = json.loads(inst.call('patch', raw_payload, task_id='t1', call_id='c2'))
                self.assertEqual(hook_res['error'], 'hook ran first')
                self.assertEqual(dispatched[-1][0], 'patch')
                self.assertEqual(dispatched[-1][1], raw_payload)
                self.assertEqual(dispatched[-1][2]['tool_call_id'], 's-c2')
                self.assertEqual(writes, [])
