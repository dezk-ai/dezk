/* Real-time streaming dictation client over same-origin `/chat/speech/stream` (ADR 0305).
 *
 * Converts 16 kHz mono Float32 frames from `dezk-vad-capture` into 24 kHz mono signed 16-bit LE PCM
 * (OpenAI Realtime `pcm16` format) and streams them while the member is still speaking. Receives live
 * `delta` and `completed` transcript events and resolves immediately on `commit()`. If the WebSocket
 * is unavailable or fails at any point, callers fall back seamlessly to `/api/speech/transcribe`. */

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
  /** Flush any pending audio and wait briefly for the final authoritative transcript, or null to fall back. */
  commit(timeoutMs?: number): Promise<string | null>;
  /** Current live transcript text (completed segments + in-flight delta). */
  currentText(): string;
  /** Whether the stream is usable (not errored or closed prematurely). */
  isHealthy(): boolean;
  /** Immediately abort and close the WebSocket without waiting for a transcript. */
  close(): void;
};

export type SpeechStreamOptions = {
  onText?: (text: string) => void;
  onSegmentComplete?: (fullText: string) => void;
  onError?: () => void;
};

const MAX_BUFFERED_CHUNKS = 96; // ~3 s of 32 ms frames buffered while WS connects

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
  let sentAudioSinceCommit = false;
  let pendingChunks: ArrayBuffer[] = [];
  const completed: string[] = [];
  const inFlight = new Map<string, string>();
  let commitResolve: ((text: string | null) => void) | null = null;
  let commitTimer = 0;

  const combinedText = () => {
    const parts = completed.slice();
    for (const delta of inFlight.values()) {
      const t = delta.trim();
      if (t) parts.push(t);
    }
    return parts.join(' ').replace(/\s+/g, ' ').trim();
  };

  const finishCommit = (value: string | null) => {
    if (commitTimer) { window.clearTimeout(commitTimer); commitTimer = 0; }
    const resolve = commitResolve;
    commitResolve = null;
    resolve?.(value);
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
        sentAudioSinceCommit = true;
      } catch {
        fail();
        return;
      }
    }
  };

  ws.onmessage = (event: MessageEvent) => {
    if (closed || typeof event.data !== 'string') return;
    let msg: any;
    try { msg = JSON.parse(event.data); } catch { return; }
    if (!msg || typeof msg !== 'object') return;
    if (msg.type === 'ready') {
      ready = true;
      flushBuffered();
      return;
    }
    if (msg.type === 'delta' && typeof msg.text === 'string') {
      const id = typeof msg.item_id === 'string' ? msg.item_id : '';
      inFlight.set(id, (inFlight.get(id) || '') + msg.text);
      const text = combinedText();
      if (text) options.onText?.(text);
      return;
    }
    if (msg.type === 'completed' && typeof msg.text === 'string') {
      const id = typeof msg.item_id === 'string' ? msg.item_id : '';
      inFlight.delete(id);
      const piece = msg.text.trim();
      if (piece) completed.push(piece);
      sentAudioSinceCommit = false;
      const text = combinedText();
      if (text) {
        options.onText?.(text);
        options.onSegmentComplete?.(text);
      }
      if (commitResolve) {
        finishCommit(text || null);
        close();
      }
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
      finishCommit(healthy && text ? text : null);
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
          sentAudioSinceCommit = true;
        } catch {
          fail();
        }
      } else if (pendingChunks.length < MAX_BUFFERED_CHUNKS) {
        pendingChunks.push(buf);
      }
    },
    commit(timeoutMs = 2500): Promise<string | null> {
      if (closed || !healthy) return Promise.resolve(null);
      flushBuffered();
      const existing = combinedText();
      // If all audio was already finalized by server_vad and no new audio arrived since, resolve immediately!
      if (!sentAudioSinceCommit && inFlight.size === 0 && existing) {
        close();
        return Promise.resolve(existing);
      }
      if (!ready || ws.readyState !== WebSocket.OPEN) {
        close();
        return Promise.resolve(null);
      }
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
          const text = combinedText();
          finishCommit(text || null);
          close();
        }, timeoutMs);
      });
    },
    currentText: combinedText,
    isHealthy: () => healthy && !closed,
    close,
  };
}
