"""A company's host-relayed web search entry (ADR 0080 amendment 2026-10-24).

The Connectors page saves the entry (on or off, who can use it, the daily
limit) and the provider key. The key goes first to the custody of the search
provider keys; this module records only its handle, then retires the previous
version, as model keys do (ADR 0070, ADR 0199). The key exists in this process
only on its way to custody and is never stored or returned.

`offered` is the one rule the runtime registry serves: the Security control is
on, the network mode is not `none`, the entry is on with a current key, and
the subject is an active member in the audience. These are application guards;
custody and the connector service deny on their own.

SearXNG (ADR 0080 amendment 2026-11-12) is the install's operator instance.
It has no key: it is offered only when the install has an instance, and its test
searches the instance without custody.
"""
import base64
import logging

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from workspaces.service_rpc import rpc
from workspaces.errors import ProviderDenied
from .catalog_access import require_catalog_administrator
from .models import Membership, Organization, WebSearchKey, WebSearchSetting

PROVIDER_LABELS = dict(WebSearchSetting.Provider.choices)
MIN_KEY_BYTES, MAX_KEY_BYTES = 8, 512
# The Brave sentence stays byte-for-byte with the 2026-10-24 card.
NOTICE_NAMES = {'brave': 'Brave', 'tavily': 'Tavily', 'exa': 'Exa', 'perplexity': 'Perplexity',
                'parallel': 'Parallel', 'dezk': 'Dezk Managed AI'}
KEYLESS = frozenset({WebSearchSetting.Provider.SEARXNG})
SETUP = {
    'brave': 'Create a Brave Search API key in the Brave Search API dashboard. Paste that key here.',
    'tavily': ('Create a Tavily API key at https://app.tavily.com/home. Paste that key here. '
               'Keyless Tavily access is not used.'),
    'exa': ('Create an Exa API key at https://dashboard.exa.ai/api-keys. Paste that key here. '
            'Keyless Exa access is not used.'),
    'perplexity': ('Create a Perplexity API key at https://www.perplexity.ai/account/api. Paste that key here. '
                   'Agents get search results only.'),
    'parallel': ('Create a Parallel API key at https://platform.parallel.ai. Paste that key here. '
                 'Keyless Parallel access is not used.'),
    'dezk': 'Use your Dezk Managed AI API key ({source}). Paste that key here, or connect once in Admin › Models.',
    'searxng': 'Your operator runs this SearXNG instance for the install. It needs no key.',
}


def setup_help(provider):
    """The setup sentence of one provider. Only the console of this install's gateway gives a key that works."""
    from .managed_ai_connect import portal_url
    if provider != WebSearchSetting.Provider.DEZK:
        return SETUP[provider]
    console = portal_url()
    return SETUP[provider].format(
        source=f'get one at {console}' if console else 'ask the operator of your gateway for one')


SEARXNG_UNAVAILABLE = 'This install has no SearXNG instance. An operator sets one for the install.'

# Qualified names are WebSearchSetting.Provider. Every other Hermes backend stays here.
UNAVAILABLE = (
    ('firecrawl', 'Firecrawl', 'Dezk does not offer this provider.'),
    ('keenable', 'Keenable', 'Dezk does not offer this provider.'),
    ('ddgs', 'DuckDuckGo', 'Dezk does not offer this provider.'),
    ('xai', 'xAI', 'Dezk does not offer the search of this model provider.'),
    ('openai-native', 'OpenAI', 'Dezk does not offer the search of this model provider.'),
)


# Exa's terms give it a licence to the queries and the results it returns.
# Parallel Customer Terms section 4(b) let it train its models on inputs and outputs.
TERMS = {
    'exa': " Exa's terms let it use the queries to improve its services.",
    'parallel': (" Parallel's terms let it use the queries and the results to train its models. A query can contain "
                 "words from mail and files that agents read. If your agents read such data, choose another provider."),
}


def notice_for(provider):
    """The notice of the Connectors page: where a query goes, and where this edition keeps it
    (``search.kept`` of tenancy.edition_text)."""
    from .edition_text import text
    kept = text('search.kept')
    if provider == WebSearchSetting.Provider.SEARXNG:
        return ("Web search sends each query to this install's SearXNG instance. The instance sends it on to the "
                "public search engines that the operator chose, and the operator is responsible for their terms. "
                + kept)
    terms = TERMS.get(provider, '')
    return f"Web search sends each query to {NOTICE_NAMES[provider]}.{terms} " + kept



