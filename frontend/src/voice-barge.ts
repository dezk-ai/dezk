/* Voice barge-in controller (ADR 0305): monitors the microphone during read-aloud with a lazy-loaded
 * local Silero VAD Web Worker + AudioWorklet, ducks playback on candidate speech, confirms after
 * sustained speech (~224 ms), stops read-aloud, and captures a 16 kHz mono WAV clip including a
 * 640 ms pre-roll ring buffer so the first syllable is never clipped. */

import {noiseFilterLevel, pauseSeconds, readingStartedAt, type NoiseFilterLevel} from './read-aloud';
import {EARLY_PAUSE_MS, PREVIEW_INTERVAL_MS, looksCompleteUtterance} from './speech-endpoint';
import {type SpeechStreamSession, startSpeechStream, streamingDictationEnabled} from './speech-stream';
import {
  type WorkerHandle, type WorkerOut, attachAudioResume, ensureVadWorker, nextVadSessionId, vadWorkletUrl,
} from './vad-worker-client';
import {setReadingDucked} from './voice-aec';

export {
  type WorkerHandle, type WorkerOut, attachAudioResume, bargeInSupported, ensureVadWorker,
  ensureWakeModelLoaded, isWakeModelLoaded, nextVadSessionId, terminateVadWorker, vadDirUrl, vadFileHashes, vadWorkletUrl,
} from './vad-worker-client';

const SAMPLE_RATE = 16000;
const GRACE_MS = 350;
const DUCK_PROB = 0.65;
const HOLD_PROB = 0.55;
const DROP_PROB = 0.40;
const CAPTURE_SPEECH_PROB = 0.45;
const NEURAL_CONFIRM_FRAMES = 7; // ~224 ms
const FALLBACK_CONFIRM_FRAMES = 9; // ~288 ms
const FALLBACK_RMS = 0.05;
const FALLBACK_CAPTURE_RMS = 0.03;

const BARGE_VAD_TUNING: Record<NoiseFilterLevel, {
  duckProb: number;
  holdProb: number;
  dropProb: number;
  captureSpeechProb: number;
  neuralConfirmFrames: number;
  fallbackConfirmFrames: number;
  fallbackRms: number;
  fallbackCaptureRms: number;
}> = {
  quiet: {
    duckProb: 0.55,
    holdProb: 0.45,
    dropProb: 0.32,
    captureSpeechProb: 0.35,
    neuralConfirmFrames: 6,
    fallbackConfirmFrames: 7,
    fallbackRms: 0.035,
    fallbackCaptureRms: 0.022,
  },
  normal: {
    duckProb: DUCK_PROB,
    holdProb: HOLD_PROB,
    dropProb: DROP_PROB,
    captureSpeechProb: CAPTURE_SPEECH_PROB,
    neuralConfirmFrames: NEURAL_CONFIRM_FRAMES,
    fallbackConfirmFrames: FALLBACK_CONFIRM_FRAMES,
    fallbackRms: FALLBACK_RMS,
    fallbackCaptureRms: FALLBACK_CAPTURE_RMS,
  },
  noisy: {
    duckProb: 0.78,
    holdProb: 0.68,
    dropProb: 0.50,
    captureSpeechProb: 0.58,
    neuralConfirmFrames: 9,
    fallbackConfirmFrames: 11,
    fallbackRms: 0.07,
    fallbackCaptureRms: 0.045,
  },
};

function bargeVadTuning(level: NoiseFilterLevel = noiseFilterLevel()) {
  return BARGE_VAD_TUNING[level];
}

export type BargeSession = {
  /** Whether the user has already interrupted and we are actively capturing their speech. */
  isCapturing(): boolean;
  /** Manually finish an active capture (e.g. user pressed Stop) and deliver the WAV clip. */
  finishCapture(): void;
  /** Immediately abort monitoring or capture and release the microphone. */
  cancel(): void;
};

