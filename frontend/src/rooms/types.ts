/* Shared types, constants, slot accessors, and pure formatting/grouping helpers for rooms. */
import type {ReactNode} from 'react';
import type {Accent} from '../bot-accents';
// docs/editions.md: an extension may add its parts to the room (`room.header`) and text (`text`).
import type {RoutineCheck} from '../routine-types';
import {useSlot} from '../slots';
import {timeOfDay} from '../time';
import type {Pane} from './pane';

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

export const roomHeader = () => useSlot('room.header')[0];
export const headerParts = () => (roomHeader()?.data ?? {}) as RoomHeader;
/** What the extension shows at a place of the room, or null. */
export const roomPart = (place: RoomPlace, state: unknown, item: RoomItem): ReactNode => headerParts().render?.(place, state, item) ?? null;

export type Person = {handle: string; name: string; removable?: boolean};
export type RoomBot = {id: string; owner_name: string; invited_by: string; invited_by_me?: boolean; state: 'invited' | 'accepted'; bot: string; mine: boolean;
  profile: string[]; profile_version: number};
/* ADR 0292 amendment 2026-11-17: a skill source names its file prefix and its read-only views. */
export type View = {file: string; title: string};
export type Source = {value: string; label: string; files?: string; views?: View[]};
export type Room = {id: string; name: string; visibility: 'company' | 'invitation'; created_by: string; joined: boolean;
  members: Person[]; bots: RoomBot[]; instructions: string; instructions_version: number; can_edit_instructions: boolean;
  is_creator: boolean; members_edit_instructions: boolean; can_delete?: boolean; changed_at?: number};
export type RoomsSnapshot = {rooms: Room[]; colleagues: Person[]; viewer: string; chat: boolean; sources: Source[];
  visibilities: {value: string; label: string}[];
  actions: Record<'create' | 'join' | 'leave' | 'delete' | 'remove-member' | 'add-member' | 'invite-bot' | 'accept-bot' | 'decline-bot' | 'remove-bot' | 'instructions' | 'bot-profile', string>};
export type Post = {id: string; sequence: number; author_kind: 'member' | 'bot' | 'notice' | 'routine'; author: string; author_name: string; text: string; created: number;
  shared_from?: string; shared_routine?: string; files?: string[]; reply_to?: string; turn?: string; quoted?: string; sources?: string[]};
/* The room folder and each owner's notes for their bot (ADR 0133, 2026-10-10): both visible to every member. */
export type FolderFile = {name: string; type: string; size: number; author_kind: 'bot' | 'context'; author: string; author_name: string; updated: number};
export type Folder = {files: FolderFile[]; bytes: number; limit: number; file_limit: number};
export type Context = {notes: string; version: number};
/* A room routine (ADR 0133, 2026-10-10): set up by asking a bot here, run on
 * its schedule as that bot, posting to the room once the bot's owner approves. */
export type Routine = {id: string; bot_name: string; prompt: string; creator: string; owner: string; due: string; every_seconds: number | null;
  until: string | null; timezone: string | null; calendar?: {weekdays: number[]; start_local: string; end_local: string; timezone: string};
  state: 'approval' | 'active' | 'paused' | 'ended'; reason: string | null; fired_count: number; mine: boolean; created_by_me: boolean;
  approve?: {sources: string[]; members: string[]}; check?: RoutineCheck};
export type ThreadBot = {id: string; owner: string; bot: string; owner_name: string; name?: string; model?: string | null; icon?: string;
  turns_used?: number; turns_limit?: number};
export type Pending = {turn: string; bot_name: string; post: string; state: string; answer?: string; audience?: string[]; read?: string[];
  files?: string[]};
export type Thread = {room: {id: string; name: string; members: {subject: string; name: string}[]; bots: ThreadBot[]}; posts: Post[]; pending: Pending[];
  routines?: Routine[]; folder?: Folder; contexts?: Record<string, Context>};
