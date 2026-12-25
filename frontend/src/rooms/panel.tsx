/* Right panel for a room: header facts, instructions, agents, members, folder, routines, and leave/delete controls. */
import {useEffect, useRef, useState} from 'react';
import {ACCENTS, homeAccent, useAccents} from '../bot-accents';
import {BotIcon} from '../bot-icon';
import {ATTACHMENT_ACCEPT, clientVersion, post} from '../client';
import {plural} from '../text';
import {AgentSelect} from './agent-select';
import {act, useOwnBots} from './api';
import {RoomAvatar} from './avatar';
import {InvitationCard, Routines} from './cards';
import {FolderEntry, FolderRecords, Views} from './files';
import {Pane, PaneIcon} from './pane';
import {bytes, failed, headerParts, initials, roomSkills, viewsIn, type Done, type OnError, type Room, type RoomBot, type RoomsSnapshot, type Run, type Shared, type Thread} from './types';

const CloseIcon = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true" focusable="false">
    <path d="M18 6 6 18M6 6l12 12"/>
  </svg>
);

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';

export function RoomSettingsModal({room, data, csrf, names, shared, onDone, onError, onLeft, onStatus, onClose}: {
  room: Room; data: RoomsSnapshot; csrf: string; names: Record<string, string>;
  shared: Shared; onDone: Done; onError: OnError; onLeft: () => void; onStatus: (text: string) => void;
  onClose: (restoreFocus?: boolean) => void;
}) {
  const modalRef = useRef<HTMLElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    closeRef.current?.focus({preventScroll: true});
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented) return;
      if (document.querySelector('dialog[open], .confirm-backdrop, #account-menu')) return;
      if ([...document.querySelectorAll<HTMLElement>('[role="listbox"]')].some(el => !el.closest('[hidden]') && el.getClientRects().length > 0)) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        onCloseRef.current(true);
        return;
      }
      if (event.key !== 'Tab' || !modalRef.current) return;
      const container = modalRef.current;
      const active = document.activeElement;
      if (active && active !== document.body && !container.contains(active)) return;
      const inClosedDetails = (el: HTMLElement) => {
        let details = el.parentElement?.closest('details');
        while (details && container.contains(details)) {
          if (!details.open && !(el.tagName === 'SUMMARY' && el.parentElement === details)) return true;
          details = details.parentElement?.closest('details');
        }
        return false;
      };
      const focusable = [...container.querySelectorAll<HTMLElement>(FOCUSABLE)]
        .filter(el => !el.closest('[hidden]') && !inClosedDetails(el) && el.getClientRects().length > 0 && el.tabIndex >= 0);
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

  return <div className="room-settings-backdrop" onMouseDown={event => {
    if (event.target === event.currentTarget) {
      event.preventDefault();
      onClose(true);
    }
  }}>
    <section id="room-settings-modal" ref={modalRef} className="room-settings-modal" role="dialog" aria-modal="true"
      aria-labelledby="room-settings-title">
      <button ref={closeRef} className="icon close room-settings-close" type="button" aria-label="Close"
        onClick={() => onClose(true)}><CloseIcon/></button>
      <div className="room-settings-head">
        <RoomAvatar room={room} thread={shared.thread} size="large"/>
        <div className="room-settings-heading">
          <h2 id="room-settings-title">{room.name}</h2>
          <p className="muted small room-settings-sub">{room.visibility === 'company' ? 'Open to the company' : 'Invitation only'} · by {room.created_by}</p>
        </div>
      </div>
      <div className="room-settings-body">
        <Panel room={room} data={data} csrf={csrf} names={names} shared={shared}
          onDone={onDone} onError={onError} onLeft={onLeft} onStatus={onStatus}
          onReviewClick={() => onClose(false)}/>
      </div>
    </section>
  </div>;
}

