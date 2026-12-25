"""Approved inbound app records at the edge (ADR 0138).

The control plane publishes each app's record through the desktop authority socket.
The registry keeps revisions monotonic, never reactivates a stopped app, and stores
its state durably beside the device file registry. The edge looks an app up by the
digest of its app id and the tenant in the request path; it never holds an app id.
A stopped record notifies the edge so that open connections end.
The publication cycle has its own socket, and it can only make an active public
app open for its owner alone.
A halt asks the edge to end the program of a stopped app, unless another active
app of the same owner still uses that port.

A members-only app is reached only with a visit that the control plane publishes.
Visits live in memory: they last at most an hour, and after an edge restart the signed-in
pane asks for a new one.
"""

import json
import os
import stat
import time
from copy import deepcopy
from pathlib import Path

from .app_contract import (VISIT_SECONDS, VISIT_VISIBILITIES, checked_halt, checked_record, checked_visit,
                           checked_visit_end)
from .firecracker import ProviderDenied, durable_json

MAX_RECORDS = 20_000
MAX_STATE_BYTES = 32 * 1024 * 1024
MAX_VISITS = 50_000
# A visit's expiry may be this far past the visit period, for clock skew between processes.
VISIT_SKEW = 60
IDENTITY = ('app', 'owner', 'id_digest', 'port', 'command', 'cwd', 'name')


