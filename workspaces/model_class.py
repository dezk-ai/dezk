"""The model part of an extension.

The core asks the part at fixed points of the model path: an endpoint revision, an Admin round, an agent message of a
turn, a review and the refusal codes of a round. The open edition registers no part, so each lookup gives None, and a
request that names a field of the part refuses.
These are application guards, not a security boundary.
"""


def model_calls():
    """The registered model part of an extension (``workspaces.extensions.provided``), or None in a tree that
    registers none; a tree with extensions that lacks it refuses (``EditionRefused``)."""
    from .extensions import provided
    return provided('model_extension')
