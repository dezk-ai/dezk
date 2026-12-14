/* Local spoken voice control commands and barge-in backchannel detection.
 *
 * Short standalone commands (for example "Turn off voice mode", "Stop reading", or "Stop" while a
 * turn is running) are handled directly in the browser before the transcript reaches the composer
 * or the model. Longer sentences or questions ("How do I turn off voice mode?") never match and
 * continue to the agent as normal spoken messages. */
import {stripWakePrefix} from '../wake-match';

export type VoiceCommand =
  | 'voice-off'
  | 'wake-off'
  | 'stop-reading'
  | 'read-back-off'
  | 'read-back-on'
  | 'replay'
  | 'cancel-turn';

const VOICE_OFF = new Set([
  'turn off voice mode',
  'turn voice mode off',
  'voice mode off',
  'stop voice mode',
  'exit voice mode',
  'disable voice mode',
  'leave voice mode',
  'end voice mode',
  'close voice mode',
  'shut off voice mode',
]);

const WAKE_OFF = new Set([
  'turn off wake word',
  'turn wake word off',
  'wake word off',
  'disable wake word',
  'stop wake word',
  'stop listening',
  'go to sleep',
  'turn off voice',
  'turn voice off',
  'disable voice',
]);

const STOP_READING = new Set([
  'stop reading',
  'stop talking',
  'stop speaking',
  'stop audio',
  'be quiet',
  'quiet',
  'silence',
  'mute',
  'mute voice',
  'mute audio',
  'hush',
]);

const READ_BACK_OFF = new Set([
  'turn off read back',
  'turn read back off',
  'read back off',
  'disable read back',
  'turn off read aloud',
  'turn read aloud off',
  'read aloud off',
  'disable read aloud',
]);

const READ_BACK_ON = new Set([
  'turn on read back',
  'turn read back on',
  'read back on',
  'enable read back',
  'turn on read aloud',
  'turn read aloud on',
  'read aloud on',
  'enable read aloud',
  'unmute',
  'unmute voice',
]);

const REPLAY = new Set([
  'repeat that',
  'say that again',
  'replay last reply',
  'read that again',
  'repeat last reply',
]);

const CANCEL_TURN = new Set([
  'stop',
  'cancel',
  'cancel that',
  'stop that',
  'never mind',
  'nevermind',
  'abort',
  'stop working',
  'stop running',
  'cancel turn',
  'stop the turn',
  'cancel the turn',
]);

// Short conversational acknowledgments spoken while the agent is reading aloud or working.
// Filtered ONLY during barge-in capture so real answers ("yes", "sure", "okay") after an agent
// question are never dropped.
const BACKCHANNELS = new Set([
  'uh huh',
  'mm hmm',
  'mhm',
  'hmm',
  'hm',
  'yeah',
  'yep',
  'yup',
  'yes',
  'ok',
  'okay',
  'k',
  'sure',
  'right',
  'got it',
  'gotcha',
  'alright',
  'all right',
  'cool',
  'nice',
  'thanks',
  'thank you',
  'aha',
  'ah',
  'oh',
  'interesting',
  'makes sense',
  'sounds good',
]);

function normalizeSpoken(raw: string): string {
  return raw
    .toLowerCase()
    .replace(/[-–—]/g, ' ')
    .replace(/[^a-z0-9'\s]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

function stripPoliteWrapper(normalized: string): string {
  return normalized
    .replace(/^(?:please|hey|ok|okay)\s+/, '')
    .replace(/\s+(?:please|now)$/, '')
    .trim();
}

export function matchVoiceCommand(
  raw: string,
  options: {turnRunning: boolean; fromBarge: boolean; wakePhrase?: string},
): VoiceCommand | null {
  const withoutWake = options.wakePhrase ? stripWakePrefix(raw, options.wakePhrase) : raw;
  const base = normalizeSpoken(withoutWake);
  if (!base) return null;
  const candidate = stripPoliteWrapper(base);
  for (const text of candidate && candidate !== base ? [base, candidate] : [base]) {
    if (VOICE_OFF.has(text)) return 'voice-off';
    if (WAKE_OFF.has(text)) return 'wake-off';
    if (READ_BACK_OFF.has(text)) return 'read-back-off';
    if (READ_BACK_ON.has(text)) return 'read-back-on';
    if (STOP_READING.has(text)) return 'stop-reading';
    if (REPLAY.has(text)) return 'replay';
    if ((options.turnRunning || options.fromBarge) && CANCEL_TURN.has(text)) return 'cancel-turn';
  }
  return null;
}

export function isVoiceBackchannel(raw: string): boolean {
  const normalized = normalizeSpoken(raw);
  return Boolean(normalized) && BACKCHANNELS.has(normalized);
}
