/* Real-time streaming dictation client over same-origin `/chat/speech/stream` (ADR 0305).
 *
 * Converts 16 kHz mono Float32 frames from `dezk-vad-capture` into 24 kHz mono signed 16-bit LE PCM
 * (OpenAI Realtime `pcm16` format) and streams them while the member is still speaking. Receives live
 * `committed`, `delta`, `completed`, and `commit_synced` transcript events and waits for every
 * committed segment before resolving `commit()`. If the WebSocket is unavailable, overflows its
 * pre-handshake buffer, times out before all segments complete, or fails at any point, callers fall
 * back seamlessly to `/api/speech/transcribe` with the complete recorded clip. */

let streamingOffered = false;

export function setStreamingDictation(on: boolean | undefined) {
  streamingOffered = on === true;
}

export function streamingDictationEnabled(): boolean {
  return streamingOffered && typeof window !== 'undefined' && typeof window.WebSocket !== 'undefined';
}

/* Linearly upsample 16 kHz Float32 mono PCM ([-1, 1]) to 24 kHz signed 16-bit LE PCM (2:3 ratio). */
export function float32_16kToPcm16_24k(input: Float32Array): ArrayBuffer {
  const n = input.length;
  if (n === 0) return new ArrayBuffer(0);
  const outLen = Math.floor((n * 3) / 2);
  const out = new Int16Array(outLen);
  const last = n - 1;
  for (let i = 0; i < outLen; i++) {
    const src = (i * 2) / 3;
    const idx = Math.floor(src);
    const frac = src - idx;
    const a = input[idx];
    const b = idx < last ? input[idx + 1] : a;
    const sample = Math.max(-1, Math.min(1, a + (b - a) * frac));
    out[i] = sample < 0 ? Math.round(sample * 0x8000) : Math.round(sample * 0x7fff);
  }
  return out.buffer;
}

export type SpeechStreamSession = {
  /** Feed one 16 kHz mono Float32 frame (buffered until handshake completes). */
  sendAudio(samples16k: Float32Array): void;
  /** Flush any pending audio and wait for all committed segments to complete, or null to fall back. */
  commit(timeoutMs?: number): Promise<string | null>;
  /** Current live transcript text (completed segments + in-flight deltas in segment order). */
  currentText(): string;
  /** Whether the stream is usable (not errored, overflowed, or closed prematurely). */
  isHealthy(): boolean;
  /** Immediately abort and close the WebSocket without waiting for a transcript. */
  close(): void;
};

export type SpeechStreamOptions = {
  onReady?: () => void;
  onText?: (text: string) => void;
  onSegmentComplete?: (fullText: string) => void;
  onError?: () => void;
};

const MAX_BUFFERED_CHUNKS = 160; // ~5 s of 32 ms frames (~480 KB PCM16) buffered while WS connects

