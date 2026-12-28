"""ADR 0185 runtime file edge. Current login and provider authority, no control-plane data path."""
from .image_features import image_features, system_image
import asyncio
from copy import deepcopy
import hmac
import json
import logging
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import quote, unquote
from uuid import UUID

from aiohttp import web

from guest.workspace_files import CHUNK_LIMIT, PORT, UPLOAD_LIMIT, FileError, decode, integer, path_checked, token
from .service_rpc import rpc
from .database_tasks import database_task
from .desktop_gateway import allowed_origins
from .admission_owner import owner_checked
from .firecracker import Owner, ProviderDenied
from .provider_identity import read as fleet_state
from .http_request_head import read_body
from .node_network_world import NodeNetworkWorld
from .shown_files import display_name, sniff
from .upload_types import allowed
from .workspace_file_contract import FILES_START_STATES, FileTarget
from .workspace_files import (FAILURE_REASONS, NOTES, SKILLS, START_REASONS, FileChangeRefused, NoteTextRefused,
                              STREAM_RANGE, SkillTextRefused, SocketFileChannel, WorkspaceFiles, file_record,
                              tagged)

LOG = logging.getLogger(__name__)

HEADERS = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
           'Content-Security-Policy': "sandbox; default-src 'none'"}
IMAGE_FEATURE = 'workspace-files-v1'
UPLOAD_FEATURE = 'workspace-files-upload-v1'
MANAGE_FEATURE = 'workspace-files-manage-v1'
SKILLS_FEATURE = 'workspace-skills-v1'
# The guest file service reads and writes the workspace notes.
NOTES_FEATURE = 'workspace-notes-v1'
# The guest file service streams media in place by range.
STREAM_FEATURE = 'workspace-files-stream-v1'
# The guest file service renders a deck to PDF with LibreOffice.
RENDER_FEATURE = 'workspace-files-render-v1'
UNAVAILABLE = {'state': 'unavailable', 'generation': None, 'upload': False, 'manage': False, 'skills': False,
               'notes': False, 'stream': False}
# A stream token lives this long, at most this many are held, and one media
# request returns at most STREAM_RANGE bytes.
STREAM_SECONDS = 600
STREAM_TOKENS = 64
MEDIA_TYPES = frozenset({'video/mp4', 'video/quicktime', 'video/webm', 'video/ogg', 'audio/mpeg', 'audio/mp4',
                         'audio/aac', 'audio/wav', 'audio/flac', 'audio/ogg', 'audio/webm'})
# CASA 5.2.1: the first bytes that tell the type of an uploaded file.
TYPE_SAMPLE = 8192
# ADR 0188: the manage routes, their guest operations, and their exact JSON bodies.
MANAGE_ROUTES = {'mkdir': ('mkdir', {'path', 'generation'}), 'move': ('move', {'path', 'destination', 'generation'}),
                 'trash': ('trash', {'path', 'generation'}), 'trash-list': ('trash_list', {'generation'}),
                 'restore': ('restore', {'id', 'generation'}), 'purge': ('purge', {'id', 'generation'}),
                 'empty': ('empty', {'generation'})}
# ADR 0202: a skill save body holds at most 64 KiB of text, which JSON can escape.
SKILL_BODY_LIMIT = 400 * 1024
# A notes body holds at most 16 KiB of note text, which JSON can escape.
NOTE_BODY_LIMITS = {'read': 8192, 'append': 32 * 1024, 'save': 128 * 1024}
# ADR 0185 amendment: one accepted Files start per owner in this interval, one at a time.
START_INTERVAL_SECONDS = 5
# The node login reader's refusals for a login it holds but whose policy refuses it.
# Every other lookup failure is logged as `no-session`.
NODE_POLICY_REFUSALS = frozenset({'Node desktop permission unavailable.', 'Desktop login binding unavailable.'})


def reason_of(exc):
    """The closed failure class of an edge refusal; it names no path, name, or identifier."""
    reason = getattr(exc, 'reason', None)
    if type(reason) is str and reason in FAILURE_REASONS:
        return reason
    return 'invalid-request' if isinstance(exc, FileError) else 'not-confirmed'


def refused(route, status, reason):
    """One server log line for each refusal: the route, the HTTP status, and the closed class."""
    LOG.warning('Files edge refused: route=%s status=%s reason=%s', route, status, reason)


def not_found(route, exc):
    """HTTP 404 with exactly `error`, a closed failure class, and one log line."""
    reason = reason_of(exc)
    refused(route, 404, reason)
    return web.HTTPNotFound(text=json.dumps({'error': reason}), content_type='application/json', headers=HEADERS)


def accepted_type(path, data):
    """CASA 5.2.1 (owner, 2026-12-28): a member uploads the types of a chat attachment (``upload_types``), and the
    audio and video that the panel plays. The bytes must agree with the name. It is an application guard: it does not
    limit the files that an agent makes in the computer."""
    name, sample = path.rsplit('/', 1)[-1], bytes(data[:TYPE_SAMPLE])
    return allowed(name, sample) or sniff(name, sample) in MEDIA_TYPES


