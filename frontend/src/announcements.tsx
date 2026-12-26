/* ADR 0208. The server selects scope and time; this view renders plain text only. */
import {useEffect, useLayoutEffect, useRef, useState} from 'react';
import {dayLabel, savedStamp, stamp, timeOfDay} from './time';
import {poll} from './polling';
import {ACCOUNT_SAFETY_NET_MS, accountPushing, onAccountChange} from './feed';
import {slotText} from './slots';

export type Announcement = {id: string; revision: number; title: string; message: string; scope: string;
  issuer: string; importance: string; starts_at: string; ends_at: string; popup_due: boolean};
export type AnnouncementConfig = {feed_url: string; dismiss_url: string; context: string};
export const ANNOUNCEMENTS_CHANGED_EVENT = 'platform:announcements-changed';
export function notifyAnnouncementsChanged() {
  window.dispatchEvent(new Event(ANNOUNCEMENTS_CHANGED_EVENT));
}
type Feed = {server_now: string; poll_after_seconds: number; announcements: Announcement[]};
const key = (notice: Announcement) => `${notice.id}/${notice.revision}`;
/* The open server sends only company announcements. An extension names another scope (`announcement.scope.<scope>`). */
const scopeName = (notice: Announcement) => notice.scope === 'company' ? 'Company'
  : slotText(`announcement.scope.${notice.scope}`, 'Company');
