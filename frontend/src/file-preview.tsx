/* ADR 0145: a file a bot showed, or one the member attached, previewed in the
 * chat. The edge answers with opaque bytes and the host's type; the page
 * renders each type only in its safe form and never as a page of this origin:
 * images as images (SVG included, so its scripts never run), text through the
 * page's own renderer, HTML in a frame sandboxed without scripts, forms or
 * same-origin, a PDF in the browser's own PDF viewer where it has one (issue
 * An internal issue), Word and Excel files through a parser worker and an allowlist (issue
 * An internal issue, office-preview.tsx), and everything else as a download. These are
 * application guards in the page; the frame sandbox, the PDF viewer and the
 * worker are the browser's controls. Source code, plain text and JSON show as a code preview
 * with line numbers and highlighting (code-preview.tsx); HTML and Markdown also
 * offer their source. */
import {useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore} from 'react';
import {createPortal} from 'react-dom';
import {CodeView, decorateCode} from './code-preview';
import {CHAR_LIMIT, FORMAT_DEPTH, languageOf} from './code-languages';
import {ControlIcon, type ControlIconName} from './control-icons';
import {drawDiagrams, markdownDocument} from './markdown-document';
import {startDownload, type DownloadStatus} from './download-feedback';
import {OfficePreview} from './office-preview';
import {DOCX, officeKind, XLS, XLSX} from './office-limits';
import {PAGE, PagePreview, PublishPage, RunningHtml, ShareFile, useFollowed, usePagePublishing, usePagesAllowed, useFileSharing, useShareVersion, validPageText, type Follow, type SharedFileData} from './page-preview';

// ADR 0178: a file shown from 2026-10-18 names its workspace path and when it was shown.
// `of` marks the PDF that the computer rendered from the shown deck with that id.
export type ShownFile = {id: string; name: string; title: string; type: string; size: number; path?: string; created?: number; of?: string};
// ADR 0145 as amended by ADR 0178: a room folder file, with the post whose chip asks for it.
export type FileSource = {conversation: string; message: string; file: string} | {attachment: string}
  | {room: string; name: string; post?: string};
export type Reader = (values: FileSource, progress?: (received: number, total: number | null) => void) => Promise<{data: ArrayBuffer; type: string; name: string}>;
export type Loaded = {url: string; blob: Blob; type: string; name: string; text?: string};

export const TEXT_LIMIT = 256 * 1024;
const CSV_ROWS = 200, CSV_COLUMNS = 30;
const AUTO_PREVIEW = 2 * 1024 * 1024;
const IMAGES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/svg+xml', 'image/avif', 'image/bmp', 'image/x-icon'];
// Video and audio play in the browser's own controls, never on their own.
const VIDEOS = ['video/mp4', 'video/quicktime', 'video/webm', 'video/ogg'];
const AUDIOS = ['audio/mpeg', 'audio/mp4', 'audio/aac', 'audio/wav', 'audio/flac', 'audio/ogg', 'audio/webm'];
const TSV = 'text/tab-separated-values';
// The deck types whose slides render as a PDF in the computer.
export const DECKS = ['application/vnd.openxmlformats-officedocument.presentationml.presentation', 'application/vnd.ms-powerpoint',
  'application/vnd.oasis.opendocument.presentation'];
export const TEXTS = ['text/markdown', 'text/csv', TSV, 'application/json', 'text/plain', 'text/html'];
const LABELS: Record<string, string> = {
  'image/png': 'PNG image', 'image/jpeg': 'JPEG image', 'image/gif': 'GIF image', 'image/webp': 'WebP image',
  'image/svg+xml': 'SVG image', 'application/pdf': 'PDF', 'text/html': 'HTML page', 'text/markdown': 'Markdown',
  'text/csv': 'CSV', 'application/json': 'JSON', 'text/plain': 'Text', 'application/octet-stream': 'File',
  [DOCX]: 'Word document', [XLSX]: 'Excel workbook', [XLS]: 'Excel workbook',
  // A deck downloads; the bot that shows one also shows its PDF.
  [DECKS[0]]: 'PowerPoint presentation', [DECKS[1]]: 'PowerPoint presentation', [DECKS[2]]: 'OpenDocument presentation',
  'image/avif': 'AVIF image', 'image/bmp': 'BMP image', 'image/x-icon': 'Icon', [TSV]: 'TSV',
  'video/mp4': 'MP4 video', 'video/quicktime': 'QuickTime video', 'video/webm': 'WebM video', 'video/ogg': 'Ogg video',
  'audio/mpeg': 'MP3 audio', 'audio/mp4': 'MPEG-4 audio', 'audio/aac': 'AAC audio', 'audio/wav': 'WAV audio',
  'audio/flac': 'FLAC audio', 'audio/ogg': 'Ogg audio', 'audio/webm': 'WebM audio',
  // ADR 0224: a checked page package, run only in the page frame.
  [PAGE]: 'Interactive artifact',
};
export const fileTypeLabel = (type: string) => LABELS[type] || (type ? 'File' : '');
// A page the bot wrote loads nothing from the network and runs nothing.
const FRAME_POLICY = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; style-src \'unsafe-inline\'; font-src data:">';

