/* Room list rail, new room creation form, and browse/join list. */
import {useEffect, useRef, useState, type FormEvent} from 'react';
import {railToggleTip, useRailSection} from '../rail-sections';
import {plural} from '../text';
import {act} from './api';
import {RoomAvatar} from './avatar';
import {failed, lastChange, type Done, type OnError, type Open, type Room, type RoomsSnapshot} from './types';

/** The rail search's text, which the bots list announces (GUI sweep). */
function useRailFilter() {
  const [query, setQuery] = useState('');
  useEffect(() => {
    const follow = (event: Event) => setQuery(String((event as CustomEvent).detail?.query || ''));
    window.addEventListener('platform:rail-filter', follow);
    return () => window.removeEventListener('platform:rail-filter', follow);
  }, []);
  return query;
}

const CloseIcon = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true" focusable="false">
    <path d="M18 6 6 18M6 6l12 12"/>
  </svg>
);

const VISIBILITY_HINTS: Record<string, string> = {
  company: 'Visible in Join a room for teammates.',
  invitation: 'Only people you add can see or join.',
};

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

export function Rail({data, open, creating, onOpen, onCreate, onPrefetch}: {data: RoomsSnapshot; open: Open; creating: boolean; onOpen: (next: Open) => void; onCreate: () => void; onPrefetch?: (roomId: string) => void}) {
  const query = useRailFilter();
  const hoverPrefetch = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const cancelPrefetch = () => { clearTimeout(hoverPrefetch.current); hoverPrefetch.current = undefined; };
  useEffect(() => cancelPrefetch, []);
  const mine = data.rooms.filter(room => room.joined && (!query || room.name.toLowerCase().includes(query)));
  const joinable = data.rooms.filter(room => !room.joined);
  const attention = (room: Room) => room.bots.some(bot => bot.mine && bot.state === 'invited');
  const accepted = (room: Room) => room.bots.filter(bot => bot.state === 'accepted').length;
  const collapsed = useRailSection('rooms');
  const waiting = mine.some(attention);
  const empty = !query && !mine.length && !joinable.length;
  return <>
    <div className="room-rail-head">
      {/* home.css hides #room-list while collapsed; rail-sections.ts handles the click. */}
      <button className="rail-section-toggle" type="button" data-rail-toggle="rooms" aria-controls="room-list" aria-expanded={!collapsed}
        aria-label={`Rooms${collapsed ? ` · ${mine.length}` : ''}${collapsed && waiting ? ' · an agent request needs you' : ''}`}
        data-rail-tooltip={railToggleTip('rooms', collapsed)}>
        <span className="eyebrow">ROOMS</span>{collapsed && <span className="rail-section-count" aria-hidden="true">{mine.length}</span>}
        {collapsed && waiting && <span className="bot-attention-dot" aria-hidden="true">!</span>}
        <span className="rail-section-chevron" aria-hidden="true">▾</span></button>
      <button id="new-room" className="icon" type="button" title="New room" aria-label="New room" aria-pressed={creating} aria-haspopup="dialog" onClick={onCreate}>+</button></div>
    {empty && <div className="room-rail-empty">
      <p className="muted small">No rooms yet.</p>
      <button type="button" className="secondary small-button" onClick={onCreate}>Create new room</button>
    </div>}
    <ul id="room-list" className="bot-list room-list" aria-label="Your rooms" hidden={empty}>
      {mine.map(room => <li key={room.id} className="bot-rail-row" data-current={open?.kind === 'room' && open.id === room.id ? 'true' : undefined}>
        <button className={'bot-item' + (open?.kind === 'room' && open.id === room.id ? ' active' : '')} type="button" data-room={room.id}
          aria-pressed={open?.kind === 'room' && open.id === room.id}
          onPointerEnter={event => {
            if (event.pointerType !== 'mouse' || (open?.kind === 'room' && open.id === room.id) || !onPrefetch) return;
            cancelPrefetch();
            hoverPrefetch.current = setTimeout(() => { hoverPrefetch.current = undefined; onPrefetch(room.id); }, 180);
          }}
          onPointerLeave={cancelPrefetch}
          onClick={() => { cancelPrefetch(); onOpen({kind: 'room', id: room.id}); }}
          aria-label={`Room ${room.name}${attention(room) ? ' · an agent request needs you' : ''}`} data-rail-tooltip={room.name}>
          <span className="bot-avatar-shell"><RoomAvatar room={room}/>{attention(room) && <span className="bot-attention-dot" aria-hidden="true">!</span>}</span>
          <span className="bot-text"><span className="bot-name"><span className="bot-title">{room.name}</span></span>
            <span className="bot-preview">{room.members.length} {room.members.length === 1 ? 'person' : 'people'}{accepted(room) ? ` · ${accepted(room)} agent${accepted(room) === 1 ? '' : 's'}` : ''}</span></span>
        </button></li>)}
      {joinable.length > 0 && <li className="bot-rail-row" data-current={open?.kind === 'browse' ? 'true' : undefined}>
        <button className={'bot-item room-browse' + (open?.kind === 'browse' ? ' active' : '')} type="button" aria-pressed={open?.kind === 'browse'} onClick={() => onOpen({kind: 'browse'})}
          aria-label={`Join a room · ${joinable.length} open in your company`} data-rail-tooltip="Join a room">
          <span className="bot-text"><span className="bot-name"><span className="bot-title muted">Join a room…</span></span>
            <span className="bot-preview">{joinable.length} open in your company</span></span></button></li>}
      {query && !mine.length && <li className="muted small rail-no-match">No rooms match.</li>}
    </ul>
  </>;
}

