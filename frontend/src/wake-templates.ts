/* Local in-browser custom wake-phrase enrollment templates (ADR 0312 Tier 2).
 *
 * Stores 3 user-recorded speech-embedding templates per custom wake phrase in localStorage
 * (100% local to the browser; audio and embeddings never leave the device). Templates are
 * mean-centered against the global openWakeWord speech-embedding mean and L2-normalized so
 * live 80 ms speech embeddings can be matched via cosine similarity with near-zero false wakes. */

import {normalizeWakePhrase} from './wake-match';

export const EMBEDDING_DIM = 96;
export const TEMPLATE_FRAMES = 12; // trailing 12 * 80 ms = 960 ms of the 16-frame embedding window
export const TEMPLATE_LENGTH = TEMPLATE_FRAMES * EMBEDDING_DIM;
export const REQUIRED_ENROLL_SAMPLES = 3;
export const CUSTOM_WAKE_THRESHOLD = 0.62;

const STORAGE_KEY = 'dezk:voice-wake-templates:v1';
const MAX_STORED_PHRASES = 6;

// Global 96-dim speech-embedding mean computed over openWakeWord's 10.7-hour real-world
// validation set (speech, music, ambient noise). Subtracting this removes the positive-orthant
// DC bias of Google's speech-embedding CNN, separating matched phrases (~0.70-0.95) from
// unrelated speech (~0.10-0.54).
export const EMBEDDING_MEAN = new Float32Array([
  -7.9965, 15.6246, 2.8919, 0.1941, 7.1959, 23.3352, 11.3830, -3.9939,
  6.2034, 15.4752, -16.8138, -3.8189, 7.8465, -3.8141, -4.6159, 2.3793,
  1.7513, -3.0949, 4.2132, -11.2580, 4.3849, 19.2477, -10.7434, -1.2479,
  -4.8404, 11.5644, -19.7165, 7.0204, 10.0342, 1.9878, -15.7980, 10.3534,
  -23.4247, -2.8919, -7.4764, 4.9243, 28.5196, 20.9179, 1.0889, 25.2980,
  -6.3387, 4.3270, 42.5607, -18.2899, -9.2834, -7.7670, -12.7406, 4.6346,
  13.8266, -0.1457, -12.7383, 9.9602, 7.0456, -3.9442, -13.2643, -17.1140,
  -8.3238, 25.4943, -18.8251, -4.7601, 5.4919, 6.9314, 3.5336, -8.2354,
  21.1623, 16.5386, 0.9631, -11.1328, -6.9191, -4.0999, -0.4514, 14.6309,
  7.0405, -9.3431, 19.1044, 2.1228, -2.9594, -5.5882, -21.8966, -31.8135,
  6.1103, 14.2279, 15.6514, -6.7964, 12.9387, 2.9459, 4.2337, -7.5878,
  -0.8878, 30.0841, 4.2370, 16.3051, 21.2988, -22.7735, 6.9604, 17.7485,
]);

const listeners = new Set<() => void>();
function notify() { listeners.forEach(fn => fn()); }

export function subscribeWakeTemplates(fn: () => void): () => void {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}

function phraseKey(phrase: string): string {
  return normalizeWakePhrase(phrase).toLowerCase();
}

export function normalizeWakeTemplate(frames: Float32Array[]): Float32Array | null {
  if (!frames.length) return null;
  const out = new Float32Array(TEMPLATE_LENGTH);
  const tail = frames.length >= TEMPLATE_FRAMES ? frames.slice(-TEMPLATE_FRAMES) : frames;
  const offset = TEMPLATE_FRAMES - tail.length;
  let normSq = 0;
  for (let t = 0; t < tail.length; t++) {
    const src = tail[t];
    if (!src || src.length !== EMBEDDING_DIM) return null;
    const base = (offset + t) * EMBEDDING_DIM;
    for (let d = 0; d < EMBEDDING_DIM; d++) {
      const v = src[d] - EMBEDDING_MEAN[d];
      out[base + d] = v;
      normSq += v * v;
    }
  }
  const norm = Math.sqrt(normSq);
  if (!Number.isFinite(norm) || norm < 1e-4) return null;
  for (let i = 0; i < out.length; i++) out[i] /= norm;
  return out;
}

