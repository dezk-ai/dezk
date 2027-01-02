/* Member-scoped Saved Library store: favorites, named collections, and saved searches.
 * Pure leaf module (imports only React and ./client) so star buttons, pruning hooks, and
 * the Saved page share one store without circular imports.
 * Application guard only: saved references grant no access; opening any item still calls
 * its authorized endpoint. */
import {useEffect, useState, useSyncExternalStore, type MouseEvent} from 'react';
import {pageCsrf} from './client';

export type SavedKind = 'chat' | 'message' | 'file' | 'dashboard';
export type LibrarySection = 'all' | 'chats' | 'messages' | 'files' | 'dashboards' | 'searches';

export type SavedCollection = {
  id: string;
  name: string;
  created_at: string;
  updated_at: string;
};

export type SavedMetadata = {
  conversation?: string;
  message?: string;
  bot?: string;
  bot_name?: string;
  snippet?: string;
  turn?: number;
  path?: string;
  file_id?: string;
  file_type?: string;
  page_id?: string;
  app_id?: string;
  dashboard_kind?: 'page' | 'app' | 'file';
};

export type SavedItem = {
  id: string;
  kind: SavedKind;
  ref_key: string;
  title: string;
  metadata: SavedMetadata;
  collection_id: string | null;
  available: boolean;
  unavailable_reason?: string;
  created_at: string;
  updated_at: string;
};

export type SavedSearch = {
  id: string;
  name: string;
  query: string;
  created_at: string;
  updated_at: string;
};

export type SaveItemInput = {
  kind: SavedKind;
  title: string;
  metadata: SavedMetadata;
  collection_id?: string | null;
};

export type PruneInput =
  | {kind: 'chat'; conversation: string}
  | {kind: 'bot'; bot: string}
  | {kind: 'file'; path: string}
  | {kind: 'dashboard'; page_id: string}
  | {kind: 'dashboard'; app_id: string};

export type LibraryState = {
  status: 'idle' | 'loading' | 'ready' | 'failed';
  error: string;
  collections: SavedCollection[];
  items: SavedItem[];
  searches: SavedSearch[];
  unavailable: Record<string, string>;
};

const API = '/account/library';
const EMPTY: LibraryState = {
  status: 'idle',
  error: '',
  collections: [],
  items: [],
  searches: [],
  unavailable: {},
};

let state: LibraryState = EMPTY;
let epoch = 0;
let inFlight: Promise<void> | null = null;
const listeners = new Set<() => void>();

function emit() {
  for (const listener of [...listeners]) listener();
}

function setState(patch: Partial<LibraryState>) {
  state = {...state, ...patch};
  emit();
}

export function resetLibrary() {
  epoch++;
  inFlight = null;
  state = EMPTY;
  emit();
}

if (typeof window !== 'undefined') {
  window.addEventListener('platform-signed-out', resetLibrary);
  window.addEventListener('pagehide', resetLibrary);
}

