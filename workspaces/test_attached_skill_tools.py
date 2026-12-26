import json
from unittest import TestCase
from uuid import uuid4

from .attached_skill_tools import (LIST_TOOL, VIEW_TOOL, AttachedSkillToolExecutor,
                                   attached_skill_host_tools)
from .firecracker import ProviderDenied
from .personal_skill_tools import (
    DECLARATION,
    TOOL,
    PersonalSkillToolExecutor,
    answer_checked,
    personal_skill_host_tools,
)


READ_ID = str(uuid4())


class AttachedSkillToolTests(TestCase):
    def setUp(self):
        self.calls = []
        self.executor = AttachedSkillToolExecutor(self.content)
        self.grant = {'run': str(uuid4())}

    def content(self, grant, action, **values):
        self.calls.append((grant, action, values))
        if action == 'skill.catalog.search':
            return {'results': [], 'next_offset': None}
        if action in ('skill.catalog.view', 'skill.catalog.read'):
            return {'content': 'Read the manual.', 'untrusted': True, 'documentation_only': True, 'scope': 'platform',
                    **({'catalog_id': READ_ID, 'revision': 4, 'digest': 'b' * 64} if action == 'skill.catalog.read' else {})}
        if action == 'skill.list':
            return [{'name': 'pdf', 'description': 'PDFs.'}]
        return {'name': values['name'], 'file': values['file_path'] or 'SKILL.md', 'content': 'x', 'offset': values['offset'],
                'bytes': 1, 'next_offset': None, 'linked_files': [], 'untrusted': True}

    def call(self, name, arguments):
        return self.executor.execute(self.grant, {'operation': 'model.respond'}, {'id': str(uuid4()), 'name': name, 'arguments': arguments})

    def test_platform_scope_is_only_the_offered_guide_and_keeps_normal_reads(self):
        self.call(VIEW_TOOL, {'name': 'dezk-help-admin', 'scope': 'platform'})
        self.assertEqual(self.calls[-1][2], {'name': 'dezk-help-admin', 'file_path': None, 'offset': 0, 'scope': 'platform'})
        self.call(VIEW_TOOL, {'name': 'dezk-help-admin'})
        self.assertNotIn('scope', self.calls[-1][2])
        before = list(self.calls)
        for change in ({'name': 'other'}, {'scope': None}, {'scope': 'personal'}, {'file_path': 'reference.md'}):
            with self.subTest(change=change), self.assertRaises(ProviderDenied) as refused:
                self.call(VIEW_TOOL, {'name': 'dezk-help-admin', 'scope': 'platform', **change})
            if change == {'name': 'other'}:
                self.assertIn('Omit scope', refused.exception.detail)
        self.assertEqual(self.calls, before)

    def test_both_tools_are_guest_called_programmatic_host_reads(self):
        table = attached_skill_host_tools(self.executor)
        self.assertEqual(set(table), {LIST_TOOL, VIEW_TOOL, 'catalog_skills.search', 'catalog_skills.view'})
        for entry in table.values():
            self.assertEqual((entry['action_class'], entry['execution'], entry['programmatic_read']), ('connector', 'guest-called', True))
        self.assertEqual(json.loads(self.call(LIST_TOOL, {})), [{'name': 'pdf', 'description': 'PDFs.'}])
        view = json.loads(self.call(VIEW_TOOL, {'name': 'pdf', 'file_path': 'scripts/a.py', 'offset': 12288}))
        self.assertEqual((view['file'], view['offset'], view['untrusted']), ('scripts/a.py', 12288, True))
        self.assertEqual(self.calls, [(self.grant, 'skill.list', {}),
                                      (self.grant, 'skill.view', {'name': 'pdf', 'file_path': 'scripts/a.py', 'offset': 12288})])
        self.assertEqual(json.loads(self.call(VIEW_TOOL, {'name': 'pdf'}))['file'], 'SKILL.md')
        self.call('catalog_skills.search', {'query': 'dezk'})
        self.assertEqual(self.calls[-1][1:], ('skill.catalog.search', {'query': 'dezk', 'offset': 0}))
        ref = {'scope': 'platform', 'catalog_id': str(uuid4()), 'revision': 2, 'digest': 'a' * 64}
        self.call('catalog_skills.view', ref)
        self.assertEqual(self.calls[-1][1:], ('skill.catalog.view', {**ref, 'file_path': None, 'offset': 0}))
        # One call by the name the skill index shows.
        self.call('catalog_skills.view', {'name': 'dezk-help'})
        self.assertEqual(self.calls[-1][1:], ('skill.catalog.read',
                                              {'name': 'dezk-help', 'file_path': None, 'offset': 0}))
        # The scope the model saw may come with the name, and must match the resolved skill.
        self.call('catalog_skills.view', {'name': 'dezk-help', 'scope': 'platform'})
        self.assertEqual(self.calls[-1][1:], ('skill.catalog.read',
                                              {'name': 'dezk-help', 'file_path': None, 'offset': 0}))
        with self.assertRaises(ProviderDenied) as wrong:
            self.call('catalog_skills.view', {'name': 'dezk-help', 'scope': 'company'})
        self.assertIn('catalog_skills.search', wrong.exception.guidance)
        self.assertIn('in the platform catalog', wrong.exception.detail)  # The refusal names the scope that exists.
        # A helper copy may add the catalog fields of the read result; they must match the named revision.
        resolved = {'catalog_id': READ_ID, 'revision': 4, 'digest': 'b' * 64}
        self.call('catalog_skills.view', {'name': 'dezk-help', 'scope': 'platform', 'file_path': 'a.py', **resolved})
        self.assertEqual(self.calls[-1][1:], ('skill.catalog.read', {'name': 'dezk-help', 'file_path': 'a.py', 'offset': 0}))
        for key, value in (('revision', 3), ('digest', 'c' * 64), ('catalog_id', str(uuid4()))):
            with self.subTest(key=key), self.assertRaises(ProviderDenied) as stale:
                self.call('catalog_skills.view', {'name': 'dezk-help', **resolved, key: value})
            self.assertIn('with the name alone', stale.exception.detail)
        before = list(self.calls)
        for name, args in [('catalog_skills.search', {'query': 'x' * 201}),
                           ('catalog_skills.search', {'offset': True}),
                           ('catalog_skills.search', {'tenant': str(uuid4())}),
                           ('catalog_skills.view', {**ref, 'digest': 'wrong'}),
                           ('catalog_skills.view', {**ref, 'file_path': '../secret'}),
                           ('catalog_skills.view', {**ref, 'revision': True}),
                           ('catalog_skills.view', {'name': 'Bad Name'}),
                           ('catalog_skills.view', {'name': 'pdf', 'scope': 'tenant'})]:
            with self.subTest(name=name, args=args), self.assertRaises(ProviderDenied):
                self.call(name, args)
        self.assertEqual(self.calls, before)


    def test_invalid_arguments_and_foreign_names_fail_closed(self):
        for name, arguments in ((LIST_TOOL, {'name': 'x'}), (VIEW_TOOL, {}), (VIEW_TOOL, {'name': 'Bad Name'}),
                                (VIEW_TOOL, {'name': 'pdf', 'file_path': '../x'}), (VIEW_TOOL, {'name': 'pdf', 'offset': -1}),
                                (VIEW_TOOL, {'name': 'pdf', 'offset': 'x'}), (VIEW_TOOL, {'name': 'pdf', 'extra': 1}),
                                ('attached_skills.delete', {'name': 'pdf'}), (VIEW_TOOL, [])):
            with self.subTest(name=name, arguments=arguments), self.assertRaises(ProviderDenied):
                self.call(name, arguments)
        self.assertEqual(self.calls, [])

    def test_argument_errors_are_correctable_and_a_foreign_name_is_not(self):
        """Iteration 595: an invalid view call ended Luna's turn; nothing had run."""
        from .connector_tools import ConnectorArgumentsDenied
        self.assertTrue(all(entry['recover_invalid_arguments']
                            for entry in attached_skill_host_tools(self.executor).values()))
        for name, arguments in ((LIST_TOOL, {'name': 'x'}), (VIEW_TOOL, {'name': 'Bad Name'}),
                                (VIEW_TOOL, {'name': 'pdf', 'offset': -1}), (VIEW_TOOL, [])):
            with self.subTest(name=name, arguments=arguments), self.assertRaises(ConnectorArgumentsDenied) as caught:
                self.call(name, arguments)
            self.assertIn('Nothing ran.', caught.exception.guidance)
            self.assertTrue(caught.exception.detail)
        with self.assertRaises(ProviderDenied) as caught:
            self.call('attached_skills.delete', {'name': 'pdf'})
        self.assertNotIsInstance(caught.exception, ConnectorArgumentsDenied)
        self.assertEqual(self.calls, [])


