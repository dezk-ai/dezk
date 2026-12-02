"""docs/editions.md: the retention maximum of a company, from the named part ``entitlements`` of an extension.

The open edition reads no entitlement record, so each of its companies has the open retention maximum
(tenancy.retention). The checks of an extension's own features stay in the extension.
This is an application guard. It never grants authority and is not a security boundary.
"""


def _part():
    from workspaces.extensions import provided
    return provided('entitlements')


def retention_maximum(organization, open_maximum):
    """The longest conversation retention period of the organization, in days. An extension may give a company's
    maximum; without one, each company has ``open_maximum``."""
    part = _part()
    return open_maximum if part is None else part.retention_maximum(organization)
