"""Display-only model choices; native POST handlers remain authoritative."""
from django.urls import reverse
from django.utils import timezone
from .people import display_name
from workspaces.model_endpoint import sampling_kind, x_search_capable


def _when(value):
    return timezone.localtime(value).strftime('%b %d, %H:%M %Z')


def models_snapshot(context, member):
    if 'models' not in context['company_tabs']:
        return None
    record = context['model_selection']
    choices = []
    # Each model's cost tier among the company's models, at the rate the company pays.
    from .bot_model import company_tiers
    from .company_prices import prices
    tiers = company_tiers(member.organization, prices(member.organization))
    # ADR 0200: only the company's registered models; no built-in choice.
    selected = f'endpoint:{record.endpoint_id}' if (record and record.transport == 'endpoint') else ''
    for row in context['model_endpoints']:
        endpoint = row['record']
        key = f'endpoint:{endpoint.pk}'
        lifecycle = row.get('lifecycle') or 'active'
        retires_on = row.get('retires_on') or ''
        replacement = row.get('replacement') or ''
        replacement_label = row.get('replacement_label') or ''
        is_current_selected = key == selected
        warning = row['reason'] if not row['selectable'] else ''
        disabled = not row['selectable']
        if lifecycle == 'retired':
            disabled = True
            warning = (f'This model retired{" on " + retires_on if retires_on else ""}. '
                       f'Choose {replacement_label or replacement or "another model"} below.')
        elif lifecycle == 'retiring' and not is_current_selected:
            disabled = True
            warning = (f'Retiring on {retires_on}. Not offered for new company default selection. '
                       f'Choose {replacement_label or replacement or "another model"}.')
        elif lifecycle == 'retiring' and is_current_selected:
            warning = (f'Retiring on {retires_on}. Existing agents keep working until that date. '
                       f'Choose {replacement_label or replacement or "another model"} to switch.')
        elif lifecycle == 'legacy' and not is_current_selected:
            disabled = True
            warning = 'Legacy model. Not offered for new company default selection.'
        elif lifecycle == 'legacy' and is_current_selected:
            warning = (f'Legacy model. Consider switching to {replacement_label or replacement}.'
                       if (replacement_label or replacement) else 'Legacy model.')
        entry = dict(id=key, label=f'{endpoint.name} — {endpoint.model}',
                     source='Registered models', transport='endpoint', endpoint=str(endpoint.pk), local_model='',
                     kind=endpoint.kind, model=endpoint.model, base_url=endpoint.base_url,
                     warning=warning, disabled=disabled,
                     tier=tiers.get(endpoint.model, ''))
        if lifecycle != 'active' or retires_on or replacement:
            entry['lifecycle'] = lifecycle
            if retires_on:
                entry['retires_on'] = retires_on
            if replacement:
                entry['replacement'] = replacement
            if replacement_label:
                entry['replacement_label'] = replacement_label
        choices.append(entry)
    # docs/editions.md: an extension adds the entries of its own model features to each choice
    # (tenancy.bootstrap_view.extended); the open edition has none.
    from .bootstrap_view import extended
    choices = extended('model_choices', {'choices': choices},
                       {'records': [row['record'] for row in context['model_endpoints']], 'choices': choices})['choices']
    if record and record.transport == 'endpoint':
        # Keep a retired/replaced saved selection visible without offering it for a new save.
        if not any(choice['id'] == selected for choice in choices):
            choices.append(dict(id=selected, label='Previously selected model (unavailable)', source='Unavailable',
                                transport=record.transport, local_model='', endpoint=str(record.endpoint_id),
                                warning='Choose a current model below.', disabled=True))
    from .model_selection import no_model_text
    return dict(selected=selected, choices=choices, action=reverse('model-selection-update'),
                no_model='' if selected else no_model_text(),
                notices=list(context.get('models_page_notices') or []))


