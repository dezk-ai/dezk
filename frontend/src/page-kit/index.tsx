/* ADR 0224: page-kit, runtime version 1. It implements page-kit.d.ts, which a
 * bot's page module compiles against on the host. It runs only in the page
 * frame, which has an opaque origin and no network: everything here works on
 * the page's own data, and the colours come from the member's colour scheme. */
import {createContext, useContext, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode} from 'react';
import {scrollBehavior} from '../reduced-motion';
export {FlowDiagram, type DiagramTone, type FlowEdge, type FlowGroup, type FlowNode} from './flow-diagram';

export type Tone = 'neutral' | 'good' | 'warning' | 'bad';
type Row = Record<string, unknown>;

const DataContext = createContext<unknown>({});
const CopyAllowedContext = createContext<boolean>(true);
const copyListeners = new Set<(href: string, ok: boolean) => void>();

/** Notifies rendered Link components of a parent clipboard result. Not in page-kit.d.ts. */
export function __notifyLinkCopied(href: string, ok: boolean) {
  copyListeners.forEach(listener => listener(href, ok));
}

/** The frame's root: the page's data for usePageData. Not in page-kit.d.ts. */
export function __PageRoot({data, copyAllowed = true, children}: {data: unknown; copyAllowed?: boolean; children?: ReactNode}) {
  return <DataContext.Provider value={data}>
    <CopyAllowedContext.Provider value={copyAllowed}>{children}</CopyAllowedContext.Provider>
  </DataContext.Provider>;
}

export function usePageData<T = Record<string, unknown>>(): T {
  return useContext(DataContext) as T;
}

const numberFormats = new Map<string, Intl.NumberFormat>();
export function formatNumber(value: number, options?: Intl.NumberFormatOptions): string {
  if (!Number.isFinite(value)) return '–';
  // The cache key is the effective options: without options, the precision follows the value.
  const effective = options ?? {maximumFractionDigits: Math.abs(value) < 10 ? 2 : 0};
  const key = (options ? 'given:' : 'default:') + JSON.stringify(effective);
  let format = numberFormats.get(key);
  if (!format) {
    format = new Intl.NumberFormat(undefined, effective);
    numberFormats.set(key, format);
  }
  return format.format(value);
}

const text = (value: unknown): string => value === null || value === undefined ? ''
  : typeof value === 'number' ? formatNumber(value) : typeof value === 'object' ? JSON.stringify(value) : String(value);

export function Page({title, description, children}: {title?: string; description?: string; children?: ReactNode}) {
  return <article className="pk-page">
    {(title || description) && <header className="pk-page-head">
      {title && <h1>{title}</h1>}{description && <p className="pk-muted">{description}</p>}
    </header>}
    {children}
  </article>;
}

export function Section({id, title, description, children}: {id?: string; title?: string; description?: string; children?: ReactNode}) {
  return <section id={id} className="pk-section">
    {title && <h2>{title}</h2>}{description && <p className="pk-muted">{description}</p>}
    {children}
  </section>;
}

export function JumpNav({items}: {items: readonly {id: string; label: string}[]}) {
  if (!items.length) return null;
  return <nav className="pk-jump-nav" aria-label="Page sections">
    {items.map(item => <button key={item.id} type="button" className="pk-jump-btn"
      onClick={() => document.getElementById(item.id)?.scrollIntoView({behavior: scrollBehavior(), block: 'start'})}>{item.label}</button>)}
  </nav>;
}

export function Row({children}: {children?: ReactNode}) {
  return <div className="pk-row">{children}</div>;
}

export function Grid({columns, minWidth = 220, gap = 12, children}: {
  columns?: number; minWidth?: number; gap?: number; children?: ReactNode;
}) {
  const style = columns
    ? {gridTemplateColumns: `repeat(${Math.max(1, Math.floor(columns))}, minmax(0, 1fr))`, gap: `${gap}px`}
    : {gridTemplateColumns: `repeat(auto-fit, minmax(${Math.max(120, minWidth)}px, 1fr))`, gap: `${gap}px`};
  return <div className="pk-grid" style={style}>{children}</div>;
}

export function Card({title, subtitle, tone = 'neutral', action, children}: {
  title?: string; subtitle?: string; tone?: Tone; action?: ReactNode; children?: ReactNode;
}) {
  return <section className={`pk-card pk-card-${tone}`}>
    {(title || subtitle || action) && <header className="pk-card-head">
      <div className="pk-card-titles">
        {title && <h3>{title}</h3>}
        {subtitle && <p className="pk-muted pk-small">{subtitle}</p>}
      </div>
      {action && <div className="pk-card-action">{action}</div>}
    </header>}
    <div className="pk-card-body">{children}</div>
  </section>;
}

export function Callout({title, tone = 'neutral', children}: {title?: string; tone?: Tone; children?: ReactNode}) {
  return <aside className={`pk-callout pk-callout-${tone}`} role="note">
    {title && <p className="pk-callout-title">{title}</p>}
    <div className="pk-callout-body">{children}</div>
  </aside>;
}

export function Progress({value, max = 100, label, showValue = false, tone = 'neutral'}: {
  value: number; max?: number; label?: string; showValue?: boolean; tone?: Tone;
}) {
  const bound = max > 0 && Number.isFinite(max) ? max : 100;
  const safe = Number.isFinite(value) ? Math.max(0, Math.min(bound, value)) : 0;
  const pct = Math.round((safe / bound) * 1000) / 10;
  return <div className="pk-progress">
    {(label || showValue) && <div className="pk-progress-head">
      {label && <span className="pk-progress-label">{label}</span>}
      {showValue && <span className="pk-muted pk-small pk-num">{formatNumber(safe)} / {formatNumber(bound)}</span>}
    </div>}
    <div className="pk-progress-track" role="progressbar" aria-label={label || 'Progress'} aria-valuemin={0} aria-valuemax={bound} aria-valuenow={safe}>
      <div className={`pk-progress-fill pk-progress-${tone}`} style={{width: `${pct}%`}}/>
    </div>
  </div>;
}

export function Badge({tone = 'neutral', children}: {tone?: Tone; children?: ReactNode}) {
  return <span className={`pk-badge pk-tone-${tone}`}>{children}</span>;
}

/* ADR 0224: a page opens no address itself. Link sends page-open / page-copy to the parent,
 * which checks user activation, validates the https address, and enforces company link policy. */
function CopyIcon() {
  return <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/>
    <path d="M10.5 5.5V3.5a1 1 0 0 0-1-1h-6a1 1 0 0 0-1 1v6a1 1 0 0 0 1 1h2"/>
  </svg>;
}

function CheckIcon() {
  return <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="m3.5 8.5 3 3 6-6.5"/>
  </svg>;
}

