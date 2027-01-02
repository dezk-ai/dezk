/* ADR 0178: split panes beside the chat. A pane shows a file the bot showed,
 * following the newest version of its workspace path as the bot shows it again,
 * or the steps of a turn. The layout and the files are in the page address, so
 * a link reopens the same panes; a pane selects what to show and grants
 * nothing, because each file is read through the chat edge as before.
 * Panes read the conversation the chat already follows: they open no stream
 * of their own. */
import {ControlIcon} from './control-icons';
import {SourcesPane, type SourceDetail} from './source-card';
import {memo, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore} from 'react';
import {collectArtifacts, type ConversationArtifact} from './conversation-artifacts';
import {startDownload} from './download-feedback';
import {diagramSvgBlob, downloadDiagramSvg, getDiagram, subscribeDiagram} from './markdown-document';
import type {Turn} from './history';
import {DECKS, Preview, previewable, read, SharedFile, sizeLabel, TEXT_LIMIT, TEXTS, type Loaded, type ShownFile} from './file-preview';
import {formatRoute, parseRoute} from './route';
import {FilesPaneTitle, renderShownDeck, useShownDeckReady, WorkspaceFilesPane} from './workspace-files';
import {DesktopPaneControls, setDesktopInPane} from './desktop';
import {useComputer} from './computer-state';
import {sha256Hex} from './file-bytes';
import {NotesView} from './workspace-notes';
import {StepTable} from './turn';
import {saidTime} from './speaker';
import {costLabel, durationLabel, runModelLabel, tokenLabel, useRunUsage} from './run-usage';
import {useModelDisplayNames} from './model-pill';
import {ActivityView} from './activity-view';
import {AppPane, appTitle, useApps} from './app-pane';
import {PAGE, PagePane, pageTitle, PublishPage, ShareFile, useExistingShare, useFileSharing, usePagePublishing, usePagesAllowed, usePageTitles, validPageText} from './page-preview';
import {printPageFrame, type PagePrintResult} from './page-print';
import {changedLines, comparisonLines, formatPane, MARK_SECONDS, paneRoom, parsePane, type PaneSpec} from './pane-spec';
import {stepsAt, turnsAt, turnTimes, useMoment} from './moment';
import {timeOfDay} from './time';
export {formatPane, parsePane, type PaneSpec} from './pane-spec';
import {useConversationId, useTurnsWhen} from './turns-store';
import {RoomFilePane} from './room-file-pane';
import {SkillPane, skillPaneTitle} from './skill-pane';
import {pageReader} from './page-reader';
import {RegionBoundary} from './region-boundary';
import {StarButton} from './library-store';
import {filePaneNumbers, publishNumbers, type Numbered} from './pane-state';
export {filePaneNumbers, openBeside, usePaneNumber, usePaneNumbers} from './pane-state';
export {publishTurns, useTurns} from './turns-store';

type Version = ShownFile & {message: string};
type StepsTurn = Turn & {text?: string; state?: string; outcome?: string; run?: string;
  started_at?: number | null; finished_at?: number | null; failure?: {message: string; code: string};
  shown?: ShownFile[];
  attachments?: {id?: string; name: string; size: number}[];
  actions?: {type?: string; round: number; name: string; origin: string; text: string; truncated?: boolean}[]};

/** Owner, 2026-11-17: copy the address that opens this room file, such as a CRM view, beside its
 * room. It opens only for the room's members: the room edge answers anyone else as not found. */
function CopyLink({pane}: {pane: Extract<PaneSpec, {kind: 'roomfile'}>}) {
  const [shown, setShown] = useState('');
  const link = `${location.origin}${location.pathname}#${formatRoute({room: pane.room, panes: [formatPane(pane)]})}`;
  const copy = async () => {
    try { await navigator.clipboard.writeText(link); setShown('Link copied. It opens for the room\'s members only.'); }
    catch { setShown('The link could not be copied. Copy it from the address bar.'); }
    window.setTimeout(() => setShown(''), 4000);
  };
  return <>
    <button type="button" className="pane-icon-button" aria-label="Copy link" title="Copy link for room members" onClick={copy}><ControlIcon name="link"/></button>
    {shown && <span className="muted small pane-link-status" role="status">{shown}</span>}
  </>;
}

function usePaneRoom() {
  const [room, setRoom] = useState(() => paneRoom(window.innerWidth));
  useEffect(() => {
    const resize = () => setRoom(paneRoom(window.innerWidth));
    window.addEventListener('resize', resize);
    return () => window.removeEventListener('resize', resize);
  }, []);
  return room;
}

