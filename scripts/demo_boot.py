"""Initial demo desktop boot, before any user admission or dispatch."""
import logging
from uuid import uuid4


def boot_initial_desktop(store, owner):
    return boot_first(store, owner, store.inspect(owner)['generation'])


def boot_first(store, owner, generation, **options):
    """Boot a computer that no turn owns yet, and fence it when the boot fails.

    The stop of a turn fences a boot that fails later. This boot comes before any turn has claimed the computer,
    so a failed one stayed ``starting``, and the host counted it against its limit of computers that start."""
    command = uuid4()
    try:
        return store.boot(owner, command, generation, **options)
    except Exception:
        try:
            state = store.inspect(owner)
            if (state['state'] == 'starting' and state['generation'] == generation + 1
                    and state.get('last_command') == str(command)):
                store.stop(owner, state['generation'])
        except Exception as exc:
            logging.getLogger(__name__).warning('Failed first boot not fenced: %s', type(exc).__name__)
        raise
