/* Runtime session context connecting the pure desktop state machine to I/O handles.
 * Imports only ./types and ./machine so the module graph stays a strict DAG. */
import type {DesktopEvent, DesktopMachineState} from './machine';
import type {
  DesktopAuthorization,
  DesktopClipboardHandle,
  DesktopControlsState,
  DesktopPage,
  DesktopPhase,
} from './types';

export type DesktopSessionContext = {
  page: DesktopPage;
  machine: DesktopMachineState;
  desktopState: DesktopControlsState;
  socket: WebSocket | null;
  channel: MessagePort | null;
  pending: number;
  watchTimer: ReturnType<typeof setTimeout> | null;
  statusTimer: ReturnType<typeof setTimeout> | null;
  expiryTimer: ReturnType<typeof setTimeout> | null;
  pageHiding: boolean;
  watchParked: boolean;
  clipboard: DesktopClipboardHandle;
  authorize: () => Promise<DesktopAuthorization>;
  dispatch: (event: DesktopEvent) => void;
  announce: (message: string, phase?: DesktopPhase) => void;
  failure: (message: string) => void;
  note: (message: string) => void;
  clearFailure: () => void;
  stop: (notify?: boolean, reason?: string, bestEffort?: boolean) => Promise<void>;
  openDesktop: (afterBot?: boolean) => Promise<void>;
};