/** The panes of this page and the route that carries them. */
export function usePanes() {
  const [panes, setPanesState] = useState<PaneSpec[]>(() => parseRoute(location.hash).panes.map(parsePane)
    .filter((pane): pane is PaneSpec => pane !== null && pane.kind !== 'diagram'));
  const looked = useRef<number[]>([]);
  const [popped, setPopped] = useState<string[]>([]);
  const room = usePaneRoom();
  const setPanes = (next: PaneSpec[]) => {
    setPanesState(next);
    const route = parseRoute(location.hash);
    const value = formatRoute({...route, panes: next.map(formatPane)});
    if (value !== location.hash.replace(/^#/, '')) history.replaceState(null, '', value ? '#' + value : location.pathname + location.search);
  };
  useEffect(() => {
    const route = parseRoute(location.hash);
    const kept = route.panes.filter(item => parsePane(item)?.kind !== 'diagram');
    if (kept.length === route.panes.length) return;
    const value = formatRoute({...route, panes: kept});
    history.replaceState(null, '', value ? '#' + value : location.pathname + location.search);
  }, []);
  useEffect(() => {
    const follow = () => setPanesState(parseRoute(location.hash).panes.map(parsePane).filter((pane): pane is PaneSpec => pane !== null));
    window.addEventListener('hashchange', follow);
    return () => window.removeEventListener('hashchange', follow);
  }, []);
  const look = (index: number) => { looked.current[index] = performance.now(); };
  useEffect(() => {
    const open = (event: Event) => {
      const pane = (event as CustomEvent<PaneSpec>).detail;
      const spec = formatPane(pane);
      // An explicit source action can open the view here even with a separate window open.
      if (pane.kind === 'sources' && popped.includes(spec)) {
        setPopped(current => current.filter(open => open !== spec));
      }
      const replacing = (event as Event & {replacing?: (open: PaneSpec) => boolean}).replacing;
      setPanesState(current => {
        const limit = Math.max(1, room);
        const next = [...current];
        const same = next.findIndex(item => formatPane(item) === spec);
        let index = same;
        if (same >= 0) {
          const visible = next.flatMap((item, i) => i === same || !popped.includes(formatPane(item)) ? [i] : []);
          const lastVisible = visible[limit - 1];
          if (pane.kind === 'sources' && lastVisible !== undefined && same > lastVisible) {
            // Bring Sources into view and retain the other pane.
            index = lastVisible;
            next[same] = next[index];
            looked.current[same] = looked.current[index];
          } else if (pane.kind !== 'sources' || !pane.focusSource) {
            look(same);
            return current;
          }
        } else {
          // Fill an empty slot, add a pane, or replace the least recently used file pane.
          const empty = next.findIndex(item => item.kind === 'empty');
          const replaced = replacing ? next.findIndex((item, i) => i < limit && replacing(item)) : -1;
          index = replaced >= 0 ? replaced : empty >= 0 && empty < limit ? empty : next.length < limit ? next.length : -1;
          if (index < 0) {
            const kind = pane.kind === 'steps' ? ['steps'] : ['file', 'version', 'attachment'];
            const candidates = next.map((_, i) => i).filter(i => i < limit && kind.includes(next[i].kind));
            const pool = candidates.length ? candidates : next.map((_, i) => i).filter(i => i < limit);
            index = pool.reduce((best, i) => (looked.current[i] ?? 0) < (looked.current[best] ?? 0) ? i : best, pool[0]);
          }
        }
        next[index] = pane; look(index);
        const route = parseRoute(location.hash);
        const value = formatRoute({...route, panes: next.map(formatPane)});
        if (value !== location.hash.replace(/^#/, '')) history.replaceState(null, '', '#' + value);
        return next;
      });
    };
    window.addEventListener('platform-open-beside', open);
    return () => window.removeEventListener('platform-open-beside', open);
  }, [room, popped]);
  // The splitters' sizes, as weights of the chat and each pane column. They hold while the
  // number of columns stays the same, in this page only; the page address does not carry them.
  // ADR 0178: a pane popped out to its own window; it comes back when that window closes.
  const popout = parseRoute(location.hash).popout === true;
  // The panes on this page: a popped-out pane leaves its column, so the chat takes the width back.
  const shown = popout ? panes.slice(0, 1) : panes.filter(pane => !popped.includes(formatPane(pane)));
  const columns = Math.max(1, Math.min(shown.length, room));
  const [sizes, setSizes] = useState<{columns: number; weights: number[]}>({columns: 0, weights: []});
  const weights = sizes.columns === columns ? sizes.weights : Array.from({length: columns + 1}, () => 1);
  return {
    panes, shown, room, look, popped, popout, weights,
    /** The width of the pane columns against the chat column, for the page grid. */
    paneColumns: `minmax(0, ${weights.slice(1).reduce((sum, value) => sum + value, 0) / weights[0]}fr)`,
    resize(next: number[]) { setSizes({columns, weights: next}); },
    popOut(index: number) {
      const spec = formatPane(panes[index]), route = parseRoute(location.hash);
      const target = window.open(location.pathname + '#' + formatRoute({conversation: route.conversation, panes: [spec], popout: true}),
        'pane-' + spec.replace(/[^a-z0-9]/gi, '-').slice(0, 60), 'popup,width=900,height=800');
      if (!target) return;
      setPopped(current => [...current, spec]);
      const timer = setInterval(() => {
        if (!target.closed) return;
        clearInterval(timer);
        setPopped(current => current.filter(item => item !== spec));
      }, 1000);
    },
    close(index: number) { setPanes(panes.filter((_, i) => i !== index)); },
    /** These panes in place of the open ones. */
    set(next: PaneSpec[]) { if (next.map(formatPane).join('\n') !== panes.map(formatPane).join('\n')) setPanes(next); },
    replace(index: number, pane: PaneSpec) { setPanes(panes.map((item, i) => i === index ? pane : item)); },
  };
}

/** ADR 0178: the member's own computer in a pane. The one desktop view moves over
 * the pane, so its session is not opened again; the computer is the member's own (ADR 0110). */
function DesktopPane({onManage}: {onManage?: () => void}) {
  const place = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const screen = document.getElementById('screen'), app = document.getElementById('app');
    if (!screen || !place.current) return;
    let frame = 0;
    const follow = () => {
      frame = 0;
      if (!place.current) return;
      const box = place.current.getBoundingClientRect();
      screen.style.setProperty('--pane-left', box.left + 'px'); screen.style.setProperty('--pane-top', box.top + 'px');
      screen.style.setProperty('--pane-width', box.width + 'px'); screen.style.setProperty('--pane-height', box.height + 'px');
    };
    const scheduleFollow = () => { if (!frame) frame = requestAnimationFrame(follow); };
    setDesktopInPane(true);
    screen.classList.add('in-pane');
    const observer = new ResizeObserver(scheduleFollow);
    observer.observe(place.current);
    const panesEl = document.getElementById('panes');
    if (panesEl) observer.observe(panesEl);
    if (app) observer.observe(app);
    const attrs = new MutationObserver(scheduleFollow);
    attrs.observe(document.documentElement, {attributes: true, attributeFilter: ['data-rail-list', 'data-rail-split', 'data-rail-flyout']});
    app?.addEventListener('transitionend', scheduleFollow);
    window.addEventListener('resize', scheduleFollow);
    follow();
    return () => {
      if (frame) cancelAnimationFrame(frame);
      observer.disconnect(); attrs.disconnect();
      app?.removeEventListener('transitionend', scheduleFollow);
      window.removeEventListener('resize', scheduleFollow);
      setDesktopInPane(false);
      screen.classList.remove('in-pane');
    };
  }, []);
  return <div className="pane-body pane-desktop-body">
    <div className="pane-desktop-place" ref={place} aria-label="Cloud computer"/>
    <DesktopPaneControls onManage={onManage}/>
  </div>;
}

/* Console v2: a version's time of writing as a clock time in the member's zone, not a
 * counting age; the product owner asked for no seconds counters (2026-10-19). */
const written = (created: number | undefined) => created ? timeOfDay(created * 1000, {seconds: true}) : '';

/** The two versions side by side as one list: removed lines, then added ones, in order. */
function Comparison({before, after}: {before: string; after: string}) {
  const rows = comparisonLines(before, after);
  return <pre className="pane-compare" aria-label="Changes from the previous version">{rows.map((row, k) =>
    <span key={k} className={'pane-line ' + row.kind}>{row.kind === 'added' ? '+ ' : row.kind === 'removed' ? '− ' : '  '}{row.text}{'\n'}</span>)}</pre>;
}

function FilePane({pane, conversation, turns, onPin}: {pane: Extract<PaneSpec, {kind: 'file' | 'version' | 'attachment'}>;
    conversation: string; turns: Turn[]; onPin: (pane: PaneSpec) => void}) {
  const [server, setServer] = useState<Version[]>([]);
  const serverKey = useRef('');
  const path = pane.kind === 'file' ? pane.path : null;
  const followTarget = path && conversation ? {conversation, path} : undefined;
  const existingShare = useExistingShare(followTarget);
  const fileSharing = useFileSharing();
  const pagesAllowed = usePagesAllowed();
  const pagePublishing = usePagePublishing();
  const local = useMemo(() => turns.flatMap(turn => pane.kind === 'attachment'
    ? turn.message === pane.message ? ((turn as StepsTurn).attachments || []).filter(file => file.id === pane.attachment)
      .map(file => ({...file, id: file.id!, title: file.name, type: '', message: turn.message})) : []
    : ((turn as StepsTurn).shown || [])
    .filter(file => pane.kind === 'file' ? file.path === path : turn.message === pane.message && file.id === pane.file)
    .map(file => ({...file, message: turn.message}))), [turns, path, pane]);
  // The conversation's whole list, older turns included, merged with the live one.
  useEffect(() => {
    const nextKey = path && conversation ? `${conversation}:${path}` : '';
    if (serverKey.current !== nextKey) {
      serverKey.current = nextKey;
      setServer([]);
    }
    if (!nextKey) return;
    const reader = pageReader();
    let stop = false;
    reader?.('shown_versions', {conversation, path}).then((value: unknown) => {
      if (!stop && Array.isArray(value)) setServer(value as Version[]);
    }, () => { /* the loaded turns still list their versions */ });
    return () => { stop = true; };
  }, [conversation, path, local.length]);
  const all = useMemo(() => {
    const seen = new Map<string, Version>();
    for (const item of [...server, ...local]) seen.set(item.id, {...seen.get(item.id), ...item});
    return [...seen.values()];
  }, [server, local]);
  // ADR 0178: at a moment in the past the pane shows the version that existed then.
  const moment = useMoment();
  const times = useMemo(() => turnTimes(turns), [turns]);
  const versions = useMemo(() => moment === null ? all : all.filter(item =>
    (item.created || (pane.kind === 'attachment' ? times.get(item.message)?.start : times.get(item.message)?.end) || 0) <= moment), [all, moment, times, pane.kind]);
  const pinned = moment !== null ? null : pane.kind === 'file' && pane.pinned ? pane.pinned.split(':')[1] : pane.kind === 'version' ? pane.file : null;
  const newest = versions[versions.length - 1];
  const current = pinned ? versions.find(item => item.id === pinned) : newest;
  const index = current ? versions.findIndex(item => item.id === current.id) : -1;
  const [loaded, setLoaded] = useState<Record<string, Loaded>>({});
  const ownedURLs = useRef(new Set<string>());
  const [error, setError] = useState('');
  const [compare, setCompare] = useState(false);
  const [sharing, setSharing] = useState(false);
  const [shareView, setShareView] = useState(0);
  const [downloading, setDownloading] = useState(false);
  const [exportStatus, setExportStatus] = useState('');
  const exportReqRef = useRef(0);
  const [viewSlot, setViewSlot] = useState<HTMLElement | null>(null);
  const [marks, setMarks] = useState<{id: string; lines: Set<number>; until: number} | null>(null);
  // The code preview marks these lines, within its own line limit.
  const markedLines = useMemo(() => marks ? [...marks.lines] : [], [marks]);
  const shownBefore = useRef<string | null>(null);
  const momentBefore = useRef(moment);
  useEffect(() => { setSharing(false); }, [current?.id]);
  useEffect(() => { exportReqRef.current++; setExportStatus(''); return () => { exportReqRef.current++; }; }, [pane, current?.id]);
  useEffect(() => {
    if (!current || loaded[current.id]) return;
    let stop = false;
    setError('');
    read(pane.kind === 'attachment' ? {attachment: current.id} : {conversation, message: current.message, file: current.id}).then(value => {
      if (stop) { URL.revokeObjectURL(value.url); return; }
      ownedURLs.current.add(value.url);
      setLoaded(items => ({...items, [current.id]: value}));
    }, exc => { if (!stop) setError((exc as Error).message || 'The file could not be loaded.'); });
    return () => { stop = true; };
  }, [current?.id, conversation]);
  const previous = index > 0 ? versions[index - 1] : undefined;
  useEffect(() => {
    if (!previous || loaded[previous.id] || !(compare || !pinned)) return;
    let stop = false;
    read({conversation, message: previous.message, file: previous.id}).then(value => {
      if (stop) { URL.revokeObjectURL(value.url); return; }
      ownedURLs.current.add(value.url);
      setLoaded(items => ({...items, [previous.id]: value}));
    }, () => { /* no comparison without the earlier version */ });
    return () => { stop = true; };
  }, [previous?.id, compare, pinned]);
  // A newer version shown while the pane follows the path: its new and changed lines are marked for ten seconds.
  useEffect(() => {
    if (!current || !loaded[current.id]) return;
    const before = shownBefore.current, moved = momentBefore.current !== moment;
    shownBefore.current = current.id; momentBefore.current = moment;
    // Moving the timeline's cursor is not a new version: nothing is marked.
    if (!before || before === current.id || pinned || moment !== null || moved) return;
    const older = loaded[before], value = loaded[current.id];
    if (!older || older.text === undefined || value.text === undefined) {
      setMarks({id: current.id, lines: new Set(), until: Date.now() + MARK_SECONDS * 1000}); return;
    }
    setMarks({id: current.id, lines: changedLines(older.text, value.text), until: Date.now() + MARK_SECONDS * 1000});
  }, [current?.id, loaded[current?.id || '']]);
  useEffect(() => {
    if (!marks) return;
    const timer = setTimeout(() => setMarks(null), Math.max(0, marks.until - Date.now()));
    return () => clearTimeout(timer);
  }, [marks]);
  useEffect(() => () => {
    for (const url of ownedURLs.current) URL.revokeObjectURL(url);
    ownedURLs.current.clear();
  }, []);
  if (!versions.length && moment !== null && all.length) {
    const first = all[0].created || (pane.kind === 'attachment' ? times.get(all[0].message)?.start : times.get(all[0].message)?.end);
    return <div className="pane-body"><p className="muted pane-not-yet" role="status">{`${path || all[0].name} did not exist at this moment.`}
      {first ? ` ${pane.kind === 'attachment' ? 'It was attached' : 'The agent first showed it'} at ${timeOfDay(first * 1000, {seconds: true})}.` : ''}</p></div>;
  }
  if (!versions.length) return <div className="pane-body"><p className="muted">{path ? `No version of ${path} in this conversation yet. It appears here when the agent shows it.` : 'This file is not in this conversation.'}</p></div>;
  if (!current) return <div className="pane-body"><p className="muted">That version is not in this conversation.</p></div>;
  const value = loaded[current.id];
  const marked = marks && marks.id === current.id ? marks : null;
  const text = value?.text !== undefined && TEXTS.includes(value.type);
  const kind = value?.type || current.type || '';
  const canShareFile = pane.kind !== 'attachment' && moment === null && !!value && fileSharing && kind !== PAGE && !kind.startsWith('audio/') && !kind.startsWith('video/');
  const canSharePage = pane.kind !== 'attachment' && moment === null && !!value?.text && pagesAllowed && pagePublishing && kind === PAGE && validPageText(value.text);
  const canShare = canShareFile || canSharePage;
  const companion = DECKS.includes(kind) ? companionPdf(turns, current) : undefined;
  const saveFile = () => {
    if (!value || downloading) return;
    setDownloading(true);
    const url = URL.createObjectURL(value.blob);
    try {
      startDownload(url, value.name || current.name, status => {
        if (!status.busy) { setDownloading(false); URL.revokeObjectURL(url); }
      });
    } catch (_) {
      setDownloading(false);
      URL.revokeObjectURL(url);
    }
  };
  const hold = () => onPin(pane.kind === 'file' ? {kind: 'file', path: pane.path, pinned: `${current.message}:${current.id}`} : pane);
  const follow = () => path && onPin({kind: 'file', path});
  const versionName = (at: number) => `v${at + 1} of ${versions.length}`;
  const facts = [current.created ? new Date(current.created * 1000).toLocaleString() : '', sizeLabel(current.size)].filter(Boolean).join(', ');
  return <>
    <div className="pane-tools">
      {/* Owner 2026-11-16: the preview's view switch sits here, not on a row of its own. */}
      <span className="pane-views" ref={setViewSlot}/>
      {/* The pane says when its version was written, or that it is paused. The tooltip has the date and the size. */}
      <span className="pane-facts" title={facts}>
        {pane.kind !== 'attachment' && moment === null && <span role="status" className={pinned ? 'pane-state paused' : versions.length > 1 ? 'pane-state visually-hidden' : 'pane-state'}>
          {pinned ? 'Paused' : current.created ? `Updated ${written(current.created)}` : 'Live'}</span>}
        {pane.kind === 'attachment' ? <span>Attached</span>
          : moment !== null ? <span>{(versions.length > 1 ? `${versionName(index)}, as` : 'As') + ` at ${timeOfDay(moment * 1000, {seconds: true})}`}</span>
          : versions.length > 1 && <select aria-label="Version" title={facts} value={current.id} onChange={event => {
            const chosen = versions.find(item => item.id === event.target.value)!;
            onPin(path ? (chosen.id === newest.id ? {kind: 'file', path} : {kind: 'file', path, pinned: `${chosen.message}:${chosen.id}`})
              : {kind: 'version', message: chosen.message, file: chosen.id});
          }}>{versions.map((item, i) => <option key={item.id} value={item.id}>{versionName(i)}{item.created ? ', ' + written(item.created) : ''}</option>)}</select>}
      </span>
      {path && moment === null && <button type="button" className="secondary small-button" onClick={pinned ? follow : hold}
        title={pinned ? 'Show the newest version and follow each new one' : 'Hold this version while the agent writes new ones'}>{pinned ? 'Follow' : 'Pause'}</button>}
      {previous && text && <button type="button" className="secondary small-button" aria-pressed={compare} onClick={() => setCompare(!compare)}>Changes</button>}
      {value && <button type="button" className="secondary small-button" disabled={downloading} onClick={saveFile}>{downloading ? 'Downloading…' : 'Download'}</button>}
      {value && kind === PAGE && <button type="button" className="secondary small-button" title="Export or print as PDF" onClick={async event => {
        const req = ++exportReqRef.current;
        setExportStatus('');
        const article = event.currentTarget.closest('article');
        if (!article) return;
        const result = await printPane(article);
        if (exportReqRef.current === req && result === 'too-large') setExportStatus('This page is too large to export as a complete PDF.');
      }}>Export PDF</button>}
      {canShare && <button type="button" className="secondary small-button" aria-expanded={sharing}
        onClick={() => { setSharing(true); setShareView(count => count + 1); }}>{existingShare ? 'Shared' : 'Share'}</button>}
    </div>
    {exportStatus && <p className="muted file-preview-note" role="status">{exportStatus}</p>}
    {pinned && path && newest && newest.id !== current.id && <p className="pane-newer" role="status">
      <span>v{versions.length} written{newest.created ? ' at ' + written(newest.created) : ''}. You are on v{index + 1}.</span>
      <button type="button" className="secondary small-button" onClick={follow}>Show v{versions.length} and follow</button></p>}
    <div className={'pane-body' + (marked ? ' pane-updated' : '')}>
      {sharing && canSharePage && <PublishPage key={shareView} open text={value.text!} follow={followTarget} onCancel={() => setSharing(false)}/>}
      {sharing && canShareFile && <ShareFile key={shareView} name={current.name} title={current.title || current.name} follow={followTarget}
        onCancel={() => setSharing(false)} bytes={async () => value.blob}
        slides={companion ? async () => (await read({conversation, message: current.message, file: companion.id})).blob : undefined}/>}
      {error ? <p className="muted" role="status">{error}</p>
        : !value ? <p className="muted" role="status">Loading…</p>
        : pane.kind === 'attachment' && !previewable(value.type) ? <p className="muted">No preview for this type. Download it from its attachment card.</p>
        : DECKS.includes(value.type) ? <DeckSlides deck={current} loaded={value} conversation={conversation} turns={turns}/>
        : !previewable(value.type) ? <p className="muted">No preview for this type. Download it from its file card in the chat.</p>
        : compare && previous && loaded[previous.id]?.text !== undefined && value.text !== undefined
          ? <Comparison before={loaded[previous.id].text!} after={value.text}/>
        : <Preview loaded={value} title={current.title || current.name} truncated={current.size > TEXT_LIMIT}
          marked={marked && text && marked.lines.size ? markedLines : undefined} sourceWhileMarked identity={'pane\0' + conversation + '\0' + (path || current.id)} viewSlot={viewSlot}
          follow={followTarget} hideShare={canSharePage}/>}
    </div>
  </>;
}

/* A deck's slides in a file pane. The PDF that the bot showed with the deck in the same
 * turn comes first, so a stopped computer still shows them. Otherwise the computer renders the deck,
 * as a Files tab does, while its file at that path is the shown version. */
type Slides = {source: 'shown' | 'computer'; value: Loaded | 'busy' | 'off' | 'changed' | 'none'};
const stem = (path: string) => path.replace(/\.[^./]+$/, '');
function companionPdf(turns: Turn[], deck: Version) {
  const shown = (turns.find(turn => turn.message === deck.message) as StepsTurn | undefined)?.shown || [];
  return shown.find(file => file.of === deck.id) || shown.find(file => file.type === 'application/pdf' && !file.of
    && stem(file.path || file.name) === stem(deck.path || deck.name));
}
function DeckSlides({deck, loaded, conversation, turns}: {deck: Version; loaded: Loaded; conversation: string; turns: Turn[]}) {
  const awake = useComputer().status?.state === 'awake', ready = useShownDeckReady();
  // The slides that the computer rendered from this deck, else a PDF of the same name that the agent showed.
  const companion = useMemo(() => companionPdf(turns, deck), [turns, deck]);
  const [slides, setSlides] = useState<Slides>({source: 'computer', value: 'busy'});
  useEffect(() => {
    let stop = false, url = '';
    const done = (source: Slides['source'], value: Slides['value']) => {
      if (typeof value === 'object') {
        if (stop) { URL.revokeObjectURL(value.url); return; }
        url = value.url;
      }
      if (!stop) setSlides({source, value});
    };
    setSlides({source: companion ? 'shown' : 'computer', value: 'busy'});
    void (async () => {
      if (companion) {
        try { done('shown', await read({conversation, message: deck.message, file: companion.id})); return; }
        catch (_) { /* the computer can still render the deck */ }
      }
      if (!deck.path) { done('computer', 'none'); return; }
      // An awake computer whose Files session is still signing in renders when the session is ready.
      if (awake && !ready) return;
      try {
        const digest = await sha256Hex(new Uint8Array(await loaded.blob.arrayBuffer()));
        done('computer', await renderShownDeck(deck.path, digest));
      } catch (_) { done('computer', 'none'); }
    })();
    return () => { stop = true; if (url) URL.revokeObjectURL(url); };
  }, [deck.id, companion?.id, !companion && awake, !companion && ready]);
  const {source, value} = slides;
  if (typeof value === 'object') return <>
    <p className="muted file-preview-note">{source === 'shown' ? (companion?.of === deck.id
      ? 'Slides that your computer made from this deck when the agent showed it.' : 'Slides from the PDF that the agent showed with this deck.')
      : 'Slides rendered as a PDF in your computer.'} Download the deck from its file card in the chat.</p>
    <Preview loaded={value} title={deck.title || deck.name} truncated={false} identity={'pane-deck\0' + deck.id}/></>;
  return <p className="muted" role="status">{value === 'busy' ? (source === 'shown' ? 'Loading the slides…' : 'Rendering the slides in your computer…')
    : value === 'off' ? 'Start your computer to see the slides. They are rendered there, as in Files.'
    : value === 'changed' ? 'The deck in your computer changed after the agent showed this version. Open the current deck in Files, '
      + 'or download this version from its file card in the chat.'
    : 'The slides could not be rendered. Download the deck from its file card in the chat.'}</p>;
}

function StepsPane({pane, turns: live}: {pane: Extract<PaneSpec, {kind: 'steps'}>; turns: Turn[]}) {
  // ADR 0178: at a moment in the past, the steps recorded by then.
  const moment = useMoment();
  const {turns, open} = turnsAt(live, moment);
  const turn = (pane.message ? turns.find(item => item.message === pane.message) : turns[turns.length - 1]) as StepsTurn | undefined;
  const running = !!turn && (['queued', 'admitted'].includes(turn.state || '') || open.has(turn.message));
  const usage = useRunUsage(turn?.run, !!turn && !running);
  const modelNames = useModelDisplayNames();
  if (!turn) return <div className="pane-body"><p className="muted">{moment !== null && pane.message ? 'This turn had not started at this moment.' : 'No turn to show yet.'}</p></div>;
  const steps = stepsAt(live, turn.message, turn.actions || [], moment);
  const asked = saidTime(turn.started_at), answered = saidTime(turn.finished_at);
  const took = turn.started_at && turn.finished_at ? durationLabel(turn.finished_at - turn.started_at) : '';
  const spent = usage ? [tokenLabel(usage.input_tokens + usage.output_tokens), costLabel(usage), runModelLabel(usage, modelNames)].filter(Boolean).join(' · ') : '';
  const meta = [took, spent].filter(Boolean).join(' · ');
  return <div className="pane-body pane-steps">
    <p className="muted small">{turn.text ? `“${turn.text.length > 120 ? turn.text.slice(0, 120) + '…' : turn.text}”` : 'The latest turn'}{running ? ' · working' : ''}</p>
    {asked && <p className="muted small num chat-turn-times">Asked <time dateTime={asked.iso}>{asked.text}</time>
      {answered && <> · answered <time dateTime={answered.iso}>{answered.text}</time></>}</p>}
    {meta && <p className="muted small num">{meta}</p>}
    {!steps.length ? <p className="muted">{running ? 'No tool calls yet.' : 'No tool calls were recorded for this turn.'}</p>
      : <StepTable steps={steps} current={running ? steps.length - 1 : -1}/>}
    {turn.failure?.code && turn.outcome !== 'completed' && <p className="muted small chat-failure-code">Code for support: <code>{turn.failure.code}</code></p>}
  </div>;
}

type RoomThread = {room: {id: string; name: string}; posts: {id: string; author_kind: string; author_name: string; text: string; created: number}[];
  pending: {turn: string; bot_name: string; state: string}[]};

/** Follow one subscription of the window's stream until the pane closes; a
 * subscription that ends is opened again after a short wait. */
function subscribe(key: string, subscription: object, onData: (value: unknown) => void, signal: AbortSignal): Promise<void> {
  const join = window.platformWindowSubscribe;
  if (!join) return Promise.reject(new Error('Chat access is unavailable.'));
  return join(key, subscription, onData, signal);
}

/** ADR 0178: a room beside the chat, read only; the room page asks and posts. */
function RoomPane({room, name}: {room: string; name?: string}) {
  const [thread, setThread] = useState<RoomThread | null>(null);
  const [error, setError] = useState('');
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    let stop = false, failures = 0, refusedAt: number | null = null;
    (async () => {
      while (!stop) {
        let delay = 2000;
        try {
          await subscribe('room:' + room, {room}, value => {
            setThread(value as RoomThread); setError(''); failures = 0; refusedAt = null;
          }, controller.signal);
        } catch (exc) {
          if (stop) return;
          const message = (exc as Error).message;
          if (message !== 'This pane is unavailable for your sign-in.') { setError(message); return; }
          refusedAt ??= Date.now();
          if (Date.now() - refusedAt >= 60_000) { setError(message); return; }
          setError('This room is not available to you. Retrying…');
          delay = Math.min(30_000, 1000 * 2 ** Math.min(failures++, 5));
        }
        if (!stop) await new Promise(resolve => setTimeout(resolve, delay));
      }
    })();
    return () => { stop = true; controller.abort(); };
  }, [room]);
  useEffect(() => { end.current?.scrollIntoView({block: 'end'}); }, [thread?.posts.length]);
  if (error) return <div className="pane-body"><p className="muted" role="status">{error === 'This pane is unavailable for your sign-in.' ? 'This room is not available to you.' : error}</p></div>;
  if (!thread) return <div className="pane-body"><p className="muted" role="status">Opening {name || 'the room'}…</p></div>;
  return <div className="pane-body pane-room">
    {!thread.posts.length && <p className="muted">No posts yet.</p>}
    {thread.posts.map(post => <article key={post.id} className={'pane-room-post ' + post.author_kind}>
      <p className="small"><strong>{post.author_name}</strong> <time className="muted" dateTime={new Date(post.created * 1000).toISOString()}>
        {new Date(post.created * 1000).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'})}</time></p>
      <p className="pane-room-text">{post.text}</p></article>)}
    {thread.pending.map(item => <p key={item.turn} className="muted small" role="status">{item.bot_name} {item.state === 'consent' ? 'awaits its owner’s review' : 'is answering…'}</p>)}
    <div ref={end}/>
    <p className="muted small">Ask and post on the room page.</p>
  </div>;
}

/** ADR 0178: the company activity view beside the chat, in the window's one stream. */
export function readActivity(action: string, values: unknown, signal?: AbortSignal) {
  const reader = pageReader();
  return reader ? reader(action, values, signal) : Promise.reject(new Error('Chat access is unavailable.'));
}
function streamActivity(onData: (value: unknown) => void, signal: AbortSignal) {
  return subscribe('activity', {activity: true}, onData, signal);
}
function DiagramPane({id}: {id: string}) {
  const item = useSyncExternalStore(subscribeDiagram, () => getDiagram(id));
  const fileSharing = useFileSharing();
  const [zoomed, setZoomed] = useState(false);
  const [canvas, setCanvas] = useState<'auto' | 'light' | 'dark'>('auto');
  const [copied, setCopied] = useState('');
  const [sharing, setSharing] = useState(false);
  const [shareView, setShareView] = useState(0);
  useEffect(() => { setSharing(false); }, [id]);
  if (!item) return <div className="pane-body"><p className="muted">This diagram is no longer available in this session.</p></div>;
  const copy = async () => {
    try { await navigator.clipboard.writeText(item.source); setCopied('Copied'); }
    catch { setCopied('Copy failed'); }
    window.setTimeout(() => setCopied(''), 2000);
  };
  const slug = (item.alt || 'diagram').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 48) || 'diagram';
  return <>
    <div className="pane-tools">
      <button type="button" className="secondary small-button" aria-pressed={zoomed} onClick={() => setZoomed(value => !value)}>{zoomed ? 'Fit' : 'Zoom'}</button>
      <span className="file-view-switch" role="group" aria-label="Diagram canvas">
        {(['auto', 'light', 'dark'] as const).map(mode => <button key={mode} type="button" className="quiet small-button"
          aria-pressed={canvas === mode} onClick={() => setCanvas(mode)}>{mode === 'auto' ? 'Theme' : mode === 'light' ? 'Light' : 'Dark'}</button>)}
      </span>
      <button type="button" className="secondary small-button" onClick={() => void copy()}>{copied || 'Copy source'}</button>
      <button type="button" className="secondary small-button" onClick={() => downloadDiagramSvg(item.url)}>Download SVG</button>
      {fileSharing && <button type="button" className="secondary small-button" aria-expanded={sharing}
        onClick={() => { setSharing(true); setShareView(count => count + 1); }}>Share</button>}
    </div>
    <div className="pane-body">
      {sharing && fileSharing && <ShareFile key={shareView} name={`${slug}.svg`} title={item.alt || 'Diagram'}
        onCancel={() => setSharing(false)} bytes={async () => diagramSvgBlob(item.url)}/>}
      <div className="md-diagram-pane-canvas" data-canvas={canvas} data-zoom={zoomed ? 'in' : 'fit'}>
        <img className="md-diagram-image" src={item.url} alt={item.alt} width={item.width} height={item.height} draggable={false}
          style={zoomed ? {minWidth: `${Math.round(item.width * 1.4)}px`, maxWidth: 'none'} : undefined}/>
      </div>
    </div>
  </>;
}
function ActivityPane() {
  return <div className="pane-body pane-activity"><ActivityView read={readActivity} stream={streamActivity}/></div>;
}

