import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
from unittest import TestCase, mock

from guest.hermes.file_undo import (
    MAX_DIFF_BYTES,
    MAX_FILE_SIZE_MB,
    MAX_SNAPSHOTS,
    MAX_TOTAL_SIZE_MB,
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
