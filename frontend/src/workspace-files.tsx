/* ADR 0185: current owner VM files, independent of conversation history.
 * ADR 0178 (product owner design E, 2026-10-19): the home folder is a tree in the
 * rail's Files view, and a file opens as a tab in a Files pane beside the chat. On a
 * phone and in a popped-out window the pane holds the tree and shows one file at a time.
 * One store per window holds the listings and the open files, so the rail and the pane
 * show one generation. The store grants nothing: the runtime edge checks every list and
 * read. Clearing on doubt and the request bound are application guards in the page.
 * ADR 0189: the marks and the "In this conversation" list come from the chat's conversation
 * records, not from the computer; a listed path only names a file for the normal list and read. */
import {createContext, useContext, useEffect, useId, useMemo, useRef, useState, useSyncExternalStore, type DragEvent, type KeyboardEvent} from 'react';
import {readAtMost, sha256Hex} from './file-bytes';
import {post, sleep} from './client';
import {DECKS, Preview, previewable, previewBytes, sizeLabel, TEXT_LIMIT, type Loaded} from './file-preview';
import {startDownload, type DownloadStatus} from './download-feedback';
import {onScreen} from './polling';
import {setRailView, useRailView} from './rail-sections';
import {stamp, timeOfDay, useUtc} from './time';
import {useTurns} from './turns-store';
import {type RecoveryMode} from './vm-recovery';
import {askBeforeTrash, saveAskBeforeTrash, useFilesPreferences} from './files-preferences';
// docs/editions.md (amendment of 2026-11-26): an extension may give the refusal text of a file opening, by its reason (a text slot).
import {extensionText} from './slots';
import {checkComputer, computerState, FILES_VIEWS, markComputerUnavailable, setComputerSession, startComputer, subscribeComputer,
  UNAVAILABLE, useComputer, watchComputer, COMPUTER_UPDATED, dismissComputerUpdate, type ComputerState, type ComputerStatus} from './computer-state';
import {pageReader} from './page-reader';

type Status = ComputerStatus;
type Entry = {name: string; kind: 'file' | 'directory' | 'symlink' | 'other'; size: number; modified_ns: number};
type Sort = 'name-asc' | 'name-desc' | 'date-desc' | 'date-asc' | 'size-desc' | 'size-asc';
type Folder = {generation: number; entries: Entry[]; next: string | null; revision: string};
const LIMIT = 20 * 1024 * 1024;
/* Video and audio stream in place from the computer by range, up to 2 GiB, when its
 * image can stream. The edge answers a short-lived token; the player reads ranges with it. */
const MEDIA = /\.(mp4|m4v|mov|webm|ogv|ogg|oga|opus|mp3|m4a|aac|wav|flac|weba)$/i;
const MEDIA_LIMIT = 2 * 1024 * 1024 * 1024;
type Stream = {url: string; type: string; retried: boolean};
const streams = (path: string, size: number) => MEDIA.test(path) && size <= MEDIA_LIMIT && state.status?.stream === true;
const UPLOAD_LIMIT = 64 * 1024 * 1024;
const unavailable = UNAVAILABLE;
// Set while a Files session holds its page token: authorize the session again after a 401 or 403.
let reauthorize: (() => void) | null = null;
/* The status poll is the one poll of computer-state.ts. It sends the session's current
 * CSRF token, so a new authorization applies at once, and it pauses while the session is authorized again. */
setComputerSession({csrf: () => state.csrf, paused: () => state.authorizing || state.signIn,
  reauthorize: () => {if (!reauthorize) return false; reauthorize(); return true;}});

async function bytes(path: string, generation: number, signal: AbortSignal, csrf: string, route = 'read'): Promise<LiveLoaded> {
  const response = await fetch('/workspace/files/' + route, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
    body: JSON.stringify({path, generation}), signal});
  if (response.status === 409) {checkComputer(); throw new Error('Your computer is off or unavailable. Refresh when it is ready.');}
  // A refused login: the status check authorizes the session again.
  if (response.status === 401 || response.status === 403) checkComputer();
  // docs/editions.md: a refusal may name its reason (`error`). The open edition has no text for a reason; an extension may
  // give one (`files.refusal.REASON`), and otherwise the plain refusal below shows.
  if (response.status === 404) {
    const reason = (await response.clone().json().catch(() => ({})))?.error;
    const refusal = typeof reason === 'string' && /^[a-z-]+$/.test(reason) ? (extensionText('files.refusal.' + reason) ?? '') : '';
    if (refusal) throw new Error(refusal);
  }
  if (!response.ok || response.redirected) throw new Error('The file is unavailable. Refresh the folder and try again.');
  const data = await readAtMost(response, LIMIT);
  if (data === null) throw new Error('Files can be read up to 20 MiB.');
  const digest = await sha256Hex(data);
  return {...previewBytes({data: data.buffer, type: response.headers.get('X-File-Type') || 'application/octet-stream',
    name: decodeURIComponent(response.headers.get('X-File-Name') || path.split('/').at(-1)!)}), digest};
}

/* The window's Files store. A folder's listing is loaded when it is first expanded. */
/* `quiet` marks a refresh of a listed folder: its rows stay until the new ones arrive (owner,
 * 2026-10-20). `stale` says that such a refresh failed and the rows may be out of date. */
type Node = {folder: Folder | null; loading: boolean; error: string; quiet?: boolean; stale?: boolean};
/* A deck shows the PDF that LibreOffice renders from it in the computer. An image
 * without the render feature, or a failed rendering, leaves the deck with its Download control. */
type LiveLoaded = Loaded & {digest: string; slides?: Loaded | 'busy' | 'none'};
function release(loaded: LiveLoaded | null) {
  if (!loaded) return;
  URL.revokeObjectURL(loaded.url);
  if (typeof loaded.slides === 'object') URL.revokeObjectURL(loaded.slides.url);
}
let tabSerial = 0;
type Tab = {id: number; paused: boolean; revision: number; updatedAt: number | null; marked: number[]; path: string; size: number; modified_ns: number; generation: number; loaded: LiveLoaded | null; readAt: number | null; busy: boolean; error: string; stream?: Stream};
type Upload = {busy: boolean; name: string; folder: string; progress: number; message: string; error: boolean; done: number; total: number};
const uploadIdle = (): Upload => ({busy: false, name: '', folder: '', progress: 0, message: '', error: false, done: 0, total: 0});
/* ADR 0188: new folders, rename, move, and the trash. Menus, edits, the move picker and the
 * Trash view belong to one Files view (`view`), so a second tree in the window stays quiet. */
type TrashEntry = {id: string; path: string; kind: 'file' | 'directory'; items: number; size: number; trashed_ns: number};
type Manage = {busy: boolean; message: string; error: boolean; undo: {id: string; name: string}[] | null};
const manageIdle = (): Manage => ({busy: false, message: '', error: false, undo: null});
type TrashView = {view: string | null; loading: boolean; loaded: boolean; entries: TrashEntry[]; more: boolean; error: string;
  confirm: {kind: 'purge'; entry: TrashEntry} | {kind: 'empty'} | null};
const trashIdle = (): TrashView => ({view: null, loading: false, loaded: false, entries: [], more: false, error: '', confirm: null});
type Menu = {view: string; path: string; x: number; y: number};
/* ADR 0188 amendment (owner, 2026-10-21): a Move to Trash that waits for the member to confirm it.
 * `multi` keeps the multiple-selection sequence of ADR 0191 for a selection of any size. */
type Asking = {view: string; paths: string[]; multi: boolean};
type Editing = {view: string; kind: 'rename' | 'create'; path: string};
type State = {manage: Manage; trash: TrashView; menu: Menu | null; editing: Editing | null; moving: {view: string; paths: string[]} | null;
  picked: string[]; anchor: string | null; asking: Asking | null;
  upload: Upload; csrf: string; status: Status | null; generation: number | null; listedAt: number | null;
  folders: Record<string, Node>; expanded: string[]; selected: string | null; filter: string; sort: Sort;
  tabs: Tab[]; active: string | null; error: string; download: DownloadStatus;
  // A neutral line while the home listing retries, and whether the error offers Retry (owner, 2026-10-21).
  notice: string; errorRetry: boolean;
  // The session is being authorized again, the new sign-in is not ready yet, or that failed because the sign-in changed.
  authorizing: boolean; waitingSignIn: boolean; signIn: boolean};
const idle: DownloadStatus = {busy: false, message: ''};
const manageQuiet = () => ({manage: manageIdle(), trash: trashIdle(), menu: null, editing: null, moving: null, picked: [] as string[], anchor: null as string | null,
  asking: null as Asking | null});
const fresh = (): State => ({...manageQuiet(), upload: uploadIdle(), csrf: '', status: null, generation: null, listedAt: null, folders: {}, expanded: [], selected: null,
  filter: '', sort: 'name-asc', tabs: [], active: null, error: '', download: idle, notice: '', errorRetry: false,
  authorizing: false, waitingSignIn: false, signIn: false});
let state = fresh();
const listeners = new Set<() => void>();
const set = (next: Partial<State>) => {
  // A repeated retry sets the same values; that draws nothing.
  if ((Object.keys(next) as (keyof State)[]).every(key => Object.is(state[key], next[key]))) return;
  state = {...state, ...next};
  if ((state.picked.length || state.anchor) && ('folders' in next || 'expanded' in next || 'filter' in next)) {
    const visible = new Set(treeRows(state.folders, state.expanded, state.filter).flatMap(row => row.type === 'item' ? [row.path] : []));
    state = {...state, picked: state.picked.filter(path => visible.has(path)), anchor: state.anchor && visible.has(state.anchor) ? state.anchor : null};
  }
  listeners.forEach(listener => listener());
};
const listen = (listener: () => void) => {listeners.add(listener); return () => {listeners.delete(listener);};};
function useFiles() {return useSyncExternalStore(listen, () => state, () => state);}

/* ADR 0189: the home files a bot read or wrote in the conversation the chat shows, newest
 * first. The server builds the list from the conversation's own records under the owner's
 * history authority. A path is the model's label: a click names it for the normal Files list
 * and read, which check the current generation again. These are application guards. */
type ConversationFile = {path: string; op: 'read' | 'write'; at: number | null};
/* `opening` is the entry whose folders are being listed; `note` says what happened to the last
 * entry chosen, under that entry (owner, 2026-10-20: a click must never look like nothing). */
type ConversationNote = {path: string; text: string; error: boolean};
type ConversationFiles = {key: string; conversation: string; files: ConversationFile[]; open: boolean; note: ConversationNote | null; opening: string};
let conversationFiles: ConversationFiles = {key: '', conversation: '', files: [], open: true, note: null, opening: ''};
const conversationListeners = new Set<() => void>();
const setConversation = (next: Partial<ConversationFiles>) => {
  conversationFiles = {...conversationFiles, ...next};
  conversationListeners.forEach(listener => listener());
};
const listenConversation = (listener: () => void) => {conversationListeners.add(listener); return () => {conversationListeners.delete(listener);};};
function useConversationFiles() {return useSyncExternalStore(listenConversation, () => conversationFiles, () => conversationFiles);}
const visiblePath = (path: unknown) => typeof path === 'string' && path.length <= 512
  && path.split('/').every(part => part && !part.startsWith('.') && part !== '..');
function checkedFiles(value: unknown): ConversationFile[] {
  const files = (value as {files?: unknown} | null)?.files;
  if (!Array.isArray(files) || files.length > 64) return [];
  return files.every(file => file && typeof file === 'object' && visiblePath(file.path) && ['read', 'write'].includes(file.op)
    && (file.at === null || typeof file.at === 'number' && Number.isFinite(file.at))) ? files : [];
}
/* Read the list again when the conversation changes and when one of its turns finishes. */
function useConversationSource() {
  const {conversation, turns} = useTurns();
  const finished = turns.filter(turn => {const outcome = (turn as {outcome?: string}).outcome; return outcome && outcome !== 'incomplete';}).length;
  useEffect(() => {
    const key = conversation ? `${conversation}:${finished}` : '';
    if (key === conversationFiles.key) return;
    setConversation(conversation === conversationFiles.conversation ? {key} : {key, conversation, files: [], note: null, opening: ''});
    const read = pageReader();
    if (!conversation || !read) return;
    read('conversation_files', {conversation}).then(value => {
      if (conversationFiles.key === key) setConversation({files: checkedFiles(value)});
    }, () => {if (conversationFiles.key === key) setConversation({files: []});});
  }, [conversation, finished]);
}
const MARK = {write: {letter: 'W', label: 'written by the agent in this conversation'},
  read: {letter: 'R', label: 'read by the agent in this conversation'}};
const Mark = ({op}: {op: 'read' | 'write'}) => <span className={'files-mark ' + op} role="img" aria-label={MARK[op].label} title={MARK[op].label}>{MARK[op].letter}</span>;

// Open tabs keep their bytes until they close; this bounds the bytes one window holds.
const MAX_TABS = 8;
export const parentOf = (path: string) => path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '';
const nameOf = (path: string) => path.split('/').at(-1)!;
const join = (folder: string, name: string) => folder ? folder + '/' + name : name;
// The edge already leaves out hidden entries; the tree never shows a dot name or a link either.
const shown = (entry: Entry) => (entry.kind === 'file' || entry.kind === 'directory') && !entry.name.startsWith('.');
const entryOf = (path: string) => state.folders[parentOf(path)]?.folder?.entries.find(entry => entry.name === nameOf(path));

/* ADR 0185: the edge runs at most two list or read operations and queues none, so the
 * window sends at most two at a time and keeps the rest here. */
const PARALLEL = 2;
let epoch = 0, running = 0;
const queue: (() => void)[] = [];
const inflight = new Set<AbortController>();
function pump() {while (running < PARALLEL && queue.length) queue.shift()!();}
function run<T>(task: (signal: AbortSignal) => Promise<T>, timeoutMs: number | (() => number) = 60000): Promise<T> {
  const mine = epoch;
  return new Promise<T>((resolve, reject) => {
    queue.push(() => {
      if (mine !== epoch) {reject(new DOMException('Files were cleared.', 'AbortError')); return;}
      running++;
      const controller = new AbortController();
      inflight.add(controller);
      const timeout = setTimeout(() => controller.abort(), typeof timeoutMs === 'function' ? timeoutMs() : timeoutMs);
      task(controller.signal).then(resolve, reject).finally(() => {
        clearTimeout(timeout); inflight.delete(controller); running--; pump();
      });
    });
    pump();
  });
}

let stopDownload: (() => void) | null = null;
/* Drop every request, listing and preview. Tabs keep only their names when `keepTabs`. */
function drop(keepTabs: boolean) {
  epoch++; dragging = null; again.clear();
  for (const controller of inflight) controller.abort();
  inflight.clear();
  for (const waiting of queue.splice(0)) waiting();
  stopDownload?.(); stopDownload = null;
  for (const tab of state.tabs) release(tab.loaded);
  return keepTabs ? state.tabs.map(tab => ({...tab, loaded: null, readAt: null, busy: false, error: ''})) : [];
}
function reset(error = '') {
  drop(false);
  set({generation: null, listedAt: null, folders: {}, expanded: [], selected: null, filter: '', sort: 'name-asc', tabs: [], active: null, error, download: idle, upload: uploadIdle(),
    notice: '', errorRetry: false, ...manageQuiet()});
}
const setFolder = (path: string, node: Node) => set({folders: {...state.folders, [path]: node}});
const patchTab = (path: string, values: Partial<Tab>) => set({tabs: state.tabs.map(tab => tab.path === path ? {...tab, ...values} : tab)});

