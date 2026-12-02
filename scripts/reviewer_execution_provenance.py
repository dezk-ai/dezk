"""Root/child driver-derived reviewer enrollment metadata, never a caller flag."""
from copy import deepcopy
from workspaces.edition import open_tree
from workspaces.firecracker import ProviderDenied
from workspaces.review_model import review_model_checked
from workspaces.reviewer_execution_provenance import SCRIPTED_DRIVER,UNPROJECTED_DRIVER,REFUSAL
from workspaces.reviewer_store_contract import EXECUTION_CONFIG_REQUIRED,EXECUTION_CONFIG_OPTIONAL
from workspaces.reviewer_transport import _binding,_digest
from workspaces.token_usage import review_usage_sink
from scripts.published_reviewer_fixture import reviewer_binding,reviewer_profile,reviewer_budget,review_transport_for,scripted_review


def execution_config(config):
    """Copy only the checked binding, review model, budget and usage projection, never the full config."""
    value=dict(binding=_binding(reviewer_binding(config)),review_model=review_model_checked(config.get('review_model')),
               review_token_budget=reviewer_budget(config))
    if 'usage_projection' in config:
        value['usage_projection']=deepcopy(config['usage_projection'])
    return checked_execution_config(value)


def checked_execution_config(value):
    if type(value) is not dict or not EXECUTION_CONFIG_REQUIRED<=set(value)<=EXECUTION_CONFIG_REQUIRED|EXECUTION_CONFIG_OPTIONAL:
        raise ProviderDenied(REFUSAL)
    result=dict(binding=_binding(value['binding']),review_model=review_model_checked(value['review_model']),
                review_token_budget=reviewer_budget(value))
    if 'usage_projection' in value:
        result['usage_projection']=deepcopy(value['usage_projection'])
        # The usage projection is an extension's: its sink checks the value here, with no socket,
        # no key and no model request.
        review_usage_sink(result,result['binding'],reviewer_profile(result))
    return result


def execution_provenance(value, *, transport=None):
    value=checked_execution_config(value)
    profile=reviewer_profile(value)
    selected=review_transport_for(value) if transport is None else transport
    projection=None
    if selected is scripted_review:
        if value['review_model'] is not None or 'usage_projection' in value:
            raise ProviderDenied(REFUSAL)
        kind,driver='scripted-no-provider',SCRIPTED_DRIVER
    elif value['review_model'] is None:
        raise ProviderDenied(REFUSAL)
    elif 'usage_projection' not in value and open_tree():
        # An open tree has no model audit, so its reviews project nowhere. A commercial tree refuses.
        kind,driver='unprojected-provider',UNPROJECTED_DRIVER
    else:
        # docs/editions.md decision 5: the projection of the reviews into the model audit is an extension's (NotOffered).
        from workspaces.extensions import require_provided
        kind,driver,projection=require_provided('ledger_projection').provenance(value,profile)
    return dict(schema=1,kind=kind,driver=driver,
        identity=_digest(dict(binding=value['binding'],profile=profile)),
        configuration_digest=_digest(value),projection_digest=projection)
