"""Assemble and publish one complete node document after the audit sink accepts it.

Local retrieval authenticates assigned host peers through the Unix server.
This module does not implement remote node authentication or OS enforcement.
"""

import logging
import time
from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from workspaces.errors import ProviderDenied
from workspaces.timezones import zone_name
from workspaces.node_authority import (
    MAX_AUTHORITY_MS,
    MAX_POLICIES,
    MAX_SESSIONS,
    NodeAuthorityBinding,
    NodeAuthorityDocument,
    SessionEligibility,
    SubjectAuthority,
)

from workspaces.node_authority_source import NodeCandidateAudit

from .desktop import eligibility_workspace, restriction_hwm, source_is_current, standing_eligibility
from .models import (
    DesktopEligibility,
    DesktopEligibilityPublication,
    TenantAuthority,
)


def _candidate(binding, policies, *, now, lifetime_seconds, values=None, batch=None):
    """The complete candidate at the next tenant-wide revision, and the locked tenant
    authority row. The caller saves the revision only when it commits the candidate."""
    if type(binding) is not NodeAuthorityBinding:
        raise ProviderDenied('Trusted node authority binding required.')
    if (type(policies) is not tuple or len(policies) > MAX_POLICIES
            or any(type(item) is not SubjectAuthority for item in policies)):
        raise ProviderDenied('Complete compiled subject policies required.')
    subjects = [item.subject for item in policies]
    if subjects != sorted(set(subjects)):
        raise ProviderDenied('Compiled subject policies must be unique and ordered.')
    now = now or timezone.now()
    if (not isinstance(now, datetime) or now.tzinfo is None
            or type(lifetime_seconds) is not int
            or not 1 <= lifetime_seconds * 1000 <= MAX_AUTHORITY_MS):
        raise ProviderDenied('Invalid node authority assembly time.')
    # Lock order is the publisher's (publication.desktop.enroll_desktop):
    # eligibility rows, then their session rows, then the tenant authority.
    # Taking the tenant authority first deadlocked against a concurrent
    # refresh or logout on PostgreSQL. of=('self',): PostgreSQL refuses
    # FOR UPDATE on the nullable side of the schedule join.
    if batch is None:
        rows = list(DesktopEligibility.objects.select_for_update(of=('self',)).select_related(
            'user', 'membership__organization', 'workspace', 'schedule', 'room_turn', 'app_wake').filter(
                membership__organization_id=binding.tenant,
                revoked_at__isnull=True).order_by('session_digest')[:MAX_SESSIONS + 1])
        published = set(DesktopEligibilityPublication.objects.filter(
            organization_id=binding.tenant, audit_acknowledged=True, published=True,
            eligibility_id__in=[row.pk for row in rows]).values_list('eligibility_id', 'revision'))
    else:
        rows = batch.by_tenant.get(binding.tenant, ())
        published = batch.published
    if len(rows) > MAX_SESSIONS:
        raise ProviderDenied('Node authority sessions exceed their bound.')
    if batch is None:
        from .renewals import SourceBatch
        source_batch = SourceBatch([row for row in rows
            if (row.pk, row.revision) in published and row.valid_until > now])
    else:
        source_batch = batch.sources
    issued_at_ms = int(now.timestamp() * 1000)
    expires_at_ms = issued_at_ms + lifetime_seconds * 1000
    sessions = []
    for row in rows:
        if ((row.pk, row.revision) not in published
                or row.valid_until <= now
                or not source_is_current(row, now, sources=source_batch)):
            continue
        if type(row.permission_ceiling) is not dict or set(row.permission_ceiling) != {'workspace'}:
            raise ProviderDenied('Node session permission revision is invalid.')
        permission_revision = row.permission_ceiling['workspace']
        if type(permission_revision) is not int or permission_revision < 0:
            raise ProviderDenied('Node session permission revision is invalid.')
        session_expiry = min(
            row.valid_until,
            row._source_login_expiry,
            row.absolute_login_expiry,
            row.session_limit,
            now + timedelta(seconds=lifetime_seconds),
        )
        session_expiry_ms = int(session_expiry.timestamp() * 1000)
        if session_expiry_ms <= issued_at_ms:
            continue
        sessions.append(SessionEligibility(
            row.session_digest,
            str(row.membership_id),
            eligibility_workspace(row),
            row.epoch,
            permission_revision,
            session_expiry_ms,
            zone_name(row.user.timezone),
            row.csrf,
            True if not standing_eligibility(row) else None,
        ))
    eligible_subjects = sorted({item.subject for item in sessions})
    if subjects != eligible_subjects:
        raise ProviderDenied('Compiled policy does not exactly cover current eligibility.')
    authority = (batch.authorities.get(binding.tenant) if batch is not None else
        TenantAuthority.objects.select_for_update(of=('self',)).select_related(
            'organization').filter(organization_id=binding.tenant).first())
    if (authority is None
            or str(authority.organization.authority_epoch) != binding.tenant_epoch):
        raise ProviderDenied('Node authority tenant source is unavailable.')
    high_water = batch.high_water.get(binding.tenant, 0) if batch is not None else restriction_hwm(binding.tenant)
    return NodeAuthorityDocument(
        binding,
        max(authority.node_revision, high_water) + 1,
        high_water,
        issued_at_ms,
        expires_at_ms,
        policies,
        tuple(sessions),
        *(values if values is not None else (
            _model_settings(binding.tenant, subjects), _extension_section(binding.tenant, subjects, now))),
    ), authority


