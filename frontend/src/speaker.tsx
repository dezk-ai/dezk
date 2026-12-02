// The owner (2026-10-23): one treatment that shows who wrote each message in the assistants,
// bot chats, and rooms. The person's message is a tinted block with an accent bar; a
// reply has no box. A line above the text names the writer and the time, and each message is an
// article whose accessible name is the same, such as "You, 09:12". Presentation only.
import type {ReactNode} from 'react';
import {timeOfDay} from './time';

export const YOU = 'You';

/** A message time in the member's zone, from epoch seconds or an ISO string; empty when unknown. */
export function saidTime(at: number | string | null | undefined): {text: string; iso: string} | null {
  if (at === null || at === undefined || at === '') return null;
  const date = typeof at === 'number' ? new Date(at * 1000) : new Date(at);
  if (Number.isNaN(+date)) return null;
  return {text: timeOfDay(date), iso: date.toISOString()};
}

/** The accessible name of a message: its writer and, when known, its time. */
export function saidLabel(who: string, at: number | string | null | undefined) {
  const time = saidTime(at);
  return time ? `${who}, ${time.text}` : who;
}

/** The line above a message's text: the writer, then the time. A plain function, not a component, so a
 * message adds no render of its own to the turn that draws it. */
export function saidHead(who: string, at?: number | string | null, className = '') {
  const time = saidTime(at);
  return <p className={'said-head ' + className}><span className="said-who">{who}</span>
    {time && <>{' '}<time className="said-time num" dateTime={time.iso}>{time.text}</time></>}</p>;
}

/** One message: a person's (`person`) in a tinted block, or a reply without a box. */
export function Said({who, at, person, className = '', children}: {who: string; at?: number | string | null; person: boolean;
    className?: string; children: ReactNode}) {
  return <div role="article" aria-label={saidLabel(who, at)} className={`said ${person ? 'said-person' : 'said-reply'} ${className}`}>
    {saidHead(who, at)}
    <div className="said-body">{children}</div>
  </div>;
}