export function buildTemplateBank(rawTemplates: ArrayLike<number>[]): Float32Array[] {
  const bank: Float32Array[] = [];
  for (const raw of rawTemplates) {
    if (!raw || raw.length !== TEMPLATE_LENGTH) continue;
    const vec = new Float32Array(TEMPLATE_LENGTH);
    let normSq = 0;
    for (let i = 0; i < TEMPLATE_LENGTH; i++) {
      const v = Number(raw[i]) || 0;
      vec[i] = v;
      normSq += v * v;
    }
    const norm = Math.sqrt(normSq);
    if (!Number.isFinite(norm) || norm < 1e-4) continue;
    for (let i = 0; i < TEMPLATE_LENGTH; i++) vec[i] /= norm;
    bank.push(vec);
  }
  if (bank.length >= 2) {
    const centroid = new Float32Array(TEMPLATE_LENGTH);
    for (const vec of bank) {
      for (let i = 0; i < TEMPLATE_LENGTH; i++) centroid[i] += vec[i];
    }
    let normSq = 0;
    for (let i = 0; i < TEMPLATE_LENGTH; i++) normSq += centroid[i] * centroid[i];
    const norm = Math.sqrt(normSq);
    if (Number.isFinite(norm) && norm >= 1e-4) {
      for (let i = 0; i < TEMPLATE_LENGTH; i++) centroid[i] /= norm;
      bank.push(centroid);
    }
  }
  return bank;
}

export function scoreEmbeddingWindow(windowFrames: Float32Array[], bank: Float32Array[]): number {
  if (!bank.length || windowFrames.length < TEMPLATE_FRAMES) return 0;
  const vec = normalizeWakeTemplate(windowFrames);
  if (!vec) return 0;
  let best = -1;
  for (const tmpl of bank) {
    let dot = 0;
    for (let i = 0; i < TEMPLATE_LENGTH; i++) dot += vec[i] * tmpl[i];
    if (dot > best) best = dot;
  }
  return best;
}

function encodeTemplate(vec: Float32Array): string {
  const i16 = new Int16Array(TEMPLATE_LENGTH);
  for (let i = 0; i < TEMPLATE_LENGTH; i++) {
    const clamped = Math.max(-1, Math.min(1, vec[i]));
    i16[i] = Math.round(clamped * 32767);
  }
  const bytes = new Uint8Array(i16.buffer);
  let bin = '';
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin);
}

function decodeTemplate(encoded: string): Float32Array | null {
  try {
    const bin = atob(encoded);
    if (bin.length !== TEMPLATE_LENGTH * 2) return null;
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const i16 = new Int16Array(bytes.buffer);
    const out = new Float32Array(TEMPLATE_LENGTH);
    let normSq = 0;
    for (let i = 0; i < TEMPLATE_LENGTH; i++) {
      const v = i16[i] / 32767;
      out[i] = v;
      normSq += v * v;
    }
    const norm = Math.sqrt(normSq);
    if (!Number.isFinite(norm) || norm < 1e-4) return null;
    for (let i = 0; i < TEMPLATE_LENGTH; i++) out[i] /= norm;
    return out;
  } catch {
    return null;
  }
}

type StoredRecord = {encoded: string[]; updatedAt: number};

function readStore(): Record<string, StoredRecord> {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? parsed as Record<string, StoredRecord> : {};
  } catch {
    return {};
  }
}

function writeStore(store: Record<string, StoredRecord>): void {
  const entries = Object.entries(store).sort((a, b) => (b[1]?.updatedAt || 0) - (a[1]?.updatedAt || 0));
  const bounded = Object.fromEntries(entries.slice(0, MAX_STORED_PHRASES));
  try {
    if (Object.keys(bounded).length === 0) localStorage.removeItem(STORAGE_KEY);
    else localStorage.setItem(STORAGE_KEY, JSON.stringify(bounded));
  } catch {
    /* ignore storage quota errors */
  }
}

export function loadWakeTemplates(phrase: string): Float32Array[] {
  const key = phraseKey(phrase);
  if (!key) return [];
  const entry = readStore()[key];
  if (!entry || !Array.isArray(entry.encoded)) return [];
  const out: Float32Array[] = [];
  for (const item of entry.encoded) {
    if (typeof item !== 'string') continue;
    const decoded = decodeTemplate(item);
    if (decoded) out.push(decoded);
  }
  return out;
}

export function wakeTemplateCount(phrase: string): number {
  return loadWakeTemplates(phrase).length;
}

export function hasWakeTemplates(phrase: string): boolean {
  return wakeTemplateCount(phrase) >= REQUIRED_ENROLL_SAMPLES;
}

export function saveWakeTemplates(phrase: string, templates: Float32Array[]): boolean {
  const key = phraseKey(phrase);
  if (!key || !templates.length) return false;
  const encoded: string[] = [];
  for (const tmpl of templates) {
    if (tmpl.length !== TEMPLATE_LENGTH) return false;
    encoded.push(encodeTemplate(tmpl));
  }
  const store = readStore();
  store[key] = {encoded, updatedAt: Date.now()};
  writeStore(store);
  notify();
  return true;
}

export function clearWakeTemplates(phrase?: string): void {
  if (phrase === undefined) {
    writeStore({});
    notify();
    return;
  }
  const key = phraseKey(phrase);
  if (!key) return;
  const store = readStore();
  if (!(key in store)) return;
  delete store[key];
  writeStore(store);
  notify();
}
