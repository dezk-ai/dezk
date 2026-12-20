/* Read-aloud queue, streaming turn tracker, playback orchestration, and page lifecycle listeners. */
import {setReadingDucked} from '../voice-aec';
import {setWakeTemplatesOwner} from '../wake-templates';
import {cancelBrowserSpeech, playBrowserReply, playBrowserStream, primeBrowserSpeech} from './browser-player';
import {
  clearProviderGreetingCache,
  playProvider,
  playProviderGreeting,
  playProviderStream,
  primeProviderAudio,
  setProviderPlaybackRate,
  stopAudio,
} from './provider-player';
import {
  autoRead,
  changed,
  chosenVoice,
  numericChoice,
  preferences,
  RATES,
  readAloudOffered,
  readAloudState,
  replyRead,
  savePreferences,
  synth,
  yieldHandsFreeListener,
  type BrowserVoices,
} from './store';
import {hasRunningTool, replyText, speechText, streamParts, type Reply, type SpokenTurn, type StreamReply} from './text';

const RUNNING_STATES = ['queued', 'admitted', 'canceling'];
export const WAKE_GREETING_TEXT = 'How can I help you today?';

function afterAutomatic(auto: boolean) {
  if ((auto || readAloudState.voiceOn) && readAloudState.speaking === null && !readAloudState.queue.length && !readAloudState.held) replyRead();
}

function afterPlayback(auto: boolean) {
  nextReply();
  afterAutomatic(auto);
}

function cancelSpeech() {
  readAloudState.automatic = null;
  readAloudState.activeStream = null;
  readAloudState.wakeStream = null;
  readAloudState.startedAt = 0;
  readAloudState.generation++;
  setReadingDucked(false, true);
  stopAudio();
  cancelBrowserSpeech();
  if (readAloudState.speaking !== null || readAloudState.loading !== null) {
    readAloudState.speaking = null;
    readAloudState.loading = null;
    changed();
  }
}

function playStream(entry: StreamReply) {
  yieldHandsFreeListener(false);
  cancelSpeech();
  if (readAloudState.problem) { readAloudState.problem = null; changed(); }
  if (readAloudState.provider) {
    const mine = readAloudState.generation;
    readAloudState.speaking = entry.key; readAloudState.loading = entry.key; readAloudState.activeStream = entry; changed();
    playProviderStream(entry, mine, afterPlayback);
    return;
  }
  const voice = chosenVoice();
  if (!synth || !voice) {
    if (entry.final) { readAloudState.streams.delete(entry.key); afterPlayback(true); }
    return;
  }
  const mine = ++readAloudState.generation;
  readAloudState.speaking = entry.key; readAloudState.activeStream = entry;
  readAloudState.startedAt = Date.now(); changed();
  playBrowserStream(entry, mine, afterPlayback);
}

function play(reply: Reply, auto: boolean) {
  cancelSpeech();
  if (readAloudState.problem) { readAloudState.problem = null; changed(); }
  if (!speechText(reply.text)) { if (auto || readAloudState.voiceOn) afterPlayback(auto); return; }
  if (readAloudState.provider) {
    const mine = readAloudState.generation;
    readAloudState.speaking = reply.key; readAloudState.loading = reply.key; readAloudState.automatic = auto ? reply : null; changed();
    playProvider(reply, auto, mine, afterPlayback);
    return;
  }
  playBrowserReply(reply, auto, afterPlayback);
}

/* The next automatic reply, when nothing is spoken, the microphone is off and the page is in front (iOS stops speech
 * while it is hidden). */
function nextReply() {
  if (readAloudState.held || readAloudState.speaking !== null || (typeof document !== 'undefined' && document.hidden)) return;
  if (!autoRead()) { readAloudState.queue = []; return; }
  const reply = readAloudState.queue.shift();
  if (reply) { yieldHandsFreeListener(false); play(reply, true); return; }
  for (const entry of readAloudState.streams.values()) {
    if (entry.suppressed) continue;
    const ready = streamParts(entry).length;
    if (ready > entry.nextPart) { playStream(entry); return; }
    if (entry.final) {
      readAloudState.streams.delete(entry.key);
      if (readAloudState.voiceOn && !readAloudState.queue.length && !readAloudState.held) replyRead();
    }
  }
}

export function setReadRate(rate: number) {
  const next = numericChoice(rate, RATES, 1);
  savePreferences({rate: next});
  setProviderPlaybackRate(next);
}

export function setAutoRead(on: boolean) {
  savePreferences({auto: on});
  if (on) {
    if (readAloudState.voiceOn && !readAloudState.modeReads) { readAloudState.modeReads = true; changed(); }
    primeSpeech();
  } else {
    const wasSpeaking = readAloudState.speaking !== null;
    if (readAloudState.modeReads) { readAloudState.modeReads = false; changed(); }
    stopReading(false);
    // Voice mode stays on with read-back off: the microphone listens now instead of after the cut reading.
    if (readAloudState.voiceOn && wasSpeaking) replyRead();
  }
}

