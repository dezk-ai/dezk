import {defineConfig} from 'vite';
import {copyFileSync, mkdirSync, writeFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {stageWakeModels} from './stage-wake-models.mjs';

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
    mkdirSync(resolve(VAD_ENTRY, '..'), {recursive: true});
    writeFileSync(VAD_ENTRY, JSON.stringify({worker: entries.worker, worklet: entries.worklet, dir: 'vad/'}) + '\n');
  }}],
});
