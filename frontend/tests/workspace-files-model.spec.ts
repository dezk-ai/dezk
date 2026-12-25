import {expect, test} from '@playwright/test';
import {
  initialFilesState,
  isAuthorizing,
  isSignInRequired,
  isTreeEditing,
  isWaitingSignIn,
  overlayAsking,
  overlayEditing,
  overlayMenu,
  overlayMoving,
  overlayTrash,
  sessionCsrf,
  sessionError,
  sessionStatus,
  workspaceFilesReducer,
} from '../src/workspace-files/model';
import type {Folder, Status} from '../src/workspace-files/types';

const awake: Status = {state: 'awake', generation: 1, upload: true, manage: true, stream: true};
const asleep: Status = {state: 'asleep', generation: null};
const starting: Status = {state: 'starting', generation: null};
const unavailable: Status = {state: 'unavailable', generation: null};

const homeFolder: Folder = {
  generation: 1,
  revision: 'rev1',
  next: null,
  entries: [
    {name: 'docs', kind: 'directory', size: 0, modified_ns: 1},
    {name: 'notes.txt', kind: 'file', size: 10, modified_ns: 2},
  ],
};

const docsFolder: Folder = {
  generation: 1,
  revision: 'rev2',
  next: null,
  entries: [
    {name: 'spec.md', kind: 'file', size: 20, modified_ns: 3},
  ],
};

test('session state transitions and selectors preserve exact status/error/auth semantics', () => {
  let s = initialFilesState();
  expect(s.session.kind).toBe('uninitialized');
  expect(sessionCsrf(s)).toBe('');
  expect(sessionStatus(s)).toBeNull();
  expect(isAuthorizing(s)).toBe(false);
  expect(isWaitingSignIn(s)).toBe(false);
  expect(isSignInRequired(s)).toBe(false);
  expect(sessionError(s)).toBe('');

  s = workspaceFilesReducer(s, {type: 'SESSION_CSRF_SET', csrf: 'tok-1'});
  expect(s.session.kind).toBe('ready');
  expect(sessionCsrf(s)).toBe('tok-1');
  expect(sessionStatus(s)).toBeNull();

  s = workspaceFilesReducer(s, {type: 'SESSION_STATUS_RECEIVED', status: asleep});
  expect(s.session.kind).toBe('computer-asleep');
  expect(sessionStatus(s)).toEqual(asleep);

  s = workspaceFilesReducer(s, {type: 'SESSION_STATUS_RECEIVED', status: starting});
  expect(s.session.kind).toBe('starting');

  s = workspaceFilesReducer(s, {type: 'SESSION_STATUS_RECEIVED', status: awake});
  expect(s.session.kind).toBe('ready');
  expect(sessionStatus(s)).toEqual(awake);

  // Unavailable computer status maps to host-down with empty error, preserving csrf.
  s = workspaceFilesReducer(s, {type: 'SESSION_STATUS_RECEIVED', status: unavailable});
  expect(s.session.kind).toBe('host-down');
  expect(sessionCsrf(s)).toBe('tok-1');
  expect(sessionStatus(s)).toEqual(unavailable);
  expect(sessionError(s)).toBe('');

  // Re-authorization keeps authorizing active even when unavailable status arrives.
  s = workspaceFilesReducer(s, {type: 'SESSION_AUTHORIZING_START', error: 'Down'});
  expect(isAuthorizing(s)).toBe(true);
  expect(sessionError(s)).toBe('Down');
  s = workspaceFilesReducer(s, {type: 'SESSION_STATUS_RECEIVED', status: unavailable});
  expect(s.session.kind).toBe('authorizing');
  expect(sessionError(s)).toBe('Down');
  s = workspaceFilesReducer(s, {type: 'SESSION_WAITING_SIGN_IN'});
  expect(isWaitingSignIn(s)).toBe(true);
  s = workspaceFilesReducer(s, {type: 'SESSION_CSRF_SET', csrf: 'tok-2'});
  expect(sessionCsrf(s)).toBe('tok-2');
  expect(isAuthorizing(s)).toBe(true);

  // Success clears authorizing and error.
  s = workspaceFilesReducer(s, {type: 'SESSION_AUTH_SUCCEEDED'});
  expect(isAuthorizing(s)).toBe(false);
  expect(isWaitingSignIn(s)).toBe(false);
  expect(sessionError(s)).toBe('');
  expect(sessionCsrf(s)).toBe('tok-2');

  // Sign-in failure transitions to sign-in-required and stays there across status polls.
  s = workspaceFilesReducer(s, {type: 'SESSION_AUTH_FAILED', signIn: true, status: unavailable, error: ''});
  expect(isSignInRequired(s)).toBe(true);
  s = workspaceFilesReducer(s, {type: 'SESSION_STATUS_RECEIVED', status: asleep});
  expect(isSignInRequired(s)).toBe(true);
});

