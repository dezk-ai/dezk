"""Company model provider key, model endpoint, tuning, and model selection views."""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from workspaces.errors import ProviderDenied
from workspaces.model_family import SAMPLING_FIELDS
from .models import ModelEndpoint, ModelProviderKey
from .model_endpoints import carried_reachable_test, describe_test, endpoint_summaries, register_model_endpoint, revise_model_endpoint, remove_model_endpoint, set_enabled, test_model_endpoint, needs_test, proposed_target, record_test, validated_probe
from .model_provider_keys import bedrock_key_hint, disable_key, make_default, register_key, rename_key
from .model_selection import select_model, selection_available
from .capability_contract import Capability as C
from .view_session import selected


@never_cache
@require_POST
@login_required
def model_key_register(request):
    """ADR 0070: a security administrator pastes the tenant's Anthropic key once.
    It goes to model-provider custody; the page keeps the handle and never sees
    the bytes again."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS) or not settings.MODEL_PROVIDER_KEYS_ENABLED:
        raise Http404
    secret = request.POST.get('api_key', '')
    saved = None
    try:
        try:
            # ADR 0199: `model_key` rotates that named key; `name` adds a new one.
            # Blank labels keep the rotated key's labels, or use the new name.
            from .model_provider_keys import current_version, named_key_checked
            rotated = request.POST.get('model_key') or None
            named = named_key_checked(member, rotated) if rotated else None
            previous = current_version(named) if named else None
            fallback = named.name if named else request.POST.get('name', '')
            effective_provider = named.provider if named else request.POST.get('provider', 'anthropic')
            hint = (bedrock_key_hint(secret)
                    if effective_provider == ModelProviderKey.Provider.AWS_BEDROCK else None)
            record = register_key(member, secret,
                                  provider_workspace=request.POST.get('provider_workspace', '').strip()
                                  or (previous.provider_workspace if previous else fallback),
                                  key_id=request.POST.get('key_id', '').strip()
                                  or hint
                                  or (previous.key_id if previous else fallback),
                                  provider=effective_provider, named_key=rotated,
                                  name=request.POST.get('name') if 'name' in request.POST else None)
        except ValidationError as exc:
            notice = '; '.join(exc.messages)
        except (ProviderDenied, OSError):
            # Also reached when the new key was stored but the old one could not be retired.
            notice = ("We couldn't finish saving the key. Check the key "
                                                  "shown below; if it is not the new one, try again in a minute. "
                                                  "If it keeps failing, ask whoever runs Dezk for your company.")
        else:
            from .model_endpoints import stale_key_endpoints
            stale = stale_key_endpoints(member.organization, record.named_key)
            saved = str(record.named_key.pk)
            notice = (
                f'{record.get_provider_display()} key {record.key_id} saved as {record.named_key.name}, '
                f'version {record.key_version}.'
                + (f' {len(stale)} model{"s" if len(stale) != 1 else ""} still use the previous version. '
                   'Choose Save models with the new version to move them.' if stale else ''))
    finally:
        del secret
    request.session['models_task'] = 'keys'
    request.session['settings_tab'] = 'models'
    if 'application/json' in request.headers.get('Accept', ''):
        # The page's in-place form reads this request's own result: the key that it saved, or its refusal. The
        # session would give it to whichever tab or background read fetched the bootstrap first.
        return JsonResponse({'notice': notice, 'saved_key': saved})
    request.session['settings_notice'] = notice
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_key_disable(request):
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS) or not settings.MODEL_PROVIDER_KEYS_ENABLED:
        raise Http404
    try:
        record = disable_key(member, provider=request.POST.get('provider', 'anthropic'),
                             named_key=request.POST.get('model_key') or None)
        request.session['settings_notice'] = (f'{record.named_key.name} key {record.key_id} retired. Models using it are unavailable '
                                              'until you rotate it or choose another key for them.')
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    except (ProviderDenied, OSError):
        request.session['settings_notice'] = "We couldn't confirm the key was removed. It is switched off for now; choose Retire again to finish."
    request.session['models_task'] = 'keys'
    request.session['settings_tab'] = 'models'
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_selection_update(request):
    """ADR 0074: a security administrator selects one of the company's
    registered models (ADR 0200: no built-in choice remains). The choice is a
    new immutable revision; the runtime reads it before the next turn."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    try:
        record = select_model(member, transport=request.POST.get('transport', ''),
                              local_model=request.POST.get('local_model', ''),
                              endpoint=request.POST.get('endpoint') or None)
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    else:
        notice = f'Company default set to {record.endpoint.name}. It applies from the next turn for agents that follow this default.'
        if selection_available(record) is False:
            notice += " This model isn't available for your company. Agents that follow this default cannot answer until you choose an available model."
        request.session['settings_notice'] = notice
    request.session['models_task'] = 'choose'
    request.session['settings_tab'] = 'models'
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_key_rename(request):
    """ADR 0199: rename a named key; presentation only."""
    return _named_key_action(request, lambda member, key: f'Key renamed to {rename_key(member, key, request.POST.get("name", "")).name}.')


