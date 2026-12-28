/* "Where was I" (ADR 0106 amendment, Proposed): what happened in the open conversation since the member was last here,
 * and what waits for them. It uses only facts that the page already reads: the turns, the agent's background jobs, goal
 * and routines, and the waiting approvals. No model is called, and only a time is kept (chat/recap.ts).
 * A name, a task and a message are untrusted text, shown only as text. */
import {useSyncExternalStore} from 'react';
import type {Goal} from './goals';
import type {Turn} from './history';
import type {Job} from './jobs';
import type {Routine} from './routine-types';
import {plural} from './text';
import {turnState, type ChatTurn} from './turn';

/** The shortest absence with a line, in seconds. A meeting or a break is shorter, and the date line between turns
 * already shows a gap of 15 minutes. */
export const ABSENCE_SECONDS = 3600;

/** One return of the member to a conversation. Times are seconds since 1970. */
export type RecapVisit = {conversation: string;
  /** When the member last used this conversation in this browser, or 0. */
  seen: number;
  /** When the member came back. Later events are not part of the line: the member sees them happen. */
  until: number;
  /** The member asked with /recap, so the line shows also after a short absence or with no news. */
  asked: boolean;
  closed: boolean};
export type RecapFacts = {conversation: string; jobs: Job[]; goal: Goal | null; routines: Routine[]};
type State = {visit: RecapVisit | null; facts: RecapFacts | null};

const EMPTY: State = {visit: null, facts: null};
let state = EMPTY;
const listeners = new Set<() => void>();
function set(next: State) {
  state = next;
  for (const listener of [...listeners]) listener();
}
export const recapVisit = () => state.visit;
export const setRecapVisit = (visit: RecapVisit | null) => { if (visit !== state.visit) set({...state, visit}); };
export const closeRecap = () => { if (state.visit) set({...state, visit: {...state.visit, closed: true}}); };
/** The controller gives the jobs, the goal and the routines when it reads them. */
export function setRecapFacts(conversation: string, facts: Partial<Omit<RecapFacts, 'conversation'>>) {
  const known = state.facts?.conversation === conversation ? state.facts : {conversation, jobs: [], goal: null, routines: []};
  set({...state, facts: {...known, ...facts}});
}
/** Sign-out removes the facts, as it removes the turns. */
export const clearRecap = () => { if (state !== EMPTY) set(EMPTY); };
// A read of the jobs every few seconds draws the chat again only while the line can show.
const shown = () => state.visit && !state.visit.closed ? state : EMPTY;
export const useRecapState = () => useSyncExternalStore(
  listener => { listeners.add(listener); return () => { listeners.delete(listener); }; }, shown, shown);

/** One fact, in a few words. Only the member's last message has a `name`, which stands in quotes before `after`. */
export type RecapItem = {key: string; kind: 'waits' | 'done' | 'asked'; text: string; name?: string; after?: string;
  /** The names of what it counts. */
  detail?: string;
  /** Whether it happened since the member left. */
  news: boolean;
  /** Where it is: a turn, by its start or its end, or the Routines section, which also holds the jobs and the goal. */
  to: {message: string; end?: boolean} | 'routines'};
export type Recap = {lead: string; items: RecapItem[]};

const NAME_LENGTH = 60;
/** The first line of a name, a task or a message, with one space between words and not too long. */
function short(text: string | null | undefined) {
  const letters = [...(text || '').trim().split('\n')[0].replace(/\s+/g, ' ')];
  return letters.length > NAME_LENGTH ? letters.slice(0, NAME_LENGTH - 1).join('').trimEnd() + '…' : letters.join('');
}
const list = (names: (string | null | undefined)[]) => [...new Set(names.map(short).filter(Boolean))].slice(0, 5).join(', ');

const GOAL_WAITS: Partial<Record<Goal['state'], string>> = {proposed: 'Goal to start', paused: 'Goal paused', blocked: 'Goal blocked',
  limited: 'Goal at its limit'};
const ASK_ENDS: Partial<Record<ReturnType<typeof turnState>, string>> = {done: 'answered', check: 'answered', running: 'still working',
  waiting: 'not started yet', paused: 'paused', failed: 'failed'};

