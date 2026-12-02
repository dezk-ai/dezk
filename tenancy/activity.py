"""Tenant activity facts; never a runtime authorization source.

Each sign-in event of a session comes here. An open tree keeps no sign-in activity. A tree that declares its
extensions gives each event to the named part ``login_events`` of its extension, whatever DEZK_EDITION says, and
refuses (``workspaces.edition.EditionRefused``) when it registers none (docs/editions.md).
"""


def record_login(request, operation, method=None, assurance=''):
    """Give one sign-in event of ``request`` to the extension of this tree; an open tree keeps none."""
    from workspaces.edition import COMMERCIAL, open_tree
    if open_tree():
        return
    from workspaces.extensions import provided
    provided('login_events', {'DEZK_EDITION': COMMERCIAL}).record_login(request, operation, method, assurance)
