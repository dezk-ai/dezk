import {createPortal, flushSync} from 'react-dom';
import {createRoot} from 'react-dom/client';
import {type ReactNode, useCallback, useEffect, useLayoutEffect, useRef, useState} from 'react';
import {ATTACHMENT_ACCEPT, post, sleep, clientVersion, type ClientError} from './client';
import {Answer} from './turn';
import {formatRoute, parseRoute} from './route';
import {plural} from './text';
import {FileCard} from './file-preview';
import {openBeside} from './panes';
import {paneRoom, type PaneSpec} from './pane-spec';
import {reportRoomFolder, roomReader} from './room-file-pane';
import {railToggleTip, useRailSection} from './rail-sections';
import {PHONE_QUERY} from './media-queries';
import {ACCENTS, homeAccent, type Accent, useAccents} from './bot-accents';
import {NAV_ICONS} from './nav-icons';
import {BotIcon} from './bot-icon';
import {accountInterval, onAccountChange} from './feed';
import {dayLabel, stamp, timeOfDay} from './time';
import {saidLabel, YOU} from './speaker';
import {poll} from './polling';
import {assistantPanel, VIEW_OPENED} from './assistant-about';
// docs/editions.md: an extension may add its parts to the room (`room.header`) and text (`text`).
import {slotText, useSlot} from './slots';

/** The places of the room where the `render` part of an extension shows. `facts` and `routine` take `dt` and `dd`
 * elements. */
export type RoomPlace = 'mark' | 'model' | 'facts' | 'meta' | 'asked' | 'routine';
/** The item at a place: the turn of an answer, who asked ('you', another member's name, or null), and the member who set
 * up a routine. */
export type RoomItem = {turn?: string; asker?: string | null; creator?: string};
/** The data of the first offered `room.header` entry. Its hook takes {room, token, active, settled} and gives its state
 * of the room, or null. `render` shows at a place, `Composer` in the composer, and `Panel` in the panel. */
export type RoomHeader = {render?: (place: RoomPlace, state: unknown, item: RoomItem) => ReactNode;
  Composer?: (props: {state: unknown; targets: string[]}) => ReactNode;
  Panel?: (props: {thread: unknown; state: unknown; pane: typeof Pane}) => ReactNode};
const roomHeader = () => useSlot('room.header')[0];
const headerParts = () => (roomHeader()?.data ?? {}) as RoomHeader;
/** What the extension shows at a place of the room, or null. */
const roomPart = (place: RoomPlace, state: unknown, item: RoomItem): ReactNode => headerParts().render?.(place, state, item) ?? null;

/* Rooms as chats (ADR 0133). A room is listed in the rail under the bots,
 * opens in the main column with the composer, and keeps its members, bots
 * and instructions in the right panel, as Grok Bot's group chats sit beside
 * bot chats. Membership and bot participation are the control plane's: every
 * change posts to it and gets the fresh snapshot back. The thread streams
 * from the chat edge under the chat token; a post is a publication to the
 * room's current members, and a room the viewer is not in answers not found. */

type Person = {handle: string; name: string; removable?: boolean};
type RoomBot = {id: string; owner_name: string; invited_by: string; invited_by_me?: boolean; state: 'invited' | 'accepted'; bot: string; mine: boolean;
  profile: string[]; profile_version: number};
/* ADR 0292 amendment 2026-11-17: a skill source names its file prefix and its read-only views. */
type View = {file: string; title: string};
type Source = {value: string; label: string; files?: string; views?: View[]};
export type Room = {id: string; name: string; visibility: 'company' | 'invitation'; created_by: string; joined: boolean;
  members: Person[]; bots: RoomBot[]; instructions: string; instructions_version: number; can_edit_instructions: boolean;
  is_creator: boolean; members_edit_instructions: boolean; can_delete?: boolean; changed_at?: number};
export type RoomsSnapshot = {rooms: Room[]; colleagues: Person[]; viewer: string; chat: boolean; sources: Source[];
  visibilities: {value: string; label: string}[];
  actions: Record<'create' | 'join' | 'leave' | 'delete' | 'remove-member' | 'add-member' | 'invite-bot' | 'accept-bot' | 'decline-bot' | 'remove-bot' | 'instructions' | 'bot-profile', string>};
type Post = {id: string; sequence: number; author_kind: 'member' | 'bot' | 'notice' | 'routine'; author: string; author_name: string; text: string; created: number;
  shared_from?: string; shared_routine?: string; files?: string[]; reply_to?: string; turn?: string; quoted?: string; sources?: string[]};
/* The room folder and each owner's notes for their bot (ADR 0133, 2026-10-10): both visible to every member. */
type FolderFile = {name: string; type: string; size: number; author_kind: 'bot' | 'context'; author: string; author_name: string; updated: number};
type Folder = {files: FolderFile[]; bytes: number; limit: number; file_limit: number};
type Context = {notes: string; version: number};
/* A room routine (ADR 0133, 2026-10-10): set up by asking a bot here, run on
 * its schedule as that bot, posting to the room once the bot's owner approves. */
type Routine = {id: string; bot_name: string; prompt: string; creator: string; owner: string; due: string; every_seconds: number | null;
  until: string | null; timezone: string | null; calendar?: {weekdays: number[]; start_local: string; end_local: string; timezone: string};
  state: 'approval' | 'active' | 'paused' | 'ended'; reason: string | null; fired_count: number; mine: boolean; created_by_me: boolean;
  approve?: {sources: string[]; members: string[]}};
type ThreadBot = {id: string; owner: string; bot: string; owner_name: string; name?: string; model?: string | null; icon?: string;
  turns_used?: number; turns_limit?: number};
type Pending = {turn: string; bot_name: string; post: string; state: string; answer?: string; audience?: string[]; read?: string[];
  files?: string[]};
type Thread = {room: {id: string; name: string; members: {subject: string; name: string}[]; bots: ThreadBot[]}; posts: Post[]; pending: Pending[];
  routines?: Routine[]; folder?: Folder; contexts?: Record<string, Context>};
type Open = {kind: 'room'; id: string} | {kind: 'new'} | {kind: 'browse'} | null;

const SNAPSHOT_URL = '/company/rooms/snapshot';

function useChatToken(csrf: string, wanted: boolean) {
  const [token, setToken] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!wanted || token) return;
    let live = true;
    post<{csrf: string}>('/chat/authorize', csrf, {authorization: true, body: {}})
      .then(result => { if (live) setToken(result.csrf); })
      .catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, [csrf, wanted, token]);
  return {token, failed, reset: () => setToken(null)};
}

/** A control-plane room action: the form fields, answered with the notice and the fresh snapshot. */
async function act(url: string, csrf: string, fields: Record<string, string | string[]>): Promise<{notice: string; snapshot: RoomsSnapshot}> {
  const body = new URLSearchParams();
  body.set('csrfmiddlewaretoken', csrf);
  for (const [key, value] of Object.entries(fields))
    for (const item of Array.isArray(value) ? value : [value]) body.append(key, item);
  const response = await fetch(url, {method: 'POST', credentials: 'same-origin', body,
    headers: {'Accept': 'application/json', 'X-CSRFToken': csrf, 'X-Client-Version': clientVersion}});
  if (response.status === 404) throw new Error('That is no longer available to you.');
  if (!response.ok) {
    // Say what the server said.
    const body = await response.json().catch(() => null) as {error?: unknown} | null;
    throw new Error(typeof body?.error === 'string' && body.error ? body.error : 'The change was not accepted. Try again.');
  }
  return response.json();
}

// Room-Console: a post's time is 24-hour in the member's zone; its day shows in a divider and in the tooltip.
const when = (created: number) => timeOfDay(created * 1000);
const bytes = (size: number) => size < 1024 ? `${size} B` : size < 1048576 ? `${(size / 1024).toFixed(1)} KB` : `${(size / 1048576).toFixed(1)} MB`;

/** The skills that an agent in the room reads, with a file prefix: their files fold, their views show. */
function roomSkills(room: Room, sources: Source[]): Source[] {
  const named = new Set(room.bots.filter(bot => bot.state === 'accepted').flatMap(bot => bot.profile));
  return sources.filter(source => source.files && named.has(source.value));
}
const viewsIn = (skills: Source[], folder?: FolderFile[]) =>
  skills.flatMap(skill => (skill.views || []).filter(view => folder?.some(file => file.name === view.file)));

/** The files a post saved to the folder; a chip opens the file's preview under the post. A skill's record
 * files show as that skill's views: a member reads the pipeline, not 26 account files. */
function FileChips({post, room, token, folder, skills = []}: {post: Post; room: string; token: string; folder?: FolderFile[]; skills?: Source[]}) {
  const [open, setOpen] = useState('');
  const file = folder?.find(item => item.name === open);
  const owned = (name: string) => skills.some(skill => name.startsWith(skill.files!));
  const views = (post.files || []).some(owned) ? viewsIn(skills.filter(skill => (post.files || []).some(name => name.startsWith(skill.files!))), folder) : [];
  const chips = [...views.map(view => ({name: view.file, label: `▦ ${view.title}`, title: `Open ${view.title}`})),
    ...(post.files || []).filter(name => !owned(name)).map(name => ({name, label: `📄 ${name}`, title: `Preview ${name}`}))];
  return <>
    <p className="room-file-chips">{chips.map(chip => <button key={chip.name} type="button" className="chip room-file-chip"
      aria-expanded={open === chip.name} title={chip.title} onClick={() => setOpen(open === chip.name ? '' : chip.name)}>{chip.label}</button>)}</p>
    {open && (file
      ? <FileCard key={open} source={{room, name: open, post: post.id}} name={open} type={file.type} size={file.size} reader={roomReader(token)}
          beside={() => openBeside({kind: 'roomfile', room, name: open})}
          note={file.updated > post.created ? 'The folder copy changed after this post.' : undefined}/>
      : <p className="muted small" role="status">{open} is no longer in the room folder.</p>)}
  </>;
}

