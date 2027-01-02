import {test, expect, firefox, type Page} from '@playwright/test';
import {existsSync} from 'node:fs';
import {resolve} from 'node:path';
import {execFileSync} from 'node:child_process';
import {root, conversation, bot, bootstrap, start, installAppTestAbort} from './harness/app-shell';

installAppTestAbort();

test('status pills name the published apps and open the Shared page', async ({page}) => {
  // The owner (2026-11-02): a narrow header hides the reach summary, so this check uses a wide window.
  await page.setViewportSize({width: 1680, height: 900});
  const later = new Date(Date.now() + 20 * 86400_000).toISOString();
  await page.route('https://app.test/account/apps/api/', route => route.fulfill({json: {allowed: true, share_allowed: true, pending: [],
    active: [{id: 'a1', name: 'Notes', port: 8080, command: 'python3 app.py', cwd: 'notes', bot, link: 'https://x.test/', created_at: later},
      {id: 'a3', name: 'Mine', port: 8082, command: 'python3 app.py', cwd: 'mine', bot, link: 'https://app.test/#pane=app:a3', created_at: later, visibility: 'private'},
      {id: 'a2', name: 'Roster', port: 8081, command: 'python3 app.py', cwd: 'roster', bot, link: 'https://app.test/#pane=app:a2', created_at: later, visibility: 'company'}],
    stopped: []}}));
  await start(page);
  // The owner (2026-11-02): several reach pills fold into one summary; it opens them as a list.
  const reach = page.locator('#status-pills .status-pill.reach');
  // docs/editions.md: the open edition shows the published apps only; an extension adds its own pills.
  await expect(reach).toHaveText('◎ 1 public app · 1 members-only app · 1 app only you can open ▾');
  await reach.click();
  const pills = page.locator('#status-reach-list .status-pill');
  await expect(pills).toHaveText([/Notes · public/, /Mine · only you/, /Roster · members only/]);
  // A published app must not inherit the full-screen `.app` layout.
  const layout = await page.locator('#status-pills').evaluate(element => ({
    pillsHeight: element.getBoundingClientRect().height,
    chatHeight: document.querySelector('#bots')!.getBoundingClientRect().height,
  }));
  expect(layout.pillsHeight).toBeLessThan(80);
  expect(layout.chatHeight).toBeGreaterThan(200);
  // A published app opens the Shared page, where shared apps are managed.
  await pills.last().click();
  await expect(page.locator('#apps')).toBeVisible();
  await expect(page.locator('#apps').getByRole('listitem', {name: 'Roster', exact: true})).toBeVisible();
});

test('a running turn adds activity pills for the browser and connectors', async ({page}) => {
  await page.route('https://app.test/account/apps/api/', route => route.fulfill({json: {allowed: true, share_allowed: true, pending: [], active: [], stopped: []}}));
  await start(page);
  // The owner (2026-11-03): the pills share the notices line above the composer with the connection notice.
  await expect(page.locator('.chat-notices .chat-notice')).toBeVisible();
  // The initial completed history clears activity; finish that render before the synthetic event.
  await expect(page.locator('#chat-history .chat-answer')).toHaveText('Answer 1');
  await expect(page.locator('#status-pills')).toBeHidden();
  await page.evaluate(() => document.dispatchEvent(new CustomEvent('platform-turn-activity', {detail: ['browser', 'computer', 'bogus']})));
  // docs/editions.md: a kind that no pill feed gives shows no pill.
  await expect(page.locator('#status-pills .status-pill.activity')).toHaveText(['● Using the browser']);
  // The pills sit in the notices bar directly above the composer on a wide screen.
  const [pills, composer] = await Promise.all(['#status-pills', '#chat-composer'].map(name => page.locator(name).boundingBox()));
  expect(pills!.y + pills!.height).toBeLessThanOrEqual(composer!.y + 2);
  await page.evaluate(() => document.dispatchEvent(new CustomEvent('platform-turn-activity', {detail: []})));
  await expect(page.locator('#status-pills')).toBeHidden();
});

test('no status pills when nothing is shared or the sources cannot be read', async ({page}) => {
  await page.route('https://app.test/account/apps/api/', route => route.fulfill({json: {allowed: true, share_allowed: true, pending: [], active: [], stopped: []}}));
  await start(page);
  // The owner (2026-11-03): the notices line shows the connection notice and no pill.
  await expect(page.locator('.chat-notices .chat-notice')).toBeVisible();
  await expect(page.locator('#status-pills')).toBeHidden();
  // The published apps cannot be read.
  await page.route('https://app.test/account/apps/api/', route => route.fulfill({status: 503, json: {}}));
  await start(page);
  await expect(page.locator('.chat-notices .chat-notice')).toBeVisible();
  await expect(page.locator('#status-pills')).toBeHidden();
});

