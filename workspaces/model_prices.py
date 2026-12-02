"""Estimated model cost.

The platform never sees a provider's bill, so the cost is an estimate: exact
token counts from each provider round, priced at the rates of the model. A
round is costed at the rates in force on the UTC day it ran, and a new rate
never reprices earlier rounds. Amounts are integer micro-USD, rounded up per
round.

A model without a rate has no cost here. A company's own rate for a model
replaces any default rate from an optional provider (:func:`default_rates`);
the round's reservation names the rates it was reserved at. This is an application
estimate for cost control, not a bill and not an authority.
"""

from .firecracker import ProviderDenied

MICRO = 1_000_000

# Optional default rates come from :func:`default_rates`; otherwise a model uses only the company's own rate.
RATE_FIELDS = ('input', 'output', 'cache_read', 'cache_write')

# A model's cost tier, "$" to "$$$$", relative to the other models it is
# compared with (the owner, 2026-11-20). Each model gets one blended price per
# million tokens: three input tokens for each output token, cache rates left
# out. The cheapest is "$" and the most expensive "$$$$"; the others are "$$"
# below the geometric middle of the two (the middle on a log scale) and "$$$"
# from it, so that a price twice another moves by the same step anywhere in the
# range. Integer arithmetic keeps a price on the middle exact. An estimate to
# compare models, not a price.
TIER_WEIGHTS = (3, 1)


def cost_tiers(rates_by_model):
    """{model: tier} for the models in `rates_by_model` ({model: rates or None}).
    A model with no price, or every model when fewer than two prices differ,
    has the tier ''."""
    prices = {model: TIER_WEIGHTS[0] * rates['input'] + TIER_WEIGHTS[1] * rates['output']
              for model, rates in rates_by_model.items() if rates}
    tiers = dict.fromkeys(rates_by_model, '')
    if len(set(prices.values())) < 2:
        return tiers
    low, high = min(prices.values()), max(prices.values())
    for model, price in prices.items():
        tiers[model] = ('$' if price == low else '$$$$' if price == high
                        else '$$' if price * price < low * high else '$$$')
    return tiers


def limit_checks():
    """Return the registered round-limit provider, or None when none is registered."""
    from .extensions import provided
    return provided('round_limit_checks')


def default_rates(model, at):
    """Return default rates for `model` on the UTC day of `at`, or None when none are provided."""
    from .extensions import provided
    prices = provided('default_model_rates')
    return None if prices is None else prices.rates_at(model, at)


def rates_checked(value):
    """One model's rates in micro-USD per million tokens, as a company sets them."""
    if (type(value) is not dict or set(value) != set(RATE_FIELDS)
            or any(type(value[field]) is not int or not 0 <= value[field] < 10**12 for field in RATE_FIELDS)):
        raise ProviderDenied('Invalid model rates.')
    return {field: value[field] for field in RATE_FIELDS}


def company_rates_checked(value):
    """A company's rates by model name: at most 64 models, each name 1 to 128 characters."""
    if type(value) is not dict or len(value) > 64 or any(
            type(model) is not str or not 1 <= len(model) <= 128 for model in value):
        raise ProviderDenied('Invalid company model rates.')
    return {model: rates_checked(rates) for model, rates in value.items()}


def round_cost(rates, input_tokens, output_tokens, cache_read=0, cache_write=0):
    """Micro-USD for one round, rounded up. `input_tokens` includes the cached
    tokens, matching recorded round usage (ADR 0045 amendment 2026-10-08)."""
    values = (input_tokens, output_tokens, cache_read, cache_write)
    if any(type(value) is not int or value < 0 for value in values) or cache_read + cache_write > input_tokens:
        raise ProviderDenied('Invalid round usage.')
    uncached = input_tokens - cache_read - cache_write
    scaled = (uncached * rates['input'] + output_tokens * rates['output']
              + cache_read * rates['cache_read'] + cache_write * rates['cache_write'])
    return -(-scaled // MICRO)