export function Panel({room, data, csrf, names, shared, onDone, onError, onLeft, onStatus, onReviewClick}: {room: Room; data: RoomsSnapshot; csrf: string; names: Record<string, string>;
    shared: Shared; onDone: Done; onError: OnError; onLeft: () => void; onStatus: (text: string) => void; onReviewClick?: () => void}) {
  const members = new Set(room.members.map(person => person.handle));
  const outside = data.colleagues.filter(person => !members.has(person.handle));
  const [person, setPerson] = useState(''), [owner, setOwner] = useState(''), [own, setOwn] = useState(''), [text, setText] = useState(room.instructions), [edit, setEdit] = useState(room.members_edit_instructions);
  // One confirmation open at a time: leaving, deleting, or removing a person.
  const [confirm, setConfirm] = useState<string | null>(null);
  useEffect(() => { setText(room.instructions); setEdit(room.members_edit_instructions); setPerson(''); setOwner(''); setOwn(''); }, [room.id, room.instructions_version, room.members_edit_instructions, room.instructions]);
  useEffect(() => setConfirm(null), [room.id]);
  const last = room.members.length === 1 && room.members[0].handle === data.viewer;
  const run: Run = async (action, fields) => {
    try { const result = await act(data.actions[action], csrf, {room: room.id, ...fields}); onDone(result.snapshot, result.notice); return true; }
    catch (exc) { onError(failed(exc)); return false; }
  };
  const sourceLabel = (family: string) => data.sources.find(source => source.value === family)?.label || family;
  const skills = roomSkills(room, data.sources), folder = shared.thread?.folder?.files || [];
  const views = viewsIn(skills, folder);
  const skillOf = (name: string) => skills.find(skill => name.startsWith(skill.files!));
  const accepted = room.bots.filter(bot => bot.state === 'accepted'), waiting = room.bots.filter(bot => bot.state === 'invited');
  const mine = (shared.thread?.pending || []).filter(item => item.state === 'consent' && item.answer !== undefined);
  // Adding your own bot is one step: you name the bot and it joins. Another
  // member's bot joins only when its owner accepts and chooses which one.
  const self = owner === data.viewer;
  const ownBots = useOwnBots(self ? shared.token || null : null);
  const inRoom = new Set(accepted.map(bot => bot.bot));
  const addable = (ownBots.list || []).filter(bot => !inRoom.has(bot.id));
  useEffect(() => { setOwn(addable.length === 1 ? addable[0].id : ''); }, [self, ownBots.list]);
  return <div className="room-panel">
    {/* The top bar names the room; the panel says only who may join and who made it. */}
    <p className="room-panel-head muted small">{room.visibility === 'company' ? 'Open to the company' : 'Invitation only'} · by {room.created_by}</p>

    {views.length > 0 && <Views views={views} room={room.id} token={shared.token} folder={folder}/>}

    {/* Room-Console: the viewer's answers that wait for review here; each opens its card in the conversation. */}
    {mine.length > 0 && <section className="room-panel-section room-pane room-reviews" aria-label="Your reviews in this room" data-tone="rose">
      <h4 className="room-pane-head"><PaneIcon name="reviews"/>Your reviews <span className="room-pane-meta muted num">{mine.length} waiting</span></h4>
      <ul>{mine.map(item => <li key={item.turn}><span className="small">{item.bot_name}'s answer · {plural((item.audience || []).length, 'person', 'people')} would see it</span>
        <button type="button" className="secondary small-button" onClick={() => {
          onReviewClick?.();
          requestAnimationFrame(() => document.querySelector<HTMLElement>(`[data-review="${item.turn}"]`)?.scrollIntoView({block: 'center'}));
        }}>Read text</button></li>)}</ul>
    </section>}

    <Pane label="Room instructions" title="Instructions" icon="instructions" meta={room.instructions_version ? `version ${room.instructions_version}` : undefined} open={!!room.instructions}>
      {room.can_edit_instructions ? <form className="room-form" onSubmit={async e => { e.preventDefault(); await run('instructions', {instructions: text, ...(room.is_creator ? {members_edit: edit ? 'on' : 'off'} : {})}); }}>
        <textarea rows={3} maxLength={4000} value={text} onChange={e => setText(e.target.value)} placeholder="For every agent answer here, e.g. “Answer in two sentences.”" aria-label="Room instructions"/>
        <div className="room-inline">
          {room.is_creator && <button type="button" className={'chip toggle' + (edit ? ' on' : '')} aria-pressed={edit} onClick={() => setEdit(!edit)}>Anyone can edit</button>}
          <button type="submit" className="secondary small-button" disabled={text === room.instructions && edit === room.members_edit_instructions}>Save</button></div></form>
        : <p className="small">{room.instructions || <span className="muted">None.</span>}</p>}
    </Pane>

    <section className="room-panel-section room-pane" aria-label="Agents" data-tone="indigo">
      <h4 className="room-pane-head"><PaneIcon name="agents"/>Agents <span className="room-pane-meta muted num">{accepted.length}</span></h4>
      {accepted.map(bot => <BotCard key={bot.id} bot={bot} name={names[bot.id]} data={data} run={run} sourceLabel={sourceLabel}
        room={room} shared={shared} onError={onError}/>)}
      {waiting.map(bot => bot.mine && bot.invited_by_me
        ? <InvitationCard key={bot.id} room={room} bot={bot} data={data} csrf={csrf} token={shared.token || null} onDone={onDone} onError={onError}/>
        : <div key={bot.id} className="room-bot-card waiting"><span className="avatar small" aria-hidden="true">…</span>
          <div className="room-bot-body"><strong>{bot.mine ? 'Your agent' : `${bot.owner_name}'s agent`}</strong>
            <span className="muted small">{bot.mine ? `${bot.invited_by} asked for one of your agents: choose it at the end of the conversation`
              : `Requested by ${bot.invited_by} · waiting for ${bot.owner_name} to choose one of their agents`}</span></div></div>)}
      {!room.bots.length && <p className="muted small">No agents yet. Ask a colleague for one of theirs, or add your own.</p>}
      <form className={'room-inline room-bot-add' + (self ? ' own' : '')} onSubmit={async e => { e.preventDefault();
        if (owner && (!self || own) && await run('invite-bot', self ? {owner, bot: own} : {owner})) setOwner(''); }}>
        <select value={owner} onChange={e => setOwner(e.target.value)} aria-label="Whose agent"><option value="">Add an agent from…</option>
          {room.members.map(item => <option key={item.handle} value={item.handle}>{item.handle === data.viewer ? 'Your own agents' : item.name}</option>)}</select>
        {self && (ownBots.failed ? <button type="button" className="quiet" onClick={ownBots.retry}>Your agents could not be loaded. Try again</button>
          : ownBots.list === null ? <span className="muted small">Loading your agents…</span>
          : addable.length ? <AgentSelect agents={addable} value={own} ariaLabel="Which of your agents" onChange={setOwn}/>
          : <span className="muted small">All your agents are already here.</span>)}
        <button type="submit" className="secondary small-button" disabled={!owner || (self && !own)}>{self ? 'Add' : 'Send request'}</button></form>
      {owner && !self && <p className="muted small">They choose which of their agents joins. It joins when they accept.</p>}
    </section>

    <Pane label="People" title="People" icon="people" meta={room.members.length} open={room.members.length > 1}>
      <ul className="room-people">{room.members.map(item => <li key={item.handle}><span className="avatar small" aria-hidden="true" data-accent={ACCENTS[homeAccent(item.handle)]}>{initials(item.name)}</span>
        <span className="room-person">{item.name}{item.handle === data.viewer && <span className="muted"> · you</span>}</span>
        {item.removable && (confirm === `person:${item.handle}`
          ? <span className="room-confirm"><span className="small">Remove {item.name}? Their agents leave with them.</span>
            <button type="button" className="secondary small-button danger-text" onClick={async () => { await run('remove-member', {person: item.handle}); setConfirm(null); }}>Remove</button>
            <button type="button" className="quiet small-button" onClick={() => setConfirm(null)}>Keep</button></span>
          : <button type="button" className="quiet small-button" aria-label={`Remove ${item.name} from the room`} onClick={() => setConfirm(`person:${item.handle}`)}>Remove…</button>)}</li>)}</ul>
      {outside.length > 0 && <form className="room-inline" onSubmit={async e => { e.preventDefault(); if (person && await run('add-member', {person})) setPerson(''); }}>
        <select value={person} onChange={e => setPerson(e.target.value)} aria-label="Person to add"><option value="">Add a person…</option>
          {outside.map(item => <option key={item.handle} value={item.handle}>{item.name}</option>)}</select>
        <button type="submit" className="secondary small-button" disabled={!person}>Add</button></form>}
    </Pane>

    <Pane label="Room folder" title="Folder" icon="folder" meta={shared.thread?.folder && <>{plural(shared.thread.folder.files.length, 'file')} · {bytes(shared.thread.folder.bytes)} of {bytes(shared.thread.folder.limit)}</>} open={!!shared.thread?.folder?.files.length}>
      <p className="muted small">Kept between agent answers. Everyone in this room can see and download everything here.</p>
      {shared.thread?.folder && (shared.thread.folder.files.length
        ? <ul className="room-folder" aria-label="Files in the room folder">
          {skills.map(skill => (files => files.length > 0 && <FolderRecords key={skill.value} skill={skill} files={files} room={room.id} token={shared.token}/>)(
            folder.filter(file => file.name.startsWith(skill.files!))))}
          {folder.filter(file => !skillOf(file.name)).map(file =>
          <FolderEntry key={file.name} file={file} room={room.id} token={shared.token}/>)}</ul>
        : <p className="muted small">Empty. An agent saves files here when you ask it to, for example “keep the list in issues.csv”.</p>)}
    </Pane>

    {shared.thread?.routines && <Routines room={room} items={shared.thread.routines} token={shared.token} onDone={onStatus}/>}

    {(Part => Part && <Part thread={shared.thread} state={shared.state} pane={Pane}/>)(headerParts().Panel)}

    <section className="room-panel-section room-panel-foot">{confirm === 'delete'
      ? <span className="room-confirm"><span className="small">Delete “{room.name}” for everyone? Its people and agents leave, its folder is deleted, and its routines end. Its posts are kept.</span>
        <button type="button" className="secondary small-button danger-text" onClick={async () => {
          // The room is gone only if the fresh snapshot no longer lists it.
          try { const result = await act(data.actions.delete, csrf, {room: room.id}); onDone(result.snapshot, result.notice); setConfirm(null);
            if (!result.snapshot.rooms.some(item => item.id === room.id)) onLeft(); }
          catch (exc) { onError(failed(exc)); setConfirm(null); } }}>Delete</button>
        <button type="button" className="quiet small-button" onClick={() => setConfirm(null)}>Keep</button></span>
      : last
      ? <><p className="muted small">You are the last person here, so you cannot leave. A room keeps at least one member; delete it instead.</p>
        {room.can_delete && <button type="button" className="quiet danger-text" onClick={() => setConfirm('delete')}>Delete room…</button>}</>
      : confirm === 'leave'
      ? <span className="room-confirm"><span className="small">Leave “{room.name}”? Your agents leave with you{room.visibility === 'company' ? '.' : ', and someone in the room must add you back.'}</span>
        <button type="button" className="secondary small-button danger-text" onClick={async () => { const left = await run('leave', {}); setConfirm(null); if (left) onLeft(); }}>Leave</button>
        <button type="button" className="quiet small-button" onClick={() => setConfirm(null)}>Stay</button></span>
      : <><button type="button" className="quiet danger-text" onClick={() => setConfirm('leave')}>Leave room…</button>
        {room.can_delete && <button type="button" className="quiet danger-text" onClick={() => setConfirm('delete')}>Delete room…</button>}</>}</section>
  </div>;
}

