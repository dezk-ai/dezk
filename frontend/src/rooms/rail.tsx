/* Room list rail, new room creation form, and browse/join list. */
import {useEffect, useRef, useState} from 'react';
import {railToggleTip, useRailSection} from '../rail-sections';
import {plural} from '../text';
import {act} from './api';
import {failed, lastChange, roomInitials, type Done, type OnError, type Open, type Room, type RoomsSnapshot} from './types';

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

export function Rail({data, open, onOpen, onPrefetch}: {data: RoomsSnapshot; open: Open; onOpen: (next: Open) => void; onPrefetch?: (roomId: string) => void}) {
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
      <button id="new-room" className="icon" type="button" title="New room" aria-label="New room" aria-pressed={open?.kind === 'new'} onClick={() => onOpen({kind: 'new'})}>+</button></div>
    {empty && <div className="room-rail-empty">
      <p className="muted small">No rooms yet.</p>
      <button type="button" className="secondary small-button" onClick={() => onOpen({kind: 'new'})}>Create new room</button>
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
          <span className="bot-avatar-shell"><span className="avatar small room-avatar" aria-hidden="true">{roomInitials(room.name)}</span>{attention(room) && <span className="bot-attention-dot" aria-hidden="true">!</span>}</span>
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

export function NewRoom({data, csrf, onDone, onError}: {data: RoomsSnapshot; csrf: string; onDone: Done; onError: OnError}) {
  const [name, setName] = useState(''), [visibility, setVisibility] = useState('company'), [instructions, setInstructions] = useState(''), [busy, setBusy] = useState(false);
  return <div className="room-main room-new"><h3>New room</h3><Intro/>
    <form className="room-form" onSubmit={async e => {
      e.preventDefault(); if (busy) return; setBusy(true);
      try {
        const result = await act(data.actions.create, csrf, {name, visibility, instructions});
        const wanted = name.trim().replace(/\s+/g, ' ').toLowerCase();
        onDone(result.snapshot, result.notice, result.snapshot.rooms.find(item => item.joined && item.name.toLowerCase() === wanted));
      } catch (exc) { onError(failed(exc)); } finally { setBusy(false); }
    }}>
      <label htmlFor="room-name">Name</label><input id="room-name" value={name} onChange={e => setName(e.target.value)} required maxLength={64} autoFocus/>
      <label htmlFor="room-visibility">Who may join</label>
      <select id="room-visibility" value={visibility} onChange={e => setVisibility(e.target.value)}>{data.visibilities.map(choice => <option key={choice.value} value={choice.value}>{choice.label}</option>)}</select>
      <label htmlFor="room-instructions">Room instructions (optional)</label>
      <textarea id="room-instructions" rows={2} maxLength={4000} value={instructions} onChange={e => setInstructions(e.target.value)} placeholder="Apply to every agent answer in this room, after each agent's own instructions."/>
      <div className="desktop-actions"><button type="submit" disabled={busy || !name.trim()}>Create room</button></div>
    </form></div>;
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