const PDF = 'application/pdf';
// The browser's built-in viewer gives page count, page navigation, zoom and fit
// to width, and renders pages as they are reached. Without one, a PDF keeps its
// Open and Download controls.
const pdfViewer = () => typeof navigator !== 'undefined' && navigator.pdfViewerEnabled === true;
const media = (type: string) => VIDEOS.includes(type) || AUDIOS.includes(type);
export const previewable = (type: string) => IMAGES.includes(type) || TEXTS.includes(type) || type === PDF && pdfViewer()
  || officeKind(type) !== null || media(type) || type === PAGE;
export const sizeLabel = (size: number) => size < 1024 ? `${size} B` : size < 1024 * 1024
  ? `${(size / 1024).toFixed(size < 10240 ? 1 : 0)} KiB` : `${(size / 1024 / 1024).toFixed(1)} MiB`;

export async function read(source: FileSource, progress?: (received: number, total: number | null) => void,
  reader: Reader | undefined = window.platformFileRead): Promise<Loaded> {
  if (!reader) throw new Error('Files are not available on this page.');
  return previewBytes(await reader(source, progress));
}

const SVG = 'image/svg+xml';

/** An SVG preview is a data URL, never a blob URL. A blob URL has this page's origin, so an SVG opened
 * from it in its own tab would be a document of the platform origin, which the page policy lets load script
 * from any same-origin path (an app's too). A data URL has an opaque origin, and browsers do not open one as
 * a top-level page. An SVG over the preview size is shown as text. */
function svgDataUrl(data: ArrayBuffer): string {
  if (data.byteLength > AUTO_PREVIEW) return URL.createObjectURL(new Blob([data], {type: 'text/plain'}));
  const bytes = new Uint8Array(data);
  let binary = '';
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return 'data:image/svg+xml;base64,' + btoa(binary);
}

/** Safe preview construction shared by stored chat files and current VM reads. */
export function previewBytes({data, type, name}: {data: ArrayBuffer; type: string; name: string}): Loaded {
  const loaded: Loaded = {type, name,
    // The preview's own typed copy, and an opaque one the download link saves.
    url: type === SVG ? svgDataUrl(data)
      : URL.createObjectURL(new Blob([data], {type: IMAGES.includes(type) || type === 'application/pdf' || media(type) ? type : 'text/plain'})),
    blob: new Blob([data], {type: 'application/octet-stream'})};
  if (TEXTS.includes(type)) loaded.text = new TextDecoder('utf-8', {fatal: false}).decode(data.slice(0, TEXT_LIMIT));
  // ADR 0224: a page needs its whole package; a shown file is at most 20 MiB.
  if (type === PAGE) loaded.text = new TextDecoder('utf-8', {fatal: false}).decode(data);
  return loaded;
}

/** A CSV table, or with a tab a TSV table, which has no quoting. */
function csvRows(text: string, separator = ',') {
  const rows: string[][] = [];
  let row: string[] = [], cell = '', quoted = false;
  for (let i = 0; i < text.length && rows.length < CSV_ROWS; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; }
      else if (c === '"') quoted = false;
      else cell += c;
    } else if (c === '"' && separator === ',') quoted = true;
    else if (c === separator) { row.push(cell); cell = ''; }
    else if (c === '\n' || c === '\r') {
      if (c === '\r' && text[i + 1] === '\n') i++;
      row.push(cell); rows.push(row.slice(0, CSV_COLUMNS)); row = []; cell = '';
    } else cell += c;
  }
  if ((cell || row.length) && rows.length < CSV_ROWS) { row.push(cell); rows.push(row.slice(0, CSV_COLUMNS)); }
  return rows;
}

/* A Markdown file renders as a document (headings, rules, lists, quotes, code, safe links
 * and tables), built as nodes; chat answers keep their own smaller renderer. Mermaid blocks
 * draw as diagrams, which keep their earlier image while a live refresh draws again. */
function Markdown({text}: {text: string}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const root = ref.current!, previous = [...root.querySelectorAll<HTMLElement>('.md-diagram')];
    root.replaceChildren(markdownDocument(text));
    const stopDrawing = drawDiagrams(root, previous), stopCode = decorateCode(root);
    return () => { stopDrawing?.(); stopCode(); };
  }, [text]);
  return <div ref={ref} className="file-preview-text md-doc"/>;
}

function ImagePreview({url, title}: {url: string; title: string}) {
  const [canvas, setCanvas] = useState<'light' | 'dark'>('light');
  return <div className="file-preview-image-wrap" data-canvas={canvas}>
    <div className="file-preview-image-bar">
      <span className="file-view-switch" role="group" aria-label="Image canvas">
        <button type="button" className="quiet small-button" aria-pressed={canvas === 'light'} onClick={() => setCanvas('light')}>Light</button>
        <button type="button" className="quiet small-button" aria-pressed={canvas === 'dark'} onClick={() => setCanvas('dark')}>Dark</button>
      </span>
    </div>
    <img className="file-preview-image" src={url} alt={title}/>
  </div>;
}