test("The Shared page lists apps, pages and files as cards that preview, open, approve, label, copy, and stop", async ({page, context}) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin: 'https://app.test'});
  await start(page);
  const link = 'https://app.test/00000000-0000-4000-8000-00000000000a/AbCdEfGhIjKlMnOpQrStUv/';
  const pending = {id: '00000000-0000-4000-8000-0000000000b1', name: 'Notes demo', port: 8080, command: 'python3 app.py', cwd: 'apps/notes', bot,
    created_at: new Date().toISOString()};
  let snapshot: any = {schema: 1, allowed: true, share_allowed: true, pending: [pending], active: [], stopped: [],
    company: [{id: '00000000-0000-4000-8000-0000000000a2', name: 'Sign-up sheet', owner: 'Ann Lee', mine: false}]};
  const posts: string[] = [];
  await page.route('https://app.test/account/apps/api/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/account/apps/api/') return route.fulfill({json: snapshot});
    const action = url.pathname.split('/').at(-2)!;
    const sent = route.request().postDataJSON();
    posts.push(action + ':' + sent.id + (sent.visibility ? ':' + sent.visibility : ''));
    expect(route.request().headers()['x-csrftoken']).toBeTruthy();
    if (action === 'approve') snapshot = {...snapshot, pending: [], active: [{...pending, id: '00000000-0000-4000-8000-0000000000c1', link, visibility: 'public'}]};
    if (action === 'visibility') snapshot = {...snapshot, active: [{...snapshot.active[0], visibility: sent.visibility}]};
    if (action === 'pause') snapshot = {...snapshot, active: [], paused: [{...snapshot.active[0], paused_at: new Date().toISOString()}]};
    if (action === 'resume') snapshot = {...snapshot, active: [snapshot.paused[0]], paused: []};
    if (action === 'stop') snapshot = {...snapshot, active: [], stopped: [{id: '00000000-0000-4000-8000-0000000000c1', name: 'Notes demo', bot,
      port: 8080, reason: 'Stopped by you', stopped_at: new Date().toISOString()}]};
    return route.fulfill({json: {notice: 'Done.', error: '', snapshot}});
  });
  // The member's shared file and a colleague's members-only page; a file card previews its own copy.
  const vendors = '00000000-0000-4000-8000-0000000000d1';
  const vendorsShare = {id: vendors, title: 'Vendors', kind: 'file', state: 'active', link: 'https://app.test/p/VeNdOrS/', created_at: new Date().toISOString(),
    stopped_reason: '', visibility: 'public', path: 'out/vendors.md', follows: true, updated_at: new Date().toISOString(), waiting_at: new Date().toISOString(), bot};
  await page.route('https://app.test/pages/published/api/', route => route.fulfill({json: {allowed: true, pages: [vendorsShare],
    company: [{id: '00000000-0000-4000-8000-0000000000d2', title: 'Roster', owner: 'Ann Lee', mine: false}]}}));
  await page.route(`https://app.test/pages/published/api/${vendors}/*`, route => {
    posts.push(new URL(route.request().url()).pathname.split('/').at(-1) + ':' + vendors);
    return route.fulfill({json: {pages: [{...vendorsShare, waiting_at: ''}]}});
  });
  await page.route('https://app.test/pages/company/*', route => route.request().url().endsWith(vendors)
    ? route.fulfill({json: {title: 'Vendors', visibility: 'company', file: {name: 'vendors.md', type: 'text/markdown', size: 20,
      url: `/pages/company/${vendors}/file`}}}) : route.fulfill({status: 404, body: ''}));
  await page.route('https://app.test/pages/company/*/file', route => route.fulfill({body: '# Vendor list\n',
    headers: {'Content-Type': 'application/octet-stream', 'X-File-Type': 'text/markdown'}}));
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await page.locator('#apps-button').click();
  const panel = page.locator('#apps');
  await expect(panel).toBeVisible();
  expect(page.url()).toContain('drawer=apps');
  await expect(page.locator('#computers').getByText('Notes demo')).toHaveCount(0);
  const card = (name: string) => panel.getByRole('listitem', {name, exact: true});
  await expect(card('Vendors').locator('.shared-preview h1')).toHaveText('Vendor list');
  await expect(card('Vendors').getByRole('img', {name: 'Anyone with the link'})).toBeVisible();
  // Tabs: a colleague's share is under Shared with you, the member's own under Yours.
  await panel.getByRole('tab', {name: 'Shared with you'}).click();
  await expect(panel.locator('.shared-card')).toHaveText([/Sign-up sheet.*from Ann Lee/, /Roster.*from Ann Lee/]);
  await panel.getByRole('tab', {name: 'Yours'}).click();
  await expect(panel.locator('.shared-card')).toHaveCount(1);
  await panel.getByRole('tab', {name: 'All'}).click();
  // Owner, 2026-11-11: the member's items under the agent that made them, in its accent;
  // a colleague's items under that person, with no agent colour.
  await expect(panel.locator('.shared-section-title')).toHaveText(['Assistant (1)', 'From Ann Lee (2)']);
  await expect(panel.getByRole('region', {name: 'Assistant'})).toHaveAttribute('data-accent', /^(olive|green|indigo|violet|rose)$/);
  await expect(panel.getByRole('region', {name: 'Assistant'}).locator('.shared-card')).toHaveText([/Vendors/]);
  await expect(panel.getByRole('region', {name: 'From Ann Lee'})).not.toHaveAttribute('data-accent', /.+/);
  // Owner, 2026-11-11: a new version of a link for anyone waits until the member publishes it.
  const waiting = panel.getByRole('region', {name: 'Waiting for your approval'});
  await expect(waiting).toContainText('Your agent showed a new version of out/vendors.md');
  await waiting.getByRole('button', {name: 'Publish it'}).click();
  await expect(waiting).not.toContainText('New version');
  // A waiting app is approved from the notice; For company members by default, public where allowed.
  await expect(waiting).toContainText('Built by Assistant');
  await expect(waiting).toContainText('python3 app.py');
  await expect(waiting.getByRole('radio', {name: /^Company members, inside Dezk/})).toBeChecked();
  await waiting.getByRole('radio', {name: /Anyone with the link/}).check();
  await waiting.getByRole('button', {name: 'Share'}).click();
  await expect(waiting).toHaveCount(0);
  await expect(card('Notes demo').getByRole('img', {name: 'Anyone with the link'})).toBeVisible();
  // Manage holds the link actions: copy, a new tab for a public link, who can open it, a new link, and stop.
  const manage = card('Notes demo').locator('summary');
  await manage.click();
  const menu = card('Notes demo').locator('.shared-menu-body');
  // The menu stays inside its card, so a narrow card beside the rail does not push it off the page.
  await page.setViewportSize({width: 900, height: 900});
  const [cardBox, menuBox] = [(await card('Notes demo').boundingBox())!, (await menu.boundingBox())!];
  expect(menuBox.x).toBeGreaterThanOrEqual(cardBox.x - 1);
  expect(menuBox.x + menuBox.width).toBeLessThanOrEqual(cardBox.x + cardBox.width + 1);
  await expect(menu).toContainText('python3 app.py');
  await menu.getByRole('button', {name: 'Copy link'}).click();
  await expect(menu.getByRole('button', {name: 'Copied'})).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(link);
  await expect(menu.getByRole('link', {name: 'Open in new tab'})).toBeVisible();
  await expect(menu.getByRole('button', {name: 'Get a new link'})).toBeVisible();
  // The choice is the server's answer: it shows once the change is saved.
  await menu.getByRole('radio', {name: 'Company members'}).click();
  await expect(card('Notes demo').getByRole('img', {name: 'Company members'})).toBeVisible();
  await expect(card('Notes demo').getByRole('link', {name: 'Open in new tab'})).toHaveCount(0);
  // Owner, 2026-11-12: Pause keeps the card and its setup; Resume brings it back at the same link.
  await card('Notes demo').getByRole('button', {name: 'Pause'}).click();
  await expect(card('Notes demo')).toContainText('paused');
  if (!await card('Notes demo').getByRole('button', {name: 'Resume'}).isVisible()) await card('Notes demo').locator('summary').click();
  await card('Notes demo').getByRole('button', {name: 'Resume'}).click();
  await expect(card('Notes demo')).toContainText('shared');
  if (!await card('Notes demo').getByRole('button', {name: 'Stop sharing'}).isVisible()) await card('Notes demo').locator('summary').click();
  await card('Notes demo').getByRole('button', {name: 'Stop sharing'}).click();
  await expect(card('Notes demo')).toHaveCount(0);
  await panel.getByRole('button', {name: 'Show stopped (1)'}).click();
  await expect(card('Notes demo')).toContainText('Stopped by you');
  expect(posts).toEqual(['publish-version:' + vendors, 'approve:' + pending.id + ':public', 'visibility:00000000-0000-4000-8000-0000000000c1:company',
    'pause:00000000-0000-4000-8000-0000000000c1', 'resume:00000000-0000-4000-8000-0000000000c1', 'stop:00000000-0000-4000-8000-0000000000c1']);
  // A card's title opens it beside the chat and leaves the page.
  await panel.getByRole('button', {name: 'Vendors', exact: true}).click();
  await expect(panel).toBeHidden();
  await expect.poll(() => decodeURIComponent(new URL(page.url()).hash)).toContain(`pane=page:${vendors}`);
  // A member whose group does not share apps runs an app for themself, with no audience to choose.
  snapshot = {...snapshot, share_allowed: false, pending: [pending], active: [], stopped: []};
  await page.locator('#apps-button').click();
  await expect(panel).toContainText('Only you can open it. Your group does not share apps with others.');
  await expect(panel.getByRole('radio')).toHaveCount(0);
  await panel.getByRole('button', {name: 'Run it for me'}).click();
  await expect.poll(() => posts.at(-1)).toBe('approve:' + pending.id + ':private');
  await card('Notes demo').locator('summary').click();
  await expect(card('Notes demo').getByRole('radio')).toHaveCount(0);
});

