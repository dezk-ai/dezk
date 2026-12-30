"""ADR 0120 observe mode: tests 15 and 16 at the control-plane level."""
import json
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .hostname_policy import create_hostname_policy
from .models import HostnamePolicyDocument, Membership, NetworkPolicyObservation, Organization, Team, User
from .network_observation import (
    OBSERVATION_DAYS, current_observation, enforce_observation,
    start_observation, withdraw_observation,
)


ADDRESS = {"cidr": "203.0.113.0/24", "protocol": "tcp", "port_start": 443, "port_end": 443}
WIDER_ADDRESS = {"cidr": "198.51.100.0/24", "protocol": "tcp", "port_start": 443, "port_end": 443}


class NetworkObservationFixture:
    def setUp(self):
        self.organization = Organization.objects.create(name="First", slug="first")
        self.other = Organization.objects.create(name="Other", slug="other")
        self.network_user = User.objects.create_user(username="network")
        self.network = Membership.objects.create(
            organization=self.organization, user=self.network_user, role=Membership.Role.NETWORK_ADMIN)
        self.member_user = User.objects.create_user(username="member")
        self.member = Membership.objects.create(organization=self.organization, user=self.member_user)
        self.team = Team.objects.create(organization=self.organization, name="Engineering", revision=1)
        self.now = timezone.now()

    def policy(self, **changes):
        fields = dict(mode="defaults-plus-team", company_defaults=["docs.example.com", "www.example.com"],
                      company_restrictions=[], company_locks=[], team_grants={},
                      company_address_grants=[ADDRESS], company_address_restrictions=[],
                      company_address_locks=[], team_address_grants={})
        fields.update(changes)
        return fields

    def enforce(self, **changes):
        return create_hostname_policy(self.network, **self.policy(**changes))

    def observe(self, actor=None, now=None, **changes):
        return start_observation(actor or self.network, now=now or self.now, **self.policy(**changes))


class StartObservationTests(NetworkObservationFixture, TestCase):


    def test_a_platform_adjacent_candidate_and_a_candidate_without_an_enforced_policy_are_refused(self):
        with self.assertRaisesMessage(ValidationError, "Save a network policy before observing a candidate."):
            self.observe()
        self.enforce()
        with self.assertRaisesMessage(ValidationError, "overlaps a platform range"):
            self.observe(company_address_grants=[{"cidr": "169.254.169.254/32", "protocol": "tcp",
                                                  "port_start": 80, "port_end": 80}])
        self.assertFalse(NetworkPolicyObservation.objects.exists())

    def test_only_a_network_or_security_administrator_of_the_tenant_may_observe(self):
        self.enforce()
        with self.assertRaisesMessage(ValidationError, "Hostname policy authoring is unavailable."):
            self.observe(actor=self.member, company_defaults=["docs.example.com"])
        security = Membership.objects.create(
            organization=self.organization, user=User.objects.create_user(username="security"),
            role=Membership.Role.SECURITY_ADMIN)
        self.assertEqual(self.observe(actor=security, company_defaults=["docs.example.com"]).started_by, security)

    def test_a_second_observing_candidate_is_refused_until_the_first_ends(self):
        self.enforce()
        first = self.observe(company_defaults=["docs.example.com"])
        with self.assertRaisesMessage(ValidationError, "already being observed"):
            self.observe(company_defaults=["www.example.com"])
        withdraw_observation(self.network, first, now=self.now)
        second = self.observe(company_defaults=["www.example.com"])
        self.assertNotEqual(first.pk, second.pk)

    def test_the_candidate_is_validated_by_the_policy_cleaners(self):
        self.enforce()
        with self.assertRaises(ValidationError):
            self.observe(company_defaults=["not a hostname"])
        with self.assertRaises(ValidationError):
            self.observe(team_grants={str(self.team.pk): ["docs.example.com"], "bad": []})
        row = NetworkPolicyObservation(
            organization=self.organization, candidate={"mode": "none"}, candidate_digest="0" * 64,
            base_revision=1, delta_counts={}, started_by=self.network, started_at=self.now,
            expires_at=self.now + timedelta(days=1))
        with self.assertRaises(ValidationError):
            row.save()