/** What the line says, or null when it does not show. `approvals` holds the run of each write that waits for approval. */
export function recapOf(read: Turn[], hasOlder: boolean, {visit, facts}: State, approvals: string[]): Recap | null {
  if (!visit || visit.closed || !read.length) return null;
  const turns = (read as ChatTurn[]).filter(turn => !turn.optimistic);
  const {jobs = [], goal = null, routines = []} = facts?.conversation === visit.conversation ? facts : {};
  // A turn without an origin is the member's own message. The member was here when they sent it, on any device.
  const own = turns.map(turn => !turn.origin).lastIndexOf(true), ask = own < 0 ? null : turns[own];
  const oldest = turns[0]?.started_at || 0;
  // With no own message in the turns that the page read, all of them came after it.
  const since = Math.max(visit.seen, ask ? ask.started_at || 0 : hasOlder ? oldest : 0);
  if (!visit.asked && (!since || visit.until - since < ABSENCE_SECONDS)) return null;
  const isNew = (at: number | null | undefined) => typeof at === 'number' && at > since && at <= visit.until;
  const waits: RecapItem[] = [], done: RecapItem[] = [], asked: RecapItem[] = [];
  const add = (into: RecapItem[], key: string, text: string, to: RecapItem['to'], more: Partial<RecapItem> = {}) =>
    into.push({key, kind: into === waits ? 'waits' : into === done ? 'done' : 'asked', text, to, news: true, ...more});

  const news = turns.filter(turn => isNew(turn.finished_at) && !turn.silent);
  // With no own message in the part of the history that the page read, an older turn can be new too.
  const partial = hasOlder && !ask && oldest >= visit.seen;
  const count = (items: unknown[], one: string, many?: string) =>
    partial ? `${items.length}+ ${many || one + 's'}` : plural(items.length, one, many);

  // A question stays open until the member's next message.
  const open = turns.slice(Math.max(own, 0)).filter(turn => turnState(turn) === 'done' && turn.clarification?.length);
  if (open.length) add(waits, 'questions', plural(open.flatMap(turn => turn.clarification!).length, 'question') + ' for you',
    {message: open.at(-1)!.message, end: true}, {news: open.some(turn => isNew(turn.finished_at))});
  const held = turns.find(turn => turnState(turn) === 'running' && approvals.includes(turn.run || ''));
  if (held) add(waits, 'approvals', plural(approvals.length, 'approval') + ' waiting', {message: held.message, end: true});
  const runs = news.filter(turn => turn.origin === 'schedule');
  for (const end of ['failed', 'paused']) {
    const stuck = runs.filter(turn => turnState(turn) === end);
    if (stuck.length) add(waits, end, `${count(stuck, 'routine run')} ${end}`, {message: stuck[0].message, end: true}, {detail: list(stuck.map(turn => turn.routine))});
  }
  const lost = jobs.filter(job => (job.state === 'failed' || job.state === 'expired') && isNew(job.ended));
  if (lost.length) add(waits, 'lost', plural(lost.length, 'job') + ' failed', 'routines', {detail: list(lost.map(job => job.task))});
  // A goal and a room approval have no time, so they show beside other news and do not bring the line back alone.
  if (goal && GOAL_WAITS[goal.state]) add(waits, 'goal', GOAL_WAITS[goal.state]!, 'routines', {detail: short(goal.objective), news: false});
  const halted = routines.filter(item => item.stopped), unsent = routines.filter(item => item.room?.state === 'approval');
  if (halted.length) add(waits, 'halted', plural(halted.length, 'routine') + ' stopped', 'routines',
    {detail: list(halted.map(item => item.name)), news: halted.some(item => isNew(Date.parse(item.stopped!.at) / 1000))});
  if (unsent.length) add(waits, 'unsent', plural(unsent.length, 'routine needs', 'routines need') + ' approval', 'routines',
    {detail: list(unsent.map(item => item.name)), news: false});

  const ran = runs.filter(turn => ['done', 'check'].includes(turnState(turn)));
  if (ran.length) add(done, 'ran', count(ran, 'routine run'), {message: ran[0].message}, {detail: list(ran.map(turn => turn.routine))});
  // The report of a job in the chat, or the list of jobs when the agent had nothing to report.
  const finished = jobs.filter(job => job.state === 'finished' && isNew(job.ended)), report = news.find(turn => turn.origin === 'job-report');
  if (finished.length) add(done, 'jobs', plural(finished.length, 'job') + ' finished', report ? {message: report.message} : 'routines',
    {detail: list(finished.map(job => job.task))});
  if (goal?.state === 'complete' && isNew(goal.ended)) add(done, 'goal', 'Goal complete', 'routines', {detail: short(goal.objective)});
  const said = news.filter(turn => turn.origin === 'agent-message' || turn.origin === 'agent-reply');
  if (said.length) add(done, 'said', count(said, 'agent message'), {message: said[0].message}, {detail: list(said.map(turn => turn.agent))});

  const name = short(ask?.text) || short(ask?.attachments?.[0]?.name);
  if (ask && name) {
    const state = turnState(ask), stuck = isNew(ask.finished_at) && (state === 'paused' || state === 'failed');
    // An end that the member saw is not said again, and a question back has its own item.
    const end = typeof ask.finished_at === 'number' && !isNew(ask.finished_at) || ask.clarification?.length ? '' : ASK_ENDS[state];
    add(stuck ? waits : asked, 'asked', 'You asked', {message: ask.message, end: stuck}, {name, after: end && ': ' + end, news: isNew(ask.finished_at)});
  }

  // An answer to the last message is at the end of the chat, so it brings no line by itself.
  const items = [...waits, ...done, ...asked], any = items.some(item => item.news);
  if (!visit.asked && ![...waits, ...done].some(item => item.news)) return null;
  const from = !visit.asked ? 'While you were away' : since && visit.seen >= since ? 'Since you were last here'
    : ask ? 'Since your last message' : 'In this conversation';
  return {lead: any ? from : `${from}: nothing new`, items};
}
