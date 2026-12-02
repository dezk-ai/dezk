"""Closed immutable execution metadata; it contains no secret configuration."""
import json
import re
from .firecracker import ProviderDenied
from .reviewer_store_contract import EXECUTION_PROVENANCE_FIELDS
from .token_usage import projected_provenance

SCRIPTED_DRIVER = 'published-scripted-review-v1'
UNPROJECTED_DRIVER = 'unprojected-model-review-v1'
REFUSAL = 'Reviewer execution provenance unavailable or conflicting.'


def checked_execution_provenance(text, identity):
    if text is None:
        return None
    try:
        value=json.loads(text)
        if (type(value) is not dict or set(value)!=EXECUTION_PROVENANCE_FIELDS
                or type(value['schema']) is not int or value['schema']!=1
                or value['identity']!=identity
                or any(type(value[key]) is not str or not re.fullmatch('[0-9a-f]{64}',value[key])
                       for key in ('identity','configuration_digest'))):
            raise ValueError
        if value['kind']=='scripted-no-provider':
            if value['driver']!=SCRIPTED_DRIVER or value['projection_digest'] is not None:
                raise ValueError
        elif value['kind']=='unprojected-provider':
            if value['driver']!=UNPROJECTED_DRIVER or value['projection_digest'] is not None:
                raise ValueError
        elif not projected_provenance(value):
            raise ValueError
        if text!=json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False):
            raise ValueError
        return value
    except (ValueError,TypeError,KeyError,RecursionError):
        raise ProviderDenied(REFUSAL) from None