export function setReadAloudCompany(value: BrowserVoices | undefined, member: string, providerVoice = false,
  voiceName = '', voiceChoices: readonly string[] = []) {
  const next = value === 'local_only' || value === 'local_and_online' ? value : 'off';
  const nextName = providerVoice && typeof voiceName === 'string' ? voiceName.trim() : '';
  const nextChoices = providerVoice && Array.isArray(voiceChoices)
    ? voiceChoices.filter((item): item is string => typeof item === 'string' && Boolean(item.trim()))
    : [];
  const sameChoices = nextChoices.length === readAloudState.companyVoiceChoices.length
    && nextChoices.every((item, idx) => item === readAloudState.companyVoiceChoices[idx]);
  if (next === readAloudState.policy && member === readAloudState.owner && providerVoice === readAloudState.provider
      && nextName === readAloudState.companyVoiceName && sameChoices) return;
  clearProviderGreetingCache();
  if (providerVoice !== readAloudState.provider) stopReading();
  readAloudState.policy = next; readAloudState.owner = member; readAloudState.provider = providerVoice;
  readAloudState.companyVoiceName = nextName; readAloudState.companyVoiceChoices = nextChoices;
  setWakeTemplatesOwner(member);
  if (!readAloudOffered()) stopReading();
  changed();
}

export function syncReadAloudCompany(value: BrowserVoices | undefined, providerVoice = false,
  voiceName = '', voiceChoices: readonly string[] = []) {
  setReadAloudCompany(value, readAloudState.owner, providerVoice, voiceName, voiceChoices);
}

export function setModeReading(on: boolean) {
  if (readAloudState.voiceOn === on && readAloudState.modeReads === on) return;
  readAloudState.voiceOn = on; readAloudState.modeReads = on;
  if (!on && preferences().auto !== true) stopReading();
  changed();
}

/* Stop: the reply that is spoken now and every automatic reply that waits. */
export function stopReading(byMember = false, suppressRunning = false) {
  if (!suppressRunning && !byMember && readAloudState.speaking === null && readAloudState.loading === null
      && !readAloudState.queue.length && !readAloudState.streams.size && readAloudState.activeStream === null
      && !readAloudState.held && !readAloudState.manualBlocked) {
    return;
  }
  if (suppressRunning) {
    for (const key of readAloudState.running) readAloudState.suppressedRuns.add(key);
  }
  for (const [key, entry] of Array.from(readAloudState.streams.entries())) {
    if (entry.final) readAloudState.streams.delete(key);
    else if (suppressRunning || readAloudState.activeStream === entry || entry.nextPart > 0) entry.suppressed = true;
  }
  readAloudState.queue = [];
  cancelSpeech();
  // The member's Stop reading in voice mode: the microphone listens now, instead of after a reading that ended.
  if (byMember && readAloudState.voiceOn) replyRead();
}

/* The member's Listen: this reply now, in place of any automatic reading. */
export function speak(markdown: string, key: string, conversation = '') {
  if (readAloudState.manualBlocked) return;
  readAloudState.queue = [];
  yieldHandsFreeListener(true);
  play({text: markdown, key, conversation}, false);
}

/* Speak a short prompt ("How can I help you today?") when a wake phrase had no follow-up command. */
export function speakWakeGreeting(): boolean {
  if (!autoRead() || !readAloudOffered()) {
    if (readAloudState.voiceOn) replyRead();
    return false;
  }
  cancelSpeech();
  if (readAloudState.problem) { readAloudState.problem = null; changed(); }
  if (readAloudState.provider) {
    const mine = readAloudState.generation;
    readAloudState.speaking = 'wake-greeting';
    readAloudState.automatic = {text: WAKE_GREETING_TEXT, key: 'wake-greeting', conversation: ''};
    changed();
    playProviderGreeting(mine, afterPlayback);
    return readAloudState.speaking === 'wake-greeting';
  }
  playBrowserReply({text: WAKE_GREETING_TEXT, key: 'wake-greeting', conversation: ''}, true, afterPlayback);
  return readAloudState.speaking === 'wake-greeting';
}

/* Re-read the latest completed reply in the open conversation, for `/voice replay`. */
export function replayLastReply(): boolean {
  if (!readAloudOffered() || !readAloudState.latestReply || !speechText(readAloudState.latestReply.text)) return false;
  primeSpeech();
  speak(readAloudState.latestReply.text, readAloudState.latestReply.key, readAloudState.latestReply.conversation);
  return true;
}

