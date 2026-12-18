import {defineConfig} from 'vite';
import {createHash} from 'node:crypto';
import {copyFileSync, mkdirSync, readFileSync, writeFileSync} from 'node:fs';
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
        copyFileSync(resolve(ortDist, 'ort-wasm-simd-threaded.mjs'), resolve(vadDir, 'ort-wasm-simd-threaded.mjs'));
        copyFileSync(resolve(ortDist, 'ort-wasm-simd-threaded.wasm'), resolve(vadDir, 'ort-wasm-simd-threaded.wasm'));
        copyFileSync(resolve(vadDist, 'silero_vad_v5.onnx'), resolve(vadDir, 'silero_vad_v5.onnx'));
        await stageWakeModels();
        const fileHashes: Record<string, string> = {};
        for (const file of MODEL_FILES) {
          fileHashes[file] = createHash('sha256').update(readFileSync(resolve(vadDir, file))).digest('hex').slice(0, 16);
        }
        writeFileSync(
          resolve(CACHE_DIR, spec.manifest),
          JSON.stringify({worker: entries.worker, worklet: entries.worklet, dir: 'vad/', fileHashes}) + '\n',
        );
      },
    }],
  };
});