def available():
    """Whether this deployment runs web search: its setting turns it on."""
    return bool(settings.WEB_SEARCH_ENABLED)


def instance_configured():
    """Whether the install has an operator SearXNG instance."""
    return bool(getattr(settings, 'WEB_SEARCH_SEARXNG_ORIGIN', ''))


def _offered_provider(provider):
    return provider not in KEYLESS or instance_configured()


def _administrator(member):
    require_catalog_administrator(member, 'Web search settings require a Company administrator.')


def key_binding(record):
    return {"class": "search-provider-key", "owner": {"tenant": str(record.organization_id)},
            "provider": record.provider, "key_id": str(record.key_id), "key_version": record.key_version}


logger = logging.getLogger(__name__)


def custody(operation):
    if not settings.WEB_SEARCH_CUSTODY_SOCKET:
        from .edition_text import text
        raise ProviderDenied(text('search.key_storage'))
    return rpc(settings.WEB_SEARCH_CUSTODY_SOCKET, operation)


def selected_provider(organization_id):
    """The company's saved provider, or Brave when the company has no entry."""
    row = entry(organization_id)
    return WebSearchSetting.Provider.BRAVE if row is None else row.provider


def current_key(organization_id, provider=WebSearchSetting.Provider.BRAVE):
    """The newest active key version, or None. A retiring version is never current."""
    return (WebSearchKey.objects.filter(organization_id=organization_id, provider=provider,
                                        state=WebSearchKey.State.ACTIVE)
            .order_by("-key_version").first())


def entry(organization_id):
    return WebSearchSetting.objects.filter(organization_id=organization_id).first()


def checked_key(secret):
    """The pasted key, or a ValidationError that names no part of it."""
    secret = secret.strip() if isinstance(secret, str) else ""
    if not MIN_KEY_BYTES <= len(secret) <= MAX_KEY_BYTES or any(ord(c) < 33 or ord(c) > 126 for c in secret):
        raise ValidationError(f"Enter the API key of {MIN_KEY_BYTES}–{MAX_KEY_BYTES} printable characters "
                              "without spaces. Nothing was stored.")
    return secret


def checked_cap(value):
    if type(value) is str and value.strip().isdigit():
        value = int(value.strip())
    if type(value) is not int or not 1 <= value <= WebSearchSetting.DAILY_CAP_MAX:
        raise ValidationError(f"The daily limit must be a whole number from 1 to {WebSearchSetting.DAILY_CAP_MAX}.")
    return value


def _fresh_administrator(member):
    current = Membership.objects.filter(pk=member.pk, organization_id=member.organization_id).first()
    _administrator(current)
    return current


def _values(member, enabled, audience, daily_cap, provider):
    _fresh_administrator(member)
    if type(enabled) is not bool:
        raise ValidationError('Choose on or off.')
    row = entry(member.organization_id)
    provider = provider or (row.provider if row else WebSearchSetting.Provider.BRAVE)
    if provider not in WebSearchSetting.Provider.values or not _offered_provider(provider):
        raise ValidationError('Choose an available web search provider.')
    audience = (row.audience if row else WebSearchSetting.EVERYONE) if audience is None else audience
    daily_cap = (row.daily_cap if row else WebSearchSetting.DAILY_CAP_DEFAULT) if daily_cap is None else checked_cap(daily_cap)
    if audience != WebSearchSetting.EVERYONE:
        from .teams import audience_team_ids
        audience = audience_team_ids(member.organization_id, audience,
            carried=row.audience if row is not None and isinstance(row.audience, list) else ())
    return dict(enabled=enabled, audience=audience, daily_cap=daily_cap, provider=str(provider))


def _snapshot(tenant, provider):
    row = entry(tenant)
    setting = None if row is None else (row.provider, row.enabled, row.audience, row.daily_cap, row.updated_at)
    key = current_key(tenant, provider)
    active = None if key is None else (key.pk, key.handle, key.key_version)
    latest = max(WebSearchKey.objects.filter(organization_id=tenant, provider=provider)
                 .values_list('key_version', flat=True), default=0)
    return setting, active, latest


def _invalidate_candidates(tenant, member):
    values = list(WebSearchKey.objects.filter(organization_id=tenant,
        state=WebSearchKey.State.RETIRING, retired_by__isnull=True))
    for key in values:
        key.retired_by = member
        key.save(update_fields=['retired_by'])
    return values