/* The owner (2026-10-21, ADR 0190 note): a transient failure of the home listing retries
 * itself after 1, 3 and 8 seconds. Each retry reads the status first, so a changed generation
 * is listed fresh; rows of another generation are never kept. While it retries, listed rows of
 * the current generation stay with the out-of-date note, or a neutral line says that Files
 * reconnects. Only then does a plain error with Retry show. A list is a read: no change is
 * retried, and a 409 keeps the computer-state rule below. These are application guards. */
type Reason = 'network' | 'server' | 'busy' | 'unavailable' | 'changed' | 'limit' | 'restarted' | 'refused';
const RETRY_DELAYS = [1000, 3000, 8000];
const FAILED: Record<Reason, string> = {
  network: 'Files could not reach your computer. Try again.',
  server: 'The Files service did not answer. Try again.',
  busy: 'Your computer was busy. Try again.',
  unavailable: 'Your computer did not send its files. Try again.',
  changed: 'Your files changed while they were listed. Try again.',
  limit: 'Your home folder took too long to list. Try again.',
  restarted: 'Your computer restarted, and its files could not be listed yet. Try again.',
  refused: 'Files could not list your home folder. Try again.'};
const RECONNECTING = 'Reconnecting to your computer…';
const RESTARTED = 'Your computer restarted. The list is refreshing…';
/* The class of a failed list. The edge answers 404 for a stale generation, a changed revision,
 * and a computer whose file service is not ready yet; it answers 429 when its slots are busy. */
function reasonOf(exc: unknown): Reason {
  const status = (exc as {status?: unknown} | null)?.status;
  if (typeof status === 'number') return status >= 500 ? 'server' : status === 429 ? 'busy'
    : status === 403 || status === 404 ? 'unavailable' : 'refused';
  const message = (exc as Error | null)?.message;
  return message === 'Folder changed.' ? 'changed' : message === 'Folder refresh limit.' || message === 'Folder check limit.' ? 'limit' : 'network';
}
// `homePending` is true from a failure until its retry sends the list; background checks wait.
let homeAttempt = 0, homeSerial = 0, homeKeep = false, homePending = false, homeTimer: ReturnType<typeof setTimeout> | null = null;
const statusWaiters: (() => void)[] = [];
function stopHomeRetry() {
  if (homeTimer !== null) clearTimeout(homeTimer);
  homeTimer = null; homeSerial++; homeAttempt = 0; homePending = false;
}
/* Clear the rows of a lost generation and close its tabs; keep the open folders for the next listing. */
function clearGeneration(notice: string) {
  const expanded = state.expanded;
  reset();
  set({expanded, notice});
}
/* `rows` says that listed rows of the current generation stay, marked out of date. `keep` says
 * that they stay after the last retry too (a refresh after a change); a failed background check
 * clears the tree after the last retry, as ADR 0190 says. */
function retryHome(reason: Reason, rows: boolean, keep = rows) {
  if (homeAttempt === 0) homeKeep = keep;
  if (reason === 'refused' || homeAttempt >= RETRY_DELAYS.length) {
    console.warn(`Files: the home listing failed (${reason}) after ${homeAttempt} automatic retries.`);
    const kept = rows && homeKeep && Boolean(state.folders['']?.folder);
    stopHomeRetry();
    if (kept) set({notice: ''});
    else {clearGeneration(''); set({error: FAILED[reason], errorRetry: true});}
    return;
  }
  console.info(`Files: the home listing failed (${reason}); automatic retry ${homeAttempt + 1} of ${RETRY_DELAYS.length}.`);
  if (homeTimer !== null) clearTimeout(homeTimer);
  const serial = ++homeSerial, delay = RETRY_DELAYS[homeAttempt++];
  set({error: '', errorRetry: false, notice: rows ? '' : reason === 'restarted' ? RESTARTED : RECONNECTING});
  homePending = true;
  homeTimer = setTimeout(() => {homeTimer = null; void retryNow(serial);}, delay);
}
/* Ask for the status and wait for the next status, or six seconds when no answer comes. */
const readStatus = () => new Promise<void>(resolve => {
  const done = () => {clearTimeout(timer); resolve();};
  const timer = setTimeout(() => {
    const at = statusWaiters.indexOf(done);
    if (at >= 0) statusWaiters.splice(at, 1);
    done();
  }, 6000);
  statusWaiters.push(done);
  checkComputer();
});
async function retryNow(serial: number) {
  // Read the status first, so that a new generation is listed as new.
  await readStatus();
  if (serial !== homeSerial) return;
  homePending = false;
  if (!state.csrf || document.hidden || state.status?.state !== 'awake') return;
  if (state.folders['']?.folder && state.generation === state.status.generation) void list('', false, false, true);
  else void refresh();
}
/* A listing or a check saw another generation: clear the tree and list the current one. */
function generationLost() {
  stopHomeRetry();
  clearGeneration(RESTARTED);
  retryHome('restarted', false);
}
/* Refresh and Retry start a new series of automatic retries. */
function userRefresh() {
  stopHomeRetry();
  set({notice: '', errorRetry: false});
  void refresh();
}

/* The home folder is listed when the computer is awake, not before. A first
 * listing waits for the first awake status after the page opens or after a start from
 * Files. Other clears still wait for an explicit Refresh; a Refresh during a status read waits
 * for that read (see refresh()). A list never wakes the computer. */
let wantHome = false;
// The owner (2026-10-19): when Files first shows after the page loads, it starts a stopped computer
// itself, once. A computer that sleeps later in the same page waits for a click or Refresh.
// `viewFirst` marks the first status after a Files view opens; the top bar chip never starts it.
let autoStarted = false, viewFirst = false;
function onStatus(value: Status) {
  const filesShown = !document.hidden && onScreen(FILES_VIEWS);
  const listed = state.generation, first = viewFirst && filesShown, recovering = Boolean(state.notice) || homePending;
  if (first) viewFirst = false;
  set({status: value});
  if (value.state !== 'awake') {
    // The owner (2026-10-21): a visible tree that lost the computer, for example while the
    // service restarts or stops, lists the home folder again once the computer is awake.
    // This also covers an empty tree and a start from outside Files.
    if ((value.state === 'asleep' || value.state === 'starting' || listed !== null || recovering) && filesShown) wantHome = true;
    stopHomeRetry();
    reset('');
  } else if (listed !== null && listed !== value.generation) {
    // The owner (2026-10-21): a changed generation while the computer is awake clears the old
    // tree and its tabs and lists the new generation without a Refresh.
    if (document.hidden) {stopHomeRetry(); reset('');}
    else {
      console.info('Files: the computer generation changed; listing again.');
      stopHomeRetry();
      clearGeneration(RESTARTED);
      void refresh();
    }
  }
  // The owner (2026-10-19): a computer that Files started lists its home folder once it is awake.
  // After a hidden tab, Files still waits for Refresh (ADR 0185); refresh() waits for its own status read.
  if (value.state === 'awake') {void observeActive(); void checkTree();}
  if (value.state === 'awake' && wantHome && !refreshWaiting && state.csrf && filesShown && state.generation === null && !state.folders['']) {
    wantHome = false;
    void list('', false, true);
  }
  if (value.state === 'asleep' && first && !autoStarted) {
    autoStarted = true;
    startFromFiles();
  }
  for (const resolve of statusWaiters.splice(0)) resolve();
}

// Folders that a change touched while their refresh was already running; they list once more.
const again = new Set<string>();
async function list(path: string, more = false, refresh = false, retain = false) {
  const {csrf} = state, node = state.folders[path];
  if (!csrf) return;
  if (node?.loading) {if (retain) again.add(path); return;}
  const previous = more || retain ? node?.folder ?? null : null;
  if (more && !previous) return;
  const mine = epoch, quiet = retain && Boolean(previous);
  setFolder(path, {folder: previous, loading: true, error: '', quiet, stale: quiet && node?.stale});
  try {await listing(path, previous, mine, more, refresh, retain);}
  finally {if (mine === epoch && again.delete(path) && state.folders[path]) void list(path, false, false, true);}
}
async function listing(path: string, previous: Folder | null, mine: number, more: boolean, refresh: boolean, retain: boolean) {
  const {csrf} = state;
  if (!path && !more) set({error: ''});
  try {
    const deadline = performance.now() + 15000;
    const page = (after: string, revision: string | null) => run(async signal => {
      if (retain && performance.now() >= deadline) throw new Error('Folder refresh limit.');
      return post<Folder>('/workspace/files/list', csrf, {signal, body: {path,
        after, revision, generation: previous ? previous.generation : refresh ? null : state.generation}});
    }, retain ? () => Math.max(1, deadline - performance.now()) : 60000);
    let value = await page(more ? previous?.next || '' : '', more ? previous?.revision || null : null);
    // Changes refresh the loaded range without clearing the scroll container or its rows.
    // As in ADR 0190, one revision is published only after the bounded range is complete.
    if (retain && previous) {
      let pages = 1;
      while (value.next && value.entries.length < previous.entries.length) {
        if (mine !== epoch) return;
        if (pages++ >= 32 || performance.now() >= deadline) throw new Error('Folder refresh limit.');
        // The edge refuses a next page of a changed revision with 404.
        const next = await page(value.next, value.revision)
          .catch(exc => {throw (exc as {status?: number}).status === 404 ? new Error('Folder changed.') : exc;});
        if (mine !== epoch) return;
        if (next.generation !== value.generation || next.revision !== value.revision
            || !next.entries.length || next.entries.length > 128) throw new Error('Folder changed.');
        value = {...next, entries: [...value.entries, ...next.entries]};
      }
      if (value.entries.length > 4096) throw new Error('Folder refresh limit.');
    }
    if (mine !== epoch) return;
    const status = state.status;
    if (status && (status.state !== 'awake' || status.generation !== value.generation)
        || state.generation !== null && state.generation !== value.generation) {generationLost(); return;}
    if (!path && !more) stopHomeRetry();
    set({generation: value.generation, ...(!path && !more ? {listedAt: Date.now(), notice: '', errorRetry: false} : {}),
      folders: {...state.folders, [path]: {loading: false, error: '',
        folder: {...value, entries: more && previous ? [...previous.entries, ...value.entries] : value.entries}}}});
  } catch (exc) {
    if (mine !== epoch) return;
    // A 409 says the computer is not awake. Files shows its state, not a folder error,
    // and lists the home folder when the computer is awake again.
    if ((exc as {status?: number}).status === 409) {
      checkComputer();
      if (!path && !more) {wantHome = true; stopHomeRetry(); reset(); return;}
    }
    // A changed revision refuses the next page: the member refreshes rather than mix two views.
    // The owner (2026-10-20): a failed refresh of listed rows keeps them, says plainly that
    // they may be out of date, and offers a retry. The rows grant nothing: every read and change
    // names the generation again, and the status poll still clears the tree on doubt.
    // The owner (2026-10-21): the home listing retries a transient failure by itself first.
    if (!path && !more) {
      const rows = Boolean(retain && previous);
      if (rows) setFolder(path, {folder: previous, loading: false, error: '', stale: true});
      else clearGeneration('');
      retryHome(reasonOf(exc), rows);
    }
    else if (retain && previous) setFolder(path, {folder: previous, loading: false, error: '', stale: true});
    else setFolder(path, {folder: retain ? null : previous, loading: false,
      error: more ? 'This folder changed. Refresh to see its current files.' : 'This folder is unavailable. Refresh and try again.'});
  }
}

/* ADR 0190: one visible folder in turn, through the existing page route.
 * A changed paged listing is rebuilt before publication. An old response never
 * replaces a foreground listing or a collapsed folder. No check starts compute. */
let treeChecking = false, treeCheckedAt = -Infinity, lastTreeFolder: string | null = null;
function visibleFolders() {
  return ['', ...treeRows(state.folders, state.expanded, state.filter).flatMap(row =>
    row.type === 'item' && row.entry.kind === 'directory' && row.expanded ? [row.path] : [])]
    .filter(path => state.folders[path]?.folder && !state.folders[path].loading && !state.folders[path].error);
}
function sameFolder(a: Folder, b: Folder) {
  return a.generation === b.generation && a.revision === b.revision && a.next === b.next
    && a.entries.length === b.entries.length && a.entries.every((entry, i) => {
      const other = b.entries[i];
      return entry.name === other.name && entry.kind === other.kind && entry.size === other.size && entry.modified_ns === other.modified_ns;
    });
}
function publishFolder(path: string, folder: Folder | null, error = '') {
  const entries = new Map((folder?.entries || []).map(entry => [entry.name, entry]));
  const invalid = (candidate: string, kind?: 'file' | 'directory') => {
    if (candidate === path || path && !candidate.startsWith(path + '/')) return false;
    const parts = (path ? candidate.slice(path.length + 1) : candidate).split('/');
    const entry = entries.get(parts[0]);
    // A partial prefix does not establish that a missing name was removed.
    if (!entry) return folder?.next == null;
    return parts.length > 1 ? entry.kind !== 'directory' : kind ? entry.kind !== kind : !shown(entry);
  };
  const folders = Object.fromEntries(Object.entries(state.folders).filter(([name]) => !invalid(name, 'directory')));
  const tabs = state.tabs.filter(tab => {
    if (!invalid(tab.path, 'file')) return true;
    release(tab.loaded);
    return false;
  });
  const oldActive = state.active;
  const active = tabs.some(tab => tab.path === oldActive) ? oldActive : tabs[0]?.path ?? null;
  set({picked: state.picked.filter(name => !invalid(name, entryOf(name)?.kind === 'directory' ? 'directory' : 'file')),
    folders: {...folders, [path]: {folder, loading: false, error}}, tabs, active,
    expanded: state.expanded.filter(name => !invalid(name, 'directory')),
    selected: state.selected && invalid(state.selected) ? null : state.selected,
    ...(!path ? {listedAt: Date.now()} : {})});
  if (!path && folder) stopHomeRetry();
  if (active && active !== oldActive) void readTab(active);
}
const treeEditing = () => state.manage.busy || Boolean(state.editing || state.menu || state.moving || state.trash.view || state.asking);
async function checkTree() {
  if (treeChecking || homePending || running >= PARALLEL || queue.length || state.upload.busy || treeEditing() || !state.csrf
      || state.status?.state !== 'awake' || state.generation === null || document.hidden
      || !onScreen('.files-tree') || performance.now() - treeCheckedAt < 5000) return;
  const candidates = visibleFolders();
  if (!candidates.length) return;
  const path = candidates[(candidates.indexOf(lastTreeFolder ?? '\0') + 1) % candidates.length];
  const previous = state.folders[path].folder!, mine = epoch, csrf = state.csrf, management = state.manage;
  const valid = () => mine === epoch && state.status?.state === 'awake' && state.generation === previous.generation
    && !document.hidden && onScreen('.files-tree') && !state.upload.busy && !treeEditing() && state.manage === management
    && !state.folders[path]?.loading
    && state.folders[path]?.folder === previous && visibleFolders().includes(path);
  treeChecking = true; treeCheckedAt = performance.now(); lastTreeFolder = path;
  const deadline = performance.now() + 15000;
  try {
    const page = (after: string, revision: string | null) => run(signal => post<Folder>(
      '/workspace/files/list', csrf, {signal, body: {path, after, revision, generation: previous.generation}}),
      Math.max(1, deadline - performance.now()));
    let folder = await page('', null);
    if (!valid()) return;
    if (folder.generation !== previous.generation) {generationLost(); return;}
    if (folder.revision === previous.revision && (folder.next !== null || folder.entries.length === previous.entries.length)
        && folder.entries.length <= previous.entries.length
        && folder.entries.every((entry, i) => entry.name === previous.entries[i].name)) {
      // Directory identity is unchanged. Keep the later loaded pages; their metadata
      // remains from their own last read, as with ordinary continuation pages.
      folder = {...previous, entries: [...folder.entries, ...previous.entries.slice(folder.entries.length)]};
    } else {
      let pages = 1;
      while (folder.next && folder.entries.length < previous.entries.length) {
        if (!valid() || queue.length || running >= PARALLEL) return;
        if (pages++ >= 32 || performance.now() >= deadline) throw new Error('Folder check limit.');
        const next = await page(folder.next, folder.revision)
          .catch(exc => {throw (exc as {status?: number}).status === 404 ? new Error('Folder changed.') : exc;});
        if (!valid()) return;
        if (next.generation !== previous.generation) {generationLost(); return;}
        if (next.revision !== folder.revision || !next.entries.length || next.entries.length > 128) throw new Error('Folder changed.');
        folder = {...next, entries: [...folder.entries, ...next.entries]};
      }
    }
    if (!valid()) return;
    if (folder.entries.length > 4096) throw new Error('Folder check limit.');
    if (!sameFolder(previous, folder) || state.folders[path].stale) publishFolder(path, folder);
  } catch (exc) {
    if (!valid()) return;
    // The owner (2026-10-21): a failed home check keeps the rows, marked out of date, while the
    // home listing retries; after the last retry the tree is cleared as ADR 0190 says.
    if (!path) {
      setFolder('', {folder: previous, loading: false, error: '', stale: true});
      retryHome(reasonOf(exc), true, false);
      return;
    }
    publishFolder(path, null, 'This folder could not be checked. Refresh to see its current files.');
    checkComputer();
  } finally {treeChecking = false;}
}