def extension_inputs():
    """docs/editions.md: the inputs of the node publication that an extension gives. The tree decides, not the
    edition setting of the process: an open tree has none, and a tree with extensions takes its part, or
    refuses (``EditionRefused``) when the part is missing; tenancy.apps refuses to start then."""
    from workspaces.edition import COMMERCIAL, open_tree
    from workspaces.extensions import provided
    return None if open_tree() else provided('node_inputs', {'DEZK_EDITION': COMMERCIAL})


def _extension_section(tenant, subjects, now):
    """docs/editions.md: the section that the inputs of an extension give the document, in its canonical form; the
    open edition publishes none."""
    from workspaces.node_authority import _canonical
    sources = extension_inputs()
    value = sources.section(tenant, subjects, now) if sources is not None else None
    return _canonical(value) if value is not None else None


# Legacy ADR 0159 metadata remains for explicit publisher calls outside the
# change driver. Driven work uses publisher-owned FingerprintSweep evidence.
# The database poll fallback checks every source and does not use this metadata.
checked_publications = {}  # retained publication check metadata for legacy callers
published_documents = {}  # binding -> Held: the direct publisher's last full build
_checked = checked_publications
_published = published_documents


def _sources(tenant, since):
    """The company's source fingerprint, or None when it cannot be read (a change)."""
    from .node_sources import fingerprint
    try:
        with transaction.atomic():
            return fingerprint(tenant, since=since)
    except Exception as exc:  # a fingerprint error never reuses anything
        print(f'{time.strftime("%H:%M:%S")} Node source fingerprint unavailable: tenant={tenant} '
              f'reason={type(exc).__name__}', flush=True)
        return None


def _document_bound(document):
    """The first time at which the full check would refuse the document by its own times."""
    from datetime import timezone as datetime_timezone
    earliest = min([document.expires_at_ms, *(session.expires_at_ms for session in document.sessions)])
    return datetime.fromtimestamp(earliest / 1000, datetime_timezone.utc)


def _unavailable(reason):
    """The one refusal text of a node read, with a closed reason the publisher logs."""
    denied = ProviderDenied('Node publication unavailable.')
    denied.reason = reason
    return denied