export type BargeOptions = {
  maxSeconds: number;
  /** Called with live RMS and speech/noise classification during barge monitoring or capture. */
  onLevel?: (rms: number, state: 'quiet' | 'noise' | 'speech') => void;
  /** Called the instant barge-in confirms: stop read-aloud and switch UI to Listening. */
  onInterrupt: () => void;
  /** Called periodically while capturing with elapsed seconds. */
  onTick?: (seconds: number) => void;
  /** Called with a local or live-streaming preview transcript while capturing. */
  onPreview?: (text: string, live?: boolean) => void;
  /** Called once the interrupted utterance finishes with the encoded 16 kHz mono WAV clip. */
  onClip: (blob: Blob, seconds: number) => void;
  /** Called directly when real-time streaming STT produces the final transcript without a WAV upload. */
  onTranscript?: (text: string) => void;
  /** Called if monitoring could not start or ended without a clip (never an error if cancelled). */
  onEnded: () => void;
};

type BargeState = {
  readonly sessionId: number;
  readonly options: BargeOptions;
  closed: boolean;
  capturing: boolean;
  finishing: boolean;
  stream: MediaStream | null;
  context: AudioContext | null;
  sourceNode: MediaStreamAudioSourceNode | null;
  silentGain: GainNode | null;
  worklet: AudioWorkletNode | null;
  tickTimer: number;
  streak: number;
  ducked: boolean;
  captureStartedAt: number;
  lastSpeechAt: number;
  previewInFlight: boolean;
  previewForPause: boolean;
  previewPauseCheckedAt: number;
  previewRequestSpeechAt: number;
  lastPreviewAt: number;
  previewSeq: number;
  pendingPreviewId: number;
  activeWorker: WorkerHandle | null;
  speechStream: SpeechStreamSession | null;
  streamHasText: boolean;
  streamPreRoll: Float32Array[];
  detachResume: (() => void) | null;
};

function createBargeState(sessionId: number, options: BargeOptions): BargeState {
  return {
    sessionId,
    options,
    closed: false,
    capturing: false,
    finishing: false,
    stream: null,
    context: null,
    sourceNode: null,
    silentGain: null,
    worklet: null,
    tickTimer: 0,
    streak: 0,
    ducked: false,
    captureStartedAt: 0,
    lastSpeechAt: 0,
    previewInFlight: false,
    previewForPause: false,
    previewPauseCheckedAt: 0,
    previewRequestSpeechAt: 0,
    lastPreviewAt: 0,
    previewSeq: 0,
    pendingPreviewId: 0,
    activeWorker: null,
    speechStream: null,
    streamHasText: false,
    streamPreRoll: [],
    detachResume: null,
  };
}

function requestBargePreview(state: BargeState, forPause: boolean, now: number) {
  if (state.closed || !state.capturing || state.finishing || state.previewInFlight || !state.activeWorker?.wakeReady) return;
  state.previewInFlight = true;
  state.previewForPause = forPause;
  state.previewRequestSpeechAt = state.lastSpeechAt;
  state.lastPreviewAt = now;
  if (forPause) state.previewPauseCheckedAt = state.lastSpeechAt;
  state.pendingPreviewId = ++state.previewSeq;
  state.activeWorker.worker.postMessage({
    type: 'capture-preview', sessionId: state.sessionId, requestId: state.pendingPreviewId, forPause,
  });
}

function releaseBargeAudio(state: BargeState) {
  if (state.tickTimer) { clearInterval(state.tickTimer); state.tickTimer = 0; }
  if (state.detachResume) { state.detachResume(); state.detachResume = null; }
  if (state.worklet) {
    try { state.worklet.port.postMessage({type: 'stop'}); state.worklet.port.onmessage = null; state.worklet.disconnect(); } catch { /* ignore */ }
    state.worklet = null;
  }
  if (state.sourceNode) {
    try { state.sourceNode.disconnect(); } catch { /* ignore */ }
    state.sourceNode = null;
  }
  if (state.silentGain) {
    try { state.silentGain.disconnect(); } catch { /* ignore */ }
    state.silentGain = null;
  }
  if (state.stream) {
    state.stream.getTracks().forEach(track => track.stop());
    state.stream = null;
  }
  if (state.context) {
    void state.context.close().catch(() => undefined);
    state.context = null;
  }
  if (state.ducked) { state.ducked = false; setReadingDucked(false, true); }
}