/* Open a media tab as a stream. A refused stream (an older image, another type)
 * leaves the ordinary read, which keeps its 20 MiB bound. */
async function streamTab(path: string, retried = false) {
  const tab = state.tabs.find(item => item.path === path), csrf = state.csrf, mine = epoch;
  if (!tab || !csrf || tab.busy) return;
  patchTab(path, {busy: true, error: '', stream: undefined});
  try {
    const value = await run(signal => post<{token: string; type: string; size: number}>(
      '/workspace/files/stream', csrf, {signal, body: {path, generation: tab.generation}}));
    const current = state.tabs.find(item => item.id === tab.id);
    if (mine !== epoch || !current) return;
    if (!/^[A-Za-z0-9_-]{43}$/.test(value.token) || !/^(video|audio)\/[a-z0-9.+-]+$/.test(value.type)) throw new Error();
    patchTab(path, {busy: false, readAt: Date.now(), size: value.size,
      stream: {url: '/workspace/files/media/' + value.token, type: value.type, retried}});
  } catch (_) {
    const current = state.tabs.find(item => item.id === tab.id);
    if (mine !== epoch || !current) return;
    patchTab(path, {busy: false});
    if (tab.size <= LIMIT) void readTab(path);
    else patchTab(path, {error: 'This file could not be played. Download it to open it on this device.'});
  }
}

function streamFailed(tab: Tab) {
  if (!tab.stream?.retried) void streamTab(tab.path, true);
  else patchTab(tab.path, {stream: undefined, error: 'This file cannot be played here. Download it to open it on this device.'});
}

async function readTab(path: string, save = false, automatic = false) {
  const tab = state.tabs.find(item => item.path === path), csrf = state.csrf;
  if (!tab || !csrf || tab.busy || automatic && tab.paused) return;
  // A streamed file downloads whole from its stream's address, beyond the 20 MiB read.
  if (tab.stream) {
    if (!save) return;
    stopDownload?.();
    const id = epoch;
    stopDownload = startDownload(tab.stream.url, path.split('/').at(-1)!, status => { if (id === epoch) set({download: status}); });
    return;
  }
  const folder = state.folders[parentOf(path)]?.folder, entry = entryOf(path);
  // A read names the generation of the listing that holds the file.
  if (!automatic && (!folder || folder.generation !== tab.generation
      || entry && entry.kind !== 'file' || !entry && folder.next === null)) {
    patchTab(path, {error: 'This file is not in the current listing. Open its folder in the tree to read it again.'}); return;
  }
  if (!automatic && (entry?.size ?? tab.size) > LIMIT) {patchTab(path, {error: 'Files can be read up to 20 MiB.'}); return;}
  const expected = automatic ? tab.generation : folder!.generation, mine = epoch;
  patchTab(path, {busy: true, error: '', ...(!automatic && entry ? {size: entry.size, modified_ns: entry.modified_ns} : {}), generation: expected});
  if (save) {stopDownload?.(); stopDownload = null; set({download: idle});}
  let value: LiveLoaded | null = null;
  try {
    value = await run(signal => bytes(path, expected, signal, csrf));
    const current = state.tabs.find(item => item.path === path);
    if (mine !== epoch || !current || current.id !== tab.id || automatic && (current.paused || current.revision !== tab.revision || state.active !== path)
        || state.status?.state !== 'awake' || state.status.generation !== expected) {
      if (mine === epoch && current?.id === tab.id) patchTab(path, {busy: false});
      URL.revokeObjectURL(value.url); return;
    }
    const changed = current.loaded !== null && current.loaded.digest !== value.digest;
    const oldLines = current.loaded?.text?.split('\n') || [];
    const marked = changed && value.text !== undefined ? value.text.split('\n').flatMap((line, i) => line !== oldLines[i] ? [i] : []) : [];
    // An unchanged deck keeps its rendering; a changed one renders again.
    const slides = changed ? undefined : current.loaded?.slides;
    if (current.loaded) {
      URL.revokeObjectURL(current.loaded.url);
      if (!slides && typeof current.loaded.slides === 'object') URL.revokeObjectURL(current.loaded.slides.url);
    }
    patchTab(path, {loaded: slides ? {...value, slides} : value, size: value.blob.size, readAt: Date.now(), busy: false,
      ...(changed ? {updatedAt: Date.now(), marked} : {})});
    if (!slides && DECKS.includes(value.type)) void renderSlides(path, value.digest, expected);
    if (save) {
      const url = URL.createObjectURL(value.blob), id = epoch;
      const stop = startDownload(url, value.name, status => {
        if (id === epoch) set({download: status});
        if (!status.busy) URL.revokeObjectURL(url);
      });
      stopDownload = () => {stop(); URL.revokeObjectURL(url);};
    }
  } catch (exc) {
    if (value) URL.revokeObjectURL(value.url);
    const current = state.tabs.find(current => current.id === tab.id);
    if (mine === epoch && current) {
      if (automatic && (current.paused || current.revision !== tab.revision || state.active !== path)) {
        patchTab(path, {busy: false}); return;
      }
      if (automatic && current.loaded) {
        release(current.loaded);
        patchTab(path, {loaded: null});
      }
      patchTab(path, {busy: false, error: (exc as Error).name === 'AbortError'
      ? 'The file read took too long. Try again.' : (exc as Error).message || 'The file could not be read.'});
    }
  }
}

async function renderSlides(path: string, digest: string, generation: number) {
  const csrf = state.csrf, mine = epoch;
  const update = (slides: Loaded | 'busy' | 'none') => {
    const current = state.tabs.find(item => item.path === path);
    if (mine !== epoch || !current?.loaded || current.loaded.digest !== digest) {
      if (typeof slides === 'object') URL.revokeObjectURL(slides.url);
      return;
    }
    patchTab(path, {loaded: {...current.loaded, slides}});
  };
  if (!csrf) return;
  update('busy');
  try {
    update(await run(signal => bytes(path, generation, signal, csrf, 'render'), 90000));
  } catch (_) {
    update('none');
  }
}

/* The slides of a deck that a bot showed, rendered in the computer as a Files tab renders
 * them. The computer's file must be the shown version (its SHA-256) before and after the rendering. */
/* A deck pane renders only once the Files session has its token and an awake status. Opening a pane can
 * restart the session, which clears both while the computer stays on (2026-11-12). */
export function useShownDeckReady() {
  const files = useFiles();
  return Boolean(files.csrf) && files.status?.state === 'awake' && typeof files.status.generation === 'number';
}
/* The pane's effect can run again while a rendering is still in flight, when the computer's status
 * reaches the pane after the Files session already had it. One deck at one generation renders once: a second
 * caller shares the first rendering, and each caller gets its own object URL to revoke. */
const shownRenders = new Map<string, Promise<Loaded | 'changed'>>();
export async function renderShownDeck(path: string, digest: string): Promise<Loaded | 'off' | 'changed'> {
  const csrf = state.csrf, generation = state.status?.state === 'awake' ? state.status.generation : null;
  if (!csrf || typeof generation !== 'number') return 'off';
  const key = [path, digest, generation].join('\0');
  let shared = shownRenders.get(key);
  if (!shared) {
    shared = (async () => {
      const same = async () => (await run(signal => post<{sha256: string}>('/workspace/files/observe', csrf,
        {signal, body: {path, generation}}))).sha256 === digest;
      if (!await same()) return 'changed' as const;
      const slides = await run(signal => bytes(path, generation, signal, csrf, 'render'), 90000);
      if (await same()) return slides;
      URL.revokeObjectURL(slides.url);
      return 'changed' as const;
    })();
    shownRenders.set(key, shared);
    const settled = shared;
    // The shared result keeps no URL of its own; the entry ends when the rendering ends.
    void settled.then(value => { if (typeof value === 'object') URL.revokeObjectURL(value.url); }, () => undefined)
      .finally(() => { if (shownRenders.get(key) === settled) shownRenders.delete(key); });
  }
  const value = await shared;
  return typeof value === 'object' ? {...value, url: URL.createObjectURL(value.blob)} : value;
}

// One digest check per visible window. Status drives the cadence, without another timer.
let observing = false, observedAt = -Infinity;
async function observeActive() {
  const tab = state.tabs.find(item => item.path === state.active);
  if (observing || running || queue.length || state.upload.busy || !state.csrf || !tab?.loaded || tab.busy || tab.paused
      || state.status?.state !== 'awake' || document.hidden || !onScreen('.files-preview')
      || Date.now() - observedAt < 5000) return;
  const mine = epoch;
  observing = true; observedAt = Date.now();
  try {
    const value = await run(signal => post<{generation: number; size: number; sha256: string}>(
      '/workspace/files/observe', state.csrf, {signal, body: {path: tab.path, generation: tab.generation}}));
    const current = state.tabs.find(item => item.id === tab.id);
    if (mine !== epoch || !current || current.paused || current.revision !== tab.revision || state.active !== tab.path) return;
    if (Object.keys(value).sort().join(',') !== 'generation,sha256,size' || value.generation !== tab.generation
        || !Number.isSafeInteger(value.size) || value.size < 0 || value.size > LIMIT
        || typeof value.sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(value.sha256)) throw new Error();
    if (value.sha256 !== current.loaded?.digest) await readTab(tab.path, false, true);
  } catch (_) {
    const current = state.tabs.find(item => item.id === tab.id);
    if (mine !== epoch || !current || current.paused || current.revision !== tab.revision || state.active !== tab.path) return;
    release(current.loaded);
    patchTab(tab.path, {loaded: null, error: 'The current file could not be checked. Refresh to read it again.'});
    checkComputer();
  } finally {observing = false;}
}
function pauseTab(path: string) {
  const tab = state.tabs.find(item => item.path === path);
  if (!tab) return;
  patchTab(path, {paused: !tab.paused, revision: tab.revision + 1});
  if (tab.paused) void observeActive();
}

/* The owner (2026-10-19): an Upload button in the Files header and files dropped from the
 * device on a folder row or the tree. Choosing or dropping the files is the explicit send.
 * Files go one at a time into the selected folder, or Home, and stop at the first failure. */
const UPLOAD_COUNT = 20;
export const uploadFolder = () => {
  const selected = state.selected;
  return selected ? entryOf(selected)?.kind === 'directory' ? selected : parentOf(selected) : '';
};
const uploadable = (file: File) => file.size <= UPLOAD_LIMIT && Boolean(file.name) && !file.name.startsWith('.')
  && !/[\\/\x00-\x1f\x7f]/.test(file.name);
const place = (folder: string) => '~/' + (folder ? folder + '/' : '');
export const canUpload = () => state.status?.state === 'awake' && state.status.upload === true
  && state.generation !== null && Boolean(state.folders['']?.folder) && !state.upload.busy && !state.manage.busy;

function sendUpload(file: File, path: string, generation: number, csrf: string, signal: AbortSignal,
                    progress: (value: number) => void): Promise<void> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    const abort = () => request.abort();
    const done = () => signal.removeEventListener('abort', abort);
    const fail = () => {done(); reject(new Error('Upload not confirmed. Refresh the folder before trying again. Existing names are never replaced.'));};
    request.open('POST', '/workspace/files/upload');
    request.withCredentials = true;
    request.timeout = 60000;
    request.setRequestHeader('Content-Type', 'application/octet-stream');
    request.setRequestHeader('X-CSRFToken', csrf);
    request.setRequestHeader('X-Workspace-Path', encodeURIComponent(path));
    request.setRequestHeader('X-Workspace-Generation', String(generation));
    request.upload.onprogress = event => {if (event.lengthComputable) progress(Math.floor(event.loaded * 100 / Math.max(1, event.total)));};
    request.onerror = request.ontimeout = request.onabort = fail;
    request.onload = () => {
      done();
      try {
        const value = JSON.parse(request.responseText);
        if (request.status !== 200 || request.responseURL !== new URL('/workspace/files/upload', location.href).href
            || Object.keys(value).sort().join(',') !== 'generation,sha256,size'
            || value.generation !== generation || value.size !== file.size
            || typeof value.sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(value.sha256)) throw new Error();
        resolve();
      } catch (_) {fail();}
    };
    signal.addEventListener('abort', abort, {once: true});
    if (signal.aborted) {done(); fail(); return;}
    request.send(file);
  });
}

async function uploadFiles(files: File[], folder: string) {
  const generation = state.generation, csrf = state.csrf;
  if (!files.length || !canUpload() || generation === null || !csrf) return;
  if (folder && entryOf(folder)?.kind !== 'directory') return;
  const refused = files.length > UPLOAD_COUNT ? `Upload up to ${UPLOAD_COUNT} files at a time.`
    : files.some(file => !uploadable(file)) ? `${files.find(file => !uploadable(file))!.name || 'This file'} cannot be uploaded. Choose visible files up to 64 MiB each.` : '';
  if (refused) {set({upload: {...uploadIdle(), error: true, message: refused}}); return;}
  const mine = epoch, total = files.length;
  let sent = 0;
  for (const file of files) {
    set({upload: {busy: true, name: file.name, folder, progress: 0, message: '', error: false, done: sent, total}});
    try {
      await run(signal => sendUpload(file, join(folder, file.name), generation, csrf, signal, progress => {
        if (mine === epoch) set({upload: {...state.upload, progress}});
      }));
    } catch (error) {
      if (mine !== epoch) return;
      set({upload: {...uploadIdle(), error: true, message: `${file.name}: ${(error as Error).message}`
        + (total - sent > 1 ? ` ${total - sent - 1} more not sent.` : '')}});
      if (sent) void list(folder, false, false, true);
      return;
    }
    if (mine !== epoch) return;
    sent++;
  }
  set({upload: {...uploadIdle(), message: `Uploaded ${total === 1 ? files[0].name : `${total} files`} to ${place(folder)}.`}});
  if (folder && !state.expanded.includes(folder)) set({expanded: [...state.expanded, folder]});
  await list(folder, false, false, true);
}

/* ADR 0188: every change names the generation of the current listing. A known refusal (422)
 * changed nothing; any other failure is not confirmed, so the page asks for Refresh and
 * never sends the change again by itself. Bots share the computer and can change files too. */
export const canManage = () => state.status?.state === 'awake' && state.status.manage === true
  && state.generation !== null && Boolean(state.folders['']?.folder);
