import {test, expect} from '@playwright/test';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
const root = resolve(import.meta.dirname, '../..');
const include = readFileSync(resolve(root, 'tenancy/templates/tenancy/chat_assets.html'), 'utf8');
const bundle = readFileSync(resolve(root, 'tenancy/static/tenancy/chat-assets', include.match(/chat-assets\/([^']+)/)![1]), 'utf8');

// ADR 0098: member input reports activity at most every five minutes, from the
// page or its same-origin desktop frame; a page left alone never reports.
test('activity reports follow member input, not time', async ({page}) => {
  const reports: string[] = [];
  let answer!: () => void;
  const slow = new Promise<void>(resolve => { answer = resolve; });
  await page.clock.install();
  await page.route('https://chat.test/api/session/activity', async route => {
    reports.push(route.request().headers()['x-csrftoken']);
    if (reports.length === 2) await slow;
    return route.fulfill({contentType: 'application/json', body: '{"idle_limit":3600}'});
  });
  await page.route('https://chat.test/', route => route.fulfill({contentType: 'text/html', body: `<!doctype html>
    <html><head><meta name="platform-activity" content="csrf-activity" data-idle-seconds=""></head><body><input id="text">
    <iframe id="frame" srcdoc="<body><div id='screen' style='width:200px;height:100px'>desktop</div></body>"></iframe></body></html>`}));
  await page.goto('https://chat.test/');
  await page.addScriptTag({content: bundle});
  await page.locator('#text').press('a');
  expect(reports).toEqual([]);
  await page.clock.fastForward('10:00');
  expect(reports).toEqual([]);
  await page.locator('#text').press('b');
  await expect.poll(() => reports.length).toBe(1);
  await page.locator('#text').press('c');
  expect(reports).toEqual(['csrf-activity']);
  await page.clock.fastForward('05:01');
  await page.frameLocator('#frame').locator('#screen').click();
  await expect.poll(() => reports.length).toBe(2);
  await page.clock.fastForward('05:01');
  // The interval starts when a report is sent, so a slow answer does not delay the next report.
  answer();
  await expect.poll(async () => {
    await page.frameLocator('#frame').locator('#screen').click();
    return reports.length;
  }).toBe(3);
});

test('a shortened idle limit shortens the report interval', async ({page}) => {
  let reports = 0;
  await page.clock.install();
  await page.route('https://chat.test/api/session/activity', route => { reports++; return route.fulfill({contentType: 'application/json', body: '{}'}); });
  await page.route('https://chat.test/', route => route.fulfill({contentType: 'text/html', body:
    '<!doctype html><html><head><meta name="platform-activity" content="csrf" data-idle-seconds="60"></head><body><input id="text"></body></html>'}));
  await page.goto('https://chat.test/');
  await page.addScriptTag({content: bundle});
  await page.clock.fastForward('00:21');
  await page.locator('#text').press('a');
  await expect.poll(() => reports).toBe(1);
  await page.clock.fastForward('00:10');
  await page.locator('#text').press('b');
  expect(reports).toBe(1);
});

test('pages without the signed-in marker never report', async ({page}) => {
  let reports = 0;
  await page.clock.install();
  await page.route('https://chat.test/api/session/activity', route => { reports++; return route.fulfill({body: '{}'}); });
  await page.route('https://chat.test/', route => route.fulfill({contentType: 'text/html', body: '<!doctype html><input id="text">'}));
  await page.goto('https://chat.test/');
  await page.addScriptTag({content: bundle});
  await page.clock.fastForward('10:00');
  await page.locator('#text').press('a');
  await page.waitForTimeout(100);
  expect(reports).toBe(0);
});

test('transient activity failures retry 30 seconds after the failure using the latest csrf meta token', async ({page}) => {
  const tokens: string[] = [];
  let fail!: () => void;
  const slow = new Promise<void>(resolve => { fail = resolve; });
  await page.clock.install();
  await page.route('https://chat.test/api/session/activity', async route => {
    tokens.push(route.request().headers()['x-csrftoken']);
    if (tokens.length === 1) {
      await slow;
      return route.fulfill({status: 429, contentType: 'text/plain', body: 'Too many parallel requests.'});
    }
    return route.fulfill({contentType: 'application/json', body: '{"idle_limit":3600}'});
  });
  await page.route('https://chat.test/', route => route.fulfill({contentType: 'text/html', body:
    '<!doctype html><html><head><meta name="platform-activity" content="csrf-old"></head><body><input id="text"></body></html>'}));
  await page.goto('https://chat.test/');
  await page.addScriptTag({content: bundle});
  await page.clock.fastForward('05:01');
  await page.locator('#text').press('a');
  await expect.poll(() => tokens.length).toBe(1);
  expect(tokens).toEqual(['csrf-old']);
  await page.evaluate(() => document.querySelector('meta[name="platform-activity"]')?.setAttribute('content', 'csrf-new'));
  // The request takes 40 seconds to fail; the 30 seconds start at the failure.
  await page.clock.fastForward('00:40');
  const failed = page.waitForEvent('requestfinished');
  fail();
  await failed;
  for (let press = 0; press < 5; press++) await page.locator('#text').press('b');
  expect(tokens).toHaveLength(1);
  await page.clock.fastForward('00:31');
  await expect.poll(async () => { await page.locator('#text').press('c'); return tokens.length; }).toBe(2);
  expect(tokens).toEqual(['csrf-old', 'csrf-new']);
});