def current_review_label(organization):
    """The company's review model as "label — model", or '' when none is selected. Shown beside the
    company model on Admin → Models (screenshot review, 2026-10-13); it is chosen on Admin → Groups."""
    from .review_model import current_review_model_selection
    current = current_review_model_selection(organization)
    endpoint = current.endpoint if current is not None else None
    return f'{endpoint.name} — {endpoint.model}' if endpoint is not None else ''


def current_model_label(context):
    record = context['model_selection']
    if record and record.transport == 'endpoint' and record.endpoint:
        return f'{record.endpoint.name} — {record.endpoint.model}'
    return 'No model'


def behaves_like_choices(record):
    """ADR 0289: [key, label] pairs an administrator may choose for this model, or [] when the family table
    lists its name or its kind has no family."""
    from workspaces.model_endpoint import endpoint_dialect
    from workspaces.model_family import BEHAVES_LIKE, MEMBERS
    dialect = endpoint_dialect(record.kind, record.base_url)
    if dialect is None or record.model in MEMBERS.get(dialect, {}):
        return []
    return [list(choice) for choice in BEHAVES_LIKE.get(dialect, ())]


def inherited_label(record):
    """The words for the family that this model takes from an earlier version without a choice, or ""."""
    from workspaces.model_endpoint import endpoint_dialect
    from workspaces.model_family import BEHAVES_LIKE, MEMBERS, resolve
    from .model_endpoints import recorded_thinking
    dialect = endpoint_dialect(record.kind, record.base_url)
    if dialect is None or record.model in MEMBERS.get(dialect, {}):
        return ''
    thinks = record.effort not in ('', 'none') or recorded_thinking(record) == 'required'
    return dict(BEHAVES_LIKE.get(dialect, ())).get(resolve(dialect, record.model, thinks=thinks).family, '')