async function probeAppPolicy(page: Page) {
  const tenant = '00000000-0000-4000-8000-00000000000a', own = `/${tenant}/AbCdEfGhIjKlMnOpQrStUv/`, other = `/${tenant}/AbCdEfGhIjKlMnOpQrStU/`;
  const sent = JSON.parse(execFileSync(resolve(root, '.venv/bin/python'),
    [resolve(root, 'frontend/tests/harness/app_policy_headers.py'), 'app.test', tenant, 'AbCdEfGhIjKlMnOpQrStUv'], {encoding: 'utf8'}));
  const reached: string[] = [];
  const probe = `<script>
const fetched = u => fetch(u).then(r => r.ok ? 'open' : 'refused', () => 'blocked');
const loaded = u => new Promise(done => { const s = document.createElement('script'); s.src = u; s.onload = () => done('open');
  s.onerror = () => done('blocked'); document.head.append(s); });
// A socket has no server here, so the browser's own policy event tells a refused one from a failed one.
let refused = 0;
document.addEventListener('securitypolicyviolation', e => { if (e.effectiveDirective === 'connect-src') refused++; });
const socket = u => new Promise(done => { const before = refused, settle = () => setTimeout(() => done(refused > before ? 'blocked' : 'open'), 100);
  try { const w = new WebSocket(u); w.onerror = w.onclose = settle; setTimeout(settle, 3000); } catch { done('blocked'); } });
Promise.all([fetched('./api/state'), fetched('${other}api/state'), fetched('/account/apps/api/'), fetched('https://evil.test/x'),
  loaded('./own.js'), loaded('https://evil.test/x.js')])
  .then(async found => { for (const u of ['wss://app.test${own}ws', 'wss://app.test${other}ws']) found.push(await socket(u));
    document.body.dataset.found = found.join(' '); });
</script>`;
  await page.route('https://app.test/**', route => {
    const path = new URL(route.request().url()).pathname;
    reached.push(path);
    if (path === '/probe') return route.fulfill({contentType: 'text/html', body: `<iframe sandbox="allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads" src="${own}"></iframe>`});
    if (path === own) return route.fulfill({contentType: 'text/html', headers: sent.document, body: '<body>' + probe});
    if (path === own + 'own.js') return route.fulfill({contentType: 'text/javascript', headers: sent.api, body: '1'});
    return route.fulfill({json: {}, headers: {...sent.api, 'Access-Control-Allow-Origin': '*'}});
  });
  await page.route('https://evil.test/**', route => { reached.push('evil'); return route.fulfill({body: '1', headers: {'Access-Control-Allow-Origin': '*'}}); });
  await page.goto('https://app.test/probe');
  await expect(page.frameLocator('iframe').locator('body')).toHaveAttribute('data-found',
    'open blocked blocked blocked open blocked open blocked');
  expect(reached.filter(path => ![`/probe`, own, own + 'api/state', own + 'own.js'].includes(path) && !path.endsWith('/.dezk/csp-report'))).toEqual([]);
  await page.close();
}

