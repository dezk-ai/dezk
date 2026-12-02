"""Declare host-completed clarification without a blocking guest callback."""
import copy
import json

from .protocol import LOCAL_TOOL_DECLARATIONS


def install_clarification_tool():
    """Replace the native callback handler with the platform's closed declaration.

    The host completes a valid clarify call as the visible answer before Hermes
    executes it.
    This handler is a fail-closed compatibility path for an older host.
    """
    from tools import clarify_tool
    from tools.registry import registry

    declaration = next(item['function'] for item in LOCAL_TOOL_DECLARATIONS
                       if item['function']['name'] == 'clarify')
    registry.register(
        name='clarify', toolset='clarify', schema=copy.deepcopy(declaration),
        handler=lambda _args, **_kwargs: json.dumps({
            'error': 'Clarification requires the platform chat adapter.'}),
        check_fn=clarify_tool.check_clarify_requirements)
