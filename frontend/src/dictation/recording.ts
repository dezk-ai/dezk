/* Microphone capture, MediaRecorder lifecycle, and live streaming session coordination. */
import {holdReading, noSpeechSeconds, stopReading} from '../read-aloud';
import {EARLY_PAUSE_MS, looksCompleteUtterance} from '../speech-endpoint';
import {startSpeechStream, streamingDictationEnabled} from '../speech-stream';
import {bargeInSupported} from '../vad-worker-client';
import {attachCaptureWorklet, attachVoiceMeter} from './audio-meter';
import {readMicProcessingSettings, resetMicLevel} from './mic-level';
import {
  MAX_SECONDS, MIN_SECONDS, TYPES,
  dictationState, formatDuration, returnToWakeStandby, setVoiceMode,
} from './state';
import type {CaptureSession, DictationUiState, MicRefs, RecordingActions} from './types';

export async function startRecordingSession(
  auto: boolean,
  disabled: boolean,
  phase: DictationUiState['phase'],
  refs: MicRefs,
  actions: RecordingActions,
) {
  if (refs.recorder.current || refs.barge.current?.isCapturing() || refs.wake.current?.isCapturing() || disabled || phase === 'sending') return;
  actions.cancelBarge();
  actions.cancelWake(false);
  // A new recording stops a send that waits: its words stay in the box, and the new words join them for Send.
  actions.stopWaiting();
  const mine = ++refs.press.current;
  refs.held.current = true;
  refs.listening.current = auto; refs.drop.current = false; dictationState.ended = '';
  refs.origin.current = refs.shown.current;
  stopReading();
  holdReading(true);
  let stream: MediaStream;
  try { stream = await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true}}); }
  catch {
    if (refs.press.current !== mine) return;
    refs.held.current = false;
    holdReading(false);
    actions.setState({phase: 'notice', error: true, text: 'The microphone is blocked. Allow it in your browser settings, or type your message.'});
    if (auto) setVoiceMode(false);
    return;
  }
  // A newer press took over, or this press ended before the microphone opened, or voice mode ended or the page went
  // to the background while the browser asked: its stream closes at once.
  if (refs.press.current !== mine || !refs.held.current || refs.recorder.current || (auto && (!dictationState.mode || document.hidden))) {
    stream.getTracks().forEach(track => track.stop());
    if (refs.press.current === mine && !refs.recorder.current) holdReading(false);
    return;
  }
  dictationState.micProcessing = readMicProcessingSettings(stream);
  // Voice mode measures the level before it records; without a meter it closes the microphone and ends.
  // Manual dictation only opens an AudioContext when streaming dictation is offered by the company.
  let context: AudioContext | null = null, analyser: AnalyserNode | null = null, mediaSource: MediaStreamAudioSourceNode | null = null;
  if (auto) {
    try {
      context = new AudioContext(); analyser = context.createAnalyser();
      if (context.state === 'suspended') void context.resume().catch(() => {});
      mediaSource = context.createMediaStreamSource(stream);
      mediaSource.connect(analyser);
    } catch {
      stream.getTracks().forEach(track => track.stop());
      void context?.close().catch(() => {});
      if (refs.press.current === mine) holdReading(false);
      refs.held.current = false; refs.listening.current = false;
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
      context = null; mediaSource = null;
    }
  }
  // A recorder that cannot be made or started closes the microphone and its meter, and says so.
  const failed = () => {
    resetMicLevel();
    if (!auto) dictationState.micProcessing = null;
    stream.getTracks().forEach(track => track.stop());
    void context?.close().catch(() => {});
    refs.recorder.current = null; refs.held.current = false; refs.listening.current = false;
    if (refs.press.current === mine) holdReading(false);
    const text = 'The microphone could not start recording. Try again, or type your message.';
    if (auto) setVoiceMode(false, 'Voice mode is off: ' + text.charAt(0).toLowerCase() + text.slice(1));
    else actions.setState({phase: 'notice', error: true, text});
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
      const ctx = cap.context; cap.context = null;
      void ctx.close().catch(() => {});
    }
  };
  const openLiveStream = () => {
    if (cap.streamClosed || cap.speechStream || !streamingDictationEnabled()) return;
    const session = startSpeechStream({
      onReady: () => {
        if (cap.streamClosed || refs.recorder.current !== media) return;
        actions.setState(current => current.phase === 'recording' ? {...current, live: true} : current);
      },
      onText: preview => {
        if (cap.streamClosed || refs.recorder.current !== media) return;
        cap.streamHasText = true;
        actions.setState(current => current.phase === 'recording' ? {...current, preview, live: true} : current);
      },
      onSegmentComplete: fullText => {
        if (cap.streamClosed || refs.recorder.current !== media) return;
        cap.streamHasText = true;
        if (auto && cap.heard && Date.now() - cap.loud >= EARLY_PAUSE_MS && looksCompleteUtterance(fullText)) actions.stop();
      },
      onError: () => {
        if (cap.streamClosed || refs.recorder.current !== media) return;
        cap.streamHasText = false;
        actions.setState(current => current.phase === 'recording' ? {...current, live: false} : current);
      },
    });
    if (!session) return;
    cap.speechStream = session;
    for (const frame of cap.streamPreRoll) session.sendAudio(frame);
    cap.streamPreRoll = [];
  };
  media.onstop = () => {
    const activeStream = cap.speechStream;
    cap.speechStream = null;
    cleanupStream();
    stream.getTracks().forEach(track => track.stop());
    actions.closeMeter();
    resetMicLevel();
    if (!auto || !dictationState.mode) dictationState.micProcessing = null;
    if (refs.press.current === mine) holdReading(false);
    const seconds = (Date.now() - refs.started.current) / 1000;
    refs.recorder.current = null;
    // The member moved to another draft while recording, or turned voice mode off: nothing is sent.
    refs.listening.current = false;
    if (refs.origin.current !== refs.shown.current || refs.drop.current) {
      activeStream?.close();
      refs.drop.current = false; actions.setState({phase: 'idle'}); return;
    }
    // Voice mode sends no recording without speech; the configured idle timeout ends voice mode.
    if (!cap.heard) {
      activeStream?.close();
      actions.setState({phase: 'idle'});
      const timeoutSeconds = noSpeechSeconds();
      if (dictationState.mode && seconds * 1000 >= timeoutSeconds * 1000 - 250) {
        if (!returnToWakeStandby()) {
          setVoiceMode(false, `Voice mode is off: no speech for ${formatDuration(timeoutSeconds)}.`);
        }
      }
      return;
    }
    if (seconds < MIN_SECONDS) {
      activeStream?.close();
      actions.setState({phase: 'notice', error: false, text: 'Recording was too short. Click the microphone, speak, and click again to stop.'});
      return;
    }
    const blob = new Blob(parts, {type: media.mimeType || type});
    if (activeStream && activeStream.isHealthy()) {
      actions.setState({phase: 'sending'});
      void activeStream.commit().then(streamText => {
        if (refs.origin.current !== refs.shown.current) { actions.setState({phase: 'idle'}); return; }
        if (streamText && streamText.trim()) actions.deliverTranscript(streamText, auto);
        else actions.submitClip(blob, seconds, auto);
      });
      return;
    }
    activeStream?.close();
    actions.submitClip(blob, seconds, auto);
  };
  try { media.start(); }
  catch { failed(); return; }
  refs.recorder.current = media;
  refs.started.current = Date.now();
  if (!auto) refs.latest.current.onWarmup?.();
  actions.setState({phase: 'recording', seconds: 0});
  // Shared 16 kHz capture worklet fans each frame out to both the Realtime WebSocket stream (if enabled)
  // and local Moonshine preview (when loaded) so words appear immediately even mid-sentence.
  const wantCaptureWorklet = Boolean(context && mediaSource && bargeInSupported()
    && (streamingDictationEnabled() || (analyser && dictationState.wakeAllowed)));
  if (wantCaptureWorklet && context && mediaSource) {
    if (!auto && streamingDictationEnabled()) openLiveStream();
    attachCaptureWorklet(context, mediaSource, media, auto, cap, refs, cleanupStream);
  }
  if (context && analyser) {
    attachVoiceMeter(context, analyser, mediaSource, media, cap, refs, actions, openLiveStream);
  }
  refs.timer.current = window.setInterval(() => {
    const seconds = (Date.now() - refs.started.current) / 1000;
    if (seconds >= MAX_SECONDS) actions.stop();
    else actions.setState(current => current.phase === 'recording' ? {...current, seconds: Math.floor(seconds)} : current);
  }, 250);
}
