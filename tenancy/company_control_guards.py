"""ADR 0163: the readers and effects of the ordinary company controls, in both editions.

docs/editions.md decision 2c: an administrator sets each ordinary control in the open edition too.
The immutable settings rows hold the controls; ``tenancy.company_controls`` reads and writes them.
This module holds the runtime readers (``denies``, ``interactive_pages``, the connector profile, the MCP
read-only review), the listed computers of a restricting revision, and the publication cycle step.
The writer of the ADR 0157 revisions and the presets of the controls come from an extension, where one is offered.
Profile references do not authorize effects. Operator lockdown and the existing
publication, review, custody, and audit paths keep their current enforcement points.
These readers are application guards, not isolation boundaries.
"""
from django.core.exceptions import ValidationError
from django.db import transaction

from .capability_contract import Capability as C
from .models import Membership, Organization, RegulatedProfileRevision
from .policy import WorkspaceOperation, profile_restricts

REASON_LIMIT = 500
# ADR 0157 item 2 and decision 7: the egress modes that count as deny-by-default.
DENY_BY_DEFAULT_MODES = ('none', 'team-only')
# ADR 0157 item 3: well-known public package indexes. An application guard with an
# incomplete list; host egress under the deny-by-default mode is the boundary.
PACKAGE_INDEX_HOSTS = (
    'pypi.org', 'pythonhosted.org', 'pypi.python.org', 'npmjs.org', 'npmjs.com', 'yarnpkg.com',
    'rubygems.org', 'crates.io', 'proxy.golang.org', 'sum.golang.org', 'repo.maven.apache.org',
    'repo1.maven.org', 'nuget.org', 'packagist.org', 'anaconda.org', 'anaconda.com',
    'deb.debian.org', 'security.debian.org', 'archive.ubuntu.com', 'security.ubuntu.com',
    'dl-cdn.alpinelinux.org', 'cpan.org', 'hackage.haskell.org', 'pub.dev',
)


def package_index_hosts(company_defaults, team_grants):
    """The rule hostnames of a policy that reach a known package index, sorted."""
    def host(rule):
        value = rule.get('hostname', '') if isinstance(rule, dict) else rule
        return str(value).strip().lower().removeprefix('*.')
    rules = list(company_defaults or []) + [rule for rules in (team_grants or {}).values() for rule in rules]
    found = set()
    for rule in rules:
        name = host(rule)
        if name and any(name == index or name.endswith('.' + index) or index.endswith('.' + name)
                        for index in PACKAGE_INDEX_HOSTS):
            found.add(name)
    return sorted(found)


RESTRICTING = (RegulatedProfileRevision.State.ON, RegulatedProfileRevision.State.OFF_REQUESTED)


def restricting(organization_id, at=None):
    """The revision that restricts the company, or None: on, or an off request
    from before slice 10. With ``at``, the revision in force at that time."""
    rows = RegulatedProfileRevision.objects.filter(organization_id=organization_id)
    if at is not None:
        rows = rows.filter(created_at__lte=at)
    row = rows.order_by('-revision').first()
    if row is None or row.state not in RESTRICTING:
        return None
    return row


def denies(organization, operation, *, desktop=False, since=None):
    """Ordinary company controls and operator lockdown retain in-flight restrictions."""
    if profile_restricts(organization.workspace_profile, operation):
        return True
    from .company_controls import settings_for
    values = settings_for(organization.pk, since=since)
    if operation == WorkspaceOperation.UNMEDIATED_ROUTE:
        return not values['unmediated_routes']
    if operation == WorkspaceOperation.CONNECTOR_WRITE:
        return values['connector_writes'] == 'off'
    if operation == WorkspaceOperation.BROWSER_WINDOW:
        return not values['desktop' if desktop else 'browser']
    return False


def interactive_pages(organization):
    """ADR 0224: whether the chat page runs a bot's interactive page for this company.

    A page's navigation is an unmediated route from the member's browser, so
    lockdown, the unmediated routes control, the interactive pages control, and
    a "No egress" or missing network rule each turn it off. The answer is
    display data for the chat page; it grants nothing.
    """
    if profile_restricts(organization.workspace_profile, WorkspaceOperation.UNMEDIATED_ROUTE):
        return False
    from .company_controls import settings_for
    values = settings_for(organization.pk)
    if not (values['unmediated_routes'] and values['interactive_pages']):
        return False
    from .hostname_policy import current_hostname_policy
    policy = current_hostname_policy(organization)
    return policy is not None and policy.mode != 'none'


