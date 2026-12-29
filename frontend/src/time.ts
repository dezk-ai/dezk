import {useSyncExternalStore} from 'react';
/** Times on admin screens: one zone for every page, with its abbreviation. The zone is the
 * one the member's browser reported (Account → Preferences), else the browser's own; the server
 * renders its times in the same zone (tenancy/member_timezone.py). */
let zone: string | undefined;
const formatters = new Map<string, Intl.DateTimeFormat>();

function getFormatter(kind: string, options: Intl.DateTimeFormatOptions, timeZone = zone): Intl.DateTimeFormat {
  const key = `${kind}\0${timeZone || ''}`;
  let formatter = formatters.get(key);
  if (!formatter) {
    formatter = new Intl.DateTimeFormat(undefined, {...options, timeZone});
    formatters.set(key, formatter);
  }
  return formatter;
}

export function setTimeZone(name: string | null | undefined) {
  formatters.clear();
  if (!name) { zone = undefined; return; }
  try {
    new Intl.DateTimeFormat(undefined, {timeZone: name});
    zone = name;
  } catch (_) {
    zone = undefined;
  }
}

export function stamp(value: Date | number | string): string {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return 'Invalid Date';
  return getFormatter('stamp', {year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
    timeZoneName: 'short'}).format(date);
}

/** A saved time in the member's zone without the year, such as "Oct 15, 06:20 EDT" (ADR 0178, 2026-10-21). */
export function savedStamp(value: Date | number | string): string {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return 'Invalid Date';
  return getFormatter('saved', {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    timeZoneName: 'short'}).format(date);
}

/** A time of day in the member's zone, or in UTC with the Z suffix (ADR 0178). */
export function timeOfDay(value: Date | number, {seconds = false, utc = false} = {}): string {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return 'Invalid Date';
  const text = getFormatter(seconds ? 'time:s' : 'time', {hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    ...(seconds ? {second: '2-digit'} : {})}, utc ? 'UTC' : zone).format(date);
  return utc ? text + 'Z' : text;
}

/** ADR 0316 amendment of 2026-12-28: work that waits for its AI provider until ``until``, in seconds since 1970. */
export function providerWait(until: number): string {
  return `Waiting for the AI provider, tries again ${waitEnd(until, true)}`;
}

/** The same amendment: background work that waits for its member's answer until ``until``. */
export function answerWait(until: number): string {
  return `Waiting for your answer until ${waitEnd(until, false)}`;
}

function waitEnd(until: number, withAt: boolean): string {
  const later = until * 1000 - Date.now() > 12 * 3_600_000;  // The time of day alone would not say which day.
  return later ? savedStamp(until * 1000) : `${withAt ? 'at ' : ''}${timeOfDay(until * 1000)}`;
}

/** The day of a time in the member's zone, such as "Thu, Jan 15, 2027" (room day dividers). */
export function dayLabel(value: Date | number): string {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return 'Invalid Date';
  return getFormatter('day', {weekday: 'short', year: 'numeric', month: 'short', day: 'numeric'}).format(date);
}

/* ADR 0178: one UTC switch for the page. The top bar clock and the pages follow it,
 * and each viewer's choice is remembered in localStorage when storage is usable. */
const UTC_KEY = 'ap.utc';
let utcChoice: boolean | null = null;
const utcListeners = new Set<() => void>();

export function showUtc(): boolean {
  if (utcChoice === null) {
    try { utcChoice = localStorage.getItem(UTC_KEY) === '1'; } catch (_) { utcChoice = false; }
  }
  return utcChoice;
}

export function setShowUtc(on: boolean) {
  utcChoice = on;
  try { localStorage.setItem(UTC_KEY, on ? '1' : '0'); } catch (_) { /* this page only */ }
  utcListeners.forEach(listener => listener());
}

export function useUtc(): [boolean, (on: boolean) => void] {
  const on = useSyncExternalStore(listener => { utcListeners.add(listener); return () => utcListeners.delete(listener); },
    showUtc, () => false);
  return [on, setShowUtc];
}