export function Link({href, children, copy = true}: {href: string; children?: ReactNode; copy?: boolean}) {
  const copyAllowed = useContext(CopyAllowedContext);
  const [copied, setCopied] = useState(false);
  const target = String(href);
  useEffect(() => {
    let timer = 0;
    const onResult = (resultHref: string, ok: boolean) => {
      if (!ok || resultHref !== target) return;
      setCopied(true);
      window.clearTimeout(timer);
      timer = window.setTimeout(() => setCopied(false), 1500);
    };
    copyListeners.add(onResult);
    return () => {
      window.clearTimeout(timer);
      copyListeners.delete(onResult);
    };
  }, [target]);
  return <span className="pk-link-wrap">
    <button type="button" className="pk-link" title={target}
      onClick={event => {
        if (!event.isTrusted) return;
        window.parent.postMessage({type: 'page-open', href: target}, '*');
      }}>{children ?? target}</button>
    {copy !== false && copyAllowed && <button type="button" className={`pk-link-copy${copied ? ' is-copied' : ''}`}
      title={copied ? 'Copied' : 'Copy link'} aria-label={copied ? 'Link copied' : 'Copy link'}
      onClick={event => {
        if (!event.isTrusted) return;
        window.parent.postMessage({type: 'page-copy', href: target}, '*');
      }}>{copied ? <CheckIcon/> : <CopyIcon/>}</button>}
  </span>;
}

export function Stat({label, value, change, note, tone}: {label: string; value: ReactNode; change?: number; note?: string; tone?: Tone}) {
  const direction = change === undefined || change === 0 ? '' : change > 0 ? '▲ ' : '▼ ';
  const changeTone = tone ?? (change === undefined || change === 0 ? 'neutral' : change > 0 ? 'good' : 'bad');
  return <div className="pk-stat">
    <span className="pk-stat-label">{label}</span>
    <span className="pk-stat-value">{typeof value === 'number' ? formatNumber(value) : value}</span>
    {change !== undefined && Number.isFinite(change) && <span className={`pk-stat-change pk-tone-${changeTone}`}>
      {direction}{formatNumber(Math.abs(change), {style: 'percent', maximumFractionDigits: 1})}</span>}
    {note && <span className="pk-muted pk-small">{note}</span>}
  </div>;
}

export function Freshness({asOf, stale, source}: {asOf: string; stale?: boolean; source?: string}) {
  const when = new Date(asOf);
  const shown = Number.isNaN(when.getTime()) ? asOf : when.toLocaleString(undefined, {dateStyle: 'medium', timeStyle: 'short'});
  return <p className={`pk-freshness${stale ? ' pk-tone-warning' : ' pk-muted'}`}>
    <span>{stale ? 'Last good value from ' : 'Updated '}{shown}{source || stale ? ',' : ''}</span>
    {source && <span> {source}{stale ? ' —' : ''}</span>}
    {stale && <span> latest read failed</span>}
  </p>;
}

export type Column<R> = {key: keyof R & string; label?: string; align?: 'start' | 'end'; sortable?: boolean;
  href?: (keyof R & string) | ((row: R) => string | null | undefined);
  format?: (value: R[keyof R], row: R) => ReactNode};

const compare = (a: unknown, b: unknown) => typeof a === 'number' && typeof b === 'number' ? a - b
  : text(a).localeCompare(text(b), undefined, {numeric: true, sensitivity: 'base'});

export function Table<R extends Row>({rows, columns, search = false, pageSize = 50, empty = 'No rows.', wrap = false, rowTone}: {
  rows: readonly R[]; columns: readonly Column<R>[]; search?: boolean; pageSize?: number; empty?: string;
  wrap?: boolean; rowTone?: (row: R) => 'total' | 'good' | 'warning' | 'bad' | undefined;
}) {
  const [query, setQuery] = useState('');
  const [sort, setSort] = useState<{key: string; descending: boolean} | null>(null);
  const [limit, setLimit] = useState(pageSize);
  useEffect(() => setLimit(pageSize), [rows, query, pageSize]);
  const shown = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase();
    let result = needle ? rows.filter(row => columns.some(column => text(row[column.key]).toLocaleLowerCase().includes(needle))) : [...rows];
    if (sort) result = result.sort((a, b) => (sort.descending ? -1 : 1) * compare(a[sort.key], b[sort.key]));
    return result;
  }, [rows, columns, query, sort]);
  // Each column's alignment, from its option or from whether all its values are numbers: one scan per column.
  const ends = useMemo(() => new Map(columns.map(column => [column.key, (column.align ?? (rows.length > 0 && rows.every(row =>
    row[column.key] === null || row[column.key] === undefined || typeof row[column.key] === 'number') ? 'end' : 'start')) === 'end'])),
  [rows, columns]);
  return <div className="pk-table-block">
    {search && <SearchBox label="Search the table" value={query} onChange={setQuery}/>}
    <div className="pk-table-scroll">
      <table className={wrap ? 'pk-table pk-table-wrap' : 'pk-table'}>
        <thead><tr>{columns.map(column => {
          const end = ends.get(column.key);
          const active = sort?.key === column.key;
          const label = column.label ?? column.key;
          return <th key={column.key} scope="col" className={end ? 'pk-end' : undefined}
            aria-sort={active ? (sort!.descending ? 'descending' : 'ascending') : undefined}>
            {column.sortable === false ? label : <button type="button" className="pk-sort" onClick={() =>
              setSort(active ? {key: column.key, descending: !sort!.descending} : {key: column.key, descending: false})}>
              {label}<span aria-hidden="true">{active ? (sort!.descending ? ' ▼' : ' ▲') : ''}</span></button>}
          </th>;
        })}</tr></thead>
        <tbody>{shown.slice(0, limit).map((row, index) => {
          const trTone = rowTone?.(row);
          return <tr key={index} className={trTone ? `pk-row-${trTone}` : undefined}>{columns.map(column => {
            const end = ends.get(column.key);
            const cell = column.format ? column.format(row[column.key], row) : text(row[column.key]);
            const rawHref = column.href
              ? (typeof column.href === 'function' ? column.href(row) : row[column.href])
              : null;
            const linkHref = typeof rawHref === 'string' && rawHref.trim() ? rawHref.trim() : null;
            return <td key={column.key} className={end ? 'pk-end' : undefined}>
              {linkHref ? <Link href={linkHref}>{cell}</Link> : cell}</td>;
          })}</tr>;
        })}</tbody>
      </table>
    </div>
    {shown.length === 0 && <p className="pk-muted">{empty}</p>}
    {shown.length > limit && <button type="button" className="pk-more" onClick={() => setLimit(limit + pageSize)}>
      Show more ({formatNumber(shown.length - limit)} left)</button>}
    {query && <p className="pk-muted pk-small" role="status">{formatNumber(shown.length)} of {formatNumber(rows.length)} rows</p>}
  </div>;
}

export type Option<V extends string> = V | {value: V; label: string};
const optionOf = <V extends string>(option: Option<V>) => typeof option === 'string' ? {value: option, label: option} : option;

