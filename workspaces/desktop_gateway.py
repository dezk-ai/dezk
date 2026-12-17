"""Independent synthetic desktop gateway under ADR 0019.

Published authentication is an application guard. This service reads no Django
state and selects no destination from browser input. RFB attachment is bounded;
it does not audit the semantics of keyboard or website actions.
"""
import asyncio
import copy
import hashlib
import hmac
import inspect
import json
import logging
import math
import os
from pathlib import Path
import secrets
import time
from typing import Callable, NamedTuple
from uuid import UUID

from aiohttp import WSMsgType, web

from .dispatch_queue import RetirementPending
from .desktop_handoff_contract import ticket_request_checked
from .desktop_rfb import RFBFilter, RFBRejected
from .errors import ProviderDenied
from .unix_peer import peer_uid

RELEASE_RECEIPT_TTL = 30
MAX_RELEASE_RECEIPTS = 4096
# ADR 0110 (2026-11-14): input returns this long after an agent step deadline the step did not release.
INPUT_LOCK_GRACE_SECONDS = 5


class AuthorityRegistry:
    """Trusted publisher interface, not a browser identity-selection API."""
    def __init__(self):
        self.sessions = {}
        self.revoked = set()
        self.revision = 0

    @staticmethod
    def digest_checked(digest):
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
            raise ProviderDenied('Invalid session digest.')
        return digest

    def publish(self, record):
        fields = {'session_digest', 'csrf', 'owner', 'epoch', 'policy_revisions', 'deadline'}
        if not isinstance(record, dict) or set(record) != fields:
            raise ProviderDenied('Invalid session publication.')
        digest = self.digest_checked(record['session_digest'])
        if digest in self.revoked or (digest not in self.sessions and len(self.sessions) + len(self.revoked) >= 4096):
            raise ProviderDenied('Session publication unavailable.')
        owner = record['owner']
        if not isinstance(owner, dict) or set(owner) != {'tenant', 'subject', 'workspace'}:
            raise ProviderDenied('Invalid session owner.')
        for value in owner.values():
            if str(UUID(value)) != value:
                raise ProviderDenied('Invalid owner identifier.')
        if type(record['epoch']) is not int or record['epoch'] < 1:
            raise ProviderDenied('Invalid session epoch.')
        revisions = record['policy_revisions']
        if not isinstance(revisions, dict) or not revisions or len(revisions) > 16 or any(
                not isinstance(k, str) or not 0 < len(k) <= 64 or type(v) is not int or v < 0
                for k, v in revisions.items()):
            raise ProviderDenied('Invalid policy revisions.')
        if not isinstance(record['csrf'], str) or not record['csrf'].isascii() or not 16 <= len(record['csrf']) <= 256:
            raise ProviderDenied('Invalid CSRF binding.')
        deadline = record['deadline']
        if type(deadline) not in (int, float) or not math.isfinite(deadline) or not time.time() < deadline <= time.time() + 3600:
            raise ProviderDenied('Invalid authority deadline.')
        old = self.sessions.get(digest)
        if old and record['epoch'] < old['epoch']:
            raise ProviderDenied('Session publication regressed.')
        if old and (old['owner'] != owner and record['epoch'] <= old['epoch']):
            raise ProviderDenied('Owner change requires a new session epoch.')
        if old and old['owner'] == owner and any(revisions.get(key, -1) < value for key, value in old['policy_revisions'].items()):
            raise ProviderDenied('Policy publication regressed.')
        self.revision += 1
        self.sessions[digest] = {**copy.deepcopy(record), '_revision': self.revision}
        return True

    def revoke(self, digest):
        self.digest_checked(digest)
        if digest not in self.sessions and len(self.sessions) + len(self.revoked) >= 4096:
            # A full registry already refuses every unknown session publication.
            return
        self.sessions.pop(digest, None)
        self.revoked.add(digest)

    def lookup(self, cookie):
        if not isinstance(cookie, str) or not cookie or len(cookie) > 4096:
            raise ProviderDenied('Authentication required.')
        return self.session(hashlib.sha256(cookie.encode()).hexdigest())

    def session(self, digest):
        record = self.sessions.get(self.digest_checked(digest))
        if record is None or record['deadline'] <= time.time():
            raise ProviderDenied('Authentication expired.')
        return copy.deepcopy(record)

    def current(self, binding):
        value = self.sessions.get(binding['session_digest'])
        return value is not None and value['_revision'] == binding['_revision'] and value['deadline'] > time.time()


async def invoke(backend, method, *args):
    function = getattr(backend, method)
    if inspect.iscoroutinefunction(function):
        return await function(*args)
    return await asyncio.to_thread(function, *args)


class Attachment:
    def __init__(self, binding):
        self.binding = binding
        self.ticket = secrets.token_urlsafe(32)  # Never sent to browser or logs.
        self.placement = None
        self.reservation = None
        self.admission_claim = None
        self.window_policy = None
        self.window_policy_finished = False
        self.expires = time.monotonic() + 30
        self.consumed = False
        self.open_attempted = False
        self.prepare_attempted = False
        self.ws = None
        self.writer = None
        self.release_origin = None
        self.closed = False
        self.confirmed = False
        self.pointer = None
        # ADR 0110 (2026-11-14): the stream's filter, and the timer that returns input after an agent step.
        self.filter = None
        self.lock_release = None
        self.close_failures = set()  # Reasons already logged for an unconfirmed close.
        self.close_lock = asyncio.Lock()
        self.backend_lock = asyncio.Lock()


