/* Dedicated Web Worker running local Silero VAD v5, openWakeWord, and TinyASR English v11
 * over a 640 ms PCM pre-roll ring buffer and 16 kHz mono 16-bit WAV encoder (ADR 0305 / ADR 0312).
 *
 * Single-threaded WASM (numThreads = 1) avoids SharedArrayBuffer / COOP / COEP requirements.
 * Every asset loads from the same origin ('self'). */
import {createAssetLoader} from './vad-worker/asset-loader';
import {
  armWakeHandoffTimer, cancelCaptureBuffers, clearWakeHandoff, consumeEnrollFrames, createBufferState,
  enqueuePendingFrame, recordStandbyFrame, resetBuffersForSession, resetWakeBurst, sliceRetryWakeFrames,
  snapshotWakeBurstForCheck, startCaptureFromBuffers, stopCaptureToFrames,
} from './vad-worker/buffers';
import {configureOww, createOwwState, initOwwModels, resetOwwState, runEnrollExtract as extractOwwTemplate, runOwwStep} from './vad-worker/oww';
import {createSileroState, initSilero, resetSilero, scoreSileroFrame} from './vad-worker/silero';
import {
  concatFrames, createTinyAsrState, initTinyAsr, isTinyAsrReady,
  preferredTinyAsrWasm, transcribePcmWithTinyAsr, transcribePcmWithTinyAsrAsync,
} from './vad-worker/tinyasr';
import {
  CAPTURE_FALLBACK_RMS, CAPTURE_SPEECH_PROB, FRAME_DRAIN_SLICE, type IncomingMessage, MAX_PENDING_FRAMES,
  PREVIEW_MAX_FRAMES, type StoredFrame,
  WAKE_FALLBACK_RMS, WAKE_SPEECH_PROB, configureOrtWasm, ensureOrtWasm, hasCachedOrtWasm,
} from './vad-worker/types';
import {computeRms, encodeWav} from './vad-worker/wav';
import {matchWakePhrase} from './wake-match';

const silero = createSileroState();
const oww = createOwwState();
const tinyasr = createTinyAsrState();
const buffers = createBufferState();
const assetLoader = createAssetLoader((loaded, total) => {
  self.postMessage({type: 'load-progress', loaded, total});
});
let queue: Promise<void> = Promise.resolve();

try {
  self.caches?.delete('dezk-vad-models-v1').catch(() => {});
} catch { /* ignore restricted storage contexts */ }

function preloadFilesForInit(preload?: {needOww?: boolean; needHeyDezk?: boolean; needAsr?: boolean}): string[] {
  const files = ['ort-wasm-simd-threaded.wasm', 'ort-wasm-simd-threaded.mjs', 'silero_vad_v5.onnx'];
  if (preload?.needOww) {
    files.push('melspectrogram.onnx', 'embedding_model.onnx');
    if (preload.needHeyDezk !== false) files.push('hey_dezk.onnx');
  }
  if (preload?.needAsr) {
    files.push(preferredTinyAsrWasm(), 'tinyasr-en.tzf.gz');
  }
  return files;
}

