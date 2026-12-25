/* Pure state machine, reducer, and selectors for workspace Files.
 * Imports only ./types so the module graph stays a strict DAG. */
import {
  idle, manageIdle, treeRows,
  type Asking, type DownloadStatus, type Editing, type Folder, type Manage, type Menu, type Node, type Sort, type Status,
  type Tab, type TrashEntry, type TrashView,
} from './types';

export type SessionState =
  | {kind: 'uninitialized'}
  | {kind: 'authorizing'; csrf: string; status: Status | null; waitingSignIn: boolean; error: string}
  | {kind: 'ready'; csrf: string; status: Status | null}
  | {kind: 'computer-asleep'; csrf: string; status: Status}
  | {kind: 'starting'; csrf: string; status: Status}
  | {kind: 'sign-in-required'; csrf: string; status: Status | null}
  | {kind: 'host-down'; csrf: string; status: Status | null; error: string};

export type OverlayState =
  | {kind: 'none'}
  | {kind: 'menu'; menu: Menu}
  | {kind: 'editing'; editing: Editing}
  | {kind: 'moving'; view: string; paths: string[]}
  | {kind: 'asking'; asking: Asking}
  | {kind: 'trash'; trash: TrashView};

export type UploadState =
  | {kind: 'idle'; message: string; error: boolean}
  | {kind: 'uploading'; name: string; folder: string; progress: number; done: number; total: number};

export type FilesStoreState = {
  session: SessionState;
  overlay: OverlayState;
  upload: UploadState;
  manage: Manage;
  picked: string[];
  anchor: string | null;
  generation: number | null;
  listedAt: number | null;
  folders: Record<string, Node>;
  expanded: string[];
  selected: string | null;
  filter: string;
  sort: Sort;
  tabs: Tab[];
  active: string | null;
  error: string;
  download: DownloadStatus;
  notice: string;
  errorRetry: boolean;
};

export const initialSession = (): SessionState => ({kind: 'uninitialized'});
export const initialOverlay = (): OverlayState => ({kind: 'none'});
export const initialUpload = (): UploadState => ({kind: 'idle', message: '', error: false});

export const initialFilesState = (): FilesStoreState => ({
  session: initialSession(),
  overlay: initialOverlay(),
  upload: initialUpload(),
  manage: manageIdle(),
  picked: [],
  anchor: null,
  generation: null,
  listedAt: null,
  folders: {},
  expanded: [],
  selected: null,
  filter: '',
  sort: 'name-asc',
  tabs: [],
  active: null,
  error: '',
  download: idle,
  notice: '',
  errorRetry: false,
});

// Pure selectors
export const sessionCsrf = (s: FilesStoreState): string =>
  s.session.kind === 'uninitialized' ? '' : s.session.csrf;

export const isAuthorizing = (s: FilesStoreState): boolean =>
  s.session.kind === 'authorizing';

export const isWaitingSignIn = (s: FilesStoreState): boolean =>
  s.session.kind === 'authorizing' && s.session.waitingSignIn;

export const isSignInRequired = (s: FilesStoreState): boolean =>
  s.session.kind === 'sign-in-required';

export const sessionStatus = (s: FilesStoreState): Status | null =>
  s.session.kind === 'uninitialized' ? null : s.session.status;

export const sessionError = (s: FilesStoreState): string =>
  (s.session.kind === 'authorizing' || s.session.kind === 'host-down') && s.session.error
    ? s.session.error
    : s.error;

export const isTreeEditing = (s: FilesStoreState): boolean =>
  s.manage.busy || s.overlay.kind !== 'none';

export const overlayMenu = (s: FilesStoreState): Menu | null =>
  s.overlay.kind === 'menu' ? s.overlay.menu : null;

export const overlayEditing = (s: FilesStoreState): Editing | null =>
  s.overlay.kind === 'editing' ? s.overlay.editing : null;

export const overlayMoving = (s: FilesStoreState): {view: string; paths: string[]} | null =>
  s.overlay.kind === 'moving' ? {view: s.overlay.view, paths: s.overlay.paths} : null;