def _normalize_policy_hosts(values):
    """Lowercase canonical hostnames or wildcard patterns from policy rules or settings."""
    from workspaces.hostname_policy import HostnamePolicyError, normalize_hostname
    out = set()
    for value in values or ():
        raw = value.get('hostname', '') if isinstance(value, dict) else value
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip().lower().rstrip('.')
        if not cleaned:
            continue
        try:
            out.add(normalize_hostname(cleaned))
        except HostnamePolicyError:
            continue
    return out


def _connector_hostnames(organization, team_ids=None, *, public_only=False):
    """Hostnames of enabled https connectors offered to the member (or everyone for public pages)."""
    from urllib.parse import urlparse
    from workspaces.hostname_policy import HostnamePolicyError, normalize_hostname
    from .connector_endpoints import EVERYONE, current_connectors, offered_to
    hosts = set()
    for record in current_connectors(organization):
        if public_only:
            if not record.enabled or record.removed or record.audience != EVERYONE:
                continue
        elif not offered_to(record, team_ids or ()):
            continue
        try:
            parsed = urlparse(str(record.origin or '').strip())
        except ValueError:
            continue
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
            continue
        host = parsed.hostname.strip().lower().rstrip('.')
        if host.startswith('*.'):
            continue
        try:
            hosts.add(normalize_hostname(host))
        except HostnamePolicyError:
            continue
    return sorted(hosts)


def _page_link_deny_list(policy):
    from django.conf import settings
    from workspaces.hostname_policy import HostnamePolicyError
    from workspaces.network_platform_ranges import platform_hostname_rules
    denied = _normalize_policy_hosts(policy.company_locks) | _normalize_policy_hosts(policy.company_restrictions)
    for setting_name in ('PLATFORM_DENIALS', 'MANDATORY_MEDIATION'):
        raw = getattr(settings, setting_name, ()) or ()
        try:
            denied |= _normalize_policy_hosts(platform_hostname_rules(raw))
        except HostnamePolicyError:
            denied |= _normalize_policy_hosts(raw)
    return sorted(denied)


def _page_link_policy_for_org(organization, *, team_ids=None, public_only=False):
    """Application guard describing which https links a dashboard may open or copy.

    This is display and client-policy data, not an operating-system boundary.
    """
    if profile_restricts(organization.workspace_profile, WorkspaceOperation.UNMEDIATED_ROUTE):
        return {
            'mode': 'blocked',
            'allow': [],
            'deny': [],
            'copy_allowed': False,
            'reason': 'Your company security policy blocks external links from dashboards.',
        }
    from .company_controls import settings_for
    values = settings_for(organization.pk)
    if not values['unmediated_routes']:
        return {
            'mode': 'blocked',
            'allow': [],
            'deny': [],
            'copy_allowed': False,
            'reason': 'Your company security policy blocks external links from dashboards.',
        }
    if not values['interactive_pages']:
        return {
            'mode': 'blocked',
            'allow': [],
            'deny': [],
            'copy_allowed': False,
            'reason': 'Interactive pages are turned off for your company.',
        }
    from .hostname_policy import current_hostname_policy
    policy = current_hostname_policy(organization)
    if policy is None or policy.mode == 'none':
        return {
            'mode': 'blocked',
            'allow': [],
            'deny': [],
            'copy_allowed': False,
            'reason': 'Your company network policy blocks external access ("No egress"), so links cannot be opened or copied.',
        }
    deny = _page_link_deny_list(policy)
    allow = set(_connector_hostnames(organization, team_ids=team_ids, public_only=public_only))
    if policy.mode in ('allow-all', 'defaults-plus-team'):
        allow |= _normalize_policy_hosts(policy.company_defaults)
    if not public_only and team_ids:
        grants = policy.team_grants or {}
        for team_id in team_ids:
            allow |= _normalize_policy_hosts(grants.get(str(team_id), ()))
    if policy.mode == 'allow-all':
        return {
            'mode': 'allow-all',
            'allow': sorted(allow),
            'deny': deny,
            'copy_allowed': True,
            'reason': '',
        }
    return {
        'mode': 'allowlist',
        'allow': sorted(allow),
        'deny': deny,
        'copy_allowed': True,
        'reason': '',
    }


