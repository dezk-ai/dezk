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

import {pauseSeconds, subscribeReadAloud, wakePhrase} from './read-aloud';
import {EARLY_PAUSE_MS, PREVIEW_INTERVAL_MS, looksCompleteUtterance} from './speech-endpoint';
import {type SpeechStreamSession, startSpeechStream, streamingDictationEnabled} from './speech-stream';
import {type WorkerHandle, type WorkerOut, attachAudioResume, bargeInSupported, ensureVadWorker, nextVadSessionId,
  terminateVadWorker, vadDirUrl, vadWorkletUrl} from './voice-barge';
import {WAKE_PHRASE, matchWakePhrase, normalizeWakePhrase, stripWakePrefix} from './wake-match';
import {REQUIRED_ENROLL_SAMPLES, TEMPLATE_LENGTH, hasWakeTemplates, loadWakeTemplates, saveWakeTemplates,
  subscribeWakeTemplates} from './wake-templates';

const SAMPLE_RATE = 16000;
const SPEECH_PROB = 0.35;
const FALLBACK_RMS = 0.025;
const CAPTURE_SPEECH_PROB = 0.45;
const FALLBACK_CAPTURE_RMS = 0.025;
const MIN_SPEECH_FRAMES = 3; // ~96 ms of speech before arming wake check
const PAUSE_CHECK_MS = 250; // pause after wake phrase to trigger local decode
const CONTINUOUS_CHECK_MS = 650; // mid-utterance check for single-breath "Hey Dezk, ..."
const MAX_STANDBY_STREAM_FRAMES = 160; // ~5.1 s rolling standby PCM mirror for post-wake & single-breath streaming
const MAX_SINGLE_BREATH_REPLAY_FRAMES = 120; // leave headroom inside speech-stream's pre-handshake buffer
const COMMAND_WAIT_MS = 5000; // wait for a follow-up command after wake-only phrase
const WAKE_INIT_TIMEOUT_MS = 35000;
const WAKE_CHECK_TIMEOUT_MS = 8000;
const OWW_POST_WAKE_PRE_FRAMES = 5; // ~160 ms margin before wake-spot seq so rapid single-breath words are kept
const ENROLL_MIN_SPEECH_FRAMES = 7; // ~224 ms minimum spoken phrase
const ENROLL_PAUSE_MS = 450; // pause after each enrollment utterance before extracting template
const ENROLL_MAX_BURST_MS = 3500;
const ENROLL_TIMEOUT_MS = 60000;

export function wakeWordSupported(): boolean { return bargeInSupported(); }

export type WakeEngineKind = 'hey_dezk' | 'custom' | 'asr';

export type WakeDiagnostics = {
  audioState: string;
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
  /** Called when the AudioContext enters or leaves the suspended state. */
  onAudioState?: (suspended: boolean) => void;
  /** Called the instant the wake phrase confirms: play wake cue, cut read-aloud, switch UI to Listening. */
  onWake: () => void;
  /** Called periodically while capturing the post-wake command. */
  onTick?: (seconds: number) => void;
  /** Called with a local or live-streaming preview transcript while capturing the command. */
  onPreview?: (text: string, live?: boolean) => void;
  /** Called once the post-wake command finishes with the encoded 16 kHz mono WAV clip. */
  onClip: (blob: Blob, seconds: number, singleBreath: boolean) => void;
  /** Called directly when real-time streaming STT produces the final transcript without a WAV upload. */
  onTranscript?: (text: string, singleBreath: boolean) => void;
  /** Called when the member spoke only the wake phrase and paused with no command; session returns to standby. */
  onCommandTimeout?: () => void;
  /** Called if standby could not start or the microphone was revoked. */
  onEnded: (reason?: string) => void;
};

