"""How the control plane names a person on a page."""


def display_name(user):
    """The full name, else the email, else the username: never an empty label."""
    return user.get_full_name() or user.email or user.get_username()
