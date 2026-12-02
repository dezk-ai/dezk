import {defineConfig} from 'vite';
import {mkdirSync, writeFileSync} from 'node:fs';
import {resolve} from 'node:path';

/* The source-code highlighter worker as its own ES module (ADR 0145 amendment).
 * The chat bundle is one IIFE file, so it starts this worker by its URL only when a code
 * preview opens. The entry's hashed name goes to the chat build. */
const CODE_ENTRY = resolve(import.meta.dirname, 'node_modules/.cache/agent-platform/code-entry.json');

export default defineConfig({
  define: {'process.env.NODE_ENV': JSON.stringify('production')},
  build: {
    outDir: '../tenancy/static/tenancy/chat-assets', emptyOutDir: false, copyPublicDir: false, modulePreload: false,
    rollupOptions: {
      input: resolve(import.meta.dirname, 'src/code-worker.ts'),
      preserveEntrySignatures: false,
      output: {format: 'es', entryFileNames: 'code/worker-[hash].js', chunkFileNames: 'code/[name]-[hash].js'},
    },
  },
  plugins: [{name: 'code-entry', writeBundle(_, bundle) {
    const entry = Object.values(bundle).find(asset => asset.type === 'chunk' && asset.isEntry)!;
    mkdirSync(resolve(CODE_ENTRY, '..'), {recursive: true});
    writeFileSync(CODE_ENTRY, JSON.stringify({entry: entry.fileName}) + '\n');
  }}],
});
