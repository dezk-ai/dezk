/* Open file tabs: reading, streaming, live digest observation, and slide deck rendering. */
import {post} from '../client';
import {checkComputer} from '../computer-state';
import {startDownload} from '../download-feedback';
import {readAtMost, sha256Hex} from '../file-bytes';
import {DECKS, previewBytes, type Loaded} from '../file-preview';
import {onScreen} from '../polling';
// docs/editions.md (amendment of 2026-11-26): an extension may give the refusal text of a file opening, by its reason (a text slot).
import {extensionText} from '../slots';
import {sessionCsrf, sessionStatus} from './model';
import {
  clearDownload, dispatch, entryOf, getEpoch, getState, hasInflightOrQueued, patchTab, run, setStopDownload, streams,
  useFiles,
} from './store';
import {idle, LIMIT, MAX_TABS, parentOf, release, type LiveLoaded, type Tab} from './types';

let tabSerial = 0;

async function bytes(path: string, generation: number, signal: AbortSignal, csrf: string, route = 'read'): Promise<LiveLoaded> {
  const response = await fetch('/workspace/files/' + route, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
    body: JSON.stringify({path, generation}), signal,
  });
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
  return {
    ...previewBytes({
      data: data.buffer,
      type: response.headers.get('X-File-Type') || 'application/octet-stream',
      name: decodeURIComponent(response.headers.get('X-File-Name') || path.split('/').at(-1)!),
    }),
    digest,
  };
}

/* Open a media tab as a stream. A refused stream (an older image, another type)
 * leaves the ordinary read, which keeps its 20 MiB bound. */
export async function streamTab(path: string, retried = false) {
  const state = getState();
  const tab = state.tabs.find(item => item.path === path), csrf = sessionCsrf(state), mine = getEpoch();
  if (!tab || !csrf || tab.busy) return;
  patchTab(path, {busy: true, error: '', stream: undefined});
  try {
    const value = await run(signal => post<{token: string; type: string; size: number}>(
      '/workspace/files/stream', csrf, {signal, body: {path, generation: tab.generation}}));
    const current = getState().tabs.find(item => item.id === tab.id);
    if (mine !== getEpoch() || !current) return;
    if (!/^[A-Za-z0-9_-]{43}$/.test(value.token) || !/^(video|audio)\/[a-z0-9.+-]+$/.test(value.type)) throw new Error();
    patchTab(path, {
      busy: false, readAt: Date.now(), size: value.size,
      stream: {url: '/workspace/files/media/' + value.token, type: value.type, retried},
    });
  } catch (_) {
    const current = getState().tabs.find(item => item.id === tab.id);
    if (mine !== getEpoch() || !current) return;
    patchTab(path, {busy: false});
    if (tab.size <= LIMIT) void readTab(path);
    else patchTab(path, {error: 'This file could not be played. Download it to open it on this device.'});
  }
}

export function streamFailed(tab: Tab) {
  if (!tab.stream?.retried) void streamTab(tab.path, true);
  else patchTab(tab.path, {stream: undefined, error: 'This file cannot be played here. Download it to open it on this device.'});
}

