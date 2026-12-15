/* Shared window/worker runtime hooks used across frontend islands and Playwright tests.
 * Each hook is an internal browser wiring seam; the server authorizes every request. */
import type {FileSource} from './file-preview';
import type {PageReader} from './page-reader';

export type WindowSubscribe = (
  key: string,
  subscription: object,
  onData: (value: unknown) => void,
  signal: AbortSignal,
) => Promise<void>;

export type ActivityStream = (
  onData: (value: unknown) => void,
  signal: AbortSignal,
) => Promise<void>;

export type AssistantRelay = (
  action: string,
  values: unknown,
) => Promise<Record<string, unknown>>;

export type FileRead = (
  values: FileSource,
  progress?: (received: number, total: number | null) => void,
) => Promise<{data: ArrayBuffer; type: string; name: string}>;

export type SpeechReadRequest =
  | {conversation: string; message: string; part: number; stream?: boolean; voice?: string}
  | {preview: true; voice?: string}
  | {greeting: true; voice?: string};

export type SpeechRead = (
  values: SpeechReadRequest,
  signal?: AbortSignal,
) => Promise<{audio: Blob; parts: number; final?: boolean}>;

export type SessionRecoveryHandle = {
  end: (event?: Event) => void;
  clear: () => void;
};

export type PlatformBotsSnapshot = {
  bots: {id: string; name: string; icon?: string | null; kind?: string}[];
  current: string | null;
  running?: string[];
};

export type PrismToken = {
  type: string;
  alias?: string | string[];
  content: string | PrismToken | (string | PrismToken)[];
};

export type PrismGlobal = {
  manual?: boolean;
  disableWorkerMessageHandler?: boolean;
  languages?: Record<string, unknown>;
  tokenize?: (text: string, grammar: unknown) => (string | PrismToken)[];
  hooks?: {run: (name: string, env: Record<string, unknown>) => void};
};

declare global {
  interface Window {
    platformWindowSubscribe?: WindowSubscribe;
    platformActivityStream?: ActivityStream;
    platformAssistantRelay?: AssistantRelay;
    platformFileRead?: FileRead;
    platformSpeechRead?: SpeechRead;
    platformPageRead?: PageReader;
    platformSessionRecovery?: SessionRecoveryHandle;
    __platformCsrfRetry?: boolean;
    __platformBots?: PlatformBotsSnapshot;
    Prism?: PrismGlobal;
  }
}