def _save_row(member, values):
    row = entry(member.organization_id) or WebSearchSetting(organization_id=member.organization_id)
    for name, value in values.items():
        setattr(row, name, value)
    row.updated_by = member
    row.save()
    return row


def _candidate(record, member):
    from datetime import timedelta
    return (record.state == WebSearchKey.State.RETIRING and record.retired_by_id is None
        and record.registered_by_id == member.pk
        and record.created_at > timezone.now() - timedelta(seconds=RESERVATION_SECONDS)
        and _snapshot(member.organization_id, record.provider)[2] == record.key_version)


def key_test_entry(request):
    """Trusted registry/authority metadata only; never resolve a credential."""
    from workspaces.web_search_contract import key_test_request_checked
    request = key_test_request_checked(request)
    member = Membership.objects.filter(pk=request['member'],
        organization_id=request['owner']['tenant']).first()
    if member is None:
        return None
    try:
        _administrator(member)
    except ValidationError:
        return None
    if not _control_on(member.organization_id) or not _network_open(member.organization):
        return None
    row = entry(member.organization_id)
    daily_cap = max(row.daily_cap if row else WebSearchSetting.DAILY_CAP_DEFAULT, request['daily_cap'] or 0)
    if request['provider'] in KEYLESS:
        if not instance_configured():
            return None
        return {'provider': request['provider'], 'handle': None, 'key_id': None, 'key_version': None,
                'daily_cap': daily_cap}
    record = WebSearchKey.objects.filter(organization_id=member.organization_id,
        provider=request['provider'], handle=request['handle'], key_id=request['key_id'],
        key_version=request['key_version']).first()
    if record is None:
        return None
    if request['mode'] == 'candidate':
        if not _candidate(record, member):
            return None
    else:
        active = current_key(member.organization_id, record.provider)
        if active is None or active.pk != record.pk:
            return None
    return {'provider': record.provider, 'handle': str(record.handle), 'key_id': str(record.key_id),
        'key_version': record.key_version, 'daily_cap': daily_cap}


def key_test_authorized(binding, handle, member, request):
    record = WebSearchKey.objects.filter(organization_id=binding['owner']['tenant'],
        handle=handle, key_id=binding['key_id'], key_version=binding['key_version'],
        provider=binding['provider']).first()
    if record is None:
        return False
    mode = 'saved' if record.state == WebSearchKey.State.ACTIVE else 'candidate'
    return key_test_entry({'action': 'test', 'request': request,
        'owner': {'tenant': binding['owner']['tenant'], 'subject': member}, 'member': member,
        'provider': binding['provider'], 'handle': handle, 'key_id': binding['key_id'],
        'key_version': binding['key_version'], 'mode': mode, 'daily_cap': None, 'read_page': False}) is not None


def _key_test(member, record, mode, daily_cap=None, read_page=False, provider=None):
    """The service's closed key test reply. `read_page` also reads the first result page.
    A keyless provider has no record: its test names no key."""
    from uuid import uuid4
    from workspaces.web_search_contract import ERRORS, key_test_result_checked
    if not settings.WEB_SEARCH_SERVICE_SOCKET or settings.WEB_SEARCH_SERVICE_UID is None:
        raise ProviderDenied('Web search key validation is unavailable.')
    result = rpc(settings.WEB_SEARCH_SERVICE_SOCKET, {'action': 'test', 'request': str(uuid4()),
        'owner': {'tenant': str(member.organization_id), 'subject': str(member.pk)},
        'member': str(member.pk), 'provider': str(provider or record.provider),
        'handle': None if record is None else str(record.handle),
        'key_id': None if record is None else str(record.key_id),
        'key_version': None if record is None else record.key_version, 'mode': mode,
        'daily_cap': daily_cap, 'read_page': read_page},
        expected_uid=settings.WEB_SEARCH_SERVICE_UID, wait=40)
    try:
        result = key_test_result_checked(result)
    except ProviderDenied:
        raise ProviderDenied('Web search key validation is unavailable.') from None
    if result['outcome'] not in ('read', 'empty'):
        if result['outcome'] == 'credential-expired' and record is None:
            raise ValidationError('The SearXNG instance refused the search. Ask your operator to check it.')
        if (result['outcome'] == 'credential-expired' and mode == 'saved'
                and record.provider == WebSearchSetting.Provider.DEZK):
            # Search keeps its own copy of the gateway key, so a new Models key does not repair this one.
            from .managed_ai_connect import console_connects
            raise ValidationError('Dezk Managed AI refused the saved key, or your credits are used up. '
                'To get a new key, open Dezk Managed AI in Models, select "Use for Web search", '
                + ('then select "Reconnect with console.dezk.ai".' if console_connects() else
                   'then paste a key that the operator of your gateway gave you.'))
        if result['outcome'] == 'credential-expired':
            raise ValidationError('The provider refused the key or its Search API plan. Check both and try again.')
        raise ValidationError(ERRORS[result['outcome']])
    return result


