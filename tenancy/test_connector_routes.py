"""ADR 0156 registration and publication guards of the routes; no real route transport."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.exceptions import ValidationError

from workspaces.connector_endpoint_registry import endpoint_checked, resolve_endpoint, django_connector_catalog
from workspaces.connector_grant_authority import GrantLookup
from workspaces.firecracker import ProviderDenied
from workspaces.mcp_transport import MCPTransport
from testing.mcp_server_test_support import local_pki
from .connector_endpoints import registration_answer
from .models import Connector
from .test_connector_catalog import ConnectorCatalogFixture


class ConnectorRouteTests(ConnectorCatalogFixture):
    def vpn(self, **changes):
        return self.docs(**{'origin': 'https://git.example.test', 'route': self.member_route(),
                            'addresses': '10.0.0.33', 'allow_private': True, **changes})

    @staticmethod
    def member_route():
        """The stored route value other than the host route; only an extension's route transport serves it."""
        return next(route for route in Connector.Route.values if route != Connector.Route.DIRECT_HOST)

    def test_member_route_publishes_closed_version_and_registered_identity(self):
        # The connectors of the member route are commercial. With the core MCP kind alone (S2.4),
        # as in the open edition, that route has no transport: such a connector does not save, the catalog leaves out
        # a stored one, its registration answer and a token candidate refuse, and no configuration section is added.
        from workspaces import connector_manifest
        from workspaces.extensions import NOT_OFFERED, Registry
        refusal = NOT_OFFERED
        with TemporaryDirectory() as directory, patch.object(
                connector_manifest, 'connector_kinds', return_value=connector_manifest._kinds(Registry('connectors', ()))):
            with self.assertRaisesRegex(ValidationError, refusal):
                self.vpn(path='/api/mcp')
            stored = self.docs()
            Connector.objects.filter(pk=stored.pk).update(origin='https://git.example.test', route=self.member_route(),
                                                          addresses=['10.0.0.33'], allow_private=True)
            stored.refresh_from_db()
            self.assertEqual(django_connector_catalog()(str(self.company.pk)), [])
            answer = registration_answer(stored)
            config = {'api_base': 'https://git.example.test', 'ca': str(local_pki(Path(directory))[0]), 'timeout': 3}
            for call, text in ((lambda: endpoint_checked(answer, str(self.company.pk), stored.label),
                                'Invalid connector route publication'),
                               (lambda: resolve_endpoint(None, answer, ca_choices={}, private_allowed=True),
                                'Invalid connector route publication'),
                               (lambda: connector_manifest.route_transport(self.member_route()), refusal),
                               (lambda: GrantLookup().handle({'action': 'candidate.lookup'}, 0),
                                'Invalid grant lookup request')):
                with self.assertRaisesRegex(ProviderDenied, text):
                    call()
            self.assertEqual((connector_manifest.route_names(), connector_manifest.service_sections()),
                             (('direct_host',), frozenset()))
            # The open transport has no route binding or diagnostic.
            self.assertRaises(TypeError, MCPTransport, config, connection_factory=object())
            self.assertFalse(hasattr(MCPTransport(config), 'diagnose'))