export function startSpeechStream(options: SpeechStreamOptions = {}): SpeechStreamSession | null {
  if (!streamingDictationEnabled()) return null;
  let ws: WebSocket;
  try {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    ws = new WebSocket(`${proto}//${window.location.host}/chat/speech/stream`);
    ws.binaryType = 'arraybuffer';
  } catch {
    return null;
  }
  let ready = false;
  let healthy = true;
  let closed = false;
  let audioSent = false;
  let commitSynced = false;
  let pendingChunks: ArrayBuffer[] = [];
  const segmentOrder: string[] = [];
  const knownSegments = new Set<string>();
  const pendingItems = new Set<string>();
  const completedById = new Map<string, string>();
  const inFlight = new Map<string, string>();
  const anonymousCompleted: string[] = [];
  let commitResolve: ((text: string | null) => void) | null = null;
  let commitTimer = 0;

  const trackSegment = (id: string) => {
    if (!id || knownSegments.has(id)) return;
    knownSegments.add(id);
    segmentOrder.push(id);
  };

  const combinedText = () => {
    const parts: string[] = [];
    for (const id of segmentOrder) {
      const done = completedById.get(id);
      if (done !== undefined) {
        if (done) parts.push(done);
        continue;
      }
      const delta = inFlight.get(id)?.trim();
      if (delta) parts.push(delta);
    }
    for (const piece of anonymousCompleted) {
      if (piece) parts.push(piece);
    }
    const anonDelta = inFlight.get('')?.trim();
    if (anonDelta) parts.push(anonDelta);
    return parts.join(' ').replace(/\s+/g, ' ').trim();
  };

  const finishCommit = (value: string | null) => {
    if (commitTimer) { window.clearTimeout(commitTimer); commitTimer = 0; }
    const resolve = commitResolve;
    commitResolve = null;
    resolve?.(value);
  };

  const allCommittedCompleted = () => commitSynced && pendingItems.size === 0 && inFlight.size === 0;

  const maybeFinishCommit = () => {
    if (!commitResolve || !allCommittedCompleted()) return;
    const text = combinedText();
    finishCommit(text || null);
    close();
  };

  const fail = () => {
    healthy = false;
    pendingChunks = [];
    finishCommit(null);
    if (!closed) options.onError?.();
  };

  const close = () => {
    if (closed) return;
    closed = true;
    healthy = false;
    pendingChunks = [];
    finishCommit(null);
    try { ws.close(); } catch { /* ignore */ }
  };

  const flushBuffered = () => {
    if (!ready || !healthy || closed || ws.readyState !== WebSocket.OPEN) return;
    while (pendingChunks.length > 0) {
      const buf = pendingChunks.shift()!;
      try {
        ws.send(buf);
        audioSent = true;
      } catch {
        fail();
        close();
        return;
      }
    }
  };

  ws.onmessage = (event: MessageEvent) => {
    if (closed || typeof event.data !== 'string') return;
    let raw: unknown;
    try { raw = JSON.parse(event.data); } catch { return; }
    if (!raw || typeof raw !== 'object') return;
    const msg = raw as Record<string, unknown>;
    if (msg.type === 'ready') {
      ready = true;
      flushBuffered();
      options.onReady?.();
      return;
    }
    if (msg.type === 'committed') {
      const id = typeof msg.item_id === 'string' ? msg.item_id : '';
      if (id) {
        trackSegment(id);
        if (!completedById.has(id)) pendingItems.add(id);
      }
      return;
    }
    if (msg.type === 'commit_synced') {
      commitSynced = true;
      maybeFinishCommit();
      return;
    }
    if (msg.type === 'delta' && typeof msg.text === 'string') {
      const id = typeof msg.item_id === 'string' ? msg.item_id : '';
      if (id) {
        trackSegment(id);
        if (!completedById.has(id)) pendingItems.add(id);
      }
      const current = inFlight.get(id) || '';
      inFlight.set(id, msg.replace === true ? msg.text : current + msg.text);
      const text = combinedText();
      if (text) options.onText?.(text);
      return;
    }
    if (msg.type === 'completed' && typeof msg.text === 'string') {
      const id = typeof msg.item_id === 'string' ? msg.item_id : '';
      inFlight.delete(id);
      const piece = msg.text.trim();
      if (id) {
        trackSegment(id);
        pendingItems.delete(id);
        completedById.set(id, piece);
      } else if (piece) {
        anonymousCompleted.push(piece);
      }
      const text = combinedText();
      if (text) {
        options.onText?.(text);
        options.onSegmentComplete?.(text);
      }
      maybeFinishCommit();
      return;
    }
    if (msg.type === 'error') {
      fail();
      close();
    }
  };

  ws.onerror = () => { fail(); };
  ws.onclose = () => {
    if (commitResolve) {
      const text = combinedText();
      finishCommit(healthy && allCommittedCompleted() && text ? text : null);
    }
    healthy = false;
    pendingChunks = [];
  };

  return {
    sendAudio(samples16k: Float32Array) {
      if (closed || !healthy || samples16k.length === 0) return;
      const buf = float32_16kToPcm16_24k(samples16k);
      if (buf.byteLength === 0) return;
      if (ready && ws.readyState === WebSocket.OPEN) {
        try {
          ws.send(buf);
          audioSent = true;
        } catch {
          fail();
          close();
        }
      } else if (pendingChunks.length < MAX_BUFFERED_CHUNKS) {
        pendingChunks.push(buf);
      } else {
        // Never discard audio while appearing healthy: fail the stream so the caller
        // falls back to transcribing the complete recorded clip via /api/speech/transcribe.
        fail();
        close();
      }
    },
    commit(timeoutMs = 2500): Promise<string | null> {
      if (closed || !healthy || commitResolve) return Promise.resolve(null);
      flushBuffered();
      if (!audioSent || !ready || ws.readyState !== WebSocket.OPEN) {
        close();
        return Promise.resolve(null);
      }
      commitSynced = false;
      return new Promise<string | null>(resolve => {
        commitResolve = resolve;
        try {
          ws.send(JSON.stringify({type: 'commit'}));
        } catch {
          finishCommit(null);
          close();
          return;
        }
        commitTimer = window.setTimeout(() => {
          // Only accept the transcript on timeout if every committed segment actually finished;
          // otherwise return null so the caller falls back to the complete recorded clip.
          const text = combinedText();
          finishCommit(allCommittedCompleted() && text ? text : null);
          close();
        }, timeoutMs);
      });
    },
    currentText: combinedText,
    isHealthy: () => healthy && !closed,
    close,
  };
}
