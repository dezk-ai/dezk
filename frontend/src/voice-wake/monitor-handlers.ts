import {pauseSeconds, wakePhrase} from '../read-aloud';
import {EARLY_PAUSE_MS, PREVIEW_INTERVAL_MS, looksCompleteUtterance} from '../speech-endpoint';
import {type WorkerOut, vadDirUrl, vadFileHashes} from '../vad-worker-client';
import {matchWakePhrase, stripWakePrefix} from '../wake-match';
import {attachCaptureSpeechStream} from './monitor-stream';
import {
  CAPTURE_SPEECH_PROB,
  COMMAND_WAIT_MS,
  CONTINUOUS_CHECK_MS,
  FALLBACK_CAPTURE_RMS,
  FALLBACK_RMS,
  MAX_STANDBY_STREAM_FRAMES,
  MIN_COMMAND_SPEECH_FRAMES,
  MIN_SPEECH_FRAMES,
  OWW_POST_WAKE_PRE_FRAMES,
  PAUSE_CHECK_MS,
  POST_WAKE_SETTLE_MS,
  SPEECH_PROB,
  WAKE_GREETING_DELAY_MS,
  type WakeMonitorContext,
} from './types';

function startCaptureTickTimer(ctx: WakeMonitorContext): void {
  const {state, options} = ctx;
  state.tickTimer = window.setInterval(() => {
    if (state.closed || !state.capturing || state.finishing) return;
    const t = Date.now();
    const elapsed = Math.floor((t - state.captureStartedAt) / 1000);
    options.onTick?.(elapsed);
    if (!state.commandHeard) {
      if (!state.wakeGreetingFired && t - state.captureStartedAt >= WAKE_GREETING_DELAY_MS) {
        state.wakeGreetingFired = true;
        if (options.onWakeOnly?.()) return;
      }
      if (t - state.captureStartedAt >= COMMAND_WAIT_MS) {
        ctx.returnToStandby();
        options.onCommandTimeout?.();
      }
      return;
    }
    if (t - state.captureStartedAt >= options.maxSeconds * 1000) ctx.finishCapture();
  }, 250);
}

function handleWakeReady(ctx: WakeMonitorContext, msg: Extract<WorkerOut, {type: 'wake-ready'}>): void {
  const {state, options} = ctx;
  if (state.wakeInitTimer) { clearTimeout(state.wakeInitTimer); state.wakeInitTimer = 0; }
  if (!msg.ok) {
    if (!state.asrFallbackRequested && state.activeWorker && !state.closed) {
      state.asrFallbackRequested = true;
      ctx.armWakeLoad(state.activeWorker, 'Wake-word standby timed out loading its local model.', true);
      state.activeWorker.worker.postMessage({
        type: 'wake-init', baseUrl: vadDirUrl(), fileHashes: vadFileHashes(), activate: true,
        needOww: false, needHeyDezk: false, needAsr: true,
      });
      return;
    }
    if (state.activeWorker) state.activeWorker.onProgress = null;
    options.onReady?.(false);
    ctx.endWithReason('Wake-word standby could not load its local model. Try again, or use /voice.', true);
    return;
  }
  state.wakeReady = true;
  state.owwReady = msg.owwReady === true;
  state.heyDezkReady = msg.heyDezkReady === true;
  state.asrReady = msg.asrReady ?? true;
  if (!ctx.syncWakeConfig(true)) {
    state.wakeReady = false;
    return;
  }
  if (state.activeWorker) state.activeWorker.onProgress = null;
  if (!state.closed && state.wakeReady) {
    state.activeWorker?.worker.postMessage({type: 'wake-mode', active: true});
    options.onReady?.(true);
  }
}

