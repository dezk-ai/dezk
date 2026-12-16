"""The administrative assistant's settings reads.

Each read returns bounded metadata from the same service functions that its
Admin page uses, for the caller's own company only. The command service has
already checked the read's capability (ADR 0155 amendment 2026-10-22,
settings reads). No read returns key material, a key identifier, a custody
handle, a provider workspace, an endpoint address, a token, a token digest,
or a verification token. Every check here is an application guard in the
control plane, not a security boundary.
"""
from .admin_commands import ReadKind
from .edition_text import text

ENDPOINT_ROWS = 100
KEY_ROWS = 100
GROUP_NAMES = 50
SIZE_ROWS = 200
VIEWER_ROWS = 100
MODEL_KEYS_LISTED = 256


def _when(value):
    return value.isoformat() if value is not None else None


def _bounded(rows, most):
    """At most `most` rows, and whether more existed."""
    rows = list(rows)
    return rows[:most], len(rows) > most


def _group_policies(organization):
    """The newest model policy of each active group, in one query."""
    from .models import GroupModelPolicy
    from .revisions import newest
    return list(newest(GroupModelPolicy.objects.filter(organization=organization, team__active=True), 'team')
                .select_related('team').order_by('team__name'))


def _company_key(organization):
    from .admin_command_service import _key_of, _selection
    return _key_of(_selection(organization))


def model_endpoints(member, call):
    """The company's registered models as the Models tab lists them: names,
    provider kind, model id, state, key name, and which groups name
    each one, with the entries of an extension's own model features. Never the address, the key identifier, or the
    custody handle."""
    from .bootstrap_view import extended
    from .model_endpoint_tuning import endpoint_tuning_state, last_tuning_tests, reconcile_tuning_report
    from .model_endpoints import endpoint_summaries
    from .models import ModelKey, ModelProviderKey
    from workspaces.model_endpoint import CONTEXT_TOKENS, OUTPUT_TOKENS, known_context_limit, known_output_limit
    organization = member.organization
    summaries = endpoint_summaries(organization)
    records = [row['record'] for row in summaries]
    tuning_tests = last_tuning_tests([row['record'] for row in summaries[:ENDPOINT_ROWS]])
    named_ids = {record.key.named_key_id for record in records if record.key is not None}
    # A deleted key still names the models' history.
    named = ModelKey.all_objects.in_bulk(list(named_ids)) if named_ids else {}
    current = {}
    if named_ids:
        for row in ModelProviderKey.objects.filter(named_key_id__in=list(named_ids),
                                                   state=ModelProviderKey.State.ACTIVE).order_by('key_version'):
            current[row.named_key_id] = row
    company_key = _company_key(organization)
    explicit, following = {}, []
    for policy in _group_policies(organization):
        if policy.allowed_models is None:
            following.append(policy.team.name)
        elif type(policy.allowed_models) is list:
            for key in policy.allowed_models:
                explicit.setdefault(key, []).append(policy.team.name)
    rows = []
    for row in summaries[:ENDPOINT_ROWS]:
        record = row['record']
        key = f'endpoint:{record.pk}'
        groups, more = _bounded(explicit.get(key, []), GROUP_NAMES)
        uses_key = None
        if record.key is not None:
            name = named.get(record.key.named_key_id)
            newest = current.get(record.key.named_key_id)
            uses_key = {'name': name.name if name else '', 'state': record.key.state,
                        'current_version': newest is not None and newest.pk == record.key_id}
        tuning_test = tuning_tests.get(record.pk)
        raw_tuning = (tuning_test.generation.get('tuning')
                      if tuning_test is not None and isinstance(tuning_test.generation, dict) else None)
        last_tuning = None
        if isinstance(raw_tuning, dict):
            reconciled = reconcile_tuning_report(record, raw_tuning)
            last_tuning = {
                'tested_at': _when(tuning_test.tested_at),
                'status': reconciled.get('status', ''),
                'message': reconciled.get('message', ''),
                'pending_changes': [item['field'] for item in reconciled.get('recommendations') or ()
                                    if isinstance(item, dict) and item.get('changed')],
            }
        tuning_state = endpoint_tuning_state(record, raw_tuning, digest=row['digest'])
        rows.append({
            'endpoint': str(record.pk), 'key': key, 'name': record.name, 'label': record.label,
            'kind': record.kind, 'kind_label': record.get_kind_display(), 'model': record.model,
            'context_tokens': record.context_tokens, 'max_output_tokens': record.max_output_tokens,
            'known_max_context_tokens': known_context_limit(record.model),
            'known_max_output_tokens': known_output_limit(record.model),
            'strict_tool_rules': record.strict_tool_rules, 'check_ending': record.check_ending,
            'skill_list': record.skill_list, 'effort': record.effort, 'cache_warmup': record.cache_warmup,
            'reads_images': record.reads_images,
            'last_tuning': last_tuning,
            'tuning_state': tuning_state,
            'enabled': record.enabled, 'selectable': row['selectable'], 'unavailable_reason': row['reason'],
            'company_default': key == company_key,
            'model_key': uses_key, 'revision': record.revision, 'registered_at': _when(record.created_at),
            'groups_allowing': groups, **({'groups_allowing_truncated': True} if more else {})})
    # docs/editions.md: an extension adds the entries of its own model features to each row; the open edition has
    # none.
    rows = extended('model_rows', {'rows': rows}, {'records': records, 'rows': rows})['rows']
    untuned_enabled = sum(1 for item in rows if item['enabled'] and item['tuning_state']['needs_tuning'])
    answer = {'rows': rows,
              'untuned_enabled_count': untuned_enabled,
              'groups_following_company_catalog': following[:GROUP_NAMES],
              'platform_limits': {'context_tokens': list(CONTEXT_TOKENS), 'max_output_tokens': list(OUTPUT_TOKENS)},
              'note': ('A group that follows the company catalog uses the company default model. '
                       'groups_allowing names the groups whose own model list includes the model. '
                       'tuning_state shows whether each model is tuned for its current settings and tuning version.')}
    if len(summaries) > ENDPOINT_ROWS:
        answer['truncated'] = True
    return answer