class ProviderFiles:
    """Trusted local provider callbacks; no wake, mount, or disk read."""
    def __init__(self, store, backend):
        self.store, self.backend = store, backend

    def inspect(self, owner):
        owner_checked(owner)
        return self.store.inspect(Owner(*(UUID(owner[key]) for key in ('tenant', 'subject', 'workspace'))))

    def endpoint(self, state):
        return str(self.backend.jail(state) / 'browser.vsock')

    def live(self, state):
        if self.backend.running(state) is not True:
            return False
        lifecycle = self.store._managed_lifecycle()
        if lifecycle is not None:
            lifecycle.require_running(state['owner'], state)
        if isinstance(getattr(self.backend, 'hostname_egress', None), NodeNetworkWorld):
            fleet = fleet_state(self.store)
            if fleet['drain'] is not None:
                return False
            status = rpc(self.backend.guard_socket(state), {
                'action': 'fleet.health', 'owner': state['owner'],
                'generation': state['generation'], 'incarnation': fleet['incarnation']}, expected_uid=0)
            return (type(status) is dict
                    and set(status) == {'identity', 'incarnation', 'owner', 'generation', 'channels', 'expires_at'}
                    and status['identity'] == fleet['identity'] and status['incarnation'] == fleet['incarnation']
                    and status['owner'] == state['owner'] and type(status['generation']) is int
                    and status['generation'] == state['generation'] and type(status['channels']) is list
                    and type(status['expires_at']) is int and time.time() < status['expires_at']
                    and fleet_state(self.store) == fleet)
        # The synthetic legacy fixture holds an explicit active window.
        status = rpc(self.backend.guard_socket(state), {'action': 'status'}, expected_uid=0)
        return (status.get('active') is True and status.get('owner') == state['owner']
                and type(status.get('generation')) is int and status['generation'] == state['generation']
                and type(status.get('deadline')) in (int, float) and time.monotonic() < status['deadline'])


def connect_files(target):
    """Connect only to the provider-selected jailed Firecracker vsock socket."""
    path = Path(target.endpoint)
    if not path.is_absolute() or path.name != 'browser.vsock':
        raise ProviderDenied('Workspace files unavailable.')
    from .unix_peer import connect_jail_socket
    connection = connect_jail_socket(path, timeout=5)
    try:
        connection.sendall(f'CONNECT {PORT}\n'.encode())
        response = b''
        while len(response) < 64 and not response.endswith(b'\n'):
            part = connection.recv(1)
            if not part:
                break
            response += part
        if not re.fullmatch(rb'OK [0-9]+\n', response):
            raise ProviderDenied('Workspace files unavailable.')
        return SocketFileChannel(connection)
    except BaseException:
        connection.close()
        raise


class CurrentFileAuthority:
    """Re-resolve the exact login and live generation for every broker check."""
    def __init__(self, registry, binding, provider, admit, *, upload=False, manage=False, skills=False, notes=False):
        self.registry, self.binding, self.provider, self.admit = registry, deepcopy(binding), provider, admit
        self.upload, self.manage, self.skills, self.notes = upload, manage, skills, notes
        self.stream = self.render = False
        owner_checked(binding['owner'])
        self.owner = Owner(*(UUID(binding['owner'][key]) for key in ('tenant', 'subject', 'workspace')))
        from .firecracker import journal_states
        # A stopped computer reads as asleep, and so do the states that the lifecycle part adds.
        self.asleep_states = ('stopped', *journal_states('asleep'))

    def login(self):
        binding = self.binding
        current = self.registry.session(binding['session_digest'])
        if (not time.time() < min(binding['deadline'], current['deadline'])
                or any(current.get(key) != binding.get(key) for key in
                       ('owner', 'session_digest', 'epoch', 'policy_revisions', 'csrf'))):
            raise tagged(ProviderDenied('Workspace files unavailable.'), 'sign-in')
        try:
            self.admit(current)
        except Exception as exc:
            tagged(exc, 'sign-in')
            raise
        return current

    def describe(self):
        self.login()
        state = self.provider.inspect(self.owner.fields())
        if not isinstance(state, dict) or state.get('owner') != self.owner.fields():
            raise tagged(ProviderDenied('Workspace files unavailable.'), 'not-current')
        if state.get('state') in (*self.asleep_states, 'starting'):
            self.login()
            # A computer that is starting says so; it is not an error. It has no files yet.
            return {'state': 'asleep' if state['state'] != 'starting' else 'starting', 'generation': None,
                    'upload': False, 'manage': False, 'skills': False, 'notes': False, 'stream': False}, None
        if (state.get('state') != 'running' or type(state.get('generation')) is not int
                or state['generation'] < 1 or type(state.get('image')) is not str):
            raise tagged(ProviderDenied('Workspace files unavailable.'), 'not-current')
        if (IMAGE_FEATURE not in image_features(state['image'])
                or self.upload and UPLOAD_FEATURE not in image_features(state['image'])
                or self.manage and MANAGE_FEATURE not in image_features(state['image'])
                or self.skills and SKILLS_FEATURE not in image_features(state['image'])
                or self.notes and NOTES_FEATURE not in image_features(state['image'])
                or self.stream and STREAM_FEATURE not in image_features(state['image'])
                or self.render and RENDER_FEATURE not in image_features(state['image'])):
            raise tagged(ProviderDenied('Workspace files unavailable.'), 'feature-missing')
        try:
            live = self.provider.live(state) is True
        except Exception:
            live = False
        if not live:
            # A running computer whose guest does not answer yet is still starting, not an
            # error; the page's start time limit reports one that never answers. It has no files yet.
            self.login()
            return {'state': 'starting', 'generation': None, 'upload': False, 'manage': False, 'skills': False,
                    'notes': False, 'stream': False}, None
        self.login()
        features = image_features(state['image'])
        return {'state': 'awake', 'generation': state['generation'], 'upload': UPLOAD_FEATURE in features,
                'manage': MANAGE_FEATURE in features, 'skills': SKILLS_FEATURE in features,
                'notes': NOTES_FEATURE in features, 'stream': STREAM_FEATURE in features,
                'image': system_image(state['image'])}, state

    def current(self, owner):
        if owner != self.owner:
            raise ProviderDenied('Workspace files unavailable.')
        _, state = self.describe()
        if state is None:
            raise ProviderDenied('Workspace files unavailable.')
        return FileTarget(owner, state['generation'], self.provider.endpoint(state))