export type PaneChoices = {rooms: {id: string; name: string}[]; activity: boolean; desktop?: boolean; files?: boolean; member?: boolean};

function Chooser({choices, choose, artifacts}: {choices: PaneChoices; choose: (pane: PaneSpec) => void; artifacts: ConversationArtifact[]}) {
  return <div className="pane-body">
    <p className="muted">Choose Open beside on an artifact, file, or step in the chat to show it here.</p>
    {artifacts.length > 0 && <div className="pane-artifact-list" role="group" aria-label="Artifacts in this chat">
      {artifacts.map(item => <button key={item.key} type="button" className="secondary small-button"
        onClick={() => choose(item.path ? {kind: 'file', path: item.path} : {kind: 'version', message: item.message, file: item.fileId})}>
        {item.title}{item.versions > 1 ? ` (v${item.versions})` : ''}</button>)}
    </div>}
    {(choices.activity || choices.desktop || choices.files || choices.rooms.length > 0) && <div className="pane-choices" role="group" aria-label="Show in this pane">
      {choices.activity && <button type="button" className="secondary small-button" onClick={() => choose({kind: 'activity'})}>Activity</button>}
      {choices.files && <button type="button" className="secondary small-button" onClick={() => choose({kind: 'files'})}>Files</button>}
      {choices.desktop && <button type="button" className="secondary small-button" onClick={() => choose({kind: 'desktop'})}>Cloud computer</button>}
      {choices.rooms.length > 0 && <select aria-label="Show a room" value="" onChange={event => event.target.value && choose({kind: 'room', room: event.target.value})}>
        <option value="">A room…</option>{choices.rooms.map(room => <option key={room.id} value={room.id}>{room.name}</option>)}</select>}
    </div>}
  </div>;
}