class ObservationEndTests(NetworkObservationFixture, TestCase):
    """ADR 0120 test 16: observation ends on enforcement, withdrawal, or the fourteenth day."""


    def test_enforcing_stores_the_candidates_delta_counts_and_audits_them(self):
        """Found by the iteration 455 live run: the enforced revision had no counts."""
        self.enforce()
        row = self.observe(company_defaults=["docs.example.com"])
        ended = enforce_observation(self.network, row, now=self.now)
        document = ended.enforced_revision
        self.assertEqual(document.delta_counts["restriction"], 2)
        self.assertEqual(document.delta_counts, row.delta_counts)
        self.assertEqual((document.mode, document.revision), ("defaults-plus-team", 2))

    def test_a_candidate_platform_adjacent_at_enforce_time_is_refused(self):
        # A platform range added after the observation started overlaps the
        # candidate's address grant; enforcement compares again and refuses.
        self.enforce()
        row = self.observe(company_defaults=["docs.example.com"])
        with override_settings(NETWORK_PLATFORM_RANGES=("203.0.113.0/24",)):
            with self.assertRaisesMessage(ValidationError, "overlaps addresses the platform itself uses"):
                enforce_observation(self.network, row, now=self.now)
        row.refresh_from_db()
        self.assertEqual(row.state, "observing")
        self.assertEqual(HostnamePolicyDocument.objects.count(), 1)


    def test_observation_expires_on_the_fourteenth_day_under_a_frozen_clock(self):
        self.enforce()
        row = self.observe(company_defaults=["docs.example.com"])
        just_before = self.now + timedelta(days=OBSERVATION_DAYS) - timedelta(seconds=1)
        self.assertEqual(current_observation(self.organization, now=just_before), row)
        day_fourteen = self.now + timedelta(days=OBSERVATION_DAYS)
        self.assertIsNone(current_observation(self.organization, now=day_fourteen))
        row.refresh_from_db()
        self.assertEqual((row.state, row.ended_at, row.ended_by), ("expired", day_fourteen, None))
        with self.assertRaisesMessage(ValidationError, "The observation already ended."):
            enforce_observation(self.network, row, now=day_fourteen)
        self.assertEqual(HostnamePolicyDocument.objects.count(), 1)


    def test_enforcing_is_refused_once_the_enforced_policy_moved_past_the_base_revision(self):
        self.enforce()
        row = self.observe(company_defaults=["docs.example.com"])
        self.enforce(company_defaults=["www.example.com"])
        with self.assertRaisesMessage(ValidationError, "changed since observation started"):
            enforce_observation(self.network, row, now=self.now)
        row.refresh_from_db()
        self.assertEqual(row.state, "observing")

    def test_an_ended_row_is_immutable_and_a_live_row_changes_only_by_ending(self):
        self.enforce()
        row = self.observe(company_defaults=["docs.example.com"])
        row.base_revision = 7
        with self.assertRaisesMessage(ValidationError, "change only when they end"):
            row.save()
        row.refresh_from_db()
        withdraw_observation(self.network, row, now=self.now)
        row.refresh_from_db()
        row.state = "enforced"
        with self.assertRaisesMessage(ValidationError, "immutable"):
            row.save()

    def test_observation_ending_checks_ending_actor_and_allows_demoted_starter(self):
        self.enforce()
        row = self.observe(company_defaults=["docs.example.com"])
        outsider = Membership.objects.create(
            organization=self.other, user=User.objects.create_user(username="outsider"),
            role=Membership.Role.NETWORK_ADMIN)
        for action in (enforce_observation, withdraw_observation):
            with self.subTest(action=action.__name__):
                with self.assertRaisesMessage(ValidationError, "No candidate is being observed."):
                    action(outsider, row, now=self.now)
        row.refresh_from_db()
        self.assertEqual(row.state, "observing")

        # After the starter loses their admin role, another admin can withdraw/enforce and expiry still works.
        from .models import MembershipRole
        withdraw_observation(self.network, row, now=self.now)
        second_user = User.objects.create_user(username="second-net-admin")
        second = Membership.objects.create(
            organization=self.organization, user=second_user, role=Membership.Role.NETWORK_ADMIN)
        # Demote starter after observation begins: withdrawal by another admin still works.
        row = self.observe(company_defaults=["docs.example.com"])
        MembershipRole.objects.filter(membership=self.network).delete()
        MembershipRole.objects.create(membership=self.network, role=Membership.Role.MEMBER)
        self.network.refresh_from_db()
        withdraw_observation(second, row, now=self.now)
        row.refresh_from_db()
        self.assertEqual(row.state, "withdrawn")
        self.assertEqual(row.ended_by_id, second.pk)

        # Confirm the candidate payload is valid with an active admin, then refused for the demoted starter.
        new_fields = dict(
            organization=self.organization, candidate=row.candidate, candidate_digest=row.candidate_digest,
            base_revision=row.base_revision, delta_counts=row.delta_counts,
            started_at=self.now, expires_at=self.now + timedelta(days=14),
        )
        NetworkPolicyObservation(started_by=second, **new_fields).full_clean()
        with self.assertRaisesMessage(ValidationError, "Network observation actor must be an active tenant administrator."):
            NetworkPolicyObservation(started_by=self.network, **new_fields).full_clean()

        # Suspend second after starting a fresh observation, then verify both suspended and demoted
        # ending actors are refused while a third active admin can still enforce.
        row2 = start_observation(second, now=self.now, **self.policy(company_defaults=["docs.example.com"]))
        Membership.objects.filter(pk=second.pk).update(status=Membership.Status.SUSPENDED)
        second.refresh_from_db()
        third_user = User.objects.create_user(username="third-net-admin")
        third = Membership.objects.create(
            organization=self.organization, user=third_user, role=Membership.Role.SECURITY_ADMIN)
        for label, bad_actor in (("suspended_second", second), ("demoted_starter", self.network)):
            with self.subTest(bad_ending_actor=label):
                row2.state = NetworkPolicyObservation.State.WITHDRAWN
                row2.ended_at = self.now
                row2.ended_by = bad_actor
                with self.assertRaisesMessage(
                    ValidationError, "Network observation ending actor must be an active tenant administrator."
                ):
                    row2.save()
                row2.refresh_from_db()
        enforce_observation(third, row2, now=self.now)
        row2.refresh_from_db()
        self.assertEqual(row2.state, "enforced")

        # Expiration via expire_observations / current_observation also works when starter was demoted.
        row3 = start_observation(third, now=self.now, **self.policy(company_defaults=["docs.example.com"]))
        MembershipRole.objects.filter(membership=third).delete()
        MembershipRole.objects.create(membership=third, role=Membership.Role.MEMBER)
        Membership.objects.filter(pk=third.pk).update(status=Membership.Status.SUSPENDED)
        later = self.now + timedelta(days=14)
        self.assertIsNone(current_observation(self.organization, now=later))
        row3.refresh_from_db()
        self.assertEqual(row3.state, "expired")


