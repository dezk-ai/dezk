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
function extensionFrontendDir() {
  try {
    const cfg = JSON.parse(readFileSync(join(FRONTEND, 'tsconfig.json'), 'utf8'));
    const target = cfg?.compilerOptions?.paths?.['@extensions/*']?.[0];
    if (typeof target === 'string') return resolve(FRONTEND, dirname(target));
  } catch {
    return null;
  }
  return null;
}

const EXT_DIR = extensionFrontendDir();
const EXT_NATIVE_DOWNLOADS = EXT_DIR ? resolve(EXT_DIR, '../web/static/tenancy/native-downloads.js') : null;
const VITE_ENTRY = resolve(FRONTEND, 'node_modules/vite/bin/vite.js');
const TSC_ENTRY = resolve(FRONTEND, 'node_modules/typescript/bin/tsc');
const TARGETS = JSON.parse(readFileSync(resolve(FRONTEND, 'build-targets.json'), 'utf8'));
const TARGET_BY_NAME = new Map(TARGETS.map(target => [target.name, target]));
const EXPECTED_TARGETS = ['mermaid', 'office', 'code', 'vad', 'main', 'security', 'page', 'desktop'];
if (TARGETS.length !== EXPECTED_TARGETS.length || EXPECTED_TARGETS.some(name => !TARGET_BY_NAME.has(name))) {
  throw new Error(`frontend/build-targets.json must list exactly: ${EXPECTED_TARGETS.join(', ')}`);
}

function viteArgs(name) {
  const target = TARGET_BY_NAME.get(name);
  const args = ['build'];
  if (target.config) args.push('--config', target.config);
  if (target.mode) args.push('--mode', target.mode);
  return args;
}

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
  'tinyasr-en.tzf.gz',
  'tinyasr-relaxed.wasm',
  'tinyasr.wasm',
];

const FORCE = process.env.DEZK_BUILD_NO_CACHE === '1' || process.argv.includes('--force');
const PRUNE_OLD = !process.env.CI && !process.env.GITLAB_CI && process.env.DEZK_KEEP_OLD_BUNDLES !== '1';

function walkFiles(dir, out = [], skipDirs = null) {
  if (!existsSync(dir)) return out;
  for (const entry of readdirSync(dir, {withFileTypes: true}).sort((a, b) => a.name.localeCompare(b.name))) {
    if (entry.name === 'node_modules' || entry.name === '.cache' || skipDirs?.has(entry.name)) continue;
    const full = join(dir, entry.name);
    if (entry.isDirectory()) walkFiles(full, out, skipDirs);
    else if (entry.isFile()) out.push(full);
  }
  return out;
}

const EXT_SKIP_DIRS = new Set(['tests']);
function collectExtInputs() {
  return EXT_DIR && existsSync(EXT_DIR) ? walkFiles(EXT_DIR, [], EXT_SKIP_DIRS) : [];
}