export function useLibrary(): LibraryState {
  return useSyncExternalStore(
    listener => {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    () => state,
  );
}

export function buildRefKey(kind: SavedKind, metadata: SavedMetadata): string | null {
  if (kind === 'chat') return metadata.conversation ? `chat:${metadata.conversation.toLowerCase()}` : null;
  if (kind === 'message') {
    return metadata.conversation && metadata.message
      ? `message:${metadata.conversation.toLowerCase()}:${metadata.message.toLowerCase()}`
      : null;
  }
  if (kind === 'file') return metadata.path ? `file:${metadata.path}` : null;
  if (metadata.page_id) return `dashboard:page:${metadata.page_id.toLowerCase()}`;
  if (metadata.app_id) return `dashboard:app:${metadata.app_id.toLowerCase()}`;
  if (metadata.path) return `dashboard:file:${metadata.path}`;
  return null;
}

export function findSavedItem(kind: SavedKind, refKey: string | null): SavedItem | undefined {
  if (!refKey) return undefined;
  return state.items.find(item => item.kind === kind && item.ref_key === refKey);
}

export function findSavedSearch(query: string): SavedSearch | undefined {
  const normalized = query.trim();
  if (!normalized) return undefined;
  return state.searches.find(search => search.query === normalized);
}

async function readError(response: Response, fallback: string): Promise<string> {
  try {
    const data = await response.json();
    if (typeof data?.error === 'string' && data.error.trim()) return data.error;
  } catch { /* ignore invalid JSON */ }
  return fallback;
}

async function postJson<T>(url: string, body: Record<string, unknown>): Promise<T> {
  const response = await fetch(url, {
    method: 'POST',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: {'Content-Type': 'application/json', 'X-CSRFToken': pageCsrf()},
    body: JSON.stringify(body),
  });
  if (!response.ok || response.redirected) {
    throw new Error(await readError(response, 'The change could not be saved. Try again.'));
  }
  return response.json() as Promise<T>;
}

export async function loadLibrary(force = false): Promise<void> {
  if (!force && state.status === 'ready') return;
  if (inFlight) return inFlight;
  const mine = epoch;
  if (state.status !== 'ready') setState({status: 'loading', error: ''});
  const request = (async () => {
    try {
      const response = await fetch(API, {credentials: 'same-origin', cache: 'no-store'});
      if (!response.ok || response.redirected) {
        if (mine === epoch) {
          setState({
            status: state.status === 'ready' ? 'ready' : 'failed',
            error: await readError(response, 'Saved items could not be loaded.'),
          });
        }
        return;
      }
      const data = await response.json();
      if (mine !== epoch) return;
      const items: SavedItem[] = Array.isArray(data?.items) ? data.items : [];
      const collections: SavedCollection[] = Array.isArray(data?.collections) ? data.collections : [];
      const searches: SavedSearch[] = Array.isArray(data?.searches) ? data.searches : [];
      const aliveIds = new Set(items.map(item => item.id));
      const unavailable: Record<string, string> = {};
      for (const [id, reason] of Object.entries(state.unavailable)) {
        if (aliveIds.has(id)) unavailable[id] = reason;
      }
      setState({status: 'ready', error: '', collections, items, searches, unavailable});
    } catch {
      if (mine === epoch) {
        setState({
          status: state.status === 'ready' ? 'ready' : 'failed',
          error: 'Saved items could not be loaded.',
        });
      }
    } finally {
      if (mine === epoch) inFlight = null;
    }
  })();
  inFlight = request;
  return request;
}

export async function saveItem(input: SaveItemInput): Promise<SavedItem> {
  const mine = epoch;
  const cleanTitle = (input.title.trim() || 'Untitled').slice(0, 200);
  const body: Record<string, unknown> = {
    kind: input.kind,
    title: cleanTitle,
    metadata: input.metadata,
  };
  if (input.collection_id !== undefined) body.collection_id = input.collection_id;
  const result = await postJson<{item: SavedItem}>(`${API}/items`, body);
  if (mine === epoch && result?.item) {
    const rest = state.items.filter(item => item.id !== result.item.id);
    setState({
      status: 'ready',
      error: '',
      items: [result.item, ...rest],
    });
  }
  return result.item;
}

export async function removeSavedItem(id: string): Promise<void> {
  const mine = epoch;
  await postJson<{deleted: boolean}>(`${API}/items/${encodeURIComponent(id)}`, {action: 'delete'});
  if (mine === epoch) {
    const nextUnavailable = {...state.unavailable};
    delete nextUnavailable[id];
    setState({
      items: state.items.filter(item => item.id !== id),
      unavailable: nextUnavailable,
    });
  }
}

export async function toggleStar(input: SaveItemInput): Promise<boolean> {
  if (state.status === 'idle') await loadLibrary();
  const refKey = buildRefKey(input.kind, input.metadata);
  const existing = findSavedItem(input.kind, refKey);
  if (existing) {
    await removeSavedItem(existing.id);
    return false;
  }
  await saveItem(input);
  return true;
}

export async function moveItemToCollection(id: string, collectionId: string | null): Promise<SavedItem> {
  const mine = epoch;
  const result = await postJson<{item: SavedItem}>(`${API}/items/${encodeURIComponent(id)}`, {
    action: 'update',
    collection_id: collectionId,
  });
  if (mine === epoch && result?.item) {
    setState({items: state.items.map(item => item.id === id ? result.item : item)});
  }
  return result.item;
}

export async function createCollection(name: string): Promise<SavedCollection> {
  const mine = epoch;
  const result = await postJson<{collection: SavedCollection}>(`${API}/collections`, {name: name.trim()});
  if (mine === epoch && result?.collection) {
    const collections = [...state.collections, result.collection].sort((a, b) => a.name.localeCompare(b.name));
    setState({collections});
  }
  return result.collection;
}

export async function renameCollection(id: string, name: string): Promise<SavedCollection> {
  const mine = epoch;
  const result = await postJson<{collection: SavedCollection}>(`${API}/collections/${encodeURIComponent(id)}`, {
    action: 'rename',
    name: name.trim(),
  });
  if (mine === epoch && result?.collection) {
    const collections = state.collections
      .map(row => row.id === id ? result.collection : row)
      .sort((a, b) => a.name.localeCompare(b.name));
    setState({collections});
  }
  return result.collection;
}

export async function deleteCollection(id: string): Promise<void> {
  const mine = epoch;
  await postJson<{deleted: boolean}>(`${API}/collections/${encodeURIComponent(id)}`, {action: 'delete'});
  if (mine === epoch) {
    setState({
      collections: state.collections.filter(row => row.id !== id),
      items: state.items.map(item => item.collection_id === id ? {...item, collection_id: null} : item),
    });
  }
}

export async function saveSearch(query: string, name?: string): Promise<SavedSearch> {
  const mine = epoch;
  const body: Record<string, unknown> = {query: query.trim()};
  if (name && name.trim()) body.name = name.trim();
  const result = await postJson<{search: SavedSearch}>(`${API}/searches`, body);
  if (mine === epoch && result?.search) {
    const rest = state.searches.filter(row => row.id !== result.search.id);
    setState({searches: [result.search, ...rest]});
  }
  return result.search;
}

export async function renameSavedSearch(id: string, name: string): Promise<SavedSearch> {
  const mine = epoch;
  const result = await postJson<{search: SavedSearch}>(`${API}/searches/${encodeURIComponent(id)}`, {
    action: 'rename',
    name: name.trim(),
  });
  if (mine === epoch && result?.search) {
    setState({searches: state.searches.map(row => row.id === id ? result.search : row)});
  }
  return result.search;
}

export async function deleteSavedSearch(id: string): Promise<void> {
  const mine = epoch;
  await postJson<{deleted: boolean}>(`${API}/searches/${encodeURIComponent(id)}`, {action: 'delete'});
  if (mine === epoch) {
    setState({searches: state.searches.filter(row => row.id !== id)});
  }
}

export function markItemUnavailable(id: string, reason: string) {
  setState({unavailable: {...state.unavailable, [id]: reason}});
}

export async function pruneLibrary(payload: PruneInput): Promise<void> {
  const mine = epoch;
  try {
    const response = await fetch(`${API}/prune`, {
      method: 'POST',
      credentials: 'same-origin',
      cache: 'no-store',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': pageCsrf()},
      body: JSON.stringify(payload),
    });
    if (!response.ok || mine !== epoch) return;
    if (payload.kind === 'chat') {
      const target = payload.conversation.toLowerCase();
      setState({
        items: state.items.filter(item =>
          !(item.kind === 'chat' || item.kind === 'message') || item.metadata.conversation?.toLowerCase() !== target),
      });
    } else if (payload.kind === 'bot') {
      const target = payload.bot.toLowerCase();
      setState({
        items: state.items.filter(item =>
          !(item.kind === 'chat' || item.kind === 'message') || item.metadata.bot?.toLowerCase() !== target),
      });
    } else if (payload.kind === 'file') {
      const prefix = payload.path + '/';
      setState({
        items: state.items.filter(item => {
          if (item.kind !== 'file' && item.kind !== 'dashboard') return true;
          const p = item.metadata.path;
          return !p || (p !== payload.path && !p.startsWith(prefix));
        }),
      });
    } else if ('page_id' in payload) {
      const target = payload.page_id.toLowerCase();
      setState({
        items: state.items.filter(item => item.kind !== 'dashboard' || item.metadata.page_id?.toLowerCase() !== target),
      });
    } else if ('app_id' in payload) {
      const target = payload.app_id.toLowerCase();
      setState({
        items: state.items.filter(item => item.kind !== 'dashboard' || item.metadata.app_id?.toLowerCase() !== target),
      });
    }
  } catch { /* best-effort stale-reference cleanup */ }
}

export type SavedChatTarget = {
  conversation: string;
  bot?: string;
  message?: string;
  turn?: number;
};

let chatOpener: ((target: SavedChatTarget) => Promise<void>) | null = null;
let searchRunner: ((query: string) => void) | null = null;

export function setSavedChatOpener(next: typeof chatOpener) { chatOpener = next; }
export async function openSavedChat(target: SavedChatTarget): Promise<void> {
  if (!chatOpener) throw new Error('Chat is unavailable.');
  return chatOpener(target);
}

export function setSavedSearchRunner(next: typeof searchRunner) { searchRunner = next; }
export function runSavedSearch(query: string): void {
  if (searchRunner) {
    searchRunner(query);
    return;
  }
  window.dispatchEvent(new CustomEvent('platform:conversation-search', {detail: {query, run: true}}));
}

export const LIBRARY_SECTIONS: readonly {id: LibrarySection; label: string}[] = [
  {id: 'all', label: 'All'},
  {id: 'chats', label: 'Chats'},
  {id: 'messages', label: 'Messages'},
  {id: 'files', label: 'Files'},
  {id: 'dashboards', label: 'Dashboards'},
  {id: 'searches', label: 'Saved searches'},
];

export function librarySectionOf(value: string | null | undefined): LibrarySection {
  return LIBRARY_SECTIONS.some(item => item.id === value) ? (value as LibrarySection) : 'all';
}

const STAR_PATH = 'M10 2.75l2.25 4.55 5 .73-3.62 3.53.85 4.99L10 14.2l-4.48 2.35.85-4.99L2.75 8.03l5-.73z';

export function StarButton({
  kind,
  title,
  metadata,
  className = 'quiet small-button star-button',
  label,
  disabled = false,
}: {
  kind: SavedKind;
  title: string;
  metadata: SavedMetadata;
  className?: string;
  label?: string;
  disabled?: boolean;
}) {
  const lib = useLibrary();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState('');
  const refKey = buildRefKey(kind, metadata);

  useEffect(() => {
    if (lib.status === 'idle' && refKey) void loadLibrary();
  }, [lib.status, refKey]);

  useEffect(() => {
    if (!failed) return;
    const timer = setTimeout(() => setFailed(''), 3000);
    return () => clearTimeout(timer);
  }, [failed]);

  if (!refKey) return null;
  const saved = lib.items.some(item => item.kind === kind && item.ref_key === refKey);
  const text = saved ? 'Remove from Saved' : 'Save';
  const aria = label ? text : `${text}: ${title}`;

  const onClick = async (event: MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    if (busy || disabled) return;
    setBusy(true);
    setFailed('');
    try {
      await toggleStar({kind, title, metadata});
    } catch (error) {
      setFailed((error as Error).message || 'Could not update Saved.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <button
      type="button"
      className={className + (saved ? ' is-starred' : '')}
      aria-pressed={saved}
      aria-label={aria}
      title={failed || text}
      disabled={disabled || busy}
      onClick={e => void onClick(e)}
    >
      <svg
        width="16"
        height="16"
        viewBox="0 0 20 20"
        fill={saved ? 'currentColor' : 'none'}
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
        focusable="false"
      >
        <path d={STAR_PATH}/>
      </svg>
      {label && <span>{saved ? 'Saved' : label}</span>}
    </button>
  );
}
