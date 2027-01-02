const STALL_TIMEOUT_MS = 30000;
const MAX_DOWNLOAD_MS = 300000;
const PROGRESS_THROTTLE_MS = 200;
const PRELOAD_CLEANUP_MS = 30000;

const EXPECTED_ASSET_BYTES: Record<string, number> = {
  'ort-wasm-simd-threaded.mjs': 24738,
  'ort-wasm-simd-threaded.wasm': 14848852,
  'silero_vad_v5.onnx': 2327524,
  'melspectrogram.onnx': 1087958,
  'embedding_model.onnx': 1326578,
  'hey_dezk.onnx': 241473,
  'moonshine-vocab.json': 307260,
  'moonshine-tiny-encoder-int8.onnx': 7919835,
  'moonshine-tiny-decoder-int8.onnx': 20189512,
  'tinyasr.wasm': 1017517,
  'tinyasr-relaxed.wasm': 1012675,
  'tinyasr-en.tzf.gz': 35370459,
};

function concatChunks(chunks: Uint8Array[], totalBytes: number): Uint8Array {
  const out = new Uint8Array(totalBytes);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return out;
}

function abortError(reason: unknown): Error {
  if (reason instanceof Error) return reason;
  return new DOMException('Aborted', 'AbortError');
}

function raceWithSignal<T>(promise: Promise<T>, signal?: AbortSignal): Promise<T> {
  if (!signal) return promise;
  if (signal.aborted) return Promise.reject(abortError(signal.reason));
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => reject(abortError(signal.reason));
    signal.addEventListener('abort', onAbort, {once: true});
    promise.then(
      value => {
        signal.removeEventListener('abort', onAbort);
        resolve(value);
      },
      err => {
        signal.removeEventListener('abort', onAbort);
        reject(err);
      },
    );
  });
}

/**
 * Fetch an asset as raw bytes with an inactivity stall timer rather than a fixed wall-clock cap,
 * reporting decompressed byte progress so slow-but-making-progress transfers finish and cache.
 */
export async function fetchBytesWithStallTimeout(
  assetUrl: string,
  expectedBytes: number,
  onBytes?: (loaded: number, total: number) => void,
  externalSignal?: AbortSignal,
): Promise<Uint8Array> {
  if (externalSignal?.aborted) throw abortError(externalSignal.reason);
  const ctrl = new AbortController();
  let stallTimer: ReturnType<typeof setTimeout> | null = null;
  let maxTimer: ReturnType<typeof setTimeout> | null = null;
  let reader: ReadableStreamDefaultReader<Uint8Array> | null = null;

  const armStall = () => {
    if (stallTimer !== null) clearTimeout(stallTimer);
    stallTimer = setTimeout(() => ctrl.abort(new DOMException('Download stalled', 'TimeoutError')), STALL_TIMEOUT_MS);
  };
  const onExternalAbort = () => ctrl.abort(externalSignal?.reason);
  externalSignal?.addEventListener('abort', onExternalAbort, {once: true});

  try {
    armStall();
    maxTimer = setTimeout(() => ctrl.abort(new DOMException('Download exceeded max duration', 'TimeoutError')), MAX_DOWNLOAD_MS);
    const response = await fetch(assetUrl, {credentials: 'same-origin', signal: ctrl.signal});
    if (!response.ok) throw new Error(`Asset HTTP ${response.status}`);
    armStall();
    const headerLen = Number(response.headers?.get?.('Content-Length') || 0);
    const total = expectedBytes || (Number.isFinite(headerLen) && headerLen > 0 ? headerLen : 0);

    if (!response.body || typeof response.body.getReader !== 'function') {
      const bytes = new Uint8Array(await response.arrayBuffer());
      onBytes?.(bytes.byteLength, expectedBytes || bytes.byteLength);
      return bytes;
    }

    reader = response.body.getReader();
    const chunks: Uint8Array[] = [];
    let loaded = 0;
    let totalBytes = 0;
    for (;;) {
      const {done, value} = await reader.read();
      if (done) break;
      if (value && value.byteLength > 0) {
        armStall();
        chunks.push(value);
        totalBytes += value.byteLength;
        loaded = total > 0 ? Math.min(totalBytes, total) : totalBytes;
        onBytes?.(loaded, total || totalBytes);
      }
    }
    const finalTotal = total || totalBytes;
    onBytes?.(finalTotal, finalTotal);
    return concatChunks(chunks, totalBytes);
  } finally {
    if (stallTimer !== null) clearTimeout(stallTimer);
    if (maxTimer !== null) clearTimeout(maxTimer);
    externalSignal?.removeEventListener('abort', onExternalAbort);
    if (reader) {
      try { await reader.cancel(); } catch { /* ignore */ }
      try { reader.releaseLock(); } catch { /* ignore */ }
    }
  }
}

export type AssetLoader = {
  preload(urlFn: (name: string) => string, names: string[]): void;
  warm(urlFn: (name: string) => string, name: string, signal?: AbortSignal): Promise<void>;
  take(urlFn: (name: string) => string, name: string, signal?: AbortSignal): Promise<Uint8Array>;
  takeJson<T = unknown>(urlFn: (name: string) => string, name: string, signal?: AbortSignal): Promise<T>;
  resetProgress(): void;
};

/**
 * Parallel worker asset loader that deduplicates preloaded fetches, streams aggregate byte
 * progress throttled for UI display, and immediately drops references once consumed.
 */