function PdfPreview({url, title}: {url: string; title: string}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [large, setLarge] = useState(false);
  const close = () => { dialog.current?.close(); setLarge(false); };
  useEffect(() => { if (large) dialog.current?.showModal(); }, [large]);
  // One viewer at a time, so a large document is laid out once.
  return <>
    {!large && <iframe className="file-preview-pdf" src={url} title={`${title}, PDF preview`}/>}
    <p className="file-preview-pdf-actions"><button type="button" className="secondary" onClick={() => setLarge(true)}>Larger view</button></p>
    <dialog ref={dialog} className="file-preview-pdf-dialog" aria-label={`${title}, larger view`} onClose={() => setLarge(false)}>
      <header><strong>{title}</strong><button type="button" className="secondary" onClick={close}>Close</button></header>
      {large && <iframe className="file-preview-pdf-large" src={url} title={`${title}, PDF larger view`}/>}
    </dialog>
  </>;
}

/** A JSON file formatted, or as written when it does not parse, nests deeper than FORMAT_DEPTH,
 * or could grow past CHAR_LIMIT: formatting deep nesting grows the text by the square of its depth.
 * The bound is checked before formatting, so the work stays bounded too. */
function formattedJson(text: string): string {
  let depth = 0, deepest = 0, quoted = false, breaks = 0;
  for (let i = 0; i < text.length; i++) {
    const c = text.charCodeAt(i);
    if (quoted) { if (c === 92) i++; else if (c === 34) quoted = false; }
    else if (c === 34) quoted = true;
    else if (c === 91 || c === 123) { breaks++; if (++depth > deepest) deepest = depth; }
    else if (c === 93 || c === 125) { breaks++; depth--; }
    else if (c === 44) breaks++;
  }
  // Each line break adds at most its indentation: the formatted text cannot be longer than this.
  if (deepest > FORMAT_DEPTH || text.length + breaks * (2 * deepest + 1) > 4 * CHAR_LIMIT) return text;
  try {
    const pretty = JSON.stringify(JSON.parse(text), null, 2);
    return pretty.length > CHAR_LIMIT ? text : pretty;
  } catch (_) { return text; }
}

/* The view choices of recent files, for this page only, so a new version, a tab switch
 * or the Changes view does not lose them. The member's choices and the automatic Source of a marked
 * pane are kept apart; a choice wins over the automatic value. Each list keeps its 64 most recently
 * used entries. Every mounted preview reads the lists through useSyncExternalStore and redraws when
 * their own file's view changes. Callers scope the key: a chat card by its file, a pane by its
 * conversation and path, the Files viewer by its path (a page shows the one computer of its member
 * and company; switching company loads a new page). */
const chosenViews = new Map<string, boolean>(), autoViews = new Map<string, boolean>();
const viewListeners = new Set<() => void>();
function keep(list: Map<string, boolean>, key: string, value: boolean) {
  list.delete(key); list.set(key, value);
  while (list.size > 64) list.delete(list.keys().next().value!);
  for (const listener of viewListeners) listener();
}
const subscribeViews = (listener: () => void) => { viewListeners.add(listener); return () => { viewListeners.delete(listener); }; };
/** One file's view: 'chosen' or 'auto' with its value, or '' when none is kept. A string, so a
 * preview redraws only when its own file's view changes. */
const viewOf = (identity: string) => chosenViews.has(identity) ? 'chosen:' + chosenViews.get(identity)
  : autoViews.has(identity) ? 'auto:' + autoViews.get(identity) : '';

/* HTML and Markdown show as a page or a document first, and offer their source. A file
 * that the host typed as HTML but that is named in another language (XML, PHP) shows its source first. */
/** An HTML file that shows nothing without its scripts, such as a Plotly chart. DOMParser
 * builds an inert document: it runs no script and loads nothing. */
export function needsScripts(text: string) {
  if (!/<script[\s>]/i.test(text)) return false;
  const {body} = new DOMParser().parseFromString(text, 'text/html');
  body.querySelectorAll('script, style, noscript, template').forEach(node => node.remove());
  return !body.textContent?.trim() && !body.querySelector('img, svg, table, video, audio');
}

function ViewSwitch({source, setSource, page}: {source: boolean; setSource: (value: boolean) => void; page: string}) {
  return <div className="file-view-switch" role="group" aria-label="View">
    <button type="button" className="quiet small-button" aria-pressed={!source} onClick={() => setSource(false)}>{page}</button>
    <button type="button" className="quiet small-button" aria-pressed={source} onClick={() => setSource(true)}>Source</button>
  </div>;
}

