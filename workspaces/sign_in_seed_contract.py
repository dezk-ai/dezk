"""The `site-login` key class names and the authenticator code (ADR 0239, ADR 0245).

docs/editions.md (amendment 4a): the open edition keeps the seeds of the sign-in authenticators in its
`site-login` store, so the key protocol, the key service, the sign-in factor and the sign-in step use these names
in each edition.

The class, the secret fields and the reasons are the closed `site-login` wire values. The key service never
returns a seed: a resolve of a seed binding returns the current code, or for a sign-in check only the time step.
This module performs no I/O. Every check here is an application guard.
"""
import hashlib
import hmac
import struct

CUSTODY_CLASS = 'site-login'
# The secret field of a binding in this class: an authenticator seed, its own key handle. The key service never
# returns a seed: a resolve of a seed binding returns the current code. docs/editions.md R5-W: the other secret
# fields and their reasons are of an extension (``key_protocol.ITEM_FIELDS``); the open edition has none.
SECRET_FIELDS = ('seed',)
# ADR 0245: a sign-in code check. The key service answers with a time step, never a code or a seed.
SIGN_IN_REASON = 'sign-in.code'

CODE_DIGITS = 6
CODE_PERIOD_SECONDS = 30
SEED_BYTES = (10, 64)


def totp(key, now):
    """RFC 6238 code and the seconds it stays current, for ``key`` at ``now``."""
    if type(key) is not bytes or not SEED_BYTES[0] <= len(key) <= SEED_BYTES[1]:
        raise ValueError('Invalid authenticator key')
    counter, elapsed = divmod(int(now), CODE_PERIOD_SECONDS)
    return _code_at(key, counter), CODE_PERIOD_SECONDS - elapsed


def _code_at(key, counter):
    digest = hmac.new(key, struct.pack('>Q', counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** CODE_DIGITS).zfill(CODE_DIGITS)


def matched_step(key, code, after, now):
    """ADR 0245: the time step of ``code`` within one step of ``now`` and later than ``after``."""
    if type(key) is not bytes or not SEED_BYTES[0] <= len(key) <= SEED_BYTES[1]:
        raise ValueError('Invalid authenticator key')
    current = int(now) // CODE_PERIOD_SECONDS
    matched = None
    for step in range(current - 1, current + 2):
        if hmac.compare_digest(_code_at(key, step), code) and step > after:
            matched = step
    return matched
