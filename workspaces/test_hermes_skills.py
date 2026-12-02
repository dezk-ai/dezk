"""Behavioral tests for persistent, bounded local Hermes skills."""

import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase

from guest.hermes.protocol import LOCAL_TOOL_DECLARATIONS
from guest.hermes.skills import (
    MAX_RESULT_BYTES, _native_install, bounded_skill_install, bounded_skill_view,
    bounded_skills_list, bounded_skills_search, install_skills_tools,
)


class HermesSkillsTests(SimpleTestCase):
    def _skill(self, root, directory="weekly-review", name="weekly-review", body="Follow the saved procedure."):
        skill = Path(root) / "skills" / directory
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Review recent work\n---\n\n{body}\n",
            encoding="utf-8")
        return skill


    def test_rejects_traversal_symlinks_unknown_fields_and_ambiguous_names(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside, \
                mock.patch.dict(os.environ, {"HERMES_HOME": root}):
            first = self._skill(root, "one", "shared")
            self._skill(root, "two", "shared")
            secret = Path(outside) / "secret"
            secret.write_text("outside", encoding="utf-8")
            (first / "escape").symlink_to(secret)
            (Path(root) / "skills" / "outside").symlink_to(Path(outside))

            self.assertFalse(json.loads(bounded_skill_view({"name": "shared"}))["success"])
            self.assertFalse(json.loads(bounded_skill_view({
                "name": "one", "file_path": "../two/SKILL.md"}))["success"])
            self.assertFalse(json.loads(bounded_skill_view({
                "name": "one", "file_path": "escape"}))["success"])
            self.assertFalse(json.loads(bounded_skills_list({"category": "all"}))["success"])
            self.assertEqual(json.loads(bounded_skills_list({}))["count"], 2)
        # The image's Hermes skills are offered, read-only, without the left-out ones, and a member's own
        # skill of the same name wins.
        from guest.hermes import skills
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as image, \
                mock.patch.dict(os.environ, {"HERMES_HOME": root}), \
                mock.patch.object(skills, "IMAGE_SKILLS", Path(image) / "skills"):
            self._skill(root, "weekly-review", "weekly-review", "Own procedure.")
            for directory in ("productivity/google-workspace", "productivity/weekly-review", "apple/imessage",
                              "autonomous-ai-agents/codex"):
                self._skill(image, directory, directory.split("/")[1], "Image procedure.")
            self.assertEqual(sorted(s["name"] for s in json.loads(bounded_skills_list({}))["skills"]),
                             ["google-workspace", "weekly-review"])
            own = json.loads(bounded_skill_view({"name": "weekly-review"}))
            self.assertIn("Own procedure.", own["content"])
            self.assertNotIn("read_only", own)
            bundled = json.loads(bounded_skill_view({"name": "google-workspace"}))
            self.assertEqual((bundled["read_only"], bundled["directory"]),
                             (True, str(Path(image).resolve() / "skills/productivity/google-workspace")))
            self.assertIn("PYTHONPATH=/opt/hermes-agent:/opt/hermes-runtime/site-packages", bundled["note"])
            self.assertFalse(json.loads(bounded_skill_view({"name": "codex"}))["success"])
            self.assertFalse(json.loads(skills.bounded_skill_remove({"name": "google-workspace"}))["success"])
            self.assertTrue((Path(image) / "skills/productivity/google-workspace/SKILL.md").exists())


    def test_installer_replaces_native_handlers_with_closed_schemas(self):
        registered = {}

        class Registry:
            def register(self, **kwargs):
                registered[kwargs["name"]] = kwargs

            def deregister(self, name):
                registered.pop(name)

        native = SimpleNamespace(check_skills_requirements=lambda: True)
        # The pinned wheel registers skill_manage when its module is imported.
        manager = SimpleNamespace()
        modules = {
            "tools": SimpleNamespace(skills_tool=native, skill_manager_tool=manager),
            "tools.skills_tool": native,
            "tools.skill_manager_tool": manager,
            "tools.registry": SimpleNamespace(registry=Registry()),
        }
        registered["skill_manage"] = {"name": "skill_manage"}
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(
                os.environ, {"HERMES_HOME": root}), mock.patch.dict("sys.modules", modules):
            install_skills_tools()
            expected = {item["function"]["name"]: item["function"]
                        for item in LOCAL_TOOL_DECLARATIONS
                        if item["function"]["name"].startswith("skill")}
            self.assertEqual(set(registered), {
                "skill_install", "skill_remove", "skill_view", "skills_list", "skills_search"})
            self.assertEqual(registered["skills_list"]["schema"], expected["skills_list"])
            self.assertEqual(registered["skill_view"]["schema"], expected["skill_view"])
            self.assertEqual(registered["skills_list"]["handler"]({}),
                             bounded_skills_list({}))


class EmptySkillTests(SimpleTestCase):
    """An interrupted or refused install leaves a directory, not a skill."""

    def _store(self, root, name, content):
        skill = Path(root) / 'skills' / name
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text(content, encoding='utf-8')

    def test_a_skill_without_instructions_is_listed_as_unusable_and_refuses_a_read(self):
        from guest.hermes.skills import bounded_skill_view, bounded_skills_list
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {'HERMES_HOME': root}):
            self._store(root, 'stocks', '---\nname: stocks\ndescription: Quotes.\n---\n\n')
            self._store(root, 'ready', '---\nname: ready\ndescription: Real.\n---\n\nDo the work.\n')
            listed = {item['name']: item for item in json.loads(bounded_skills_list({}))['skills']}
            self.assertIn('reinstall', listed['stocks']['unusable'])
            self.assertNotIn('unusable', listed['ready'])
            refused = json.loads(bounded_skill_view({'name': 'stocks'}))
            self.assertFalse(refused['success'])
            self.assertIn('no instructions', refused['error'])
            self.assertTrue(json.loads(bounded_skill_view({'name': 'ready'}))['success'])

    def test_install_names_which_refusal_applies(self):
        from guest.hermes.skills import _AlreadyInstalled, bounded_skill_install

        def occupied(_identifier):
            raise _AlreadyInstalled('An earlier install left an unusable skill named stocks; '
                                    'its directory must be removed before installing it again.')

        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {'HERMES_HOME': root}):
            refused = json.loads(bounded_skill_install({'identifier': 'official/finance/stocks'},
                                                       install=occupied))
            self.assertFalse(refused['success'])
            self.assertIn('unusable skill named stocks', refused['error'])
            # An injected installer with no phase evidence must not invent a scan refusal.
            missing = json.loads(bounded_skill_install({'identifier': 'official/finance/stocks'},
                                                       install=lambda _identifier: None))
            self.assertIn('did not confirm installation', missing['error'])