test('A published app opens in a sandboxed pane named by its record, follows a new link, and says when it stops', async ({page}) => {
  await page.setViewportSize({width: 1400, height: 900});
  const tenant = '00000000-0000-4000-8000-00000000000a';
  const first = `https://app.test/${tenant}/AbCdEfGhIjKlMnOpQrStUv/`, second = `https://app.test/${tenant}/ZyXwVuTsRqPoNmLkJiHgFe/`;
  const app = {id: '00000000-0000-4000-8000-0000000000c1', name: 'Notes demo', port: 8080, command: 'python3 app.py', cwd: 'apps/notes', bot,
    request: '00000000-0000-4000-8000-0000000000b1', created_at: new Date().toISOString()};
  let snapshot: any = {schema: 1, allowed: true, share_allowed: true, pending: [], active: [{...app, link: first}], stopped: []};
  await page.route('https://app.test/account/apps/api/', route => route.fulfill({json: snapshot}));
  await start(page);
  const framed: {url: string; dest: string | undefined}[] = [];
  let held: Promise<void> | undefined;
  await page.route(`https://app.test/${tenant}/**`, async route => {
    framed.push({url: route.request().url(), dest: route.request().headers()['sec-fetch-dest']});
    await held;
    // The app records the pane's dezk-theme message.
    // The app's button asks its agent through the pane.
    return route.fulfill({contentType: 'text/html', body: '<h1>Notes app</h1><button id="ask" onclick="parent.postMessage({type: \'dezk-ask\','
      + ' text: \'Prepare me for the 10:00 review.\'}, \'*\')">Ask</button><script>addEventListener("message", e => {'
      + ' if (e.data && e.data.type === "dezk-theme") { document.body.dataset.scheme = e.data.scheme;'
      + ' document.body.dataset.bg = e.data.tokens["--pk-bg"] || ""; } });</script>'});
  });
  // The left bar counts the apps each agent runs, and its list opens one beside the chat.
  const count = page.locator(`#bot-list [data-bot="${bot}"]`).locator('xpath=..').locator('.bot-apps-toggle');
  await expect(count).toHaveText('▣ 1');
  await expect(count).toHaveAttribute('aria-expanded', 'false');
  // Owner, 2026-11-07: the chat header shows the shown agent's apps too, and opens them as a menu.
  const headerApps = page.locator('.agent-float .agent-apps-chip');
  await expect(headerApps).toHaveText('▣ 1 app');
  await headerApps.click();
  await expect(page.getByRole('menu', {name: /^Apps by /}).getByRole('menuitem', {name: 'Notes demo', exact: true})).toBeFocused();
  // Each app in the menu has its own Stop; an app that others can open asks first.
  await page.getByRole('menu', {name: /^Apps by /}).getByRole('menuitem', {name: 'Stop Notes demo', exact: true}).click();
  await expect(page.getByRole('menu', {name: /^Apps by /}).getByRole('menuitem', {name: 'Stop Notes demo for everyone who has it open'}))
    .toHaveText('Stop for everyone?');
  await page.keyboard.press('Escape');
  await expect(headerApps).toBeFocused();
  await page.locator('#apps-button').click();
  const notesCard = page.locator('#apps').getByRole('listitem', {name: 'Notes demo', exact: true});
  await expect(notesCard).toBeVisible();
  // Clicking the star control inside the card stays above the full-card overlay and does not open the card.
  await page.route('https://app.test/account/library', route => route.fulfill({json: {collections: [], items: [], searches: []}}));
  await page.route('https://app.test/account/library/items', route => route.fulfill({status: 201, json: {item: {
    id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', kind: 'dashboard', ref_key: `dashboard:app:${app.id}`,
    title: 'Notes demo', metadata: {app_id: app.id, dashboard_kind: 'app'}, collection_id: null, available: true,
    created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
  }}}));
  const star = notesCard.locator('.star-button');
  await expect(star).toBeVisible();
  await star.click();
  await expect(page.locator('#apps')).toBeVisible();
  await expect(page.getByRole('article', {name: 'Pane: Notes demo'})).toHaveCount(0);
  // Clicking anywhere on the card preview opens the app (not only the title label).
  const thumbBox = await notesCard.locator('.shared-thumb').boundingBox();
  expect(thumbBox).not.toBeNull();
  await page.mouse.click(thumbBox!.x + thumbBox!.width / 2, thumbBox!.y + thumbBox!.height / 2);
  const pane = page.getByRole('article', {name: 'Pane: Notes demo'});
  await expect(pane).toHaveCount(1);
  // Owner, 2026-11-14: beside panes the agent float holds the same count, and the header stays hidden.
  await expect(page.locator('.agent-float .agent-apps-chip')).toBeVisible();
  await expect(page.locator('.chat-head')).toBeHidden();
  // A pane folds the rail; with the pane closed, the rail opens the app again.
  await pane.getByRole('button', {name: 'Close the pane Notes demo'}).click();
  await expect(pane).toHaveCount(0);
  // Collapsing the rail hides the bot list down to the icon strip; expanding brings the bot apps control back.
  await page.keyboard.press('Control+\\');
  await expect(count).toBeHidden();
  await page.keyboard.press('Control+\\');
  await expect(count).toBeVisible();
  await count.click();
  await page.getByRole('list', {name: /^Apps by /}).getByRole('button', {name: 'Notes demo'}).click();
  await expect(pane).toHaveCount(1);
  const frame = pane.locator('iframe.pane-app-frame');
  await expect(frame).toHaveAttribute('src', first);
  await expect(frame).toHaveAttribute('sandbox', 'allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads');
  await expect(frame).toHaveAttribute('referrerpolicy', 'no-referrer');
  await expect(pane.frameLocator('iframe').locator('h1')).toHaveText('Notes app');
  // Owner, 2026-11-11: the pane sends Dezk's colours when the app loads and again when the theme changes.
  const appBody = pane.frameLocator('iframe').locator('body');
  await expect(appBody).toHaveAttribute('data-bg', /\S/);
  await expect(appBody).toHaveAttribute('data-scheme', /^(light|dark)$/);
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'daylight'));
  await expect(appBody).toHaveAttribute('data-scheme', 'light');
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'dusk'));
  await expect(appBody).toHaveAttribute('data-scheme', 'dark');
  // Owner, 2026-11-12: an app asks its agent through a card that Dezk draws. Only the frame's own
  // window can ask; Edit puts the text in the message box and sends nothing, Cancel removes the card.
  const askCard = pane.getByRole('group', {name: 'Notes demo asks your agent'});
  await page.evaluate(() => window.postMessage({type: 'dezk-ask', text: 'Not from the app.'}, '*'));
  await pane.frameLocator('iframe').getByRole('button', {name: 'Ask'}).click();
  await expect(askCard).toContainText('Prepare me for the 10:00 review.');
  await expect(askCard).not.toContainText('Not from the app.');
  await askCard.getByRole('button', {name: 'Cancel'}).click();
  await expect(askCard).toHaveCount(0);
  await page.waitForTimeout(1100);
  await pane.frameLocator('iframe').getByRole('button', {name: 'Ask'}).click();
  await askCard.getByRole('button', {name: 'Edit'}).click();
  await expect(askCard).toHaveCount(0);
  await expect(page.locator('#chat-composer textarea')).toHaveValue('Prepare me for the 10:00 review.');
  await page.locator('#chat-composer textarea').fill('');
  // The frame is an opaque origin: the console's storage and DOM are out of its reach.
  expect(await pane.frameLocator('iframe').locator('h1').evaluate(() => {
    try { return String(window.parent.document.title); } catch { return 'blocked'; }
  })).toBe('blocked');
  // The page address names the record, never the link's secret part.
  expect(decodeURIComponent(page.url())).toContain('pane=app:' + app.id);
  expect(page.url()).not.toContain('AbCdEfGhIjKlMnOpQrStUv');
  await expect(pane.getByRole('link', {name: 'Open in new tab'})).toHaveAttribute('href', first);
  const waiting = pane.getByText('Waiting for the app. If its computer is asleep, this can take up to 30 seconds.');
  await expect(waiting).toHaveCount(0);
  const loads = framed.length;
  // While the edge holds the request for a waking computer, the pane says so, then the app replaces the message.
  let wake = () => {};
  held = new Promise(resolve => { wake = resolve; });
  await pane.getByRole('button', {name: 'Reload'}).click();
  await expect.poll(() => framed.length).toBe(loads + 1);
  await expect(waiting).toBeVisible();
  wake();
  held = undefined;
  await expect(pane.frameLocator('iframe').locator('h1')).toHaveText('Notes app');
  await expect(waiting).toHaveCount(0);
  // A paused app says so in its pane and offers Resume; once resumed, the same link loads again.
  snapshot = {...snapshot, active: [], paused: [{...app, link: first, paused_at: new Date().toISOString()}]};
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await expect(pane).toContainText('Notes demo is paused. Its link opens nothing until you resume it.');
  await expect(pane.getByRole('button', {name: 'Resume'})).toBeVisible();
  snapshot = {...snapshot, active: [{...app, link: first}], paused: []};
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await expect(pane.locator('iframe.pane-app-frame')).toHaveAttribute('src', first);
  // Replace link: the pane moves to the successor of the same request.
  snapshot = {...snapshot, active: [{...app, id: '00000000-0000-4000-8000-0000000000c2', link: second}],
    stopped: [{id: app.id, name: app.name, port: 8080, bot, request: app.request, reason: 'Link replaced', stopped_at: new Date().toISOString()}]};
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await expect(frame).toHaveAttribute('src', second);
  expect(decodeURIComponent(page.url())).toContain('pane=app:00000000-0000-4000-8000-0000000000c2');
  // The owner (2026-11-07): the member shares an own app from its pane header, as in Computers.
  // Owner, 2026-11-07: Share opens a dialog; each of the member's groups shows its member count,
  // so a group such as DEFAULT is not read as the whole company, and several groups each get view or edit.
  const sales = '00000000-0000-4000-8000-0000000000d1', defaults = '00000000-0000-4000-8000-0000000000d2';
  snapshot = {...snapshot, groups: [{id: sales, name: 'Sales', members: 4}, {id: defaults, name: 'DEFAULT', members: 1}]};
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  // The owner (2026-11-12): Share is an icon named Share; its title says who can open the app.
  const share = pane.getByRole('button', {name: 'Share'});
  // A share is to view or to edit; an app shared before that has full access.
  await expect(share.locator('svg.control-icon')).toHaveCount(1);
  await expect(share).toHaveAttribute('title', 'Share. Anyone with the link can edit this app.');
  await expect(pane.locator('.pane-head').getByRole('button', {name: 'Copy link'})).toHaveCount(0);
  await share.click();
  const dialog = page.getByRole('dialog', {name: 'Share Notes demo'});
  await expect(dialog.getByRole('radio', {name: 'Anyone with the link'})).toBeChecked();
  await dialog.getByRole('radio', {name: 'Company members, inside Dezk'}).check();
  await expect(dialog.locator('.share-row-name')).toHaveText(['Everyone in your company', 'Sales · 4 members', 'DEFAULT · 1 member']);
  await expect(dialog.getByRole('button', {name: 'Save'})).toBeDisabled();
  await dialog.getByRole('checkbox', {name: /^Sales/}).check();
  await dialog.getByRole('checkbox', {name: /^DEFAULT/}).check();
  await dialog.getByLabel('DEFAULT: access').selectOption('edit');
  const shares: unknown[] = [];
  await page.route('https://app.test/account/apps/api/visibility/', route => {
    shares.push(route.request().postDataJSON());
    snapshot = {...snapshot, active: [{...snapshot.active[0], visibility: 'company', access: 'edit',
      shares: [{group: sales, name: 'Sales', access: 'view'}, {group: defaults, name: 'DEFAULT', access: 'edit'}],
      link: 'https://app.test/#pane=app:00000000-0000-4000-8000-0000000000c2'}]};
    return route.fulfill({json: {notice: 'Notes demo: shared.', error: '', snapshot}});
  });
  await dialog.getByRole('button', {name: 'Save'}).click();
  await expect.poll(() => shares).toEqual([{id: '00000000-0000-4000-8000-0000000000c2', visibility: 'company',
    shares: [{group: sales, access: 'view'}, {group: defaults, access: 'edit'}]}]);
  await expect(dialog).toBeHidden();
  await expect(share).toHaveAttribute('title', 'Share. Members of Sales can view; Members of DEFAULT can edit.');
  // Opened again, the dialog shows the current shares.
  await share.click();
  await expect(dialog.getByRole('checkbox', {name: /^Sales/})).toBeChecked();
  await expect(dialog.getByLabel('DEFAULT: access')).toHaveValue('edit');
  await expect(dialog.getByRole('checkbox', {name: 'Everyone in your company'})).not.toBeChecked();
  // A colleague opens a members-only app from its Dezk link, so the dialog copies that link.
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  await dialog.getByRole('button', {name: 'Copy link'}).click();
  await expect(dialog.getByRole('button', {name: 'Copied'})).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('https://app.test/#pane=app:00000000-0000-4000-8000-0000000000c2');
  await dialog.getByRole('button', {name: 'Cancel'}).click();
  await expect(dialog).toBeHidden();
  // The owner stops the app from its pane; a shared app asks first, and the answer's list
  // shows the pane stopped at once. Stopped: no frame, a plain state, and the chat stays.
  const stops: unknown[] = [];
  await page.route('https://app.test/account/apps/api/stop/', route => {
    stops.push(route.request().postDataJSON());
    snapshot = {...snapshot, active: [], stopped: [{id: '00000000-0000-4000-8000-0000000000c2', name: app.name, port: 8080, bot,
      request: app.request, reason: 'Stopped by you', stopped_at: new Date().toISOString()}, ...snapshot.stopped]};
    return route.fulfill({json: {notice: 'Notes demo is stopped.', error: '', snapshot}});
  });
  await pane.getByRole('button', {name: 'Stop app'}).click();
  await expect(pane.getByText('Stop Notes demo? People who have it open lose it.')).toBeVisible();
  expect(stops).toEqual([]);
  await pane.getByRole('group', {name: 'Stop Notes demo'}).getByRole('button', {name: 'Stop app'}).click();
  await expect(pane).toContainText('Notes demo is not running: Stopped by you.');
  expect(stops).toEqual([{id: '00000000-0000-4000-8000-0000000000c2'}]);
  await expect(pane.locator('iframe')).toHaveCount(0);
  await expect(page.locator('#bots')).toBeVisible();
  await expect(count).toHaveCount(0);
  // ADR 0288: with the edge's own headers, an app's script reaches only its own path, in Chromium and Firefox.
  await probeAppPolicy(await page.context().newPage());
  if (process.env.CI || existsSync(firefox.executablePath())) {
    const other = await firefox.launch();
    try { await probeAppPolicy(await other.newPage()); } finally { await other.close(); }
  }
});

