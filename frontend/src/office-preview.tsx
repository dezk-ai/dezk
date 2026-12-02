/* Read-only previews of Word (.docx) and Excel (.xlsx) files, wherever a file
 * preview shows (Files viewer, live file pane, chat files). The file is untrusted. The parser
 * libraries load only for such a file, in a module Web Worker with a time limit (office-worker.ts).
 * A document comes back as HTML, which the page parses as an inert document and rebuilds from an
 * allowlist of plain elements: no style, class, id or event attribute stays, an image stays only
 * as a raster data: URL from the package, and a link stays only for an http, https or mailto
 * address and opens only on a click, in a new tab without an opener or referrer. A workbook comes
 * back as cell text, which React writes as text. These are application guards in the page; the
 * browser's worker, its inert parser and its image rules are the browser's controls. */
import {useEffect, useRef, useState} from 'react';
import {chatAsset} from './markdown-document';
import {columnName, COLUMN_LIMIT, FILE_LIMIT, MALFORMED, officeKind, TIME_LIMIT, TOO_LARGE,
  type Answer, type OfficeKind, type Parsed, type Sheet} from './office-limits';

declare const __OFFICE_WORKER__: string;

/** Parse in a new worker, which ends when it answers, fails, or runs out of time. */
export function parseOffice(kind: OfficeKind, data: ArrayBuffer): {result: Promise<Answer>; cancel: () => void} {
  if (data.byteLength > FILE_LIMIT) return {result: Promise.resolve({ok: false, reason: 'large'}), cancel: () => {}};
  let worker: Worker | null = null, timer = 0;
  let settle: (answer: Answer) => void = () => {};
  const result = new Promise<Answer>(resolve => {
    settle = answer => {
      clearTimeout(timer); worker?.terminate(); worker = null;
      settle = () => {};
      resolve(answer);
    };
  });
  try {
    worker = new Worker(chatAsset(__OFFICE_WORKER__), {type: 'module', name: 'office-preview'});
    timer = window.setTimeout(() => settle({ok: false, reason: 'large'}), TIME_LIMIT);
    worker.onmessage = event => settle(event.data as Answer);
    worker.onerror = event => { event.preventDefault(); settle({ok: false, reason: 'malformed'}); };
    worker.onmessageerror = () => settle({ok: false, reason: 'malformed'});
    const copy = data.slice(0);
    worker.postMessage({kind, data: copy}, [copy]);
  } catch (_) {
    settle({ok: false, reason: 'malformed'});
  }
  return {result, cancel: () => settle({ok: false, reason: 'malformed'})};
}

/* The rebuild of a converted document. Each element is made anew by this page; an element not
 * listed keeps only its children, and the listed dropped ones lose their content too. */
const KEPT = new Set(['p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'table', 'thead', 'tbody', 'tfoot', 'tr',
  'th', 'td', 'blockquote', 'pre', 'code', 'strong', 'b', 'em', 'i', 'u', 's', 'del', 'sup', 'sub', 'br', 'hr']);
const DROPPED = new Set(['script', 'style', 'template', 'noscript', 'iframe', 'frame', 'object', 'embed', 'svg', 'math',
  'link', 'meta', 'base', 'form', 'input', 'button', 'select', 'textarea', 'video', 'audio', 'source', 'picture']);
const IMAGE = /^data:image\/(?:png|jpeg|gif|webp|bmp);base64,[A-Za-z0-9+/]+={0,2}$/;
const DEPTH = 64;

export function safeLink(href: string): string | null {
  try {
    const url = new URL(href);
    if (!['http:', 'https:', 'mailto:'].includes(url.protocol) || url.username || url.password) return null;
    return url.href;
  } catch (_) { return null; }
}

function span(value: string | null) {
  const number = Number(value);
  return Number.isInteger(number) && number > 1 && number <= 1000 ? String(number) : null;
}