function title(pane: PaneSpec, turns: Turn[], choices?: PaneChoices) {
  if (pane.kind === 'room') return choices?.rooms.find(room => room.id === pane.room)?.name || 'Room';
  if (pane.kind === 'roomfile') return pane.name;
  if (pane.kind === 'activity') return 'Activity';
  if (pane.kind === 'app') return appTitle(pane.app);
  if (pane.kind === 'page') return pageTitle(pane.page);
  if (pane.kind === 'files') return 'Files';
  if (pane.kind === 'desktop') return 'Cloud computer';
  if (pane.kind === 'notes') return 'Notes';
  if (pane.kind === 'skill') return skillPaneTitle(pane.name);
  if (pane.kind === 'diagram') return 'Diagram';
  if (pane.kind === 'file') return pane.path;
  if (pane.kind === 'steps') return 'Tool Calls';
  if (pane.kind === 'sources') return 'Sources';
  if (pane.kind === 'empty') return 'Empty pane';
  if (pane.kind === 'attachment') return (turns.find(turn => turn.message === pane.message) as StepsTurn | undefined)?.attachments?.find(file => file.id === pane.attachment)?.name || 'Attached file';
  const turn = turns.find(item => item.message === pane.message) as StepsTurn | undefined;
  return turn?.shown?.find(file => file.id === pane.file)?.name || 'File';
}

