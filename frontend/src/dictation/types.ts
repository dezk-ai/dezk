/* Shared UI state, ref container, and callback types for the dictation composer controller. */
import type {Dispatch, MutableRefObject, SetStateAction} from 'react';
import type {SpeechStreamSession} from '../speech-stream';
import type {WorkerHandle} from '../vad-worker-client';
import type {BargeSession} from '../voice-barge';
import type {WakeSession, WakeStripMode} from '../voice-wake';

export type DictationUiState =
  | {phase: 'idle'}
  | {phase: 'recording'; seconds: number; preview?: string; live?: boolean}
  | {phase: 'sending'}
  | {phase: 'notice'; text: string; error: boolean}
  | {phase: 'pending'; text: string; seconds: number};

export type MeterHandle = {context: AudioContext; poll: number; cleanup?: () => void};

export type MicLatestCallbacks = {
  onSend: () => void;
  disabled: boolean;
  turnRunning: boolean;
  onInterrupt?: () => void;
  onWarmup?: () => void;
};

export type MicRefs = {
  recorder: MutableRefObject<MediaRecorder | null>;
  started: MutableRefObject<number>;
  timer: MutableRefObject<number>;
  held: MutableRefObject<boolean>;
  armed: MutableRefObject<boolean>;
  skipInitialArm: MutableRefObject<boolean>;
  meter: MutableRefObject<MeterHandle | null>;
  barge: MutableRefObject<BargeSession | null>;
  wake: MutableRefObject<WakeSession | null>;
  listening: MutableRefObject<boolean>;
  drop: MutableRefObject<boolean>;
  shown: MutableRefObject<number>;
  origin: MutableRefObject<number>;
  press: MutableRefObject<number>;
  waiting: MutableRefObject<number>;
  box: MutableRefObject<string>;
  latest: MutableRefObject<MicLatestCallbacks>;
};

export type RecordingActions = {
  setState: Dispatch<SetStateAction<DictationUiState>>;
  cancelBarge: () => void;
  cancelWake: (terminate?: boolean) => void;
  stopWaiting: () => void;
  closeMeter: () => void;
  stop: () => void;
  deliverTranscript: (raw: string, auto: boolean, stripWake?: boolean | WakeStripMode, fromWake?: boolean, fromBarge?: boolean) => void;
  submitClip: (blob: Blob, seconds: number, auto: boolean, stripWake?: boolean | WakeStripMode, fromWake?: boolean, fromBarge?: boolean) => void;
};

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
