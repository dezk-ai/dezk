import {
  MAX_CAPTURE_PENDING_FRAMES,
  MAX_PENDING_FRAMES,
  PREROLL_FRAMES,
  type PendingFrame,
  type StoredFrame,
  WAKE_HANDOFF_TIMEOUT_MS,
  WAKE_MAX_FRAMES,
  WAKE_POSTROLL_FRAMES,
  WAKE_PREROLL_FRAMES,
  WAKE_SILENCE_RESET_FRAMES,
} from './types';

export interface CaptureBufferState {
  preRoll: StoredFrame[];
  fallbackSeq: number;
  capturing: boolean;
  captured: Float32Array[];
  capturedSamples: number;
  pendingFrames: PendingFrame[];
  scheduledDrainEpoch: number;
  previewQueued: boolean;
  captureEpoch: number;
  wakeStandby: boolean;
  wakeFrames: StoredFrame[];
  lastWakeSnapshot: StoredFrame[];
  wakeCheckInFlight: boolean;
  wakeHandoffTimer: ReturnType<typeof setTimeout> | null;
  wakeSpeechActive: boolean;
  wakeLastSpeechIdx: number;
}

/** Create initial ring-buffer, capture, and wake-handoff state. */
export function createBufferState(): CaptureBufferState {
  return {
    preRoll: [],
    fallbackSeq: 0,
    capturing: false,
    captured: [],
    capturedSamples: 0,
    pendingFrames: [],
    scheduledDrainEpoch: -1,
    previewQueued: false,
    captureEpoch: 0,
    wakeStandby: false,
    wakeFrames: [],
    lastWakeSnapshot: [],
    wakeCheckInFlight: false,
    wakeHandoffTimer: null,
    wakeSpeechActive: false,
    wakeLastSpeechIdx: 0,
  };
}

/** Trim buffered wakeFrames back to WAKE_MAX_FRAMES while shifting wakeLastSpeechIdx. */
export function trimWakeFramesToStandbyCap(buf: CaptureBufferState): void {
  if (buf.wakeFrames.length > WAKE_MAX_FRAMES) {
    const drop = buf.wakeFrames.length - WAKE_MAX_FRAMES;
    buf.wakeFrames.splice(0, drop);
    buf.wakeLastSpeechIdx = Math.max(0, buf.wakeLastSpeechIdx - drop);
  }
}

/** Cancel any pending wake-handoff timer and release the checked wake snapshot. */
export function clearWakeHandoff(buf: CaptureBufferState, trimStandby = false): void {
  if (buf.wakeHandoffTimer !== null) {
    clearTimeout(buf.wakeHandoffTimer);
    buf.wakeHandoffTimer = null;
  }
  buf.wakeCheckInFlight = false;
  buf.lastWakeSnapshot = [];
  if (trimStandby && buf.wakeStandby && !buf.capturing) trimWakeFramesToStandbyCap(buf);
}

/** Hold expanded wakeFrames across postMessage handoff until capture-start or timeout. */
export function armWakeHandoffTimer(buf: CaptureBufferState): void {
  if (buf.wakeHandoffTimer !== null) clearTimeout(buf.wakeHandoffTimer);
  buf.wakeHandoffTimer = setTimeout(() => {
    clearWakeHandoff(buf, true);
  }, WAKE_HANDOFF_TIMEOUT_MS);
}

/** Reset wake-word burst tracking and handoff state. */
export function resetWakeBurst(buf: CaptureBufferState): void {
  buf.wakeFrames = [];
  clearWakeHandoff(buf);
  buf.wakeSpeechActive = false;
  buf.wakeLastSpeechIdx = 0;
}

/** Clear all ring-buffer, capture, and wake-standby buffers on session reset. */
export function resetBuffersForSession(buf: CaptureBufferState): void {
  buf.preRoll = [];
  buf.fallbackSeq = 0;
  resetWakeBurst(buf);
  buf.wakeStandby = false;
  buf.capturing = false;
  buf.captured = [];
  buf.capturedSamples = 0;
}

