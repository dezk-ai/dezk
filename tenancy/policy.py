"""Closed workspace-profile restrictions for trusted application guards."""


WORKSPACE_PROFILES = frozenset({"baseline", "lockdown"})


class WorkspaceOperation:
    BROWSER_WINDOW = "browser-window"
    UNMEDIATED_ROUTE = "unmediated-route"
    CONNECTOR_WRITE = "connector-write"
    MEDIATED_READ = "mediated-read"
    OTHER = "other"

    values = frozenset({
        BROWSER_WINDOW,
        UNMEDIATED_ROUTE,
        CONNECTOR_WRITE,
        MEDIATED_READ,
        OTHER,
    })


LOCKDOWN_DENIALS = frozenset({
    WorkspaceOperation.BROWSER_WINDOW,
    WorkspaceOperation.UNMEDIATED_ROUTE,
    WorkspaceOperation.CONNECTOR_WRITE,
})


def profile_restricts(profile, operation):
    """Return only an additional denial and never an authorization grant."""
    if profile not in WORKSPACE_PROFILES:
        raise ValueError("Invalid workspace profile.")
    if operation not in WorkspaceOperation.values:
        raise ValueError("Invalid workspace operation class.")
    return (
        profile == "lockdown"
        and operation in LOCKDOWN_DENIALS
    )
