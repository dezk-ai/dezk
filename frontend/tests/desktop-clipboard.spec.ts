import {test, expect, Page} from '@playwright/test';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';

const root = resolve(import.meta.dirname, '../..');
const asset = (name: string) => readFileSync(resolve(root, 'tenancy/static/tenancy', name), 'utf8');
const bundle = readFileSync(resolve(root, 'tenancy/templates/tenancy/chat_assets.html'), 'utf8').match(/chat-assets\/([^']+)/)![1];

// Real controller, sandboxed frame, and pinned noVNC; a synthetic RFB peer.
// No account, guest, model, or private clipboard is used.
async function openDesktop(page: Page) {
  const messages: {text?: string; key?: number; down?: number}[] = [];
  let close = () => {};
  let selection = (_text: string, _encoding: 'latin1' | 'utf8' = 'latin1') => {};
  let notice = (_text: string) => {};
  const posted: {path: string; body: unknown}[] = [];
  await page.routeWebSocket('wss://clipboard.test/desktop/ws', socket => {
    let stage = 0;
    close = () => socket.close();
    notice = text => socket.send(text);
    selection = (text, encoding = 'latin1') => {
      const bytes = Buffer.from(text, encoding), frame = Buffer.alloc(8 + bytes.length);
      frame[0] = 3; frame.writeUInt32BE(bytes.length, 4); frame.set(bytes, 8); socket.send(frame);
    };
    socket.send(Buffer.from('RFB 003.008\n'));
    socket.onMessage(message => {
      const bytes = Buffer.from(message);
      if (stage++ === 0) { socket.send(Buffer.from([1, 1])); return; }
      if (stage === 2) { socket.send(Buffer.alloc(4)); return; }
      if (stage === 3) {
        const init = Buffer.alloc(24); init.writeUInt16BE(1024, 0); init.writeUInt16BE(768, 2);
        init.set([32,24,0,1,0,255,0,255,0,255,0,8,16], 4); socket.send(init); return;
      }
      for (let offset = 0; offset < bytes.length;) {
        const kind = bytes[offset]; let length = 0;
        if (kind === 0) length = 20;
        else if (kind === 2) length = 4 + bytes.readUInt16BE(offset + 2) * 4;
        else if (kind === 3) length = 10;
        else if (kind === 4) { length = 8; messages.push({key: bytes.readUInt32BE(offset + 4), down: bytes[offset + 1]}); }
        else if (kind === 5) length = 6;
        else if (kind === 6) { length = 8 + bytes.readUInt32BE(offset + 4); messages.push({text: bytes.subarray(offset + 8, offset + length).toString('utf8')}); }
        else throw new Error('Unexpected RFB input');
        offset += length;
      }
    });
  });
  await page.route('https://clipboard.test/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.startsWith('/desktop/vendor/')) return route.fulfill({contentType: 'text/javascript', body:
      readFileSync(resolve(root, '.artifacts/desktop-client/noVNC-1.7.0', path.slice('/desktop/vendor/'.length)))});
    if (path === '/desktop/frame/') return route.fulfill({contentType: 'text/html', body:
      '<link rel="stylesheet" href="/desktop.css"><div id="screen"></div><script type="module" src="/desktop.js"></script>'});
    if (path.endsWith('.js') || path.endsWith('.css')) return route.fulfill({contentType:
      path.endsWith('.js') ? 'text/javascript' : 'text/css', body: asset(path.slice(1))});
    if (path === '/desktop/authorize') return route.fulfill({json: {csrf: 'desktop-csrf'}});
    if (path === '/desktop/api/ticket') return route.fulfill({json: {expires_in: 600}});
    if (path === '/desktop/api/watch') return route.fulfill({json: {state: 'idle'}});
    if (path === '/desktop/api/take-control') {
      posted.push({path, body: route.request().postDataJSON()});
      return route.fulfill({json: {state: 'pending'}});
    }
    if (path.startsWith('/desktop/api/')) return route.fulfill({json: {state: 'attached', expires_in: 600}});
    return route.fulfill({contentType: 'text/html', body: `<!doctype html><link rel="stylesheet" href="/home.css">
      <div id="panel"><div id="screen" class="screen"><div id="placeholder"></div>
      <iframe id="desktop-frame" sandbox="allow-scripts" hidden></iframe></div>
      <div id="desktop-clipboard" class="desktop-actions" hidden><button id="copy" disabled>Copy from computer</button><button id="paste">Paste to computer</button><button id="terminal">Paste to terminal</button><span id="clipboard-status" class="desktop-clipboard-status" role="status" hidden></span></div>
      <div id="controls"></div></div>`});
  });
  await page.goto('https://clipboard.test/');
  await page.addScriptTag({content: asset('chat-assets/' + bundle)});
  await page.evaluate(() => {
    const byId = (id: string) => document.getElementById(id)!;
    (window as any).PlatformChatView.startDesktop({frame: byId('desktop-frame'), placeholder: byId('placeholder'),
      controlsRoot: byId('controls'), legacy: {}, clipboard: {controls: byId('desktop-clipboard'), copy: byId('copy'), paste: byId('paste'), terminal: byId('terminal'), status: byId('clipboard-status')},
      csrf: 'csrf', available: true, initialStatus: 'Ready', initialCaption: 'Computer', initialNote: '',
      expandScreen: (on: boolean) => byId('screen').classList.toggle('expanded', on)});
  });
  await page.getByRole('button', {name: 'Open desktop', exact: true}).click();
  // Setup, not the behavior under test: noVNC loads from disk and connects over the fake socket,
  // which takes more than the default 5 s on a busy runner (job 321011, 2026-11-03).
  await expect(page.locator('#desktop-status')).toHaveText('You have control', {timeout: 15_000});
  return {messages, close, selection, notice, posted, canvas: page.frameLocator('#desktop-frame').locator('canvas')};
}

