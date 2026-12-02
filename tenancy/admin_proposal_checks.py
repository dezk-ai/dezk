"""docs/editions.md: the check that a prepared Admin proposal may still be confirmed.

An admin tool kind of the tools registry (``workspaces.extensions``, field ``proposal_check``) can check a prepared
proposal before its confirmation.
With no such check, a proposal that an administrator made in the page or the chat stays confirmable, and a proposal
that names a credential is refused, because nothing here can check it.
With checks, each check must admit the proposal.
A check answers True or False; another answer refuses (``EditionRefused``), so a refusal text or an
object never admits a proposal.
This is an application guard, not a security boundary.
"""


def proposal_admitted(proposal, now=None, *, lock=False):
    """Whether ``proposal`` may be confirmed: every check of the tools registry admits it."""
    from workspaces.extensions import exact
    from .admin_commands import admin_kinds
    checks = [kind['proposal_check'] for kind in admin_kinds() if 'proposal_check' in kind]
    if not checks:
        return not proposal.credential_id
    for check in checks:
        if not exact(check(proposal, now, lock=lock), 'bool', 'a proposal check answer'):
            return False
    return True
