/* Always-on local wake-word standby controller (ADR 0312).
 *
 * Reuses the local Silero VAD AudioWorklet + onnxruntime-web Web Worker (serving all assets from 'self')
 * with lazy-loaded MIT Moonshine Tiny INT8 ONNX decoding:
 *  - Stage 1 (Silero VAD): quiet audio never invokes Moonshine and sends zero network requests.
 *  - Stage 2 (Moonshine Tiny): decodes active speech bursts locally to spot "Hey Dezk".
 *  - On wake confirmation: plays wake cue, invokes onWake() (cutting any active read-aloud), captures
 *    the follow-up command into a 16 kHz mono WAV clip, and delivers it to /api/speech/transcribe.
 *  - If only the wake phrase is spoken with no command within COMMAND_WAIT_MS, times out cleanly
 *    without calling /api/speech/transcribe and returns to standby.
 *  - Turning off, hiding the tab, or revoking mic permission stops every MediaStreamTrack and
 *    terminates the worker. */

import {subscribeReadAloud, wakePhrase} from './read-aloud';
import {streamingDictationEnabled} from './speech-stream';
import {bargeInSupported, ensureVadWorker, nextVadSessionId, terminateVadWorker, vadDirUrl, vadFileHashes} from './vad-worker-client';
import {WAKE_PHRASE, normalizeWakePhrase} from './wake-match';
import {hasWakeTemplates, subscribeWakeTemplates} from './wake-templates';
import {createWakeAudioPipeline} from './voice-wake/audio-capture';
import {startWakeEnrollment} from './voice-wake/enrollment';
import {
  buildWakeDiagnostics,
  clearWakeTimers,
  createInitialWakeState,
  createWakeMonitorContext,
} from './voice-wake/monitor-actions';
import {handleWakeWorkerMessage} from './voice-wake/monitor-handlers';
import {
  MAX_STANDBY_STREAM_FRAMES,
  WAKE_INIT_TIMEOUT_MS,
  type WakeDiagnostics,
  type WakeEngineKind,
  type WakeEnrollOptions,
  type WakeEnrollSession,
  type WakeOptions,
  type WakeSession,
} from './voice-wake/types';

export type {
  WakeDiagnostics,
  WakeEngineKind,
  WakeEnrollOptions,
  WakeEnrollSession,
  WakeOptions,
  WakeSession,
};

export {startWakeEnrollment};

export function wakeWordSupported(): boolean { return bargeInSupported(); }

export function startWakeMonitor(options: WakeOptions): WakeSession {
  const state = createInitialWakeState(nextVadSessionId());
  const audio = createWakeAudioPipeline();
  let unsubReadAloud: (() => void) | null = null;
  let unsubTemplates: (() => void) | null = null;

  const releaseAudio = () => {
    clearWakeTimers(state);
    audio.release();
  };

  const cancel = (terminate = false) => {
    if (state.closed) { if (terminate) terminateVadWorker(); return; }
    state.closed = true;
    state.capturing = false;
    state.finishing = false;
    if (unsubReadAloud) { unsubReadAloud(); unsubReadAloud = null; }
    if (unsubTemplates) { unsubTemplates(); unsubTemplates = null; }
    state.speechStream?.close();
    state.speechStream = null;
    state.postCheckSpeech = [];
    state.standbyFrames = [];
    releaseAudio();
    if (state.activeWorker) {
      state.activeWorker.onMessage = state.activeWorker.onFatal = null;
      state.activeWorker.worker.postMessage({type: 'wake-mode', active: false});
      state.activeWorker.worker.postMessage({type: 'capture-cancel'});
      state.activeWorker = null;
    }
    if (terminate) terminateVadWorker();
  };

  const endWithReason = (reason?: string, terminate = false) => {
    if (state.closed) return;
    cancel(terminate);
    queueMicrotask(() => options.onEnded(reason));
  };

  const ctx = createWakeMonitorContext(state, options, releaseAudio, endWithReason);

  void (async () => {
    const workerHandle = ensureVadWorker();
    if (!workerHandle) { endWithReason('This browser cannot run local wake-word standby.'); return; }
    if (state.closed) return;
    // ADR 0312: revoking microphone permission stops all tracks and terminates the worker immediately.
    const opened = await audio.open({
      isClosed: () => state.closed,
      onTrackEnded: () => endWithReason('Wake-word standby is off: microphone access ended.', true),
      onAudioState: options.onAudioState,
    });
    if (opened === 'closed') return;
    if (opened === 'mic-denied') {
      endWithReason('The microphone is blocked. Allow it in your browser settings, or type your message.');
      return;
    }
    if (opened === 'audio-failed') {
      endWithReason('Wake-word standby could not start audio capture.', true);
      return;
    }
    const ready = await workerHandle.ready;
    if (state.closed) { releaseAudio(); return; }
    if (ready === null) { endWithReason('Wake-word standby could not start its local worker.', true); return; }
    state.activeWorker = workerHandle;
    unsubReadAloud = subscribeReadAloud(() => ctx.syncWakeConfig());
    unsubTemplates = subscribeWakeTemplates(() => ctx.syncWakeConfig(true));
    workerHandle.worker.postMessage({type: 'reset', sessionId: state.sessionId});
    workerHandle.onMessage = msg => handleWakeWorkerMessage(ctx, msg);
    workerHandle.onFatal = () => endWithReason('Wake-word standby stopped unexpectedly.', true);
    state.wakeInitTimer = window.setTimeout(() => {
      if (!state.closed && !state.wakeReady) {
        endWithReason('Wake-word standby timed out loading its local model.', true);
      }
    }, WAKE_INIT_TIMEOUT_MS);
    const phrase = normalizeWakePhrase(wakePhrase());
    const isDefault = !phrase || phrase.toLowerCase() === WAKE_PHRASE.toLowerCase();
    const useCustomTemplates = !isDefault && hasWakeTemplates(phrase);
    const needOww = isDefault || useCustomTemplates;
    const needHeyDezk = isDefault;
    const needAsr = !isDefault && !useCustomTemplates;
    state.asrFallbackRequested = needAsr;
    workerHandle.worker.postMessage({
      type: 'wake-init',
      baseUrl: vadDirUrl(),
      fileHashes: vadFileHashes(),
      activate: true,
      needOww,
      needHeyDezk,
      needAsr,
    });
    audio.setFrameHandler(frame => {
      if (state.closed || state.finishing || !state.activeWorker) return;
      state.diagFrames++;
      const seq = ++state.sentFrameSeq;
      if (state.capturing) {
        if (state.speechStream && state.speechStream.isHealthy()) state.speechStream.sendAudio(frame);
      } else if (streamingDictationEnabled()) {
        state.standbyFrames.push({seq, samples: frame.slice()});
        if (state.standbyFrames.length > MAX_STANDBY_STREAM_FRAMES) state.standbyFrames.shift();
      }
      state.activeWorker.worker.postMessage({type: 'frame', samples: frame, seq}, [frame.buffer]);
    });
  })();

  return {
    isCapturing: () => state.capturing,
    finishCapture: ctx.finishCapture,
    diagnostics: () => buildWakeDiagnostics(state, audio.audioState()),
    cancel,
  };
}