export const overlayAsking = (s: FilesStoreState): Asking | null =>
  s.overlay.kind === 'asking' ? s.overlay.asking : null;

export const overlayTrash = (s: FilesStoreState): TrashView | null =>
  s.overlay.kind === 'trash' ? s.overlay.trash : null;

function statusToSession(status: Status, current: SessionState): SessionState {
  if (current.kind === 'authorizing' || current.kind === 'sign-in-required') {
    return {...current, status};
  }
  const csrf = current.kind === 'uninitialized' ? '' : current.csrf;
  if (status.state === 'awake') return {kind: 'ready', csrf, status};
  if (status.state === 'asleep') return {kind: 'computer-asleep', csrf, status};
  if (status.state === 'starting') return {kind: 'starting', csrf, status};
  return {
    kind: 'host-down',
    csrf,
    status,
    error: current.kind === 'host-down' ? current.error : '',
  };
}

function pruneSelection(state: FilesStoreState): FilesStoreState {
  if (!state.picked.length && !state.anchor) return state;
  const visible = new Set(
    treeRows(state.folders, state.expanded, state.filter, state.sort)
      .flatMap(row => row.type === 'item' ? [row.path] : []),
  );
  const picked = state.picked.filter(path => visible.has(path));
  const anchor = state.anchor && visible.has(state.anchor) ? state.anchor : null;
  if (picked.length === state.picked.length && anchor === state.anchor) return state;
  return {...state, picked, anchor};
}

const sameValues = (a: FilesStoreState, b: FilesStoreState) =>
  (Object.keys(b) as (keyof FilesStoreState)[]).every(key => Object.is(a[key], b[key]));

export type FilesAction =
  | {type: 'SESSION_RESET'}
  | {type: 'SESSION_AUTHORIZING_START'; error?: string}
  | {type: 'SESSION_WAITING_SIGN_IN'}
  | {type: 'SESSION_HOST_DOWN'; error: string}
  | {type: 'SESSION_CSRF_SET'; csrf: string}
  | {type: 'SESSION_AUTH_SUCCEEDED'}
  | {type: 'SESSION_AUTH_FAILED'; signIn: boolean; status: Status | null; error: string}
  | {type: 'SESSION_STATUS_RECEIVED'; status: Status}
  | {type: 'RESET'; error?: string}
  | {type: 'RESET_FOR_REFRESH'; tabs: Tab[]}
  | {type: 'CLEAR_GENERATION'; notice: string}
  | {type: 'SET_ERROR'; error: string; errorRetry?: boolean; notice?: string}
  | {type: 'SET_NOTICE'; notice: string; errorRetry?: boolean}
  | {type: 'SET_FOLDER'; path: string; node: Node}
  | {type: 'FOLDER_LOADED'; path: string; generation: number; folder: Folder; listedAt?: number}
  | {type: 'PUBLISH_FOLDER'; path: string; folder: Folder | null; error: string; folders: Record<string, Node>;
      tabs: Tab[]; active: string | null; expanded: string[]; selected: string | null; picked: string[]; listedAt?: number}
  | {type: 'SET_EXPANDED'; expanded: string[]; selected?: string | null}
  | {type: 'SET_SELECTED'; selected: string | null}
  | {type: 'SET_FILTER'; filter: string}
  | {type: 'SET_SORT'; sort: Sort}
  | {type: 'SET_SELECTION'; picked: string[]; anchor: string | null; selected?: string | null; manage?: Manage}
  | {type: 'CLEAR_SELECTION'}
  | {type: 'FORGET_PATH'; folders: Record<string, Node>; expanded: string[]; picked: string[]; selected: string | null}
  | {type: 'SET_TABS'; tabs: Tab[]; active?: string | null; selected?: string | null}
  | {type: 'PATCH_TAB'; path: string; values: Partial<Tab>}
  | {type: 'SET_DOWNLOAD'; download: DownloadStatus}
  | {type: 'UPLOAD_START'; name: string; folder: string; done: number; total: number}
  | {type: 'UPLOAD_PROGRESS'; progress: number}
  | {type: 'UPLOAD_FINISH'; message: string; error: boolean}
  | {type: 'UPLOAD_DISMISS'}
  | {type: 'MANAGE_SET'; manage: Manage; closeMenu?: boolean}
  | {type: 'MANAGE_DISMISS'}
  | {type: 'OVERLAY_CLOSE'}
  | {type: 'MENU_OPEN'; menu: Menu; picked?: string[]; selected?: string | null}
  | {type: 'EDIT_OPEN'; editing: Editing; selected?: string | null}
  | {type: 'MOVE_OPEN'; view: string; paths: string[]}
  | {type: 'ASK_OPEN'; asking: Asking}
  | {type: 'TRASH_OPEN'; view: string}
  | {type: 'TRASH_CLOSE'}
  | {type: 'TRASH_PATCH'; patch: Partial<TrashView>}
  | {type: 'TRASH_INVALIDATE'}
  | {type: 'TRASH_FILTER_ENTRY'; id: string; confirm: TrashView['confirm']}
  | {type: 'TRASH_SET_ENTRIES'; entries: TrashEntry[]; confirm: TrashView['confirm']};

