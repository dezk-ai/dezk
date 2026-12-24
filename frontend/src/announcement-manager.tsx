/* In-modal company announcements manager backed by /company/announcements/api/. */
import {useCallback, useEffect, useRef, useState} from 'react';
import {notifyAnnouncementsChanged} from './announcements';
import {InfoTip} from './info-tip';
import {stamp} from './time';

type Choice = {value: number; label: string};
export type ManagedAnnouncement = {
  id: string;
  title: string;
  message: string;
  importance: number;
  importance_label: string;
  starts_at: string;
  ends_at: string;
  popup: boolean;
  repeat_hours: number;
  published: boolean;
  revision: number;
  issuer: string;
  state: 'Active' | 'Upcoming' | 'Draft' | 'Ended' | 'Cancelled' | string;
  can_edit: boolean;
  can_end: boolean;
};
type Payload = {
  schema: number;
  audience: string;
  scope_label: string;
  viewer_zone: string;
  issuer: string;
  context: string;
  importance_choices: Choice[];
  repeat_choices: Choice[];
  page: number;
  has_previous: boolean;
  has_next: boolean;
  total: number;
  filter?: FilterKey;
  counts?: Record<FilterKey, number>;
  records: ManagedAnnouncement[];
};
type Draft = {
  id: string | null;
  revision: number;
  published: boolean;
  title: string;
  message: string;
  importance: number;
  starts_at: string;
  ends_at: string;
  popup: boolean;
  repeat_hours: number;
  reason: string;
};
type FilterKey = 'all' | 'active' | 'upcoming' | 'draft' | 'ended';