export function Select<V extends string>({label, value, options, onChange}: {
  label: string; value: V; options: readonly Option<V>[]; onChange: (value: V) => void;
}) {
  const id = useId();
  return <span className="pk-field"><label htmlFor={id}>{label}</label>
    <select id={id} value={value} onChange={event => onChange(event.target.value as V)}>
      {options.map(optionOf).map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
    </select></span>;
}

export function Toggle({label, checked, onChange}: {label: string; checked: boolean; onChange: (checked: boolean) => void}) {
  return <label className="pk-toggle"><input type="checkbox" role="switch" checked={checked}
    onChange={event => onChange(event.target.checked)}/><span>{label}</span></label>;
}

export function SearchBox({label = 'Search', value, onChange}: {label?: string; value: string; onChange: (value: string) => void}) {
  const id = useId();
  return <span className="pk-field pk-search"><label htmlFor={id}>{label}</label>
    <input id={id} type="search" value={value} onChange={event => onChange(event.target.value)}/></span>;
}

export function Tabs<V extends string>({value, tabs, onChange}: {value: V; tabs: readonly {value: V; label: string}[]; onChange: (value: V) => void}) {
  return <div className="pk-tabs" role="tablist">{tabs.map(tab => <button key={tab.value} type="button" role="tab"
    aria-selected={tab.value === value} tabIndex={tab.value === value ? 0 : -1} onClick={() => onChange(tab.value)}
    onKeyDown={event => {
      const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
      if (!step) return;
      const next = tabs[(tabs.findIndex(item => item.value === value) + step + tabs.length) % tabs.length];
      onChange(next.value);
      ((event.currentTarget.parentElement?.children[tabs.indexOf(next)]) as HTMLElement | undefined)?.focus();
    }}>{tab.label}</button>)}</div>;
}

export function Slider({label, value, min, max, step = 1, format = value => formatNumber(value), onChange}: {
  label: string; value: number; min: number; max: number; step?: number; format?: (value: number) => string; onChange: (value: number) => void;
}) {
  const id = useId();
  return <span className="pk-field pk-slider">
    <span className="pk-slider-head"><label htmlFor={id}>{label}</label><strong className="pk-num">{format(value)}</strong></span>
    <input id={id} type="range" min={min} max={max} step={step} value={value} onChange={event => onChange(Number(event.target.value))}/>
  </span>;
}

export function SegmentedControl<V extends string>({label, value, options, onChange}: {
  label?: string; value: V; options: readonly Option<V>[]; onChange: (value: V) => void;
}) {
  const list = options.map(optionOf);
  return <div className="pk-segmented" role="group" aria-label={label || 'Options'}>
    {label && <span className="pk-segmented-label">{label}</span>}
    <div className="pk-segmented-track">
      {list.map(option => <button key={option.value} type="button" className="pk-segmented-btn"
        aria-pressed={option.value === value} onClick={() => onChange(option.value)}>{option.label}</button>)}
    </div>
  </div>;
}

export function Button({variant = 'secondary', size = 'md', disabled = false, onClick, children}: {
  variant?: 'primary' | 'secondary' | 'ghost'; size?: 'sm' | 'md'; disabled?: boolean; onClick: () => void; children?: ReactNode;
}) {
  return <button type="button" className={`pk-btn pk-btn-${variant} pk-btn-${size}`} disabled={disabled} onClick={onClick}>{children}</button>;
}

export type Series = {label: string; values: readonly number[]};
type TipState = {x: number; y: number; text: ReactNode} | null;
const SERIES = 7;
const HEIGHT = 240, LEFT = 52, BOTTOM = 28, TOP = 12, RIGHT = 12;

function useWidth() {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(560);
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const observer = new ResizeObserver(entries => setWidth(Math.max(240, Math.floor(entries[0].contentRect.width))));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

function ChartTooltip({tip, width}: {tip: TipState; width: number}) {
  if (!tip) return null;
  const clamped = Math.max(48, Math.min(width - 48, tip.x));
  const top = Math.max(28, tip.y);
  return <div className="pk-tooltip" role="status" style={{left: `${clamped}px`, top: `${top}px`}}>{tip.text}</div>;
}

/** Four or five round ticks that cover the data, with zero included. */
function ticks(low: number, high: number) {
  low = Math.min(0, low); high = Math.max(0, high);
  if (low === high) high = low + 1;
  const raw = (high - low) / 4, power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(factor => factor * power).find(candidate => candidate >= raw)!;
  // From the step at or below the minimum to the step at or above the maximum, so the scale covers both.
  const first = Math.floor(low / step), last = Math.ceil(high / step);
  return Array.from({length: last - first + 1}, (_, index) => Number(((first + index) * step).toPrecision(12)));
}

function Chart({labels, series, title, format = value => formatNumber(value), kind, stacked = false}: {
  labels: readonly string[]; series: readonly Series[]; title?: string; format?: (value: number) => string; kind: 'bar' | 'line' | 'area'; stacked?: boolean;
}) {
  const [ref, width] = useWidth();
  const [hidden, toggle] = useHidden();
  const [tip, setTip] = useState<TipState>(null);
  const visible = useMemo(() => series.map((item, at) => ({item, at})).filter(({at}) => !hidden.has(at)), [series, hidden]);
  const count = labels.length;
  const totals = labels.map((_, index) => visible.reduce((sum, {item}) => sum + (item.values[index] ?? 0), 0));
  const all = stacked && (kind === 'bar' || kind === 'area') ? totals : visible.flatMap(({item}) => item.values.filter(Number.isFinite));
  const marks = ticks(all.reduce((low, value) => Math.min(low, value), 0), all.reduce((high, value) => Math.max(high, value), 0));
  const low = marks[0], high = marks[marks.length - 1];
  const plot = width - LEFT - RIGHT, band = count ? plot / count : plot;
  const y = (value: number) => TOP + (HEIGHT - TOP - BOTTOM) * (1 - (value - low) / (high - low));
  const x = (index: number) => LEFT + band * index + band / 2;
  const every = Math.max(1, Math.ceil(count / Math.max(1, Math.floor(plot / 72))));
  const summary = `${title ? title + ': ' : ''}${kind === 'bar' ? 'bar' : kind === 'area' ? 'area' : 'line'} chart of ${series.map(item => item.label).join(', ')} over ${count} ${count === 1 ? 'value' : 'values'}`;
  const baseline = y(Math.max(low, Math.min(high, 0)));
  const stackedBases = useMemo(() => {
    if (!(kind === 'area' && stacked)) return null;
    const running = Array.from({length: count}, () => 0);
    return visible.map(({item}) => {
      const from = [...running];
      const to = running.map((base, idx) => base + (Number.isFinite(item.values[idx]) ? item.values[idx] : 0));
      for (let idx = 0; idx < count; idx++) running[idx] = to[idx];
      return {from, to};
    });
  }, [kind, stacked, visible, count]);
  return <figure className="pk-chart">
    {title && <figcaption>{title}</figcaption>}
    <div className="pk-chart-canvas" ref={ref}>
      <ChartTooltip tip={tip} width={width}/>
      <svg width={width} height={HEIGHT} role="img" aria-label={summary} onPointerLeave={() => setTip(null)}>
      {marks.map(mark => <g key={mark}>
        <line x1={LEFT} x2={width - RIGHT} y1={y(mark)} y2={y(mark)} className={mark === 0 ? 'pk-axis' : 'pk-grid'}/>
        <text x={LEFT - 6} y={y(mark)} dy="0.32em" textAnchor="end" className="pk-tick">{format(mark)}</text>
      </g>)}
      {labels.map((label, index) => index % every === 0 && <text key={index} x={x(index)} y={HEIGHT - 8} textAnchor="middle" className="pk-tick">
        {label.length > 14 ? label.slice(0, 13) + '…' : label}</text>)}
      {kind === 'bar' ? labels.map((label, index) => {
        let base = 0;
        const inner = Math.max(2, band * 0.72), each = stacked ? inner : inner / Math.max(1, visible.length);
        return <g key={index}>{visible.map(({item, at}, slot) => {
          const value = item.values[index] ?? 0;
          const from = stacked ? base : 0, to = stacked ? base + value : value;
          base = to;
          const left = x(index) - inner / 2 + (stacked ? 0 : each * slot);
          const barW = Math.max(1, each - 1), barY = Math.min(y(from), y(to)), barH = Math.abs(y(to) - y(from));
          const titleText = `${label} — ${item.label}: ${format(value)}`;
          const tipNode = <>{label}: <strong>{item.label}</strong> {format(value)}</>;
          return <rect key={at} x={left} width={barW} y={barY} height={barH} rx={Math.min(3, barW / 2, barH / 2)}
            className={`pk-s${at % SERIES}`}
            onPointerEnter={() => setTip({x: left + barW / 2, y: barY, text: tipNode})}
            onPointerLeave={() => setTip(null)}><title>{titleText}</title></rect>;
        })}</g>;
      }) : visible.map(({item, at}, slot) => {
        const stack = stackedBases?.[slot];
        const pts = labels.map((label, index) => {
          const raw = item.values[index];
          if (!Number.isFinite(raw)) return null;
          const pyVal = stack ? stack.to[index] : raw;
          const byVal = stack ? stack.from[index] : null;
          return [x(index), y(pyVal), raw, label, byVal !== null ? y(byVal) : baseline] as const;
        }).filter(Boolean) as readonly (readonly [number, number, number, string, number])[];
        const topPoly = pts.map(([px, py]) => `${px},${py}`).join(' ');
        const bottomPoly = [...pts].reverse().map(([px, , , , by]) => `${px},${by}`).join(' ');
        const areaPolygon = kind === 'area' && pts.length > 1 ? `${topPoly} ${bottomPoly}` : '';
        const markSize = pts.length === 1 ? 7 : count > 40 ? 4 : 6;
        const half = markSize / 2;
        return <g key={at} className={`pk-line pk-s${at % SERIES}`}>
          {areaPolygon && <polygon points={areaPolygon}
            fill={`var(--pk-s${at % SERIES})`}
            fillOpacity={stacked ? 0.24 : 0.14} stroke="none"/>}
          <polyline fill="none" points={topPoly}/>
          {pts.map(([px, py, value, label], index) => {
            const titleText = `${label} — ${item.label}: ${format(value)}`;
            const tipNode = <>{label}: <strong>{item.label}</strong> {format(value)}</>;
            return <rect key={index} x={px - half} y={py - half} width={markSize} height={markSize}
              onPointerEnter={() => setTip({x: px, y: py, text: tipNode})}
              onPointerLeave={() => setTip(null)}><title>{titleText}</title></rect>;
          })}
        </g>;
      })}
    </svg>
    </div>
    <Legend series={series} hidden={hidden} toggle={toggle}/>
  </figure>;
}

export function BarChart(props: {labels: readonly string[]; series: readonly Series[]; title?: string; stacked?: boolean; format?: (value: number) => string}) {
  return <Chart {...props} kind="bar"/>;
}

export function LineChart(props: {labels: readonly string[]; series: readonly Series[]; title?: string; format?: (value: number) => string}) {
  return <Chart {...props} kind="line"/>;
}

export function AreaChart(props: {labels: readonly string[]; series: readonly Series[]; title?: string; stacked?: boolean; format?: (value: number) => string}) {
  return <Chart {...props} kind="area"/>;
}

function donutArcPath(cx: number, cy: number, outer: number, inner: number, startAngle: number, endAngle: number) {
  const x1 = cx + outer * Math.cos(startAngle), y1 = cy + outer * Math.sin(startAngle);
  const x2 = cx + outer * Math.cos(endAngle), y2 = cy + outer * Math.sin(endAngle);
  const x3 = cx + inner * Math.cos(endAngle), y3 = cy + inner * Math.sin(endAngle);
  const x4 = cx + inner * Math.cos(startAngle), y4 = cy + inner * Math.sin(startAngle);
  const large = endAngle - startAngle > Math.PI ? 1 : 0;
  return `M ${x1} ${y1} A ${outer} ${outer} 0 ${large} 1 ${x2} ${y2} L ${x3} ${y3} A ${inner} ${inner} 0 ${large} 0 ${x4} ${y4} Z`;
}

export function DonutChart({items, title, centerLabel, centerValue, format = value => formatNumber(value)}: {
  items: readonly {label: string; value: number}[]; title?: string; centerLabel?: string; centerValue?: ReactNode; format?: (value: number) => string;
}) {
  const [hidden, toggle] = useHidden();
  const [tip, setTip] = useState<TipState>(null);
  const visible = items.map((item, at) => ({label: item.label, value: Number.isFinite(item.value) ? Math.max(0, item.value) : 0, at}))
    .filter(item => !hidden.has(item.at));
  const total = visible.reduce((sum, item) => sum + item.value, 0);
  const size = 210, cx = size / 2, cy = size / 2, outer = 88, inner = 56;
  let angle = -Math.PI / 2;
  const slices = total > 0 ? visible.filter(item => item.value > 0).map(item => {
    const share = item.value / total;
    const sweep = share * Math.PI * 2;
    const start = angle, end = angle + sweep;
    angle = end;
    const mid = (start + end) / 2, midR = (outer + inner) / 2;
    return {...item, share, start, end, full: share >= 0.9999,
      tx: cx + midR * Math.cos(mid), ty: cy + midR * Math.sin(mid),
      tipText: `${item.label}: ${format(item.value)} (${Math.round(share * 1000) / 10}%)`};
  }) : [];
  const summary = `${title ? title + ': ' : ''}donut chart of ${items.map(item => item.label).join(', ')}, total ${format(total)}`;
  return <figure className="pk-chart pk-donut">
    {title && <figcaption>{title}</figcaption>}
    <div className="pk-donut-wrap">
      <div className="pk-chart-canvas pk-donut-canvas">
        <ChartTooltip tip={tip} width={size}/>
        <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} role="img" aria-label={summary} onPointerLeave={() => setTip(null)}>
          {slices.length === 0
            ? <circle cx={cx} cy={cy} r={(outer + inner) / 2} fill="none" stroke="var(--pk-line)" strokeWidth={outer - inner}/>
            : slices.map(slice => slice.full
              ? <circle key={slice.at} cx={cx} cy={cy} r={(outer + inner) / 2}
                  className={`pk-donut-slice pk-s${slice.at % SERIES}`}
                  style={{fill: 'none', stroke: `var(--pk-s${slice.at % SERIES})`, strokeWidth: outer - inner}}
                  onPointerEnter={() => setTip({x: cx, y: cy - outer + 12, text: slice.tipText})}
                  onPointerLeave={() => setTip(null)}><title>{slice.tipText}</title></circle>
              : <path key={slice.at} d={donutArcPath(cx, cy, outer, inner, slice.start, slice.end)}
                  className={`pk-donut-slice pk-s${slice.at % SERIES}`}
                  onPointerEnter={() => setTip({x: slice.tx, y: slice.ty, text: slice.tipText})}
                  onPointerLeave={() => setTip(null)}><title>{slice.tipText}</title></path>)}
        </svg>
        <div className="pk-donut-center" aria-hidden="true">
          <strong className="pk-num">{centerValue ?? format(total)}</strong>
          {centerLabel && <span className="pk-muted pk-small">{centerLabel}</span>}
        </div>
      </div>
      <ul className="pk-legend pk-donut-legend">{items.map((item, at) => <li key={at}>
        <button type="button" className="pk-legend-item" aria-pressed={!hidden.has(at)} onClick={() => toggle(at)}>
          <span className={`pk-swatch pk-s${at % SERIES}`} aria-hidden="true"/>
          <span>{item.label}</span>
          <span className="pk-muted pk-small pk-num">{format(Number.isFinite(item.value) ? item.value : 0)}</span>
        </button>
      </li>)}</ul>
    </div>
  </figure>;
}

export function Sparkline({values, tone, label, height = 32, format = value => formatNumber(value)}: {
  values: readonly number[]; tone?: Tone; label?: string; height?: number; format?: (value: number) => string;
}) {
  const clean = values.filter(Number.isFinite);
  const w = 120, h = Math.max(20, height), pad = 3;
  const [low, high] = span(clean);
  const pts = clean.map((value, idx) => {
    const x = clean.length === 1 ? w / 2 : pad + ((w - pad * 2) * idx) / (clean.length - 1);
    const y = pad + (h - pad * 2) * (1 - (value - low) / (high - low));
    return [x, y] as const;
  });
  const color = tone === 'good' ? 'var(--pk-good)' : tone === 'warning' ? 'var(--pk-warning)'
    : tone === 'bad' ? 'var(--pk-bad)' : tone === 'neutral' ? 'var(--pk-muted)' : 'var(--pk-accent)';
  const line = pts.map(([px, py]) => `${px},${py}`).join(' ');
  const summary = clean.length
    ? `${label ? label + ': ' : ''}latest ${format(clean.at(-1)!)}, range ${format(Math.min(...clean))} to ${format(Math.max(...clean))}`
    : `${label ? label + ': ' : ''}no values`;
  return <svg className="pk-sparkline" width={w} height={h} viewBox={`0 0 ${w} ${h}`} role="img" aria-label={summary}>
    {pts.length > 1 && <polyline fill="none" stroke={color} strokeWidth="2" strokeLinecap="butt" strokeLinejoin="miter" points={line}/>}
    {pts.length > 0 && <rect x={pts.at(-1)![0] - 2.5} y={pts.at(-1)![1] - 2.5} width="5" height="5" fill={color}/>}
    <title>{summary}</title>
  </svg>;
}

/* Owner, 2026-11-03: scatter, heatmap and 3D charts, drawn in SVG like the charts above, with
 * no library: hover values, a legend, missing cells kept apart from zero, and a 3D chart that turns
 * with a drag or the arrow keys. Each chart bounds what it draws and says when it shows less. */
const POINT_LIMIT = 5000, GRID_LIMIT = 120;
const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value);