for (const deviceText of ['Stale device clipboard', '']) {
  test(`native paste preserves the guest selection with a ${deviceText ? 'stale' : 'empty'} device clipboard`, async ({page, context}) => {
    await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin: 'https://clipboard.test'});
    await page.addInitScript(() => Object.defineProperty(navigator, 'platform', {get: () => 'MacIntel'}));
    const {messages, canvas, selection} = await openDesktop(page);
    await page.evaluate(text => navigator.clipboard.writeText(text), deviceText);
    selection('New guest selection');
    await expect(page.getByRole('button', {name: 'Copy from computer', exact: true})).toBeEnabled();
    for (const [key, symbol] of [['Control+v', 0x76], ['Meta+v', 0x76], ['Shift+Insert', 0xff63], ['Control+Shift+v', 0xff63], ['Meta+Shift+v', 0xff63]] as const) {
      messages.length = 0;
      await canvas.click();
      await page.keyboard.press(key);
      await expect.poll(() => messages.some(item => item.key === symbol && item.down === 1)).toBe(true);
      expect(messages.filter(item => item.text !== undefined)).toEqual([]);
    }
    await page.getByRole('button', {name: 'Copy from computer', exact: true}).click();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('New guest selection');
  });
}

for (const source of ['keyboard', 'button']) {
  test(`terminal paste selects the native terminal binding from the ${source}`, async ({page, context}) => {
    await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin: 'https://clipboard.test'});
    const {messages, canvas} = await openDesktop(page);
    await page.evaluate(() => navigator.clipboard.writeText('Synthetic terminal text'));
    if (source === 'keyboard') {
      await canvas.click();
      await page.keyboard.press('Control+Shift+v');
    } else await page.getByRole('button', {name: 'Paste to terminal', exact: true}).click();
    await expect.poll(() => messages.some(item => item.key === 0xff63 && item.down === 1)).toBe(true);
    expect(messages.filter(item => item.text !== undefined)).toEqual(source === 'button' ? [{text: 'Synthetic terminal text'}] : []);
    await expect.poll(() => messages.some(item => item.key === 0xff63 && item.down === 1)).toBe(true);
    const held = new Set<number>();
    for (const item of messages) {
      if (item.key === 0xff63 && item.down === 1) {
        expect(held.has(0xffe3)).toBe(false);
        expect(held.has(0xffe1)).toBe(true);
        break;
      }
      if (item.key !== undefined) { if (item.down) held.add(item.key); else held.delete(item.key); }
    }
    expect(messages.filter(item => item.key === 0x76 || item.key === 0x56)).toEqual([]);
    if (source === 'button') await expect(page.locator('#clipboard-status')).toHaveText('Pasted text into the terminal.');
  });
}

