/* Always-on local wake-word standby controller (ADR 0312).
 *
 * Reuses the local Silero VAD AudioWorklet + onnxruntime-web Web Worker (serving all assets from 'self')
 * with lazy-loaded Apache-2.0 TinyASR English v11 decoding:
 *  - Stage 1 (Silero VAD): quiet audio never invokes local ASR and sends zero network requests.
 *  - Stage 2 (TinyASR): decodes active speech bursts locally for unenrolled custom wake phrases.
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
  WAKE_MAX_INIT_MS,
  WAKE_STALL_TIMEOUT_MS,
  type WakeDiagnostics,
  type WakeEngineKind,
  type WakeEnrollOptions,
  type WakeEnrollSession,
  type WakeLoadStage,
  type WakeOptions,
  type WakeSession,
  type WakeStripMode,
} from './voice-wake/types';

export type {
  WakeDiagnostics,
  WakeEngineKind,
  WakeEnrollOptions,
  WakeEnrollSession,
  WakeLoadStage,
  WakeOptions,
  WakeSession,
  WakeStripMode,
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
      state.activeWorker.onMessage = state.activeWorker.onProgress = state.activeWorker.onFatal = null;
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

  let armWakeLoadFn = (_workerHandle: NonNullable<typeof state.activeWorker>, _timeoutReason: string, _resetProgress = false) => {};
  const ctx = createWakeMonitorContext(state, options, releaseAudio, endWithReason, (h, r, reset = false) => {
    armWakeLoadFn(h, r, reset);
  });

  void (async () => {
    const phrase = normalizeWakePhrase(wakePhrase());
    const isDefault = !phrase || phrase.toLowerCase() === WAKE_PHRASE.toLowerCase();
    const useCustomTemplates = !isDefault && hasWakeTemplates(phrase);
    const needOww = isDefault || useCustomTemplates;
    const needHeyDezk = isDefault;
    const needAsr = !isDefault && !useCustomTemplates;

    const workerHandle = ensureVadWorker({needOww, needHeyDezk, needAsr});
    if (!workerHandle) { endWithReason('This browser cannot run local wake-word standby.'); return; }
    if (state.closed) return;

    let progressLastLoaded = -1;
    let lastPercent: number | null = null;
    let micOpened = false;
    let wakeTimerArmed = false;
    let wakeTimeoutReason = 'Wake-word standby timed out loading its local model.';
    let loadStartedAt = Date.now();
    let wakeDeadline = loadStartedAt + WAKE_INIT_TIMEOUT_MS;

    const armWakeInitTimeout = (delayMs: number) => {
      if (state.wakeInitTimer) clearTimeout(state.wakeInitTimer);
      state.wakeInitTimer = window.setTimeout(() => {
        if (!state.closed && !state.wakeReady) {
          endWithReason(wakeTimeoutReason, true);
        }
      }, delayMs);
    };

    const attachProgress = (handle: typeof workerHandle) => {
      handle.onProgress = (loaded, total) => {
        if (state.closed || state.wakeReady) return;
        if (total > 0) {
          const pct = Math.min(99, Math.max(0, Math.round((loaded / total) * 100)));
          if (lastPercent === null || pct > lastPercent) {
            lastPercent = pct;
            if (micOpened) options.onLoadProgress?.('models', lastPercent);
          }
        }
        if (wakeTimerArmed && loaded > progressLastLoaded) {
          progressLastLoaded = loaded;
          const now = Date.now();
          const capped = Math.min(loadStartedAt + WAKE_MAX_INIT_MS, now + WAKE_STALL_TIMEOUT_MS);
          if (capped > wakeDeadline) {
            wakeDeadline = capped;
            armWakeInitTimeout(Math.max(0, wakeDeadline - now));
          }
        }
      };
    };

    armWakeLoadFn = (handle, timeoutReason, resetProgress = false) => {
      if (state.closed) return;
      if (resetProgress) {
        loadStartedAt = Date.now();
        wakeDeadline = loadStartedAt + WAKE_INIT_TIMEOUT_MS;
        progressLastLoaded = -1;
        lastPercent = null;
        if (micOpened) options.onLoadProgress?.('models', null);
      } else {
        wakeDeadline = Math.max(wakeDeadline, Date.now() + WAKE_INIT_TIMEOUT_MS);
      }
      wakeTimeoutReason = timeoutReason;
      wakeTimerArmed = true;
      attachProgress(handle);
      armWakeInitTimeout(Math.max(0, wakeDeadline - Date.now()));
    };

    attachProgress(workerHandle);

    // Yield one microtask so the caller can bind the returned session handle before progress callbacks run.
    await Promise.resolve();
    if (state.closed) { workerHandle.onProgress = null; return; }

    options.onLoadProgress?.('mic', null);
    // ADR 0312: revoking microphone permission stops all tracks and terminates the worker immediately.
    const opened = await audio.open({
      isClosed: () => state.closed,
      onTrackEnded: () => endWithReason('Wake-word standby is off: microphone access ended.', true),
      onAudioState: options.onAudioState,
    });
    if (opened === 'closed') { workerHandle.onProgress = null; return; }
    if (opened === 'mic-denied') {
      workerHandle.onProgress = null;
      endWithReason('The microphone is blocked. Allow it in your browser settings, or type your message.');
      return;
    }
    if (opened === 'audio-failed') {
      workerHandle.onProgress = null;
      endWithReason('Wake-word standby could not start audio capture.', true);
      return;
    }
    micOpened = true;
    options.onLoadProgress?.('models', lastPercent);
    const ready = await workerHandle.ready;
    if (state.closed) { workerHandle.onProgress = null; releaseAudio(); return; }
    if (ready === null) { workerHandle.onProgress = null; endWithReason('Wake-word standby could not start its local worker.', true); return; }
    state.activeWorker = workerHandle;
    unsubReadAloud = subscribeReadAloud(() => ctx.syncWakeConfig());
    unsubTemplates = subscribeWakeTemplates(() => ctx.syncWakeConfig(true));
    workerHandle.worker.postMessage({type: 'reset', sessionId: state.sessionId});
    workerHandle.onMessage = msg => handleWakeWorkerMessage(ctx, msg);
    workerHandle.onFatal = () => endWithReason('Wake-word standby stopped unexpectedly.', true);
    armWakeLoadFn(workerHandle, 'Wake-word standby timed out loading its local model.', false);
    state.asrFallbackRequested = needAsr;
    workerHandle.worker.postMessage({
      type: 'wake-init',
      sessionId: state.sessionId,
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
    diagnostics: () => buildWakeDiagnostics(state, audio.audioState(), audio.micSettings()),
    cancel,
  };
}