/** Round ticks over the range, without forcing zero in. */
function span(values: readonly number[]) {
  let low = Infinity, high = -Infinity;
  for (const value of values) if (Number.isFinite(value)) { low = Math.min(low, value); high = Math.max(high, value); }
  if (low === Infinity) return [0, 1] as const;
  return (low === high ? [low - 1, high + 1] : [low, high]) as readonly [number, number];
}
function axisTicks(low: number, high: number, count = 5) {
  const raw = (high - low) / Math.max(1, count - 1), power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(factor => factor * power).find(candidate => candidate >= raw)!;
  const marks: number[] = [];
  for (let mark = Math.ceil(low / step) * step; mark <= high + step * 1e-9; mark += step) marks.push(Number(mark.toPrecision(12)));
  return marks;
}
/** The axis range with a small margin, so no point sits on the frame, and the round ticks inside it. */
function domain(low: number, high: number) {
  const margin = (high - low) * 0.05, from = low - margin, to = high + margin;
  return [from, to, axisTicks(from, to).filter(mark => mark >= from && mark <= to)] as const;
}
/** A colour between the panel and a series colour; `share` is 0 to 1. */
const shade = (share: number, series = 0) =>
  `color-mix(in oklab, var(--pk-s${series}) ${Math.round(12 + 88 * Math.max(0, Math.min(1, share)))}%, var(--pk-panel))`;