export function startWakeMonitor(options: WakeOptions): WakeSession {
  const sessionId = nextVadSessionId();
  let closed = false;
  let wakeReady = false;
  let capturing = false;
  let finishing = false;
  let singleBreath = false;
  let commandHeard = false;
  let stream: MediaStream | null = null;
  let context: AudioContext | null = null;
  let sourceNode: MediaStreamAudioSourceNode | null = null;
  let silentGain: GainNode | null = null;
  let worklet: AudioWorkletNode | null = null;
  let tickTimer = 0;
  let wakeInitTimer = 0;
  let wakeCheckTimer = 0;
  let activeWorker: WorkerHandle | null = null;

  // Live local diagnostics for /voice status.
  let diagNeural: boolean | null = null;
  let diagEngine: WakeEngineKind = 'asr';
  let diagLastScore = 0;
  let diagFrames = 0;
  let diagMaxRms = 0;
  let diagMaxProb = 0;
  let diagChecks = 0;
  let diagLastHeard = '';
  let diagLastError = '';
  let owwReady = false;
  let heyDezkReady = false;
  let asrReady = false;
  let configuredPhrase = '';
  let configuredEngine: WakeEngineKind | null = null;
  let configuredTemplateCount = -1;
  let unsubReadAloud: (() => void) | null = null;
  let unsubTemplates: (() => void) | null = null;

  const syncWakeConfig = (force = false) => {
    if (closed || !wakeReady || !activeWorker) return;
    const phrase = normalizeWakePhrase(wakePhrase());
    const isDefault = !phrase || phrase.toLowerCase() === WAKE_PHRASE.toLowerCase();
    let nextEngine: WakeEngineKind = 'asr';
    let templates: number[][] | undefined;
    if (isDefault && heyDezkReady) {
      nextEngine = 'hey_dezk';
    } else if (owwReady && hasWakeTemplates(phrase)) {
      nextEngine = 'custom';
      templates = loadWakeTemplates(phrase).map(t => Array.from(t));
    } else if (!asrReady) {
      endWithReason(
        isDefault
          ? `Wake-word standby could not load the built-in "${WAKE_PHRASE}" model or local speech recognition. Try again, or use /voice.`
          : `Wake-word standby cannot listen for "${phrase}" because local speech recognition did not load. Train this phrase or switch to "${WAKE_PHRASE}".`,
        false,
      );
      return;
    }
    const count = templates ? templates.length : 0;
    if (!force && nextEngine === configuredEngine && phrase === configuredPhrase && count === configuredTemplateCount) {
      return;
    }
    configuredEngine = nextEngine;
    configuredPhrase = phrase;
    configuredTemplateCount = count;
    diagEngine = nextEngine;
    activeWorker.worker.postMessage({
      type: 'wake-config',
      mode: nextEngine,
      ...(templates ? {templates} : {}),
    });
  };

  // Stage 1 standby tracking.
  let speechFrames = 0;
  let speechStartedAt = 0;
  let lastSpeechAt = 0;
  let lastContinuousCheckAt = 0;
  let checking = false;
  let checkWasPause = false;
  let checkedPhrase = '';
  let postCheckSpeech: {seq?: number; at: number}[] = [];
  let sentFrameSeq = 0;
  let standbyFrames: {seq: number; samples: Float32Array}[] = [];
  let nextRequestId = 0;
  let pendingRequestId = 0;

  // Command capture tracking.
  let captureStartedAt = 0;
  let captureLastSpeechAt = 0;
  let previewInFlight = false;
  let previewForPause = false;
  let previewPauseCheckedAt = 0;
  let previewRequestSpeechAt = 0;
  let lastPreviewAt = 0;
  let previewSeq = 0;
  let pendingPreviewId = 0;
  let speechStream: SpeechStreamSession | null = null;
  let streamHasText = false;
  let detachResume: (() => void) | null = null;

  const requestCapturePreview = (forPause: boolean, now: number) => {
    if (closed || !wakeReady || !asrReady || !capturing || finishing || previewInFlight || !activeWorker) return;
    previewInFlight = true;
    previewForPause = forPause;
    previewRequestSpeechAt = captureLastSpeechAt;
    lastPreviewAt = now;
    if (forPause) previewPauseCheckedAt = captureLastSpeechAt;
    pendingPreviewId = ++previewSeq;
    activeWorker.worker.postMessage({type: 'capture-preview', sessionId, requestId: pendingPreviewId, forPause});
  };

  const clearTimers = () => {
    if (tickTimer) { clearInterval(tickTimer); tickTimer = 0; }
    if (wakeInitTimer) { clearTimeout(wakeInitTimer); wakeInitTimer = 0; }
    if (wakeCheckTimer) { clearTimeout(wakeCheckTimer); wakeCheckTimer = 0; }
  };

  const releaseAudio = () => {
    clearTimers();
    if (detachResume) { detachResume(); detachResume = null; }
    if (worklet) {
      try { worklet.port.postMessage({type: 'stop'}); worklet.port.onmessage = null; worklet.disconnect(); } catch { /* ignore */ }
      worklet = null;
    }
    if (sourceNode) {
      try { sourceNode.disconnect(); } catch { /* ignore */ }
      sourceNode = null;
    }
    if (silentGain) {
      try { silentGain.disconnect(); } catch { /* ignore */ }
      silentGain = null;
    }
    if (stream) {
      stream.getTracks().forEach(track => { track.onended = null; track.stop(); });
      stream = null;
    }
    if (context) {
      void context.close().catch(() => undefined);
      context = null;
    }
  };

  const resetStandby = () => {
    speechFrames = 0;
    speechStartedAt = 0;
    lastSpeechAt = 0;
    lastContinuousCheckAt = 0;
    checking = false;
    pendingRequestId = 0;
    postCheckSpeech = [];
    standbyFrames = [];
    activeWorker?.worker.postMessage({type: 'wake-clear'});
  };

  const returnToStandby = () => {
    if (tickTimer) { clearInterval(tickTimer); tickTimer = 0; }
    capturing = false;
    finishing = false;
    singleBreath = false;
    commandHeard = false;
    previewInFlight = false;
    previewForPause = false;
    previewPauseCheckedAt = 0;
    lastPreviewAt = 0;
    pendingPreviewId = 0;
    speechStream?.close();
    speechStream = null;
    streamHasText = false;
    activeWorker?.worker.postMessage({type: 'capture-cancel'});
    activeWorker?.worker.postMessage({type: 'wake-mode', active: true});
    resetStandby();
  };

  const finishCapture = () => {
    if (closed || !capturing || finishing) return;
    if (!commandHeard && !singleBreath) {
      returnToStandby();
      options.onCommandTimeout?.();
      return;
    }
    finishing = true;
    releaseAudio();
    const activeStream = speechStream;
    speechStream = null;
    const wasSingleBreath = singleBreath;
    if (activeStream && activeStream.isHealthy() && options.onTranscript) {
      void activeStream.commit().then(text => {
        if (closed) return;
        const trimmed = text ? text.trim() : '';
        const usable = wasSingleBreath ? stripWakePrefix(trimmed, wakePhrase()) : trimmed;
        if (usable) {
          closed = true;
          capturing = false;
          finishing = false;
          if (activeWorker) {
            activeWorker.onMessage = activeWorker.onFatal = null;
            activeWorker.worker.postMessage({type: 'capture-cancel'});
            activeWorker = null;
          }
          options.onTranscript?.(trimmed, wasSingleBreath);
          return;
        }
        if (activeWorker) {
          activeWorker.worker.postMessage({type: 'capture-stop', maxSamples: options.maxSeconds * SAMPLE_RATE});
        } else {
          closed = true;
          options.onEnded();
        }
      });
      return;
    }
    activeStream?.close();
    if (activeWorker) {
      activeWorker.worker.postMessage({type: 'capture-stop', maxSamples: options.maxSeconds * SAMPLE_RATE});
    } else {
      closed = true;
      options.onEnded();
    }
  };

  const cancel = (terminate = false) => {
    if (closed) { if (terminate) terminateVadWorker(); return; }
    closed = true;
    capturing = false;
    finishing = false;
    if (unsubReadAloud) { unsubReadAloud(); unsubReadAloud = null; }
    if (unsubTemplates) { unsubTemplates(); unsubTemplates = null; }
    speechStream?.close();
    speechStream = null;
    postCheckSpeech = [];
    standbyFrames = [];
    releaseAudio();
    if (activeWorker) {
      activeWorker.onMessage = activeWorker.onFatal = null;
      activeWorker.worker.postMessage({type: 'wake-mode', active: false});
      activeWorker.worker.postMessage({type: 'capture-cancel'});
      activeWorker = null;
    }
    if (terminate) terminateVadWorker();
  };

  const endWithReason = (reason?: string, terminate = false) => {
    if (closed) return;
    cancel(terminate);
    queueMicrotask(() => options.onEnded(reason));
  };

  const requestWakeCheck = (wasPause: boolean) => {
    if (closed || !wakeReady || !asrReady || diagEngine !== 'asr' || capturing || checking || !activeWorker) return;
    checking = true;
    checkWasPause = wasPause;
    checkedPhrase = wakePhrase();
    postCheckSpeech = [];
    pendingRequestId = ++nextRequestId;
    diagChecks++;
    if (wakeCheckTimer) clearTimeout(wakeCheckTimer);
    const reqId = pendingRequestId;
    wakeCheckTimer = window.setTimeout(() => {
      if (closed || !checking || pendingRequestId !== reqId) return;
      wakeCheckTimer = 0;
      checking = false;
      pendingRequestId = 0;
      diagLastError = 'wake check timed out';
      if (checkWasPause) resetStandby();
    }, WAKE_CHECK_TIMEOUT_MS);
    activeWorker.worker.postMessage({type: 'wake-check', sessionId, requestId: pendingRequestId, phrase: checkedPhrase});
  };

  const handleMessage = (msg: WorkerOut) => {
    if (closed) return;
    if (msg.type === 'wake-ready') {
      if (wakeInitTimer) { clearTimeout(wakeInitTimer); wakeInitTimer = 0; }
      if (!msg.ok) {
        options.onReady?.(false);
        endWithReason('Wake-word standby could not load its local model. Try again, or use /voice.', true);
        return;
      }
      wakeReady = true;
      owwReady = msg.owwReady === true;
      heyDezkReady = msg.heyDezkReady === true;
      asrReady = msg.asrReady ?? true;
      syncWakeConfig(true);
      activeWorker?.worker.postMessage({type: 'wake-mode', active: true});
      options.onReady?.(true);
      return;
    }
    if (msg.type === 'wake-spot') {
      if (msg.sessionId !== undefined && msg.sessionId !== sessionId) return;
      if (capturing || finishing) return;
      if (wakeCheckTimer) { clearTimeout(wakeCheckTimer); wakeCheckTimer = 0; }
      checking = false;
      pendingRequestId = 0;
      postCheckSpeech = [];
      diagLastScore = msg.score;
      diagLastHeard = wakePhrase();
      const now = Date.now();
      capturing = true;
      finishing = false;
      singleBreath = false;
      commandHeard = false;
      captureStartedAt = now;
      captureLastSpeechAt = now;
      previewInFlight = false;
      previewForPause = false;
      previewPauseCheckedAt = 0;
      lastPreviewAt = now;
      const afterSeq = Math.max(0, msg.seq - OWW_POST_WAKE_PRE_FRAMES);
      activeWorker?.worker.postMessage({type: 'capture-start', includePreRoll: false, useWakeFrames: false, afterSeq});
      activeWorker?.worker.postMessage({type: 'wake-mode', active: false});
      if (streamingDictationEnabled() && options.onTranscript) {
        const replay = standbyFrames.filter(f => f.seq > afterSeq);
        if (replay.length <= MAX_SINGLE_BREATH_REPLAY_FRAMES) {
          streamHasText = false;
          const opened = startSpeechStream({
            onText: preview => {
              if (closed || !capturing || finishing) return;
              const cleaned = stripWakePrefix(preview, wakePhrase());
              if (cleaned) {
                streamHasText = true;
                if (!commandHeard) { commandHeard = true; captureLastSpeechAt = Date.now(); }
                options.onPreview?.(cleaned, true);
              }
            },
            onSegmentComplete: fullText => {
              if (closed || !capturing || finishing) return;
              const cleaned = stripWakePrefix(fullText, wakePhrase());
              if (cleaned) {
                streamHasText = true;
                if (!commandHeard) { commandHeard = true; captureLastSpeechAt = Date.now(); }
                if (Date.now() - captureLastSpeechAt >= EARLY_PAUSE_MS
                    && looksCompleteUtterance(cleaned)) finishCapture();
              }
            },
            onError: () => { streamHasText = false; },
          });
          if (opened) {
            speechStream = opened;
            for (const item of replay) opened.sendAudio(item.samples);
          }
        }
      }
      standbyFrames = [];
      options.onWake();
      tickTimer = window.setInterval(() => {
        if (closed || !capturing || finishing) return;
        const t = Date.now();
        const elapsed = Math.floor((t - captureStartedAt) / 1000);
        options.onTick?.(elapsed);
        if (!commandHeard && t - captureStartedAt >= COMMAND_WAIT_MS) {
          returnToStandby();
          options.onCommandTimeout?.();
          return;
        }
        if (t - captureStartedAt >= options.maxSeconds * 1000) finishCapture();
      }, 250);
      return;
    }
    if (msg.type === 'wake-result') {
      if (msg.sessionId !== undefined && msg.sessionId !== sessionId) return;
      if (!checking) return;
      if (msg.requestId !== undefined && msg.requestId !== pendingRequestId) return;
      if (wakeCheckTimer) { clearTimeout(wakeCheckTimer); wakeCheckTimer = 0; }
      checking = false;
      pendingRequestId = 0;
      if (msg.aborted) {
        postCheckSpeech = [];
        return;
      }
      if (msg.error) diagLastError = msg.error;
      if (msg.text && msg.text.trim()) diagLastHeard = msg.text.trim();
      const afterSpeech = typeof msg.checkedEndSeq === 'number'
        ? postCheckSpeech.filter(item => typeof item.seq !== 'number' || item.seq > msg.checkedEndSeq!)
        : postCheckSpeech;
      postCheckSpeech = [];
      if (capturing) return;
      const match = matchWakePhrase(msg.text || '', checkedPhrase);
      if (match.matched) {
        const now = Date.now();
        capturing = true;
        finishing = false;
        // If the member already paused right after the wake phrase with no remainder, capture only post-wake speech
        // (including any words already spoken after checkedEndSeq while Moonshine was decoding).
        const hasRemainder = match.remainder.length > 0;
        singleBreath = !checkWasPause || hasRemainder;
        const hadPostCheckSpeech = !singleBreath && afterSpeech.length > 0;
        commandHeard = singleBreath || hadPostCheckSpeech;
        captureStartedAt = now;
        captureLastSpeechAt = hadPostCheckSpeech ? afterSpeech[afterSpeech.length - 1].at : now;
        previewInFlight = false;
        previewForPause = false;
        previewPauseCheckedAt = 0;
        lastPreviewAt = now;
        // Copy buffered wake frames (or post-wake frames spoken during decode) before disabling standby.
        const captureMsg: {type: 'capture-start'; includePreRoll: boolean; useWakeFrames: boolean; afterSeq?: number} = {
          type: 'capture-start',
          includePreRoll: false,
          useWakeFrames: singleBreath,
          ...(!singleBreath && typeof msg.checkedEndSeq === 'number' ? {afterSeq: msg.checkedEndSeq} : {}),
        };
        activeWorker?.worker.postMessage(captureMsg);
        activeWorker?.worker.postMessage({type: 'wake-mode', active: false});
        const willFinishNow = checkWasPause && hasRemainder;
        if (!willFinishNow && streamingDictationEnabled() && options.onTranscript) {
          const replay = !singleBreath
            ? (typeof msg.checkedEndSeq === 'number' ? standbyFrames.filter(f => f.seq > msg.checkedEndSeq!) : [])
            : (typeof msg.startSeq === 'number' ? standbyFrames.filter(f => f.seq >= msg.startSeq!) : standbyFrames.slice());
          if (replay.length <= MAX_SINGLE_BREATH_REPLAY_FRAMES) {
            streamHasText = false;
            const opened = startSpeechStream({
              onText: preview => {
                if (closed || !capturing || finishing) return;
                const cleaned = singleBreath ? stripWakePrefix(preview, wakePhrase()) : preview.trim();
                if (cleaned) { streamHasText = true; options.onPreview?.(cleaned, true); }
              },
              onSegmentComplete: fullText => {
                if (closed || !capturing || finishing) return;
                const cleaned = singleBreath ? stripWakePrefix(fullText, wakePhrase()) : fullText.trim();
                if (cleaned) {
                  streamHasText = true;
                  if (commandHeard && Date.now() - captureLastSpeechAt >= EARLY_PAUSE_MS
                      && looksCompleteUtterance(cleaned)) finishCapture();
                }
              },
              onError: () => { streamHasText = false; },
            });
            if (opened) {
              speechStream = opened;
              for (const item of replay) opened.sendAudio(item.samples);
            }
          }
        }
        standbyFrames = [];
        options.onWake();
        if (hasRemainder) options.onPreview?.(match.remainder);
        if (willFinishNow) {
          finishCapture();
          return;
        }
        tickTimer = window.setInterval(() => {
          if (closed || !capturing || finishing) return;
          const t = Date.now();
          const elapsed = Math.floor((t - captureStartedAt) / 1000);
          options.onTick?.(elapsed);
          if (!commandHeard && t - captureStartedAt >= COMMAND_WAIT_MS) {
            returnToStandby();
            options.onCommandTimeout?.();
            return;
          }
          if (t - captureStartedAt >= options.maxSeconds * 1000) finishCapture();
        }, 250);
      } else if (checkWasPause) {
        if (typeof msg.checkedEndSeq === 'number') {
          activeWorker?.worker.postMessage({type: 'wake-clear', upToSeq: msg.checkedEndSeq});
          standbyFrames = standbyFrames.filter(f => f.seq > msg.checkedEndSeq!);
        } else {
          activeWorker?.worker.postMessage({type: 'wake-clear'});
          standbyFrames = [];
        }
        if (afterSpeech.length > 0) {
          speechFrames = afterSpeech.length;
          speechStartedAt = afterSpeech[0].at;
          lastSpeechAt = afterSpeech[afterSpeech.length - 1].at;
          lastContinuousCheckAt = 0;
        } else {
          speechFrames = 0;
          speechStartedAt = 0;
          lastSpeechAt = 0;
          lastContinuousCheckAt = 0;
        }
      }
      return;
    }
    if (msg.type === 'wav') {
      if (msg.sessionId !== undefined && msg.sessionId !== sessionId) return;
      const wasSingleBreath = singleBreath;
      closed = true;
      capturing = false;
      finishing = false;
      if (activeWorker) { activeWorker.onMessage = activeWorker.onFatal = null; activeWorker = null; }
      const blob = new Blob([msg.buffer], {type: 'audio/wav'});
      options.onClip(blob, Math.min(options.maxSeconds, Math.max(0.1, msg.seconds)), wasSingleBreath);
      return;
    }
    if (msg.type === 'capture-preview-result') {
      if (msg.sessionId !== undefined && msg.sessionId !== sessionId) return;
      if (msg.requestId !== undefined && msg.requestId !== pendingPreviewId) return;
      const wasPauseCheck = previewForPause;
      const speechAtRequest = previewRequestSpeechAt;
      previewInFlight = false;
      previewForPause = false;
      if (!capturing || finishing) return;
      const raw = (msg.text || '').trim();
      const preview = singleBreath ? stripWakePrefix(raw, wakePhrase()) : raw;
      if (preview && !(streamHasText && speechStream?.isHealthy())) options.onPreview?.(preview);
      if (wasPauseCheck && !msg.resumed && commandHeard && captureLastSpeechAt === speechAtRequest
          && Date.now() - captureLastSpeechAt >= EARLY_PAUSE_MS && looksCompleteUtterance(preview)) {
        finishCapture();
      }
      return;
    }
    if (msg.type !== 'prob') return;
    if (msg.sessionId !== undefined && msg.sessionId !== sessionId) return;
    diagNeural = msg.neural;
    if (msg.rms > diagMaxRms) diagMaxRms = msg.rms;
    if (msg.p > diagMaxProb) diagMaxProb = msg.p;
    const now = Date.now();
    if (!capturing) {
      if (!wakeReady) return;
      if (diagEngine !== 'asr') return;
      const isSpeech = msg.neural ? msg.p >= SPEECH_PROB : msg.rms >= FALLBACK_RMS;
      if (isSpeech) {
        if (checking) {
          postCheckSpeech.push({seq: msg.seq, at: now});
          if (postCheckSpeech.length > MAX_STANDBY_STREAM_FRAMES) postCheckSpeech.shift();
        }
        if (speechFrames === 0) { speechStartedAt = now; lastContinuousCheckAt = 0; }
        speechFrames++;
        lastSpeechAt = now;
        if (speechFrames >= MIN_SPEECH_FRAMES && now - speechStartedAt >= CONTINUOUS_CHECK_MS
            && now - lastContinuousCheckAt >= CONTINUOUS_CHECK_MS) {
          lastContinuousCheckAt = now;
          requestWakeCheck(false);
        }
      } else if (speechFrames > 0) {
        if (now - lastSpeechAt >= PAUSE_CHECK_MS) {
          if (speechFrames >= MIN_SPEECH_FRAMES) requestWakeCheck(true);
          else resetStandby();
        }
      }
      return;
    }
    if (finishing) return;
    const stillSpeaking = msg.neural ? msg.p >= CAPTURE_SPEECH_PROB : msg.rms >= FALLBACK_CAPTURE_RMS;
    if (stillSpeaking) {
      commandHeard = true;
      captureLastSpeechAt = now;
      if (!(streamHasText && speechStream?.isHealthy()) && now - lastPreviewAt >= PREVIEW_INTERVAL_MS && now - captureStartedAt >= 400) {
        requestCapturePreview(false, now);
      }
    }
    if (!commandHeard) {
      if (now - captureStartedAt >= COMMAND_WAIT_MS) {
        returnToStandby();
        options.onCommandTimeout?.();
      }
      return;
    }
    if (!stillSpeaking && speechStream && speechStream.isHealthy() && streamHasText) {
      const streamText = singleBreath ? stripWakePrefix(speechStream.currentText(), wakePhrase()) : speechStream.currentText();
      if (now - captureLastSpeechAt >= EARLY_PAUSE_MS && pauseSeconds() * 1000 > EARLY_PAUSE_MS
          && looksCompleteUtterance(streamText)) {
        finishCapture();
      }
    } else if (!stillSpeaking && now - captureLastSpeechAt >= EARLY_PAUSE_MS && pauseSeconds() * 1000 > EARLY_PAUSE_MS
        && previewPauseCheckedAt !== captureLastSpeechAt) {
      requestCapturePreview(true, now);
    }
    if (now - captureLastSpeechAt >= pauseSeconds() * 1000 || now - captureStartedAt >= options.maxSeconds * 1000) {
      finishCapture();
    }
  };

  void (async () => {
    const workerHandle = ensureVadWorker();
    if (!workerHandle) { endWithReason('This browser cannot run local wake-word standby.'); return; }
    if (closed) return;
    let mediaStream: MediaStream;
    try {
      // Keep echoCancellation on so speaker playback does not false-wake, but disable noiseSuppression
      // because WebRTC NS attenuates the unvoiced /h/ onset in "Hey", turning "Hey Dezk" into "A desk".
      mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: {echoCancellation: true, noiseSuppression: false, autoGainControl: true},
      });
    } catch {
      endWithReason('The microphone is blocked. Allow it in your browser settings, or type your message.');
      return;
    }
    if (closed) { mediaStream.getTracks().forEach(t => t.stop()); return; }
    stream = mediaStream;
    // ADR 0312: revoking microphone permission stops all tracks and terminates the worker immediately.
    for (const track of mediaStream.getTracks()) {
      track.onended = () => {
        if (!closed) endWithReason('Wake-word standby is off: microphone access ended.', true);
      };
    }
    let audioCtx: AudioContext;
    let node: AudioWorkletNode;
    try {
      audioCtx = new AudioContext();
      context = audioCtx;
      detachResume = attachAudioResume(audioCtx, suspended => {
        if (!closed) options.onAudioState?.(suspended);
      });
      await audioCtx.audioWorklet.addModule(vadWorkletUrl());
      if (closed) { releaseAudio(); return; }
      node = new AudioWorkletNode(audioCtx, 'dezk-vad-capture', {numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1]});
      worklet = node;
      const source = audioCtx.createMediaStreamSource(mediaStream);
      sourceNode = source;
      source.connect(node);
      if (typeof node.connect === 'function' && typeof audioCtx.createGain === 'function' && audioCtx.destination) {
        const gain = audioCtx.createGain();
        if (gain.gain) gain.gain.value = 0;
        node.connect(gain);
        gain.connect(audioCtx.destination);
        silentGain = gain;
      }
    } catch {
      endWithReason('Wake-word standby could not start audio capture.', true);
      return;
    }
    const ready = await workerHandle.ready;
    if (closed) { releaseAudio(); return; }
    if (ready === null) { endWithReason('Wake-word standby could not start its local worker.', true); return; }
    activeWorker = workerHandle;
    unsubReadAloud = subscribeReadAloud(() => syncWakeConfig());
    unsubTemplates = subscribeWakeTemplates(() => syncWakeConfig(true));
    workerHandle.worker.postMessage({type: 'reset', sessionId});
    workerHandle.onMessage = handleMessage;
    workerHandle.onFatal = () => endWithReason('Wake-word standby stopped unexpectedly.', true);
    wakeInitTimer = window.setTimeout(() => {
      if (!closed && !wakeReady) endWithReason('Wake-word standby timed out loading its local model.', true);
    }, WAKE_INIT_TIMEOUT_MS);
    workerHandle.worker.postMessage({type: 'wake-init', baseUrl: vadDirUrl(), activate: true});
    node.port.onmessage = (event: MessageEvent<Float32Array>) => {
      if (closed || finishing || !activeWorker) return;
      const frame = event.data;
      if (frame instanceof Float32Array && frame.length > 0) {
        diagFrames++;
        const seq = ++sentFrameSeq;
        if (capturing) {
          if (speechStream && speechStream.isHealthy()) speechStream.sendAudio(frame);
        } else if (streamingDictationEnabled()) {
          standbyFrames.push({seq, samples: frame.slice()});
          if (standbyFrames.length > MAX_STANDBY_STREAM_FRAMES) standbyFrames.shift();
        }
        activeWorker.worker.postMessage({type: 'frame', samples: frame, seq}, [frame.buffer]);
      }
    };
  })();

  return {
    isCapturing: () => capturing,
    finishCapture,
    diagnostics: () => ({
      audioState: context?.state || 'none',
      ready: wakeReady,
      neural: diagNeural,
      engine: diagEngine,
      lastScore: diagLastScore,
      frames: diagFrames,
      maxRms: diagMaxRms,
      maxProb: diagMaxProb,
      checks: diagChecks,
      lastHeard: diagLastHeard,
      lastError: diagLastError,
    }),
    cancel,
  };
}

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

