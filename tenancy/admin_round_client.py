"""ADR 0155 and the ADR 0015 administrative round section: the control
plane's side of one administrative model round.

`issue_grant` checks the administrator's current membership, role revision,
and company lock each time it issues a grant. The
grant expires within 60 seconds. Its reserve is sized as the service sizes
the round, from the model's input and output bounds at its price, up to
`ROUND_RESERVE_CAP`. `ServiceModelRound` sends the grant, the
company's current model selection, and the key reference to the
administrative round service, which admits only this process's uid. The
control plane never resolves a key. Application guards, not boundaries.
"""
import logging
import secrets
import time
from dataclasses import asdict

from django.conf import settings

from .admin_commands import AdminCommandError, AdminRoundGrant, Failure

GRANT_SECONDS = 50
# At most $20 for one administrative round. The service reserves the round's
# own estimate; this is the ceiling the grant allows.
ROUND_RESERVE_CAP = 20_000_000
ROUND_WAIT = 90
TOO_LONG = 'This conversation is too long for the assistant. Start a new conversation.'

logger = logging.getLogger(__name__)


def new_task():
    return secrets.token_urlsafe(24)


def _profile(selection, *, prompt_test=False):
    """The model profile the service will use for this selection, or None
    when the service serves no such selection."""
    endpoint = selection.get('endpoint')
    kinds = ('anthropic', 'openai', 'bedrock') + (('llama-server', 'ollama') if prompt_test else ())
    if selection.get('transport') == 'endpoint' and type(endpoint) is dict and endpoint.get('kind') in kinds:
        from workspaces.model_endpoint_transport import select_endpoint_profile
        return select_endpoint_profile(endpoint)
    return None


def selection_rates(organization, selection):
    """The company's own price of the selected endpoint's model, or None (``tenancy.company_prices``)."""
    from .company_prices import rate_of
    endpoint = selection.get('endpoint')
    return rate_of(organization, endpoint.get('model')) if type(endpoint) is dict else None