export function Intro() {
  return <p className="muted small room-intro">Rooms are where you and colleagues talk together and ask each other's agents. Create a room, add people, invite an agent, then ask it from the composer. An agent in a room runs as its owner on a computer of its own and answers only from the room unless its owner gives it sources.</p>;
}

export function NewRoomModal({data, csrf, onDone, onClose}: {data: RoomsSnapshot; csrf: string; onDone: Done; onClose: (restoreFocus?: boolean) => void}) {
  const defaultVisibility = data.visibilities.find(choice => choice.value === 'company')?.value ?? data.visibilities[0]?.value ?? 'company';
  const [name, setName] = useState('');
  const [visibility, setVisibility] = useState(defaultVisibility);
  const [instructions, setInstructions] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const modalRef = useRef<HTMLElement>(null);
  const nameRef = useRef<HTMLInputElement>(null);
  const busyRef = useRef(busy);
  busyRef.current = busy;
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    nameRef.current?.focus({preventScroll: true});
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented) return;
      if (document.querySelector('dialog[open], .confirm-backdrop, #account-menu')) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        if (!busyRef.current) onCloseRef.current(true);
        return;
      }
      if (event.key !== 'Tab' || !modalRef.current) return;
      const container = modalRef.current;
      const active = document.activeElement;
      if (active && active !== document.body && !container.contains(active)) return;
      const focusable = [...container.querySelectorAll<HTMLElement>(FOCUSABLE)]
        .filter(el => !el.closest('[hidden]') && el.getClientRects().length > 0 && el.tabIndex >= 0);
      if (!focusable.length) return;
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && (active === first || active === container || active === document.body)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (active === last || active === document.body)) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, []);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy || !name.trim()) return;
    setError('');
    setBusy(true);
    try {
      const result = await act(data.actions.create, csrf, {name, visibility, instructions});
      const wanted = name.trim().replace(/\s+/g, ' ').toLowerCase();
      onDone(result.snapshot, result.notice, result.snapshot.rooms.find(item => item.joined && item.name.toLowerCase() === wanted));
    } catch (exc) {
      setError(failed(exc));
    } finally {
      setBusy(false);
    }
  };

  return <div className="room-create-backdrop" onMouseDown={event => {
    if (event.target === event.currentTarget && !busy) {
      event.preventDefault();
      onClose(true);
    }
  }}>
    <section id="room-create-modal" ref={modalRef} className="room-create-modal room-new" role="dialog" aria-modal="true"
      aria-labelledby="room-create-title" aria-describedby="room-create-sub">
      <button className="icon close room-create-close" type="button" aria-label="Close" disabled={busy} onClick={() => onClose(true)}><CloseIcon/></button>
      <div className="room-create-head">
        <h2 id="room-create-title">New room</h2>
        <p id="room-create-sub" className="muted small room-create-sub">Talk with colleagues and ask each other's agents in one shared thread.</p>
      </div>
      <form className="room-create-form" onSubmit={submit}>
        <div className="room-create-body">
          {error && <p className="room-create-error" role="alert">{error}</p>}
          <div className="room-create-field">
            <label htmlFor="room-name">Name</label>
            <input id="room-name" ref={nameRef} value={name} onChange={e => setName(e.target.value)} required maxLength={64} autoComplete="off" placeholder="e.g. Launch planning"/>
          </div>
          {data.visibilities.length > 0 && (data.visibilities.length <= 3 ? (
            <fieldset className="room-create-field room-visibility-fieldset">
              <legend>Who may join</legend>
              <div className="room-visibility-grid">
                {data.visibilities.map(choice => {
                  const hint = VISIBILITY_HINTS[choice.value];
                  const selected = visibility === choice.value;
                  return <label key={choice.value} className={'room-visibility-card' + (selected ? ' is-selected' : '')}>
                    <input type="radio" name="room-visibility" value={choice.value} checked={selected} onChange={() => setVisibility(choice.value)}/>
                    <span className="room-visibility-copy">
                      <strong>{choice.label}</strong>
                      {hint && <small>{hint}</small>}
                    </span>
                  </label>;
                })}
              </div>
            </fieldset>
          ) : (
            <div className="room-create-field">
              <label htmlFor="room-visibility">Who may join</label>
              <select id="room-visibility" value={visibility} onChange={e => setVisibility(e.target.value)}>
                {data.visibilities.map(choice => <option key={choice.value} value={choice.value}>{choice.label}</option>)}
              </select>
            </div>
          ))}
          <div className="room-create-field">
            <label htmlFor="room-instructions">Room instructions <span className="room-field-opt">(optional)</span></label>
            <textarea id="room-instructions" rows={3} maxLength={4000} value={instructions} onChange={e => setInstructions(e.target.value)}
              placeholder="Apply to every agent answer in this room, after each agent's own instructions."/>
          </div>
          <p className="muted small room-create-note">After creating the room, add people and invite agents from the room panel. Each agent runs as its owner on their own computer and answers only from this room unless its owner gives it sources.</p>
        </div>
        <div className="room-create-actions">
          <button type="button" className="secondary room-create-cancel" disabled={busy} onClick={() => onClose(true)}>Cancel</button>
          <button type="submit" className="room-create-submit" disabled={busy || !name.trim()}>{busy ? 'Creating…' : 'Create room'}</button>
        </div>
      </form>
    </section>
  </div>;
}

