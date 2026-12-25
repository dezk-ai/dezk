/* Shared types, constants, and pure path/tree helpers for workspace Files. */
import {type ComputerStatus} from '../computer-state';
import {type DownloadStatus} from '../download-feedback';
import {type Loaded} from '../file-preview';
import {stamp} from '../time';

export type {DownloadStatus};
export type Status = ComputerStatus;
export type Entry = {name: string; kind: 'file' | 'directory' | 'symlink' | 'other'; size: number; modified_ns: number};
export type Sort = 'name-asc' | 'name-desc' | 'date-desc' | 'date-asc' | 'size-desc' | 'size-asc';
export type Folder = {generation: number; entries: Entry[]; next: string | null; revision: string};
export type Stream = {url: string; type: string; retried: boolean};

/* `quiet` marks a refresh of a listed folder: its rows stay until the new ones arrive (owner,
 * 2026-10-20). `stale` says that such a refresh failed and the rows may be out of date. */
export type Node = {folder: Folder | null; loading: boolean; error: string; quiet?: boolean; stale?: boolean};

/* A deck shows the PDF that LibreOffice renders from it in the computer. An image
 * without the render feature, or a failed rendering, leaves the deck with its Download control. */
export type LiveLoaded = Loaded & {digest: string; slides?: Loaded | 'busy' | 'none'};

export type Tab = {
  id: number; paused: boolean; revision: number; updatedAt: number | null; marked: number[];
  path: string; size: number; modified_ns: number; generation: number;
  loaded: LiveLoaded | null; readAt: number | null; busy: boolean; error: string; stream?: Stream;
};

export type Upload = {busy: boolean; name: string; folder: string; progress: number; message: string; error: boolean; done: number; total: number};

/* ADR 0188: new folders, rename, move, and the trash. Menus, edits, the move picker and the
 * Trash view belong to one Files view (`view`), so a second tree in the window stays quiet. */
export type TrashEntry = {id: string; path: string; kind: 'file' | 'directory'; items: number; size: number; trashed_ns: number};
export type Manage = {busy: boolean; message: string; error: boolean; undo: {id: string; name: string}[] | null};
export type TrashView = {
  view: string | null; loading: boolean; loaded: boolean; entries: TrashEntry[]; more: boolean; error: string;
  confirm: {kind: 'purge'; entry: TrashEntry} | {kind: 'empty'} | null;
};
export type Menu = {view: string; path: string; x: number; y: number};
/* ADR 0188 amendment (owner, 2026-10-21): a Move to Trash that waits for the member to confirm it.
 * `multi` keeps the multiple-selection sequence of ADR 0191 for a selection of any size. */
export type Asking = {view: string; paths: string[]; multi: boolean};
export type Editing = {view: string; kind: 'rename' | 'create'; path: string};

export type State = {
  manage: Manage; trash: TrashView; menu: Menu | null; editing: Editing | null; moving: {view: string; paths: string[]} | null;
  picked: string[]; anchor: string | null; asking: Asking | null;
  upload: Upload; csrf: string; status: Status | null; generation: number | null; listedAt: number | null;
  folders: Record<string, Node>; expanded: string[]; selected: string | null; filter: string; sort: Sort;
  tabs: Tab[]; active: string | null; error: string; download: DownloadStatus;
  // A neutral line while the home listing retries, and whether the error offers Retry (owner, 2026-10-21).
  notice: string; errorRetry: boolean;
  // The session is being authorized again, the new sign-in is not ready yet, or that failed because the sign-in changed.
  authorizing: boolean; waitingSignIn: boolean; signIn: boolean;
};

export type Row =
  | {type: 'item'; path: string; entry: Entry; level: number; expanded: boolean}
  | {type: 'create'; path: string; level: number}
  | {type: 'note'; key: string; level: number; text: string; error?: boolean; retry?: string}
  | {type: 'more'; path: string; level: number};

export const LIMIT = 20 * 1024 * 1024;
/* Video and audio stream in place from the computer by range, up to 2 GiB, when its
 * image can stream. The edge answers a short-lived token; the player reads ranges with it. */
