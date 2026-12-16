/* 16 kHz capture worklet fan-out and voice-mode RMS level meter with local Moonshine live preview. */
import {noSpeechSeconds, pauseSeconds} from '../read-aloud';
import {EARLY_PAUSE_MS, PREVIEW_INTERVAL_MS, looksCompleteUtterance} from '../speech-endpoint';
import {streamingDictationEnabled} from '../speech-stream';
import {
  type WorkerOut, bargeInSupported, ensureVadWorker, ensureWakeModelLoaded, nextVadSessionId, vadWorkletUrl,
} from '../vad-worker-client';
import {reportMicLevel, resetMicLevel} from './mic-level';
import {MAX_NOISE_FLOOR, NEAR_FIELD_SPEECH_LEVEL, dictationState, voiceGateTuning} from './state';
import type {CaptureSession, MicRefs, RecordingActions} from './types';

export function attachCaptureWorklet(
  ctx: AudioContext,
  src: MediaStreamAudioSourceNode,
  media: MediaRecorder,
  auto: boolean,
  cap: CaptureSession,
  refs: MicRefs,
  cleanupStream: () => void,
) {
  void (async () => {
    try {
      await ctx.audioWorklet.addModule(vadWorkletUrl());
      if (cap.streamClosed || refs.recorder.current !== media) return;
      const node = new AudioWorkletNode(ctx, 'dezk-vad-capture', {numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1]});
      src.connect(node);
      if (typeof node.connect === 'function' && typeof ctx.createGain === 'function' && ctx.destination) {
        const gain = ctx.createGain();
        if (gain.gain) gain.gain.value = 0;
        node.connect(gain);
        gain.connect(ctx.destination);
        cap.captureGain = gain;
      }
      cap.captureWorklet = node;
      node.port.onmessage = (event: MessageEvent<Float32Array>) => {
        if (cap.streamClosed || refs.recorder.current !== media) return;
        const frame = event.data;
        if (!(frame instanceof Float32Array) || frame.length === 0) return;
        if (cap.speechStream && cap.speechStream.isHealthy()) {
          cap.speechStream.sendAudio(frame);
        } else if (auto && !cap.heard && streamingDictationEnabled()) {
          cap.streamPreRoll.push(frame);
          if (cap.streamPreRoll.length > 20) cap.streamPreRoll.shift();
        }
        if (cap.previewWorker && !(cap.streamHasText && cap.speechStream?.isHealthy())) {
          const copy = new Float32Array(frame);
          cap.previewWorker.worker.postMessage({type: 'frame', samples: copy}, [copy.buffer]);
        }
      };
    } catch {
      cleanupStream();
    }
  })();
}

const AMBIENT_INIT_POLLS = 4;

/** Tracks an adaptive ambient noise floor during idle listening and a hysteresis gate for hands-free capture. */
export function createVoiceGate(initialFloor = 0) {
  let noiseFloor = initialFloor > 0 ? Math.min(initialFloor, MAX_NOISE_FLOOR) : 0;
  let initialized = initialFloor > 0;
  let ambientPolls = 0;
  let ambientSum = 0;
  let voicedPolls = 0;
  return {
    floor(): number { return initialized ? noiseFloor : 0; },
    threshold(): number {
      const t = voiceGateTuning();
      return Math.max(t.nearFieldSpeechLevel, noiseFloor * t.speechSnrRatio + t.speechSnrMargin);
    },
    step(rms: number, heard: boolean): boolean {
      const t = voiceGateTuning();
      if (heard) {
        voicedPolls = 0;
        ambientPolls = 0;
        ambientSum = 0;
        const sustainThreshold = Math.max(t.speechLevel, noiseFloor * t.sustainSnrRatio + t.sustainSnrMargin);
        // Never raise the floor during an active utterance; only decay gently if the room quiets.
        if (initialized && rms < noiseFloor) noiseFloor += 0.1 * (rms - noiseFloor);
        return rms >= sustainThreshold;
      }
      const openThreshold = Math.max(t.nearFieldSpeechLevel, noiseFloor * t.speechSnrRatio + t.speechSnrMargin);
      if (rms >= openThreshold) {
        ambientPolls = 0;
        ambientSum = 0;
        voicedPolls += 1;
        return voicedPolls >= t.minVoicedPolls;
      }
      voicedPolls = 0;
      if (!initialized) {
        // Require sustained sub-speech samples before locking the floor so a gradual quiet onset
        // (e.g. 0.03 rising to 0.05 speech) is never mistaken for background ambient.
        if (rms > 0 && rms < NEAR_FIELD_SPEECH_LEVEL) {
          ambientPolls += 1;
          ambientSum += rms;
          if (ambientPolls >= AMBIENT_INIT_POLLS) {
            noiseFloor = Math.min(ambientSum / ambientPolls, MAX_NOISE_FLOOR);
            initialized = true;
          }
        } else {
          ambientPolls = 0;
          ambientSum = 0;
        }
        return false;
      }
      if (rms > 0 || initialized) {
        const target = Math.min(rms, MAX_NOISE_FLOOR);
        noiseFloor += (target < noiseFloor ? 0.15 : 0.08) * (target - noiseFloor);
      }
      return false;
    },
  };
}