async function initWakeModels(
  baseUrl: string,
  activate = false,
  optsIn: {needOww?: boolean; needHeyDezk?: boolean; needAsr?: boolean} = {},
  fileHashes?: Record<string, string>,
  sessionId?: number,
): Promise<void> {
  const sessionTag = sessionId !== undefined ? {sessionId} : {};
  const wantOww = optsIn.needOww !== false;
  const wantHeyDezk = wantOww && optsIn.needHeyDezk !== false;
  const wantAsr = optsIn.needAsr !== false;
  const hasAsr = isTinyAsrReady(tinyasr);
  const hasOww = Boolean(oww.mel && oww.emb);
  const hasHeyDezk = Boolean(hasOww && oww.heyDezk);
  if ((!wantOww || hasOww) && (!wantHeyDezk || hasHeyDezk) && (!wantAsr || hasAsr)) {
    if (activate) buffers.wakeStandby = true;
    self.postMessage({type: 'wake-ready', ...sessionTag, ok: true, owwReady: hasOww, heyDezkReady: hasHeyDezk, asrReady: hasAsr});
    return;
  }
  const controller = new AbortController();
  try {
    const {url} = configureOrtWasm(baseUrl, fileHashes);
    const missingNames: string[] = [];
    if (wantOww && (!hasOww || (wantHeyDezk && !hasHeyDezk))) {
      if (!hasCachedOrtWasm()) missingNames.push('ort-wasm-simd-threaded.wasm');
      if (!hasOww) missingNames.push('melspectrogram.onnx', 'embedding_model.onnx');
      if (wantHeyDezk && !hasHeyDezk) missingNames.push('hey_dezk.onnx');
    }
    if (wantAsr && !hasAsr) {
      missingNames.push(preferredTinyAsrWasm(), 'tinyasr-en.tzf.gz');
    }
    if (missingNames.length) assetLoader.preload(url, missingNames);
    const owwTask = wantOww
      ? (() => {
        const wasmReady = ensureOrtWasm(
          url('ort-wasm-simd-threaded.wasm'),
          controller.signal,
          () => assetLoader.take(url, 'ort-wasm-simd-threaded.wasm', controller.signal),
        );
        wasmReady.catch(() => {});
        return initOwwModels(oww, url, controller.signal, wantHeyDezk, wasmReady, assetLoader);
      })()
      : Promise.resolve();
    await Promise.all([
      owwTask,
      wantAsr ? initTinyAsr(tinyasr, baseUrl, fileHashes, assetLoader, controller.signal, false) : Promise.resolve(),
    ]);
    const owwReady = Boolean(oww.mel && oww.emb);
    const heyDezkReady = Boolean(owwReady && oww.heyDezk);
    const asrReady = isTinyAsrReady(tinyasr);
    const ok = (wantOww && owwReady) || (wantAsr && asrReady);
    if (ok && activate) buffers.wakeStandby = true;
    self.postMessage({type: 'wake-ready', ...sessionTag, ok, owwReady, heyDezkReady, asrReady});
  } catch {
    const owwReady = Boolean(oww.mel && oww.emb);
    const heyDezkReady = Boolean(owwReady && oww.heyDezk);
    const asrReady = isTinyAsrReady(tinyasr);
    self.postMessage({type: 'wake-ready', ...sessionTag, ok: false, owwReady, heyDezkReady, asrReady});
  } finally {
    assetLoader.resetProgress();
  }
}

async function processFrame(samples: Float32Array, seq?: number): Promise<boolean> {
  const rms = computeRms(samples);
  const {prob: p, usedNeural} = await scoreSileroFrame(silero, samples, rms);
  let emittedSeq: number | undefined = typeof seq === 'number' ? seq : undefined;
  if (buffers.capturing) {
    buffers.captured.push(samples);
    buffers.capturedSamples += samples.length;
  } else {
    const frameSeq = typeof seq === 'number' ? seq : ++buffers.fallbackSeq;
    emittedSeq = frameSeq;
    const stored: StoredFrame = {samples, seq: frameSeq, isSpeech: usedNeural ? p >= WAKE_SPEECH_PROB : rms >= WAKE_FALLBACK_RMS};
    recordStandbyFrame(buffers, stored);
    self.postMessage({type: 'prob', p, rms, neural: usedNeural, sessionId: silero.sessionId, ...(typeof emittedSeq === 'number' ? {seq: emittedSeq} : {})});
    if (buffers.wakeStandby && oww.mode !== 'asr') {
      const spot = await runOwwStep(oww, samples, buffers.wakeCheckInFlight);
      if (spot) {
        buffers.wakeCheckInFlight = true;
        armWakeHandoffTimer(buffers);
        self.postMessage({type: 'wake-spot', sessionId: silero.sessionId, seq: frameSeq, score: spot.score, source: spot.source});
      }
    }
    return usedNeural ? p >= CAPTURE_SPEECH_PROB : rms >= CAPTURE_FALLBACK_RMS;
  }
  self.postMessage({type: 'prob', p, rms, neural: usedNeural, sessionId: silero.sessionId, ...(typeof emittedSeq === 'number' ? {seq: emittedSeq} : {})});
  return usedNeural ? p >= CAPTURE_SPEECH_PROB : rms >= CAPTURE_FALLBACK_RMS;
}