/* Guided 3-sample local enrollment for any custom wake phrase using openWakeWord's speech-embedding
 * ONNX model. Audio and extracted embeddings never leave the browser. */
export function startWakeEnrollment(rawPhrase: string, options: WakeEnrollOptions): WakeEnrollSession {
  const phrase = normalizeWakePhrase(rawPhrase);
  const sessionId = nextVadSessionId();
  let closed = false;
  let ready = false;
  let extracting = false;
  let speechFrames = 0;
  let speechStartedAt = 0;
  let lastSpeechAt = 0;
  let nextReqId = 0;
  let pendingReqId = 0;
  let stream: MediaStream | null = null;
  let context: AudioContext | null = null;
  let sourceNode: MediaStreamAudioSourceNode | null = null;
  let silentGain: GainNode | null = null;
  let worklet: AudioWorkletNode | null = null;
  let activeWorker: WorkerHandle | null = null;
  let initTimer = 0;
  let idleTimer = 0;
  let detachResume: (() => void) | null = null;
  const templates: Float32Array[] = [];

  const clearTimers = () => {
    if (initTimer) { clearTimeout(initTimer); initTimer = 0; }
    if (idleTimer) { clearTimeout(idleTimer); idleTimer = 0; }
  };

  const releaseAudio = () => {
    clearTimers();
    if (detachResume) { detachResume(); detachResume = null; }
    if (worklet) {
      try { worklet.port.postMessage({type: 'stop'}); worklet.port.onmessage = null; worklet.disconnect(); } catch { /* ignore */ }
      worklet = null;
    }
    if (sourceNode) { try { sourceNode.disconnect(); } catch { /* ignore */ } sourceNode = null; }
    if (silentGain) { try { silentGain.disconnect(); } catch { /* ignore */ } silentGain = null; }
    if (stream) { stream.getTracks().forEach(t => { t.onended = null; t.stop(); }); stream = null; }
    if (context) { void context.close().catch(() => undefined); context = null; }
  };

  const cleanup = () => {
    if (closed) return;
    closed = true;
    releaseAudio();
    if (activeWorker) {
      activeWorker.onMessage = activeWorker.onFatal = null;
      activeWorker.worker.postMessage({type: 'wake-mode', active: false});
      activeWorker.worker.postMessage({type: 'wake-clear'});
      activeWorker = null;
    }
  };

  const failWith = (reason?: string) => {
    if (closed) return;
    cleanup();
    queueMicrotask(() => options.onEnded(reason));
  };

  const armIdleTimeout = () => {
    if (idleTimer) clearTimeout(idleTimer);
    idleTimer = window.setTimeout(() => {
      failWith('Wake-phrase training timed out. Try again when ready.');
    }, ENROLL_TIMEOUT_MS);
  };

  const requestExtract = () => {
    if (closed || !ready || extracting || !activeWorker) return;
    extracting = true;
    speechFrames = 0;
    speechStartedAt = 0;
    lastSpeechAt = 0;
    pendingReqId = ++nextReqId;
    activeWorker.worker.postMessage({type: 'wake-enroll-extract', sessionId, requestId: pendingReqId});
  };

  const handleMessage = (msg: WorkerOut) => {
    if (closed) return;
    if (msg.type === 'wake-ready') {
      if (initTimer) { clearTimeout(initTimer); initTimer = 0; }
      if (!msg.ok || !msg.owwReady) {
        failWith('Local speech-embedding model could not load for phrase training.');
        return;
      }
      ready = true;
      activeWorker?.worker.postMessage({type: 'wake-config', mode: 'asr'});
      activeWorker?.worker.postMessage({type: 'wake-mode', active: true});
      armIdleTimeout();
      options.onReady?.();
      return;
    }
    if (msg.type === 'wake-enroll-result') {
      if (msg.sessionId !== undefined && msg.sessionId !== sessionId) return;
      if (!extracting || (msg.requestId !== undefined && msg.requestId !== pendingReqId)) return;
      extracting = false;
      pendingReqId = 0;
      armIdleTimeout();
      if (!msg.ok || !Array.isArray(msg.template) || msg.template.length !== TEMPLATE_LENGTH) {
        options.onRetry?.(msg.reason || 'Could not hear that sample clearly. Say the phrase again.');
        return;
      }
      templates.push(Float32Array.from(msg.template));
      options.onSample?.(templates.length, REQUIRED_ENROLL_SAMPLES);
      if (templates.length >= REQUIRED_ENROLL_SAMPLES) {
        const saved = saveWakeTemplates(phrase, templates);
        cleanup();
        if (saved) queueMicrotask(() => options.onDone(phrase, templates.length));
        else queueMicrotask(() => options.onEnded('Could not save wake-phrase samples in this browser.'));
      }
      return;
    }
    if (msg.type !== 'prob' || !ready || extracting) return;
    if (msg.sessionId !== undefined && msg.sessionId !== sessionId) return;
    const now = Date.now();
    const isSpeech = msg.neural ? msg.p >= SPEECH_PROB : msg.rms >= FALLBACK_RMS;
    if (isSpeech) {
      if (speechFrames === 0) speechStartedAt = now;
      speechFrames++;
      lastSpeechAt = now;
      if (now - speechStartedAt >= ENROLL_MAX_BURST_MS) requestExtract();
    } else if (speechFrames > 0 && now - lastSpeechAt >= ENROLL_PAUSE_MS) {
      if (speechFrames >= ENROLL_MIN_SPEECH_FRAMES) {
        requestExtract();
      } else {
        speechFrames = 0;
        speechStartedAt = 0;
        lastSpeechAt = 0;
        activeWorker?.worker.postMessage({type: 'wake-clear'});
      }
    }
  };

  void (async () => {
    if (!phrase) { failWith('Choose a wake phrase before training.'); return; }
    const workerHandle = ensureVadWorker();
    if (!workerHandle) { failWith('This browser cannot run local wake-phrase training.'); return; }
    if (closed) return;
    let mediaStream: MediaStream;
    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: {echoCancellation: true, noiseSuppression: false, autoGainControl: true},
      });
    } catch {
      failWith('The microphone is blocked. Allow it in your browser settings.');
      return;
    }
    if (closed) { mediaStream.getTracks().forEach(t => t.stop()); return; }
    stream = mediaStream;
    for (const track of mediaStream.getTracks()) {
      track.onended = () => { if (!closed) failWith('Training stopped: microphone access ended.'); };
    }
    try {
      const audioCtx = new AudioContext();
      context = audioCtx;
      detachResume = attachAudioResume(audioCtx);
      await audioCtx.audioWorklet.addModule(vadWorkletUrl());
      if (closed) { releaseAudio(); return; }
      const node = new AudioWorkletNode(audioCtx, 'dezk-vad-capture', {numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1]});
      worklet = node;
      const source = audioCtx.createMediaStreamSource(mediaStream);
      sourceNode = source;
      source.connect(node);
      if (typeof node.connect === 'function' && typeof audioCtx.createGain === 'function' && audioCtx.destination) {
        const gain = audioCtx.createGain();
        if (gain.gain) gain.gain.value = 0;
        node.connect(gain);
        gain.connect(audioCtx.destination);
        silentGain = gain;
      }
      const workerReady = await workerHandle.ready;
      if (closed) { releaseAudio(); return; }
      if (workerReady === null) { failWith('Could not start local speech worker.'); return; }
      activeWorker = workerHandle;
      workerHandle.worker.postMessage({type: 'reset', sessionId});
      workerHandle.onMessage = handleMessage;
      workerHandle.onFatal = () => failWith('Local speech worker stopped unexpectedly.');
      initTimer = window.setTimeout(() => {
        if (!closed && !ready) failWith('Timed out loading local speech-embedding model.');
      }, WAKE_INIT_TIMEOUT_MS);
      workerHandle.worker.postMessage({type: 'wake-init', baseUrl: vadDirUrl(), activate: true});
      node.port.onmessage = (event: MessageEvent<Float32Array>) => {
        if (closed || !activeWorker) return;
        const frame = event.data;
        if (frame instanceof Float32Array && frame.length > 0) {
          activeWorker.worker.postMessage({type: 'frame', samples: frame}, [frame.buffer]);
        }
      };
    } catch {
      failWith('Could not start microphone capture for wake-phrase training.');
    }
  })();

  return {cancel: cleanup};
}
