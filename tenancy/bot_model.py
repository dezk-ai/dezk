"""A member's model pick for each of their bots, among what their groups
allow (ADR 0083 amendment 2026-10-11, per bot).

The pick is a preference the control plane resolves when it publishes a
member's model settings; it never grants a model. The browser names a bot
and a key from the list this module offers, and the write rechecks the key
against the member's current groups. A bot identifier carries no authority:
a pick applies only to runs the member owns, so naming another member's bot
changes nothing for them. These are application guards in the control plane.
"""
import json
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from workspaces.errors import ProviderDenied

from .group_model_policy import bot_model, effective_group_model, model_choices, picked_rows
from .models import BotModelChoice, Membership, ModelEndpoint


def _bot(value):
    try:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
    except ValueError:
        raise ValidationError('Choose one of your agents.') from None
    return value


def _endpoint_models(organization, keys, records_by_key=None):
    """The model each `endpoint:` key names, in one query; a key
    that names no endpoint of this company is left out."""
    if records_by_key is not None:
        return {key: records_by_key[key].model for key in keys if key in records_by_key}
    ids = {}
    for key in keys:
        if key.startswith('endpoint:'):
            try:
                ids[UUID(key.removeprefix('endpoint:'))] = key
            except ValueError:
                continue
    if not ids:
        return {}
    return {ids[pk]: model for pk, model in ModelEndpoint.objects.filter(
        pk__in=list(ids), organization=organization).values_list('pk', 'model')}


def estimated_rates(own, model):
    """The rates a round on `model` is estimated at (``tenancy.company_prices.estimated``), with the company's own
    rates in `own` ({model: rates}, ``tenancy.company_prices.prices``); None for a model with no rates (not metered)."""
    from .company_prices import estimated
    return estimated(own, model)


def company_tiers(organization, own, enabled_records=None):
    """{model name: cost tier} across the company's enabled registered
    models, each at the rate the company pays with its own prices `own`."""
    from workspaces.model_prices import cost_tiers
    if enabled_records is None:
        from .revisions import newest
        names = set(newest(organization.model_endpoints, 'label').filter(removed=False, enabled=True).values_list('model', flat=True))
    else:
        names = {record.model for record in enabled_records}
    return cost_tiers({name: estimated_rates(own, name) for name in names})