def test_saved_key(member, provider=None, *, enabled):
    values = _values(member, enabled, None, None, provider)
    if not enabled:
        raise ValidationError('Select On before testing a web search key.')
    if values['provider'] in KEYLESS:
        return _key_test(member, None, 'saved', provider=values['provider'])
    record = current_key(member.organization_id, values['provider'])
    if record is None:
        raise ValidationError('Add an API key for this provider before testing it.')
    return _key_test(member, record, 'saved', read_page=True)


def save_settings(member, *, enabled, audience, daily_cap, provider=None):
    daily_cap = checked_cap(daily_cap)
    values = _values(member, enabled, audience, daily_cap, provider)
    with transaction.atomic():
        Organization.objects.select_for_update().get(pk=member.organization_id)
        member = _fresh_administrator(member)
        values = _values(member, **values)
        snapshot = _snapshot(member.organization_id, values['provider'])
        if not enabled:
            pending = _invalidate_candidates(member.organization_id, member)
            row = _save_row(member, values)
        elif values['provider'] in KEYLESS:
            record = None
        else:
            record = current_key(member.organization_id, values['provider'])
            if record is None:
                raise ValidationError('Add an API key for this provider before you turn web search on.')
    if not enabled:
        for candidate in pending:
            _retire(candidate, member)
        return row
    _key_test(member, record, 'saved', values['daily_cap'], provider=values['provider'])
    with transaction.atomic():
        Organization.objects.select_for_update().get(pk=member.organization_id)
        member = _fresh_administrator(member)
        if _snapshot(member.organization_id, values['provider']) != snapshot:
            raise ValidationError('Web search changed during validation. Review the current settings and try again.')
        values = _values(member, **values)
        if not _control_on(member.organization_id) or not _network_open(member.organization):
            raise ValidationError('Web search policy changed during validation. Nothing was changed.')
        return _save_row(member, values)


@sensitive_variables('secret')
def register_key(member, secret, provider=None, *, enabled=True, audience=None, daily_cap=None, only_first=False):
    """Store, test and turn on a key. With ``only_first`` the company must have no web search setting yet, so an automatic
    setup never changes what an administrator saved, also not at the same moment."""
    try:
        values = _values(member, enabled, audience, daily_cap, provider)
        if not enabled:
            raise ValidationError('Select On before adding a web search key. Nothing was stored.')
        if values['provider'] in KEYLESS:
            raise ValidationError('SearXNG needs no key. Nothing was stored.')
        secret = checked_key(secret)
        retire_pending(member)
        try:
            with transaction.atomic():
                Organization.objects.select_for_update().get(pk=member.organization_id)
                member = _fresh_administrator(member)
                values = _values(member, **values)
                snapshot = _snapshot(member.organization_id, values['provider'])
                if only_first and snapshot[0] is not None:
                    raise ValidationError('Your company already has a web search setting. Nothing was stored.')
                record = WebSearchKey.objects.create(organization_id=member.organization_id, provider=values['provider'],
                    key_version=snapshot[2] + 1, registered_by=member, state=WebSearchKey.State.RETIRING)
        except IntegrityError as error:
            raise ValidationError('Another key change is in progress. Try again.') from error
        try:
            custody({'action': 'create', 'handle': str(record.handle), 'binding': key_binding(record),
                'secret': base64.b64encode(secret.encode('ascii')).decode('ascii')})
        except BaseException as error:
            if isinstance(error, ProviderDenied) and not _reached_custody(error):
                record.state, record.retired_by, record.retired_at = WebSearchKey.State.RETIRED, member, timezone.now()
                record.save(update_fields=['state', 'retired_by', 'retired_at'])
            else:
                _retire(record, member)
            raise
    finally:
        del secret
    try:
        _key_test(member, record, 'candidate', values['daily_cap'])
        with transaction.atomic():
            Organization.objects.select_for_update().get(pk=member.organization_id)
            member = _fresh_administrator(member)
            record.refresh_from_db()
            fresh = _snapshot(member.organization_id, record.provider)
            if fresh[:2] != snapshot[:2] or not _candidate(record, member):
                raise ValidationError('Web search changed during validation. Review the current settings and try again.')
            values = _values(member, **values)
            if not _control_on(member.organization_id) or not _network_open(member.organization):
                raise ValidationError('Web search policy changed during validation. Nothing was changed.')
            prior = list(WebSearchKey.objects.filter(organization_id=member.organization_id,
                provider=record.provider, state=WebSearchKey.State.ACTIVE))
            record.state = WebSearchKey.State.ACTIVE
            record.save(update_fields=['state'])
            for old in prior:
                old.state, old.retired_by = WebSearchKey.State.RETIRING, member
                old.save(update_fields=['state', 'retired_by'])
            _save_row(member, values)
    except (ValidationError, ProviderDenied, OSError):
        _retire(record, member)
        raise
    retired = True
    for old in prior:
        retired = _retire(old, member) and retired
    return record, retired