@never_cache
@require_POST
@login_required
def model_key_delete(request):
    """Delete a named key that no current model uses and that is not the default."""
    from .model_provider_keys import delete_key
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS) or not settings.MODEL_PROVIDER_KEYS_ENABLED:
        raise Http404
    try:
        named = delete_key(member, request.POST.get('model_key', ''))
        request.session['settings_notice'] = f'{named.name} key deleted. Its name is free to use again.'
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    except (ProviderDenied, OSError):
        request.session['settings_notice'] = "We couldn't confirm the key was retired, so it was not deleted. Try Delete again."
    request.session['models_task'] = 'keys'
    request.session['settings_tab'] = 'models'
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_key_default(request):
    """ADR 0199: make a named key the default of its type."""
    def change(member, key):
        named = make_default(member, key)
        return (f'{named.name} is now the default {named.get_provider_display()} key. '
                'Models keep the key they already use.')
    return _named_key_action(request, change)


def _named_key_action(request, action):
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS) or not settings.MODEL_PROVIDER_KEYS_ENABLED:
        raise Http404
    try:
        request.session['settings_notice'] = action(member, request.POST.get('model_key', ''))
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    request.session['models_task'] = 'keys'
    request.session['settings_tab'] = 'models'
    return redirect('home')


def _endpoint_new_key(member, request):
    """ADR 0199: register the key typed in the model form; its type follows the
    form's server type and URL. Returns the new named key's id. If custody
    refuses, nothing is stored and the form shows why."""
    from workspaces.model_endpoint import EndpointInvalid, bedrock_base_url_checked, endpoint_key_provider
    from .model_endpoints import _registered_base_url
    kind = request.POST.get('kind', '')
    base_url = _registered_base_url(kind, request.POST.get('base_url', ''))
    if kind == ModelEndpoint.Kind.BEDROCK:
        try:
            bedrock_base_url_checked(base_url)
        except EndpointInvalid as exc:
            raise ValidationError(str(exc)) from None
    provider = endpoint_key_provider(kind, base_url)
    if provider is None or not settings.MODEL_PROVIDER_KEYS_ENABLED:
        raise ValidationError('This server type does not use a key.')
    secret = request.POST.get('new_key', '')
    name = request.POST.get('new_key_name', '')
    hint = bedrock_key_hint(secret) if provider == ModelProviderKey.Provider.AWS_BEDROCK else None
    try:
        record = register_key(member, secret, provider=provider, name=name,
                              provider_workspace=request.POST.get('new_key_workspace', '') or name,
                              key_id=request.POST.get('new_key_id', '') or hint or name)
    except (ProviderDenied, OSError):
        raise ValidationError("We couldn't save the new key. Nothing was stored. Try again in a minute.") from None
    finally:
        del secret
    return str(record.named_key_id)