def page_link_policy(member):
    """Dashboard link policy snapshot for an authenticated company member (ADR 0224)."""
    if member is None:
        return {
            'mode': 'blocked',
            'allow': [],
            'deny': [],
            'copy_allowed': False,
            'reason': 'Sign in to open links from dashboards.',
        }
    from .teams import active_team_ids
    return _page_link_policy_for_org(member.organization, team_ids=active_team_ids(member))


def page_link_policy_for_published(row):
    """Dashboard link policy snapshot for an anonymous published page (ADR 0224).

    Never exposes internal company allow, deny, or team-grant hostnames.
    """
    organization = row.membership.organization
    if profile_restricts(organization.workspace_profile, WorkspaceOperation.UNMEDIATED_ROUTE):
        return {
            'mode': 'blocked',
            'allow': [],
            'deny': [],
            'copy_allowed': False,
            'reason': 'Your company security policy blocks external links from dashboards.',
        }
    from .company_controls import settings_for
    values = settings_for(organization.pk)
    if not values['unmediated_routes']:
        return {
            'mode': 'blocked',
            'allow': [],
            'deny': [],
            'copy_allowed': False,
            'reason': 'Your company security policy blocks external links from dashboards.',
        }
    if not values['interactive_pages']:
        return {
            'mode': 'blocked',
            'allow': [],
            'deny': [],
            'copy_allowed': False,
            'reason': 'Interactive pages are turned off for your company.',
        }
    from .hostname_policy import current_hostname_policy
    policy = current_hostname_policy(organization)
    if policy is None or policy.mode == 'none':
        return {
            'mode': 'blocked',
            'allow': [],
            'deny': [],
            'copy_allowed': False,
            'reason': 'Your company network policy blocks external access ("No egress"), so links cannot be opened or copied.',
        }
    return {
        'mode': 'confirm',
        'allow': [],
        'deny': [],
        'copy_allowed': True,
        'reason': '',
    }


def without_device_operations(dimensions):
    """ADR 0157 item 7: a policy dimension list without the operations that an administrator switches on
    (``tenancy.company_defaults.refused``), inbound apps included. A stored operation is refused in each edition."""
    from .company_defaults import refused
    result = []
    for dimension in dimensions:
        if (isinstance(dimension, dict) and dimension.get('name') == 'operations'
                and dimension.get('type') == 'allowed-set' and isinstance(dimension.get('value'), list)):
            dimension = {**dimension, 'value': [value for value in dimension['value'] if not refused(value)]}
        result.append(dimension)
    return result


MCP_REVIEW_REQUIRED = ('Security review required. Ask a security administrator to confirm this connector\'s '
                       'tools marked Read as read-only in Admin → Security.')


def _mcp_attested(record):
    from .models import ConnectorReadOnlyAttestation
    return ConnectorReadOnlyAttestation.objects.filter(
        organization_id=record.organization_id, label=record.label, revision=record.revision).exists()


def _review_block(record, controls, review):
    return MCP_REVIEW_REQUIRED if review else ''


def mcp_connection_block_reason(record):
    """Owned member setup preflight; the caller must check audience first. docs/editions.md: a hook of an extension
    may give the block of a route of its own (``connector.blocking``)."""
    from .company_controls import settings_for
    from workspaces.extensions import required_around
    controls = settings_for(record.organization_id)
    needs_attestation = controls['mcp_read_only_review'] and not _mcp_attested(record)
    # A tree with extensions refuses without the hook, so a block of a route of its own is never dropped.
    return required_around('connector.blocking', _review_block)(record, controls, needs_attestation)


def mcp_served(record):
    """ADR 0157: whether an enabled MCP connector revision may be served. With
    the read-only review control on, it needs a security administrator's read-only
    attestation for that exact revision, because the platform does not verify
    that a tool labelled read does not write."""
    from .company_controls import settings_for
    return not settings_for(record.organization_id)['mcp_read_only_review'] or _mcp_attested(record)