export function holdReading(on: boolean, manual = false, resume = true) {
  if (on) {
    if (manual) readAloudState.manualBlocked = true;
    if (readAloudState.held) return;
    readAloudState.held = true;
    const cut = readAloudState.automatic;
    cancelSpeech();
    if (cut) readAloudState.queue.unshift(cut);
    return;
  }
  const wasHeld = readAloudState.held || readAloudState.manualBlocked;
  readAloudState.held = false;
  readAloudState.manualBlocked = false;
  if (wasHeld && resume) nextReply();
}

/* A phone speaks only after a tap on the page, also for a reply that arrives later: an empty utterance in the tap
 * lets the next reply be spoken. */
export function primeSpeech() {
  if (readAloudState.provider) { primeProviderAudio(); return; }
  primeBrowserSpeech();
}

/* A reply that completed in the open conversation; with Auto-read on, it is spoken after the replies that completed
 * before it. */
export function readCompleted(markdown: string, key: string, conversation = '') {
  if (!autoRead()) { if (readAloudState.voiceOn) replyRead(); return; }
  readAloudState.queue.push({text: markdown, key, conversation});
  nextReply();
}

export function forgetRunningReplies() {
  if (readAloudState.activeStream) cancelSpeech();
  readAloudState.running.clear();
  readAloudState.suppressedRuns.clear();
  readAloudState.steeringCounts.clear();
  readAloudState.streams.clear();
  readAloudState.followed = '';
  readAloudState.queue = [];
  readAloudState.latestReply = null;
}

function isRunningTurn(turn: SpokenTurn): boolean {
  return RUNNING_STATES.includes(turn.state || '') && turn.outcome === 'incomplete';
}

function syncStreamEntry(conversation: string, turn: SpokenTurn): StreamReply {
  const aside = turn.set_aside && turn.set_aside <= turn.chunks.length ? turn.set_aside : 0;
  const markdown = turn.chunks.slice(aside).join('');
  const toolRunning = hasRunningTool(turn);
  let entry = readAloudState.streams.get(turn.message);
  if (!entry) {
    entry = {key: turn.message, conversation, markdown, aside, final: false, toolRunning, nextPart: 0, suppressed: false};
    readAloudState.streams.set(turn.message, entry);
  } else {
    if (aside !== entry.aside) {
      if (readAloudState.activeStream === entry) cancelSpeech();
      entry.nextPart = 0;
    }
    entry.markdown = markdown;
    entry.aside = aside;
    entry.toolRunning = toolRunning;
  }
  return entry;
}

function unSuppressOnSteer(message: string, steerCount: number) {
  const prevSteers = readAloudState.steeringCounts.get(message) ?? 0;
  if (steerCount <= prevSteers) return;
  readAloudState.steeringCounts.set(message, steerCount);
  const wasSuppressed = readAloudState.suppressedRuns.delete(message);
  const existing = readAloudState.streams.get(message);
  if (existing && (existing.suppressed || wasSuppressed)) {
    existing.suppressed = false;
    existing.nextPart = Math.max(existing.nextPart, streamParts(existing).length);
  }
}

/* Re-arm read-aloud for a suppressed running turn when the member steers it, skipping pre-steer settled parts. */
export function resumeSteeredReply(conversation: string, message: string | undefined, turns: SpokenTurn[], sequence?: number) {
  if (conversation !== readAloudState.followed) return;
  const targets = turns.filter(turn => isRunningTurn(turn) && (!message || turn.message === message));
  for (const turn of targets) {
    const prev = readAloudState.steeringCounts.get(turn.message) ?? (turn.steering?.length ?? 0);
    const ackCount = typeof sequence === 'number' && sequence >= 0 ? sequence + 1 : undefined;
    if (ackCount !== undefined && ackCount <= prev) continue;
    const nextCount = ackCount !== undefined
      ? Math.max(turn.steering?.length ?? 0, ackCount)
      : Math.max(prev + 1, turn.steering?.length ?? 0);
    readAloudState.running.add(turn.message);
    readAloudState.steeringCounts.set(turn.message, nextCount);
    const wasSuppressed = readAloudState.suppressedRuns.delete(turn.message);
    const existing = readAloudState.streams.get(turn.message);
    if (!autoRead() || !(wasSuppressed || existing?.suppressed)) continue;
    const entry = syncStreamEntry(conversation, turn);
    entry.suppressed = false;
    entry.nextPart = Math.max(entry.nextPart, streamParts(entry).length);
  }
}

let lastCompletedTurn: SpokenTurn | null = null;

/* Speaks each reply as settled sentences stream in while its conversation is open, and flushes any remaining words
 * when it completes; replies already complete when the conversation opened are not spoken automatically. */
