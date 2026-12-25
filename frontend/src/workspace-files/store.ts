/* The window's Files store, bounded request queue, and shared coordination state. */
import {useSyncExternalStore} from 'react';
import {checkComputer} from '../computer-state';
import {
  initialFilesState, isTreeEditing, sessionStatus, workspaceFilesReducer,
  type FilesAction, type FilesStoreState,
} from './model';
import {MEDIA, MEDIA_LIMIT, nameOf, PARALLEL, parentOf, release, type Node, type Tab} from './types';

let state: FilesStoreState = initialFilesState();
const listeners = new Set<() => void>();

export const getState = () => state;

export const dispatch = (action: FilesAction) => {
  const next = workspaceFilesReducer(state, action);
  if (next === state) return;
  state = next;
  listeners.forEach(listener => listener());
};

const listen = (listener: () => void) => {listeners.add(listener); return () => {listeners.delete(listener);};};
export function useFiles() {return useSyncExternalStore(listen, () => state, () => state);}

export const entryOf = (path: string) => state.folders[parentOf(path)]?.folder?.entries.find(entry => entry.name === nameOf(path));
export const streams = (path: string, size: number) => MEDIA.test(path) && size <= MEDIA_LIMIT && sessionStatus(state)?.stream === true;
export const setFolder = (path: string, node: Node) => dispatch({type: 'SET_FOLDER', path, node});
export const patchTab = (path: string, values: Partial<Tab>) => dispatch({type: 'PATCH_TAB', path, values});
export const treeEditing = () => isTreeEditing(state);

// Bounded two-slot request queue shared across list, read, stream, upload, and management calls.
let epoch = 0, running = 0;
const queue: (() => void)[] = [];
const inflight = new Set<AbortController>();

export const getEpoch = () => epoch;
export const isSlotsFull = () => running >= PARALLEL;
export const hasQueued = () => queue.length > 0;
export const hasInflightOrQueued = () => running > 0 || queue.length > 0;

function pump() {while (running < PARALLEL && queue.length) queue.shift()!();}

export function run<T>(task: (signal: AbortSignal) => Promise<T>, timeoutMs: number | (() => number) = 60000): Promise<T> {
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

// Folders that a change touched while their refresh was already running; they list once more.
export const again = new Set<string>();

// The item dragged inside the tree; a drag can name its type but not its data before the drop.
let dragging: string[] | null = null;
export const getDragging = () => dragging;
export const setDragging = (value: string[] | null) => {dragging = value;};

let stopDownload: (() => void) | null = null;
export const setStopDownload = (fn: (() => void) | null) => {stopDownload = fn;};
export const clearDownload = () => {stopDownload?.(); stopDownload = null;};

/* Drop every request, listing and preview. Tabs keep only their names when `keepTabs`. */
export function drop(keepTabs: boolean) {
  epoch++; dragging = null; again.clear();
  for (const controller of inflight) controller.abort();
  inflight.clear();
  for (const waiting of queue.splice(0)) waiting();
  clearDownload();
  for (const tab of state.tabs) release(tab.loaded);
  return keepTabs ? state.tabs.map(tab => ({...tab, loaded: null, readAt: null, busy: false, error: ''})) : [];
}

export function reset(error = '') {
  drop(false);
  dispatch({type: 'RESET', error});
}

/* Wait while a folder's listing is in flight, then list it when it is not loaded yet. A second
 * click on an entry used to find the folder still loading and report the file missing. */
export function settled(folder: string, mine: number) {
  if (!state.folders[folder]?.loading) return Promise.resolve();
  return new Promise<void>(resolve => {
    const done = () => {listeners.delete(check); clearTimeout(timer); resolve();};
    const check = () => {if (mine !== epoch || !state.folders[folder]?.loading) done();};
    const timer = setTimeout(done, 60000);
    listeners.add(check);
  });
}

/* Shared coordination between listing retries, refresh, and the computer status poll. */
let wantHome = false;
export const getWantHome = () => wantHome;
export const setWantHome = (value: boolean) => {wantHome = value;};

const statusWaiters: (() => void)[] = [];

export function resolveStatusWaiters() {
  for (const resolve of statusWaiters.splice(0)) resolve();
}

/* Ask for the status and wait for the next status, or six seconds when no answer comes. */
export const readStatus = () => new Promise<void>(resolve => {
  const done = () => {clearTimeout(timer); resolve();};
  const timer = setTimeout(() => {
    const at = statusWaiters.indexOf(done);
    if (at >= 0) statusWaiters.splice(at, 1);
    done();
  }, 6000);
  statusWaiters.push(done);
  checkComputer();
});
