"""Django connection lifetime for complete, owned synchronous worker tasks.

This application guard does not own explicit service psycopg connections.
Callbacks must finish their transactions before returning.
"""
import asyncio

from django.conf import settings
from django.db import close_old_connections, connections


def _database_task(function, args, kwargs):
    if not settings.configured:
        return function(*args, **kwargs)
    try:
        close_old_connections()
        return function(*args, **kwargs)
    finally:
        # ConnectionHandler is thread-local. Closing in the event loop would
        # leave the executor thread's connection open after request cleanup.
        connections.close_all()


async def database_task(function, /, *args, **kwargs):
    """Keep context propagation and cancellation behavior of asyncio.to_thread."""
    return await asyncio.to_thread(_database_task, function, args, kwargs)
