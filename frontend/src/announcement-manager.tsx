/* In-modal company announcements manager backed by /company/announcements/api/. */
import {useCallback, useEffect, useRef, useState} from 'react';
import {notifyAnnouncementsChanged} from './announcements';
import {InfoTip} from './info-tip';
import {stamp} from './time';

type Choice = {value: number; label: string};
export type ManagedAnnouncement = {
  id: string; title: string; message: string; importance: number; importance_label: string;
  starts_at: string; ends_at: string; popup: boolean; repeat_hours: number; published: boolean;
  revision: number; issuer: string; state: string; can_edit: boolean; can_end: boolean;
};
type FilterKey = 'all' | 'active' | 'upcoming' | 'draft' | 'ended';
type Payload = {
  audience: string; scope_label: string; context: string;
  importance_choices: Choice[]; repeat_choices: Choice[];
  page: number; has_previous: boolean; has_next: boolean; total: number;
  filter?: FilterKey; counts?: Record<FilterKey, number>; records: ManagedAnnouncement[];
};
type Draft = {
  id: string | null; revision: number; published: boolean; title: string; message: string;
  importance: number; starts_at: string; ends_at: string; popup: boolean; repeat_hours: number; reason: string;
};

const pad = (v: number) => String(v).padStart(2, '0');
const toUtcInput = (d: Date) => `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}T${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
const isoToUtcInput = (iso: string) => { const ms = Date.parse(iso); return Number.isFinite(ms) ? toUtcInput(new Date(ms)) : ''; };
const toUtcWire = (val: string) => val && !/[zZ]|[+-]\d{2}:\d{2}$/.test(val) ? `${val}:00Z` : val;
const toneOf = (imp: number) => imp >= 30 ? 'critical' : imp >= 20 ? 'important' : 'information';
const matchesFilter = (row: ManagedAnnouncement, f: FilterKey) =>
  f === 'all' ? true : f === 'ended' ? row.state === 'Ended' || row.state === 'Cancelled' : row.state.toLowerCase() === f;
const FILTERS: readonly (readonly [FilterKey, string])[] = [['all', 'All'], ['active', 'Active'], ['upcoming', 'Upcoming'], ['draft', 'Draft'], ['ended', 'Ended']];

function emptyDraft(): Draft {
  const now = new Date(); now.setUTCSeconds(0, 0);
  return {
    id: null, revision: 0, published: false, title: '', message: '', importance: 10,
    starts_at: toUtcInput(now), ends_at: toUtcInput(new Date(now.getTime() + 3600_000)),
    popup: false, repeat_hours: 0, reason: '',
  };
}

export function AnnouncementManager({apiUrl, csrf, open}: {apiUrl: string; csrf: string; open: boolean}) {
  const [data, setData] = useState<Payload | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [filter, setFilter] = useState<FilterKey>('all');
  const [draft, setDraft] = useState<Draft | null>(null);
  const [formError, setFormError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [confirmAction, setConfirmAction] = useState<{id: string; revision: number; action: 'cancel' | 'end'; reason: string} | null>(null);
  const [confirmError, setConfirmError] = useState('');
  const attemptedRef = useRef(false);
  const reqIdRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const filterRef = useRef<FilterKey>('all');
  filterRef.current = filter;

  const load = useCallback(async (pageNum?: number, nextFilter: FilterKey = 'all') => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const reqId = ++reqIdRef.current;
    setLoading(true);
    setLoadError('');
    try {
      const params = new URLSearchParams();
      if (nextFilter !== 'all') params.set('filter', nextFilter);
      if (pageNum && pageNum > 1) params.set('page', String(pageNum));
      const target = params.size ? `${apiUrl}?${params}` : apiUrl;
      const response = await fetch(target, {credentials: 'same-origin', cache: 'no-store', headers: {Accept: 'application/json'}, signal: controller.signal});
      const body = await response.json().catch(() => ({}));
      if (reqId !== reqIdRef.current) return;
      if (!response.ok) throw new Error(typeof body.error === 'string' ? body.error : 'Announcements could not be loaded.');
      setData(body as Payload);
    } catch (err) {
      if (controller.signal.aborted || reqId !== reqIdRef.current) return;
      setLoadError(err instanceof Error ? err.message : 'Announcements could not be loaded.');
    } finally {
      if (reqId === reqIdRef.current) setLoading(false);
    }
  }, [apiUrl]);

  useEffect(() => {
    if (!open) { attemptedRef.current = false; abortRef.current?.abort(); return; }
    if (!data && !loading && !loadError && !attemptedRef.current) { attemptedRef.current = true; void load(1, filter); }
  }, [open, data, loading, loadError, load, filter]);
  useEffect(() => () => abortRef.current?.abort(), []);

  async function postMutation(body: Record<string, unknown>, onError: (msg: string) => void, successMsg: string, onDone: () => void) {
    if (!data || busy) return;
    const startedFilter = filter;
    setBusy(true);
    setNotice('');
    try {
      const target = startedFilter !== 'all' ? `${apiUrl}?filter=${encodeURIComponent(startedFilter)}` : apiUrl;
      const response = await fetch(target, {
        method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf, Accept: 'application/json'},
        body: JSON.stringify({...body, context: data.context}),
      });
      const json = await response.json().catch(() => ({}));
      if (!response.ok) { onError(typeof json.error === 'string' ? json.error : 'Action could not be completed.'); return; }
      if (filterRef.current === startedFilter) {
        abortRef.current?.abort();
        reqIdRef.current++;
        setLoading(false);
        setData(json as Payload);
      } else {
        void load(1, filterRef.current);
      }
      onDone();
      setNotice(successMsg);
      notifyAnnouncementsChanged();
    } catch (_) {
      onError('Action could not be completed. Try again.');
    } finally { setBusy(false); }
  }

  function submitDraft(action: 'draft' | 'schedule' | 'edit') {
    if (!draft) return;
    setFormError('');
    if (!draft.title.trim()) return setFormError('Enter a title for the announcement.');
    if (!draft.message.trim()) return setFormError('Enter a message for the announcement.');
    if (!draft.reason.trim()) return setFormError('Enter a short reason for this change.');
    void postMutation({
      action, ...(draft.id ? {id: draft.id, revision: draft.revision} : {}),
      title: draft.title.trim(), message: draft.message.trim(), importance: draft.importance,
      starts_at: toUtcWire(draft.starts_at), ends_at: toUtcWire(draft.ends_at),
      popup: draft.popup, repeat_hours: draft.popup ? draft.repeat_hours : 0, reason: draft.reason.trim(),
    }, setFormError, action === 'draft' ? 'Draft saved.' : action === 'edit' ? 'Announcement updated.' : 'Announcement scheduled.', () => setDraft(null));
  }

  function submitCardAction() {
    if (!confirmAction) return;
    setConfirmError('');
    if (!confirmAction.reason.trim()) return setConfirmError('Enter a reason before confirming.');
    void postMutation({
      action: confirmAction.action, id: confirmAction.id, revision: confirmAction.revision, reason: confirmAction.reason.trim(),
    }, setConfirmError, confirmAction.action === 'end' ? 'Announcement ended.' : 'Announcement cancelled.', () => setConfirmAction(null));
  }

  const importanceChoices = data?.importance_choices ?? [{value: 10, label: 'Information'}, {value: 20, label: 'Important'}, {value: 30, label: 'Critical'}];
  const repeatChoices = data?.repeat_choices ?? [{value: 0, label: 'Never'}, {value: 24, label: 'Every 24 hours'}, {value: 168, label: 'Every seven days'}];
  const records = data?.records ?? [];
  const counts: Record<FilterKey, number> = data?.counts ?? {
    all: data?.total ?? records.length,
    active: records.filter(r => r.state === 'Active').length,
    upcoming: records.filter(r => r.state === 'Upcoming').length,
    draft: records.filter(r => r.state === 'Draft').length,
    ended: records.filter(r => r.state === 'Ended' || r.state === 'Cancelled').length,
  };
  const filtered = data?.counts ? records : records.filter(r => matchesFilter(r, filter));
  const selectedImportance = importanceChoices.find(c => c.value === draft?.importance)?.label ?? 'Information';

  return <div className="ann-manager">
    <div className="ann-toolbar">
      <div className="ann-meta-chips">
        {data && <span className="ann-chip">{data.audience}</span>}
        <span className="ann-chip muted">UTC</span>
      </div>
      {!draft && <button type="button" className="ann-new-btn" disabled={loading && !data}
        onClick={() => { setDraft(emptyDraft()); setFormError(''); setNotice(''); setConfirmAction(null); }}>New announcement</button>}
    </div>

    {notice && <p className="ann-status" role="status">{notice}</p>}
    {loadError && <div className="ann-error" role="alert">
      <span>{loadError}</span>
      <button type="button" className="secondary" onClick={() => void load(data?.page, filter)}>Retry</button>
    </div>}

    {draft && <form className="ann-editor" onSubmit={e => { e.preventDefault(); submitDraft(draft.published ? 'edit' : 'schedule'); }}>
      <div className="ann-editor-head">
        <h4>{draft.id ? (draft.published ? 'Edit announcement' : 'Edit or schedule draft') : 'New announcement'}</h4>
        <button type="button" className="secondary ann-compact-btn" disabled={busy} onClick={() => { setDraft(null); setFormError(''); }}>Cancel</button>
      </div>
      {formError && <p className="ann-error" role="alert">{formError}</p>}
      <div className="ann-field">
        <label htmlFor="ann-title">Title</label>
        <input id="ann-title" type="text" maxLength={120} placeholder="e.g. Scheduled maintenance window" value={draft.title} disabled={busy} onChange={e => setDraft({...draft, title: e.target.value})}/>
      </div>
      <div className="ann-field">
        <span className="voice-row-label-line">
          <label htmlFor="ann-message">Message</label>
          <InfoTip text="Displayed as plain text. Editing a published notice creates a new popup revision."/>
        </span>
        <textarea id="ann-message" rows={3} maxLength={4000} placeholder="Message shown to members." value={draft.message} disabled={busy} onChange={e => setDraft({...draft, message: e.target.value})}/>
      </div>
      <div className="ann-field">
        <span className="ann-label" id="ann-importance-label">Importance</span>
        <div className="ann-seg" role="group" aria-labelledby="ann-importance-label">
          {importanceChoices.map(c => <button key={c.value} type="button" className={'secondary ann-seg-btn tone-' + toneOf(c.value)}
            aria-pressed={draft.importance === c.value} disabled={busy} onClick={() => setDraft({...draft, importance: c.value})}>
            <span className="ann-tone-dot" aria-hidden="true"/>{c.label}
          </button>)}
        </div>
      </div>
      <div className="ann-field-grid">
        <div className="ann-field">
          <label htmlFor="ann-start">Start (UTC)</label>
          <input id="ann-start" type="datetime-local" value={draft.starts_at} disabled={busy} onChange={e => setDraft({...draft, starts_at: e.target.value})}/>
        </div>
        <div className="ann-field">
          <label htmlFor="ann-end">End (UTC)</label>
          <input id="ann-end" type="datetime-local" value={draft.ends_at} disabled={busy} onChange={e => setDraft({...draft, ends_at: e.target.value})}/>
        </div>
      </div>
      <div className="ann-presets" role="group" aria-label="Duration presets">
        <span className="ann-help">Duration from start:</span>
        {([[1, '+1h'], [24, '+24h'], [168, '+7d']] as const).map(([hours, label]) => <button key={hours} type="button" className="secondary ann-preset-btn" disabled={busy}
          onClick={() => { const base = Date.parse(draft.starts_at + ':00Z'); setDraft({...draft, ends_at: toUtcInput(new Date((Number.isFinite(base) ? base : Date.now()) + hours * 3600_000))}); }}>{label}</button>)}
      </div>
      <div className="ann-toggle-row">
        <label className="ann-toggle-label">
          <input type="checkbox" checked={draft.popup} disabled={busy} onChange={e => setDraft({...draft, popup: e.target.checked, repeat_hours: e.target.checked ? draft.repeat_hours : 0})}/>
          <span>Also show a popup dialog</span>
        </label>
      </div>
      {draft.popup && <div className="ann-field">
        <span className="ann-label" id="ann-repeat-label">Repeat popup after dismissal</span>
        <div className="ann-seg" role="group" aria-labelledby="ann-repeat-label">
          {repeatChoices.map(c => <button key={c.value} type="button" className="secondary ann-seg-btn" aria-pressed={draft.repeat_hours === c.value} disabled={busy}
            onClick={() => setDraft({...draft, repeat_hours: c.value})}>{c.label}</button>)}
        </div>
      </div>}
      <div className="ann-field">
        <label htmlFor="ann-reason">Audit reason</label>
        <input id="ann-reason" type="text" maxLength={500} placeholder="Why are you posting or updating this notice?" value={draft.reason} disabled={busy} onChange={e => setDraft({...draft, reason: e.target.value})}/>
      </div>
      {(draft.title.trim() || draft.message.trim()) && <div className="ann-preview" aria-label="Announcement preview">
        <span className="ann-preview-label">Live preview</span>
        <div className={'announcement-banner ' + toneOf(draft.importance)}>
          <div className="announcement-text">
            <strong className="announcement-title">{draft.title.trim() || 'Untitled announcement'}</strong>
            <span className="ann-preview-message">{draft.message.trim() || 'Your announcement message will appear here.'}</span>
            <span className="announcement-meta">{data?.scope_label ?? 'Company announcement'} · {selectedImportance} · {draft.starts_at || '—'} to {draft.ends_at || '—'} UTC</span>
          </div>
        </div>
      </div>}
      <div className="ann-editor-actions">
        {!draft.published && <button type="button" className="secondary" disabled={busy} onClick={() => submitDraft('draft')}>Save draft</button>}
        <button type="submit" disabled={busy}>{busy ? 'Saving…' : draft.published ? 'Save changes' : 'Schedule announcement'}</button>
      </div>
    </form>}

    <div className="ann-filters" role="group" aria-label="Filter announcements">
      {FILTERS.map(([key, label]) => <button key={key} type="button" className="secondary ann-filter-btn" disabled={busy}
        aria-pressed={filter === key} onClick={() => { filterRef.current = key; setFilter(key); void load(1, key); }}>
        {label} <span className="ann-filter-count">{counts[key]}</span>
      </button>)}
    </div>

    {loading && !data && <div className="ann-loading" role="status">Loading announcements…</div>}
    {!loading && data && !filtered.length && <div className="ann-empty">
      <strong>{filter === 'all' ? 'No announcements yet' : `No ${filter} announcements`}</strong>
      <p className="muted small">{filter === 'all' ? 'Post a company-wide banner to share maintenance windows or important updates.' : 'Switch filters or create a new announcement.'}</p>
    </div>}

    {filtered.length > 0 && <div className="ann-list">
      {filtered.map(row => {
        const confirming = confirmAction?.id === row.id ? confirmAction : null;
        return <article key={row.id} className="ann-card">
          <div className="ann-card-head"><div className="ann-badges">
            <span className={'ann-badge ann-state-' + row.state.toLowerCase()}>{row.state}</span>
            <span className={'ann-badge ann-tone-' + toneOf(row.importance)}>{row.importance_label}</span>
            {row.popup && <span className="ann-badge">Popup</span>}
          </div></div>
          <h4 className="ann-card-title">{row.title}</h4>
          <p className="ann-card-message">{row.message}</p>
          <div className="ann-card-meta muted small"><span>{row.issuer}</span><span>{stamp(row.starts_at)} – {stamp(row.ends_at)}</span></div>
          {row.can_edit && !confirming && <div className="ann-card-actions">
            <button type="button" className="secondary ann-compact-btn" onClick={() => {
              setDraft({id: row.id, revision: row.revision, published: row.published, title: row.title, message: row.message,
                importance: row.importance, starts_at: isoToUtcInput(row.starts_at), ends_at: isoToUtcInput(row.ends_at),
                popup: row.popup, repeat_hours: row.repeat_hours, reason: ''});
              setFormError(''); setNotice(''); setConfirmAction(null);
            }}>{row.published ? 'Edit' : 'Edit or schedule'}</button>
            {row.can_end && <button type="button" className="secondary ann-compact-btn" onClick={() => { setConfirmAction({id: row.id, revision: row.revision, action: 'end', reason: ''}); setConfirmError(''); }}>End now</button>}
            <button type="button" className="secondary danger ann-compact-btn" onClick={() => { setConfirmAction({id: row.id, revision: row.revision, action: 'cancel', reason: ''}); setConfirmError(''); }}>Cancel</button>
          </div>}
          {confirming && <form className="ann-confirm-strip" onSubmit={e => { e.preventDefault(); submitCardAction(); }}>
            {confirmError && <p className="ann-error" role="alert">{confirmError}</p>}
            <div className="ann-confirm-row">
              <input type="text" maxLength={500} aria-label="Reason" placeholder={confirming.action === 'end' ? 'Reason for ending early' : 'Reason for cancelling'}
                value={confirming.reason} disabled={busy} onChange={e => setConfirmAction({...confirming, reason: e.target.value})}/>
              <button type="submit" className={confirming.action === 'cancel' ? 'secondary danger ann-compact-btn' : 'ann-compact-btn'} disabled={busy}>
                {confirming.action === 'end' ? 'End now' : 'Cancel announcement'}
              </button>
              <button type="button" className="secondary ann-compact-btn" disabled={busy} onClick={() => { setConfirmAction(null); setConfirmError(''); }}>Back</button>
            </div>
          </form>}
        </article>;
      })}
    </div>}

    {data && (data.has_previous || data.has_next) && <div className="ann-pager">
      <button type="button" className="secondary ann-compact-btn" disabled={!data.has_previous || loading || busy} onClick={() => void load(data.page - 1, filter)}>Previous</button>
      <span className="muted small">Page {data.page}</span>
      <button type="button" className="secondary ann-compact-btn" disabled={!data.has_next || loading || busy} onClick={() => void load(data.page + 1, filter)}>Next</button>
    </div>}
  </div>;
}
