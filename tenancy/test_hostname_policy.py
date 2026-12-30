"""Tenant isolation and immutable authoring tests for hostname policy documents."""
import json
from datetime import UTC, datetime

from django.core.exceptions import ValidationError
from uuid import uuid4

from django.test import TestCase
from django.urls import reverse

from workspaces.firecracker import ProviderDenied
from workspaces.hostname_egress_runtime import generation_context
from workspaces.hostname_policy import compile_policy, decide
from workspaces.models import Workspace

from .hostname_policy import create_hostname_policy, generation_policy_source, require_saved_policy_mode
from .hostname_policy_source import CurrentHostnamePolicySource
from testing.membership_test_fixtures import assign_roles
from .models import (
    HostnamePolicyDocument,
    Membership,
    Organization,
    PolicyTeamMembership,
    Team,
    User,
)
import contextlib
import io
from pathlib import Path
from unittest import mock
from tenancy.hostname_policy import current_hostname_policy


class HostnamePolicyAuthoringTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name="First", slug="first")
        self.other = Organization.objects.create(name="Other", slug="other")
        self.network_user = User.objects.create_user(username="network")
        self.network = Membership.objects.create(
            organization=self.organization, user=self.network_user,
            role=Membership.Role.NETWORK_ADMIN)
        self.member_user = User.objects.create_user(username="member")
        self.member = Membership.objects.create(
            organization=self.organization, user=self.member_user)
        self.workspace = Workspace.objects.create(subject=self.member)
        self.team = Team.objects.create(
            organization=self.organization, name="Engineering", revision=1)

    def confirmed(self, form):
        """The form with the confirmation the preview returns for it (ADR 0120)."""
        preview = self.client.post(reverse("network-policy-preview"), form)
        self.assertEqual(preview.status_code, 200, preview.content)
        return {**form, "confirm": preview.json()["confirm"]}

    def test_an_administrator_holding_the_tenant_by_its_string_id_may_author(self):
        # The world fixture gets_or_creates the tenant by its string id, so the
        # membership carries a str organization id while the fetched document
        # carries a UUID; the same organization either way (2026-09-16).
        organization, _ = Organization.objects.get_or_create(
            id=str(uuid4()), defaults={"name": "Fixture", "slug": "fixture"})
        user = User.objects.create_user(username="fixture-admin")
        administrator, _ = Membership.objects.get_or_create(user=user, organization=organization)
        assign_roles(administrator, Membership.Role.NETWORK_ADMIN)
        document = create_hostname_policy(
            administrator, mode="allow-all", company_defaults=[], company_restrictions=[],
            company_locks=[], team_grants={})
        self.assertEqual(document.revision, 1)

    def test_a_wildcard_rule_is_accepted_below_a_registrable_name_and_refused_on_a_suffix(self):
        # The product owner asked for subdomain rules (2026-09-18); ADR 0026's
        # wildcard form is what the page now accepts, bounded by the vendored
        # public suffix list at authoring time.
        document = self.create(company_defaults=["*.example.com", "docs.example.com"])
        self.assertEqual(document.company_defaults, ["*.example.com", "docs.example.com"])
        for wildcard in ("*.com", "*.co.uk"):
            with self.subTest(wildcard=wildcard), self.assertRaises(ValidationError):
                self.create(company_defaults=[wildcard])

    def test_a_mode_the_deployment_does_not_serve_is_refused_on_the_page(self):
        # 2026-09-18: a revision saved as allow-all under a defaults-plus-team
        # launcher stopped every generation of the tenant booting.
        with self.settings(HOSTNAME_EGRESS_SERVED_MODE='defaults-plus-team'):
            with self.assertRaisesRegex(ValidationError, 'default rule isn.t available for your company'):
                self.create(mode='allow-all')
            self.assertEqual(self.create(mode='defaults-plus-team').mode, 'defaults-plus-team')
            self.client.force_login(self.network.user)
            network = self.client.get(reverse('settings-panel-data', args=['network'])).json()
            self.assertEqual(network['served_mode'], 'defaults-plus-team')
            self.assertEqual(network['mode'], 'defaults-plus-team')
        with self.settings(HOSTNAME_EGRESS_SERVED_MODE=''):
            self.assertEqual(self.create(mode='allow-all').mode, 'allow-all')

    def test_a_node_authority_deployment_serves_each_company_its_own_mode(self):
        """ADR 0026 amendment 2026-10-13 (ADR 0157 decision 6)."""
        modes = ('none', 'team-only', 'defaults-plus-team', 'allow-all')
        with self.settings(HOSTNAME_EGRESS_SERVED_MODE='allow-all', HOSTNAME_EGRESS_SERVED_MODES=modes):
            for mode in ('team-only', 'allow-all', 'none'):
                with self.subTest(mode=mode):
                    self.assertEqual(self.create(mode=mode).mode, mode)
            self.client.force_login(self.network.user)
            network = self.client.get(reverse('settings-panel-data', args=['network'])).json()
            self.assertEqual((network['served_mode'], network['served_modes']), ('', sorted(modes)))
        with self.settings(HOSTNAME_EGRESS_SERVED_MODES=('team-only', 'none')), \
                self.assertRaisesRegex(ValidationError, 'default rule isn.t available for your company'):
            self.create(mode='allow-all')

    def create(self, actor=None, **changes):
        values = {
            "mode": "defaults-plus-team",
            "company_defaults": ["docs.example.com"],
            "company_restrictions": ["blocked.example.com"],
            "company_locks": [],
            "team_grants": {str(self.team.pk): ["team.example.com"]},
        }
        values.update(changes)
        return create_hostname_policy(actor or self.network, **values)

    def test_authorized_versions_are_tenant_bound_canonical_and_immutable(self):
        first = self.create()
        second = self.create(mode="team-only")
        self.assertEqual((first.revision, second.revision), (1, 2))
        self.assertEqual(first.organization, self.organization)
        self.assertEqual(second.created_by, self.network)
        first.mode = "allow-all"
        with self.assertRaisesRegex(ValidationError, "immutable"):
            first.save()

    def test_member_foreign_team_wildcard_and_noncanonical_lists_are_denied(self):
        foreign = Team.objects.create(
            organization=self.other, name="Foreign", revision=1)
        attempts = (
            (self.member, {}),
            (self.network, {"team_grants": {str(foreign.pk): ["foreign.example.com"]}}),
            (self.network, {"company_defaults": ["*.co.uk"]}),  # a wildcard on a public suffix
        )
        for actor, changes in attempts:
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                self.create(actor, **changes)
        self.assertFalse(HostnamePolicyDocument.objects.exists())


    def test_network_editor_updates_ipv4_tcp_and_preserves_future_address_rules(self):
        tcp = {"cidr": "203.0.113.0/24", "protocol": "tcp",
               "port_start": 443, "port_end": 443}
        ipv6 = {"cidr": "2001:db8::/32", "protocol": "tcp",
                "port_start": 443, "port_end": 443}
        udp = {"cidr": "198.51.100.0/24", "protocol": "udp",
               "port_start": 53, "port_end": 53}
        first = self.create(company_address_grants=[tcp, ipv6, udp],
            team_address_grants={str(self.team.pk): [udp]})
        self.client.force_login(self.network_user)
        snapshot = self.client.get(reverse("settings-panel-data", args=["network"])).json()
        self.assertEqual(snapshot["company_address_grants"], [tcp])
        self.assertEqual(snapshot["team_address_grants"], {})
        replacement = {"cidr": "192.0.2.8/32", "protocol": "tcp",
                       "port_start": 8000, "port_end": 8010}
        group = {"cidr": "192.0.2.0/24", "protocol": "tcp",
                 "port_start": 22, "port_end": 22}
        response = self.client.post(reverse("hostname-policy-update"), self.confirmed({
            "mode": first.mode, "company_defaults": "", "company_restrictions": "",
            "company_locks": "", "team_grants": "{}",
            "company_address_grants": json.dumps([replacement]),
            "company_address_restrictions": "[]", "company_address_locks": "[]",
            "team_address_grants": json.dumps({str(self.team.pk): [group]}),
        }))
        self.assertEqual(response.status_code, 302)
        latest = HostnamePolicyDocument.objects.latest("revision")
        self.assertEqual(latest.company_address_grants, [
            replacement, udp, ipv6])
        self.assertEqual(latest.team_address_grants[str(self.team.pk)], [group, udp])

    def test_network_editor_rejects_unimplemented_address_transports(self):
        self.client.force_login(self.network_user)
        base = {"mode": "defaults-plus-team", "company_defaults": "",
                "company_restrictions": "", "company_locks": "", "team_grants": "{}",
                "company_address_restrictions": "[]", "company_address_locks": "[]",
                "team_address_grants": "{}"}
        for bad in (
            {"cidr": "2001:db8::/32", "protocol": "tcp", "port_start": 443, "port_end": 443},
            {"cidr": "192.0.2.0/24", "protocol": "udp", "port_start": 53, "port_end": 53},
        ):
            with self.subTest(bad=bad):
                response = self.client.post(reverse("hostname-policy-update"), {
                    **base, "company_address_grants": json.dumps([bad])})
                self.assertEqual(response.status_code, 302)
                self.assertFalse(HostnamePolicyDocument.objects.exists())

    def test_generation_export_is_closed_and_compiles_for_the_host(self):
        PolicyTeamMembership.objects.create(
            team=self.team, subject=self.network, revision=1,
            starts_at=datetime.fromtimestamp(1, tz=UTC))
        document = self.create(mode="team-only")
        source = generation_policy_source(
            document, self.network, evaluated_at=100, expires_at=200,
            platform_revision=3)
        self.assertEqual(set(source), {
            "schema", "mode", "policy_revision", "platform_revision",
            "evaluated_at", "expires_at", "company_defaults",
            "company_restrictions", "company_locks", "teams",
            "platform_denials", "mandatory_mediation",
            "company_address_grants", "company_address_restrictions",
            "company_address_locks", "team_address_grants",
            "platform_address_denials", "mandatory_address_mediation",
        })
        compiled = compile_policy(source, public_suffixes={"com"})
        self.assertEqual(decide(
            compiled, hostname="team.example.com", protocol="https", port=443,
            at=101)["decision"], "allow")
        self.assertEqual(decide(
            compiled, hostname="docs.example.com", protocol="https", port=443,
            at=101)["decision"], "deny")

    def test_current_source_compiles_platform_ranges_as_address_denials(self):
        from django.test import override_settings
        from workspaces.hostname_passthrough import unrestricted_passthrough
        from workspaces.hostname_policy import decide_address
        self.create(mode="allow-all",
                    company_address_grants=[{"cidr": "0.0.0.0/0", "protocol": "tcp",
                                             "port_start": 1, "port_end": 65535}])
        context = generation_context({
            "owner": {
                "tenant": str(self.organization.pk),
                "subject": str(self.member.pk),
                "workspace": str(self.workspace.pk),
            },
            "generation": 2,
        }, "allow-all")
        with override_settings(
            NETWORK_PLATFORM_RANGES=("10.9.0.0/16",),
            PLATFORM_DENIALS=("*.corp.example.com",),
            MANDATORY_MEDIATION=("mail.example.com",),
            MANDATORY_ADDRESS_MEDIATION=("192.0.2.0/24",),
        ):
            source = CurrentHostnamePolicySource(mode="allow-all", clock=lambda: 100)(context)
        self.assertEqual({rule["cidr"] for rule in source["platform_address_denials"]},
                         {"169.254.0.0/16", "127.0.0.0/8", "::1/128", "fe80::/10", "10.9.0.0/16"})
        compiled = compile_policy(source, public_suffixes={"com"})
        for address in ("169.254.169.254", "10.9.1.4"):
            with self.subTest(address=address):
                decision = decide_address(compiled, address=address, protocol="tcp",
                                          port=80, at=101)
                self.assertEqual((decision["decision"], decision["reason"]),
                                 ("deny", "platform-denied"))
        for hostname, protocol, port, reason in (
            ("a.corp.example.com", "https", 443, "platform-denied"),
            ("a.corp.example.com", "http", 80, "platform-denied"),
            ("mail.example.com", "https", 443, "mandatory-mediated"),
        ):
            with self.subTest(hostname=hostname, protocol=protocol, port=port):
                decision = decide(compiled, hostname=hostname, protocol=protocol,
                                  port=port, at=101)
                self.assertEqual((decision["decision"], decision["reason"]),
                                 ("deny", reason))
        self.assertFalse(unrestricted_passthrough(compiled))
        decision = decide_address(compiled, address="192.0.2.10", protocol="tcp",
                                  port=443, at=101)
        self.assertEqual((decision["decision"], decision["reason"]),
                         ("deny", "mandatory-mediated"))
        self.assertEqual(decide_address(compiled, address="8.8.8.8", protocol="tcp",
                                        port=80, at=101)["decision"], "allow")
        with self.assertRaisesRegex(ProviderDenied, "configuration is invalid"), \
                override_settings(NETWORK_PLATFORM_RANGES=("10.9.1.1/16",)):
            CurrentHostnamePolicySource(mode="allow-all", clock=lambda: 100)
        with self.assertRaisesRegex(ProviderDenied, "configuration is invalid"), \
                override_settings(PLATFORM_DENIALS=("bad host",)):
            CurrentHostnamePolicySource(mode="allow-all", clock=lambda: 100)


    def test_generation_export_denies_cross_tenant_subject(self):
        document = self.create()
        foreign = Membership.objects.create(
            organization=self.other,
            user=User.objects.create_user(username="foreign"))
        with self.assertRaises(ValidationError):
            generation_policy_source(
                document, foreign, evaluated_at=100, expires_at=200,
                platform_revision=3)


    def test_current_source_binds_tenant_subject_workspace_mode_and_freshness(self):
        document = self.create(mode="allow-all")
        context = generation_context({
            "owner": {
                "tenant": str(self.organization.pk),
                "subject": str(self.member.pk),
                "workspace": str(self.workspace.pk),
            },
            "generation": 7,
        }, "allow-all")
        source = CurrentHostnamePolicySource(
            mode="allow-all", clock=lambda: 100)(context)
        self.assertEqual(source["policy_revision"], document.revision)
        self.assertEqual(source["mode"], "allow-all")
        self.assertEqual(source["evaluated_at"], 100)
        self.assertEqual(source["expires_at"], 700)

    def test_current_source_fails_closed_for_every_identity_or_policy_gap(self):
        context = generation_context({
            "owner": {
                "tenant": str(self.organization.pk),
                "subject": str(self.member.pk),
                "workspace": str(self.workspace.pk),
            },
            "generation": 1,
        }, "team-only")
        source = CurrentHostnamePolicySource(mode="team-only", clock=lambda: 100)
        with self.assertRaisesRegex(ProviderDenied, "source unavailable"):
            source(context)
        self.create(mode="allow-all")
        with self.assertRaisesRegex(ProviderDenied, "source unavailable"):
            source(context)
        self.create(mode="team-only")
        for field in ("tenant", "subject", "workspace"):
            hostile = json.loads(json.dumps(context))
            hostile["owner"][field] = "11111111-1111-4111-8111-111111111111"
            hostile = generation_context(hostile, "team-only")
            with self.subTest(field=field), self.assertRaisesRegex(
                    ProviderDenied, "source unavailable"):
                source(hostile)
        self.member.status = Membership.Status.SUSPENDED
        self.member.save(update_fields=["status"])
        with self.assertRaisesRegex(ProviderDenied, "source unavailable"):
            source(context)

    def test_current_source_rejects_modified_context_and_oversize_lease(self):
        with self.assertRaisesRegex(ProviderDenied, "configuration is invalid"):
            CurrentHostnamePolicySource(
                mode="allow-all", freshness_seconds=601)
        context = generation_context({
            "owner": {
                "tenant": str(self.organization.pk),
                "subject": str(self.member.pk),
                "workspace": str(self.workspace.pk),
            },
            "generation": 1,
        }, "allow-all")
        context["extra"] = "guest-value"
        with self.assertRaisesRegex(ProviderDenied, "source unavailable"):
            CurrentHostnamePolicySource(
                mode="allow-all", clock=lambda: 100)(context)


class SavedPolicyModePreflightTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name="Saved", slug="saved")
        user = User.objects.create_user(username="saved-network")
        self.administrator = Membership.objects.create(
            organization=self.organization, user=user, role=Membership.Role.NETWORK_ADMIN,
            status=Membership.Status.ACTIVE)

    def test_launch_mode_must_be_the_saved_mode_or_there_is_no_policy_yet(self):
        self.assertIsNone(require_saved_policy_mode(self.organization, "allow-all"))
        document = create_hostname_policy(self.administrator, mode="defaults-plus-team",
                                          company_defaults=[], company_restrictions=[], company_locks=[], team_grants={})
        self.assertEqual(require_saved_policy_mode(self.organization, "defaults-plus-team").pk, document.pk)
        with self.assertRaisesRegex(ProviderDenied, "defaults-plus-team .* conflicts with launch mode allow-all"):
            require_saved_policy_mode(self.organization, "allow-all")
        with self.assertRaises(ProviderDenied):
            require_saved_policy_mode(self.organization, "sideways")

    def test_read_only_preflight_reads_the_selected_database(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import sys
        from unittest.mock import patch
        from django.db import connection
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
        from demo_preflight import preflight, read_policy_modes
        other = Organization.objects.create(name="Other", slug="other")
        Organization.objects.create(name="New", slug="new")
        create_hostname_policy(self.administrator, mode="allow-all", company_defaults=[],
                               company_restrictions=[], company_locks=[], team_grants={})
        create_hostname_policy(self.administrator, mode="defaults-plus-team", company_defaults=[],
                               company_restrictions=[], company_locks=[], team_grants={})
        with connection.cursor() as cursor:
            saved, company = read_policy_modes(cursor.cursor, "%s", "saved")
            self.assertEqual(saved[str(self.organization.pk)], ("defaults-plus-team", 2))
            self.assertEqual(company, str(self.organization.pk))
            self.assertNotIn(str(other.pk), saved)
            self.assertIsNotNone(read_policy_modes(cursor.cursor, "%s", "new")[1])
            self.assertIsNone(read_policy_modes(cursor.cursor, "%s", "absent")[1])
            with patch("demo_preflight.selected_policy_modes",
                       side_effect=lambda root, company: read_policy_modes(cursor.cursor, "%s", company)):
                result = preflight("/unused", "allow-all", "saved")
                self.assertEqual(result["conflicts"], {str(self.organization.pk): {
                    "saved_mode": "defaults-plus-team", "revision": 2}})
                self.assertEqual(result["company"], {"slug": "saved", "exists": True, "mode": "defaults-plus-team"})
                self.assertEqual(preflight("/unused", "allow-all", "new")["company"],
                                 {"slug": "new", "exists": True, "mode": None})
                self.assertNotIn("company", preflight("/unused", "allow-all"))
        with TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                preflight(Path(directory), "sideways")
            # Issue 461: a state root without its PostgreSQL selection is never read as SQLite.
            (Path(directory) / "source").mkdir()
            (Path(directory) / "source" / "source.db").write_bytes(b"")
            with self.assertRaises(FileNotFoundError):
                preflight(Path(directory), "team-only")


# --- Merged from scripts/test_hostname_policy_mode.py ---

class HostnamePolicyModeScriptTests(TestCase):
    def setUp(self):
        self.company = Organization.objects.create(name='Fixture', slug='fixture')
        user = User.objects.create_user(username='synthetic', password='x')
        self.admin = Membership.objects.create(user=user, organization=self.company, role=Membership.Role.SECURITY_ADMIN)
        HostnamePolicyDocument.objects.create(organization=self.company, revision=1, mode='defaults-plus-team',
            company_defaults=['example.test'], company_restrictions=[], company_locks=[], team_grants={},
            created_by=self.admin)


    def test_script_keeps_address_rules_across_a_mode_change(self):
        """A mode change carries every saved rule over, address rules included;
        losing an address restriction or lock would widen the policy."""
        from scripts.hostname_policy_mode import main
        from tenancy.hostname_policy import create_hostname_policy
        restriction = {'cidr': '93.184.216.0/24', 'protocol': 'tcp', 'port_start': 443, 'port_end': 443}
        lock = {'cidr': '8.8.8.0/24', 'protocol': 'tcp', 'port_start': 53, 'port_end': 53}
        grant = {'cidr': '1.1.1.0/24', 'protocol': 'tcp', 'port_start': 443, 'port_end': 443}
        create_hostname_policy(self.admin, mode='defaults-plus-team', company_defaults=['example.test'],
            company_restrictions=[], company_locks=[], team_grants={},
            company_address_grants=[grant], company_address_restrictions=[restriction],
            company_address_locks=[lock], team_address_grants={})
        arguments = ['--state-root', '/state', '--company', 'fixture', '--mode', 'team-only']
        # A state root without its selected PostgreSQL profile changes nothing.
        refused = mock.patch('scripts.hostname_policy_mode.configure_operator_database',
                             side_effect=ProviderDenied('unavailable'))
        with refused, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(arguments), 2)
        self.assertEqual(current_hostname_policy(self.company).revision, 2)
        with mock.patch('scripts.hostname_policy_mode.configure_operator_database') as configure, \
                contextlib.redirect_stdout(io.StringIO()):
            code = main(arguments)
        self.assertEqual(code, 0)
        configure.assert_called_once_with(Path('/state'))
        saved = current_hostname_policy(self.company)
        self.assertEqual((saved.revision, saved.mode), (3, 'team-only'))
        self.assertEqual(saved.company_defaults, ['example.test'])
        self.assertEqual([rule['cidr'] for rule in saved.company_address_grants], ['1.1.1.0/24'])
        self.assertEqual([rule['cidr'] for rule in saved.company_address_restrictions], ['93.184.216.0/24'])
        self.assertEqual([rule['cidr'] for rule in saved.company_address_locks], ['8.8.8.0/24'])
        self.assertEqual(saved.delta_counts.get('new-address', 0), 0)
