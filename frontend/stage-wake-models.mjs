/* Stage pinned Apache-2.0 TinyASR English v11 WASM + openWakeWord v0.5.1 backbone +
 * Hey Dezk classifier ONNX assets for local browser dictation and wake-word spotting (ADR 0305 / ADR 0312).
 * Downloads each remote file once into a local cache directory, verifies its exact SHA-256 digest
 * (fail-closed), and copies all assets into tenancy/static/tenancy/chat-assets/vad/. */
import {createHash} from 'node:crypto';
import {copyFileSync, existsSync, mkdirSync, readFileSync, renameSync, statSync, writeFileSync} from 'node:fs';
import {homedir} from 'node:os';
import {dirname, join, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const OUT_DIR = resolve(HERE, '../tenancy/static/tenancy/chat-assets/vad');
const STAMP_PATH = resolve(HERE, 'node_modules/.cache/agent-platform/wake-models-staged.json');
const OWW_BASE = 'https://github.com/dscripka/openWakeWord/releases/download/v0.5.1';
const TINYASR_REV = '8fe38ebb62eb4a3e20956a19eebe41331d333bcf';
const TINYASR_BASE = `https://raw.githubusercontent.com/dkaraush/tinyasr/${TINYASR_REV}`;

const REMOTE_FILES = [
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
  {
    url: `${TINYASR_BASE}/web/tinyasr.wasm`,
    cacheName: `tinyasr-${TINYASR_REV.slice(0, 12)}-tinyasr.wasm`,
    outName: 'tinyasr.wasm',
    sha256: 'db364aff66b3dfee701b678f1e87f44bdf838897ad719aa4cbd183fc2509cbeb',
  },
  {
    url: `${TINYASR_BASE}/web/tinyasr-relaxed.wasm`,
    cacheName: `tinyasr-${TINYASR_REV.slice(0, 12)}-tinyasr-relaxed.wasm`,
    outName: 'tinyasr-relaxed.wasm',
    sha256: 'e153915b0398af07b7c86c4335186bb874a1e2923022d00ced53fc6175411074',
  },
  {
    url: `${TINYASR_BASE}/models/en.tzf.gz`,
    cacheName: `tinyasr-${TINYASR_REV.slice(0, 12)}-en.tzf.gz`,
    outName: 'tinyasr-en.tzf.gz',
    sha256: '90099a89382206519d84202a902d818cac6779187932e2b1f4571c48ba314574',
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

function statKey(path) {
  try {
    const st = statSync(path);
    return {size: st.size, mtimeMs: st.mtimeMs};
  } catch {
    return null;
  }
}

function statMatches(a, b) {
  return a !== null && b !== null && a.size === b.size && a.mtimeMs === b.mtimeMs;
}

function loadStamp() {
  try {
    const parsed = JSON.parse(readFileSync(STAMP_PATH, 'utf8'));
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

function saveStamp(stamp) {
  mkdirSync(dirname(STAMP_PATH), {recursive: true});
  const tmp = `${STAMP_PATH}.tmp.${process.pid}`;
  writeFileSync(tmp, JSON.stringify(stamp, null, 2) + '\n');
  renameSync(tmp, STAMP_PATH);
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

async function ensureFile(cacheDir, spec, stamp) {
  const dest = join(cacheDir, spec.cacheName);
  const cacheEntry = stamp.cache?.[spec.cacheName];
  const destStat = statKey(dest);
  if (destStat && cacheEntry && cacheEntry.sha256 === spec.sha256 && statMatches(cacheEntry, destStat)) {
    return dest;
  }
  if (destStat && sha256File(dest) === spec.sha256) {
    stamp.cache = {...stamp.cache, [spec.cacheName]: {...destStat, sha256: spec.sha256}};
    return dest;
  }
  const bytes = await download(spec.url);
  const actual = createHash('sha256').update(bytes).digest('hex');
  if (actual !== spec.sha256) {
    throw new Error(`SHA-256 mismatch for ${spec.url}: expected ${spec.sha256}, got ${actual}`);
  }
  const tmp = `${dest}.tmp.${process.pid}`;
  writeFileSync(tmp, bytes);
  renameSync(tmp, dest);
  const updatedStat = statKey(dest);
  if (updatedStat) stamp.cache = {...stamp.cache, [spec.cacheName]: {...updatedStat, sha256: actual}};
  return dest;
}

export async function stageWakeModels() {
  const cacheDir = resolveCacheDir();
  mkdirSync(OUT_DIR, {recursive: true});
  const stamp = loadStamp();
  const staged = {...stamp.staged};
  const fileHashes = {};
  for (const spec of REMOTE_FILES) {
    const cached = await ensureFile(cacheDir, spec, stamp);
    if (spec.outName) {
      const outPath = join(OUT_DIR, spec.outName);
      const outStat = statKey(outPath);
      if (!outStat || !staged[spec.outName] || staged[spec.outName].sha256 !== spec.sha256 || !statMatches(staged[spec.outName], outStat)) {
        copyFileSync(cached, outPath);
        const newStat = statKey(outPath);
        if (newStat) staged[spec.outName] = {...newStat, sha256: spec.sha256};
      }
      fileHashes[spec.outName] = spec.sha256.slice(0, 16);
    }
  }
  for (const spec of LOCAL_FILES) {
    const outPath = join(OUT_DIR, spec.outName);
    const srcStat = statKey(spec.src);
    const outStat = statKey(outPath);
    const prev = staged[spec.outName];
    if (srcStat && outStat && prev && prev.sha256 === spec.sha256 && statMatches(prev, outStat)
        && statMatches(prev.src, srcStat)) {
      fileHashes[spec.outName] = spec.sha256.slice(0, 16);
      continue;
    }
    const actual = sha256File(spec.src);
    if (actual !== spec.sha256) {
      throw new Error(`SHA-256 mismatch for ${spec.src}: expected ${spec.sha256}, got ${actual}`);
    }
    copyFileSync(spec.src, outPath);
    const newStat = statKey(outPath);
    if (newStat && srcStat) staged[spec.outName] = {...newStat, src: srcStat, sha256: actual};
    fileHashes[spec.outName] = actual.slice(0, 16);
  }
  stamp.staged = staged;
  saveStamp(stamp);
  return fileHashes;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await stageWakeModels();
}
