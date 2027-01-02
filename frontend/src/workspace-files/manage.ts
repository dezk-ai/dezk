/* File management mutations: new folders, rename, move, Trash, restore, purge, and multi-select. */
import {checkComputer} from '../computer-state';
import {askBeforeTrash} from '../files-preferences';
import {pruneLibrary} from '../library-store';
import {relist, toggle} from './listing';
import {overlayTrash, sessionCsrf, sessionStatus} from './model';
import {dispatch, entryOf, getEpoch, getState, run} from './store';
import {closeTab} from './tabs';
import {
  effectivePaths, itemsLabel, join, manageIdle, moveTarget, nameOf, parentOf, PICK_LIMIT, place, under,
  type Editing, type Manage, type TrashEntry,
} from './types';

/* ADR 0188: every change names the generation of the current listing. A known refusal (422)
 * changed nothing; any other failure is not confirmed, so the page asks for Refresh and
 * never sends the change again by itself. Bots share the computer and can change files too. */
export const canManage = () => {
  const state = getState(), status = sessionStatus(state);
  return status?.state === 'awake' && status.manage === true
    && state.generation !== null && Boolean(state.folders['']?.folder);
};

const UNCONFIRMED = 'Change not confirmed. Refresh before trying again.';
const REFUSED: Record<string, string> = {
  exists: 'That name is already used there. Nothing changed.',
  'not-found': 'It is no longer there, or its folder is gone. Refresh to see the current files. Nothing changed.',
  limit: 'This is too large for one change. Nothing changed.',
  'invalid-request': 'This change is not allowed. Nothing changed.',
  changed: 'Files changed. Refresh and try again. Nothing changed.',
};

async function change<T extends {generation: number}>(route: string, body: Record<string, unknown>): Promise<T> {
  const state = getState();
  const csrf = sessionCsrf(state), generation = state.generation;
  if (!csrf || generation === null) throw new Error(UNCONFIRMED);
  return run(async signal => {
    let response: Response;
    try {
      response = await fetch('/workspace/files/' + route, {
        method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
        body: JSON.stringify({...body, generation}), signal,
      });
    } catch (_) {throw new Error(UNCONFIRMED);}
    if (response.status === 409) {checkComputer(); throw new Error('Your computer is off or unavailable. ' + UNCONFIRMED);}
    const value = await response.json().catch(() => null);
    if (response.status === 422 && !response.redirected && value && typeof value.error === 'string' && REFUSED[value.error])
      throw new Error(REFUSED[value.error]);
    if (!response.ok || response.redirected || !value || value.generation !== generation) throw new Error(UNCONFIRMED);
    return value as T;
  });
}

/* A moved or trashed item: its tabs close and its loaded listings go; a move selects its new path. */
function forget(from: string, to: string | null) {
  for (const tab of getState().tabs.filter(item => under(item.path, from))) closeTab(tab.path);
  const state = getState();
  dispatch({
    type: 'FORGET_PATH',
    picked: state.picked.filter(path => !under(path, from)),
    folders: Object.fromEntries(Object.entries(state.folders).filter(([path]) => !path || !under(path, from))),
    expanded: state.expanded.filter(path => !under(path, from)),
    selected: state.selected !== null && under(state.selected, from) ? to ?? (parentOf(from) || null) : state.selected,
  });
}

async function act<T extends {generation: number}>(working: string, route: string, body: Record<string, unknown>,
                                                   done: (value: T) => Promise<void> | void) {
  const state = getState();
  if (!canManage() || state.manage.busy || state.upload.kind === 'uploading') return false;
  const mine = getEpoch();
  dispatch({type: 'MANAGE_SET', manage: {...manageIdle(), busy: true, message: working}, closeMenu: true});
  try {
    const value = await change<T>(route, body);
    if (mine !== getEpoch()) return false;
    await done(value);
    return true;
  } catch (error) {
    if (mine === getEpoch()) dispatch({type: 'MANAGE_SET', manage: {...manageIdle(), error: true, message: (error as Error).message || UNCONFIRMED}});
    return false;
  }
}

const finished = (message: string, undo: Manage['undo'] = null) =>
  dispatch({type: 'MANAGE_SET', manage: {...manageIdle(), message, undo}});

export function startEdit(view: string, kind: Editing['kind'], path: string) {
  const state = getState();
  if (!canManage() || state.manage.busy || state.upload.kind === 'uploading') return;
  if (kind === 'create' && path && !state.expanded.includes(path)) toggle(path);
  dispatch({type: 'EDIT_OPEN', editing: {view, kind, path}, selected: kind === 'rename' ? path : getState().selected});
}