export function Preview({loaded, title, truncated, marked, sourceWhileMarked = false, identity: place, room = false, publishRequested = false, follow, reading = false, runs, viewSlot, hideShare = false}: {loaded: Loaded; title: string;
  truncated: boolean; marked?: number[]; sourceWhileMarked?: boolean; identity: string; room?: boolean; publishRequested?: boolean; follow?: Follow; reading?: boolean; runs?: boolean;
  /** Owner 2026-11-16: in a pane, the view switch sits in the pane's tools row, not on a row of its own. */
  viewSlot?: HTMLElement | null;
  hideShare?: boolean}) {
  const {type, url, text = ''} = loaded;
  const language = languageOf(loaded.name);
  const pretty = useMemo(() => type === 'application/json' && !truncated ? formattedJson(text) : text, [type, text, truncated]);
  const scriptOnly = useMemo(() => type === 'text/html' && needsScripts(text), [type, text]);
  // An HTML file runs in the run frame; the whole file goes to the frame, not the preview's first part.
  // Owner, 2026-11-13: it runs at once, with no Run this page, also in a room. Only the company
  // control stops it. A shared file has no company shell, so its caller says whether it runs (`runs`).
  const pagesAllowed = usePagesAllowed();
  const canRun = type === 'text/html' && (runs ?? pagesAllowed) && /<script[\s>]|\son[a-z]+\s*=/i.test(text);
  const [run, setRun] = useState<{identity: string; html: string; blob: Blob} | null>(null);
  const [closed, setClosed] = useState('');
  /* The view choice (page, document, table or formatted, or Source) belongs to one file: the
   * key that the caller gives (it scopes the key to its place), with its type. Another file
   * starts on its own default view. In a file pane, when a newer version's changed lines are
   * marked, a file on its default view moves to Source, which shows the marks, and stays there;
   * a view that the member chose stays. The Files viewer keeps the member's view, and marks a
   * source view only. */
  const identity = place + '\0' + type;
  const view = useSyncExternalStore(subscribeViews, () => viewOf(identity));
  const switchable = type === 'text/html' || type === 'text/markdown' || type === 'text/csv' || type === TSV || type === 'application/json' && pretty !== text;
  const marking = sourceWhileMarked && switchable && !!marked?.length;
  useEffect(() => {
    if (marking && !chosenViews.has(identity) && !autoViews.has(identity)) keep(autoViews, identity, true);
    else if (chosenViews.has(identity)) {
      // Recently used: moved to the end of the list, with no change to tell anyone about.
      const value = chosenViews.get(identity)!;
      chosenViews.delete(identity); chosenViews.set(identity, value);
    }
  }, [marking, identity]);
  // ADR 0280 (owner, 2026-11-10): a shared file is for reading; it shows no Source view. Download keeps the bytes.
  const source = !reading && (view ? view.endsWith(':true') : marking || type === 'text/html' && !!language && language.id !== 'markup');
  const setSource = (value: boolean) => keep(chosenViews, identity, value);
  const views = (page: string) => reading ? null : viewSlot ? createPortal(<ViewSwitch source={source} setSource={setSource} page={page}/>, viewSlot)
    : <ViewSwitch source={source} setSource={setSource} page={page}/>;
  // A new version of the file is a new blob: it runs again.
  const running = run?.identity === identity && run.blob === loaded.blob && !source;
  const starts = canRun && !source && closed !== identity && !running;
  useEffect(() => {
    if (!starts) return;
    let current = true;
    const blob = loaded.blob;
    void blob.text().then(html => { if (current) setRun({identity, html, blob}); });
    return () => { current = false; };
  }, [starts, identity, loaded.blob]);
  if (type === PAGE) return <PagePreview text={text} title={title} room={room} publishRequested={publishRequested} follow={follow} hideShare={hideShare} viewSlot={viewSlot} reading={reading}/>;
  if (type === PDF) return <PdfPreview url={url} title={title}/>;
  if (officeKind(type)) return <OfficePreview blob={loaded.blob} type={type} title={title}/>;
  const note = truncated && TEXTS.includes(type) ? <p className="muted file-preview-note">Showing the first {sizeLabel(TEXT_LIMIT)}. Download the file for the rest.</p> : null;
  if (IMAGES.includes(type)) return <ImagePreview url={url} title={title}/>;
  // No autoplay: the member starts playback. A format the browser cannot play keeps Download.
  if (VIDEOS.includes(type)) return <video className="file-preview-video" src={url} controls preload="metadata" aria-label={title}/>;
  if (AUDIOS.includes(type)) return <audio className="file-preview-audio" src={url} controls preload="metadata" aria-label={title}/>;
  if (type === 'text/html') return <>
    {views('Page')}
    {source ? <CodeView text={text} language={language || languageOf('page.html')} title={title} marked={marked}/>
      : running ? <><RunningHtml html={run!.html} title={title} onClosed={() => { setRun(null); setClosed(identity); }}/>
        <p className="muted file-preview-note">This page runs with no network access, but it can still send its data to another address.</p></>
      : starts ? <p className="muted file-preview-note" role="status">Starting the page…</p>
      : scriptOnly ? <div className="file-preview-script-note" role="status"><p>This page needs its scripts, so it cannot be shown here.</p>
        <p className="muted small">Download it and open it in your browser.</p></div>
      : <><iframe className="file-preview-frame" sandbox="" referrerPolicy="no-referrer" title={title} srcDoc={FRAME_POLICY + text}/>
        <p className="muted file-preview-note">Shown without its scripts, forms or network loads.</p></>}
    {closed === identity && <p className="muted file-preview-note" role="status">This page tried to open another address, so it was closed.</p>}
    {!running && note}</>;
  if (type === 'text/markdown') return <>
    {views('Document')}
    {source ? <CodeView text={text} language={languageOf('notes.md')} title={title} marked={marked}/> : <Markdown text={text}/>}{note}</>;
  if (type === 'text/csv' || type === TSV) {
    const rows = source ? [] : csvRows(text, type === TSV ? '\t' : ',');
    return <>{views('Table')}
      {source ? <CodeView text={text} language={null} title={title} marked={marked}/>
        : <div className="file-preview-table"><table><tbody>{rows.map((row, i) => <tr key={i}>{row.map((cell, j) => i === 0 ? <th key={j}>{cell}</th> : <td key={j}>{cell}</td>)}</tr>)}</tbody></table></div>}
      {!source && rows.length >= CSV_ROWS && <p className="muted file-preview-note">Showing the first {CSV_ROWS} rows.</p>}{note}</>;
  }
  if (type === 'application/json') {
    // A whole JSON file shows formatted; Copy and Download keep the file's own text. Source shows
    // it as written, so marked lines are the file's own lines.
    const formatted = !source && pretty !== text;
    return <>{pretty !== text && views('Formatted')}
      <CodeView text={formatted ? pretty : text} copyText={formatted ? text : undefined} formatted={formatted}
        language={languageOf('data.json')} title={title} marked={formatted ? undefined : marked}/>{note}</>;
  }
  return <><CodeView text={text} language={language} title={title} marked={marked}/>{note}</>;
}

