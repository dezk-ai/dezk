"""Asynchronous content publication over authenticated local service channels.

No conversation bodies, per-request calls, or desktop placement enter this path.
"""
import hashlib
import json
import time
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from uuid import UUID

from django.utils import timezone as django_timezone

from control_plane import query_volume
from tenancy.models import Membership
from workspaces.models import Workspace
from .desktop import DesktopIssuer, enroll_room_turn, enroll_schedule, revoke_room_turn, revoke_schedule
from .models import DesktopEligibility, RoomTurnAuthority, ScheduleAuthority
from .services import LeaseDenied
from .content_cadence import ContentCadence, ROOM_RESEND_SECONDS, CATALOG_REFRESH_SECONDS
from workspaces.activity_state import DEFAULT_REACH_DAYS
from workspaces.edition import audit_accepted
from workspaces.service_rpc import RPC_MAX_RESPONSE_LIMIT, RPC_RESPONSE_LIMIT, canonical, rpc
from workspaces.skill_catalog_contract import CATALOG_REQUEST_BYTES


ROOM_TURN_HORIZON = timedelta(minutes=30)  # ADR 0133: a room turn's authority outlives its request by this
SCHEDULE_HORIZON = timedelta(days=31)  # the store's horizon plus a day of lateness
EGRESS_EXPIRY_INTERVAL = 60.0  # seconds between expiry sweeps of pending egress access requests
PUBLICATION_RETENTION_INTERVAL = 60.0  # seconds between eligibility publication retention sweeps
SIGN_IN_RETENTION_INTERVAL = 86400.0  # seconds between expired session and sign-in failure sweeps
RECORD_RETENTION_INTERVAL = 86400.0  # seconds between control-plane record purges (slice A)
ASSISTANT_RETENTION_INTERVAL = 3600.0  # seconds between assistant conversation purges
# A live eligibility's 30 s lease is renewed only when less than this is left,
# so a five-second cycle renews it about every 20 s with at least two cycles to spare.
# Its sources are still checked every cycle.
ELIGIBILITY_RENEW_BELOW = timedelta(seconds=15)
SCHEDULE_RESEND_SECONDS = 60.0  # An unchanged standing schedule is enrolled again this often


def log_message(message):
    print(f'{time.strftime("%H:%M:%S")} {message}', flush=True)


_log = log_message


def catalog_add_request(token, item):
    """One `skill_catalog.add` request for one published revision."""
    revision = asdict(item)
    if not item.ambient_guide:
        revision.pop('ambient_guide')
    if not item.assistants:
        revision.pop('assistants')
    return {'action': 'skill_catalog.add', 'token': token, 'revision': revision}


def catalog_frame_fits(item):
    """True when the revision fits in one content-service request line.

    A revision past the bound is left out of the snapshot, so only that skill
    is unavailable; one large bundle must not fail every member's catalog
    (project-plan 1.0.4 was 66,494 bytes on the wire).
    """
    if len(canonical(catalog_add_request(str(UUID(int=0)), item))) + 1 <= CATALOG_REQUEST_BYTES:
        return True
    _log(f'Skill revision too large for the catalog: name={item.name} revision={item.revision}')
    return False


class CatalogWorker:
    """Owner, 2026-11-08, option A: skill catalog publication on its own thread.

    The catalog sends one content request for each revision. Under member load each request
    waits for a content slot, and one catalog took 34 s; in the publisher's one loop that
    held back node renewal past the 30 s lease and closed every node read of the company. The
    catalog grants no authority and its content copy expires on its own, so it runs here and
    the node path never waits for it. Only the newest request for a company is kept."""

    def __init__(self, publish):
        import threading
        self.publish = publish
        self.queued = {}
        self.condition = threading.Condition()
        self.stopped = False
        self.thread = threading.Thread(target=self._run, name='skill-catalog', daemon=True)
        self.thread.start()

    def request(self, content, tenant, unchanged, metadata_before):
        with self.condition:
            self.queued[tenant] = (content, unchanged, metadata_before)
            self.condition.notify()

    def stop(self):
        with self.condition:
            self.stopped = True
            self.condition.notify()

    def _run(self):
        from django.db import close_old_connections
        while True:
            with self.condition:
                while not self.queued and not self.stopped:
                    self.condition.wait()
                if self.stopped:
                    return
                tenant, (content, unchanged, metadata_before) = next(iter(self.queued.items()))
                del self.queued[tenant]
            close_old_connections()
            try:
                self.publish(content, tenant, unchanged=unchanged, metadata_before=metadata_before)
            except Exception as exc:
                _log(f'Skill catalog unavailable: tenant={tenant} stage=worker reason={type(exc).__name__}')
            finally:
                close_old_connections()