test("An app pane for an id the member does not own shows no app until a colleague's members-only app opens through a visit", async ({page}) => {
  await page.setViewportSize({width: 1400, height: 900});
  await page.emulateMedia({colorScheme: 'dark'});
  await page.route('https://app.test/account/apps/api/', route => route.fulfill({json: {schema: 1, allowed: true, share_allowed: true, pending: [], active: [
    {id: '00000000-0000-4000-8000-0000000000c1', name: 'Mine', port: 8080, command: 'x', cwd: '', bot: '', request: null,
      link: 'https://app.test/t/AbCdEfGhIjKlMnOpQrStUv/', created_at: new Date().toISOString()}], stopped: []}}));
  await start(page, {hash: '#conversation=20000000-0000-4000-8000-000000000001&pane=app%3A00000000-0000-4000-8000-0000000000ff'});
  const pane = page.getByRole('article', {name: 'Pane: App'});
  await expect(pane).toContainText('This app is not available.');
  await expect(pane.locator('iframe')).toHaveCount(0);
  // A colleague's members-only app is in the company list; the pane asks for a visit and
  // loads the app under it, with no new-tab link.
  await page.route('https://app.test/account/apps/api/', route => route.fulfill({json: {schema: 1, allowed: true, share_allowed: true, pending: [], active: [],
    stopped: [], company: [{id: '00000000-0000-4000-8000-0000000000fe', name: 'Sign-up sheet', owner: 'Ann Lee', mine: false}]}}));
  const visits: unknown[] = [];
  const path = '/00000000-0000-4000-8000-00000000000a/ZyXwVuTsRqPoNmLkJiHgFe/~VisitVisitVisitVisit1/';
  await page.route('https://app.test/apps/visit', route => {
    visits.push(route.request().postDataJSON());
    expect(route.request().headers()['x-csrftoken']).toBeTruthy();
    return route.fulfill({json: {path, expires_at: Math.floor(Date.now() / 1000) + 3600, name: 'Sign-up sheet'}});
  });
  await page.route('https://app.test/00000000-0000-4000-8000-00000000000a/**', route =>
    route.fulfill({contentType: 'text/html', body: '<meta name="color-scheme" content="light dark"><h1>Sign up</h1>'}));
  // A pane opened after a refresh finds the new app at once: it does not wait for the next one.
  await page.evaluate(() => { location.hash = 'conversation=20000000-0000-4000-8000-000000000001&pane=app%3A00000000-0000-4000-8000-0000000000fe'; });
  const shared = page.getByRole('article', {name: 'Pane: Sign-up sheet'});
  await expect(shared.locator('iframe.pane-app-frame')).toHaveAttribute('src', path);
  await expect(shared.frameLocator('iframe').locator('h1')).toHaveText('Sign up');
  // The frame adds no white backdrop, so a page that follows the colour scheme is not white on white.
  await expect(shared.frameLocator('iframe').locator('h1')).toHaveCSS('color', 'rgb(255, 255, 255)');
  await expect(shared.locator('iframe')).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
  // The owner (2026-11-07): the reach is a short label in the pane's one header row; its title says the rest.
  const reach = shared.locator('.pane-head .pane-app-reach');
  await expect(reach).toContainText('Shared by Ann Lee');
  await expect(reach).toHaveAttribute('title', 'Shared by Ann Lee. You can edit this app; it learns who opens it.');
  const head = (await shared.locator('.pane-head').boundingBox())!, view = (await shared.locator('iframe').boundingBox())!;
  expect(view.y - (head.y + head.height)).toBeLessThan(4);
  await expect(shared.getByRole('link', {name: 'Open in new tab'})).toHaveCount(0);
  expect(visits).toEqual([{id: '00000000-0000-4000-8000-0000000000fe'}]);
  // Beside a pane the rail folds to the icon strip; closing the pane reveals the colleague's app in the rail.
  const railApp = page.locator('#shared-apps').getByRole('button', {name: 'Sign-up sheet, Shared by Ann Lee'});
  await expect(railApp).toBeHidden();
  await page.evaluate(() => { location.hash = 'conversation=20000000-0000-4000-8000-000000000001'; });
  await expect(railApp).toBeVisible();
  await expect(railApp).toHaveAttribute('title', 'Sign-up sheet · Shared by Ann Lee');
  await expect(railApp.locator('.shared-app-text')).toBeVisible();
  await railApp.click();
  await expect(shared.frameLocator('iframe').locator('h1')).toHaveText('Sign up');
  // The owner (2026-11-12): the member's own public app opens through the member's own visit, so it lets its owner edit.
  await page.route('https://app.test/account/apps/api/', route => route.fulfill({json: {schema: 1, allowed: true, share_allowed: true, pending: [],
    active: [{id: '00000000-0000-4000-8000-0000000000fd', name: 'Plans', port: 8080, command: 'x', cwd: '', bot: '', request: null,
      visibility: 'public', access: 'view', link: 'https://app.test/00000000-0000-4000-8000-00000000000a/PlAnPlAnPlAnPlAnPlAnPl/',
      created_at: new Date().toISOString()}], stopped: [], company: []}}));
  await page.evaluate(() => { location.hash = 'conversation=20000000-0000-4000-8000-000000000001&pane=app%3A00000000-0000-4000-8000-0000000000fd'; });
  await expect(page.getByRole('article', {name: 'Pane: Plans'}).locator('iframe.pane-app-frame')).toHaveAttribute('src', path);
  // A frame does not break across pages, so a printed app fits one page under its title, with no blank page.
  await page.setViewportSize({width: 1600, height: 1500});
  await page.evaluate(() => { window.print = () => {}; });
  await page.getByRole('article', {name: 'Pane: Plans'}).getByRole('button', {name: 'Print or save as PDF'}).click();
  const printed = (await page.pdf({margin: {top: '0.4in', bottom: '0.4in'}})).toString('latin1');
  expect(printed.match(/\/Type\s*\/Page\b/g)).toHaveLength(1);
  await page.evaluate(() => window.dispatchEvent(new Event('afterprint')));
  await page.setViewportSize({width: 1400, height: 900});
  expect(visits.at(-1)).toEqual({id: '00000000-0000-4000-8000-0000000000fd'});
  // A colleague's members-only page opens in a pane from the server's copy; another page does not exist.
  // A share that follows its file has a version and a check address.
  const shareVersions: Record<string, string | null> = {e1: 'p1', e3: 'f1'};
  let planText = '# Q4 plan\n\n<b>bold</b>\n';
  const check = (id: string) => ({version: shareVersions[id]!, check: `/pages/company/00000000-0000-4000-8000-0000000000${id}/version`});
  await page.route('https://app.test/pages/company/*', route => route.request().url().endsWith('0000000000e1')
    ? route.fulfill({json: {title: 'Roster', ...check('e1'), page: {page: 1, title: 'Roster', source: 'export default () => null;',
      module: 'export default function P(){return null}', data: {}, runtime: 1}}})
    // ADR 0280: a colleague's shared file opens with the chat's renderers, from the link's own file address.
    : route.request().url().endsWith('0000000000e3') ? route.fulfill({json: {title: 'Q4 plan', file: {name: 'plan.md',
      type: 'text/markdown', size: 18, url: '/pages/company/00000000-0000-4000-8000-0000000000e3/file', ...check('e3')}}})
    : route.fulfill({status: 404, body: ''}));
  await page.route('https://app.test/pages/company/*/file', route => route.fulfill({body: planText,
    headers: {'Content-Type': 'application/octet-stream', 'X-File-Type': 'text/markdown'}}));
  await page.route('https://app.test/pages/company/*/version', route => {
    const version = shareVersions[route.request().url().split('/').at(-2)!.slice(-2)];
    return version ? route.fulfill({json: {version, size: planText.length}}) : route.fulfill({status: 404, body: ''});
  });
  await page.clock.install();
  // The pane head shows the share's title once it is read, not "Page". The answer is held until the pane is drawn.
  let release = () => {};
  const held = new Promise<void>(resolve => { release = resolve; });
  await page.route('https://app.test/pages/company/00000000-0000-4000-8000-0000000000e1', async route => { await held; return route.fallback(); });
  await page.evaluate(() => { location.hash = 'pane=page:00000000-0000-4000-8000-0000000000e1&pane=page:00000000-0000-4000-8000-0000000000e2'; });
  await expect(page.getByRole('article', {name: 'Pane: Page'})).toHaveCount(2);
  release();
  await expect(page.locator('iframe.page-frame[title="Roster"]')).toHaveCount(1);
  await expect(page.getByRole('article', {name: 'Pane: Roster'})).toBeVisible();
  await expect(page.getByRole('article', {name: 'Pane: Roster'}).getByText('Members of your company can open it, inside Dezk.')).toBeVisible();
  await expect(page.getByRole('article', {name: 'Pane: Roster'}).getByRole('button', {name: 'Export PDF'})).toBeVisible();
  await expect(page.getByText('This page is not available. It was stopped, or it is not shared in your company.')).toBeVisible();
  await page.evaluate(() => { location.hash = 'pane=page:00000000-0000-4000-8000-0000000000e3'; });
  const sharedFile = page.getByRole('article', {name: /^Pane:/}).filter({has: page.getByRole('region', {name: 'File Q4 plan'})});
  await expect(sharedFile.getByText('Members of your company can open it, inside Dezk.')).toBeVisible();
  await expect(sharedFile.locator('.md-doc h1')).toHaveText('Q4 plan');
  await expect(sharedFile.locator('.md-doc b')).toHaveCount(0);
  await expect(sharedFile.getByRole('button', {name: 'Share', exact: true})).toHaveCount(0);
  // Print shows only this pane, in the light theme, and restores the page after the dialog closes.
  await page.evaluate(() => { document.documentElement.dataset.theme = 'dusk'; window.print = () => {
    const html = document.documentElement;
    Object.assign(window, {printed: {printing: html.classList.contains('printing-pane'), theme: html.dataset.theme,
      pane: document.querySelector('.print-pane')?.getAttribute('aria-label'), held: document.querySelectorAll('.print-path #panes, #panes.print-path').length}});
    window.dispatchEvent(new Event('afterprint'));
  }; });
  await sharedFile.getByRole('button', {name: 'Print or save as PDF'}).click();
  expect(await page.evaluate(() => (window as unknown as {printed: object}).printed)).toEqual(
    {printing: true, theme: 'daylight', pane: await sharedFile.getAttribute('aria-label'), held: 1});
  await expect(page.locator('html.printing-pane, .print-pane, .print-path')).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.dataset.theme)).toBe('dusk');
  // A shared file is for reading: no Source view.
  await expect(sharedFile.getByRole('group', {name: 'View'})).toHaveCount(0);
  await expect(sharedFile.getByRole('button', {name: 'Hide'})).toHaveCount(0);
  // An open following share asks for its version every 30 seconds; a file redraws in place.
  planText = '# Q4 plan v2\n';
  shareVersions.e3 = 'f2';
  await page.clock.fastForward(30_000);
  await expect(sharedFile.locator('.md-doc h1')).toHaveText('Q4 plan v2');
  await expect(sharedFile.getByRole('status').filter({hasText: 'Updated to the newest version.'})).toBeVisible();
  shareVersions.e3 = null;
  await page.clock.fastForward(30_000);
  await expect(page.getByRole('status').filter({hasText: 'This file is no longer shared.'})).toBeVisible();
  // A page says that it was updated; Reload shows the new version, so a running page does not reset by itself.
  await page.evaluate(() => { location.hash = 'pane=page:00000000-0000-4000-8000-0000000000e1'; });
  await expect(page.locator('iframe.page-frame[title="Roster"]')).toHaveCount(1);
  shareVersions.e1 = 'p2';
  await page.clock.fastForward(30_000);
  await page.getByRole('status').filter({hasText: 'This page was updated.'}).getByRole('button', {name: 'Reload'}).click();
  await expect(page.getByText('This page was updated.')).toHaveCount(0);
  await expect(page.locator('iframe.page-frame[title="Roster"]')).toHaveCount(1);
  // A colleague's shared deck shows the slides that the member's computer made from it, read from its slides address.
  const deckShare = '/pages/company/00000000-0000-4000-8000-0000000000e4';
  const slideReads: string[] = [];
  await page.route(`https://app.test${deckShare}`, route => route.fulfill({json: {title: 'Q4 deck', file: {name: 'q4.pptx',
    type: 'application/vnd.openxmlformats-officedocument.presentationml.presentation', size: 24, url: deckShare + '/file',
    slides: deckShare + '/slides', slides_size: 15}}}));
  await page.route(`https://app.test${deckShare}/slides`, route => { slideReads.push(route.request().url());
    return route.fulfill({body: '%PDF-1.4\n%%EOF', headers: {'Content-Type': 'application/octet-stream', 'X-File-Type': 'application/pdf'}}); });
  await page.evaluate(() => { location.hash = 'pane=page:00000000-0000-4000-8000-0000000000e4'; });
  const slidesCard = page.getByRole('region', {name: 'File Slides of Q4 deck'});
  await expect(slidesCard).toContainText('PDF');
  await expect(page.getByRole('region', {name: 'File Q4 deck'})).toBeVisible();
  await slidesCard.getByRole('button', {name: 'More actions'}).click();
  await page.getByRole('menu', {name: 'More actions for Slides of Q4 deck'}).getByRole('menuitem', {name: 'Download'}).click();
  await expect.poll(() => slideReads.length).toBe(1);
});

