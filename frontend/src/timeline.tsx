/* ADR 0178: the timeline under the chat and its panes, the VIEWING state in the
 * top bar, and the composer's note. The timeline reads the turns the chat holds
 * and the file versions the bot showed; moving its cursor changes only the page
 * address, never the conversation or the workspace. */
import {useEffect, useMemo, useRef, useState, useSyncExternalStore, type PointerEvent as ReactPointerEvent} from 'react';
import {usePaneNumbers, useTurns} from './panes';
import {around, setMoment, timelineOf, useMoment, type Mark} from './moment';
import {timeOfDay} from './time';

type Size = 'full' | 'compact' | 'hidden';
const SIZES: Size[] = ['full', 'compact', 'hidden'];
const KEY = 'platform-timeline-size';

function remembered(): Size {
  try { const value = localStorage.getItem(KEY) as Size; return SIZES.includes(value) ? value : 'compact'; }
  catch { return 'compact'; }
}

/* One size for the page. The owner (2026-10-19): Hidden removes the timeline line entirely; the
 * composer line then offers "Show timeline". */
let size: Size = remembered();
const sizeListeners = new Set<() => void>();
export function setTimelineSize(next: Size) {
  size = next;
  try { localStorage.setItem(KEY, next); } catch { /* the size is a convenience */ }
  sizeListeners.forEach(listener => listener());
}
export function useTimelineSize() {
  return useSyncExternalStore(listener => { sizeListeners.add(listener); return () => { sizeListeners.delete(listener); }; },
    () => size, () => size);
}

const clock = (seconds: number) => timeOfDay(seconds * 1000, {seconds: true});

/** The top bar while the cursor is in the past: VIEWING, the moment, and Live. It counts no seconds behind live
 * (product owner, 2026-10-19). */
export function Viewing() {
  const moment = useMoment();
  if (moment === null) return null;
  return <span id="viewing-indicator" className="viewing-indicator" role="status">
    <strong>VIEWING</strong> <time className="num" dateTime={new Date(moment * 1000).toISOString()}>{clock(moment)}</time>
    <button type="button" className="secondary small-button" onClick={() => setMoment(null)}>Live</button>
  </span>;
}

/** Above the composer while the cursor is in the past. */
export function PastNote() {
  const moment = useMoment();
  if (moment === null) return null;
  return <p className="composer-past muted small" role="note">You are viewing {clock(moment)}. A message you send goes to now, and the page returns to live.</p>;
}

/** A strip of marks with the cursor; a click on the strip or a mark sets the moment. */
function Marks({marks, start, span, moment, current, onPick}: {marks: Mark[]; start: number; span: number;
    moment: number | null; current: Mark | null; onPick: (at: number) => void}) {
  const place = (at: number) => `${Math.min(100, Math.max(0, (at - start) / span * 100))}%`;
  const pick = (event: ReactPointerEvent<HTMLDivElement>) => {
    if ((event.target as Element).closest('button')) return;
    const box = event.currentTarget.getBoundingClientRect();
    onPick(start + span * Math.min(1, Math.max(0, (event.clientX - box.left) / Math.max(1, box.width))));
  };
  return <div className="timeline-strip" onPointerDown={pick}>
    {marks.map((mark, i) => <button key={i} type="button" className={'timeline-mark ' + mark.kind + (mark === current ? ' current' : '')}
      style={{left: place(mark.at)}} aria-label={`${mark.label} · ${clock(mark.at)}`} title={`${mark.label} · ${clock(mark.at)}`}
      onClick={() => onPick(mark.at)}/>)}
    {moment !== null && <span className="timeline-cursor" style={{left: place(moment)}} aria-hidden="true"/>}
  </div>;
}

function Strip({name, title = name, caps = false, ...marks}: {name: string; title?: string; caps?: boolean; marks: Mark[]; start: number; span: number;
    moment: number | null; current: Mark | null; onPick: (at: number) => void}) {
  return <div className="timeline-row">
    <span className={'timeline-name' + (caps ? ' caps' : '')} title={title}>{name}</span>
    <Marks {...marks}/>
  </div>;
}