const UNCONFIRMED = 'Change not confirmed. Refresh before trying again.';
const REFUSED: Record<string, string> = {
  exists: 'That name is already used there. Nothing changed.',
  'not-found': 'It is no longer there, or its folder is gone. Refresh to see the current files. Nothing changed.',
  limit: 'This is too large for one change. Nothing changed.',
  'invalid-request': 'This change is not allowed. Nothing changed.',
  changed: 'Files changed. Refresh and try again. Nothing changed.',
};
export function nameProblem(name: string) {
  if (!name) return 'Enter a name.';
  if (name.startsWith('.')) return 'A name cannot start with a dot.';
  if (/[\\/\x00-\x1f\x7f]/.test(name)) return 'A name cannot hold a slash or a control character.';
  if (new TextEncoder().encode(name).length > 255) return 'The name is too long.';
  return '';
}
async function change<T extends {generation: number}>(route: string, body: Record<string, unknown>): Promise<T> {
  const csrf = state.csrf, generation = state.generation;
  if (!csrf || generation === null) throw new Error(UNCONFIRMED);
  return run(async signal => {
    let response: Response;
    try {
      response = await fetch('/workspace/files/' + route, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf}, body: JSON.stringify({...body, generation}), signal});
    } catch (_) {throw new Error(UNCONFIRMED);}
    if (response.status === 409) {checkComputer(); throw new Error('Your computer is off or unavailable. ' + UNCONFIRMED);}
    const value = await response.json().catch(() => null);
    if (response.status === 422 && !response.redirected && value && typeof value.error === 'string' && REFUSED[value.error])
      throw new Error(REFUSED[value.error]);
    if (!response.ok || response.redirected || !value || value.generation !== generation) throw new Error(UNCONFIRMED);
    return value as T;
  });
}
/* Lists the loaded or open folders that a change touched again, so the tree shows the result. */
/* The owner (2026-10-20): the old rows and the header tools stay while the new rows load, so
 * a refresh is not a busy change. A change made meanwhile lists its folder once more. */
async function relist(...folders: string[]) {
  await Promise.all([...new Set(folders)].filter(folder => !folder || state.folders[folder]?.folder || state.expanded.includes(folder))
    .map(folder => list(folder, false, false, true)));
}
const under = (path: string, root: string) => path === root || path.startsWith(root + '/');
/* A moved or trashed item: its tabs close and its loaded listings go; a move selects its new path. */
function forget(from: string, to: string | null) {
  for (const tab of state.tabs.filter(item => under(item.path, from))) closeTab(tab.path);
  set({picked: state.picked.filter(path => !under(path, from)),
    folders: Object.fromEntries(Object.entries(state.folders).filter(([path]) => !path || !under(path, from))),
    expanded: state.expanded.filter(path => !under(path, from)),
    selected: state.selected !== null && under(state.selected, from) ? to ?? (parentOf(from) || null) : state.selected});
}
async function act<T extends {generation: number}>(working: string, route: string, body: Record<string, unknown>,
                                                   done: (value: T) => Promise<void> | void) {
  if (!canManage() || state.manage.busy || state.upload.busy) return false;
  const mine = epoch;
  set({manage: {...manageIdle(), busy: true, message: working}, menu: null});
  try {
    const value = await change<T>(route, body);
    if (mine !== epoch) return false;
    await done(value);
    return true;
  } catch (error) {
    if (mine === epoch) set({manage: {...manageIdle(), error: true, message: (error as Error).message || UNCONFIRMED}});
    return false;
  }
}
const finished = (message: string, undo: Manage['undo'] = null) => set({manage: {...manageIdle(), message, undo}});
const itemsLabel = (items: number) => items === 1 ? '1 item' : `${items} items`;

function startEdit(view: string, kind: Editing['kind'], path: string) {
  if (!canManage() || state.manage.busy || state.upload.busy) return;
  if (kind === 'create' && path && !state.expanded.includes(path)) toggle(path);
  set({editing: {view, kind, path}, menu: null, selected: kind === 'rename' ? path : state.selected});
}
async function createFolder(folder: string, name: string) {
  const path = join(folder, name);
  await act('Creating folder…', 'mkdir', {path}, async () => {
    finished(`Created ${place(path)}.`);
    if (folder && !state.expanded.includes(folder)) set({expanded: [...state.expanded, folder]});
    await relist(folder);
    set({selected: path});
  });
}
async function movePath(path: string, destination: string, renamed = false) {
  if (destination === path || under(destination, path)) return;
  await act(renamed ? 'Renaming…' : 'Moving…', 'move', {path, destination}, async () => {
    forget(path, destination);
    finished(renamed ? `Renamed ${nameOf(path)} to ${nameOf(destination)}.` : `Moved ${nameOf(path)} to ${place(parentOf(destination))}.`);
    const target = parentOf(destination);
    if (target && !state.expanded.includes(target)) set({expanded: [...state.expanded, target]});
    await relist(parentOf(path), target);
  });
}
async function trashPath(path: string) {
  const entry = entryOf(path);
  if (!entry || entry.kind !== 'file' && entry.kind !== 'directory') return;
  await act('Moving to Trash…', 'trash', {path}, async (value: {generation: number; id: string; items: number}) => {
    forget(path, null);
    finished(`Moved ${nameOf(path)}${entry.kind === 'directory' ? ` and ${itemsLabel(value.items)} in it` : ''} to Trash.`,
      [{id: value.id, name: nameOf(path)}]);
    if (state.trash.loaded) set({trash: {...state.trash, loaded: false}});
    await relist(parentOf(path));
  });
}
async function restoreEntry(id: string, name: string) {
  await act('Restoring…', 'restore', {id}, async (value: {generation: number; path: string}) => {
    finished(`Restored ${name} to ${place(parentOf(value.path))}.`);
    set({trash: {...state.trash, entries: state.trash.entries.filter(entry => entry.id !== id), confirm: null}, selected: value.path});
    const folder = parentOf(value.path);
    if (folder && state.folders[folder]?.folder && !state.expanded.includes(folder)) set({expanded: [...state.expanded, folder]});
    await relist(folder);
  });
}
async function loadTrash() {
  if (!canManage() || state.trash.loading) return;
  const mine = epoch;
  set({trash: {...state.trash, loading: true, error: ''}});
  try {
    const value = await change<{generation: number; entries: TrashEntry[]; more: boolean}>('trash-list', {});
    if (mine !== epoch) return;
    set({trash: {...state.trash, loading: false, loaded: true, entries: value.entries, more: value.more}});
  } catch (error) {
    if (mine === epoch) set({trash: {...state.trash, loading: false, error: (error as Error).message === UNCONFIRMED
      ? 'Trash could not be read. Refresh and try again.' : (error as Error).message}});
  }
}
async function purgeEntry(entry: TrashEntry) {
  await act('Deleting for ever…', 'purge', {id: entry.id}, (value: {generation: number; removed: number; remaining: number}) => {
    set({trash: {...state.trash, confirm: null, entries: value.removed ? state.trash.entries.filter(item => item.id !== entry.id) : state.trash.entries}});
    finished(value.removed ? `Deleted ${nameOf(entry.path)} for ever.` : `Part of ${nameOf(entry.path)} remains in Trash. Delete it for ever again to continue.`);
  });
}
async function emptyTrash() {
  await act('Emptying Trash…', 'empty', {}, async (value: {generation: number; removed: number; remaining: number}) => {
    set({trash: {...state.trash, confirm: null}});
    finished(value.remaining ? `Some items remain in Trash. Empty trash again to continue.` : 'Trash is empty.');
    set({manage: {...state.manage, busy: false}});
    await loadTrash();
  });
}

/* ADR 0191: a bounded sequence of existing individual changes, never a transaction.
 * Stop on the first failed/unknown reply. Epoch loss sends no further writes. */
const PICK_LIMIT = 100;
const effectivePaths = (paths: string[]) => [...new Set(paths)].filter(path => !paths.some(parent => parent !== path && under(path, parent)));
async function changePicked(kind: 'move' | 'trash', selected: string[], folder = '') {
  if (!canManage() || state.manage.busy || state.upload.busy) return;
  const paths = effectivePaths(selected);
  const refuse = (message: string) => set({manage: {...manageIdle(), error: true, message}});
  if (!paths.length || paths.length > PICK_LIMIT || paths.some(path => !['file', 'directory'].includes(entryOf(path)?.kind ?? ''))) {
    refuse('The selection is no longer listed. Refresh and select the items again.'); return;
  }
  if (kind === 'move' && (paths.some(path => !moveTarget(path, folder))
      || folder && entryOf(folder)?.kind !== 'directory')) {
    refuse('Choose a different destination outside the selected folders. Nothing changed.'); return;
  }
  if (kind === 'move' && new Set(paths.map(nameOf)).size !== paths.length) {
    refuse('Selected items have the same name. Move them separately. Nothing changed.'); return;
  }
  const mine = epoch, generation = state.generation, touched = new Set(paths.map(parentOf));
  const current = () => mine === epoch && state.generation === generation && canManage();
  const undo: NonNullable<Manage['undo']> = [];
  let done = 0, failure = '';
  set({picked: [], anchor: null, menu: null, moving: null, editing: null,
    manage: {...manageIdle(), busy: true}});
  for (const path of paths) {
    if (!current()) return;
    set({manage: {...state.manage, message: `${kind === 'move' ? 'Moving' : 'Moving to Trash'} ${done + 1} of ${paths.length} · ${nameOf(path)}…`}});
    try {
      if (kind === 'move') {
        const destination = join(folder, nameOf(path));
        await change('move', {path, destination});
        if (!current()) return;
        forget(path, destination);
      } else {
        const value = await change<{generation: number; id: string; items: number}>('trash', {path});
        if (!current()) return;
        forget(path, null);
        undo.unshift({id: value.id, name: nameOf(path)});
        set({trash: {...state.trash, loaded: false}});
      }
      done++;
    } catch (error) {
      if (!current()) return;
      failure = `Stopped at ${nameOf(path)}: ${(error as Error).message || UNCONFIRMED} ${paths.length - done - 1} not attempted. Refresh before trying again.`;
      break;
    }
  }
  if (!current()) return;
  if (kind === 'move') {
    touched.add(folder);
    if (folder && !state.expanded.includes(folder)) set({expanded: [...state.expanded, folder]});
  }
  set({manage: {...manageIdle(), error: Boolean(failure), undo: undo.length ? undo : null,
    message: `${done} of ${paths.length} ${paths.length === 1 ? 'item' : 'items'} moved ${kind === 'trash' ? 'to Trash' : 'to ' + place(folder)}.${failure ? ' ' + failure : ''}`}});
  await relist(...touched);
}
async function undoPicked(entries: NonNullable<Manage['undo']>) {
  if (!canManage() || state.manage.busy || state.upload.busy) return;
  const mine = epoch, generation = state.generation, touched = new Set<string>();
  const current = () => mine === epoch && generation === state.generation && canManage();
  let done = 0, failure = '';
  set({manage: {...manageIdle(), busy: true}, picked: [], anchor: null});
  for (const entry of entries) {
    if (!current()) return;
    set({manage: {...state.manage, message: `Restoring ${done + 1} of ${entries.length} · ${entry.name}…`}});
    try {
      const value = await change<{generation: number; path: string}>('restore', {id: entry.id});
      if (!current()) return;
      touched.add(parentOf(value.path));
      set({trash: {...state.trash, entries: state.trash.entries.filter(item => item.id !== entry.id), loaded: false}});
      done++;
    } catch (error) {
      if (!current()) return;
      failure = `Stopped at ${entry.name}: ${(error as Error).message || UNCONFIRMED} ${entries.length - done - 1} not attempted. Check Trash before another restore.`;
      break;
    }
  }
  if (!current()) return;
  set({manage: {...manageIdle(), error: Boolean(failure), message: `${done} of ${entries.length} items restored.${failure ? ' ' + failure : ''}`}});
  await relist(...touched);
}

/* ADR 0188 amendment (owner, 2026-10-21): every Move to Trash asks first unless the member chose
 * "Don't ask again". The question is inline in the Files view that asked; focus returns afterwards. */
let askOrigin: HTMLElement | null = null;
function requestTrash(view: string, paths: string[], multi: boolean, origin: HTMLElement | null = document.activeElement as HTMLElement | null) {
  if (!canManage() || state.manage.busy || state.upload.busy || !paths.length) return;
  if (!askBeforeTrash()) {void (multi ? changePicked('trash', paths) : trashPath(paths[0])); return;}
  askOrigin = origin;
  set({asking: {view, paths: [...paths], multi}, menu: null, moving: null, editing: null});
}

function openFile(path: string) {
  const entry = entryOf(path), folder = state.folders[parentOf(path)]?.folder;
  if (!entry || !folder || entry.kind !== 'file' || entry.size > LIMIT && !streams(path, entry.size)) return;
  let tabs = state.tabs;
  if (!tabs.some(tab => tab.path === path)) {
    tabs = [...tabs, {id: ++tabSerial, paused: false, revision: 0, updatedAt: null, marked: [], path, size: entry.size, modified_ns: entry.modified_ns, generation: folder.generation,
      loaded: null, readAt: null, busy: false, error: ''}];
    while (tabs.length > MAX_TABS) {
      const oldest = tabs.find(tab => tab.path !== path)!;
      release(oldest.loaded);
      tabs = tabs.filter(tab => tab !== oldest);
    }
  }
  set({tabs, active: path, selected: path});
  const tab = tabs.find(item => item.path === path)!;
  if (!tab.loaded && !tab.stream) void (streams(path, tab.size) ? streamTab(path) : readTab(path));
}
function showTab(path: string) {
  set({active: path, selected: path});
  const tab = state.tabs.find(item => item.path === path);
  if (tab && !tab.loaded && !tab.stream && !tab.busy) void (streams(path, tab.size) ? streamTab(path) : readTab(path));
  else void observeActive();
}
function closeTab(path: string) {
  const index = state.tabs.findIndex(tab => tab.path === path);
  if (index < 0) return;
  const tab = state.tabs[index];
  release(tab.loaded);
  const tabs = state.tabs.filter(item => item !== tab);
  if (state.active !== path) {set({tabs}); return;}
  const next = tabs[Math.min(index, tabs.length - 1)]?.path ?? null;
  set({tabs, active: next});
  if (next) showTab(next);
}
function toggle(path: string) {
  const open = state.expanded.includes(path);
  set({expanded: open ? state.expanded.filter(item => item !== path) : [...state.expanded, path], selected: path});
  if (!open && !state.folders[path]?.folder) void list(path);
}

/* ADR 0189: open a file the conversation named. Its folders open in order through the normal
 * list, the file opens as a tab through the normal read, and each names the current generation. */
/* Wait while a folder's listing is in flight, then list it when it is not loaded yet. A second
 * click on an entry used to find the folder still loading and report the file missing. */
function settled(folder: string, mine: number) {
  if (!state.folders[folder]?.loading) return Promise.resolve();
  return new Promise<void>(resolve => {
    const done = () => {listeners.delete(check); clearTimeout(timer); resolve();};
    const check = () => {if (mine !== epoch || !state.folders[folder]?.loading) done();};
    const timer = setTimeout(done, 60000);
    listeners.add(check);
  });
}
async function findEntry(folder: string, name: string) {
  // The edge scans at most 4,096 entries of a folder, in pages of 128.
  const mine = epoch;
  for (let page = 0; page < 32; page++) {
    await settled(folder, mine);
    if (mine !== epoch) return undefined;
    const node = state.folders[folder];
    if (!node?.folder || node.error) return undefined;
    const entry = node.folder.entries.find(item => item.name === name);
    if (entry || !node.folder.next) return entry;
    await list(folder, true);
  }
  return undefined;
}
/* ADR 0189: open an "In this conversation" entry. Its folders open in order through the Files
 * list route and the file opens as a tab through the read route, each at the current
 * generation. One open runs per entry, and the result is said under the entry. */
