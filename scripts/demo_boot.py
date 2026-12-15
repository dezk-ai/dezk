"""Initial demo desktop boot, before any user admission or dispatch."""
from uuid import uuid4


def boot_initial_desktop(store, owner):
    state = store.inspect(owner)
    return store.boot(owner, uuid4(), state['generation'])