function rebuild(from: Node, to: Node, depth: number) {
  for (const node of from.childNodes) {
    if (node.nodeType === Node.TEXT_NODE) { to.appendChild(document.createTextNode(node.nodeValue || '')); continue; }
    if (node.nodeType !== Node.ELEMENT_NODE) continue;
    const source = node as Element, tag = source.localName.toLowerCase();
    if (DROPPED.has(tag)) continue;
    if (depth > DEPTH) { to.appendChild(document.createTextNode(source.textContent || '')); continue; }
    if (tag === 'img') {
      const src = source.getAttribute('src') || '', alt = (source.getAttribute('alt') || '').trim().slice(0, 200);
      if (IMAGE.test(src)) {
        const image = document.createElement('img');
        image.className = 'office-image'; image.src = src; image.alt = alt; image.decoding = 'async';
        image.referrerPolicy = 'no-referrer';
        to.appendChild(image);
      } else {
        const missing = document.createElement('span');
        missing.className = 'md-image'; missing.textContent = alt ? `[image: ${alt}]` : '[image]';
        to.appendChild(missing);
      }
      continue;
    }
    if (tag === 'a') {
      const href = safeLink(source.getAttribute('href') || '');
      if (!href) { rebuild(source, to, depth + 1); continue; }
      const link = document.createElement('a');
      link.href = href; link.target = '_blank'; link.rel = 'noopener noreferrer'; link.referrerPolicy = 'no-referrer';
      rebuild(source, link, depth + 1);
      to.appendChild(link);
      continue;
    }
    if (!KEPT.has(tag)) { rebuild(source, to, depth + 1); continue; }
    const element = document.createElement(tag);
    if (tag === 'td' || tag === 'th') {
      for (const name of ['colspan', 'rowspan']) {
        const value = span(source.getAttribute(name));
        if (value) element.setAttribute(name, value);
      }
    }
    rebuild(source, element, depth + 1);
    if (tag === 'table') {
      element.className = 'md-table';
      const wrap = document.createElement('div');
      wrap.className = 'md-wrap';
      wrap.appendChild(element);
      to.appendChild(wrap);
    } else to.appendChild(element);
  }
}

/** A converted document as nodes of this page, made only from the allowlist. */
export function documentNodes(html: string): DocumentFragment {
  // An inert document: parsing it runs no script and loads nothing.
  const parsed = new DOMParser().parseFromString(html, 'text/html');
  const fragment = document.createDocumentFragment();
  rebuild(parsed.body, fragment, 0);
  return fragment;
}

function Document({html, title}: {html: string; title: string}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => { ref.current!.replaceChildren(documentNodes(html)); }, [html]);
  return <div ref={ref} className="file-preview-text md-doc office-doc" role="document" aria-label={`${title}, document preview`}/>;
}

const ROW_PAGE = 500;

function Grid({sheet}: {sheet: Sheet}) {
  const [limit, setLimit] = useState(ROW_PAGE);
  const shown = Math.min(sheet.rows.length, limit);
  let width = 0;
  for (const row of sheet.rows) width = Math.max(width, row.length);
  for (const [r1, , , c2] of sheet.merges) if (r1 < shown) width = Math.max(width, c2 + 1);
  // A merged range draws as its first cell; the cells it covers are not drawn.
  const origin = new Map<number, [number, number]>(), covered = new Set<number>();
  const key = (r: number, c: number) => r * 1000 + c;
  for (const [r1, c1, r2, c2] of sheet.merges) {
    if (r1 >= shown) continue;
    const bottom = Math.min(r2, shown - 1);
    origin.set(key(r1, c1), [bottom - r1 + 1, c2 - c1 + 1]);
    for (let r = r1; r <= bottom; r++) for (let c = c1; c <= c2; c++) if (r !== r1 || c !== c1) covered.add(key(r, c));
  }
  const columns = Array.from({length: width}, (_, c) => c);
  if (!sheet.rows.length) return <p className="muted file-preview-note">This sheet is empty.</p>;
  return <>
    <div className="file-preview-table office-grid" tabIndex={0} role="region" aria-label={`Sheet ${sheet.name}`}>
      <table>
        <thead><tr><th className="office-corner" aria-hidden="true"/>{columns.map(c => <th key={c} scope="col">{columnName(c)}</th>)}</tr></thead>
        <tbody>{sheet.rows.slice(0, shown).map((row, r) => <tr key={r}><th scope="row" className="num">{r + 1}</th>
          {columns.map(c => {
            if (covered.has(key(r, c))) return null;
            const merge = origin.get(key(r, c));
            return <td key={c} rowSpan={merge && merge[0] > 1 ? merge[0] : undefined} colSpan={merge && merge[1] > 1 ? merge[1] : undefined}>{row[c] ?? ''}</td>;
          })}</tr>)}</tbody>
      </table>
    </div>
    {shown < sheet.rows.length && <p className="file-preview-note office-more">
      <button type="button" className="secondary small-button" onClick={() => setLimit(limit + ROW_PAGE * 4)}>Show more rows</button></p>}
    {(shown < sheet.totalRows || sheet.totalColumns > COLUMN_LIMIT) && <p className="muted file-preview-note">
      {shown < sheet.totalRows && `Showing the first ${shown.toLocaleString('en-US')} of ${sheet.totalRows.toLocaleString('en-US')} rows. `}
      {sheet.totalColumns > COLUMN_LIMIT && `Showing the first ${COLUMN_LIMIT} of ${sheet.totalColumns.toLocaleString('en-US')} columns. `}
      Download the file for the rest.</p>}
  </>;
}