/** One file with its preview and a download control; a preview that fails falls back to download. */
export function FileCard({source, name, title, type, size, autoOpen = false, compact = false, artifact = false, version = '', shareable = false, shared = false, follow, beside, pane = 0, reader, note, publishRequested = false, slides, runs = false, bare = false, initial}: {source: FileSource; name: string; title?: string; type?: string; size: number; autoOpen?: boolean; compact?: boolean; artifact?: boolean; version?: string; shareable?: boolean; shared?: boolean; follow?: Follow; beside?: () => void; pane?: number; reader?: Reader; note?: string; publishRequested?: boolean;
  slides?: FileSource; runs?: boolean;
  /** Owner 2026-11-16: a file that fills a pane, whose head already names it. One tools row holds the view
   * switch, the type and size, and Download; there is no card frame, file name, Hide or Open beside. */
  bare?: boolean;
  initial?: Loaded}) {
  const [loaded, setLoaded] = useState<Loaded | null>(initial ?? null);
  const [viewSlot, setViewSlot] = useState<HTMLElement | null>(null);
  // A PDF opens only when asked: a long document is a large transfer.
  // ADR 0280: an artifact card stays compact; its pane shows it.
  const [open, setOpen] = useState(autoOpen || !compact && !!type && type !== PDF && previewable(type) && size <= AUTO_PREVIEW);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [download, setDownload] = useState<DownloadStatus>({busy: false, message: ''});
  const saving = useRef(false);
  const stopDownload = useRef<(() => void) | null>(null);
  const [signedOut, setSignedOut] = useState(false);
  // ADR 0280: Share for a shown artifact that is not a page; a page has its own Share.
  // Share always shows the share form or the current share; Close or Cancel hides it.
  const [sharing, setSharing] = useState(false), [shareView, setShareView] = useState(0);
  const fileSharing = useFileSharing();
  const pagesAllowed = usePagesAllowed();
  const pagePublishing = usePagePublishing();
  const kind = loaded?.type || type || '';
  const canShareFile = shareable && fileSharing && kind !== PAGE && !kind.startsWith('audio/') && !kind.startsWith('video/');
  const canSharePage = shareable && pagesAllowed && pagePublishing && kind === PAGE && !('room' in source || shared) && (!loaded?.text || validPageText(loaded.text));
  const canShare = canShareFile || canSharePage;
  // ADR 0280: a card of a file that a share follows says so; the link shows the newest version.
  const followed = useFollowed(follow);
  const caption = title || name;
  const load = async () => {
    if (loaded || busy) return loaded;
    setBusy(true); setError(''); setSignedOut(false);
    try {
      const value = await read(source, (received, total) => {
        if (saving.current) setDownload({busy: true, message: `Preparing download… ${sizeLabel(received)}${total ? ' of ' + sizeLabel(total) : ''} received.`});
      }, reader || window.platformFileRead);
      setLoaded(value); return value;
    }
    catch (exc) {
      setSignedOut(Boolean(typeof exc === 'object' && exc !== null && 'signedOut' in exc && (exc as {signedOut?: unknown}).signedOut));
      const error = exc as Error;
      setError(error.name === 'TimeoutError' ? 'The file transfer timed out. Check your connection and try again.'
        : error instanceof TypeError ? 'Could not connect to the file service. Check your connection and try again.'
        : error.message || 'The file could not be loaded.');
      setOpen(false); return null;
    }
    finally { setBusy(false); }
  };
  useEffect(() => { if (open && !loaded) void load(); }, [open]);
  useEffect(() => {
    if (publishRequested && canSharePage) {
      setSharing(true);
      if (!loaded) void load();
    }
  }, [publishRequested, canSharePage]);
  useEffect(() => () => { if (loaded) URL.revokeObjectURL(loaded.url); }, [loaded]);
  useEffect(() => () => stopDownload.current?.(), []);
  const save = async () => {
    if (saving.current) return;
    saving.current = true;
    stopDownload.current?.();
    setDownload({busy: true, message: 'Preparing download…'});
    const value = loaded || await load();
    if (!value) { saving.current = false; setDownload({busy: false, message: ''}); return; }
    const url = URL.createObjectURL(value.blob);
    try {
      const stop = startDownload(url, value.name || name, status => {
        saving.current = status.busy; setDownload(status);
        if (!status.busy) URL.revokeObjectURL(url);
      });
      stopDownload.current = () => { stop(); URL.revokeObjectURL(url); };
    } catch (exc) {
      URL.revokeObjectURL(url);
      saving.current = false; setDownload({busy: false, error: true, message: (exc as Error).message || 'Could not start the download. Try again.'});
    }
  };
  const openPdf = async () => {
    const value = loaded || await load();
    if (value) window.open(value.url, '_blank', 'noopener,noreferrer');
  };
  const meta = [LABELS[kind] || (kind ? 'File' : ''), sizeLabel(size), version].filter(Boolean).join(' · ');
  const downloadLabel = download.busy ? 'Downloading…' : 'Download';
  const openShare = () => {
    setSharing(true);
    setShareView(value => value + 1);
    if (kind === PAGE && !loaded) void load();
  };
  const canPreview = previewable(kind) && !(shared && open);
  const canOpenPdf = kind === 'application/pdf';
  const primary = beside ? 'beside' : canPreview ? 'preview' : canOpenPdf ? 'open' : 'download';
  const menuItems: FileCardMenuItem[] = [];
  if (canPreview && primary !== 'preview') {
    menuItems.push({key: 'preview', label: open ? 'Hide' : 'Preview', icon: open ? 'hide' : 'preview', onClick: () => setOpen(!open)});
  }
  if (canOpenPdf && primary !== 'open') {
    menuItems.push({key: 'open', label: 'Open', icon: 'popout', title: 'Open in new tab', disabled: busy, onClick: openPdf});
  }
  if (primary !== 'download') {
    menuItems.push({key: 'download', label: downloadLabel, icon: download.busy ? 'spinner' : 'download', title: downloadLabel, disabled: busy || download.busy, busy: download.busy, onClick: save});
  }
  if (canShare) {
    menuItems.push({key: 'share', label: 'Share', icon: 'share', onClick: openShare});
  }
  return <section className={'file-card' + (bare ? ' bare' : '') + (artifact && !bare ? ' file-card-artifact' : '')} aria-label={`File ${caption}`}>
    {bare ? <header className="file-card-head pane-tools">
      <span className="pane-views" ref={setViewSlot}/>
      <small className="muted pane-facts">{meta}</small>
      <span className="file-card-actions">
        {canOpenPdf && <button type="button" className="secondary small-button file-card-action" title="Open in new tab" disabled={busy} onClick={openPdf}><ControlIcon name="popout"/><span>Open</span></button>}
        <button type="button" className="secondary small-button file-card-icon-action" aria-label={downloadLabel} title={downloadLabel} disabled={busy || download.busy} aria-busy={download.busy} onClick={save}><ControlIcon name={download.busy ? 'spinner' : 'download'}/></button>
        {canShare && <button type="button" className="secondary small-button file-card-action" title="Share" aria-expanded={sharing} onClick={openShare}><ControlIcon name="share"/><span>Share</span></button>}
      </span>
    </header> : <header className="file-card-head">
      <span className="file-card-icon" aria-hidden="true"><FileKindIcon kind={kind}/></span>
      <span className="file-card-name" title={name}>{caption}</span>
      <small className="muted">{[LABELS[kind] || (kind ? 'File' : ''), sizeLabel(size), version].filter(Boolean).join(' · ')}</small>
      <span className="file-card-actions">
        {/* Console v2: a file open in a file pane shows that pane's number in place of Open beside. */}
        {primary === 'beside' && (pane > 0 ? <span className="pane-number num" title={`Open in file pane ${pane}`} aria-label={`Open in file pane ${pane}`}>{pane}</span>
          : <button type="button" className="secondary file-card-action" title="Open beside" onClick={beside}><ControlIcon name="beside"/><span>Open beside</span></button>)}
        {/* A shared file is for reading: once shown, it has no Hide (owner, 2026-11-10). */}
        {primary === 'preview' && <button type="button" className="secondary file-card-action" aria-expanded={open} title={open ? 'Hide preview' : 'Preview'} onClick={() => setOpen(!open)}><ControlIcon name={open ? 'hide' : 'preview'}/><span>{open ? 'Hide' : 'Preview'}</span></button>}
        {primary === 'open' && <button type="button" className="secondary file-card-action" title="Open in new tab" disabled={busy} onClick={openPdf}><ControlIcon name="popout"/><span>Open</span></button>}
        {primary === 'download' && <button type="button" className="secondary file-card-action" aria-label={downloadLabel} title={downloadLabel} disabled={busy || download.busy} aria-busy={download.busy} onClick={save}><ControlIcon name={download.busy ? 'spinner' : 'download'}/><span>{downloadLabel}</span></button>}
        {menuItems.length > 0 && <FileCardMenu caption={caption} items={menuItems} busy={primary !== 'download' && download.busy}/>}
      </span>
    </header>}
    {followed && <p className="muted file-preview-note">Shared: the link follows this file. A link for anyone shows a new version after you publish it in Shared.</p>}
    {sharing && canSharePage && (!loaded ? <p className="muted file-preview-note" role="status">Loading…</p>
      : loaded.text ? <PublishPage key={shareView} open requested={publishRequested} text={loaded.text} follow={follow} onCancel={() => setSharing(false)}/> : null)}
    {sharing && canShareFile && <ShareFile key={shareView} name={name} title={caption} follow={follow} onCancel={() => setSharing(false)} bytes={async () => (loaded || await load())?.blob ?? null}
      slides={slides ? async () => (await read(slides)).blob : undefined}/>}
    {note && <p className="muted file-preview-note">{note}</p>}
    {open && (busy && !loaded ? <p className="muted" role="status">{kind === PDF ? `Loading the PDF (${sizeLabel(size)})…` : officeKind(kind) ? `Loading the file (${sizeLabel(size)})…` : 'Loading preview…'}</p>
      : loaded && previewable(loaded.type) ? <div className="file-preview"><Preview loaded={loaded} title={caption} truncated={size > TEXT_LIMIT} identity={'card\0' + JSON.stringify(source)} viewSlot={bare ? viewSlot : undefined} room={'room' in source || shared} publishRequested={publishRequested} follow={follow} reading={shared} runs={shared ? runs : undefined} hideShare={canSharePage}/></div> : null)}
    {loaded && open && !previewable(loaded.type) && <p className="muted file-preview-note">No preview for this type. Download it to open it.</p>}
    {error && <p className="muted file-preview-note" role="status">{error} {signedOut ? <a href="/accounts/login/">Sign in</a> : 'You can try the download again.'}</p>}
    {download.message && <p className="muted file-preview-note" role="status" aria-live="polite">{download.message}</p>}
  </section>;
}