function Legend({series, hidden, toggle}: {series: readonly {label: string}[]; hidden: ReadonlySet<number>; toggle: (index: number) => void}) {
  if (series.length < 2) return null;
  return <ul className="pk-legend">{series.map((item, at) => <li key={at}>
    <button type="button" className="pk-legend-item" aria-pressed={!hidden.has(at)} onClick={() => toggle(at)}>
      <span className={`pk-swatch pk-s${at % SERIES}`} aria-hidden="true"/>{item.label}</button></li>)}</ul>;
}
function useHidden() {
  const [hidden, setHidden] = useState<ReadonlySet<number>>(new Set());
  const toggle = (index: number) => setHidden(old => { const next = new Set(old); if (!next.delete(index)) next.add(index); return next; });
  return [hidden, toggle] as const;
}
function ScaleBar({low, high, format, diverging, label}: {low: number; high: number; format: (value: number) => string; diverging?: boolean; label?: string}) {
  const id = useId().replace(/:/g, '');
  const stops = diverging ? [[0, shade(1, 1)], [50, shade(0)], [100, shade(1)]] : [[0, shade(0)], [100, shade(1)]];
  return <div className="pk-scale" aria-hidden="true">
    <svg width={160} height={10}><defs><linearGradient id={`g${id}`}>{stops.map(([at, colour]) =>
      <stop key={at} offset={`${at}%`} style={{stopColor: colour as string}}/>)}</linearGradient></defs>
      <rect width={160} height={10} fill={`url(#g${id})`}/></svg>
    <span>{format(low)}</span><span>{label}</span><span>{format(high)}</span>
  </div>;
}