async function reveal(path: string, onOpen: (path: string) => void) {
  if (conversationFiles.opening === path) return;
  const say = (text: string, error = false) => setConversation({note: {path, text, error}});
  setConversation({note: null, opening: path});
  try {
    if (state.status?.state !== 'awake' || !state.folders['']?.folder) {
      say('Choose the file again when your computer’s files are listed.'); return;
    }
    const mine = epoch, parts = path.split('/');
    let folder = '';
    for (const [index, name] of parts.entries()) {
      const entry = await findEntry(folder, name), last = index === parts.length - 1;
      if (mine !== epoch) {say('Your computer changed. Choose the file again.'); return;}
      if (!entry || !shown(entry) || entry.kind !== (last ? 'file' : 'directory')) {
        say('This file is no longer on your computer.', true); return;
      }
      if (last) {
        if (entry.size > LIMIT && !streams(path, entry.size)) {set({selected: path}); say('Files can be read up to 20 MiB.', true); return;}
        onOpen(path); return;
      }
      folder = join(folder, name);
      if (!state.expanded.includes(folder)) set({expanded: [...state.expanded, folder]});
      await settled(folder, mine);
      if (mine === epoch && !state.folders[folder]?.folder) await list(folder);
      if (mine !== epoch) {say('Your computer changed. Choose the file again.'); return;}
    }
  } finally {
    if (conversationFiles.opening === path) setConversation({opening: ''});
  }
}

/* Refresh lists the home folder in the current generation again, then the open folders,
 * and reads the shown tab again. The other tabs read again when they are chosen. */
// A Refresh waits for its status read; meanwhile only that Refresh lists the home folder.
let refreshSerial = 0, refreshWaiting = false;
/* The last Files view closed or the session ended: a waiting Refresh ends with no list or start. */
function endRefreshWait() {refreshSerial++; refreshWaiting = false;}
async function refresh() {
  // Only an awake computer is listed; otherwise Refresh asks for the status again.
  // ADR 0185 amendment (2026-10-24): this Refresh waits for that one status read, for example
  // just after a hidden tab is shown. Awake then lists as below, and off is the explicit start.
  // A hidden tab, a closed Files view, a later Refresh, another state, no status within six
  // seconds, or the end of the Files session ends it with no list.
  if (state.status?.state !== 'awake') {
    const mine = ++refreshSerial;
    refreshWaiting = true;
    await readStatus();
    if (mine !== refreshSerial) return;
    refreshWaiting = false;
    // The read changed the status after the check above.
    const read = (state.status as Status | null)?.state;
    // A hidden tab is not on screen, and hiding it publishes an unknown status first.
    if (!onScreen(FILES_VIEWS)) return;
    if (read === 'asleep') {startFromFiles(); return;}
    if (read !== 'awake') return;
    // This Refresh lists the home folder; the status handler did not.
    wantHome = false;
  }
  const tabs = drop(true), expanded = state.expanded;
  set({generation: null, listedAt: null, folders: {}, error: '', tabs, download: idle, upload: uploadIdle(), ...manageQuiet()});
  const mine = epoch;
  await list('', false, true);
  const levels = [...new Set(expanded.map(path => path.split('/').length))].sort((a, b) => a - b);
  for (const level of levels) {
    if (mine !== epoch) return;
    await Promise.all(expanded.filter(path => path.split('/').length === level)
      .filter(path => entryOf(path)?.kind === 'directory').map(path => list(path)));
  }
  if (mine !== epoch) return;
  set({expanded: state.expanded.filter(path => state.folders[path]?.folder)});
  if (state.active) void readTab(state.active);
}

let users = 0, stopSession: (() => void) | null = null, firstAuthorizing = false;
type Authorization = {csrf: string; eligibility_pending?: boolean};
const AUTHORIZED_FAILED = 'File access could not be authorized. Reload and try again.';
/* A 5xx, a timeout or no answer means that the computer's host is down, not that access was
 * refused. The page says so and keeps trying while it is shown. */
const COMPUTER_DOWN = 'Your computer is not available right now. The page tries again shortly.';
const hostDown = (exc: unknown) => {
  const status = (exc as {status?: unknown} | null)?.status;
  if (typeof status === 'number') return status >= 500;
  // fetch rejects with TypeError when nothing answers; a timeout aborts the request.
  return exc instanceof TypeError || ['AbortError', 'TimeoutError'].includes((exc as Error | null)?.name ?? '');
};
/* A 401 or 403 from the Files edge means that the session's login or CSRF token is no longer
 * current, for example after the sign-in ended and the member signed in again. The session is
 * authorized again, then its status is read, after 0, 1, 3 and 8 seconds, then every 15 seconds.
 * Right after a new sign-in the server can answer `eligibility_pending` until the node holds the
 * login, and that can take minutes. The retries run only while the page is visible: a hidden page
 * pauses them, and showing or focusing the page tries again at once. After 10 minutes of visible
 * waiting, a still refused login makes the page say that the sign-in changed. The edge checks every
 * request; these retries grant nothing. */
const AUTHORIZE_DELAYS = [1000, 3000, 8000];
const SLOW_DELAY = 15000, AUTHORIZE_WAIT = 10 * 60000;
const authorized = (value: Authorization) => typeof value.csrf === 'string' && Boolean(value.csrf) && value.csrf.length <= 256;
const refusedSignIn = (exc: unknown) => [401, 403].includes((exc as {status?: unknown} | null)?.status as number);
/* Waits for the delay while the page is visible. A hidden page stops the wait; when the page is shown
 * or focused again the wait ends at once. The result is how long the page was hidden. */
function visibleWait(ms: number, signal: {stop?: () => void}) {
  return new Promise<number>(resolve => {
    let timer: ReturnType<typeof setTimeout> | undefined, hiddenAt = document.hidden ? performance.now() : 0;
    const done = () => {
      clearTimeout(timer); document.removeEventListener('visibilitychange', change); window.removeEventListener('focus', wake);
      signal.stop = undefined; resolve(hiddenAt ? performance.now() - hiddenAt : 0);
    };
    const wake = () => {if (!document.hidden) done();};
    const change = () => {
      if (!document.hidden) {done(); return;}
      clearTimeout(timer); timer = undefined;
      if (!hiddenAt) hiddenAt = performance.now();
    };
    document.addEventListener('visibilitychange', change);
    window.addEventListener('focus', wake);
    signal.stop = done;
    if (!hiddenAt) timer = setTimeout(done, ms);
  });
}
function startSession(pageToken: string) {
  const request = new AbortController(), waiting: {stop?: () => void} = {};
  let live = true, unsubscribe: (() => void) | null = null, serial = 0;
  set(fresh());
  const timeout = setTimeout(() => request.abort(), 15000);
  const again = async (error = '') => {
    const mine = ++serial, current = () => live && mine === serial;
    waiting.stop?.();
    let attempt = 0, deadline = performance.now() + AUTHORIZE_WAIT;
    set({authorizing: true, waitingSignIn: false, signIn: false, error});
    if (unsubscribe) markComputerUnavailable(); else onStatus(unavailable);
    for (;;) {
      let pending = false, signIn = false, down = false;
      try {
        const value = await post<Authorization>('/desktop/authorize', pageToken, {signal: AbortSignal.timeout(15000)});
        if (!current()) return;
        if (!authorized(value)) throw new Error();
        pending = value.eligibility_pending === true;
        set({csrf: value.csrf});
        await post<Status>('/workspace/files/status', value.csrf, {signal: AbortSignal.timeout(5000)});
        if (!current()) return;
        console.info('Files: the session was authorized again.');
        set({authorizing: false, waitingSignIn: false, error: ''});
        if (unsubscribe) checkComputer(); else {wantHome = true; unsubscribe = watchComputer(onStatus);}
        return;
      } catch (exc) {
        if (!current()) return;
        signIn = refusedSignIn(exc) || pending;
        down = !signIn && hostDown(exc);
      }
      // A down host is no refusal: it gets no deadline, and the page says why it waits.
      if (down) set({error: COMPUTER_DOWN});
      else if (performance.now() >= deadline) {
        console.warn(`Files: the session could not be authorized again (${signIn ? 'sign-in' : 'unavailable'}).`);
        set({authorizing: false, waitingSignIn: false, signIn, error: signIn ? '' : AUTHORIZED_FAILED});
        return;
      }
      if (signIn && !state.waitingSignIn) set({waitingSignIn: true});
      deadline += await visibleWait(AUTHORIZE_DELAYS[attempt++] ?? SLOW_DELAY, waiting);
      if (!current()) return;
    }
  };
  reauthorize = () => {if (live) void again();};
  firstAuthorizing = true;
  void post<Authorization>('/desktop/authorize', pageToken, {signal: request.signal}).then(value => {
    if (!live) return;
    if (!authorized(value)) throw new Error();
    set({csrf: value.csrf});
    wantHome = true;
    unsubscribe = watchComputer(onStatus);
  }).catch(exc => {
    if (!live) return;
    if (refusedSignIn(exc)) set({status: unavailable, signIn: true});
    else if (hostDown(exc)) void again(COMPUTER_DOWN);
    else set({status: unavailable, error: AUTHORIZED_FAILED});
  }).finally(() => {clearTimeout(timeout); if (live) firstAuthorizing = false;});
  return () => {
    firstAuthorizing = false;
    // A Refresh that waits for a status of this session ends with it.
    endRefreshWait();
    for (const resolve of statusWaiters.splice(0)) resolve();
    live = false; wantHome = false; reauthorize = null; waiting.stop?.(); stopHomeRetry(); request.abort(); clearTimeout(timeout);
    unsubscribe?.(); reset(); set(fresh());
  };
}
/* The rail tree, every Files pane and the top bar computer chip share one session; the last
 * to close clears it. `view` marks a Files view. When the chip keeps the session after the last
 * Files view closes, the listings and open files are cleared as before, and the next Files view
 * lists the home folder again. A session whose authorization failed before any Files view
 * opened is started again for that view, so Files shows its own result. */
let views = 0, sessionToken = '';
function useFilesSession(pageToken: string, view = true) {
  useEffect(() => {
    sessionToken = pageToken;
    if (view && !views++) viewFirst = true;
    if (!users++) stopSession = startSession(pageToken);
    else if (view && views === 1) {
      if (!state.csrf && !state.authorizing && !firstAuthorizing) {stopSession?.(); stopSession = startSession(pageToken);}
      else {wantHome = true; checkComputer();}
    }
    return () => {
      if (view && !--views) {viewFirst = false; wantHome = false; endRefreshWait(); stopHomeRetry(); reset();}
      if (!--users) {stopSession?.(); stopSession = null;}
    };
  }, [pageToken, view]);
}

type Row = {type: 'item'; path: string; entry: Entry; level: number; expanded: boolean} | {type: 'create'; path: string; level: number}
  | {type: 'note'; key: string; level: number; text: string; error?: boolean; retry?: string} | {type: 'more'; path: string; level: number};

/* The visible rows: folders before files, with the selected order within each group.
 * A filter acts on loaded entries only; it keeps a folder that matches or holds a loaded match, and opens the folders that hold one. */
function treeRows(folders: Record<string, Node>, expanded: string[], filter: string, create: string | null = null): Row[] {
  const wanted = filter.trim().toLowerCase(), rows: Row[] = [];
  const holds = (path: string): boolean => (folders[path]?.folder?.entries || []).some(entry => shown(entry)
    && (entry.name.toLowerCase().includes(wanted) || entry.kind === 'directory' && holds(join(path, entry.name))));
  const walk = (folder: string, level: number) => {
    const node = folders[folder];
    const entries = (node?.folder?.entries || []).filter(shown).sort((a, b) => {
      if (a.kind !== b.kind) return a.kind === 'directory' ? -1 : 1;
      const order = state.sort.startsWith('date') ? a.modified_ns - b.modified_ns
        : state.sort.startsWith('size') ? a.size - b.size : a.name.localeCompare(b.name);
      return (state.sort.endsWith('desc') ? -order : order) || a.name.localeCompare(b.name);
    });
    if (node?.stale) rows.push({type: 'note', key: folder + '/stale', level, error: true, retry: folder,
      text: 'This list may be out of date. It could not be read again.'});
    if (create === folder && node?.folder) rows.push({type: 'create', path: folder, level});
    for (const entry of entries) {
      const path = join(folder, entry.name), directory = entry.kind === 'directory';
      const inside = Boolean(wanted) && directory && holds(path);
      if (wanted && !entry.name.toLowerCase().includes(wanted) && !inside) continue;
      const open = directory && (expanded.includes(path) || inside);
      rows.push({type: 'item', path, entry, level, expanded: open});
      if (open) walk(path, level + 1);
    }
    if (node?.loading && !node.quiet) rows.push({type: 'note', key: folder + '/loading', level, text: 'Loading…'});
    else if (node?.error) rows.push({type: 'note', key: folder + '/error', level, text: node.error, error: true});
    else if (node?.folder && !entries.length && !wanted) rows.push({type: 'note', key: folder + '/empty', level, text: 'This folder is empty.'});
    if (node?.folder?.next && (!node.loading || node.quiet)) rows.push({type: 'more', path: folder, level});
  };
  walk('', 1);
  if (wanted && !rows.some(row => row.type === 'item')) rows.unshift({type: 'note', key: '/none', level: 1, text: 'No loaded files match.'});
  return rows;
}

const ICON = {folder: 'M1.5 4.5h4l1.5 1.5h7.5v7.5h-13z', open: 'M1.5 4.5h4l1.5 1.5h7.5v1.5 M1.5 13.5l2-6h12l-2 6z M1.5 4.5v9',
  file: 'M3.5 1.5h6l3 3v10h-9z M9.5 1.5v3h3'};
const Icon = ({path, filled = false}: {path: string; filled?: boolean}) => <svg className="files-icon" width="14" height="14" viewBox="0 0 16 16"
  fill={filled ? 'currentColor' : 'none'} fillOpacity={filled ? 0.35 : undefined} stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d={path}/></svg>;
const modified = (entry: {modified_ns: number}, utc: boolean) => utc
  ? new Date(entry.modified_ns / 1e6).toISOString().replace('T', ' ') : stamp(entry.modified_ns / 1e6);

/* A WAI-ARIA tree with one tab stop: arrows move, Right opens or enters a folder,
 * Left closes it or goes to its parent, Enter and Space open, Home and End jump. */
const ViewContext = createContext('');
const INTERNAL = 'application/x-workspace-path';
// The item dragged inside the tree; a drag can name its type but not its data before the drop.
let dragging: string[] | null = null;
/* A folder that can take a dragged item: not the item, not inside it, and not its own folder. */
const moveTarget = (source: string, folder: string) => !under(folder, source) && parentOf(source) !== folder;

