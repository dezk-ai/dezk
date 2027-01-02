/* Canonical voice-mode & dictation state machine types, snapshot shape, and capture runtime interfaces. */
import type {SpeechStreamSession} from '../speech-stream';
import type {WorkerHandle} from '../vad-worker-client';
import type {WakeLoadStage, WakeStripMode} from '../voice-wake';
import type {MicProcessingSettings} from './mic-level';

export type VoiceModeKind = 'off' | 'standby' | 'handsfree' | 'enrolling';
export type CaptureSource = 'none' | 'ptt' | 'auto' | 'wake' | 'barge';

export type VoiceUiPhase =
  | {phase: 'idle'}
  | {phase: 'opening'; source: 'ptt' | 'auto'}
  | {phase: 'recording'; source: Exclude<CaptureSource, 'none'>; seconds: number; preview?: string; live?: boolean; heard: boolean}
  | {phase: 'sending'}
  | {phase: 'pending'; text: string; seconds: number}
  | {phase: 'notice'; text: string; error: boolean};

export type WakeLoadState = {
  loading: boolean;
  stage: WakeLoadStage;
  progress: number | null;
  suspended: boolean;
};

export type DictationEngine = 'off' | 'provider' | 'local';

export type VoiceSnapshot = {
  enabled: boolean;
  engine?: DictationEngine;
  wakeAllowed: boolean;
  mode: VoiceModeKind;
  returnToWake: boolean;
  ui: VoiceUiPhase;
  wake: WakeLoadState;
  enrollStatus: string;
  ended: string;
  lastError?: string;
};

export type VoiceHostContext = {
  draft: number;
  text?: string;
  draftRef?: {current: string};
  subscribeDraft?: (listener: () => void) => () => void;
  attached: unknown;
  disabled: boolean;
  turnRunning: boolean;
  voiceSpeaking: boolean;
  interrupt: boolean;
  sends: boolean;
  onText: (text: string, options?: {autoSend?: boolean}) => void;
  onSend: () => void;
  onInterrupt?: () => void;
  onWarmup?: () => void;
};

export type RecorderHandle = {media: MediaRecorder; discard: (resume?: boolean) => void};
export type MeterHandle = {context: AudioContext; poll: number; cleanup?: () => void};

export type CaptureSession = {
  heard: boolean;
  loud: number;
  speechStream: SpeechStreamSession | null;
  streamHasText: boolean;
  captureWorklet: AudioWorkletNode | null;
  captureGain: GainNode | null;
  previewWorker: WorkerHandle | null;
  streamPreRoll: Float32Array[];
  streamClosed: boolean;
  context: AudioContext | null;
};

export type RecordingRuntime = {
  isCurrentPress: (mine: number) => boolean;
  currentMedia: () => MediaRecorder | null;
  setRecorder: (next: RecorderHandle | null) => void;
  hasActiveMonitor: () => boolean;
  setMeter: (next: MeterHandle | null) => void;
  closeMeter: () => void;
  startedAt: () => number;
  setStartedAt: (ts: number) => void;
  setHeld: (held: boolean) => void;
  draftMatchesOrigin: () => boolean;
  isDropped: () => boolean;
  clearDrop: () => void;
  ambientFloor: () => number;
  setAmbientFloor: (floor: number) => void;
  setNoiseGateThreshold?: (threshold: number) => void;
  setLastClipFloor: (floor: number) => void;
  setMicProcessing?: (settings: MicProcessingSettings | null) => void;
  onWarmup: () => void;
  setUi: (updater: VoiceUiPhase | ((current: VoiceUiPhase) => VoiceUiPhase)) => void;
  rearm?: () => void;
  stop: (discard?: boolean, resume?: boolean) => void;
  deliverTranscript: (raw: string, auto: boolean, stripWake?: boolean | WakeStripMode, fromWake?: boolean, fromBarge?: boolean) => void;
  submitClip: (blob: Blob, seconds: number, auto: boolean, stripWake?: boolean | WakeStripMode, fromWake?: boolean, fromBarge?: boolean) => void;
};