export type PointSeries = {label: string; x: readonly number[]; y: readonly number[]};
export function ScatterChart({series, title, xLabel, yLabel, format = value => formatNumber(value)}: {
  series: readonly PointSeries[]; title?: string; xLabel?: string; yLabel?: string; format?: (value: number) => string;
}) {
  const [ref, width] = useWidth();
  const [hidden, toggle] = useHidden();
  const [tip, setTip] = useState<TipState>(null);
  const shown = series.map(item => {
    const count = Math.min(item.x.length, item.y.length);
    const points: [number, number][] = [];
    for (let index = 0; index < count && points.length < POINT_LIMIT; index++)
      if (finite(item.x[index]) && finite(item.y[index])) points.push([item.x[index], item.y[index]]);
    return points;
  });
  const total = shown.reduce((sum, points) => sum + points.length, 0);
  const [xLow, xHigh] = span(shown.flatMap(points => points.map(point => point[0])));
  const [yLow, yHigh] = span(shown.flatMap(points => points.map(point => point[1])));
  const [xFrom, xTo, xMarks] = domain(xLow, xHigh), [yFrom, yTo, yMarks] = domain(yLow, yHigh);
  const bottom = BOTTOM + (xLabel ? 16 : 0), left = LEFT + (yLabel ? 14 : 0);
  const x = (value: number) => left + (width - left - RIGHT) * (value - xFrom) / (xTo - xFrom);
  const y = (value: number) => TOP + (HEIGHT - TOP - bottom) * (1 - (value - yFrom) / (yTo - yFrom));
  const cut = series.some((item, at) => shown[at].length < Math.min(item.x.length, item.y.length));
  const summary = `${title ? title + ': ' : ''}scatter chart of ${series.map(item => item.label).join(', ')}, ${total} points`;
  return <figure className="pk-chart">
    {title && <figcaption>{title}</figcaption>}
    <div className="pk-chart-canvas" ref={ref}>
      <ChartTooltip tip={tip} width={width}/>
      <svg width={width} height={HEIGHT} role="img" aria-label={summary} onPointerLeave={() => setTip(null)}>
      {yMarks.map(mark => <g key={'y' + mark}><line x1={left} x2={width - RIGHT} y1={y(mark)} y2={y(mark)} className="pk-grid"/>
        <text x={left - 6} y={y(mark)} dy="0.32em" textAnchor="end" className="pk-tick">{format(mark)}</text></g>)}
      {xMarks.map(mark => <g key={'x' + mark}><line y1={TOP} y2={HEIGHT - bottom} x1={x(mark)} x2={x(mark)} className="pk-grid"/>
        <text x={x(mark)} y={HEIGHT - bottom + 14} textAnchor="middle" className="pk-tick">{format(mark)}</text></g>)}
      {xLabel && <text x={(left + width - RIGHT) / 2} y={HEIGHT - 4} textAnchor="middle" className="pk-tick">{xLabel}</text>}
      {yLabel && <text transform={`translate(12 ${(TOP + HEIGHT - bottom) / 2}) rotate(-90)`} textAnchor="middle" className="pk-tick">{yLabel}</text>}
      {shown.map((points, at) => !hidden.has(at) && <g key={at} className={`pk-s${at % SERIES}`}>{points.map(([px, py], index) => {
        const cx = x(px), cy = y(py), tipText = `${series[at].label}: ${xLabel || 'x'} ${format(px)}, ${yLabel || 'y'} ${format(py)}`;
        return <circle key={index} cx={cx} cy={cy} r={total > 400 ? 2 : 3.5} className="pk-point"
          onPointerEnter={() => setTip({x: cx, y: cy, text: tipText})}
          onPointerLeave={() => setTip(null)}><title>{tipText}</title></circle>;
      })}</g>)}
    </svg>
    </div>
    <Legend series={series} hidden={hidden} toggle={toggle}/>
    {cut && <p className="pk-muted pk-small">Showing the first {POINT_LIMIT} points of each series.</p>}
  </figure>;
}

export function Heatmap({rows, columns, values, title, scale = 'sequential', min, max, format = value => formatNumber(value),
  missingLabel = 'No value', annotate}: {
  rows: readonly string[]; columns: readonly string[]; values: readonly (readonly (number | null)[])[]; title?: string;
  scale?: 'sequential' | 'diverging'; min?: number; max?: number; format?: (value: number) => string; missingLabel?: string; annotate?: boolean;
}) {
  const [ref, width] = useWidth();
  const [tip, setTip] = useState<TipState>(null);
  const rowCount = Math.min(rows.length, GRID_LIMIT), columnCount = Math.min(columns.length, GRID_LIMIT);
  const cells = values.slice(0, rowCount).flatMap(row => row.slice(0, columnCount)).filter(finite);
  const reach = Math.max(...cells.map(Math.abs), 0) || 1;
  const [low, high] = scale === 'diverging' ? [min ?? -reach, max ?? reach] : [min ?? span(cells)[0], max ?? span(cells)[1]];
  const labelWidth = Math.min(160, 8 + 7 * Math.max(0, ...rows.slice(0, rowCount).map(label => label.length)));
  const longest = Math.min(18, Math.max(0, ...columns.slice(0, columnCount).map(label => label.length)));
  const size = Math.max(10, Math.min(56, Math.floor((width - labelWidth - RIGHT) / Math.max(1, columnCount))));
  const level = longest * 7 <= size - 4, top = level ? 18 : 4 + 6 * longest;
  const height = top + size * rowCount + 4;
  const writeValues = annotate ?? (rowCount * columnCount <= 400 && size >= 28);
  const fill = (value: number) => scale === 'diverging'
    ? (value >= 0 ? shade(value / (high || 1)) : shade(value / (low || -1), 1))
    : shade((value - low) / ((high - low) || 1));
  const missing = values.slice(0, rowCount).some(row => row.slice(0, columnCount).some(value => !finite(value)));
  const summary = `${title ? title + ': ' : ''}heatmap of ${rowCount} rows by ${columnCount} columns`;
  return <figure className="pk-chart">
    {title && <figcaption>{title}</figcaption>}
    <div className="pk-chart-canvas" ref={ref}>
      <ChartTooltip tip={tip} width={width}/>
      <svg width={width} height={height} role="img" aria-label={summary} onPointerLeave={() => setTip(null)}>
      {columns.slice(0, columnCount).map((label, index) => <text key={index} className="pk-tick" textAnchor={level ? 'middle' : 'start'}
        transform={`translate(${labelWidth + size * index + size / 2} ${top - 6})${level ? '' : ' rotate(-60)'}`}>{label.length > 18 ? label.slice(0, 17) + '…' : label}</text>)}
      {rows.slice(0, rowCount).map((label, row) => <g key={row}>
        <text x={labelWidth - 6} y={top + size * row + size / 2} dy="0.32em" textAnchor="end" className="pk-tick">{label.length > 22 ? label.slice(0, 21) + '…' : label}</text>
        {columns.slice(0, columnCount).map((column, index) => {
          const value = values[row]?.[index];
          const known = finite(value);
          const rx = labelWidth + size * index, ry = top + size * row, tipText = `${label} · ${column}: ${known ? format(value) : missingLabel}`;
          return <g key={index}>
            <rect x={rx} y={ry} width={size - 1} height={size - 1}
              className={known ? 'pk-cell' : 'pk-cell pk-missing'} style={known ? {fill: fill(value)} : undefined}
              onPointerEnter={() => setTip({x: rx + size / 2, y: ry, text: tipText})}
              onPointerLeave={() => setTip(null)}>
              <title>{tipText}</title></rect>
            {writeValues && <text x={rx + size / 2} y={ry + size / 2} dy="0.32em" textAnchor="middle"
              className="pk-cell-value">{known ? format(value) : '–'}</text>}
          </g>;
        })}
      </g>)}
    </svg>
    </div>
    <div className="pk-scale-row"><ScaleBar low={low} high={high} format={format} diverging={scale === 'diverging'}/>
      {missing && <span className="pk-scale-missing"><span className="pk-swatch pk-missing" aria-hidden="true"/>{missingLabel}</span>}</div>
    {(rows.length > rowCount || columns.length > columnCount) && <p className="pk-muted pk-small">Showing the first {GRID_LIMIT} rows and columns.</p>}
  </figure>;
}

