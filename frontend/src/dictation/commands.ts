/* `/voice` slash command handler and subcommand parsers. */
import {CommandRefused, done, setCommandHandler} from '../chat-commands';
import {
  NO_SPEECH_SECONDS, PAUSE_SECONDS, RATES, SEND_DELAYS, autoRead, chosenProviderVoice, chosenVoice,
  defaultProviderVoice, interruptsReading, noSpeechSeconds, pauseSeconds, primeSpeech, providerVoice,
  providerVoiceChoices, readAloudOffered, readRate, replayLastReply, sendDelaySeconds, sendsDictation,
  setAutoRead, setInterruptsReading, setModeReading, setNoSpeechSeconds, setPauseSeconds,
  setProviderVoiceChoice, setReadRate, setSendDelaySeconds, setSendsDictation, setWakePhrase,
  stopReading, subscribeReadAloud, wakePhrase,
} from '../read-aloud';
import {wakeWordSupported} from '../voice-wake';
import {WAKE_PHRASE, isValidWakePhrase} from '../wake-match';
import {REQUIRED_ENROLL_SAMPLES, clearWakeTemplates, hasWakeTemplates, wakeTemplateCount} from '../wake-templates';
import {primeVoiceCue} from './cues';
import {
  beginWakeTraining, cancelWakeTraining, dictationState, formatDuration,
  setVoiceMode, setWakeStandby, updateVoiceCommand, voiceModeSupported,
} from './state';

function parseDuration(raw: string): number {
  const clean = raw.trim().toLowerCase();
  if (/^\d+(?:\.\d+)?m$/.test(clean)) return Number(clean.slice(0, -1)) * 60;
  if (/^\d+(?:\.\d+)?s?$/.test(clean)) return Number(clean.replace(/s$/, ''));
  return Number.NaN;
}

function parseToggle(raw: string | undefined, current: boolean, usage: string): boolean {
  if (raw === undefined) return !current;
  if (raw === 'on') return true;
  if (raw === 'off') return false;
  throw new CommandRefused(usage);
}

function requireDictationEnabled() {
  if (!dictationState.enabled) {
    throw new CommandRefused('Dictation is off for your company. An administrator turns it on in Admin › Voice.');
  }
}

function handleWakeCommand(rawParts: string[], parts: string[]) {
  requireDictationEnabled();
  if (!dictationState.wakeAllowed) throw new CommandRefused('Wake-word standby is off for your company. An administrator can allow it in Admin › Voice.');
  if (!wakeWordSupported()) throw new CommandRefused('This browser cannot run local wake-word standby. Hold Talk to dictate instead.');
  if (parts[1] === 'phrase' || parts[1] === 'word') {
    const phraseArg = rawParts.slice(2).join(' ').trim();
    if (!phraseArg) {
      return `Wake phrase is "${wakePhrase()}". Type /voice wake phrase <words> to change it, or /voice wake phrase reset.`;
    }
    if (phraseArg.toLowerCase() === 'reset' || phraseArg.toLowerCase() === 'default') {
      setWakePhrase('');
      return done(`Wake phrase reset to "${WAKE_PHRASE}".`);
    }
    if (!isValidWakePhrase(phraseArg)) {
      throw new CommandRefused('Choose a wake phrase of 3 to 40 letters or numbers (for example, "Hey Computer").');
    }
    const saved = setWakePhrase(phraseArg);
    return done(`Wake phrase set to "${saved}".`);
  }
  if (parts[1] === 'train' || parts[1] === 'enroll') {
    const action = parts[2] || '';
    if (action === 'cancel' || action === 'stop') {
      if (!dictationState.activeEnrollSession) return 'Wake-phrase training is not running.';
      cancelWakeTraining();
      return done('Wake-phrase training cancelled.');
    }
    if (action === 'clear' || action === 'reset') {
      const phraseNow = wakePhrase();
      clearWakeTemplates(phraseNow);
      return done(`Cleared local wake-phrase training for "${phraseNow}".`);
    }
    if (parts.length > 2) throw new CommandRefused('Use /voice wake train, /voice wake train clear, or /voice wake train cancel.');
    const phraseNow = wakePhrase();
    const started = beginWakeTraining(phraseNow);
    if (!started.ok) throw new CommandRefused(started.reason);
    return `Say "${phraseNow}" ${REQUIRED_ENROLL_SAMPLES} times to train local wake detection. Type /voice wake train cancel to stop.`;
  }
  if (parts.length > 2) throw new CommandRefused('Use /voice wake on, /voice wake off, /voice wake phrase <words>, or /voice wake train.');
  const next = parseToggle(parts[1], dictationState.wakeActive, 'Use /voice wake on, /voice wake off, /voice wake phrase <words>, or /voice wake train.');
  const autoSendEnabled = next && !sendsDictation();
  setWakeStandby(next, '', true);
  return done(next
    ? `Wake-word standby is on. Say "${wakePhrase()}" to speak a message.${autoSendEnabled ? ' Auto-send dictation was turned on.' : ''} Type /voice wake off to turn it off.`
    : 'Wake-word standby is off.');
}