/* An accepted bot: its name, owner and reach. The owner turns sources on and
 * off here; each change saves at once and is a new profile version. */
function BotCard({bot, name, data, run, sourceLabel, room, shared, onError}: {bot: RoomBot; name?: string; data: RoomsSnapshot; run: Run;
    sourceLabel: (family: string) => string; room: Room; shared: {thread: Thread | null; token: string}; onError: OnError}) {
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const [removing, setRemoving] = useState(false);
  const accent = useAccents();
  const context = shared.thread?.contexts?.[bot.id];
  async function toggle(family: string) {
    const next = bot.profile.includes(family) ? bot.profile.filter(item => item !== family) : [...bot.profile, family];
    setBusy(true);
    try { await run('bot-profile', {participant: bot.id, sources: next}); } finally { setBusy(false); }
  }
  const reach = bot.profile.length ? `Reads ${bot.profile.map(sourceLabel).join(', ')}` : 'Room only';
  // ADR 0178: the model it answers with and its owner's room turns of the day.
  const live = shared.thread?.room.bots.find(item => item.id === bot.id);
  return <div className="room-bot-card">
    <span className="avatar small room-tile" aria-hidden="true" data-accent={accent(bot.bot)}><BotIcon icon={live?.icon} name={name || bot.owner_name}/></span>
    <div className="room-bot-body">
      <strong>{name || 'Agent'}</strong>
      <span className="muted small">{bot.mine ? 'Yours' : bot.owner_name}</span>
      <span className={'room-reach' + (bot.profile.length ? ' sourced' : '')}>{reach}</span>
      {live && <span className="muted small num room-bot-usage">{live.model ? `${live.model} · ` : ''}{live.turns_used ?? 0}{live.turns_limit !== undefined && ` of ${live.turns_limit}`} room turns today
        {bot.mine ? '' : ` (${bot.owner_name}'s agents)`}</span>}
      {live?.turns_limit ? <span className="room-turns-meter" aria-hidden="true" data-accent={accent(bot.bot)}
        data-near={(live.turns_used ?? 0) >= live.turns_limit * 0.8 || undefined}>
        <span style={{width: `${Math.min(100, Math.round(100 * (live.turns_used ?? 0) / live.turns_limit))}%`}}/></span> : null}
      {/* One control per agent, in place of three loose actions. */}
      {bot.mine && <details className="room-bot-manage"><summary className="small">Manage</summary>
        <div className="room-bot-actions">
          {data.sources.length > 0 && <button type="button" className="quiet" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'Done' : 'Sources…'}</button>}
          <ContextEditor bot={bot} room={room} shared={shared} onError={onError}/>
          {removing
            ? <span className="room-confirm"><span className="small">Remove {name || 'your agent'} from the room?</span>
              <button type="button" className="secondary small-button danger-text" onClick={async () => { await run('remove-bot', {participant: bot.id}); setRemoving(false); }}>Remove</button>
              <button type="button" className="quiet small-button" onClick={() => setRemoving(false)}>Keep</button></span>
            : <button type="button" className="quiet danger-text" onClick={() => setRemoving(true)}>Remove…</button>}</div>
        {open && <div className="room-sources" role="group" aria-label="Sources this agent may read in this room">
          {data.sources.map(source => <button key={source.value} type="button" className={'chip toggle' + (bot.profile.includes(source.value) ? ' on' : '')}
            aria-pressed={bot.profile.includes(source.value)} disabled={busy} onClick={() => void toggle(source.value)}>
            <span aria-hidden="true" className="chip-mark">{bot.profile.includes(source.value) ? '✓' : '+'}</span> {source.label}</button>)}
          <p className="muted small">{bot.profile.length ? 'Answers that use these wait for your review before the room sees them.' : 'Off: the agent answers only from the room, and its answers post at once.'}</p>
        </div>}
        {!data.sources.length && <span className="muted small">Connect an account in Connections to give it sources here.</span>}
      </details>}
      {!bot.mine && context?.notes && <details className="room-context-view"><summary className="muted small">Notes from {bot.owner_name}</summary>
        <p className="small">{context.notes}</p></details>}
    </div>
  </div>;
}

