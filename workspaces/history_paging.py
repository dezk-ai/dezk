"""Bounded, owner-authorized history page seam for the chat adapters.

Cursors are positions within an already authorized conversation, not authority.
This is an application contract, not a new isolation boundary.
"""

from .firecracker import ProviderDenied


MAX_HISTORY_PAGE_TURNS = 50
MAX_HISTORY_CURSOR = 2**53 - 1


def history_window(before, limit):
    if (type(limit) is not int or not 1 <= limit <= MAX_HISTORY_PAGE_TURNS
            or (before is not None and (type(before) is not int
                                       or not 1 <= before <= MAX_HISTORY_CURSOR))):
        raise ProviderDenied('Invalid history page window.')
