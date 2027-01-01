"""One durable node dispatch record; application guard, not guest fencing."""
from .identifiers import json_copy
from dataclasses import asdict
import fcntl
import json
import math
import os
from pathlib import Path
import stat
import time

from .bot_dispatch import MAX_RUN_SECONDS, ROLES, grant_checked
from .service_rpc import rpc
from .desktop_authority import digest_checked, identity_checked, integer_checked, uuid_checked
from .admission_owner import owner_checked
from .errors import FreshnessUnavailable, ProviderDenied
from .managed_policy_state import _private_file
from .node_authority import NodeAuthorityBinding, _closed, _ordered, unsupported_destinations
from .node_authority_runtime import company_binding, current_company_binding, held, read_node_authority
from .synchronized import KeyedLock, SharedLock


def checked_claim(value):
    _closed(value, {'owner', 'generation', 'slot', 'kind', 'context'})
    if value['kind'] != 'bot':
        raise ProviderDenied('Bot admission claim required.')
    owner_checked(value['owner'])
    uuid_checked(value['slot'])
    integer_checked(value['generation'], 1)
    context = value['context']
    _closed(context, {'conversation', 'message', 'bot_version', 'statement_version',
                      'session_digest', 'permission_revision'})
    for field in ('conversation', 'message', 'bot_version'):
        uuid_checked(context[field])
    integer_checked(context['statement_version'], 1)
    digest_checked(context['session_digest'])
    integer_checked(context['permission_revision'])
    return json_copy(value)