def allowed_origins(origin):
    """The exact browser origins a gateway accepts: one string, or a closed list of them.

    A published fixture may be reached at its local origin and at one public
    hostname in front of it; both are exact matches, never a prefix or a pattern.
    """
    origins = (origin,) if isinstance(origin, str) else tuple(origin or ())
    if not origins or any(not isinstance(o, str) or not o.startswith('https://') or o.endswith('/')
                          for o in origins):
        raise ProviderDenied('Invalid gateway origin.')
    return origins


class Gateway:
    def __init__(self, registry, backend, origin, cookie_name, *, admission=None):
        self.admission = admission
        self.registry, self.backend = registry, backend
        self.origins, self.cookie_name = allowed_origins(origin), cookie_name
        self.attachments = {}
        self.owners = {}
        self.release_receipts = {}

    def watch_cursor(self, owner, generation):
        """Read display state only from this exact live controller binding."""
        from .desktop_cursor_contract import CursorState
        if (not isinstance(owner, dict) or set(owner) != {'tenant', 'subject', 'workspace'}
                or any(type(value) is not str for value in owner.values())
                or type(generation) is not int or generation < 1):
            return None
        key = tuple(owner[name] for name in ('tenant', 'subject', 'workspace'))
        attachment = self.owners.get(key)
        if (attachment is None or attachment.closed or not attachment.consumed
                or attachment.binding['owner'] != owner or attachment.placement is None
                or attachment.placement.get('generation') != generation
                or time.monotonic() >= attachment.expires
                or time.time() >= attachment.binding['deadline']):
            return None
        return CursorState(*(attachment.pointer or (None, None)))

    def new_attachment(self, binding):
        return Attachment(binding)

    async def input_lock(self, owner, generation, held, deadline, run=None):
        """Hold or return the member's desktop input for one agent browser step (ADR 0110, 2026-11-14).

        While held, the stream drops keyboard, pointer and clipboard input as a watch view does,
        and the display stays live. Input already written reaches the guest before the step starts.
        The lock returns by itself at the deadline plus a grace period. With no open stream there
        is no member input to hold. This is an application guard, not an operating-system boundary.
        """
        try:
            valid_run = run is None or type(run) is str and str(UUID(run)) == run
        except ValueError:
            valid_run = False
        if (not isinstance(owner, dict) or set(owner) != {'tenant', 'subject', 'workspace'}
                or any(type(value) is not str for value in owner.values())
                or type(generation) is not int or generation < 1 or type(held) is not bool
                or type(deadline) not in (int, float) or not math.isfinite(deadline) or not valid_run):
            raise ProviderDenied('Invalid desktop input lock.')
        key = tuple(owner[name] for name in ('tenant', 'subject', 'workspace'))
        attachment = self.owners.get(key)
        if (attachment is None or attachment.closed or attachment.filter is None or attachment.ws is None
                or attachment.binding['owner'] != owner or attachment.placement is None
                or attachment.placement.get('generation') != generation):
            return {'held': held, 'attached': False}
        if attachment.lock_release is not None:
            attachment.lock_release.cancel()
            attachment.lock_release = None
        attachment.filter.view_only = held
        if held:
            if attachment.writer is not None:
                released = attachment.filter.release_input()
                if released:
                    attachment.writer.write(released)
                await asyncio.wait_for(attachment.writer.drain(), 2)
            delay = max(0.0, deadline - time.time()) + INPUT_LOCK_GRACE_SECONDS
            loop = asyncio.get_running_loop()
            attachment.lock_release = loop.call_later(
                delay, lambda: loop.create_task(self.input_lock(owner, generation, False, deadline)))
        try:
            # The run is a lookup key for Take control, which cancels it; it grants nothing.
            notice = {'type': 'input-lock', 'held': held, **({'run': run} if held and run else {})}
            await asyncio.wait_for(attachment.ws.send_str(json.dumps(notice)), 2)
        except (ConnectionError, RuntimeError, TimeoutError):
            pass  # The page's view may be closing; the lock itself is in force.
        return {'held': held, 'attached': True}

    async def release_input_lock(self, owner):
        """Return the member's input at once after their Take control (ADR 0110, 2026-11-14)."""
        key = tuple(owner[name] for name in ('tenant', 'subject', 'workspace'))
        attachment = self.owners.get(key)
        if (attachment is None or attachment.filter is None or not attachment.filter.view_only
                or attachment.placement is None or attachment.binding['owner'] != owner):
            return False
        await self.input_lock(owner, attachment.placement['generation'], False, time.time())
        return True

    def input_received(self, attachment):
        pass

    def placement_ready(self, attachment):
        pass

    async def registry_call(self, method, *args):
        """Call the authority registry without stalling the event loop. The
        node registry answers over a socket (``blocking``); every attached
        desktop's stream and the monitor share this loop, so its calls run in
        a worker thread. The in-process registry is a dictionary read
        and stays on the loop."""
        call = getattr(self.registry, method)
        if getattr(self.registry, 'blocking', False):
            return await asyncio.to_thread(call, *args)
        return call(*args)

    async def authenticate(self, request, csrf=False):
        if request.headers.get('Origin') not in self.origins or request.query_string:
            raise web.HTTPForbidden()
        try:
            binding = await self.registry_call('lookup', request.cookies.get(self.cookie_name))
        except ProviderDenied:
            raise web.HTTPForbidden() from None
        if csrf and not hmac.compare_digest(request.headers.get('X-CSRFToken', ''), binding['csrf']):
            raise web.HTTPForbidden()
        return binding

    async def authenticate_release(self, request):
        """Bind a cleanup retry to an exact process-local attachment or receipt."""
        try:
            return await self.authenticate(request, csrf=True)
        except web.HTTPForbidden:
            pass
        if request.headers.get('Origin') not in self.origins or request.query_string:
            raise web.HTTPForbidden()
        cookie = request.cookies.get(self.cookie_name)
        if not isinstance(cookie, str) or not cookie or len(cookie) > 4096:
            raise web.HTTPForbidden()
        digest = hashlib.sha256(cookie.encode()).hexdigest()
        attachment = self.attachments.get(digest)
        receipt = self.release_receipts.get(digest)
        if receipt is not None and receipt['expires'] <= time.monotonic():
            self.release_receipts.pop(digest, None)
            receipt = None
        binding = receipt['binding'] if receipt is not None and receipt['origin'] == request.headers['Origin'] else None
        if (binding is None and attachment is not None and attachment.closed and not attachment.confirmed
                and attachment.release_origin == request.headers['Origin']):
            binding = attachment.binding
        if binding is None:
            raise web.HTTPForbidden()
        if not hmac.compare_digest(request.headers.get('X-CSRFToken', ''), binding['csrf']):
            raise web.HTTPForbidden()
        return binding

    def record_release_receipt(self, attachment):
        """Retain bounded availability evidence; process loss discards it."""
        if attachment.release_origin is None:
            return
        now = time.monotonic()
        for digest, receipt in tuple(self.release_receipts.items()):
            if receipt['expires'] <= now:
                self.release_receipts.pop(digest, None)
        digest = attachment.binding['session_digest']
        if digest not in self.release_receipts and len(self.release_receipts) >= MAX_RELEASE_RECEIPTS:
            return
        self.release_receipts[digest] = {
            'binding': copy.deepcopy(attachment.binding),
            'origin': attachment.release_origin,
            'expires': now + RELEASE_RECEIPT_TTL,
        }

    async def body(self, request, *, ticket=False):
        if request.content_type != 'application/json':
            raise web.HTTPBadRequest()
        try:
            value = await request.json()
        except (ValueError, UnicodeError):
            raise web.HTTPBadRequest() from None
        if ticket:
            try:
                return ticket_request_checked(value)
            except ProviderDenied:
                raise web.HTTPBadRequest() from None
        if value != {}:
            raise web.HTTPBadRequest()

    async def valid(self, attachment):
        if (attachment.closed or not await self.registry_call('current', attachment.binding)
                or time.monotonic() >= attachment.expires):
            return False
        if attachment.placement is None:
            return True  # Admission is still serialized under backend_lock.
        async with attachment.backend_lock:
            current = await invoke(self.backend, 'current', attachment.placement, attachment.binding)
            return (current is True and not attachment.closed
                    and await self.registry_call('current', attachment.binding)
                    and time.monotonic() < attachment.expires)

    async def retire_admission(self, attachment, cleanup_confirmed, receipt=None):
        """Bound reconciliation after exact host cleanup completes.

        The independent fence observer can briefly lag the controller's
        completed cleanup receipt.
        Permanent or unproven failures still leave the slot reserved.
        """
        attempts = 10 if cleanup_confirmed else 1
        for attempt in range(attempts):
            try:
                if receipt is None:
                    return await invoke(self.admission, 'retire', attachment.admission_claim) is True
                return await invoke(self.admission, 'retire', attachment.admission_claim, receipt) is True
            except RetirementPending:
                if attempt + 1 == attempts:
                    raise
                await asyncio.sleep(.05)

    async def retirement_scope(self, attachment):
        if self.admission is None or not hasattr(self.admission, 'retirement_scope'):
            return 'generation'
        return await invoke(self.admission, 'retirement_scope', attachment.admission_claim)

    def close_incomplete(self, attachment, step, exc):
        """Record why a close left the slot reserved, once per distinct reason.

        The monitor retries an unconfirmed close every tenth of a second, so the
        first failure of each kind is logged and repeats are not. The closed
        diagnostic code and exception class only; never a host message or payload.
        On iteration 177 (2026-09-23) these paths swallowed every reason.
        """
        from .denials import from_exception
        reason = (step, type(exc).__name__, from_exception(exc)['code'])
        if reason not in attachment.close_failures:
            attachment.close_failures.add(reason)
            logging.getLogger(__name__).warning('Desktop close incomplete: %s:%s:%s', *reason)

    async def recover_unplaced(self, attachment):
        """Retry uncertain opens through the exact durable admission guard."""
        if (attachment.open_attempted and attachment.placement is None
                and self.admission is not None and attachment.admission_claim is not None
                and hasattr(self.admission, 'recover_unplaced')):
            return await invoke(self.admission, 'recover_unplaced', attachment.admission_claim) is True
        return False

    async def close(self, attachment):
        async with attachment.close_lock:
            if attachment.closed:
                if (not attachment.confirmed and self.admission is not None
                        and attachment.admission_claim is not None):
                    try:
                        async with attachment.backend_lock:
                            cleanup_confirmed = False
                            receipt = None
                            if attachment.placement is not None:
                                try:
                                    # Retry cleanup of this exact placement. A
                                    # guardian fence alone may leave the host
                                    # journal awaiting its stopped transition.
                                    scope = await self.retirement_scope(attachment)
                                    if scope == 'channel':
                                        receipt = await invoke(self.backend, 'close_channel',
                                            attachment.placement, attachment.admission_claim)
                                        cleanup_confirmed = receipt is not None
                                    else:
                                        cleanup_confirmed = await invoke(
                                            self.backend, 'close', attachment.placement) is True
                                except Exception as exc:
                                    # Retirement still needs independent proof.
                                    self.close_incomplete(attachment, 'host-close', exc)
                            elif attachment.prepare_attempted and not attachment.open_attempted:
                                await invoke(self.admission, 'abort', attachment.admission_claim)
                            elif attachment.open_attempted:
                                cleanup_confirmed = await self.recover_unplaced(attachment)
                            attachment.confirmed = await self.retire_admission(
                                attachment, cleanup_confirmed, receipt)
                    except Exception as exc:
                        self.close_incomplete(attachment, 'retire', exc)
                        return False
                    if attachment.confirmed:
                        self.record_release_receipt(attachment)
                        key = tuple(attachment.binding['owner'][k] for k in ('tenant', 'subject', 'workspace'))
                        self.attachments.pop(attachment.binding['session_digest'], None)
                        self.owners.pop(key, None)
                return attachment.confirmed
            logging.getLogger(__name__).info('Desktop closing: %s',
                getattr(attachment, 'end_reason', None) or 'transport-ended')
            attachment.closed = True
            if attachment.writer:
                attachment.writer.close()
            confirmed = False
            async with attachment.backend_lock:
                receipt = None
                if attachment.placement is not None:
                    try:
                        scope = await self.retirement_scope(attachment)
                        if scope == 'channel':
                            receipt = await invoke(self.backend, 'close_channel',
                                attachment.placement, attachment.admission_claim)
                            confirmed = receipt is not None
                        else:
                            confirmed = await invoke(self.backend, 'close', attachment.placement) is True
                    except Exception as exc:
                        # Independent supervisor remains responsible for fencing.
                        self.close_incomplete(attachment, 'host-close', exc)
                else:
                    confirmed = not attachment.open_attempted
                    if (attachment.prepare_attempted and not attachment.open_attempted
                            and self.admission is not None and attachment.admission_claim is not None):
                        try:
                            await invoke(self.admission, 'abort', attachment.admission_claim)
                        except Exception:
                            confirmed = False
                if self.admission is not None and attachment.admission_claim is not None:
                    try:
                        if attachment.placement is None and attachment.open_attempted:
                            confirmed = await self.recover_unplaced(attachment)
                        # Independent proof is required even after backend.close
                        # returns success, and after an open reply was lost.
                        confirmed = await self.retire_admission(attachment, confirmed, receipt)
                    except Exception as exc:
                        self.close_incomplete(attachment, 'retire', exc)
                        confirmed = False
                if attachment.reservation is not None:
                    try:
                        await invoke(self.backend, 'finish', attachment.reservation, 'termination', attachment.placement, confirmed)
                    except Exception:
                        pass  # No audit acknowledgment or semantic outcome is invented.
            if attachment.ws is not None and attachment.ws.prepared:
                reason = getattr(attachment, 'end_reason', None) or 'session-ended'
                await attachment.ws.close(code=1000, message=reason.encode('ascii'))
            attachment.confirmed = confirmed
            key = tuple(attachment.binding['owner'][k] for k in ('tenant', 'subject', 'workspace'))
            if confirmed:
                self.record_release_receipt(attachment)
                self.attachments.pop(attachment.binding['session_digest'], None)
                self.owners.pop(key, None)
            # Unconfirmed fencing retains the owner slot until process replacement
            # and backend admission must still establish a fenced generation.
            return confirmed

    async def activate_desktop(self, attachment, effect):
        if self.admission is None:
            return await effect()
        return await self.admission.activate(
            attachment.binding, attachment.admission_claim, effect)

    async def ticket(self, request):
        binding = await self.authenticate(request, csrf=True)
        takeover = await self.body(request, ticket=True)
        digest = binding['session_digest']
        key = tuple(binding['owner'][k] for k in ('tenant', 'subject', 'workspace'))
        if digest in self.attachments:
            raise web.HTTPConflict(text='Desktop control is already reserved.')
        previous = self.owners.get(key)
        if previous is not None:
            if not takeover:
                raise web.HTTPConflict(text='Desktop control is already reserved.')
            previous.end_reason = 'taken-over'
            try:
                retired = await self.close(previous)
            except Exception:
                retired = False
            if not retired:
                raise web.HTTPServiceUnavailable(text='Desktop retirement pending.')
            try:
                current = await self.registry_call('current', binding)
            except ProviderDenied:
                current = False
            if not current:
                raise web.HTTPForbidden()
        # A competing explicit request may have claimed this owner while the
        # exact previous attachment was fencing. Never close that successor.
        if key in self.owners or len(self.owners) >= 8:
            raise web.HTTPConflict(text='Desktop control is already reserved.')
        try:
            attachment = self.new_attachment(binding)
            attachment.release_origin = request.headers['Origin']
        except ProviderDenied:
            raise web.HTTPServiceUnavailable(text='Desktop admission unavailable.') from None
        # A stable Django session can admit a later attachment.  Its exact
        # binding supersedes any process-local terminal receipt for the same
        # cookie digest before the successor becomes reachable.
        self.release_receipts.pop(digest, None)
        self.attachments[digest] = attachment
        self.owners[key] = attachment
        admitted = False
        stage = 'audit-reserve'
        try:
            async def admit_ticket():
                nonlocal stage, admitted
                async with attachment.backend_lock:
                    attachment.reservation = await invoke(self.backend, 'reserve', binding)
                    if not await self.registry_call('current', binding):
                        raise ProviderDenied('Session changed during admission.')
                    if self.admission is not None:
                        stage = 'slot-acquire'
                        attachment.admission_claim = await invoke(self.admission, 'acquire', binding)
                        stage = 'window-policy'
                        attachment.window_policy = await invoke(
                            self.admission, 'admit_window', binding,
                            attachment.admission_claim)
                        attachment.prepare_attempted = True
                        stage = 'host-prepare'
                        attachment.admission_claim = await invoke(self.admission, 'prepare', binding, attachment.admission_claim)
                        stage = 'source-recheck'
                        if not await self.registry_call('current', binding):
                            raise ProviderDenied('Session changed during workspace preparation.')
                    async def open_window():
                        nonlocal stage
                        attachment.open_attempted = True
                        stage = 'window-open'
                        placement = await invoke(self.backend, 'open', binding)
                        attachment.placement = placement
                        if self.admission is not None:
                            stage = 'placement-check'
                            self.admission.placement(attachment.admission_claim, placement)
                        stage = 'renewal-binding'
                        self.placement_ready(attachment)
                        if (placement['owner'] != binding['owner'] or type(placement['generation']) is not int
                                or placement['generation'] < 1 or str(UUID(placement['window'])) != placement['window']
                                or type(placement['deadline']) not in (int, float) or not math.isfinite(placement['deadline'])):
                            raise ProviderDenied('Invalid trusted placement.')
                        attachment.expires = min(attachment.expires, placement['deadline'],
                                                 time.monotonic() + binding['deadline'] - time.time())
                        await invoke(self.backend, 'finish', attachment.reservation, 'admission', placement, True)
                        if self.admission is not None:
                            stage = 'window-policy-finish'
                            await invoke(
                                self.admission, 'finish_window', attachment.admission_claim,
                                attachment.window_policy, 'confirmed', placement)
                            attachment.window_policy_finished = True
                    await self.activate_desktop(attachment, open_window)
                    admitted = True
                if not await self.valid(attachment):
                    raise ProviderDenied('Desktop authority expired.')
                return web.json_response({'ready': True, 'expires_in': max(0, attachment.expires - time.monotonic())})
            from .desktop_activation import settled
            result, canceled = await settled(asyncio.create_task(admit_ticket()))
            if canceled:
                raise asyncio.CancelledError
            return result
        except BaseException as exc:
            reasons = {'Session changed during workspace preparation.': 'session-changed',
                'Session changed during admission.': 'session-changed',
                'Interactive desktop requires a desktop generation.': 'desktop-generation-required',
                'The current workspace window is busy.': 'window-busy',
                'Host service denied the operation.': 'host-denied',
                'Host service unavailable.': 'host-unavailable',
                'Previous host generation is not fenced.': 'prior-generation',
                'Prepared host generation conflicts.': 'prepared-generation',
                'Prepared desktop authority is not ready.': 'readiness-pending',
                'Prepared desktop authority changed during admission.': 'readiness-changed'}
            reason = reasons.get(str(exc), 'denied')
            # reserve() first checks supervisor readiness, before reserving any
            # audit capacity. Report that known preflight separately so normal
            # lease retirement is not mistaken for an audit-service failure.
            if stage == 'audit-reserve' and reason in {'readiness-pending', 'readiness-changed'}:
                stage = 'host-readiness'
            logging.getLogger(__name__).warning('Desktop admission failed: %s:%s:%s',
                stage, type(exc).__name__, reason)
            if attachment.reservation is not None and not admitted:
                try:
                    await invoke(self.backend, 'finish', attachment.reservation, 'admission', attachment.placement, False)
                except Exception:
                    pass
            if (self.admission is not None and attachment.window_policy is not None
                    and not attachment.window_policy_finished):
                try:
                    outcome = ('confirmed' if attachment.placement is not None
                               else 'unknown' if attachment.open_attempted
                               else 'canceled')
                    await invoke(
                        self.admission, 'finish_window', attachment.admission_claim,
                        attachment.window_policy, outcome, attachment.placement)
                    attachment.window_policy_finished = True
                except Exception:
                    pass
            await self.close(attachment)
            if not isinstance(exc, Exception):
                raise
            raise web.HTTPServiceUnavailable(text='Desktop admission unavailable.') from None

    def binding_matches(self, first, second):
        return first == second

    async def release(self, request):
        binding = await self.authenticate_release(request)
        await self.body(request)
        attachment = self.attachments.get(binding['session_digest'])
        if attachment is not None and not self.binding_matches(attachment.binding, binding):
            raise web.HTTPForbidden()
        confirmed = True if attachment is None else await self.close(attachment)
        return web.json_response({'released': confirmed}, status=200 if confirmed else 503)

    async def handoff_manual(self, claim):
        """Retire only the same-owner desktop slot bound to a manual turn.

        The trusted chat adapter supplies this claim after durable enqueue.
        The source login may differ from the desktop holder, but must still have
        current published authority for that exact owner. A stale claim cannot
        close a successor attachment.
        """
        from .desktop_handoff_contract import handoff_claim_checked
        claim = handoff_claim_checked(claim)
        try:
            source = await self.registry_call('session', claim['session_digest'])
        except ProviderDenied:
            return 'absent'
        if source['owner'] != claim['owner'] or not await self.registry_call('current', source):
            return 'absent'
        key = tuple(claim['owner'][part] for part in ('tenant', 'subject', 'workspace'))
        attachment = self.owners.get(key)
        if attachment is None or attachment.binding['owner'] != claim['owner']:
            return 'absent'
        admitted = attachment.admission_claim
        if (admitted is None or any(admitted.get(field) != claim[field]
                for field in ('owner', 'generation'))
                or admitted.get('slot') != claim['slot']):
            return 'absent'
        attachment.end_reason = 'handoff'
        return 'retired' if await self.close(attachment) else 'pending'

    async def status(self, request):
        binding = await self.authenticate(request, csrf=request.method == 'POST')
        if request.method == 'POST':
            await self.body(request)
        attachment = self.attachments.get(binding['session_digest'])
        if attachment is None:
            return web.json_response({'state': 'idle'})
        if not await self.valid(attachment):
            await self.close(attachment)
            return web.json_response({'state': 'idle' if attachment.confirmed else 'fencing'})
        return web.json_response({'state': 'attached' if attachment.consumed else 'ready',
                                  'expires_in': max(0, attachment.expires - time.monotonic())})

    async def connect_guest(self, placement):
        from .unix_peer import connect_jail_socket
        # Optional backend-supplied stream already connected to the guest desktop port; None uses local vsock.
        if callable(getattr(self.backend, 'desktop_stream', None)):
            linked = await asyncio.wait_for(invoke(self.backend, 'desktop_stream', placement), 10)
            if linked is not None:
                try:
                    return await asyncio.open_unix_connection(sock=linked, limit=65536)
                except BaseException:
                    linked.close()
                    raise
        connection = await asyncio.wait_for(
            asyncio.to_thread(connect_jail_socket, placement['vsock_path'], timeout=3), 3)
        try:
            reader, writer = await asyncio.open_unix_connection(sock=connection, limit=65536)
        except BaseException:
            connection.close()
            raise
        try:
            writer.write(b'CONNECT 5900\n')
            await asyncio.wait_for(writer.drain(), 3)
            line = await asyncio.wait_for(reader.readline(), 3)
            if len(line) > 128 or not line.startswith(b'OK ') or not line.endswith(b'\n'):
                raise ProviderDenied('Desktop vsock unavailable.')
            return reader, writer
        except BaseException:
            writer.close()
            raise

    async def websocket(self, request):
        binding = await self.authenticate(request)
        attachment = self.attachments.get(binding['session_digest'])
        if attachment is None or attachment.consumed:
            raise web.HTTPForbidden()
        # Atomic before the first await: one upgrade can consume this ticket.
        # A ticket whose authority then proves stale is spent, not reusable.
        attachment.consumed = True
        if not await self.registry_call('current', attachment.binding):
            raise web.HTTPForbidden()
        try:
            if not await self.valid(attachment):
                raise ProviderDenied('Desktop ticket expired.')
            async def connect_stream():
                reader, writer = await self.connect_guest(attachment.placement)
                attachment.writer = writer
                if not await self.valid(attachment):
                    raise ProviderDenied('Desktop authority expired.')
                ws = web.WebSocketResponse(max_msg_size=65536, compress=False, heartbeat=5,
                                           writer_limit=65536, protocols=('binary',))
                attachment.ws = ws
                await ws.prepare(request)
                return reader, ws
            reader, ws = await self.activate_desktop(attachment, connect_stream)
            filtering = RFBFilter()
            attachment.filter = filtering
            tasks = [asyncio.create_task(self.client_stream(attachment, filtering)),
                     asyncio.create_task(self.guest_stream(attachment, filtering, reader))]
            try:
                completed, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in completed:
                    if not task.cancelled() and task.exception() is not None:
                        # Never log protocol bytes, credentials, or exception text.
                        logging.getLogger(__name__).warning('Desktop stream failed: %s',
                            type(task.exception()).__name__)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            return ws
        except Exception as exc:
            logging.getLogger(__name__).warning('Desktop connection failed: %s', type(exc).__name__)
            if attachment.ws is not None and attachment.ws.prepared:
                return attachment.ws
            raise web.HTTPForbidden() from None
        finally:
            await self.close(attachment)

    async def client_stream(self, attachment, filtering):
        bucket_time, count = time.monotonic(), 0
        async for message in attachment.ws:
            if message.type != WSMsgType.BINARY:
                break
            if not await self.valid(attachment):
                break
            now = time.monotonic()
            if now - bucket_time >= 1:
                bucket_time, count = now, 0
            count += len(message.data)
            if count > 256 * 1024:
                raise RFBRejected('Input rate exceeded.')
            before = filtering.input_events
            data = filtering.feed('client', message.data)
            if filtering.input_events > before:
                self.input_received(attachment)
            if data:
                attachment.writer.write(data)
                await asyncio.wait_for(attachment.writer.drain(), 2)
                attachment.pointer = filtering.last_pointer

    async def guest_stream(self, attachment, filtering, reader):
        bucket_time, count = time.monotonic(), 0
        while True:
            data = await reader.read(65536)
            if not data or not await self.valid(attachment):
                return
            now = time.monotonic()
            if now - bucket_time >= 1:
                bucket_time, count = now, 0
            count += len(data)
            if count > 64 * 1024 * 1024:
                raise RFBRejected('Display rate exceeded.')
            output = filtering.feed('server', data)
            for offset in range(0, len(output), 65536):
                if not await self.valid(attachment):
                    return
                await asyncio.wait_for(attachment.ws.send_bytes(output[offset:offset + 65536]), 2)

    async def retire_stale(self, digest):
        attachment = self.attachments.get(digest)
        return True if attachment is None else await self.close(attachment)

    async def monitor(self):
        while True:
            await asyncio.sleep(.1)
            for attachment in list(self.attachments.values()):
                try:
                    valid = await self.valid(attachment)
                except Exception:
                    valid = False
                if not valid:
                    await self.close(attachment)