class FilesBusy(Exception):
    pass


class HostFilesStart:
    """`WorkspaceFileStart` through the owner's own chat host (ADR 0185 amendment).

    The host resolves the login again and queues one admitted wake with the
    closed `files-start` purpose. That wake runs the bot admission, policy,
    audit sink, and preparation of an automated generation, and starts no model run,
    desktop, or guest run channel. These checks are application guards."""
    def __init__(self, hosts):
        self.hosts = hosts

    def __call__(self, owner, login):
        owner_checked(owner)
        if type(login) is not dict or set(login) != {'session_digest'}:
            raise tagged(ProviderDenied('Workspace files unavailable.'), 'start-sign-in')
        host = self.hosts.get(owner['workspace'])
        if host is None or host.owner.fields() != owner:
            raise tagged(ProviderDenied('Workspace files unavailable.'), 'no-host')
        try:
            result = host.request_files_start({'owner': deepcopy(owner), 'session_digest': login['session_digest']})
        except ProviderDenied as exc:
            reason = getattr(exc, 'reason', None)
            tagged(exc, reason if reason in START_REASONS else 'start-refused')
            raise
        except Exception as exc:
            # An unexpected host failure is still a refused start, never a server error.
            LOG.warning('Files start host failure: class=%s', type(exc).__name__)
            raise tagged(ProviderDenied('Workspace files unavailable.'), 'start-error') from None
        if type(result) is not str or result not in FILES_START_STATES:
            raise tagged(ProviderDenied('Workspace files unavailable.'), 'start-state')
        return result