/* The room panel's colour (owner, 2026-11-16): a folder file shows a badge of its kind, and each
 * section heading has an icon in its own accent. Presentation only. */
function fileKind(name: string, type: string): {label: string; accent: Accent} {
  const extension = (name.match(/\.([a-z0-9]{1,4})$/i)?.[1] || '').toLowerCase();
  const accent: Accent = type.startsWith('image/') ? 'violet' : ['csv', 'tsv', 'xlsx', 'xls', 'json'].includes(extension) ? 'green'
    : ['pdf', 'docx', 'doc', 'pptx'].includes(extension) ? 'rose' : ['md', 'txt', 'html'].includes(extension) ? 'indigo' : 'olive';
  return {label: (extension || 'file').slice(0, 4).toUpperCase(), accent};
}

const PANE_ICONS = {
  instructions: 'M5 2.5h10v15H5z M7.5 6.5h5 M7.5 10h5 M7.5 13.5h3',
  agents: NAV_ICONS.bots, people: NAV_ICONS.people, routines: NAV_ICONS.routines,
  reviews: 'M10 2.5l6 2.5v4.5c0 4-2.75 6.75-6 8c-3.25-1.25-6-4-6-8V5z M7.5 10l2 2 3.5-4',
  folder: 'M2.5 5h5l1.5 2h8.5v9.5h-15z',
  views: 'M3 3h6v6H3z M11 3h6v6h-6z M3 11h6v6H3z M11 11h6v6h-6z',
} as const;
type PaneIconName = keyof typeof PANE_ICONS;
const PANE_TONES: Record<PaneIconName, Accent> = {instructions: 'olive', agents: 'indigo', people: 'green', folder: 'olive', views: 'indigo',
  routines: 'violet', reviews: 'rose'};
/** The icon of a pane that an extension adds to the room panel (`room.header`): its path and its tone. */
export type PaneIconDrawn = {path: string; tone: Accent};
const paneIcon = (icon: PaneIconName | PaneIconDrawn): PaneIconDrawn => typeof icon === 'string' ? {path: PANE_ICONS[icon], tone: PANE_TONES[icon]} : icon;

function PaneIcon({name}: {name: PaneIconName | PaneIconDrawn}) {
  return <span className="room-pane-icon" aria-hidden="true"><svg width="14" height="14" viewBox="0 0 20 20" fill="none" stroke="currentColor"
    strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" focusable="false"><path d={paneIcon(name).path}/></svg></span>;
}

/** One folder file in the room panel, with its preview when opened. */
function FolderEntry({file, room, token}: {file: FolderFile; room: string; token: string}) {
  const [open, setOpen] = useState(false);
  const kind = fileKind(file.name, file.type);
  return <li>
    <span className="room-file-badge" data-accent={kind.accent} aria-hidden="true">{kind.label}</span>
    {/* Owner 2026-11-16: the room panel is too narrow to read a file in, so a file opens in a pane beside
      * the room where the screen has room for one, and under its name only on a phone. */}
    <button type="button" className="quiet room-file" aria-expanded={open} title={`Open ${file.name}`}
      onClick={() => paneRoom(window.innerWidth) > 0 ? openBeside({kind: 'roomfile', room, name: file.name}) : setOpen(!open)}>{file.name}</button>
    <span className="muted small num room-file-meta">{bytes(file.size)} · {file.author_name} · {when(file.updated)}</span>
    {open && <FileCard source={{room, name: file.name}} name={file.name} type={file.type} size={file.size} reader={roomReader(token)}
      beside={() => openBeside({kind: 'roomfile', room, name: file.name})}/>}
  </li>;
}

/** A skill's record files, folded into one line of the folder that opens to the list. */
function FolderRecords({skill, files, room, token}: {skill: Source; files: FolderFile[]; room: string; token: string}) {
  return <li className="room-folder-records"><details><summary className="small">{skill.value.slice(6)} records · {plural(files.length, 'file')}</summary>
    <ul className="room-folder">{files.map(file => <FolderEntry key={file.name} file={file} room={room} token={token}/>)}</ul></details></li>;
}

/** ADR 0292 amendment 2026-11-17: the read-only views of the room's skills, first in the panel.
 * A view opens beside the room in the sandboxed file preview, which runs no script, and follows the folder. */
function Views({views, room, token, folder}: {views: View[]; room: string; token: string; folder: FolderFile[]}) {
  const [open, setOpen] = useState('');
  const file = folder.find(item => item.name === open);
  // A view takes the place of this room's open view, so the conversation keeps its width.
  const shown = (pane: PaneSpec) => pane.kind === 'roomfile' && pane.room === room && views.some(view => view.file === pane.name);
  return <section className="room-panel-section room-pane room-views" aria-label="Views" data-tone={PANE_TONES.views}>
    <h4 className="room-pane-head"><PaneIcon name="views"/>Views</h4>
    <p className="room-views-list">{views.map(view => <button key={view.file} type="button" className="secondary small-button"
      aria-expanded={open === view.file} title={`Open ${view.title}`}
      onClick={() => paneRoom(window.innerWidth) > 0 ? openBeside({kind: 'roomfile', room, name: view.file}, shown) : setOpen(open === view.file ? '' : view.file)}>{view.title}</button>)}</p>
    {file && <FileCard key={open} source={{room, name: open}} name={open} type={file.type} size={file.size} reader={roomReader(token)}
      beside={() => openBeside({kind: 'roomfile', room, name: open})}/>}
    <p className="muted small">Made by the agent's skill from the room's records. To change a record, post it to the agent.</p>
  </section>;
}

/* ---------- rail ---------- */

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

function Rail({data, open, onOpen}: {data: RoomsSnapshot; open: Open; onOpen: (next: Open) => void}) {
  const query = useRailFilter();
  const mine = data.rooms.filter(room => room.joined && (!query || room.name.toLowerCase().includes(query)));
  const joinable = data.rooms.filter(room => !room.joined);
  const attention = (room: Room) => room.bots.some(bot => bot.mine && bot.state === 'invited');
  const accepted = (room: Room) => room.bots.filter(bot => bot.state === 'accepted').length;
  const collapsed = useRailSection('rooms');
  const waiting = mine.some(attention);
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
    {(() => {
      const empty = !query && !mine.length && !joinable.length;
      return <>
        {empty && <div className="room-rail-empty">
          <p className="muted small">No rooms yet.</p>
          <button type="button" className="secondary small-button" onClick={() => onOpen({kind: 'new'})}>Create new room</button>
        </div>}
        <ul id="room-list" className="bot-list room-list" aria-label="Your rooms" hidden={empty}>
          {mine.map(room => <li key={room.id} className="bot-rail-row">
            <button className={'bot-item' + (open?.kind === 'room' && open.id === room.id ? ' active' : '')} type="button" data-room={room.id}
              aria-pressed={open?.kind === 'room' && open.id === room.id} onClick={() => onOpen({kind: 'room', id: room.id})}
              aria-label={`Room ${room.name}${attention(room) ? ' · an agent request needs you' : ''}`} data-rail-tooltip={room.name}>
              <span className="bot-avatar-shell"><span className="avatar small room-avatar" aria-hidden="true">{roomInitials(room.name)}</span>{attention(room) && <span className="bot-attention-dot" aria-hidden="true">!</span>}</span>
              <span className="bot-text"><span className="bot-name"><span className="bot-title">{room.name}</span></span>
                <span className="bot-preview">{room.members.length} {room.members.length === 1 ? 'person' : 'people'}{accepted(room) ? ` · ${accepted(room)} agent${accepted(room) === 1 ? '' : 's'}` : ''}</span></span>
            </button></li>)}
          {joinable.length > 0 && <li className="bot-rail-row">
            <button className={'bot-item room-browse' + (open?.kind === 'browse' ? ' active' : '')} type="button" aria-pressed={open?.kind === 'browse'} onClick={() => onOpen({kind: 'browse'})}
              aria-label={`Join a room · ${joinable.length} open in your company`} data-rail-tooltip="Join a room">
              <span className="bot-text"><span className="bot-name"><span className="bot-title muted">Join a room…</span></span>
                <span className="bot-preview">{joinable.length} open in your company</span></span></button></li>}
          {query && !mine.length && <li className="muted small rail-no-match">No rooms match.</li>}
        </ul>
      </>;
    })()}
  </>;
}

/* ---------- main column ---------- */

function Intro() {
  return <p className="muted small room-intro">Rooms are where you and colleagues talk together and ask each other's agents. Create a room, add people, invite an agent, then ask it from the composer. An agent in a room runs as its owner on a computer of its own and answers only from the room unless its owner gives it sources.</p>;
}

type Done = (snapshot: RoomsSnapshot, notice: string, room?: Room) => void;
/** A refused change: the server's words, and the sign-in link when it asks for one. */
type OnError = (text: string) => void;
const failed = (exc: unknown) => (exc as Error).message;