async function drainPendingFrames(maxEpoch: number, maxCount = Infinity): Promise<boolean> {
  let sawSpeech = false;
  let processed = 0;
  while (processed < maxCount && buffers.pendingFrames.length > 0 && buffers.pendingFrames[0].epoch <= maxEpoch) {
    const item = buffers.pendingFrames.shift()!;
    processed++;
    if (await processFrame(item.samples, item.seq)) sawSpeech = true;
  }
  return sawSpeech;
}

function scheduleFrameDrain(epoch: number): void {
  if (buffers.scheduledDrainEpoch === epoch) return;
  buffers.scheduledDrainEpoch = epoch;
  queue = queue.then(async () => {
    if (buffers.scheduledDrainEpoch === epoch) buffers.scheduledDrainEpoch = -1;
    await drainPendingFrames(epoch, FRAME_DRAIN_SLICE);
    if (buffers.pendingFrames.length > 0 && buffers.pendingFrames[0].epoch <= epoch) {
      scheduleFrameDrain(epoch);
    }
  });
}

async function runEnrollExtract(reqSessionId: number, requestId: number, reqEpoch: number): Promise<void> {
  await drainPendingFrames(reqEpoch, MAX_PENDING_FRAMES);
  if (reqEpoch !== buffers.captureEpoch || reqSessionId !== silero.sessionId || buffers.capturing) {
    self.postMessage({type: 'wake-enroll-result', sessionId: reqSessionId, requestId, ok: false, reason: 'cancelled'});
    return;
  }
  if (!oww.mel || !oww.emb) {
    self.postMessage({type: 'wake-enroll-result', sessionId: reqSessionId, requestId, ok: false, reason: 'Speech embedding model is not loaded.'});
    return;
  }
  const {clipFrames, speechFrameCount, speechSamples} = consumeEnrollFrames(buffers);
  if (speechFrameCount < 6 || speechSamples < 4000) {
    self.postMessage({type: 'wake-enroll-result', sessionId: reqSessionId, requestId, ok: false, reason: 'Sample was too short. Speak your wake phrase clearly.'});
    return;
  }
  const result = await extractOwwTemplate(oww, clipFrames, speechSamples);
  self.postMessage({type: 'wake-enroll-result', sessionId: reqSessionId, requestId, ...result});
}

async function runWakeCheck(reqSessionId: number, requestId: number, checkEpoch: number, phrase?: string): Promise<void> {
  await drainPendingFrames(checkEpoch, MAX_PENDING_FRAMES);
  if (reqSessionId !== silero.sessionId) return;
  if (checkEpoch !== buffers.captureEpoch) {
    clearWakeHandoff(buffers, true);
    self.postMessage({type: 'wake-result', sessionId: reqSessionId, requestId, text: '', aborted: true});
    return;
  }
  const snapshot = isTinyAsrReady(tinyasr) ? snapshotWakeBurstForCheck(buffers) : null;
  if (!snapshot) {
    clearWakeHandoff(buffers, true);
    self.postMessage({type: 'wake-result', sessionId: reqSessionId, requestId, text: ''});
    return;
  }
  let error = '';
  let text = '';
  const shouldAbort = () => reqSessionId !== silero.sessionId || checkEpoch !== buffers.captureEpoch;
  const onYield = async () => { if (!shouldAbort()) await drainPendingFrames(checkEpoch, FRAME_DRAIN_SLICE); };
  try {
    text = await transcribePcmWithTinyAsrAsync(tinyasr, concatFrames(snapshot.frames), 'en-US', {shouldAbort, onYield});
  } catch (err) {
    error = err instanceof Error ? err.message : String(err);
  }
  if (reqSessionId !== silero.sessionId) { clearWakeHandoff(buffers); return; }
  await drainPendingFrames(checkEpoch, FRAME_DRAIN_SLICE);
  if (reqSessionId !== silero.sessionId) { clearWakeHandoff(buffers); return; }
  if (checkEpoch !== buffers.captureEpoch) {
    clearWakeHandoff(buffers, true);
    self.postMessage({type: 'wake-result', sessionId: reqSessionId, requestId, text: '', aborted: true});
    return;
  }
  // Keep wakeCheckInFlight + lastWakeSnapshot alive across the postMessage handoff when matched so
  // frames arriving before capture-start cannot trim wakeFrames back to 128; bound it with a 2 s
  // deadline so a dropped or timed-out result on the main thread can never retain audio indefinitely.
  const matched = !error && text.trim().length > 0 && matchWakePhrase(text, phrase || undefined).matched;
  if (matched) armWakeHandoffTimer(buffers);
  else clearWakeHandoff(buffers, true);
  self.postMessage({
    type: 'wake-result', sessionId: reqSessionId, requestId, text,
    startSeq: snapshot.startSeq, checkedEndSeq: snapshot.checkedEndSeq, ...(error ? {error} : {}),
  });
}

