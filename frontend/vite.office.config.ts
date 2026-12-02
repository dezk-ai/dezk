import {defineConfig} from 'vite';
import {mkdirSync, writeFileSync} from 'node:fs';
import {resolve} from 'node:path';

/* The Word and Excel parser worker as its own ES module and chunks (ADR 0145 amendment).
 * The chat bundle is one IIFE file, so it starts this worker by its URL only when a .docx or .xlsx
 * preview opens. The entry's hashed name goes to the chat build. */
const OFFICE_ENTRY = resolve(import.meta.dirname, 'node_modules/.cache/agent-platform/office-entry.json');

export default defineConfig({
  define: {'process.env.NODE_ENV': JSON.stringify('production')},
  build: {
    outDir: '../tenancy/static/tenancy/chat-assets', emptyOutDir: false, copyPublicDir: false, modulePreload: false,
    rollupOptions: {
      input: resolve(import.meta.dirname, 'src/office-worker.ts'),
      preserveEntrySignatures: false,
      output: {format: 'es', entryFileNames: 'office/worker-[hash].js', chunkFileNames: 'office/[name]-[hash].js'},
    },
  },
  plugins: [{name: 'office-entry', writeBundle(_, bundle) {
    const entry = Object.values(bundle).find(asset => asset.type === 'chunk' && asset.isEntry)!;
    mkdirSync(resolve(OFFICE_ENTRY, '..'), {recursive: true});
    writeFileSync(OFFICE_ENTRY, JSON.stringify({entry: entry.fileName}) + '\n');
  }}],
});