def model_setup_snapshot(context):
    if 'models' not in context['company_tabs']:
        return None
    selection = context['model_selection']
    endpoints = []
    from .model_endpoint_tuning import endpoint_tuning_state, last_tuning_tests, reconcile_tuning_report
    from .model_endpoints import effort_choices
    from .models import AssistantRoutine, BotModelChoice, GroupModelPolicy
    from django.db.models import Q
    tuning_tests = last_tuning_tests([row['record'] for row in context['model_endpoints']])
    organization = context['selected'].organization
    group_defaults_by_key = {}
    seen_teams = set()
    for policy in (
        GroupModelPolicy.objects.filter(organization=organization, team__active=True)
        .select_related('team')
        .order_by('team_id', '-revision')
    ):
        if policy.team_id in seen_teams:
            continue
        seen_teams.add(policy.team_id)
        if policy.default_model:
            group_defaults_by_key.setdefault(policy.default_model, []).append(policy.team.name)
    for names in group_defaults_by_key.values():
        names.sort()
    agent_picks_by_key = {}
    endpoint_keys = [f"endpoint:{row['record'].pk}" for row in context['model_endpoints']]
    if endpoint_keys:
        for model_key, job_key in BotModelChoice.objects.filter(organization=organization).filter(
                Q(model_key__in=endpoint_keys) | Q(job_model_key__in=endpoint_keys)).values_list('model_key', 'job_model_key'):
            if model_key in endpoint_keys:
                agent_picks_by_key[model_key] = agent_picks_by_key.get(model_key, 0) + 1
            if job_key in endpoint_keys and job_key != model_key:
                agent_picks_by_key[job_key] = agent_picks_by_key.get(job_key, 0) + 1
    # AssistantRoutine always uses the company default model (assistant_routines.py:681).
    active_routine_count = AssistantRoutine.objects.filter(organization=organization, paused=False).count()
    for row in context['model_endpoints']:
        record = row['record']
        test = row['last_test']
        tuning_test = tuning_tests.get(record.pk)
        raw_tuning = (tuning_test.generation.get('tuning')
                      if tuning_test is not None and isinstance(tuning_test.generation, dict) else None)
        tuning = (
            {'report': reconcile_tuning_report(record, raw_tuning),
             'tested': f"{_when(tuning_test.tested_at)} by {display_name(tuning_test.tested_by.user)}"}
            if isinstance(raw_tuning, dict) else None
        )
        tuning_state = endpoint_tuning_state(record, raw_tuning, digest=row['digest'])
        ep_key = f'endpoint:{record.pk}'
        is_selected = bool(selection and selection.transport == 'endpoint' and selection.endpoint_id == record.pk)
        lifecycle = row.get('lifecycle') or 'active'
        retires_on = row.get('retires_on') or ''
        replacement = row.get('replacement') or ''
        replacement_label = row.get('replacement_label') or ''
        lifecycle_fields = {}
        if lifecycle != 'active' or retires_on or replacement:
            lifecycle_fields = {
                'lifecycle': lifecycle,
                **({'retires_on': retires_on} if retires_on else {}),
                **({'replacement': replacement} if replacement else {}),
                **({'replacement_label': replacement_label} if replacement_label else {}),
            }
        usage = {
            'company_default': is_selected,
            'group_defaults': group_defaults_by_key.get(ep_key, []),
            'agent_picks': agent_picks_by_key.get(ep_key, 0),
            'routine_count': active_routine_count if is_selected else 0,
        }
        endpoints.append(dict(
            id=str(record.pk), label=record.name, registration_label=record.label, kind=record.kind,
            kind_label=record.get_kind_display(), base_url=record.base_url,
            model=record.model, context_tokens=record.context_tokens,
            max_output_tokens=record.max_output_tokens,
            use_key=record.key_id is not None, enabled=record.enabled,
            # The saved effort and the levels the form may offer.
            effort=record.effort, efforts=list(effort_choices(record)),
            # ADR 0289: Anthropic prompt caching for this model.
            prompt_cache=record.prompt_cache,
            # ADR 0289: the Behaves like choice, offered only for a model name the family table does not list.
            family=record.family, families=behaves_like_choices(record), family_default=inherited_label(record),
            reads_images=record.reads_images,
            # ADR 0289: 0 keeps the family's; the form shows the platform bounds.
            round_limit=record.round_limit, run_seconds=record.run_seconds,
            # ADR 0289: only a self-hosted model on the OpenAI chat wire takes sampling.
            sampling=record.sampling, sampling_offered=sampling_kind(record.kind, record.base_url),
            strict_tool_rules=record.strict_tool_rules, skill_list=record.skill_list,
            compact_at=record.compact_at, cache_warmup=record.cache_warmup, check_ending=record.check_ending,
            x_search=record.x_search, x_search_offered=x_search_capable(record.kind, record.base_url, record.model),
            correction_limit=record.correction_limit,
            revision=record.revision, selectable=row['selectable'], reason=row['reason'],
            selected=is_selected,
            usage=usage,
            **lifecycle_fields,
            digest=row['digest'][:12], test_text=row['test_text'],
            test_ok=None if test is None else test.outcome == 'reachable',
            generation=None if test is None or not test.generation else test.generation,
            tuning=tuning,
            tuning_state=tuning_state,
            tested='' if test is None else f"{_when(test.tested_at)} by {display_name(test.tested_by.user)}",
            key=(None if record.key is None else {
                'id': record.key.key_id, 'version': record.key.key_version,
                'state': record.key.get_state_display(),
                'named_key': str(record.key.named_key_id),
                # A deleted key keeps its row for history, under this label.
                'name': 'deleted key' if record.key.named_key.deleted_at else record.key.named_key.name,
            }),
            registered=f"{_when(record.created_at)} by {display_name(record.created_by.user)}",
            actions={
                'select': reverse('model-selection-update'),
                'test': reverse('model-endpoint-test'),
                'tune': reverse('model-endpoint-tune'),
                'apply_tune': reverse('model-endpoint-tune-apply'),
                'enable': reverse('model-endpoint-enable', args=[record.pk]),
                'remove': reverse('model-endpoint-remove', args=[record.pk]),
            },
        ))
    # docs/editions.md: an extension adds the entries of its own model features to each registered model
    # (tenancy.bootstrap_view.extended); the open edition has none.
    from .bootstrap_view import extended
    from .managed_ai_connect import snapshot as managed_ai_snapshot
    setup_extra = extended('model_setup', {'endpoints': endpoints},
                           {'records': [row['record'] for row in context['model_endpoints']],
                            'endpoints': endpoints, 'selected': context['selected']})
    endpoints = setup_extra['endpoints']
    provider_urls = setup_extra.get('provider_urls')
    managed_ai = managed_ai_snapshot(context['selected'])
    if managed_ai is not None and isinstance(setup_extra.get('managed_ai'), dict):
        managed_ai = {**managed_ai, **setup_extra['managed_ai']}
    credentials = {}
    records = {'anthropic': context['model_key'], 'openai': context['openai_model_key'],
               'openai-api': context['openai_api_model_key'],
               'aws-bedrock': context.get('bedrock_model_key')}
    for provider, record in records.items():
        credentials[provider] = None if record is None else {
            'id': record.key_id, 'workspace': record.provider_workspace,
            'version': record.key_version, 'state': record.get_state_display(),
            'registered': f"{_when(record.created_at)} by {display_name(record.registered_by.user)}",
        }
    model_keys = _named_keys(context)
    return dict(action=reverse('model-endpoint-update'), kinds=context['model_kinds'],
                bounds=context['model_endpoint_bounds'], task=context['models_task'],
                draft=(context.get('model_endpoint_draft') if
                       (context.get('model_endpoint_draft') or {}).get('organization') == str(context['selected'].organization_id)
                       else None),
                keys={provider: bool(record) for provider, record in records.items()},
                can_register_keys=context['can_register_keys'], endpoints=endpoints,
                credentials=credentials, model_keys=model_keys,
                credential_actions={'register': reverse('model-key-register'), 'disable': reverse('model-key-disable'),
                                    'rebind': reverse('model-key-rebind'), 'rename': reverse('model-key-rename'),
                                    'default': reverse('model-key-default'), 'delete': reverse('model-key-delete')},
                discover_action=reverse('model-endpoint-discover'),
                managed_ai=managed_ai,
                tests_offered=context['model_tests_offered'],
                **({'provider_urls': provider_urls} if isinstance(provider_urls, dict) and provider_urls else {}))


