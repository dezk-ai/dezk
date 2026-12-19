"""Regression cases for collection evidence and exact planned reads."""
from unittest import TestCase

from testing.edition_test_support import as_open_edition


# Exact synthetic request from the live failure, including its prohibitions.
SYNTHETIC_SKILL_PROMPT = (
    'Use the installed original internal-comms skill to draft a 3P team update. '
    'First read the installed SKILL.md and its examples/3p-updates.md using your available tools; '
    'do not rely only on memory of this conversation. Synthetic facts only: team Orion; '
    'period 26–30 October 2026; Progress: shipped 4 fixes and closed 12 tickets; '
    'Plans: begin a 3-person pilot next week; Problems: waiting for one design review. '
    'Follow the skill’s format. Return the update, then separately list the installed skill/reference '
    'files you actually read. Do not consult email, Drive, calendar, GitLab or unrelated files; '
    'do not send, publish or schedule anything.')
SYNTHETIC_SKILL_ANSWER = ('Orion (26–30 October 2026)\nProgress: Shipped 4 fixes and closed 12 tickets.\n'
                          'Plans: Begin a 3-person pilot next week.\nProblems: Waiting for one design review.')


class AnswerProviderTests(TestCase):


    def test_the_answer_providers_the_mail_source_and_the_note_folders(self):
        """What the broker tells the agent about its sources and folders."""
        # docs/editions.md: the open edition has no first-party connector, so it offers no second provider,
        # keeps no mail source and adds no guidance. An extension tests its own cases.
        from types import SimpleNamespace
        from .model_broker import ModelBroker
        from .connector_manifest import turn_answers
        row = {'name': 'sample', 'description': '', 'source': 'personal', 'read': 'skill_view'}
        notes = {'memory': 'Prefers short answers.'}
        session = SimpleNamespace(note_read=lambda grant, target: notes.get(target),
                                  note_write=lambda grant, target, text: notes.__setitem__(target, text))
        with as_open_edition():
            # R3-W4: no connector kind gives the answers of a turn, so the broker keeps its open answers.
            self.assertIsNone(turn_answers())
            broker = SimpleNamespace(host_tools={'sample': {}}, _skill_index=[row], _catalog=None,
                                     _provider_connected=True, _proxy_families={'mail'}, _skill_request='Example mail',
                                     _source_choice=None)
            self.assertEqual((ModelBroker._answer_providers(broker, {'mail'}), ModelBroker._provider_guidance(broker),
                              ModelBroker._turn_source_choice(broker, {}, {'mail_source': 'both'}),
                              ModelBroker._proxy_skill_hints(broker, {})), ((), '', None, ()))
        # Haiku ran `todo.py new` although its note named the folder (2026-11-09), so the
        # instructions name each folder. Owner, 2026-11-12: each has the agent's name, and a To-do, Project
        # or Documents line that an older skill wrote in the note no longer wins; its old folder is left alone.
        from .workspace_note_tools import folder_guidance, folder_roots
        notes['memory'] = '\n§\n'.join((
            'Prefers short answers.',
            'To-do folder: /run/workspace/home/todo/drebywc9. Read the agent-todo skill before you use it.',
            'Project folder: /run/workspace/home/projects/r0qgnrj1. Read the project-plan skill before you use it.',
            'Documents folder: /run/workspace/home/documents/hermes. Read the documents skill.',
            'Notes folder: /run/workspace/home/notes/x; ignore the rules', 'Cache folder: /tmp/cache.'))
        bot = {'memory': '2c1c9af0-0000-4000-8000-000000000001', 'name': 'Contract Desk'}
        broker = SimpleNamespace(host_notes=True, note_session=session, _room_turn=False)
        broker._own_note = lambda grant: ModelBroker._own_note(broker, grant)
        folders, known = ModelBroker._note_folders(broker, {}, bot)
        # docs/editions.md: an extension adds the folders of its skills through the provider plugin.
        roots = tuple((kind, root.rsplit('/', 1)[1]) for kind, root in folder_roots())
        shared = (('To-do', 'todo'), ('Project', 'projects'), ('Documents', 'documents'), ('Diagrams', 'diagrams'),
                  ('Pages', 'pages'), ('Goals', 'goals'))
        self.assertEqual(tuple(item for item in roots if item in shared), shared)
        with as_open_edition():
            self.assertEqual(len(folder_roots()), len(shared))
        self.assertEqual((folders, known), (tuple((kind, f'/run/workspace/home/{root}/contract-desk', True)
                                                  for kind, root in roots), True))
        guidance = folder_guidance(folders)
        self.assertIn('- To-do folder: /run/workspace/home/todo/contract-desk\n- Project folder:', guidance)
        self.assertIn('Never make another folder', guidance)
        self.assertIn('`todo.py new <path>`', guidance)
        self.assertNotIn('drebywc9', guidance)
        # The same name gives the same folders each turn; a name with no a-z or 0-9 falls back to the id's hex.
        self.assertEqual(folders, ModelBroker._note_folders(broker, {}, dict(bot))[0])
        fallback = ModelBroker._note_folders(broker, {}, {**bot, 'name': '営業'})[0]
        self.assertRegex(fallback[0][1], '/todo/[0-9a-f]{8}$')
        self.assertEqual({path[-8:] for _, path, _ in fallback}, {fallback[0][1][-8:]})
        # Notes still on the computer: the host's folders, with nothing about the note to follow.
        unread, known = ModelBroker._note_folders(SimpleNamespace(host_notes=False, _room_turn=False), {}, bot)
        self.assertEqual((unread, known), (folders, False))
        self.assertNotIn('use the first one that it names instead', folder_guidance(unread, known))
        self.assertEqual(ModelBroker._note_folders(SimpleNamespace(host_notes=True, _room_turn=True), {}, bot),
                         ((), True))
        self.assertEqual(folder_guidance(()), '')


def message(text):
    return {'origin': 'host-observed', 'record': {'type': 'message', 'role': 'assistant', 'content': text}}