function FileTree({onOpen}: {onOpen: (path: string) => void}) {
  const s = useFiles();
  const view = useContext(ViewContext);
  const [utc] = useUtc();
  const create = s.editing?.view === view && s.editing.kind === 'create' ? s.editing.path : null;
  const renaming = s.editing?.view === view && s.editing.kind === 'rename' ? s.editing.path : null;
  const manageable = canManage();
  const rows = useMemo(() => treeRows(s.folders, s.expanded, s.filter, create), [s.folders, s.expanded, s.filter, s.sort, create]);
  const items = rows.filter((row): row is Extract<Row, {type: 'item'}> => row.type === 'item');
  const tree = useRef<HTMLUListElement>(null);
  // The folder that files dragged from the device would go to; null when none is over the tree.
  const [drop, setDrop] = useState<string | null>(null);
  const dropFolder = (event: DragEvent<HTMLUListElement>) => {
    const internal = event.dataTransfer.types.includes(INTERNAL);
    if (internal ? !canManage() || dragging === null : !event.dataTransfer.types.includes('Files') || !canUpload()) return null;
    const row = (event.target as Element).closest<HTMLElement>('[data-path]'), path = row?.dataset.path;
    const folder = !path ? '' : entryOf(path)?.kind === 'directory' ? path : parentOf(path);
    // ADR 0188: an item dragged in the tree moves into a folder, never into itself or its own folder.
    return internal && !dragging!.every(path => moveTarget(path, folder)) ? null : folder;
  };
  const drag = {
    onDragOver: (event: DragEvent<HTMLUListElement>) => {
      const folder = dropFolder(event);
      if (folder === null) {if (drop !== null) setDrop(null); return;}
      event.preventDefault(); event.dataTransfer.dropEffect = event.dataTransfer.types.includes(INTERNAL) ? 'move' : 'copy';
      if (folder !== drop) setDrop(folder);
    },
    onDragLeave: (event: DragEvent<HTMLUListElement>) => {
      if (!tree.current?.contains(event.relatedTarget as globalThis.Node | null)) setDrop(null);
    },
    onDrop: (event: DragEvent<HTMLUListElement>) => {
      const folder = dropFolder(event);
      setDrop(null);
      if (folder === null) return;
      event.preventDefault();
      if (event.dataTransfer.types.includes(INTERNAL)) {
        const source = dragging!;
        dragging = null;
        if (source.length > 1) void changePicked('move', source, folder);
        else void movePath(source[0], join(folder, nameOf(source[0])));
      } else void uploadFiles(Array.from(event.dataTransfer.files), folder);
    },
  };
  const focusRow = (path: string) => requestAnimationFrame(() => tree.current?.querySelector<HTMLElement>(`[data-path="${CSS.escape(path)}"]`)?.focus());
  const menuAt = (path: string, element: Element | null, x?: number, y?: number) => {
    if (!canManage() || state.manage.busy || state.upload.busy) return;
    const box = element?.getBoundingClientRect();
    set({picked: state.picked.includes(path) ? state.picked : [], selected: path, menu: {view, path, x: x ?? (box ? box.left + 24 : 0), y: y ?? (box ? box.bottom : 0)}});
  };
  const focus = items.some(item => item.path === s.selected) ? s.selected : items[0]?.path;
  const go = (path: string | undefined) => {
    if (!path) return;
    set({selected: path});
    requestAnimationFrame(() => tree.current?.querySelector<HTMLElement>(`[data-path="${CSS.escape(path)}"]`)?.focus());
  };
  const pick = (path: string, range = false) => {
    if (!manageable || state.manage.busy || state.upload.busy) return;
    const visible = items.map(item => item.path), anchor = state.anchor ?? path;
    const a = visible.indexOf(anchor), b = visible.indexOf(path);
    const paths = range && a >= 0 && b >= 0 ? visible.slice(Math.min(a, b), Math.max(a, b) + 1)
      : state.picked.includes(path) ? state.picked.filter(item => item !== path) : [...state.picked, path];
    set({picked: paths.slice(0, PICK_LIMIT), selected: path, anchor: range ? anchor : path,
      ...(paths.length > PICK_LIMIT ? {manage: {...manageIdle(), message: 'Select up to 100 items at a time.', error: true}} : {})});
  };
  const activate = (item: Extract<Row, {type: 'item'}>) => {
    if (state.manage.busy) return;
    set({picked: [], anchor: null});
    if (item.entry.kind === 'directory') toggle(item.path);
    else if (item.entry.size <= LIMIT || streams(item.path, item.entry.size)) onOpen(item.path);
    else set({selected: item.path});
  };
  const key = (event: KeyboardEvent<HTMLUListElement>) => {
    if ((event.target as Element).closest('button, input:not([type=checkbox])')) return;
    const index = items.findIndex(item => item.path === focus), item = items[index];
    if (!item || state.manage.busy || state.upload.busy || state.asking) return;
    const directory = item.entry.kind === 'directory';
    // ADR 0188: F2 renames, Delete moves to Trash, and Shift+F10 or the menu key opens the actions.
    if (manageable && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'a') {
      set({picked: items.slice(0, PICK_LIMIT).map(item => item.path), anchor: item.path,
        ...(items.length > PICK_LIMIT ? {manage: {...manageIdle(), message: 'Selected the first 100 visible items.'}} : {})});
    } else if (manageable && event.key === ' ') pick(item.path, event.shiftKey);
    else if (event.key === 'Escape' && s.picked.length) set({picked: [], anchor: null});
    else if (manageable && event.key === 'F2' && s.picked.length <= 1) startEdit(view, 'rename', item.path);
    else if (manageable && event.key === 'Delete') {
      if (s.picked.length) requestTrash(view, s.picked, true); else requestTrash(view, [item.path], false);
    }
    else if (manageable && (event.key === 'ContextMenu' || event.key === 'F10' && event.shiftKey))
      menuAt(item.path, tree.current?.querySelector(`[data-path="${CSS.escape(item.path)}"]`) ?? null);
    else if (event.key === 'ArrowDown') go(items[index + 1]?.path);
    else if (event.key === 'ArrowUp') go(items[index - 1]?.path);
    else if (event.key === 'Home') go(items[0].path);
    else if (event.key === 'End') go(items.at(-1)!.path);
    else if (event.key === 'ArrowRight') {
      if (directory && !item.expanded) toggle(item.path);
      else if (directory && items[index + 1]?.level > item.level) go(items[index + 1].path);
    } else if (event.key === 'ArrowLeft') {
      if (directory && item.expanded) toggle(item.path);
      else go(items.find(other => other.path === parentOf(item.path))?.path);
    } else if (event.key === 'Enter' || event.key === ' ') activate(item);
    else return;
    event.preventDefault();
  };
  const open = new Set(s.tabs.map(tab => tab.path));
  const {files} = useConversationFiles();
  const marks = useMemo(() => new Map(files.map(file => [file.path, file.op])), [files]);
  const endEdit = (path: string | null) => {
    set({editing: null});
    if (path) focusRow(path);
  };
  return <><ul ref={tree} role="tree" aria-label="Home folder" aria-multiselectable={manageable || undefined}
    aria-busy={Object.values(s.folders).some(node => node.loading) || undefined} className={'files-tree' + (drop === '' ? ' drop-target' : '')} onKeyDown={key} {...drag}>
    {rows.map(row => {
      const guides = Array.from({length: row.level - 1}, (_, i) => <span key={i} className="files-guide" aria-hidden="true"/>);
      if (row.type === 'create') return <li key={row.path + '/create'} role="none" className="files-row files-row-edit">{guides}
        <span className="files-chevron" aria-hidden="true"/><Icon path={ICON.folder} filled/>
        <NameInput initial="" label={`New folder name in ${place(row.path)}`} onDone={name => {
          endEdit(row.path || null);
          if (name !== null) void createFolder(row.path, name);
        }}/></li>;
      if (row.type === 'more') return <li key={row.path + '/more'} role="none" className="files-row files-row-more">{guides}
        <button type="button" className="quiet small-button" disabled={s.folders[row.path]?.loading} onClick={() => void list(row.path, true)}>Load more</button></li>;
      if (row.type === 'note') return <li key={row.key} role="none" className={'files-row files-row-note' + (row.error ? ' error-text' : '')}>{guides}
        <span role={row.error ? 'alert' : 'status'}>{row.text}</span>
        {row.retry !== undefined && <button type="button" className="quiet small-button" disabled={s.folders[row.retry]?.loading}
          aria-label={`Retry listing ${place(row.retry)}`} onClick={() => void list(row.retry!, false, false, true)}>Retry</button>}</li>;
      const {entry, path} = row, directory = entry.kind === 'directory', large = !directory && entry.size > LIMIT && !streams(path, entry.size);
      const editing = renaming === path;
      return <li key={path} role="treeitem" aria-label={manageable ? entry.name : undefined} data-path={path} aria-level={row.level} aria-expanded={directory ? row.expanded : undefined}
        aria-haspopup={manageable ? 'menu' : undefined} draggable={manageable && !s.manage.busy && !s.upload.busy && !editing || undefined}
        onDragStart={manageable ? event => {
          dragging = effectivePaths(s.picked.includes(path) ? s.picked : [path]);
          event.dataTransfer.setData(INTERNAL, JSON.stringify(dragging));
          event.dataTransfer.effectAllowed = 'move';
        } : undefined}
        onDragEnd={() => {dragging = null; setDrop(null);}}
        onFocus={event => {if (event.target === event.currentTarget && state.selected !== path) set({selected: path});}}
        onContextMenu={manageable ? event => {event.preventDefault(); menuAt(path, event.currentTarget, event.clientX, event.clientY);} : undefined}
        aria-selected={manageable ? s.picked.includes(path) : path === s.selected} aria-disabled={!manageable && large || undefined} tabIndex={path === focus ? 0 : -1}
        className={'files-row ' + (directory ? 'folder' : 'file') + ((s.picked.length ? s.picked.includes(path) : path === s.selected) ? ' selected' : '') + (open.has(path) ? ' open-tab' : '') + (directory && drop === path ? ' drop-target' : '')}
        title={`~/${path}${directory ? '' : ` · ${sizeLabel(entry.size)}`} · changed ${modified(entry, utc)}${large ? ' · over 20 MiB, too large to read here' : ''}`}
        onClick={event => {
          if (editing) return;
          if (manageable && (event.ctrlKey || event.metaKey || event.shiftKey)) pick(path, event.shiftKey);
          else activate(row);
        }}>
        {manageable && !editing && <label className="files-pick" onClick={event => event.stopPropagation()}>
          <input type="checkbox" tabIndex={-1} aria-label={`Select ${path}`} checked={s.picked.includes(path)}
            disabled={s.manage.busy || s.upload.busy} onChange={event => pick(path, (event.nativeEvent as MouseEvent).shiftKey)}/>
        </label>}
        {guides}<span className="files-chevron" aria-hidden="true">{directory ? row.expanded ? '▾' : '▸' : ''}</span>
        <Icon path={directory ? row.expanded ? ICON.open : ICON.folder : ICON.file} filled={directory}/>
        {/* The owner (2026-10-19): a folder and a file must look different at a glance. */}
        {editing ? <NameInput initial={entry.name} label={`New name for ${entry.name}`} onDone={name => {
          endEdit(path);
          if (name !== null && name !== entry.name) void movePath(path, join(parentOf(path), name), true);
        }}/> : <><span className="files-name">{entry.name}</span>{directory && <span className="files-slash" aria-hidden="true">/</span>}
        {large ? <span className="files-large muted">over 20 MiB</span> : !directory && <span className="files-size num muted" aria-hidden="true">{sizeLabel(entry.size)}</span>}
        {!directory && marks.has(path) && <Mark op={marks.get(path)!}/>}
        {manageable && <button type="button" className="quiet files-row-actions" tabIndex={-1} aria-label={`Actions for ${entry.name}`}
          aria-haspopup="menu" aria-expanded={s.menu?.view === view && s.menu.path === path}
          disabled={s.manage.busy || s.upload.busy} onClick={event => {event.stopPropagation(); menuAt(path, event.currentTarget);}}>⋯</button>}</>}</li>;
    })}
  </ul>
  <RowMenu onClose={focusRow}/></>;
}

/* An inline name field: Enter saves, Escape or leaving the field cancels. */
function NameInput({initial, label, onDone}: {initial: string; label: string; onDone: (name: string | null) => void}) {
  const [value, setValue] = useState(initial), [problem, setProblem] = useState('');
  const input = useRef<HTMLInputElement>(null), ended = useRef(false);
  const end = (name: string | null) => {if (!ended.current) {ended.current = true; onDone(name);}};
  useEffect(() => {
    const field = input.current;
    if (!field) return;
    field.focus();
    const dot = initial.lastIndexOf('.');
    field.setSelectionRange(0, dot > 0 ? dot : initial.length);
  }, [initial]);
  return <span className="files-name-edit" onClick={event => event.stopPropagation()}>
    <input ref={input} value={value} aria-label={label} aria-invalid={Boolean(problem) || undefined} spellCheck={false}
      onChange={event => {setValue(event.target.value); setProblem('');}}
      onBlur={() => end(null)}
      onKeyDown={event => {
        event.stopPropagation();
        if (event.key === 'Escape') {event.preventDefault(); end(null);}
        else if (event.key === 'Enter') {
          event.preventDefault();
          const name = value.trim(), wrong = nameProblem(name);
          if (wrong) setProblem(wrong); else end(name);
        }
      }}/>
    {problem && <span className="files-name-problem error" role="alert">{problem}</span>}</span>;
}

/* ADR 0188: the row actions, as a WAI-ARIA menu from the row button, the context menu, or Shift+F10. */
function RowMenu({onClose}: {onClose: (path: string) => void}) {
  const s = useFiles(), view = useContext(ViewContext), box = useRef<HTMLDivElement>(null);
  const menu = s.menu?.view === view ? s.menu : null, entry = menu ? entryOf(menu.path) : undefined;
  useEffect(() => {
    if (!menu) return;
    box.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
    const outside = (event: PointerEvent) => {if (!box.current?.contains(event.target as globalThis.Node)) set({menu: null});};
    document.addEventListener('pointerdown', outside, true);
    return () => document.removeEventListener('pointerdown', outside, true);
  }, [menu?.path, menu?.x, menu?.y]);
  if (!menu || !entry) return null;
  const path = menu.path, close = (focus = true) => {set({menu: null}); if (focus) onClose(path);};
  const paths = s.picked.includes(path) && s.picked.length > 1 ? s.picked : [path];
  const actions: [string, () => void][] = paths.length > 1 ? [
    [`Move ${paths.length} items to…`, () => set({moving: {view, paths: [...paths]}, menu: null})],
    [`Move ${paths.length} items to Trash`, () => {close(false); requestTrash(view, paths, true, null);}],
  ] : [
    ['Rename', () => startEdit(view, 'rename', path)],
    ['Move to…', () => set({moving: {view, paths: [path]}, menu: null})],
    ...(entry.kind === 'directory' ? [['New folder here', () => startEdit(view, 'create', path)] as [string, () => void]] : []),
    ['Move to Trash', () => {close(false); requestTrash(view, [path], false, null);}],
  ];
  const key = (event: KeyboardEvent<HTMLDivElement>) => {
    const buttons = [...box.current!.querySelectorAll<HTMLElement>('[role="menuitem"]')];
    const index = buttons.indexOf(document.activeElement as HTMLElement);
    if (event.key === 'ArrowDown') buttons[(index + 1) % buttons.length].focus();
    else if (event.key === 'ArrowUp') buttons[(index - 1 + buttons.length) % buttons.length].focus();
    else if (event.key === 'Home') buttons[0].focus();
    else if (event.key === 'End') buttons.at(-1)!.focus();
    else if (event.key === 'Escape') close();
    else if (event.key === 'Tab') close(false);
    else return;
    event.preventDefault(); event.stopPropagation();
  };
  const left = Math.max(8, Math.min(menu.x, innerWidth - 208)), top = Math.max(8, Math.min(menu.y, innerHeight - 48 * actions.length - 16));
  return <div ref={box} role="menu" aria-label={`Actions for ${entry.name}`} className="files-menu" style={{left, top}} onKeyDown={key}>
    {actions.map(([label, action]) => <button key={label} type="button" role="menuitem" tabIndex={-1}
      onClick={() => {set({menu: null}); action();}}>{label}</button>)}</div>;
}