/* The owner's notes and files for their bot in this room (ADR 0133, 2026-10-10).
 * They join the room, where every member can read them. */
function ContextEditor({bot, room, shared, onError}: {bot: RoomBot; room: Room; shared: {thread: Thread | null; token: string};
    onError: OnError}) {
  const context = shared.thread?.contexts?.[bot.id];
  const [open, setOpen] = useState(false), [notes, setNotes] = useState(context?.notes || ''), [busy, setBusy] = useState(false);
  const [status, setStatus] = useState('');
  useEffect(() => { if (!open) setNotes(context?.notes || ''); }, [context?.version, open]);
  const files = (shared.thread?.folder?.files || []).filter(file => file.author_kind === 'context' && file.author === bot.id);
  async function save() {
    setBusy(true); setStatus('');
    try { await post('/chat/api/room_context', shared.token, {body: {room: room.id, room_bot: bot.id, notes}}); setStatus('Saved. The room can read these notes.'); }
    catch { setStatus('The notes were not saved. Try again.'); }
    finally { setBusy(false); }
  }
  async function add(file: File) {
    setBusy(true); setStatus('');
    try {
      const response = await fetch('/chat/room-files', {method: 'POST', credentials: 'same-origin', body: file,
        headers: {'X-CSRFToken': shared.token, 'X-Client-Version': clientVersion, 'X-Room': room.id, 'X-Room-Bot': bot.id,
                  'X-File-Name': encodeURIComponent(file.name)}});
      if (!response.ok) throw new Error(response.status === 413 ? 'A file added to a room is at most 10 MB.' : (await response.text().catch(() => '')) || 'The file was not added to the room. Try again.');
      setStatus(`Added ${file.name} to the room folder.`);
    } catch (exc) { setStatus((exc as Error).message); }
    finally { setBusy(false); }
  }
  async function remove(name: string) {
    try { await post('/chat/api/room_context_file_remove', shared.token, {body: {room: room.id, room_bot: bot.id, name}}); }
    catch { onError('The file was not removed. Try again.'); }
  }
  if (!open) return <button type="button" className="quiet" aria-expanded={false} disabled={!shared.token} onClick={() => setOpen(true)}>Context…</button>;
  return <div className="room-context" role="group" aria-label="What this agent brings into this room">
    <p className="muted small">Notes and files your agent brings into this room. Everyone in the room can read them; nothing from your private chats is included.</p>
    <textarea rows={5} maxLength={8000} value={notes} onChange={e => setNotes(e.target.value)} aria-label="Notes for this room"
      placeholder="For example: our fiscal year starts in April; the board meets monthly."/>
    <div className="room-inline">
      <button type="button" className="secondary small-button" disabled={busy || notes === (context?.notes || '')} onClick={() => void save()}>Save notes</button>
      <label className="secondary small-button room-file-add">Add a file<input type="file" accept={ATTACHMENT_ACCEPT} hidden disabled={busy}
        onChange={e => { const file = e.target.files?.[0]; e.target.value = ''; if (file) void add(file); }}/></label>
      <button type="button" className="quiet" onClick={() => setOpen(false)}>Done</button></div>
    {files.length > 0 && <ul className="room-folder" aria-label="Files you gave this agent">{files.map(file => <li key={file.name}>{file.name}
      <button type="button" className="quiet danger-text" aria-label={`Remove ${file.name}`} onClick={() => void remove(file.name)}>Remove</button></li>)}</ul>}
    {status && <p className="muted small" role="status">{status}</p>}
  </div>;
}

/* Room-Console: the breadcrumb row's facts: people, bots, who may join, and the viewer's reviews here. */
export function RoomFacts({room, thread}: {room: Room; thread: Thread | null}) {
  const bots = room.bots.filter(bot => bot.state === 'accepted').length;
  const reviews = (thread?.pending || []).filter(item => item.state === 'consent' && item.answer !== undefined).length;
  const join = room.visibility === 'company' ? 'open to the company' : 'invitation only';
  // A phone has no room for who may join; the panel says it. A narrow header cuts the facts, and the tooltip keeps them.
  return <span className="room-facts muted small num" aria-label="About this room"
    title={[plural(room.members.length, 'person', 'people'), plural(bots, 'agent'), join, ...(reviews ? [plural(reviews, 'review')] : [])].join(' · ')}>
    {plural(room.members.length, 'person', 'people')} · {plural(bots, 'agent')}
    <span className="room-fact-join"> · {join}</span>
    {reviews > 0 && ` · ${plural(reviews, 'review')}`}</span>;
}
