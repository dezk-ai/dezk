"""The queries one idle publisher cycle and one node poll send, per stage label.

The bounds are today's counts with a small margin. A change that adds queries
to a stage fails here; a change that removes some tightens the bound.
"""
import collections
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.db import connection
from django.test import Client, TestCase
from django.utils import timezone

from control_plane import query_volume
from tenancy.hostname_policy import create_hostname_policy
from tenancy.models import Membership, Organization, User
from testing.edition_test_support import content_service_answer
from workspaces.models import Workspace
from workspaces.node_authority import NodeAuthorityBinding
from workspaces.node_world_runtime import WORLD_OPERATIONS
from .content_publisher import ContentPublisher
from .desktop import DesktopIssuer, enroll_desktop
from .node_authority import _checked, _published, current_node_authority
from .node_network import NodeNetworkPublisher

MEMBERS = 4
CYCLES = 6  # thirty seconds of an idle publisher: one document lifetime
POLL = 'NodePublicationService:node.current'


class PublisherFixture:
    """One company with MEMBERS signed-in members, one standing schedule, and a node-mode publisher."""

    extra_operations = ()

    @classmethod
    def setUpTestData(cls):
        """Share the seed rows. Each test starts its own publisher and clock."""
        super().setUpTestData()
        cls.seed_time = timezone.now()
        with mock.patch('django.utils.timezone.now', return_value=cls.seed_time):
            cls.seed_company()

    @classmethod
    def seed_company(cls):
        cls.organization = Organization.objects.create(name='Counted', slug='counted')
        cls.members = []
        for index in range(MEMBERS):
            user = User.objects.create_user(username=f'counted-{index}', date_joined=cls.seed_time)
            member = Membership.objects.create(user=user, organization=cls.organization,
                role=Membership.Role.NETWORK_ADMIN if index == 0 else Membership.Role.MEMBER)
            workspace = Workspace.objects.create(subject=member, desired_state=Workspace.State.AWAKE,
                                                 observed_state=Workspace.State.AWAKE)
            client = Client()
            client.force_login(user)
            enroll_desktop(SimpleNamespace(user=user, session=client.session), member, workspace,
                           f'counted-csrf-token-{index}-characters-long')
            cls.members.append((member, workspace))
        create_hostname_policy(cls.members[0][0], mode='allow-all', company_defaults=[],
                               company_restrictions=[], company_locks=[], team_grants={})

    def setUp(self):
        self.clock = [self.seed_time]
        self.enterContext(mock.patch('django.utils.timezone.now', side_effect=lambda: self.clock[0]))
        for held in (_checked, _published):
            held.clear()
            self.addCleanup(held.clear)
        self.addCleanup(query_volume.labelled, 'other')
        self.binding = NodeAuthorityBinding(str(uuid4()), str(self.organization.pk),
                                            str(self.organization.authority_epoch))
        member, workspace = self.members[1]
        self.standing = [{'id': str(uuid4()), 'conversation': str(uuid4()), 'ends': None,
                          'owner': {'tenant': str(self.organization.pk), 'subject': str(member.pk),
                                    'workspace': str(workspace.pk)},
                          'proposer_session_digest': 'a' * 64, 'proposer_run': str(uuid4()),
                          'permission_revision': workspace.authority_revision, 'authority_digest': None}]
        self.audits = []
        publisher = object.__new__(ContentPublisher)
        publisher.config = {'tenant': str(self.organization.pk), 'node_authority': True,
                            'targets': {'content': {'id': 'c'}, 'custody': {'id': 'k'}}}
        publisher.node_network = NodeNetworkPublisher(
            self.binding, self.audit, operations=tuple(sorted({*WORLD_OPERATIONS, *self.extra_operations})))
        publisher.company_networks, publisher._skill_catalog_previous = {}, {}
        publisher.acks, publisher.timings = {}, {}
        publisher._stage, publisher._entered = 'startup', 0.0
        publisher.issuer = DesktopIssuer(issuer_incarnation=uuid4(), audit_publish=lambda record: True)
        publisher.call = self.content_call
        self.publisher = publisher

    def audit(self, document):
        event = str(uuid4())
        self.audits.append(event)
        return event

    def content_call(self, target, request):
        if request['action'] == 'schedule.standing':
            return [dict(item) for item in self.standing]
        if request['action'] == 'schedule.bind':
            for item in self.standing:
                if item['id'] == request['schedule']:
                    item['authority_digest'] = request['authority_digest']
            return True
        if request['action'] == 'room.standing':
            return []
        answer = content_service_answer(request)
        if answer is None:
            raise AssertionError(f'unexpected content call {request["action"]}')
        return answer

    def advance(self, seconds=5):
        self.clock[0] += timedelta(seconds=seconds)

    def counted(self, action):
        """The queries ``action`` sends, by the query volume label they run under."""
        counts = collections.Counter()

        def count(execute, sql, params, many, context):
            counts[query_volume.label.get()] += 1
            return execute(sql, params, many, context)
        with connection.execute_wrapper(count):
            action()
        return counts

    def idle_cycles(self, cycles=CYCLES):
        """Settle the publisher, then count CYCLES idle cycles five seconds apart."""
        for _ in range(2):
            self.publisher.cycle()
            self.advance()
        total = collections.Counter()
        for _ in range(cycles):
            total.update(self.counted(self.publisher.cycle))
            self.advance()
        return total

    def poll(self):
        def call():
            query_volume.labelled(POLL)
            current_node_authority(self.binding)
        return self.counted(call)[POLL]