for (const mode of ['full', 'simple']) test(`an app.publish request stays visible and usable in ${mode} mode`, async ({page}) => {
  const data = bootstrap();
  Object.assign(data.member.appearance, {interface_mode: mode});
  const request = '00000000-0000-4000-8000-0000000000a7';
  const fresh = '00000000-0000-4000-8000-0000000000a8', old = '00000000-0000-4000-8000-0000000000a9';
  const link = 'https://app.test/00000000-0000-4000-8000-00000000000a/AbCdEfGhIjKlMnOpQrStUv/';
  await start(page, {data, hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {turns: [{
    message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: '10000000-0000-4000-8000-000000000001',
    text: 'Share the echo app', chunks: ['Approve it below.'], state: 'completed', outcome: 'completed',
    actions: [{type: 'tool_call', round: 1, name: 'app.publish', origin: 'host-observed', text: '{"name":"Echo"}'},
      {type: 'tool_result', round: 1, name: 'app.publish', origin: 'host-observed',
       text: JSON.stringify({id: request, state: 'pending', approve_url: 'https://app.test/apps/approve/' + request})},
      // ADR 0138 amendment 2026-11-07: an app.run request opens beside the chat by itself while it is new.
      ...[fresh, old].map(id => ({type: 'tool_result', round: 2, name: 'app.run', origin: 'host-observed',
       text: JSON.stringify({id, state: 'ready'})}))]}],
    next_before: null}} : undefined});
  let snapshot: any = {schema: 1, allowed: true, share_allowed: true, active: [], stopped: [],
    pending: [{id: request, name: 'Echo', port: 8090, command: 'python3 app.py', cwd: 'apps/echo', bot, created_at: new Date().toISOString()},
      {id: fresh, name: 'Plan', port: 8901, command: 'python3 plan_app.py', cwd: 'projects', bot, created_at: new Date().toISOString()},
      {id: old, name: 'Old plan', port: 8902, command: 'python3 plan_app.py', cwd: 'projects', bot,
       created_at: new Date(Date.now() - 10 * 60 * 1000).toISOString()}]};
  const posts: string[] = [];
  await page.route('https://app.test/account/apps/api/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/account/apps/api/') return route.fulfill({json: snapshot});
    const id = route.request().postDataJSON().id;
    posts.push(url.pathname.split('/').at(-2) + ':' + id);
    if (url.pathname.endsWith('/stop/')) {
      const live = snapshot.active.find((item: any) => item.id === id);
      snapshot = {...snapshot, active: snapshot.active.filter((item: any) => item.id !== id),
        stopped: [{id, name: live.name, port: live.port, bot, request: live.request, reason: 'Stopped by you', stopped_at: null}, ...snapshot.stopped]};
      return route.fulfill({json: {notice: `${live.name} is stopped.`, error: '', snapshot}});
    }
    const shown = snapshot.pending.find((item: any) => item.id === id);
    snapshot = {...snapshot, pending: snapshot.pending.filter((item: any) => item.id !== id), active: [...snapshot.active,
      {id: id === request ? '00000000-0000-4000-8000-0000000000c9' : '00000000-0000-4000-8000-0000000000ca', name: shown.name,
       port: shown.port, command: shown.command, cwd: shown.cwd, bot, link, request: id, created_at: new Date().toISOString(),
       visibility: id === request ? 'company' : 'private'}]};
    return route.fulfill({json: {notice: 'Echo is shared.', error: '', snapshot}});
  });
  await expect.poll(() => posts).toEqual(['approve:' + fresh]);
  await expect(page.getByRole('region', {name: 'Running app'}).filter({hasText: 'Plan is running'})).toBeVisible();
  await expect(page.getByRole('region', {name: 'Running app'}).filter({hasText: 'Old plan is ready'})
    .getByRole('button', {name: 'Open'})).toBeVisible();
  const card = page.locator('.app-approval-card').filter({hasText: 'Echo'});
  await expect(card).toContainText('Echo on port 8090');
  await expect(card).toContainText('python3 app.py');
  await card.getByRole('button', {name: 'Share'}).click();
  await expect(card).toContainText('Echo is shared.');
  await expect(card.getByRole('button', {name: 'Share'})).toHaveCount(0);
  expect(posts).toEqual(['approve:' + fresh, 'approve:' + request]);
  // A running app stops from its card; a private app needs no confirmation.
  await page.getByRole('region', {name: 'Running app'}).filter({hasText: 'Plan is running'}).getByRole('button', {name: 'Stop app'}).click();
  await expect(page.getByRole('region', {name: 'Stopped app'})).toHaveText('Plan is stopped.');
  expect(posts.at(-1)).toBe('stop:00000000-0000-4000-8000-0000000000ca');
  // Stopped elsewhere: the card says so the next time the page is seen.
  snapshot = {...snapshot, active: [], pending: [], stopped: [{id: '00000000-0000-4000-8000-0000000000c9', name: 'Echo', port: 8090, bot,
    request, reason: 'Stopped by you', stopped_at: null}, ...snapshot.stopped]};
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await expect(card).toHaveText('Echo is stopped.');
  await expect(page.locator('.app-approval-card').getByRole('button')).toHaveCount(0);
});

