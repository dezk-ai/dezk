import {test, expect, Page} from '@playwright/test';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';

const root = resolve(import.meta.dirname, '../..');

const MOCK_RFB = `
class RFB extends EventTarget {
  constructor(target, channel) {
    super();
    this.canvas = document.createElement('canvas');
    this.canvas.width = 1024;
    this.canvas.height = 768;
    this.canvas.style.width = '100%';
    this.canvas.style.height = '100%';
    this.canvas.style.display = 'block';
    target.appendChild(this.canvas);
    channel.onopen = () => this.dispatchEvent(new CustomEvent('connect'));
    channel.onmessage = ({data}) => {
      const cmd = new TextDecoder().decode(data);
      if (cmd !== 'paint') return;
      const ctx = this.canvas.getContext('2d');
      ctx.fillStyle = '#1b2b27';
      ctx.fillRect(0, 0, 1024, 768);
      ctx.fillStyle = '#f8faf9';
      ctx.fillRect(80, 80, 864, 608);
      ctx.fillStyle = '#2b8a6e';
      ctx.fillRect(140, 140, 260, 120);
    };
  }
  sendKey() {}
  focus() {}
  clipboardPasteFrom() {}
}
`;

const FRAME_CSP = "default-src 'none'; script-src 'self' https://pixel.test; style-src 'self' https://pixel.test; img-src data: blob:; connect-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'";

async function openDesktopFrame(page: Page) {
  await page.setViewportSize({width: 800, height: 600});
  await page.route('https://pixel.test/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/frame.js') {
      // The frame's source with the mock in place of its two noVNC imports.
      const source = readFileSync(resolve(root, 'frontend/src/desktop/frame.js'), 'utf8');
      return route.fulfill({contentType: 'text/javascript',
        body: `(() => {const h264Checked = null;${MOCK_RFB}${source.replace(/^import .*$/gm, '')}})();`});
    }
    if (path === '/desktop.css') {
      return route.fulfill({contentType: 'text/css', body: readFileSync(resolve(root, 'tenancy/static/tenancy/desktop.css'))});
    }
    if (path === '/frame') {
      return route.fulfill({
        contentType: 'text/html',
        headers: {'Content-Security-Policy': FRAME_CSP},
        body: `<!doctype html><link rel="stylesheet" href="/desktop.css"><div id="screen"></div><script src="/frame.js"></script>`,
      });
    }
    return route.fulfill({
      contentType: 'text/html',
      body: `<!doctype html><style>html,body,iframe{margin:0;width:100%;height:100%;border:0;display:block}</style>
        <iframe id="desktop" sandbox="allow-scripts" src="/frame"></iframe>
        <script>
          const frame = document.getElementById('desktop');
          let port;
          window.ready = false;
          window.addEventListener('message', event => {
            if (event.source !== frame.contentWindow || event.data?.type !== 'desktop-frame-ready') return;
            const channel = new MessageChannel();
            port = channel.port1;
            frame.contentWindow.postMessage({type: 'desktop-channel', view_only: false}, '*', [channel.port2]);
            port.onmessage = msg => {
              if (msg.data?.type === 'initialized') port.postMessage({type: 'open'});
              if (msg.data?.type === 'ready') window.ready = true;
            };
          });
          window.paint = () => {
            const bytes = new TextEncoder().encode('paint').buffer;
            port.postMessage({type: 'display', bytes}, [bytes]);
          };
        </script>`,
    });
  });
  await page.goto('https://pixel.test/');
  await expect.poll(() => page.evaluate(() => (window as any).ready)).toBe(true);
  return page.frameLocator('#desktop');
}

test('the desktop frame runs a one-shot pixelated reveal when live pixels arrive without adding a second canvas', async ({page}) => {
  const errors: string[] = [];
  page.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()); });
  page.on('pageerror', err => errors.push(err.message));

  const frame = await openDesktopFrame(page);
  await expect(frame.locator('canvas')).toHaveCount(1);
  await expect(frame.locator('.pixel-reveal')).toHaveCount(0);

  // Record overlay properties synchronously on insertion so slow CI runners cannot race cleanup.
  const screen = frame.locator('#screen');
  await screen.evaluate(el => {
    const win = window as any;
    win.__revealSeen = null;
    const obs = new MutationObserver(() => {
      const img = el.querySelector('.pixel-reveal') as HTMLImageElement | null;
      if (!img || win.__revealSeen) return;
      const style = getComputedStyle(img);
      win.__revealSeen = {
        overlayCount: el.querySelectorAll('.pixel-reveal').length,
        canvasCount: el.querySelectorAll('canvas').length,
        src: img.getAttribute('src') || '',
        pointerEvents: style.pointerEvents,
        imageRendering: style.imageRendering,
      };
      obs.disconnect();
    });
    obs.observe(el, {childList: true});
  });

  await page.evaluate(() => (window as any).paint());

  const seen = await screen.evaluate(async () => {
    const win = window as any;
    const deadline = Date.now() + 2000;
    while (!win.__revealSeen && Date.now() < deadline) await new Promise(r => setTimeout(r, 15));
    return win.__revealSeen;
  });
  expect(seen).not.toBeNull();
  expect(seen.overlayCount).toBe(1);
  expect(seen.canvasCount).toBe(1);
  expect(seen.src).toMatch(/^data:image\/png;base64,/);
  expect(seen.pointerEvents).toBe('none');
  expect(seen.imageRendering).toBe('pixelated');

  const overlay = frame.locator('.pixel-reveal');
  await expect(overlay).toHaveCount(0, {timeout: 2000});

  // Subsequent display updates do not replay the reveal.
  await page.evaluate(() => (window as any).paint());
  await page.waitForTimeout(100);
  await expect(overlay).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('the desktop frame skips pixelation reveal when prefers-reduced-motion is reduce', async ({page}) => {
  await page.emulateMedia({reducedMotion: 'reduce'});
  const frame = await openDesktopFrame(page);
  await page.evaluate(() => (window as any).paint());
  await page.waitForTimeout(150);
  await expect(frame.locator('.pixel-reveal')).toHaveCount(0);
  await expect(frame.locator('canvas')).toHaveCount(1);
});
