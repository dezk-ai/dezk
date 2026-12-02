"""Where a completed sign-in returns to when an extension's flow started it.

An extension may give the resume address of a flow that it started (``session.resume``). With none, nothing
waits to resume.
"""


def pending_resume_url(session):
    """The resume URL of a flow in the session that an extension resumes (``session.resume``), or None."""
    from workspaces.extensions import around
    return around('session.resume', lambda session: None)(session)
