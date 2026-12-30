"""The computer density of ADR 0287 behind the ``ComputerDensity`` extension point (docs/editions.md).

The core keeps the basic lifecycle: the idle stop after ``BOT_IDLE_SECONDS``, the cold boot from the member disk,
the rule 4 out-of-memory scores and the rule 6 turn classes.
``DeclaredDensity`` charges the declared memory, never rests a computer, keeps the root drive of each computer, and
derives the level from the declared charges against the guest memory budget: Green while one more small computer
fits, Red when none fits. At Red the core's ``STOP_AFTER`` stops an idle computer after 60 s, so a queued turn does
not wait for the 60-minute idle stop.
An extension may give another density through the ``density`` extension point (``workspaces.extensions.provider``);
a commercial edition refuses without it, and refuses a density without a member of ``ComputerDensity``
(:func:`host_density`). This document does not cover that density.

Failure semantics: a level that cannot be read keeps the last level; a rest bound of None rests nothing;
a boot configuration that the density does not change keeps its root drive. The level and the charge are
application guards on admission and on when an idle computer stops; the cgroup ``memory.max`` stays the operating-system control.
"""
import logging
import threading
import time

# ADR 0287 rule 9: the levels of a host. A reader of the host's memory level that an extension gives measures them.
GREEN, YELLOW, ORANGE, RED = range(4)
NAMES = ('green', 'yellow', 'orange', 'red')

LEVEL_READ_SECONDS = 5


class DeclaredDensity:
    """The open ``ComputerDensity``: declared memory, no rest, the root drive of each computer, a level from the budget."""

    def __init__(self, backend, demand=None, clock=time.monotonic):
        self.backend, self.demand, self.clock = backend, demand, clock
        self.lock = threading.Lock()
        self.last = GREEN
        self.read_at = None

    def charge_mib(self, state):
        return self.backend.guest_mib_of(state)

    def boot_charge_mib(self, state):
        return self.backend.guest_mib_of(state, strict=True)

    def budget_mib(self, available_gib):
        from .guest_memory_budget import fixed_guest_memory_budget
        return fixed_guest_memory_budget(available_gib) * 1024 if available_gib > 0 else 0

    def level(self):
        """Green while one more small computer fits in the guest memory budget, Red when none fits.
        The declared demand is read at most every 5 s; a demand that cannot be read keeps the last level."""
        budget = getattr(self.backend, 'guest_memory_budget_mib', None)
        if budget is None or self.demand is None:
            return GREEN
        with self.lock:
            now = self.clock()
            if self.read_at is not None and now - self.read_at < LEVEL_READ_SECONDS:
                return self.last
            self.read_at = now
            try:
                demand = self.demand()
            except Exception as error:  # noqa: BLE001 - any failure keeps the last level, as the rule 9 reader does.
                logging.getLogger(__name__).warning('Declared demand unavailable: %s', type(error).__name__)
                return self.last
            from .desktop_provider import MEMBER_SIZES
            level = GREEN if budget - demand >= MEMBER_SIZES['small']['guest_mib'] else RED
            if level != self.last:
                logging.getLogger(__name__).warning('Declared memory level: level=%s demand_mib=%d budget_mib=%d',
                                                    NAMES[level], demand, budget)
            self.last = level
            return level

    def rest(self, level, background):
        return None

    def configure_root(self, state, config):
        """Each computer boots its own root drive: the configuration does not change."""
        return None


def host_density(backend, reader=None):
    """docs/editions.md decision 2e: the ``ComputerDensity`` of a host whose launch set none. Only an edition that
    registers no ``density`` extension point value (``workspaces.extensions.provider``, the open edition) takes
    :class:`DeclaredDensity` of ``backend``. The density that a registered value gives for ``backend`` and ``reader``
    must have each member of ``workspaces.edition.ComputerDensity`` as a call; another answer, None too, refuses
    (``EditionRefused``): it never takes the declared density. An application guard."""
    from typing import get_protocol_members
    from .edition import ComputerDensity, EditionRefused
    from .extensions import provider
    extension = provider('density')
    if extension is None:
        return DeclaredDensity(backend)
    density = extension.host_density(backend, reader)
    if any(not callable(getattr(density, name, None)) for name in get_protocol_members(ComputerDensity)):
        raise EditionRefused('The density provider gives no computer density.')
    return density


__all__ = ('DeclaredDensity', 'GREEN', 'YELLOW', 'ORANGE', 'RED', 'host_density')
