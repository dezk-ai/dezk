/* Folder listing, automatic home retries, periodic tree checking, refresh, and computer start. */
import {post} from '../client';
import {checkComputer, computerState, FILES_VIEWS, startComputer, subscribeComputer} from '../computer-state';
import {onScreen} from '../polling';
import {sessionCsrf, sessionStatus} from './model';
import {
  again, dispatch, drop, entryOf, getEpoch, getState, hasQueued, isSlotsFull, readStatus, reset, run, setFolder,
  setWantHome, treeEditing,
} from './store';
import {readTab} from './tabs';
import {release, shown, treeRows, type Folder, type Status} from './types';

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
  refused: 'Files could not list your home folder. Try again.',
};
const RECONNECTING = 'Reconnecting to your computer…';
export const RESTARTED = 'Your computer restarted. The list is refreshing…';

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
export const isHomePending = () => homePending;

export function stopHomeRetry() {
  if (homeTimer !== null) clearTimeout(homeTimer);
  homeTimer = null; homeSerial++; homeAttempt = 0; homePending = false;
}

/* Clear the rows of a lost generation and close its tabs; keep the open folders for the next listing. */
export function clearGeneration(notice: string) {
  drop(false);
  dispatch({type: 'CLEAR_GENERATION', notice});
}

/* `rows` says that listed rows of the current generation stay, marked out of date. `keep` says
 * that they stay after the last retry too (a refresh after a change); a failed background check
 * clears the tree after the last retry, as ADR 0190 says. */
function retryHome(reason: Reason, rows: boolean, keep = rows) {
  if (homeAttempt === 0) homeKeep = keep;
  if (reason === 'refused' || homeAttempt >= RETRY_DELAYS.length) {
    console.warn(`Files: the home listing failed (${reason}) after ${homeAttempt} automatic retries.`);
    const kept = rows && homeKeep && Boolean(getState().folders['']?.folder);
    stopHomeRetry();
    if (kept) dispatch({type: 'SET_NOTICE', notice: ''});
    else {clearGeneration(''); dispatch({type: 'SET_ERROR', error: FAILED[reason], errorRetry: true});}
    return;
  }
  console.info(`Files: the home listing failed (${reason}); automatic retry ${homeAttempt + 1} of ${RETRY_DELAYS.length}.`);
  if (homeTimer !== null) clearTimeout(homeTimer);
  const serial = ++homeSerial, delay = RETRY_DELAYS[homeAttempt++];
  dispatch({type: 'SET_ERROR', error: '', errorRetry: false, notice: rows ? '' : reason === 'restarted' ? RESTARTED : RECONNECTING});
  homePending = true;
  homeTimer = setTimeout(() => {homeTimer = null; void retryNow(serial);}, delay);
}

async function retryNow(serial: number) {
  // Read the status first, so that a new generation is listed as new.
  await readStatus();
  if (serial !== homeSerial) return;
  homePending = false;
  const state = getState(), status = sessionStatus(state);
  if (!sessionCsrf(state) || document.hidden || status?.state !== 'awake') return;
  if (state.folders['']?.folder && state.generation === status.generation) void list('', false, false, true);
  else void refresh();
}

/* A listing or a check saw another generation: clear the tree and list the current one. */
function generationLost() {
  stopHomeRetry();
  clearGeneration(RESTARTED);
  retryHome('restarted', false);
}

/* Refresh and Retry start a new series of automatic retries. */
export function userRefresh() {
  stopHomeRetry();
  dispatch({type: 'SET_NOTICE', notice: '', errorRetry: false});
  void refresh();
}

/* The product owner (2026-10-19): while the computer is off, a click anywhere in a Files view
 * or Refresh starts it, through the one start of computer-state.ts. The page then waits for an
 * awake status and lists the home folder once. A list or a read never wakes the computer. */
export function startFromFiles() {
  const computer = computerState(), state = getState();
  if (!sessionCsrf(state) || computer.starting || computer.maintenance || sessionStatus(state)?.state !== 'asleep') return;
  setWantHome(true);
  void startComputer().catch(() => undefined);
}

// A start that ended with a reason does not list the home folder later by itself.
let startError = '';
subscribeComputer(() => {
  const next = computerState().startError;
  if (next && !startError) setWantHome(false);
  startError = next;
});

