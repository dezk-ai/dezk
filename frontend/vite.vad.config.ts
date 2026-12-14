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

/* Voice barge-in Silero VAD worker, AudioWorklet processor, and local WASM/ONNX assets (ADR 0305).
 * Built as lazy ES modules under chat-assets/vad/ so normal chat loads pay zero bytes until
 * voice mode with talk-back interruption is active. Every asset is served from 'self' (no CDN). */
const VAD_ENTRY = resolve(import.meta.dirname, 'node_modules/.cache/agent-platform/vad-entry.json');
const OUT_DIR = resolve(import.meta.dirname, '../tenancy/static/tenancy/chat-assets');

export default defineConfig({
  base: './',
  define: {'process.env.NODE_ENV': JSON.stringify('production')},
  build: {
    outDir: OUT_DIR, emptyOutDir: false, copyPublicDir: false, modulePreload: false,
    rollupOptions: {
      input: {
        worker: resolve(import.meta.dirname, 'src/vad-worker.ts'),
        worklet: resolve(import.meta.dirname, 'src/vad-worklet.ts'),
      },
      preserveEntrySignatures: false,
      output: {
        format: 'es',
        entryFileNames: 'vad/[name]-[hash].js',
        chunkFileNames: 'vad/[name]-[hash].js',
        assetFileNames: 'vad/[name][extname]',
      },
    },
  },
  plugins: [{name: 'vad-assets', async writeBundle(_, bundle) {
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
    const modelHashDigest = createHash('sha256');
    for (const file of MODEL_FILES) {
      modelHashDigest.update(file);
      modelHashDigest.update('\0');
      modelHashDigest.update(readFileSync(resolve(vadDir, file)));
    }
    const modelHash = modelHashDigest.digest('hex').slice(0, 12);
    mkdirSync(resolve(VAD_ENTRY, '..'), {recursive: true});
    writeFileSync(VAD_ENTRY, JSON.stringify({worker: entries.worker, worklet: entries.worklet, dir: 'vad/', modelHash}) + '\n');
  }}],
});