def model_keys(member, call):
    """The company's named provider keys as the Models tab lists them: name,
    provider, default, state, current version and its date, and the models
    that use each. Never the secret, the key identifier, the provider
    workspace, or the custody handle."""
    from .model_endpoints import current_model_endpoints
    from .models import ModelKey, ModelProviderKey
    organization = member.organization
    endpoints = current_model_endpoints(organization)
    keys = list(ModelKey.objects.filter(organization=organization).prefetch_related('versions')
                .order_by('name')[:KEY_ROWS + 1])
    rows = []
    for named in keys[:KEY_ROWS]:
        versions = sorted(named.versions.all(), key=lambda record: -record.key_version)
        active = next((record for record in versions if record.state == ModelProviderKey.State.ACTIVE), None)
        bound = [record for record in endpoints if record.key is not None and record.key.named_key_id == named.pk]
        rows.append({
            'model_key': str(named.pk), 'name': named.name, 'provider': named.provider,
            'provider_label': named.get_provider_display(), 'default': named.default,
            'state': 'active' if active is not None else 'retired',
            'version': None if active is None else active.key_version,
            'versions': len(versions), 'created_at': _when(named.created_at),
            'rotated_at': None if active is None else _when(active.created_at),
            'models': [record.name for record in bound][:GROUP_NAMES],
            'models_on_an_old_version': [record.name for record in bound
                                         if active is None or record.key_id != active.pk][:GROUP_NAMES]})
    answer = {'rows': rows}
    if len(keys) > KEY_ROWS:
        answer['truncated'] = True
    return answer


def model_access(member, call):
    """The company model security ceiling, as the Security page shows it, with the entries of an extension's own
    model features. Origins are the exact provider origins that the ceiling allows; they carry no path or
    credential."""
    from .bootstrap_view import extended
    from .model_access import current
    from .model_endpoints import current_model_endpoints
    organization = member.organization
    policy = current(organization)
    records = current_model_endpoints(organization)
    names = {f'endpoint:{record.pk}': record.name for record in records}
    if policy is None or policy.allowed_models is None:
        allowed = None
    else:
        allowed = [names.get(key, 'A model that is no longer registered')
                   for key in list(policy.allowed_models)[:MODEL_KEYS_LISTED]]
    return extended('model_access', {
        'revision': None if policy is None else policy.revision,
        'restricted': policy is not None and (policy.allowed_models is not None or policy.allowed_origins is not None),
        'allowed_models': allowed,
        'allowed_origins': None if policy is None or policy.allowed_origins is None
        else list(policy.allowed_origins)[:64],
        'note': 'allowed_models null means no model list limit; allowed_origins null means no origin limit.'},
        {'records': records, 'organization': organization})


def computer_sizes(member, call):
    """The company default size, the closed size catalog, and the members
    with their own size, as the People tab shows them."""
    from .admin_command_service import _visible_members
    from .computer_sizes import APPLIES, catalog_choices, describe
    from .people import display_name
    organization = member.organization
    rows = list(_visible_members(organization.pk).exclude(computer_size='').order_by('user__email', 'pk')
                [:SIZE_ROWS + 1])
    shown, more = _bounded(rows, SIZE_ROWS)
    answer = {
        'default': organization.default_computer_size, 'default_label': describe(organization.default_computer_size),
        'choices': [{key: choice[key] for key in ('value', 'label', 'memory_gib', 'vcpus', 'disk_gib') if key in choice}
                    for choice in catalog_choices()],
        'members_with_own_size': [{'subject': str(row.pk), 'name': display_name(row.user),
                                   'size': row.computer_size, 'label': describe(row.computer_size)}
                                  for row in shown],
        'note': 'Every other member uses the company default. ' + APPLIES}
    if more:
        answer['truncated'] = True
    return answer