function handleWakeSpot(ctx: WakeMonitorContext, msg: Extract<WorkerOut, {type: 'wake-spot'}>): void {
  const {state, options} = ctx;
  if (msg.sessionId !== undefined && msg.sessionId !== state.sessionId) return;
  if (state.capturing || state.finishing) return;
  if (state.wakeCheckTimer) { clearTimeout(state.wakeCheckTimer); state.wakeCheckTimer = 0; }
  state.checking = false;
  state.pendingRequestId = 0;
  state.postCheckSpeech = [];
  state.diagLastScore = msg.score;
  state.diagLastHeard = wakePhrase();
  const now = Date.now();
  state.capturing = true;
  state.finishing = false;
  state.singleBreath = false;
  state.commandHeard = false;
  state.commandSpeechFrames = 0;
  state.postWakeSettleUntil = now + POST_WAKE_SETTLE_MS;
  state.wakeGreetingFired = false;
  state.captureStartedAt = now;
  state.captureLastSpeechAt = now;
  state.previewInFlight = false;
  state.previewForPause = false;
  state.previewPauseCheckedAt = 0;
  state.lastPreviewAt = now;
  const afterSeq = Math.max(0, msg.seq - OWW_POST_WAKE_PRE_FRAMES);
  state.activeWorker?.worker.postMessage({type: 'capture-start', includePreRoll: false, useWakeFrames: false, afterSeq});
  state.activeWorker?.worker.postMessage({type: 'wake-mode', active: false});
  const replay = state.standbyFrames.filter(f => f.seq > afterSeq);
  attachCaptureSpeechStream(ctx, replay, {stripPrefix: true, markCommandHeardOnText: true});
  state.standbyFrames = [];
  options.onWake();
  startCaptureTickTimer(ctx);
}

function handleWakeResult(ctx: WakeMonitorContext, msg: Extract<WorkerOut, {type: 'wake-result'}>): void {
  const {state, options} = ctx;
  if (msg.sessionId !== undefined && msg.sessionId !== state.sessionId) return;
  if (!state.checking) return;
  if (msg.requestId !== undefined && msg.requestId !== state.pendingRequestId) return;
  if (state.wakeCheckTimer) { clearTimeout(state.wakeCheckTimer); state.wakeCheckTimer = 0; }
  state.checking = false;
  state.pendingRequestId = 0;
  if (msg.aborted) {
    state.postCheckSpeech = [];
    return;
  }
  if (msg.error) state.diagLastError = msg.error;
  if (msg.text && msg.text.trim()) state.diagLastHeard = msg.text.trim();
  const afterSpeech = typeof msg.checkedEndSeq === 'number'
    ? state.postCheckSpeech.filter(item => typeof item.seq !== 'number' || item.seq > msg.checkedEndSeq!)
    : state.postCheckSpeech;
  state.postCheckSpeech = [];
  if (state.capturing) return;

  const match = matchWakePhrase(msg.text || '', state.checkedPhrase);
  if (match.matched) {
    const now = Date.now();
    state.capturing = true;
    state.finishing = false;
    // If the member already paused right after the wake phrase with no remainder, capture only post-wake speech
    // (including any words already spoken after checkedEndSeq while Moonshine was decoding).
    const hasRemainder = match.remainder.length > 0;
    state.singleBreath = !state.checkWasPause || hasRemainder;
    const hadPostCheckSpeech = !state.singleBreath && afterSpeech.length > 0;
    state.commandHeard = state.singleBreath || hadPostCheckSpeech;
    state.commandSpeechFrames = 0;
    state.postWakeSettleUntil = 0;
    state.wakeGreetingFired = false;
    state.captureStartedAt = now;
    state.captureLastSpeechAt = hadPostCheckSpeech ? afterSpeech[afterSpeech.length - 1].at : now;
    state.previewInFlight = false;
    state.previewForPause = false;
    state.previewPauseCheckedAt = 0;
    state.lastPreviewAt = now;
    // Copy buffered wake frames (or post-wake frames spoken during decode) before disabling standby.
    const captureMsg: {type: 'capture-start'; includePreRoll: boolean; useWakeFrames: boolean; afterSeq?: number} = {
      type: 'capture-start',
      includePreRoll: false,
      useWakeFrames: state.singleBreath,
      ...(!state.singleBreath && typeof msg.checkedEndSeq === 'number' ? {afterSeq: msg.checkedEndSeq} : {}),
    };
    state.activeWorker?.worker.postMessage(captureMsg);
    state.activeWorker?.worker.postMessage({type: 'wake-mode', active: false});
    const willFinishNow = state.checkWasPause && hasRemainder;
    if (!willFinishNow) {
      const replay = !state.singleBreath
        ? (typeof msg.checkedEndSeq === 'number' ? state.standbyFrames.filter(f => f.seq > msg.checkedEndSeq!) : [])
        : (typeof msg.startSeq === 'number' ? state.standbyFrames.filter(f => f.seq >= msg.startSeq!) : state.standbyFrames.slice());
      attachCaptureSpeechStream(ctx, replay, {stripPrefix: state.singleBreath, markCommandHeardOnText: false});
    }
    state.standbyFrames = [];
    options.onWake();
    if (hasRemainder) options.onPreview?.(match.remainder);
    if (willFinishNow) {
      ctx.finishCapture();
      return;
    }
    startCaptureTickTimer(ctx);
    return;
  }

  if (state.checkWasPause) {
    if (typeof msg.checkedEndSeq === 'number') {
      state.activeWorker?.worker.postMessage({type: 'wake-clear', upToSeq: msg.checkedEndSeq});
      state.standbyFrames = state.standbyFrames.filter(f => f.seq > msg.checkedEndSeq!);
    } else {
      state.activeWorker?.worker.postMessage({type: 'wake-clear'});
      state.standbyFrames = [];
    }
    if (afterSpeech.length > 0) {
      state.speechFrames = afterSpeech.length;
      state.speechStartedAt = afterSpeech[0].at;
      state.lastSpeechAt = afterSpeech[afterSpeech.length - 1].at;
      state.lastContinuousCheckAt = 0;
    } else {
      state.speechFrames = 0;
      state.speechStartedAt = 0;
      state.lastSpeechAt = 0;
      state.lastContinuousCheckAt = 0;
    }
  }
}