@web.middleware
async def private_headers(request, handler):
    response = await handler(request)
    # A release asset is public code under a release- and content-addressed
    # path, which Django marks immutable; hashed chat bundles and named VAD/wake
    # assets under `/static/tenancy/chat-assets/` are public static assets
    # marked cacheable by the edge. Everything else stays uncached.
    cache_control = response.headers.get('Cache-Control')
    release_asset = request.path.startswith('/web-assets/') and cache_control == RELEASE_ASSET_CACHE
    static_chat_asset = (request.path.startswith('/static/tenancy/chat-assets/')
                         and cache_control in (RELEASE_ASSET_CACHE, STATIC_MODEL_CACHE))
    if not (response.status in (200, 304) and (release_asset or static_chat_asset)):
        response.headers['Cache-Control'] = UNCACHED
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


RELEASE_ASSET_CACHE = 'public, max-age=31536000, immutable'
STATIC_MODEL_CACHE = 'public, max-age=86400'
# `no-store` alone keeps an answer out of a current browser's cache. The two other directives say the same to an
# older cache and to a scanner that asks for all three (ZAP rule 10015, which the ADA configuration for CASA fails on).
UNCACHED = 'no-cache, no-store, must-revalidate'


def create_app(registry, backend, origin, cookie_name='sessionid', *, gateway_class=Gateway,
               client_max_size=1024, channel_state=None, app_state=None, **gateway_options):
    # Optional ``channel_state`` folder forwarded to a registered gateway channel extension.
    app = web.Application(client_max_size=client_max_size, middlewares=[private_headers])
    gateway = gateway_class(registry, backend, origin, cookie_name, **gateway_options)
    app['gateway'] = gateway
    # ADR 0138: approved inbound app records.
    from .app_registry import AppRegistry
    gateway.apps = AppRegistry(state_path=app_state)
    # Optional registered gateway channel extension; mounts its routes and loop actions (:func:`attach_loop_actions`).
    from .extensions import part
    channel = part('tools', 'gateway_channel')
    if channel is not None:
        channel(gateway, app, channel_state)
    app.router.add_post('/desktop/api/ticket', gateway.ticket)
    app.router.add_get('/desktop/ws', gateway.websocket)
    app.router.add_get('/desktop/api/status', gateway.status)
    app.router.add_post('/desktop/api/status', gateway.status)
    app.router.add_post('/desktop/api/release', gateway.release)

    async def lifecycle(app):
        monitor = asyncio.create_task(gateway.monitor())
        yield
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
        await asyncio.gather(*(gateway.close(item) for item in list(gateway.attachments.values())))
    app.cleanup_ctx.append(lifecycle)
    return app