export async function readTab(path: string, save = false, automatic = false) {
  const state = getState();
  const tab = state.tabs.find(item => item.path === path), csrf = sessionCsrf(state);
  if (!tab || !csrf || tab.busy || automatic && tab.paused) return;
  // A streamed file downloads whole from its stream's address, beyond the 20 MiB read.
  if (tab.stream) {
    if (!save) return;
    clearDownload();
    const id = getEpoch();
    setStopDownload(startDownload(tab.stream.url, path.split('/').at(-1)!, status => {
      if (id === getEpoch()) dispatch({type: 'SET_DOWNLOAD', download: status});
    }));
    return;
  }
  const folder = state.folders[parentOf(path)]?.folder, entry = entryOf(path);
  // A read names the generation of the listing that holds the file.
  if (!automatic && (!folder || folder.generation !== tab.generation
      || entry && entry.kind !== 'file' || !entry && folder.next === null)) {
    patchTab(path, {error: 'This file is not in the current listing. Open its folder in the tree to read it again.'}); return;
  }
  if (!automatic && (entry?.size ?? tab.size) > LIMIT) {patchTab(path, {error: 'Files can be read up to 20 MiB.'}); return;}
  const expected = automatic ? tab.generation : folder!.generation, mine = getEpoch();
  patchTab(path, {busy: true, error: '', ...(!automatic && entry ? {size: entry.size, modified_ns: entry.modified_ns} : {}), generation: expected});
  if (save) {clearDownload(); dispatch({type: 'SET_DOWNLOAD', download: idle});}
  let value: LiveLoaded | null = null;
  try {
    value = await run(signal => bytes(path, expected, signal, csrf));
    const nowState = getState(), status = sessionStatus(nowState);
    const current = nowState.tabs.find(item => item.path === path);
    if (mine !== getEpoch() || !current || current.id !== tab.id || automatic && (current.paused || current.revision !== tab.revision || nowState.active !== path)
        || status?.state !== 'awake' || status.generation !== expected) {
      if (mine === getEpoch() && current?.id === tab.id) patchTab(path, {busy: false});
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
    patchTab(path, {
      loaded: slides ? {...value, slides} : value, size: value.blob.size, readAt: Date.now(), busy: false,
      ...(changed ? {updatedAt: Date.now(), marked} : {}),
    });
    if (!slides && DECKS.includes(value.type)) void renderSlides(path, value.digest, expected);
    if (save) {
      const url = URL.createObjectURL(value.blob), id = getEpoch();
      const stop = startDownload(url, value.name, status => {
        if (id === getEpoch()) dispatch({type: 'SET_DOWNLOAD', download: status});
        if (!status.busy) URL.revokeObjectURL(url);
      });
      setStopDownload(() => {stop(); URL.revokeObjectURL(url);});
    }
  } catch (exc) {
    if (value) URL.revokeObjectURL(value.url);
    const nowState = getState();
    const current = nowState.tabs.find(item => item.id === tab.id);
    if (mine === getEpoch() && current) {
      if (automatic && (current.paused || current.revision !== tab.revision || nowState.active !== path)) {
        patchTab(path, {busy: false}); return;
      }
      if (automatic && current.loaded) {
        release(current.loaded);
        patchTab(path, {loaded: null});
      }
      patchTab(path, {
        busy: false,
        error: (exc as Error).name === 'AbortError'
          ? 'The file read took too long. Try again.' : (exc as Error).message || 'The file could not be read.',
      });
    }
  }
}

async function renderSlides(path: string, digest: string, generation: number) {
  const csrf = sessionCsrf(getState()), mine = getEpoch();
  const update = (slides: Loaded | 'busy' | 'none') => {
    const current = getState().tabs.find(item => item.path === path);
    if (mine !== getEpoch() || !current?.loaded || current.loaded.digest !== digest) {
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
  const status = sessionStatus(files);
  return Boolean(sessionCsrf(files)) && status?.state === 'awake' && typeof status.generation === 'number';
}

/* The pane's effect can run again while a rendering is still in flight, when the computer's status
 * reaches the pane after the Files session already had it. One deck at one generation renders once: a second
 * caller shares the first rendering, and each caller gets its own object URL to revoke. */
const shownRenders = new Map<string, Promise<Loaded | 'changed'>>();
export async function renderShownDeck(path: string, digest: string): Promise<Loaded | 'off' | 'changed'> {
  const state = getState(), status = sessionStatus(state);
  const csrf = sessionCsrf(state), generation = status?.state === 'awake' ? status.generation : null;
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
    const settledRender = shared;
    // The shared result keeps no URL of its own; the entry ends when the rendering ends.
    void settledRender.then(value => { if (typeof value === 'object') URL.revokeObjectURL(value.url); }, () => undefined)
      .finally(() => { if (shownRenders.get(key) === settledRender) shownRenders.delete(key); });
  }
  const value = await shared;
  return typeof value === 'object' ? {...value, url: URL.createObjectURL(value.blob)} : value;
}

// One digest check per visible window. Status drives the cadence, without another timer.
let observing = false, observedAt = -Infinity;
export async function observeActive() {
  const state = getState(), csrf = sessionCsrf(state), status = sessionStatus(state);
  const tab = state.tabs.find(item => item.path === state.active);
  if (observing || hasInflightOrQueued() || state.upload.kind === 'uploading' || !csrf || !tab?.loaded || tab.busy || tab.paused
      || status?.state !== 'awake' || document.hidden || !onScreen('.files-preview')
      || Date.now() - observedAt < 5000) return;
  const mine = getEpoch();
  observing = true; observedAt = Date.now();
  try {
    const value = await run(signal => post<{generation: number; size: number; sha256: string}>(
      '/workspace/files/observe', csrf, {signal, body: {path: tab.path, generation: tab.generation}}));
    const nowState = getState();
    const current = nowState.tabs.find(item => item.id === tab.id);
    if (mine !== getEpoch() || !current || current.paused || current.revision !== tab.revision || nowState.active !== tab.path) return;
    if (Object.keys(value).sort().join(',') !== 'generation,sha256,size' || value.generation !== tab.generation
        || !Number.isSafeInteger(value.size) || value.size < 0 || value.size > LIMIT
        || typeof value.sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(value.sha256)) throw new Error();
    if (value.sha256 !== current.loaded?.digest) await readTab(tab.path, false, true);
  } catch (_) {
    const nowState = getState();
    const current = nowState.tabs.find(item => item.id === tab.id);
    if (mine !== getEpoch() || !current || current.paused || current.revision !== tab.revision || nowState.active !== tab.path) return;
    release(current.loaded);
    patchTab(tab.path, {loaded: null, error: 'The current file could not be checked. Refresh to read it again.'});
    checkComputer();
  } finally {observing = false;}
}

export function pauseTab(path: string) {
  const tab = getState().tabs.find(item => item.path === path);
  if (!tab) return;
  patchTab(path, {paused: !tab.paused, revision: tab.revision + 1});
  if (tab.paused) void observeActive();
}

export function openFile(path: string) {
  const state = getState();
  const entry = entryOf(path), folder = state.folders[parentOf(path)]?.folder;
  if (!entry || !folder || entry.kind !== 'file' || entry.size > LIMIT && !streams(path, entry.size)) return;
  let tabs = state.tabs;
  if (!tabs.some(tab => tab.path === path)) {
    tabs = [...tabs, {
      id: ++tabSerial, paused: false, revision: 0, updatedAt: null, marked: [], path,
      size: entry.size, modified_ns: entry.modified_ns, generation: folder.generation,
      loaded: null, readAt: null, busy: false, error: '',
    }];
    while (tabs.length > MAX_TABS) {
      const oldest = tabs.find(tab => tab.path !== path)!;
      release(oldest.loaded);
      tabs = tabs.filter(tab => tab !== oldest);
    }
  }
  dispatch({type: 'SET_TABS', tabs, active: path, selected: path});
  const tab = tabs.find(item => item.path === path)!;
  if (!tab.loaded && !tab.stream) void (streams(path, tab.size) ? streamTab(path) : readTab(path));
}

export function showTab(path: string) {
  dispatch({type: 'SET_TABS', tabs: getState().tabs, active: path, selected: path});
  const tab = getState().tabs.find(item => item.path === path);
  if (tab && !tab.loaded && !tab.stream && !tab.busy) void (streams(path, tab.size) ? streamTab(path) : readTab(path));
  else void observeActive();
}

export function closeTab(path: string) {
  const state = getState();
  const index = state.tabs.findIndex(tab => tab.path === path);
  if (index < 0) return;
  const tab = state.tabs[index];
  release(tab.loaded);
  const tabs = state.tabs.filter(item => item !== tab);
  if (state.active !== path) {dispatch({type: 'SET_TABS', tabs}); return;}
  const next = tabs[Math.min(index, tabs.length - 1)]?.path ?? null;
  dispatch({type: 'SET_TABS', tabs, active: next});
  if (next) showTab(next);
}