/* ADR 0208 order: Critical, Important, Information. The sort is stable, so the server order stays within each importance. */
const RANK: Record<string, number> = {Critical: 0, Important: 1, Information: 2};
const rank = (notice: Announcement) => RANK[notice.importance] ?? 3;
const tone = (notice: Announcement) => notice.importance === 'Critical' ? 'critical' : notice.importance === 'Important' ? 'important' : 'information';
/* Banners shown before "+N more": the bounded strip stays short and navigation stays available. */
const VISIBLE = {desktop: 3, phone: 1};
const PHONE = '(max-width: 640px)';
function Icon({notice}: {notice: Announcement}) {
  const level = tone(notice);
  return <svg className="announcement-icon" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false">
    {level === 'critical' ? <><path d="M8 1.5 15 14H1z" fill="currentColor"/><path d="M8 6v4M8 11.6v.9" stroke="var(--announcement-tint)" strokeWidth="1.8" strokeLinecap="round"/></>
      : level === 'important' ? <><circle cx="8" cy="8" r="7" fill="currentColor"/><path d="M8 4.2v4.6M8 10.9v.9" stroke="var(--announcement-tint)" strokeWidth="1.8" strokeLinecap="round"/></>
      : <><circle cx="8" cy="8" r="6.3" fill="none" stroke="currentColor" strokeWidth="1.5"/><path d="M8 7.2v4.4M8 4.4v.9" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"/></>}
  </svg>;
}

export function Announcements({config, csrf}: {config: AnnouncementConfig; csrf: string}) {
  const [snapshot, setSnapshot] = useState<{feed: Feed; at: number} | null>(null);
  const [, setTick] = useState(0), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const suppressed = useRef(new Set<string>()), refresh = useRef(() => {});
  const [open, setOpen] = useState<Set<string>>(() => new Set()), [all, setAll] = useState(false);
  const [phone, setPhone] = useState(() => typeof matchMedia === 'function' && matchMedia(PHONE).matches);
  /* A Critical notice uses role="alert" only on the render where it first appears in this page. */
  const alerted = useRef(new Set<string>()), [fresh, setFresh] = useState<Set<string>>(() => new Set());
  const dialog = useRef<HTMLDialogElement>(null);
  const dismissBtn = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    // A refresh drops the reply of a read already running, and the poll reads again after it.
    // A new banner can wait a minute (owner decision, 2026-10-29); a known start or end is read on time.
    let epoch = 0, delay = 60_000;
    const poller = poll(async signal => {
      const attempt = ++epoch;
      delay = 60_000;
      try {
        const response = await fetch(config.feed_url, {credentials: 'same-origin', cache: 'no-store', headers: {Accept: 'application/json', 'X-Announcement-Context': config.context}});
        if (signal.aborted || attempt !== epoch) return;
        if ([401, 404, 409].includes(response.status)) {setSnapshot(null); return;}
        if (!response.ok) throw new Error('Unavailable');
        const feed: Feed = await response.json();
        if (signal.aborted || attempt !== epoch) return;
        if (!Array.isArray(feed.announcements) || !Number.isFinite(Date.parse(feed.server_now))) throw new Error('Invalid feed');
        for (const notice of feed.announcements) if (!notice.popup_due) suppressed.current.delete(key(notice));
        setSnapshot({feed, at: performance.now()});
        // ADR 0225: while notices arrive, only a known start or end, or the safety net, reads.
        const limit = accountPushing() ? ACCOUNT_SAFETY_NET_MS : 60_000;
        delay = Math.max(1000, Math.min(limit, feed.poll_after_seconds * 1000 || limit));
      } catch (_) { /* Expire the last confirmed snapshot; a later poll obtains edits and new notices. */ }
    }, {intervalMs: () => delay, wakeOnFocus: false});
    refresh.current = () => {++epoch; poller.wake();};
    const off = onAccountChange('announcements', () => refresh.current());
    const onLocalChange = () => refresh.current();
    window.addEventListener(ANNOUNCEMENTS_CHANGED_EVENT, onLocalChange);
    return () => {poller.stop(); off(); window.removeEventListener(ANNOUNCEMENTS_CHANGED_EVENT, onLocalChange);};
  }, [config.feed_url, config.context]);
  const activeCount = snapshot?.feed.announcements.length ?? 0;
  useEffect(() => {
    if (!activeCount) return;
    const clock = setInterval(() => setTick(value => value + 1), 500);
    return () => clearInterval(clock);
  }, [activeCount]);
  useEffect(() => {
    if (typeof matchMedia !== 'function') return;
    const query = matchMedia(PHONE), change = () => setPhone(query.matches);
    query.addEventListener('change', change);
    return () => query.removeEventListener('change', change);
  }, []);
  const now = snapshot ? Date.parse(snapshot.feed.server_now) + performance.now() - snapshot.at : 0;
  const notices = (snapshot?.feed.announcements.filter(notice => Date.parse(notice.ends_at) > now) || [])
    .map((notice, index) => ({notice, index})).sort((a, b) => rank(a.notice) - rank(b.notice) || a.index - b.index).map(item => item.notice);
  const critical = notices.filter(notice => notice.importance === 'Critical').map(key).join(' ');
  useEffect(() => {
    const added = critical.split(' ').filter(item => item && !alerted.current.has(item));
    if (!added.length) return;
    added.forEach(item => alerted.current.add(item));
    setFresh(new Set(added));
    const timer = setTimeout(() => setFresh(new Set()), 10_000);
    return () => clearTimeout(timer);
  }, [critical]);
  const popup = notices.find(notice => notice.popup_due && !suppressed.current.has(key(notice)));
  const popupKey = popup ? key(popup) : '';
  useLayoutEffect(() => {
    const element = dialog.current;
    if (!element || !popupKey) return;
    const previous = document.activeElement as HTMLElement | null;
    element.showModal();
    dismissBtn.current?.focus();
    return () => {element.close(); if (previous?.isConnected) previous.focus();};
  }, [popupKey]);
  useEffect(() => {setError(''); setBusy(false);}, [popupKey]);
  async function dismiss() {
    if (!popup || busy) return;
    const notice = popup;
    setBusy(true); setError('');
    try {
      const response = await fetch(config.dismiss_url, {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf, Accept: 'application/json'},
        body: JSON.stringify({id: notice.id, revision: notice.revision, context: config.context})});
      if (!response.ok) {if (response.status === 404 || response.status === 409) refresh.current(); throw new Error('Dismissal could not be saved. Try again.');}
      suppressed.current.add(key(notice)); setTick(value => value + 1); refresh.current();
    } catch (_) {setError('Dismissal could not be saved. Try again.');}
    finally {setBusy(false);}
  }
  const until = (notice: Announcement) => {
    const end = Date.parse(notice.ends_at);
    return `until ${now && dayLabel(end) === dayLabel(now) ? timeOfDay(end) : savedStamp(end)}`;
  };
  const toggle = (item: string) => setOpen(previous => {
    const next = new Set(previous);
    if (!next.delete(item)) next.add(item);
    return next;
  });
  const limit = phone ? VISIBLE.phone : VISIBLE.desktop;
  const shown = all ? notices : notices.slice(0, limit), hidden = notices.length - shown.length;
  function closeForTab() {
    if (popup) {suppressed.current.add(key(popup)); setTick(value => value + 1);}
  }
  const content = (notice: Announcement) => <><p className="announcement-message">{notice.message}</p>
    <p className="small muted">{stamp(notice.starts_at)} – {stamp(notice.ends_at)}</p></>;
  return <>
    {!!notices.length && <section className="announcement-banners" aria-label="Announcements">
      {shown.map(notice => {
        const item = key(notice), expanded = open.has(item), id = `announcement-${notice.id}`;
        const live = notice.importance === 'Critical' && fresh.has(item) ? 'alert' : 'status';
        return <div className={`announcement-banner ${tone(notice)}${expanded ? ' expanded' : ''}`} key={item} data-importance={notice.importance}>
          <div className="announcement-row" onClick={event => {
            if (!(event.target as Element).closest('button') && !getSelection()?.toString()) toggle(item);
          }}>
            <Icon notice={notice}/>
            <div className="announcement-text" role={live} aria-atomic="true">
              <span className="announcement-lead">
                <strong className="announcement-title">{notice.title}</strong>
                {/* The snippet stays in the accessibility tree when expanded, so a live region does not change. */}
                <span className={'announcement-snippet' + (expanded ? ' visually-hidden' : '')}>{notice.message}</span>
              </span>
              <span className="announcement-meta">{scopeName(notice)} · {notice.importance} · {notice.issuer} · {until(notice)}</span>
            </div>
            <button type="button" className="announcement-more" aria-expanded={expanded} aria-controls={id}
              aria-label={`${expanded ? 'Less' : 'More'}: ${notice.title}`} onClick={() => toggle(item)}>{expanded ? 'Less' : 'More'}</button>
          </div>
          <div className="announcement-full" id={id} hidden={!expanded}>{expanded && content(notice)}</div>
        </div>;
      })}
      {(hidden > 0 || all && notices.length > limit) && <button type="button" className="announcement-overflow" aria-expanded={all}
        onClick={() => setAll(value => !value)}>{all ? 'Show fewer' : `+${hidden} more`}</button>}
    </section>}
    {popup && <dialog className="announcement-popup" ref={dialog} aria-labelledby="announcement-popup-title"
      onCancel={event => {event.preventDefault(); if (busy || error) closeForTab(); else void dismiss();}}>
      <div className="announcement-popup-head">
        {popup.importance !== 'Information' && <span className={`announcement-popup-badge ${tone(popup)}`}>{popup.importance}</span>}
        <h2 id="announcement-popup-title" className="announcement-popup-title">{popup.title}</h2>
      </div>
      {popup.message && <p className="announcement-message announcement-popup-body">{popup.message}</p>}
      <p className="announcement-popup-until">Active {until(popup)}</p>
      {error && <p className="error announcement-popup-error" role="alert">{error}</p>}
      <div className="announcement-popup-actions">
        <button type="button" className="secondary" onClick={closeForTab}
          title="Hides this popup until you reload this tab.">Close for this tab</button>
        <button type="button" ref={dismissBtn} disabled={busy} autoFocus onClick={() => {void dismiss();}}
          title="Hides this popup across refreshes. The banner stays visible.">Dismiss announcement</button>
      </div>
    </dialog>}
  </>;
}