/** Push a standby frame onto the pre-roll ring buffer and active wake burst buffer. */
export function recordStandbyFrame(buf: CaptureBufferState, stored: StoredFrame): void {
  if (buf.wakeStandby) {
    // Seed wakeFrames from preRoll at VAD speech onset so Moonshine decodes a tight speech burst
    // (~512 ms leading pre-roll) instead of multi-second leading silence that suppresses short wake phrases.
    if (!buf.wakeSpeechActive) {
      if (stored.isSpeech) {
        buf.wakeSpeechActive = true;
        buf.wakeFrames = buf.preRoll.slice(-WAKE_PREROLL_FRAMES);
        buf.wakeFrames.push(stored);
        buf.wakeLastSpeechIdx = buf.wakeFrames.length;
      }
    } else {
      buf.wakeFrames.push(stored);
      if (stored.isSpeech) buf.wakeLastSpeechIdx = buf.wakeFrames.length;
      else if (!buf.wakeCheckInFlight && buf.wakeFrames.length - buf.wakeLastSpeechIdx >= WAKE_SILENCE_RESET_FRAMES) {
        buf.wakeSpeechActive = false;
        buf.wakeFrames = [];
        buf.wakeLastSpeechIdx = 0;
      }
      const wakeCap = buf.wakeCheckInFlight ? MAX_CAPTURE_PENDING_FRAMES : WAKE_MAX_FRAMES;
      if (buf.wakeFrames.length > wakeCap) {
        const drop = buf.wakeFrames.length - wakeCap;
        buf.wakeFrames.splice(0, drop);
        buf.wakeLastSpeechIdx = Math.max(0, buf.wakeLastSpeechIdx - drop);
      }
    }
  }
  buf.preRoll.push(stored);
  if (buf.preRoll.length > PREROLL_FRAMES) buf.preRoll.shift();
}

/** Enqueue an incoming frame onto the bounded pending queue and return its capture epoch. */
export function enqueuePendingFrame(buf: CaptureBufferState, samples: Float32Array, seq?: number): number {
  const epoch = buf.captureEpoch;
  buf.pendingFrames.push({samples, seq, epoch});
  const cap = buf.capturing ? MAX_CAPTURE_PENDING_FRAMES : MAX_PENDING_FRAMES;
  if (buf.pendingFrames.length > cap) {
    buf.pendingFrames.splice(0, buf.pendingFrames.length - cap);
  }
  return epoch;
}

/** Transition from standby/pre-roll into active capture using the requested handoff slice. */
export function startCaptureFromBuffers(
  buf: CaptureBufferState,
  opts: {useWakeFrames?: boolean; afterSeq?: number; includePreRoll?: boolean},
): void {
  if (buf.capturing) return;
  buf.capturing = true;
  if (opts.useWakeFrames) {
    // Merge the exact checked wake snapshot with every subsequent standby frame so a long
    // single-breath utterance or slow decode never drops the start of the command.
    const merged = buf.lastWakeSnapshot.slice();
    const after = merged.length > 0 ? merged[merged.length - 1].seq : -1;
    for (const f of buf.wakeFrames) {
      if (f.seq > after) merged.push(f);
    }
    buf.captured = merged.map(f => f.samples);
  } else if (typeof opts.afterSeq === 'number') {
    const after = opts.afterSeq;
    const fromWake = buf.wakeFrames.filter(f => f.seq > after);
    buf.captured = (fromWake.length > 0 ? fromWake : buf.preRoll.filter(f => f.seq > after)).map(f => f.samples);
  } else {
    buf.captured = opts.includePreRoll === false ? [] : buf.preRoll.map(f => f.samples);
  }
  buf.capturedSamples = buf.captured.reduce((sum, frame) => sum + frame.length, 0);
  buf.preRoll = [];
  resetWakeBurst(buf);
}

/** Finalize active capture and return captured frames, resetting standby/wake state. */
export function stopCaptureToFrames(buf: CaptureBufferState): Float32Array[] {
  const frames = buf.captured;
  buf.capturing = false;
  buf.captured = [];
  buf.capturedSamples = 0;
  buf.preRoll = [];
  resetWakeBurst(buf);
  return frames;
}

