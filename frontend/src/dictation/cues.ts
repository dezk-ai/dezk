/* Synthesized audio cues for voice mode send confirmation and wake-word acknowledgment. */

/* The cue's audio context. Safari (and every browser on iOS) starts or resumes a context only during a tap or key
 * press, and an automatic send has none. So the gesture that turns voice mode on unlocks one context, each cue reuses
 * it, and voice mode off closes it: no audio resources stay open while voice mode is off. */
let cueContext: AudioContext | null = null;

function cueAudio(): AudioContext | null {
  if (cueContext) return cueContext;
  if (typeof window === 'undefined' || typeof window.AudioContext === 'undefined') return null;
  try { cueContext = new window.AudioContext(); } catch { return null; }
  return cueContext;
}

/* Call in the gesture that turns voice mode on. */
export function primeVoiceCue() {
  const context = cueAudio();
  if (context?.state === 'suspended' && typeof context.resume === 'function') void context.resume().catch(() => undefined);
}

export function closeVoiceCue() {
  const context = cueContext;
  cueContext = null;
  void context?.close?.().catch(() => undefined);
}

/* Play a short, soft synthesized "dink" to acknowledge that a prompt was sent while voice mode is active.
 * It never throws if audio is unavailable. */
export function playVoiceSendCue() {
  const context = cueAudio();
  if (!context) return;
  if (typeof context.createOscillator !== 'function' || typeof context.createGain !== 'function' || !context.destination) return;
  let closed = false, guard = 0;
  let fundamental: OscillatorNode | null = null, harmonic: OscillatorNode | null = null;
  let fundamentalGain: GainNode | null = null, harmonicGain: GainNode | null = null;
  const finish = () => {
    if (closed) return;
    closed = true;
    if (guard) { window.clearTimeout(guard); guard = 0; }
    try { fundamental?.disconnect(); harmonic?.disconnect(); fundamentalGain?.disconnect(); harmonicGain?.disconnect(); }
    catch { /* ignore */ }
  };
  const schedule = () => {
    if (closed) return;
    if (guard) { window.clearTimeout(guard); guard = 0; }
    try {
      const now = context.currentTime || 0;
      // Crisp percussive B5 fundamental with a quiet, fast-decaying octave shimmer.
      fundamental = context.createOscillator();
      fundamentalGain = context.createGain();
      fundamental.type = 'sine';
      fundamental.frequency.setValueAtTime(987.77, now);
      fundamentalGain.gain.setValueAtTime(0.0001, now);
      fundamentalGain.gain.linearRampToValueAtTime(0.14, now + 0.006);
      fundamentalGain.gain.exponentialRampToValueAtTime(0.0001, now + 0.14);
      fundamental.connect(fundamentalGain);
      fundamentalGain.connect(context.destination);

      harmonic = context.createOscillator();
      harmonicGain = context.createGain();
      harmonic.type = 'sine';
      harmonic.frequency.setValueAtTime(1975.53, now);
      harmonicGain.gain.setValueAtTime(0.0001, now);
      harmonicGain.gain.linearRampToValueAtTime(0.03, now + 0.004);
      harmonicGain.gain.exponentialRampToValueAtTime(0.0001, now + 0.065);
      harmonic.connect(harmonicGain);
      harmonicGain.connect(context.destination);

      fundamental.onended = finish;
      fundamental.start(now);
      fundamental.stop(now + 0.15);
      harmonic.start(now);
      harmonic.stop(now + 0.075);
      guard = window.setTimeout(finish, 350);
    } catch {
      finish();
    }
  };
  if (context.state === 'suspended' && typeof context.resume === 'function') {
    guard = window.setTimeout(finish, 350);
    void context.resume().then(schedule, finish);
  } else {
    schedule();
  }
}

/* Play a short rising two-tone wake acknowledgment cue when the wake phrase confirms (ADR 0312). */
export function playVoiceWakeCue() {
  const context = cueAudio();
  if (!context) return;
  if (typeof context.createOscillator !== 'function' || typeof context.createGain !== 'function' || !context.destination) return;
  let closed = false, guard = 0;
  let osc1: OscillatorNode | null = null, osc2: OscillatorNode | null = null;
  let gain1: GainNode | null = null, gain2: GainNode | null = null;
  const finish = () => {
    if (closed) return;
    closed = true;
    if (guard) { window.clearTimeout(guard); guard = 0; }
    try { osc1?.disconnect(); osc2?.disconnect(); gain1?.disconnect(); gain2?.disconnect(); } catch { /* ignore */ }
  };
  const schedule = () => {
    if (closed) return;
    if (guard) { window.clearTimeout(guard); guard = 0; }
    try {
      const now = context.currentTime || 0;
      osc1 = context.createOscillator(); gain1 = context.createGain();
      osc1.type = 'sine'; osc1.frequency.setValueAtTime(587.33, now); // D5
      gain1.gain.setValueAtTime(0.0001, now);
      gain1.gain.linearRampToValueAtTime(0.12, now + 0.008);
      gain1.gain.exponentialRampToValueAtTime(0.0001, now + 0.11);
      osc1.connect(gain1); gain1.connect(context.destination);

      osc2 = context.createOscillator(); gain2 = context.createGain();
      osc2.type = 'sine'; osc2.frequency.setValueAtTime(880.0, now + 0.075); // A5
      gain2.gain.setValueAtTime(0.0001, now + 0.075);
      gain2.gain.linearRampToValueAtTime(0.14, now + 0.085);
      gain2.gain.exponentialRampToValueAtTime(0.0001, now + 0.21);
      osc2.connect(gain2); gain2.connect(context.destination);

      osc2.onended = finish;
      osc1.start(now); osc1.stop(now + 0.12);
      osc2.start(now + 0.075); osc2.stop(now + 0.22);
      guard = window.setTimeout(finish, 400);
    } catch { finish(); }
  };
  if (context.state === 'suspended' && typeof context.resume === 'function') {
    guard = window.setTimeout(finish, 400);
    void context.resume().then(schedule, finish);
  } else {
    schedule();
  }
}
