"""Bounded in-memory token buckets for the inbound app edge (ADR 0138).

Each key holds a bucket that refills at `rate` tokens per second up to `burst`.
The table is bounded: when it is full, the longest-idle full buckets are dropped,
because a full bucket is what a new key would get anyway. This is an application
guard in one process; it does not coordinate across hosts.
"""

import time


class TokenBuckets:
    def __init__(self, rate, burst, *, limit=100_000, clock=time.monotonic):
        if rate <= 0 or burst < 1 or limit < 1:
            raise ValueError('Invalid token bucket bounds.')
        self.rate, self.burst, self.limit, self.clock = float(rate), float(burst), limit, clock
        self.buckets = {}

    def _level(self, key, now):
        tokens, seen = self.buckets.get(key, (self.burst, now))
        return min(self.burst, tokens + (now - seen) * self.rate)

    def take(self, key):
        """Spend one token for `key`; False when the bucket is empty."""
        now = self.clock()
        tokens = self._level(key, now)
        if tokens < 1:
            self.buckets[key] = (tokens, now)
            return False
        if key not in self.buckets and len(self.buckets) >= self.limit:
            self._trim(now)
            if len(self.buckets) >= self.limit:
                return False
        self.buckets[key] = (tokens - 1, now)
        return True

    def _trim(self, now):
        full = [key for key in self.buckets if self._level(key, now) >= self.burst]
        for key in full:
            del self.buckets[key]