def snapshot(member, bot):
    """What the bot's picker shows: the choices with their estimated rates,
    the default, and what the bot uses now."""
    # docs/editions.md: an extension adds the entries of its own model features at their places
    # (tenancy.bootstrap_view.extended); the open edition has none.
    from .bootstrap_view import extended
    from .revisions import newest
    empty = {'bot': bot, 'choices': [], 'current': '', 'current_label': '', 'current_model': '',
             'current_registration_label': '', 'default': '', 'choice': '', 'choice_dropped': False,
             'effort': '', 'efforts': [], 'effort_default': '', 'effort_dropped': False,
             'job_choice': '', 'job_choice_dropped': False}
    try:
        effective = effective_group_model(member)
    except ProviderDenied:
        return extended('bot_model', empty, {'organization': member.organization})
    if not effective['available']:
        return extended('bot_model', empty, {'organization': member.organization})
    available = model_choices(member.organization)
    labels = {choice['key']: choice['label'] for choice in available}
    names = {choice['key']: choice.get('name', choice['label']) for choice in available}
    registration_labels = {choice['key']: choice.get('registration_label', '') for choice in available}
    from .company_prices import prices
    own = prices(member.organization)
    # Single read of (model_key, effort, job_model_key) and shared enabled ModelEndpoint rows across tiers, efforts, and models.
    saved = BotModelChoice.objects.filter(membership=member, bot=bot).values_list('model_key', 'effort', 'job_model_key').first()
    picked = bot_model(member, bot, effective, stored=(saved[0] if saved else None))
    current, job_choice = picked['key'] or '', saved[2] if saved else ''
    enabled_records = list(newest(member.organization.model_endpoints, 'label').filter(removed=False, enabled=True))
    by_key = {f'endpoint:{record.pk}': record for record in enabled_records}
    missing_ids = []
    for key in [*effective['choosable'], current]:
        if key.startswith('endpoint:') and key not in by_key:
            try:
                missing_ids.append(UUID(key.removeprefix('endpoint:')))
            except ValueError:
                continue
    if missing_ids:
        for record in ModelEndpoint.objects.filter(pk__in=missing_ids, organization=member.organization):
            by_key[f'endpoint:{record.pk}'] = record
    tiers = company_tiers(member.organization, own, enabled_records)
    models = _endpoint_models(member.organization, [*effective['choosable'], current], by_key)
    def model_id(key):
        return models.get(key, '')

    # Whether a member can choose an effort on each model, so the list shows it before a trial.
    from .model_endpoints import endpoint_lifecycles
    lifecycles = endpoint_lifecycles(member.organization, list(by_key.values()))
    efforts = _effort_counts(member.organization, effective['choosable'], by_key)
    choices = []
    for key in effective['choosable']:
        rates = estimated_rates(own, models.get(key, ''))
        record = by_key.get(key)
        lc = (lifecycles.get(str(record.pk)) if record is not None else None) or {}
        entry = {'key': key, 'label': labels.get(key, key), 'name': names.get(key, labels.get(key, key)), 'model': model_id(key),
                 'registration_label': registration_labels.get(key, ''),
                 'rates': None if rates is None else {'input': rates['input'], 'output': rates['output']},
                 'tier': tiers.get(models.get(key, ''), ''),
                 'effort': efforts.get(key, 0) > 1}
        if lc:
            entry['lifecycle'] = lc['lifecycle']
            if lc['retires_on']:
                entry['retires_on'] = lc['retires_on']
            if lc['replacement']:
                entry['replacement'] = lc['replacement']
            if lc['replacement_label']:
                entry['replacement_label'] = lc['replacement_label']
        choices.append(entry)
    choices.sort(key=lambda item: (item['name'].casefold(), item['label'].casefold(), item['key']))
    # The owner (2026-10-19): the composer line names the model even without a choice.
    # The owner (2026-10-20): it shows the model's display name, not its model id.
    label = names.get(current) or models.get(current) or current
    # ADR 0200: with no company model, the composer says so in plain words.
    from .model_selection import no_model_text
    current_record = by_key.get(current)
    current_lc = (lifecycles.get(str(current_record.pk)) if current_record is not None else None) or {}
    current_registration_label = (
        registration_labels.get(current)
        or (current_record.label if current_record is not None else '')
    )
    if current_record is not None and not current_record.enabled:
        current_record = None
    payload = {
        'bot': bot, 'choices': choices, 'current': picked['key'] or '', 'current_label': label,
        'current_registration_label': current_registration_label,
        'current_model': model_id(current), 'current_tier': tiers.get(models.get(current, ''), ''),
        **({'current_lifecycle': current_lc['lifecycle']} if current_lc else {}),
        **({'current_retires_on': current_lc['retires_on']} if current_lc.get('retires_on') else {}),
        **({'current_replacement': current_lc['replacement']} if current_lc.get('replacement') else {}),
        **({'current_replacement_label': current_lc['replacement_label']} if current_lc.get('replacement_label') else {}),
        'default': effective['key'] or '', 'no_model': '' if current else no_model_text(),
        'choice': picked['choice'], 'choice_dropped': picked['choice_dropped'],
        # ADR 0316: the model of the agent's background jobs, or '' for the agent's own model.
        'job_choice': job_choice if job_choice in effective['choosable'] else '',
        'job_choice_dropped': bool(job_choice) and job_choice not in effective['choosable'],
        **_effort(member, bot, current, record=current_record, stored_effort=(saved[1] if saved else '') or '')}
    return extended('bot_model', payload, {'organization': member.organization, 'payload': payload,
                                           'records': by_key, 'own_prices': own})


def _record(organization, key):
    """The endpoint revision an `endpoint:` key names, or None."""
    try:
        pk = UUID(key.removeprefix('endpoint:')) if key.startswith('endpoint:') else None
    except ValueError:
        pk = None
    return ModelEndpoint.objects.filter(pk=pk, organization=organization, enabled=True).first() if pk else None