export async function list(path: string, more = false, isRefresh = false, retain = false) {
  const state = getState();
  const csrf = sessionCsrf(state), node = state.folders[path];
  if (!csrf) return;
  if (node?.loading) {if (retain) again.add(path); return;}
  const previous = more || retain ? node?.folder ?? null : null;
  if (more && !previous) return;
  const mine = getEpoch(), quiet = retain && Boolean(previous);
  setFolder(path, {folder: previous, loading: true, error: '', quiet, stale: quiet && node?.stale});
  try {await listing(path, previous, mine, more, isRefresh, retain);}
  finally {if (mine === getEpoch() && again.delete(path) && getState().folders[path]) void list(path, false, false, true);}
}

async function listing(path: string, previous: Folder | null, mine: number, more: boolean, isRefresh: boolean, retain: boolean) {
  const csrf = sessionCsrf(getState());
  if (!path && !more) dispatch({type: 'SET_ERROR', error: ''});
  try {
    const deadline = performance.now() + 15000;
    const page = (after: string, revision: string | null) => run(async signal => {
      if (retain && performance.now() >= deadline) throw new Error('Folder refresh limit.');
      return post<Folder>('/workspace/files/list', csrf, {signal, body: {
        path, after, revision, generation: previous ? previous.generation : isRefresh ? null : getState().generation,
      }});
    }, retain ? () => Math.max(1, deadline - performance.now()) : 60000);
    let value = await page(more ? previous?.next || '' : '', more ? previous?.revision || null : null);
    // Changes refresh the loaded range without clearing the scroll container or its rows.
    // As in ADR 0190, one revision is published only after the bounded range is complete.
    if (retain && previous) {
      let pages = 1;
      while (value.next && value.entries.length < previous.entries.length) {
        if (mine !== getEpoch()) return;
        if (pages++ >= 32 || performance.now() >= deadline) throw new Error('Folder refresh limit.');
        // The edge refuses a next page of a changed revision with 404.
        const next = await page(value.next, value.revision)
          .catch(exc => {throw (exc as {status?: number}).status === 404 ? new Error('Folder changed.') : exc;});
        if (mine !== getEpoch()) return;
        if (next.generation !== value.generation || next.revision !== value.revision
            || !next.entries.length || next.entries.length > 128) throw new Error('Folder changed.');
        value = {...next, entries: [...value.entries, ...next.entries]};
      }
      if (value.entries.length > 4096) throw new Error('Folder refresh limit.');
    }
    if (mine !== getEpoch()) return;
    const state = getState(), status = sessionStatus(state);
    if (status && (status.state !== 'awake' || status.generation !== value.generation)
        || state.generation !== null && state.generation !== value.generation) {generationLost(); return;}
    if (!path && !more) stopHomeRetry();
    dispatch({
      type: 'FOLDER_LOADED',
      path,
      generation: value.generation,
      ...( !path && !more ? {listedAt: Date.now()} : {} ),
      folder: {...value, entries: more && previous ? [...previous.entries, ...value.entries] : value.entries},
    });
  } catch (exc) {
    if (mine !== getEpoch()) return;
    // A 409 says the computer is not awake. Files shows its state, not a folder error,
    // and lists the home folder when the computer is awake again.
    if ((exc as {status?: number}).status === 409) {
      checkComputer();
      if (!path && !more) {setWantHome(true); stopHomeRetry(); reset(); return;}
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
    } else if (retain && previous) setFolder(path, {folder: previous, loading: false, error: '', stale: true});
    else setFolder(path, {
      folder: retain ? null : previous, loading: false,
      error: more ? 'This folder changed. Refresh to see its current files.' : 'This folder is unavailable. Refresh and try again.',
    });
  }
}

/* Lists the loaded or open folders that a change touched again, so the tree shows the result. */
/* The owner (2026-10-20): the old rows and the header tools stay while the new rows load, so
 * a refresh is not a busy change. A change made meanwhile lists its folder once more. */
export async function relist(...folders: string[]) {
  const state = getState();
  await Promise.all([...new Set(folders)].filter(folder => !folder || state.folders[folder]?.folder || state.expanded.includes(folder))
    .map(folder => list(folder, false, false, true)));
}

export function toggle(path: string) {
  const state = getState();
  const open = state.expanded.includes(path);
  dispatch({
    type: 'SET_EXPANDED',
    expanded: open ? state.expanded.filter(item => item !== path) : [...state.expanded, path],
    selected: path,
  });
  if (!open && !state.folders[path]?.folder) void list(path);
}

/* ADR 0190: one visible folder in turn, through the existing page route.
 * A changed paged listing is rebuilt before publication. An old response never
 * replaces a foreground listing or a collapsed folder. No check starts compute. */
