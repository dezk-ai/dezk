/* ADR 0042, amendment of 2026-12-28: the optional check before a run, for a private and a room routine. */
import type {RoutineCheck} from './routine-types';

const DAY = 86400;
const SPANS = [DAY, 7 * DAY, 30 * DAY];

function span(seconds: number) {
  if (seconds === DAY) return 'once a day';
  if (seconds === 7 * DAY) return 'once a week';
  return seconds % DAY === 0 ? `once in ${seconds / DAY} days` : `once in ${Math.round(seconds / 3600)} h`;
}
/** When the check last ran, in the zone of the routine's other times (ADR 0071). */
function checkedAt(value: string, timeZone?: string) {
  const at = new Date(value);
  // The time of day alone would not say which day.
  const day = Date.now() - at.getTime() > 12 * 3_600_000 ? {month: 'short', day: 'numeric'} as const : {};
  const text = (zone?: string) => at.toLocaleString(undefined, {...day, hour: 'numeric', minute: '2-digit', timeZone: zone});
  try { return text(timeZone); } catch (_) { return text(); }
}
/** What the check waits for, and what it last found, one line each. */
export function checkLines(check: RoutineCheck | undefined, {room = false, zone}: {room?: boolean; zone?: string} = {}): string[] {
  if (!check) return [];
  if (check.failing) return ['The check before each run does not work, so the routine runs every time. Set the check again or remove it.'];
  const lines = [`Runs only after a new ${room ? 'post in the room' : 'message from you'}, at least ${span(check.max_seconds)}`];
  if (check.checked && check.skipped)
    lines.push(`Checked ${checkedAt(check.checked, zone)}, nothing new · ${check.skipped} run${check.skipped === 1 ? '' : 's'} skipped`);
  return lines;
}
/** The time between two runs, as the host counts it: one time a day on chosen days can leave days out. */
export function runInterval(every: number, days: number[] | null) {
  if (!days?.length) return every;
  const sorted = [...days].sort();
  return DAY * Math.max(...sorted.map((day, index) => (sorted[(index + 1) % sorted.length] - day + 7) % 7 || 7));
}
/** The longest time without a run in seconds, or '' for no check. Only a time longer than the interval can skip a run. */
export function CheckSelect({value, interval, room = false, disabled, change, ...field}: {id?: string; 'aria-label'?: string; value: string;
    interval: number; room?: boolean; disabled?: boolean; change: (value: string) => void}) {
  const spans = Array.from(new Set([...SPANS.filter(seconds => seconds > interval), ...(Number(value) ? [Number(value)] : [])]))
    .sort((a, b) => a - b);
  return <select {...field} value={value} disabled={disabled} onChange={event => change(event.target.value)}>
    {value === BROKEN && <option value={BROKEN} disabled>The check does not work</option>}
    <option value="">No check: run each time</option>
    {spans.map(seconds => <option key={seconds} value={seconds}>{room ? 'New post' : 'New message'}, or {span(seconds)}</option>)}
  </select>;
}
/** The select's value for a check that must be chosen again. */
export const BROKEN = 'broken';
export const checkSpec = (value: string) => value ? {kind: 'new-messages', max_seconds: Number(value)} : null;