export type Open = {kind: 'room'; id: string} | {kind: 'browse'} | null;
export type Done = (snapshot: RoomsSnapshot, notice: string, room?: Room) => void;
/** A refused change: the server's words, and the sign-in link when it asks for one. */
export type OnError = (text: string) => void;
export type OwnBot = {id: string; name: string; icon?: string; default?: boolean; instructions?: string; shared?: boolean};
export type Shared = {thread: Thread | null; token: string; state: unknown};
export type Run = (action: keyof RoomsSnapshot['actions'], fields: Record<string, string | string[]>) => Promise<boolean>;
export type Targets = {rail: HTMLElement; main: HTMLElement; panel: HTMLElement};

export const SNAPSHOT_URL = '/company/rooms/snapshot';
// ADR 0133: the routines of a room that are not ended; room_store.py ROUTINES_PER_ROOM.
export const ROUTINES_PER_ROOM = 8;
// The member's last composer choice per room, a convenience in this browser only (ADR 0133, 2026-10-11).
const ASK_KEY = 'room-ask:';
// ADR 0178: up to four bots a post asks, each in a turn of its own.
export const ASKED_PER_POST = 4;
export const BOT_MAIN = ['bots', 'chat-composer'];
export const BOT_PANEL = ['panel-view-switch', 'computer'];

export const failed = (exc: unknown) => (exc as Error).message;

// Room-Console: a post's time is 24-hour in the member's zone; its day shows in a divider and in the tooltip.
export const when = (created: number) => timeOfDay(created * 1000);
export const bytes = (size: number) => size < 1024 ? `${size} B` : size < 1048576 ? `${(size / 1024).toFixed(1)} KB` : `${(size / 1048576).toFixed(1)} MB`;

/** The skills that an agent in the room reads, with a file prefix: their files fold, their views show. */
export function roomSkills(room: Room, sources: Source[]): Source[] {
  const named = new Set(room.bots.filter(bot => bot.state === 'accepted').flatMap(bot => bot.profile));
  return sources.filter(source => source.files && named.has(source.value));
}

export const viewsIn = (skills: Source[], folder?: FolderFile[]) =>
  skills.flatMap(skill => (skill.views || []).filter(view => folder?.some(file => file.name === view.file)));

/* The room panel's colour (owner, 2026-11-16): a folder file shows a badge of its kind, and each
 * section heading has an icon in its own accent. Presentation only. */
export function fileKind(name: string, type: string): {label: string; accent: Accent} {
  const extension = (name.match(/\.([a-z0-9]{1,4})$/i)?.[1] || '').toLowerCase();
  const accent: Accent = type.startsWith('image/') ? 'violet' : ['csv', 'tsv', 'xlsx', 'xls', 'json'].includes(extension) ? 'green'
    : ['pdf', 'docx', 'doc', 'pptx'].includes(extension) ? 'rose' : ['md', 'txt', 'html'].includes(extension) ? 'indigo' : 'olive';
  return {label: (extension || 'file').slice(0, 4).toUpperCase(), accent};
}

// A room's last change in the reader's own time: today as a time, this year without the year.
export function lastChange(seconds: number) {
  const date = new Date(seconds * 1000), now = new Date();
  if (date.toDateString() === now.toDateString()) return `today ${date.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'})}`;
  return date.toLocaleDateString([], date.getFullYear() === now.getFullYear()
    ? {month: 'short', day: 'numeric'} : {year: 'numeric', month: 'short', day: 'numeric'});
}

