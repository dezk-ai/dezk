import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase, mock

from uuid import uuid4

from guest.hermes.bootstrap import fixed_config
from guest.hermes.workspace_notes import (
    INSPECT_ALL_NOTE_BYTES,
    MAX_NOTE_BYTES,
    NOTES_BUDGET,
    PROFILE_BUDGET,
    bot_notes_path,
    install_memory_paths,
    install_workspace_notes_tool,
    profile_path,
    read_workspace_notes,
)

READ = {"action": "inspect_all"}


class HermesWorkspaceNotesTests(TestCase):
    """ADR 0230 slice 7: workspace_notes only reads; Hermes's memory tool writes."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.home = Path(self.directory.name)
        self.path = self.home / "memories" / "MEMORY.md"
        self.profile = profile_path(self.home)
        self.path.parent.mkdir(parents=True)

    def read(self, arguments=READ, bot_path=None):
        return json.loads(read_workspace_notes(arguments, path=self.path, bot_path=bot_path))

    def test_non_utf8_oversize_symlink_and_directory_reads_fail_closed(self):
        outside = self.home / "outside"
        outside.write_text("outside")
        for target in (self.path, self.profile):
            with self.subTest(target=target.name):
                target.write_bytes(b"\xff")
                self.assertIn("not UTF-8", self.read()["error"])
                target.write_bytes(b"x" * (MAX_NOTE_BYTES + 1))
                self.assertIn("exceed", self.read()["error"])
                target.unlink()
                os.symlink(outside, target)
                self.assertIn("not a regular file", self.read()["error"])
                target.unlink()
                target.mkdir()
                self.assertIn("not a regular file", self.read()["error"])
                target.rmdir()
        self.assertEqual(outside.read_text(), "outside")

    def test_inspect_all_cuts_each_note_and_says_so(self):
        # The preload shows each note's budgeted start and says how much more there is.
        mine = bot_notes_path(str(uuid4()), self.home)
        mine.parent.mkdir(parents=True)
        self.path.write_text("s" * MAX_NOTE_BYTES)
        mine.write_text("b" * (MAX_NOTE_BYTES - 1))
        self.profile.write_text("p" * 5000)
        all_notes = self.read(bot_path=mine)
        for part, budget, size in (("shared", NOTES_BUDGET, MAX_NOTE_BYTES), ("bot", NOTES_BUDGET, MAX_NOTE_BYTES - 1),
                                   ("profile", PROFILE_BUDGET, 5000)):
            self.assertTrue(all_notes[part]["truncated"])
            self.assertEqual(len(all_notes[part]["content"]), budget)
            self.assertEqual((all_notes[part]["characters"], all_notes[part]["budget"]), (size, budget))
            self.assertIn(f"{size - budget} more characters", all_notes[part]["more"])
        self.assertEqual((all_notes["shared"]["writable"], all_notes["bot"]["available"]), (False, True))
        self.assertIn("memory target user", all_notes["edits"])
        self.assertEqual(self.path.read_text(), "s" * MAX_NOTE_BYTES)
        # Four-byte characters stay within the result bound.
        self.path.write_text("\U0001f600" * 4000)
        self.profile.write_text("\U0001f600" * 4000)
        wide = read_workspace_notes(READ, path=self.path, bot_path=mine)
        self.assertTrue(json.loads(wide)["success"])
        self.assertLessEqual(len(json.loads(wide)["shared"]["content"].encode()), INSPECT_ALL_NOTE_BYTES)
        self.assertLess(len(wide.encode()), 20 * 1024)
        self.assertFalse(self.read()["bot"]["available"])

    def test_registers_the_closed_read_and_it_writes_nothing(self):
        registered = {}

        class Registry:
            def register(self, **kwargs):
                registered.update(kwargs)

        with mock.patch.dict("sys.modules", {
                "tools": SimpleNamespace(),
                "tools.registry": SimpleNamespace(registry=Registry()),
        }), mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home)}):
            install_workspace_notes_tool(str(uuid4()))
            self.assertEqual(registered["name"], "workspace_notes")
            self.assertEqual(registered["toolset"], "workspace_notes")
            self.assertFalse(registered["schema"]["parameters"]["additionalProperties"])
            self.assertEqual(registered["schema"]["parameters"]["properties"]["action"]["enum"], ["inspect_all"])
            for arguments in ({"action": "add", "content": "x"}, {"action": "update", "content": "x", "version": "absent"},
                              {"action": "clear", "version": "absent"}, {"action": "inspect", "target": "profile"}):
                with self.subTest(arguments=arguments):
                    refused = json.loads(registered["handler"](arguments))
                    self.assertFalse(refused["success"])
                    self.assertIn("memory", refused["error"])
            self.assertTrue(json.loads(registered["handler"](READ))["success"])
        self.assertEqual(sorted(path.name for path in self.home.rglob("*") if path.is_file()), [])

    def test_hermes_memory_writes_this_bots_note_and_the_profile_only(self):
        # The pinned seam: Hermes's store resolves its two targets through MemoryStore._path_for.
        class MemoryStore:
            @staticmethod
            def _path_for(target):
                return Path("/upstream") / ("USER.md" if target == "user" else "MEMORY.md")

        bot = str(uuid4())
        with mock.patch.dict("sys.modules", {
                "tools": SimpleNamespace(),
                "tools.memory_tool_store": SimpleNamespace(MemoryStore=MemoryStore),
        }), mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home)}):
            install_memory_paths(bot)
            store = MemoryStore()
            self.assertEqual((store._path_for("memory"), store._path_for("user")),
                             (bot_notes_path(bot, self.home), self.profile))
            # A turn without its own note keeps the shared note for Hermes's load only;
            # fixed_config turns target memory off, so nothing writes the shared note.
            install_memory_paths(None)
            self.assertEqual(store._path_for("memory"), self.path)
        defaults = {"memory": {"memory_enabled": True, "user_profile_enabled": True, "write_approval": True,
                               "memory_char_limit": 2200, "user_char_limit": 1375, "nudge_interval": 10,
                               "provider": "honcho"}}
        for own_note in (True, False):
            with self.subTest(own_note=own_note):
                config = fixed_config("http://127.0.0.1:1", defaults, own_note=own_note)
                # Guest DNS answers with synthetic private addresses for public names.
                self.assertIs(config["security"]["allow_private_urls"], True)
                memory = config["memory"]
                self.assertEqual(memory, {"memory_enabled": own_note, "user_profile_enabled": True,
                                          "write_approval": False, "memory_char_limit": NOTES_BUDGET,
                                          "user_char_limit": PROFILE_BUDGET, "nudge_interval": 0, "provider": ""})

    def test_no_argument_names_a_path_a_user_or_another_workspace(self):
        # The read reaches only fixed files under this guest's own HERMES_HOME.
        for arguments in ({"action": "inspect_all", "target": "../../other/USER"},
                          {"action": "inspect_all", "path": "/run/workspace/other/MEMORY.md"},
                          {"action": "inspect_all", "user": "someone-else"},
                          {"action": "inspect_all", "workspace": str(uuid4())}, ["inspect_all"]):
            with self.subTest(arguments=arguments):
                self.assertFalse(self.read(arguments)["success"])
        self.profile.write_text("Home only.")
        with mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home)}):
            self.assertEqual(json.loads(read_workspace_notes(READ))["profile"]["content"], "Home only.")