type FileCardMenuItem = {key: string; label: string; icon: ControlIconName; title?: string; disabled?: boolean; busy?: boolean; onClick: () => void};

function FileCardMenu({caption, items, busy = false}: {caption: string; items: FileCardMenuItem[]; busy?: boolean}) {
  const trigger = useRef<HTMLButtonElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{top: number; left: number} | null>(null);
  const focusLast = useRef(false);
  const close = (restore = false) => {
    setPos(null);
    if (restore) trigger.current?.focus();
  };
  const place = () => {
    const rect = trigger.current?.getBoundingClientRect();
    if (!rect || rect.bottom < 0 || rect.top > window.innerHeight) return null;
    const width = box.current?.offsetWidth || 184;
    const height = box.current?.offsetHeight || items.length * 36 + 12;
    const left = Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8));
    const top = rect.bottom + 4 + height > window.innerHeight - 8 && rect.top - height - 4 > 8
      ? rect.top - height - 4 : rect.bottom + 4;
    return {top, left};
  };
  const open = (last = false) => {
    if (pos) { close(); return; }
    focusLast.current = last;
    const next = place();
    if (next) setPos(next);
  };
  const focusMenu = (last = false) => {
    const menuItems = [...(box.current?.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled)') ?? [])];
    if (menuItems.length) (last ? menuItems.at(-1) : menuItems[0])?.focus({preventScroll: true});
    else box.current?.focus({preventScroll: true});
  };
  useLayoutEffect(() => {
    if (!pos) return;
    const next = place();
    if (next && (Math.abs(pos.top - next.top) > 1 || Math.abs(pos.left - next.left) > 1)) {
      setPos(next);
    }
  }, [Boolean(pos), items.length]);
  useEffect(() => {
    if (!pos) return;
    focusMenu(focusLast.current);
    const onPointer = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (target && (box.current?.contains(target) || trigger.current?.contains(target))) return;
      close();
    };
    const onScroll = (event: Event) => {
      const target = event.target as Node | null;
      if (target && (target === box.current || box.current?.contains(target))) return;
      const next = place();
      if (!next) { close(Boolean(box.current?.contains(document.activeElement))); return; }
      setPos(cur => cur && (Math.abs(cur.top - next.top) > 1 || Math.abs(cur.left - next.left) > 1) ? next : cur);
    };
    const onResize = () => close(Boolean(box.current?.contains(document.activeElement)));
    window.addEventListener('pointerdown', onPointer, true);
    window.addEventListener('resize', onResize);
    window.addEventListener('scroll', onScroll, true);
    return () => {
      window.removeEventListener('pointerdown', onPointer, true);
      window.removeEventListener('resize', onResize);
      window.removeEventListener('scroll', onScroll, true);
    };
  }, [Boolean(pos)]);
  return <>
    <button ref={trigger} type="button" className="secondary file-card-icon-action file-card-more"
      aria-label="More actions" title="More actions" aria-haspopup="menu" aria-expanded={!!pos} aria-busy={busy}
      onClick={event => { event.stopPropagation(); open(); }}
      onKeyDown={event => {
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          event.preventDefault();
          const last = event.key === 'ArrowUp';
          if (pos) focusMenu(last);
          else open(last);
        }
        else if (event.key === 'Escape' && pos) { event.preventDefault(); close(true); }
      }}>
      <ControlIcon name={busy ? 'spinner' : 'more'}/>
    </button>
    {pos && createPortal(<div ref={box} tabIndex={-1} className="file-card-menu" role="menu" aria-label={`More actions for ${caption}`} style={pos}
      onClick={event => event.stopPropagation()}
      onKeyDown={event => {
        const list = [...(box.current?.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled)') ?? [])];
        const index = list.indexOf(document.activeElement as HTMLElement);
        if (event.key === 'ArrowDown' && list.length) list[(index + 1) % list.length].focus();
        else if (event.key === 'ArrowUp' && list.length) list[(index - 1 + list.length) % list.length].focus();
        else if (event.key === 'Home' && list.length) list[0].focus();
        else if (event.key === 'End' && list.length) list.at(-1)!.focus();
        else if (event.key === 'Escape') close(true);
        else if (event.key === 'Tab') { close(true); return; }
        else return;
        event.preventDefault(); event.stopPropagation();
      }}>
      {items.map(item => <button type="button" role="menuitem" tabIndex={-1} key={item.key}
        title={item.title} disabled={item.disabled} aria-busy={item.busy}
        onClick={() => { close(true); item.onClick(); }}>
        <ControlIcon name={item.icon}/><span>{item.label}</span>
      </button>)}
    </div>, trigger.current?.closest('dialog[open]') || document.body)}
  </>;
}

