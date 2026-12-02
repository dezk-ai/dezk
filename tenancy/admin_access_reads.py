"""Who has access to one connector, plugin, skill, or
model, and what one member has access to.

The reads resolve access with the functions the runtime uses: the policy
team memberships in force (`teams.memberships_in_force`), the audience rule
(`teams.audience_admits`), the connector and plugin offer rules
(`connector_endpoints.offered_to`, `company_plugins.served_to`), and the
group model resolver (`group_model_policy.effective_group_model`) with
sources that read each company input once. They only read; the command
service has already checked both capabilities (ADR 0155 amendment
2026-10-22, access reads). Every check here is an application guard in the
control plane, not a security boundary.
"""
from uuid import UUID

from django.utils import timezone

from workspaces.firecracker import ProviderDenied

from .admin_commands import AdminCommandError, Failure, ReadKind
from .policy_sources import MemberPolicySources

MEMBER_SCAN = 2000
MEMBER_ROWS = 200
GROUP_ROWS = 100
ITEM_ROWS = 100


class CompanyPolicySources(MemberPolicySources):
    """The inputs of `effective_group_model` for many members of one company,
    each read once: the same records, without one query set per member."""

    def __init__(self, organization, now, teams_by_subject):
        from .group_model_policy import model_choices
        from .models import GroupModelPolicy
        from .revisions import newest
        self.organization, self.now = organization, now
        self._teams = teams_by_subject
        self._policies = {policy.team_id: policy for policy in newest(
            GroupModelPolicy.objects.filter(organization=organization, team__active=True), 'team')}
        self._available = {choice['key'] for choice in model_choices(organization)}
        self._selections = {}

    def model_policies(self, member):
        return [self._policies.get(team) for team in sorted(self._teams.get(member.pk, ()))]

    def company_key(self):
        if not hasattr(self, '_company'):
            self._company = super().company_key()
        return self._company

    def selection(self, key, revision):
        cached = self._selections.get((key, revision))
        if cached is None:
            try:
                cached = (super().selection(key, revision), None)
            except ProviderDenied as error:
                cached = (None, error)
            self._selections[(key, revision)] = cached
        if cached[1] is not None:
            raise cached[1]
        return cached[0]

    def choosable(self, allowed):
        from .group_model_policy import choosable_keys
        return choosable_keys(allowed, self._available)


def _members(organization):
    """The company's active members, which are the only members the runtime
    serves, at most MEMBER_SCAN of them, and whether there were more."""
    from .models import Membership
    rows = list(Membership.objects.filter(organization=organization, status=Membership.Status.ACTIVE,
                                          user__is_active=True).select_related('user', 'organization')
                .order_by('user__email', 'pk')[:MEMBER_SCAN + 1])
    return rows[:MEMBER_SCAN], len(rows) > MEMBER_SCAN


def _teams(organization, now, subjects=None):
    """{membership pk: {team id}} of the memberships in force, in one query."""
    from .teams import memberships_in_force
    rows = memberships_in_force(now, team__organization_id=organization.pk)
    if subjects is not None:
        rows = rows.filter(subject_id__in=subjects)
    teams = {}
    for subject, team in rows.values_list('subject_id', 'team_id'):
        teams.setdefault(subject, set()).add(team)
    return teams


def _group_names(organization):
    from .models import Team
    return dict(Team.objects.filter(organization=organization, active=True).values_list('pk', 'name'))


def _models(organization, now, members, teams):
    """{membership pk: (models the member can use, resolution)} with the runtime resolver."""
    from .group_model_policy import effective_group_model
    sources = CompanyPolicySources(organization, now, teams)
    answer = {}
    for member in members:
        try:
            effective = effective_group_model(member, now=now, sources=sources)
        except ProviderDenied:
            effective = {'available': False, 'key': None, 'choosable': [], 'source': 'unavailable',
                         'reason': 'The model this member would use is unavailable.'}
        keys = set()
        if effective['available'] and effective['key'] is not None:
            keys = {effective['key'], *effective.get('choosable', [])}
        answer[member.pk] = keys, effective
    return answer