function handleWav(ctx: WakeMonitorContext, msg: Extract<WorkerOut, {type: 'wav'}>): void {
  const {state, options} = ctx;
  if (msg.sessionId !== undefined && msg.sessionId !== state.sessionId) return;
  const wasSingleBreath = state.singleBreath;
  state.closed = true;
  state.capturing = false;
  state.finishing = false;
  if (state.activeWorker) {
    state.activeWorker.onMessage = state.activeWorker.onProgress = state.activeWorker.onFatal = null;
    state.activeWorker = null;
  }
  const blob = new Blob([msg.buffer], {type: 'audio/wav'});
  options.onClip(blob, Math.min(options.maxSeconds, Math.max(0.1, msg.seconds)), wasSingleBreath);
}

function handleCapturePreviewResult(
  ctx: WakeMonitorContext,
  msg: Extract<WorkerOut, {type: 'capture-preview-result'}>,
): void {
  const {state, options} = ctx;
  if (msg.sessionId !== undefined && msg.sessionId !== state.sessionId) return;
  if (msg.requestId !== undefined && msg.requestId !== state.pendingPreviewId) return;
  const wasPauseCheck = state.previewForPause;
  const speechAtRequest = state.previewRequestSpeechAt;
  state.previewInFlight = false;
  state.previewForPause = false;
  if (!state.capturing || state.finishing) return;
  const raw = (msg.text || '').trim();
  const preview = state.singleBreath ? stripWakePrefix(raw, wakePhrase()) : raw;
  if (preview && !(state.streamHasText && state.speechStream?.isHealthy())) options.onPreview?.(preview);
  if (wasPauseCheck && !msg.resumed && state.commandHeard && state.captureLastSpeechAt === speechAtRequest
      && Date.now() - state.captureLastSpeechAt >= EARLY_PAUSE_MS && looksCompleteUtterance(preview)) {
    ctx.finishCapture();
  }
}

function handleStandbyProb(
  ctx: WakeMonitorContext,
  msg: Extract<WorkerOut, {type: 'prob'}>,
  now: number,
): void {
  const {state} = ctx;
  if (!state.wakeReady || state.diagEngine !== 'asr') return;
  const isSpeech = msg.neural ? msg.p >= SPEECH_PROB : msg.rms >= FALLBACK_RMS;
  if (isSpeech) {
    if (state.checking) {
      state.postCheckSpeech.push({seq: msg.seq, at: now});
      if (state.postCheckSpeech.length > MAX_STANDBY_STREAM_FRAMES) state.postCheckSpeech.shift();
    }
    if (state.speechFrames === 0) {
      state.speechStartedAt = now;
      state.lastContinuousCheckAt = 0;
    }
    state.speechFrames++;
    state.lastSpeechAt = now;
    if (state.speechFrames >= MIN_SPEECH_FRAMES && now - state.speechStartedAt >= CONTINUOUS_CHECK_MS
        && now - state.lastContinuousCheckAt >= CONTINUOUS_CHECK_MS) {
      state.lastContinuousCheckAt = now;
      ctx.requestWakeCheck(false);
    }
  } else if (state.speechFrames > 0 && now - state.lastSpeechAt >= PAUSE_CHECK_MS) {
    if (state.speechFrames >= MIN_SPEECH_FRAMES) ctx.requestWakeCheck(true);
    else ctx.resetStandby();
  }
}