type Point3 = readonly [number, number, number];
const HEIGHT_3D = 340, YAW = -0.6, PITCH = 0.45;
/** Turn and tilt, then project: x to the right, up on screen, and depth away from the viewer. */
function project([x, y, z]: Point3, yaw: number, pitch: number) {
  const xr = x * Math.cos(yaw) - y * Math.sin(yaw), yr = x * Math.sin(yaw) + y * Math.cos(yaw);
  return {x: xr, up: yr * Math.sin(pitch) + z * Math.cos(pitch), depth: yr * Math.cos(pitch) - z * Math.sin(pitch)};
}
function useTurn() {
  const [view, setView] = useState({yaw: YAW, pitch: PITCH});
  const drag = useRef<{x: number; y: number; yaw: number; pitch: number} | null>(null);
  const turn = (yaw: number, pitch: number) => setView({yaw, pitch: Math.max(-1.5, Math.min(1.5, pitch))});
  const handlers = {
    tabIndex: 0,
    onPointerDown: (event: PointerEvent<SVGSVGElement>) => {
      // A drag turns the chart; it must not start a text selection across the labels.
      event.preventDefault();
      event.currentTarget.focus({preventScroll: true});
      drag.current = {x: event.clientX, y: event.clientY, ...view};
      event.currentTarget.setPointerCapture(event.pointerId);
    },
    onPointerMove: (event: PointerEvent<SVGSVGElement>) => {
      const start = drag.current;
      if (start) turn(start.yaw + (event.clientX - start.x) / 120, start.pitch + (event.clientY - start.y) / 120);
    },
    onPointerUp: () => { drag.current = null; },
    onKeyDown: (event: KeyboardEvent<SVGSVGElement>) => {
      const step = 0.15;
      const moves: Record<string, [number, number]> = {ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, step], ArrowDown: [0, -step]};
      if (event.key === 'Home') { event.preventDefault(); turn(YAW, PITCH); return; }
      const move = moves[event.key];
      if (move) { event.preventDefault(); turn(view.yaw + move[0], view.pitch + move[1]); }
    },
  };
  return [view, handlers] as const;
}
type Axis3 = {label?: string; low: number; high: number};
/** Data to the unit cube: each axis on its own range (`cube`), or one scale for all (`data`). */
function scaler(axes: readonly Axis3[], aspect: 'cube' | 'data') {
  const widest = Math.max(...axes.map(axis => axis.high - axis.low));
  return (value: number, at: number) => {
    const axis = axes[at], range = aspect === 'data' ? widest : axis.high - axis.low;
    return (2 * (value - (axis.low + axis.high) / 2)) / (range || 1);
  };
}
function Frame3D({axes, aspect, format, title, summary, cut, children, legend}: {
  axes: readonly Axis3[]; aspect: 'cube' | 'data'; format: (value: number) => string; title?: string; summary: string; cut?: string;
  children: (place: (point: Point3) => {x: number; y: number; depth: number}) => ReactNode; legend?: ReactNode;
}) {
  const [ref, width] = useWidth();
  const [view, handlers] = useTurn();
  const unit = scaler(axes, aspect);
  const zoom = Math.min(width, HEIGHT_3D) * 0.3;
  const place = (point: Point3) => {
    const flat = project([unit(point[0], 0), unit(point[1], 1), unit(point[2], 2)], view.yaw, view.pitch);
    return {x: width / 2 + zoom * flat.x, y: HEIGHT_3D / 2 - zoom * flat.up, depth: flat.depth};
  };
  const corner = (index: number): Point3 => [index & 1 ? axes[0].high : axes[0].low, index & 2 ? axes[1].high : axes[1].low, index & 4 ? axes[2].high : axes[2].low];
  const edges = [[0, 1], [2, 3], [4, 5], [6, 7], [0, 2], [1, 3], [4, 6], [5, 7], [0, 4], [1, 5], [2, 6], [3, 7]];
  // Each axis is labelled on the one of its four parallel edges that lies furthest out from the middle of
  // the box on screen, so its labels do not sit on the data. An end value sits just past its end of the edge.
  const middle = place([(axes[0].low + axes[0].high) / 2, (axes[1].low + axes[1].high) / 2, (axes[2].low + axes[2].high) / 2]);
  const beyond = (spot: {x: number; y: number}, from: {x: number; y: number}, distance: number) => {
    const dx = spot.x - from.x, dy = spot.y - from.y, length = Math.hypot(dx, dy) || 1;
    return {x: spot.x + dx / length * distance, y: spot.y + dy / length * distance};
  };
  const labels = axes.map((axis, at) => {
    const others = [0, 1, 2].filter(other => other !== at);
    const edges = [0, 1, 2, 3].map(choice => {
      const start = [0, 0, 0].map((_, index) => index === at ? axes[index].low
        : axes[index][(choice >> others.indexOf(index)) & 1 ? 'high' : 'low']) as [number, number, number];
      const end = [...start] as [number, number, number];
      end[at] = axis.high;
      const low = place(start), high = place(end), mid = {x: (low.x + high.x) / 2, y: (low.y + high.y) / 2};
      return {low, high, mid, reach: Math.hypot(mid.x - middle.x, mid.y - middle.y) - (low.depth + high.depth)};
    });
    const {low, high, mid} = edges.reduce((best, edge) => edge.reach > best.reach ? edge : best);
    return {at, low: beyond(low, high, 12), high: beyond(high, low, 12), name: beyond(mid, middle, 22)};
  });
  return <figure className="pk-chart pk-chart-3d">
    {title && <figcaption>{title}</figcaption>}
    <div className="pk-chart-canvas" ref={ref}>
      <svg width={width} height={HEIGHT_3D} role="img" aria-label={`${summary}. Drag or use the arrow keys to turn it; Home resets the view.`} {...handlers}>
        {edges.map(([from, to], index) => { const a = place(corner(from)), b = place(corner(to));
          return <line key={index} x1={a.x} y1={a.y} x2={b.x} y2={b.y} className="pk-grid"/>; })}
        {children(place)}
        {labels.map(({at, low, high, name}) => <g key={at} className="pk-tick">
          <text x={low.x} y={low.y} dy="0.32em" textAnchor="middle">{format(axes[at].low)}</text>
          <text x={high.x} y={high.y} dy="0.32em" textAnchor="middle">{format(axes[at].high)}</text>
          <text x={name.x} y={name.y} dy="0.32em" textAnchor="middle" className="pk-axis-label">{axes[at].label || ['x', 'y', 'z'][at]}</text>
        </g>)}
      </svg>
    </div>
    {legend}
    <p className="pk-muted pk-small">{aspect === 'data' ? 'Axes share one scale.' : 'Each axis is scaled to fill the box.'} Drag or use the arrow keys to turn the chart.</p>
    {cut && <p className="pk-muted pk-small">{cut}</p>}
  </figure>;
}