class ContentPublisher:
    _egress_expired_at = None  # monotonic time of the last egress-expiry stage
    _publications_swept_at = None  # monotonic time of the last publication retention stage
    _sign_ins_swept_at = None  # monotonic time of the last sign-in retention stage
    _records_swept_at = None  # monotonic time of the last control-plane record purge
    _assistants_swept_at = None  # monotonic time of the last assistant conversation purge

    def __init__(self, config):
        self.config = config
        self.node_network = None
        if config.get('node_network') is not None:
            from .node_network import NodeNetworkPublisher
            from workspaces.node_authority import NodeAuthorityBinding
            from workspaces.node_authority_source import NodePublicationAudit
            node = config['node_network']
            self.node_network = NodeNetworkPublisher(NodeAuthorityBinding(**node['binding']),
                NodePublicationAudit(config['audit_socket'], audit_uid=node['audit_uid']),
                operations=tuple(node.get('operations', ())))
        from .node_poll import NodePollCache
        self.node_poll_cache = (NodePollCache(self.node_network.binding.node, config.get('world'))
            if config.get('node_authority') and self.node_network is not None else None)
        self.content_cadence = None
        self.company_networks = {}
        self._skill_catalog_previous = {}
        self.timings = {}
        self._stage, self._entered = 'startup', time.monotonic()
        self._worker_stage = 'startup'
        self.issuer = DesktopIssuer(issuer_incarnation=config['issuer_incarnation'], audit_publish=self.audit)
        self.node_wake, self._node_wake_pending = None, False
        if config.get('node_wake') is not None:
            if self.node_poll_cache is None:
                raise LeaseDenied('Node wake requires the change-driven publisher.')
            from workspaces.node_wake import NodeWakeSender
            self.node_wake = NodeWakeSender(config['node_wake'])

    @property
    def stage(self):
        if self._on_catalog_worker():
            return self._worker_stage
        return self._stage

    @stage.setter
    def stage(self, value):
        if self._on_catalog_worker():
            # The catalog worker keeps its own stage; the cycle's timings stay the main loop's.
            self._worker_stage = value
            query_volume.labelled('publisher:' + value)
            return
        # Seconds per stage of the current cycle, so a slow cycle names the slow
        # step and the consumer it waited on. Stage names only, never payloads.
        now = time.monotonic()
        self.timings[self._stage] = self.timings.get(self._stage, 0.0) + (now - self._entered)
        self._stage, self._entered = value, now
        query_volume.labelled('publisher:' + value)
        if value == 'configuration':
            self.timings = {}

    def _on_catalog_worker(self):
        import threading
        worker = getattr(self, 'catalog_worker', None)
        return worker is not None and threading.current_thread() is worker.thread

    def slowest(self, count=3):
        self.stage = self.stage
        return sorted(self.timings.items(), key=lambda item: -item[1])[:count]

    def audit(self, record):
        self.stage = 'audit-reserve'
        event = rpc(self.config['audit_socket'], {'action': 'reserve', 'metadata': {
            'operation': 'content-authority-publication', 'record': str(record.pk),
            'tenant': str(record.organization_id), 'revision': record.revision}})
        self.stage = 'audit-finish'
        answer = rpc(self.config['audit_socket'], {'action': 'finish', 'event': event, 'outcome': 'created'})
        if not audit_accepted(answer):
            raise LeaseDenied('Publication audit completion unconfirmed.')
        # True when recorded; the open edition's UNRECORDED when its NullAudit recorded nothing.
        return answer

    def call(self, target, request):
        role = next(role for role, value in self.config['targets'].items()
                    if value['id'] == target['id'])
        self.stage = role + '-' + request['action']
        # Standing lists cover all companies served by this publisher.
        # Select the existing RPC ceiling for these metadata replies.
        limit = (RPC_MAX_RESPONSE_LIMIT if role == 'content' and request['action'] in
                 ('schedule.standing', 'room.standing') else RPC_RESPONSE_LIMIT)
        return rpc(target['socket'], request, expected_uid=target['uid'], response_limit=limit)

    def companies(self):
        """ADR 0107: the launch company, then every other company ready in
        this world. Only a node-mode publisher with a world serves more than one."""
        tenants = [str(self.config['tenant'])]
        world = self.config.get('world')
        if world and self.node_network is not None:
            from tenancy.models import WorldAssignment
            tenants += [str(value) for value in WorldAssignment.objects.filter(
                world_id=world, state=WorldAssignment.State.READY).exclude(
                organization_id=self.config['tenant']).order_by('organization_id').values_list(
                'organization_id', flat=True)]
        return tenants

    def company_network(self, tenant):
        """The node document publisher of one company, keyed by its binding."""
        if tenant == str(self.config['tenant']):
            self.node_network.source_evidence = getattr(self, '_cycle_source_evidence', None)
            return self.node_network
        from tenancy.models import Organization
        from workspaces.node_authority import NodeAuthorityBinding
        from .node_network import NodeNetworkPublisher
        epochs = getattr(self, '_binding_epochs', None)
        epoch = epochs[tenant] if epochs is not None else Organization.objects.values_list('authority_epoch', flat=True).get(pk=tenant)
        binding = NodeAuthorityBinding(self.node_network.binding.node, tenant, str(epoch))
        current = self.company_networks.get(tenant)
        if current is None or current.binding != binding:
            current = NodeNetworkPublisher(binding, self.node_network.audit, operations=self.node_network.operations)
            self.company_networks[tenant] = current
        current.source_evidence = getattr(self, '_cycle_source_evidence', None)
        return current

    def _standing_list(self, content, action):
        shared = getattr(self, '_content_lists', None)
        if shared is None:
            return self.call(content, {'action': action})
        if action not in shared:
            try:
                shared[action] = (self.call(content, {'action': action}), None)
            except Exception as exc:
                shared[action] = (None, exc)
        value, error = shared[action]
        if error is not None:
            raise error
        return value

    def keep_schedule_authorities(self, content, tenant=None, standing=None):
        """ADR 0053: every pending schedule of this tenant has a standing
        authority in the control plane, published like a login's eligibility;
        the content service learns the digest it runs under. A schedule that
        is no longer pending (canceled, fired for the last time, expired) ends
        its authority; an authority the control plane has ended (suspension,
        membership end, a permission change between eligibilities) is simply
        not published, and the schedule waits or expires as missed."""
        tenant = str(self.config['tenant'] if tenant is None else tenant)
        self.stage = 'schedule-standing'
        if standing is None:
            standing = self._standing_list(content, 'schedule.standing')
        pending = {}
        # A schedule whose live eligibility is the one the content service
        # runs under, and which has not changed since it was enrolled, is not enrolled
        # again for SCHEDULE_RESEND_SECONDS. Its eligibility's sources are still checked
        # in each cycle's eligibility refresh, which retires it at once on a lost source;
        # the next cycle then sees no live eligibility and enrolls the schedule again.
        live = {str(schedule): digest for schedule, digest in DesktopEligibility.objects.filter(
            membership__organization_id=tenant, schedule__isnull=False, revoked_at__isnull=True,
        ).values_list('schedule_id', 'session_digest')}
        enrolled = getattr(self, '_schedules_enrolled', {})
        for item in standing:
            if item['owner']['tenant'] != tenant:
                continue
            pending[item['id']] = item
            source = hashlib.sha256(json.dumps({key: value for key, value in item.items()
                                                if key != 'authority_digest'}, sort_keys=True).encode()).hexdigest()
            previous = enrolled.get(item['id'])
            if (previous is not None and previous[0] == source
                    and time.monotonic() - previous[1] < SCHEDULE_RESEND_SECONDS
                    and item['authority_digest'] is not None and live.get(item['id']) == item['authority_digest']):
                continue
            enrolled.pop(item['id'], None)
            try:
                member = Membership.objects.get(pk=item['owner']['subject'], organization_id=tenant)
                workspace = Workspace.objects.get(pk=item['owner']['workspace'], subject=member)
                ends = item['ends']
                ends_at = (datetime.fromtimestamp(ends, timezone.utc) if ends is not None
                           else datetime.now(timezone.utc).replace(microsecond=0) + SCHEDULE_HORIZON)
                enrollment = enroll_schedule(item['id'], member, workspace, conversation=item['conversation'],
                    proposer_session_digest=item['proposer_session_digest'], proposer_run=item['proposer_run'],
                    permission_revision=item['permission_revision'], ends_at=ends_at)
            except (Membership.DoesNotExist, Workspace.DoesNotExist, LeaseDenied, ValueError) as exc:
                print(f'{time.strftime("%H:%M:%S")} Schedule authority unavailable: schedule={item["id"]} '
                      f'reason={type(exc).__name__}', flush=True)
                continue
            if enrollment.session_digest != item['authority_digest']:
                self.stage = 'schedule-bind'
                self.call(content, {'action': 'schedule.bind', 'schedule': item['id'],
                                    'authority_digest': enrollment.session_digest,
                                    'conversation': item['conversation']})
                self._turns_bound = getattr(self, '_turns_bound', set()) | {tenant}
                self.stage = 'schedule-standing'
            enrolled[item['id']] = (source, time.monotonic(), tenant)
        self._schedules_enrolled = {key: value for key, value in enrolled.items()
                                    if key in pending or value[2] != tenant}
        for authority in ScheduleAuthority.objects.filter(membership__organization_id=tenant,
                                                          revoked_at__isnull=True):
            if str(authority.schedule) not in pending:
                revoke_schedule(authority.schedule, 'ended')  # canceled, fired for the last time, or expired

    def _metadata_cutoff(self):
        # Shared maintenance refreshes timers due before its next pass.
        # This advances work; it never extends retained evidence.
        return max(time.monotonic(), getattr(self, '_metadata_before', 0))

    def keep_rooms(self, content, tenant):
        """ADR 0133: the content service's copy of a company's rooms, their
        current members, and their accepted bots. Sent when it changed, and
        at least once a minute, so a restarted content service catches up.
        ADR 0178: the company's activity history reach travels with them; a
        company without rooms is sent only when its reach is not the default."""
        cadence = getattr(self, 'content_cadence', None)
        now = time.monotonic()
        if cadence is not None:
            if self._metadata_cutoff() < cadence.rooms.get(tenant, 0):
                return
            cadence.rooms.pop(tenant, None)
        from tenancy.models import Room, RoomBot
        from tenancy.people import display_name
        self.stage = 'rooms'  # Its own label, not schedule-standing's
        unchanged = cadence is not None and getattr(self, '_unchanged_metadata', False)
        cached = cadence.room_payloads.get(tenant) if unchanged else None
        # ADR 0178: the reach is read at most once a minute without the change log,
        # and again only after an organization change with it.
        seen = self.__dict__.setdefault('_reach_seen', {})
        reach = cadence.reach.get(tenant) if unchanged else None
        if reach is None and cadence is None and tenant in seen and now - seen[tenant][1] < ROOM_RESEND_SECONDS:
            reach = seen[tenant][0]
        if reach is None:
            from tenancy.models import Organization
            reach = Organization.objects.filter(pk=tenant).values_list('activity_retention_days', flat=True).first()
            seen[tenant] = (reach, now)
            if cadence is not None and reach is not None:
                cadence.reach[tenant] = reach
        if cached is not None:
            from copy import deepcopy
            rooms = deepcopy(cached)
        else:
            rooms = []
            for room in Room.objects.filter(organization_id=tenant, deleted_at=None).prefetch_related(
                    'members__membership__user', 'bots__owner__user').order_by('created_at'):
                members = [{'subject': str(row.membership_id), 'name': display_name(row.membership.user)}
                           for row in room.members.all() if row.left_at is None]
                bots = [{'id': str(bot.pk), 'owner': str(bot.owner_id), 'bot': str(bot.bot),
                         'owner_name': display_name(bot.owner.user), 'profile': list(bot.profile),
                         'profile_version': bot.profile_version}
                        for bot in room.bots.all() if bot.state == RoomBot.State.ACCEPTED and bot.bot is not None]
                rooms.append({'id': str(room.pk), 'name': room.name, 'visibility': room.visibility,
                              'instructions': room.instructions, 'instructions_version': room.instructions_version,
                              'members': members, 'bots': bots})
            if cadence is not None:
                from copy import deepcopy
                cadence.room_payloads[tenant] = deepcopy(rooms)
        digest = hashlib.sha256(json.dumps({'rooms': rooms, 'reach': reach}, sort_keys=True).encode()).hexdigest()
        sent = getattr(self, '_rooms_sent', {})
        previous = sent.get(tenant)
        # A company with no room and the default reach has nothing to copy or clear.
        if previous is None and not rooms and reach in (None, DEFAULT_REACH_DAYS):
            if cadence is not None:
                cadence.rooms[tenant] = now + ROOM_RESEND_SECONDS
            return
        if previous is not None and previous[0] == digest and self._metadata_cutoff() - previous[1] < ROOM_RESEND_SECONDS:
            if cadence is not None:
                cadence.rooms[tenant] = previous[1] + ROOM_RESEND_SECONDS
            return
        self.stage = 'room-sync'
        self.call(content, {'action': 'room.sync', 'tenant': str(tenant), 'rooms': rooms,
                            **({'activity_reach_days': reach} if reach in (1, 7, 30) else {})})
        sent[tenant] = (digest, time.monotonic())
        self._rooms_sent = sent
        if cadence is not None:
            cadence.rooms[tenant] = sent[tenant][1] + ROOM_RESEND_SECONDS

    def keep_retention(self, content, tenant):
        """The passes of the ``retention`` extension point for the company ``tenant`` (``publisher_passes``), after
        its rooms. The open edition has none: its daily run (workspaces.open_expiry) expires and erases."""
        from workspaces.extensions import provider
        retention = provider('retention')
        if retention is not None:
            retention.publisher_passes(self, content, tenant)

    def keep_room_turns(self, content, tenant):
        """ADR 0133: every unanswered room turn of this tenant has an authority
        in the control plane, published like a schedule's; the content service
        learns the digest and the fresh workspace the turn runs in. A turn no
        longer standing ends its authority. A company that has had no room
        turn is not asked."""
        from tenancy.models import Membership as Member, Room, RoomBot
        self.stage = 'room-turns'
        sent = getattr(self, '_rooms_sent', {})
        companies = getattr(self, '_cycle_tenants', None)
        if companies is None:
            history = (tenant,) if RoomTurnAuthority.objects.filter(room__organization_id=tenant).exists() else ()
        else:
            history = getattr(self, '_room_turn_tenants', None)
            if history is None:
                history = self._room_turn_tenants = set(str(value) for value in RoomTurnAuthority.objects.filter(
                    room__organization_id__in=companies).values_list('room__organization_id', flat=True).distinct())
        if tenant not in sent and tenant not in history:
            return
        self.stage = 'room-turn-standing'
        standing = self._standing_list(content, 'room.standing')
        pending = {}
        cadence = getattr(self, 'content_cadence', None)
        reuse = cadence is not None and getattr(self, '_cycle_source_evidence', None) is not None
        enrolled = cadence.room_turns.get(tenant, {}) if reuse else {}
        # Metadata reuse never authorizes a run. Source refresh and the fresh
        # checks after audit still read current authorization sources.
        live = {}
        if enrolled:
            live = {str(turn): (digest, str(workspace)) for turn, digest, workspace in
                    DesktopEligibility.objects.filter(membership__organization_id=tenant,
                        room_turn__isnull=False, revoked_at__isnull=True, valid_until__gt=django_timezone.now()
                    ).values_list('room_turn_id', 'session_digest', 'room_turn__workspace')}
        for item in standing:
            if item['tenant'] != tenant:
                continue
            pending[item['id']] = item
            source = hashlib.sha256(json.dumps({key: value for key, value in item.items()
                if key not in ('authority_digest', 'workspace')}, sort_keys=True).encode()).hexdigest()
            if (enrolled.get(item['id']) == source
                    and item['authority_digest'] is not None
                    and live.get(item['id']) == (item['authority_digest'], item['workspace'])):
                continue
            enrolled.pop(item['id'], None)
            try:
                room_bot = RoomBot.objects.select_related('owner', 'room').get(
                    pk=item['room_bot'], owner_id=item['owner'], owner__organization_id=tenant,
                    room_id=item['room'], room__organization_id=tenant, room__deleted_at=None,
                    state=RoomBot.State.ACCEPTED)
                member, room = room_bot.owner, room_bot.room
                workspace = Workspace.objects.get(subject=member)
                asker = Member.objects.get(pk=item['asker'], organization_id=tenant)
                ends_at = datetime.fromtimestamp(item['created'], timezone.utc) + ROOM_TURN_HORIZON
                enrollment = enroll_room_turn(item['id'], member, workspace, room=room, room_bot=room_bot,
                                              asker=asker, ends_at=ends_at)
            except (Member.DoesNotExist, Workspace.DoesNotExist, Room.DoesNotExist, RoomBot.DoesNotExist,
                    LeaseDenied, ValueError) as exc:
                print(f'{time.strftime("%H:%M:%S")} Room turn authority unavailable: turn={item["id"]} '
                      f'reason={type(exc).__name__}', flush=True)
                continue
            workspace_id = str(enrollment.room_turn.workspace)
            if enrollment.session_digest != item['authority_digest'] or item['workspace'] != workspace_id:
                self.stage = 'room-turn-bind'
                self.call(content, {'action': 'room.bind', 'turn': item['id'],
                                    'authority_digest': enrollment.session_digest, 'workspace': workspace_id})
                self._turns_bound = getattr(self, '_turns_bound', set()) | {tenant}
            enrolled[item['id']] = source
        if reuse:
            cadence.room_turns[tenant] = {key: value for key, value in enrolled.items() if key in pending}
        for authority in RoomTurnAuthority.objects.filter(room__organization_id=tenant, revoked_at__isnull=True):
            if str(authority.turn) not in pending:
                revoke_room_turn(authority.turn, 'ended')

    def prepare_company(self, content, tenant):
        # A company's authority row is created by the first change of its authority;
        # a ready company that never changed anything has none, and node
        # publication refuses it (iteration246, 2026-09-25). Create the empty row.
        from .models import TenantAuthority
        TenantAuthority.objects.get_or_create(organization_id=tenant)
        self.keep_schedule_authorities(content, tenant)
        self.keep_rooms(content, tenant)
        self.keep_retention(content, tenant)
        self.keep_room_turns(content, tenant)

    def publish_company(self, content, tenant):
        if tenant not in getattr(self, '_batch_prepared', ()):
            self.prepare_company(content, tenant)
        self.stage = 'eligibility-refresh'
        if tenant not in getattr(self, '_batch_refreshed', ()):
            for digest in DesktopEligibility.objects.filter(
                    membership__organization_id=tenant, revoked_at__isnull=True
                    ).values_list('session_digest', flat=True):
                self.issuer.refresh(digest, renew_below=ELIGIBILITY_RENEW_BELOW)
        self.issuer.publish_pending(tenant)
        self.stage = 'node-authority'
        self.company_network(tenant).publish()
        self.bound_turns_published(tenant)
        self.publish_skill_catalog(content, tenant)

    def bound_turns_published(self, tenant):
        """The authority of a bound room turn, background job or agent message is published; the chat runtime reads
        its due lists now.

        The notice names no company and grants nothing. It only replaces a wait for the five-second poll."""
        bound = getattr(self, '_turns_bound', set())
        if tenant not in bound:
            return
        bound.discard(tenant)
        from django.db import connection
        if connection.vendor == 'postgresql':
            from workspaces.stream_wake import NOTIFY, ROOM_DUE
            with connection.cursor() as cursor:
                cursor.execute(NOTIFY, [[ROOM_DUE]])

    def publish_skill_catalog(self, content, tenant):
        """Refresh exact selected skills before turns, never from a run path.

        The local content snapshot expires after two minutes if this publisher
        cannot refresh it. Identical source state is refreshed before expiry
        rather than at every publisher cycle. A failure for one member cannot delay another's
        login or policy publication. With node authority the catalog worker sends it,
        so node renewal and publication never wait for content requests.
        """
        if self.config.get('skill_catalog_profile') is None:
            return
        unchanged = getattr(self, '_unchanged_metadata', False)
        metadata_before = getattr(self, '_metadata_before', 0)
        worker = getattr(self, 'catalog_worker', None)
        if worker is not None:
            worker.request(content, tenant, unchanged, metadata_before)
            return
        self._publish_skill_catalog(content, tenant, unchanged=unchanged, metadata_before=metadata_before)

    def _publish_skill_catalog(self, content, tenant, *, unchanged, metadata_before):
        profile = self.config.get('skill_catalog_profile')
        if profile is None:
            return

        def cutoff():
            return max(time.monotonic(), metadata_before)
        cadence = getattr(self, 'content_cadence', None)
        if cadence is not None:
            if cutoff() < cadence.catalog.get(tenant, 0):
                return
            cadence.catalog.pop(tenant, None)
        from tenancy.models import Membership
        from .skill_catalog import selected_publication, readable_records, readable_identity
        if cadence is None:
            readable = readable_records()
        else:
            if cadence.readable_platform is ...:
                cadence.readable_platform = readable_records()
            readable = cadence.readable_platform
        readable_key = readable_identity(readable)
        unchanged = cadence is not None and unchanged
        members = cadence.members.get(tenant) if unchanged else None
        if members is None:
            members = list(Membership.objects.filter(organization_id=tenant, status=Membership.Status.ACTIVE).only(
                'id', 'organization_id', 'status'))
            if cadence is not None:
                cadence.members[tenant] = members
        deadlines, failed = [], False
        if cadence is not None:
            active = {str(member.pk) for member in members}
            for key in list(cadence.refs):
                if key[0] == tenant and key[1] not in active:
                    cadence.refs.pop(key)
                    self._skill_catalog_previous.pop(key[1], None)
        for member in members:
            subject = str(member.pk)
            try:
                self.stage = 'skill-catalog-refs'
                retained = cadence.refs.get((tenant, subject)) if cadence is not None else None
                if retained is not None and cutoff() < retained[1]:
                    refs, read_at = retained
                else:
                    refs = self.call(content, {'action': 'skill_catalog.subject_refs',
                                               'tenant': str(tenant), 'subject': subject})
                    read_at = time.monotonic() + CATALOG_REFRESH_SECONDS
                if unchanged:
                    network = self.node_network if tenant == str(self.config['tenant']) else self.company_networks.get(tenant)
                    if network is None or self.fingerprint_sweep.get(
                            network.binding, network.document.encode(), django_timezone.now()) is None:
                        raise LeaseDenied('Skill catalog source evidence expired.')
                resolved = cadence.catalog_values.get((tenant, subject)) if unchanged else None
                if (resolved is not None and resolved[0] == refs and resolved[1] == profile
                        and resolved[2] == readable_key):
                    teams, revisions = resolved[3:]
                else:
                    teams, revisions = selected_publication(member, refs, profile=profile, readable=readable)
                    revisions = [item for item in revisions if catalog_frame_fits(item)]
                    if cadence is not None:
                        cadence.catalog_values[(tenant, subject)] = ([dict(ref) for ref in refs], profile, readable_key, teams, revisions)
                if cadence is not None:
                    cadence.refs[(tenant, subject)] = ([dict(ref) for ref in refs], read_at)
                    deadlines.append(read_at)
                fingerprint = (readable_key, tuple(sorted(teams)), tuple(sorted(
                    (item.scope, item.catalog_id, item.revision, item.digest, item.ambient_guide, item.catalog_readable, item.state, item.verified_profiles, item.assistants)
                    for item in revisions)))
                prior = self._skill_catalog_previous.get(subject)
                if prior is not None and prior[0] == fingerprint and cutoff() < prior[1]:
                    deadlines.append(prior[1])
                    continue
                generation = time.time_ns()
                self.stage = 'skill-catalog-audit-reserve'
                event = rpc(self.config['audit_socket'], {'action': 'reserve', 'metadata': {
                    'operation': 'skill-catalog-candidate', 'tenant': str(tenant),
                    'subject': subject, 'generation': generation, 'count': len(revisions)}})
                try:
                    self.stage = 'skill-catalog-begin'
                    token = self.call(content, {'action': 'skill_catalog.begin',
                        'tenant': str(tenant), 'subject': subject, 'generation': generation,
                        'active_teams': list(teams), 'capabilities': [],
                        'expires_at': time.time() + 100, 'count': len(revisions)})
                    for item in revisions:
                        self.stage = 'skill-catalog-add'
                        self.call(content, catalog_add_request(token, item))
                    self.stage = 'skill-catalog-commit'
                    if self.call(content, {'action': 'skill_catalog.commit', 'token': token}) is not True:
                        raise LeaseDenied('Skill catalog publication unconfirmed.')
                except Exception:
                    rpc(self.config['audit_socket'], {'action': 'finish', 'event': event, 'outcome': 'unknown'})
                    raise
                self.stage = 'skill-catalog-audit-finish'
                if not audit_accepted(rpc(self.config['audit_socket'], {'action': 'finish', 'event': event,
                                                                   'outcome': 'created'})):
                    raise LeaseDenied('Skill catalog publication audit unconfirmed.')
                self.stage = 'skill-catalog-confirm'
                if self.call(content, {'action': 'skill_catalog.confirm', 'token': token}) is not True:
                    raise LeaseDenied('Skill catalog publication unconfirmed.')
                self._skill_catalog_previous[subject] = (fingerprint, time.monotonic() + CATALOG_REFRESH_SECONDS)
                deadlines.append(self._skill_catalog_previous[subject][1])
            except Exception as exc:
                failed = True
                _log(f'Skill catalog unavailable: tenant={tenant} subject={subject[:8]} '
                     f'stage={self.stage} reason={type(exc).__name__}')

        if cadence is not None and not failed:
            cadence.catalog[tenant] = min(deadlines) if deadlines else time.monotonic() + CATALOG_REFRESH_SECONDS

    def _due(self, attribute, interval):
        """True on the first call and then at most once per interval (monotonic seconds)."""
        now, last = time.monotonic(), getattr(self, attribute)
        if last is not None and now - last < interval:
            return False
        setattr(self, attribute, now)
        return True

    def expire_egress_requests(self):
        """ADR 0120: a pending egress access request expires after seven days.
        The sweep is tenant-independent, bounded by the service's limit, and
        runs at most once per EGRESS_EXPIRY_INTERVAL (at start, then every
        minute)."""
        if not self._due('_egress_expired_at', EGRESS_EXPIRY_INTERVAL):
            return 0
        self.stage = 'egress-expiry'
        from tenancy.egress_requests import expire
        count = expire(now=datetime.now(timezone.utc))
        if count:
            _log(f'Egress access requests expired: count={count}')
        return count

    def sweep_ended_publications(self):
        """Keep only the last publication of access ended
        30 days ago. Tenant-independent and bounded, at most once per
        PUBLICATION_RETENTION_INTERVAL, like the egress expiry sweep."""
        if not self._due('_publications_swept_at', PUBLICATION_RETENTION_INTERVAL):
            return 0
        self.stage = 'publication-retention'
        from .eligibility_retention import purge_ended_publications
        count = purge_ended_publications(now=datetime.now(timezone.utc))
        if count:
            _log(f'Ended eligibility publications removed: count={count}')
        return count

    def sweep_sign_in_records(self):
        """Expired sessions, and refused sign-ins past their keep period
        (tenancy.record_purges.MAX_DAYS), leave at start and then daily.
        Tenant-independent and bounded, like the publication retention sweep."""
        if not self._due('_sign_ins_swept_at', SIGN_IN_RETENTION_INTERVAL):
            return 0
        self.stage = 'sign-in-retention'
        from importlib import import_module
        from django.conf import settings
        from tenancy.sign_in import purge_failures
        import_module(settings.SESSION_ENGINE).SessionStore.clear_expired()
        count = purge_failures(now=datetime.now(timezone.utc))
        if count:
            _log(f'Refused sign-ins removed: count={count}')
        return count

    def sweep_records(self):
        """Slice A: short-lived control-plane records leave at start and then
        daily, in bounded batches (ADR 0229 amendment "Control-plane purges")."""
        if not self._due('_records_swept_at', RECORD_RETENTION_INTERVAL):
            return {}
        self.stage = 'record-retention'
        from tenancy.record_purges import purge_records
        from .eligibility_retention import purge_ended_eligibility
        now = datetime.now(timezone.utc)
        counts = {**purge_records(now=now), **purge_ended_eligibility(now=now)}
        removed = {name: count for name, count in counts.items() if count}
        if removed:
            _log('Control-plane records removed: ' + ' '.join(f'{name}={count}' for name, count in sorted(removed.items())))
        return counts

    def sweep_assistant_records(self):
        """Admin assistant conversations after 30 days, and the records that
        an extension's assistant keeps past its company policy, hourly."""
        if not self._due('_assistants_swept_at', ASSISTANT_RETENTION_INTERVAL):
            return False
        self.stage = 'assistant-retention'
        from tenancy import admin_assistant
        from tenancy.assistant_bots import sides
        try:
            admin_assistant.purge()
            # The open edition has no other assistant kind, so it has no such records to purge.
            for side in sides().values():
                side.purge_all()
        except Exception as exc:
            _log(f'Assistant record purge stopped: {type(exc).__name__}')
            return False
        return True

    def step(self):
        """ADR 0162 driver: source changes may run before the maintenance cycle."""
        self._step_started = time.monotonic()
        if not self.config.get('node_authority') or self.node_network is None:
            return self.cycle()
        if getattr(self, 'catalog_worker', None) is None:
            self.catalog_worker = CatalogWorker(self._publish_skill_catalog)
        sweep = getattr(self, 'fingerprint_sweep', None)
        if sweep is None:
            from .fingerprint_sweep import FingerprintSweep
            sweep = self.fingerprint_sweep = FingerprintSweep()
        cadence = getattr(self, 'content_cadence', None)
        if cadence is None:
            cadence = self.content_cadence = ContentCadence()
        loop = getattr(self, '_change_loop', None)
        if loop is None:
            from django.db import connection
            from .publisher_loop import PostgresWake, PublicationLoop
            loop = self._change_loop = PublicationLoop(self.companies, self._publish_work,
                wake=PostgresWake() if connection.vendor == 'postgresql' else None,
                poll_cache=getattr(self, 'node_poll_cache', None), content_changes=cadence, source_changes=sweep, maintain=self._maintain)
        elif loop.content_changes is None:
            loop.content_changes = cadence
        if loop.source_changes is None:
            loop.source_changes = sweep
        if loop.maintain is None:
            loop.maintain = self._maintain
        self.stage = 'change-log'
        failures = loop.step()
        # Commit callbacks mark work, but the signal follows the driver's
        # post-work log handling. The worker performs no database operation.
        sender = getattr(self, 'node_wake', None)
        if sender is not None and self._node_wake_pending:
            self._node_wake_pending = False
            sender.request()
        error = failures.get(str(self.config['tenant']))
        if error is not None:
            raise error

    def wait(self):
        loop = getattr(self, '_change_loop', None)
        if loop is not None:
            loop.wait()
        else:
            time.sleep(max(.2, 5 - (time.monotonic() - self._step_started)))

    def close(self):
        worker = getattr(self, 'catalog_worker', None)
        if worker is not None:
            worker.stop()
        loop = getattr(self, '_change_loop', None)
        try:
            if loop is not None:
                loop.close()
        finally:
            cache = getattr(self, 'node_poll_cache', None)
            if cache is not None:
                cache.unavailable()
            sender = getattr(self, 'node_wake', None)
            if sender is not None:
                sender.close()

    def _maintain(self, tenants, pending, *, renew):
        """Shared healthy work; return companies requiring the complete path.

        Only the publisher's observed source evidence permits unchanged work.
        A failed renewal or an absent proof requests a complete publication.
        The driver rereads its log after maintenance before memory polls resume.
        """
        from .publisher_loop import MAINTENANCE_SECONDS
        from .node_authority import _renewal_due
        from .renewals import refresh_eligibilities, renew_nodes
        from tenancy.company_control_guards import tick_work
        now = django_timezone.now()
        metadata_before = time.monotonic() + MAINTENANCE_SECONDS if renew else 0
        self._maintenance_lists = None
        content = self.config['targets']['content']
        selected = set(pending)
        lists, stamps = {}, {}
        if renew or pending:
            for action, tenant_key in (('schedule.standing', 'owner'), ('room.standing', 'tenant')):
                self.stage = 'content-' + action
                values = self.call(content, {'action': action})
                lists[action] = (values, None)
                grouped = {tenant: [] for tenant in tenants}
                for value in values:
                    tenant = value['owner']['tenant'] if tenant_key == 'owner' else value['tenant']
                    if tenant in grouped:
                        grouped[tenant].append(value)
                stamps[action] = {tenant: hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
                                  for tenant, rows in grouped.items()}
                previous = getattr(self, '_standing_stamps', {}).get(action, {})
                selected.update(tenant for tenant in tenants if stamps[action][tenant] != previous.get(tenant))
            self._standing_stamps = stamps
        healthy = []
        for tenant in tenants:
            network = self.node_network if tenant == str(self.config['tenant']) else self.company_networks.get(tenant)
            if tenant in selected:
                continue
            entry = (self.fingerprint_sweep.get(network.binding, network.document.encode(), now)
                     if network is not None and network.document is not None else None)
            if entry is None:
                selected.add(tenant)
                continue
            network.source_evidence = self.fingerprint_sweep
            healthy.append(network)
        try:
            if renew:
                # Audit 17 (P2H-12): the publication.renewing guard refuses the pass before its first step.
                from workspaces.extensions import check_guard
                check_guard('publication.renewing', 'notify')
                self.expire_egress_requests()
                self.sweep_ended_publications()
                self.sweep_sign_in_records()
                self.sweep_records()
                self.sweep_assistant_records()
                self.stage = 'regulated-profile-maintenance'
                tick_work(tenants, now=now)
                self.stage = 'public-link-expiry'
                try:
                    # docs/editions.md decision 2f: an expired public app link stops; an unconfirmed app is retried.
                    from tenancy.inbound_apps import expire_public_apps
                    refused = expire_public_apps(tenants, now=now)
                    if refused:  # Each refused app also writes its own line.
                        print(f'Public link expiry refused: {len(refused)} apps', flush=True)
                except Exception as exc:  # A failure here must not stop the work below.
                    print(f'Public link expiry deferred: {type(exc).__name__}', flush=True)
                # docs/editions.md: the renewal steps of an extension, before the eligibility renewals; the open
                # edition has none. A tree with extensions that lacks its hook refuses the pass (audit 17
                # P2H-12), so no app wake lease outlives its revocation.
                from workspaces.extensions import required_run
                required_run('publication.renewing', publisher=self, tenants=tenants, now=now)
                self.stage = 'eligibility-renewal-batch'
                refresh_eligibilities(self.issuer, [n.binding.tenant for n in healthy],
                                     now=now, renew_below=ELIGIBILITY_RENEW_BELOW, due_only=True, coalesce=True)
                self.stage = 'node-renewal-batch'
                renewed = renew_nodes(healthy, now=now, coalesce=True)
                for network in healthy:
                    tenant = network.binding.tenant
                    if tenant in renewed:
                        self._remember_poll(network)
                    elif _renewal_due(network.document, int(now.timestamp() * 1000)):
                        selected.add(tenant)  # an unchanged candidate was refused
            for network in healthy:
                tenant = network.binding.tenant
                if tenant in selected:
                    continue
                if self.fingerprint_sweep.get(network.binding, network.document.encode(), django_timezone.now()) is None:
                    selected.add(tenant)
                    continue
                self._unchanged_metadata = True
                self._metadata_before = metadata_before
                self.keep_rooms(content, tenant)
                self.keep_retention(content, tenant)
                self.publish_skill_catalog(content, tenant)
        finally:
            self._metadata_before = 0
            self._unchanged_metadata = False
            for network in healthy:
                network.source_evidence = None
        self._maintenance_lists = lists if selected else None
        self.stage = 'ready'
        return selected

    def _remember_poll(self, network):
        from django.db import transaction
        cache = getattr(self, 'node_poll_cache', None)
        if cache is not None:
            token = cache.version(network.binding.tenant)
            document, bound = network.document, network.source_bound
            transaction.on_commit(lambda: self._poll_committed(document, bound, token))

    def _poll_committed(self, document, bound, token):
        self.node_poll_cache.store(document, bound, expected=token)
        self._node_wake_pending = True

    def _publish_work(self, tenants, *, full=False):
        cadence = getattr(self, 'content_cadence', None)
        if full:
            self._maintenance_lists = None
            sweep = getattr(self, 'fingerprint_sweep', None)
            if sweep is not None:
                sweep.reset()
            if cadence is not None:
                cadence.reset()
            # A log outage cannot use the fingerprint's retained full build.
            from .node_authority import _checked, _published
            for cache in (_checked, _published):
                for binding in list(cache):
                    if binding.tenant in tenants:
                        cache.pop(binding, None)
        failures = {}
        self.cycle(tenants=tenants, failures=failures, content_driven=cadence is not None)
        bounds = {}
        cache = getattr(self, 'node_poll_cache', None)
        served = set(self.companies()) if cache is not None else set()
        for tenant in tenants:
            if tenant in failures:
                continue
            network = (self.node_network if tenant == str(self.config['tenant'])
                       else self.company_networks.get(tenant))
            source_bound = getattr(network, 'source_bound', None)
            content_bound = (cadence.next_bound(tenant, wall=django_timezone.now(),
                             monotonic=time.monotonic()) if cadence is not None and
                             getattr(getattr(self, '_change_loop', None), 'maintain', None) is None else None)
            times = [bound for bound in (source_bound, content_bound) if bound is not None]
            bounds[tenant] = min(times) if times else None
            if cache is not None and tenant in served and getattr(network, 'document', None) is not None:
                from django.db import transaction
                token = cache.version(tenant)
                transaction.on_commit(lambda document=network.document, bound=source_bound, token=token:
                    self._poll_committed(document, bound, token))
        return bounds, failures

    def cycle(self, tenants=None, *, failures=None, content_driven=False):
        cadence = getattr(self, 'content_cadence', None)
        if not content_driven:
            sweep = getattr(self, 'fingerprint_sweep', None)
            if sweep is not None:
                sweep.reset()
            if cadence is not None:
                cadence.reset()
            self.content_cadence = None
        self._cycle_source_evidence = getattr(self, 'fingerprint_sweep', None) if content_driven else None
        self._binding_epochs = None
        if content_driven:
            from tenancy.models import Organization
            chosen = self.companies() if tenants is None else tenants
            self._binding_epochs = {str(pk): epoch for pk, epoch in Organization.objects.filter(
                pk__in=chosen).values_list('pk', 'authority_epoch')}
        shared = getattr(self, '_maintenance_lists', None) if content_driven else None
        self._maintenance_lists = None
        self._content_lists, self._cycle_tenants, self._room_turn_tenants = shared or {}, None, None
        try:
            return self._cycle(tenants=tenants, failures=failures)
        finally:
            self._cycle_source_evidence = None
            self._binding_epochs = None
            for network in (getattr(self, 'node_network', None), *getattr(self, 'company_networks', {}).values()):
                if network is not None:
                    network.source_evidence = None
            self.content_cadence = cadence
            self._content_lists, self._cycle_tenants, self._room_turn_tenants = None, None, None

    def _cycle(self, tenants=None, *, failures=None):
        self.stage = 'configuration'
        targets = self.config['targets']
        # The content consumer, and any further consumer that a launch service gives, each separate.
        if 'content' not in targets or len({target['id'] for target in targets.values()}) != len(targets):
            raise LeaseDenied('Separate content consumers required.')
        self.expire_egress_requests()
        self.sweep_ended_publications()
        self.sweep_sign_in_records()
        self.sweep_records()
        self.sweep_assistant_records()
        if not self.config.get('node_authority') or self.node_network is None:
            raise LeaseDenied('Complete node publisher configuration required.')
        launch = str(self.config['tenant'])
        selected = self._cycle_tenants = tuple(self.companies() if tenants is None else tenants)
        self._batch_refreshed, self._batch_prepared = set(), set()
        preparation_failures = {}
        for tenant in selected:
            try:
                self.prepare_company(targets['content'], tenant)
            except Exception as exc:
                preparation_failures[tenant] = exc
            else:
                self._batch_prepared.add(tenant)
        prepared = tuple(tenant for tenant in selected if tenant in self._batch_prepared)
        from django.utils import timezone as django_timezone
        from .renewals import refresh_eligibilities, renew_nodes
        try:
            self.stage = 'eligibility-renewal-batch'
            initial = tuple(tenant for tenant in prepared if self.company_network(tenant).document is None)
            established = tuple(tenant for tenant in prepared if tenant not in initial)
            # A first build must not consume the remaining half of an old
            # eligibility lease before the next company can be published.
            for group, renew_below in ((initial, None), (established, ELIGIBILITY_RENEW_BELOW)):
                if group:
                    refresh_eligibilities(self.issuer, group, now=django_timezone.now(),
                                         renew_below=renew_below)
                    self._batch_refreshed.update(group)
        except Exception as exc:
            _log(f'Eligibility renewal batch unavailable: reason={type(exc).__name__}')
        try:
            self.stage = 'node-renewal-batch'
            renew_nodes([self.company_network(tenant) for tenant in prepared], now=django_timezone.now())
        except Exception as exc:
            _log(f'Node renewal batch unavailable: reason={type(exc).__name__}')
        try:
            for tenant in selected:
                # ADR 0107: each company publishes in its own failure scope, so
                # one company's restriction barrier or audit refusal never
                # delays another's; the launch company's failure is reported
                # as before.
                try:
                    if tenant in preparation_failures:
                        raise preparation_failures[tenant]
                    self.publish_company(targets['content'], tenant)
                except Exception as exc:
                    if failures is not None:
                        failures[tenant] = exc
                    elif tenant == launch:
                        raise
                    # The refusal's message is a fixed, secret-free text; its type
                    # alone did not say which check refused (iteration248).
                    _log(f'Company publication unavailable: tenant={tenant} stage={self.stage} '
                         f'reason={type(exc).__name__}: {str(exc)[:200]}')
        finally:
            self._batch_refreshed, self._batch_prepared = set(), set()
        self.stage = 'ready'
