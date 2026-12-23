/* ADR 0178: the tokens and estimated cost of the member's own finished
 * runs, for the line under each answer. Reads are batched and kept for the
 * page's life: a finished run's usage does not change. The chat edge reads the
 * usage of the login's own runs (the content service's per-turn record, or an
 * extension's reader), so a run identifier names nothing else. */
import {useEffect, useState} from 'react';
import {pageReader} from './page-reader';

/** The plain name of each effort level, for the Effort list and a run's model. */
export const EFFORT_NAMES: Record<string, string> = {none: 'None (no thinking)', low: 'Low', medium: 'Medium', high: 'High', xhigh: 'Extra high', max: 'Maximum'};
/** `effort` is the level its rounds ran with; null or absent when the run did not record one. */
export type RunModel = {model: string; label: string; revision: number | null; effort?: string | null};
/* docs/editions.md decision 2g: the open edition sends no cost fields for a run of a model without a company price. */
export type RunUsage = {rounds: number; input_tokens: number; output_tokens: number; estimated_micro_usd?: number; unpriced?: boolean;
  models?: RunModel[];
  /* Absent when the provider reported no cache count, never 0 for that. */
  cache_read_tokens?: number; cache_write_tokens?: number; largest_input_tokens?: number};

const known = new Map<string, RunUsage | null>();
const wanted = new Set<string>();
const listeners = new Set<() => void>();
let timer: number | null = null;
// A run just finished may not be recorded yet: an empty answer is asked again, a few times.
const attempts = new Map<string, number>();
const RETRY_MS = 5000, RETRIES = 3;

function flush() {
  timer = null;
  const runs = [...wanted].slice(0, 100);
  runs.forEach(run => wanted.delete(run));
  const read = pageReader();
  if (!runs.length || !read) return;
  read('run_usage', {runs}).then(raw => {
    const value = raw as {runs?: Record<string, RunUsage>} | null | undefined;
    for (const run of runs) {
      const usage = value?.runs?.[run] ?? null;
      known.set(run, usage);
      const tried = (attempts.get(run) || 0) + 1;
      attempts.set(run, tried);
      if (usage === null && tried < RETRIES) window.setTimeout(() => {
        known.delete(run); wanted.add(run);
        if (timer === null) timer = window.setTimeout(flush, 50);
      }, RETRY_MS);
    }
    listeners.forEach(listener => listener());
  }, () => { runs.forEach(run => known.delete(run)); });
  if (wanted.size) timer = window.setTimeout(flush, 50);
}

/** The usage of one finished run, read once with the other runs on the page. */
export function useRunUsage(run: string | undefined, finished: boolean): RunUsage | null | undefined {
  const [, setVersion] = useState(0);
  useEffect(() => {
    if (!run || !finished) return;
    const listener = () => setVersion(value => value + 1);
    listeners.add(listener);
    if (!known.has(run) && !wanted.has(run)) {
      wanted.add(run);
      if (timer === null) timer = window.setTimeout(flush, 300);
    }
    return () => { listeners.delete(listener); };
  }, [run, finished]);
  return run ? known.get(run) : undefined;
}

/** The owner (2026-11-17): a running turn's usage, read again after each new step and every few seconds.
 * Each model call's row is filled in when the call ends, so the count moves call by call. */
export function useLiveRunUsage(run: string | undefined, active: boolean, steps: number): RunUsage | null | undefined {
  const [usage, setUsage] = useState<RunUsage | null | undefined>(undefined);
  useEffect(() => {
    const read = pageReader();
    if (!run || !active || !read) return;
    let stopped = false;
    const once = () => read('run_usage', {runs: [run]}).then(raw => {
      const value = raw as {runs?: Record<string, RunUsage>} | null | undefined;
      if (!stopped) setUsage(value?.runs?.[run] ?? null);
    }, () => {});
    const soon = window.setTimeout(once, 300), every = window.setInterval(once, LIVE_USAGE_MS);
    return () => { stopped = true; clearTimeout(soon); clearInterval(every); };
  }, [run, active, steps]);
  return active ? usage : undefined;
}
const LIVE_USAGE_MS = 4000;

export const tokenLabel = (count: number) => count >= 10000 ? `${(count / 1000).toFixed(1)}k tokens` : `${count} tokens`;
/** The run's estimated cost; '' when the run has no cost at all (docs/editions.md decision 2g: no company price). */
export const costLabel = (usage: Pick<RunUsage, 'estimated_micro_usd' | 'unpriced'>) => usage.estimated_micro_usd === undefined ? ''
  : usage.unpriced && !usage.estimated_micro_usd ? 'no price'
  : '$' + (usage.estimated_micro_usd / 1e6).toFixed(usage.estimated_micro_usd < 10000 ? 4 : 2) + (usage.unpriced ? ' + unpriced' : '');
export function durationLabel(seconds: number) {
  const whole = Math.max(0, Math.round(seconds));
  return whole < 60 ? `${whole} s` : whole < 3600 ? `${Math.floor(whole / 60)} min ${whole % 60} s` : `${Math.floor(whole / 3600)} h ${Math.floor(whole % 3600 / 60)} min`;
}

/** A duration as a compact clock: "0:42", "1:42", "12:05", "1:02:33" (the header's run line). */
export function clockLabel(seconds: number) {
  const whole = Math.max(0, Math.round(seconds)), pad = (value: number) => String(value).padStart(2, '0');
  const hours = Math.floor(whole / 3600), minutes = Math.floor(whole % 3600 / 60), rest = whole % 60;
  return hours ? `${hours}:${pad(minutes)}:${pad(rest)}` : `${minutes}:${pad(rest)}`;
}

const effortLabel = (effort?: string | null) => !effort ? '' : effort === 'none' ? ' (no thinking)'
  : ` (${EFFORT_NAMES[effort] ?? effort} effort)`;
/** The model the run used, by its display name (when known) or recorded label, and effort; '' when none. */
export const runModelLabel = (usage: RunUsage, names?: Record<string, string>) =>
  (usage.models || []).map(item => (names?.[item.label] || item.label) + effortLabel(item.effort)).join(' + ');
