/* Microphone capture, MediaRecorder lifecycle, and live streaming session coordination. */
import {holdReading, noSpeechSeconds, stopReading} from '../read-aloud';
import {EARLY_PAUSE_MS, looksCompleteUtterance} from '../speech-endpoint';
import {startSpeechStream, streamingDictationEnabled} from '../speech-stream';
import {showToast} from '../toast';
import {bargeInSupported, warmLocalStt} from '../vad-worker-client';
import {attachCaptureWorklet, attachVoiceMeter} from './audio-meter';
import {readMicProcessingSettings, resetMicLevel} from './mic-level';
import {
  MAX_SECONDS, MIN_SECONDS, TYPES,
  clearDictationNotice, formatDuration, getVoiceSnapshot, returnToWakeStandby, setLastVoiceError, setVoiceMode,
} from './store';
import type {CaptureSession, RecorderHandle, RecordingRuntime} from './types';

export async function startRecordingSession(params: {
  auto: boolean;
  disabled: boolean;
  mine: number;
  runtime: RecordingRuntime;
}) {
  const {auto, disabled, mine, runtime} = params;
  const snapshot = getVoiceSnapshot();
  if (runtime.currentMedia() || runtime.hasActiveMonitor() || disabled || snapshot.ui.phase === 'sending') return;
  runtime.setUi({phase: 'opening', source: auto ? 'auto' : 'ptt'});
  if (auto) stopReading();
  else holdReading(true, true);

  let stream: MediaStream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true}});
  } catch {
    if (!runtime.isCurrentPress(mine)) return;
    runtime.setHeld(false);
    if (!auto) holdReading(false);
    const text = 'The microphone is blocked. Allow it in your browser settings, or type your message.';
    setLastVoiceError(text);
    runtime.setUi({phase: 'idle'});
    showToast(text, {tone: 'error', dedupeKey: 'dictation'});
    if (auto) setVoiceMode(false);
    return;
  }

  // A newer press took over, or this press ended before the microphone opened, or voice mode ended or the page went
  // to the background while the browser asked: its stream closes at once.
  const latest = getVoiceSnapshot();
  if (!runtime.isCurrentPress(mine) || !runtime.draftMatchesOrigin() || runtime.isDropped()
      || runtime.currentMedia() || (auto && (latest.mode !== 'handsfree' || document.hidden))) {
    stream.getTracks().forEach(track => track.stop());
    if (runtime.isCurrentPress(mine) && !runtime.currentMedia()) {
      runtime.setUi(cur => cur.phase === 'opening' ? {phase: 'idle'} : cur);
      if (!auto) holdReading(false);
    }
    return;
  }
  runtime.setMicProcessing?.(readMicProcessingSettings(stream));
  // Start warming TinyASR while the member speaks their first sentence so the first local
  // dictation in a new chat does not wait for the full model load after recording stops.
  if (latest.engine === 'local') warmLocalStt();

  // Voice mode measures the level before it records; without a meter it closes the microphone and ends.
  // Manual dictation only opens an AudioContext when streaming dictation is offered by the company.
  let context: AudioContext | null = null, analyser: AnalyserNode | null = null, mediaSource: MediaStreamAudioSourceNode | null = null;
  if (auto) {
    try {
      context = new AudioContext();
      analyser = context.createAnalyser();
      if (context.state === 'suspended') void context.resume().catch(() => {});
      mediaSource = context.createMediaStreamSource(stream);
      mediaSource.connect(analyser);
    } catch {
      stream.getTracks().forEach(track => track.stop());
      void context?.close().catch(() => {});
      runtime.setHeld(false);
      runtime.setUi({phase: 'idle'});
      setVoiceMode(false, 'Voice mode is off: this browser could not measure the microphone. Hold Talk to dictate.');
      return;
    }
  } else if (streamingDictationEnabled() && bargeInSupported()) {
    try {
      context = new AudioContext();
      if (context.state === 'suspended') void context.resume().catch(() => {});
      mediaSource = context.createMediaStreamSource(stream);
    } catch {
      void context?.close().catch(() => {});
      context = null;
      mediaSource = null;
    }
  }

  // A recorder that cannot be made or started closes the microphone and its meter, and says so.
  const failed = () => {
    resetMicLevel();
    if (!auto) runtime.setMicProcessing?.(null);
    stream.getTracks().forEach(track => track.stop());
    void context?.close().catch(() => {});
    runtime.setRecorder(null);
    runtime.setHeld(false);
    const text = 'The microphone could not start recording. Try again, or type your message.';
    setLastVoiceError(text);
    if (auto) {
      runtime.setUi({phase: 'idle'});
      setVoiceMode(false, 'Voice mode is off: ' + text.charAt(0).toLowerCase() + text.slice(1));
    } else {
      runtime.setUi({phase: 'idle'});
      showToast(text, {tone: 'error', dedupeKey: 'dictation'});
      holdReading(false);
    }
  };

  const type = TYPES.find(item => MediaRecorder.isTypeSupported(item))!;
  let media: MediaRecorder;
  try { media = new MediaRecorder(stream, {mimeType: type}); }
  catch { failed(); return; }

  const parts: Blob[] = [];
  media.ondataavailable = event => { if (event.data.size) parts.push(event.data); };
  const cap: CaptureSession = {
    heard: !auto, loud: 0, speechStream: null, streamHasText: false,
    captureWorklet: null, captureGain: null, previewWorker: null, streamPreRoll: [], streamClosed: false, context,
  };
  const cleanupStream = () => {
    cap.streamClosed = true;
    cap.streamPreRoll = [];
    if (cap.captureWorklet) {
      try { cap.captureWorklet.port.postMessage({type: 'stop'}); cap.captureWorklet.port.onmessage = null; cap.captureWorklet.disconnect(); } catch { /* ignore */ }
      cap.captureWorklet = null;
    }
    if (cap.captureGain) {
      try { cap.captureGain.disconnect(); } catch { /* ignore */ }
      cap.captureGain = null;
    }
    if (!auto && cap.context) {
      const ctx = cap.context;
      cap.context = null;
      void ctx.close().catch(() => {});
    }
  };

  const openLiveStream = () => {
    if (cap.streamClosed || cap.speechStream || !streamingDictationEnabled()) return;
    const session = startSpeechStream({
      onReady: () => {
        if (cap.streamClosed || runtime.currentMedia() !== media) return;
        runtime.setUi(current => current.phase === 'recording' ? {...current, live: true} : current);
      },
      onText: preview => {
        if (cap.streamClosed || runtime.currentMedia() !== media) return;
        cap.streamHasText = true;
        runtime.setUi(current => current.phase === 'recording' ? {...current, preview, live: true} : current);
      },
      onSegmentComplete: fullText => {
        if (cap.streamClosed || runtime.currentMedia() !== media) return;
        cap.streamHasText = true;
        if (auto && cap.heard && Date.now() - cap.loud >= EARLY_PAUSE_MS && looksCompleteUtterance(fullText)) runtime.stop();
      },
      onError: () => {
        if (cap.streamClosed || runtime.currentMedia() !== media) return;
        cap.streamHasText = false;
        runtime.setUi(current => current.phase === 'recording' ? {...current, live: false} : current);
      },
    });
    if (!session) return;
    cap.speechStream = session;
    for (const frame of cap.streamPreRoll) session.sendAudio(frame);
    cap.streamPreRoll = [];
  };

  let dropped = false;
  let resumeOnDrop = true;
  const handle: RecorderHandle = {media, discard: (resume = true) => { dropped = true; resumeOnDrop = resume; }};

  media.onstop = () => {
    const activeStream = cap.speechStream;
    cap.speechStream = null;
    cleanupStream();
    stream.getTracks().forEach(track => track.stop());
    const seconds = (Date.now() - runtime.startedAt()) / 1000;
    const isCurrentRecorder = runtime.currentMedia() === media;
    const stale = !runtime.isCurrentPress(mine)
      || (Boolean(runtime.currentMedia()) && !isCurrentRecorder)
      || runtime.hasActiveMonitor();
    if (isCurrentRecorder) runtime.setRecorder(null);
    if (!stale) {
      runtime.closeMeter();
      resetMicLevel();
      if (!auto || getVoiceSnapshot().mode !== 'handsfree') runtime.setMicProcessing?.(null);
    }
    // The member moved to another draft while recording, or turned voice mode off: nothing is sent.
    if (!runtime.draftMatchesOrigin() || dropped || runtime.isDropped()) {
      activeStream?.close();
      if (!stale) {
        runtime.clearDrop();
        runtime.setUi(current => current.phase === 'recording' || current.phase === 'opening' ? {phase: 'idle'} : current);
        holdReading(false, false, resumeOnDrop);
      }
      return;
    }
    if (stale) {
      activeStream?.close();
      return;
    }
    // Voice mode sends no recording without speech; the configured idle timeout ends voice mode.
    if (!cap.heard) {
      activeStream?.close();
      runtime.setUi({phase: 'idle'});
      const timeoutSeconds = noSpeechSeconds();
      if (getVoiceSnapshot().mode === 'handsfree') {
        if (seconds * 1000 >= timeoutSeconds * 1000 - 250) {
          if (!returnToWakeStandby()) {
            setVoiceMode(false, `Voice mode is off: no speech for ${formatDuration(timeoutSeconds)}.`);
          }
        } else {
          holdReading(false);
          runtime.rearm?.();
          return;
        }
      }
      holdReading(false);
      return;
    }
    if (seconds < MIN_SECONDS) {
      activeStream?.close();
      runtime.setUi({phase: 'notice', error: false, text: 'Recording was too short. Click the microphone, speak, and click again to stop.'});
      holdReading(false);
      if (auto && getVoiceSnapshot().mode === 'handsfree') runtime.rearm?.();
      return;
    }
    const blob = new Blob(parts, {type: media.mimeType || type});
    if (activeStream && activeStream.isHealthy()) {
      runtime.setUi({phase: 'sending'});
      holdReading(false);
      void activeStream.commit().then(streamText => {
        if (!runtime.isCurrentPress(mine)) return;
        if (!runtime.draftMatchesOrigin()) { runtime.setUi({phase: 'idle'}); return; }
        if (streamText && streamText.trim()) runtime.deliverTranscript(streamText, auto);
        else runtime.submitClip(blob, seconds, auto);
      });
      return;
    }
    activeStream?.close();
    runtime.submitClip(blob, seconds, auto);
    holdReading(false);
  };

  try { media.start(); }
  catch { failed(); return; }

  clearDictationNotice();
  runtime.setRecorder(handle);
  runtime.setStartedAt(Date.now());
  if (!auto) runtime.onWarmup();
  runtime.setUi({phase: 'recording', source: auto ? 'auto' : 'ptt', seconds: 0, heard: !auto});

  // Shared 16 kHz capture worklet fans each frame out to both the Realtime WebSocket stream (if enabled)
  // and local TinyASR preview (when loaded) so words appear immediately even mid-sentence.
  const wantCaptureWorklet = Boolean(context && mediaSource && bargeInSupported()
    && (streamingDictationEnabled() || (analyser && getVoiceSnapshot().wakeAllowed)));
  if (wantCaptureWorklet && context && mediaSource) {
    if (!auto && streamingDictationEnabled()) openLiveStream();
    attachCaptureWorklet(context, mediaSource, media, auto, cap, runtime, cleanupStream);
  }
  if (context && analyser) {
    attachVoiceMeter(context, analyser, mediaSource, media, cap, runtime, openLiveStream);
  }
}