/* Console v2: a splitter on the left edge of a pane column moves the edge between that
 * column and the one before it, the chat column for the first pane. Arrow keys move it too. */
const SPLIT_MIN = 240, SPLIT_STEP = 32;
function Splitter({state, column, visibleCount, label}: {state: ReturnType<typeof usePanes>; column: number; visibleCount: number; label: string}) {
  const own = useRef<HTMLDivElement>(null);
  const sides = () => {
    const pane = own.current?.closest('.pane') as HTMLElement | null;
    const before = column === 1 ? document.querySelector('#app > .chat') as HTMLElement | null : pane?.previousElementSibling as HTMLElement | null;
    return pane && before ? [before.getBoundingClientRect().width, pane.getBoundingClientRect().width] : null;
  };
  const compute = (start: number[], widths: number[], delta: number) => {
    const [a, b] = widths;
    const shift = Math.max(SPLIT_MIN - a, Math.min(b - SPLIT_MIN, delta));
    if (a + shift <= 0 || b - shift <= 0) return null;
    const next = [...start];
    next[column - 1] = start[column - 1] * (a + shift) / a;
    next[column] = start[column] * (b - shift) / b;
    return next;
  };
  const applyPreview = (next: number[]) => {
    const app = document.getElementById('app');
    const panesEl = own.current?.closest('#panes') as HTMLElement | null;
    const tracks = Array.from({length: visibleCount}, (_, i) => next[i + 1] ?? 1);
    const total = tracks.reduce((sum, value) => sum + value, 0);
    if (app && next[0] > 0) app.style.setProperty('--pane-columns', `minmax(0, ${total / next[0]}fr)`);
    if (panesEl && total > 0) panesEl.style.gridTemplateColumns = tracks.map(value => `minmax(0, ${value / total * tracks.length}fr)`).join(' ');
    const l = next[column - 1] ?? 1, r = next[column] ?? 1;
    own.current?.setAttribute('aria-valuenow', String(Math.round(100 * l / (l + r))));
  };
  const move = (start: number[], widths: number[], delta: number) => {
    const next = compute(start, widths, delta);
    if (next) state.resize(next);
  };
  const left = state.weights[column - 1] ?? 1, right = state.weights[column] ?? 1;
  return <div ref={own} className="pane-splitter" role="separator" aria-orientation="vertical" tabIndex={0} aria-label={label}
    aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(100 * left / (left + right))}
    onPointerDown={event => {
      const widths = sides();
      if (!widths || event.button !== 0) return;
      event.preventDefault();
      const start = [...state.weights], x = event.clientX, target = event.currentTarget;
      let latest = start, frame = 0, moved = false;
      target.setPointerCapture(event.pointerId);
      const flush = () => { frame = 0; applyPreview(latest); };
      const drag = (movedEvent: PointerEvent) => {
        const next = compute(start, widths, movedEvent.clientX - x);
        if (!next) return;
        moved = true;
        latest = next;
        if (!frame) frame = requestAnimationFrame(flush);
      };
      const stop = () => {
        if (frame) { cancelAnimationFrame(frame); frame = 0; if (moved) applyPreview(latest); }
        if (moved) state.resize(latest);
        target.removeEventListener('pointermove', drag); target.removeEventListener('pointerup', stop); target.removeEventListener('pointercancel', stop);
      };
      target.addEventListener('pointermove', drag); target.addEventListener('pointerup', stop); target.addEventListener('pointercancel', stop);
    }}
    onKeyDown={event => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      const widths = sides();
      if (!widths) return;
      event.preventDefault();
      move([...state.weights], widths, event.key === 'ArrowLeft' ? -SPLIT_STEP : SPLIT_STEP);
    }}/>;
}