def _target(organization, target):
    """The resource a who-has-access target names, or not_found."""
    from .company_plugins import current_company_plugin
    from .connector_endpoints import MCP, current_connector
    from .model_endpoints import current_model_endpoints
    from .models import TenantSkillRevision
    kind, _, name = target.partition(':')
    record = None
    if kind == 'connector':
        record = current_connector(organization, name)
        if record is not None and (record.kind != MCP or getattr(record, 'removed', False)):
            record = None
    elif kind == 'plugin':
        record = current_company_plugin(organization, name)
    elif kind == 'skill':
        record = TenantSkillRevision.objects.filter(pk=UUID(name), organization=organization).first()
    elif kind == 'model':
        record = next((row for row in current_model_endpoints(organization) if row.pk == UUID(name)), None)
    if record is None:
        raise AdminCommandError(Failure.NOT_FOUND)
    return kind, record


def _audience(organization, audience):
    from .teams import team_names
    if audience == 'everyone':
        return 'everyone'
    return team_names(organization.pk, list(audience or []))


def record_key(record):
    return f'endpoint:{record.pk}'


def _person(member):
    from .people import display_name
    return {'subject': str(member.pk), 'name': display_name(member.user)}


def who_has_access(member, call):
    """The active members and groups that can use one connector, plugin,
    skill, or model now."""
    from .company_plugins import served_to
    from .connector_endpoints import offered_to
    from .models import TenantSkillRevision
    from .company_controls import settings_for
    from .teams import audience_admits
    organization = member.organization
    now = timezone.now()
    kind, record = _target(organization, call.arguments['target'])
    members, scan_truncated = _members(organization)
    teams = _teams(organization, now, [row.pk for row in members])
    names = _group_names(organization)
    answer = {'target': {'type': kind}}
    if kind == 'model':
        resolved = _models(organization, now, members, teams)
        allowed = [row for row in members if record_key(record) in resolved[row.pk][0]]
        from .admin_settings_reads import _group_policies
        groups = [policy.team.name for policy in _group_policies(organization)
                  if type(policy.allowed_models) is list and record_key(record) in policy.allowed_models]
        answer['target'].update({'name': record.name, 'model': record.model, 'enabled': record.enabled})
        answer['groups_allowing'] = groups[:GROUP_ROWS]
        answer['note'] = ('A member can use a model when it is their default model or one they may choose. '
                          'A member in several groups gets only the models every one of those groups allows.')
    else:
        if kind == 'connector':
            from .company_control_guards import mcp_connection_block_reason
            answer['target'].update({'name': record.label, 'enabled': record.enabled,
                                     'unavailable_reason': mcp_connection_block_reason(record) if record.enabled else ''})
            admits = lambda teams_of: offered_to(record, teams_of)  # noqa: E731
        elif kind == 'plugin':
            safe_only = settings_for(organization.pk)['safe_plugins_only']
            answer['target'].update({'name': record.name, 'enabled': record.enabled,
                                     'scan_verdict': record.scan_verdict})
            admits = lambda teams_of: served_to(record, teams_of, safe_only=safe_only)  # noqa: E731
        else:
            published = record.state == TenantSkillRevision.State.PUBLISHED
            answer['target'].update({'name': record.name, 'revision': record.revision, 'state': record.state})
            audience = record.audience if record.audience == 'everyone' else list(record.audience or [])
            admits = lambda teams_of: published and audience_admits(audience, teams_of)  # noqa: E731
            answer['note'] = ('A published skill also needs a verified profile for the member computer, '
                              'and a skill verified for named models needs one of those models.')
        allowed = [row for row in members if admits({str(team) for team in teams.get(row.pk, ())})]
        audience = record.audience if record.audience == 'everyone' else list(record.audience or [])
        answer['audience'] = _audience(organization, audience)
    counted = {}
    for row in allowed:
        for team in teams.get(row.pk, ()):
            counted[team] = counted.get(team, 0) + 1
    groups = sorted(({'group': str(team), 'name': names.get(team, ''), 'members_with_access': count}
                     for team, count in counted.items() if team in names), key=lambda item: item['name'].lower())
    answer.update({
        'member_count': len(allowed),
        'members': [_person(row) for row in allowed[:MEMBER_ROWS]],
        'groups_of_members': groups[:GROUP_ROWS]})
    if len(allowed) > MEMBER_ROWS or len(groups) > GROUP_ROWS:
        answer['truncated'] = True
    if scan_truncated:
        answer['members_checked'] = MEMBER_SCAN
        answer['truncated'] = True
    return answer