def _publication_source_current(document, now, *, rebuild=True, batch=None):
    """Recheck the complete document; never silently remove a stale session. Publishing
    rebuilds the sources after the candidate's audit, so a setting changed during the audit
    refuses the candidate; rebuild=False is only for a renewal, which has no audit and whose
    values were built in the same transaction moments before."""
    from workspaces.node_authority import CLOCK_MARGIN_MS
    subjects = [policy.subject for policy in document.policies]
    tenant = document.binding.tenant
    if rebuild:
        if (document.model_settings is not None
                and document.model_settings != _model_settings(tenant, subjects)):
            raise ProviderDenied('Node model settings publication unavailable.')
        if document.network_attachment != _extension_section(tenant, subjects, now):
            raise ProviderDenied('Node network section publication unavailable.')
    now_ms = int(now.timestamp() * 1000)
    if document.issued_at_ms > now_ms + CLOCK_MARGIN_MS:
        raise _unavailable('issued-ahead')
    if now_ms >= document.expires_at_ms:
        raise _unavailable('expired')
    if document.restriction_high_water < (batch.high_water.get(tenant, 0) if batch is not None
                                          else restriction_hwm(tenant)):
        raise _unavailable('restriction-pending')
    # Grant removal or scope/account replacement must not be republished from
    # an older candidate. Existing applied documents retain their bounded lease.
    if any(policy.connector_grants for policy in document.policies):
        # docs/editions.md: only the inputs of an extension publish a connector grant, and they recheck each one
        # (``retained_check`` refuses with ProviderDenied). The open edition refuses a document that holds a grant.
        sources = extension_inputs()
        if sources is None:
            raise ProviderDenied('Node connector grant publication unavailable.')
        sources.retained_check(document, tenant, batch)
    rows = batch.sources.rows if batch is not None else {row.pk: row for row in DesktopEligibility.objects.select_related(
        'user', 'membership__organization', 'workspace', 'schedule', 'room_turn', 'app_wake').filter(
            membership__organization_id=document.binding.tenant,
            pk__in=[session.session_digest for session in document.sessions])}
    if batch is None:
        from .renewals import SourceBatch
        # This is a fresh source read after audit, never the candidate's batch.
        source_batch = SourceBatch([row for row in rows.values()
            if row.revoked_at is None and row.valid_until > now])
    else:
        source_batch = batch.sources
    for session in document.sessions:
        row = rows.get(session.session_digest)
        if (row is None or row.revoked_at is not None or row.valid_until <= now
                or not source_is_current(row, now, sources=source_batch)
                or str(row.membership_id) != session.subject
                or eligibility_workspace(row) != session.workspace or row.epoch != session.session_epoch
                or session.timezone != zone_name(row.user.timezone)
                or session.csrf != row.csrf
                or session.interactive != (True if not standing_eligibility(row) else None)
                or row.permission_ceiling != {'workspace': session.permission_revision}
                or type(row.permission_ceiling['workspace']) is not int
                or session.expires_at_ms <= now_ms
                or session.expires_at_ms > int(min(row.valid_until, row._source_login_expiry,
                    row.absolute_login_expiry, row.session_limit).timestamp() * 1000)):
            raise ProviderDenied('Node publication unavailable.')


@transaction.atomic
def publish_node_authority(binding, policies, audit: NodeCandidateAudit, *, now=None, lifetime_seconds=30,
                           sources=None, sources_since=None, sources_expire=None, values=None, stored_document=None):
    """Commit a complete candidate only after the audit sink accepts its creation record.

    sources is the company's source fingerprint read at sources_since, before the caller
    built the policies; sources_expire is the earliest time at which the caller's own
    build can change with no write. With them, the result is remembered (ADR 0159).
    values, the model settings and network section of the stored document, is only
    for a renewal under an unchanged fingerprint (renew_node_authority).
    stored_document can reuse parsing after an exact current-byte comparison;
    it supplies no source or freshness evidence."""
    from workspaces.node_authority import _uuid
    from .models import NodeAuthorityPublication
    from .node_sources import held
    if not callable(audit):
        raise ProviderDenied('Node publication audit required.')
    if values is not None and sources is None:
        raise ProviderDenied('A renewal from stored values requires the source fingerprint.')
    document, authority = _candidate(binding, policies, now=now, lifetime_seconds=lifetime_seconds, values=values)
    # A candidate that renews the published document (the same binding,
    # policies, sessions and settings with only the times moved) is not a
    # change: it gives the audit sink no record of its own each five-second cycle (approved by the product owner).
    # The audit sink must accept the record of any other candidate before commit.
    previous = NodeAuthorityPublication.objects.filter(organization_id=binding.tenant, node=binding.node).first()
    event = stored = None
    if previous is not None:
        try:
            stored = _decode_stored(bytes(previous.document), binding, stored_document)
            if document.renews(stored):
                event = str(previous.audit_event)
        except ProviderDenied:
            event = stored = None
    if event is not None and not _renewal_due(stored, document.issued_at_ms):
        # The stored document already says the same and stays valid for more
        # than half its lifetime, so the publisher writes nothing this cycle. A restriction
        # raises the mark and is never a renewal.
        if sources is not None:
            _published[binding] = held(sources, sources_since, bytes(previous.document), expires=sources_expire)
        return stored
    audited = event is None
    if audited and values is not None:
        return None  # not a renewal: the caller builds in full
    if audited:
        event = audit(document)
    _uuid(event)
    _publication_source_current(document, timezone.now(), rebuild=audited)
    authority.node_revision = document.revision
    authority.save(update_fields=('node_revision',))
    raw = document.encode()
    NodeAuthorityPublication.objects.update_or_create(
        organization_id=binding.tenant, node=binding.node,
        defaults={'document': raw, 'audit_event': event})
    if sources is not None:
        # The document was just checked against its sources, after the fingerprint was
        # read: the poll may answer with it while the fingerprint stays equal.
        _published[binding] = held(sources, sources_since, raw, expires=sources_expire)
        bound = _document_bound(document)
        _checked[binding] = held(sources, sources_since, raw,
                                 expires=bound if sources_expire is None else min(bound, sources_expire))
    return document