export function createAssetLoader(onProgress: (loaded: number, total: number) => void): AssetLoader {
  const inflight = new Map<string, Promise<Uint8Array>>();
  const warmPromises = new Map<string, Promise<void>>();
  const cleanupTimers = new Map<string, ReturnType<typeof setTimeout>>();
  const progress = new Map<string, {loaded: number; total: number}>();
  const textDecoder = new TextDecoder('utf-8');
  let lastEmitAt = 0;
  let lastLoaded = -1;
  let lastTotal = -1;

  const emit = (force = false) => {
    let loaded = 0;
    let total = 0;
    for (const entry of progress.values()) {
      loaded += entry.loaded;
      total += entry.total;
    }
    if (total <= 0) return;
    const now = Date.now();
    if (!force && now - lastEmitAt < PROGRESS_THROTTLE_MS && loaded < total) return;
    if (loaded === lastLoaded && total === lastTotal) return;
    lastEmitAt = now;
    lastLoaded = loaded;
    lastTotal = total;
    onProgress(loaded, total);
  };

  const scheduleCleanup = (name: string, target: Promise<unknown>) => {
    const existing = cleanupTimers.get(name);
    if (existing !== undefined) clearTimeout(existing);
    const timer = setTimeout(() => {
      cleanupTimers.delete(name);
      if (inflight.get(name) === target) inflight.delete(name);
      if (warmPromises.get(name) === target) warmPromises.delete(name);
    }, PRELOAD_CLEANUP_MS);
    cleanupTimers.set(name, timer);
  };

  const clearCleanup = (name: string) => {
    const timer = cleanupTimers.get(name);
    if (timer !== undefined) {
      clearTimeout(timer);
      cleanupTimers.delete(name);
    }
  };

  const ensureEntry = (name: string) => {
    if (!progress.has(name)) {
      progress.set(name, {loaded: 0, total: EXPECTED_ASSET_BYTES[name] || 0});
    }
  };

  const startWarm = (urlFn: (name: string) => string, name: string): Promise<void> => {
    const existing = warmPromises.get(name);
    if (existing) return existing;
    ensureEntry(name);
    const expected = EXPECTED_ASSET_BYTES[name] || 0;
    const promise = fetchBytesWithStallTimeout(urlFn(name), expected, (loaded, total) => {
      const entry = progress.get(name);
      if (entry) {
        entry.loaded = loaded;
        if (total > entry.total) entry.total = total;
        emit(loaded >= entry.total && entry.total > 0);
      }
    }).then(
      () => undefined,
      err => {
        if (warmPromises.get(name) === promise) warmPromises.delete(name);
        progress.delete(name);
        throw err;
      },
    );
    warmPromises.set(name, promise);
    void promise.then(() => {
      if (warmPromises.get(name) === promise) scheduleCleanup(name, promise);
    }, () => {});
    return promise;
  };

  const startFetch = (urlFn: (name: string) => string, name: string, signal?: AbortSignal): Promise<Uint8Array> => {
    const existing = inflight.get(name);
    if (existing) return existing;
    ensureEntry(name);
    const expected = EXPECTED_ASSET_BYTES[name] || 0;
    const promise = fetchBytesWithStallTimeout(urlFn(name), expected, (loaded, total) => {
      const entry = progress.get(name);
      if (entry) {
        entry.loaded = loaded;
        if (total > entry.total) entry.total = total;
        emit(loaded >= entry.total && entry.total > 0);
      }
    }, signal).catch(err => {
      clearCleanup(name);
      if (inflight.get(name) === promise) inflight.delete(name);
      progress.delete(name);
      throw err;
    });
    inflight.set(name, promise);
    void promise.then(() => {
      if (inflight.get(name) === promise) scheduleCleanup(name, promise);
    }, () => {});
    return promise;
  };

  const preload = (urlFn: (name: string) => string, names: string[]) => {
    for (const name of names) ensureEntry(name);
    for (const name of names) {
      if (name === 'ort-wasm-simd-threaded.mjs') void startWarm(urlFn, name).catch(() => {});
      else void startFetch(urlFn, name).catch(() => {});
    }
    emit(true);
  };

  const warm = (urlFn: (name: string) => string, name: string, signal?: AbortSignal): Promise<void> => {
    clearCleanup(name);
    const promise = startWarm(urlFn, name);
    return raceWithSignal(promise, signal).finally(() => {
      if (warmPromises.get(name) === promise) warmPromises.delete(name);
    });
  };

  const take = (urlFn: (name: string) => string, name: string, signal?: AbortSignal): Promise<Uint8Array> => {
    clearCleanup(name);
    const existing = inflight.get(name);
    const promise = existing ?? startFetch(urlFn, name, signal);
    return raceWithSignal(promise, signal).finally(() => {
      if (inflight.get(name) === promise) inflight.delete(name);
    });
  };

  const takeJson = async <T = unknown>(urlFn: (name: string) => string, name: string, signal?: AbortSignal): Promise<T> => {
    const bytes = await take(urlFn, name, signal);
    return JSON.parse(textDecoder.decode(bytes)) as T;
  };

  const resetProgress = () => {
    progress.clear();
    lastLoaded = -1;
    lastTotal = -1;
  };

  return {preload, warm, take, takeJson, resetProgress};
}
