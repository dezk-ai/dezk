/* Browser Web Speech synthesis playback (completed replies and streaming turns). */
import {autoRead, changed, chosenVoice, preferences, readAloudState, synth} from './store';
import {speechParts, speechText, streamParts, type Reply, type StreamReply} from './text';

const BROWSER_PLAY_ERROR = 'Your browser could not play this voice. Choose another voice in Account › Read aloud, or ask an admin to turn on Company voice.';
const NO_VOICE_ERROR = 'This browser has no available voice to read replies aloud. Choose another voice in Account › Read aloud, or ask an admin to turn on Company voice.';

export function primeBrowserSpeech() {
  if (synth && autoRead() && readAloudState.speaking === null && !synth.speaking) {
    synth.speak(new SpeechSynthesisUtterance(''));
  }
}

export function cancelBrowserSpeech() {
  if (synth && (readAloudState.speaking !== null || synth.speaking || synth.pending)) synth.cancel();
}

/* Stream settled parts of a running reply in a browser voice, speaking each part as soon as it settles. */
export function playBrowserStream(
  entry: StreamReply,
  mine: number,
  onDone: (auto: boolean) => void,
) {
  const voice = chosenVoice(), speech = synth;
  if (!speech || !voice) {
    if (entry.final) {
      readAloudState.streams.delete(entry.key);
      readAloudState.speaking = null; readAloudState.activeStream = null; changed();
      onDone(true);
    }
    return;
  }
  let playing = false;
  const finish = () => {
    if (readAloudState.generation !== mine) return;
    readAloudState.wakeStream = null;
    readAloudState.streams.delete(entry.key);
    readAloudState.speaking = null; readAloudState.activeStream = null; changed();
    onDone(true);
  };
  const advance = () => {
    if (readAloudState.generation !== mine || playing) return;
    const parts = streamParts(entry);
    if (entry.nextPart >= parts.length) {
      if (entry.final) finish();
      return;
    }
    playing = true;
    const partIndex = entry.nextPart;
    const utterance = new SpeechSynthesisUtterance(parts[partIndex]);
    utterance.voice = voice; utterance.lang = voice.lang; utterance.rate = preferences().rate || 1;
    readAloudState.startedAt = Date.now();
    utterance.onend = () => {
      if (readAloudState.generation !== mine) return;
      playing = false;
      entry.nextPart = partIndex + 1;
      advance();
    };
    utterance.onerror = (event: SpeechSynthesisErrorEvent) => {
      if (readAloudState.generation !== mine) return;
      const code = event?.error;
      if (code && code !== 'canceled' && code !== 'interrupted') {
        readAloudState.problem = {key: entry.key, text: BROWSER_PLAY_ERROR};
        finish();
        return;
      }
      playing = false;
      entry.nextPart = partIndex + 1;
      advance();
    };
    speech.speak(utterance);
  };
  readAloudState.wakeStream = advance;
  advance();
}

export function playBrowserReply(
  reply: Reply,
  auto: boolean,
  onDone: (auto: boolean) => void,
) {
  const voice = chosenVoice(), parts = speechParts(speechText(reply.text)), speech = synth;
  if (!speech || !voice || !parts.length) {
    if (!auto && (!speech || !voice)) {
      readAloudState.problem = {key: reply.key, text: NO_VOICE_ERROR};
      changed();
    }
    if (auto || readAloudState.voiceOn) onDone(auto);
    return;
  }
  const mine = ++readAloudState.generation, rate = preferences().rate || 1;
  let finished = false;
  readAloudState.speaking = reply.key;
  readAloudState.automatic = auto ? reply : null;
  readAloudState.startedAt = Date.now();
  changed();
  const finishBrowser = (failure?: string, cancelFirst = false) => {
    if (finished || readAloudState.generation !== mine) return;
    finished = true;
    if (cancelFirst) speech.cancel();
    if (failure) readAloudState.problem = {key: reply.key, text: failure};
    readAloudState.speaking = null; readAloudState.automatic = null; changed();
    // The end of any reading, the member's Listen too, lets the next automatic reply start.
    onDone(auto);
  };
  parts.forEach((part, index) => {
    const utterance = new SpeechSynthesisUtterance(part);
    utterance.voice = voice; utterance.lang = voice.lang; utterance.rate = rate;
    utterance.onerror = (event: SpeechSynthesisErrorEvent) => {
      const code = event?.error;
      if (code && code !== 'canceled' && code !== 'interrupted') {
        finishBrowser(BROWSER_PLAY_ERROR, true);
        return;
      }
      if (index === parts.length - 1) finishBrowser();
    };
    if (index === parts.length - 1) utterance.onend = () => finishBrowser();
    speech.speak(utterance);
  });
}
