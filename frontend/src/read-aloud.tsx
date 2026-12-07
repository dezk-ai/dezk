/* ADR 0305 section 4 and 4a: read-aloud with the browser's own speech synthesis.
 *
 * "Listen" on an agent reply and "Auto-read replies" speak the reply with a browser voice. Dezk makes no network call
 * for it. A local voice speaks on the device; an online voice sends the reply text to the browser vendor, so the voice
 * list marks it. The company setting "Browser voices" (local and online, local only, or off) limits the list; it is an
 * application guard, not a boundary.
 *
 * The member's voice, speed and Auto-read choice are a preference of this browser, kept under the member's own
 * local storage key; the server keeps none of them.
 * Speech stops when the member records, types, switches conversation, presses Stop reading, or leaves the page.
 * A browser speaks only after a tap on the page, so turning Auto-read on and each Send start an empty utterance. */
import {createRoot} from 'react-dom/client';
import {useSyncExternalStore} from 'react';
import {FENCE_OPEN, fenceCloses} from './markdown';

export type BrowserVoices = 'local_and_online' | 'local_only' | 'off';
type Preferences = {voice?: string; rate?: number; auto?: boolean; send?: boolean};

const synth: SpeechSynthesis | null = typeof window !== 'undefined' && 'speechSynthesis' in window
  && typeof SpeechSynthesisUtterance !== 'undefined' ? window.speechSynthesis : null;
// Some browsers stop a long utterance, so the text is spoken in sentence parts of about this many characters.
export const PART_CHARS = 200;
export const RATES = [0.8, 0.9, 1, 1.1, 1.25, 1.5];

let policy: BrowserVoices = 'off', owner = '', generation = 0, speaking: string | null = null;
type Reply = {text: string; key: string};
// The automatic replies of the open conversation, in the order they completed, and the one that is spoken now.
let queue: Reply[] = [];
let automatic: Reply | null = null;
let version = 0;
const listeners = new Set<() => void>();
function changed() { version++; listeners.forEach(listener => listener()); }
function subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener); }; }

/* The speech text of a reply's markdown, after the rules of the Hermes desktop app (sanitizeTextForSpeech).
 * Code blocks, URLs, file paths, identifiers, hashes and emoji are silent; a link reads as its text; a table reads as
 * its header cells; a colon at the end of a line becomes a stop. Silence, not an English placeholder word, keeps the
 * speech right for a voice in another language. */