class LoopAction(NamedTuple):
    """Publication endpoint call attached to a gateway and executed on its event loop.

    Admits a request only when its keys equal ``fields`` and returns ``call(request)``.
    ``second_peer`` permits the optional secondary peer identity to invoke this action only.
    """
    fields: frozenset
    call: Callable
    second_peer: bool = False


def attach_loop_actions(gateway, actions):
    """Attach ``{action: LoopAction}`` handlers to ``gateway``; reject malformed or duplicate entries.

    This dispatch table is an application guard; the endpoint peer UID check is the OS boundary.
    """
    attached = dict(getattr(gateway, 'loop_actions', {}))
    for action, call in actions.items():
        if (type(action) is not str or not action or action in attached or type(call) is not LoopAction
                or type(call.fields) is not frozenset or 'action' not in call.fields or not callable(call.call)
                or type(call.second_peer) is not bool):
            raise ProviderDenied('Invalid publication endpoint call.')
        attached[action] = call
    gateway.loop_actions = attached


async def publication_server(path, gateway, expected_uid, *, registry_uid=None):
    """Private trusted adapter ingress; no authority is accepted from HTTP."""
    if registry_uid is not None and (type(registry_uid) is not int or not 0 < registry_uid < 2**32-1
            or registry_uid == expected_uid):
        raise ProviderDenied('Separate registry presence identity required.')
    # Only loop actions with ``second_peer`` admit the secondary peer; otherwise keep the socket 0600.
    if not any(call.second_peer for call in getattr(gateway, 'loop_actions', {}).values()):
        registry_uid = None
    async def handle(reader, writer):
        result = {'ok': False}
        try:
            uid = peer_uid(writer.get_extra_info('socket'))
            if uid not in (0, expected_uid, registry_uid):
                raise ProviderDenied('Publication peer denied.')
            line = await asyncio.wait_for(reader.readline(), 2)
            if len(line) > 65536 or not line.endswith(b'\n'):
                raise ProviderDenied('Invalid publication framing.')
            from .desktop_authority import decode_envelope
            request = decode_envelope(line)
            # Dispatch an attached event-loop action when registered with exact field match.
            action = request.get('action')
            loop_action = getattr(gateway, 'loop_actions', {}).get(action) if type(action) is str else None
            if loop_action is not None and set(request) != loop_action.fields:
                loop_action = None
            if uid == registry_uid:
                # The second peer reaches only a loop call that admits it, and no branch of the core.
                if loop_action is None or not loop_action.second_peer:
                    raise ProviderDenied('Registry presence peer denied.')
                value = loop_action.call(request)
            elif set(request) == {'action', 'record'} and request['action'] == 'publish':
                gateway.registry.publish(request['record'])
                confirmed = await gateway.retire_stale(request['record']['session_digest'])
                value = {'confirmed': confirmed}
            elif set(request) == {'action', 'record'} and request['action'] == 'app.publish':
                value = {'confirmed': True, **gateway.apps.publish(request['record'])}
            elif set(request) == {'action', 'visit'} and request['action'] == 'app.visit':
                # The control plane admits a member of the owner's company to a members-only app.
                value = {'confirmed': True, **gateway.apps.publish_visit(request['visit'])}
            elif set(request) == {'action', 'halt'} and request['action'] == 'app.halt':
                # The owner or an administrator stopped the app; end its program too.
                value = {'confirmed': True, 'halted': await gateway.apps.halt(request['halt'])}
            elif set(request) == {'action', 'end'} and request['action'] == 'app.visit.end':
                value = {'confirmed': True, **gateway.apps.end_visits(request['end'])}
            elif request.get('action') == 'revoke':
                from .desktop_node_authority import NodeDesktopAuthority
                if isinstance(gateway.registry, NodeDesktopAuthority):
                    fields = {'action', 'session_digest', 'restriction_revision'}
                    if set(request) not in (fields, fields | {'tenant'}):
                        raise ProviderDenied('Node revocation revision and company required.')
                    tenant = request.get('tenant', gateway.registry.binding.tenant)
                    if type(tenant) is not str:
                        raise ProviderDenied('Node revocation company required.')
                    def require_company():
                        attachment = getattr(gateway, 'attachments', {}).get(request['session_digest'])
                        receipt = getattr(gateway, 'release_receipts', {}).get(request['session_digest'])
                        known = attachment.binding if attachment is not None else (
                            receipt['binding'] if receipt is not None else None)
                        if known is not None and known['owner']['tenant'] != tenant:
                            raise ProviderDenied('Node revocation company conflicts with the channel.')
                    require_company()
                    await asyncio.to_thread(gateway.registry.confirm_revoke,
                                            request['session_digest'], request['restriction_revision'],
                                            tenant=tenant)
                    require_company()
                else:
                    if set(request) != {'action', 'session_digest'}:
                        raise ProviderDenied('Legacy revocation shape required.')
                    gateway.registry.revoke(request['session_digest'])
                if getattr(gateway, 'apps', None) is not None:
                    # A revoked session's app visits end with it.
                    gateway.apps.end_visits({'by': 'session', 'value': request['session_digest']})
                confirmed = await gateway.retire_stale(request['session_digest'])
                value = {'confirmed': confirmed}
            elif request.get('action') == 'input_lock' and uid == 0:
                if set(request) != {'action', 'owner', 'generation', 'held', 'deadline', 'run'}:
                    raise ProviderDenied('Invalid desktop input lock.')
                value = await gateway.input_lock(request['owner'], request['generation'],
                                                 request['held'], request['deadline'], request['run'])
            elif request.get('action') == 'member_vm_recovery' and hasattr(gateway, 'member_vm_recovery'):
                if set(request) != {'action', 'owner', 'actor', 'command'}:
                    raise ProviderDenied('Invalid VM recovery request.')
                value = await asyncio.to_thread(gateway.member_vm_recovery.execute,
                                                request['owner'], request['actor'], request['command'])
            elif loop_action is not None:
                value = loop_action.call(request)
            elif type(request.get('action')) is str and request['action'] in getattr(gateway, 'attached_actions', {}):
                value = await asyncio.to_thread(gateway.attached_actions[request['action']], request)
            elif request.get('action') in ('member_delete', 'member_delete_inspect') and hasattr(gateway, 'member_deletion'):
                # ADR 0150: the control plane frees a deleted member's computer.
                if set(request) != {'action', 'owner', 'actor', 'command'}:
                    raise ProviderDenied('Invalid member deletion request.')
                function = (gateway.member_deletion.inspect if request['action'] == 'member_delete_inspect'
                            else gateway.member_deletion.execute)
                value = await asyncio.to_thread(function, request['owner'], request['actor'], request['command'])
            elif request.get('action') in ('computer_retire', 'computer_retire_inspect') and hasattr(gateway, 'member_deletion'):
                # An operator retires one stopped computer: delete it, or give a member's current one a new disk.
                if set(request) != {'action', 'owner', 'actor', 'command', 'mode'}:
                    raise ProviderDenied('Invalid computer retirement request.')
                function = (gateway.member_deletion.inspect if request['action'] == 'computer_retire_inspect'
                            else gateway.member_deletion.execute)
                value = await asyncio.to_thread(function, request['owner'], request['actor'], request['command'],
                                                request['mode'])
            else:
                raise ProviderDenied('Unsupported publication operation.')
            result = {'ok': True, 'result': value}
        except Exception:
            pass  # No credentials, request content, or guest bytes in logs.
        writer.write(json.dumps(result).encode() + b'\n')
        try:
            await asyncio.wait_for(writer.drain(), 2)
        except (OSError, TimeoutError):
            pass
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass  # A timed-out publisher may already have closed its endpoint.

    path = Path(path)
    if path.exists() or path.is_symlink():
        raise ProviderDenied('Publication endpoint must be fresh.')
    server = await asyncio.start_unix_server(handle, str(path), limit=65537)
    os.chown(path, expected_uid, -1 if registry_uid is None else registry_uid)
    path.chmod(0o600 if registry_uid is None else 0o660)
    return server


