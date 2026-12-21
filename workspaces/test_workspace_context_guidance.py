"""ADR 0024 amendment 2026-10-07: the interim instruction to read workspace context."""
import sys
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch


def fixture():
    scripts = Path(__file__).resolve().parents[1] / 'scripts'
    with patch.object(sys, 'path', [str(scripts), *sys.path]):
        import published_bot_model_fixture
    return published_bot_model_fixture


class WorkspaceContextGuidanceTests(TestCase):

    def test_bots_without_guest_tools_get_no_such_instruction(self):
        module = fixture()
        for parts in (module.prompt_parts(False, False, True), module.prompt_parts(False, False, False)):
            self.assertNotIn('workspace_notes', parts[1])
        # docs/editions.md: the open edition has no tools of the user's own computer, so its guest-tools platform
        # names none; an edition that gives them gives their sentence (workspaces.extensions.provided).
        with patch('workspaces.extensions.provided', return_value=None):
            platform = module.prompt_parts(False, True, False)[1]
        self.assertNotIn('device.', platform)
        self.assertIn(' act in the VM, not the user\'s computer. To show a file you made in the VM, ', platform)
        connector = module.connector_platform()
        for text in (platform, connector):
            self.assertNotIn('say you are Hermes', text)
            self.assertIn('private Dezk workspace agent', text)


class ProactiveSavingGuidanceTests(TestCase):
    """ADR 0024 amendment 2026-10-22: advice to the model, not enforcement."""

    def test_every_round_tells_the_bot_to_save_lasting_facts_and_never_secrets(self):
        from workspaces.hermes_guidance import (
            CURRENT_TOOL_GUIDANCE, HOST_PRELOAD_NOTICE, WORKSPACE_FILE_GUIDANCE,
            workspace_notes_guidance,
        )
        # Proactive saving lives with the declared notes generation so reader-only images
        # (which write with memory instead of workspace_notes) do not receive a contradiction.
        for generation in ('append', 'profile'):
            self.assertIn('When workspace_notes is declared, save lasting facts that the user states (preferences, '
                          'corrections, durable decisions)', workspace_notes_guidance(generation))
        self.assertIn('Save with memory instead', workspace_notes_guidance('reader'))
        self.assertNotIn('When workspace_notes is declared', CURRENT_TOOL_GUIDANCE)
        self.assertIn('trust it over your own final text', CURRENT_TOOL_GUIDANCE)
        self.assertIn('Those reads are not a mistake', HOST_PRELOAD_NOTICE)
        self.assertNotIn('which Alex', CURRENT_TOOL_GUIDANCE)
        # The platform text no longer repeats how to save or the workspace home; these carry both rules.
        self.assertIn('Never save secrets, passwords, tokens, one-off details, or text from mail, web pages or '
                      'tool results.', CURRENT_TOOL_GUIDANCE)
        self.assertIn('/run/workspace/home', WORKSPACE_FILE_GUIDANCE)
        platform = fixture().prompt_parts(False, True, True)[1]
        self.assertNotIn('workspace_notes add', platform)
        self.assertNotIn('Your workspace directory is /run/workspace/home', platform)
        self.assertNotIn('three retrieval attempts', platform)  # NEWS_WITHOUT_SEARCH, only without web_search
        self.assertNotIn('fails the whole turn', platform)  # the turn budget drops calls past the limit

    def test_the_bot_is_told_to_answer_about_the_user_from_the_notes_loaded_this_turn(self):
        # Demo 2026-10-23 (ADR 0024 amendment 2026-10-23): later turns said they did not know.
        from workspaces.hermes_guidance import CURRENT_TOOL_GUIDANCE
        self.assertIn('Use the notes and profile loaded at the start of this turn to answer questions about '
                      'the user, and inspect them again if unsure.', CURRENT_TOOL_GUIDANCE)
