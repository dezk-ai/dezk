"""Current node-group operations over closed records and unchanged wire calls."""
from .identifiers import json_copy
import json
import os
from pathlib import Path

from .desktop_authority import canonical_bytes, integer_checked, uuid_checked
from .dispatch_changes import report
from .admission_owner import owner_checked
from .bot_dispatch import MAX_RUN_SECONDS
from .errors import ProviderDenied
from .node_authority import _closed

# The drain and seal reads of a node service group.
from .node_group_checks import ServiceGenerationSeals as NodeGenerationSeals  # noqa: F401
from .node_group_checks import require_group_open


def _migration_checked(core):
    if os.path.lexists(Path(core.path).parent/'fleet-migration-blocked'):
        raise ProviderDenied('Node dispatch offline migration remains unresolved.')

# ADR 0281 amendment 7: a retired run is the fence against a second admit of its run. A new grant
# needs a run deadline in the next MAX_RUN_SECONDS (900 s), so a replayed admit is refused by then, and the
# run can go an hour after it retired. The delete guard of migration 0004 holds the same time in the database.
RUN_RETENTION_SECONDS=3600
if RUN_RETENTION_SECONDS<MAX_RUN_SECONDS+1800:raise ImportError('Run retention must outlast a run deadline.')
RUN_PURGE_INTERVAL_SECONDS=60
RUN_PURGE_BATCH=512
RUN_PURGE_BATCHES=8

def purge_runs(core):
    """Delete old retired runs after a retire, at most once in each interval and in bounded batches.
    A failure deletes nothing; the next pass tries again."""
    now=core._now()
    if now-core.__dict__.get('_runs_purged',float('-inf'))<RUN_PURGE_INTERVAL_SECONDS:return 0
    core._runs_purged=now
    deleted=0
    try:
        for _ in range(RUN_PURGE_BATCHES):
            with core.records.transaction(shared=True):
                batch=core.records.purge_runs(now-RUN_RETENTION_SECONDS,now,RUN_PURGE_BATCH)
            deleted+=batch
            if batch<RUN_PURGE_BATCH:break
    except ProviderDenied:
        pass
    return deleted

def dispatch_state(core):
    _migration_checked(core)
    with core.records.transaction(readonly=True):current=core.records.group('dispatch')
    return dict(identity=current['identity'],node=core.binding.node,incarnation=current['incarnation'],drain=current['drain'])

def dispatch_check(core, run):
    # Bots, model sessions and key releases check a run per call;
    # the binding, drain, run and seal reads are one statement in one snapshot.
    _migration_checked(core);uuid_checked(run)
    view=core.records.dispatch_view(run)
    if view['drain'] is not None:raise ProviderDenied('Node dispatch fleet is draining.')
    row=view['run']
    claim,grant=core._decode_record(None if row is None else (row['claim'],row['grant'],row['retired']))
    if row['owner']!=owner_checked(claim['owner']) or row['generation']!=claim['generation']:
        raise ProviderDenied('Node dispatch journal binding conflicts.')
    if view['sealed']:raise ProviderDenied('Workspace authority generation is sealed.')
    core._current(claim,grant)
    return json_copy(grant)

def dispatch_handle(core, request, uid):
    from .node_dispatch import checked_claim
    if type(uid) is not int or uid!=core.controller_uid and uid not in core.reader_uids:
        raise ProviderDenied('Node dispatch caller denied.')
    # ADR 0281 amendments (2026-11-10): a check and a live read wait for no writer;
    # each reads one snapshot, so it sees a write before or after it. Admit, renew and
    # retire share the lock too, so that close waits for them. Admit and renew order on
    # the lock of their workspace owner. A retire of a run that has no row yet writes a
    # tombstone, so a retire and an admit of one run also order on the lock of that run.
    # Their transactions lock the configuration row FOR SHARE, so writes of different
    # workspaces do not wait for each other in PostgreSQL either.
    with core.lock.shared():
        if core.db is None or type(request) is not dict:raise ProviderDenied('Node dispatch unavailable.')
        action=request.get('action')
        if action=='check':
            _closed(request,{'action','run'})
            return dispatch_check(core,request['run'])
        if action in ('admit','renew'):
            # The write transaction of an admit or renew refuses a drain (require_group_open), so
            # no separate read of the group comes first; a blocked offline migration still refuses here.
            _migration_checked(core)
        if action=='live':
            _closed(request,{'action','message'});uuid_checked(request['message'])
            with core.records.transaction(readonly=True):
                after=None
                while True:
                    rows=core.records.live_run_page(after)
                    if not rows:return False
                    for row in rows:
                        claim=json.loads(row['claim'])
                        if isinstance(claim,dict) and isinstance(claim.get('context'),dict) and claim['context'].get('message')==request['message']:
                            return True
                    after=rows[-1]['run']
        if uid!=core.controller_uid:raise ProviderDenied('Node dispatch controller required.')
        if action=='admit':
            _closed(request,{'action','claim','run_deadline'})
            claim=checked_claim(request['claim']);run=claim['slot']
            with core.writers.held(owner_checked(claim['owner'])),core.writers.held(('run',run)):
                return _admit(core,request,claim,run)
        elif action=='renew':
            _closed(request,{'action','run','sequence'});integer_checked(request['sequence'],1)
            claim,_=core._record(request['run'])
            with core.writers.held(owner_checked(claim['owner'])),core.writers.held(('run',claim['slot'])):
                return _renew(core,request)
        elif action=='retire':
            _closed(request,{'action','run'});uuid_checked(request['run'])
            with core.writers.held(('run',request['run'])),core.records.transaction(shared=True):
                core.records.retire_run(request['run'],now=core._now())
            report(core,request['run'])
            purge_runs(core)
            return True
        else:raise ProviderDenied('Node dispatch operation denied.')