def _effort_counts(organization, keys, records_by_key=None):
    """The number of effort levels of each `endpoint:` key, from one read of the endpoints."""
    from .model_endpoints import effort_choices
    if records_by_key is not None:
        return {key: len(effort_choices(records_by_key[key]))
                for key in keys if key in records_by_key and records_by_key[key].enabled}
    ids = {}
    for key in keys:
        try:
            ids[UUID(key.removeprefix('endpoint:'))] = key
        except (AttributeError, ValueError):
            continue
    records = ModelEndpoint.objects.filter(pk__in=ids, organization=organization, enabled=True) if ids else ()
    return {ids[record.pk]: len(effort_choices(record)) for record in records}


_EFFORT_UNSET = object()


def _effort(member, bot, key, *, record=_EFFORT_UNSET, stored_effort=_EFFORT_UNSET):
    """The bot's own effort, the levels its current model accepts, and the
    model's own setting. A saved level the model does not accept is reported as dropped."""
    from .model_endpoints import default_effort, effort_choices
    resolved = _record(member.organization, key) if record is _EFFORT_UNSET else record
    levels = list(effort_choices(resolved)) if resolved is not None else []
    stored = (BotModelChoice.objects.filter(membership=member, bot=bot).values_list('effort', flat=True).first() or '') if stored_effort is _EFFORT_UNSET else stored_effort
    return {'effort': stored if stored in levels else '', 'efforts': levels,
            'effort_default': default_effort(resolved) if resolved is not None else '',
            'effort_dropped': bool(stored) and stored not in levels}


@transaction.atomic
def choose(member, bot, key, *, field='model_key'):
    """Store the member's pick for `bot`, or '' for the default. A key outside
    the member's current choices is refused; nothing is trusted from the client.
    With the field `job_model_key`, the pick is for the bot's background jobs, and '' is the bot's own model."""
    if not isinstance(member, Membership) or member.status != Membership.Status.ACTIVE:
        raise ValidationError('Choosing a model requires an active membership.')
    bot = _bot(bot)
    if not isinstance(key, str) or len(key) > 256:
        raise ValidationError('Choose one of the listed models.')
    member = Membership.objects.select_for_update().get(pk=member.pk)
    if key:
        try:
            effective = effective_group_model(member)
        except ProviderDenied:
            raise ValidationError('Model choice is unavailable.') from None
        if key not in effective.get('choosable', []):
            raise ValidationError('Choose one of the listed models.')
    row = BotModelChoice.objects.filter(membership=member, bot=bot).first()
    if key:
        target = _record(member.organization, key)
        if target is not None:
            from .model_endpoints import endpoint_lifecycles
            lc = (endpoint_lifecycles(member.organization, [target]).get(str(target.pk)) or {})
            state = lc.get('lifecycle', 'active')
            current_saved = getattr(row, field) if row is not None else ''
            if state == 'retired':
                raise ValidationError('This model is retired. Choose another model.')
            if state in ('legacy', 'retiring') and key != current_saved:
                if state == 'retiring':
                    date_note = f" on {lc['retires_on']}" if lc.get('retires_on') else ''
                    raise ValidationError(f'This model is retiring{date_note} and cannot be selected for new use.')
                raise ValidationError('This model is legacy and cannot be selected for new use.')
        _make_room(member, row)
    if row is None:
        if not key:
            return None
        return BotModelChoice.objects.create(organization=member.organization, membership=member, bot=bot, **{field: key})
    if getattr(row, field) == key:
        return row
    setattr(row, field, key)
    row.revision += 1
    row.save()
    return row