def round_reserve(selection, context, now, rates=None, *, prompt_test=False):
    """The grant's reserve for one round: the service's own estimate for this
    context, its input at the cache-write rate and its output bound at the
    output rate, at the company's own `rates` or else the default rates,
    with a tenth more for a price change between the two clocks.
    A selection or context the service will refuse gets the cap; the service
    then refuses it. A round whose estimate passes the cap is refused here."""
    from workspaces.admin_model_round import AdministrativeRoundService
    from workspaces.errors import ProviderDenied
    try:
        profile = _profile(selection, prompt_test=prompt_test)
        if profile is None:
            return ROUND_RESERVE_CAP
        _, bound, total = profile.request(context)
    except (ProviderDenied, KeyError, TypeError, ValueError):
        return ROUND_RESERVE_CAP
    estimate = AdministrativeRoundService._reserve(profile.model, bound, total, now, rates)
    if estimate > ROUND_RESERVE_CAP:
        raise AdminCommandError(Failure.BUDGET, 'One answer from the company model can cost more than the '
                                                'assistant allows for one step. Choose a model with a smaller '
                                                'output limit.')
    return min(ROUND_RESERVE_CAP, estimate + estimate // 10)


def issue_grant(principal, *, task, round_number, context=None, now=None):
    from workspaces.model_selection_registry import django_current_model_selection
    from .admin_command_service import _current
    member = _current(principal)
    if member is None:
        raise AdminCommandError(Failure.NOT_PERMITTED)
    selection = django_current_model_selection()(str(member.organization_id))
    if selection is None:
        from workspaces.denials import CATALOG
        raise AdminCommandError(Failure.UNAVAILABLE, CATALOG['no-company-model'][1])
    further = grant_fields(member)
    now = int(time.time() if now is None else now)
    rates = selection_rates(member.organization, selection)
    reserve = ROUND_RESERVE_CAP if context is None else round_reserve(selection, context, now, rates)
    return AdminRoundGrant(
        company=str(member.organization_id), membership=str(member.pk), role_revision=member.role_revision,
        selection_revision=selection['revision'], task=task, round=round_number, reserve_micro_usd=reserve,
        expires_at=now + GRANT_SECONDS, further=further, rates=rates)


def grant_fields(member):
    """docs/editions.md: the further fields of a grant for ``member`` that the hooks of an extension give
    (``round.granting``), {wire name: wire value}. The open edition has no such hook, so its grant has none. A tree
    with extensions refuses without the hook."""
    from workspaces.extensions import required_contribution
    return required_contribution('round.granting', member=member)


def wire_grant(grant):
    value = asdict(grant)
    # The further fields of an extension go on the wire as the extension gave them; a grant without them leaves them
    # off (workspaces.admin_model_round.grant_checked).
    further, rates = value.pop('further') or {}, value.pop('rates')
    if set(further) & (set(value) | {'further', 'rates'}):
        # A further field never replaces a field of the grant or its rates.
        raise AdminCommandError(Failure.UNAVAILABLE)
    value.update(further)
    if rates is not None:
        value['rates'] = rates
    return value


def request_fields(company):
    """docs/editions.md: the further fields of an administrative round request for ``company`` that the hooks of an
    extension give (``round.requesting``). The open edition has no such hook, so its request has none. A tree with
    extensions refuses without the hook, so a round never loses its routing entry (fail closed). A further field
    never replaces a field of the request or turns it into a prompt test: such a field refuses."""
    from workspaces.admin_model_round import REQUEST_FIELDS
    from workspaces.extensions import required_contribution
    return required_contribution('round.requesting', company=company,
                                 reserved=frozenset(REQUEST_FIELDS | {'prompt_test'}))


class ServiceModelRound:
    """The website's `AdminModelRound`: one round through the service."""

    def round(self, grant, context):
        from workspaces.service_rpc import REQUEST_LINE_LIMIT, canonical, rpc
        from workspaces.errors import ProviderDenied
        from workspaces.model_selection_registry import django_current_model_selection
        if not settings.ADMIN_ROUND_SOCKET:
            raise AdminCommandError(Failure.UNAVAILABLE)
        selection = django_current_model_selection()(grant.company)
        if selection is None or selection['revision'] != grant.selection_revision:
            raise AdminCommandError(Failure.UNAVAILABLE, 'The company model changed. Ask again.')
        request = {'action': 'round', 'grant': wire_grant(grant), 'selection': selection, 'key': None,
                   'context': context}
        request.update(request_fields(grant.company))
        size = len(canonical(request)) + 1  # The line ends with a newline.
        if size > REQUEST_LINE_LIMIT:
            # The service would refuse the line unread. The size only, never the content.
            logger.warning('Administrative round request too large: %d bytes, limit %d.', size, REQUEST_LINE_LIMIT)
            raise AdminCommandError(Failure.UNAVAILABLE, TOO_LONG)
        try:
            reply = rpc(settings.ADMIN_ROUND_SOCKET, request, expected_uid=settings.ADMIN_ROUND_UID, wait=ROUND_WAIT)
        except ProviderDenied as error:
            code = (getattr(error, 'diagnostic', None) or {}).get('code')
            if code in refusal_codes():
                from workspaces.denials import CATALOG
                raise AdminCommandError(Failure.UNAVAILABLE, CATALOG[code][1]) from None
            raise AdminCommandError(Failure.BUDGET if code == 'budget-exhausted' else Failure.UNAVAILABLE) from None
        except (TimeoutError, OSError, ValueError):
            # A timeout or socket failure is a closed refusal, so the turn records it.
            raise AdminCommandError(Failure.UNAVAILABLE, 'The company model did not answer in time. Try again.') from None
        return reply_checked(reply)


def refusal_codes():
    """The refusal codes of the round service whose catalog text the assistant shows. They
    are the codes of the model part of an extension (``workspaces.model_class.model_calls``); the open
    edition has none, and its round service refuses only at a limit."""
    from workspaces.model_class import model_calls
    policy = model_calls()
    return frozenset() if policy is None else policy.ROUND_REFUSAL_CODES


def reply_checked(reply):
    """The service's closed reply: text, completed tool calls, and whether
    the provider stopped early. Anything else is unavailable."""
    if type(reply) is not dict or type(reply.get('text', '')) is not str or type(reply.get('tool_calls', [])) is not list:
        raise AdminCommandError(Failure.UNAVAILABLE)
    for call in reply.get('tool_calls', []):
        if type(call) is not dict or not all(type(call.get(field)) is str for field in ('id', 'name')):
            raise AdminCommandError(Failure.UNAVAILABLE)
    return reply