function FileKindIcon({kind}: {kind: string}) {
  const stroke = {fill: 'none', stroke: 'currentColor', strokeWidth: 1.5, strokeLinecap: 'round' as const, strokeLinejoin: 'round' as const};
  if (kind === PAGE) return <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M2.5 13.5h11M4.5 11V7.5M8 11V4.5M11.5 11V6" {...stroke}/></svg>;
  if (kind.startsWith('image/')) return <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><rect x="2.5" y="3" width="11" height="10" rx="1.5" {...stroke}/><path d="M4.5 11l2.5-2.5 2 2 1.5-1.5 2 2" {...stroke}/></svg>;
  if (kind.startsWith('video/')) return <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><rect x="2" y="3.5" width="9" height="9" rx="1.5" {...stroke}/><path d="M11 6.5l3-1.5v6l-3-1.5z" {...stroke}/></svg>;
  if (kind.startsWith('audio/')) return <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M6 11.5V4l6-1v7.5" {...stroke}/><circle cx="4.5" cy="11.5" r="1.5" {...stroke}/><circle cx="10.5" cy="10.5" r="1.5" {...stroke}/></svg>;
  if (kind === 'application/pdf' || officeKind(kind)) return <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M4 2.5h5.5L12.5 5.5v8h-8.5z" {...stroke}/><path d="M9 2.5v3h3M5.5 8h5M5.5 10.5h3.5" {...stroke}/></svg>;
  return <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M4 2.5h6l2.5 2.5v8.5h-8.5z" {...stroke}/><path d="M10 2.5V5h2.5" {...stroke}/></svg>;
}