/** The pane columns. On a phone the first pane covers the chat, with a way back. */
/* Print one pane with the browser's print dialog, which also offers Save as PDF.
 * Print styles show only the marked pane and the elements that hold it, in the light theme.
 * A frame keeps the height it shows: a frame of another site cannot be measured. */
function printShellPane(pane: HTMLElement) {
  const root = document.documentElement, theme = root.dataset.theme;
  const path: HTMLElement[] = [];
  for (let node = pane.parentElement; node && node !== document.body; node = node.parentElement) path.push(node);
  const frames = [...pane.querySelectorAll('iframe')].filter(frame => !frame.style.height);
  frames.forEach(frame => { frame.style.height = `${Math.ceil(frame.getBoundingClientRect().height)}px`; });
  pane.classList.add('print-pane'); path.forEach(node => node.classList.add('print-path'));
  root.classList.add('printing-pane'); root.dataset.theme = 'daylight';
  const done = () => {
    window.removeEventListener('afterprint', done);
    pane.classList.remove('print-pane'); path.forEach(node => node.classList.remove('print-path'));
    root.classList.remove('printing-pane');
    if (theme === undefined) delete root.dataset.theme; else root.dataset.theme = theme;
    frames.forEach(frame => { frame.style.height = ''; });
  };
  window.addEventListener('afterprint', done);
  window.print();
}