export function workspaceFilesReducer(state: FilesStoreState, action: FilesAction): FilesStoreState {
  let next: FilesStoreState;
  switch (action.type) {
    case 'SESSION_RESET':
      return initialFilesState();
    case 'SESSION_AUTHORIZING_START': {
      const csrf = sessionCsrf(state);
      const status = sessionStatus(state);
      const error = action.error ?? '';
      next = {
        ...state,
        session: {kind: 'authorizing', csrf, status, waitingSignIn: false, error},
        error: '',
      };
      break;
    }
    case 'SESSION_WAITING_SIGN_IN':
      if (state.session.kind !== 'authorizing' || state.session.waitingSignIn) return state;
      next = {...state, session: {...state.session, waitingSignIn: true}};
      break;
    case 'SESSION_HOST_DOWN':
      if (state.session.kind === 'authorizing') {
        next = {...state, session: {...state.session, error: action.error}};
      } else {
        next = {
          ...state,
          session: {kind: 'host-down', csrf: sessionCsrf(state), status: sessionStatus(state), error: action.error},
        };
      }
      break;
    case 'SESSION_CSRF_SET': {
      const status = sessionStatus(state);
      if (state.session.kind === 'authorizing') {
        next = {...state, session: {...state.session, csrf: action.csrf}};
      } else if (state.session.kind === 'uninitialized') {
        next = {...state, session: {kind: 'ready', csrf: action.csrf, status: null}};
      } else {
        next = {...state, session: {...state.session, csrf: action.csrf, status} as SessionState};
      }
      break;
    }
    case 'SESSION_AUTH_SUCCEEDED': {
      const csrf = sessionCsrf(state);
      const status = sessionStatus(state);
      const session: SessionState = status?.state === 'asleep'
        ? {kind: 'computer-asleep', csrf, status}
        : status?.state === 'starting'
          ? {kind: 'starting', csrf, status}
          : status?.state === 'unavailable'
            ? {kind: 'host-down', csrf, status, error: ''}
            : {kind: 'ready', csrf, status};
      next = {...state, session, error: ''};
      break;
    }
    case 'SESSION_AUTH_FAILED': {
      const csrf = sessionCsrf(state);
      const status = action.status;
      const session: SessionState = action.signIn
        ? {kind: 'sign-in-required', csrf, status}
        : {kind: 'host-down', csrf, status, error: action.error};
      next = {...state, session, error: ''};
      break;
    }
    case 'SESSION_STATUS_RECEIVED': {
      const session = statusToSession(action.status, state.session);
      if (state.session.kind === session.kind
          && Object.is(sessionStatus(state), action.status)
          && (state.session.kind !== 'host-down' || (session.kind === 'host-down' && state.session.error === session.error))) {
        return state;
      }
      next = {...state, session};
      break;
    }
    case 'RESET':
      next = {
        ...state,
        generation: null,
        listedAt: null,
        folders: {},
        expanded: [],
        selected: null,
        filter: '',
        sort: 'name-asc',
        tabs: [],
        active: null,
        error: action.error ?? '',
        download: idle,
        upload: initialUpload(),
        notice: '',
        errorRetry: false,
        manage: manageIdle(),
        overlay: initialOverlay(),
        picked: [],
        anchor: null,
      };
      break;
    case 'RESET_FOR_REFRESH':
      next = {
        ...state,
        generation: null,
        listedAt: null,
        folders: {},
        error: '',
        tabs: action.tabs,
        download: idle,
        upload: initialUpload(),
        manage: manageIdle(),
        overlay: initialOverlay(),
        picked: [],
        anchor: null,
      };
      break;
    case 'CLEAR_GENERATION':
      next = {
        ...state,
        generation: null,
        listedAt: null,
        folders: {},
        selected: null,
        filter: '',
        sort: 'name-asc',
        tabs: [],
        active: null,
        error: '',
        download: idle,
        upload: initialUpload(),
        notice: action.notice,
        errorRetry: false,
        manage: manageIdle(),
        overlay: initialOverlay(),
        picked: [],
        anchor: null,
      };
      break;
    case 'SET_ERROR':
      next = {
        ...state,
        error: action.error,
        ...(action.errorRetry !== undefined ? {errorRetry: action.errorRetry} : {}),
        ...(action.notice !== undefined ? {notice: action.notice} : {}),
      };
      break;
    case 'SET_NOTICE':
      next = {
        ...state,
        notice: action.notice,
        ...(action.errorRetry !== undefined ? {errorRetry: action.errorRetry} : {}),
      };
      break;
    case 'SET_FOLDER':
      next = {...state, folders: {...state.folders, [action.path]: action.node}};
      break;
    case 'FOLDER_LOADED':
      next = {
        ...state,
        generation: action.generation,
        ...(action.listedAt !== undefined ? {listedAt: action.listedAt, notice: '', errorRetry: false} : {}),
        folders: {
          ...state.folders,
          [action.path]: {loading: false, error: '', folder: action.folder},
        },
      };
      break;
    case 'PUBLISH_FOLDER':
      next = {
        ...state,
        picked: action.picked,
        folders: {...action.folders, [action.path]: {folder: action.folder, loading: false, error: action.error}},
        tabs: action.tabs,
        active: action.active,
        expanded: action.expanded,
        selected: action.selected,
        ...(action.listedAt !== undefined ? {listedAt: action.listedAt} : {}),
      };
      break;
    case 'SET_EXPANDED':
      next = {
        ...state,
        expanded: action.expanded,
        ...(action.selected !== undefined ? {selected: action.selected} : {}),
      };
      break;
    case 'SET_SELECTED':
      if (state.selected === action.selected) return state;
      next = {...state, selected: action.selected};
      break;
    case 'SET_FILTER':
      if (state.filter === action.filter) return state;
      next = {...state, filter: action.filter};
      break;
    case 'SET_SORT':
      if (state.sort === action.sort) return state;
      next = {...state, sort: action.sort};
      break;
    case 'SET_SELECTION':
      next = {
        ...state,
        picked: action.picked,
        anchor: action.anchor,
        ...(action.selected !== undefined ? {selected: action.selected} : {}),
        ...(action.manage !== undefined ? {manage: action.manage} : {}),
      };
      break;
    case 'CLEAR_SELECTION':
      if (!state.picked.length && state.anchor === null) return state;
      next = {...state, picked: [], anchor: null};
      break;
    case 'FORGET_PATH':
      next = {
        ...state,
        folders: action.folders,
        expanded: action.expanded,
        picked: action.picked,
        selected: action.selected,
      };
      break;
    case 'SET_TABS':
      next = {
        ...state,
        tabs: action.tabs,
        ...(action.active !== undefined ? {active: action.active} : {}),
        ...(action.selected !== undefined ? {selected: action.selected} : {}),
      };
      break;
    case 'PATCH_TAB':
      next = {
        ...state,
        tabs: state.tabs.map(tab => tab.path === action.path ? {...tab, ...action.values} : tab),
      };
      break;
    case 'SET_DOWNLOAD':
      next = {...state, download: action.download};
      break;
    case 'UPLOAD_START':
      next = {
        ...state,
        upload: {kind: 'uploading', name: action.name, folder: action.folder, progress: 0, done: action.done, total: action.total},
      };
      break;
    case 'UPLOAD_PROGRESS':
      if (state.upload.kind !== 'uploading' || state.upload.progress === action.progress) return state;
      next = {...state, upload: {...state.upload, progress: action.progress}};
      break;
    case 'UPLOAD_FINISH':
      next = {...state, upload: {kind: 'idle', message: action.message, error: action.error}};
      break;
    case 'UPLOAD_DISMISS':
      if (state.upload.kind !== 'idle' || (!state.upload.message && !state.upload.error)) return state;
      next = {...state, upload: initialUpload()};
      break;
    case 'MANAGE_SET':
      next = {
        ...state,
        manage: action.manage,
        ...(action.closeMenu && state.overlay.kind === 'menu' ? {overlay: initialOverlay()} : {}),
      };
      break;
    case 'MANAGE_DISMISS':
      next = {...state, manage: manageIdle()};
      break;
    case 'OVERLAY_CLOSE':
      if (state.overlay.kind === 'none') return state;
      next = {...state, overlay: initialOverlay()};
      break;
    case 'MENU_OPEN':
      next = {
        ...state,
        overlay: {kind: 'menu', menu: action.menu},
        ...(action.picked !== undefined ? {picked: action.picked} : {}),
        ...(action.selected !== undefined ? {selected: action.selected} : {}),
      };
      break;
    case 'EDIT_OPEN':
      next = {
        ...state,
        overlay: {kind: 'editing', editing: action.editing},
        ...(action.selected !== undefined ? {selected: action.selected} : {}),
      };
      break;
    case 'MOVE_OPEN':
      next = {...state, overlay: {kind: 'moving', view: action.view, paths: action.paths}};
      break;
    case 'ASK_OPEN':
      next = {...state, overlay: {kind: 'asking', asking: action.asking}};
      break;
    case 'TRASH_OPEN':
      next = {
        ...state,
        overlay: {
          kind: 'trash',
          trash: {view: action.view, loading: false, loaded: false, entries: [], more: false, error: '', confirm: null},
        },
      };
      break;
    case 'TRASH_CLOSE':
      if (state.overlay.kind !== 'trash') return state;
      next = {...state, overlay: initialOverlay()};
      break;
    case 'TRASH_PATCH':
      if (state.overlay.kind !== 'trash') return state;
      next = {...state, overlay: {kind: 'trash', trash: {...state.overlay.trash, ...action.patch}}};
      break;
    case 'TRASH_INVALIDATE':
      if (state.overlay.kind !== 'trash' || !state.overlay.trash.loaded) return state;
      next = {...state, overlay: {kind: 'trash', trash: {...state.overlay.trash, loaded: false}}};
      break;
    case 'TRASH_FILTER_ENTRY':
      if (state.overlay.kind !== 'trash') return state;
      next = {
        ...state,
        overlay: {
          kind: 'trash',
          trash: {
            ...state.overlay.trash,
            confirm: action.confirm,
            entries: state.overlay.trash.entries.filter(entry => entry.id !== action.id),
          },
        },
      };
      break;
    case 'TRASH_SET_ENTRIES':
      if (state.overlay.kind !== 'trash') return state;
      next = {
        ...state,
        overlay: {
          kind: 'trash',
          trash: {...state.overlay.trash, entries: action.entries, confirm: action.confirm},
        },
      };
      break;
  }
  if (sameValues(state, next)) return state;
  if (next.folders !== state.folders || next.expanded !== state.expanded || next.filter !== state.filter) {
    next = pruneSelection(next);
  }
  return next;
}
