import {defineConfig} from 'vite';
import {writeFileSync} from 'node:fs';
import {resolve} from 'node:path';

/* ADR 0224: the page runtime as ES modules for the opaque-origin page frame. The entries
 * `react`, `react/jsx-runtime` and `page-kit` are what a compiled page imports; they share
 * one React. Two generated includes name the hashed files with literal static tags, so a
 * web release binds them like the chat's: page_runtime.html is the frame's import map, which
 * the view hashes for its policy, and page_frame_assets.html is the style and the bootstrap. */
const OUT = resolve(import.meta.dirname, '../tenancy/static/tenancy/chat-assets/page');
const TEMPLATES = resolve(import.meta.dirname, '../tenancy/templates/tenancy');
const STATIC = 'tenancy/chat-assets/page/';
const ENTRIES = {'react': 'src/page-kit/react.ts', 'jsx-runtime': 'src/page-kit/jsx-runtime.ts',
  'page-kit': 'src/page-kit/index.tsx', 'frame': 'src/page-kit/frame.ts'};

export default defineConfig({
  define: {'process.env.NODE_ENV': JSON.stringify('production')},
  build: {
    outDir: OUT, emptyOutDir: true, copyPublicDir: false, modulePreload: false, cssCodeSplit: false,
    rollupOptions: {
      input: Object.fromEntries(Object.entries(ENTRIES).map(([name, path]) => [name, resolve(import.meta.dirname, path)])),
      preserveEntrySignatures: 'strict',
      output: {format: 'es', entryFileNames: '[name]-[hash].js', chunkFileNames: '[name]-[hash].js', assetFileNames: '[name]-[hash][extname]'},
    },
  },
  plugins: [{name: 'page-runtime', writeBundle(_, bundle) {
    const tag = (file: string) => `{% static '${STATIC}${file}' %}`;
    const entry = (name: string) => tag(Object.values(bundle).find(item => item.type === 'chunk' && item.isEntry && item.name === name)!.fileName);
    const style = tag(Object.values(bundle).find(item => item.type === 'asset' && item.fileName.endsWith('.css'))!.fileName);
    writeFileSync(resolve(TEMPLATES, 'page_runtime.html'), '{% load static %}'
      + `{"imports":{"react":"${entry('react')}","react/jsx-runtime":"${entry('jsx-runtime')}","page-kit":"${entry('page-kit')}"}}`);
    writeFileSync(resolve(TEMPLATES, 'page_frame_assets.html'), '{% load static %}'
      + `<link rel="stylesheet" href="${style}"><script type="module" src="${entry('frame')}"></script>\n`);
  }}],
});