export async function printPane(pane: HTMLElement): Promise<PagePrintResult | 'shell'> {
  const pageFrame = pane.querySelector<HTMLIFrameElement>('iframe.page-frame[src="/pages/frame/"]');
  if (pageFrame) {
    const fallbackTitle = pane.querySelector('.pane-title')?.textContent?.trim() || '';
    try {
      const result = await printPageFrame(pageFrame, fallbackTitle);
      if (result === 'ok' || result === 'too-large') return result;
    } catch { /* Pane-header printing falls back to the shell view when no live page snapshot is ready; PagePane reports a loading notice instead. */ }
  }
  printShellPane(pane);
  return 'shell';
}

/* The owner (2026-11-17): each conversation keeps its own documents and apps. Switching agents hides them,
 * and switching back shows them again; Files, rooms, activity, the computer and notes stay in view. */
const TURN_PANES = new Set<PaneSpec['kind']>(['file', 'version', 'attachment', 'steps', 'sources', 'empty']);
const OWNED: PaneSpec['kind'][] = ['file', 'version', 'attachment', 'steps', 'sources', 'app', 'page', 'diagram'];
const parked = new Map<string, PaneSpec[]>();
export const Panes = memo(function Panes({state, csrf, choices = {rooms: [], activity: false}}: {state: ReturnType<typeof usePanes>; csrf: string; choices?: PaneChoices}) {
  const conversation = useConversationId();
  const left = useRef(conversation);
  useEffect(() => {
    if (!conversation) return;
    const before = left.current;
    left.current = conversation;
    if (!before || before === conversation || state.popout) return;
    const owned = state.panes.filter(pane => OWNED.includes(pane.kind));
    if (owned.length) parked.set(before, owned); else parked.delete(before);
    const back = parked.get(conversation) || [];
    parked.delete(conversation);
    state.set([...back, ...state.panes.filter(pane => !OWNED.includes(pane.kind))].slice(0, 4));
  }, [conversation]);
  const shown = state.shown;
  // Until the switch above has run, the panes of the conversation left are not drawn against the new one.
  const switching = !!conversation && !!left.current && left.current !== conversation && !state.popout;
  const visible = (state.popout ? shown : state.room ? shown.slice(0, state.room) : shown.slice(0, 1))
    .filter(pane => !switching || !OWNED.includes(pane.kind));
  const overlay = !state.room && !state.popout && visible.length > 0;
  const container = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const pane = container.current;
    const app = pane?.parentElement;
    const shell = app?.parentElement;
    if (!overlay || !pane || !app || !shell) return;
    const focused = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const sessionFrames = [...shell.querySelectorAll('#session-warning-view, #session-recovery-view')];
    const behind = new Set<HTMLElement>();
    const focusBack = () => pane.querySelector('button')?.focus({preventScroll: true});
    const isolate = () => {
      for (const item of [...shell.children, ...app.children]) {
        if (!(item instanceof HTMLElement) || item === app || item === pane || item.inert || sessionFrames.includes(item)) continue;
        item.inert = true;
        behind.add(item);
      }
      const wasBlocked = pane.inert;
      pane.inert = sessionFrames.some(frame => frame.querySelector('[aria-modal="true"]'));
      if (wasBlocked && !pane.inert && document.activeElement === document.body) focusBack();
    };
    // The timeline and notices can mount after a pane opens. Session prompts stay above it.
    const entries = new MutationObserver(isolate);
    for (const scope of [shell, app]) entries.observe(scope, {childList: true});
    for (const frame of sessionFrames) entries.observe(frame, {childList: true, subtree: true});
    isolate();
    if (!pane.inert && !pane.contains(focused)) focusBack();
    return () => {
      entries.disconnect();
      pane.inert = false;
      for (const item of behind) item.inert = false;
      queueMicrotask(() => {
        if (pane.isConnected || document.activeElement !== document.body) return;
        const target = focused && focused !== document.body && focused.getClientRects().length ? focused : document.getElementById('open-navigation');
        target?.focus({preventScroll: true});
      });
    };
  }, [overlay]);
  const numbers = filePaneNumbers(state.panes);
  useApps(visible.some(pane => pane.kind === 'app'));
  usePageTitles();
  useEffect(() => {
    publishNumbers(state.popout ? [] : state.panes.flatMap((pane, i): Numbered[] => pane.kind === 'file' ? [{number: numbers[i], path: pane.path}]
      : pane.kind === 'version' ? [{number: numbers[i], message: pane.message, file: pane.file}]
      : pane.kind === 'attachment' ? [{number: numbers[i], message: pane.message, file: pane.attachment}] : []));
  }, [state.panes, state.popout]);
  const turns = useTurnsWhen(visible.some(pane => TURN_PANES.has(pane.kind)));
  if (!visible.length) return null;
  return <PanesGrid state={state} csrf={csrf} choices={choices} conversation={conversation} visible={visible} overlay={overlay} container={container} numbers={numbers} turns={turns}/>;
});

type PanesGridProps = {
  state: ReturnType<typeof usePanes>;
  csrf: string;
  choices: PaneChoices;
  conversation: string;
  visible: PaneSpec[];
  overlay: boolean;
  container: React.RefObject<HTMLElement | null>;
  numbers: number[];
  turns: Turn[];
};