class WorkspaceFileEdge:
    def __init__(self, registry, provider, origin, audit, admit, *, cookie_name='sessionid', connect=connect_files,
                 start=None, clock=time.monotonic):
        self.registry, self.provider, self.audit, self.admit = registry, provider, audit, admit
        self.origins, self.cookie_name, self.connect = allowed_origins(origin), cookie_name, connect
        self.start, self.clock = start, clock
        self.slots = threading.BoundedSemaphore(2)
        self.status_slots = threading.BoundedSemaphore(8)
        # Four response slots for every company, and at most one upload per member in them, so one member's
        # slow uploads leave the others' reads, notes and skills room.
        self.response_slots = threading.BoundedSemaphore(4)
        self.uploading = set()
        self.start_slots = threading.BoundedSemaphore(4)
        self.start_lock, self.start_flight, self.start_at = threading.Lock(), set(), {}
        # Media streams, by token, and their own guest slots.
        self.media_slots = threading.BoundedSemaphore(2)
        self.streams_lock, self.streams = threading.Lock(), {}

    async def authenticate(self, request):
        """The login, Origin, and CSRF check of every route; these are application guards.

        Each refusal answers a bare 403 and logs one line with a closed class:
        `origin`, `no-session` (no current login at the node), `node-policy`
        (the node holds the login but its policy refuses it), or `csrf`."""
        # The router admits only closed route paths, so the route names no identifier.
        route = request.path.removeprefix('/workspace/')
        if request.headers.get('Origin') not in self.origins or request.query_string:
            refused(route, 403, 'origin')
            raise web.HTTPForbidden(headers=HEADERS)
        try:
            binding = await asyncio.to_thread(self.registry.lookup, request.cookies.get(self.cookie_name))
        except (ProviderDenied, OSError, ValueError, KeyError, TypeError) as exc:
            policy = isinstance(exc, ProviderDenied) and str(exc) in NODE_POLICY_REFUSALS
            refused(route, 403, 'node-policy' if policy else 'no-session')
            raise web.HTTPForbidden(headers=HEADERS) from None
        try:
            if not hmac.compare_digest(request.headers.get('X-CSRFToken', ''), binding['csrf']):
                raise ProviderDenied('CSRF denied.')
        except (ProviderDenied, KeyError, TypeError):
            refused(route, 403, 'csrf')
            raise web.HTTPForbidden(headers=HEADERS) from None
        try:
            return CurrentFileAuthority(self.registry, binding, self.provider, self.admit)
        except (ProviderDenied, OSError, ValueError, KeyError, TypeError):
            refused(route, 403, 'no-session')
            raise web.HTTPForbidden(headers=HEADERS) from None

    async def body(self, request, fields, limit=8192):
        if request.content_type != 'application/json':
            raise web.HTTPBadRequest(headers=HEADERS)
        raw = await read_body(request.content, limit)
        try:
            if len(raw) > limit:
                raise ValueError
            value = decode(raw + b'\n')
            if set(value) != fields:
                raise ValueError
            return value
        except (FileError, ValueError, TypeError):
            raise web.HTTPBadRequest(headers=HEADERS) from None

    def execute(self, authority, action, values):
        # The worker owns the slot until completion, even after HTTP cancellation.
        slots = self.status_slots if action == 'status' else self.slots
        if not slots.acquire(blocking=False):
            raise FilesBusy()
        try:
            if self.audit is None:
                raise ProviderDenied('Workspace files unavailable.')
            if action == 'status':
                return authority.describe()[0]
            files = WorkspaceFiles(authority.owner, authority, self.audit, self.connect,
                                   generation=values['generation'])
            if action == 'list':
                return files.page(values['path'], after=values['after'], revision=values['revision'])
            if action == 'observe':
                return files.observe(values['path'])
            if action == 'render':
                return files.render(values['path'])
            return files.read(values['path'])
        finally:
            slots.release()

    def begin(self, authority):
        """Start a stopped computer for Files: single-flight and rate-limited per owner.

        The result is the status result and whether a start was asked. An awake
        computer is a no-op with no audit record. The owner comes only from the
        trusted login reader, and the request carries no selector."""
        owner = authority.owner.fields()
        key = (owner['tenant'], owner['subject'], owner['workspace'])
        if not self.start_slots.acquire(blocking=False):
            refused('files/start', 429, 'start-busy')
            raise FilesBusy()
        try:
            with self.start_lock:
                if (key in self.start_flight
                        or self.clock() - self.start_at.get(key, -float('inf')) < START_INTERVAL_SECONDS):
                    refused('files/start', 429, 'start-busy')
                    raise FilesBusy()
                self.start_flight.add(key)
            try:
                return self.begin_once(authority, owner, key)
            finally:
                with self.start_lock:
                    self.start_flight.discard(key)
        finally:
            self.start_slots.release()

    def begin_once(self, authority, owner, key):
        if self.audit is None or self.start is None:
            raise tagged(ProviderDenied('Workspace files unavailable.'), 'audit-unavailable')
        status, _ = authority.describe()
        if status['state'] in ('awake', 'starting'):
            # A computer that is already starting is not started a second time.
            return status, False
        try:
            record = file_record({'effect': 'files.start', 'tenant': owner['tenant'], 'member': owner['subject'],
                                  'workspace': owner['workspace']})
            reservation = self.audit.reserve(record)
        except Exception as exc:
            cause = exc.__cause__ if exc.__cause__ is not None else exc
            slow = isinstance(cause, TimeoutError) or getattr(cause, 'rpc_error_class', None) == 'TimeoutError'
            tagged(exc, 'audit-timeout' if slow else 'audit-unavailable')
            raise
        if type(reservation) is not str or not reservation:
            raise tagged(ProviderDenied('Workspace files unavailable.'), 'audit-unavailable')
        with self.start_lock:
            self.start_at[key] = self.clock()
        try:
            login = authority.login()
            result = self.start(deepcopy(owner), {'session_digest': login['session_digest']})
            if type(result) is not str or result not in FILES_START_STATES:
                raise tagged(ProviderDenied('Workspace files unavailable.'), 'start-state')
        except BaseException as exc:
            try:
                self.audit.outcome(record, reservation, 'refused' if isinstance(exc, ProviderDenied) else 'failed')
            except Exception:
                pass  # The sink did not take the outcome.
            raise
        if self.audit.outcome(record, reservation, 'succeeded') is not True:
            raise tagged(ProviderDenied('Workspace files unavailable.'), 'audit-unavailable')
        try:
            return authority.describe()[0], True
        except (ProviderDenied, OSError, ValueError, KeyError, TypeError, TimeoutError):
            return dict(UNAVAILABLE), True

    async def start_computer(self, authority):
        try:
            status, asked = await database_task(self.begin, authority)
        except FilesBusy:
            raise web.HTTPTooManyRequests(headers={**HEADERS, 'Retry-After': str(START_INTERVAL_SECONDS)}) from None
        except (ProviderDenied, OSError, ValueError, KeyError, TypeError, TimeoutError) as exc:
            # A refused start answers the status result while the computer is not
            # awake, as a refused list does. It names nothing else; the log names the class.
            current = await asyncio.to_thread(self.state, authority)
            if current is None:
                raise not_found('files/start', exc) from None
            status = 200 if current['state'] == 'awake' else 409
            refused('files/start', status, reason_of(exc))
            return web.json_response(current, status=status, headers=HEADERS)
        return web.json_response(status, status=202 if asked and status['state'] != 'awake' else 200,
                                 headers=HEADERS)

    def state(self, authority):
        """The status result after a refusal, or None when status capacity is busy."""
        try:
            return self.execute(authority, 'status', {})
        except FilesBusy:
            return None
        except (ProviderDenied, OSError, ValueError, KeyError, TypeError, TimeoutError):
            return dict(UNAVAILABLE)

    async def upload(self, request):
        authority = await self.authenticate(request)
        authority.upload = True
        member = authority.owner
        if member in self.uploading or not self.response_slots.acquire(blocking=False):
            raise web.HTTPTooManyRequests(headers={**HEADERS, 'Retry-After': '2'})
        self.uploading.add(member)
        def release():
            self.uploading.discard(member)
            self.response_slots.release()
        worker = None
        try:
            if (request.content_type != 'application/octet-stream' or request.content_length is None
                    or request.content_length > UPLOAD_LIMIT or request.headers.get('Content-Encoding')):
                raise web.HTTPBadRequest(headers=HEADERS)
            encoded = request.headers.get('X-Workspace-Path', '')
            if len(encoded) > 3072 or re.search(r'%(?![0-9a-fA-F]{2})', encoded):
                raise web.HTTPBadRequest(headers=HEADERS)
            path = path_checked(unquote(encoded, encoding='utf-8', errors='strict'))
            raw_generation = request.headers.get('X-Workspace-Generation', '')
            if not re.fullmatch(r'[1-9][0-9]{0,15}', raw_generation):
                raise web.HTTPBadRequest(headers=HEADERS)
            generation = integer(int(raw_generation), 1, 2**53 - 1)
            target = await asyncio.to_thread(authority.current, authority.owner)
            if target.generation != generation:
                raise tagged(ProviderDenied('Workspace upload generation changed.'), 'generation-changed')
            data = bytearray()
            async with asyncio.timeout(60):
                while len(data) < request.content_length:
                    block = await request.content.read(min(CHUNK_LIMIT, request.content_length - len(data)))
                    if not block:
                        raise ValueError('Incomplete upload.')
                    data.extend(block)
                    if await asyncio.to_thread(authority.current, authority.owner) != target:
                        raise tagged(ProviderDenied('Workspace upload authority changed.'), 'generation-changed')
                if not accepted_type(path, data):
                    refused('files/upload', 415, 'invalid-request')
                    raise web.HTTPUnsupportedMediaType(headers=HEADERS)
                # Shield the worker so HTTP cancellation does not release its capacity early.
                worker = asyncio.create_task(asyncio.to_thread(self.execute_upload, authority, path, generation, data))
                result = await asyncio.shield(worker)
            return web.json_response(result, headers=HEADERS)
        except FilesBusy:
            raise web.HTTPTooManyRequests(headers={**HEADERS, 'Retry-After': '2'}) from None
        except (ProviderDenied, FileError, OSError, ValueError, KeyError, TypeError, TimeoutError) as exc:
            raise not_found('files/upload', exc) from None
        finally:
            if worker is not None and not worker.done():
                def finished(task):
                    release()
                    if not task.cancelled():
                        task.exception()
                worker.add_done_callback(finished)
            else:
                release()

    def execute_upload(self, authority, path, generation, data):
        if not self.slots.acquire(blocking=False):
            raise FilesBusy()
        try:
            return WorkspaceFiles(authority.owner, authority, self.audit, self.connect,
                                  generation=generation).upload(path, data)
        finally:
            self.slots.release()

    def execute_manage(self, authority, operation, values):
        if not self.slots.acquire(blocking=False):
            raise FilesBusy()
        try:
            if self.audit is None:
                raise ProviderDenied('Workspace files unavailable.')
            return WorkspaceFiles(authority.owner, authority, self.audit, self.connect,
                                  generation=values['generation']).manage(
                operation, **{key: value for key, value in values.items() if key != 'generation'})
        finally:
            self.slots.release()

    async def change(self, request, authority, action, values):
        """ADR 0188: one change, whose outcome goes to the audit sink. A known guest refusal answers 422 with its code.

        Any other failure can conceal a completed write, so the answer asks for Refresh."""
        operation = MANAGE_ROUTES[action][0]
        authority.manage = True
        if not self.response_slots.acquire(blocking=False):
            raise web.HTTPTooManyRequests(headers={**HEADERS, 'Retry-After': '2'})
        worker = None
        try:
            integer(values['generation'], 1, 2**53 - 1)
            for key in ('path', 'destination'):
                if key in values:
                    path_checked(values[key])
            if 'id' in values:
                token(values['id'])
            # Shield the worker so HTTP cancellation does not release its capacity early.
            worker = asyncio.create_task(asyncio.to_thread(self.execute_manage, authority, operation, values))
            result = await asyncio.shield(worker)
            return web.json_response(result, headers=HEADERS)
        except FilesBusy:
            raise web.HTTPTooManyRequests(headers={**HEADERS, 'Retry-After': '2'}) from None
        except FileChangeRefused as exc:
            return web.json_response({'error': exc.code}, status=422, headers=HEADERS)
        except (ProviderDenied, FileError, OSError, ValueError, KeyError, TypeError, TimeoutError) as exc:
            # The status result reports the computer, not the manage feature.
            authority.manage = False
            current = await asyncio.to_thread(self.state, authority)
            if current is not None and current['state'] != 'awake':
                refused('files/' + action, 409, reason_of(exc))
                return web.json_response(current, status=409, headers=HEADERS)
            raise not_found('files/' + action, exc) from None
        finally:
            if worker is not None and not worker.done():
                def finished(task):
                    self.response_slots.release()
                    if not task.cancelled():
                        task.exception()
                worker.add_done_callback(finished)
            else:
                self.response_slots.release()

    def execute_skills(self, authority, operation, values):
        if not self.slots.acquire(blocking=False):
            raise FilesBusy()
        try:
            if self.audit is None:
                raise ProviderDenied('Workspace files unavailable.')
            return WorkspaceFiles(authority.owner, authority, self.audit, self.connect).skills(operation, **values)
        finally:
            self.slots.release()

    async def skills(self, request):
        """ADR 0202: one personal skills operation through the Files authority; its outcome goes to the audit sink.

        A host text refusal answers 422 `invalid-skill` with a plain message, and a known
        guest refusal answers 422 with its code. Any other failure of a save or a delete
        can conceal a completed write, so the answer asks for Refresh."""
        operation = request.match_info['operation']
        authority = await self.authenticate(request)
        values = await self.body(request, SKILLS[operation][1], SKILL_BODY_LIMIT if operation == 'save' else 8192)
        authority.skills = True
        if not self.response_slots.acquire(blocking=False):
            raise web.HTTPTooManyRequests(headers={**HEADERS, 'Retry-After': '2'})
        worker = None
        try:
            # Shield the worker so HTTP cancellation does not release its capacity early.
            worker = asyncio.create_task(asyncio.to_thread(self.execute_skills, authority, operation, values))
            result = await asyncio.shield(worker)
            return web.json_response(result, headers=HEADERS)
        except FilesBusy:
            raise web.HTTPTooManyRequests(headers={**HEADERS, 'Retry-After': '2'}) from None
        except SkillTextRefused as exc:
            return web.json_response({'error': exc.code, 'message': exc.message}, status=422, headers=HEADERS)
        except FileChangeRefused as exc:
            return web.json_response({'error': exc.code}, status=422, headers=HEADERS)
        except (ProviderDenied, FileError, OSError, ValueError, KeyError, TypeError, TimeoutError) as exc:
            # The status result reports the computer, not the skills feature.
            authority.skills = False
            current = await asyncio.to_thread(self.state, authority)
            if current is not None and current['state'] != 'awake':
                refused('skills/' + operation, 409, reason_of(exc))
                return web.json_response(current, status=409, headers=HEADERS)
            raise not_found('skills/' + operation, exc) from None
        finally:
            if worker is not None and not worker.done():
                def finished(task):
                    self.response_slots.release()
                    if not task.cancelled():
                        task.exception()
                worker.add_done_callback(finished)
            else:
                self.response_slots.release()

    def execute_notes(self, authority, operation, values):
        if not self.slots.acquire(blocking=False):
            raise FilesBusy()
        try:
            if self.audit is None:
                raise ProviderDenied('Workspace files unavailable.')
            return WorkspaceFiles(authority.owner, authority, self.audit, self.connect).notes(operation, **values)
        finally:
            self.slots.release()

    async def notes(self, request):
        """One read or write of the workspace notes through the Files authority; a write gives its outcome
        to the audit sink.

        The owner comes only from the login; the body names the note, never an owner.
        A host text refusal answers 422 `invalid-note` with a plain message, and a known
        guest refusal answers 422 with its code. A computer that is not awake answers
        409 with its status. Any other failure of a write can conceal a completed write,
        so the answer asks for Refresh. These checks are application guards."""
        operation = request.match_info['operation']
        authority = await self.authenticate(request)
        values = await self.body(request, NOTES[operation][1], NOTE_BODY_LIMITS[operation])
        authority.notes = True
        if not self.response_slots.acquire(blocking=False):
            raise web.HTTPTooManyRequests(headers={**HEADERS, 'Retry-After': '2'})
        worker = None
        try:
            # Shield the worker so HTTP cancellation does not release its capacity early.
            worker = asyncio.create_task(asyncio.to_thread(self.execute_notes, authority, operation, values))
            result = await asyncio.shield(worker)
            return web.json_response(result, headers=HEADERS)
        except FilesBusy:
            raise web.HTTPTooManyRequests(headers={**HEADERS, 'Retry-After': '2'}) from None
        except NoteTextRefused as exc:
            return web.json_response({'error': exc.code, 'message': exc.message}, status=422, headers=HEADERS)
        except FileChangeRefused as exc:
            return web.json_response({'error': exc.code}, status=422, headers=HEADERS)
        except (ProviderDenied, FileError, OSError, ValueError, KeyError, TypeError, TimeoutError) as exc:
            # The status result reports the computer, not the notes feature.
            authority.notes = False
            current = await asyncio.to_thread(self.state, authority)
            if current is not None and current['state'] != 'awake':
                refused('notes/' + operation, 409, reason_of(exc))
                return web.json_response(current, status=409, headers=HEADERS)
            raise not_found('notes/' + operation, exc) from None
        finally:
            if worker is not None and not worker.done():
                def finished(task):
                    self.response_slots.release()
                    if not task.cancelled():
                        task.exception()
                worker.add_done_callback(finished)
            else:
                self.response_slots.release()

    def _with_media(self, function, *arguments):
        """Run one guest stream call in a media slot that its worker thread owns."""
        if not self.media_slots.acquire(blocking=False):
            raise FilesBusy()
        try:
            return function(*arguments)
        finally:
            self.media_slots.release()

    async def stream_start(self, request):
        """Open one media file in Files for playback, give one outcome to the audit sink, and answer a
        token for its ranged GET. The token alone is not authorization: each GET also needs
        the same login, and the current generation and file version."""
        authority = await self.authenticate(request)
        values = await self.body(request, {'path', 'generation'})
        authority.stream = True
        try:
            path_checked(values['path'])
            integer(values['generation'], 1, 2**53 - 1)
            files = WorkspaceFiles(authority.owner, authority, self.audit, self.connect,
                                   generation=values['generation'])
            opened = await asyncio.to_thread(self._with_media, files.stream_begin, values['path'])
            name = display_name(values['path'].rsplit('/', 1)[-1])
            kind = sniff(name, opened['head'])
            if kind not in MEDIA_TYPES:
                raise FileError('invalid-request')
        except FilesBusy:
            raise web.HTTPTooManyRequests(headers={**HEADERS, 'Retry-After': '2'}) from None
        except (ProviderDenied, FileError, OSError, ValueError, KeyError, TypeError, TimeoutError) as exc:
            # The status reports the computer, not the stream feature.
            authority.stream = False
            current = await asyncio.to_thread(self.state, authority)
            if current is not None and current['state'] != 'awake':
                refused('files/stream', 409, reason_of(exc))
                return web.json_response(current, status=409, headers=HEADERS)
            raise not_found('files/stream', exc) from None
        token = secrets.token_urlsafe(32)
        now = self.clock()
        with self.streams_lock:
            for stale in [key for key, item in self.streams.items() if item['expires'] <= now]:
                del self.streams[stale]
            while len(self.streams) >= STREAM_TOKENS:
                del self.streams[min(self.streams, key=lambda key: self.streams[key]['expires'])]
            self.streams[token] = {'session': authority.binding['session_digest'], 'owner': authority.owner,
                                   'path': values['path'], 'generation': opened['generation'],
                                   'stamp': opened['stamp'], 'size': opened['size'], 'type': kind, 'name': name,
                                   'expires': now + STREAM_SECONDS}
        return web.json_response({'token': token, 'type': kind, 'size': opened['size']}, headers=HEADERS)

    async def media(self, request):
        """One byte range of a stream that `stream_start` opened, for the page's
        own media element. A token of another login, owner, generation or file version, or
        one that expired, is not found."""
        token = request.match_info['token']
        # A media element's same-origin GET sends no Origin; a cross-site one is refused. The
        # page's download link adds only `download`, a random attempt identifier.
        query = request.query
        if ((query_string := request.query_string) and (set(query) != {'download'} or len(query_string) > 64
                or not re.fullmatch(r'download=[0-9a-f-]{36}', query_string))
                or request.headers.get('Sec-Fetch-Site') not in (None, 'same-origin')
                or request.headers.get('Origin') not in (None, *self.origins)):
            refused('files/media', 403, 'origin')
            raise web.HTTPForbidden(headers=HEADERS)
        with self.streams_lock:
            entry = self.streams.get(token)
            if entry is not None and entry['expires'] <= self.clock():
                del self.streams[token]
                entry = None
        try:
            if entry is None:
                raise FileError('not-found')
            binding = await asyncio.to_thread(self.registry.lookup, request.cookies.get(self.cookie_name))
            if not hmac.compare_digest(str(binding.get('session_digest', '')), entry['session']):
                raise FileError('not-found')
            authority = CurrentFileAuthority(self.registry, binding, self.provider, self.admit)
            if authority.owner != entry['owner']:
                raise FileError('not-found')
        except (ProviderDenied, FileError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise not_found('files/media', exc) from None
        authority.stream = True
        size = entry['size']
        if 'Range' not in request.headers:
            return await self.media_download(request, token, entry, authority)
        match = re.fullmatch(r'bytes=([0-9]{1,12})-([0-9]{0,12})', request.headers.get('Range', ''))
        start = int(match.group(1)) if match else -1
        if not match or not 0 <= start < size or match.group(2) and int(match.group(2)) < start:
            raise web.HTTPRequestRangeNotSatisfiable(headers={**HEADERS, 'Content-Range': f'bytes */{size}'})
        end = min(int(match.group(2)) if match.group(2) else size - 1, start + STREAM_RANGE - 1, size - 1)
        try:
            files = WorkspaceFiles(authority.owner, authority, self.audit, self.connect, generation=entry['generation'])
            data = await asyncio.to_thread(self._with_media, files.stream_range, entry['path'], entry['stamp'],
                                           start, end - start + 1)
        except FilesBusy:
            raise web.HTTPServiceUnavailable(headers={**HEADERS, 'Retry-After': '1'}) from None
        except (ProviderDenied, FileError, OSError, ValueError, KeyError, TypeError, TimeoutError) as exc:
            # A changed file or generation ends the stream; the page opens a new one.
            with self.streams_lock:
                self.streams.pop(token, None)
            raise not_found('files/media', exc) from None
        return web.Response(status=206, body=data, headers={
            **HEADERS, 'Content-Type': entry['type'], 'Accept-Ranges': 'bytes',
            'Content-Range': f'bytes {start}-{end}/{size}', 'Cross-Origin-Resource-Policy': 'same-origin',
            'Content-Disposition': "attachment; filename*=UTF-8''" + quote(entry['name'], safe='')})

    async def media_download(self, request, token, entry, authority):
        """The whole streamed file as a download, in STREAM_RANGE pieces. Each
        piece checks the generation and the file's stamp again; a change ends the download,
        whose declared length then stays incomplete."""
        files = WorkspaceFiles(authority.owner, authority, self.audit, self.connect, generation=entry['generation'])
        size = entry['size']
        response = web.StreamResponse(headers={
            **HEADERS, 'Content-Type': 'application/octet-stream', 'Cross-Origin-Resource-Policy': 'same-origin',
            'Content-Disposition': "attachment; filename*=UTF-8''" + quote(entry['name'], safe='')})
        response.content_length = size
        await response.prepare(request)
        for start in range(0, size, STREAM_RANGE):
            try:
                data = await asyncio.to_thread(self._with_media, files.stream_range, entry['path'], entry['stamp'],
                                               start, min(STREAM_RANGE, size - start))
            except (FilesBusy, ProviderDenied, FileError, OSError, ValueError, KeyError, TypeError, TimeoutError) as exc:
                refused('files/media', 200, reason_of(exc))
                response.force_close()
                return response
            await response.write(data)
        await response.write_eof()
        return response

    async def handle(self, request):
        action = request.match_info['operation']
        authority = await self.authenticate(request)
        if action in MANAGE_ROUTES:
            return await self.change(request, authority, action, await self.body(request, MANAGE_ROUTES[action][1]))
        fields = {'status': set(), 'start': set(), 'list': {'path', 'after', 'revision', 'generation'},
                  'read': {'path', 'generation'}, 'observe': {'path', 'generation'},
                  'render': {'path', 'generation'}}[action]
        values = await self.body(request, fields)
        if action == 'start':
            return await self.start_computer(authority)
        leased = action != 'status'
        if leased and not self.response_slots.acquire(blocking=False):
            raise web.HTTPTooManyRequests(headers={**HEADERS, 'Retry-After': '2'})
        try:
            return await self.respond(request, authority, action, values)
        finally:
            if leased:
                self.response_slots.release()

    async def respond(self, request, authority, action, values):
        try:
            if action != 'status':
                path_checked(values['path'], root=action == 'list')
                generation = values['generation']
                if generation is not None or action in ('read', 'observe', 'render'):
                    integer(generation, 1, 2**53 - 1)
                if action == 'list':
                    after, revision = values['after'], values['revision']
                    path_checked(after, root=True)
                    if '/' in after or bool(after) != (revision is not None) or after and generation is None:
                        raise FileError('invalid-request')
                    if revision is not None and (type(revision) is not str or not re.fullmatch('[0-9a-f]{64}', revision)):
                        raise FileError('invalid-request')
            # A rendering needs an image whose file service can render.
            authority.render = action == 'render'
            result = await asyncio.to_thread(self.execute, authority, action, values)
            if action == 'render' and sniff('deck.pdf', result) != 'application/pdf':
                raise FileError('unavailable')
            if action != 'status':
                expected = values['generation'] if action in ('read', 'observe', 'render') else result['generation']
                target = await asyncio.to_thread(authority.current, authority.owner)
                if target.generation != expected:
                    raise tagged(ProviderDenied('Workspace files unavailable.'), 'generation-changed')
        except FilesBusy:
            raise web.HTTPTooManyRequests(headers={**HEADERS, 'Retry-After': '2'}) from None
        except (ProviderDenied, FileError, OSError, ValueError, KeyError, TypeError, TimeoutError) as exc:
            if action == 'status':
                refused('files/status', 200, reason_of(exc))
                return web.json_response(UNAVAILABLE, headers=HEADERS)
            # Issue 203: a refused list or read on a computer that is not awake answers
            # the status result, so the page shows the computer state, not a folder error.
            # It still denies; it names no path and opens no guest connection.
            authority.render = False
            current = await asyncio.to_thread(self.state, authority)
            if current is not None and current['state'] != 'awake':
                refused('files/' + action, 409, reason_of(exc))
                return web.json_response(current, status=409, headers=HEADERS)
            raise not_found('files/' + action, exc) from None
        if action == 'status':
            return web.json_response(result, headers=HEADERS)
        if action in ('read', 'render'):
            name = display_name(values['path'].rsplit('/', 1)[-1])
            if action == 'render':
                name = name.rsplit('.', 1)[0] + '.pdf'
            data = result
            headers = {**HEADERS, 'Content-Type': 'application/octet-stream',
                'X-File-Type': sniff(name, result), 'X-File-Name': quote(name, safe=''),
                'Content-Disposition': "attachment; filename*=UTF-8''" + quote(name, safe='')}
        else:
            data = json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode()
            headers = {**HEADERS, 'Content-Type': 'application/json'}
        response = web.StreamResponse(headers=headers)
        response.content_length = len(data)
        await response.prepare(request)
        # All guest bytes were verified first. Retain capacity during network
        # backpressure, and stop delivery if the current authority changes.
        for offset in range(0, len(data), CHUNK_LIMIT):
            try:
                target = await asyncio.to_thread(authority.current, authority.owner)
                if target.generation != expected:
                    raise ProviderDenied('Workspace file authority changed.')
            except (ProviderDenied, OSError, ValueError, KeyError, TypeError, TimeoutError):
                response.force_close()
                return response  # The declared content length remains incomplete.
            await response.write(data[offset:offset + CHUNK_LIMIT])
        await response.write_eof()
        return response


def mount_workspace_files(app, registry, provider, origin, *, audit, admit, cookie_name='sessionid', connect=connect_files,
                          start=None):
    edge = WorkspaceFileEdge(registry, provider, origin, audit, admit, cookie_name=cookie_name, connect=connect,
                             start=start)
    app.router.add_post('/workspace/files/upload', edge.upload)
    app.router.add_post('/workspace/files/stream', edge.stream_start)
    app.router.add_get('/workspace/files/media/{token:[A-Za-z0-9_-]{43}}', edge.media)
    app.router.add_post('/workspace/files/{operation:status|start|list|read|observe|render|mkdir|move|trash|trash-list|restore|purge|empty}',
                        edge.handle)
    app.router.add_post('/workspace/skills/{operation:list|read|save|delete}', edge.skills)
    app.router.add_post('/workspace/notes/{operation:read|append|save}', edge.notes)
    return edge