export function speechText(markdown: string): string {
  return withoutCode(markdown)
    .replace(/^\|.*\|[ \t]*$(?:\n^\|.*\|[ \t]*$)*/gm, block => {
      const head = block.split('\n')[0].split('|').map(cell => cell.trim()).filter(Boolean);
      return '\n' + head.join(', ') + '.\n';
    })
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/`([^`\n]+)`/g, (_, code: string) => /[/\\._:=()<>{}\[\]]|\d{3,}/.test(code) ? ' ' : code)
    .replace(/\b(?:https?|ftp|file):\/\/\S+|\bwww\.\S+/gi, ' ')
    .replace(/(?:^|\s)(?:~|\.{1,2})?\/[\w.-]+(?:\/[\w.-]+)+/g, ' ')
    .replace(/\b[\w-]+(?:\/[\w.-]+)+\.\w{1,5}\b/g, ' ')
    .replace(/\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,}\b/gi, ' ')
    .replace(/\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi, ' ')
    .replace(/[\p{Extended_Pictographic}\u{FE0F}\u{200D}\u{20E3}]/gu, ' ')
    .replace(/<[^>\n]+>/g, ' ')
    .replace(/:[ \t]*$/gm, '.')
    .replace(/^[ \t]*(\d+)[.)][ \t]+/gm, '$1, ')
    .replace(/^[ \t]*(?:[-*+]|>+|#{1,6})[ \t]+/gm, '')
    .replace(/^[ \t]*(?:-{3,}|\*{3,}|_{3,})[ \t]*$/gm, '')
    .replace(/(\*\*|__|\*|_|~~)(?=\S)([^\n]*?\S)\1/g, '$2')
    .replace(/[ \t]+$/gm, '')
    .replace(/([^.!?,;:\n])\n/g, '$1.\n')
    .replace(/\s+/g, ' ')
    .replace(/\s+([.,!?;])/g, '$1')
    .replace(/([.!?])(?:\s*[.,])+/g, '$1')
    .replace(/^[\s.,;]+/, '')
    .trim();
}

/* The text without its fenced code blocks, by the rules of the chat's own renderer (markdown.js): backtick and tilde
 * fences, closed by at least as many of the same mark, or open to the end of the reply. */
function withoutCode(markdown: string) {
  const kept: string[] = [];
  let fence: string | null = null;
  for (const line of markdown.split('\n')) {
    if (fence !== null) { if (fenceCloses(line, fence)) fence = null; continue; }
    const open = FENCE_OPEN.exec(line);
    if (open) { fence = open[2]; kept.push(''); continue; }
    kept.push(line);
  }
  return kept.join('\n');
}

/* The text in sentence parts of at most about PART_CHARS characters; a longer sentence is cut at a space. */
export function speechParts(text: string, size = PART_CHARS): string[] {
  const sentences = text.match(/[^.!?]+(?:[.!?]+|$)\s*/g) || [], parts: string[] = [];
  let current = '';
  const push = (value: string) => { if (value.trim()) parts.push(value.trim()); };
  for (let sentence of sentences) {
    if (current && (current + sentence).length > size) { push(current); current = ''; }
    while (sentence.length > size) {
      const cut = sentence.lastIndexOf(' ', size);
      push(current + sentence.slice(0, cut > 0 ? cut : size)); current = '';
      sentence = sentence.slice(cut > 0 ? cut + 1 : size);
    }
    current += sentence;
  }
  push(current);
  return parts;
}

function storageKey() { return 'dezk.read-aloud.' + (owner || 'member'); }
function preferences(): Preferences {
  try {
    const value = JSON.parse(localStorage.getItem(storageKey()) || '{}');
    return value && typeof value === 'object' ? value : {};
  } catch { return {}; }
}
function savePreferences(change: Preferences) {
  try { localStorage.setItem(storageKey(), JSON.stringify({...preferences(), ...change})); } catch { /* this page only */ }
  changed();
}

/* Whether this member's dictation sends itself when the microphone is released (owner 2026-12-06). It is kept with
 * the read-aloud choices, per member on this device, and is off until the member turns it on. */
export function sendsDictation() { return preferences().send === true; }
export function setSendsDictation(on: boolean) { savePreferences({send: on}); }
export function useSendsDictation() { useSyncExternalStore(subscribe, () => version); return sendsDictation(); }

/* The voices that the company setting lets this page offer, in the browser's order. */
export function offeredVoices(): SpeechSynthesisVoice[] {
  if (!synth || policy === 'off') return [];
  const all = synth.getVoices();
  return policy === 'local_only' ? all.filter(voice => voice.localService) : all;
}

/* The voices in the order of the Account list: those of the browser language first, then those of the same language
 * in another region, then the rest; each group keeps the browser's order. */
export function listedVoices(voices: SpeechSynthesisVoice[], language = typeof navigator !== 'undefined' ? navigator.language : 'en') {
  const lang = (language || 'en').toLowerCase(), primary = lang.split('-')[0];
  const rank = (voice: SpeechSynthesisVoice) => {
    const tag = voice.lang.toLowerCase().replace('_', '-');
    return tag === lang ? 0 : tag.split('-')[0] === primary ? 1 : 2;
  };
  return voices.map((voice, index) => ({voice, index})).sort((a, b) => rank(a.voice) - rank(b.voice) || a.index - b.index)
    .map(item => item.voice);
}

/* The default voice: a local voice in the browser language; else the browser default voice; else a voice in that
 * language; else the first voice offered. */
export function defaultVoice(voices: SpeechSynthesisVoice[], language = typeof navigator !== 'undefined' ? navigator.language : 'en') {
  const lang = (language || 'en').toLowerCase(), primary = lang.split('-')[0];
  const speaks = (voice: SpeechSynthesisVoice, exact: boolean) => {
    const tag = voice.lang.toLowerCase().replace('_', '-');
    return exact ? tag === lang : tag.split('-')[0] === primary;
  };
  return voices.find(voice => voice.localService && speaks(voice, true))
    || voices.find(voice => voice.localService && speaks(voice, false))
    || voices.find(voice => voice.default)
    || voices.find(voice => speaks(voice, false))
    || voices[0] || null;
}

export function chosenVoice(): SpeechSynthesisVoice | null {
  const voices = offeredVoices(), saved = preferences().voice;
  return voices.find(voice => voice.voiceURI === saved) || defaultVoice(voices);
}

export function setReadAloudCompany(value: BrowserVoices | undefined, member: string) {
  const next = value === 'local_only' || value === 'local_and_online' ? value : 'off';
  if (next === policy && member === owner) return;
  policy = next; owner = member;
  if (policy === 'off') stopReading();
  changed();
}

/* Whether this page offers read-aloud: the browser has speech synthesis, the company allows browser voices, and at
 * least one allowed voice exists. */
/* Whether this browser has speech synthesis at all. */
export function readAloudSupported() { return synth !== null; }
export function readAloudOffered() { return offeredVoices().length > 0; }
/* Voice mode (dictation.tsx) reads each reply too, whatever the member's saved Auto-read choice. */
let modeReads = false;
export function autoRead() { return readAloudOffered() && (modeReads || preferences().auto === true); }
export function setModeReading(on: boolean) {
  if (modeReads === on) return;
  modeReads = on;
  if (!on && preferences().auto !== true) stopReading();
  changed();
}
/* After a reply completed and was read (or could not be read), voice mode listens again. */
const readListeners = new Set<() => void>();
export function onReplyRead(listener: () => void) { readListeners.add(listener); return () => { readListeners.delete(listener); }; }
function replyRead() { readListeners.forEach(listener => listener()); }
function afterAutomatic(auto: boolean) { if (auto && speaking === null && !queue.length && !held) replyRead(); }

function cancelSpeech() {
  automatic = null;
  if (!synth) return;
  generation++;
  if (speaking !== null || synth.speaking || synth.pending) synth.cancel();
  if (speaking !== null) { speaking = null; changed(); }
}

/* Stop: the reply that is spoken now and every automatic reply that waits. */
export function stopReading(byMember = false) {
  queue = [];
  cancelSpeech();
  // The member's Stop reading in voice mode: the microphone listens now, instead of after a reading that ended.
  if (byMember && modeReads) replyRead();
}

function play(reply: Reply, auto: boolean) {
  cancelSpeech();
  const voice = chosenVoice(), parts = speechParts(speechText(reply.text));
  if (!synth || !voice || !parts.length) { if (auto) { nextReply(); afterAutomatic(auto); } return; }
  const mine = ++generation, rate = preferences().rate || 1;
  speaking = reply.key; automatic = auto ? reply : null; changed();
  parts.forEach((part, index) => {
    const utterance = new SpeechSynthesisUtterance(part);
    utterance.voice = voice; utterance.lang = voice.lang; utterance.rate = rate;
    if (index === parts.length - 1)
      utterance.onend = utterance.onerror = () => {
        if (generation !== mine) return;
        speaking = null; automatic = null; changed();
        // The end of any reading, the member's Listen too, lets the next automatic reply start.
        nextReply();
        afterAutomatic(auto);
      };
    synth.speak(utterance);
  });
}

/* The member's Listen: this reply now, in place of any automatic reading. */
export function speak(markdown: string, key: string) {
  queue = [];
  if (held) return;
  play({text: markdown, key}, false);
}

/* While the microphone records, no reply is spoken, so none is recorded into a dictation; the queue waits. */
let held = false;
export function holdReading(on: boolean) {
  if (held === on) return;
  held = on;
  if (on) { const cut = automatic; cancelSpeech(); if (cut) queue.unshift(cut); }
  else nextReply();
}

/* The next automatic reply, when nothing is spoken, the microphone is off and the page is in front (iOS stops speech
 * while it is hidden). */
function nextReply() {
  if (held || speaking !== null || (typeof document !== 'undefined' && document.hidden)) return;
  if (!autoRead()) { queue = []; return; }
  const reply = queue.shift();
  if (reply) play(reply, true);
}

/* A phone speaks only after a tap on the page, also for a reply that arrives later: an empty utterance in the tap
 * lets the next reply be spoken. */
export function primeSpeech() {
  if (synth && autoRead() && speaking === null && !synth.speaking) synth.speak(new SpeechSynthesisUtterance(''));
}

/* A reply that completed in the open conversation; with Auto-read on, it is spoken after the replies that completed
 * before it. */
export function readCompleted(markdown: string, key: string) {
  if (!autoRead()) { replyRead(); return; }
  queue.push({text: markdown, key});
  nextReply();
}

if (synth) {
  synth.addEventListener?.('voiceschanged', changed);
  document.addEventListener('visibilitychange', () => {
    // A hidden page cuts the automatic reply, which starts again from its beginning when the page is in front.
    if (document.hidden) { const cut = automatic; cancelSpeech(); if (cut) queue.unshift(cut); return; }
    nextReply();
  });
  window.addEventListener('pagehide', () => stopReading());
}

function useReadAloud() {
  useSyncExternalStore(subscribe, () => version);
  return {offered: readAloudOffered(), speaking, auto: readAloudOffered() && preferences().auto === true};
}

/* "Listen" on an agent reply; while that reply is spoken it is "Stop reading". It makes no request. */
export function ListenButton({text, message}: {text: string; message: string}) {
  const {offered, speaking: current} = useReadAloud();
  if (!offered || !speechText(text)) return null;
  const mine = current === message, online = chosenVoice()?.localService === false;
  return <><button type="button" className="quiet small-button chat-listen" aria-pressed={mine}
    aria-label={online && !mine ? 'Listen with an online voice' : undefined}
    onClick={() => mine ? stopReading(true) : speak(text, message)}>{mine ? 'Stop reading' : 'Listen'}</button>
    {/* An online voice sends the text to the browser vendor; the member sees that at the control that starts it. */}
    {online && <small className="muted chat-listen-online" title="Your browser sends the reply text to the company that makes the browser. Account › Read aloud offers other voices.">
      online voice</small>}</>;
}

/* The fields of a turn that read-aloud uses. */
export type SpokenTurn = {message: string; state?: string; outcome?: string; chunks: string[]; set_aside?: number};
const RUNNING_STATES = ['queued', 'admitted', 'canceling'];

/* The text that Listen and Auto-read speak: the answer without a draft that the agent set aside, and only for a
 * completed or unverified reply. */
export function replyText(turn: SpokenTurn) {
  if (!['completed', 'unverified'].includes(turn.outcome || '')) return '';
  const aside = turn.set_aside && turn.set_aside < turn.chunks.length ? turn.set_aside : 0;
  return turn.chunks.slice(aside).join('');
}

/* The replies seen running in the open conversation. The chat view gives every update of the whole conversation
 * (followTurns), so a reply whose row the list has not mounted is followed too. */
const running = new Set<string>();
let followed = '';
export function forgetRunningReplies() { running.clear(); followed = ''; queue = []; }

/* Speaks each reply once when it completes while its conversation is open: not a reply that was already complete
 * when the conversation opened. */
export function followTurns(conversation: string, turns: SpokenTurn[]) {
  if (conversation !== followed) { running.clear(); queue = []; followed = conversation; }
  for (const turn of turns) {
    if (RUNNING_STATES.includes(turn.state || '') && turn.outcome === 'incomplete') { running.add(turn.message); continue; }
    if (!running.delete(turn.message)) continue;
    const text = replyText(turn);
    if (text) readCompleted(text, turn.message);
  }
}

/* The Account page on its own, for the browser tests of its layout. */
export function mountReadAloudSettings(root: HTMLElement) {
  const view = createRoot(root);
  view.render(<ReadAloudSettings/>);
  return {clear: () => view.unmount()};
}

/* The Account page of the member's read-aloud choices on this device. */
export function ReadAloudSettings() {
  const {offered, auto} = useReadAloud();
  if (!synth) return <p className="muted">This browser cannot read replies aloud.</p>;
  if (!offered) return <p className="muted">{policy === 'local_only'
    ? 'Your company allows only voices that speak on this device, and this device has none. Your device settings can add a voice.'
    : 'This browser has no voice to read replies aloud.'}</p>;
  const voices = listedVoices(offeredVoices()), voice = chosenVoice(), rate = preferences().rate || 1;
  return <section className="account-section read-aloud-settings" aria-label="Read aloud">
    <p className="muted small">Your browser reads replies with its own voice. These choices stay on this device.</p>
    <label className="read-aloud-row"><span>Voice</span>
      <select id="read-aloud-voice" value={voice?.voiceURI || ''} onChange={event => savePreferences({voice: event.target.value})}>
        {voices.map(item => <option key={item.voiceURI} value={item.voiceURI}>
          {item.name} ({item.lang}){item.localService ? '' : ' · online'}</option>)}</select></label>
    {voice && !voice.localService && <p className="muted small" id="read-aloud-online">This is an online voice: your browser sends the reply text to the company that makes the browser. Choose a voice without “online” to keep the text on this device.</p>}
    <label className="read-aloud-row"><span>Speed</span>
      <select id="read-aloud-rate" value={String(rate)} onChange={event => savePreferences({rate: Number(event.target.value)})}>
        {RATES.map(value => <option key={value} value={String(value)}>{value === 1 ? 'Normal' : `${value}×`}</option>)}</select></label>
    <label className="check read-aloud-auto"><input type="checkbox" id="read-aloud-auto" checked={auto}
      onChange={event => { savePreferences({auto: event.target.checked}); if (event.target.checked) primeSpeech(); else stopReading(); }}/>
      <span>Auto-read replies<small className="muted"> · reads each new reply in the open conversation when it is complete</small></span></label>
  </section>;
}
