import {wakePhrase} from '../read-aloud';
import {EARLY_PAUSE_MS, looksCompleteUtterance} from '../speech-endpoint';
import {startSpeechStream, streamingDictationEnabled} from '../speech-stream';
import {WAKE_PHRASE, normalizeWakePhrase, stripWakeByMode} from '../wake-match';
import {hasWakeTemplates, loadWakeTemplates} from '../wake-templates';
import {
  MAX_SINGLE_BREATH_REPLAY_FRAMES,
  type StandbyFrame,
  type WakeEngineKind,
  type WakeMonitorContext,
  type WakeStripMode,
} from './types';

export type ResolvedWakeEngine =
  | {ok: true; phrase: string; engine: WakeEngineKind; templates?: number[][]}
  | {ok: false; reason: string};

export function resolveWakeEngine(
  rawPhrase: string,
  capabilities: {heyDezkReady: boolean; owwReady: boolean; asrReady: boolean},
): ResolvedWakeEngine {
  const phrase = normalizeWakePhrase(rawPhrase);
  const isDefault = !phrase || phrase.toLowerCase() === WAKE_PHRASE.toLowerCase();
  if (isDefault && capabilities.heyDezkReady) {
    return {ok: true, phrase, engine: 'hey_dezk'};
  }
  if (capabilities.owwReady && hasWakeTemplates(phrase)) {
    return {
      ok: true,
      phrase,
      engine: 'custom',
      templates: loadWakeTemplates(phrase).map(t => Array.from(t)),
    };
  }
  if (!capabilities.asrReady) {
    return {
      ok: false,
      reason: isDefault
        ? `Wake-word standby could not load the built-in "${WAKE_PHRASE}" model or local speech recognition. Try again, or use /voice.`
        : `Wake-word standby cannot listen for "${phrase}" because local speech recognition did not load. Train this phrase or switch to "${WAKE_PHRASE}".`,
    };
  }
  return {ok: true, phrase, engine: 'asr'};
}

export function attachCaptureSpeechStream(
  ctx: WakeMonitorContext,
  replay: StandbyFrame[],
  behavior: {stripPrefix: boolean | WakeStripMode; markCommandHeardOnText: boolean},
): void {
  const {state, options} = ctx;
  if (!streamingDictationEnabled() || !options.onTranscript) return;
  if (replay.length > MAX_SINGLE_BREATH_REPLAY_FRAMES) return;

  const cleanText = (text: string): string => stripWakeByMode(text, behavior.stripPrefix, wakePhrase());

  state.streamHasText = false;
  const opened = startSpeechStream({
    onText: preview => {
      if (state.closed || !state.capturing || state.finishing) return;
      const cleaned = cleanText(preview);
      if (!cleaned) return;
      state.streamHasText = true;
      if (behavior.markCommandHeardOnText && !state.commandHeard) {
        state.commandHeard = true;
        state.captureLastSpeechAt = Date.now();
      }
      options.onPreview?.(cleaned, true);
    },
    onSegmentComplete: fullText => {
      if (state.closed || !state.capturing || state.finishing) return;
      const cleaned = cleanText(fullText);
      if (!cleaned) return;
      state.streamHasText = true;
      if (behavior.markCommandHeardOnText && !state.commandHeard) {
        state.commandHeard = true;
        state.captureLastSpeechAt = Date.now();
      }
      if (state.commandHeard
          && Date.now() - state.captureLastSpeechAt >= EARLY_PAUSE_MS
          && looksCompleteUtterance(cleaned)) {
        ctx.finishCapture();
      }
    },
    onError: () => {
      state.streamHasText = false;
    },
  });
  if (opened) {
    state.speechStream = opened;
    for (const item of replay) opened.sendAudio(item.samples);
  }
}