class ObservationViewTests(NetworkObservationFixture, TestCase):
    FORM = {"mode": "defaults-plus-team", "company_defaults": "docs.example.com\n",
            "company_restrictions": "", "company_locks": "", "team_grants": "{}"}

    def post(self, url, form=None):
        """ADR 0084 step 4b: a form post, then the bootstrap the standalone page reads after its redirect."""
        self.assertEqual(self.client.post(url, form or {}).status_code, 302)
        return self.client.get(reverse("api-bootstrap")).json()

    @staticmethod
    def notices(data):
        return " ".join(text for text in (data["notices"]["network"], data["notices"]["settings"]) if text)

    def test_the_network_form_starts_an_observation_and_the_snapshot_shows_it(self):
        self.enforce()
        self.client.force_login(self.network_user)
        response = self.post(reverse("network-observation-start"), self.FORM)
        row = NetworkPolicyObservation.objects.get()
        self.assertIn("Trial rules are running beside your current rules until", self.notices(response))
        self.assertEqual(row.candidate["company_address_grants"], [ADDRESS])  # unposted address rules kept
        snapshot = response["snapshots"]["network"]
        self.assertEqual(snapshot["revision"], 1)
        self.assertEqual(snapshot["observe_action"], reverse("network-observation-start"))
        observation = snapshot["observation"]
        self.assertEqual(set(observation), {"state", "started_at", "expires_at", "base_revision", "observed_revision",
                                            "delta_counts", "candidate_digest", "observe_url", "enforce_url",
                                            "withdraw_url", "report_url"})
        self.assertEqual(observation["observed_revision"], 2)
        self.assertEqual((observation["state"], observation["candidate_digest"], observation["base_revision"]),
                         ("observing", row.candidate_digest, 1))
        self.assertEqual(observation["enforce_url"], reverse("network-observation-enforce"))
        self.assertEqual(observation["withdraw_url"], reverse("network-observation-withdraw"))
        self.assertEqual(observation["delta_counts"]["restriction"], 2)

    def test_a_widening_form_post_is_refused_with_a_notice(self):
        self.enforce()
        self.client.force_login(self.network_user)
        response = self.post(reverse("network-observation-start"), {**self.FORM, "mode": "allow-all"})
        self.assertIn("A candidate that widens policy cannot be observed.", self.notices(response))
        self.assertFalse(NetworkPolicyObservation.objects.exists())
        self.assertIsNone(response["snapshots"]["network"]["observation"])

    def test_enforce_and_withdraw_posts_end_the_observation(self):
        self.enforce()
        self.client.force_login(self.network_user)
        response = self.post(reverse("network-observation-enforce"))
        self.assertIn("No trial is running.", self.notices(response))
        self.client.post(reverse("network-observation-start"), self.FORM)
        response = self.post(reverse("network-observation-enforce"))
        self.assertIn("The trial rules are now your network rules.", self.notices(response))
        self.assertEqual(HostnamePolicyDocument.objects.get(revision=2).company_defaults, ["docs.example.com"])
        self.assertEqual(NetworkPolicyObservation.objects.get().state, "enforced")
        self.assertIsNone(response["snapshots"]["network"]["observation"])
        self.client.post(reverse("network-observation-start"), {**self.FORM, "company_defaults": ""})
        response = self.post(reverse("network-observation-withdraw"))
        self.assertIn("The trial was canceled.", self.notices(response))
        self.assertEqual(NetworkPolicyObservation.objects.latest("started_at").state, "withdrawn")
        self.assertEqual(HostnamePolicyDocument.objects.count(), 2)

    def test_a_member_outside_the_network_roles_sees_nothing(self):
        self.enforce()
        self.client.force_login(self.member_user)
        for name in ("network-observation-start", "network-observation-enforce", "network-observation-withdraw"):
            with self.subTest(name=name):
                self.assertEqual(self.client.post(reverse(name), self.FORM).status_code, 404)
                self.assertEqual(self.client.get(reverse(name)).status_code, 405)
        self.assertFalse(NetworkPolicyObservation.objects.exists())

    def test_the_address_fields_merge_as_the_save_form_does(self):
        self.enforce()
        self.client.force_login(self.network_user)
        self.client.post(reverse("network-observation-start"), {
            **self.FORM, "company_defaults": "docs.example.com\nwww.example.com",
            "company_address_grants": json.dumps([]), "company_address_restrictions": "[]",
            "company_address_locks": "[]", "team_address_grants": "{}"})
        row = NetworkPolicyObservation.objects.get()
        self.assertEqual(row.candidate["company_address_grants"], [])
        self.assertEqual(row.delta_counts["restriction"], 2)