function postCaptureStopOrEnd(state: BargeState) {
  if (state.activeWorker) {
    state.activeWorker.worker.postMessage({type: 'capture-stop', maxSamples: state.options.maxSeconds * SAMPLE_RATE});
  } else {
    state.closed = true;
    state.options.onEnded();
  }
}

function finishBargeCapture(state: BargeState) {
  if (state.closed || !state.capturing || state.finishing) return;
  state.finishing = true;
  releaseBargeAudio(state);
  const activeStream = state.speechStream;
  state.speechStream = null;
  if (activeStream && activeStream.isHealthy() && state.options.onTranscript) {
    void activeStream.commit().then(text => {
      if (state.closed) return;
      if (text && text.trim()) {
        state.closed = true;
        state.capturing = false;
        state.finishing = false;
        if (state.activeWorker) {
          state.activeWorker.onMessage = state.activeWorker.onFatal = null;
          state.activeWorker.worker.postMessage({type: 'capture-cancel'});
          state.activeWorker = null;
        }
        state.options.onTranscript?.(text.trim());
        return;
      }
      postCaptureStopOrEnd(state);
    });
    return;
  }
  activeStream?.close();
  postCaptureStopOrEnd(state);
}

function cancelBargeMonitor(state: BargeState) {
  if (state.closed) return;
  state.closed = true;
  state.capturing = false;
  state.finishing = false;
  state.speechStream?.close();
  state.speechStream = null;
  state.streamPreRoll = [];
  releaseBargeAudio(state);
  if (state.activeWorker) {
    state.activeWorker.onMessage = state.activeWorker.onFatal = null;
    state.activeWorker.worker.postMessage({type: 'capture-cancel'});
    state.activeWorker = null;
  }
}

// Monitoring ends without a clip: release everything, then tell the caller. A session already cancelled stays
// silent, and the call waits a microtask so it never runs before startBargeMonitor has returned the session.
function endBargeWithoutClip(state: BargeState) {
  if (state.closed) return;
  cancelBargeMonitor(state);
  queueMicrotask(() => state.options.onEnded());
}

function beginBargeCapture(state: BargeState, now: number) {
  state.capturing = true;
  state.ducked = false;
  setReadingDucked(false, true);
  state.captureStartedAt = now;
  state.lastSpeechAt = now;
  state.activeWorker?.worker.postMessage({type: 'capture-start'});
  if (streamingDictationEnabled() && state.options.onTranscript) {
    const session = startSpeechStream({
      onText: preview => {
        if (!state.closed && state.capturing && !state.finishing) {
          state.streamHasText = true;
          state.options.onPreview?.(preview, true);
        }
      },
      onSegmentComplete: fullText => {
        if (!state.closed && state.capturing && !state.finishing) {
          state.streamHasText = true;
          if (Date.now() - state.lastSpeechAt >= EARLY_PAUSE_MS && looksCompleteUtterance(fullText)) {
            finishBargeCapture(state);
          }
        }
      },
      onError: () => { state.streamHasText = false; },
    });
    if (session) {
      state.speechStream = session;
      for (const frame of state.streamPreRoll) session.sendAudio(frame);
    }
  }
  state.streamPreRoll = [];
  state.options.onInterrupt();
  state.tickTimer = window.setInterval(() => {
    if (state.closed || !state.capturing || state.finishing) return;
    const elapsed = Math.floor((Date.now() - state.captureStartedAt) / 1000);
    state.options.onTick?.(elapsed);
    if (Date.now() - state.captureStartedAt >= state.options.maxSeconds * 1000) finishBargeCapture(state);
  }, 250);
}

