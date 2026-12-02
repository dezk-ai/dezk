import {defineConfig} from 'vite';
import {mkdirSync, writeFileSync} from 'node:fs';
import {resolve} from 'node:path';

/* The Mermaid renderer as its own ES module and chunks (owner, 2026-10-20; ADR 0145 amendment).
 * The chat bundle is one IIFE file and cannot split, so it imports this entry by its URL only
 * when a Markdown preview has a diagram. The entry's hashed name goes to the chat build. */
const MERMAID_ENTRY = resolve(import.meta.dirname, 'node_modules/.cache/agent-platform/mermaid-entry.json');

export default defineConfig({
  define: {'process.env.NODE_ENV': JSON.stringify('production')},
  build: {
    outDir: '../tenancy/static/tenancy/chat-assets', emptyOutDir: false, copyPublicDir: false,
    // No preload hints: a chunk loads only when Mermaid imports it, so a flowchart does not fetch every layout.
    modulePreload: false,
    rollupOptions: {
      input: resolve(import.meta.dirname, 'src/mermaid-entry.ts'),
      preserveEntrySignatures: 'strict',
      output: {format: 'es', entryFileNames: 'mermaid/entry-[hash].js', chunkFileNames: 'mermaid/[name]-[hash].js'},
    },
  },
  plugins: [{name: 'mermaid-entry', writeBundle(_, bundle) {
    const entry = Object.values(bundle).find(asset => asset.type === 'chunk' && asset.isEntry)!;
    mkdirSync(resolve(MERMAID_ENTRY, '..'), {recursive: true});
    writeFileSync(MERMAID_ENTRY, JSON.stringify({entry: entry.fileName}) + '\n');
  }}],
});
