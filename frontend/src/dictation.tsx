/* ADR 0305 sections 1, 3 and 6: push-to-talk dictation in the composer.
 *
 * The member holds the microphone button (or holds Space on a desktop when no text field has focus), speaks for up to
 * 120 seconds, and releases. The browser records with MediaRecorder (WebM/Opus, or MP4/AAC where WebM is missing)
 * and sends the clip to the host route, which turns it into text with the company's own key. The text goes into the
 * composer for the member to read and edit; nothing is sent until the member presses Send.
 * A refused microphone or a failed transcription shows a plain message and keeps the typed text.
 * The button stops read-aloud before it records, so a spoken reply is never recorded into a dictation. */
import {useEffect, useRef, useState, useSyncExternalStore} from 'react';
import {pageCsrf} from './client';
import {holdReading, stopReading} from './read-aloud';

export const MAX_SECONDS = 120;
const MIN_SECONDS = 0.4;
// The recorder types in order of preference; the host takes WebM and MP4.
const TYPES = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/webm'];

let enabled = false, version = 0;
const listeners = new Set<() => void>();
const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };

/* Whether this browser can record a clip at all. */
export function dictationSupported() {
  return typeof window !== 'undefined' && typeof window.MediaRecorder !== 'undefined' && !!navigator.mediaDevices?.getUserMedia
    && TYPES.some(type => MediaRecorder.isTypeSupported(type));
}

/* The company's switch from the shell; the route checks it again. */
export function setDictation(on: boolean | undefined) {
  if (enabled === !!on) return;
  enabled = !!on; version++; listeners.forEach(listener => listener());
}

type State = {phase: 'idle'} | {phase: 'recording'; seconds: number} | {phase: 'sending'} | {phase: 'notice'; text: string; error: boolean};

async function transcribe(blob: Blob, seconds: number): Promise<string> {
  const response = await fetch('/api/speech/transcribe', {method: 'POST', credentials: 'same-origin', body: blob,
    headers: {'Content-Type': blob.type.split(';')[0], 'X-Clip-Seconds': seconds.toFixed(1), 'X-CSRFToken': pageCsrf(),
      Accept: 'application/json'}});
  const body = await response.json().catch(() => ({}));
  if (!response.ok || typeof body.text !== 'string') throw new Error(body.error || 'Dictation did not work. Try again, or type your message.');
  return body.text;
}

/* The microphone button beside Send. `onText` adds the transcript to the composer. `draft` names the draft that
 * the composer shows: when it changes (another conversation), a recording stops and its text is dropped. */
