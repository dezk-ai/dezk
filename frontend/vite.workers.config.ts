import {defineConfig} from 'vite';
import {createHash} from 'node:crypto';
import {copyFileSync, mkdirSync, readFileSync, renameSync, statSync, writeFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {stageWakeModels} from './stage-wake-models.mjs';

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

const CACHE_DIR = resolve(import.meta.dirname, 'node_modules/.cache/agent-platform');
const OUT_DIR = resolve(import.meta.dirname, '../tenancy/static/tenancy/chat-assets');

type WorkerSpec = {
  entryFileNames: string;
  chunkFileNames: string;
  preserveEntrySignatures: 'strict' | false;
  manifest: string;
  input: string | Record<string, string>;
};

const WORKERS: Record<string, WorkerSpec> = {
  mermaid: {
    entryFileNames: 'mermaid/entry-[hash].js',
    chunkFileNames: 'mermaid/[name]-[hash].js',
    preserveEntrySignatures: 'strict',
    manifest: 'mermaid-entry.json',
    input: resolve(import.meta.dirname, 'src/mermaid-entry.ts'),
  },
  office: {
    entryFileNames: 'office/worker-[hash].js',
    chunkFileNames: 'office/[name]-[hash].js',
    preserveEntrySignatures: false,
    manifest: 'office-entry.json',
    input: resolve(import.meta.dirname, 'src/office-worker.ts'),
  },
  code: {
    entryFileNames: 'code/worker-[hash].js',
    chunkFileNames: 'code/[name]-[hash].js',
    preserveEntrySignatures: false,
    manifest: 'code-entry.json',
    input: resolve(import.meta.dirname, 'src/code-worker.ts'),
  },
  vad: {
    entryFileNames: 'vad/[name]-[hash].js',
    chunkFileNames: 'vad/[name]-[hash].js',
    preserveEntrySignatures: false,
    manifest: 'vad-entry.json',
    input: {
      worker: resolve(import.meta.dirname, 'src/vad-worker.ts'),
      worklet: resolve(import.meta.dirname, 'src/vad-worklet.ts'),
    },
  },
};

export default defineConfig(({mode}) => {
  const spec = WORKERS[mode];
  if (!spec) {
    throw new Error(`Unknown worker build mode: ${mode}. Expected one of: ${Object.keys(WORKERS).join(', ')}.`);
  }
  const isVad = mode === 'vad';
  return {
    ...(isVad ? {base: './'} : {}),
    define: {'process.env.NODE_ENV': JSON.stringify('production')},
    build: {
      outDir: OUT_DIR,
      emptyOutDir: false,
      copyPublicDir: false,
      modulePreload: false,
      rollupOptions: {
        input: spec.input,
        preserveEntrySignatures: spec.preserveEntrySignatures,
        output: {
          format: 'es',
          entryFileNames: spec.entryFileNames,
          chunkFileNames: spec.chunkFileNames,
          ...(isVad ? {assetFileNames: 'vad/[name][extname]'} : {}),
        },
      },
    },
    plugins: [{
      name: `worker-${mode}-manifest`,
      async writeBundle(_, bundle) {
        mkdirSync(CACHE_DIR, {recursive: true});
        if (!isVad) {
          const entry = Object.values(bundle).find(asset => asset.type === 'chunk' && asset.isEntry)!;
          writeFileSync(resolve(CACHE_DIR, spec.manifest), JSON.stringify({entry: entry.fileName}) + '\n');
          return;
        }
        const entries: Record<string, string> = {};
        for (const asset of Object.values(bundle)) {
          if (asset.type === 'chunk' && asset.isEntry) entries[asset.name] = asset.fileName;
        }
        const vadDir = resolve(OUT_DIR, 'vad');
        mkdirSync(vadDir, {recursive: true});
        const ortDist = resolve(import.meta.dirname, 'node_modules/onnxruntime-web/dist');
        const vadDist = resolve(import.meta.dirname, 'node_modules/@ricky0123/vad-web/dist');
        const stampPath = resolve(CACHE_DIR, 'vad-runtime-staged.json');
        let runtimeStamp: Record<string, {srcSize: number; srcMtimeMs: number; outSize: number; outMtimeMs: number; hash: string}> = {};
        try {
          const parsed = JSON.parse(readFileSync(stampPath, 'utf8'));
          if (parsed && typeof parsed === 'object') runtimeStamp = parsed;
        } catch {
          runtimeStamp = {};
        }
        const runtimeFiles: [string, string][] = [
          [resolve(ortDist, 'ort-wasm-simd-threaded.mjs'), 'ort-wasm-simd-threaded.mjs'],
          [resolve(ortDist, 'ort-wasm-simd-threaded.wasm'), 'ort-wasm-simd-threaded.wasm'],
          [resolve(vadDist, 'silero_vad_v5.onnx'), 'silero_vad_v5.onnx'],
        ];
        const runtimeHashes: Record<string, string> = {};
        for (const [src, name] of runtimeFiles) {
          const dest = resolve(vadDir, name);
          const srcStat = statSync(src);
          let outStat: ReturnType<typeof statSync> | null = null;
          try { outStat = statSync(dest); } catch { outStat = null; }
          const prev = runtimeStamp[name];
          if (prev && outStat && prev.srcSize === srcStat.size && prev.srcMtimeMs === srcStat.mtimeMs
              && prev.outSize === outStat.size && prev.outMtimeMs === outStat.mtimeMs && prev.hash) {
            runtimeHashes[name] = prev.hash;
            continue;
          }
          copyFileSync(src, dest);
          const newOutStat = statSync(dest);
          const hash = createHash('sha256').update(readFileSync(dest)).digest('hex').slice(0, 16);
          runtimeStamp[name] = {
            srcSize: srcStat.size,
            srcMtimeMs: srcStat.mtimeMs,
            outSize: newOutStat.size,
            outMtimeMs: newOutStat.mtimeMs,
            hash,
          };
          runtimeHashes[name] = hash;
        }
        mkdirSync(CACHE_DIR, {recursive: true});
        const stampTmp = `${stampPath}.tmp.${process.pid}`;
        writeFileSync(stampTmp, JSON.stringify(runtimeStamp, null, 2) + '\n');
        renameSync(stampTmp, stampPath);
        const wakeHashes = await stageWakeModels();
        const combinedHashes: Record<string, string> = {...runtimeHashes, ...wakeHashes};
        const fileHashes: Record<string, string> = {};
        for (const file of MODEL_FILES) {
          fileHashes[file] = combinedHashes[file] ?? createHash('sha256').update(readFileSync(resolve(vadDir, file))).digest('hex').slice(0, 16);
        }
        writeFileSync(
          resolve(CACHE_DIR, spec.manifest),
          JSON.stringify({worker: entries.worker, worklet: entries.worklet, dir: 'vad/', fileHashes}) + '\n',
        );
      },
    }],
  };
});