class AppRegistry:
    def __init__(self, *, state_path=None, clock=time.time):
        self.state_path = Path(state_path) if state_path is not None else None
        self.clock = clock
        self.apps = {}
        self.by_digest = {}
        self.visits = {}
        self.stopped = []
        self.halter = None
        if self.state_path is not None:
            self._load()

    def on_stop(self, callback):
        """`callback(app)` runs when an app's record is stopped."""
        self.stopped.append(callback)

    def on_halt(self, callback):
        """`await callback(owner, port)` ends the program of a stopped app."""
        self.halter = callback

    async def halt(self, halt):
        """End the program of one stopped app; returns one of HALT_RESULTS. The owner and
        port come from the record, so a halt reaches only a port that a stopped app named."""
        value = checked_halt(halt)
        record = self.apps.get(value['app'])
        if record is None or record['state'] not in ('paused', 'stopped'):
            raise ProviderDenied('Halt app unavailable.')
        if any(other['state'] == 'active' and other['owner'] == record['owner'] and other['port'] == record['port']
               for other in self.apps.values()):
            # A successor or another app of the owner still serves this port.
            return 'idle'
        if self.halter is None:
            return 'unavailable'
        return await self.halter(deepcopy(record['owner']), record['port'])

    def _load(self):
        path = self.state_path
        try:
            parent = path.parent.lstat()
            if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or parent.st_mode & 0o022:
                raise ProviderDenied('App registry directory unavailable.')
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise ProviderDenied('App registry unavailable.') from exc
        try:
            with os.fdopen(descriptor, 'rb') as source:
                info = os.fstat(source.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                        or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                        or info.st_size > MAX_STATE_BYTES):
                    raise ProviderDenied('App registry unavailable.')
                state = json.loads(source.read(MAX_STATE_BYTES + 1))
            if (type(state) is not dict or set(state) != {'schema', 'apps'} or state['schema'] not in (1, 2)
                    or type(state['apps']) is not list or len(state['apps']) > MAX_RECORDS):
                raise ProviderDenied('App registry unavailable.')
            apps = {}
            for record in state['apps']:
                value = checked_record(record)
                if value['app'] in apps:
                    raise ProviderDenied('App registry unavailable.')
                apps[value['app']] = value
        except (OSError, ValueError, TypeError, UnicodeError, KeyError) as exc:
            raise ProviderDenied('App registry unavailable.') from exc
        self._replace(apps)

    def _replace(self, apps):
        by_digest = {}
        for value in apps.values():
            if value['state'] == 'active':
                if value['id_digest'] in by_digest:
                    raise ProviderDenied('Conflicting app publication.')
                by_digest[value['id_digest']] = value['app']
        self.apps, self.by_digest = apps, by_digest

    def publish(self, record):
        value = checked_record(record)
        previous = self.apps.get(value['app'])
        if previous is not None:
            if any(previous[field] != value[field] for field in IDENTITY):
                raise ProviderDenied('Conflicting app publication.')
            if value['revision'] < previous['revision'] or (
                    value['revision'] == previous['revision'] and value != previous):
                raise ProviderDenied('Stale app publication.')
            if previous['state'] == 'stopped' and value['state'] != 'stopped':
                raise ProviderDenied('Stopped app publication.')
        elif len(self.apps) >= MAX_RECORDS:
            raise ProviderDenied('App publication capacity unavailable.')
        other = self.by_digest.get(value['id_digest'])
        if value['state'] == 'active' and other is not None and other != value['app']:
            raise ProviderDenied('Conflicting app publication.')
        apps = {**self.apps, value['app']: value}
        if self.state_path is not None:
            try:
                durable_json(self.state_path, {'schema': 2, 'apps': list(apps.values())})
            except OSError as exc:
                raise ProviderDenied('App registry unavailable.') from exc
        self._replace(apps)
        if value['state'] != 'active' or value['visibility'] not in VISIT_VISIBILITIES:
            self.end_visits({'by': 'app', 'value': value['app']})
        if value['state'] != 'active':
            # A paused app's open requests end as a stopped app's do.
            for callback in self.stopped:
                callback(value['app'])
        return {'revision': value['revision']}

    def narrow(self, record):
        """The only change that the publication cycle may send: an active shared app opens only for
        its owner. The record must equal the current one, except for a later revision, `private` and no wake."""
        value = checked_record(record)
        previous = self.apps.get(value['app'])
        if (previous is None or previous['state'] != 'active' or previous['visibility'] not in ('public', 'company')
                or value != {**previous, 'revision': value['revision'], 'visibility': 'private', 'wake': ''}):
            raise ProviderDenied('App narrowing refused.')
        result = self.publish(value)
        if previous['visibility'] == 'company':
            # Private apps still admit their owner, so end only colleague visits when leaving company reach.
            for digest in [key for key, visit in self.visits.items()
                           if visit['app'] == value['app'] and not visit['owner']]:
                del self.visits[digest]
        return result

    def publish_visit(self, visit):
        """Admit one visit to an active members-only app, or its owner's to a public app, for at most VISIT_SECONDS."""
        value = checked_visit(visit)
        app = self.apps.get(value['app'])
        now = self.clock()
        # A public app admits only its owner's visit, so the owner edits it in a pane (owner, 2026-11-12).
        if app is None or app['state'] != 'active' or not (
                app['visibility'] in VISIT_VISIBILITIES or app['visibility'] == 'public' and value['owner']):
            raise ProviderDenied('Visit app unavailable.')
        if not now < value['expires_at'] <= now + VISIT_SECONDS + VISIT_SKEW:
            raise ProviderDenied('Invalid visit expiry.')
        known = self.visits.get(value['visit_digest'])
        if known is not None and (known['app'], known['member'], known['session_digest']) != (
                value['app'], value['member'], value['session_digest']):
            # A renewal keeps its code only for the same app, member, and session.
            raise ProviderDenied('Visit conflicts.')
        if known is None and len(self.visits) >= MAX_VISITS:
            self.visits = {digest: item for digest, item in self.visits.items() if item['expires_at'] > now}
            if len(self.visits) >= MAX_VISITS:
                raise ProviderDenied('Visit capacity unavailable.')
        self.visits[value['visit_digest']] = value
        return {'expires_at': value['expires_at']}

    def end_visits(self, end):
        """End every visit of a member, a session, or an app, or one visit; returns how many."""
        value = checked_visit_end(end)
        field = {'member': 'member', 'session': 'session_digest', 'visit': 'visit_digest', 'app': 'app'}[value['by']]
        ended = [digest for digest, visit in self.visits.items() if visit[field] == value['value']]
        for digest in ended:
            del self.visits[digest]
        return {'ended': len(ended)}

    def visit(self, digest, app):
        """The current visit with this code digest to this app, or None."""
        value = self.visits.get(digest)
        if value is None or value['app'] != app:
            return None
        if value['expires_at'] <= self.clock():
            del self.visits[digest]
            return None
        return dict(value)

    def lookup(self, tenant, id_digest):
        """The active app whose id digest matches under exactly this tenant, or None."""
        app = self.by_digest.get(id_digest)
        value = self.apps.get(app) if app is not None else None
        if value is None or value['state'] != 'active' or value['owner']['tenant'] != tenant:
            return None
        return deepcopy(value)

    def current(self, app, revision):
        """Whether an admitted request's record is still the active, unchanged record."""
        value = self.apps.get(app)
        return value is not None and value['state'] == 'active' and value['revision'] == revision