def renew_node_authority(binding, stored, *, now, sources, sources_since, sources_expire):
    """ADR 0159 at the publisher: renew the stored document from its own policies, model
    settings and network section, which the unchanged fingerprint shows a full build
    would give again. The sessions and the restriction mark are read as in every build.
    Returns None, having written nothing, when the result would not be a renewal."""
    def unreachable(document):
        raise ProviderDenied('A renewal is not audited.')
    with transaction.atomic():
        return publish_node_authority(
            binding, stored.policies, unreachable, now=now, sources=sources, sources_since=sources_since,
            sources_expire=sources_expire, values=(stored.model_settings, stored.network_attachment),
            stored_document=stored)


def _decode_stored(raw, binding, known=None):
    """Reuse parsing only after comparing the complete current stored bytes."""
    if (type(known) is NodeAuthorityDocument and known.binding == binding
            and known.encode() == raw):
        return known
    return NodeAuthorityDocument.decode(raw)


def unchanged_publication(binding, now, *, stored_document=None):
    """ADR 0159 at the publisher: the source fingerprint, the stored document when the
    last full build stands (equal fingerprint, no source time passed, not past its bound),
    and whether that document is due for renewal. Otherwise the stored document is None
    and the caller builds in full."""
    import hashlib
    from .models import NodeAuthorityPublication
    entry = _published.get(binding)
    current = _sources(binding.tenant, entry.since if entry is not None else now)
    if entry is None or current is None:
        return current, None, False
    row = NodeAuthorityPublication.objects.filter(organization_id=binding.tenant, node=binding.node).first()
    if row is None:
        return current, None, False
    raw = bytes(row.document)
    if not entry.holds(current, now, hashlib.sha256(raw).hexdigest()):
        return current, None, False
    stored = _decode_stored(raw, binding, stored_document)
    if stored.binding != binding:
        return current, None, False
    return current, stored, _renewal_due(stored, int(now.timestamp() * 1000))


def _renewal_due(stored, now_ms):
    """Whether the stored document, or a session in it, is within half the document's
    lifetime of its expiry, so a renewal must be committed now."""
    half = (stored.expires_at_ms - stored.issued_at_ms) // 2
    earliest = min([stored.expires_at_ms, *(session.expires_at_ms for session in stored.sessions)])
    return earliest - now_ms <= half


@transaction.atomic
def current_node_authority(binding):
    """A control-plane fetch, not a runtime authorization query."""
    from .models import NodeAuthorityPublication
    if type(binding) is not NodeAuthorityBinding:
        raise _unavailable('binding')
    # A read-only fetch the node runtime makes on every poll: it takes no row
    # lock, so it never queues behind or ahead of the publisher.
    authority = TenantAuthority.objects.select_related('organization').filter(
        organization_id=binding.tenant).first()
    if authority is None:
        raise _unavailable('no-authority')
    if str(authority.organization.authority_epoch) != binding.tenant_epoch:
        raise _unavailable('epoch')
    row = NodeAuthorityPublication.objects.filter(organization_id=binding.tenant, node=binding.node).first()
    if row is None:
        raise _unavailable('no-document')
    raw = bytes(row.document)
    document = NodeAuthorityDocument.decode(raw)
    if document.binding != binding:
        raise _unavailable('binding')
    if document.revision > authority.node_revision:
        raise _unavailable('revision-ahead')
    # Memory answers belong to NodePollCache. A miss always checks every
    # source; a fallback must not create a second fingerprint cache.
    _publication_source_current(document, timezone.now())
    return raw


