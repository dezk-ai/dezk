"""ADR 0021 private content access over the shared node login authority.

An internal change retired the consumer-bound session copies of the old non-node mode.
These are application guards. No guest dispatch, model invocation, issuer
transport, or web API is provided.
"""
from collections import OrderedDict
from .identifiers import json_copy
import math
import threading
import time

from .firecracker import ProviderDenied


class ConversationKeyWindows:
    """ADR 0227 section 1: resolved conversation keys of one content process.

    A window holds bytes and gives no authority: the caller runs the current
    login check before each use. This is an application guard on key load,
    and it adds no boundary. The bytes stay in this process's memory, and
    Python copies are not evidence of zeroization (ADR 0015).
    """
    SECONDS = 600
    LIMIT = 65536

    def __init__(self):
        self.lock = threading.Lock()
        self.held = OrderedDict()
        self.timer = None

    def resolve(self, value, release, expires=None):
        """The key of the checked login ``value``, from its window or from ``release``.

        ``expires`` gives the login's end for a caller whose ``value`` has only a
        short grant's end. It runs after a release, so a window hit costs no read.
        """
        owner = value['owner']
        window = (owner['tenant'], owner['subject'], value['session_digest'],
                  value['session_epoch'], value['permission_revision'])
        with self.lock:
            held = self.held.get(window)
            if held is not None and time.monotonic() < held[0]:
                return held[1]
        try:
            key = release()
        except Exception:
            self.drop(owner['tenant'], owner['subject'])
            raise
        end = value['expires_at'] if expires is None else expires()
        lifetime = min(self.SECONDS, end - time.time_ns() / 1e9)
        if lifetime > 0:
            with self.lock:
                self.held.pop(window, None)
                self.held[window] = (time.monotonic() + lifetime, key)
                while len(self.held) > self.LIMIT:
                    self.held.popitem(last=False)
                self._arm()
        return key

    def drop(self, tenant, subject):
        with self.lock:
            for window in [window for window in self.held if window[:2] == (tenant, subject)]:
                del self.held[window]

    def _arm(self):
        if self.timer is None and self.held:
            wait = min(end for end, _ in self.held.values()) - time.monotonic()
            self.timer = threading.Timer(max(wait, 0), self._sweep)
            self.timer.daemon = True
            self.timer.start()

    def _sweep(self):
        with self.lock:
            self.timer = None
            now = time.monotonic()
            for window in [window for window, held in self.held.items() if held[0] <= now]:
                del self.held[window]
            self._arm()

    def close(self):
        with self.lock:
            self.held.clear()
            if self.timer is not None:
                self.timer.cancel()
                self.timer = None


class ConversationAccess:
    """Repository callbacks bound to one request, never mutable owner-wide state.

    The trusted adapter supplies published envelopes or a shared node reference.
    The key source gives the key of the same login.
    This does not provide an HTTP endpoint or authorize key lifecycle operations.
    """
    def __init__(self, consumer, content, custody, keys, windows=None):
        self.consumer, self.keys, self.windows = consumer, keys, windows
        self.content, self.custody = json_copy(content), json_copy(custody)
        consumer.validate_custody_session(self.content, self.custody)

    def authorize(self, tenant, subject, action, conversation, message=None):
        return self.consumer.authorize(self.content, tenant, subject, action, conversation, message)

    def resolve_key(self, tenant, subject):
        try:
            value = self.consumer.check(self.content)
        except ProviderDenied:
            # A login that fails its check ends the owner's windows at once.
            if self.windows is not None:
                self.windows.drop(tenant, subject)
            raise
        if value['owner']['tenant'] != tenant or value['owner']['subject'] != subject:
            raise ProviderDenied('Private content operation denied.')
        if self.windows is None:
            return self.keys(tenant, subject, access=self.custody)
        # A node reference ends with the node lease (about 30 seconds), and the node
        # publishes no later end of the login, so the window keeps its 10 minutes. Each use
        # runs the check above first, so a kept key never outlives the login's authority.
        return self.windows.resolve(value, lambda: self.keys(tenant, subject, access=self.custody),
                                    lambda: math.inf)