export async function createFolder(folder: string, name: string) {
  const path = join(folder, name);
  await act('Creating folder…', 'mkdir', {path}, async () => {
    finished(`Created ${place(path)}.`);
    const expanded = getState().expanded;
    if (folder && !expanded.includes(folder)) dispatch({type: 'SET_EXPANDED', expanded: [...expanded, folder]});
    await relist(folder);
    dispatch({type: 'SET_SELECTED', selected: path});
  });
}

export async function movePath(path: string, destination: string, renamed = false) {
  if (destination === path || under(destination, path)) return;
  await act(renamed ? 'Renaming…' : 'Moving…', 'move', {path, destination}, async () => {
    forget(path, destination);
    finished(renamed ? `Renamed ${nameOf(path)} to ${nameOf(destination)}.` : `Moved ${nameOf(path)} to ${place(parentOf(destination))}.`);
    const target = parentOf(destination), expanded = getState().expanded;
    if (target && !expanded.includes(target)) dispatch({type: 'SET_EXPANDED', expanded: [...expanded, target]});
    await relist(parentOf(path), target);
  });
}

export async function trashPath(path: string) {
  const entry = entryOf(path);
  if (!entry || entry.kind !== 'file' && entry.kind !== 'directory') return;
  await act('Moving to Trash…', 'trash', {path}, async (value: {generation: number; id: string; items: number}) => {
    forget(path, null);
    void pruneLibrary({kind: 'file', path});
    finished(`Moved ${nameOf(path)}${entry.kind === 'directory' ? ` and ${itemsLabel(value.items)} in it` : ''} to Trash.`,
      [{id: value.id, name: nameOf(path)}]);
    dispatch({type: 'TRASH_INVALIDATE'});
    await relist(parentOf(path));
  });
}

export async function restoreEntry(id: string, name: string) {
  await act('Restoring…', 'restore', {id}, async (value: {generation: number; path: string}) => {
    finished(`Restored ${name} to ${place(parentOf(value.path))}.`);
    dispatch({type: 'TRASH_FILTER_ENTRY', id, confirm: null});
    dispatch({type: 'SET_SELECTED', selected: value.path});
    const folder = parentOf(value.path), now = getState();
    if (folder && now.folders[folder]?.folder && !now.expanded.includes(folder)) {
      dispatch({type: 'SET_EXPANDED', expanded: [...now.expanded, folder]});
    }
    await relist(folder);
  });
}

export async function loadTrash() {
  const trash = overlayTrash(getState());
  if (!canManage() || !trash || trash.loading) return;
  const mine = getEpoch();
  dispatch({type: 'TRASH_PATCH', patch: {loading: true, error: ''}});
  try {
    const value = await change<{generation: number; entries: TrashEntry[]; more: boolean}>('trash-list', {});
    if (mine !== getEpoch()) return;
    dispatch({type: 'TRASH_PATCH', patch: {loading: false, loaded: true, entries: value.entries, more: value.more}});
  } catch (error) {
    if (mine === getEpoch()) dispatch({type: 'TRASH_PATCH', patch: {
      loading: false,
      error: (error as Error).message === UNCONFIRMED ? 'Trash could not be read. Refresh and try again.' : (error as Error).message,
    }});
  }
}

export async function purgeEntry(entry: TrashEntry) {
  await act('Deleting for ever…', 'purge', {id: entry.id}, (value: {generation: number; removed: number; remaining: number}) => {
    const trash = overlayTrash(getState());
    if (trash) {
      dispatch({
        type: 'TRASH_SET_ENTRIES',
        confirm: null,
        entries: value.removed ? trash.entries.filter(item => item.id !== entry.id) : trash.entries,
      });
    }
    finished(value.removed ? `Deleted ${nameOf(entry.path)} for ever.` : `Part of ${nameOf(entry.path)} remains in Trash. Delete it for ever again to continue.`);
  });
}

export async function emptyTrash() {
  await act('Emptying Trash…', 'empty', {}, async (value: {generation: number; removed: number; remaining: number}) => {
    dispatch({type: 'TRASH_PATCH', patch: {confirm: null}});
    finished(value.remaining ? `Some items remain in Trash. Empty trash again to continue.` : 'Trash is empty.');
    await loadTrash();
  });
}