# --- Merged from workspaces/test_personal_skill_tools.py ---

class PersonalSkillToolTests(TestCase):
    def setUp(self):
        self.calls, self.answer = [], None
        self.executor = PersonalSkillToolExecutor(
            lambda grant, action, **values: self.calls.append((grant, action, values)) or self.answer)

    def call(self, arguments, name=TOOL):
        return json.loads(self.executor.execute({'run': 'grant'}, {}, {'name': name, 'arguments': arguments}))

    def test_the_tool_only_drafts_and_names_no_owner_or_conversation(self):
        self.assertEqual(set(DECLARATION['function']['parameters']['properties']), {'name', 'description', 'text'})
        draft = str(uuid4())
        self.answer = {'id': draft, 'state': 'pending', 'name': 'notes'}
        self.assertEqual(self.call({'name': 'notes', 'description': 'd', 'text': 't'}),
                         {'id': draft, 'state': 'pending', 'name': 'notes'})
        self.assertEqual(self.calls, [({'run': 'grant'}, 'personal_skill.draft',
                                       {'name': 'notes', 'description': 'd', 'text': 't'})])
        self.answer = {'refused': 'The SKILL.md name is x.'}
        self.assertEqual(self.call({'name': 'notes', 'description': 'd', 'text': 't'}), self.answer)
        table = personal_skill_host_tools(self.executor)
        self.assertEqual(set(table), {TOOL})
        self.assertEqual(table[TOOL]['action_class'], 'automation')

    def test_other_arguments_names_and_answers_are_refused(self):
        for arguments in ({'name': 'n', 'description': 'd'}, {'name': 'n', 'description': 'd', 'text': 't', 'save': True},
                          {'name': 'n', 'description': 'd', 'text': 'x' * (64 * 1024 + 1)},
                          {'name': 1, 'description': 'd', 'text': 't'}):
            with self.subTest(arguments=arguments):
                self.assertIn('refused', self.call(arguments))
        self.assertEqual(self.calls, [])
        for name in ('personal_skills.save', 'personal_skills.delete'):
            with self.subTest(name=name), self.assertRaises(ProviderDenied):
                self.call({'name': 'n', 'description': 'd', 'text': 't'}, name=name)
        for answer in ({'id': 'x', 'state': 'pending', 'name': 'n'}, {'id': str(uuid4()), 'state': 'saved', 'name': 'n'},
                       {'saved': True}, None):
            with self.subTest(answer=answer), self.assertRaises(ProviderDenied):
                answer_checked(answer)
