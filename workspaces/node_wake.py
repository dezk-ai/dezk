"""Trusted wake seam; a signal grants no authority (ADR 0162)."""
from typing import Protocol
import logging
import threading
import time

from .service_rpc import rpc
from .firecracker import ProviderDenied


class NodeWakeTarget(Protocol):
    def request(self) -> None:
        """Schedule a checked refresh; coalesce signals and grant no authority."""
        ...


class NodeWakeEvent:
    """One pending refresh, including a request received during a fetch."""
    def __init__(self):
        self.event = threading.Event()

    def request(self):
        self.event.set()

    def wait(self, timeout):
        return self.event.wait(timeout)

    def clear(self):
        self.event.clear()


class NodeWakeService:
    def __init__(self, target: NodeWakeTarget, *, publisher_uid):
        if type(publisher_uid) is not int or publisher_uid < 0:
            raise ProviderDenied('Explicit publisher identity required.')
        self.target, self.publisher_uid = target, publisher_uid

    def handle(self, request, uid):
        if type(uid) is not int or uid != self.publisher_uid:
            raise ProviderDenied('Node wake peer denied.')
        if type(request) is not dict or request != {'action': 'node.wake'}:
            raise ProviderDenied('Node wake shape denied.')
        self.target.request()
        return True


class NodeWakeSender:
    """Bounded authenticated RPC on one worker; failures leave recovery polling."""
    def __init__(self, config):
        if (type(config) is not dict or set(config) != {'socket', 'server_uid'}
                or type(config['socket']) is not str or not config['socket']
                or type(config['server_uid']) is not int or config['server_uid'] < 0):
            raise ProviderDenied('Explicit node wake channel required.')
        self.path, self.uid = config['socket'], config['server_uid']
        self.pending, self.stopped = threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self._run, name='node-wake-sender', daemon=True)
        self.thread.start()

    def request(self):
        if not self.stopped.is_set():
            self.pending.set()

    def _run(self):
        while True:
            self.pending.wait()
            self.pending.clear()
            if self.stopped.is_set():
                return
            try:
                result = rpc(self.path, {'action': 'node.wake'}, expected_uid=self.uid,
                             deadline=time.monotonic() + .5, wait=.5, response_limit=1024)
                if result is not True:
                    raise ProviderDenied('Node wake unconfirmed.')
            except Exception as exc:
                logging.getLogger(__name__).warning('Node wake unavailable: %s', type(exc).__name__)

    def close(self):
        self.stopped.set()
        self.pending.set()
        self.thread.join(timeout=2)
        if self.thread.is_alive():
            raise ProviderDenied('Node wake sender did not stop.')