function Workbook({sheets, totalSheets, title}: {sheets: Sheet[]; totalSheets: number; title: string}) {
  const [active, setActive] = useState(0);
  const index = Math.min(active, Math.max(0, sheets.length - 1));
  const sheet = sheets[index];
  const tabs = useRef<HTMLDivElement>(null);
  const move = (event: React.KeyboardEvent) => {
    const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const next = (index + step + sheets.length) % sheets.length;
    setActive(next);
    tabs.current?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[next]?.focus();
  };
  if (!sheet) return <p className="muted file-preview-note">This workbook has no sheets.</p>;
  return <>
    <div ref={tabs} className="office-tabs" role="tablist" aria-label={`Sheets in ${title}`} onKeyDown={move}>
      {sheets.map((item, i) => <button key={i} type="button" role="tab" aria-selected={i === index} tabIndex={i === index ? 0 : -1}
        className={'office-tab' + (i === index ? ' active' : '')} onClick={() => setActive(i)}>{item.name}{item.hidden ? ' (hidden)' : ''}</button>)}
    </div>
    <Grid key={index} sheet={sheet}/>
    {totalSheets > sheets.length && <p className="muted file-preview-note">Showing the first {sheets.length} of {totalSheets} sheets. Download the file for the rest.</p>}
  </>;
}

type State = {status: 'loading'} | {status: 'done'; value: Parsed} | {status: 'failed'; message: string};

/** A .docx or .xlsx preview. A live refresh keeps the earlier preview until the new one is ready. */
export function OfficePreview({blob, type, title}: {blob: Blob; type: string; title: string}) {
  const kind = officeKind(type)!;
  const [state, setState] = useState<State>({status: 'loading'});
  useEffect(() => {
    let stop = () => {}, live = true;
    if (blob.size > FILE_LIMIT) { setState({status: 'failed', message: TOO_LARGE}); return; }
    void blob.arrayBuffer().then(data => {
      if (!live) return;
      const run = parseOffice(kind, data);
      stop = run.cancel;
      return run.result.then(answer => {
        if (!live) return;
        setState(answer.ok ? {status: 'done', value: answer.value} : {status: 'failed', message: answer.reason === 'large' ? TOO_LARGE : MALFORMED});
      });
    }, () => { if (live) setState({status: 'failed', message: MALFORMED}); });
    return () => { live = false; stop(); };
  }, [blob, kind]);
  if (state.status === 'failed') return <p className="muted file-preview-note office-message" role="status">{state.message}</p>;
  if (state.status === 'loading') return <p className="muted" role="status">{kind === 'docx' ? 'Reading the document…' : 'Reading the workbook…'}</p>;
  const value = state.value;
  return value.kind === 'docx' ? <Document html={value.html} title={title}/> : <Workbook sheets={value.sheets} totalSheets={value.totalSheets} title={title}/>;
}