@transaction.atomic
def attest_read_only(actor, *, label, revision):
    """A security administrator attests that the tools marked Read on the
    current revision of one MCP connector only read; tools marked Write ask for
    an approval of each call (the amendment of ADR 0127). The outcome goes to
    the audit sink; the attestation is a statement, not a check."""
    from .audit_sink import composed, records, reserve_then_record
    from .connector_endpoints import MCP, current_connector
    from .models import ConnectorReadOnlyAttestation
    composer = records()
    Organization.objects.select_for_update().get(pk=actor.organization_id)
    actor = Membership.objects.select_for_update().filter(pk=actor.pk, status=Membership.Status.ACTIVE).first()
    if actor is None or not actor.has_capability(C.SECURITY):
        raise ValidationError('Only a security administrator can confirm that a connector is read-only.')
    record = current_connector(actor.organization, label) if type(label) is str else None
    if (record is None or record.kind != MCP or getattr(record, 'removed', False)
            or type(revision) is not int or record.revision != revision):
        raise ValidationError('The connector changed. Reload before attesting it.')
    if ConnectorReadOnlyAttestation.objects.filter(organization_id=actor.organization_id, label=label,
                                                   revision=revision).exists():
        raise ValidationError('This connector revision is already attested.')
    reserve_then_record(composed('connector.read-only', {'tenant': str(actor.organization_id),
                                                         'member': str(actor.pk), 'label': label,
                                                         'revision': revision}, composer))
    return ConnectorReadOnlyAttestation.objects.create(organization_id=actor.organization_id, label=label,
                                                       revision=revision, attested_by=actor)


def _reason(value):
    if type(value) is not str or not value.strip():
        raise ValidationError('Give a reason for the change.')
    value = value.strip()
    if len(value) > REASON_LIMIT:
        raise ValidationError(f'Keep the reason to {REASON_LIMIT} characters.')
    return value


def _stop_apps(organization_id, *, member):
    """Stop the apps that the company controls no longer permit. ``member`` is the identifier of the member whose
    change stops them, or None for the publication cycle's retry."""
    from .inbound_apps import stop_unpermitted_apps
    from .company_controls import settings_for
    from workspaces.extensions import provided
    try:
        controls = settings_for(organization_id)
        failed = stop_unpermitted_apps(organization_id, member=member) if not controls['member_devices'] else []
        # docs/editions.md decision 2f: an extension that offers the public link controls makes public apps
        # members-only while public links are off.
        if (links := provided('link_effects')) is not None:
            failed += links.members_only(organization_id, controls, member=member)
    except Exception as exc:  # The publication cycle retries; the profile already reads partly in force.
        import logging
        logging.getLogger(__name__).warning('Company control app stop deferred: %s', type(exc).__name__)
        return
    if failed:
        print(f'Company control app stops unconfirmed: count={len(failed)}', flush=True)


def _review_model_ready(organization):
    from .review_model import current_review_model_selection
    selection = current_review_model_selection(organization)
    return selection is not None and selection.endpoint_id is not None


def read_only_connectors(member):
    """The company MCP connectors that the read-only attestation of the company controls lists (ADR 0157; open,
    docs/editions.md 2c). The caller checks that ``member`` is an active security administrator."""
    from .connector_endpoints import MCP, current_connectors
    from .models import ConnectorReadOnlyAttestation
    from workspaces.extensions import around
    # An extension may add fields to a connector's entry; it cannot change the open fields.
    offer = around('connector.offer', lambda member, record: {})
    organization = member.organization
    attested = set(ConnectorReadOnlyAttestation.objects.filter(organization=organization)
                   .values_list('label', 'revision'))
    def connector_view(record):
        return {**offer(member, record), 'label': record.label, 'revision': record.revision,
                'attested': (record.label, record.revision) in attested}

    return [connector_view(record)
            for record in current_connectors(organization)
            if record.kind == MCP and record.enabled and not getattr(record, 'removed', False)][:50]


# ADR 0157 decision 2, option C: computers that may hold state from before the profile.
HOLDS_OLD_STATE = ('awake',)
CONFIRMING_STATES = ('stopped', 'suspended', 'deleted', 'absent')


def _record_running_computers(row, states=HOLDS_OLD_STATE):
    """List the company's computers in ``states`` (the awake ones by default) when restricting controls turn on."""
    from workspaces.models import Workspace
    from .models import RegulatedProfileComputer
    for workspace in Workspace.objects.filter(subject__organization_id=row.organization_id,
                                              observed_state__in=states):
        RegulatedProfileComputer.objects.create(
            organization_id=row.organization_id, profile_revision=row.revision,
            workspace_id=workspace.pk, subject_id=workspace.subject_id)