function handleStandbyProb(state: BargeState, msg: Extract<WorkerOut, {type: 'prob'}>, now: number) {
  // Ignore playback-start acoustic transients during the startup grace window.
  const startedAt = readingStartedAt();
  if (startedAt > 0 && now - startedAt < GRACE_MS) return;
  const t = bargeVadTuning();
  const isSpeech = msg.neural ? msg.p >= t.duckProb : msg.rms >= t.fallbackRms;
  const isHold = msg.neural ? msg.p >= t.holdProb : msg.rms >= t.fallbackRms;
  const isDrop = msg.neural ? msg.p < t.dropProb : msg.rms < t.fallbackCaptureRms;
  const needed = msg.neural ? t.neuralConfirmFrames : t.fallbackConfirmFrames;
  if (isSpeech || (state.streak > 0 && isHold)) {
    state.streak++;
    if (!state.ducked) { state.ducked = true; setReadingDucked(true); }
    if (state.streak >= needed) beginBargeCapture(state, now);
  } else if (isDrop && state.streak > 0) {
    state.streak = Math.max(0, state.streak - 1);
    if (state.streak === 0 && state.ducked) { state.ducked = false; setReadingDucked(false); }
  }
}

function handleCaptureProb(state: BargeState, msg: Extract<WorkerOut, {type: 'prob'}>, now: number) {
  const t = bargeVadTuning();
  const stillSpeaking = msg.neural ? msg.p >= t.captureSpeechProb : msg.rms >= t.fallbackCaptureRms;
  if (stillSpeaking) {
    state.lastSpeechAt = now;
    if (!(state.streamHasText && state.speechStream?.isHealthy())
        && now - state.lastPreviewAt >= PREVIEW_INTERVAL_MS && now - state.captureStartedAt >= 400) {
      requestBargePreview(state, false, now);
    }
  } else if (state.speechStream && state.speechStream.isHealthy() && state.streamHasText) {
    if (now - state.lastSpeechAt >= EARLY_PAUSE_MS && pauseSeconds() * 1000 > EARLY_PAUSE_MS
        && looksCompleteUtterance(state.speechStream.currentText())) {
      finishBargeCapture(state);
    }
  } else if (now - state.lastSpeechAt >= EARLY_PAUSE_MS && pauseSeconds() * 1000 > EARLY_PAUSE_MS
      && state.previewPauseCheckedAt !== state.lastSpeechAt) {
    requestBargePreview(state, true, now);
  }
  if (now - state.lastSpeechAt >= pauseSeconds() * 1000
      || now - state.captureStartedAt >= state.options.maxSeconds * 1000) {
    finishBargeCapture(state);
  }
}

function handleBargeWorkerMessage(state: BargeState, msg: WorkerOut) {
  if (state.closed) return;
  if (msg.type === 'wav') {
    if (msg.sessionId !== undefined && msg.sessionId !== state.sessionId) return;
    state.closed = true;
    state.capturing = false;
    state.finishing = false;
    if (state.activeWorker) { state.activeWorker.onMessage = state.activeWorker.onFatal = null; state.activeWorker = null; }
    const blob = new Blob([msg.buffer], {type: 'audio/wav'});
    state.options.onClip(blob, Math.min(state.options.maxSeconds, Math.max(0.1, msg.seconds)));
    return;
  }
  if (msg.type === 'capture-preview-result') {
    if (msg.sessionId !== undefined && msg.sessionId !== state.sessionId) return;
    if (msg.requestId !== undefined && msg.requestId !== state.pendingPreviewId) return;
    const wasPauseCheck = state.previewForPause;
    const speechAtRequest = state.previewRequestSpeechAt;
    state.previewInFlight = false;
    state.previewForPause = false;
    if (!state.capturing || state.finishing) return;
    const preview = (msg.text || '').trim();
    if (preview && !(state.streamHasText && state.speechStream?.isHealthy())) state.options.onPreview?.(preview);
    if (wasPauseCheck && !msg.resumed && state.lastSpeechAt === speechAtRequest
        && Date.now() - state.lastSpeechAt >= EARLY_PAUSE_MS && looksCompleteUtterance(preview)) {
      finishBargeCapture(state);
    }
    return;
  }
  if (msg.type !== 'prob') return;
  if (msg.sessionId !== undefined && msg.sessionId !== state.sessionId) return;
  const t = bargeVadTuning();
  const isSpeech = state.capturing
    ? (msg.neural ? msg.p >= t.captureSpeechProb : msg.rms >= t.fallbackCaptureRms)
    : (msg.neural ? msg.p >= t.duckProb : msg.rms >= t.fallbackRms);
  state.options.onLevel?.(msg.rms, isSpeech ? 'speech' : msg.rms >= 0.008 ? 'noise' : 'quiet');
  const now = Date.now();
  if (!state.capturing) { handleStandbyProb(state, msg, now); return; }
  if (!state.finishing) handleCaptureProb(state, msg, now);
}