/* ADR 0191: a bounded sequence of existing individual changes, never a transaction.
 * Stop on the first failed/unknown reply. Epoch loss sends no further writes. */
export async function changePicked(kind: 'move' | 'trash', selected: string[], folder = '') {
  const state = getState();
  if (!canManage() || state.manage.busy || state.upload.kind === 'uploading') return;
  const paths = effectivePaths(selected);
  const refuse = (message: string) => dispatch({type: 'MANAGE_SET', manage: {...manageIdle(), error: true, message}});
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
  const mine = getEpoch(), generation = state.generation, touched = new Set(paths.map(parentOf));
  const current = () => mine === getEpoch() && getState().generation === generation && canManage();
  const undo: NonNullable<Manage['undo']> = [];
  let done = 0, failure = '';
  dispatch({type: 'OVERLAY_CLOSE'});
  dispatch({type: 'SET_SELECTION', picked: [], anchor: null, manage: {...manageIdle(), busy: true}});
  for (const path of paths) {
    if (!current()) return;
    dispatch({type: 'MANAGE_SET', manage: {...getState().manage, message: `${kind === 'move' ? 'Moving' : 'Moving to Trash'} ${done + 1} of ${paths.length} · ${nameOf(path)}…`}});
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
        void pruneLibrary({kind: 'file', path});
        undo.unshift({id: value.id, name: nameOf(path)});
        dispatch({type: 'TRASH_INVALIDATE'});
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
    const expanded = getState().expanded;
    if (folder && !expanded.includes(folder)) dispatch({type: 'SET_EXPANDED', expanded: [...expanded, folder]});
  }
  dispatch({
    type: 'MANAGE_SET',
    manage: {
      ...manageIdle(), error: Boolean(failure), undo: undo.length ? undo : null,
      message: `${done} of ${paths.length} ${paths.length === 1 ? 'item' : 'items'} moved ${kind === 'trash' ? 'to Trash' : 'to ' + place(folder)}.${failure ? ' ' + failure : ''}`,
    },
  });
  await relist(...touched);
}

export async function undoPicked(entries: NonNullable<Manage['undo']>) {
  const state = getState();
  if (!canManage() || state.manage.busy || state.upload.kind === 'uploading') return;
  const mine = getEpoch(), generation = state.generation, touched = new Set<string>();
  const current = () => mine === getEpoch() && generation === getState().generation && canManage();
  let done = 0, failure = '';
  dispatch({type: 'SET_SELECTION', picked: [], anchor: null, manage: {...manageIdle(), busy: true}});
  for (const entry of entries) {
    if (!current()) return;
    dispatch({type: 'MANAGE_SET', manage: {...getState().manage, message: `Restoring ${done + 1} of ${entries.length} · ${entry.name}…`}});
    try {
      const value = await change<{generation: number; path: string}>('restore', {id: entry.id});
      if (!current()) return;
      touched.add(parentOf(value.path));
      dispatch({type: 'TRASH_FILTER_ENTRY', id: entry.id, confirm: overlayTrash(getState())?.confirm ?? null});
      dispatch({type: 'TRASH_INVALIDATE'});
      done++;
    } catch (error) {
      if (!current()) return;
      failure = `Stopped at ${entry.name}: ${(error as Error).message || UNCONFIRMED} ${entries.length - done - 1} not attempted. Check Trash before another restore.`;
      break;
    }
  }
  if (!current()) return;
  dispatch({
    type: 'MANAGE_SET',
    manage: {...manageIdle(), error: Boolean(failure), message: `${done} of ${entries.length} items restored.${failure ? ' ' + failure : ''}`},
  });
  await relist(...touched);
}

/* ADR 0188 amendment (owner, 2026-10-21): every Move to Trash asks first unless the member chose
 * "Don't ask again". The question is inline in the Files view that asked; focus returns afterwards. */
let askOrigin: HTMLElement | null = null;

export function takeAskOrigin(): HTMLElement | null {
  const origin = askOrigin;
  askOrigin = null;
  return origin;
}

export function requestTrash(view: string, paths: string[], multi: boolean, origin: HTMLElement | null = document.activeElement as HTMLElement | null) {
  const state = getState();
  if (!canManage() || state.manage.busy || state.upload.kind === 'uploading' || !paths.length) return;
  if (!askBeforeTrash()) {void (multi ? changePicked('trash', paths) : trashPath(paths[0])); return;}
  askOrigin = origin;
  dispatch({type: 'ASK_OPEN', asking: {view, paths: [...paths], multi}});
}