class NodePublicationService:
    """One assigned node endpoint, authenticated by the existing Unix server.

    ADR 0107: with a ``world``, a request may name another company; it is
    answered only for a company ready in that world, under that company's
    current epoch, and otherwise exactly as an unavailable publication.
    """
    def __init__(self, binding, *, node_uids, world=None, cache=None):
        if (type(binding) is not NodeAuthorityBinding or type(node_uids) is not frozenset
                or not node_uids or any(type(uid) is not int or uid < 0 for uid in node_uids)
                or (world is not None and (type(world) is not str or not world))):
            raise ProviderDenied('Trusted node assignment required.')
        self.binding, self.node_uids, self.world = binding, node_uids, world
        self.cache = cache

    def binding_for(self, tenant):
        from tenancy.models import WorldAssignment
        if tenant == self.binding.tenant:
            return self.binding
        row = WorldAssignment.objects.select_related('organization').filter(
            organization_id=tenant, world_id=self.world, state=WorldAssignment.State.READY).first()
        if row is None:
            raise _unavailable('not-ready')
        return NodeAuthorityBinding(self.binding.node, tenant, str(row.organization.authority_epoch))

    def handle(self, request, uid):
        if type(uid) is not int or uid not in self.node_uids or type(request) is not dict:
            raise ProviderDenied('Node publication unavailable.')
        if request == {'action': 'node.current'}:
            return self.current(self.binding.tenant)
        if (self.world is None or set(request) != {'action', 'tenant'} or request['action'] != 'node.current'
                or type(request['tenant']) is not str):
            raise ProviderDenied('Node publication unavailable.')
        try:
            from uuid import UUID
            if str(UUID(request['tenant'])) != request['tenant']:
                raise ValueError
        except (ValueError, AttributeError):
            raise ProviderDenied('Node publication unavailable.') from None
        return self.current(request['tenant'])


    def current(self, tenant):
        if self.cache is not None:
            try:
                raw = self.cache.get(self.binding.node, tenant, self.world,
                    epoch=self.binding.tenant_epoch if tenant == self.binding.tenant else None)
            except Exception:
                raw = None
            if raw is not None:
                return raw.decode('ascii')
        try:
            return current_node_authority(self.binding_for(tenant)).decode('ascii')
        except ProviderDenied as exc:
            # The node's refresh log sees only "Host service denied the operation.", so the publisher
            # names the company and a closed reason; the reply stays one refusal.
            reason = getattr(exc, 'reason', None)
            # An expired document is expected for a moment after a start; the node warns when it lasts.
            logging.getLogger(__name__).log(
                logging.INFO if reason == 'expired' else logging.WARNING,
                'Node publication refused: tenant=%s reason=%s', tenant,
                reason if isinstance(reason, str) else type(exc).__name__)
            raise


def _review_modes(tenant, subject):
    """The subject's resolved review modes; an unresolvable subject keeps every review required."""
    from tenancy.models import Membership
    from tenancy.review_policy import effective_review
    from workspaces.review_modes import REVIEW_CLASSES
    member = Membership.objects.filter(pk=subject, organization_id=tenant,
                                       status=Membership.Status.ACTIVE).first()
    try:
        return effective_review(member)['modes']
    except ProviderDenied:
        return dict.fromkeys(REVIEW_CLASSES, 'required')


def _review_model(tenant):
    """The company's published review model entry, or None without one; never key bytes."""
    from tenancy.models import Organization
    from tenancy.review_model import published_review_model
    return published_review_model(Organization.objects.get(pk=tenant))


def _subject_models(tenant, subject):
    """One subject's selection and its bots' picks from one group model
    resolution, as django_current_model_selection answers the selection.
    The selection and the bot picks each resolved it, about 20
    queries a time, on every node.current check and every assembly."""
    from tenancy.group_model_policy import bot_selections, effective_group_model
    from tenancy.models import Membership, Organization
    from workspaces.denials import DiagnosticDenied
    if not Organization.objects.filter(pk=tenant).exists():
        return None, {}
    member = Membership.objects.select_related('organization').filter(
        pk=subject, organization_id=tenant, status=Membership.Status.ACTIVE).first()
    if member is None:
        raise ProviderDenied('Effective group model is unavailable.')
    effective = effective_group_model(member)
    if not effective['available']:
        raise DiagnosticDenied('model-unavailable')
    try:
        bots = bot_selections(member, effective)
    except ProviderDenied:
        bots = {}
    return effective['selection'], bots


