import {type SpeechStreamSession} from '../speech-stream';
import {type WorkerHandle} from '../vad-worker-client';

import {type WakeStripMode} from '../wake-match';

export const SAMPLE_RATE = 16000;
export const SPEECH_PROB = 0.35;
export const FALLBACK_RMS = 0.025;
export const CAPTURE_SPEECH_PROB = 0.45;
export const FALLBACK_CAPTURE_RMS = 0.025;
export const MIN_SPEECH_FRAMES = 3; // ~96 ms of speech before arming wake check
export const PAUSE_CHECK_MS = 250; // pause after wake phrase to trigger local decode
export const CONTINUOUS_CHECK_MS = 650; // mid-utterance check for single-breath "Hey Dezk, ..."
export const MAX_STANDBY_STREAM_FRAMES = 160; // ~5.1 s rolling standby PCM mirror for post-wake & single-breath streaming
export const MAX_SINGLE_BREATH_REPLAY_FRAMES = 120; // leave headroom inside speech-stream's pre-handshake buffer
export const COMMAND_WAIT_MS = 5000; // wait for a follow-up command after wake-only phrase
export const WAKE_GREETING_DELAY_MS = 1500; // pause after bare wake word before prompting the member
export const MIN_COMMAND_SPEECH_FRAMES = 3; // ~96 ms of speech required to confirm a post-wake command
export const WAKE_INIT_TIMEOUT_MS = 125000;
export const WAKE_STALL_TIMEOUT_MS = 45000;
export const WAKE_MAX_INIT_MS = 300000;
export const WAKE_CHECK_TIMEOUT_MS = 8000;
export const OWW_POST_WAKE_PRE_FRAMES = 5; // ~160 ms margin before wake-spot seq so rapid single-breath words are kept
export const ENROLL_MIN_SPEECH_FRAMES = 7; // ~224 ms minimum spoken phrase
export const ENROLL_PAUSE_MS = 450; // pause after each enrollment utterance before extracting template
export const ENROLL_MAX_BURST_MS = 3500;
export const ENROLL_TIMEOUT_MS = 60000;

export type WakeEngineKind = 'hey_dezk' | 'custom' | 'asr';
export type WakeLoadStage = '' | 'mic' | 'models';
export type WakeAudioState = 'quiet' | 'noise' | 'speech';
export type WakeMicSettings = {
  noiseSuppression?: boolean;
  echoCancellation?: boolean;
  autoGainControl?: boolean;
};
export type {WakeStripMode};

export type WakeDiagnostics = {
  audioState: string;
  micSettings?: WakeMicSettings | null;
  ready: boolean;
  neural: boolean | null;
  engine: WakeEngineKind;
  lastScore: number;
  frames: number;
  maxRms: number;
  maxProb: number;
  checks: number;
  lastHeard: string;
  lastError: string;
};

export type WakeSession = {
  /** Whether the wake phrase already triggered and we are capturing the user's command. */
  isCapturing(): boolean;
  /** Manually finish an active command capture and deliver the WAV clip. */
  finishCapture(): void;
  /** Live local diagnostics for /voice status (no network calls). */
  diagnostics(): WakeDiagnostics;
  /** Immediately abort standby or capture, stop every microphone track, and optionally terminate the worker. */
  cancel(terminate?: boolean): void;
};