function handleStyleCommand(parts: string[]) {
  if (!providerVoice()) throw new CommandRefused('Voice styles are available when Company voice is enabled. For browser voices, choose a voice in Account › Read aloud.');
  const choices = providerVoiceChoices();
  const def = defaultProviderVoice();
  const raw = (parts[1] || '').trim().toLowerCase();
  if (choices.length <= 1) {
    if (raw) throw new CommandRefused(`Your company's voice service only offers "${chosenProviderVoice() || def || 'the configured voice'}".`);
    return `Company voice is ${chosenProviderVoice() || def || 'configured by your company'}.`;
  }
  if (!raw) {
    return `Voice style is ${chosenProviderVoice()} (default: ${def}). Choices: ${choices.join(', ')}. Type /voice style <name> or /voice style default.`;
  }
  if (parts.length > 2) throw new CommandRefused(`Use /voice style <name> or /voice style default. Choices: ${choices.join(', ')}.`);
  if (raw === 'default' || raw === 'reset') {
    setProviderVoiceChoice('');
    return done(`Voice style reset to company default (${def || choices[0]}).`);
  }
  const match = choices.find(item => item.toLowerCase() === raw);
  if (!match) throw new CommandRefused(`Unknown voice style "${parts[1]}". Choices: ${choices.join(', ')}, or default.`);
  setProviderVoiceChoice(match);
  return done(`Voice style set to ${match}.`);
}

function handleStatusCommand() {
  const items: string[] = [];
  if (dictationState.enabled) items.push(`Voice mode: ${dictationState.mode ? 'on' : 'off'}`);
  if (readAloudOffered()) {
    const rate = readRate();
    const activeStyle = chosenProviderVoice();
    const source = providerVoice() ? (activeStyle ? `company voice: ${activeStyle}` : 'company voice') : (chosenVoice()?.name || 'browser voice');
    items.push(`Read-back: ${autoRead() ? 'on' : 'off'} (${rate === 1 ? '1×' : `${rate}×`}, ${source})`);
  } else {
    items.push('Read-back: unavailable');
  }
  if (dictationState.enabled) {
    const phraseNow = wakePhrase();
    const trained = hasWakeTemplates(phraseNow);
    let wakeSummary = dictationState.wakeAllowed ? (dictationState.wakeActive ? `on ("${phraseNow}")` : `off ("${phraseNow}")`) : 'disabled by company';
    if (dictationState.wakeActive && dictationState.activeWakeSession) {
      const d = dictationState.activeWakeSession.diagnostics();
      const engineLabel = d.engine === 'hey_dezk' ? 'neural' : d.engine === 'custom' ? `trained (${wakeTemplateCount(phraseNow)} samples)` : 'local ASR';
      const detail = [engineLabel, `audio ${d.audioState}`, `${d.frames} frames`, `VAD ${d.maxProb.toFixed(2)}`];
      if (d.lastScore > 0) detail.push(`score ${d.lastScore.toFixed(2)}`);
      if (d.lastHeard) detail.push(`last heard "${d.lastHeard}"`);
      if (d.lastError) detail.push(`error: ${d.lastError}`);
      wakeSummary = `on ("${phraseNow}", ${detail.join(', ')})`;
    } else if (dictationState.wakeAllowed && trained) {
      wakeSummary = `off ("${phraseNow}", trained ${wakeTemplateCount(phraseNow)} samples)`;
    }
    items.push(`Wake word: ${wakeSummary}`);
    items.push(`Interrupt: ${interruptsReading() ? 'on' : 'off'}`);
    items.push(`Auto-send: ${sendsDictation() ? `on (${sendDelaySeconds() === 0 ? 'immediately' : `${sendDelaySeconds()} s`})` : 'off'}`);
    items.push(`Pause: ${pauseSeconds()} s · Idle timeout: ${formatDuration(noSpeechSeconds())}`);
  }
  return items.join(' · ');
}