function NewRoom({data, csrf, onDone, onError}: {data: RoomsSnapshot; csrf: string; onDone: Done; onError: OnError}) {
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

// A room's last change in the reader's own time: today as a time, this year without the year.
function lastChange(seconds: number) {
  const when = new Date(seconds * 1000), now = new Date();
  if (when.toDateString() === now.toDateString()) return `today ${when.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'})}`;
  return when.toLocaleDateString([], when.getFullYear() === now.getFullYear()
    ? {month: 'short', day: 'numeric'} : {year: 'numeric', month: 'short', day: 'numeric'});
}

/* Rooms open to the member, as compact rows with a search and their counts (GUI sweep). */
function Browse({data, csrf, onDone, onError}: {data: RoomsSnapshot; csrf: string; onDone: Done; onError: OnError}) {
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

type OwnBot = {id: string; name: string; icon?: string; default?: boolean; instructions?: string; shared?: boolean};

/** The member's own bots, not ones shared with them, or null while loading;
 * `failed` when the list could not be read, which is not the same as none. */
function useOwnBots(token: string | null) {
  const [mine, setMine] = useState<OwnBot[] | null>(null);
  const [failed, setFailed] = useState(false), [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!token) return;
    let live = true;
    setFailed(false);
    post<OwnBot[]>('/chat/api/bots', token)
      .then(list => { if (live) setMine(list.filter(item => !item.shared)); })
      .catch(() => { if (live) { setMine(null); setFailed(true); } });
    return () => { live = false; };
  }, [token, attempt]);
  return {list: mine, failed, retry: () => setAttempt(n => n + 1)};
}

function rankAgentChoices(agents: OwnBot[], query: string): {item: OwnBot; matched: boolean}[] {
  const q = query.trim().toLowerCase();
  if (!q) return agents.map(item => ({item, matched: true}));
  const score = (item: OwnBot) => {
    const name = item.name.toLowerCase();
    const notes = (item.instructions || '').toLowerCase();
    if (name === q) return 100;
    if (name.startsWith(q)) return 80;
    if (name.includes(q)) return 60;
    if (notes.includes(q)) return 30;
    return 0;
  };
  return agents
    .map((item, index) => ({item, index, s: score(item)}))
    .sort((a, b) => b.s - a.s || a.index - b.index)
    .map(({item, s}) => ({item, matched: s > 0}));
}