for(const over of [false,true])test(`Connection limits ${over?'keep overflow warnings visible':'omit normal metrics'}`,async({page})=>{
 const data=bootstrap() as any;data.snapshots.connections={selected:null,slots:{used:over?12:2,bound:10},mcp_budget:{tools:over?12:2,limit_tools:10,bytes:2048,limit_bytes:8192},providers:[],history:[]};await start(page,{data});await page.locator('#plugins-button').click();
 const slots=page.locator('#connection-slots'),budget=page.locator('#mcp-member-budget');
 if(over){await expect(slots).toBeVisible();await expect(budget).toBeVisible();await expect(slots).toContainText('Revoke some, or your agents');}
 else{await expect(slots).toHaveCount(0);await expect(budget).toHaveCount(0);await expect(page.getByText('Connection limits',{exact:true})).toHaveCount(0);}
});

test('Send waits for text, and an attached file shows its size in bytes under 1 KiB', async ({page}) => {
  await start(page);
  await page.locator('#bot-list .bot-item').click();
  const text = page.getByRole('textbox', {name: 'Message', exact: true});
  const send = page.getByRole('button', {name: 'Send', exact: true});
  await expect(text).toBeEnabled();
  await expect(send).toBeDisabled();
  await expect(text).not.toHaveAttribute('required', '');
  await text.fill('   ');
  await expect(send).toBeDisabled();
  await text.fill('Hello');
  await expect(send).toBeEnabled();
  await page.locator('#chat-attach').setInputFiles({name: 'note.txt', mimeType: 'text/plain', buffer: Buffer.from('twenty-four bytes long!!')});
  await expect(page.locator('.composer-attachments .chip')).toContainText('24 B');
});