def _pending(organization_id):
    """The listed computers of the restricting revision that are not confirmed."""
    from .models import RegulatedProfileComputer
    row = restricting(organization_id)
    if row is None:
        return RegulatedProfileComputer.objects.none()
    return RegulatedProfileComputer.objects.filter(organization_id=organization_id, profile_revision__lte=row.revision,
                                                   confirmed_at__isnull=True)


def tick(organization_id, now=None):
    """Run from the publication cycle: record each listed computer once it is seen stopped."""
    from django.utils import timezone
    now = now or timezone.now()
    for computer in _pending(organization_id):
        try:
            _tick_one(organization_id, computer, now)
        except Exception as exc:  # A failure is retried next cycle; it never stops publication.
            import logging
            from workspaces.edition import EditionRefused
            # Note: a refused guard logs its text, so a lost hook shows in the log.
            logging.getLogger(__name__).warning('Company control confirmation step deferred: %s', exc if isinstance(
                exc, EditionRefused) else type(exc).__name__)
    # An app whose stop was not confirmed is stopped again, at most once a minute so a
    # failing host is not asked again on every cycle; one indexed query while restricted.
    last = _APP_RETRY.get(organization_id)
    if (last is None or (now - last).total_seconds() >= APP_RETRY_SECONDS) and _apps_waiting(organization_id):
        _APP_RETRY[organization_id] = now
        _stop_apps(organization_id, member=None)


APP_RETRY_SECONDS = 60
_APP_RETRY = {}


def _apps_waiting(organization_id):
    """Whether a published app still runs while the profile restricts, or, where an extension offers the public link
    controls, is still public while the company allows no public links."""
    from .models import InboundApp
    from .company_controls import settings_for
    from workspaces.extensions import provided
    controls = settings_for(organization_id)
    active = InboundApp.objects.filter(membership__organization_id=organization_id, state=InboundApp.State.ACTIVE)
    if not controls['member_devices']:
        return active.exists()
    links = provided('link_effects')
    return links is not None and links.public_waiting(controls, active)


def _tick_one(organization_id, computer, now):
    from workspaces.models import Workspace
    from .audit_sink import composed, records, reserve_then_record
    composer = records()
    state = Workspace.objects.filter(pk=computer.workspace_id).values_list('observed_state', flat=True).first()
    if state is None or state in CONFIRMING_STATES:
        with transaction.atomic():
            reserve_then_record(composed('controls.computer-confirmed', {
                'tenant': str(organization_id), 'workspace': str(computer.workspace_id)}, composer))
            computer.confirmed_at = now
            computer.save(update_fields=['confirmed_at'])
    else:
        # Audit 17 (P2H-10): a tree with extensions that lacks its hook refuses the tick.
        from workspaces.extensions import required_run
        required_run('controls.tick', computer=computer, now=now)


def runtime_view(organization_id):
    """Whether the restricting controls are fully in force: each listed computer is confirmed and no published app
    still waits. An extension's page builds the rows of the listed computers itself."""
    from .models import RegulatedProfileComputer
    row = restricting(organization_id)
    if row is None:
        return {'in_force': 'off'}
    apps = _apps_waiting(organization_id)
    waiting = apps or RegulatedProfileComputer.objects.filter(
        organization_id=organization_id, profile_revision__lte=row.revision, confirmed_at__isnull=True).exists()
    return {'in_force': 'partly in force' if waiting else 'in force', 'apps_waiting': apps}


def tick_work(organizations, *, now):
    """Find pending profile effects in one read, then retain each effect's checks."""
    from django.db.models import Exists, OuterRef, Subquery
    from .models import InboundApp, RegulatedProfileComputer
    latest = RegulatedProfileRevision.objects.filter(organization_id=OuterRef('pk')).order_by('-revision')
    computers = RegulatedProfileComputer.objects.filter(organization_id=OuterRef('pk'),
        confirmed_at=None, profile_revision__lte=OuterRef('current_profile_revision'))
    apps = InboundApp.objects.filter(membership__organization_id=OuterRef('pk'), state=InboundApp.State.ACTIVE)
    waiting = Organization.objects.filter(pk__in=organizations).annotate(
        current_profile_revision=Subquery(latest.values('revision')[:1]),
        current_profile_state=Subquery(latest.values('state')[:1]),
    ).filter(current_profile_state__in=RESTRICTING).filter(Exists(computers) | Exists(apps))
    for tenant in waiting.values_list('pk', flat=True):
        tick(str(tenant), now=now)