/** Custom agent selector matching ModelSelect (avatar tile, gliding highlight, search, portal positioning). */
function AgentSelect({
  agents,
  value,
  disabled = false,
  ariaLabel,
  placeholder = 'Choose an agent',
  onChange,
}: {
  agents: OwnBot[];
  value: string;
  disabled?: boolean;
  ariaLabel: string;
  placeholder?: string;
  onChange: (id: string) => void;
}) {
  const accent = useAccents();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [hovered, setHovered] = useState<number | null>(null);
  const [box, setBox] = useState<{top: number; height: number} | null>(null);
  const [pos, setPos] = useState<{left: number; width: number; top?: number; bottom?: number}>({left: 0, width: 250, top: 0});
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const rowRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const q = query.trim().toLowerCase();
  const ranked = rankAgentChoices(agents, query);
  const selected = agents.find(item => item.id === value) ?? null;
  const selectedRankedIndex = ranked.findIndex(entry => entry.item.id === value);
  const activeIndex = hovered !== null && hovered < ranked.length
    ? hovered
    : (q ? 0 : (selectedRankedIndex >= 0 ? selectedRankedIndex : 0));

  useLayoutEffect(() => {
    if (!open || !ranked.length) { setBox(null); return; }
    const target = rowRefs.current[activeIndex];
    if (target) setBox({top: target.offsetTop, height: target.offsetHeight});
    else setBox(null);
  }, [open, activeIndex, ranked.length, q]);

  useLayoutEffect(() => {
    if (open && listRef.current) listRef.current.scrollTop = 0;
  }, [open, q]);

  useLayoutEffect(() => {
    if (!open || !triggerRef.current) return;
    const place = () => {
      const rect = triggerRef.current?.getBoundingClientRect();
      if (!rect) return;
      const estimatedH = Math.min(220, agents.length * 46 + (agents.length > 5 ? 44 : 10));
      const fitsBelow = rect.bottom + 6 + estimatedH <= window.innerHeight - 12;
      const width = Math.max(rect.width, 250);
      const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
      setPos({
        left,
        width,
        ...(fitsBelow ? {top: rect.bottom + 6} : {bottom: window.innerHeight - rect.top + 6}),
      });
    };
    place();
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  }, [open, agents.length]);

  const navRef = useRef({ranked, activeIndex, selectedRankedIndex, onChange});
  navRef.current = {ranked, activeIndex, selectedRankedIndex, onChange};

  useEffect(() => {
    if (!open) { setHovered(null); setQuery(''); return; }
    const frame = requestAnimationFrame(() => searchRef.current?.focus());
    return () => cancelAnimationFrame(frame);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onPointer = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      const {ranked: list, activeIndex: currentIdx, selectedRankedIndex: selIdx, onChange: commit} = navRef.current;
      if (event.key === 'Escape') { event.preventDefault(); setOpen(false); triggerRef.current?.focus(); }
      else if (event.key === 'ArrowDown' && list.length) {
        event.preventDefault();
        setHovered(prev => {
          const next = ((prev ?? (selIdx >= 0 ? selIdx : -1)) + 1) % list.length;
          rowRefs.current[next]?.scrollIntoView({block: 'nearest'});
          return next;
        });
      } else if (event.key === 'ArrowUp' && list.length) {
        event.preventDefault();
        setHovered(prev => {
          const next = ((prev ?? (selIdx >= 0 ? selIdx : 0)) - 1 + list.length) % list.length;
          rowRefs.current[next]?.scrollIntoView({block: 'nearest'});
          return next;
        });
      } else if (event.key === 'Enter' && list[currentIdx]) {
        event.preventDefault(); commit(list[currentIdx].item.id); setOpen(false); triggerRef.current?.focus();
      }
    };
    document.addEventListener('pointerdown', onPointer);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('pointerdown', onPointer);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  return <div className="model-select agent-select">
    <button ref={triggerRef} type="button" className={'model-select-trigger agent-select-trigger' + (open ? ' is-open' : '')}
      disabled={disabled} aria-label={ariaLabel} aria-haspopup="listbox" aria-expanded={open}
      onClick={() => setOpen(v => !v)}>
      {selected ? <>
        <span className="avatar small room-tile agent-select-avatar" aria-hidden="true" data-accent={accent(selected.id)}>
          <BotIcon icon={selected.icon} name={selected.name}/>
        </span>
        <span className="model-select-label">
          <span className="model-select-name">{selected.name}</span>
          {selected.default && <span className="model-select-default">default</span>}
        </span>
      </> : <>
        <svg className="agent-select-placeholder-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <rect x="4" y="7" width="16" height="12" rx="3"/><path d="M12 3v4"/><circle cx="9.5" cy="13" r="1" fill="currentColor" stroke="none"/><circle cx="14.5" cy="13" r="1" fill="currentColor" stroke="none"/>
        </svg>
        <span className="model-select-placeholder">{placeholder}</span>
      </>}
      <svg className={'model-select-chev' + (open ? ' is-open' : '')} width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="m6 9 6 6 6-6"/>
      </svg>
    </button>
    {open && typeof document !== 'undefined' && createPortal(
      <div ref={menuRef} className="model-select-menu agent-select-menu" role="listbox" aria-label={ariaLabel}
        style={{left: pos.left, width: pos.width, top: pos.top, bottom: pos.bottom}}>
        {agents.length > 5 && <div className="model-picker-search">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>
          </svg>
          <input ref={searchRef} type="search" value={query} aria-label="Search agents" placeholder="Search agents…"
            onChange={e => { setQuery(e.target.value); setHovered(e.target.value.trim() ? 0 : null); }}/>
        </div>}
        <div ref={listRef} className="model-select-list" onMouseLeave={() => setHovered(null)}>
          {box && <div className="model-select-highlight" aria-hidden="true" style={{transform: `translateY(${box.top}px)`, height: box.height}}/>}
          {ranked.map(({item, matched}, idx) => {
            const isCurrent = item.id === value;
            const blurb = item.instructions?.trim().replace(/\s+/g, ' ');
            return <button key={item.id} ref={el => { rowRefs.current[idx] = el; }} type="button" role="option"
              aria-selected={isCurrent} className={'model-select-option' + (isCurrent ? ' is-selected' : '') + (!matched ? ' is-dimmed' : '')}
              onMouseEnter={() => setHovered(idx)}
              onClick={() => { onChange(item.id); setOpen(false); triggerRef.current?.focus(); }}>
              <span className="avatar small room-tile agent-select-avatar" aria-hidden="true" data-accent={accent(item.id)}>
                <BotIcon icon={item.icon} name={item.name}/>
              </span>
              <span className="model-select-option-body">
                <span className="model-select-option-top">
                  <span className="model-select-option-name">{item.name}</span>
                  {item.default && <span className="model-select-default">default</span>}
                </span>
                {blurb && <span className="model-select-option-meta agent-select-option-meta">{blurb}</span>}
              </span>
              <span className={'model-select-check' + (isCurrent ? ' on' : '')} aria-hidden="true">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6 9 17l-5-5"/></svg>
              </span>
            </button>;
          })}
        </div>
      </div>,
      document.body,
    )}
  </div>;
}

function InvitationCard({room, bot, data, csrf, token, onDone, onError}: {room: Room; bot: RoomBot; data: RoomsSnapshot; csrf: string; token: string | null;
    onDone: Done; onError: OnError}) {
  const own = useOwnBots(token), mine = own.list;
  const [chosen, setChosen] = useState('');
  useEffect(() => { if (mine?.length === 1) setChosen(mine[0].id); }, [mine]);
  async function decide(action: 'accept-bot' | 'decline-bot') {
    try {
      const result = await act(data.actions[action], csrf, {room: room.id, invitation: bot.id, ...(action === 'accept-bot' ? {bot: chosen} : {})});
      onDone(result.snapshot, result.notice);
    } catch (exc) { onError(failed(exc)); }
  }
  return <section className="room-invitation" aria-label="Agent invitation">
    <p>{bot.invited_by_me ? 'Which of your agents joins this room?' : <><strong>{bot.invited_by}</strong> asked for one of your agents in this room. Which one joins?</>}</p>
    <div className="desktop-actions">
      {own.failed ? <button type="button" className="quiet" onClick={own.retry}>Your agents could not be loaded. Try again</button>
        : mine === null ? <span className="muted small">Loading your agents…</span>
        : <select value={chosen} onChange={e => setChosen(e.target.value)} aria-label="Which agent"><option value="" disabled>Choose an agent</option>
          {mine.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select>}
      <button type="button" disabled={!chosen} onClick={() => void decide('accept-bot')}>Accept</button>
      <button type="button" className="secondary" onClick={() => void decide('decline-bot')}>Decline</button></div>
    <p className="muted small">Your agent answers only from the room until you give it sources in the panel; a sourced answer waits for your review.</p>
  </section>;
}

function ReviewCard({room, item, token, onDone, sources}: {room: Room; item: Pending; token: string; onDone: (note: string) => void; sources: Source[]}) {
  const [busy, setBusy] = useState(false);
  const [audience, setAudience] = useState(item.audience || []);
  async function decide(decision: 'approve' | 'decline') {
    setBusy(true);
    try {
      const result = await post<{posted: boolean; audience_changed?: boolean; audience?: string[]}>('/chat/api/room_consent', token, {body: {room: room.id, turn: item.turn, decision}});
      if (result.audience_changed && result.audience) { setAudience(result.audience); onDone('The room\'s members changed. Review the answer for the new audience.'); }
      else onDone(result.posted ? 'Posted to the room.' : 'Declined; the room sees only that the agent did not answer.');
    } catch (exc) { onDone((exc as ClientError).signedOut ? (exc as Error).message : 'The decision was not accepted. Try again.'); }
    finally { setBusy(false); }
  }
  const read = (item.read || []).map(family => sources.find(source => source.value === family)?.label || family);
  return <article className="room-review" role="group" aria-label={`Review ${item.bot_name}'s answer`} data-review={item.turn}>
    <header className="room-review-head"><span className="room-review-badge">Needs your review</span>
      <span className="muted small">{read.length ? `${item.bot_name} read your ${read.join(', ')} for this answer.` : `${item.bot_name} may have used your sources for this answer.`} Only you see it until you post it.</span></header>
    <div className="room-review-body"><Answer text={item.answer || ''} unverified={false}/></div>
    {!!item.files?.length && <p className="muted small">Also saves to the room folder: {item.files.join(', ')}</p>}
    <p className="muted small">Posts to: {audience.join(', ')}</p>
    <div className="desktop-actions"><button type="button" disabled={busy} onClick={() => void decide('approve')}>Post to the room</button>
      <button type="button" className="secondary" disabled={busy} onClick={() => void decide('decline')}>Decline</button></div>
  </article>;
}

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const local = (stamp: string) => new Date(stamp).toLocaleString([], {weekday: 'short', dateStyle: undefined, hour: 'numeric', minute: '2-digit'});
function cadence(item: Routine) {
  if (item.calendar) return `${item.calendar.weekdays.map(day => DAYS[day]).join(', ')} ${item.calendar.start_local}–${item.calendar.end_local} ${item.calendar.timezone}`;
  if (!item.every_seconds) return `Once, ${local(item.due)}`;
  const every = item.every_seconds;
  const span = every % 604800 === 0 ? `${every / 604800} week` : every % 86400 === 0 ? `${every / 86400} day`
    : every % 3600 === 0 ? `${every / 3600} hour` : `${Math.round(every / 60)} minute`;
  // An ended routine has no next run.
  return `Every ${span.startsWith('1 ') ? span.slice(2) : span + 's'}` + (item.state === 'ended' ? '' : ` · next ${local(item.due)}`);
}
const REASONS: Record<string, string> = {
  'audience-changed': 'Paused: the room\'s members changed since its owner approved it.',
  'sources-changed': 'Paused: the agent\'s room sources changed since its owner approved it.',
  'bot-removed': 'Ended: the agent left the room.', 'creator-left': 'Ended: the person who set it up is no longer in the room.',
  'room-gone': 'Ended: the room is gone.', declined: 'Ended: its owner declined it.', canceled: 'Ended: canceled.',
  done: 'Ended: it ran its one time.', missed: 'Ended: its last run was skipped.'};
function routineState(item: Routine) {
  if (item.state === 'approval') return `Waiting for ${item.mine ? 'your' : `${item.owner}'s`} approval`;
  if (item.state === 'active') return item.fired_count ? `Active · ran ${item.fired_count} time${item.fired_count === 1 ? '' : 's'}` : 'Active';
  return REASONS[item.reason || ''] || (item.state === 'paused' ? 'Paused' : 'Ended');
}

function RoutineApproval({room, item, token, sources, terms, onDone}: {room: Room; item: Routine; token: string; sources: Source[];
    terms: ReactNode; onDone: (note: string) => void}) {
  const [busy, setBusy] = useState(false);
  async function decide(decision: 'approve' | 'decline') {
    setBusy(true);
    try {
      const result = await post<{state: string; reason?: string}>('/chat/api/room_routine', token, {body: {room: room.id, routine: item.id, decision}});
      onDone(result.state === 'active' ? 'Routine approved; each run posts to the room.'
        : result.reason === 'declined' ? 'Routine declined.' : REASONS[result.reason || ''] || 'The routine changed.');
    } catch (exc) { onDone((exc as ClientError).signedOut ? (exc as Error).message : 'The decision was not accepted. Try again.'); }
    finally { setBusy(false); }
  }
  const read = (item.approve?.sources || []).map(family => sources.find(source => source.value === family)?.label || family);
  return <article className="room-review room-routine-approval" role="group" aria-label={`Approve the routine for ${item.bot_name}`}>
    <header className="room-review-head"><span className="room-review-badge">{item.state === 'paused' ? 'Approve again' : 'Approve a routine'}</span>
      <span className="muted small">{item.creator} set up a routine for your agent {item.bot_name}. Nothing runs until you approve it.</span></header>
    <dl className="room-routine-terms">
      <dt>Instructions</dt><dd className="room-routine-prompt">{item.prompt}</dd>
      <dt>When</dt><dd>{cadence(item)}</dd>
      <dt>Sources</dt><dd>{read.length ? `Your ${read.join(', ')}` : 'None: it answers from the room only'}</dd>
      <dt>Posts to</dt><dd>{(item.approve?.members || []).join(', ')}</dd>
      {terms}</dl>
    {item.state === 'paused' && <p className="small">{REASONS[item.reason || '']}</p>}
    {read.length > 0 && <p className="muted small">Each run posts without asking you again while these people are the members. If anyone joins or leaves, the routine pauses for your approval.</p>}
    <div className="desktop-actions"><button type="button" disabled={busy} onClick={() => void decide('approve')}>Approve</button>
      {item.state === 'approval' && <button type="button" className="secondary" disabled={busy} onClick={() => void decide('decline')}>Decline</button>}</div>
  </article>;
}

// ADR 0133: the routines of a room that are not ended; room_store.py ROUTINES_PER_ROOM.
const ROUTINES_PER_ROOM = 8;

/** Room-Console: the room's routines, as a pane of the room panel. */
function Routines({room, items, token, onDone}: {room: Room; items: Routine[]; token: string; onDone: (note: string) => void}) {
  const [confirm, setConfirm] = useState<string | null>(null);
  async function cancel(item: Routine) {
    try { await post('/chat/api/room_routine', token, {body: {room: room.id, routine: item.id, decision: 'cancel'}}); onDone('Routine canceled.'); }
    catch (exc) { onDone((exc as ClientError).signedOut ? (exc as Error).message : 'The routine was not canceled. Try again.'); }
    finally { setConfirm(null); }
  }
  const live = items.filter(item => item.state !== 'ended');
  return <Pane label="Room routines" title="Routines" icon="routines" meta={`${live.length} of ${ROUTINES_PER_ROOM}`} open={live.length > 0} className="room-routines">
    {items.length ? <ul aria-label="Room routines">{items.map(item => <li key={item.id} className={'room-routine ' + item.state}>
      <p className="room-routine-prompt" title={item.prompt}>{item.prompt}</p>
      <p className="muted small">{item.bot_name} · {cadence(item)} · set up by {item.creator}</p>
      <p className={'small' + (item.state === 'active' ? ' muted' : '')} role="status">{routineState(item)}</p>
      {item.state !== 'ended' && (item.mine || item.created_by_me) && (confirm === item.id
        ? <span className="room-confirm"><span className="small">Cancel this routine?</span>
          <button type="button" className="secondary small-button" onClick={() => void cancel(item)}>Cancel routine</button>
          <button type="button" className="quiet small-button" onClick={() => setConfirm(null)}>Keep</button></span>
        : <button type="button" className="quiet small-button" onClick={() => setConfirm(item.id)}>Cancel…</button>)}
    </li>)}</ul>
      : <p className="muted small">None. Ask an agent here to do something on a schedule, for example “every weekday at 9, post the new filings”.</p>}
  </Pane>;
}

// The member's last composer choice per room, a convenience in this browser only (ADR 0133, 2026-10-11).
const ASK_KEY = 'room-ask:';
// ADR 0178: up to four bots a post asks, each in a turn of its own.
export const ASKED_PER_POST = 4;
/* The bots this member last asked in the room, kept in this browser only. An older
 * page kept one bot id; a list is JSON. */
function rememberedAsks(room: string): string[] {
  try {
    const value = localStorage.getItem(ASK_KEY + room) || '';
    if (!value) return [];
    if (value.startsWith('[')) { const list = JSON.parse(value); return Array.isArray(list) ? list.filter(item => typeof item === 'string') : []; }
    return [value];
  } catch { return []; }
}
function rememberAsks(room: string, bots: string[]) {
  try { if (bots.length) localStorage.setItem(ASK_KEY + room, JSON.stringify(bots)); else localStorage.removeItem(ASK_KEY + room); } catch { /* storage unavailable */ }
}

/* The thread in order, each question followed by its answers and its notices: a
 * bot's answer and a "did not answer" notice name the question they are for. An answer
 * to another agent's post (ADR 0254, 2026-11-12) stays in the thread in its own place,
 * because an agent's answer is itself nested and its replies would not be shown. */
function grouped(posts: Post[]) {
  const asking = new Set(posts.filter(item => item.author_kind !== 'bot' && item.author_kind !== 'notice').map(item => item.id));
  const replies = new Map<string, Post[]>();
  for (const item of posts)
    if ((item.author_kind === 'bot' || item.author_kind === 'notice') && item.reply_to && item.reply_to !== item.id && asking.has(item.reply_to))
      replies.set(item.reply_to, [...(replies.get(item.reply_to) || []), item]);
  const moved = new Set([...replies.values()].flat().map(item => item.id));
  return posts.filter(item => !moved.has(item.id)).map(item => ({post: item, replies: replies.get(item.id) || []}));
}

function RoomView({room, data, csrf, onDone, onError, setStatus, onBots, onThread}: {room: Room; data: RoomsSnapshot; csrf: string;
    onDone: Done; onError: OnError; setStatus: (text: string) => void; onBots: (names: Record<string, string>) => void;
    onThread: (thread: Thread | null, token: string, state: unknown) => void}) {
  const chat = useChatToken(csrf, data.chat);
  const accent = useAccents();
  const token = chat.token || '';
  const [thread, setThread] = useState<Thread | null>(null);
  // An open room file pane follows the live folder.
  useEffect(() => { if (thread?.folder) reportRoomFolder(room.id, thread.folder.files); }, [thread, room.id]);
  const [text, setText] = useState(''), [asks, setAsks] = useState<string[]>([]), [busy, setBusy] = useState(false), [error, setError] = useState('');
  // ADR 0178: "Ask another bot about this" quotes one posted answer to one bot.
  const [quote, setQuote] = useState<Post | null>(null);
  // ADR 0178: a phone shows the chips as an "Ask bots (n)" checklist.
  const [checklist, setChecklist] = useState(false);
  // The answer whose "Ask another bot" menu is open, and whether the chips are the remembered choice.
  const [handoff, setHandoff] = useState<string | null>(null), [remembered, setRemembered] = useState(false);
  // The answer whose facts are open.
  const [more, setMore] = useState<string | null>(null);
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { setThread(null); setText(''); const last = rememberedAsks(room.id); setAsks(last); setRemembered(last.length > 0);
    setQuote(null); setHandoff(null); setMore(null); setError(''); }, [room.id]);
  useEffect(() => {
    if (!data.chat) { setStatus('Chat unavailable'); return; }
    if (!token) { setStatus(chat.failed ? 'Chat access is not available for this sign-in.' : 'Opening…'); return; }
    // A room this view already streamed that now answers "not found"
    // removed this member; that is said at once, not after half a minute of "Opening…".
    let stopped = false, failures = 0, missing = 0, streamed = false;
    const controller = {current: null as AbortController | null};
    (async () => {
      while (!stopped) {
        controller.current = new AbortController();
        try {
          const response = await fetch('/chat/api/room_stream', {method: 'POST', credentials: 'same-origin', signal: controller.current.signal,
            headers: {'Content-Type': 'application/json', 'X-CSRFToken': token, 'X-Client-Version': clientVersion}, body: JSON.stringify({room: room.id})});
          if (response.status === 503) { setStatus('Waiting for a free connection…'); await sleep(3000); continue; }
          if (response.status === 403) { chat.reset(); return; }
          // A room just created or joined reaches the chat service a moment later.
          if (response.status === 404 && streamed) { setThread(null); setStatus('You are no longer in this room.'); return; }
          if (response.status === 404 && room.joined && ++missing <= 20) { setStatus('Opening…'); await sleep(1500); continue; }
          if (!response.ok) { setStatus(response.status === 404 ? 'This room is not available to you.' : 'Unable to open the room.'); return; }
          streamed = true;
          const reader = response.body!.getReader(), decoder = new TextDecoder(); let buffer = '';
          while (!stopped) {
            const {done, value} = await reader.read();
            if (done) break;
            failures = 0;
            buffer += decoder.decode(value, {stream: true});
            let at;
            while ((at = buffer.indexOf('\n\n')) >= 0) {
              const event = buffer.slice(0, at); buffer = buffer.slice(at + 2);
              if (event.startsWith('data: ')) { setThread(JSON.parse(event.slice(6))); setStatus('Live'); }
            }
          }
        } catch (exc) {
          if (stopped || (exc as Error).name === 'AbortError') return;
          setStatus('Connection interrupted. Reconnecting…');
        }
        failures = Math.min(failures + 1, 8);
        await sleep(Math.min(30_000, 1500 * 2 ** (failures - 1)));
      }
    })();
    return () => { stopped = true; controller.current?.abort(); };
  }, [room.id, token, chat.failed, data.chat]);
  useEffect(() => { end.current?.scrollIntoView({block: 'end'}); }, [thread?.posts.length, thread?.pending.length]);
  // The extension's state reads again when an answer arrives or a turn ends.
  const settled = thread ? `${thread.posts.filter(item => item.author_kind !== 'member').length}:${thread.pending.length}` : '';
  const header = roomHeader();
  const state = header?.hook ? header.hook({room: room.id, token, active: !!thread, settled}) ?? null : null;
  useEffect(() => { onThread(thread, token, state); }, [thread, token, state]);
  useEffect(() => { onBots(Object.fromEntries((thread?.room.bots || []).filter(bot => bot.name).map(bot => [bot.id, bot.name!]))); },
    [thread?.room.bots.map(bot => bot.id + (bot.name || '')).join('|')]);
  async function send() {
    const body = text.trim();
    if (!body || busy || !token) return;
    setBusy(true); setError('');
    try {
      const result = await post<Post>('/chat/api/room_post', token, {body: {room: room.id, request: crypto.randomUUID(), text: body,
        ...(targets.length ? {asks: targets} : {}), ...(quote && targets.length ? {quote: quote.id} : {})}});
      setText(''); setQuote(null);
      setThread(current => current && !current.posts.some(item => item.id === result.id) ? {...current, posts: [...current.posts, result]} : current);
    } catch (exc) {
      setError((exc as ClientError).signedOut ? (exc as Error).message : (exc as ClientError).status === 404 && targets.length
        ? (targets.length > 1 ? 'Those agents cannot be asked right now; one may have reached its limit for today.'
          : 'That agent cannot be asked right now; it may have reached its limit for today.') : 'The post was not accepted. Try again.');
    } finally { setBusy(false); }
  }
  const invitations = room.bots.filter(bot => bot.mine && bot.state === 'invited' && !bot.invited_by_me);
  const bots = thread?.room.bots || [];
  // A remembered bot that has left the room is not asked; the post goes to the room.
  const limit = quote ? 1 : ASKED_PER_POST;
  const targets = asks.filter(id => bots.some(bot => bot.id === id)).slice(0, limit);
  const setChosen = (next: string[]) => { setAsks(next); setRemembered(false); rememberAsks(room.id, next); };
  const choose = (value: string) => setChosen(value ? [value] : []);
  const toggle = (value: string) => setChosen(targets.includes(value) ? targets.filter(id => id !== value)
    : quote ? [value] : targets.length < ASKED_PER_POST ? [...targets, value] : targets);
  // `@` only selects a bot chip: the name typed after it picks from the room's bots.
  const mention = /(^|\s)@([^\s@]*)$/.exec(text);
  const matches = mention ? bots.filter(bot => (bot.name || bot.owner_name).toLowerCase().startsWith(mention[2].toLowerCase())).slice(0, 6) : [];
  const pick = (bot: ThreadBot) => { if (!targets.includes(bot.id)) toggle(bot.id); setText(text.slice(0, mention!.index + mention![1].length)); };
  const chip = (bot: ThreadBot) => owned(bot) ? (bot.name ? `${bot.name} (yours)` : 'Your agent')
    : bot.name ? `${bot.name} (${bot.owner_name}'s)` : `${bot.owner_name}'s agent`;
  const ownerOf = (post: Post) => bots.find(bot => bot.id === post.author)?.owner_name;
  // The thread names members by subject and the snapshot by handle; their shared name says which is the
  // viewer, and only when no other member has it. It labels the viewer's own posts "you"; it grants nothing.
  const viewerName = room.members.find(person => person.handle === data.viewer)?.name;
  const named = (thread?.room.members || []).filter(person => person.name === viewerName);
  const me = named.length === 1 ? named[0].subject : null;
  // The viewer's own bot reads "(yours)", not their own name with an apostrophe (GUI sweep).
  const owned = (bot: ThreadBot) => room.bots.some(item => item.id === bot.id && item.mine);
  const label = (bot: ThreadBot) => owned(bot) ? (bot.name ? `Ask ${bot.name} (yours)` : 'Ask your agent')
    : bot.name ? `Ask ${bot.name} (${bot.owner_name}'s)` : `Ask ${bot.owner_name}'s agent`;
  // A plain post that reads as a question gets no answer, so say so before it is sent.
  const unanswered = !targets.length && bots.length > 0 && text.trim().endsWith('?');
  const pendingFor = (post: string) => (thread?.pending || []).filter(item => item.post === post);
  /* An answer reads as a message from a recognisable agent: its tile, name, whose agent and time, then the
   * text. One line keeps what it read in view; the owner, model, state and run facts of an internal change open from that line. */
  const sourceNames = (families: string[]) => families.map(family => data.sources.find(source => source.value === family)?.label || family).join(', ');
  const ownerName = (bot: ThreadBot) => owned(bot) ? 'you' : bot.owner_name;
  const reachOf = (bot: ThreadBot) => room.bots.find(item => item.id === bot.id)?.profile || [];
  const tile = (bot: ThreadBot | undefined, name: string) => <span className="avatar small room-tile" aria-hidden="true"
    data-accent={bot ? accent(bot.bot) : undefined}><BotIcon icon={bot?.icon} name={name}/></span>;
  /* An internal issue, second pass (owner, 2026-11-05): an answer shows nothing for the usual case, a room-only answer to the
   * viewer's own question. A marker names the sources of a sourced answer, and the owner of another member's agent. */
  const whose = (bot?: ThreadBot) => !bot ? "A former member's agent" : owned(bot) ? '' : `${bot.owner_name}'s agent`;
  const sourced = (text: string) => <span className="room-reach sourced" title="This answer could use sources beyond the room"><span aria-hidden="true">◆</span> {text}</span>;
  const focusText = () => document.getElementById('room-text')?.focus();
  // Ask again puts the question back in the composer for that bot alone; the member still sends it.
  const askAgain = (bot: ThreadBot, question: Post) => { setQuote(null); setChosen([bot.id]); setText(question.text); setHandoff(null); focusText(); };
  const pendingNote = (item: Pending) => {
    if (item.state === 'consent' && item.answer !== undefined)
      return <ReviewCard key={item.turn} room={room} item={item} token={token} onDone={setStatus} sources={data.sources}/>;
    // A pending turn names its bot only by name; the facts show when that name is the room's only bot with it.
    const named = bots.filter(bot => bot.name === item.bot_name), bot = named.length === 1 ? named[0] : undefined;
    const review = item.state === 'consent', reach = bot ? reachOf(bot) : [];
    return <article key={item.turn} className={'room-card pending ' + (review ? 'review' : 'running')} data-accent={bot ? accent(bot.bot) : undefined}>
      <p className="room-author">{tile(bot, item.bot_name)}<strong>{item.bot_name}</strong>{bot && whose(bot) && <span className="bot-tag">{whose(bot)}</span>}
        <span className="room-notice room-state small" role="status"><span className="room-card-dot" aria-hidden="true"></span>{review ? 'awaits its owner\'s review'
          : <>answering…<span className="room-caret" aria-hidden="true"></span></>}</span>
        {reach.length > 0 && sourced(`may use ${sourceNames(reach)}`)}</p>
      {review && bot && <p className="muted small">The answer used {owned(bot) ? 'your' : `${bot.owner_name}'s`} sources. Only {owned(bot) ? 'you see' : `${bot.owner_name} sees`} the text until it is posted to the room.</p>}
    </article>;
  };
  const card = (item: Post, question: Post) => {
    const bot = bots.find(other => other.id === item.author);
    const answer = {turn: item.turn, asker: question.author_kind === 'member' ? (question.author === me ? 'you' : question.author_name) : null};
    const model = roomPart('model', state, answer);
    const others = bots.filter(other => other.id !== item.author);
    return <article key={item.id} className={'chat-turn room-post bot room-card posted' + (item.created > Date.now() / 1000 - 8 ? ' fresh' : '')} data-accent={bot ? accent(bot.bot) : undefined}
      aria-label={saidLabel(item.author_name, item.created)}>
      <p className="room-author">{tile(bot, item.author_name)}<strong>{item.author_name}</strong>{whose(bot) && <span className="bot-tag">{whose(bot)}</span>}{stamped(item.created)}
        {!!item.sources?.length && sourced(`${sourceNames(item.sources)}, reviewed`)}
        {roomPart('mark', state, answer)}
        <span className="room-card-tools">
          {bot && question.author_kind === 'member' && <button type="button" className="quiet room-again" aria-label="Ask again"
            title={`Ask again: puts the question back in the composer for ${bot.name || 'this agent'}`} onClick={() => askAgain(bot, question)}><span aria-hidden="true">↻</span></button>}
          <button type="button" className="quiet room-more" aria-label="Details" title="Details" aria-expanded={more === item.id} aria-controls={'room-more-' + item.id}
            onClick={() => { setMore(more === item.id ? null : item.id); setHandoff(null); }}><span aria-hidden="true">⋯</span></button></span></p>
      {quoteOf(item)}
      <Answer text={item.text} unverified={false}/>
      {!!item.files?.length && <FileChips post={item} room={room.id} token={token} folder={thread?.folder?.files} skills={roomSkills(room, data.sources)}/>}
      {more === item.id && <div id={'room-more-' + item.id} className="room-card-more">
        <dl className="room-card-facts small num">{([['Owner', bot ? ownerName(bot) : 'a former member'],
          ...(model || bot?.model ? [['Model', model || bot!.model!]] : []),
          ['Sources', item.sources?.length ? sourceNames(item.sources) : 'This room only'],
          // A posted answer that read sources passed its owner's review; one that read none posted at once.
          ['Posted', `${when(item.created)}, ${item.sources?.length ? 'after review' : 'at once'}`]] as [string, ReactNode][]).map(([term, value]) =>
          <div key={term}><dt className="muted">{term}</dt><dd>{value}</dd></div>)}{roomPart('facts', state, answer)}</dl>
        {others.length > 0 && <button type="button" className="quiet small-button room-handoff" aria-haspopup="menu" aria-expanded={handoff === item.id}
          aria-controls={'room-handoff-' + item.id} onClick={() => setHandoff(handoff === item.id ? null : item.id)}>Ask another agent about this <span aria-hidden="true">▾</span></button>}</div>}
      {/* ADR 0178: a hand-off quotes this posted answer to one bot that the member chooses. */}
      {handoff === item.id && <div id={'room-handoff-' + item.id} className="room-handoff-menu" role="menu" aria-label={`Ask another agent about ${item.author_name}'s answer`}>
        {others.map(other => { const reach = reachOf(other);
          return <button key={other.id} type="button" role="menuitem" className="room-handoff-option"
            onClick={() => { setQuote(item); setChosen([other.id]); setHandoff(null); focusText(); }}>
            <span><strong>{other.name || 'Agent'}</strong> · {ownerName(other)} · {reach.length ? `may read ${sourceNames(reach)}` : 'room only'}</span>
            <span className="muted small">{reach.length ? `a sourced answer waits for ${owned(other) ? 'your' : `${other.owner_name}'s`} review` : 'posts at once'}</span></button>; })}
        <p className="muted small">{slotText('rooms.handoff-help', 'The agent gets this answer as quoted text. An agent never asks another agent.')}</p></div>}
    </article>;
  };
  // A post that arrived in the last few seconds flashes once when it is drawn.
  // Room-Console: a post in the thread has its time and author in a left column; an answer
  // inside a question's group keeps them on its own line.
  const stamped = (created: number) => <time className="muted small num" dateTime={new Date(created * 1000).toISOString()}
    title={stamp(created * 1000)}>{when(created)}</time>;
  const quoteOf = (item: Post) => item.quoted && (quoted => quoted && <blockquote className="room-quote small">
    <span className="muted">{quoted.author_name}:</span> {quoted.text.length > 280 ? quoted.text.slice(0, 280) + '…' : quoted.text}</blockquote>)(
    thread?.posts.find(other => other.id === item.quoted));
  // The owner (2026-10-23): a person's post is tinted with an accent bar and names its writer, "You" for the
  // viewer's own; each post is an article named by its writer and time.
  const writer = (item: Post) => item.author_kind === 'routine' ? 'Routine'
    : item.author_kind === 'member' && item.author === me ? YOU : item.author_name;
  const article = (item: Post, column = false) => <article key={item.id} className={'chat-turn room-post ' + item.author_kind + (column ? ' columned' : '')
      + (item.author_kind === 'member' ? ' said-person' : '') + (item.created > Date.now() / 1000 - 8 ? ' fresh' : '')}
      aria-label={saidLabel(writer(item), item.created)}>
    {column && <p className="room-when">{stamped(item.created)}<span className="room-who said-who">{writer(item)}</span></p>}
    <div className="room-post-body">
    {(!column || item.author_kind !== 'member' || item.shared_from) && <p className="room-author">
      {(!column || item.author_kind !== 'member') && <strong>{item.author_name}</strong>}
      {item.author_kind === 'bot' && <span className="bot-tag">{(owner => owner ? `${owner}'s agent` : 'Agent')(ownerOf(item))}</span>}
      {item.author_kind === 'routine' && <span className="bot-tag">Routine</span>}
      {item.shared_from && <span className="bot-tag shared">Shared from {item.shared_from}{item.shared_routine
        ? <> · <span className="room-shared-routine">{item.shared_routine}</span></> : null}</span>}
      {!column && stamped(item.created)}</p>}
    {quoteOf(item)}
    <Answer text={item.text} unverified={false}/>
    {item.author_kind === 'bot' && (meta => !!(meta || item.sources?.length) && <p className="room-answer-meta muted small num">
      {meta}
      {meta && item.sources?.length ? ' · ' : ''}
      {item.sources?.length ? `Read ${item.sources.map(family => data.sources.find(source => source.value === family)?.label || family).join(', ')}` : ''}</p>)(
      roomPart('meta', state, {turn: item.turn, asker: null}))}
    {!!item.files?.length && <FileChips post={item} room={room.id} token={token} folder={thread?.folder?.files} skills={roomSkills(room, data.sources)}/>}
    {item.author_kind === 'bot' && bots.length > 1 && <button type="button" className="quiet small-button room-handoff"
      onClick={() => { setQuote(item); setChosen([]); document.getElementById('room-text')?.focus(); }}>Ask another agent about this</button>}
    </div>
  </article>;
  // A divider names the day when the thread moves to another day; today's posts need none.
  let day = dayLabel(Date.now());
  const divider = (created: number) => { const next = dayLabel(created * 1000); if (next === day) return null;
    day = next; return <p key={'day-' + created} className="room-day muted small" role="separator">{next}</p>; };
  const solo = room.members.length <= 1 && room.bots.length === 0;
  return <>
    <section id="room-history" className="thread room-thread" aria-label={`Room ${room.name}`}>
      {solo && !thread?.posts.length && !thread?.pending.length ? <div className="room-empty room-solo-empty">
        <h3>This room is empty</h3>
        <button type="button" className="secondary" onClick={() => assistantPanel({show: true})}>Add agents or people</button>
      </div> : thread && !thread.posts.length && !thread.pending.length && <div className="room-empty"><Intro/>
        {!bots.length && <p className="muted small">No agents here yet. Invite one from the room panel to ask it questions.</p>}</div>}
      {thread && grouped(thread.posts).map(({post: item, replies}) => { const answered = replies.filter(reply => reply.author_kind === 'bot');
        const notices = replies.filter(reply => reply.author_kind === 'notice');
        const asked = answered.length + pendingFor(item.id).length + notices.length;
        // Another member who asked the question, and the extension's part of the line of its answers.
        const asker = item.author_kind === 'member' && item.author !== me ? item.author_name : null, line = roomPart('asked', state, {asker});
        return [divider(item.created), item.author_kind === 'notice'
        ? <p key={item.id} className="room-notice muted small">{item.text}</p>
        : <div key={item.id} className="room-exchange">{article(item, true)}
          {/* ADR 0178: each bot asked answers in a column of its own, beside the others. */}
          {asked > notices.length && <div className="room-answer-row">
            <div className="room-answers" role="group" aria-label={`Answers to ${item.author_name}`}>
              {answered.map(reply => card(reply, item))}
              {pendingFor(item.id).map(pendingNote)}
              {/* The line shows only what is not usual: an extension's note of a question that another member asked, or
                * answers that are still arriving. */}
              {(asker && line || answered.length < asked && asked > 1) && <p className="room-answers-head muted small num">{line}
                {answered.length < asked && asked > 1 && <span>{answered.length} of {asked} answered</span>}</p>}</div></div>}
          {notices.map(reply => <p key={reply.id} className="room-notice muted small">{reply.text}</p>)}</div>]; })}
      {thread?.pending.filter(item => !thread.posts.some(post => post.id === item.post)).map(pendingNote)}
      {/* Cards that need the member are at the end of the conversation, where they are seen. */}
      {thread?.routines?.filter(item => item.mine && (item.state === 'approval' || item.state === 'paused'))
        .map(item => <RoutineApproval key={item.id} room={room} item={item} token={token} sources={data.sources}
          terms={roomPart('routine', state, {creator: item.creator})} onDone={setStatus}/>)}
      {invitations.map(bot => <InvitationCard key={bot.id} room={room} bot={bot} data={data} csrf={csrf} token={chat.token} onDone={onDone} onError={onError}/>)}
      <div ref={end}/>
    </section>
    {/* A press on a control keeps the text box's focus, so a phone keeps its keyboard and the bottom tabs stay hidden. */}
    <form id="room-composer" className={'composer room-composer' + (targets.length ? ' asking' : '')} onSubmit={e => { e.preventDefault(); void send(); }}
      onMouseDown={e => { if (document.activeElement?.id === 'room-text' && (e.target as Element).closest('button, .room-ask-option')) e.preventDefault(); }}>
      {quote && <div className="room-quote-draft small" role="status"><span>Asking about {quote.author_name}'s answer: choose one agent.</span>
        <button type="button" className="quiet small-button" onClick={() => setQuote(null)}>Remove</button></div>}
      {bots.length > 0 && <div className="room-chips" role="group" aria-label="Ask agents">
        <span className="cap room-ask-cap" aria-hidden="true">Ask</span>
        {/* Bots often share a name, such as "Assistant"; the owner tells them apart. */}
        {bots.map(bot => { const on = targets.includes(bot.id), full = !on && targets.length >= limit && !quote;
          return <button key={bot.id} type="button" className={'room-chip' + (on ? ' on' : '')} aria-pressed={on} disabled={full}
            title={full ? `Up to ${ASKED_PER_POST} agents; remove one first` : undefined} onClick={() => toggle(bot.id)}>{tile(bot, bot.name || bot.owner_name)}{chip(bot)}</button>; })}
        <button type="button" className="secondary room-ask-toggle" aria-expanded={checklist} aria-controls="room-ask-list"
          onClick={() => setChecklist(!checklist)}>Ask agents ({targets.length})</button>
        <span className="muted small num room-chip-count">{targets.length ? `${slotText('rooms.chips-answer', '{count} of {limit} agents · each answers separately').replace('{count}', String(targets.length))
          .replace('{limit}', String(limit))}${remembered ? ' · your last choice' : ''}`
          : 'Post to the room'}</span></div>}
      {bots.length > 0 && checklist && <fieldset id="room-ask-list" className="room-ask-list">
        <legend>Ask agents · up to {limit}</legend>
        {bots.map(bot => { const on = targets.includes(bot.id), full = !on && targets.length >= limit && !quote;
          return <label key={bot.id} className={'check room-ask-option' + (full ? ' full' : '')}>
            <input type="checkbox" checked={on} disabled={full} onChange={() => toggle(bot.id)}/> {chip(bot)}</label>; })}
        {targets.length >= limit && !quote && <p className="muted small room-ask-reason" role="status">Up to {ASKED_PER_POST} agents a post. Clear one to choose another.</p>}
        <button type="button" className="secondary room-ask-done" onClick={() => setChecklist(false)}>Done</button>
      </fieldset>}
      {matches.length > 0 && <ul className="room-mentions" role="listbox" aria-label="Agents">{matches.map(bot =>
        <li key={bot.id} role="option" aria-selected={false}><button type="button" className="quiet" onClick={() => pick(bot)}>{chip(bot)}</button></li>)}</ul>}
      <label htmlFor="room-text" className="visually-hidden">Message to {room.name}</label>
      <textarea id="room-text" rows={1} maxLength={8000} value={text} onChange={e => setText(e.target.value)}
        placeholder={targets.length > 1 ? `Ask ${targets.length} agents…` : targets.length ? 'Ask the agent…' : bots.length ? `Message ${room.name} · type @ to pick agents by name` : `Message ${room.name}`}
        disabled={!token} onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send(); } }}/>
      {(Composer => Composer && <Composer state={state} targets={targets}/>)(headerParts().Composer)}
      <button type="submit" disabled={busy || !text.trim() || !token || (!!quote && !targets.length)}>{targets.length || quote ? `Send · ask ${Math.max(targets.length, 1)}` : 'Post'}</button>
      {unanswered && <p className="room-ask-hint small" role="status">This posts to the room only; no agent will answer it.
        {bots.length === 1
          ? <button type="button" className="quiet small-button" onClick={() => choose(bots[0].id)}>{label(bots[0])} instead</button>
          : <> Choose the agents to ask above.</>}</p>}
      {error && <p className="error" role="alert">{error}</p>}
    </form>
  </>;
}

/* ---------- right panel ---------- */
type Shared = {thread: Thread | null; token: string; state: unknown};

/* A section of the room panel. The conversation comes first, so a section with nothing in it starts folded;
 * its heading keeps the count. React sets `open` only when the value changes, so a member's own fold stays. */
function Pane({label, title, icon, meta, open, className = '', children}: {label: string; title: string; icon: PaneIconName | PaneIconDrawn; meta?: ReactNode; open: boolean; className?: string; children: ReactNode}) {
  return <section className={'room-panel-section room-pane ' + className} aria-label={label} data-tone={paneIcon(icon).tone}>
    <details className="room-pane-fold" open={open}>
      <summary><h4 className="room-pane-head"><PaneIcon name={icon}/>{title} {meta && <span className="room-pane-meta muted num">{meta}</span>}</h4></summary>
      {children}</details>
  </section>;
}



type Run = (action: keyof RoomsSnapshot['actions'], fields: Record<string, string | string[]>) => Promise<boolean>;
const initials = (name: string) => (name.replace(/@.*/, '').split(/[\s._-]+/).filter(Boolean).slice(0, 2).map(part => part[0]).join('') || '?').toUpperCase();

function Panel({room, data, csrf, names, shared, onDone, onError, onLeft, onStatus}: {room: Room; data: RoomsSnapshot; csrf: string; names: Record<string, string>;
    shared: Shared; onDone: Done; onError: OnError; onLeft: () => void; onStatus: (text: string) => void}) {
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
        <button type="button" className="secondary small-button" onClick={() => document.querySelector<HTMLElement>(`[data-review="${item.turn}"]`)?.scrollIntoView({block: 'center'})}>Read text</button></li>)}</ul>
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
function RoomFacts({room, thread}: {room: Room; thread: Thread | null}) {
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

/* ---------- the shell: portals into the rail, the main column and the panel ---------- */

type Targets = {rail: HTMLElement; main: HTMLElement; panel: HTMLElement};
const BOT_MAIN = ['bots', 'chat-composer'];
const BOT_PANEL = ['panel-view-switch', 'chat-bot-edit', 'chat-schedules', 'chat-bot-skills', 'computer'];

function RoomShell({initial, csrf, targets}: {initial: RoomsSnapshot; csrf: string; targets: Targets}) {
  const [data, setData] = useState(initial);
  const [names, setNames] = useState<Record<string, string>>({});
  const [shared, setShared] = useState<Shared>({thread: null, token: '', state: null});
  const onThread = useCallback((thread: Thread | null, token: string, state: unknown) => setShared({thread, token, state}), []);
  // A room in the route reopens on reload; the route follows the open room
  // without a history entry (GUI sweep).
  const [open, setOpen] = useState<Open>(() => {
    const linked = parseRoute(location.hash).room;
    return linked && initial.rooms.some(item => item.id === linked && item.joined) ? {kind: 'room', id: linked} : null;
  });
  useEffect(() => {
    const next = formatRoute({...parseRoute(location.hash), room: open?.kind === 'room' ? open.id : null});
    if (next !== location.hash.replace(/^#/, '')) history.replaceState(null, '', next ? '#' + next : location.pathname + location.search);
  }, [open]);
  const [notice, setNotice] = useState('');
  // The room's facts sit in the chat header, after its name; on a phone, under it.
  const head = document.querySelector<HTMLElement>('#overview .chat-head-sub');
  const [problem, setProblem] = useState<{text: string} | null>(null);
  const room = open?.kind === 'room' ? data.rooms.find(item => item.id === open.id && item.joined) || null : null;
  const refresh = useCallback(async () => {
    try {
      const response = await fetch(SNAPSHOT_URL, {credentials: 'same-origin', headers: {'Accept': 'application/json'}});
      if (response.ok) setData(await response.json());
    } catch { /* the next poll tries again */ }
  }, []);
  // A minute keeps an idle page cheap; a rooms notice reads at once and the
  // timer becomes a safety net (ADR 0225).
  useEffect(() => {
    const poller = poll(refresh, {intervalMs: accountInterval(60_000), firstMs: 60_000, wakeOnShow: false, wakeOnFocus: false});
    const off = onAccountChange('rooms', () => poller.wake());
    return () => { poller.stop(); off(); };
  }, [refresh]);
  // Opening a room swaps the main column and the panel; a bot click swaps them back.
  const shownFor = useRef('');
  useEffect(() => {
    const showing = open !== null;
    if (!showing) { shownFor.current = ''; return; }
    for (const id of BOT_MAIN) { const element = document.getElementById(id); if (element) element.hidden = true; }
    targets.main.hidden = false;
    const line = document.getElementById('chat-bot-line'), status = document.getElementById('chat-status');
    if (line) { line.textContent = open.kind === 'room' ? (room?.name || 'Room') : open.kind === 'new' ? 'New room' : 'Rooms'; line.hidden = false; }
    const avatar = document.getElementById('chat-bot-avatar'), link = document.getElementById('conversation-link');
    // The avatar's icon is the bots list's React portal: the room only covers
    // it. Replacing its content and pasting a copy back stranded the portal,
    // so the header kept the room's previous bot (2026-10-11).
    const saved = avatar ? {style: avatar.getAttribute('style')} : null, linkHidden = link?.hidden;
    if (avatar) { avatar.classList.add('room-avatar'); avatar.setAttribute('style', '--hue:var(--avatar-neutral)'); }
    if (link) link.hidden = true;
    if (status && open.kind !== 'room') status.textContent = '';
    const roomPanel = open.kind === 'room' && room !== null;
    for (const id of BOT_PANEL) { const element = document.getElementById(id); if (element) element.hidden = roomPanel ? true : element.hidden; }
    targets.panel.hidden = !roomPanel;
    shownFor.current = roomPanel ? room!.id : '';
    document.body.classList.add('room-open');
    return () => {
      if (avatar && saved) { avatar.classList.remove('room-avatar'); if (saved.style === null) avatar.removeAttribute('style'); else avatar.setAttribute('style', saved.style); }
      if (link && linkHidden !== undefined) link.hidden = linkHidden;
      for (const id of BOT_MAIN) { const element = document.getElementById(id); if (element) element.hidden = false; }
      const computer = document.getElementById('computer'), view = document.getElementById('panel-view-switch');
      if (computer) computer.hidden = false;
      if (view) view.hidden = false;
      // The panel's own view switch decides which bot section shows.
      for (const id of ['chat-bot-edit', 'chat-schedules', 'chat-bot-skills']) {
        const element = document.getElementById(id), button = document.querySelector<HTMLButtonElement>(`#panel-view-switch [aria-controls="${id}"]`);
        if (element) element.hidden = button ? button.getAttribute('aria-pressed') !== 'true' : false;
      }
      targets.main.hidden = true; targets.panel.hidden = true;
      document.body.classList.remove('room-open');
    };
  }, [open, room, targets]);
  // Closing the room hands the header back: the chat controller redraws its
  // conversation's bot, which the room's name had replaced (2026-10-11).
  const wasOpen = useRef(false);
  useEffect(() => {
    if (open === null && wasOpen.current) window.dispatchEvent(new CustomEvent('platform-room-closed'));
    wasOpen.current = open !== null;
  }, [open]);
  useEffect(() => {
    // A bot chosen in the rail, or a new bot, closes the room; the controller then draws its own view.
    // A view of an extension that a click opens closes the room too (VIEW_OPENED).
    const close = (event: Event) => { if ((event.target as Element).closest('#bot-list button, #new-bot, #admin-assistant-entry')) setOpen(null); };
    const opened = () => flushSync(() => setOpen(null));
    document.addEventListener('click', close, true);
    window.addEventListener(VIEW_OPENED, opened);
    return () => { document.removeEventListener('click', close, true); window.removeEventListener(VIEW_OPENED, opened); };
  }, []);
  // A review can name a joined room even when the rail search hides its button.
  useEffect(() => {
    const navigate = (event: Event) => {
      const room = (event as CustomEvent<{room?: unknown}>).detail?.room;
      if (typeof room !== 'string' || !data.rooms.some(item => item.id === room && item.joined)) return;
      setNotice(''); setProblem(null); setOpen({kind: 'room', id: room});
    };
    window.addEventListener('platform:open-room', navigate);
    return () => window.removeEventListener('platform:open-room', navigate);
  }, [data.rooms]);
  const setStatus = (text: string) => { const status = document.getElementById('chat-status'); if (status && open?.kind === 'room') status.textContent = text; };
  const done: Done = (snapshot, text, target) => { setData(snapshot); setNotice(text); setProblem(null); if (target) setOpen({kind: 'room', id: target.id}); };
  // A refusal stays on screen, outside the scrolled thread, until dismissed or replaced.
  const fail = (text: string) => setProblem({text});
  useEffect(() => { if (!notice) return; const timer = setTimeout(() => setNotice(''), 8000); return () => clearTimeout(timer); }, [notice]);
  return <>
    {createPortal(<Rail data={data} open={open} onOpen={next => { setNotice(''); setProblem(null); setOpen(next); }}/>, targets.rail)}
    {problem && createPortal(<div className="room-problem" role="alert">
      <span>{problem.text}</span>
      <button type="button" className="ghost small" aria-label="Dismiss" onClick={() => setProblem(null)}>×</button>
    </div>, document.body)}
    {createPortal(<>
      {notice && <p className="muted small room-notice-bar" role="status">{notice}</p>}
      {open?.kind === 'new' && <NewRoom data={data} csrf={csrf} onDone={done} onError={fail}/>}
      {open?.kind === 'browse' && <Browse data={data} csrf={csrf} onDone={done} onError={fail}/>}
      {room && <RoomView room={room} data={data} csrf={csrf} onDone={done} onError={fail} setStatus={setStatus} onBots={setNames} onThread={onThread}/>}
      {open?.kind === 'room' && !room && <p className="muted">This room is no longer available to you.</p>}
    </>, targets.main)}
    {room && head && createPortal(<RoomFacts room={room} thread={shared.thread?.room.id === room.id ? shared.thread : null}/>, head)}
    {createPortal(room ? <Panel room={room} data={data} csrf={csrf} names={names} shared={shared.thread?.room.id === room.id ? shared : {thread: null, token: shared.token, state: null}}
      onDone={done} onError={fail} onLeft={() => setOpen(null)} onStatus={setStatus}/> : null, targets.panel)}
  </>;
}

/* A room's icon is its initials (the first letters of its first two words), so a folded strip tells rooms apart. */
export const roomInitials = (name: string) => ((name.match(/[\p{L}\p{N}]+/gu) || ['#']).slice(0, 2).map(word => [...word][0]).join('') || '#').toUpperCase();

export function mountRoomShell(targets: Targets, snapshot: RoomsSnapshot, csrf: string) {
  const host = document.createElement('div');
  host.hidden = true;
  document.body.appendChild(host);
  const root = createRoot(host);
  root.render(<RoomShell initial={snapshot} csrf={csrf} targets={targets}/>);
  return {clear() { root.render(null); host.remove(); }};
}