/* ADR 0188: Move to… for the keyboard and a phone. It offers the home folder and every loaded folder. */
function MoveDialog() {
  const s = useFiles(), view = useContext(ViewContext), box = useRef<HTMLDivElement>(null);
  const paths = s.moving?.view === view ? effectivePaths(s.moving.paths) : null;
  const key = paths?.join('\0') ?? '';
  const path = paths?.[0] ?? null;
  const folders = useMemo(() => {
    const found = [''];
    for (const [folder, node] of Object.entries(s.folders))
      for (const entry of node.folder?.entries || []) if (entry.kind === 'directory' && shown(entry)) found.push(join(folder, entry.name));
    return found.sort((a, b) => a.localeCompare(b));
  }, [s.folders]);
  const [choice, setChoice] = useState<string | null>(null);
  useEffect(() => {
    setChoice(null);
    if (path === null) return;
    requestAnimationFrame(() => box.current?.querySelector<HTMLElement>('input:not(:disabled), button')?.focus());
    const escape = (event: globalThis.KeyboardEvent) => {if (event.key === 'Escape') {event.preventDefault(); set({moving: null});}};
    document.addEventListener('keydown', escape);
    return () => document.removeEventListener('keydown', escape);
  }, [key]);
  if (path === null || !paths) return null;
  const close = () => {
    set({moving: null});
    requestAnimationFrame(() => document.querySelector<HTMLElement>(`#rail-files [data-path="${CSS.escape(path)}"], .files-standalone [data-path="${CSS.escape(path)}"]`)?.focus());
  };
  const allowed = (folder: string) => paths.every(source => moveTarget(source, folder));
  return <div className="files-dialog-backdrop" onClick={event => {event.stopPropagation(); if (event.target === event.currentTarget) close();}}>
    <div ref={box} role="dialog" aria-modal="true" aria-labelledby={view + '-move-title'} className="files-dialog"
>
      <h2 id={view + '-move-title'} className="files-dialog-title">Move {paths.length > 1 ? `${paths.length} items` : nameOf(path)} to…</h2>
      <fieldset className="files-dialog-folders"><legend className="visually-hidden">Destination folder</legend>
        {folders.map(folder => <label key={folder} className={'files-dialog-folder' + (allowed(folder) ? '' : ' muted')}>
          <input type="radio" name={view + '-move'} value={folder} disabled={!allowed(folder)} checked={choice === folder}
            onChange={() => setChoice(folder)}/>
          <span className="num">{place(folder)}</span>{paths.some(source => parentOf(source) === folder) && <span className="muted small"> (current folder)</span>}</label>)}
      </fieldset>
      <p className="muted small">Open a folder in the tree to list its folders here. Existing names are never replaced.</p>
      <div className="files-dialog-actions">
        <button type="button" className="secondary" onClick={close}>Cancel</button>
        <button type="button" disabled={choice === null || s.manage.busy} onClick={() => {
          const folder = choice!;
          close();
          if (paths.length > 1) void changePicked('move', paths, folder);
          else void movePath(path, join(folder, nameOf(path)));
        }}>Move here</button></div>
    </div></div>;
}

/* ADR 0188: the Trash view. Restore puts an item back; Delete for ever and Empty trash ask first. */
function TrashPanel() {
  const s = useFiles(), [utc] = useUtc(), confirm = s.trash.confirm, box = useRef<HTMLDivElement>(null);
  useEffect(() => {if (!s.trash.loaded && !s.trash.loading && !s.trash.error) void loadTrash();}, [s.trash.loaded, s.trash.loading, s.trash.error]);
  useEffect(() => {if (confirm) box.current?.querySelector<HTMLElement>('[role="alertdialog"] button')?.focus();}, [confirm]);
  const total = s.trash.entries.reduce((sum, entry) => sum + 1 + entry.items, 0);
  const when = (entry: TrashEntry) => utc ? new Date(entry.trashed_ns / 1e6).toISOString().replace('T', ' ').slice(0, 19) : stamp(entry.trashed_ns / 1e6);
  const confirmation = confirm && <div role="alertdialog" aria-modal="false" aria-labelledby="files-trash-confirm" className="files-trash-confirm">
      <p id="files-trash-confirm">{confirm.kind === 'empty'
        ? `Delete everything in Trash for ever? ${s.trash.entries.length} ${s.trash.entries.length === 1 ? 'entry' : 'entries'} with ${itemsLabel(total)}${s.trash.more ? ' and more' : ''}. This cannot be undone.`
        : `Delete ${nameOf(confirm.entry.path)}${confirm.entry.kind === 'directory' ? ` and ${itemsLabel(confirm.entry.items)} in it` : ''} for ever? This cannot be undone.`}</p>
      <div className="files-dialog-actions">
        <button type="button" className="secondary" onClick={() => set({trash: {...s.trash, confirm: null}})}>Cancel</button>
        <button type="button" className="danger" disabled={s.manage.busy}
          onClick={() => void (confirm.kind === 'empty' ? emptyTrash() : purgeEntry(confirm.entry))}>Delete for ever</button></div></div>;
  return <div ref={box} className="files-trash" role="region" aria-label="Trash">
    <div className="files-trash-head">
      <button type="button" className="quiet small-button" onClick={() => set({trash: trashIdle()})}>‹ Files</button>
      <strong className="files-trash-title">Trash</strong>
      <button type="button" className="secondary small-button" disabled={!s.trash.entries.length || s.manage.busy || Boolean(confirm)}
        onClick={() => set({trash: {...s.trash, confirm: {kind: 'empty'}}})}>Empty trash</button></div>
    {confirm?.kind === 'empty' && confirmation}
    {s.trash.loading && !s.trash.loaded ? <p className="files-message muted" role="status">Reading Trash…</p>
      : s.trash.error ? <p className="files-message error" role="alert">{s.trash.error}</p>
      : !s.trash.entries.length ? <p className="files-message muted" role="status">Trash is empty.</p>
      : <ul className="files-trash-list" aria-label="Items in Trash">{s.trash.entries.map(entry => <li key={entry.id} className="files-trash-entry">
        <Icon path={entry.kind === 'directory' ? ICON.folder : ICON.file} filled={entry.kind === 'directory'}/>
        <span className="files-trash-text"><span className="files-name">{nameOf(entry.path)}{entry.kind === 'directory' ? '/' : ''}</span>
          <span className="files-trash-meta muted num">from {place(parentOf(entry.path))} · {entry.kind === 'directory' ? itemsLabel(entry.items) : sizeLabel(entry.size)} · {when(entry)}</span></span>
        <span className="files-trash-actions">
          <button type="button" className="secondary small-button" aria-label={`Restore ${nameOf(entry.path)}`} disabled={s.manage.busy}
            onClick={() => void restoreEntry(entry.id, nameOf(entry.path))}>Restore</button>
          <button type="button" className="quiet small-button" aria-label={`Delete ${nameOf(entry.path)} for ever`} disabled={s.manage.busy || Boolean(confirm)}
            onClick={() => set({trash: {...s.trash, confirm: {kind: 'purge', entry}}})}>Delete for ever</button></span>
        {confirm?.kind === 'purge' && confirm.entry.id === entry.id && confirmation}</li>)}</ul>}
    {s.trash.more && <p className="files-message muted small">Older items are not shown. Restore or delete these to see them.</p>}
    <p className="files-message muted small">Items in Trash stay on your computer until you delete them. Your agents can also see and change them.</p>
  </div>;
}

/* ADR 0188 amendment (owner, 2026-10-21): the inline question before Move to Trash. Enter confirms,
 * Escape cancels. "Don't ask again" saves the member preference; Appearance turns it back on.
 * Delete for ever and Empty trash keep their own question, which cannot be turned off. */