def member_access(member, call):
    """One member's groups and the connectors, plugins, skills, and models
    they can use now."""
    from .admin_command_service import _visible_members
    from .company_plugins import current_company_plugins, served_to
    from .connector_endpoints import current_connectors, offered_to
    from .models import Membership, TenantSkillRevision
    from .company_controls import settings_for
    from .teams import audience_admits
    organization = member.organization
    try:
        target = _visible_members(organization.pk).select_related('organization').filter(
            pk=UUID(call.arguments['target'])).first()
    except ValueError:
        target = None
    if target is None:
        raise AdminCommandError(Failure.NOT_FOUND)
    answer = {'member': {**_person(target), 'status': target.status}}
    if target.status != Membership.Status.ACTIVE or not target.user.is_active:
        return {**answer, 'groups': [], 'connectors': [], 'plugins': [], 'skills': [], 'models': None,
                'note': 'Only an active member can use connectors, plugins, skills, and models.'}
    now = timezone.now()
    teams = _teams(organization, now, [target.pk]).get(target.pk, set())
    team_ids = {str(team) for team in teams}
    names = _group_names(organization)
    connectors = [record for record in current_connectors(organization) if offered_to(record, team_ids)]
    safe_only = settings_for(organization.pk)['safe_plugins_only']
    plugins = [record for record in current_company_plugins(organization)
               if served_to(record, team_ids, safe_only=safe_only)]
    skills = [row for row in TenantSkillRevision.objects.filter(
        organization=organization, state=TenantSkillRevision.State.PUBLISHED).order_by('name', '-revision')
        if audience_admits(row.audience if row.audience == 'everyone' else list(row.audience or []), team_ids)]
    _, effective = _models(organization, now, [target], {target.pk: teams})[target.pk]
    from .admin_command_service import _model_labels
    labels = _model_labels(organization)
    lists = {'connectors': [{'label': record.label} for record in connectors],
             'plugins': [{'name': record.name} for record in plugins],
             'skills': [{'skill': str(row.pk), 'name': row.name, 'revision': row.revision} for row in skills]}
    answer.update({
        'groups': sorted(({'group': str(team), 'name': names[team]} for team in teams if team in names),
                         key=lambda item: item['name'].lower())[:GROUP_ROWS],
        **{name: rows[:ITEM_ROWS] for name, rows in lists.items()},
        'models': {'available': effective['available'],
                   'default': labels.get(effective['key'], effective['key']) if effective['key'] else None,
                   'can_choose': sorted(labels.get(key, key) for key in effective.get('choosable', [])),
                   'source': effective['source'], 'reason': effective.get('reason', '')},
        'note': ('A published skill also needs a verified profile for the member computer. '
                 'A connector that needs a personal sign-in works only after the member connects it.')})
    if any(len(rows) > ITEM_ROWS for rows in lists.values()):
        answer['truncated'] = True
    return answer


INSPECT_READS = {ReadKind.WHO_HAS_ACCESS: who_has_access, ReadKind.MEMBER_ACCESS: member_access}