class ObservationReportTests(NetworkObservationFixture, TestCase):
    """ADR 0120 test 14: the report lists the subjects and destinations the
    candidate would deny, read from the node's observation service."""

    def serve(self, store):
        import os
        import threading
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from workspaces.service_rpc import serve
        from workspaces.network_observation import NetworkObservationService
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "observation.sock"
        server = serve(path, NetworkObservationService(store, reader_uids=frozenset({os.getuid()})))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
        thread.start()

        def stop():
            server.shutdown()
            thread.join(timeout=2)
            server.server_close()
        self.addCleanup(stop)
        overrides = override_settings(NETWORK_OBSERVATION_SOCKET=str(path), NETWORK_OBSERVATION_UID=os.getuid())
        overrides.enable()
        self.addCleanup(overrides.disable)
        return path

    def store(self):
        # The PostgreSQL observation store has its own tests.
        from workspaces.test_network_observation_service import FakeObservationStore
        return FakeObservationStore()

    def record(self, store, row, destination, *, count=1, kind="hostname", reason="restricted", at=None):
        at = int((at or row.started_at).timestamp())
        for _ in range(count):
            store.record(tenant=str(self.organization.pk), subject=str(self.member.pk), policy_revision=2,
                         policy_digest="c" * 64, kind=kind, destination=destination, reason=reason, now=at)


    def test_an_unavailable_or_unconfigured_service_is_reported_not_failed(self):
        self.enforce()
        self.observe(company_defaults=["docs.example.com"])
        self.client.force_login(self.network_user)
        with override_settings(NETWORK_OBSERVATION_SOCKET="", NETWORK_OBSERVATION_UID=-1):
            report = self.client.get(reverse("network-observation-report")).json()
        self.assertEqual((report["configured"], report["unavailable"], report["rows"]), (False, True, []))
        with override_settings(NETWORK_OBSERVATION_SOCKET="/nonexistent/observation.sock",
                               NETWORK_OBSERVATION_UID=0):
            report = self.client.get(reverse("network-observation-report")).json()
        self.assertEqual((report["configured"], report["unavailable"], report["rows"]), (True, True, []))

    def test_the_report_is_only_for_network_roles_and_only_while_observing(self):
        self.enforce()
        self.client.force_login(self.network_user)
        self.assertEqual(self.client.get(reverse("network-observation-report")).status_code, 404)
        self.observe(company_defaults=["docs.example.com"])
        self.assertEqual(self.client.get(reverse("network-observation-report")).status_code, 200)
        self.assertEqual(self.client.post(reverse("network-observation-report")).status_code, 405)
        self.client.force_login(self.member_user)
        self.assertEqual(self.client.get(reverse("network-observation-report")).status_code, 404)

    def test_a_frozen_report_is_copied_onto_the_row_when_the_observation_ends(self):
        self.enforce()
        row = self.observe(company_defaults=["docs.example.com"])
        store = self.store()
        self.record(store, row, "www.example.com", count=2)
        self.serve(store)
        later = self.now + timedelta(days=2)
        ended = withdraw_observation(self.network, row, now=later)
        self.assertEqual(ended.report["schema"], 1)
        self.assertEqual(ended.report["taken_at"], later.isoformat())
        self.assertEqual((ended.report["unavailable"], ended.report["rows_total"], ended.report["overflow"]),
                         (False, 1, 0))
        self.assertEqual([(item["destination"], item["count"]) for item in ended.report["rows"]],
                         [("www.example.com", 2)])
        # Ended rows keep their copy; the live view no longer has an observation.
        self.assertEqual(NetworkPolicyObservation.objects.get(pk=row.pk).report["rows"][0]["count"], 2)
        self.assertEqual(self.client.get(reverse("network-observation-report")).status_code, 302)