/** ADR 0280: a shared file, in a company pane or on its public page: the chat's preview of the
 * kept copy, read from the link's own file address. An HTML file with scripts runs in the
 * run frame when the owner's company lets pages run (`runs`, from the server). */
export function SharedFile({file}: {file: SharedFileData}) {
  // A share that follows its file redraws with each new version while it is open.
  const newest = useShareVersion(file.check, file.version);
  const changed = newest.version !== (file.version || '');
  const reader: Reader = async () => {
    const response = await fetch(file.url, {credentials: 'same-origin', cache: 'no-store'});
    if (!response.ok) throw new Error('This file is not available. It was stopped, or the link changed.');
    return {data: await response.arrayBuffer(), type: file.type, name: file.name};
  };
  if (newest.stopped) return <p className="file-preview-note" role="status">This file is no longer shared.</p>;
  return <>{changed && <p className="muted small" role="status">Updated to the newest version.</p>}
    <FileCard key={newest.version} source={{attachment: file.url}} name={file.name} title={file.title} type={file.type} size={newest.size ?? file.size}
      autoOpen={file.type !== PDF || pdfViewer()} shared runs={file.runs === true} reader={reader}/>
    {/* The slides that the member's computer made from this deck; a newer version has none. */}
    {file.slides && !changed && DECKS.includes(file.type) && <SharedSlides file={file} slides={file.slides}/>}</>;
}

function SharedSlides({file, slides}: {file: SharedFileData; slides: string}) {
  const name = file.name.replace(/\.[^./]+$/, '') + '.pdf';
  const reader: Reader = async () => {
    const response = await fetch(slides, {credentials: 'same-origin', cache: 'no-store'});
    if (!response.ok) throw new Error('The slides are not available.');
    return {data: await response.arrayBuffer(), type: PDF, name};
  };
  return <FileCard source={{attachment: slides}} name={name} title={`Slides of ${file.title || file.name}`} type={PDF}
    size={file.slides_size ?? 0} autoOpen={pdfViewer()} shared reader={reader}/>;
}