@never_cache
@require_POST
@login_required
def model_key_rebind(request):
    """ADR 0199: one new revision for each model on an earlier version of a named key."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS) or not settings.MODEL_PROVIDER_KEYS_ENABLED:
        raise Http404
    from .model_endpoints import rebind_to_current_version
    try:
        saved, refused = rebind_to_current_version(member, request.POST.get('model_key', ''))
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    else:
        parts = [f'Saved {len(saved)} model{"s" if len(saved) != 1 else ""} with the new key version'
                 + (f': {", ".join(record.name for record in saved)}.' if saved else '.')]
        parts += [f'{record.name} was not saved: {reason}' for record, reason in refused]
        request.session['settings_notice'] = ' '.join(parts)
    request.session['models_task'] = 'keys'
    request.session['settings_tab'] = 'models'
    return redirect('home')


def _sampling(post):
    """ADR 0289: the sampling fields of the form, None when it has none; a value that is not a number is kept
    as text, so that the save refuses it."""
    if not any(f'sampling_{name}' in post for name in SAMPLING_FIELDS):
        return None
    chosen = {}
    for name in SAMPLING_FIELDS:
        text = post.get(f'sampling_{name}', '').strip()
        if text:
            try:
                chosen[name] = int(text) if name == 'top_k' else float(text)
            except ValueError:
                chosen[name] = text
    return chosen


def _turn_limit(value):
    """ADR 0289: a round limit or run time field: None when the form has none, 0 when empty, -1 when not a number."""
    if value is None:
        return None
    value = value.strip()
    return 0 if value == '' else int(value) if value.isascii() and value.isdigit() and len(value) <= 4 else -1


@never_cache
@require_POST
@login_required
def model_endpoint_update(request):
    """ADR 0076: a security administrator registers a model endpoint (or a new
    revision of one, by label). The runtime serves it once selected."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    task = 'manage'
    try:
        # ADR 0199: `model_key` is a named key id, `new` for a key typed in this
        # form, or empty for none. Without the field, the legacy check box applies.
        choice = request.POST.get('model_key')
        use_key = request.POST.get('use_key') == 'on' if choice is None else choice != ''
        if choice == 'new':
            choice = _endpoint_new_key(member, request)
        values = dict(kind=request.POST.get('kind', ''), base_url=request.POST.get('base_url', ''),
                      model=request.POST.get('model', ''), context_tokens=request.POST.get('context_tokens', ''),
                      max_output_tokens=request.POST.get('max_output_tokens', ''),
                      use_key=use_key, enabled=request.POST.get('enabled') == 'on', model_key=choice or None,
                      effort=request.POST.get('effort'),
                      # ADR 0289: 'on' or 'off'; a form without the field keeps the saved setting.
                      prompt_cache=None if request.POST.get('prompt_cache') is None
                      else request.POST.get('prompt_cache') == 'on',
                      # ADR 0289: '' for Default; a form without the field keeps the saved choice.
                      family=request.POST.get('family'),
                      reads_images=None if request.POST.get('reads_images') is None
                      else request.POST.get('reads_images') == 'on',
                      # ADR 0289: empty for the family's; a form without the field keeps the saved value.
                      round_limit=_turn_limit(request.POST.get('round_limit')),
                      run_seconds=_turn_limit(request.POST.get('run_seconds')),
                      sampling=_sampling(request.POST),
                      # ADR 0289: 'on' or 'off'; a form without the field keeps the saved setting.
                      strict_tool_rules=None if request.POST.get('strict_tool_rules') is None
                      else request.POST.get('strict_tool_rules') == 'on',
                      # ADR 0289: 'described' or 'matches'; a form without the field keeps the saved choice.
                      skill_list=request.POST.get('skill_list'),
                      # ADR 0290: empty for the platform default; a form without the field keeps the saved value.
                      compact_at=_turn_limit(request.POST.get('compact_at')),
                      # ADR 0289 section 8: 'on' or 'off'; a form without the field keeps the saved setting.
                      cache_warmup=None if request.POST.get('cache_warmup') is None
                      else request.POST.get('cache_warmup') == 'on',
                      # 'on' or 'off'; a form without the field keeps the saved setting.
                      check_ending=None if request.POST.get('check_ending') is None
                      else request.POST.get('check_ending') == 'on',
                      x_search=None if request.POST.get('x_search') is None
                      else request.POST.get('x_search') == 'on',
                      # Empty for no limit; a form without the field keeps the saved value.
                      correction_limit=_turn_limit(request.POST.get('correction_limit')))
        endpoint = request.POST.get('endpoint', '')
        previous = None
        if endpoint:
            previous = ModelEndpoint.objects.filter(
                pk=endpoint, organization=member.organization).select_related('key').first()
            if previous is None:
                raise Http404
        # An enabled save is tested with the exact proposed connection and key before
        # it is saved; a failed or unfinished Test saves nothing. A disabled save and a
        # display-name change make no provider request.
        probed, result = False, None
        if needs_test(previous, **values):
            target, probed = proposed_target(member, previous=previous, kind=values['kind'],
                                             base_url=values['base_url'], model=values['model'],
                                             use_key=values['use_key'], model_key=values['model_key'])
            result = validated_probe(member, target, replacing=previous is not None)
        if previous is not None:
            edit_test_result = (
                result if result is not None
                else carried_reachable_test(previous)
                if values['enabled'] and previous.kind == ModelEndpoint.Kind.OLLAMA and values['kind'] == ModelEndpoint.Kind.OLLAMA
                else None
            )
            record = revise_model_endpoint(member, previous,
                display_name=request.POST.get('label', previous.name), probed=probed,
                test_result=edit_test_result, **values)
        else:
            record = register_model_endpoint(
                member, label=request.POST.get('label', ''), probed=probed,
                probed_thinking=result.get('thinking') if isinstance(result, dict) else None, **values)
            if result is not None:
                record_test(member, record, result)
    except ValidationError as exc:
        task = 'add'
        request.session['settings_notice'] = '; '.join(exc.messages)
        # Only non-secret endpoint fields survive the redirect.
        request.session['model_endpoint_draft'] = {
            'organization': str(member.organization_id),
            'values': {name: request.POST.get(name, '')[:limit] for name, limit in (
                ('endpoint', 36), ('label', 64), ('kind', 16), ('base_url', 253),
                ('model', 512), ('context_tokens', 16), ('max_output_tokens', 16),
                ('use_key', 3), ('enabled', 3), ('auto_tune', 3), ('model_key', 36), ('new_key_name', 64), ('effort', 8),
                ('prompt_cache', 3), ('family', 32), ('reads_images', 3), ('round_limit', 4),
                ('run_seconds', 4), *((f'sampling_{name}', 8) for name in SAMPLING_FIELDS),
                ('strict_tool_rules', 3), ('skill_list', 16), ('compact_at', 3), ('cache_warmup', 3),
                ('check_ending', 3), ('x_search', 3), ('correction_limit', 3))},
            'error': '; '.join(exc.messages)}
        if '@' in request.session['model_endpoint_draft']['values']['base_url']:
            request.session['model_endpoint_draft']['values']['base_url'] = ''
    else:
        state = 'enabled' if record.enabled else 'disabled'
        from .model_endpoints import recorded_digest
        # The save's Test records an Ollama model's digest when the server reports one.
        note = (' Choose Test once before you select it.'
                if record.kind == ModelEndpoint.Kind.OLLAMA and not recorded_digest(record) else '')
        if endpoint and record.pk == previous.pk:
            note = ' Only the display name changed. The model connection and API key are unchanged.'
        elif endpoint:
            from .model_endpoints import selectable
            note += (' Agents that used it now use these settings.' if selectable(record)[0]
                     else ' Agents keep the previous settings until these can be chosen.')
        request.session['settings_notice'] = (
            f'Saved model {record.name}: {record.get_kind_display()}, '
            f'{record.model} at {record.base_url}, {state}.{note}')
        if (previous is None and record.enabled and request.POST.get('auto_tune') == 'on'
                and settings.MODEL_SELECTION_REGISTRY_SOCKET):
            from .model_endpoint_tuning import _tuning_unsupported, tune_and_apply_model_endpoint
            if not _tuning_unsupported(record):
                try:
                    tune_test, revised, applied, apply_error = tune_and_apply_model_endpoint(member, record=record)
                except ValidationError as exc:
                    request.session['settings_notice'] += f' Automatic tuning did not run: {"; ".join(exc.messages)}'
                else:
                    if tune_test.outcome != 'reachable':
                        request.session['settings_notice'] += ' Automatic tuning did not run because connectivity did not pass.'
                    else:
                        summary = (tune_test.generation.get('tuning') or {}).get('message') or ''
                        if applied:
                            noun = 'setting' if len(applied) == 1 else 'settings'
                            request.session['settings_notice'] += (
                                f' {summary} Applied {len(applied)} recommended {noun} (revision {revised.revision}).'
                            )
                        elif apply_error:
                            request.session['settings_notice'] += (
                                f' {summary} Could not apply recommendations automatically: {apply_error}'
                            )
                        elif summary:
                            request.session['settings_notice'] += f' {summary}'
    request.session['models_task'] = task
    request.session['settings_tab'] = 'models'
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_endpoint_enable(request, endpoint):
    """A revision that only flips the enabled flag of a current endpoint."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    record = ModelEndpoint.objects.filter(pk=endpoint, organization=member.organization).select_related('key').first()
    if record is None:
        raise Http404
    try:
        enabled, probed, result = request.POST.get('enabled') == 'on', False, None
        if enabled:
            # Enabling is tested with the key the new revision binds.
            target, probed = proposed_target(
                member, previous=record, kind=record.kind, base_url=record.base_url, model=record.model,
                use_key=record.key is not None, model_key=record.key.named_key_id if record.key is not None else None)
            result = validated_probe(member, target, replacing=True)
        record = set_enabled(member, record, enabled, probed=probed, test_result=result)
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    else:
        request.session['settings_notice'] = (
            f'Saved model {record.name}: '
            + ('enabled.' if record.enabled else 'disabled. If your company or a group uses it, choose another model.'))
    request.session['models_task'] = 'manage'
    request.session['settings_tab'] = 'models'
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_endpoint_remove(request, endpoint):
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    record = ModelEndpoint.objects.filter(pk=endpoint, organization=member.organization).first()
    if record is None:
        raise Http404
    try:
        remove_model_endpoint(member, record)
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    else:
        request.session['settings_notice'] = (
            f'Removed model {record.name}. History and API keys are kept. '
            'Choose another model for any company, group, agent or review setting that used it.')
    request.session['models_task'] = 'manage'
    request.session['settings_tab'] = 'models'
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_endpoint_test(request):
    """ADR 0076: check connectivity, then optionally send the fixed test
    prompt through the administrative service and record both results."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    record = ModelEndpoint.objects.filter(pk=request.POST.get('endpoint') or None,
                                          organization=member.organization).first()
    if record is None:
        raise Http404
    try:
        test = test_model_endpoint(member, record=record, generate=request.POST.get('prompt') == '1')
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    else:
        summary = describe_test(test)
        if request.POST.get('prompt') == '1':
            if test.outcome != 'reachable':
                summary = f'Connectivity failed. {summary} The prompt was not sent.'
            elif test.generation.get('status') == 'passed':
                summary = 'Connectivity passed. Test prompt passed. The model response is shown below.'
            else:
                summary = 'Connectivity passed. Test prompt did not pass. ' + test.generation.get('message', '')
        request.session['settings_notice'] = f'Test of {record.name}: {summary}'
    request.session['models_task'] = 'manage'
    request.session['settings_tab'] = 'models'
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_endpoint_tune(request):
    """ADR 0310: run bounded synthetic tuning probes and store ergonomic recommendations."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    record = ModelEndpoint.objects.filter(pk=request.POST.get('endpoint') or None,
                                          organization=member.organization).first()
    if record is None:
        raise Http404
    from .model_endpoint_tuning import tune_and_apply_model_endpoint, tune_model_endpoint
    auto_apply = request.POST.get('auto_apply') == '1'
    try:
        if auto_apply:
            test, revised, applied, apply_error = tune_and_apply_model_endpoint(member, record=record)
        else:
            test, revised, applied, apply_error = tune_model_endpoint(member, record=record), record, [], ''
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    else:
        if test.outcome != 'reachable':
            summary = f'Connectivity failed. {describe_test(test)} Tuning did not run.'
        else:
            summary = (test.generation.get('tuning') or {}).get('message') or test.generation.get('message', '')
            if applied:
                noun = 'setting' if len(applied) == 1 else 'settings'
                summary = f'{summary} Applied {len(applied)} recommended {noun} (revision {revised.revision}).'
            elif apply_error:
                summary = f'{summary} Could not apply recommendations automatically: {apply_error}'
        request.session['settings_notice'] = f'Tuning of {revised.name}: {summary}'
    request.session['models_task'] = 'manage'
    request.session['settings_tab'] = 'models'
    return redirect('home')


def _parse_tuned_changes(post):
    """Parse administrator-checked tuning recommendations from POST data."""
    from .model_endpoint_tuning import TUNABLE_FIELDS
    selected_fields = post.getlist('apply_fields')
    changes = {}
    for field in selected_fields:
        if field not in TUNABLE_FIELDS:
            raise ValidationError('Only ergonomic model settings may be applied from tuning.')
        raw = post.get(f'tune_{field}')
        if field in ('strict_tool_rules', 'check_ending', 'cache_warmup', 'reads_images'):
            if raw not in ('on', 'off', 'true', 'false'):
                raise ValidationError(f'Invalid value for {field}.')
            changes[field] = raw in ('on', 'true')
        elif field == 'max_output_tokens':
            cleaned = (raw or '').strip()
            if not cleaned or len(cleaned) > 10 or not cleaned.isascii() or not cleaned.isdigit():
                raise ValidationError('Invalid value for max_output_tokens.')
            changes[field] = int(cleaned)
        else:
            if raw is None:
                raise ValidationError(f'Missing value for {field}.')
            changes[field] = raw.strip()
    return changes


@never_cache
@require_POST
@login_required
def model_endpoint_tune_apply(request):
    """ADR 0310: apply administrator-confirmed ergonomic recommendations as a new immutable revision."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    record = ModelEndpoint.objects.filter(pk=request.POST.get('endpoint') or None,
                                          organization=member.organization).first()
    if record is None:
        raise Http404
    from .model_endpoint_tuning import apply_tuned_settings
    try:
        raw_revision = (request.POST.get('revision') or '').strip()
        if not raw_revision.isdigit():
            raise ValidationError('That model was changed since this page loaded. Reload and try again.')
        changes = _parse_tuned_changes(request.POST)
        revised = apply_tuned_settings(member, record, revision=int(raw_revision), changes=changes)
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    else:
        noun = 'setting' if len(changes) == 1 else 'settings'
        request.session['settings_notice'] = (
            f'Applied {len(changes)} tuned {noun} to {revised.name} (revision {revised.revision}).'
        )
    request.session['models_task'] = 'manage'
    request.session['settings_tab'] = 'models'
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_endpoint_discover(request):
    """List models offered by a candidate provider through the model-selection registry."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    from .model_endpoints import discover_provider_models
    try:
        result = discover_provider_models(
            member,
            kind=request.POST.get('kind', ''),
            base_url=request.POST.get('base_url', ''),
            model_key_id=request.POST.get('model_key', ''),
        )
    except ValidationError as exc:
        return JsonResponse({'outcome': 'error', 'models': [], 'message': '; '.join(exc.messages)}, status=400)
    return JsonResponse(result)


def _model_endpoint_rows(member):
    rows = endpoint_summaries(member.organization)
    for row in rows:
        row['test_text'] = describe_test(row['last_test'])
    return rows