def _admit(core, request, claim, run):
    # The seal is checked inside the write transaction below (require_group_open), so a sealed
    # generation still refuses a new admission. The transaction also answers a retry with its stored
    # grant, so no read comes before it, and no seal read after it.
    # ADR 0281 amendment of 2026-11-12 (decision H): the node authority is read once, before the transaction.
    # The new grant is made from that read, and the run's first check reads the node authority again.
    source=core._source(claim)
    spent,retried,admitted=[],None,None
    keep=getattr(core.records,'keep_view',None)
    with core.records.transaction(shared=True):
        require_group_open(core.records,'dispatch',claim['owner'],claim['generation'])
        row=core.records.run(run)
        if row is not None:
            retried=core._decode_record((row['claim'],row['grant'],row['retired']))
        else:
            ceiling=tuple(sorted(set(core.ceiling)&set(source['policy']['operations'])))
            grant=core._grant(claim,source,request['run_deadline'],1,ceiling)
            # Only the owner's runs that can change this admit; a run that retired in this generation cannot.
            # ADR 0300: several runs of different agents may be active in one generation; admission decides how
            # many. A run of a later generation still makes this claim stale.
            for prior,generation,_inactive in core.records.owner_runs(owner_checked(claim['owner']),claim['generation']):
                if type(generation) is not int:raise ProviderDenied('Node dispatch journal binding conflicts.')
                if generation>claim['generation']:
                    raise ProviderDenied('Node workspace generation is stale.')
                if generation<claim['generation']:
                    core.records.retire_run(prior,spent=True,now=core._now());spent.append(prior)
            admitted=dict(run=run,owner=owner_checked(claim['owner']),generation=claim['generation'],
                claim=canonical_bytes(claim).decode(),grant=canonical_bytes(grant).decode(),retired=False)
            core.records.insert_run(admitted)
            seen=None if keep is None else core.records.view_mark(run)
    if retried is not None:
        old_claim,grant=retried
        if old_claim!=claim or request['run_deadline']!=grant['run_deadline']:
            raise ProviderDenied('Conflicting node admission retry.')
        core._current(claim,grant)
        return json_copy(grant)
    for prior in spent:report(core,prior)
    if keep is not None:
        # The transaction checked the drain and the seal and wrote the run: the run's first check uses
        # this view, unless another write committed since the transaction read the drain (ADR 0281).
        keep(run,dict(drain=None,sealed=False,run={key:admitted[key] for key in ('owner','generation','claim','grant','retired')}),seen)
    return json_copy(grant)


def _renew(core, request):
    # The first check reads the run's dispatch view, which also holds the drain and the seal; the
    # write transaction checks both again, so the renewed grant needs no second seal read.
    # Decision H: the node authority is read once, before the transaction, as in an admit.
    uuid_checked(request['run'])
    view=core.records.dispatch_view(request['run'])
    if view['drain'] is not None:raise ProviderDenied('Node dispatch fleet is draining.')
    row=view['run']
    claim,grant=core._decode_record(None if row is None else (row['claim'],row['grant'],row['retired']))
    if view['sealed']:raise ProviderDenied('Workspace authority generation is sealed.')
    source=core._current(claim,grant)
    if grant['sequence']==request['sequence']+1:return json_copy(grant)
    if grant['sequence']!=request['sequence']:raise ProviderDenied('Node renewal sequence conflicts.')
    original=canonical_bytes(grant).decode()
    grant=core._grant(claim,source,grant['run_deadline'],grant['sequence']+1,grant['ceiling'])
    with core.records.transaction(shared=True):
        require_group_open(core.records,'dispatch',claim['owner'],claim['generation'])
        row=core.records.run(claim['slot'])
        if row is None or row['retired'] or row['grant']!=original:
            raise ProviderDenied('Original node renewal record required.')
        if not core.records.renew_run(claim['slot'],canonical_bytes(grant).decode()):
            raise ProviderDenied('Original node renewal record required.')
    report(core,claim['slot'])
    return json_copy(grant)
