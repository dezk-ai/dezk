/* A citation opens a small card at the link, and the Sources pane lists every
 * source of one answer beside the chat. Both read the turn data the page already has and
 * make no request to the cited site. Source text is untrusted: it shows as plain text, and
 * only an http or https address gets an Open page link, which opens without an opener.
 * A web source can carry its result's title and snippet (`source_details`). They are
 * untrusted provider text and render only as text nodes, never as markup. */
import {createRoot, type Root} from 'react-dom/client';
import {useEffect, useLayoutEffect, useRef, useState} from 'react';
import {sourceId, sourceLabel, webHost} from './citation-evidence';
import {openBeside} from './pane-state';

/** One item of a turn's `source_details`, in the order of its sources. */
export type SourceDetail = {title?: string; snippet?: string} | null;
type TurnSources = {sources: string[]; citations: string[]; details?: SourceDetail[]};
const registry = new Map<string, TurnSources>();
const SOURCE_ID = /^#?citation-source-([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})-(\d+)$/;

/** A rendered turn names its sources here, so its citation links can open the card. */
export function registerSources(message: string, sources: string[], citations: string[], details?: SourceDetail[]) {
  registry.set(message, {sources, citations, details});
  return () => { if (registry.get(message)?.sources === sources) registry.delete(message); };
}