/** Discard active capture and standby wake frames after capture-cancel. */
export function cancelCaptureBuffers(buf: CaptureBufferState): void {
  buf.capturing = false;
  buf.captured = [];
  buf.capturedSamples = 0;
  buf.preRoll = [];
  resetWakeBurst(buf);
}

/** Preserve retry speech spoken after upToSeq during an overlapping wake check; returns true when preserved. */
export function sliceRetryWakeFrames(buf: CaptureBufferState, upToSeq: number): boolean {
  // Preserve any retry speech spoken while Moonshine was decoding the previous burst,
  // plus leading non-speech frames before it so soft /h/ onsets stay intact.
  const firstAfter = buf.wakeFrames.findIndex(f => f.seq > upToSeq);
  if (firstAfter >= 0) {
    const firstSpeechRel = buf.wakeFrames.slice(firstAfter).findIndex(f => f.isSpeech);
    if (firstSpeechRel >= 0) {
      const firstSpeechAbs = firstAfter + firstSpeechRel;
      let startAbs = firstSpeechAbs;
      const minStart = Math.max(0, firstSpeechAbs - WAKE_PREROLL_FRAMES);
      while (startAbs > minStart && !buf.wakeFrames[startAbs - 1].isSpeech) startAbs--;
      buf.wakeFrames = buf.wakeFrames.slice(startAbs);
      if (buf.wakeFrames.length > WAKE_MAX_FRAMES) {
        buf.wakeFrames = buf.wakeFrames.slice(-WAKE_MAX_FRAMES);
      }
      buf.wakeSpeechActive = true;
      let lastSpeech = 0;
      for (let i = 0; i < buf.wakeFrames.length; i++) {
        if (buf.wakeFrames[i].isSpeech) lastSpeech = i + 1;
      }
      buf.wakeLastSpeechIdx = lastSpeech;
      return true;
    }
  }
  return false;
}

/** Slice and clear wakeFrames for custom wake-phrase enrollment extraction. */
export function consumeEnrollFrames(buf: CaptureBufferState): {
  clipFrames: Float32Array[];
  speechFrameCount: number;
  speechSamples: number;
} {
  const endIdx = buf.wakeLastSpeechIdx > 0
    ? Math.min(buf.wakeFrames.length, buf.wakeLastSpeechIdx + WAKE_POSTROLL_FRAMES)
    : buf.wakeFrames.length;
  const slice = buf.wakeFrames.slice(0, endIdx);
  const speechFrameCount = slice.reduce((acc, f) => acc + (f.isSpeech ? 1 : 0), 0);
  const clipFrames = slice.map(f => f.samples);
  buf.wakeFrames = [];
  buf.wakeSpeechActive = false;
  buf.wakeLastSpeechIdx = 0;
  let speechSamples = 0;
  for (const f of clipFrames) speechSamples += f.length;
  return {clipFrames, speechFrameCount, speechSamples};
}

/** Snapshot the active wake burst for Moonshine wake-phrase verification, or null if empty. */
export function snapshotWakeBurstForCheck(buf: CaptureBufferState): {
  frames: Float32Array[];
  startSeq: number;
  checkedEndSeq: number;
} | null {
  if (!buf.wakeFrames.length) return null;
  if (buf.wakeHandoffTimer !== null) {
    clearTimeout(buf.wakeHandoffTimer);
    buf.wakeHandoffTimer = null;
  }
  const endIdx = buf.wakeLastSpeechIdx > 0
    ? Math.min(buf.wakeFrames.length, buf.wakeLastSpeechIdx + WAKE_POSTROLL_FRAMES)
    : buf.wakeFrames.length;
  const slice = buf.wakeFrames.slice(0, endIdx);
  buf.lastWakeSnapshot = slice;
  buf.wakeCheckInFlight = true;
  return {
    frames: slice.map(f => f.samples),
    startSeq: slice[0].seq,
    checkedEndSeq: slice[slice.length - 1].seq,
  };
}