const pad = (value: number) => String(value).padStart(2, '0');
function toUtcInput(date: Date) {
  return `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())}T${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}`;
}
function isoToUtcInput(iso: string) {
  const ms = Date.parse(iso);
  return Number.isFinite(ms) ? toUtcInput(new Date(ms)) : '';
}
function emptyDraft(): Draft {
  const now = new Date();
  now.setUTCSeconds(0, 0);
  const end = new Date(now.getTime() + 60 * 60 * 1000);
  return {
    id: null,
    revision: 0,
    published: false,
    title: '',
    message: '',
    importance: 10,
    starts_at: toUtcInput(now),
    ends_at: toUtcInput(end),
    popup: false,
    repeat_hours: 0,
    reason: '',
  };
}
function draftFromRecord(row: ManagedAnnouncement): Draft {
  return {
    id: row.id,
    revision: row.revision,
    published: row.published,
    title: row.title,
    message: row.message,
    importance: row.importance,
    starts_at: isoToUtcInput(row.starts_at),
    ends_at: isoToUtcInput(row.ends_at),
    popup: row.popup,
    repeat_hours: row.repeat_hours,
    reason: '',
  };
}
function toneOf(importance: number) {
  if (importance >= 30) return 'critical';
  if (importance >= 20) return 'important';
  return 'information';
}
function stateClass(state: string) {
  const lower = state.toLowerCase();
  if (lower === 'active') return 'active';
  if (lower === 'upcoming') return 'upcoming';
  if (lower === 'draft') return 'draft';
  if (lower === 'cancelled') return 'cancelled';
  return 'ended';
}
function matchesFilter(row: ManagedAnnouncement, filter: FilterKey) {
  if (filter === 'all') return true;
  if (filter === 'ended') return row.state === 'Ended' || row.state === 'Cancelled';
  return row.state.toLowerCase() === filter;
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

  const load = useCallback(async (pageNum?: number, nextFilter: FilterKey = 'all') => {
    setLoading(true);
    setLoadError('');
    try {
      const params = new URLSearchParams();
      if (nextFilter !== 'all') params.set('filter', nextFilter);
      if (pageNum && pageNum > 1) params.set('page', String(pageNum));
      const query = params.toString();
      const target = query ? `${apiUrl}?${query}` : apiUrl;
      const response = await fetch(target, {credentials: 'same-origin', cache: 'no-store', headers: {Accept: 'application/json'}});
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(typeof body.error === 'string' ? body.error : 'Announcements could not be loaded.');
      }
      const payload: Payload = await response.json();
      setData(payload);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : 'Announcements could not be loaded.');
    } finally {
      setLoading(false);
    }
  }, [apiUrl]);

  useEffect(() => {
    if (!open) {
      attemptedRef.current = false;
      return;
    }
    if (!data && !loading && !loadError && !attemptedRef.current) {
      attemptedRef.current = true;
      void load(1, filter);
    }
  }, [open, data, loading, loadError, load, filter]);

  function openNew() {
    setDraft(emptyDraft());
    setFormError('');
    setNotice('');
    setConfirmAction(null);
  }
  function openEdit(row: ManagedAnnouncement) {
    setDraft(draftFromRecord(row));
    setFormError('');
    setNotice('');
    setConfirmAction(null);
  }
  function applyPreset(hours: number) {
    if (!draft) return;
    const baseMs = draft.starts_at ? Date.parse(draft.starts_at + ':00Z') : Date.now();
    const startMs = Number.isFinite(baseMs) ? baseMs : Date.now();
    const endDate = new Date(startMs + hours * 60 * 60 * 1000);
    setDraft({...draft, ends_at: toUtcInput(endDate)});
  }

  async function submitDraft(action: 'draft' | 'schedule' | 'edit') {
    if (!draft || !data || busy) return;
    setFormError('');
    setNotice('');
    if (!draft.title.trim()) { setFormError('Enter a title for the announcement.'); return; }
    if (!draft.message.trim()) { setFormError('Enter a message for the announcement.'); return; }
    if (!draft.reason.trim()) { setFormError('Enter a short reason for this change.'); return; }
    setBusy(true);
    try {
      const target = filter !== 'all' ? `${apiUrl}?filter=${encodeURIComponent(filter)}` : apiUrl;
      const response = await fetch(target, {
        method: 'POST',
        credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf, Accept: 'application/json'},
        body: JSON.stringify({
          action,
          context: data.context,
          ...(draft.id ? {id: draft.id, revision: draft.revision} : {}),
          title: draft.title.trim(),
          message: draft.message.trim(),
          importance: draft.importance,
          starts_at: draft.starts_at,
          ends_at: draft.ends_at,
          popup: draft.popup,
          repeat_hours: draft.popup ? draft.repeat_hours : 0,
          reason: draft.reason.trim(),
        }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        setFormError(typeof body.error === 'string' ? body.error : 'Announcement could not be saved.');
        return;
      }
      setData(body as Payload);
      setDraft(null);
      setNotice(action === 'draft' ? 'Draft saved.' : action === 'edit' ? 'Announcement updated.' : 'Announcement scheduled.');
      notifyAnnouncementsChanged();
    } catch (_) {
      setFormError('Announcement could not be saved. Try again.');
    } finally {
      setBusy(false);
    }
  }

  async function submitCardAction() {
    if (!confirmAction || !data || busy) return;
    setConfirmError('');
    setNotice('');
    if (!confirmAction.reason.trim()) {
      setConfirmError('Enter a reason before confirming.');
      return;
    }
    setBusy(true);
    try {
      const target = filter !== 'all' ? `${apiUrl}?filter=${encodeURIComponent(filter)}` : apiUrl;
      const response = await fetch(target, {
        method: 'POST',
        credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf, Accept: 'application/json'},
        body: JSON.stringify({
          action: confirmAction.action,
          context: data.context,
          id: confirmAction.id,
          revision: confirmAction.revision,
          reason: confirmAction.reason.trim(),
        }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        setConfirmError(typeof body.error === 'string' ? body.error : 'Action could not be completed.');
        return;
      }
      setData(body as Payload);
      setConfirmAction(null);
      setNotice(confirmAction.action === 'end' ? 'Announcement ended.' : 'Announcement cancelled.');
      notifyAnnouncementsChanged();
    } catch (_) {
      setConfirmError('Action could not be completed. Try again.');
    } finally {
      setBusy(false);
    }
  }

  const importanceChoices: Choice[] = data?.importance_choices ?? [
    {value: 10, label: 'Information'},
    {value: 20, label: 'Important'},
    {value: 30, label: 'Critical'},
  ];
  const repeatChoices: Choice[] = data?.repeat_choices ?? [
    {value: 0, label: 'Never'},
    {value: 24, label: 'Every 24 hours'},
    {value: 168, label: 'Every seven days'},
  ];
  const records = data?.records ?? [];
  const counts: Record<FilterKey, number> = data?.counts ?? {
    all: data?.total ?? records.length,
    active: records.filter(row => row.state === 'Active').length,
    upcoming: records.filter(row => row.state === 'Upcoming').length,
    draft: records.filter(row => row.state === 'Draft').length,
    ended: records.filter(row => row.state === 'Ended' || row.state === 'Cancelled').length,
  };
  const filtered = data?.counts ? records : records.filter(row => matchesFilter(row, filter));
  const selectedImportance = importanceChoices.find(choice => choice.value === draft?.importance)?.label ?? 'Information';

  return <div className="ann-manager">
    <div className="ann-toolbar">
      <div className="ann-meta-chips">
        {data && <span className="ann-chip">{data.audience}</span>}
        <span className="ann-chip muted">UTC</span>
      </div>
      {!draft && <button type="button" className="ann-new-btn" onClick={openNew} disabled={loading && !data}>New announcement</button>}
    </div>

    {notice && <p className="ann-status" role="status">{notice}</p>}
    {loadError && <div className="ann-error" role="alert">
      <span>{loadError}</span>
      <button type="button" className="secondary" onClick={() => void load(data?.page, filter)}>Retry</button>
    </div>}

    {draft && <form className="ann-editor" onSubmit={event => {
      event.preventDefault();
      void submitDraft(draft.published ? 'edit' : 'schedule');
    }}>
      <div className="ann-editor-head">
        <h4>{draft.id ? (draft.published ? 'Edit announcement' : 'Edit or schedule draft') : 'New announcement'}</h4>
        <button type="button" className="secondary ann-compact-btn" disabled={busy} onClick={() => { setDraft(null); setFormError(''); }}>Cancel</button>
      </div>
      {formError && <p className="ann-error" role="alert">{formError}</p>}
      <div className="ann-field">
        <label htmlFor="ann-title">Title</label>
        <input id="ann-title" type="text" maxLength={120} placeholder="e.g. Scheduled maintenance window"
          value={draft.title} disabled={busy} onChange={event => setDraft({...draft, title: event.target.value})}/>
      </div>
      <div className="ann-field">
        <span className="voice-row-label-line">
          <label htmlFor="ann-message">Message</label>
          <InfoTip text="Displayed as plain text. Editing a published notice creates a new popup revision."/>
        </span>
        <textarea id="ann-message" rows={3} maxLength={4000} placeholder="Message shown to members."
          value={draft.message} disabled={busy} onChange={event => setDraft({...draft, message: event.target.value})}/>
      </div>
      <div className="ann-field">
        <span className="ann-label" id="ann-importance-label">Importance</span>
        <div className="ann-seg" role="group" aria-labelledby="ann-importance-label">
          {importanceChoices.map(choice => <button key={choice.value} type="button"
            className={'secondary ann-seg-btn tone-' + toneOf(choice.value)}
            aria-pressed={draft.importance === choice.value} disabled={busy}
            onClick={() => setDraft({...draft, importance: choice.value})}>
            <span className="ann-tone-dot" aria-hidden="true"/>{choice.label}
          </button>)}
        </div>
      </div>
      <div className="ann-field-grid">
        <div className="ann-field">
          <label htmlFor="ann-start">Start (UTC)</label>
          <input id="ann-start" type="datetime-local" value={draft.starts_at} disabled={busy}
            onChange={event => setDraft({...draft, starts_at: event.target.value})}/>
        </div>
        <div className="ann-field">
          <label htmlFor="ann-end">End (UTC)</label>
          <input id="ann-end" type="datetime-local" value={draft.ends_at} disabled={busy}
            onChange={event => setDraft({...draft, ends_at: event.target.value})}/>
        </div>
      </div>
      <div className="ann-presets" role="group" aria-label="Duration presets">
        <span className="ann-help">Duration from start:</span>
        {[[1, '+1h'], [24, '+24h'], [168, '+7d']].map(([hours, label]) => <button key={hours} type="button"
          className="secondary ann-preset-btn" disabled={busy} onClick={() => applyPreset(Number(hours))}>{label}</button>)}
      </div>
      <div className="ann-toggle-row">
        <label className="ann-toggle-label">
          <input type="checkbox" checked={draft.popup} disabled={busy}
            onChange={event => setDraft({...draft, popup: event.target.checked, repeat_hours: event.target.checked ? draft.repeat_hours : 0})}/>
          <span>Also show a popup dialog</span>
        </label>
      </div>
      {draft.popup && <div className="ann-field">
        <span className="ann-label" id="ann-repeat-label">Repeat popup after dismissal</span>
        <div className="ann-seg" role="group" aria-labelledby="ann-repeat-label">
          {repeatChoices.map(choice => <button key={choice.value} type="button" className="secondary ann-seg-btn"
            aria-pressed={draft.repeat_hours === choice.value} disabled={busy}
            onClick={() => setDraft({...draft, repeat_hours: choice.value})}>{choice.label}</button>)}
        </div>
      </div>}
      <div className="ann-field">
        <label htmlFor="ann-reason">Audit reason</label>
        <input id="ann-reason" type="text" maxLength={500} placeholder="Why are you posting or updating this notice?"
          value={draft.reason} disabled={busy} onChange={event => setDraft({...draft, reason: event.target.value})}/>
      </div>
      {(draft.title.trim() || draft.message.trim()) && <div className="ann-preview" aria-label="Announcement preview">
        <span className="ann-preview-label">Live preview</span>
        <div className={'announcement-banner ' + toneOf(draft.importance)}>
          <div className="announcement-text">
            <strong className="announcement-title">{draft.title.trim() || 'Untitled announcement'}</strong>
            <span className="ann-preview-message">{draft.message.trim() || 'Your announcement message will appear here.'}</span>
            <span className="announcement-meta">
              {data?.scope_label ?? 'Company announcement'} · {selectedImportance} · {draft.starts_at || '—'} to {draft.ends_at || '—'} UTC
            </span>
          </div>
        </div>
      </div>}
      <div className="ann-editor-actions">
        {!draft.published && <button type="button" className="secondary" disabled={busy} onClick={() => void submitDraft('draft')}>Save draft</button>}
        <button type="submit" disabled={busy}>{busy ? 'Saving…' : draft.published ? 'Save changes' : 'Schedule announcement'}</button>
      </div>
    </form>}

    <div className="ann-filters" role="group" aria-label="Filter announcements">
      {([
        ['all', 'All'],
        ['active', 'Active'],
        ['upcoming', 'Upcoming'],
        ['draft', 'Draft'],
        ['ended', 'Ended'],
      ] as const).map(([key, label]) => <button key={key} type="button" className="secondary ann-filter-btn"
        aria-pressed={filter === key} onClick={() => { setFilter(key); void load(1, key); }}>
        {label} <span className="ann-filter-count">{counts[key]}</span>
      </button>)}
    </div>

    {loading && !data && <div className="ann-loading" role="status">Loading announcements…</div>}

    {!loading && data && filtered.length === 0 && <div className="ann-empty">
      <strong>{filter === 'all' ? 'No announcements yet' : `No ${filter} announcements`}</strong>
      <p className="muted small">{filter === 'all'
        ? 'Post a company-wide banner to share maintenance windows or important updates.'
        : 'Switch filters or create a new announcement.'}</p>
    </div>}

    {filtered.length > 0 && <div className="ann-list">
      {filtered.map(row => {
        const confirming = confirmAction?.id === row.id ? confirmAction : null;
        return <article key={row.id} className="ann-card">
          <div className="ann-card-head">
            <div className="ann-badges">
              <span className={'ann-badge ann-state-' + stateClass(row.state)}>{row.state}</span>
              <span className={'ann-badge ann-tone-' + toneOf(row.importance)}>{row.importance_label}</span>
              {row.popup && <span className="ann-badge">Popup</span>}
            </div>
          </div>
          <h4 className="ann-card-title">{row.title}</h4>
          <p className="ann-card-message">{row.message}</p>
          <div className="ann-card-meta muted small">
            <span>{row.issuer}</span>
            <span>{stamp(row.starts_at)} – {stamp(row.ends_at)}</span>
          </div>
          {row.can_edit && !confirming && <div className="ann-card-actions">
            <button type="button" className="secondary ann-compact-btn" onClick={() => openEdit(row)}>
              {row.published ? 'Edit' : 'Edit or schedule'}
            </button>
            {row.can_end && <button type="button" className="secondary ann-compact-btn"
              onClick={() => { setConfirmAction({id: row.id, revision: row.revision, action: 'end', reason: ''}); setConfirmError(''); }}>
              End now
            </button>}
            <button type="button" className="secondary danger ann-compact-btn"
              onClick={() => { setConfirmAction({id: row.id, revision: row.revision, action: 'cancel', reason: ''}); setConfirmError(''); }}>
              Cancel
            </button>
          </div>}
          {confirming && <form className="ann-confirm-strip" onSubmit={event => { event.preventDefault(); void submitCardAction(); }}>
            {confirmError && <p className="ann-error" role="alert">{confirmError}</p>}
            <div className="ann-confirm-row">
              <input type="text" maxLength={500} aria-label="Reason" placeholder={confirming.action === 'end' ? 'Reason for ending early' : 'Reason for cancelling'}
                value={confirming.reason} disabled={busy}
                onChange={event => setConfirmAction({...confirming, reason: event.target.value})}/>
              <button type="submit" className={confirming.action === 'cancel' ? 'secondary danger ann-compact-btn' : 'ann-compact-btn'} disabled={busy}>
                {confirming.action === 'end' ? 'End now' : 'Cancel announcement'}
              </button>
              <button type="button" className="secondary ann-compact-btn" disabled={busy}
                onClick={() => { setConfirmAction(null); setConfirmError(''); }}>Back</button>
            </div>
          </form>}
        </article>;
      })}
    </div>}

    {data && (data.has_previous || data.has_next) && <div className="ann-pager">
      <button type="button" className="secondary ann-compact-btn" disabled={!data.has_previous || loading}
        onClick={() => void load(data.page - 1, filter)}>Previous</button>
      <span className="muted small">Page {data.page}</span>
      <button type="button" className="secondary ann-compact-btn" disabled={!data.has_next || loading}
        onClick={() => void load(data.page + 1, filter)}>Next</button>
    </div>}
  </div>;
}