class PublisherQueryCountTests(PublisherFixture, TestCase):
    # Queries for six idle cycles. Measured on 2026-10-14: the baseline (main at 267f42e46),
    # then after one build per publication and no unchanged rewrite (step 2),
    # then after renewing an eligibility only near its expiry (step 3),
    # then after not enrolling an unchanged standing schedule again (step 4),
    # then with the ADR 0159 source fingerprint (Phase 2). These counts include the
    # savepoint statements of nested transactions, which are round trips too.
    # The margin is about 10%; a lower count after a change tightens the bound.
    CYCLE_BOUNDS = {
        'publisher:configuration': 7,  # measured 6
        'publisher:schedule-standing': 14,  # measured 48, then 12
        'publisher:rooms': 7,  # measured 6
        'publisher:room-turns': 7,  # measured 6
        'publisher:eligibility-refresh': 14,  # measured 12 after shared renewal reads
        'publisher:eligibility-renewal-batch': 50,  # measured 45
        'publisher:node-renewal-batch': 60,  # measured 54, including retained fingerprints
        'publisher:node-authority': 110,  # measured 100 after shared renewal reads
    }
    # ADR 0162: this fixture calls the checked database fallback directly.
    # It now checks all sources on every call (56 queries). The shared memory
    # poll's zero-query path is measured in test_node_poll.
    POLL_BOUNDS = {'after-publication': 62, 'first': 62, 'reused': 62}

    def test_idle_query_bounds_cover_thirty_seconds_and_a_full_minute(self):
        counts = self.idle_cycles()
        unbounded = set(counts) - set(self.CYCLE_BOUNDS)
        self.assertFalse(unbounded, f'stages without a bound: {sorted(unbounded)}')
        for stage, bound in self.CYCLE_BOUNDS.items():
            with self.subTest(stage=stage):
                self.assertLessEqual(counts[stage], bound, dict(sorted(counts.items())))

        # Continue the same settled trace to the fingerprint's 60 s limit.
        for _ in range(6):
            counts.update(self.counted(self.publisher.cycle))
            self.advance()
        self.assertLessEqual(counts['publisher:node-authority'], 352, dict(sorted(counts.items())))  # measured 320

    def test_published_members_and_schedule_keep_node_polls_within_bounds(self):
        # The cycle that gives stored work its authority wakes the runtime's due read once; the next one does not.
        from django.test.utils import CaptureQueriesContext
        from workspaces.stream_wake import ROOM_DUE
        for notices in (1, 0):
            with CaptureQueriesContext(connection) as queries:
                self.publisher.cycle()
            self.assertEqual(sum(ROOM_DUE in query['sql'] for query in queries.captured_queries), notices)
            self.advance()
        from .models import NodeAuthorityPublication
        from workspaces.node_authority import NodeAuthorityDocument
        self.idle_cycles(cycles=1)
        document = NodeAuthorityDocument.decode(bytes(NodeAuthorityPublication.objects.get().document))
        self.assertEqual(len(document.policies), MEMBERS)
        self.assertEqual(len(document.sessions), MEMBERS + 1)
        self.assertIsNotNone(self.standing[0]['authority_digest'])
        after_publication = self.poll()
        _checked.clear()
        first, reused = self.poll(), self.poll()
        counts = {'after-publication': after_publication, 'first': first, 'reused': reused}
        for name, bound in self.POLL_BOUNDS.items():
            with self.subTest(poll=name):
                self.assertLessEqual(counts[name], bound, counts)


class PublisherCadenceTests(PublisherFixture, TestCase):
    """Fewer renewals, the same revocations."""

    def stored(self):
        from .models import NodeAuthorityPublication
        from workspaces.node_authority import NodeAuthorityDocument
        return NodeAuthorityDocument.decode(bytes(NodeAuthorityPublication.objects.get().document))

    def test_leases_and_the_node_document_stay_valid_across_idle_cycles(self):
        from .models import DesktopEligibility
        self.idle_cycles(cycles=1)
        renewals = collections.Counter()
        for _ in range(24):  # two minutes
            before = dict(DesktopEligibility.objects.values_list('pk', 'revision'))
            self.publisher.cycle()
            now = self.clock[0]
            for row in DesktopEligibility.objects.filter(revoked_at=None):
                self.assertGreaterEqual(row.valid_until - now, timedelta(seconds=15))
                renewals[row.pk] += row.revision != before[row.pk]
            document = self.stored()
            now_ms = int(now.timestamp() * 1000)
            self.assertGreaterEqual(min([document.expires_at_ms, *(item.expires_at_ms for item in document.sessions)])
                                    - now_ms, 15_000)
            self.assertEqual(len(document.sessions), MEMBERS + 1)
            self.advance()
        # Renewed about every 20 s, not every 5 s.
        self.assertEqual(set(renewals.values()), {6})