function TrashAsk() {
  const s = useFiles(), view = useContext(ViewContext), prefs = useFilesPreferences();
  const box = useRef<HTMLDivElement>(null), [skip, setSkip] = useState(false);
  const asking = s.asking?.view === view ? s.asking : null;
  useEffect(() => {
    if (!asking) return;
    setSkip(false);
    box.current?.querySelector<HTMLElement>('.files-ask-confirm')?.focus();
  }, [asking]);
  if (!asking) return null;
  const paths = asking.multi ? effectivePaths(asking.paths) : asking.paths;
  const folder = !asking.multi && entryOf(paths[0])?.kind === 'directory';
  const end = (go: boolean) => {
    if (go && (state.manage.busy || state.upload.busy)) return;
    const container = box.current?.closest<HTMLElement>('.workspace-files'), origin = askOrigin, first = asking.paths[0];
    askOrigin = null;
    set({asking: null});
    const refocus = () => requestAnimationFrame(() => {
      if (state.asking || state.menu || state.editing || state.moving) return;
      const target = origin?.isConnected ? origin
        : container?.querySelector<HTMLElement>(`[role="tree"] [data-path="${CSS.escape(first)}"]`) ?? container?.querySelector<HTMLElement>('[role="tree"] [tabindex="0"]');
      target?.focus();
    });
    if (!go) {refocus(); return;}
    if (skip) void saveAskBeforeTrash(false);
    void (asking.multi ? changePicked('trash', asking.paths) : trashPath(asking.paths[0])).then(refocus);
  };
  const key = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {event.preventDefault(); event.stopPropagation(); end(false);}
    else if (event.key === 'Enter' && !(event.target as Element).closest('.files-ask-cancel')) {event.preventDefault(); end(true);}
  };
  return <div ref={box} role="alertdialog" aria-modal="false" aria-labelledby="files-ask-title" aria-describedby="files-ask-note"
    className="files-trash-confirm files-ask" onKeyDown={key}>
    <p id="files-ask-title"><strong>{paths.length === 1 ? `Move ${nameOf(paths[0])} to Trash?` : `Move ${paths.length} items to Trash?`}</strong></p>
    <p id="files-ask-note" className="muted small">{paths.length === 1
      ? `Trash keeps it${folder ? ' with everything in it' : ''} until you delete it for ever, and Undo is available.`
      : 'Trash keeps them until you delete them for ever, and Undo is available.'}</p>
    {prefs.failed && <p className="error small" role="alert">Your earlier “Don't ask again” choice was not saved.</p>}
    {prefs.url && <label className="files-ask-skip"><input type="checkbox" checked={skip} onChange={event => setSkip(event.target.checked)}/>
      <span>Don't ask again</span></label>}
    <div className="files-dialog-actions">
      <button type="button" className="secondary files-ask-cancel" onClick={() => end(false)}>Cancel</button>
      <button type="button" className="files-ask-confirm" disabled={s.manage.busy || s.upload.busy} onClick={() => end(true)}>Move to Trash</button></div>
  </div>;
}

/* ADR 0188: one line for a change, its Undo after a move to Trash, or why it was not confirmed. */
function ManageStatus() {
  const manage = useFiles().manage;
  if (manage.busy) return <p className="files-upload-status num" role="status">{manage.message}</p>;
  if (!manage.message) return null;
  return <p className={'files-upload-status' + (manage.error ? ' error' : ' muted')} role={manage.error ? 'alert' : 'status'}>
    <span>{manage.message}</span>
    {manage.undo && <button type="button" className="quiet small-button files-undo" onClick={() => {
      const undo = manage.undo!;
      if (undo.length === 1) void restoreEntry(undo[0].id, undo[0].name);
      else void undoPicked(undo);
    }}>Undo</button>}
    <button type="button" className="quiet files-upload-dismiss" aria-label="Dismiss message" onClick={() => set({manage: manageIdle()})}>×</button></p>;
}

/* The product owner (2026-10-19): while the computer is off, a click anywhere in a Files view
 * or Refresh starts it, through the one start of computer-state.ts. The page then waits for an
 * awake status and lists the home folder once. A list or a read never wakes the computer. */
function startFromFiles() {
  const computer = computerState();
  if (!state.csrf || computer.starting || computer.maintenance || state.status?.state !== 'asleep') return;
  wantHome = true;
  void startComputer().catch(() => undefined);
}
// A start that ended with a reason does not list the home folder later by itself.
let startError = '';
subscribeComputer(() => {
  const next = computerState().startError;
  if (next && !startError) wantHome = false;
  startError = next;
});

/* The top bar computer chip (owner, 2026-10-23): it joins the Files session, so the one status
 * poll runs and a refused sign-in is authorized again, and it starts the computer as Files does. */
export type ComputerSnapshot = ComputerState & Pick<State, 'authorizing' | 'signIn' | 'error' | 'csrf'>;
export function useComputerSnapshot(pageToken: string): ComputerSnapshot {
  useFilesSession(pageToken, false);
  const computer = useComputer(), files = useFiles();
  return useMemo(() => ({...computer, authorizing: files.authorizing, signIn: files.signIn, error: files.error, csrf: files.csrf}), [computer, files]);
}
export const startComputerFromChip = startFromFiles;
/* A session whose first authorization failed asks again when the member selects the chip. */
export function retryComputerSession() {
  if (!users || state.csrf || state.authorizing || firstAuthorizing || !sessionToken) return;
  stopSession?.(); stopSession = startSession(sessionToken);
}
const offClick = (s: State, c: ComputerState) => s.status?.state === 'asleep' && !c.starting && !c.maintenance ? startFromFiles : undefined;

const MAINTENANCE_WORD: Record<RecoveryMode, string> = {restart: 'restarting', repair: 'repairing', reset: 'resetting'};
const stateWord = (status: Status | null) => !status ? 'checking' : status.state === 'asleep' ? 'off' : status.state;

/* The device's file chooser, from an input that is not in the page, so no hidden control remains. */
function choose() {
  const input = document.createElement('input');
  input.type = 'file'; input.multiple = true;
  input.addEventListener('change', () => void uploadFiles(Array.from(input.files || []), uploadFolder()), {once: true});
  input.click();
}
const ICON_UPLOAD = 'M8 11V2.5 M4.5 6L8 2.5L11.5 6 M2.5 10.5v3h11v-3';
/* The owner (2026-10-19): one compact line for the upload progress or its result. */
function UploadStatus() {
  const upload = useFiles().upload;
  if (upload.busy) return <p className="files-upload-status num" role="status">
    {upload.total > 1 ? `${upload.done + 1} of ${upload.total} · ` : ''}{upload.progress < 100
      ? `Uploading ${upload.name} to ${place(upload.folder)} · ${upload.progress}%` : `Confirming ${upload.name}…`}</p>;
  if (!upload.message) return null;
  return <p className={'files-upload-status' + (upload.error ? ' error' : ' muted')} role={upload.error ? 'alert' : 'status'}>
    {upload.message}<button type="button" className="quiet files-upload-dismiss" aria-label="Dismiss upload message"
      onClick={() => set({upload: uploadIdle()})}>×</button></p>;
}

/* ADR 0189 (design E): the files of the conversation the chat shows, at the bottom of the Files view. */
function ConversationSection({onOpen}: {onOpen: (path: string) => void}) {
  const c = useConversationFiles();
  const [utc] = useUtc();
  const list = useRef<HTMLUListElement>(null), noteId = useId();
  // The result shows under its entry; the section scrolls to it, so it is never out of sight.
  useEffect(() => {list.current?.querySelector('.files-conversation-note')?.scrollIntoView({block: 'nearest'});}, [c.note]);
  if (!c.conversation || !c.files.length) return null;
  return <section className="files-conversation" aria-label="In this conversation">
    <button type="button" className="files-section" aria-expanded={c.open} aria-controls="files-conversation-list"
      onClick={() => setConversation({open: !c.open})}>
      <span className="files-chevron" aria-hidden="true">{c.open ? '▾' : '▸'}</span>
      <span className="cap files-cap">In this conversation</span>
      <span className="files-count num muted" aria-label={`${c.files.length} ${c.files.length === 1 ? 'file' : 'files'}`}>{c.files.length}</span></button>
    {c.open && <ul ref={list} id="files-conversation-list" className="files-conversation-list">{c.files.map(file => {
      const opening = c.opening === file.path, note = c.note?.path === file.path ? c.note : null;
      return <li key={file.path}><button type="button" className="files-row file" title={'Open ~/' + file.path} aria-busy={opening || undefined}
        aria-describedby={note ? noteId : undefined} onClick={() => void reveal(file.path, onOpen)}>
        <Mark op={file.op}/><span className="files-name">{nameOf(file.path)}</span>
        {opening ? <span className="files-size muted">Opening…</span>
          : file.at !== null && <span className="files-size num muted">{timeOfDay(file.at * 1000, {utc})}</span>}</button>
        {note && <p id={noteId} className={'files-conversation-note ' + (note.error ? 'error' : 'muted')} role="status">{note.text}</p>}</li>;
    })}</ul>}
  </section>;
}

/* The Files header, the computer state, the filter and the tree. */
function Explorer({onOpen}: {onOpen: (path: string) => void}) {
  useConversationSource();
  const s = useFiles(), c = useComputer();
  const [utc] = useUtc();
  const view = useId();
  const awake = s.status?.state === 'awake', root = s.folders['']?.folder;
  const uploads = awake && Boolean(root) && s.status?.upload === true, target = uploadFolder();
  const manageable = awake && Boolean(root) && s.status?.manage === true && s.generation !== null;
  const trashOpen = manageable && s.trash.view === view;
  return <ViewContext.Provider value={view}>
    <div className="files-head"><span className="cap files-cap">Files</span>
      <span className={'files-state num ' + (c.maintenance ? 'maintenance' : stateWord(s.status))} role="status"><span className="files-dot" aria-hidden="true"/>
        {c.maintenance ? MAINTENANCE_WORD[c.maintenance] + '…' : stateWord(s.status)}</span>
      <span className="files-spacer"/>
      {/* The owner (2026-10-19): one control. Refresh starts the computer when it is off and lists it again when it is on. */}
      <button type="button" className="icon files-tool" aria-label="Refresh" title={s.status?.state === 'asleep' ? 'Refresh: starts your computer' : 'Refresh'}
        disabled={!s.csrf && !s.signIn || s.authorizing || c.starting || Boolean(c.maintenance) || s.upload.busy || s.manage.busy}
        onClick={() => s.signIn ? reauthorize?.() : s.status?.state === 'asleep' ? startFromFiles() : userRefresh()}>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M13 8a5 5 0 1 1-1.5-3.5 M13 2.5V5h-2.5"/></svg></button>
      {/* ADR 0186 amendment (owner, 2026-10-19): shown only when status says the image accepts uploads. */}
      {uploads && <><button type="button" className="icon files-tool" aria-label={`Upload files to ${place(target)}`}
        title={`Upload files to ${place(target)} · up to 64 MiB each · shared with your agents · existing names are never replaced`}
        disabled={s.upload.busy || s.manage.busy} onClick={choose}>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d={ICON_UPLOAD}/></svg></button>
</>}
      {/* ADR 0188: shown only when status says the image accepts these changes. */}
      {manageable && <><button type="button" className="icon files-tool" aria-label={`New folder in ${place(target)}`} title={`New folder in ${place(target)}`}
        disabled={s.manage.busy || trashOpen} onClick={() => startEdit(view, 'create', target)}>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M1.5 4.5h4l1.5 1.5h7.5v7.5h-13z M8 8v4 M6 10h4"/></svg></button>
        <button type="button" className="icon files-tool" aria-label="Trash" title="Trash" aria-pressed={trashOpen} disabled={s.manage.busy || s.upload.busy}
          onClick={() => set({trash: trashOpen ? trashIdle() : {...trashIdle(), view}})}>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M2.5 4h11 M6 4V2.5h4V4 M4 4l.75 9.5h6.5L12 4"/></svg></button></>}
      <button type="button" className="icon files-tool" aria-label="Collapse all folders" title="Collapse all folders" disabled={!s.expanded.length} onClick={() => set({expanded: []})}>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M3 3.5h10v9H3z M5.5 8h5"/></svg></button></div>
    {!awake && (c.starting || s.status?.state === 'starting') ? <p className="files-message" role="status">Starting your computer…</p>
      : c.maintenance && !awake ? <p className="files-message" role="status">Your computer is {MAINTENANCE_WORD[c.maintenance]}. Files are back when it finishes.</p>
      : s.status?.state === 'asleep' ? <div className="files-message"><p>Your computer is off. Refresh, or click anywhere here, to start it.</p>
        {c.startError && <p className="error" role="alert">{c.startError} Refresh to try again.</p>}</div>
      : !awake && s.authorizing ? <p className="files-message muted" role="status">{s.waitingSignIn ? 'Waiting for your sign-in to be ready…' : 'Checking your sign-in…'}</p>
      : !awake && s.signIn ? <div className="files-message"><p role="alert">Your sign-in changed. Reload the page to see your files.</p>
        <button type="button" className="quiet small-button" onClick={() => window.location.reload()}>Reload</button></div>
      : !awake && <><p className="files-message muted" role="status">{s.status === null ? 'Checking your computer…' : 'Files are unavailable. Refresh when your computer is ready.'}</p>
        {c.startError && <p className="error files-message" role="alert">{c.startError} Refresh to try again.</p>}</>}
    {c.updated && awake && <div className="files-message computer-updated"><p className="muted" role="status">{COMPUTER_UPDATED}</p>
      <button type="button" className="quiet small-button" onClick={dismissComputerUpdate}>OK</button></div>}
    {s.error && <div className="files-message"><p className="error" role="alert">{s.error}</p>
      {s.errorRetry && awake && <button type="button" className="quiet small-button" onClick={userRefresh}>Retry</button>}</div>}
    {!s.error && s.notice && awake && <p className="files-message muted" role="status">{s.notice}</p>}
    <UploadStatus/>
    {manageable && <ManageStatus/>}
    {manageable && !trashOpen && <TrashAsk/>}
    {trashOpen && <TrashPanel/>}
    {awake && !root && !s.folders['']?.loading && !s.error && !s.notice && <p className="files-message muted" role="status">
      Refresh to browse your computer’s current files.</p>}
    {awake && root && !trashOpen && <>
      <label className="files-filter"><span className="visually-hidden">Filter loaded files</span>
        <input type="search" value={s.filter} placeholder="Filter loaded files" aria-label="Filter loaded files" onChange={event => set({filter: event.target.value})}/></label>
      <label className="files-sort"><span>Sort</span>
        <select aria-label="Sort loaded files" value={s.sort} onChange={event => set({sort: event.target.value as Sort})}>
          <option value="name-asc">Name (A–Z)</option><option value="name-desc">Name (Z–A)</option>
          <option value="date-desc">Date (newest first)</option><option value="date-asc">Date (oldest first)</option>
          <option value="size-desc">Size (largest first)</option><option value="size-asc">Size (smallest first)</option>
        </select></label>
      {manageable && s.picked.length > 0 && <div className="files-selection" role="group" aria-label="Selected files">
        <span className="num" role="status">{s.picked.length} selected</span>
        <button type="button" className="quiet" disabled={s.manage.busy || s.upload.busy}
          onClick={() => set({moving: {view, paths: [...s.picked]}})}>Move…</button>
        <button type="button" className="quiet" disabled={s.manage.busy || s.upload.busy}
          onClick={event => requestTrash(view, s.picked, true, event.currentTarget)}>Move to Trash</button>
        <button type="button" className="quiet" aria-label="Clear selection" disabled={s.manage.busy}
          onClick={() => set({picked: [], anchor: null})}>Clear</button>
      </div>}
      <p className="files-home num">~ HOME</p>
    </>}
    {awake && (root || s.folders['']?.loading) && !trashOpen && <FileTree onOpen={onOpen}/>}
    {manageable && <MoveDialog/>}
    {!trashOpen && <ConversationSection onOpen={onOpen}/>}
  </ViewContext.Provider>;
}

/* ADR 0178: the tree in the rail's Files view. A file opens as a tab in the Files pane. */
export function RailFiles({csrf}: {csrf: string}) {
  useFilesSession(csrf);
  const s = useFiles(), c = useComputer();
  return <section id="rail-files" className={'rail-files workspace-files' + (offClick(s, c) ? ' files-off' : '')} aria-label="Files on your computer" onClick={offClick(s, c)}>
    <Explorer onOpen={path => {
      openFile(path);
      window.dispatchEvent(new CustomEvent('platform-open-beside', {detail: {kind: 'files'}}));
    }}/>
  </section>;
}

function FileView({tab}: {tab: Tab}) {
  const s = useFiles();
  const [utc] = useUtc();
  const [copied, setCopied] = useState('');
  const name = nameOf(tab.path), loaded = tab.loaded;
  const [highlight, setHighlight] = useState(false);
  useEffect(() => {
    const remaining = tab.updatedAt === null ? 0 : 10000 - (Date.now() - tab.updatedAt);
    setHighlight(remaining > 0);
    if (remaining <= 0) return;
    const timer = setTimeout(() => setHighlight(false), remaining);
    return () => clearTimeout(timer);
  }, [tab.id, tab.updatedAt]);
  const event = useConversationFiles().files.find(file => file.path === tab.path);
  useEffect(() => {
    if (!copied) return;
    const clear = setTimeout(() => setCopied(''), 2000);
    return () => clearTimeout(clear);
  }, [copied]);
  const copy = () => navigator.clipboard.writeText('~/' + tab.path).then(() => setCopied('Copied'), () => setCopied('Copy failed'));
  return <>
    <div className="files-path">
      <span className="files-crumbs num" title={'~/' + tab.path}>~ › {tab.path.split('/').join(' › ')}</span>
      <span className="files-meta num muted">{sizeLabel(tab.size)} · listed change {modified(tab, utc)}{tab.readAt ? ` · read ${timeOfDay(tab.readAt, {seconds: true, utc})}` : ''}</span>
      <span className="files-path-actions"><button type="button" className="quiet small-button" aria-label={tab.paused ? `Resume updates for ${name}` : `Pause updates for ${name}`} aria-pressed={tab.paused} onClick={() => pauseTab(tab.path)}>{tab.paused ? 'Resume' : 'Pause'}</button><button type="button" className="quiet small-button" onClick={() => void copy()}>{copied || 'Copy path'}</button>
        <button type="button" className="secondary small-button" aria-label={`Download ${name}`} disabled={tab.busy || s.download.busy}
          onClick={() => void readTab(tab.path, true)}>Download</button></span>
    </div>
    <p className="files-live num" role="status">{tab.paused ? 'PAUSED' : tab.updatedAt !== null ? `UPDATED ${timeOfDay(tab.updatedAt, {seconds: true, utc})} · read time` : 'Live · checks every 5 seconds'}</p>
    {s.download.message && <p role="status" className={'files-download small ' + (s.download.error ? 'error' : 'muted')}>{s.download.message}</p>}
    <div className="pane-body files-preview">
      {tab.error ? <p className="error" role="alert">{tab.error}</p>
        : tab.stream ? <section className="workspace-file-preview" aria-label={`Preview: ${name}`}>
          {/* No autoplay. An expired stream opens a new one once; a second error says why. */}
          {tab.stream.type.startsWith('video/')
            ? <video className="file-preview-video" src={tab.stream.url} controls preload="metadata" aria-label={name} onError={() => streamFailed(tab)}/>
            : <audio className="file-preview-audio" src={tab.stream.url} controls preload="metadata" aria-label={name} onError={() => streamFailed(tab)}/>}
        </section>
        : !loaded ? <p className="muted" role="status">Reading {name}…</p>
        : <section className={"workspace-file-preview" + (highlight ? " files-preview-changed" : "")} aria-label={`Preview: ${name}`}>
          {typeof loaded.slides === 'object' && previewable(loaded.slides.type)
            ? <Preview loaded={loaded.slides} title={name} truncated={false} identity={'files\0slides\0' + tab.path}/>
          : loaded.slides === 'busy' ? <p className="muted" role="status">Rendering the slides in your computer…</p>
          : previewable(loaded.type) ? <Preview loaded={loaded} title={name} truncated={loaded.blob.size > TEXT_LIMIT} marked={highlight ? tab.marked : undefined} identity={'files\0' + tab.path}/>
            : <p>There is no preview for this type. Download it to open it on this device.</p>}
        </section>}
    </div>
    <p className="files-foot num muted">{event && <>{event.op === 'write' ? 'Written' : 'Read'} by the agent in this conversation{event.at !== null
      && ` at ${timeOfDay(event.at * 1000, {seconds: true, utc})}`}<br/></>}{tab.stream ? 'Read only · streams from your computer'
        : typeof loaded?.slides === 'object' ? 'Read only · slides rendered as a PDF in your computer · Download saves the deck'
        : 'Read only · up to 20 MiB · current file, not write history'}</p>
  </>;
}

/* The Files pane. Beside the rail tree it shows the open files as tabs; on a phone and in a
 * popped-out window (`tree`) it holds the tree and opens one file over it, with a way back. */
/* The open files as tabs. In a split page they sit in the pane head, in place of the title. */
export function FilesTabStrip() {
  const s = useFiles();
  return <div className="files-tabs" role="tablist" aria-label="Open files">{s.tabs.map(tab => {
      const name = nameOf(tab.path), on = tab.path === s.active;
      return <div key={tab.path} className={'files-tab' + (on ? ' active' : '')} role="presentation">
        <button type="button" role="tab" className="files-tab-open" aria-selected={on} aria-controls="files-tab-panel" title={'~/' + tab.path}
          onClick={() => showTab(tab.path)}><Icon path={ICON.file}/>{name}</button>
        <button type="button" className="files-tab-close" aria-label={`Close ${name}`} title={`Close ${name}`} onClick={() => closeTab(tab.path)}>×</button></div>;
    })}</div>;
}

/* The pane head's title for a Files pane: its tabs when files are open beside the chat. */
export function FilesPaneTitle({name, tabsInHead}: {name: string; tabsInHead: boolean}) {
  const s = useFiles();
  if (!tabsInHead || !s.tabs.length) return <strong className="pane-title" title={name}>{name}</strong>;
  return <><span className="visually-hidden">{name}</span><FilesTabStrip/></>;
}

export function WorkspaceFilesPane({csrf, tree, headTabs = false}: {csrf: string; tree: boolean; headTabs?: boolean}) {
  useFilesSession(csrf);
  const s = useFiles(), c = useComputer();
  const view = useRailView();
  const [file, setFile] = useState<string | null>(null);
  if (tree) {
    const tab = file ? s.tabs.find(item => item.path === file) : undefined;
    if (tab) return <div className="workspace-files files-standalone files-file">
      <div className="files-file-head"><button type="button" className="secondary" onClick={() => {closeTab(tab.path); setFile(null);}}>‹ {nameOf(parentOf(tab.path)) || 'Files'}</button>
        <strong className="files-file-name" title={nameOf(tab.path)}>{nameOf(tab.path)}</strong></div>
      <FileView tab={tab}/></div>;
    return <div className={'pane-body workspace-files files-standalone' + (offClick(s, c) ? ' files-off' : '')} onClick={offClick(s, c)}><Explorer onOpen={path => {openFile(path); setFile(path);}}/></div>;
  }
  const active = s.tabs.find(tab => tab.path === s.active);
  if (!s.tabs.length) return <div className={'pane-body workspace-files' + (offClick(s, c) ? ' files-off' : '')} onClick={offClick(s, c)}>
    {s.error && <p className="error" role="alert">{s.error}</p>}
    <p className="muted">Choose a file in the Files tree to open it here. Each file opens in its own tab.</p>
    {view !== 'files' && <button type="button" className="secondary" onClick={() => setRailView('files')}>Show the file tree</button>}
  </div>;
  return <div className="workspace-files files-tabbed">
    {!headTabs && <FilesTabStrip/>}
    {active && <div className="files-tab-panel" id="files-tab-panel" role="tabpanel" aria-label={nameOf(active.path)}><FileView tab={active}/></div>}
  </div>;
}
