"""Consumer-side verification of a published company statement envelope.

The verified value feeds the alignment module's default context. It is an
application guard: it proves the trusted publisher signed this exact text for
this tenant, and nothing more. It grants no authority to the run.
"""
import math
import time

from .desktop_authority import CLOCK_MARGIN, integer_checked, uuid_checked, verified_payload
from .firecracker import ProviderDenied

FIELDS = {'kind', 'schema', 'issuer_incarnation', 'tenant', 'statement', 'version',
          'authority_revision', 'guidance', 'issued_at', 'expires_at'}
GUIDANCE_LIMIT = 16 * 1024
MAX_LIFETIME = 30 * 60


def verified_statement(public_key, envelope, *, tenant, now=None, issuer_incarnation=None,
                       minimum_revision=0):
    """Return a published statement for the alignment module or deny.

    The tenant comes from the trusted dispatch binding, never from the envelope
    alone, and the envelope must name that same tenant.
    """
    value = verified_payload(public_key, envelope)
    try:
        if (set(value) != FIELDS or value['kind'] != 'company-statement'
                or type(value['schema']) is not int or value['schema'] != 1):
            raise ValueError
        for key in ('issuer_incarnation', 'tenant', 'statement'):
            uuid_checked(value[key])
        if value['tenant'] != tenant:
            raise ValueError
        if issuer_incarnation is not None and value['issuer_incarnation'] != issuer_incarnation:
            raise ValueError
        integer_checked(value['version'], 1)
        integer_checked(value['authority_revision'], 1)
        integer_checked(minimum_revision)
        if value['authority_revision'] < minimum_revision:
            raise ValueError
        guidance = value['guidance']
        if (not isinstance(guidance, str) or not guidance.strip()
                or len(guidance.encode('utf-8')) > GUIDANCE_LIMIT):
            raise ValueError
        current = time.time() if now is None else now
        if any(type(value[key]) not in (float, int) or not math.isfinite(value[key])
               for key in ('issued_at', 'expires_at')):
            raise ValueError
        if not (value['issued_at'] <= current + CLOCK_MARGIN
                and current + CLOCK_MARGIN < value['expires_at']
                and 0 < value['expires_at'] - value['issued_at'] <= MAX_LIFETIME):
            raise ValueError
    except (ValueError, TypeError, KeyError, UnicodeError) as exc:
        raise ProviderDenied('Invalid or expired company statement.') from exc
    return {'published': True, 'version': value['version'], 'guidance': guidance}
