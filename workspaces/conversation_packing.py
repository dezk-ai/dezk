"""Packed conversation turns without a key (ADR 0229 amendment of 2026-11-03).

The content service packs each finished member turn into one `packed_turns` record
24 hours after its `turn.finished` activity. A background pass holds no content key,
so it moves each encrypted piece unchanged: its nonce, its ciphertext, and the
original row number, kind and sequence that its associated data binds. Nothing is
compressed or decrypted. The former rows that the directory names leave 24 hours
after the pack; readers read packed turns through the PostgreSQL records adapter.
This is application code in the content service, not a boundary.
"""
import json
import logging
import threading
import time

from .firecracker import ProviderDenied

PACK_AGE_SECONDS = 24 * 60 * 60  # a turn is packed 24 hours after it finishes
PASS_INTERVAL_SECONDS = 60 * 60  # at most one pass an hour
# The first pass runs soon after start: an install can restart more often than once an hour (2026-11-03).
FIRST_PASS_SECONDS = 5 * 60
PASS_SECONDS = 60.0  # time cap of one pass; the next pass continues
TENANT_BATCH = 64
TURN_BATCH = 64
FRAME_REFUSAL = 'Packed conversation turn is malformed.'


def pack_frame(rows):
    """The directory and frame of content rows (id, kind, sequence, nonce, ciphertext) in row order.

    The directory is JSON rows [id, kind, sequence, nonce hex, offset, length]; the frame is
    the ciphertexts in that order."""
    directory, parts, previous, offset = [], [], 0, 0
    for row_id, kind, sequence, nonce, ciphertext in rows:
        nonce, ciphertext = bytes(nonce), bytes(ciphertext)
        if (type(row_id) is not int or row_id <= previous or type(kind) is not str or not kind
                or type(sequence) is not int or sequence < 0 or len(nonce) != 12 or not ciphertext):
            raise ProviderDenied(FRAME_REFUSAL)
        directory.append([row_id, kind, sequence, nonce.hex(), offset, len(ciphertext)])
        parts.append(ciphertext)
        previous, offset = row_id, offset + len(ciphertext)
    if not directory:
        raise ProviderDenied(FRAME_REFUSAL)
    return json.dumps(directory, separators=(',', ':')), b''.join(parts)


class PackSweep:
    """At most one bounded pass an hour over the content namespaces, with no content key."""

    def __init__(self, service, *, clock=time.time, monotonic=time.monotonic):
        self.service, self.clock, self.monotonic = service, clock, monotonic
        self.stop, self.thread, self.after = threading.Event(), None, ''

    def start(self):
        if self.thread is not None:
            raise ProviderDenied('Conversation pack sweep already started.')
        self.thread = threading.Thread(target=self._run, name='conversation-pack', daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout=5)

    def _run(self):
        wait = FIRST_PASS_SECONDS
        while not self.stop.wait(wait):
            wait = PASS_INTERVAL_SECONDS
            try:
                self.pass_once()
            except (ProviderDenied, OSError, ValueError, TimeoutError):
                logging.getLogger(__name__).warning('Conversation pack pass remains pending.')

    def pass_once(self):
        """Pack the finished turns older than 24 hours, tenant by tenant, until the time cap."""
        deadline, cutoff, packed = self.monotonic() + PASS_SECONDS, self.clock() - PACK_AGE_SECONDS, 0
        tenants = self.service.content_tenants(after=self.after, limit=TENANT_BATCH)
        if not tenants:
            self.after = ''
            tenants = self.service.content_tenants(after='', limit=TENANT_BATCH)
        for tenant in tenants:
            if self.stop.is_set() or self.monotonic() >= deadline:
                break
            store = self.service.open_conversation(tenant, authorize=lambda *args: False,
                                                   resolve_key=lambda *args: None)
            try:
                packed += store.pack_finished_turns(cutoff, deadline=deadline, monotonic=self.monotonic)
                # The former rows leave 24 hours after the pack (step 3 of an internal issue).
                store.remove_packed_rows(cutoff, deadline=deadline, monotonic=self.monotonic)
            finally:
                store.close()
            self.after = tenant
        return packed


def start_sweep(service, closing, stop):
    """Start the hourly pack for a content service with a PostgreSQL store, closed by ``closing``.
    Both content service entry points call it (the bot authority service serves each install)."""
    if getattr(service, 'role', None) != 'content' or getattr(service, 'content_factory', None) is None or stop.requested:
        return None
    sweep = PackSweep(service)
    sweep.start()
    closing.callback(sweep.close)
    return sweep