def retention(member, call):
    """The conversation retention period and any extension retention summary."""
    from workspaces.extensions import provided
    from .people import display_name
    from .retention import DEFAULT_DAYS, MINIMUM_DAYS, current, maximum_days
    organization = member.organization
    policy = current(organization)
    answer = {
        'revision': None if policy is None else policy.revision,
        'conversation_days': None if policy is None else policy.conversation_days,
        'changed_at': None if policy is None else _when(policy.created_at),
        'changed_by': None if policy is None else display_name(policy.created_by.user),
        'minimum_days': MINIMUM_DAYS, 'maximum_days': maximum_days(organization)}
    holds = provided('hold_rules')
    if holds is not None:
        answer.update(holds.summary(organization))
    answer['note'] = text('admin.retention_note').format(days=DEFAULT_DAYS)
    return answer


def _sign_in_sessions(organization):
    from .session_limits import view
    limits = view(organization.pk)
    return {'idle_seconds': limits['idle_seconds'], 'absolute_seconds': limits['absolute_seconds'],
            'company_chose': limits['revision'] is not None, 'idle_choices': limits['idle_choices'],
            'absolute_choices': limits['absolute_choices'],
            'changed_on': 'Admin > Security > Sign-in and people > Sign-in sessions, by a security administrator'}


def security_summary(member, call):
    """The Security page in summary: each control, sign-in policy, the sign-in
    session limits and the inbound apps switch, with any sections added by an
    extension. No tokens, verification values, or secrets."""
    from .browser_automation import newest_profile
    from .computer_features import apps_enabled
    from workspaces.extensions import provided
    from .security_control_contract import LABELS
    from .company_controls import settings_for, shown
    organization = member.organization
    values = settings_for(organization.pk)
    from .hostname_policy import current_hostname_policy
    network = current_hostname_policy(organization)
    profile = newest_profile(organization)
    controls = [{'key': key, 'label': LABELS[key], 'value': values[key]} for key in values if key in LABELS and shown(key)]
    controls.append({'key': 'network_mode', 'label': LABELS['network_mode'],
                     'value': network.mode if network is not None else None})
    answer = {
        'controls': controls,
        'sign_in_policy': organization.sign_in_policy,
        'sign_in_policy_label': organization.sign_in_policy_label,
        # The Sign-in sessions card: sign out after inactivity and the maximum session length, in seconds.
        'sign_in_sessions': _sign_in_sessions(organization),
        # ADR 0138: whether members may publish inbound apps.
        'published_apps': apps_enabled(profile),
        'note': 'A control shows the saved company setting. It does not confirm that every computer applied it.'}
    page = provided('security_page')
    return answer if page is None else page.settings_reading(
        answer, organization, {**values, 'network_mode': network.mode if network is not None else None})


def activity_settings(member, call):
    """The Activity tab: whether presence is shared, how long bot runs are
    kept for the activity view, what viewers see, and who the viewers are."""
    from .activity_settings import NOT_SHARED, RETENTION_DAYS, notice
    from .models import Membership
    from .people import display_name
    from .role_authoring import active_role_members
    organization = member.organization
    viewers = list(active_role_members(organization, [Membership.Role.ACTIVITY_VIEWER]).select_related('user')
                   .order_by('user__email', 'pk')[:VIEWER_ROWS + 1])
    shown, more = _bounded(viewers, VIEWER_ROWS)
    told = notice(organization)
    answer = {'presence': told['presence'], 'retention_days': told['retention_days'],
              'retention_choices': list(RETENTION_DAYS), 'shared': told['shared'], 'not_shared': list(NOT_SHARED),
              'viewers': [{'subject': str(row.pk), 'name': display_name(row.user)} for row in shown]}
    if more:
        answer['viewers_truncated'] = True
    return answer


INSPECT_READS = {
    ReadKind.MODEL_ACCESS: model_access, ReadKind.COMPUTER_SIZES: computer_sizes, ReadKind.RETENTION: retention,
    ReadKind.SECURITY_PROFILE: security_summary, ReadKind.ACTIVITY_SETTINGS: activity_settings,
}
LIST_READS = {ReadKind.MODEL_ENDPOINTS: model_endpoints, ReadKind.MODEL_KEYS: model_keys}
