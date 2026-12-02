"""Async desktop admission application guard; no channel fencing receipt."""
import asyncio
from copy import deepcopy

from .conversations import identifier
from .admission_owner import owner_checked
from .firecracker import ProviderDenied


def check(queue, binding, claim):
    if (type(claim) is not dict
            or not {'owner', 'generation', 'slot', 'kind', 'context'} <= set(claim)
            or set(claim) - {'owner', 'generation', 'slot', 'kind', 'context', 'channel_class'}
            or claim['kind'] != 'desktop' or claim['context'] is not None
            or claim.get('channel_class', 'exclusive') != 'exclusive'
            or type(claim['generation']) is not int or claim['generation'] < 1
            or type(binding) is not dict or binding.get('owner') != claim['owner']):
        raise ProviderDenied('Exact desktop activation claim required.')
    owner_checked(claim['owner'])
    identifier(claim['slot'])
    channel = queue.channel(claim['owner'], 'desktop')
    if (channel is None or any(channel[key] != claim[key] for key in ('owner', 'generation', 'slot', 'kind'))
            or queue.current_generation(claim['owner']) != claim['generation']):
        raise ProviderDenied('Desktop activation no longer admitted.')
    queue.check(claim['owner'], 'acquire-desktop')


def begin(admission, binding, claim):
    queue = admission.queue(binding)
    gate = None
    try:
        gate = queue.fleet_lock(blocking=False)
        if gate.__enter__() is not True:
            raise ProviderDenied('Desktop fleet activation unavailable during drain.')
        with queue.transaction():
            check(queue, binding, claim)
            fleet = queue._fleet_state()
        result = gate, queue.database_binding, fleet['identity']
        queue.close()
        return result
    except BaseException:
        if gate is not None:
            gate.__exit__(None, None, None)
        queue.close()
        raise


def finish(admission, binding, claim, identity):
    queue = admission.queue(binding)
    try:
        if queue.database_binding != identity[0] or queue._fleet_state()['identity'] != identity[1]:
            raise ProviderDenied('Desktop activation database changed.')
        with queue.transaction():
            check(queue, binding, claim)
    finally:
        queue.close()


async def settled(task):
    """Join protected work even after repeated caller cancellation."""
    canceled = False
    while not task.done():
        try:
            # asyncio.wait never propagates caller cancellation into task.
            # Unlike a canceled shield future, it does not separately log the
            # callback's exception before this helper retrieves that outcome.
            await asyncio.wait({task})
        except asyncio.CancelledError:
            canceled = True
        except BaseException:
            break
    try:
        result = task.result()
    except BaseException:
        if canceled:
            raise asyncio.CancelledError from None
        raise
    return result, canceled


async def activate(admission, binding, claim, effect):
    binding, claim = deepcopy(binding), deepcopy(claim)
    if not callable(effect):
        raise ProviderDenied('Trusted desktop setup callback required.')
    entry = asyncio.create_task(asyncio.to_thread(begin, admission, binding, claim))
    token, canceled = await settled(entry)
    gate, database, identity = token
    try:
        if canceled:
            raise asyncio.CancelledError
        # The private callback task records completed placement and transport
        # outcomes before the canceled caller can start attachment cleanup.
        result, canceled = await settled(asyncio.create_task(effect()))
        if canceled:
            raise asyncio.CancelledError
        _, canceled = await settled(asyncio.create_task(asyncio.to_thread(
            finish, admission, binding, claim, (database, identity))))
        if canceled:
            raise asyncio.CancelledError
        return result
    finally:
        gate.__exit__(None, None, None)
