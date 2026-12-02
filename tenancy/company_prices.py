"""A company's own model prices (ADR 0148).

A company price is in micro-USD per million tokens for the input, output, cache read and cache write tokens of one
model (``workspaces.model_prices.RATE_FIELDS``). It drives the cost tier of the model picker, the rates beside each
model, the cost estimate of an assistant routine, the reserve of an administrative round and, in the open edition, the
cost on the line under each answer.

The open edition keeps the prices on the company row (``Organization.model_prices``), with a revision of their own
(``Organization.model_prices_revision``). A Models administrator sets them with the Admin assistant (:func:`save`).
In the open edition, a model without a company price has no price.
An extension price part (``workspaces.model_prices.limit_checks``) may keep the prices and provide default rates
for a model without a company price (:func:`estimated`); this module then reads them there.
A price is an estimate for cost control, not a bill and not an authority. The checks here are application guards.
"""
from django.core.exceptions import ValidationError
from django.db import transaction

CHANGED = 'The model prices changed. Reload before saving.'


def _price_policy():
    """The extension price policy part, or None in the open edition."""
    from workspaces.model_prices import limit_checks
    return limit_checks()


def extension_prices():
    """Whether an extension price part stores the company prices."""
    return _price_policy() is not None


def _sorted(rates):
    return {model: dict(value) for model, value in sorted((rates or {}).items())}


def current(organization):
    """``(revision, {model: rates})`` from the database: the revision that a change binds, and the company's own
    prices. One query in each edition.
    The revision is 0 before the first change, as the Admin assistant's tool schema says ("Use 0 when there
    is none"). A change compares with :func:`same_revision`, so 0 and an absent value both name "none"."""
    part = _price_policy()
    if part is not None:
        policy = part.current(organization)
        return (0, {}) if policy is None else (policy.revision, _sorted(policy.rates))
    from .models import Organization
    row = Organization.objects.filter(pk=organization.pk).values_list('model_prices', 'model_prices_revision').first()
    if row is None or not row[1]:
        return 0, {}
    return row[1], _sorted(row[0])


def same_revision(expected, current):
    """Whether a change prepared at `expected` still applies to `current`. An absent revision (None) and 0
    both mean that there is no revision yet; a stored revision is never 0 after its first change."""
    return (expected or 0) == (current or 0)


def prices(organization):
    """``{model: rates}``, the company's own prices, for a display or an estimate. An edition with the part reads its
    current policy (one query). The open edition reads the company row that the caller holds (no query)."""
    part = _price_policy()
    if part is not None:
        policy = part.current(organization)
        return {} if policy is None else dict(policy.rates or {})
    return dict(organization.model_prices or {})


def published(tenant):
    """docs/editions.md decision 2g: ``{model: rates}`` for the node model settings of the open edition, or None
    when the company set no price. A worker prices each model call of a turn at it, for the line under the answer.
    An edition with the part publishes its rates with its limits, so it gets None here, with no query.
    The open edition reads the company row (one query)."""
    if extension_prices():
        return None
    from .models import Organization
    own = Organization.objects.filter(pk=tenant).values_list('model_prices', flat=True).first()
    return _sorted(own) or None


def rate_of(organization, model):
    """The company's own price of `model`, or None."""
    return prices(organization).get(model) if model else None


def estimated(own, model):
    """The rates that a round on `model` is estimated at: the company's own rates in `own` ({model: rates},
    :func:`prices`), else the rates that the price policy of an extension gives a model without a company price
    (``unpriced_rates``); None for a model with neither (not metered). The open edition has no such policy, so there
    a model without a company price has no rates."""
    if not model:
        return None
    rates = (own or {}).get(model)
    if rates is not None:
        return rates
    policy = _price_policy()
    return None if policy is None else policy.unpriced_rates(model)


def revision_key():
    """The name of the price revision in the digest of a price change that the Admin assistant prepares: the name
    that the price policy of an extension gives (``PRICE_REVISION_KEY``), else ``prices``. A prepared change binds
    the digest, so each name keeps its spelling."""
    policy = _price_policy()
    return 'prices' if policy is None else policy.PRICE_REVISION_KEY


@transaction.atomic
def save(member, *, model, rates, expected_revision):
    """The open edition: set the company's own price of `model` (`rates`), or remove it (`rates` None). It binds
    the revision that the change was prepared at, and returns the new revision. An edition with the part refuses,
    because there the part writes the prices."""
    from workspaces.firecracker import ProviderDenied
    from workspaces.model_prices import company_rates_checked
    from .admin_commands import Action, action_capability
    from .models import Membership, Organization
    if extension_prices():
        from .edition_text import text
        raise ValidationError(text('prices.kept_by_extension'))
    capability = action_capability(Action.SET_MODEL_RATE)
    refusal = 'Only a models administrator can change model prices.'
    if member is None or not member.has_capability(capability):
        raise ValidationError(refusal)
    organization = Organization.objects.select_for_update().get(pk=member.organization_id)
    member = Membership.objects.select_for_update().filter(pk=member.pk, organization=organization).first()
    if member is None or not member.has_capability(capability):
        raise ValidationError(refusal)
    if not same_revision(expected_revision, organization.model_prices_revision):
        raise ValidationError(CHANGED)
    own = dict(organization.model_prices or {})
    if rates is None:
        own.pop(model, None)
    else:
        own[model] = rates
    try:
        own = company_rates_checked(own)
    except ProviderDenied:
        raise ValidationError('Each model price must be a whole number of micro-dollars per million tokens, '
                              'for at most 64 models.') from None
    organization.model_prices = own
    organization.model_prices_revision += 1
    organization.save(update_fields=['model_prices', 'model_prices_revision'])
    return organization.model_prices_revision