export function MicButton({disabled, draft, onText}: {disabled: boolean; draft: number; onText: (text: string) => void}) {
  useSyncExternalStore(subscribe, () => version);
  const [state, setState] = useState<State>({phase: 'idle'});
  const recorder = useRef<MediaRecorder | null>(null), started = useRef(0), timer = useRef(0), held = useRef(false);
  const shown = useRef(draft), origin = useRef(draft);
  // Each press has its own number; only the newest press may open a recorder or end the hold on read-aloud.
  const press = useRef(0);
  shown.current = draft;
  const available = enabled && dictationSupported();

  async function start() {
    if (recorder.current || disabled || state.phase === 'sending') return;
    const mine = ++press.current;
    held.current = true;
    origin.current = shown.current;
    stopReading();
    holdReading(true);
    let stream: MediaStream;
    try { stream = await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true}}); }
    catch {
      if (press.current !== mine) return;
      holdReading(false);
      setState({phase: 'notice', error: true, text: 'The microphone is blocked. Allow it in your browser settings, or type your message.'});
      return;
    }
    // A newer press took over, or this press ended before the microphone opened: its stream closes at once.
    if (press.current !== mine || !held.current || recorder.current) {
      stream.getTracks().forEach(track => track.stop());
      if (press.current === mine && !recorder.current) holdReading(false);
      return;
    }
    const type = TYPES.find(item => MediaRecorder.isTypeSupported(item))!;
    const parts: Blob[] = [], media = new MediaRecorder(stream, {mimeType: type});
    media.ondataavailable = event => { if (event.data.size) parts.push(event.data); };
    media.onstop = () => {
      stream.getTracks().forEach(track => track.stop());
      if (press.current === mine) holdReading(false);
      const seconds = (Date.now() - started.current) / 1000;
      recorder.current = null;
      // The member moved to another draft while recording: nothing is sent.
      if (origin.current !== shown.current) { setState({phase: 'idle'}); return; }
      if (seconds < MIN_SECONDS) { setState({phase: 'notice', error: false, text: 'Hold the microphone button while you speak.'}); return; }
      setState({phase: 'sending'});
      transcribe(new Blob(parts, {type: media.mimeType || type}), Math.min(seconds, MAX_SECONDS))
        .then(text => {
          // A transcript belongs to the draft it was spoken in; after a switch it is dropped.
          if (origin.current !== shown.current) setState({phase: 'idle'});
          else if (text.trim()) { onText(text.trim()); setState({phase: 'idle'}); }
          else setState({phase: 'notice', error: false, text: 'No speech was heard. Try again closer to the microphone.'});
        })
        .catch(error => setState(origin.current !== shown.current ? {phase: 'idle'}
          : {phase: 'notice', error: true, text: error instanceof Error ? error.message : String(error)}));
    };
    recorder.current = media;
    media.start();
    started.current = Date.now();
    setState({phase: 'recording', seconds: 0});
    timer.current = window.setInterval(() => {
      const seconds = (Date.now() - started.current) / 1000;
      if (seconds >= MAX_SECONDS) stop(); else setState({phase: 'recording', seconds: Math.floor(seconds)});
    }, 250);
  }
  function stop() {
    held.current = false;
    clearInterval(timer.current);
    if (recorder.current?.state === 'recording') recorder.current.stop();
  }
  // Hold Space on a desktop, when no text field, button or menu has focus; a hidden page ends the recording.
  useEffect(() => {
    if (!available) return;
    const typing = (target: EventTarget | null) => target instanceof HTMLElement
      && (target.isContentEditable || !!target.closest('input, textarea, select, button, a, [role="menu"], [role="dialog"], iframe'));
    const down = (event: KeyboardEvent) => {
      if (event.code !== 'Space' || event.repeat || event.ctrlKey || event.metaKey || event.altKey || typing(event.target)) return;
      event.preventDefault(); void start();
    };
    const up = (event: KeyboardEvent) => { if (event.code === 'Space' && held.current) { event.preventDefault(); stop(); } };
    const hide = () => { if (document.hidden) stop(); };
    document.addEventListener('keydown', down); document.addEventListener('keyup', up);
    document.addEventListener('visibilitychange', hide);
    return () => { document.removeEventListener('keydown', down); document.removeEventListener('keyup', up);
      document.removeEventListener('visibilitychange', hide); };
  });
  // Another draft is shown: a recording stops, and a notice of the old draft goes.
  useEffect(() => { stop(); setState(current => current.phase === 'notice' ? {phase: 'idle'} : current); }, [draft]);
  useEffect(() => () => { stop(); holdReading(false); }, []);
  if (!available) return null;
  const recording = state.phase === 'recording';
  return <>
    <button type="button" id="dictate" className={'icon composer-attach composer-mic' + (recording ? ' recording' : '')}
      aria-pressed={recording} aria-label={recording ? 'Recording. Release to stop' : 'Hold to dictate'}
      title="Hold to dictate, or hold Space. Release to stop. The text goes into the message box for you to check."
      disabled={disabled || state.phase === 'sending'}
      onPointerDown={event => { event.preventDefault(); (event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId); void start(); }}
      onPointerUp={stop} onPointerCancel={stop} onContextMenu={event => event.preventDefault()}
      onKeyDown={event => { if ((event.key === ' ' || event.key === 'Enter') && !event.repeat) { event.preventDefault(); void start(); } }}
      onKeyUp={event => { if (event.key === ' ' || event.key === 'Enter') { event.preventDefault(); stop(); } }}>
      <span aria-hidden="true">🎙</span><span className="composer-attach-word">{recording ? 'Release' : 'Talk'}</span></button>
    <p id="dictation-status" className={'chat-command-notice composer-dictation' + (state.phase === 'notice' && state.error ? ' refused' : '')}
      role="status" aria-live="polite" hidden={state.phase === 'idle'}>
      {state.phase === 'recording' ? `Recording · ${state.seconds} s of ${MAX_SECONDS}` : state.phase === 'sending' ? 'Turning speech into text…'
        : state.phase === 'notice' ? state.text : ''}</p>
  </>;
}
