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

const STORAGE_KEY_PREFIX = 'dezk:voice-wake-templates:v1';
const MAX_STORED_PHRASES = 6;
let ownerId = '';

export function setWakeTemplatesOwner(member: string): void {
  const next = member || '';
  if (next === ownerId) return;
  ownerId = next;
  notify();
}

function storageKey(): string {
  return ownerId ? `${STORAGE_KEY_PREFIX}:${ownerId}` : STORAGE_KEY_PREFIX;
}

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('platform-signed-out', () => {
    try {
      for (const key of Object.keys(localStorage)) {
        if (key === STORAGE_KEY_PREFIX || key.startsWith(`${STORAGE_KEY_PREFIX}:`)) {
          localStorage.removeItem(key);
        }
      }
    } catch { /* ignore */ }
    ownerId = '';
    notify();
  });
}

// Global 96-dim speech-embedding mean computed over 42.87 hours of LibriSpeech train-clean-100
// (CC BY 4.0). Subtracting this removes the positive-orthant DC bias of the Apache-2.0
// openWakeWord speech-embedding CNN, separating matched phrases (~0.70-0.95) from unrelated speech.
export const EMBEDDING_MEAN = new Float32Array([
  -10.5648, 14.4797, 4.1948, 3.9948, 4.0324, 25.0628, 10.0870, -1.9426,
  10.3253, 19.0453, -14.9174, -5.0923, 7.6150, -4.4484, -4.0084, 6.7864,
  2.7360, -6.2448, 4.3764, -5.4753, 5.4525, 16.9988, -10.9245, 3.4021,
  -4.0258, 9.2762, -19.0950, 4.8019, 10.0775, 5.2737, -19.4033, 11.2568,
  -24.5697, -3.4249, -4.8257, 7.5573, 24.5258, 22.6628, 2.1409, 23.8782,
  -4.2478, 4.2306, 47.4226, -17.6516, -6.5487, -6.1003, -13.4403, 7.2096,
  15.9105, 1.9687, -14.5901, 8.2522, 7.5247, -11.8735, -12.4794, -14.5225,
  -6.9754, 27.0243, -17.1727, -6.5429, 4.2044, 10.1690, 1.3044, -5.0699,
  23.1534, 11.7811, -5.5704, -6.9200, -8.2733, -6.6887, -0.6953, 16.3462,
  1.8654, -13.8876, 20.2723, 0.0074, -4.4721, -10.0642, -22.7900, -30.2774,
  6.9851, 18.9075, 17.2574, -7.3494, 14.4533, 7.1542, 4.2226, -6.2744,
  -3.2606, 30.2171, -0.8454, 17.4045, 19.6066, -21.7771, 5.4581, 17.0793,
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
    const raw = localStorage.getItem(storageKey());
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? parsed as Record<string, StoredRecord> : {};
  } catch {
    return {};
  }
}

function writeStore(store: Record<string, StoredRecord>): boolean {
  const entries = Object.entries(store).sort((a, b) => (b[1]?.updatedAt || 0) - (a[1]?.updatedAt || 0));
  const bounded = Object.fromEntries(entries.slice(0, MAX_STORED_PHRASES));
  const key = storageKey();
  try {
    if (Object.keys(bounded).length === 0) localStorage.removeItem(key);
    else localStorage.setItem(key, JSON.stringify(bounded));
    return true;
  } catch {
    return false;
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
  if (!writeStore(store)) return false;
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
