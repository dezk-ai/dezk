"""Fakes for the ADR 0138 seams; an application test double, not a guest or a wake path.

`FakeAppGuest` stands in for the guest relay: each published port maps to an
asyncio handler that receives the stream after the relay's `connected` reply.
`FakeAppWake` stands in for the wake path with a scripted state per owner.
"""

import asyncio

from workspaces.app_contract import AppUnavailable, checked_relay_request


class FakeAppGuest:
    def __init__(self):
        self.handlers = {}
        self.generation = 1
        self.opened = []
        self.refuse = None
        self.halted = []
        self._servers = []

    def serve(self, port, handler):
        """`handler(reader, writer)` answers one stream on `port`, like an app in the guest."""
        self.handlers[port] = handler

    async def open(self, owner, generation, port, command, cwd):
        checked_relay_request({'schema': 1, 'port': port, 'command': command, 'cwd': cwd})
        self.opened.append((owner['workspace'], generation, port, tuple(command), cwd))
        if generation != self.generation:
            raise AppUnavailable('guest')
        if self.refuse is not None or port not in self.handlers:
            raise AppUnavailable('guest')
        handler = self.handlers[port]
        server = await asyncio.start_server(handler, '127.0.0.1', 0)
        self._servers.append(server)
        host, bound = server.sockets[0].getsockname()[:2]
        return await asyncio.open_connection(host, bound)

    async def halt(self, owner, port):
        """The app on `port` stops serving; `idle` when nothing served it."""
        self.halted.append((owner['workspace'], port))
        return 'stopped' if self.handlers.pop(port, None) is not None else 'idle'

    async def close(self):
        for server in self._servers:
            server.close()
            await server.wait_closed()
        self._servers.clear()


class FakeAppWake:
    def __init__(self, generation=1):
        self.generation = generation
        self.asleep = False
        self.wake_seconds = 0.0
        self.refuse = None
        self.wakes = []
        self.standing = []

    async def ensure_running(self, owner, app, standing=None):
        self.standing.append(standing)
        if self.refuse is not None:
            raise AppUnavailable(self.refuse)
        if self.asleep:
            self.wakes.append((owner['workspace'], app))
            await asyncio.sleep(self.wake_seconds)
            self.asleep = False
            self.generation += 1
        return self.generation