export const MEDIA = /\.(mp4|m4v|mov|webm|ogv|ogg|oga|opus|mp3|m4a|aac|wav|flac|weba)$/i;
export const MEDIA_LIMIT = 2 * 1024 * 1024 * 1024;
export const UPLOAD_LIMIT = 64 * 1024 * 1024;
export const UPLOAD_COUNT = 20;
// Open tabs keep their bytes until they close; this bounds the bytes one window holds.
export const MAX_TABS = 8;
export const PICK_LIMIT = 100;
/* ADR 0185: the edge runs at most two list or read operations and queues none, so the
 * window sends at most two at a time and keeps the rest here. */
export const PARALLEL = 2;
export const INTERNAL = 'application/x-workspace-path';

export const uploadIdle = (): Upload => ({busy: false, name: '', folder: '', progress: 0, message: '', error: false, done: 0, total: 0});
export const manageIdle = (): Manage => ({busy: false, message: '', error: false, undo: null});
export const trashIdle = (): TrashView => ({view: null, loading: false, loaded: false, entries: [], more: false, error: '', confirm: null});
export const idle: DownloadStatus = {busy: false, message: ''};
export const manageQuiet = () => ({
  manage: manageIdle(), trash: trashIdle(), menu: null, editing: null, moving: null,
  picked: [] as string[], anchor: null as string | null, asking: null as Asking | null,
});
export const fresh = (): State => ({
  ...manageQuiet(), upload: uploadIdle(), csrf: '', status: null, generation: null, listedAt: null,
  folders: {}, expanded: [], selected: null, filter: '', sort: 'name-asc', tabs: [], active: null,
  error: '', download: idle, notice: '', errorRetry: false, authorizing: false, waitingSignIn: false, signIn: false,
});

export function release(loaded: LiveLoaded | null) {
  if (!loaded) return;
  URL.revokeObjectURL(loaded.url);
  if (typeof loaded.slides === 'object') URL.revokeObjectURL(loaded.slides.url);
}

export const parentOf = (path: string) => path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '';
export const nameOf = (path: string) => path.split('/').at(-1)!;
export const join = (folder: string, name: string) => folder ? folder + '/' + name : name;
export const place = (folder: string) => '~/' + (folder ? folder + '/' : '');
export const under = (path: string, root: string) => path === root || path.startsWith(root + '/');
// The edge already leaves out hidden entries; the tree never shows a dot name or a link either.
export const shown = (entry: Entry) => (entry.kind === 'file' || entry.kind === 'directory') && !entry.name.startsWith('.');
/* A folder that can take a dragged item: not the item, not inside it, and not its own folder. */
export const moveTarget = (source: string, folder: string) => !under(folder, source) && parentOf(source) !== folder;
export const effectivePaths = (paths: string[]) => [...new Set(paths)].filter(path => !paths.some(parent => parent !== path && under(path, parent)));
export const itemsLabel = (items: number) => items === 1 ? '1 item' : `${items} items`;
export const modified = (entry: {modified_ns: number}, utc: boolean) => utc
  ? new Date(entry.modified_ns / 1e6).toISOString().replace('T', ' ') : stamp(entry.modified_ns / 1e6);

export function nameProblem(name: string) {
  if (!name) return 'Enter a name.';
  if (name.startsWith('.')) return 'A name cannot start with a dot.';
  if (/[\\/\x00-\x1f\x7f]/.test(name)) return 'A name cannot hold a slash or a control character.';
  if (new TextEncoder().encode(name).length > 255) return 'The name is too long.';
  return '';
}

/* The visible rows: folders before files, with the selected order within each group.
 * A filter acts on loaded entries only; it keeps a folder that matches or holds a loaded match, and opens the folders that hold one. */
export function treeRows(folders: Record<string, Node>, expanded: string[], filter: string, sort: Sort, create: string | null = null): Row[] {
  const wanted = filter.trim().toLowerCase(), rows: Row[] = [];
  const holds = (path: string): boolean => (folders[path]?.folder?.entries || []).some(entry => shown(entry)
    && (entry.name.toLowerCase().includes(wanted) || entry.kind === 'directory' && holds(join(path, entry.name))));
  const walk = (folder: string, level: number) => {
    const node = folders[folder];
    const entries = (node?.folder?.entries || []).filter(shown).sort((a, b) => {
      if (a.kind !== b.kind) return a.kind === 'directory' ? -1 : 1;
      const order = sort.startsWith('date') ? a.modified_ns - b.modified_ns
        : sort.startsWith('size') ? a.size - b.size : a.name.localeCompare(b.name);
      return (sort.endsWith('desc') ? -order : order) || a.name.localeCompare(b.name);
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
