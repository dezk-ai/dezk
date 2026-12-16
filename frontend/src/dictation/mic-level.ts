/* Zero-re-render live microphone activity level and browser audio-processing diagnostics helper. */

export type MicAudioState = 'quiet' | 'noise' | 'speech';

export type MicProcessingSettings = {
  noiseSuppression?: boolean;
  echoCancellation?: boolean;
  autoGainControl?: boolean;
};

const LEVEL_WRITE_INTERVAL_MS = 50;
const WAKE_HIT_PULSE_MS = 650;

const levelTargets = new Set<HTMLElement>();
const wakePulseTargets = new Set<HTMLElement>();

let currentState: MicAudioState = 'quiet';
let currentLevel = 0;
let lastRms = 0;
let lastWriteAt = 0;
let wakePulseTimer = 0;

function applyTarget(el: HTMLElement): void {
  el.dataset.audio = currentState;
  el.style.setProperty('--mic-level', currentLevel.toFixed(3));
}

function flushTargets(): void {
  levelTargets.forEach(applyTarget);
}

/** Read WebRTC audio processing flags actually active on the first microphone track, if supported. */
export function readMicProcessingSettings(stream: MediaStream | null | undefined): MicProcessingSettings | null {
  try {
    const track = stream?.getAudioTracks?.()?.[0];
    if (!track || typeof track.getSettings !== 'function') return null;
    const raw = track.getSettings() as Record<string, unknown>;
    if (!raw || typeof raw !== 'object') return null;
    const out: MicProcessingSettings = {};
    let found = false;
    for (const key of ['noiseSuppression', 'echoCancellation', 'autoGainControl'] as const) {
      if (typeof raw[key] === 'boolean') {
        out[key] = raw[key] as boolean;
        found = true;
      }
    }
    return found ? out : null;
  } catch {
    return null;
  }
}

/** Format boolean WebRTC audio processing flags as a compact diagnostic string for `/voice status`. */
export function formatMicProcessing(settings: MicProcessingSettings | null | undefined): string {
  if (!settings) return '';
  const parts: string[] = [];
  if (typeof settings.noiseSuppression === 'boolean') parts.push(`NS ${settings.noiseSuppression ? 'on' : 'off'}`);
  if (typeof settings.echoCancellation === 'boolean') parts.push(`AEC ${settings.echoCancellation ? 'on' : 'off'}`);
  if (typeof settings.autoGainControl === 'boolean') parts.push(`AGC ${settings.autoGainControl ? 'on' : 'off'}`);
  return parts.join(', ');
}

/** Register an element whose CSS `--mic-level` and `data-audio` mirror live microphone input without React renders. */
export function registerMicLevelTarget(el: HTMLElement | null): () => void {
  if (!el) return () => {};
  levelTargets.add(el);
  applyTarget(el);
  return () => {
    levelTargets.delete(el);
  };
}

/** Register the composer wake button so wake-word triggers can play a one-shot visual pulse. */
export function registerWakePulseTarget(el: HTMLElement | null): () => void {
  if (!el) return () => {};
  wakePulseTargets.add(el);
  return () => {
    wakePulseTargets.delete(el);
    delete el.dataset.wakeHit;
  };
}

/** Update live microphone RMS and classification (`quiet`, `noise`, or `speech`), throttled to ~20 fps. */
export function reportMicLevel(rms: number, state: MicAudioState): void {
  const safeRms = Number.isFinite(rms) && rms > 0 ? rms : 0;
  lastRms = safeRms;
  const normalized = Math.min(1, Math.sqrt(safeRms / 0.16));
  const stateChanged = state !== currentState;
  currentState = state;
  if (state === 'quiet' && normalized < 0.05) {
    currentLevel = 0;
  } else {
    const rate = normalized > currentLevel ? 0.55 : 0.25;
    currentLevel += (normalized - currentLevel) * rate;
  }
  const now = Date.now();
  if (!stateChanged && now - lastWriteAt < LEVEL_WRITE_INTERVAL_MS) return;
  lastWriteAt = now;
  flushTargets();
}

/** Immediately reset live meter visuals back to `quiet` and zero level. */
export function resetMicLevel(): void {
  currentState = 'quiet';
  currentLevel = 0;
  lastRms = 0;
  lastWriteAt = Date.now();
  flushTargets();
}

/** Return the latest mic audio state and raw RMS for `/voice status`. */
export function getMicAudioSnapshot(): {state: MicAudioState; rms: number} {
  return {state: currentState, rms: lastRms};
}

/** Trigger a brief one-shot pulse on registered wake-word toggle targets. */
export function pulseWakeHit(): void {
  if (wakePulseTimer) {
    window.clearTimeout(wakePulseTimer);
    wakePulseTimer = 0;
  }
  wakePulseTargets.forEach(el => {
    delete el.dataset.wakeHit;
    // Force a style flush so consecutive triggers replay the keyframe cleanly.
    void el.offsetWidth;
    el.dataset.wakeHit = '1';
  });
  wakePulseTimer = window.setTimeout(() => {
    wakePulseTimer = 0;
    wakePulseTargets.forEach(el => {
      delete el.dataset.wakeHit;
    });
  }, WAKE_HIT_PULSE_MS);
}