def remove_key(member, provider=None):
    values = _values(member, False, None, None, provider)
    retire_pending(member)
    with transaction.atomic():
        Organization.objects.select_for_update().get(pk=member.organization_id)
        member = _fresh_administrator(member)
        current = list(WebSearchKey.objects.filter(organization_id=member.organization_id,
            provider=values['provider'], state=WebSearchKey.State.ACTIVE))
        if not current:
            raise ValidationError('There is no key to remove.')
        pending = _invalidate_candidates(member.organization_id, member)
        row = entry(member.organization_id)
        if row is not None:
            row.updated_by = member
            if row.provider == values['provider']:
                row.enabled = False
            row.save()
        for record in current:
            record.state, record.retired_by = WebSearchKey.State.RETIRING, member
            record.save(update_fields=['state', 'retired_by'])
    retired = True
    for record in current + pending:
        retired = _retire(record, member) and retired
    return retired


# A reserved version whose create never finished (a stopped process) is
# retired after this long; a create in flight is never retired under it.
RESERVATION_SECONDS = 600
# Unconfirmed retires are tried this many times; after that the RETIRING row
# (never current, so never resolved) is left for an operator.
RETIRE_ATTEMPTS = 5


def _reached_custody(exc):
    """Whether a failed custody call may have reached custody. No socket, a
    refused connection, and rpc's argument checks fail before the send."""
    return (bool(settings.WEB_SEARCH_CUSTODY_SOCKET) and isinstance(exc, ProviderDenied)
            and getattr(exc, 'rpc_phase', None) not in (None, 'connect')) or isinstance(exc, OSError)


def retire_pending(member):
    """Retry every retire custody did not confirm, and every reservation whose create never finished."""
    from datetime import timedelta
    from django.db.models import Q
    stale = timezone.now() - timedelta(seconds=RESERVATION_SECONDS)
    for record in (WebSearchKey.objects.select_related('retired_by', 'registered_by')
                   .filter(organization_id=member.organization_id, state=WebSearchKey.State.RETIRING,
                           retire_attempts__lt=RETIRE_ATTEMPTS)
                   .filter(Q(retired_by__isnull=False) | Q(created_at__lt=stale))):
        # A stale reservation names the administrator who registered it.
        _retire(record, record.retired_by or record.registered_by)


def _retire(record, member):
    """Mark the version RETIRING (never current), then retire it in custody.

    Returns True only when custody confirms. Any failure (custody's host RPC
    reports every failure as ProviderDenied) keeps the row RETIRING for
    retire_pending. A RETIRING version is never current, so the registry never
    names it and custody's authority never releases it."""
    if (record.state, record.retired_by_id) != (WebSearchKey.State.RETIRING, member.pk):
        record.state, record.retired_by = WebSearchKey.State.RETIRING, member
        record.save(update_fields=["state", "retired_by"])
    try:
        custody({"action": "retire", "handle": str(record.handle), "binding": key_binding(record)})
    except (ProviderDenied, OSError) as exc:
        # Only an attempt that reached custody counts toward the bound, so an
        # outage never ends the retries of a key that custody still holds.
        if _reached_custody(exc):
            WebSearchKey.objects.filter(pk=record.pk).update(retire_attempts=F("retire_attempts") + 1)
            if record.retire_attempts + 1 >= RETIRE_ATTEMPTS:
                logger.warning("web search key %s: the key store did not confirm its retire after %d attempts; "
                               "it stays retiring and is never resolved", record.pk, RETIRE_ATTEMPTS)
        return False
    record.state, record.retired_at = WebSearchKey.State.RETIRED, timezone.now()
    record.save(update_fields=["state", "retired_at"])
    return True