function OpenPage({source}: {source: string}) {
  if (!/^https?:\/\//.test(source)) return null;
  return <a className="setup-go source-open" href={source} target="_blank" rel="noopener noreferrer nofollow">Open page ↗</a>;
}

function Status({cited}: {cited: boolean}) {
  return <span className={'source-status' + (cited ? ' source-cited' : '')}>{cited ? 'Cited' : 'Read, not cited'}</span>;
}

/** One source: its label and site, the full address as text, and how to open it. */
export function SourceEntry({source, index, cited, detail, showLink = true}: {source: string; index: number; cited: boolean; detail?: SourceDetail; showLink?: boolean}) {
  const host = webHost(source);
  // Only a web source has a title and a snippet; the site stays under the title.
  const title = host && typeof detail?.title === 'string' ? detail.title : '';
  const snippet = host && typeof detail?.snippet === 'string' ? detail.snippet : '';
  return <>
    <p className="source-card-title"><strong>{title || host || sourceLabel(source, index)}</strong> <Status cited={cited}/></p>
    {title && <p className="source-card-site muted small">{host}</p>}
    {snippet && <p className="source-card-snippet">{snippet}</p>}
    <p className="source-card-address">{source}</p>
    <p className="muted small">{host
      ? 'A web search result read during this reply. The page may have changed since.'
      : 'Recorded source and version read during this reply. It is not the current item.'}</p>
    {showLink && <OpenPage source={source}/>}
  </>;
}

type Opened = {message: string; index: number; anchor: HTMLElement};
let root: Root | null = null;
let show: ((value: Opened | null) => void) | null = null;
// A request made before the card first renders; the card opens it when it mounts.
let pending: Opened | null = null;

function Card() {
  const [opened, setOpened] = useState<Opened | null>(() => pending);
  const card = useRef<HTMLDivElement>(null);
  show = setOpened;
  useEffect(() => { pending = null; }, []);
  const close = () => {
    const anchor = opened?.anchor;
    setOpened(null);
    anchor?.focus();
  };
  useEffect(() => {
    if (!opened) return;
    card.current?.focus();
    const key = (event: KeyboardEvent) => { if (event.key === 'Escape') { event.preventDefault(); close(); } };
    const outside = (event: PointerEvent) => {
      if (!card.current?.contains(event.target as Node) && event.target !== opened.anchor) setOpened(null);
    };
    document.addEventListener('keydown', key);
    document.addEventListener('pointerdown', outside, true);
    return () => { document.removeEventListener('keydown', key); document.removeEventListener('pointerdown', outside, true); };
  }, [opened]);
  useLayoutEffect(() => {
    const element = card.current;
    if (!opened || !element) return;
    const place = () => {
      if (innerWidth <= 600) {
        element.style.removeProperty('left');
        element.style.removeProperty('top');
        return;
      }
      const box = opened.anchor.getBoundingClientRect();
      const height = element.offsetHeight;
      const below = box.bottom + 8;
      const above = box.top - height - 8;
      const bottomLimit = innerHeight - height - 12;
      const top = below <= bottomLimit ? below : above >= 12 ? above : bottomLimit;
      element.style.left = `${Math.max(12, Math.min(box.left, innerWidth - element.offsetWidth - 12))}px`;
      element.style.top = `${Math.max(12, top)}px`;
    };
    place();
    window.addEventListener('resize', place);
    return () => window.removeEventListener('resize', place);
  }, [opened]);
  if (!opened) return null;
  const turn = registry.get(opened.message);
  const source = turn?.sources[opened.index];
  if (!turn || source === undefined) return null;
  return <div ref={card} className="source-card" role="dialog" aria-modal="false" aria-label={sourceLabel(source, opened.index)} tabIndex={-1}>
    <div className="source-card-content" role="region" aria-label="Source preview" tabIndex={0}>
      <SourceEntry source={source} index={opened.index} cited={turn.citations.includes(source)} detail={turn.details?.[opened.index]} showLink={false}/>
    </div>
    <div className="source-card-actions">
      <OpenPage source={source}/>
      {turn.sources.length > 1 && <button type="button" className="quiet small-button"
        onClick={() => { setOpened(null); openBeside({kind: 'sources', message: opened.message, focusSource: {index: opened.index}}); }}>All {turn.sources.length} sources</button>}
      <button type="button" className="quiet small-button" onClick={close}>Close</button>
    </div>
  </div>;
}

/** Open the card for a citation link; false when the page has no such source, so the
 * caller keeps its earlier behaviour. An open Sources pane selects the same source. */
export function openCitation(anchor: HTMLElement, target: string) {
  const match = SOURCE_ID.exec(target);
  if (!match || !registry.get(match[1])?.sources[Number(match[2])]) return false;
  if (!root) {
    const host = document.createElement('div');
    host.id = 'source-card-root';
    document.body.append(host);
    root = createRoot(host);
    root.render(<Card/>);
  }
  const opened = {message: match[1], index: Number(match[2]), anchor};
  window.dispatchEvent(new CustomEvent('platform-source-select', {detail: opened}));
  if (show) show(opened); else pending = opened;
  return true;
}

// Citation links in answers (markdown.js) ask here first.
if (typeof document !== 'undefined') {
  document.addEventListener('platform-citation', event => {
    const detail = (event as CustomEvent).detail as {target?: string} | undefined;
    if (detail?.target && event.target instanceof HTMLElement && openCitation(event.target, detail.target)) event.preventDefault();
  });
}

// A reopened pane can still hold an earlier request. Focus belongs to the action that opened it.
const deliveredFocus = new WeakSet<object>();

/** The Sources pane: every source of one answer, cited ones first. */
export function SourcesPane({message, sources, citations, details, focusSource}: {
  message: string; sources: string[]; citations: string[]; details?: SourceDetail[]; focusSource?: {index: number};
}) {
  const [selected, setSelected] = useState<number | null>(null);
  useEffect(() => {
    if (!focusSource || deliveredFocus.has(focusSource)) return;
    const item = document.getElementById(`pane-${sourceId(message, focusSource.index)}`);
    if (!item) return;
    deliveredFocus.add(focusSource);
    setSelected(focusSource.index);
    item.focus({preventScroll: true});
    item.scrollIntoView({block: 'nearest'});
  }, [focusSource, message, sources.length]);
  useEffect(() => {
    const select = (event: Event) => {
      const detail = (event as CustomEvent).detail as {message: string; index: number};
      if (detail.message !== message) return;
      setSelected(detail.index);
      document.getElementById(`pane-${sourceId(message, detail.index)}`)?.scrollIntoView({block: 'nearest'});
    };
    window.addEventListener('platform-source-select', select);
    return () => window.removeEventListener('platform-source-select', select);
  }, [message]);
  if (!sources.length) return <div className="pane-body"><p className="muted">This answer read no sources.</p></div>;
  const order = sources.map((source, index) => ({source, index, cited: citations.includes(source)}))
    .sort((a, b) => Number(b.cited) - Number(a.cited) || a.index - b.index);
  return <div className="pane-body pane-sources">
    <p className="muted small">{citations.length} cited · {sources.length} read during this reply</p>
    <ul className="source-list">{order.map(item => <li key={item.index} id={`pane-${sourceId(message, item.index)}`} tabIndex={-1}
      className={'source-item' + (selected === item.index ? ' source-selected' : '')}>
      <SourceEntry source={item.source} index={item.index} cited={item.cited} detail={details?.[item.index]}/></li>)}</ul>
  </div>;
}