test('overlays are mutually exclusive and drive isTreeEditing', () => {
  let s = initialFilesState();
  expect(isTreeEditing(s)).toBe(false);

  s = workspaceFilesReducer(s, {type: 'MENU_OPEN', menu: {view: 'v1', path: 'notes.txt', x: 10, y: 20}, selected: 'notes.txt'});
  expect(s.overlay.kind).toBe('menu');
  expect(overlayMenu(s)).toEqual({view: 'v1', path: 'notes.txt', x: 10, y: 20});
  expect(isTreeEditing(s)).toBe(true);

  s = workspaceFilesReducer(s, {type: 'EDIT_OPEN', editing: {view: 'v1', kind: 'rename', path: 'notes.txt'}});
  expect(s.overlay.kind).toBe('editing');
  expect(overlayMenu(s)).toBeNull();
  expect(overlayEditing(s)).toEqual({view: 'v1', kind: 'rename', path: 'notes.txt'});

  s = workspaceFilesReducer(s, {type: 'MOVE_OPEN', view: 'v1', paths: ['notes.txt']});
  expect(s.overlay.kind).toBe('moving');
  expect(overlayEditing(s)).toBeNull();
  expect(overlayMoving(s)).toEqual({view: 'v1', paths: ['notes.txt']});

  s = workspaceFilesReducer(s, {type: 'ASK_OPEN', asking: {view: 'v1', paths: ['notes.txt'], multi: false}});
  expect(s.overlay.kind).toBe('asking');
  expect(overlayMoving(s)).toBeNull();
  expect(overlayAsking(s)).toEqual({view: 'v1', paths: ['notes.txt'], multi: false});

  // Trash lives outside exclusive OverlayState so opening/closing overlays in another view preserves it.
  s = workspaceFilesReducer(s, {type: 'TRASH_OPEN', view: 'v1'});
  expect(s.overlay.kind).toBe('asking');
  expect(overlayTrash(s)?.view).toBe('v1');
  s = workspaceFilesReducer(s, {type: 'OVERLAY_CLOSE'});
  expect(s.overlay.kind).toBe('none');
  expect(overlayTrash(s)?.view).toBe('v1');
  expect(isTreeEditing(s)).toBe(true);

  s = workspaceFilesReducer(s, {type: 'TRASH_PATCH', patch: {loaded: true, entries: [{id: 't1', path: 'old.txt', kind: 'file', items: 0, size: 5, trashed_ns: 1}]}});
  expect(overlayTrash(s)?.entries).toHaveLength(1);
  s = workspaceFilesReducer(s, {type: 'TRASH_INVALIDATE'});
  expect(overlayTrash(s)?.loaded).toBe(false);
  s = workspaceFilesReducer(s, {type: 'TRASH_FILTER_ENTRY', id: 't1', confirm: null});
  expect(overlayTrash(s)?.entries).toEqual([]);

  s = workspaceFilesReducer(s, {type: 'TRASH_CLOSE'});
  expect(overlayTrash(s)).toBeNull();
  expect(isTreeEditing(s)).toBe(false);
});

test('upload discriminated union transitions cleanly and ignores stale progress when idle', () => {
  let s = initialFilesState();
  expect(s.upload).toEqual({kind: 'idle', message: '', error: false});

  // Progress while idle is a no-op.
  expect(workspaceFilesReducer(s, {type: 'UPLOAD_PROGRESS', progress: 50})).toBe(s);

  s = workspaceFilesReducer(s, {type: 'UPLOAD_START', name: 'a.txt', folder: 'docs', done: 0, total: 2});
  expect(s.upload).toEqual({kind: 'uploading', name: 'a.txt', folder: 'docs', progress: 0, done: 0, total: 2});

  s = workspaceFilesReducer(s, {type: 'UPLOAD_PROGRESS', progress: 65});
  expect(s.upload.kind === 'uploading' && s.upload.progress).toBe(65);

  s = workspaceFilesReducer(s, {type: 'UPLOAD_FINISH', message: 'Uploaded 2 files to ~/docs/.', error: false});
  expect(s.upload).toEqual({kind: 'idle', message: 'Uploaded 2 files to ~/docs/.', error: false});

  s = workspaceFilesReducer(s, {type: 'UPLOAD_DISMISS'});
  expect(s.upload).toEqual({kind: 'idle', message: '', error: false});
});

test('reducer prunes picked and anchor to visible rows when folders, expanded, or filter change', () => {
  let s = initialFilesState();
  s = workspaceFilesReducer(s, {type: 'FOLDER_LOADED', path: '', generation: 1, folder: homeFolder, listedAt: 100});
  s = workspaceFilesReducer(s, {type: 'FOLDER_LOADED', path: 'docs', generation: 1, folder: docsFolder});
  s = workspaceFilesReducer(s, {type: 'SET_EXPANDED', expanded: ['docs']});
  s = workspaceFilesReducer(s, {type: 'SET_SELECTION', picked: ['notes.txt', 'docs/spec.md'], anchor: 'docs/spec.md'});
  expect(s.picked).toEqual(['notes.txt', 'docs/spec.md']);
  expect(s.anchor).toBe('docs/spec.md');

  // Filtering hides notes.txt, so it is pruned immediately.
  const filtered = workspaceFilesReducer(s, {type: 'SET_FILTER', filter: 'spec'});
  expect(filtered.picked).toEqual(['docs/spec.md']);
  expect(filtered.anchor).toBe('docs/spec.md');

  // Collapsing docs hides docs/spec.md, so both picked and anchor are pruned.
  const collapsed = workspaceFilesReducer(s, {type: 'SET_EXPANDED', expanded: []});
  expect(collapsed.picked).toEqual(['notes.txt']);
  expect(collapsed.anchor).toBeNull();
});