test('an upload refused for an ended chat token renews the token and sends the file', async ({page}) => {
  let issued = 0;
  const submitted: any[] = [];
  const requests = await start(page, {chat: (action, body) => {
    if (action === 'authorize') return {json: {csrf: `chat-csrf-${++issued}`}};
    if (action === 'submit') { submitted.push(body); return {json: {}}; }
  }});
  const tokens: string[] = [];
  await page.route('https://app.test/chat/attachments', route => {
    const token = route.request().headers()['x-csrftoken'];
    tokens.push(token);
    if (token === 'chat-csrf-1') return route.fulfill({status: 403, json: {error: 'Forbidden.'}});
    return route.fulfill({json: {id: '40000000-0000-4000-8000-000000000001'}});
  });
  await page.locator('#bot-list .bot-item').click();
  await expect(page.getByRole('textbox', {name: 'Message', exact: true})).toBeEnabled();
  await page.locator('#chat-attach').setInputFiles({name: 'default.ovpn', mimeType: '', buffer: Buffer.from('client\n')});
  await page.getByRole('textbox', {name: 'Message', exact: true}).fill('Read this config');
  await page.getByRole('button', {name: 'Send', exact: true}).click();
  await expect.poll(() => submitted.length).toBe(1);
  expect(tokens).toEqual(['chat-csrf-1', 'chat-csrf-2']);
  expect(submitted[0].attachments).toEqual(['40000000-0000-4000-8000-000000000001']);
  expect(requests.filter(action => action === 'authorize')).toHaveLength(2);
  await expect(page.locator('#chat-status')).not.toHaveText('The file was not accepted.');
});
