"""Closed operations for one trusted review execution ledger."""
from enum import Enum, unique


@unique
class ReviewOperation(Enum):
    """Each closed ledger operation and its one statement; the store binds its store last.

    An extension's observer of review calls names its own closed statements of the same shape; the records admit
    them only for an account whose reviews have an observer (``admit``)."""
    REPLAY = 'SELECT digest,state,result FROM reviews WHERE nonce=%s AND store=%s'
    ACCOUNT = 'SELECT available,capacity FROM account WHERE store=%s'
    CAPACITY = 'SELECT capacity FROM account WHERE store=%s'
    COUNT = 'SELECT count(*) FROM reviews WHERE store=%s'
    NONCE_COUNT = 'SELECT count(*) FROM reviews WHERE nonce=%s AND store=%s'
    USAGE = 'SELECT state,usage,reserved,terminal FROM reviews WHERE nonce=%s AND store=%s'
    USAGE_TOTALS = 'SELECT usage,charged FROM reviews WHERE store=%s'
    BALANCE = 'SELECT available FROM account WHERE store=%s'
    CHARGE = 'UPDATE account SET available=available-%s WHERE store=%s'
    RESERVE = (
        'INSERT INTO reviews(nonce,digest,state,reserved,charged,result,usage,terminal,store) VALUES(%s,%s,'
        "'reserved',%s,%s,NULL,NULL,0,%s)")
    EXHAUSTED = (
        'INSERT INTO reviews(nonce,digest,state,reserved,charged,result,usage,terminal,store) VALUES(%s,%s,'
        "'denied',0,0,%s,%s,1,%s)")
    ATTEMPT = (
        "UPDATE reviews SET state='unknown' WHERE nonce=%s AND digest=%s AND state='reserved' AND store=%s")
    FINISH_ROW = 'SELECT state,reserved,terminal FROM reviews WHERE nonce=%s AND digest=%s AND store=%s'
    REFUND = 'UPDATE account SET available=available+%s WHERE store=%s'
    FINISH = (
        'UPDATE reviews SET state=%s,charged=%s,result=%s,usage=%s,terminal=1 WHERE nonce=%s AND store=%s')


# Current root enrollment has a closed versioned shape. Provenance is derived
# from the actual driver and configuration; the wire has no no-provider flag.
CURRENT_ALLOCATION_FIELDS = frozenset({'schema','binding','profile','budget',
    'capacity','performance_enabled','execution_config'})
EXECUTION_PROVENANCE_FIELDS = frozenset({'schema','kind','driver','identity',
    'configuration_digest','projection_digest'})

EXECUTION_CONFIG_REQUIRED = frozenset({'binding','review_model','review_token_budget'})
EXECUTION_CONFIG_OPTIONAL = frozenset({'usage_projection'})