async def app_expiry_server(path, gateway, publisher_uid):
    """The publication cycle's own socket to the edge. It takes only an app record that `AppRegistry.narrow`
    admits, from the publisher's identity, so the cycle can end an expired public app link (docs/editions.md decision 2f)
    and nothing more. This is an application guard: the peer identity is the operating-system check."""
    if type(publisher_uid) is not int or not 0 <= publisher_uid < 2**32 - 1:
        raise ProviderDenied('Publisher identity required.')

    async def handle(reader, writer):
        result = {'ok': False}
        try:
            if peer_uid(writer.get_extra_info('socket')) != publisher_uid:
                raise ProviderDenied('Publication peer denied.')
            line = await asyncio.wait_for(reader.readline(), 2)
            if len(line) > 65536 or not line.endswith(b'\n'):
                raise ProviderDenied('Invalid publication framing.')
            from .desktop_authority import decode_envelope
            request = decode_envelope(line)
            if set(request) != {'action', 'record'} or request['action'] != 'app.publish':
                raise ProviderDenied('Unsupported publication operation.')
            result = {'ok': True, 'result': {'confirmed': True, **gateway.apps.narrow(request['record'])}}
        except Exception:
            pass  # No request content in logs.
        writer.write(json.dumps(result).encode() + b'\n')
        try:
            await asyncio.wait_for(writer.drain(), 2)
        except (OSError, TimeoutError):
            pass
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass

    path = Path(path)
    if path.exists() or path.is_symlink():
        raise ProviderDenied('Publication endpoint must be fresh.')
    server = await asyncio.start_unix_server(handle, str(path), limit=65537)
    os.chown(path, publisher_uid, -1)
    path.chmod(0o600)
    return server
