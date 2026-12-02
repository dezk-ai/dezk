"""Route preflight tests only; no native scoped profile is installed or qualified."""

from contextlib import ExitStack
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import RequestFactory, SimpleTestCase

from workspaces.firecracker import ProviderDenied

from . import views
from .connector_grants import store_grant


class CredentialPreflightTests(SimpleTestCase):
    def further_routes(self, stack, effects):
        """The further (view, method, arguments) routes of an extension; the open edition has none."""
        return []

    def setUp(self):
        self.factory = RequestFactory()
        # Only a writer that an extension routes the check to (authority.write) selects this refusal. This marker
        # refusal cannot authorize, start, or mutate a real recovery composition.
        self.patch = patch('tenancy.computer_credential_preflight.require_credential_profile',
                           side_effect=ProviderDenied('Independent credential lifecycle is unavailable in this profile.'))
        self.current = self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_scoped_grant_routes_refuse_before_any_sql_or_external_effect(self):
        cases = [(views.connector_grant_revoke, 'post', {'grant': uuid4()})]
        with ExitStack() as stack:
            effects = []
            # docs/editions.md: a test of an extension adds the routes of its own views and their external effects.
            cases += self.further_routes(stack, effects)
            effects += [stack.enter_context(patch(target)) for target in (
                'tenancy.views.custody',)]
            for view, method, kwargs in cases:
                request = getattr(self.factory, method)('/unconverted', {'state': 'private', 'code': 'private'})
                request.user = SimpleNamespace(is_authenticated=True)
                request.session = {'pilot_oidc': {'state': 'private'},
                                   'connector_grant_state': {'state': 'private'}}
                before = deepcopy(request.session)
                with self.subTest(view=view.__name__):
                    response = view(request, **kwargs)
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(request.session, before)
                    self.assertNotIn(b'private', response.content)
            for effect in effects: effect.assert_not_called()
        # SimpleTestCase also refuses every database query in these paths.

    def test_direct_grant_import_refuses_before_version_reservation_or_custody(self):
        member = SimpleNamespace(_state=SimpleNamespace(db='default'))
        with patch('tenancy.connector_grants.custody') as custody, self.assertRaises(ProviderDenied):
            store_grant(member, b'private-refresh-token', ['scope'], 'private@example.test', provider='research')
        custody.assert_not_called()
        self.current.assert_called_with()