def _named_keys(context):
    """ADR 0199: the company's named keys with their current version and the
    models that bind them; never a handle or secret."""
    from .managed_ai_connect import is_managed_named_key
    from .models import ModelKey, ModelProviderKey
    endpoints = [row['record'] for row in context['model_endpoints']]
    result = []
    for named in (ModelKey.objects.filter(organization_id=context['selected'].organization_id)
                  .prefetch_related('versions__registered_by__user').order_by('name')):
        versions = sorted(named.versions.all(), key=lambda record: -record.key_version)
        current = next((record for record in versions if record.state == ModelProviderKey.State.ACTIVE), None)
        bound = [record for record in endpoints if record.key is not None and record.key.named_key_id == named.pk]
        result.append({
            'id': str(named.pk), 'name': named.name, 'provider': named.provider,
            'provider_label': named.get_provider_display(), 'default': named.default,
            'managed': is_managed_named_key(named, versions=versions),
            'state': 'active' if current is not None else 'retired',
            'version': None if current is None else current.key_version,
            'key_id': None if current is None else current.key_id,
            'workspace': None if current is None else current.provider_workspace,
            'registered': '' if current is None else
            f"{_when(current.created_at)} by {display_name(current.registered_by.user)}",
            'models': [record.name for record in bound],
            # Delete is offered for a key that no current model uses and that is not the default.
            'deletable': not named.default and not bound,
            'stale_models': [record.name for record in bound if current is None or record.key_id != current.pk],
        })
    return result
