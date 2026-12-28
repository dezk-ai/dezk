import {defineConfig, type Plugin} from 'vite';
import {realpathSync, writeFileSync} from 'node:fs';
import {resolve} from 'node:path';

/* The scripts of the opaque-origin frames, each one classic (IIFE) script. A module script of such a frame
 * loads with CORS and would need an Access-Control-Allow-Origin header; a classic script does not.
 *
 * `page` (ADR 0224) is the page frame: its bootstrap, React and page-kit. A generated include names the hashed
 * files with literal static tags, so a web release binds them like the chat's.
 * `desktop` is the computer screen: src/desktop/frame.js with noVNC. The committed desktop_frame.html names it. */
const ASSETS = resolve(import.meta.dirname, '../tenancy/static/tenancy/chat-assets');
const TEMPLATES = resolve(import.meta.dirname, '../tenancy/templates/tenancy');
/* The bundler names a module by its real path, also where node_modules is a link. */
const BROWSER = realpathSync(resolve(import.meta.dirname, 'node_modules/@novnc/novnc/core/util/browser.js'));
const CHECK = 'supportsWebCodecsH264Decode = await _checkWebCodecsH264DecodeSupport();';

const pageAssets: Plugin = {name: 'page-frame-assets', writeBundle(_, bundle) {
  const tag = (end: string) => `{% static 'tenancy/chat-assets/page/${Object.keys(bundle).find(name => name.endsWith(end))!}' %}`;
  writeFileSync(resolve(TEMPLATES, 'page_frame_assets.html'), '{% load static %}'
    + `<link rel="stylesheet" href="${tag('.css')}"><script src="${tag('.js')}" defer></script>\n`);
}};

/* noVNC waits for its H.264 check at the top level of one module, which a classic script cannot do. The bundle
 * exports the check instead, and the frame waits for it before it connects. */
const novncCheck: Plugin = {name: 'novnc-h264-check', enforce: 'pre',
  resolveId: id => id === '@novnc/novnc/core/util/browser.js' ? BROWSER : null,
  transform(code, id) {
    if (id !== BROWSER) return null;
    if (code.split(CHECK).length !== 2) throw new Error('noVNC changed its H.264 check; review vite.page.config.ts.');
    return code.replace(CHECK, 'export const h264Checked = _checkWebCodecsH264DecodeSupport()'
      + '.then(value => { supportsWebCodecsH264Decode = value; }, () => {});');
  }};

export default defineConfig(({mode}) => {
  const desktop = mode === 'desktop';
  return {
    define: {'process.env.NODE_ENV': JSON.stringify('production')},
    build: {
      outDir: resolve(ASSETS, desktop ? 'desktop' : 'page'), emptyOutDir: true, copyPublicDir: false, cssCodeSplit: false,
      rollupOptions: {
        input: resolve(import.meta.dirname, desktop ? 'src/desktop/frame.js' : 'src/page-kit/frame.ts'),
        output: {format: 'iife', entryFileNames: desktop ? 'frame.js' : 'frame-[hash].js', assetFileNames: '[name]-[hash][extname]'},
      },
    },
    plugins: [desktop ? novncCheck : pageAssets],
  };
});