export function rankAgentChoices(agents: OwnBot[], query: string): {item: OwnBot; matched: boolean}[] {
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

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const local = (stamp: string) => new Date(stamp).toLocaleString([], {weekday: 'short', dateStyle: undefined, hour: 'numeric', minute: '2-digit'});

export function cadence(item: Routine) {
  if (item.calendar) return `${item.calendar.weekdays.map(day => DAYS[day]).join(', ')} ${item.calendar.start_local}–${item.calendar.end_local} ${item.calendar.timezone}`;
  if (!item.every_seconds) return `Once, ${local(item.due)}`;
  const every = item.every_seconds;
  const span = every % 604800 === 0 ? `${every / 604800} week` : every % 86400 === 0 ? `${every / 86400} day`
    : every % 3600 === 0 ? `${every / 3600} hour` : `${Math.round(every / 60)} minute`;
  // An ended routine has no next run.
  return `Every ${span.startsWith('1 ') ? span.slice(2) : span + 's'}` + (item.state === 'ended' ? '' : ` · next ${local(item.due)}`);
}

export const REASONS: Record<string, string> = {
  'audience-changed': 'Paused: the room\'s members changed since its owner approved it.',
  'sources-changed': 'Paused: the agent\'s room sources changed since its owner approved it.',
  'bot-removed': 'Ended: the agent left the room.', 'creator-left': 'Ended: the person who set it up is no longer in the room.',
  'room-gone': 'Ended: the room is gone.', declined: 'Ended: its owner declined it.', canceled: 'Ended: canceled.',
  done: 'Ended: it ran its one time.', missed: 'Ended: its last run was skipped.',
};

export function routineState(item: Routine) {
  if (item.state === 'approval') return `Waiting for ${item.mine ? 'your' : `${item.owner}'s`} approval`;
  if (item.state === 'active') return item.fired_count ? `Active · ran ${item.fired_count} time${item.fired_count === 1 ? '' : 's'}` : 'Active';
  return REASONS[item.reason || ''] || (item.state === 'paused' ? 'Paused' : 'Ended');
}

/* The bots this member last asked in the room, kept in this browser only. An older
 * page kept one bot id; a list is JSON. */
export function rememberedAsks(room: string): string[] {
  try {
    const value = localStorage.getItem(ASK_KEY + room) || '';
    if (!value) return [];
    if (value.startsWith('[')) { const list = JSON.parse(value); return Array.isArray(list) ? list.filter(item => typeof item === 'string') : []; }
    return [value];
  } catch { return []; }
}

export function rememberAsks(room: string, bots: string[]) {
  try { if (bots.length) localStorage.setItem(ASK_KEY + room, JSON.stringify(bots)); else localStorage.removeItem(ASK_KEY + room); } catch { /* storage unavailable */ }
}

/* The thread in order, each question followed by its answers and its notices: a
 * bot's answer and a "did not answer" notice name the question they are for. An answer
 * to another agent's post (ADR 0254, 2026-11-12) stays in the thread in its own place,
 * because an agent's answer is itself nested and its replies would not be shown. */
export function grouped(posts: Post[]) {
  const asking = new Set(posts.filter(item => item.author_kind !== 'bot' && item.author_kind !== 'notice').map(item => item.id));
  const replies = new Map<string, Post[]>();
  for (const item of posts)
    if ((item.author_kind === 'bot' || item.author_kind === 'notice') && item.reply_to && item.reply_to !== item.id && asking.has(item.reply_to))
      replies.set(item.reply_to, [...(replies.get(item.reply_to) || []), item]);
  const moved = new Set([...replies.values()].flat().map(item => item.id));
  return posts.filter(item => !moved.has(item.id)).map(item => ({post: item, replies: replies.get(item.id) || []}));
}

export const initials = (name: string) => (name.replace(/@.*/, '').split(/[\s._-]+/).filter(Boolean).slice(0, 2).map(part => part[0]).join('') || '?').toUpperCase();

/* A room's icon is its initials (the first letters of its first two words), so a folded strip tells rooms apart. */
export const roomInitials = (name: string) => ((name.match(/[\p{L}\p{N}]+/gu) || ['#']).slice(0, 2).map(word => [...word][0]).join('') || '#').toUpperCase();
