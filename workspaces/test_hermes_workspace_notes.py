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
        self._check_memory_v2()

    def _check_memory_v2(self):
        from guest.hermes.memory_v2 import (
            _MAX_NOTE_DEFERRALS as MAX_NOTE_DEFERRALS,
            _MemoryConflictError as MemoryConflictError,
            ObservationInbox,
            _TopicSummary as TopicSummary,
            _apply_topic_splice as apply_topic_splice,
            _content_sha256 as content_sha256,
            load_topic_summaries,
            render_manifest,
        )

        small = [
            TopicSummary(slug='apps', title='Apps', summary='SQLite web apps', filename='apps.md'),
            TopicSummary(slug='auth', title='Auth', summary='SSO setup notes', filename='auth.md'),
        ]
        rendered = render_manifest(small, byte_budget=1024)
        self.assertIn('**Apps** (apps.md): SQLite web apps', rendered)
        self.assertNotIn('More topics:', rendered)

        many = [TopicSummary(slug=f't{i}', title=f'Topic {i}', summary='S' * 40, filename=f'topic_{i}.md')
                for i in range(25)]
        capped = render_manifest(many, byte_budget=360)
        self.assertLessEqual(len(capped.encode('utf-8')), 360)
        self.assertIn('More topics:', capped)
        self.assertIn('more)', capped)

        root = self.home / 'memories'
        inbox = ObservationInbox(root)
        inbox.capture('obs-1', {'note': 'prefer pytest'})
        inbox.capture('obs-2', {'note': 'use dark theme'})
        self.assertEqual([item['obs_id'] for item in inbox.list_pending()], ['obs-1', 'obs-2'])
        res = inbox.defer('obs-1', 'batch_capacity', counted=False)
        self.assertFalse(res['archived'])
        self.assertEqual(res['deferrals'], 0)
        for attempt in range(1, MAX_NOTE_DEFERRALS):
            res = inbox.defer('obs-1', 'unplaceable', counted=True)
            self.assertFalse(res['archived'])
            self.assertEqual(res['deferrals'], attempt)
        self.assertTrue(inbox.defer('obs-1', 'unplaceable', counted=True)['archived'])
        self.assertTrue((inbox.archived_dir / 'obs-1.json').exists())

        topics_dir = root / 'topics'
        topics_dir.mkdir(parents=True, exist_ok=True)
        topic = topics_dir / 'apps.md'
        h1 = inbox.consolidate_topic('obs-2', topic, base_hash=None, new_content='# Apps\nv1\n')
        self.assertEqual(h1, content_sha256('# Apps\nv1\n'))
        self.assertEqual(inbox.list_pending(), [])
        with self.assertRaises(MemoryConflictError):
            apply_topic_splice(topic, base_hash=None, new_content='# Dup\n')
        with self.assertRaises(MemoryConflictError):
            apply_topic_splice(topic, base_hash='0' * 64, new_content='# Bad\n')
        h2 = apply_topic_splice(topic, base_hash=h1, new_content='# Apps\nv2\n')
        self.assertEqual(topic.read_text(encoding='utf-8'), '# Apps\nv2\n')
        self.assertNotEqual(h1, h2)
        # Raw-byte CRLF hashing round-trips cleanly.
        crlf_topic = topics_dir / 'crlf.md'
        ch1 = apply_topic_splice(crlf_topic, base_hash=None, new_content='# CRLF\r\nv1\r\n')
        self.assertEqual(crlf_topic.read_bytes(), b'# CRLF\r\nv1\r\n')
        ch2 = apply_topic_splice(crlf_topic, base_hash=ch1, new_content='# CRLF\r\nv2\r\n')
        self.assertNotEqual(ch1, ch2)
        # Concurrent splice / creation races let exactly one writer win.
        import threading
        race_topic = topics_dir / 'race.md'
        barrier = threading.Barrier(2)
        outcomes = []
        def try_create(val):
            barrier.wait()
            try:
                apply_topic_splice(race_topic, base_hash=None, new_content=f'# {val}\n')
                outcomes.append('ok')
            except MemoryConflictError:
                outcomes.append('conflict')
        ts = [threading.Thread(target=try_create, args=(i,)) for i in range(2)]
        for t in ts: t.start()
        for t in ts: t.join()
        self.assertEqual(sorted(outcomes), ['conflict', 'ok'])
        race_hash = content_sha256(race_topic.read_bytes())
        barrier = threading.Barrier(2)
        outcomes = []
        def try_update(val):
            barrier.wait()
            try:
                apply_topic_splice(race_topic, base_hash=race_hash, new_content=f'# u{val}\n')
                outcomes.append('ok')
            except MemoryConflictError:
                outcomes.append('conflict')
        ts = [threading.Thread(target=try_update, args=(i,)) for i in range(2)]
        for t in ts: t.start()
        for t in ts: t.join()
        self.assertEqual(sorted(outcomes), ['conflict', 'ok'])
        # Symlink in inbox is skipped and path traversal in consolidate_topic is rejected.
        outside = self.home / 'secret.json'
        outside.write_text('{"obs_id": "evil"}')
        sym = inbox.inbox_dir / 'evil.json'
        os.symlink(outside, sym)
        self.assertEqual(inbox.list_pending(), [])
        sym.unlink()
        with self.assertRaises(ValueError):
            inbox.consolidate_topic('obs-x', root / '..' / 'escape.md', base_hash=None, new_content='x')
        with self.assertRaises(ValueError):
            inbox.consolidate_topic('obs-x', topics_dir / 'nested' / 'bad.md', base_hash=None, new_content='x')
        # Multibyte fallback in render_manifest never exceeds byte_budget UTF-8 bytes.
        emoji_topic = [TopicSummary(slug='e', title='🚀' * 20, summary='✨' * 20, filename='e.md'),
                       TopicSummary(slug='e2', title='b', summary='b', filename='very_long_filename_here.md')]
        mb_out = render_manifest(emoji_topic, byte_budget=40)
        self.assertLessEqual(len(mb_out.encode('utf-8')), 40)
        loaded = load_topic_summaries(topics_dir)
        self.assertIn(('apps', 'Apps', 'v2'), [(t.slug, t.title, t.summary) for t in loaded])
        with mock.patch.dict(os.environ, {'HERMES_HOME': str(self.home)}):
            inspect = json.loads(read_workspace_notes(READ))
        self.assertIn('**Apps** (apps.md): v2', inspect['topics_manifest'])
        self.assertEqual(inspect['pending_observations'], 0)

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