async function openBargeAudioGraph(state: BargeState, mediaStream: MediaStream): Promise<AudioWorkletNode | null> {
  try {
    const audioCtx = new AudioContext();
    state.context = audioCtx;
    state.detachResume = attachAudioResume(audioCtx);
    await audioCtx.audioWorklet.addModule(vadWorkletUrl());
    if (state.closed) { releaseBargeAudio(state); return null; }
    const node = new AudioWorkletNode(audioCtx, 'dezk-vad-capture', {
      numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1],
    });
    state.worklet = node;
    const source = audioCtx.createMediaStreamSource(mediaStream);
    state.sourceNode = source;
    source.connect(node);
    if (typeof node.connect === 'function' && typeof audioCtx.createGain === 'function' && audioCtx.destination) {
      const gain = audioCtx.createGain();
      if (gain.gain) gain.gain.value = 0;
      node.connect(gain);
      gain.connect(audioCtx.destination);
      state.silentGain = gain;
    }
    return node;
  } catch {
    endBargeWithoutClip(state);
    return null;
  }
}

async function startBargeAudioPipeline(state: BargeState) {
  const workerHandle = ensureVadWorker();
  if (!workerHandle) { endBargeWithoutClip(state); return; }
  if (state.closed) return;
  let mediaStream: MediaStream;
  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({
      audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true},
    });
  } catch {
    endBargeWithoutClip(state);
    return;
  }
  if (state.closed) { mediaStream.getTracks().forEach(t => t.stop()); return; }
  state.stream = mediaStream;
  const node = await openBargeAudioGraph(state, mediaStream);
  if (!node) return;
  const ready = await workerHandle.ready;
  if (state.closed) { releaseBargeAudio(state); return; }
  // The worker failed: the microphone closes instead of feeding frames to a worker that never answers.
  if (ready === null) { endBargeWithoutClip(state); return; }
  state.activeWorker = workerHandle;
  workerHandle.worker.postMessage({type: 'reset', sessionId: state.sessionId});
  workerHandle.onMessage = msg => handleBargeWorkerMessage(state, msg);
  workerHandle.onFatal = () => endBargeWithoutClip(state);
  node.port.onmessage = (event: MessageEvent<Float32Array>) => {
    if (state.closed || state.finishing || !state.activeWorker) return;
    const frame = event.data;
    if (frame instanceof Float32Array && frame.length > 0) {
      if (state.capturing && state.speechStream && state.speechStream.isHealthy()) {
        state.speechStream.sendAudio(frame);
      } else if (!state.capturing && streamingDictationEnabled()) {
        state.streamPreRoll.push(frame.slice());
        if (state.streamPreRoll.length > 20) state.streamPreRoll.shift();
      }
      state.activeWorker.worker.postMessage({type: 'frame', samples: frame}, [frame.buffer]);
    }
  };
}

/* Start monitoring the microphone during read-aloud. If sustained user speech is detected,
 * interrupts playback, records from the 640 ms pre-roll ring buffer until pauseSeconds() of
 * silence (or maxSeconds), and delivers a 16 kHz mono WAV clip. */
export function startBargeMonitor(options: BargeOptions): BargeSession {
  const state = createBargeState(nextVadSessionId(), options);
  void startBargeAudioPipeline(state);
  return {
    isCapturing: () => state.capturing,
    finishCapture: () => finishBargeCapture(state),
    cancel: () => cancelBargeMonitor(state),
  };
}