function PaneStarButton({pane, name, conversation, turns}: {pane: PaneSpec; name: string; conversation: string; turns: Turn[]}) {
  if (pane.kind === 'file') {
    const isPage = pane.path.endsWith('.page.json');
    const caption = pane.path.split('/').pop() || pane.path;
    return <StarButton className="pane-icon-button star-button"
      kind={isPage ? 'dashboard' : 'file'} title={caption}
      metadata={isPage ? {path: pane.path, dashboard_kind: 'file'} : {path: pane.path, ...(conversation ? {conversation} : {})}}/>;
  }
  if (pane.kind === 'version') {
    const shown = (turns.find(item => item.message === pane.message) as StepsTurn | undefined)?.shown?.find(file => file.id === pane.file);
    if (!shown?.path) return null;
    const isPage = shown.path.endsWith('.page.json');
    const caption = shown.title || shown.name || shown.path.split('/').pop() || shown.path;
    return <StarButton className="pane-icon-button star-button"
      kind={isPage ? 'dashboard' : 'file'} title={caption}
      metadata={isPage ? {path: shown.path, dashboard_kind: 'file'} : {path: shown.path, ...(conversation ? {conversation} : {})}}/>;
  }
  if (pane.kind === 'page') {
    return <StarButton className="pane-icon-button star-button"
      kind="dashboard" title={name} metadata={{page_id: pane.page, dashboard_kind: 'page'}}/>;
  }
  if (pane.kind === 'app') {
    return <StarButton className="pane-icon-button star-button"
      kind="dashboard" title={name} metadata={{app_id: pane.app, dashboard_kind: 'app'}}/>;
  }
  return null;
}

function PanesGrid({state, csrf, choices, conversation, visible, overlay, container, numbers, turns}: PanesGridProps) {
  const split = state.room > 0 && !state.popout;
  const tracks = visible.map((_, i) => split ? state.weights[i + 1] ?? 1 : 1);
  const total = tracks.reduce((sum, value) => sum + value, 0);
  const [tooLargePane, setTooLargePane] = useState<string | null>(null);
  const printReqRef = useRef(0);
  const visibleKeys = visible.map(formatPane).join('\0');
  useEffect(() => {
    printReqRef.current++;
    setTooLargePane(prev => prev && visible.some(item => formatPane(item) === prev) ? prev : null);
    return () => { printReqRef.current++; };
  }, [visibleKeys]);
  return <section ref={container} id="panes" className={'pane-columns' + (state.popout ? ' pane-popout' : state.room ? '' : ' pane-phone')}
    role={overlay ? 'dialog' : undefined} aria-modal={overlay || undefined} aria-label={overlay ? title(visible[0], turns, choices) : 'Panes'}
    onKeyDown={overlay ? event => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      const layer = (event.target as Element).closest('dialog, [role="dialog"], [role="menu"]');
      if (layer?.matches('dialog')) return;
      event.preventDefault();
      if (layer === event.currentTarget) {
        event.stopPropagation();
        state.close(state.panes.indexOf(visible[0]));
      }
    } : undefined}
    style={{gridTemplateColumns: tracks.map(value => `minmax(0, ${value / total * tracks.length}fr)`).join(' ')}}>
    {visible.map((pane, column) => { const index = state.panes.indexOf(pane); const name = title(pane, turns, choices); const paneKey = formatPane(pane);
      return <article key={index} className={'pane pane-' + pane.kind} aria-label={`Pane: ${name}`}
      onPointerDown={() => state.look(index)} onFocusCapture={() => state.look(index)}>
      {split && <Splitter state={state} column={column + 1} visibleCount={visible.length} label={`Resize ${column ? title(visible[column - 1], turns, choices) : 'the chat'} and ${name}`}/>}
      <header className="pane-head">
        {!state.room && !state.popout && <button type="button" className="secondary small-button" onClick={() => state.close(index)}>← Back to the chat</button>}
        {numbers[index] > 0 && !state.popout && <span className="pane-number num" aria-label={`File pane ${numbers[index]}`}>{numbers[index]}</span>}
        {pane.kind === 'files' && choices.files ? <FilesPaneTitle name={name} tabsInHead={split}/>
          : <strong className="pane-title" title={name}>{name}</strong>}
        {pane.kind === 'app' && <span className="pane-head-tools" id={`pane-tools-${index}`}/>}
        <PaneStarButton pane={pane} name={name} conversation={conversation} turns={turns}/>
        {['file', 'version', 'attachment', 'page', 'app'].includes(pane.kind) && <button type="button" className="pane-icon-button pane-print"
          aria-label="Print or save as PDF" title="Print or save as PDF" onClick={async event => {
            const req = ++printReqRef.current;
            setTooLargePane(null);
            const article = event.currentTarget.closest('article');
            if (!article) return;
            if (await printPane(article) === 'too-large' && printReqRef.current === req) setTooLargePane(paneKey);
          }}><ControlIcon name="print"/></button>}
        {pane.kind === 'roomfile' && <CopyLink pane={pane}/>}
        {state.room > 0 && !state.popout && !['desktop', 'empty', 'skill', 'diagram'].includes(pane.kind)
          && <button type="button" className="pane-icon-button" aria-label="Pop out" title="Pop out" onClick={() => state.popOut(index)}><ControlIcon name="popout"/></button>}
        {state.popout ? <button type="button" className="secondary small-button" onClick={() => window.close()}>Return to the page</button>
          : state.room > 0 && <button type="button" className="icon" aria-label={`Close the pane ${title(pane, turns, choices)}`} onClick={() => state.close(index)}>×</button>}
      </header>
      {tooLargePane === paneKey && <p className="muted file-preview-note" role="status">This page is too large to export as a complete PDF.</p>}
      <RegionBoundary name="This pane" className="pane-body" resetKey={conversation + paneKey}>{pane.kind === 'file' || pane.kind === 'version' || pane.kind === 'attachment'
        ? <FilePane key={formatPane(pane).split('@')[0]} pane={pane} conversation={conversation} turns={turns} onPin={next => state.replace(index, next)}/>
        : pane.kind === 'steps' ? <StepsPane pane={pane} turns={turns}/>
        : pane.kind === 'sources' ? (turn => <SourcesPane message={pane.message} focusSource={pane.focusSource} sources={turn?.sources || []} citations={turn?.citations || []} details={turn?.source_details}/>)(
          turns.find(item => item.message === pane.message) as (StepsTurn & {sources?: string[]; citations?: string[]; source_details?: SourceDetail[]}) | undefined)
        : pane.kind === 'room' ? <RoomPane room={pane.room} name={choices.rooms.find(room => room.id === pane.room)?.name}/>
        : pane.kind === 'roomfile' ? <RoomFilePane key={formatPane(pane)} room={pane.room} name={pane.name}/>
        : pane.kind === 'activity' ? <ActivityPane/>
        : pane.kind === 'desktop' ? <DesktopPane onManage={choices.member && !state.popout ? () => {
            if (overlay || window.matchMedia('(max-width: 700px)').matches) state.close(index);
            window.dispatchEvent(new CustomEvent('platform:manage-computer'));
          } : undefined}/>
        : pane.kind === 'skill' ? <SkillPane key={formatPane(pane)} scope={pane.scope} name={pane.name} onClose={() => state.close(index)}/>
        : pane.kind === 'diagram' ? <DiagramPane id={pane.id}/>
        : pane.kind === 'notes' ? <div className="pane-body"><NotesView bot={pane.bot}/></div>
        : pane.kind === 'page' ? <PagePane id={pane.page} file={file => <SharedFile file={file}/>}/>
        : pane.kind === 'app' ? <AppPane app={pane.app} tools={`pane-tools-${index}`} onReplace={next => state.replace(index, {kind: 'app', app: next})}/>
        : pane.kind === 'files' ? choices.files ? <WorkspaceFilesPane csrf={csrf} tree={state.popout || !state.room} headTabs={split}/> : <div className="pane-body">Files are unavailable.</div>
        : <Chooser choices={choices} artifacts={collectArtifacts(turns)} choose={next => state.replace(index, next)}/>}</RegionBoundary>
    </article>; })}
  </section>;
}
