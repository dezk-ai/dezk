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