async function runCapturePreview(reqSessionId: number, requestId: number, reqEpoch: number, forPause: boolean): Promise<void> {
  if (reqSessionId !== silero.sessionId || reqEpoch !== buffers.captureEpoch || !buffers.capturing || !isTinyAsrReady(tinyasr) || !buffers.captured.length) {
    self.postMessage({type: 'capture-preview-result', sessionId: reqSessionId, requestId, text: ''});
    return;
  }
  // Drain any queued VAD frames for this epoch before and after TinyASR decoding so prob messages never
  // stall behind preview decoding and resumed speech immediately invalidates a pause endpoint check.
  let speechResumed = await drainPendingFrames(reqEpoch);
  if (reqSessionId !== silero.sessionId || reqEpoch !== buffers.captureEpoch || !buffers.capturing) {
    self.postMessage({type: 'capture-preview-result', sessionId: reqSessionId, requestId, text: ''});
    return;
  }
  if (forPause && speechResumed) {
    self.postMessage({type: 'capture-preview-result', sessionId: reqSessionId, requestId, text: '', resumed: true});
    return;
  }
  const tail = buffers.captured.length > PREVIEW_MAX_FRAMES ? buffers.captured.slice(-PREVIEW_MAX_FRAMES) : buffers.captured.slice();
  const shouldAbort = () => reqEpoch !== buffers.captureEpoch || reqSessionId !== silero.sessionId || !buffers.capturing || (forPause && speechResumed);
  const onYield = async () => {
    if (reqEpoch !== buffers.captureEpoch || reqSessionId !== silero.sessionId) return;
    if (await drainPendingFrames(reqEpoch)) speechResumed = true;
  };
  let text = '';
  try {
    text = await transcribePcmWithTinyAsrAsync(tinyasr, concatFrames(tail), 'en-US', {shouldAbort, onYield});
  } catch {
    text = '';
  }
  if (reqEpoch === buffers.captureEpoch && reqSessionId === silero.sessionId && await drainPendingFrames(reqEpoch)) speechResumed = true;
  const stale = reqEpoch !== buffers.captureEpoch || reqSessionId !== silero.sessionId || (forPause && speechResumed);
  self.postMessage({type: 'capture-preview-result', sessionId: reqSessionId, requestId, text: stale ? '' : text, resumed: speechResumed});
}

