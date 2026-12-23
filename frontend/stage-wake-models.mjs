/* Stage pinned MIT Moonshine Tiny INT8 ONNX + Apache-2.0 openWakeWord v0.5.1 backbone +
 * Hey Dezk classifier ONNX assets for local browser wake-word spotting (ADR 0312).
 * Downloads each remote file once into a local cache directory, verifies its exact SHA-256 digest
 * (fail-closed), extracts a compact Moonshine vocabulary JSON (~252 KB), and copies all assets
 * into tenancy/static/tenancy/chat-assets/vad/. */
import {createHash} from 'node:crypto';
import {copyFileSync, existsSync, mkdirSync, readFileSync, renameSync, writeFileSync} from 'node:fs';
import {homedir} from 'node:os';
import {dirname, join, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const OUT_DIR = resolve(HERE, '../tenancy/static/tenancy/chat-assets/vad');
const HF_REV = 'a6da1241cd305dcd64eab1edbd615f2bb9aabb95';
const HF_BASE = `https://huggingface.co/onnx-community/moonshine-tiny-ONNX/resolve/${HF_REV}`;
const OWW_BASE = 'https://github.com/dscripka/openWakeWord/releases/download/v0.5.1';

const REMOTE_FILES = [
  {
    url: `${HF_BASE}/onnx/encoder_model_int8.onnx`,
    cacheName: 'moonshine-tiny-encoder-int8.onnx',
    outName: 'moonshine-tiny-encoder-int8.onnx',
    sha256: '2981b85cfd6a4647ec37fe139e268cbc2c8a24102bf1fbb70dedeb7964995be8',
  },
  {
    url: `${HF_BASE}/onnx/decoder_model_merged_int8.onnx`,
    cacheName: 'moonshine-tiny-decoder-int8.onnx',
    outName: 'moonshine-tiny-decoder-int8.onnx',
    sha256: 'bd126e9e95c62b2236116f676f80877ddde488599631014149f92196cd8ae3a7',
  },
  {
    url: `${HF_BASE}/tokenizer.json`,
    cacheName: 'moonshine-tokenizer.json',
    outName: null,
    sha256: '7b913404bdd039af4756783218af4440bc07fb7d6d8258d677e34f95b3ec416f',
  },
  {
    url: `${OWW_BASE}/melspectrogram.onnx`,
    cacheName: 'oww-v0.5.1-melspectrogram.onnx',
    outName: 'melspectrogram.onnx',
    sha256: 'ba2b0e0f8b7b875369a2c89cb13360ff53bac436f2895cced9f479fa65eb176f',
  },
  {
    url: `${OWW_BASE}/embedding_model.onnx`,
    cacheName: 'oww-v0.5.1-embedding_model.onnx',
    outName: 'embedding_model.onnx',
    sha256: '70d164290c1d095d1d4ee149bc5e00543250a7316b59f31d056cff7bd3075c1f',
  },
];

const LOCAL_FILES = [
  {
    src: resolve(HERE, 'models/hey_dezk.onnx'),
    outName: 'hey_dezk.onnx',
    sha256: '83fbe03b257d838b7d27b099903b1b7af42f6b2932dc746faee4beba7d1e3b7a',
  },
];

function sha256File(path) {
  return createHash('sha256').update(readFileSync(path)).digest('hex');
}

function resolveCacheDir() {
  const candidates = [
    process.env.DEZK_WAKE_MODEL_CACHE,
    join(homedir(), '.cache', 'dezk-wake-models'),
    resolve(HERE, 'node_modules/.cache/agent-platform/wake-models'),
  ].filter(Boolean);
  for (const dir of candidates) {
    try {
      mkdirSync(dir, {recursive: true});
      return dir;
    } catch {
      /* try next */
    }
  }
  throw new Error('Could not create a cache directory for wake-word assets.');
}

/* A server error, a rate limit or a broken connection is tried again, after 2, 4 and 8 seconds. Another refusal is
 * final, and so is a wrong digest: the caller checks the bytes. */
async function download(url) {
  for (let wait = 2000; ; wait *= 2) {
    let failure;
    try {
      const response = await fetch(url, {redirect: 'follow'});
      if (response.ok) return Buffer.from(await response.arrayBuffer());
      failure = new Error(`Failed to fetch ${url}: HTTP ${response.status}`);
      await response.body?.cancel().catch(() => {});
      if (response.status < 500 && response.status !== 429) wait = Infinity;
    } catch (error) {
      failure = new Error(`Failed to fetch ${url}: ${error.message}`, {cause: error});
    }
    if (wait > 8000) throw failure;
    console.warn(`${failure.message}; trying again in ${wait / 1000} s`);
    await new Promise(done => setTimeout(done, wait));
  }
}

async function ensureFile(cacheDir, spec) {
  const dest = join(cacheDir, spec.cacheName);
  if (existsSync(dest) && sha256File(dest) === spec.sha256) return dest;
  const bytes = await download(spec.url);
  const actual = createHash('sha256').update(bytes).digest('hex');
  if (actual !== spec.sha256) {
    throw new Error(`SHA-256 mismatch for ${spec.url}: expected ${spec.sha256}, got ${actual}`);
  }
  const tmp = `${dest}.tmp.${process.pid}`;
  writeFileSync(tmp, bytes);
  renameSync(tmp, dest);
  return dest;
}

export async function stageWakeModels() {
  const cacheDir = resolveCacheDir();
  mkdirSync(OUT_DIR, {recursive: true});
  let tokenizerPath = '';
  for (const spec of REMOTE_FILES) {
    const cached = await ensureFile(cacheDir, spec);
    if (spec.outName) copyFileSync(cached, join(OUT_DIR, spec.outName));
    else tokenizerPath = cached;
  }
  for (const spec of LOCAL_FILES) {
    const actual = sha256File(spec.src);
    if (actual !== spec.sha256) {
      throw new Error(`SHA-256 mismatch for ${spec.src}: expected ${spec.sha256}, got ${actual}`);
    }
    copyFileSync(spec.src, join(OUT_DIR, spec.outName));
  }
  const tok = JSON.parse(readFileSync(tokenizerPath, 'utf8'));
  const rawVocab = tok?.model?.vocab;
  const vocab = Array.isArray(rawVocab)
    ? rawVocab.map(entry => String(entry[0]))
    : Object.entries(rawVocab || {}).sort((a, b) => Number(a[1]) - Number(b[1])).map(entry => entry[0]);
  if (vocab.length < 1000) throw new Error(`Unexpected Moonshine vocab size: ${vocab.length}`);
  writeFileSync(join(OUT_DIR, 'moonshine-vocab.json'), JSON.stringify(vocab));
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await stageWakeModels();
}
