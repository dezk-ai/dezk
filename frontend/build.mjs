/* Parallel, content-hash-cached frontend build runner.
 * Runs independent checks, incremental typechecking, worker bundles, security/page
 * bundles, and page-compiler staging in parallel, skipping targets whose inputs
 * and outputs are unchanged. Set DEZK_BUILD_NO_CACHE=1 (or pass --force) to
 * rebuild every target, or DEZK_KEEP_OLD_BUNDLES=1 to skip pruning stale local
 * chat-*.js / security-*.js bundles. */
import {spawn} from 'node:child_process';
import {createHash} from 'node:crypto';
import {existsSync, mkdirSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync} from 'node:fs';
import {dirname, join, relative, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';

const FRONTEND = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(FRONTEND, '..');
const CACHE_DIR = resolve(FRONTEND, 'node_modules/.cache/agent-platform');
const STAMPS_PATH = resolve(CACHE_DIR, 'build-stamps.json');
const OUT_DIR = resolve(ROOT, 'tenancy/static/tenancy/chat-assets');
const TEMPLATES_DIR = resolve(ROOT, 'tenancy/templates/tenancy');
const PAGE_COMPILER_MANIFEST = resolve(ROOT, '.artifacts/page-compiler/manifest.json');
const EXT_DIR = resolve(ROOT, 'dezk_enterprise/frontend');
const VITE_BIN = resolve(FRONTEND, 'node_modules/.bin/vite');
const TSC_BIN = resolve(FRONTEND, 'node_modules/.bin/tsc');

const MODEL_FILES = [
  'embedding_model.onnx',
  'hey_dezk.onnx',
  'melspectrogram.onnx',
  'moonshine-tiny-decoder-int8.onnx',
  'moonshine-tiny-encoder-int8.onnx',
  'moonshine-vocab.json',
  'ort-wasm-simd-threaded.mjs',
  'ort-wasm-simd-threaded.wasm',
  'silero_vad_v5.onnx',
];

const FORCE = process.env.DEZK_BUILD_NO_CACHE === '1' || process.argv.includes('--force');
const KEEP_OLD = process.env.DEZK_KEEP_OLD_BUNDLES === '1';

function walkFiles(dir, out = []) {
  if (!existsSync(dir)) return out;
  for (const entry of readdirSync(dir, {withFileTypes: true}).sort((a, b) => a.name.localeCompare(b.name))) {
    if (entry.name === 'node_modules' || entry.name === 'tests' || entry.name === '.cache') continue;
    const full = join(dir, entry.name);
    if (entry.isDirectory()) walkFiles(full, out);
    else if (entry.isFile()) out.push(full);
  }
  return out;
}

function hashInputs(paths, extras = []) {
  const hash = createHash('sha256');
  const seen = new Set();
  for (const raw of paths) {
    if (!existsSync(raw)) {
      hash.update(`MISSING:${relative(ROOT, raw)}\n`);
      continue;
    }
    const list = statSync(raw).isDirectory() ? walkFiles(raw) : [raw];
    for (const file of list) {
      if (seen.has(file)) continue;
      seen.add(file);
      hash.update(`FILE:${relative(ROOT, file)}\0`);
      hash.update(readFileSync(file));
      hash.update('\n');
    }
  }
  for (const item of extras) hash.update(`EXTRA:${item}\n`);
  return hash.digest('hex');
}

function run(cmd, args, label) {
  return new Promise((done, fail) => {
    const child = spawn(cmd, args, {cwd: FRONTEND, stdio: ['ignore', 'pipe', 'pipe']});
    let output = '';
    child.stdout.on('data', chunk => { output += chunk; });
    child.stderr.on('data', chunk => { output += chunk; });
    child.on('error', fail);
    child.on('close', code => {
      if (output.trim()) {
        process.stdout.write(`[${label}]\n${output.endsWith('\n') ? output : output + '\n'}`);
      }
      if (code === 0) done();
      else fail(new Error(`${label} failed with exit code ${code}`));
    });
  });
}

function readStamps() {
  if (FORCE || !existsSync(STAMPS_PATH)) return {};
  try { return JSON.parse(readFileSync(STAMPS_PATH, 'utf8')); }
  catch { return {}; }
}

function writeStamps(stamps) {
  mkdirSync(CACHE_DIR, {recursive: true});
  writeFileSync(STAMPS_PATH, JSON.stringify(stamps, null, 2) + '\n');
}

function templateAssetsExist(templateName) {
  const path = join(TEMPLATES_DIR, templateName);
  if (!existsSync(path)) return false;
  const html = readFileSync(path, 'utf8');
  const matches = [...html.matchAll(/tenancy\/chat-assets\/([^'"\s]+)/g)];
  if (!matches.length) return false;
  return matches.every(m => existsSync(join(OUT_DIR, m[1])));
}

function workerOutputExists(manifestName, checkModels = false) {
  const path = join(CACHE_DIR, manifestName);
  if (!existsSync(path)) return false;
  try {
    const data = JSON.parse(readFileSync(path, 'utf8'));
    if (checkModels) {
      if (!data.worker || !existsSync(join(OUT_DIR, data.worker))) return false;
      if (!data.worklet || !existsSync(join(OUT_DIR, data.worklet))) return false;
      return MODEL_FILES.every(file => existsSync(join(OUT_DIR, 'vad', file)));
    }
    return Boolean(data.entry && existsSync(join(OUT_DIR, data.entry)));
  } catch {
    return false;
  }
}

function referencedTopBundles() {
  const keep = new Set();
  for (const tpl of ['chat_assets.html', 'security_assets.html']) {
    const path = join(TEMPLATES_DIR, tpl);
    if (!existsSync(path)) continue;
    for (const m of readFileSync(path, 'utf8').matchAll(/tenancy\/chat-assets\/([^'"\s/]+)/g)) {
      keep.add(m[1]);
    }
  }
  return keep;
}

function pruneStaleBundles() {
  if (KEEP_OLD || !existsSync(OUT_DIR)) return;
  const keep = referencedTopBundles();
  if (!keep.size) return;
  for (const entry of readdirSync(OUT_DIR, {withFileTypes: true})) {
    if (!entry.isFile()) continue;
    if (/^(?:chat|security)-.+\.js$/.test(entry.name) && !keep.has(entry.name)) {
      rmSync(join(OUT_DIR, entry.name), {force: true});
    }
  }
}

async function runCached(stamps, key, stamp, isValid, fn) {
  if (!FORCE && stamps[key] === stamp && isValid()) return;
  await fn();
  stamps[key] = stamp;
}

async function main() {
  const stamps = readStamps();
  const lockfile = join(FRONTEND, 'package-lock.json');
  const viteExt = join(FRONTEND, 'vite.extensions.ts');
  const workersCfg = join(FRONTEND, 'vite.workers.config.ts');
  const srcDir = join(FRONTEND, 'src');

  const mermaidStamp = hashInputs([lockfile, workersCfg, join(srcDir, 'mermaid-entry.ts'), join(srcDir, 'mermaid-render.ts')]);
  const officeStamp = hashInputs([lockfile, workersCfg, join(srcDir, 'office-worker.ts'), join(srcDir, 'office-parse.ts')]);
  const codeStamp = hashInputs([lockfile, workersCfg, join(srcDir, 'code-worker.ts'), join(srcDir, 'code-highlight.ts')]);
  const vadStamp = hashInputs([
    lockfile, workersCfg, join(FRONTEND, 'stage-wake-models.mjs'), join(FRONTEND, 'models'),
    join(srcDir, 'vad-worker.ts'), join(srcDir, 'vad-worklet.ts'),
  ]);
  const securityStamp = hashInputs([lockfile, viteExt, join(FRONTEND, 'vite.security.config.ts'), srcDir, EXT_DIR]);
  const pageStamp = hashInputs([lockfile, join(FRONTEND, 'vite.page.config.ts'), join(srcDir, 'page-kit')]);
  const pageCompilerStamp = hashInputs([
    lockfile, join(FRONTEND, 'stage-page-compiler.mjs'),
    join(FRONTEND, 'page-compiler-notices.json'), join(srcDir, 'page-kit/page-kit.d.ts'),
  ], [process.platform, process.arch]);

  const workersPromise = Promise.all([
    runCached(stamps, 'worker:mermaid', mermaidStamp, () => workerOutputExists('mermaid-entry.json'),
      () => run(VITE_BIN, ['build', '--config', 'vite.workers.config.ts', '--mode', 'mermaid'], 'mermaid')),
    runCached(stamps, 'worker:office', officeStamp, () => workerOutputExists('office-entry.json'),
      () => run(VITE_BIN, ['build', '--config', 'vite.workers.config.ts', '--mode', 'office'], 'office')),
    runCached(stamps, 'worker:code', codeStamp, () => workerOutputExists('code-entry.json'),
      () => run(VITE_BIN, ['build', '--config', 'vite.workers.config.ts', '--mode', 'code'], 'code')),
    runCached(stamps, 'worker:vad', vadStamp, () => workerOutputExists('vad-entry.json', true),
      () => run(VITE_BIN, ['build', '--config', 'vite.workers.config.ts', '--mode', 'vad'], 'vad')),
  ]);

  const mainPromise = workersPromise.then(() => {
    const mainStamp = hashInputs([
      lockfile, viteExt, join(FRONTEND, 'vite.config.ts'), srcDir, EXT_DIR,
      join(CACHE_DIR, 'mermaid-entry.json'),
      join(CACHE_DIR, 'office-entry.json'),
      join(CACHE_DIR, 'code-entry.json'),
      join(CACHE_DIR, 'vad-entry.json'),
    ]);
    return runCached(stamps, 'main', mainStamp, () => templateAssetsExist('chat_assets.html'),
      () => run(VITE_BIN, ['build'], 'main'));
  });

  const archPromise = run(process.execPath, ['check-architecture.mjs'], 'check-architecture');
  const tscPromise = run(TSC_BIN, [
    '--noEmit', '--incremental', '--tsBuildInfoFile', join(CACHE_DIR, 'tsconfig.tsbuildinfo'),
  ], 'tsc');
  const securityPromise = runCached(stamps, 'security', securityStamp, () => templateAssetsExist('security_assets.html'),
    () => run(VITE_BIN, ['build', '--config', 'vite.security.config.ts'], 'security'));
  const pagePromise = runCached(stamps, 'page', pageStamp,
    () => templateAssetsExist('page_runtime.html') && templateAssetsExist('page_frame_assets.html'),
    () => run(VITE_BIN, ['build', '--config', 'vite.page.config.ts'], 'page'));
  const pageCompilerPromise = runCached(stamps, 'page-compiler', pageCompilerStamp,
    () => process.platform !== 'linux' || existsSync(PAGE_COMPILER_MANIFEST),
    () => run(process.execPath, ['stage-page-compiler.mjs'], 'stage-page-compiler'));

  await Promise.all([archPromise, tscPromise, mainPromise, securityPromise, pagePromise, pageCompilerPromise]);
  writeStamps(stamps);
  pruneStaleBundles();
}

main().catch(err => {
  console.error(err.message || err);
  process.exit(1);
});