function topLevelConfigInputs() {
  const inputs = [];
  for (const entry of readdirSync(FRONTEND, {withFileTypes: true}).sort((a, b) => a.name.localeCompare(b.name))) {
    if (!entry.isFile()) continue;
    if (/\.(?:ts|tsx|mjs|cjs|js|json|html)$/.test(entry.name)) {
      inputs.push(join(FRONTEND, entry.name));
    }
  }
  return inputs;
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
  for (const tpl of ['chat_assets.html', 'security_assets.html', 'page_frame_assets.html']) {
    const path = join(TEMPLATES_DIR, tpl);
    if (!existsSync(path)) continue;
    for (const m of readFileSync(path, 'utf8').matchAll(/tenancy\/chat-assets\/([^'"\s/]+)/g)) {
      keep.add(m[1]);
    }
  }
  return keep;
}

// vite.config.ts and vite.security.config.ts both emit single-file IIFE bundles (formats: ['iife']),
// so no lazily loaded top-level chat-*.js or security-*.js chunks exist outside the templates.
function pruneStaleBundles() {
  if (!PRUNE_OLD || !existsSync(OUT_DIR)) return;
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
  const publicDir = join(FRONTEND, 'public');
  const extInputs = collectExtInputs();
  const envExtras = Object.keys(process.env)
    .filter(k => k.startsWith('VITE_') || k === 'DEZK_EDITION' || k === 'NODE_ENV')
    .sort()
    .map(k => `${k}=${process.env[k] ?? ''}`);
  const envFiles = readdirSync(FRONTEND, {withFileTypes: true})
    .filter(entry => entry.isFile() && entry.name.startsWith('.env'))
    .map(entry => entry.name)
    .sort()
    .map(name => join(FRONTEND, name));
  const downloadFeedback = resolve(ROOT, 'tenancy/static/tenancy/download-feedback.js');
  const sharedInputs = [...topLevelConfigInputs(), publicDir, downloadFeedback, ...envFiles];

  const workerBase = hashInputs([...sharedInputs, workersCfg, srcDir], envExtras);
  const mermaidStamp = hashInputs([join(srcDir, 'mermaid-entry.ts')], [workerBase]);
  const officeStamp = hashInputs([join(srcDir, 'office-worker.ts')], [workerBase]);
  const codeStamp = hashInputs([join(srcDir, 'code-worker.ts')], [workerBase]);
  const vadStamp = hashInputs([join(FRONTEND, 'stage-wake-models.mjs'), join(FRONTEND, 'models')], [workerBase]);
  const securityStamp = hashInputs([...sharedInputs, viteExt, join(FRONTEND, 'vite.security.config.ts'), srcDir, ...extInputs], envExtras);
  const pageStamp = hashInputs([...sharedInputs, join(FRONTEND, 'vite.page.config.ts'), srcDir], envExtras);
  const pageCompilerStamp = hashInputs([
    lockfile, join(FRONTEND, 'stage-page-compiler.mjs'),
    join(FRONTEND, 'page-compiler-notices.json'), join(srcDir, 'page-kit/page-kit.d.ts'),
  ], [process.platform, process.arch]);

  // Gate artifact writes on architecture and type checks so a failing check leaves prior outputs untouched.
  const gateResults = await Promise.allSettled([
    run(process.execPath, ['check-architecture.mjs'], 'check-architecture'),
    run(process.execPath, [
      TSC_ENTRY, '--noEmit', '--incremental', '--tsBuildInfoFile', join(CACHE_DIR, 'tsconfig.tsbuildinfo'),
    ], 'tsc'),
  ]);
  const gateFailed = gateResults.filter(r => r.status === 'rejected');
  if (gateFailed.length) {
    throw new Error(gateFailed.map(r => r.reason?.message || String(r.reason)).join('\n'));
  }

  const workersPromise = Promise.allSettled([
    runCached(stamps, 'worker:mermaid', mermaidStamp, () => workerOutputExists('mermaid-entry.json'),
      () => run(process.execPath, [VITE_ENTRY, ...viteArgs('mermaid')], 'mermaid')),
    runCached(stamps, 'worker:office', officeStamp, () => workerOutputExists('office-entry.json'),
      () => run(process.execPath, [VITE_ENTRY, ...viteArgs('office')], 'office')),
    runCached(stamps, 'worker:code', codeStamp, () => workerOutputExists('code-entry.json'),
      () => run(process.execPath, [VITE_ENTRY, ...viteArgs('code')], 'code')),
    runCached(stamps, 'worker:vad', vadStamp, () => workerOutputExists('vad-entry.json', true),
      () => run(process.execPath, [VITE_ENTRY, ...viteArgs('vad')], 'vad')),
  ]).then(results => {
    const failed = results.filter(r => r.status === 'rejected');
    if (failed.length) throw failed[0].reason;
  });

  // Serialize chat-assets/ writers (main -> security -> page -> desktop) so no two Vite builds share outDir concurrently.
  const bundlesPromise = workersPromise.then(async () => {
    const mainStamp = hashInputs([
      ...sharedInputs, viteExt, join(FRONTEND, 'vite.config.ts'), srcDir, ...extInputs,
      ...(EXT_NATIVE_DOWNLOADS ? [EXT_NATIVE_DOWNLOADS] : []),
      join(CACHE_DIR, 'mermaid-entry.json'),
      join(CACHE_DIR, 'office-entry.json'),
      join(CACHE_DIR, 'code-entry.json'),
      join(CACHE_DIR, 'vad-entry.json'),
    ], envExtras);
    await runCached(stamps, 'main', mainStamp, () => templateAssetsExist('chat_assets.html'),
      () => run(process.execPath, [VITE_ENTRY, ...viteArgs('main')], 'main'));
    await runCached(stamps, 'security', securityStamp, () => templateAssetsExist('security_assets.html'),
      () => run(process.execPath, [VITE_ENTRY, ...viteArgs('security')], 'security'));
    await runCached(stamps, 'page', pageStamp,
      () => templateAssetsExist('page_frame_assets.html'),
      () => run(process.execPath, [VITE_ENTRY, ...viteArgs('page')], 'page'));
    await runCached(stamps, 'desktop', pageStamp, () => templateAssetsExist('desktop_frame.html'),
      () => run(process.execPath, [VITE_ENTRY, ...viteArgs('desktop')], 'desktop'));
  });

  const pageCompilerPromise = runCached(stamps, 'page-compiler', pageCompilerStamp,
    () => process.platform !== 'linux' || existsSync(PAGE_COMPILER_MANIFEST),
    () => run(process.execPath, ['stage-page-compiler.mjs'], 'stage-page-compiler'));

  let failed;
  try {
    const results = await Promise.allSettled([bundlesPromise, pageCompilerPromise]);
    failed = results.filter(r => r.status === 'rejected');
  } finally {
    writeStamps(stamps);
  }
  if (failed.length) {
    throw new Error(failed.map(r => r.reason?.message || String(r.reason)).join('\n'));
  }
  pruneStaleBundles();
}

main().catch(err => {
  console.error(err.message || err);
  process.exit(1);
});