class SkillRemovalTests(SimpleTestCase):
    """ADR 0088: a workspace releases a name it holds, and nothing else."""

    def _store(self, root, name, body='Do the work.\n'):
        skill = Path(root) / 'skills' / name
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text(f'---\nname: {name}\ndescription: A skill.\n---\n\n{body}',
                                        encoding='utf-8')
        return skill


    def test_removal_refuses_a_name_it_does_not_hold_or_a_path_outside_one_skill(self):
        from guest.hermes.skills import bounded_skill_remove
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {'HERMES_HOME': root}):
            self._store(root, 'pdf')
            outside = Path(root) / 'outside'
            outside.mkdir()
            (outside / 'SKILL.md').write_text('---\nname: outside\n---\n\nText.\n', encoding='utf-8')
            for arguments in ({'name': 'absent'}, {'name': '../pdf'}, {'name': 'pdf', 'extra': 1},
                              {'name': ''}, {'name': 'outside'}):
                refused = json.loads(bounded_skill_remove(arguments, uninstall=lambda _name: None))
                self.assertFalse(refused['success'], arguments)
            self.assertTrue((Path(root) / 'skills/pdf').exists())
            self.assertTrue(outside.exists())


class SkillFileAccessTests(SimpleTestCase):
    """A read says where the file is and can continue where it stopped."""

    def _skill(self, root, body):
        skill = Path(root) / 'skills' / 'stocks'
        (skill / 'scripts').mkdir(parents=True)
        (skill / 'SKILL.md').write_text('---\nname: stocks\ndescription: Quotes.\n---\n\nUse the script.\n',
                                        encoding='utf-8')
        (skill / 'scripts/quote.py').write_text(body, encoding='utf-8')
        return skill


    def test_a_refused_offset_says_what_it_counts(self):
        from guest.hermes.skills import bounded_skill_view
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {'HERMES_HOME': root}):
            self._skill(root, 'print("quote")\n')
            for offset in (-1, 'ten', 1 << 20):
                refused = json.loads(bounded_skill_view({'name': 'stocks', 'file_path': 'scripts/quote.py',
                                                         'offset': offset}))
                self.assertFalse(refused['success'], offset)
            past = json.loads(bounded_skill_view({'name': 'stocks', 'file_path': 'scripts/quote.py',
                                                  'offset': 4096}))
            self.assertIn('past the end', past['error'])