def _control_on(organization_id):
    from .company_controls import settings_for
    try:
        return settings_for(organization_id).get("web_search") is True
    except ValueError:
        return False


def _network_open(organization):
    from .hostname_policy import current_hostname_policy
    policy = current_hostname_policy(organization)
    return policy is not None and policy.mode != "none"


def offered(tenant, subject):
    """The registry answer for one subject, or None (seam 1 of slice B)."""
    from .teams import active_team_ids, audience_admits
    organization = Organization.objects.filter(pk=tenant).first()
    if organization is None:
        return None
    row = entry(organization.pk)
    if row is None or not row.enabled:
        return None
    keyless = row.provider in KEYLESS
    key = None if keyless else current_key(organization.pk, row.provider)
    if not instance_configured() if keyless else key is None:
        return None
    # Company-wide checks first, so a company with web search off reads few rows.
    if not _control_on(organization.pk) or not _network_open(organization):
        return None
    member = Membership.objects.filter(pk=subject, organization_id=organization.pk,
                                       status=Membership.Status.ACTIVE).first()
    if member is None:
        return None
    # Team ids are read only for an audience of groups.
    if row.audience != WebSearchSetting.EVERYONE and not audience_admits(row.audience, active_team_ids(member)):
        return None
    if keyless:
        return {"provider": row.provider, "handle": None, "key_version": None, "key_id": None,
                "daily_cap": row.daily_cap}
    return {"provider": row.provider, "handle": str(key.handle), "key_version": key.key_version,
            "key_id": str(key.key_id), "daily_cap": row.daily_cap}


def provider_catalog(organization_id):
    """Qualified providers, each with its own current key, then the unavailable names."""
    held = set(WebSearchKey.objects.filter(organization_id=organization_id, state=WebSearchKey.State.ACTIVE)
               .values_list("provider", flat=True))
    offered = [{"name": name, "label": label, "available": True, "has_key": name in held,
                "keyless": name in KEYLESS,
                "managed_key": False,
                "manage_tab": "models" if name == WebSearchSetting.Provider.DEZK else "",
                "manage_tab_label": "Manage in Models" if name == WebSearchSetting.Provider.DEZK else "",
                "notice": notice_for(name), "help": setup_help(name)}
               for name, label in WebSearchSetting.Provider.choices if _offered_provider(name)]
    blocked = [{"name": name, "label": label, "available": False, "reason": reason}
               for name, label, reason in UNAVAILABLE]
    if not instance_configured():
        blocked.insert(0, {"name": "searxng", "label": "SearXNG", "available": False, "reason": SEARXNG_UNAVAILABLE})
    return offered, blocked


def page_state(member):
    """What the Connectors page shows; never key bytes."""
    from .teams import team_names
    row = entry(member.organization_id)
    provider = WebSearchSetting.Provider.BRAVE if row is None else row.provider
    key = current_key(member.organization_id, provider)
    audience = WebSearchSetting.EVERYONE if row is None else row.audience
    providers, unavailable = provider_catalog(member.organization_id)
    return {
        "available": available(),
        "provider": provider,
        "provider_label": PROVIDER_LABELS[provider],
        "providers": providers,
        "unavailable": unavailable,
        "help": setup_help(provider),
        "configured": row is not None,
        "enabled": bool(row and row.enabled),
        "audience": audience,
        "audience_names": [] if audience == WebSearchSetting.EVERYONE else team_names(member.organization_id, audience),
        "daily_cap": WebSearchSetting.DAILY_CAP_DEFAULT if row is None else row.daily_cap,
        "daily_cap_max": WebSearchSetting.DAILY_CAP_MAX,
        "has_key": key is not None,
        "keyless": provider in KEYLESS,
        "managed_key": False,
        "manage_tab": "models" if provider == WebSearchSetting.Provider.DEZK else "",
        "manage_tab_label": "Manage in Models" if provider == WebSearchSetting.Provider.DEZK else "",
        "key_added_at": key.created_at.isoformat() if key is not None else None,
        "control_on": _control_on(member.organization_id),
        "network_open": _network_open(member.organization),
        "notice": notice_for(provider),
    }