class NodeDispatchService:
    def __init__(self, directory, *, node_path, binding, node_uid, controller_uid,
                 reader_uids, placements, ceiling, wall=time.time, records=None):
        self.identities_checked(binding, node_uid, controller_uid, reader_uids, wall)
        _closed(placements, ROLES)
        for item in placements.values():
            _closed(item, {'id', 'incarnation'})
            identity_checked(item['id'])
            uuid_checked(item['incarnation'])
        if len({item['id'] for item in placements.values()}) != len(ROLES):
            raise ProviderDenied('Distinct effect placements required.')
        _ordered(ceiling)
        self.binding, self.node_path, self.node_uid = binding, node_path, node_uid
        self.controller_uid, self.reader_uids = controller_uid, reader_uids
        self.placements, self.ceiling, self.wall = json_copy(placements), ceiling, wall
        # ADR 0281 and its 2026-11-10 amendments: checks and dispatch writes share the
        # lock; admit and renew order on the lock of their workspace owner; close and
        # the fleet operations take the lock exclusive.
        self.lock = SharedLock()
        self.writers = KeyedLock()
        # ADR 0282 decision 2: the change feed of this node, when the node world serves one.
        self.feed = None
        self.db = self.file_lock = None
        self.records = records
        directory = Path(directory).absolute()
        try:
            for parent in (directory, *directory.parents):
                info = parent.lstat()
                if not stat.S_ISDIR(info.st_mode):
                    raise ProviderDenied('Node dispatch ancestry must be directories.')
                if parent == directory:
                    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                        raise ProviderDenied('Private node dispatch directory required.')
                elif info.st_mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX):
                    raise ProviderDenied('Node dispatch ancestry is writable.')
            if records is None:
                raise ProviderDenied('Node dispatch records required.')
            self.file_lock = _private_file(directory / 'dispatch.lock')
            fcntl.flock(self.file_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            from .service_rpc import canonical
            from .node_process_operations import NodeGenerationSeals, dispatch_state
            self.path = directory/'dispatch.sqlite3' # Historical name only; never opened.
            expected=records.binding()
            if expected['node']!=binding.node or expected['launch_binding']!=canonical(asdict(binding)):
                raise ProviderDenied('Original node dispatch assignment required.')
            self.db=NodeGenerationSeals(records,'dispatch')
            dispatch_state(self)
            # Process loss cannot restore a live host channel from a saved grant.
            with records.transaction():records.restart_dispatch()
        except Exception:
            self.close()
            raise

    @staticmethod
    def identities_checked(binding, node_uid, controller_uid, reader_uids, wall):
        if (type(binding) is not NodeAuthorityBinding or type(node_uid) is not int or node_uid < 0
                or type(controller_uid) is not int or controller_uid < 0
                or type(reader_uids) is not frozenset or not reader_uids
                or any(type(uid) is not int or uid < 0 for uid in reader_uids)
                or controller_uid in reader_uids or not callable(wall)):
            raise ProviderDenied('Distinct trusted node dispatch identities required.')

    def close(self):
        with self.lock:
            if self.db is not None:
                self.db.close()
                self.db = None
        if self.file_lock is not None:
            os.close(self.file_lock)
            self.file_lock = None

    def _now(self):
        now = self.wall()
        if type(now) not in (float, int) or not math.isfinite(now):
            raise ProviderDenied('Node dispatch clock unavailable.')
        return now

    def _source(self, claim):
        # ADR 0107: the owner's company selects its binding on this node; the
        # journal's assignment stays the launch binding, which names the node.
        binding = current_company_binding(self.node_path, launch=self.binding, server_uid=self.node_uid,
                                          tenant=claim['owner']['tenant'], refusal='Node dispatch owner unavailable.')
        context = claim['context']
        # Wait out the install of a changed document; a final refusal is raised at once.
        current = held(lambda: read_node_authority(self.node_path, binding=binding, server_uid=self.node_uid,
                                                   session_digest=context['session_digest'],
                                                   named=binding.tenant != self.binding.tenant))
        session, policy = current['session'], current['policy']
        if (session['subject'] != claim['owner']['subject']
                or session['workspace'] != claim['owner']['workspace']
                or session['permission_revision'] != context['permission_revision']
                or unsupported_destinations(policy['destinations']) or policy['obligations'] or policy['resource_ceilings']
                or 'bot:dispatch' not in policy['operations']):
            raise ProviderDenied('Current node dispatch permission unavailable.')
        return current

    def _record(self, run):
        uuid_checked(run)
        if self.records is None:
            raise ProviderDenied('Node dispatch unavailable.')
        with self.records.transaction(readonly=True):record=self.records.run(run)
        return self._decode_record(None if record is None else (record['claim'],record['grant'],record['retired']))

    def _decode_record(self, row):
        if row is None or row[2]:
            raise ProviderDenied('Node run missing or retired.')
        claim = checked_claim(json.loads(row[0]))
        grant = grant_checked(json.loads(row[1]))
        expected = dict(owner=claim['owner'], generation=claim['generation'], run=claim['slot'], **claim['context'])
        if grant['schema'] != 2 or any(grant[key] != value for key, value in expected.items()):
            raise ProviderDenied('Node dispatch journal binding conflicts.')
        return claim, grant

    def _current(self, claim, grant):
        source = self._source(claim)
        session, applied = source['session'], source['applied']
        now = self._now()
        ends = {'grant': grant['expires_at'], 'run deadline': grant['run_deadline'],
                'login': session['expires_at_ms'] / 1000, 'document': applied['expires_at_ms'] / 1000}
        if (session['session_epoch'] != grant['session_epoch']
                or not set(grant['ceiling']) <= set(source['policy']['operations']).intersection(self.ceiling)
                or grant['node_revision'] > applied['revision']
                or grant['node_binding'] != source['applied']['binding']
                or grant['consumers'] != self.placements
                or now + .5 >= min(ends.values())
                or grant['issued_at'] > now + .25):
            # The log names the limit that ended first, or none for a changed binding.
            first = min(ends, key=ends.get)
            raise ProviderDenied('Node dispatch authority ended'
                                 + (f': {first}.' if now + .5 >= ends[first] else '.'))
        return source

    def _grant(self, claim, source, deadline, sequence, ceiling):
        now = self._now()
        # ADR 0281 amendment 7: a new grant needs a deadline in the next MAX_RUN_SECONDS. So an admit
        # replayed after its run row was deleted is refused, and that row can go an hour after it retired.
        if type(deadline) not in (int, float) or not math.isfinite(deadline) or not now < deadline <= now + MAX_RUN_SECONDS:
            raise ProviderDenied('Invalid node dispatch deadline.')
        session, applied = source['session'], source['applied']
        result = dict(kind='bot-dispatch', schema=2, owner=claim['owner'], generation=claim['generation'],
            run=claim['slot'], **claim['context'], session_epoch=session['session_epoch'],
            consumers=self.placements, node_binding=json_copy(applied['binding']), node_revision=applied['revision'],
            ceiling=list(ceiling), sequence=sequence, issued_at=now, run_deadline=deadline,
            expires_at=min(now + 30, deadline, session['expires_at_ms'] / 1000 - .5,
                           applied['expires_at_ms'] / 1000 - .5))
        if result['expires_at'] <= now + .5:
            raise ProviderDenied('Insufficient node dispatch lifetime.')
        return grant_checked(result)

    def handle(self, request, uid):
        try:
            return self._handle(request, uid)
        except (ValueError, TypeError, KeyError) as exc:
            raise ProviderDenied('Node dispatch unavailable or invalid.') from exc

    def _handle(self, request, uid):
        # docs/editions.md: a subclass of a part may answer further actions first; this core refuses any other.
        from .node_process_operations import dispatch_handle
        return dispatch_handle(self, request, uid)


class NodeDispatchClient:
    def __init__(self, path, *, binding, server_uid, changes=None):
        if (type(binding) is not NodeAuthorityBinding or type(server_uid) is not int or server_uid < 0
                or any(value is not None and (not isinstance(value, (str, Path)) or not Path(value).is_absolute()
                                              or '\x00' in str(value)) for value in (path, changes))
                or path is None):
            raise ProviderDenied('Trusted node dispatch endpoint required.')
        self.path, self.binding, self.server_uid = path, binding, server_uid
        # ADR 0282 decision 2: with the node switch on, kept check results follow the change feed.
        from .dispatch_changes import DispatchCopy
        self.copy = None if changes is None else DispatchCopy(changes, server_uid=server_uid)

    def call(self, request):
        result = rpc(self.path, request, expected_uid=self.server_uid)
        if request['action'] == 'retire':
            if result is not True:
                raise ProviderDenied('Node retirement not confirmed.')
            return True
        if request['action'] == 'live':
            if type(result) is not bool:
                raise ProviderDenied('Invalid node dispatch reply.')
            return result
        grant_checked(result)
        now = time.time_ns() / 1_000_000_000
        # ADR 0107: a grant carries its owner's company binding on this node.
        company_binding(self.binding, result['node_binding'], result['owner']['tenant'],
                        'Node dispatch reply assignment mismatch or expired.')
        if (result['schema'] != 2
                or now + .5 >= result['run_deadline'] or result['issued_at'] > now + .25):
            raise ProviderDenied('Node dispatch reply assignment mismatch or expired.')
        if now + .5 >= result['expires_at']:
            # A lease that lapsed before the run's deadline is a slow renewal, and
            # a held read asks again (iteration 181, 2026-09-23).
            raise FreshnessUnavailable('Node dispatch reply assignment mismatch or expired.')
        return result

    def live(self, message):
        """Whether an unretired run carries this message."""
        return self.call({'action': 'live', 'message': message})

    def close(self):
        """End the change feed poll of a client that keeps check results."""
        if self.copy is not None:
            self.copy.close()

    def check(self, run):
        copy, mark = self.copy, None
        if copy is not None:
            copy.start()
            kept = copy.lookup(run)
            if kept is not None:
                return kept
            mark = copy.mark()
        value = self.call({'action': 'check', 'run': run})
        if value['run'] != run:
            raise ProviderDenied('Node dispatch reply run mismatch.')
        if copy is not None:
            copy.keep(run, value, mark)
        return value
