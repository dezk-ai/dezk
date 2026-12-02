"""Host-only clock metadata; validation is an application guard, not authority."""
from .firecracker import ProviderDenied

# Static rules for the clock line. They stay in the cached instructions; the clock line itself
# carries only the time and the zone, so the per-round runtime block reads as data and not as
# a message that asks for a reply ("Clock noted").
def clock_rules():
    """The rules of the clock line. An edition can name its calendar tools
    (``workspaces.model_wording``); the text is the same for each round of a process."""
    from .model_wording import wording
    return (' Read a time the user gives in the user\'s local time zone that the clock line names, unless they '
            'say otherwise. Give schedule due times as RFC 3339 with an explicit offset, or in UTC. Pass that '
            f'zone as time_zone to {wording("calendar_tools")}. For a recurring schedule, pass its IANA name as '
            'calendar.timezone.')


def host_clock_checked(value):
    try:
        if type(value) is not str or not value or len(value.encode('utf-8')) > 2048:
            raise ValueError
    except (ValueError, UnicodeError):
        raise ProviderDenied('Invalid host runtime clock.') from None
    return value