function handleSpeedCommand(parts: string[]) {
  if (!readAloudOffered()) throw new CommandRefused('Read-aloud is off for your company or browser.');
  if (!parts[1]) {
    const current = readRate();
    return `Read-back speed is ${current === 1 ? 'Normal (1×)' : `${current}×`}. Choices: ${RATES.join(', ')}.`;
  }
  const current = readRate();
  let next: number;
  if (parts.length > 2) next = Number.NaN;
  else if (parts[1] === 'normal') next = 1;
  else if (parts[1] === 'faster') next = RATES[Math.min(RATES.length - 1, Math.max(0, RATES.indexOf(current)) + 1)];
  else if (parts[1] === 'slower') next = RATES[Math.max(0, RATES.indexOf(current) - 1)];
  else next = Number(parts[1].replace(/[x×]$/, ''));
  if (!RATES.includes(next)) throw new CommandRefused(`Choose a speed from ${RATES.join(', ')}, or faster / slower.`);
  setReadRate(next);
  return done(`Read-back speed set to ${next === 1 ? 'Normal (1×)' : `${next}×`}.`);
}

function handleVoiceCommand(argument = '') {
  const rawParts = argument.trim().split(/\s+/).filter(Boolean);
  const parts = rawParts.map(item => item.toLowerCase());
  const sub = parts[0] || '';
  if (!sub) {
    if (dictationState.mode) { setVoiceMode(false); return 'Voice mode is off.'; }
    requireDictationEnabled();
    if (!voiceModeSupported()) throw new CommandRefused('This browser cannot listen for a pause. Hold Talk to dictate instead.');
    setVoiceMode(true);
    // A phone speaks only after a tap; the command's Enter is one.
    primeSpeech(); primeVoiceCue();
    return 'Voice mode is on. Speak, then pause: your words go into the message box. Type /voice to turn it off.';
  }
  if (sub === 'on') {
    if (dictationState.mode) return 'Voice mode is already on.';
    requireDictationEnabled();
    if (!voiceModeSupported()) throw new CommandRefused('This browser cannot listen for a pause. Hold Talk to dictate instead.');
    setVoiceMode(true);
    primeSpeech(); primeVoiceCue();
    return done('Voice mode is on. Speak, then pause: your words go into the message box. Type /voice off to turn it off.');
  }
  if (sub === 'off') {
    if (!dictationState.mode && !dictationState.wakeActive) return 'Voice mode is already off.';
    dictationState.returnToWake = false;
    if (dictationState.mode) setVoiceMode(false);
    if (dictationState.wakeActive) setWakeStandby(false, '', true);
    return done('Voice mode is off.');
  }
  if (sub === 'wake' || sub === 'wake-word' || sub === 'standby') return handleWakeCommand(rawParts, parts);
  if (sub === 'read' || sub === 'readback' || sub === 'read-back' || sub === 'auto') {
    if (!readAloudOffered()) throw new CommandRefused('Read-aloud is off for your company or browser.');
    if (parts.length > 2) throw new CommandRefused('Use /voice read on or /voice read off.');
    const next = parseToggle(parts[1], autoRead(), 'Use /voice read on or /voice read off.');
    setAutoRead(next);
    if (next && (dictationState.mode || dictationState.wakeActive)) setModeReading(true);
    return done(next ? 'Read-back is on. Replies will be read aloud.' : 'Read-back is off. Replies will not be read aloud.');
  }
  if (sub === 'interrupt' || sub === 'barge' || sub === 'barge-in') {
    requireDictationEnabled();
    if (parts.length > 2) throw new CommandRefused('Use /voice interrupt on or /voice interrupt off.');
    const next = parseToggle(parts[1], interruptsReading(), 'Use /voice interrupt on or /voice interrupt off.');
    setInterruptsReading(next);
    return done(next
      ? 'Talk-back interruption is on. Speaking in voice mode stops the active reply and records your message.'
      : 'Talk-back interruption is off. Voice mode waits until the reply finishes.');
  }
  if (sub === 'stop' || sub === 'mute' || sub === 'quiet') { stopReading(true); return done('Stopped reading aloud.'); }
  if (sub === 'replay' || sub === 'repeat') {
    if (!readAloudOffered()) throw new CommandRefused('Read-aloud is off for your company or browser.');
    if (!replayLastReply()) throw new CommandRefused('There is no completed reply in this conversation to read aloud.');
    return 'Reading the latest reply aloud.';
  }
  if (sub === 'send' || sub === 'autosend' || sub === 'auto-send') {
    requireDictationEnabled();
    if (parts.length > 2) throw new CommandRefused('Use /voice send on or /voice send off.');
    const next = parseToggle(parts[1], sendsDictation(), 'Use /voice send on or /voice send off.');
    setSendsDictation(next);
    const delay = sendDelaySeconds();
    return done(next
      ? (delay === 0 ? 'Auto-send is on (sends immediately).' : `Auto-send is on (sends after ${delay} s).`)
      : 'Auto-send is off. Dictated text stays in the message box.');
  }
  if (sub === 'speed' || sub === 'rate') return handleSpeedCommand(parts);
  if (sub === 'timeout' || sub === 'cancel' || sub === 'idle') {
    requireDictationEnabled();
    if (!parts[1]) return `Voice mode idle timeout is ${formatDuration(noSpeechSeconds())}. Choices: ${NO_SPEECH_SECONDS.join(', ')} seconds.`;
    const next = parts.length > 2 ? Number.NaN : parseDuration(parts[1]);
    if (!NO_SPEECH_SECONDS.includes(next)) throw new CommandRefused(`Choose an idle timeout from ${NO_SPEECH_SECONDS.join(', ')} seconds.`);
    setNoSpeechSeconds(next);
    return done(`Voice mode idle timeout set to ${formatDuration(next)}.`);
  }
  if (sub === 'delay' || sub === 'send-delay') {
    requireDictationEnabled();
    const label = (seconds: number) => seconds === 0 ? '0 seconds (sends immediately)' : formatDuration(seconds);
    if (!parts[1]) return `Auto-send delay is ${label(sendDelaySeconds())}. Choices: ${SEND_DELAYS.join(', ')} seconds.`;
    const next = parts.length > 2 ? Number.NaN : parseDuration(parts[1]);
    if (!SEND_DELAYS.includes(next)) throw new CommandRefused(`Choose an auto-send delay from ${SEND_DELAYS.join(', ')} seconds.`);
    setSendDelaySeconds(next);
    return done(`Auto-send delay set to ${label(next)}.`);
  }
  if (sub === 'pause') {
    requireDictationEnabled();
    if (!parts[1]) return `End-of-speech pause is ${formatDuration(pauseSeconds())}. Choices: ${PAUSE_SECONDS.join(', ')} seconds.`;
    const next = parts.length > 2 ? Number.NaN : parseDuration(parts[1]);
    if (!PAUSE_SECONDS.includes(next)) throw new CommandRefused(`Choose a pause from ${PAUSE_SECONDS.join(', ')} seconds.`);
    setPauseSeconds(next);
    return done(`End-of-speech pause set to ${formatDuration(next)}.`);
  }
  if (sub === 'style') return handleStyleCommand(parts);
  if (sub === 'status') return handleStatusCommand();
  if (sub === 'help') {
    return 'Voice commands: /voice [on|off], /voice style [<name>|default], /voice wake [on|off|phrase <words>|train [clear|cancel]], /voice read [on|off], /voice interrupt [on|off], /voice stop, /voice replay, /voice send [on|off], /voice speed <rate|faster|slower>, /voice pause <sec>, /voice delay <sec>, /voice timeout <sec>, /voice status.';
  }
  throw new CommandRefused('Unknown /voice option. Try: on, off, style, wake on|off, read on|off, interrupt on|off, stop, replay, send on|off, speed, pause, delay, timeout, or status.');
}

export function registerVoiceCommand() {
  subscribeReadAloud(updateVoiceCommand);
  updateVoiceCommand();
  setCommandHandler('voice', async (argument = '') => handleVoiceCommand(argument));
}