self.onmessage = (event: MessageEvent<IncomingMessage>) => {
  const message = event.data;
  if (!message) return;
  switch (message.type) {
    case 'init': {
      self.postMessage({type: 'alive'});
      const {url} = configureOrtWasm(message.baseUrl, message.fileHashes);
      assetLoader.preload(url, preloadFilesForInit(message.preload));
      queue = queue.then(async () => {
        const neural = await initSilero(silero, message.baseUrl, message.fileHashes, assetLoader);
        if (!message.preload) assetLoader.resetProgress();
        self.postMessage({type: 'ready', neural});
      });
      return;
    }
    case 'reset':
      buffers.captureEpoch++;
      buffers.pendingFrames = [];
      queue = queue.then(() => { resetSilero(silero, message.sessionId); resetBuffersForSession(buffers); resetOwwState(oww); });
      return;
    case 'frame':
      scheduleFrameDrain(enqueuePendingFrame(buffers, message.samples, message.seq));
      return;
    case 'capture-start': {
      const startEpoch = buffers.captureEpoch;
      queue = queue.then(async () => {
        await drainPendingFrames(startEpoch);
        if (buffers.capturing) return;
        startCaptureFromBuffers(buffers, {useWakeFrames: message.useWakeFrames, afterSeq: message.afterSeq, includePreRoll: message.includePreRoll});
        resetOwwState(oww);
      });
      return;
    }
    case 'capture-stop': {
      const stopEpoch = buffers.captureEpoch;
      buffers.captureEpoch++;
      queue = queue.then(async () => {
        await drainPendingFrames(stopEpoch);
        const frames = stopCaptureToFrames(buffers);
        resetOwwState(oww);
        const {buffer, seconds} = encodeWav(frames, message.maxSamples);
        (self as unknown as Worker).postMessage({type: 'wav', buffer, seconds, sessionId: silero.sessionId}, [buffer]);
      });
      return;
    }
    case 'capture-cancel':
      buffers.captureEpoch++;
      buffers.pendingFrames = [];
      queue = queue.then(() => { cancelCaptureBuffers(buffers); resetOwwState(oww); });
      return;
    case 'wake-init': {
      const activate = message.activate === true;
      const initOpts = {needOww: message.needOww, needHeyDezk: message.needHeyDezk, needAsr: message.needAsr};
      queue = queue.then(() => initWakeModels(message.baseUrl, activate, initOpts, message.fileHashes, message.sessionId));
      return;
    }
    case 'wake-mode':
      queue = queue.then(() => {
        buffers.wakeStandby = message.active;
        if (!buffers.wakeStandby) { resetWakeBurst(buffers); resetOwwState(oww); }
      });
      return;
    case 'wake-config':
      queue = queue.then(() => { configureOww(oww, message.mode, message.templates); });
      return;
    case 'wake-enroll-extract': {
      const enrollEpoch = buffers.captureEpoch;
      queue = queue.then(() => runEnrollExtract(message.sessionId, message.requestId, enrollEpoch));
      return;
    }
    case 'wake-clear': {
      const upToSeq = message.upToSeq;
      const clearEpoch = buffers.captureEpoch;
      queue = queue.then(async () => {
        clearWakeHandoff(buffers);
        if (typeof upToSeq === 'number') {
          await drainPendingFrames(clearEpoch, MAX_PENDING_FRAMES);
          if (clearEpoch !== buffers.captureEpoch || buffers.capturing || !buffers.wakeStandby) return;
          if (sliceRetryWakeFrames(buffers, upToSeq)) return;
        }
        buffers.wakeFrames = [];
        buffers.wakeSpeechActive = false;
        buffers.wakeLastSpeechIdx = 0;
      });
      return;
    }
    case 'wake-check': {
      const checkEpoch = buffers.captureEpoch;
      queue = queue.then(() => runWakeCheck(message.sessionId, message.requestId, checkEpoch, message.phrase));
      return;
    }
    case 'capture-preview': {
      if (buffers.previewQueued) {
        self.postMessage({type: 'capture-preview-result', sessionId: message.sessionId, requestId: message.requestId, text: ''});
        return;
      }
      buffers.previewQueued = true;
      const reqEpoch = buffers.captureEpoch;
      const forPause = message.forPause === true;
      queue = queue.then(async () => {
        try { await runCapturePreview(message.sessionId, message.requestId, reqEpoch, forPause); }
        finally { buffers.previewQueued = false; }
      });
      return;
    }
    case 'local-stt-warmup': {
      queue = queue.then(async () => {
        try {
          await initTinyAsr(tinyasr, message.baseUrl, message.fileHashes, assetLoader);
          self.postMessage({type: 'local-stt-ready', ready: isTinyAsrReady(tinyasr)});
        } catch {
          self.postMessage({type: 'local-stt-ready', ready: isTinyAsrReady(tinyasr)});
        }
      });
      return;
    }
    case 'local-stt-transcribe': {
      queue = queue.then(async () => {
        try {
          await initTinyAsr(tinyasr, message.baseUrl, message.fileHashes, assetLoader);
          self.postMessage({type: 'local-stt-ready', ready: isTinyAsrReady(tinyasr)});
          const text = transcribePcmWithTinyAsr(tinyasr, message.pcm, message.lang || 'en-US');
          self.postMessage({type: 'local-stt-result', requestId: message.requestId, text});
        } catch (err) {
          self.postMessage({
            type: 'local-stt-result',
            requestId: message.requestId,
            text: '',
            error: err instanceof Error ? err.message : String(err),
          });
        }
      });
      return;
    }
  }
};