def _model_settings(tenant, subjects=()):
    """One transaction's selected endpoint and latest registration, no secrets."""
    from django.db.models import Case, When
    from tenancy.models import ModelProviderKey
    from tenancy.model_provider_keys import key_binding
    from workspaces.model_selection_registry import django_current_model_selection
    from workspaces.node_authority import _canonical
    from workspaces.node_model_registry import SETTINGS_KEY_FIELDS, settings_checked
    # ADR 0199: a refused rotation leaves the older active version current.
    # Keep the newest inactive row only when no active version remains.
    def newest(provider):
        return ModelProviderKey.objects.filter(organization_id=tenant, provider=provider,
                                               named_key__default=True).order_by(
            Case(When(state=ModelProviderKey.State.ACTIVE, then=0), default=1),
            '-key_version').first()
    record = newest('anthropic')
    key = {'state': 'never-registered', 'current': None}
    if record is not None:
        key['state'] = 'active' if record.state == ModelProviderKey.State.ACTIVE else 'retired'
        if key['state'] == 'active':
            key['current'] = {'handle': str(record.handle), 'binding': key_binding(record)}
    current = django_current_model_selection()
    value = {'selection': current(tenant), 'key': key, 'subjects': {}}
    # ADR 0083 amendment (2026-10-02): the company's review model, the same for
    # every subject; None means no review model is selected.
    review_model = _review_model(tenant) if subjects else None
    # docs/editions.md decision 2g: the open edition's company prices, for the cost of each answer. Absent without
    # a price, and always when an extension gives the rates in its own entry, so its documents do not change.
    from tenancy.company_prices import published as published_prices
    prices = published_prices(tenant) if subjects else None
    if prices is not None:
        value['prices'] = prices
    from tenancy.publication_settings import PublicationSettings
    from .subject_settings import SubjectSettings
    sources: SubjectSettings = PublicationSettings(tenant, subjects) if subjects else None
    for subject in subjects:
        try:
            selection, bots = sources.models(subject)
        except ProviderDenied:
            value['subjects'][subject] = {'state': 'unavailable', 'selection': None}
        else:
            value['subjects'][subject] = {'state': 'selected', 'selection': selection}
            # ADR 0083 amendment 2026-10-11: each bot's pick that differs
            # from the subject's default; a bot not named uses the default.
            if bots:
                value['subjects'][subject]['bots'] = bots
            # ADR 0316: each bot whose background jobs have their own model.
            jobs = sources.jobs(subject)
            if jobs:
                value['subjects'][subject]['jobs'] = jobs
        value['subjects'][subject]['review'] = sources.review(subject)
        value['subjects'][subject]['review_model'] = review_model
    # docs/editions.md amendment of 2026-11-26: an extension adds its own entries to the document and to each
    # subject entry (``publication.building``); ``settings_checked`` reads them back with its readers. An open tree
    # has no hook, so the document has no other entry and the build makes no other query. A tree with extensions that
    # lacks a hook refuses the build.
    from workspaces.extensions import required_run
    required_run('publication.building', tenant=tenant, subjects=subjects, document=value)
    # The OpenAI-compatible bearer and the OpenAI API key are published as
    # separate entries; an absent entry means never registered (ADR 0076).
    for field, provider in SETTINGS_KEY_FIELDS.items():
        if provider == 'anthropic':
            continue
        record = newest(provider)
        if record is not None:
            active = record.state == ModelProviderKey.State.ACTIVE
            value[field] = {'state': 'active' if active else 'retired', 'current':
                            {'handle': str(record.handle), 'binding': key_binding(record)} if active else None}
    # Published only once a company has a key beyond its defaults, so the
    # documents of every other company stay unchanged and old nodes, which
    # refuse an unknown field, keep reading them.
    model_keys = _model_keys(tenant)
    if any(not item['default'] for item in model_keys):
        value['model_keys'] = model_keys
    # ADR 0209 phase 2: each qualifying member's assistant call key and
    # assistant summary; published only while ADMIN_ASSISTANT_ENABLED is on and a
    # member of the node qualifies, so the documents stay unchanged, and old
    # nodes keep reading them, while it is off.
    from tenancy.assistant_bots import published as published_assistants
    assistants = published_assistants(tenant, subjects)
    if assistants is not None:
        value['assistant'] = assistants
    return _canonical(settings_checked(value, tenant))


def _model_keys(tenant):
    """ADR 0199: each named key and its current version; never a secret."""
    from tenancy.models import ModelKey, ModelProviderKey
    from tenancy.model_provider_keys import key_binding
    result = []
    for named in ModelKey.objects.filter(organization_id=tenant).order_by('created_at', 'pk'):
        current = named.versions.filter(state=ModelProviderKey.State.ACTIVE).order_by('-key_version').first()
        result.append({'key': str(named.pk), 'provider': named.provider, 'default': named.default,
                       'state': 'active' if current is not None else 'retired',
                       'current': None if current is None else
                       {'handle': str(current.handle), 'binding': key_binding(current)}})
    return result
