/* Shared types, constants, and API helper for the desktop session controller. */
import type {AgentOf} from '../agent-directory';
import {post as clientPost, type ClientError} from '../client';

export type DesktopPhase = 'off' | 'starting' | 'connecting' | 'ready' | 'watching' | 'releasing' | 'ended' | 'busy' | 'failed' | 'unavailable';

export type DesktopControlsState = {
  caption: string;
  status: string;
  note: string;
  error: string;
  phase: DesktopPhase;
  canOpen: boolean;
  canWatch: boolean;
  canHide: boolean;
  botAvailable: boolean;
  canTake: boolean;
  canUse: boolean;
  shortcuts: boolean;
};

export type Legacy = {
  connect?: HTMLButtonElement | null; status?: HTMLElement | null;
  error?: HTMLElement | null; note?: HTMLElement | null; shortcuts?: HTMLElement | null;
};

export type DesktopPage = {
  frame: HTMLIFrameElement;
  placeholder: HTMLElement;
  /** The React desktop controls' container; without it the legacy buttons are wired. */
  controlsRoot?: HTMLElement | null;
  legacy: Legacy;
  clipboard?: {controls: HTMLElement | null; copy: HTMLButtonElement | null; paste: HTMLButtonElement | null;
    terminal?: HTMLButtonElement | null; status?: HTMLElement | null};
  /** The legacy "watch the bot" control, when the page offers it. */
  watch?: HTMLElement | null;
  /** The Django CSRF token the desktop authorization call takes. */
  csrf: string;
  /** Whether the page's server state allows opening the desktop. */
  available: boolean;
  initialStatus: string;
  initialCaption: string;
  initialNote: string;
  /** Show the screen large, as the ready desktop does. */
  expandScreen: (on: boolean) => void;
  /** Caption text for the legacy controls. */
  caption?: (text: string) => void;
};

export type DesktopAuthorization = {csrf: string; eligibility_pending?: boolean};
export type DesktopStatus = {state: string; expires_in: number; renewable?: boolean; idle_in: number; session_in: number};
export type DesktopTicket = {expires_in: number};

export type DesktopControlsActions = {
  open: () => Promise<void> | void;
  cancel: () => Promise<void> | void;
  watch: () => void;
  hide: () => Promise<void> | void;
  take: () => Promise<void> | void;
  use: () => Promise<void> | void;
  release: () => Promise<void> | void;
  shortcut: (name: string) => void;
};

export type DesktopControlsHandle = {
  update: (changes: Partial<DesktopControlsState>) => void;
};

export type DesktopClipboardHandle = {
  notice: (message: string) => void;
  onGuestClipboard: (text: string) => void;
  show: () => void;
  reset: () => void;
};

export type DesktopSessionContext = {
  page: DesktopPage;
  desktopState: DesktopControlsState;
  socket: WebSocket | null;
  channel: MessagePort | null;
  closing: boolean;
  pending: number;
  boundCsrf: string | null;
  epoch: number;
  watching: boolean;
  watchCsrf: string | null;
  watchTimer: ReturnType<typeof setTimeout> | null;
  autoWatch: boolean;
  watchedGeneration: unknown;
  browserUsed: boolean;
  activeRun: string | null;
  watchedMode: string | null;
  taking: boolean;
  desktopOpening: boolean;
  ticketIssued: boolean;
  runAgent: AgentOf | null;
  runAgentFor: string | null;
  armedRun: string | null;
  armedUntil: number;
  sharedRun: string | null;
  statusTimer: ReturnType<typeof setTimeout> | null;
  expiryTimer: ReturnType<typeof setTimeout> | null;
  pageHiding: boolean;
  watchParked: boolean;
  watchState: string;
  clipboard: DesktopClipboardHandle;
  authorize: () => Promise<DesktopAuthorization>;
  updateControls: (changes: Partial<DesktopControlsState>) => void;
  announce: (message: string, phase?: DesktopControlsState['phase']) => void;
  failure: (message: string) => void;
  note: (message: string) => void;
  clearFailure: () => void;
  stop: (notify?: boolean, reason?: string, bestEffort?: boolean) => Promise<void>;
  openDesktop: (afterBot?: boolean) => Promise<void>;
};

export const LIMIT = 4 * 1024 * 1024;
export const IDLE_DELAYS = [15_000, 60_000, 120_000, 240_000];
export const REASONS: Record<string, string> = {
  'expired': 'Session expired',
  'idle': 'Session ended after inactivity',
  'session-limit': 'Session time limit reached',
  'revoked': 'Access revoked',
  'authority-unavailable': 'Access could not be renewed',
  'renewal-uncertain': 'Connection could not be renewed',
};

export async function desktopPost<T = Record<string, unknown>>(
  url: string, token: string, keepalive = false, body: unknown = {},
): Promise<T> {
  try { return await clientPost<T>(url, token, {body, keepalive, authorization: url === '/desktop/authorize'}); }
  catch (exc) {
    const error = exc as ClientError;
    error.message = error.status === 409 ? 'Your computer is still busy. Wait for the current desktop or agent turn to end, then try again.'
      : error.status === 401 ? 'Your sign-in has ended. Reload this page and sign in again.'
      : error.status === 403 ? 'Computer access was refused. Reload and sign in again, then try opening the desktop.'
      : error.status === 503 ? 'Your cloud computer could not be started or reached. Try again; if this continues, ask an administrator to check the computer.'
      : 'Desktop access is unavailable. Try again when your computer is ready.';
    throw error;
  }
}

export function createLegacyControls(
  page: DesktopPage,
  getState: () => DesktopControlsState,
  setState: (next: DesktopControlsState) => void,
  actions: DesktopControlsActions,
): DesktopControlsHandle {
  const {legacy} = page;
  legacy.connect?.addEventListener('click', () => { void actions.open(); });
  for (const button of legacy.shortcuts?.querySelectorAll('button') || []) {
    button.addEventListener('mousedown', event => event.preventDefault());
    button.addEventListener('click', () => actions.shortcut((button as HTMLElement).dataset.desktopShortcut!));
  }
  return {
    update(changes: Partial<DesktopControlsState>) {
      const next = {...getState(), ...changes};
      setState(next);
      page.caption?.(next.caption);
      if (legacy.status) legacy.status.textContent = next.status;
      if (legacy.note) { legacy.note.textContent = next.note; legacy.note.hidden = !next.note; }
      if (legacy.error) { legacy.error.textContent = next.error; legacy.error.hidden = !next.error; }
      if (legacy.connect) legacy.connect.disabled = !next.canOpen;
      if (legacy.shortcuts) legacy.shortcuts.hidden = !next.shortcuts;
    },
  };
}