def _make_room(member, row):
    """A new pick past MAX_BOT_PICKS returns the least recently changed picks to the default.
    The published settings carry only the newest picks, so an older one already had no effect
    there. A deleted agent leaves its pick behind when its deletion did not clear it; such
    picks once filled every place and refused every new choice."""
    if row is not None and (row.model_key or row.effort or row.job_model_key):
        return
    from workspaces.node_model_registry import MAX_BOT_PICKS
    picked = picked_rows(BotModelChoice.objects.filter(membership=member)).order_by('-updated_at', '-pk')
    for old in picked[MAX_BOT_PICKS - 1:]:
        old.model_key, old.effort, old.job_model_key, old.revision = '', '', '', old.revision + 1
        old.save()


@transaction.atomic
def forget(member, bot):
    """An agent's deletion clears its pick and its effort, so the pick holds no place, and takes the
    agent out of its rooms (owner 2026-11-11), so a room no longer offers or asks it."""
    if not isinstance(member, Membership) or member.status != Membership.Status.ACTIVE:
        raise ValidationError('Choosing a model requires an active membership.')
    bot = _bot(bot)
    row = BotModelChoice.objects.select_for_update().filter(membership=member, bot=bot).first()
    if row is not None and (row.model_key or row.effort or row.job_model_key):
        row.model_key, row.effort, row.job_model_key, row.revision = '', '', '', row.revision + 1
        row.save()
    from .rooms import remove_deleted_bot
    remove_deleted_bot(member, bot)


@transaction.atomic
def choose_effort(member, bot, effort):
    """Store the bot's own effort, or '' for its model's setting. Any member may choose
    any level that the bot's current model accepts."""
    if not isinstance(member, Membership) or member.status != Membership.Status.ACTIVE:
        raise ValidationError('Choosing an effort requires an active membership.')
    bot = _bot(bot)
    if not isinstance(effort, str) or len(effort) > 8:
        raise ValidationError('Choose one of the listed effort levels.')
    member = Membership.objects.select_for_update().get(pk=member.pk)
    if effort:
        try:
            key = bot_model(member, bot)['key'] or ''
        except ProviderDenied:
            raise ValidationError('Effort choice is unavailable.') from None
        from .model_endpoints import effort_choices
        record = _record(member.organization, key)
        if record is None or effort not in effort_choices(record):
            raise ValidationError('Choose one of the listed effort levels.')
    row = BotModelChoice.objects.filter(membership=member, bot=bot).first()
    if effort:
        _make_room(member, row)
    if row is None:
        if not effort:
            return None
        return BotModelChoice.objects.create(organization=member.organization, membership=member, bot=bot, effort=effort)
    if row.effort == effort:
        return row
    row.effort, row.revision = effort, row.revision + 1
    row.save()
    return row


@never_cache
@require_http_methods(['GET', 'POST'])
def model_api(request):
    """GET ?bot= the bot's picker; POST {"bot": id, "model": key or ""} {"bot": id, "effort": level or ""}
    or {"bot": id, "job_model": key or ""} to pick or reset, or {"bot": id, "forget": true} when the agent is deleted."""
    from .views import selected
    member = selected(request) if request.user.is_authenticated else None
    if member is None or member.status != Membership.Status.ACTIVE:
        raise Http404
    if request.method == 'POST':
        try:
            value = json.loads(request.body or b'{}')
        except ValueError:
            value = None
        if type(value) is not dict or set(value) not in ({'bot', 'model'}, {'bot', 'effort'}, {'bot', 'job_model'}, {'bot', 'forget'}) or (
                'forget' in value and value['forget'] is not True):
            return JsonResponse({'error': 'Invalid model choice.'}, status=400)
        try:
            if 'forget' in value:
                forget(member, value['bot'])
            elif 'effort' in value:
                choose_effort(member, value['bot'], value['effort'])
            elif 'job_model' in value:
                choose(member, value['bot'], value['job_model'], field='job_model_key')
            else:
                choose(member, value['bot'], value['model'])
        except ValidationError as exc:
            return JsonResponse({'error': ' '.join(exc.messages)}, status=409)
        bot = value['bot']
    else:
        try:
            bot = _bot(request.GET.get('bot'))
        except ValidationError:
            return JsonResponse({'error': 'Name one of your agents.'}, status=400)
    return JsonResponse(snapshot(member, bot))
