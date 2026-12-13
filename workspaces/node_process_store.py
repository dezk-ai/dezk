"""Fixed node-process queries; callers never supply SQL or a schema name."""
from uuid import UUID
from copy import deepcopy
import time

from .errors import ProviderDenied

AUTHORITY_COLUMNS = ('tenant', 'binding', 'required_revision', 'candidate')
GROUP_COLUMNS = ('role', 'identity', 'service', 'incarnation', 'drain')
RUN_COLUMNS = ('run', 'owner', 'generation', 'claim', 'grant', 'retired')


class NodeProcessQueries:
    # These records read the groups and seals that the open dispatch checks, and they write the runs and the
    # startup. The open edition writes no seal or drain, so each read of a seal or a drain finds none.
    prefix = ''
    marker = '?'

    def _id(self, value):
        return UUID(value).hex

    def _query(self, statement, values=()):
        return self._execute(statement.replace('{schema}', self.prefix).replace('?', self.marker), values)

    @staticmethod
    def _uuid(value):
        return None if value is None else str(UUID(str(value)))

    def binding(self):
        return deepcopy(self.expected)

    def enroll_authority(self, binding):
        from .service_rpc import canonical
        from .node_authority import NodeAuthorityBinding
        checked = NodeAuthorityBinding(**binding)
        if checked.node != self.expected['node']:
            raise ProviderDenied('Original node authority assignment required.')
        encoded = canonical(binding)
        self._query('INSERT INTO {schema}authorities(tenant,store,binding,required_revision,candidate) '
                    'VALUES (?,?,?,0,NULL) ON CONFLICT(tenant) DO NOTHING',
                    (self._id(checked.tenant), self.store, encoded))
        if self.authority(checked.tenant)['binding'] != encoded:
            raise ProviderDenied('Original company node binding required.')

    def authority(self, tenant):
        row = self._query('SELECT '+','.join(AUTHORITY_COLUMNS)+
            ' FROM {schema}authorities WHERE tenant=? AND store=?', (self._id(tenant), self.store)).fetchone()
        if row is None:
            raise ProviderDenied('Current node owner is unavailable.')
        result = dict(zip(AUTHORITY_COLUMNS, row, strict=True))
        result['tenant'] = self._uuid(result['tenant'])
        if result['candidate'] is not None:
            result['candidate'] = bytes(result['candidate'])
        return result

    def remember(self, tenant, required_revision, candidate):
        current = self.authority(tenant)
        if type(required_revision) is not int or not current['required_revision'] <= required_revision < 2**63:
            raise ProviderDenied('Monotonic node revision required.')
        changed = self._query('UPDATE {schema}authorities SET required_revision=?,candidate=? '
                             'WHERE tenant=? AND store=? AND required_revision=?',
            (required_revision, candidate, self._id(tenant), self.store, current['required_revision'])).rowcount
        if changed != 1:
            raise ProviderDenied('Node authority changed during persistence.')

    def group(self, role):
        row = self._query('SELECT '+','.join(GROUP_COLUMNS)+' FROM {schema}service_groups '
                          'WHERE role=? AND store=?', (role, self.store)).fetchone()
        if row is None:
            raise ProviderDenied('Original node service group required.')
        result = dict(zip(GROUP_COLUMNS, row, strict=True))
        for key in ('identity', 'incarnation', 'drain'):
            result[key] = self._uuid(result[key])
        return result

    def startup(self):
        # Saved grants do not restore live host channels.
        self._query('UPDATE {schema}runs SET retired=? WHERE retired=?', (True, False))

    def run(self, run):
        row = self._query('SELECT '+','.join('\"'+column+'\"' for column in RUN_COLUMNS)+' FROM {schema}runs WHERE run=?',
                          (self._id(run),)).fetchone()
        if row is None:
            return None
        result = dict(zip(RUN_COLUMNS, row, strict=True));result['run'] = self._uuid(result['run'])
        result['retired'] = bool(result['retired'])
        return result

    def owner_runs(self, owner, generation):
        """The owner's runs that can change an admit of ``generation``: a run that is not retired, and a
        run of another generation. A run that retired in this generation is not read."""
        after = None
        while True:
            rows = self._query('SELECT run,generation,retired FROM {schema}runs WHERE owner=? '
                'AND NOT (retired=? AND generation=?)'+
                ('' if after is None else ' AND run>?')+' ORDER BY run LIMIT 128',
                (owner, True, generation) if after is None else (owner, True, generation, self._id(after))).fetchall()
            if not rows:
                return
            for run, generation, retired in rows:
                yield self._uuid(run), generation, bool(retired)
            if len(rows) < 128:
                return  # A short page is the last; no query for an empty one.
            after = self._uuid(rows[-1][0])

    def run_page(self, after=None, *, limit=128):
        return self._page('runs', RUN_COLUMNS, 'run', after, limit)

    def insert_run(self, value):
        self._query('INSERT INTO {schema}runs('+','.join('\"'+column+'\"' for column in RUN_COLUMNS)+') VALUES (?,?,?,?,?,?)',
            (self._id(value['run']), *(value[key] for key in RUN_COLUMNS[1:])))

    def renew_run(self, run, grant):
        """True when the live run row took the renewal."""
        return self._query('UPDATE {schema}runs SET "grant"=? WHERE run=? AND retired=?',
                           (grant, self._id(run), False)).rowcount == 1

    def retire_run(self, run, *, spent=False, now=None):
        """``now``: the run's retired time (ADR 0281 amendment of 2026-11-12, decision G); the first one stays."""
        now = time.time() if now is None else float(now)
        if spent:
            self._query('UPDATE {schema}runs SET owner=NULL,generation=NULL,claim=\'{}\',"grant"=\'{}\',retired=?,'
                        'retired_at=COALESCE(retired_at,?) WHERE run=?', (True, now, self._id(run)))
        else:
            self._query("INSERT INTO {schema}runs(run,owner,generation,claim,\"grant\",retired,retired_at) "
                        "VALUES (?,NULL,NULL,'{}','{}',?,?) ON CONFLICT(run) DO UPDATE SET retired=?,"
                        "retired_at=COALESCE({schema}runs.retired_at,?)",
                        (self._id(run), True, now, True, now))

    def purge_runs(self, cutoff, now, limit=512):
        """Decision G: delete at most ``limit`` runs that retired before ``cutoff``, the oldest first, and
        return their number. A retired run with no time, from before this column, gets ``now`` first."""
        self._query('UPDATE {schema}runs SET retired_at=? WHERE run IN (SELECT run FROM {schema}runs '
                    'WHERE retired=? AND retired_at IS NULL LIMIT ?)', (float(now), True, limit))
        return self._query('DELETE FROM {schema}runs WHERE run IN (SELECT run FROM {schema}runs '
                           'WHERE retired=? AND retired_at<? ORDER BY retired_at LIMIT ?)',
                           (True, float(cutoff), limit)).rowcount

    def seal(self, role, owner, generation):
        row = self._query('SELECT command,incarnation FROM {schema}generation_seals '
            'WHERE group_role=? AND owner=? AND generation=?', (role, owner, generation)).fetchone()
        return None if row is None else dict(command=self._uuid(row[0]), incarnation=self._uuid(row[1]))

    def _page(self, table, columns, key, after, limit, *, predicate='', parameters=()):
        """One bounded page of ``table`` after ``after``; ``predicate`` is a fixed condition whose ``?`` placeholders
        take ``parameters``."""
        if type(limit) is not int or not 1 <= limit <= 128 or type(parameters) is not tuple:
            raise ProviderDenied('Bounded node records page required.')
        where, values = [], ()
        if after is not None:
            where.append(key+'>?');values += (self._id(after),)
        if predicate:
            where.append(predicate);values += parameters
        return self._query('SELECT '+','.join('\"'+column+'\"' for column in columns)+' FROM {schema}'+table+
            (' WHERE '+' AND '.join(where) if where else '')+' ORDER BY '+key+' LIMIT ?', values+(limit,)).fetchall()

    def live_run_page(self, after=None):
        rows=self._page('runs',RUN_COLUMNS,'run',after,128,predicate='NOT retired')
        result=[]
        for row in rows:
            value = dict(zip(RUN_COLUMNS, row, strict=True))
            value['run'] = self._uuid(value['run'])
            value['retired'] = bool(value['retired'])
            result.append(value)
        return result

    def restart_dispatch(self, now=None):
        self._query('UPDATE {schema}runs SET retired=?,retired_at=? WHERE retired=?',
                    (True, time.time() if now is None else float(now), False))