export function attachVoiceMeter(
  context: AudioContext,
  analyser: AnalyserNode,
  mediaSource: MediaStreamAudioSourceNode | null,
  media: MediaRecorder,
  cap: CaptureSession,
  refs: MicRefs,
  actions: RecordingActions,
  openLiveStream: () => void,
) {
  // The recording ends after a pause that follows speech, or after the wait for speech.
  // Local Moonshine runs live preview every 500 ms while speaking continuously (even alongside
  // Realtime streaming, until server deltas arrive) so words always appear right away.
  const samples = new Float32Array(analyser.fftSize);
  const readRms = () => {
    analyser.getFloatTimeDomainData(samples);
    let sum = 0;
    for (const value of samples) sum += value * value;
    return Math.sqrt(sum / samples.length);
  };
  let speechStartedAt = 0;
  let clipMinRms = Number.POSITIVE_INFINITY;
  let clipMaxRms = 0;
  dictationState.lastClipFloor = 0;
  const gate = createVoiceGate(dictationState.ambientFloor);
  let previewHandler: ((msg: WorkerOut) => void) | null = null;
  let previewSessionId = 0, previewSeq = 0, pendingPreviewId = 0;
  let previewInFlight = false, previewForPause = false, previewPauseCheckedAt = 0, previewRequestSpeechAt = 0, lastPreviewAt = 0;
  let previewClosed = false;
  const cleanupPreview = () => {
    resetMicLevel();
    if (previewClosed) return;
    previewClosed = true;
    if (cap.previewWorker) {
      if (cap.previewWorker.onMessage === previewHandler) {
        cap.previewWorker.onMessage = null;
        cap.previewWorker.worker.postMessage({type: 'capture-cancel'});
      }
      cap.previewWorker = null;
      previewHandler = null;
    }
  };
  const requestPreview = (forPause: boolean, now: number) => {
    if (previewClosed || !cap.previewWorker || previewInFlight || (cap.streamHasText && cap.speechStream?.isHealthy())) return;
    previewInFlight = true;
    previewForPause = forPause;
    previewRequestSpeechAt = cap.loud;
    lastPreviewAt = now;
    if (forPause) previewPauseCheckedAt = cap.loud;
    pendingPreviewId = ++previewSeq;
    cap.previewWorker.worker.postMessage({type: 'capture-preview', sessionId: previewSessionId, requestId: pendingPreviewId, forPause});
  };
  if (mediaSource && bargeInSupported() && dictationState.wakeAllowed && !streamingDictationEnabled()) {
    void (async () => {
      try {
        const loaded = await ensureWakeModelLoaded();
        if (!loaded || previewClosed || refs.recorder.current !== media || refs.barge.current || refs.wake.current) return;
        const handle = ensureVadWorker();
        if (!handle || !handle.wakeReady || handle.onMessage) return;
        cap.previewWorker = handle;
        previewSessionId = nextVadSessionId();
        handle.worker.postMessage({type: 'reset', sessionId: previewSessionId});
        handle.worker.postMessage({type: 'capture-start', includePreRoll: false});
        const onMsg = (msg: WorkerOut) => {
          if (previewClosed || refs.recorder.current !== media || msg.type !== 'capture-preview-result') return;
          if (msg.sessionId !== undefined && msg.sessionId !== previewSessionId) return;
          if (msg.requestId !== undefined && msg.requestId !== pendingPreviewId) return;
          const wasPauseCheck = previewForPause;
          const speechAtRequest = previewRequestSpeechAt;
          previewInFlight = false;
          previewForPause = false;
          const preview = (msg.text || '').trim();
          if (preview && !(cap.streamHasText && cap.speechStream?.isHealthy())) {
            actions.setState(current => current.phase === 'recording' ? {...current, preview} : current);
          }
          if (wasPauseCheck && !msg.resumed && cap.heard && cap.loud === speechAtRequest
              && Date.now() - cap.loud >= EARLY_PAUSE_MS && looksCompleteUtterance(preview)) {
            actions.stop();
          }
        };
        previewHandler = onMsg;
        handle.onMessage = onMsg;
      } catch {
        cleanupPreview();
      }
    })();
  }
  refs.meter.current = {
    context,
    cleanup: cleanupPreview,
    poll: window.setInterval(() => {
      const now = Date.now();
      const rms = readRms();
      const active = gate.step(rms, cap.heard);
      const floor = gate.floor();
      dictationState.ambientFloor = floor;
      dictationState.noiseGateThreshold = gate.threshold();
      reportMicLevel(rms, active ? 'speech' : rms >= 0.006 ? 'noise' : 'quiet');
      if (active) {
        if (rms > clipMaxRms) clipMaxRms = rms;
        if (rms > 0 && rms < clipMinRms) clipMinRms = rms;
        dictationState.lastClipFloor = clipMaxRms <= MAX_NOISE_FLOOR && clipMinRms < Number.POSITIVE_INFINITY
          ? clipMinRms : 0;
        if (!cap.heard) {
          cap.heard = true;
          speechStartedAt = now;
          refs.latest.current.onWarmup?.();
          openLiveStream();
        }
        cap.loud = now;
      }
      if (cap.speechStream && cap.speechStream.isHealthy() && cap.streamHasText) {
        if (cap.heard && now - cap.loud >= EARLY_PAUSE_MS && pauseSeconds() * 1000 > EARLY_PAUSE_MS
            && looksCompleteUtterance(cap.speechStream.currentText())) {
          actions.stop();
        }
      } else if (cap.heard && now - cap.loud < EARLY_PAUSE_MS && now - lastPreviewAt >= PREVIEW_INTERVAL_MS && now - speechStartedAt >= 400) {
        requestPreview(false, now);
      } else if (cap.heard && now - cap.loud >= EARLY_PAUSE_MS && pauseSeconds() * 1000 > EARLY_PAUSE_MS && previewPauseCheckedAt !== cap.loud) {
        requestPreview(true, now);
      }
      if (cap.heard ? now - cap.loud >= pauseSeconds() * 1000 : now - refs.started.current >= noSpeechSeconds() * 1000) actions.stop();
    }, 100),
  };
}