let treeChecking = false, treeCheckedAt = -Infinity, lastTreeFolder: string | null = null;

function visibleFolders() {
  const state = getState();
  return ['', ...treeRows(state.folders, state.expanded, state.filter, state.sort).flatMap(row =>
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
  const state = getState();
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
  dispatch({
    type: 'PUBLISH_FOLDER',
    path,
    folder,
    error,
    folders,
    tabs,
    active,
    picked: state.picked.filter(name => !invalid(name, entryOf(name)?.kind === 'directory' ? 'directory' : 'file')),
    expanded: state.expanded.filter(name => !invalid(name, 'directory')),
    selected: state.selected && invalid(state.selected) ? null : state.selected,
    ...(!path ? {listedAt: Date.now()} : {}),
  });
  if (!path && folder) stopHomeRetry();
  if (active && active !== oldActive) void readTab(active);
}

export async function checkTree() {
  const state = getState();
  const csrf = sessionCsrf(state), status = sessionStatus(state);
  if (treeChecking || homePending || isSlotsFull() || hasQueued() || state.upload.kind === 'uploading' || treeEditing() || !csrf
      || status?.state !== 'awake' || state.generation === null || document.hidden
      || !onScreen('.files-tree') || performance.now() - treeCheckedAt < 5000) return;
  const candidates = visibleFolders();
  if (!candidates.length) return;
  const path = candidates[(candidates.indexOf(lastTreeFolder ?? '\0') + 1) % candidates.length];
  const previous = state.folders[path].folder!, mine = getEpoch(), management = state.manage;
  const valid = () => {
    const s = getState();
    return mine === getEpoch() && sessionStatus(s)?.state === 'awake' && s.generation === previous.generation
      && !document.hidden && onScreen('.files-tree') && s.upload.kind !== 'uploading' && !treeEditing() && s.manage === management
      && !s.folders[path]?.loading && s.folders[path]?.folder === previous && visibleFolders().includes(path);
  };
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
        if (!valid() || hasQueued() || isSlotsFull()) return;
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
    if (!sameFolder(previous, folder) || getState().folders[path].stale) publishFolder(path, folder);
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

/* Refresh lists the home folder in the current generation again, then the open folders,
 * and reads the shown tab again. The other tabs read again when they are chosen. */
// A Refresh waits for its status read; meanwhile only that Refresh lists the home folder.
let refreshSerial = 0, refreshWaiting = false;
export const isRefreshWaiting = () => refreshWaiting;
/* The last Files view closed or the session ended: a waiting Refresh ends with no list or start. */
export function endRefreshWait() {refreshSerial++; refreshWaiting = false;}

export async function refresh() {
  // Only an awake computer is listed; otherwise Refresh asks for the status again.
  // ADR 0185 amendment (2026-10-24): this Refresh waits for that one status read, for example
  // just after a hidden tab is shown. Awake then lists as below, and off is the explicit start.
  // A hidden tab, a closed Files view, a later Refresh, another state, no status within six
  // seconds, or the end of the Files session ends it with no list.
  if (sessionStatus(getState())?.state !== 'awake') {
    const mine = ++refreshSerial;
    refreshWaiting = true;
    await readStatus();
    if (mine !== refreshSerial) return;
    refreshWaiting = false;
    // The read changed the status after the check above.
    const read = (sessionStatus(getState()) as Status | null)?.state;
    // A hidden tab is not on screen, and hiding it publishes an unknown status first.
    if (!onScreen(FILES_VIEWS)) return;
    if (read === 'asleep') {startFromFiles(); return;}
    if (read !== 'awake') return;
    // This Refresh lists the home folder; the status handler did not.
    setWantHome(false);
  }
  const tabs = drop(true), expanded = getState().expanded;
  dispatch({type: 'RESET_FOR_REFRESH', tabs});
  const mine = getEpoch();
  await list('', false, true);
  const levels = [...new Set(expanded.map(path => path.split('/').length))].sort((a, b) => a - b);
  for (const level of levels) {
    if (mine !== getEpoch()) return;
    await Promise.all(expanded.filter(path => path.split('/').length === level)
      .filter(path => entryOf(path)?.kind === 'directory').map(path => list(path)));
  }
  if (mine !== getEpoch()) return;
  const state = getState();
  dispatch({type: 'SET_EXPANDED', expanded: state.expanded.filter(path => state.folders[path]?.folder)});
  if (state.active) void readTab(state.active);
}