/* Rooms open to the member, as compact rows with a search and their counts (GUI sweep). */
export function Browse({data, csrf, onDone, onError}: {data: RoomsSnapshot; csrf: string; onDone: Done; onError: OnError}) {
  const [query, setQuery] = useState(''), [busy, setBusy] = useState('');
  const joinable = data.rooms.filter(room => !room.joined);
  const wanted = query.trim().toLowerCase();
  const shown = joinable.filter(room => !wanted || [room.name, room.created_by, ...room.members.map(person => person.name)].join(' ').toLowerCase().includes(wanted))
    .sort((a, b) => (b.changed_at || 0) - (a.changed_at || 0));
  return <div className="room-main room-browse-list"><h3>Rooms you can join</h3><Intro/>
    {joinable.length > 5 && <input type="search" className="room-browse-search" placeholder="Search rooms" aria-label="Search rooms you can join"
      value={query} onChange={e => setQuery(e.target.value)}/>}
    <ul className="room-rows">{shown.map(room => {
      const bots = room.bots.filter(bot => bot.state === 'accepted').length;
      return <li key={room.id} className="room-row">
        <span className="room-row-text"><strong>{room.name}</strong>
          <span className="muted small">{plural(room.members.length, 'person', 'people')} · {plural(bots, 'agent', 'agents')} · created by {room.created_by}
            {!!room.changed_at && <span title="When someone last joined or left, or an agent was added or removed"> · last change {lastChange(room.changed_at)}</span>}</span></span>
        <button type="button" className="secondary" disabled={busy === room.id} aria-label={`Join ${room.name}`} onClick={async () => {
          setBusy(room.id);
          try { const result = await act(data.actions.join, csrf, {room: room.id}); onDone(result.snapshot, result.notice, result.snapshot.rooms.find(item => item.id === room.id)); }
          catch (exc) { onError(failed(exc)); } finally { setBusy(''); }
        }}>Join</button></li>;
    })}
      {!joinable.length && <li className="muted">Nothing to join right now.</li>}
      {joinable.length > 0 && !shown.length && <li className="muted" role="status">No rooms match.</li>}</ul></div>;
}