test('an unknown explicit paste mode cannot send text to the guest', async ({page, context}) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin: 'https://clipboard.test'});
  await page.addInitScript(() => {
    const send = MessagePort.prototype.postMessage;
    MessagePort.prototype.postMessage = function(value: any, ...args: any[]) {
      if (value?.type === 'paste') value = {...value, mode: 'unrecognized'};
      return (send as any).call(this, value, ...args);
    };
  });
  const {messages, canvas} = await openDesktop(page);
  await page.evaluate(() => navigator.clipboard.writeText('Must be rejected'));
  await page.getByRole('button', {name: 'Paste to computer', exact: true}).click();
  await canvas.click();
  await page.keyboard.press('a');
  await expect.poll(() => messages.some(item => item.key === 0x61)).toBe(true);
  expect(messages.filter(item => item.text !== undefined || item.key === 0x76)).toEqual([]);
});

test('obsolete native import messages do not replace the guest clipboard', async ({page, context}) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin: 'https://clipboard.test'});
  await page.addInitScript(() => window.addEventListener('message', event => {
    if (event.data?.type === 'desktop-channel') (window as any).testDesktopPort = event.ports[0];
  }));
  const {messages, canvas} = await openDesktop(page);
  await canvas.evaluate(() => (window as any).testDesktopPort.postMessage({type: 'paste-text', text: 'Obsolete device text'}));
  await page.evaluate(() => navigator.clipboard.writeText('Explicit device text'));
  await page.getByRole('button', {name: 'Paste to computer', exact: true}).click();
  await expect.poll(() => messages.some(item => item.text === 'Explicit device text')).toBe(true);
  expect(messages.filter(item => item.text !== undefined)).toEqual([{text: 'Explicit device text'}]);
});

test('guest paste remains usable when the browser clipboard API refuses access', async ({page, context}) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin: 'https://clipboard.test'});
  const {messages, canvas} = await openDesktop(page);
  await page.evaluate(async () => {
    await navigator.clipboard.writeText('Stale device text');
    Object.defineProperty(navigator.clipboard, 'readText', {value: async () => { throw new Error('Denied'); }});
  });
  await page.getByRole('button', {name: 'Paste to computer', exact: true}).click();
  await expect(page.locator('#desktop-note')).toContainText('Allow clipboard access');
  await expect(page.locator('#desktop-note')).toContainText('Paste keys use the computer clipboard');
  await expect(page.locator('#desktop-note')).toContainText('native selection in the terminal');
  await canvas.click();
  await page.keyboard.press('Control+v');
  await expect.poll(() => messages.some(item => item.key === 0x76 && item.down === 1)).toBe(true);
  expect(messages.filter(item => item.text !== undefined)).toEqual([]);
});

test('held Cmd and Shift keys are released before the guest terminal paste alias', async ({page}) => {
  await page.addInitScript(() => Object.defineProperty(navigator, 'platform', {get: () => 'MacIntel'}));
  const {messages, canvas} = await openDesktop(page);
  await canvas.click();
  await page.keyboard.down('Meta');
  await page.keyboard.down('Shift');
  await page.keyboard.press('v');
  await expect.poll(() => messages.some(item => item.key === 0xff63 && item.down === 1)).toBe(true);
  const paste = messages.findIndex(item => item.key === 0xff63 && item.down === 1);
  expect(messages.slice(0, paste)).toContainEqual({key: 0xffe9, down: 1});
  expect(messages.slice(0, paste)).toContainEqual({key: 0xffe9, down: 0});
  expect(messages.filter(item => item.text !== undefined)).toEqual([]);
  await page.keyboard.up('Shift');
  await page.keyboard.up('Meta');
});

