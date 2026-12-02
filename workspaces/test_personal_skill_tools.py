"""ADR 0202 /learn: the personal_skills.draft host tool is a closed, run-bound draft call."""
import json
from unittest import TestCase
from uuid import uuid4

from .firecracker import ProviderDenied
from .personal_skill_tools import (DECLARATION, TOOL, PersonalSkillToolExecutor, answer_checked,
                                   personal_skill_host_tools)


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