export function followTurns(conversation: string, turns: SpokenTurn[]) {
  if (conversation !== readAloudState.followed) {
    if (readAloudState.activeStream && readAloudState.activeStream.conversation !== conversation) cancelSpeech();
    readAloudState.running.clear(); readAloudState.suppressedRuns.clear(); readAloudState.steeringCounts.clear();
    readAloudState.streams.clear();
    readAloudState.queue = []; readAloudState.latestReply = null; readAloudState.followed = conversation;
    lastCompletedTurn = null;
  }
  const hasPrevRunning = readAloudState.running.size > 0;
  let newestCompleted: SpokenTurn | null = null;
  for (let i = turns.length - 1; i >= 0; i--) {
    const turn = turns[i];
    if (isRunningTurn(turn)) continue;
    // Fast-scan backwards for the newest completed turn instead of regex-cleaning all 50 historical turns per SSE tick.
    if (turn === lastCompletedTurn && !hasPrevRunning && !autoRead()) break;
    if (replyText(turn) && speechText(replyText(turn))) {
      newestCompleted = turn;
      break;
    }
  }
  for (const turn of turns) {
    if (isRunningTurn(turn)) {
      const steerCount = turn.steering?.length ?? 0;
      const seen = readAloudState.running.has(turn.message);
      readAloudState.running.add(turn.message);
      if (!seen) readAloudState.steeringCounts.set(turn.message, steerCount);
      else unSuppressOnSteer(turn.message, steerCount);
      if (!autoRead()) continue;
      const suppressedRun = readAloudState.suppressedRuns.has(turn.message);
      const entry = syncStreamEntry(conversation, turn);
      if (suppressedRun) { entry.suppressed = true; continue; }
      if (entry.suppressed) continue;
      const ready = streamParts(entry).length;
      if (readAloudState.activeStream === entry) {
        readAloudState.wakeStream?.();
      } else if (ready > entry.nextPart && readAloudState.speaking === null && !readAloudState.held
          && !(typeof document !== 'undefined' && document.hidden)) {
        playStream(entry);
      }
      continue;
    }
    if (!readAloudState.running.delete(turn.message)) continue;
    const completedText = replyText(turn);
    const steerCount = turn.steering?.length ?? 0;
    unSuppressOnSteer(turn.message, steerCount);
    readAloudState.steeringCounts.delete(turn.message);
    const entry = readAloudState.streams.get(turn.message);
    if (readAloudState.suppressedRuns.delete(turn.message) || entry?.suppressed) {
      readAloudState.streams.delete(turn.message);
      if (turn.state !== 'canceled' && readAloudState.voiceOn && readAloudState.speaking === null
          && !readAloudState.queue.length && !readAloudState.held) {
        replyRead();
      }
      continue;
    }
    if (completedText && autoRead()) {
      const aside = turn.set_aside && turn.set_aside < turn.chunks.length ? turn.set_aside : 0;
      const startedStreaming = !!entry && (entry.nextPart > 0 || readAloudState.activeStream === entry);
      if (startedStreaming && aside === entry.aside) {
        entry.markdown = completedText;
        entry.toolRunning = false;
        entry.final = true;
        if (readAloudState.activeStream === entry) {
          readAloudState.wakeStream?.();
        } else {
          const ready = streamParts(entry).length;
          if (ready > entry.nextPart) nextReply();
          else {
            readAloudState.streams.delete(turn.message);
            if (readAloudState.voiceOn && readAloudState.speaking === null && !readAloudState.queue.length && !readAloudState.held) replyRead();
          }
        }
      } else {
        if (entry && readAloudState.activeStream === entry) cancelSpeech();
        readAloudState.streams.delete(turn.message);
        readCompleted(completedText, turn.message, conversation);
      }
    } else {
      const wasActive = !!entry && readAloudState.activeStream === entry;
      if (entry) {
        entry.markdown = '';
        entry.toolRunning = false;
        entry.final = true;
        if (wasActive) readAloudState.wakeStream?.();
        else readAloudState.streams.delete(turn.message);
      }
      if (!wasActive && readAloudState.voiceOn && readAloudState.speaking === null && !readAloudState.queue.length && !readAloudState.held) replyRead();
    }
  }
  if (newestCompleted && newestCompleted !== lastCompletedTurn) {
    lastCompletedTurn = newestCompleted;
    readAloudState.latestReply = {text: replyText(newestCompleted), key: newestCompleted.message, conversation};
  }
}

if (typeof document !== 'undefined') {
  synth?.addEventListener?.('voiceschanged', changed);
  document.addEventListener('visibilitychange', () => {
    // A hidden page cuts the automatic reply, which starts again from its beginning when the page is in front.
    if (document.hidden) {
      const cut = readAloudState.automatic;
      cancelSpeech();
      if (cut) readAloudState.queue.unshift(cut);
      return;
    }
    nextReply();
  });
  window.addEventListener('pagehide', () => stopReading());
}