export type WakeOptions = {
  maxSeconds: number;
  /** Called once Moonshine wake-word assets have loaded (ok=false means unavailable). */
  onReady?: (ok: boolean) => void;
  /** Called with loading stage and percentage (0..99) while audio capture or wake models initialize. */
  onLoadProgress?: (stage: WakeLoadStage, percent: number | null) => void;
  /** Called when the AudioContext enters or leaves the suspended state. */
  onAudioState?: (suspended: boolean) => void;
  /** Called with live RMS and speech/noise classification during standby or capture. */
  onLevel?: (rms: number, state: WakeAudioState) => void;
  /** Called the instant the wake phrase confirms: play wake cue, cut read-aloud, switch UI to Listening. */
  onWake: () => void;
  /** Called periodically while capturing the post-wake command. */
  onTick?: (seconds: number) => void;
  /** Called with a local or live-streaming preview transcript while capturing the command. */
  onPreview?: (text: string, live?: boolean) => void;
  /** Called once the post-wake command finishes with the encoded 16 kHz mono WAV clip. */
  onClip: (blob: Blob, seconds: number, stripMode: WakeStripMode) => void;
  /** Called directly when real-time streaming STT produces the final transcript without a WAV upload. */
  onTranscript?: (text: string, stripMode: WakeStripMode) => void;
  /** Called when the member spoke only the wake phrase and paused with no command; returns true if handled via voice-mode prompt. */
  onWakeOnly?: () => boolean;
  /** Called when the member spoke only the wake phrase and paused with no command; session returns to standby. */
  onCommandTimeout?: () => void;
  /** Called if standby could not start or the microphone was revoked. */
  onEnded: (reason?: string) => void;
};

export type WakeEnrollOptions = {
  /** Called once the local embedding model and mic are listening for sample 1. */
  onReady?: () => void;
  /** Called after each accepted voice sample (count = 1..total). */
  onSample?: (count: number, total: number) => void;
  /** Called if a spoken sample was too short/quiet and needs to be repeated. */
  onRetry?: (reason: string) => void;
  /** Called once all required samples are saved locally in the browser. */
  onDone: (phrase: string, count: number) => void;
  /** Called if enrollment fails or is aborted. */
  onEnded: (reason?: string) => void;
};

export type WakeEnrollSession = {
  cancel(): void;
};

export type StandbyFrame = {seq: number; samples: Float32Array};
export type PostCheckSpeechMark = {seq?: number; at: number};

export type WakeMonitorState = {
  readonly sessionId: number;
  closed: boolean;
  wakeReady: boolean;
  capturing: boolean;
  finishing: boolean;
  singleBreath: boolean;
  stripMode: WakeStripMode;
  commandHeard: boolean;
  commandSpeechFrames: number;
  wakeGreetingFired: boolean;
  tickTimer: number;
  wakeInitTimer: number;
  wakeCheckTimer: number;
  activeWorker: WorkerHandle | null;
  diagNeural: boolean | null;
  diagEngine: WakeEngineKind;
  diagLastScore: number;
  diagFrames: number;
  diagMaxRms: number;
  diagMaxProb: number;
  diagChecks: number;
  diagLastHeard: string;
  diagLastError: string;
  owwReady: boolean;
  heyDezkReady: boolean;
  asrReady: boolean;
  asrFallbackRequested: boolean;
  configuredPhrase: string;
  configuredEngine: WakeEngineKind | null;
  configuredTemplateCount: number;
  speechFrames: number;
  speechStartedAt: number;
  lastSpeechAt: number;
  lastContinuousCheckAt: number;
  checking: boolean;
  checkWasPause: boolean;
  checkedPhrase: string;
  postCheckSpeech: PostCheckSpeechMark[];
  sentFrameSeq: number;
  standbyFrames: StandbyFrame[];
  nextRequestId: number;
  pendingRequestId: number;
  captureStartedAt: number;
  captureLastSpeechAt: number;
  previewInFlight: boolean;
  previewForPause: boolean;
  previewPauseCheckedAt: number;
  previewRequestSpeechAt: number;
  lastPreviewAt: number;
  previewSeq: number;
  pendingPreviewId: number;
  speechStream: SpeechStreamSession | null;
  streamHasText: boolean;
};

export type WakeMonitorContext = {
  state: WakeMonitorState;
  options: WakeOptions;
  armWakeLoad(workerHandle: WorkerHandle, timeoutReason: string, resetProgress?: boolean): void;
  syncWakeConfig(force?: boolean): boolean;
  requestWakeCheck(wasPause: boolean): void;
  requestCapturePreview(forPause: boolean, now: number): void;
  resetStandby(): void;
  returnToStandby(): void;
  finishCapture(): void;
  endWithReason(reason?: string, terminate?: boolean): void;
};