export function Timeline() {
  const {conversation, turns} = useTurns();
  const moment = useMoment();
  const size = useTimelineSize();
  const line = useMemo(() => timelineOf(turns), [turns]);
  const numbers = usePaneNumbers();
  const files = useMemo(() => line.files.map(file => {
    const number = numbers.find(item => item.path === file.strip)?.number;
    return {...file, name: number ? `File ${number}` : file.strip, order: number || Infinity};
  }).sort((a, b) => a.order - b.order), [line, numbers]);
  const [copied, setCopied] = useState('');
  const known = useRef('');
  // A moment set in another conversation does not carry over.
  useEffect(() => {
    if (known.current && conversation && known.current !== conversation) setMoment(null);
    if (conversation) known.current = conversation;
  }, [conversation]);
  if (!conversation || !turns.length || size === 'hidden') return null;
  const choose = setTimelineSize;
  const span = Math.max(1, line.end - line.start);
  // The right end of the timeline is live.
  const pick = (at: number) => setMoment(at >= line.end ? null : at);
  const {current, previous, next} = around(line.marks, moment);
  const stepping = <span className="timeline-stepping" role="group" aria-label="Step through events">
    <button type="button" className="quiet small-button" aria-label="Previous event" disabled={!(moment === null ? current : previous)}
      onClick={() => { const target = moment === null ? current : previous; if (target) setMoment(target.at); }}>◀</button>
    <button type="button" className="quiet small-button" aria-label="Next event" disabled={moment === null}
      onClick={() => setMoment(next ? next.at : null)}>▶</button>
    {moment !== null && <button type="button" className="secondary small-button" onClick={() => setMoment(null)}>Live</button>}
  </span>;
  const eventText = `${current ? `${clock(current.at)} · ${current.label}` : 'Before the first event'}${moment === null ? ' · live' : ''}`;
  const event = <span className={'timeline-event muted small' + (size === 'compact' ? ' visually-hidden' : '')} aria-live="polite">{eventText}</span>;
  const slider = <input type="range" className="timeline-slider" aria-label="Time" min={line.start} max={line.end} step="any"
    value={moment ?? line.end} aria-valuetext={moment === null ? 'Live' : clock(moment)} title={eventText}
    onChange={event => pick(Number(event.target.value))}/>;
  const controls = <>
    {stepping}
    {/* The page address holds the moment, so a link opens the page at this moment. */}
    {moment !== null && <button type="button" className="quiet small-button timeline-copy" onClick={async () => {
      try { await navigator.clipboard.writeText(location.href); setCopied('Copied'); } catch { setCopied('Copy failed'); }
      window.setTimeout(() => setCopied(''), 2000);
    }}>{copied || 'Copy link to this moment'}</button>}
    <span className="timeline-sizes" role="group" aria-label="Timeline size">
      {SIZES.map(item => <button key={item} type="button" className="quiet small-button" aria-pressed={size === item}
        onClick={() => choose(item)}>{item === 'full' ? 'Full' : item === 'compact' ? 'Compact' : 'Hidden'}</button>)}
    </span>
  </>;
  // The product owner (2026-10-19): Compact is one row, the start time, the events over the slider, and the controls;
  // the event at the cursor is the slider's tooltip and is read out to a screen reader.
  if (size === 'compact') return <section id="timeline" className="timeline compact" aria-label="Timeline">
    <div className="timeline-one">
      <span className="timeline-name num" title="The first event">{clock(line.start)}</span>
      <div className="timeline-track" title={eventText}>
        <Marks marks={line.marks} start={line.start} span={span} moment={moment} current={current} onPick={pick}/>
        {slider}
      </div>
      {event}
      {controls}
    </div>
  </section>;
  return <section id="timeline" className={'timeline ' + size} aria-label="Timeline">
    <header className="timeline-head">
      <strong className="eyebrow">TIMELINE</strong>
      {event}
      {controls}
    </header>
    {size === 'full' && <div className="timeline-rows">
      <div className="timeline-row">
        <span className="timeline-name caps">Turns</span>
        <div className="timeline-strip timeline-bars" onPointerDown={event => {
          if ((event.target as Element).closest('button')) return;
          const box = event.currentTarget.getBoundingClientRect();
          pick(line.start + span * Math.min(1, Math.max(0, (event.clientX - box.left) / Math.max(1, box.width))));
        }}>
          {line.bars.map(bar => <button key={bar.message} type="button" className={'timeline-bar' + (bar.open ? ' open' : '')}
            style={{left: `${(bar.start - line.start) / span * 100}%`, width: `max(4px, ${(bar.end - bar.start) / span * 100}%)`}}
            aria-label={`Turn: ${bar.label} · ${clock(bar.start)}`} title={`${bar.label} · ${clock(bar.start)} to ${clock(bar.end)}`}
            onClick={() => pick(bar.end)}/>)}
          {moment !== null && <span className="timeline-cursor" style={{left: `${Math.min(100, Math.max(0, (moment - line.start) / span * 100))}%`}} aria-hidden="true"/>}
        </div>
      </div>
      {/* Console v2: Turns, then Steps, then a row for each file; a file in a file pane is named by its pane number. */}
      {line.steps.length > 0 && <Strip name="Steps" caps marks={line.steps} start={line.start} span={span} moment={moment} current={current} onPick={pick}/>}
      {files.map(file => <Strip key={file.strip} name={file.name} title={file.strip} caps={file.order !== Infinity} marks={file.marks} start={line.start} span={span} moment={moment} current={current} onPick={pick}/>)}
    </div>}
    {size === 'full' && <div className="timeline-row"><span className="timeline-name num">{clock(line.start)}</span>{slider}
      <span className="timeline-name num timeline-live">Live</span></div>}
  </section>;
}