function handleCaptureProb(
  ctx: WakeMonitorContext,
  msg: Extract<WorkerOut, {type: 'prob'}>,
  now: number,
): void {
  const {state, options} = ctx;
  if (state.finishing) return;
  const stillSpeaking = msg.neural ? msg.p >= CAPTURE_SPEECH_PROB : msg.rms >= FALLBACK_CAPTURE_RMS;
  if (stillSpeaking) {
    if (!state.commandHeard) {
      if (now >= state.postWakeSettleUntil) {
        state.commandSpeechFrames += 1;
        if (state.commandSpeechFrames >= MIN_COMMAND_SPEECH_FRAMES) {
          state.commandHeard = true;
          state.captureLastSpeechAt = now;
        }
      }
    } else {
      state.captureLastSpeechAt = now;
      if (!(state.streamHasText && state.speechStream?.isHealthy())
          && now - state.lastPreviewAt >= PREVIEW_INTERVAL_MS
          && now - state.captureStartedAt >= 400) {
        ctx.requestCapturePreview(false, now);
      }
    }
  } else if (!state.commandHeard) {
    state.commandSpeechFrames = 0;
  }
  if (!state.commandHeard) {
    if (!state.wakeGreetingFired && now - state.captureStartedAt >= WAKE_GREETING_DELAY_MS) {
      state.wakeGreetingFired = true;
      if (options.onWakeOnly?.()) return;
    }
    if (now - state.captureStartedAt >= COMMAND_WAIT_MS) {
      ctx.returnToStandby();
      options.onCommandTimeout?.();
    }
    return;
  }
  if (!stillSpeaking && state.speechStream && state.speechStream.isHealthy() && state.streamHasText) {
    const streamText = state.singleBreath
      ? stripWakePrefix(state.speechStream.currentText(), wakePhrase())
      : state.speechStream.currentText();
    if (now - state.captureLastSpeechAt >= EARLY_PAUSE_MS && pauseSeconds() * 1000 > EARLY_PAUSE_MS
        && looksCompleteUtterance(streamText)) {
      ctx.finishCapture();
    }
  } else if (!stillSpeaking && now - state.captureLastSpeechAt >= EARLY_PAUSE_MS
      && pauseSeconds() * 1000 > EARLY_PAUSE_MS
      && state.previewPauseCheckedAt !== state.captureLastSpeechAt) {
    ctx.requestCapturePreview(true, now);
  }
  if (now - state.captureLastSpeechAt >= pauseSeconds() * 1000
      || now - state.captureStartedAt >= options.maxSeconds * 1000) {
    ctx.finishCapture();
  }
}

export function handleWakeWorkerMessage(ctx: WakeMonitorContext, msg: WorkerOut): void {
  const {state} = ctx;
  if (state.closed) return;
  if (msg.type === 'wake-ready') { handleWakeReady(ctx, msg); return; }
  if (msg.type === 'wake-spot') { handleWakeSpot(ctx, msg); return; }
  if (msg.type === 'wake-result') { handleWakeResult(ctx, msg); return; }
  if (msg.type === 'wav') { handleWav(ctx, msg); return; }
  if (msg.type === 'capture-preview-result') { handleCapturePreviewResult(ctx, msg); return; }
  if (msg.type !== 'prob') return;
  if (msg.sessionId !== undefined && msg.sessionId !== state.sessionId) return;

  state.diagNeural = msg.neural;
  if (msg.rms > state.diagMaxRms) state.diagMaxRms = msg.rms;
  if (msg.p > state.diagMaxProb) state.diagMaxProb = msg.p;
  const now = Date.now();
  if (!state.capturing) {
    handleStandbyProb(ctx, msg, now);
  } else {
    handleCaptureProb(ctx, msg, now);
  }
}
