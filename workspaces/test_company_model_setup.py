"""ADR 0200: the operator step that gives a company a registered model.

These tests run without the audit service; the post-save audit of
each revision is covered by the audit tests. They do not reach a
model server or the key custody.
"""
from pathlib import Path
import sys

from django.test import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from company_model_setup import main  # noqa: E402


class RegisterCompanyModelTests(TestCase):
    """ADR 0200 amendment 2026-10-21: a fixture registers a named endpoint for
    its synthetic company; an Ollama endpoint is selected only after a
    reachable Test."""

    def setUp(self):
        from fixture_model import provision_actor
        from tenancy.models import Membership, Organization, User
        self.company = Organization.objects.create(name='Synthetic fixture', slug='synthetic-fixture')
        self.admin = provision_actor(self.company, user_model=User, membership_model=Membership)

    def register(self, **overrides):
        from company_model_setup import register_company_model
        return register_company_model(**{
            'company': 'synthetic-fixture', 'actor': 'synthetic-model-admin', 'label': 'fixture-model',
            'kind': 'ollama', 'base_url': 'http://127.0.0.1:11434', 'model': 'qwen3.8:27b-mtp-q4_K_M',
            'context_tokens': 65536, 'max_output_tokens': 1024, **overrides})

    def with_test_outcome(self, outcome, digest='a' * 64):
        from unittest.mock import patch
        from tenancy.models import ModelEndpointTest

        def test(member, *, record):
            return ModelEndpointTest.objects.create(organization_id=member.organization_id, endpoint=record, pin='',
                                                    outcome=outcome, model_digest=digest, tested_by=member)
        return patch('tenancy.model_endpoints.test_model_endpoint', side_effect=test)

    def test_an_ollama_endpoint_is_tested_then_selected_and_kept_on_a_second_run(self):
        from tenancy.model_selection import current_model_selection
        from workspaces.model_selection_registry import (django_current_model_selection, launch_model,
                                                         resolve_turn_model, selection_checked)
        self.assertIn('would register fixture-model', self.register(check=True)[-1])
        with self.with_test_outcome('reachable') as test:
            report = self.register()
        self.assertEqual(test.call_count, 1)
        self.assertEqual(report, ['target synthetic-fixture: selection none', 'registered fixture-model r1',
                                  'tested fixture-model: reachable', 'selected fixture-model as company model r1'])
        tenant = str(self.company.pk)
        turn = resolve_turn_model(launch_model(key_store=True),
                                  selection_checked(django_current_model_selection()(tenant), tenant))
        self.assertEqual((turn['endpoint']['kind'], turn['endpoint']['digest']), ('ollama', 'a' * 64))
        with self.with_test_outcome('reachable') as test:
            again = self.register()
        self.assertEqual(test.call_count, 0)  # the digest is recorded already
        self.assertEqual(again[1:], ['kept fixture-model r1', 'fixture-model is already the company model'])
        self.assertEqual(current_model_selection(self.company).revision, 1)

    def test_an_unreachable_ollama_endpoint_is_not_selected(self):
        from company_model_setup import SetupRefused
        from tenancy.model_selection import current_model_selection
        with self.with_test_outcome('unreachable', digest=''), self.assertRaisesMessage(SetupRefused, 'answered unreachable'):
            self.register()
        self.assertIsNone(current_model_selection(self.company))


    def test_the_command_refuses_to_save_without_the_audit_environment(self):
        from io import StringIO
        from contextlib import redirect_stderr
        from unittest.mock import patch
        argv = ['--state-root', '/nonexistent', '--company', 'example-co', '--actor', 'example-admin',
                '--label', 'gpu-vllm', '--kind', 'openai', '--base-url', 'https://gpu.example.test',
                '--model', 'qwen3.8-flash-next']
        error, unset = StringIO(), {'SECURITY_AUDIT_SOCKET': ''}
        with patch.dict('os.environ', unset), redirect_stderr(error), \
                patch('workspaces.edition.open_tree', return_value=False):
            self.assertEqual(main(argv), 2)
        self.assertIn('audit sink', error.getvalue())
        # docs/editions.md decision 5: an open tree has no audit service, so the step asks for no audit
        # environment there; it goes on to its next check, the state root.
        error = StringIO()
        with patch.dict('os.environ', unset), redirect_stderr(error), \
                patch('workspaces.edition.open_tree', return_value=True):
            self.assertEqual(main(argv), 2)
        self.assertNotIn('audit sink', error.getvalue())
        self.assertIn('state root', error.getvalue())

    def test_the_command_names_one_endpoint_form(self):
        from contextlib import redirect_stderr
        from io import StringIO
        # Note: the open command refuses the copy form (--from-company).
        for arguments in (['--from-company', 'a', '--from-label', 'b'], ['--label', 'c'],
                          ['--label', 'c', '--kind', 'ollama']):
            with self.subTest(arguments=arguments), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                main(['--configured-database', '--company', 'x', '--actor', 'y', *arguments])
