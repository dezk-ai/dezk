/* ADR 0178: the timeline's moment and the pure helpers that read a
 * conversation as it was at that moment. The view reads the turns the chat
 * already holds and the file versions the bot showed; it keeps no store of its
 * own and writes nothing. The moment is in the page address as `at=<seconds>`;
 * no moment is live. A moment selects what to show and grants nothing. */
import {useEffect, useState} from 'react';
import type {Turn} from './history';
import {formatRoute, parseRoute} from './route';

type Shown = {id: string; name: string; path?: string; created?: number};
type TimedTurn = Turn & {text?: string; started_at?: number | null; finished_at?: number | null;
  state?: string; outcome?: string; shown?: Shown[]; actions?: {round: number; name: string}[]};

export type Mark = {at: number; kind: 'asked' | 'answered' | 'version' | 'step'; label: string; message: string; strip: string};
export type Bar = {message: string; start: number; end: number; label: string; open: boolean};
export type Timeline = {start: number; end: number; bars: Bar[]; files: {strip: string; marks: Mark[]}[]; steps: Mark[]; marks: Mark[]};

const RUNNING = ['queued', 'admitted', 'canceling', 'unsubmitted'];
const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value > 0;

/** When each turn started and finished. A turn without a recorded start takes the
 * start of the next turn that has one, or now: it is not shown before it is known. */
export function turnTimes(turns: Turn[], now = Date.now() / 1000) {
  const times = new Map<string, {start: number; end: number; open: boolean}>();
  let next = now;
  for (let i = turns.length - 1; i >= 0; i--) {
    const turn = turns[i] as TimedTurn;
    const created = (turn.shown || []).map(file => file.created).filter(finite);
    const start = finite(turn.started_at) ? turn.started_at : created.length ? Math.min(...created)
      : finite(turn.finished_at) ? turn.finished_at : next;
    const open = !finite(turn.finished_at) && RUNNING.includes(turn.state || '');
    const end = finite(turn.finished_at) ? Math.max(start, turn.finished_at) : open ? Math.max(start, now) : start;
    times.set(turn.message, {start, end, open});
    next = Math.min(next, start);
  }
  return times;
}

const short = (text: string | undefined, limit = 60) => {
  const value = (text || '').replace(/\s+/g, ' ').trim();
  return value.length > limit ? value.slice(0, limit - 1) + '…' : value || 'A message';
};

/** A step record carries no time, so each step is placed in its order across its turn. */
function stepTimes(start: number, end: number, count: number) {
  return Array.from({length: count}, (_, i) => start + (end - start) * (i + 1) / (count + 1));
}

/** The turns as bars, a strip of marks for each file path, and a strip for the steps. */
export function timelineOf(turns: Turn[], now = Date.now() / 1000): Timeline {
  const times = turnTimes(turns, now);
  const bars: Bar[] = [], steps: Mark[] = [], marks: Mark[] = [];
  const files = new Map<string, Mark[]>();
  for (const item of turns) {
    const turn = item as TimedTurn, time = times.get(turn.message)!;
    bars.push({message: turn.message, start: time.start, end: time.end, label: short(turn.text), open: time.open});
    marks.push({at: time.start, kind: 'asked', label: 'Asked: ' + short(turn.text), message: turn.message, strip: 'turns'});
    if (!time.open && finite(turn.finished_at)) marks.push({at: time.end, kind: 'answered', label: 'Answered: ' + short(turn.text), message: turn.message, strip: 'turns'});
    const actions = turn.actions || [];
    stepTimes(time.start, time.end, actions.length).forEach((at, i) => {
      const mark: Mark = {at, kind: 'step', label: `Step ${actions[i].round} · ${actions[i].name}`, message: turn.message, strip: 'steps'};
      steps.push(mark); marks.push(mark);
    });
    for (const file of turn.shown || []) {
      const strip = file.path || file.name;
      const list = files.get(strip) || [];
      const mark: Mark = {at: finite(file.created) ? file.created : time.end, kind: 'version',
        label: `${strip} · version ${list.length + 1} shown`, message: turn.message, strip};
      list.push(mark); files.set(strip, list); marks.push(mark);
    }
  }
  marks.sort((a, b) => a.at - b.at);
  const start = marks.length ? marks[0].at : now, end = marks.length ? Math.max(marks[marks.length - 1].at, ...bars.map(bar => bar.end)) : now;
  return {start, end, bars, files: [...files].map(([strip, list]) => ({strip, marks: list})), steps, marks};
}

/** The conversation as it was at a moment: the turns asked by then, each file
 * shown by then, and which answers were still being written. */
export function turnsAt<T extends Turn>(turns: T[], moment: number | null, now = Date.now() / 1000): {turns: T[]; open: Set<string>} {
  if (moment === null) return {turns, open: new Set()};
  const times = turnTimes(turns, now), open = new Set<string>();
  const visible: T[] = [];
  for (const turn of turns) {
    const time = times.get(turn.message)!;
    if (time.start > moment) continue;
    if (time.open || time.end > moment) open.add(turn.message);
    const shown = (turn as TimedTurn).shown;
    visible.push(shown ? {...turn, shown: shown.filter(file => (finite(file.created) ? file.created : time.end) <= moment)} : turn);
  }
  return {turns: visible, open};
}

/** The steps of a turn recorded by a moment, placed as the timeline places them. */
export function stepsAt<T>(turns: Turn[], message: string, steps: T[], moment: number | null): T[] {
  if (moment === null) return steps;
  const time = turnTimes(turns).get(message);
  if (!time) return steps;
  const at = stepTimes(time.start, time.end, steps.length);
  return steps.filter((_, i) => at[i] <= moment);
}

/** The newest mark at or before the moment, and the marks on either side of it. */
export function around(marks: Mark[], moment: number | null) {
  const at = moment ?? Infinity;
  let index = -1;
  marks.forEach((mark, i) => { if (mark.at <= at) index = i; });
  return {current: index >= 0 ? marks[index] : null, previous: index > 0 ? marks[index - 1] : null,
    next: moment === null ? null : marks[index + 1] || null};
}

/* The page's moment, shared by the chat, the panes, the top bar and the composer. */
let moment: number | null | undefined;
const listeners = new Set<() => void>();
function read() {
  if (moment === undefined) moment = parseRoute(location.hash).at ?? null;
  return moment;
}
export function getMoment() { return read(); }

/** Set the moment, or null for live. A moment at or after now is live. Only the page address changes. */
export function setMoment(next: number | null) {
  read();
  const value = next === null || !Number.isFinite(next) || next >= Date.now() / 1000 ? null : Math.ceil(next * 1000) / 1000;
  if (value === moment) return;
  moment = value;
  const hash = formatRoute({...parseRoute(location.hash), at: value});
  if (hash !== location.hash.replace(/^#/, '')) history.replaceState(null, '', hash ? '#' + hash : location.pathname + location.search);
  listeners.forEach(listener => listener());
}

let following = false;
export function useMoment() {
  const [value, setValue] = useState(read);
  useEffect(() => {
    if (!following) {
      following = true;
      window.addEventListener('hashchange', () => {
        const linked = parseRoute(location.hash).at ?? null;
        if (linked !== moment) { moment = linked; listeners.forEach(listener => listener()); }
      });
    }
    const listener = () => setValue(read());
    listeners.add(listener); listener();
    return () => { listeners.delete(listener); };
  }, []);
  return value;
}