test('copy from computer uses the received guest selection and clears on disconnect', async ({page, context}) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin: 'https://clipboard.test'});
  const {selection, close, notice, posted} = await openDesktop(page);
  selection('Synthetic guest café');
  const copy = page.getByRole('button', {name: 'Copy from computer', exact: true});
  await expect(copy).toBeEnabled();
  await copy.click();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('Synthetic guest café');
  // Wayvnc sends the selection as UTF-8 bytes. Before, "café" came out of the computer as "cafÃ©".
  selection('Guest café Привет 😀', 'utf8');
  await expect.poll(async () => { await copy.click(); return page.evaluate(() => navigator.clipboard.readText()); })
    .toBe('Guest café Привет 😀');
  // ADR 0110 (2026-11-14): an agent browser step holds this view's input; Take control stops that run.
  const run = '30000000-0000-4000-8000-000000000001', status = page.locator('#desktop-status');
  await page.evaluate(() => document.getElementById('screen')!.classList.remove('expanded'));
  notice(JSON.stringify({type: 'input-lock', held: true, run}));
  await expect(status).toHaveText('The agent is using the browser');
  await page.getByRole('button', {name: 'Take control', exact: true}).click();
  await expect.poll(() => posted).toEqual([{path: '/desktop/api/take-control', body: {run}}]);
  notice(JSON.stringify({type: 'input-lock', held: false}));
  await expect(status).toHaveText('You have control');
  await expect(page.getByRole('button', {name: 'Take control', exact: true})).toHaveCount(0);
  close();
  await expect(page.locator('#desktop-clipboard')).toBeHidden();
  await expect(page.locator('#copy')).toBeDisabled();
});

test('a clipboard read that finishes after disconnect cannot paste into the retired attachment', async ({page}) => {
  const {messages, close} = await openDesktop(page);
  await page.evaluate(() => Object.defineProperty(navigator.clipboard, 'readText', {value: () => new Promise<string>(resolve => {
    (window as any).clipboardPending = true; (window as any).finishClipboard = resolve;
  })}));
  await page.getByRole('button', {name: 'Paste to computer', exact: true}).click();
  await expect.poll(() => page.evaluate(() => (window as any).clipboardPending)).toBe(true);
  close();
  await expect(page.locator('#desktop-clipboard')).toBeHidden();
  await page.evaluate(() => (window as any).finishClipboard('Retired clipboard'));
  expect(messages.filter(item => item.text !== undefined || item.key === 0x76)).toEqual([]);
});

test('paste button rejects unsupported device text without breaking guest paste', async ({page, context}) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin: 'https://clipboard.test'});
  const {messages, canvas} = await openDesktop(page);
  // The computer takes text as UTF-8 bytes, so any letters paste. Before, "é" went in as one byte
  // that is not UTF-8, and a letter outside Latin-1 was refused.
  await page.evaluate(() => navigator.clipboard.writeText('Unicode 😀 café Привет'));
  await page.getByRole('button', {name: 'Paste to computer', exact: true}).click();
  await expect.poll(() => messages.filter(item => item.text !== undefined)).toEqual([{text: 'Unicode 😀 café Привет'}]);
  // The limit is 64 KiB of UTF-8 bytes: 40,000 two-byte letters are over it.
  for (const text of ['é'.repeat(40000), 'x'.repeat(65537)]) {
    messages.length = 0;
    await page.evaluate(text => navigator.clipboard.writeText(text), text);
    await page.getByRole('button', {name: 'Paste to computer', exact: true}).click();
    await expect(page.locator('#desktop-note')).toContainText('64 KiB of text');
    await expect(page.locator('#clipboard-status')).toBeVisible();
    await expect(page.locator('#clipboard-status')).toContainText('64 KiB of text');
    await canvas.click();
    await page.keyboard.press('Control+v');
    await expect(page.locator('#desktop-note')).toContainText('64 KiB of text');
    await expect.poll(() => messages.some(item => item.key === 0x76 && item.down === 1)).toBe(true);
    expect(messages.filter(item => item.text !== undefined)).toEqual([]);
  }
});

test('clipboard buttons remain clickable above the expanded desktop on wide and narrow screens', async ({page, context}) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin: 'https://clipboard.test'});
  const {messages} = await openDesktop(page);
  for (const width of [1280, 375]) {
    await page.setViewportSize({width, height: 720});
    const text = 'Paste at width ' + width;
    await page.evaluate(text => navigator.clipboard.writeText(text), text);
    await page.getByRole('button', {name: 'Paste to computer', exact: true}).click();
    await expect.poll(() => messages.some(item => item.text === text)).toBe(true);
    const bottom = await page.locator('#desktop-clipboard').evaluate(element => element.getBoundingClientRect().bottom);
    const top = await page.locator('#screen').evaluate(element => element.getBoundingClientRect().top);
    expect(bottom).toBeLessThanOrEqual(top);
    await expect(page.getByRole('button', {name: 'Paste to terminal', exact: true})).toBeInViewport();
  }
});
