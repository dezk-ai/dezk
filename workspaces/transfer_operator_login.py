"""Established operator login check for selected transfer connections.

This is an application guard, not a broker or operating-system boundary.
Callers retain their transactions and service-specific target validation.
"""


def checked_operator_login(operator, *, database, runtime_role):
    # libpq keeps the startup-packet login role across SQL role changes.
    # The login-role comparison below also refuses changed session authorization.
    # A pooler that remaps that role fails closed.
    actual, role, session = operator.execute(
        'SELECT current_database(),current_user,session_user').fetchone()
    if (actual != database or role != session or session != operator.info.user
            or role == runtime_role):
        raise ValueError