export type PointSeries3D = {label: string; x: readonly number[]; y: readonly number[]; z: readonly number[]};
export function Scatter3D({series, title, xLabel, yLabel, zLabel, aspect = 'cube', format = value => formatNumber(value)}: {
  series: readonly PointSeries3D[]; title?: string; xLabel?: string; yLabel?: string; zLabel?: string; aspect?: 'cube' | 'data';
  format?: (value: number) => string;
}) {
  const [hidden, toggle] = useHidden();
  const shown = series.map(item => {
    const count = Math.min(item.x.length, item.y.length, item.z.length), points: Point3[] = [];
    for (let index = 0; index < count && points.length < POINT_LIMIT; index++)
      if (finite(item.x[index]) && finite(item.y[index]) && finite(item.z[index])) points.push([item.x[index], item.y[index], item.z[index]]);
    return points;
  });
  const all = shown.flat();
  const axes = [0, 1, 2].map(at => { const [low, high] = span(all.map(point => point[at])); return {label: [xLabel, yLabel, zLabel][at], low, high}; });
  const cut = series.some((item, at) => shown[at].length < Math.min(item.x.length, item.y.length, item.z.length))
    ? `Showing the first ${POINT_LIMIT} points of each series.` : undefined;
  return <Frame3D axes={axes} aspect={aspect} format={format} title={title} cut={cut}
    summary={`${title ? title + ': ' : ''}3D scatter chart of ${series.map(item => item.label).join(', ')}, ${all.length} points`}
    legend={<Legend series={series} hidden={hidden} toggle={toggle}/>}>
    {place => shown.flatMap((points, at) => hidden.has(at) ? [] : points.map(point => ({at, point, spot: place(point)})))
      .sort((a, b) => b.spot.depth - a.spot.depth)
      .map(({at, point, spot}, index) => <circle key={index} cx={spot.x} cy={spot.y} r={all.length > 400 ? 2 : 3.5} className={`pk-point pk-s${at % SERIES}`}>
        <title>{`${series[at].label}: ${xLabel || 'x'} ${format(point[0])}, ${yLabel || 'y'} ${format(point[1])}, ${zLabel || 'z'} ${format(point[2])}`}</title>
      </circle>)}
  </Frame3D>;
}

export function Surface3D({x, y, z, title, xLabel, yLabel, zLabel, aspect = 'cube', format = value => formatNumber(value)}: {
  x: readonly number[]; y: readonly number[]; z: readonly (readonly (number | null)[])[]; title?: string; xLabel?: string; yLabel?: string;
  zLabel?: string; aspect?: 'cube' | 'data'; format?: (value: number) => string;
}) {
  const columns = Math.min(x.length, GRID_LIMIT), rows = Math.min(y.length, z.length, GRID_LIMIT);
  const at = (row: number, column: number) => z[row]?.[column];
  const values = Array.from({length: rows}, (_, row) => Array.from({length: columns}, (_, column) => at(row, column))).flat().filter(finite);
  const [zLow, zHigh] = span(values);
  const axes = [{label: xLabel, ...pair(span(x.slice(0, columns)))}, {label: yLabel, ...pair(span(y.slice(0, rows)))}, {label: zLabel, low: zLow, high: zHigh}];
  const missing = values.length < rows * columns;
  const cut = x.length > columns || y.length > rows ? `Showing the first ${GRID_LIMIT} by ${GRID_LIMIT} grid points.` : undefined;
  return <Frame3D axes={axes} aspect={aspect} format={format} title={title} cut={cut}
    summary={`${title ? title + ': ' : ''}3D surface over a ${columns} by ${rows} grid, ${zLabel || 'z'} from ${format(zLow)} to ${format(zHigh)}`}
    legend={<div className="pk-scale-row"><ScaleBar low={zLow} high={zHigh} format={format} label={zLabel}/>
      {missing && <span className="pk-scale-missing"><span className="pk-swatch pk-missing" aria-hidden="true"/>Gaps are cells without a value</span>}</div>}>
    {place => {
      const quads: {depth: number; points: string; mean: number; label: string}[] = [];
      for (let row = 0; row + 1 < rows; row++) for (let column = 0; column + 1 < columns; column++) {
        const corners = [[row, column], [row, column + 1], [row + 1, column + 1], [row + 1, column]] as const;
        const heights = corners.map(([r, c]) => at(r, c));
        if (!heights.every(finite)) continue;
        const spots = corners.map(([r, c], index) => place([x[c], y[r], heights[index] as number]));
        const mean = (heights as number[]).reduce((sum, value) => sum + value, 0) / 4;
        quads.push({depth: spots.reduce((sum, spot) => sum + spot.depth, 0) / 4, points: spots.map(spot => `${spot.x},${spot.y}`).join(' '), mean,
          label: `${xLabel || 'x'} ${format(x[column])}–${format(x[column + 1])}, ${yLabel || 'y'} ${format(y[row])}–${format(y[row + 1])}: mean ${zLabel || 'z'} ${format(mean)}`});
      }
      return quads.sort((a, b) => b.depth - a.depth).map((quad, index) =>
        <polygon key={index} points={quad.points} className="pk-face" style={{fill: shade((quad.mean - zLow) / ((zHigh - zLow) || 1))}}><title>{quad.label}</title></polygon>);
    }}
  </Frame3D>;
}
function pair([low, high]: readonly [number, number]) { return {low, high}; }
