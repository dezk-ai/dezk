import {test, expect, firefox, Page, Route} from '@playwright/test';
import {existsSync, readFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {createHash} from 'node:crypto';
import {createServer, ServerResponse} from 'node:http';
import {execFileSync} from 'node:child_process';
import {TABS} from '../src/route';
import {ACCENTS, assignAccents, homeAccent} from '../src/bot-accents';
import {offered} from './harness/security-shell';
import {FINE_HOVER_QUERY} from '../src/media-queries';
import {SHORT_WINDOW} from '../src/rail-sections';
import {budgetWorkbook, corruptFile, DOCX_TYPE, largeWorkbook, normalDocx, workbook, XLSX_TYPE} from './office-fixtures';
import {root, bundle, asset, conversation, bot, shown, bootstrap, type ChatAnswer, start, openAccount, sizedPeopleFixture, modelPicker, botModels,
  accountData, startAccount, networkFixture, type OverviewRole, OVERVIEW_ROLES, overviewData, overviewHash, pausedRequestClock,
  installFixtureTaskTurn, fixtureRequestObserver, observeFixtureRequests, settleFixtureRequests, stepRequestClock, routineId, adminRoutine,
  routineListing, assistantRoutinesView, shot, suggested, speakerColours, SCHEME_SURFACES, SCHEME_BACKGROUND, SCHEMES, cssRgb, adminBot, adminChat,
  type ControlAnswer, startAssistantBots, openRecovery, slowRecovery, startMenu, menuNames, type MenuRole, roomsFixture,
  openRoom, showRooms, callId, assistantEvent, signed, resultOf, failedOf, offeredWithout, vmEntry, vmRevision, type VmCall, vmFiles, lists, starts,
  watchDesktopStarts, expectNoDesktop, reads, pendingFixtureReads, openAgentSettings, openAppearance, simpleBootstrap} from './harness/app-shell';
import {parseRgb, luminance, contrastRatio, deltaE, elementContrast as contrast, channelsOf as channels} from './harness/a11y-colors';
import {type FakeSkill, skillText, routeSkills, DRAFT, learnChat, typeAndSend, failedTurn, COMMAND_COUNT} from './harness/skills-shell';

for (const slowHistory of [false, true]) test(`issue 243: submit to another agent while the first is active${slowHistory ? ' with a pending history read' : ''}`, async ({page}) => {
  const beta = '30000000-0000-4000-8000-000000000002';
  const betaChat = '20000000-0000-4000-8000-000000000002';
  const bots = [{id: bot, name: 'Assistant', default: true}, {id: beta, name: 'Beta', default: false}];
  const turns = new Map<string, any[]>(), sends: any[] = [];
  let historyHeld = false, releaseHistory!: () => void;
  const historyGate = new Promise<void>(resolve => { releaseHistory = resolve; });
  try {
    await start(page, {chat: async (action, body) => {
      if (action === 'bots') return {json: bots};
      if (action === 'conversations') return {json: bots.filter(b => !body.bot || body.bot === b.id).map(b => ({
        bot: b.id, conversation: b.id === bot ? conversation : betaChat, turns: 0, updated: null, title: ''}))};
      if (action === 'active') return {json: [{bot, conversation}, {bot: beta, conversation: betaChat}]};
      if (action === 'conversation_bot') return {json: {bot: body.conversation === conversation ? bot : beta,
        name: body.conversation === conversation ? 'Assistant' : 'Beta'}};
      if (action === 'submit') {
        sends.push(body);
        const message = `10000000-0000-4000-8000-${String(sends.length).padStart(12, '0')}`;
        turns.set(body.conversation, [{message, run: message, cursor: 1, text: body.text, chunks: [], actions: [],
          state: body.conversation === conversation ? 'admitted' : 'queued', outcome: 'incomplete', waiting: 'computer'}]);
        return {json: {message, run: message, generation: 0}};
      }
      if (action === 'history_page') {
        const snapshot = turns.get(body.conversation) || [];
        if (slowHistory && body.conversation === conversation && snapshot.length) {
          historyHeld = true;
          await historyGate;
        }
        return {json: {turns: snapshot, next_before: null}};
      }
    }});
    await page.locator('#chat-text').fill('Work for Assistant');
    await page.getByRole('button', {name: 'Send', exact: true}).click();
    await expect.poll(() => sends.length).toBe(1);
    if (slowHistory) await expect.poll(() => historyHeld).toBe(true);
    else await expect(page.locator('#chat-text')).toHaveValue('');
    await page.getByRole('button', {name: 'Beta', exact: true}).click();
    await expect.poll(() => page.evaluate(() => location.hash)).toBe('#conversation=' + betaChat);
    await page.locator('#chat-text').fill('Work for Beta');
    await expect(page.getByRole('button', {name: 'Send', exact: true})).toBeEnabled();
    await page.getByRole('button', {name: 'Send', exact: true}).click();
    await expect.poll(() => sends.length).toBe(2);
    expect(sends.map(send => send.conversation)).toEqual([conversation, betaChat]);
    expect(new Set(sends.map(send => send.request)).size).toBe(2);
    await expect(page.locator('#chat-history').getByText('Work for Beta', {exact: true})).toBeVisible();
    expect(turns.get(conversation)![0].state).toBe('admitted');
    releaseHistory();
    await expect(page.locator('#chat-history')).not.toContainText('Work for Assistant');
    await expect(page.locator('#chat-text')).toHaveValue('');
  } finally { releaseHistory(); }
});

/* A poll schedules its next read when the running read completes, and the first read can still run
 * when a test advances the clock. Advance in one-second steps, at most `limit` ms in all, until `done`. */
async function fastForwardUntil(page: Page, limit: number, done: () => Promise<boolean | undefined>) {
  for (let passed = 0; passed < limit && !await done(); passed += 1000) await page.clock.fastForward(1000);
}
/* Product owner (2026-10-19): on a wide screen the Bots view shows bots only, so a room is chosen in the Rooms view. */
async function showBots(page: Page) {
  const bots = page.getByRole('navigation', {name: 'Rail views'}).getByRole('button', {name: 'Agents', exact: true});
  if (await shown(bots) && await bots.getAttribute('aria-pressed') !== 'true') await bots.click();
}

test('Company administrator group form keeps membership and security settings read-only',async({page})=>{
 const data=bootstrap();Object.assign(data.snapshots.groups,{can_manage_models:true,can_manage_security:false,can_manage_network:false,can_manage_members:false,model_choices:[{key:'endpoint:company',label:'Company default'}]});
 await start(page,{data,hash:'#drawer=settings&tab=groups'});
 const panel=page.locator('#company-groups-view');
 await expect(panel.getByRole('checkbox',{name:/Alice Admin/})).toBeDisabled();await expect(panel.getByRole('button',{name:'Remove group',exact:true})).toHaveCount(0);
 await expect(panel.getByLabel('Run approved commands on members’ computers')).toHaveCount(0);
 await panel.getByLabel('Inherit the company model catalog').uncheck();await panel.getByLabel('Company default',{exact:true}).check();
 await page.evaluate(()=>document.addEventListener('submit',event=>{event.preventDefault();(window as any).productGroupFields=[...new FormData(event.target as HTMLFormElement).entries()];}));
 await panel.getByRole('button',{name:'Save group',exact:true}).click();
 const fields=await page.evaluate(()=>(window as any).productGroupFields as [string,string][]);
 expect(fields).toContainEqual(['subjects','person-1']);expect(fields).toContainEqual(['model_policy','1']);expect(fields).toContainEqual(['allowed_models','endpoint:company']);
 for(const marker of ['hostnames','review_policy','file_policy','ssh_policy'])expect(fields.map(([name])=>name)).not.toContain(marker);
});

/* A fixture path that no page route answers fails at once as a network error. Before, it went to
 * the real network and waited for a DNS answer for app.test, which can take seconds on a loaded
 * runner, so a settle of fixture reads timed out on it. The page sees the same failed fetch.
 * A context route runs only after every page route has passed the request on. It applies to
 * every case in this file on purpose: no case needs the real network for app.test. */
test.beforeEach(async ({context}) => {
  await context.route('https://app.test/**', route => route.abort('failed'));
});
// docs/editions.md: three of these tabs are unknown names, so the open edition has no such tab, even when the shell
// lists it.
const ALL_TABS = ['overview', 'reports', 'planner', 'models', 'voice', 'connectors', 'skills', 'network', 'people', 'groups', 'activity', 'security', 'archive'];
const SHOWN_TABS: string[] = [...TABS];
test('every allowed Admin tab activates its rendered panel and server-supplied label', async ({page}) => {
  const data = bootstrap();
  data.shell.company_tabs = [...ALL_TABS] as typeof data.shell.company_tabs;
  Object.assign(data.shell.company_tab_labels,
    Object.fromEntries(ALL_TABS.map(name => [name, `Server label: ${name}`])));
  await start(page, {data, hash: '#drawer=settings&tab=groups'});
  for (const name of ALL_TABS.filter(name => !SHOWN_TABS.includes(name)))
    await expect(page.locator(`#settings-${name}-tab, #${name}-button`)).toHaveCount(0);
  for (const name of SHOWN_TABS) {
    // People tabs live on #people-button; Admin tabs live on #settings-button.
    const wantPeople = name === 'people' || name === 'groups';
    const currentGroup = await page.locator('#settings').getAttribute('aria-label');
    if (wantPeople && currentGroup !== 'People') await page.locator('#people-button').click();
    else if (!wantPeople && currentGroup !== 'Admin') await page.locator('#settings-button').click();
    const button = page.locator('#settings').getByRole('tab', {name: `Server label: ${name}`, exact: true});
    await expect(button).toHaveAttribute('aria-controls', `settings-${name}-tab`);
    await button.click();
    await expect(button).toHaveAttribute('aria-selected', 'true');
    // docs/editions.md (amendment of 2026-11-26): the extension renders the panels of its own tabs (slot settings.tab), and the
    // open edition, whose server never lists those tabs, has only the panels of its own tabs.
    const panel = page.locator(`#settings-${name}-tab`),
      rendered = ['overview', 'models', 'voice', 'connectors', 'skills', 'network', 'people', 'groups', 'activity', 'security'].includes(name);
    await expect(panel).toHaveCount(rendered ? 1 : 0);
    if (rendered) await expect(panel).toHaveJSProperty('hidden', false);
  }
});

test('the standalone shell renders the page from the bootstrap and opens the saved conversation', async ({page}) => {
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message));
  const data = bootstrap();
  data.account = {...data.account, sign_in_method: 'password'} as typeof data.account;
  const reads: string[] = []; page.on('request', request => reads.push(new URL(request.url()).pathname));
  // The person chose "Remember me on this device" on the sign-in page of this tab (sandboxed frames have no storage).
  await page.addInitScript(() => { if (window === window.top) sessionStorage.setItem('dezk-remember-sign-in', '1'); });
  const requests = await start(page, {data, hash: '#conversation=' + conversation});
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  await expect(page.locator('#tenant-pill')).toHaveText('Fixture Company');
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await expect(page.locator('#desktop-controls-view')).toContainText('Open desktop');
  await expect(page.locator('.account-name')).toHaveText('Alice Admin');
  // The owner (2026-11-03): the account button shows the name only; its menu has its items and the email at the foot.
  const accountButton = page.locator('#account-button');
  await expect(accountButton.locator('.account-email, .account-caret')).toHaveCount(0);
  await accountButton.click();
  await expect(accountButton).toHaveAttribute('aria-expanded', 'true');
  const accountMenu = page.getByRole('menu', {name: 'Account'});
  await expect(accountMenu.getByRole('menuitem')).toHaveText(['Help and about', 'Settings', 'Sign out']);
  await expect(accountMenu.locator('.account-menu-email')).toHaveText('alice@example.com');
  await page.locator('#account-menu-help').hover();
  await expect(page.locator('#account-menu-help')).not.toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
  const accountSignout = accountMenu.locator('.account-menu-signout > button');
  await accountSignout.hover();
  await expect(accountSignout).not.toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
  await page.keyboard.press('Escape');
  await expect(accountMenu).toHaveCount(0);
  await expect(accountButton).toBeFocused();
  await expect(accountButton).toHaveAttribute('aria-expanded', 'false');
  // The signed-in page remembers how this session signed in, and only that, on this device, in a cookie that only the
  // sign-in page receives, so that it stays after sign-out.
  const [kept] = (await page.context().cookies('https://app.test/accounts/login/')).filter(cookie => cookie.name === 'dezk_last_sign_in');
  expect([decodeURIComponent(kept.value), kept.path, kept.sameSite, kept.secure, kept.httpOnly])
    .toEqual(['{"method":"password","name":"alice@example.com"}', '/accounts/login/', 'Strict', true, false]);
  // A failing desktop request can trigger one separate service-health read.
  expect(requests.filter(item => item === 'bootstrap').length).toBeGreaterThanOrEqual(1);
  expect(requests).not.toContain('create');
  // docs/editions.md: the page reads the open surfaces.
  await expect.poll(() => ['/account/apps/api/', '/desktop/api/computer', '/account/model/api/'].every(path => reads.includes(path))).toBe(true);
  await page.getByRole('button', {name: 'Add an agent'}).click();
  await expect(page.locator('#bot-templates button.template', {hasText: 'Inbox Triage'})).toContainText('Uses: inbox-triage');
  expect(errors).toEqual([]);
});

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

test('the account rail shows an email only once when it is also the display name', async ({page}) => {
  const data = bootstrap();
  data.member.display_name = 'ALICE@EXAMPLE.COM';
  await start(page, {data});
  // The owner (2026-11-03): a display name that is the email shows the email's name part; the menu shows the email.
  await expect(page.locator('#account-button .account-name')).toHaveText('alice');
  await expect(page.locator('#account-button .account-email')).toHaveCount(0);
  await expect(page.locator('#account-button')).toHaveAttribute('aria-label', 'Account · alice');
});

test('appearance saves the colours without replacing the conversation viewport, and offers no layout choice', async ({page}) => {
  const saved: any[] = [];
  const data = bootstrap();
  await start(page, {data});
  await page.route('https://app.test/account/appearance', async route => {
    saved.push(route.request().postDataJSON());
    Object.assign(data.member.appearance, saved.at(-1));
    return route.fulfill({json: saved.at(-1)});
  });
  await openAccount(page);
  await page.locator('#account').getByText('Appearance', {exact: true}).first().click();
  await page.locator('#chat-history').evaluate(element => ((element as any).appearanceMarker = 42));
  await page.getByRole('button', {name: 'Daylight'}).click();
  await expect(page.locator('.appearance-preview')).toHaveClass(/daylight/);
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'daylight');
  await expect(page.getByRole('button', {name: 'Save appearance'})).toHaveCount(0);
  await expect(page.locator('#account-page-appearance p[role=status]')).toHaveText('Appearance saved.');
  // The owner (2026-11-03): the Focus layout is retired, so Appearance has no Layout choice and the page has one
  // wide layout; the page still sends the layout key the server expects.
  await expect(page.getByRole('button', {name: 'Focus', exact: true})).toHaveCount(0);
  await expect(page.locator('#account legend').filter({hasText: /^Layout$/})).toHaveCount(0);
  await expect(page.locator('html')).not.toHaveAttribute('data-layout');
  expect(saved).toEqual([{theme: 'daylight', layout: 'workspace', text_size: 100, font: 'system', interface_mode: 'full'}]);
  expect(await page.locator('#chat-history').evaluate(element => (element as any).appearanceMarker)).toBe(42);
  // The saved colours come back from the bootstrap.
  await start(page, {data});
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'daylight');
});
// The text of each visible button, tab and disclosure whose own box cuts off or spills its content.
// A name that ends in an ellipsis on purpose is not counted.
const clipped = (page: Page) => page.evaluate(() => [...document.querySelectorAll('button, [role=tab], summary')]
  .filter(element => (element as HTMLElement).offsetParent !== null && getComputedStyle(element).textOverflow !== 'ellipsis'
    && (element.scrollWidth > element.clientWidth + 1 || element.scrollHeight > element.clientHeight + 1))
  .map(element => (element.textContent || element.getAttribute('aria-label') || '').trim().slice(0, 40)));
const rootSize = (page: Page) => page.evaluate(() => getComputedStyle(document.documentElement).fontSize);

test('text size and font style work from the keyboard and apply without a reload', async ({page}) => {
  const saved: any[] = [];
  const data = bootstrap();
  await start(page, {data});
  await page.route('https://app.test/account/appearance', async route => {
    saved.push(route.request().postDataJSON());
    return route.fulfill({json: saved.at(-1)});
  });
  await openAppearance(page);
  await page.locator('#chat-history').evaluate(element => ((element as any).textMarker = 7));
  const preview = page.getByLabel('Text preview');
  const before = await preview.evaluate(element => parseFloat(getComputedStyle(element).fontSize));
  await page.getByRole('button', {name: 'Larger text'}).focus();
  await page.keyboard.press('Enter');
  await page.keyboard.press('Enter');
  await expect(page.locator('#text-size-value')).toHaveText('125%');
  await page.getByRole('button', {name: 'Standard', exact: true}).focus();
  await page.keyboard.press('Space');
  await expect(page.getByRole('button', {name: 'Standard', exact: true})).toHaveAttribute('aria-pressed', 'true');
  // The choice applies immediately without a Save button.
  await expect(page.locator('html')).toHaveAttribute('data-text-size', '125');
  await expect(page.locator('html')).toHaveAttribute('data-font', 'standard');
  expect(await preview.evaluate(element => parseFloat(getComputedStyle(element).fontSize))).toBeCloseTo(before * 1.25, 1);
  expect(await preview.evaluate(element => getComputedStyle(element).fontFamily)).toContain('Console Sans');
  await expect.poll(() => saved.at(-1)).toEqual({theme: 'dark', layout: 'workspace', text_size: 125, font: 'standard', interface_mode: 'full'});
  expect(await rootSize(page)).toBe('20px');
  const fonts = await page.evaluate(() => ({
    body: getComputedStyle(document.body).fontFamily,
    navigation: getComputedStyle(document.querySelector('#account-button')!).fontFamily,
    code: getComputedStyle(document.querySelector('.text-preview code')!).fontFamily,
    history: (document.querySelector('#chat-history') as any).textMarker,
  }));
  expect(fonts.body).toContain('Console Sans');
  expect(fonts.navigation).toContain('Console Sans');
  expect(fonts.code).toContain('Console Mono');
  expect(fonts.history).toBe(7);
  // The step buttons stop at the closed range.
  await page.getByRole('button', {name: 'Larger text'}).click();
  await expect(page.getByRole('button', {name: 'Larger text'})).toBeDisabled();
  for (let index = 0; index < 4; index++) await page.getByRole('button', {name: 'Smaller text'}).click();
  await expect(page.locator('#text-size-value')).toHaveText('90%');
  await expect(page.getByRole('button', {name: 'Smaller text'})).toBeDisabled();
});

test('reset returns text to the defaults and the saved choice comes back from the bootstrap', async ({page}) => {
  const saved: any[] = [];
  const data = bootstrap();
  Object.assign(data.member.appearance, {text_size: 140, font: 'condensed'});
  await start(page, {data});
  await expect(page.locator('html')).toHaveAttribute('data-text-size', '140');
  await expect(page.locator('html')).toHaveAttribute('data-font', 'condensed');
  expect(await rootSize(page)).toBe('22.4px');
  await page.route('https://app.test/account/appearance', async route => {
    saved.push(route.request().postDataJSON());
    Object.assign(data.member.appearance, saved.at(-1));
    return route.fulfill({json: saved.at(-1)});
  });
  await openAppearance(page);
  await expect(page.locator('#text-size-value')).toHaveText('140%');
  await expect(page.getByRole('button', {name: 'Condensed', exact: true})).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', {name: 'Reset text to defaults'}).click();
  await expect(page.locator('#text-size-value')).toHaveText('100%');
  await expect(page.getByRole('button', {name: 'System', exact: true})).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('button', {name: 'Reset text to defaults'})).toBeDisabled();
  await expect(page.locator('#account-page-appearance p[role=status]')).toHaveText('Appearance saved.');
  await expect(page.locator('html')).toHaveAttribute('data-text-size', '100');
  await expect(page.locator('html')).toHaveAttribute('data-font', 'system');
  expect(saved).toEqual([{theme: 'dark', layout: 'workspace', text_size: 100, font: 'system', interface_mode: 'full'}]);
  expect(await rootSize(page)).toBe('16px');
  await start(page, {data});
  await expect(page.locator('html')).toHaveAttribute('data-text-size', '100');
  expect(await page.evaluate(() => getComputedStyle(document.body).fontFamily)).toContain('system-ui');
});

test('an unknown saved text choice falls back to the defaults', async ({page}) => {
  const data = bootstrap();
  Object.assign(data.member.appearance, {text_size: 999, font: 'https://fonts.example/x'});
  await start(page, {data});
  await expect(page.locator('html')).toHaveAttribute('data-text-size', '100');
  await expect(page.locator('html')).toHaveAttribute('data-font', 'system');
});

test('the largest text keeps chat, navigation and settings inside the window', async ({page}) => {
  for (const width of [1440, 390]) {
    await page.setViewportSize({width, height: 800});
    const data = bootstrap();
    Object.assign(data.member.appearance, {text_size: 140, font: 'standard'});
    // Timed turns, so the log's gutter carries its widest text ("17:57 you").
    const at = Date.UTC(2026, 9, 18, 17, 57) / 1000;
    await start(page, {data, chat: action => action === 'history_page' ? {json: {next_before: null, turns: [{message: '00000000-0000-4000-8000-000000000001',
      cursor: 1, run: '10000000-0000-4000-8000-000000000001', text: 'Question 1', chunks: ['Answer 1'], state: 'completed', outcome: 'completed',
      actions: [], started_at: at, finished_at: at + 7}]}} : undefined});
    await expect(page.locator('#chat-history')).toBeVisible();
    expect(await rootSize(page)).toBe('22.4px');
    const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    expect(await overflow(), `chat at ${width}`).toBeLessThanOrEqual(0);
    await expect(page.locator(width < 700 ? '#phone-tabs' : '#navigation-rail')).toBeVisible();
    await expect(page.getByRole('button', {name: 'Send', exact: true})).toBeInViewport();
    expect(await clipped(page), `clipped controls in chat at ${width}`).toEqual([]);
    // The log's time and speaker column grows with the text and never runs into the message.
    await expect(page.locator('#chat-history .log-row').first()).toBeVisible();
    expect(await page.locator('#chat-history .log-row').evaluateAll(rows => rows.flatMap(row => {
      const who = row.querySelector<HTMLElement>('.log-who'), body = row.querySelector<HTMLElement>('.chat-user, .chat-answer');
      // A bubble's name line is for screen readers only and takes no room.
      if (!who || !body || !who.offsetParent || who.getBoundingClientRect().width <= 1) return [];
      const range = document.createRange(); range.selectNodeContents(who);
      const text = range.getBoundingClientRect(), box = body.getBoundingClientRect();
      // On a phone the time sits above the message; only text on the same line can collide.
      return text.bottom > box.top + 0.5 && text.right > box.left + 0.5 ? [who.textContent] : [];
    })), `log gutter at ${width}`).toEqual([]);
    if (width < 700) for (const tab of await page.locator('#phone-tabs').getByRole('button').all()) await expect(tab).toBeInViewport({ratio: 1});
    await openAppearance(page);
    expect(await overflow(), `account at ${width}`).toBeLessThanOrEqual(0);
    for (const name of ['Larger text', 'Smaller text', 'Reset text to defaults']) {
      const control = page.getByRole('button', {name});
      // Centre the control: scrolled to an edge, sub-pixel rem sizes can leave a fraction of a pixel outside.
      await control.evaluate(element => element.scrollIntoView({block: 'center', inline: 'nearest'}));
      await expect(control, `${name} at ${width}`).toBeInViewport({ratio: 1});
    }
    expect(await clipped(page), `clipped controls in the account drawer at ${width}`).toEqual([]);
    await start(page, {data, hash: '#drawer=settings&tab=groups'});
    await expect(page.locator('#settings')).toBeVisible();
    expect(await overflow(), `settings at ${width}`).toBeLessThanOrEqual(0);
    expect(await clipped(page), `clipped controls in settings at ${width}`).toEqual([]);
  }
});

test('high contrast keeps the bot rail available on a phone', async ({page}) => {
  await page.setViewportSize({width: 390, height: 780});
  const data = bootstrap();
  data.member.appearance = {theme: 'contrast', layout: 'workspace', url: '/account/appearance'};
  await start(page, {data});
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'contrast');
  // ADR 0178: on a phone the rail becomes bottom tabs, and Bots opens the full rail.
  const tabs = page.locator('#phone-tabs');
  await expect(tabs).toBeVisible();
  for (const tab of await tabs.getByRole('button').all()) expect((await tab.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  await tabs.getByRole('button', {name: 'Agents'}).click();
  await expect(page.locator('#mobile-navigation #navigation-rail')).toBeVisible();
  await page.locator('#close-navigation').click();
  const colors = await page.locator('.chat').evaluate(element => ({
    background: getComputedStyle(element).backgroundColor,
    width: document.documentElement.scrollWidth,
    viewport: innerWidth,
  }));
  expect(colors.background).toBe('rgb(0, 0, 0)');
  expect(colors.width).toBeLessThanOrEqual(colors.viewport);
  await page.locator('#open-navigation').click();
  await expect(page.locator('#mobile-navigation')).toBeVisible();
});

test('each scheme other than Graphite keeps alert filters and bot icons readable', async ({page}) => {
  await page.setViewportSize({width: 390, height: 780});
  for (const [theme, textColor] of [
    ['daylight', 'rgb(29, 37, 49)', 'rgb(81, 93, 108)'],
    ['paper', 'rgb(42, 37, 31)', 'rgb(98, 89, 76)'],
    ['sage', 'rgb(30, 41, 36)', 'rgb(78, 94, 86)'],
    ['dusk', 'rgb(200, 205, 213)', 'rgb(154, 162, 173)'],
    ['contrast', 'rgb(255, 255, 255)', 'rgb(216, 224, 234)'],
  ]) {
    const data = bootstrap();
    data.member.appearance.theme = theme;
    (data.shell as any).alerts = true;
    await start(page, {data, hash: '#drawer=alerts'});
    await expect(page.locator('#alerts .alert-filter').first()).toHaveCSS('color', textColor);
    await expect(page.locator('#alerts .alert-filter').nth(1)).toHaveCSS('color', textColor);
    await start(page, {data, hash: '#drawer=chat-bots', chat: action => action === 'bots' ? {json: [
      {id: bot, name: 'Research', instructions: 'Cite sources.', default: false},
    ]} : undefined});
    await expect(page.locator('#chat-bot-edit .icon-picker button').first()).toHaveCSS('color', textColor);
  }
});

test('a directly opened Admin tab remains visible on a phone', async ({page}) => {
  await page.setViewportSize({width: 390, height: 780});
  const data = bootstrap();
  data.shell.company_tabs = ['overview', 'models', 'connectors', 'skills', 'network', 'people', 'groups', 'security'];
  await start(page, {data, hash: '#drawer=settings&tab=security'});
  await expect(page.locator('#settings .page-centered-tabs .tab.active')).toHaveText('Security');
  await expect(page.locator('#settings .page-centered-tabs .tab.active')).toBeInViewport();
  expect(await page.locator('#settings .page-centered-tabs').evaluate(element => element.scrollLeft)).toBeGreaterThan(0);
});

test('a confirmed server outage shows a page-wide warning and clears after recovery', async ({page}) => {
  const data = bootstrap();
  (data.shell as any).mcp_write_approvals = {list: '/approval-list', decide: '/approval-decide', forget: '/approval-forget', mark_read: '/approval-mark-read'};
  let probeStatus = 503;
  const requests = await start(page, {data, serviceProbeStatus: () => probeStatus, chat: action => action === 'history_page'
    ? {json: {turns: [{message: '00000000-0000-4000-8000-000000000001', cursor: 1,
      run: '10000000-0000-4000-8000-000000000001', text: 'Please try this', chunks: [],
      state: 'retired', outcome: 'incomplete', actions: []},
    // An approval belongs to a turn that runs; the retired turn above offers Retry.
    {message: '00000000-0000-4000-8000-000000000002', cursor: 2, run: '10000000-0000-4000-8000-000000000002',
      text: 'Send the mail', chunks: [], state: 'admitted', outcome: 'incomplete', actions: []}], next_before: null}} : undefined});
  await expect(page.locator('#write-approvals-status')).toHaveText('Approvals are temporarily unavailable.');
  await expect(page.locator('#service-disconnected')).toContainText('Server connection lost.');
  const send = page.getByRole('button', {name: 'Send', exact: true});
  const retry = page.getByRole('button', {name: 'Retry', exact: true});
  await expect(retry).toBeDisabled();
  // The turn that waits for approval runs, so Stop is where Send was; offline, it is disabled too.
  await expect(page.locator('#stop-chat')).toBeDisabled();
  await page.locator('#chat-agent-settings').click();
  await expect(page.locator('#agent-settings').getByRole('button', {name: 'New conversation'})).toBeDisabled();
  await page.keyboard.press('Escape');
  await expect(page.locator('#agent-settings')).toBeHidden();
  const draft = page.getByRole('textbox', {name: 'Message', exact: true});
  await draft.fill('Keep this draft');
  await expect(send).toBeDisabled();
  await draft.press('Enter');
  expect(requests).not.toContain('submit');
  await expect(draft).toHaveValue('Keep this draft');
  await page.route('https://app.test/approval-list', route => route.fulfill({json: {proposals: [{
    nonce: 'waiting-approval', revision: 1, conversation, run: '10000000-0000-4000-8000-000000000002',
    state: 'waiting', expires_at: Date.now() / 1000 + 60, can_remember: false,
    payload: {connector: 'GitHub', tool: 'create_issue', arguments: {title: 'Example'}}, destination: {connector: 'GitHub', origin: 'https://mcp.example.test'},
  }], rules: []}}));
  const approve = page.getByRole('button', {name: 'Approve', exact: true});
  await expect(approve).toBeDisabled();
  const geometry = await page.evaluate(() => ({
    bannerBottom: document.getElementById('service-disconnected')!.getBoundingClientRect().bottom,
    topBar: document.getElementById('console-top')!.getBoundingClientRect(),
    appTop: document.getElementById('app')!.getBoundingClientRect().top,
    appBottom: document.getElementById('app')!.getBoundingClientRect().bottom,
  }));
  // The owner (2026-11-03): the warning, then the application, filling the window; the rail footer sits at its foot.
  expect(geometry.appTop).toBe(geometry.bannerBottom);
  expect(geometry.topBar.bottom).toBe(page.viewportSize()!.height);
  expect(geometry.topBar.left).toBe(0);
  await expect(page.locator('#live-indicator')).toHaveText('Offline');
  expect(geometry.appBottom).toBe(page.viewportSize()!.height);
  probeStatus = 200;
  await page.getByRole('button', {name: 'Retry now'}).click();
  await expect(page.locator('#service-disconnected')).toHaveCount(0);
  await expect(page.locator('#live-indicator')).toHaveCount(0);
  await expect(send).toBeEnabled();
  await expect(retry).toBeEnabled();
  await expect(approve).toBeEnabled();
  await expect(draft).toHaveValue('Keep this draft');
});

test('an approvals-only error does not claim that the whole service is down', async ({page}) => {
  const data = bootstrap();
  (data.shell as any).mcp_write_approvals = {list: '/approval-list', decide: '/approval-decide', forget: '/approval-forget', mark_read: '/approval-mark-read'};
  const requests = await start(page, {data});
  await expect(page.locator('#write-approvals-status')).toHaveText('Approvals are temporarily unavailable.');
  await expect.poll(() => requests.filter(item => item === 'service-health').length).toBeGreaterThan(0);
  expect(requests.filter(item => item === 'bootstrap')).toHaveLength(1);
  await expect(page.locator('#service-disconnected')).toHaveCount(0);
  await expect(page.getByRole('textbox', {name: 'Message', exact: true})).toBeEnabled();
});

test('service reachability keeps an ended sign-in reachable without rebuilding the page', async ({page}) => {
  const data = bootstrap();
  (data.shell as any).mcp_write_approvals = {list: '/approval-list', decide: '/approval-decide', forget: '/approval-forget', mark_read: '/approval-mark-read'};
  const requests = await start(page, {data, serviceProbeStatus: () => 401});
  await expect.poll(() => requests.filter(item => item === 'service-health').length).toBeGreaterThan(0);
  await expect(page.locator('#write-approvals-status')).toHaveText('Approvals are temporarily unavailable.');
  await expect(page.locator('#service-disconnected')).toHaveCount(0);
  expect(requests.filter(item => item === 'bootstrap')).toHaveLength(1);
});

for (const failure of ['network', 'timeout'])
test(`service reachability reports a real ${failure} failure and clears after recovery`, async ({page}) => {
  let healthy = false;
  let release!: () => void;
  const gate = new Promise<void>(resolve => release = resolve);
  const data = bootstrap();
  (data.shell as any).mcp_write_approvals = {list: '/approval-list', decide: '/approval-decide', forget: '/approval-forget', mark_read: '/approval-mark-read'};
  try {
    await start(page, {data, serviceProbe: async route => {
      if (healthy) return route.fulfill({status: 204, body: ''});
      if (failure === 'network') return route.abort('failed');
      await gate;
      await route.fulfill({status: 204, body: ''}).catch(() => {});
    }});
    await expect(page.locator('#service-disconnected')).toContainText('Server connection lost.', {timeout: 8000});
    await expect(page.getByRole('button', {name: 'Send', exact: true})).toBeDisabled();
    await page.getByRole('textbox', {name: 'Message', exact: true}).fill('Keep this draft during recovery');
    healthy = true; release();
    await expect(page.locator('#service-disconnected')).toHaveCount(0, {timeout: 8000});
    await expect(page.getByRole('button', {name: 'Send', exact: true})).toBeEnabled();
  } finally { release(); }
});

test('service reachability uses successful headers even if an unused response body is canceled', async ({page}) => {
  await page.addInitScript(() => {
    const original = window.fetch;
    window.fetch = async (...args) => {
      const response = await original(...args);
      if (String(args[0]) !== '/api/service-health') return response;
      return new Response(new ReadableStream({start(controller) {
        controller.error(new DOMException('Synthetic body cancellation after headers.', 'AbortError'));
      }}), {status: 200});
    };
  });
  const data = bootstrap();
  (data.shell as any).mcp_write_approvals = {list: '/approval-list', decide: '/approval-decide', forget: '/approval-forget', mark_read: '/approval-mark-read'};
  const requests = await start(page, {data});
  await expect.poll(() => requests.filter(item => item === 'service-health').length).toBeGreaterThan(0);
  await expect(page.locator('#write-approvals-status')).toHaveText('Approvals are temporarily unavailable.');
  await expect(page.locator('#service-disconnected')).toHaveCount(0);
  expect(requests.filter(item => item === 'bootstrap')).toHaveLength(1);
});

test('the bot panel shows conversation attachments and bot selections without duplicate navigation, and each agent keeps its own documents and apps', async ({page}) => {
  const otherBot = '30000000-0000-4000-8000-000000000002';
  const otherConversation = '20000000-0000-4000-8000-000000000002';
  const pdf = {name: 'pdf', description: 'Read PDFs.', identifier: 'anthropics/skills/skills/pdf',
    source: 'github', trust_level: 'trusted'};
  const docx = {name: 'docx', description: 'Create documents.', identifier: 'anthropics/skills/skills/docx',
    source: 'github', trust_level: 'trusted'};
  let attached = true;
  let selected = true;
  const app = '60000000-0000-4000-8000-000000000001', versionReads: string[] = [];
  await start(page, {chat: (action, body) => {
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: otherBot, name: 'Writer'}]};
    if (action === 'bot_skills') return {json: body.bot === bot || !selected ? [] : [docx]};
    if (action === 'bot_skill_remove') { expect(body).toEqual({bot: otherBot, name: 'docx'}); selected = false; return {json: {}}; }
    if (action === 'skills') return {json: body.conversation === conversation && attached ? [pdf] : []};
    if (action === 'skill_detach') { expect(body).toEqual({conversation, name: 'pdf'}); attached = false; return {json: {}}; }
    if (action === 'ensure' && body.bot === otherBot) return {json: otherConversation};
    if (action === 'ensure' && body.bot === bot) return {json: conversation};
    if (action === 'shown_versions') versionReads.push(body.conversation);
    if (action === 'conversation_bot' && body.conversation === otherConversation)
      return {json: {bot: otherBot, bot_version: otherBot, name: 'Writer'}};
    if (action === 'history_page' && body.conversation === otherConversation)
      return {json: {turns: [], next_before: null}};
  }});
  await openAgentSettings(page, 'Skills');
  const panel = page.getByRole('tabpanel', {name: /^Skills(?:,|$)/});
  await expect(page.locator('#skills-button')).toHaveCount(0);
  await expect(panel.locator('#chat-skill-attached')).toContainText('pdf');
  await expect(panel.locator('.bot-skill-list')).toHaveCount(0);
  const drawer = page.locator('#chat-bot-skills');
  await expect(drawer).toBeVisible();
  await expect(page.getByRole('link', {name: /Skills Hub/})).toHaveCount(0);
  await expect(page.locator('#skill-search')).toHaveCount(0);
  await drawer.locator('#chat-skill-attached').getByRole('button', {name: 'Detach'}).click();
  await expect(drawer.locator('#chat-skill-attached')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(page.locator('#agent-settings')).toBeHidden();
  await page.locator(`#bot-list [data-bot="${otherBot}"]`).click();
  await expect(page.locator('#chat-bot-line')).toHaveText('Writer');
  await openAgentSettings(page, 'Skills');
  await expect(drawer.getByRole('switch', {name: 'docx'})).toHaveAttribute('aria-checked', 'true');

  await drawer.getByRole('switch', {name: 'docx'}).click();
  await expect.poll(() => selected).toBe(false);
  await page.keyboard.press('Escape');
  // The owner (2026-11-17): each agent keeps its own documents and apps. Switching away hides them, tabs
  // included; switching back shows them again. Files and rooms belong to no agent and stay.
  const panes = () => page.evaluate(() => new URLSearchParams(location.hash.slice(1)).getAll('pane'));
  await page.evaluate(([chat, id]) => { location.hash = `conversation=${chat}&pane=file:out/plan.md&pane=app:${id}&pane=files`; }, [otherConversation, app]);
  await expect(page.locator('#panes .pane-head')).toHaveCount(2);
  await showBots(page);
  await page.locator(`#bot-list [data-bot="${bot}"]`).click();
  await expect.poll(panes).toEqual(['files']);
  await expect(page.locator('#panes article.pane-file')).toHaveCount(0);
  await showBots(page);
  await page.locator(`#bot-list [data-bot="${otherBot}"]`).click();
  await expect.poll(panes).toEqual(['file:out/plan.md', `app:${app}`, 'files']);
  await expect(page.locator('#panes article.pane-file')).toBeVisible();
  // The document never read the other agent's conversation.
  expect(versionReads).toEqual([otherConversation, otherConversation]);
});

test('the bot panel keeps a shadowed saved skill removable without detaching the conversation copy', async ({page}) => {
  const pdf = {name: 'pdf', description: 'Read PDFs.', identifier: 'anthropics/skills/skills/pdf',
    source: 'github', trust_level: 'trusted'};
  let selected = true;
  await start(page, {chat: (action, body) => {
    if (action === 'bot_skills') return {json: selected ? [pdf] : []};
    if (action === 'bot_skill_remove') { expect(body).toEqual({bot, name: 'pdf'}); selected = false; return {json: {}}; }
    if (action === 'skills' || action === 'company_skills') return {json: [pdf]};
  }});
  await openAgentSettings(page, 'Skills');
  const panel = page.getByRole('tabpanel', {name: /^Skills(?:,|$)/});
  const drawer = page.locator('#chat-bot-skills');
  await expect(drawer.getByRole('switch', {name: 'pdf'})).toHaveAttribute('aria-checked', 'true');
  await drawer.getByRole('switch', {name: 'pdf'}).click();
  await expect.poll(() => selected).toBe(false);
  await expect(drawer.locator('#chat-skill-attached')).toContainText('pdf');
});

test('the bot panel shows a skill added in the external Hub when the app regains focus', async ({page}) => {
  await page.clock.install();
  await observeFixtureRequests(page, {observe: ['/chat/api/bot_skills', '/chat/api/bot_skill_catalog_select', '/skills/catalog.json']});
  const skill = {name: 'meeting-recap', description: 'Summarize a meeting.',
    identifier: 'platform:40000000-0000-4000-8000-000000000001@1',
    source: 'platform', trust_level: 'verified'};
  let addedInHub = false, stale = false;
  let botSkillReads = 0;
  const selects: unknown[] = [];
  await start(page, {chat: (action, body) => {
    if (action === 'bot_skills') { botSkillReads++; return {json: stale ? [{...skill, unavailable: true}] : addedInHub ? [skill] : []}; }
    if (action === 'bot_skill_catalog_select') {
      selects.push(body); stale = false; skill.identifier = skill.identifier.replace(/@\d+$/, `@${(body as {revision: number}).revision}`);
      return {json: {name: skill.name}};
    }
  }});
  await openAgentSettings(page, 'Skills');
  const panel = page.getByRole('tabpanel', {name: /^Skills(?:,|$)/});
  const selected = panel.getByRole('switch', {name: 'meeting-recap', checked: true});
  // Settle the initial empty read before the external Hub changes the selection.
  await expect.poll(() => botSkillReads).toBeGreaterThan(0);
  await stepRequestClock(page, 1100); // The app coalesces focus and visibility events.
  await expect(selected).toHaveCount(0);
  const readsBeforeHubFocus = botSkillReads;
  addedInHub = true;
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect.poll(() => botSkillReads).toBeGreaterThan(readsBeforeHubFocus);
  await expect(selected).toBeVisible();
  // A selection whose revision no longer exists (after a catalog sync) is selected again at its
  // current revision with replace, once per agent and skill in this page.
  const current = {scope: 'platform', id: '40000000-0000-4000-8000-000000000002', revision: 1, name: 'meeting-recap', description: 'Summarize.'};
  await page.route('https://app.test/skills/catalog.json**', route => route.fulfill({json: {skills: [current]}}));
  stale = true;
  await page.clock.runFor(1100);
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect.poll(() => selects).toEqual([{bot, scope: 'platform', catalog_id: current.id, revision: 1, replace: true}]);
  await settleFixtureRequests(page);
  stale = true;
  await page.clock.runFor(1100);
  const readsBeforeFocus = botSkillReads;
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect.poll(() => botSkillReads).toBeGreaterThan(readsBeforeFocus);
  await settleFixtureRequests(page);
  expect(selects).toHaveLength(1);
  // A newer published revision changes nothing until the owner chooses it.
  const newer = {...current, id: '40000000-0000-4000-8000-000000000003', revision: 2};
  await page.route('https://app.test/skills/catalog.json**', route => route.fulfill({json: {skills: [newer]}}));
  await page.clock.runFor(1100);
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  const update = page.locator('#chat-bot-skills').getByRole('button', {name: 'Update meeting-recap'});
  await expect(update).toHaveText('Update');
  expect(selects).toHaveLength(1);
  // The tab and the list say that the agent uses an older revision, and Update all uses the same action.
  const tabs = page.getByRole('tablist', {name: 'Agent settings'});
  await expect(tabs.getByRole('tab', {name: 'Skills, 1 skill has an update'})).toBeVisible();
  await expect(panel.locator('.agent-skill-updates')).toContainText('This agent uses an older revision of 1 skill: meeting-recap.');
  await panel.getByRole('button', {name: 'Update all'}).click();
  await expect.poll(() => selects[1]).toEqual({bot, scope: 'platform', catalog_id: newer.id, revision: 2, replace: true});
  await expect(update).toHaveCount(0);
  await expect(panel.locator('.agent-skill-updates')).toHaveCount(0);
  await expect(tabs.getByRole('tab', {name: 'Skills', exact: true})).toBeVisible();
  // ADR 0247: a hub revision is copied into the install first, then selected the same way.
  const pulled = {...current, id: '40000000-0000-4000-8000-000000000004', revision: 3};
  await page.route('https://app.test/skills/hub-copy', route => route.fulfill({json: {skill: pulled}}));
  await page.route('https://app.test/skills/catalog.json**', route => route.fulfill({json: {skills: [{...pulled, id: '', hub: true}]}}));
  await page.clock.runFor(1100);
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await update.click();
  await expect.poll(() => selects[2]).toEqual({bot, scope: 'platform', catalog_id: pulled.id, revision: 3, replace: true});
});

test('the bot panel removes a curated Hub skill through the catalog action', async ({page}) => {
  const skill = {name: 'meeting-recap', description: 'Summarize a meeting.',
    identifier: 'platform:40000000-0000-4000-8000-000000000001@1',
    source: 'platform', trust_level: 'verified'};
  let selected = true;
  await start(page, {chat: (action, body) => {
    if (action === 'bot_skills') return {json: selected ? [skill] : []};
    if (action === 'bot_skill_catalog_remove') {
      expect(body).toEqual({bot, name: 'meeting-recap'});
      selected = false;
      return {json: {}};
    }
    if (action === 'bot_skill_remove') throw new Error('Curated skill used the legacy removal action.');
  }});
  await openAgentSettings(page, 'Skills');
  const panel = page.getByRole('tabpanel', {name: /^Skills(?:,|$)/});
  // The skill's name opens its text in a pane beside the chat, with Copy (and closes the modal).
  await page.route('https://app.test/skills/text.json**', route => route.fulfill({json: {text: skillText('meeting-recap')}}));
  await panel.getByRole('button', {name: 'meeting-recap'}).click();
  const beside = page.locator('#panes').getByRole('article', {name: 'Pane: meeting-recap'});
  await expect(beside).toContainText('Platform skill');
  await expect(beside.getByLabel('meeting-recap, Markdown source')).toContainText('Synthetic meeting-recap steps.');
  await expect(beside.getByRole('button', {name: 'Copy the text of meeting-recap'})).toBeVisible();
  await expect(page.locator('#agent-settings')).toBeHidden();
  await openAgentSettings(page, 'Skills');
  await page.locator('#chat-bot-skills').getByRole('switch', {name: 'meeting-recap'}).click();
  await expect(panel.getByRole('switch', {name: 'meeting-recap', checked: true})).toHaveCount(0);
  expect(selected).toBe(false);
});
async function openSkills(page: Page) {
  await openAgentSettings(page, 'Skills');
  const section = page.locator('#chat-bot-skills').getByRole('region', {name: 'YOUR SKILLS'});
  await expect(section).toBeVisible();
  return section;
}

test('ADR 0202: Your skills creates, edits, selects, and deletes a personal skill', async ({page}) => {
  let selection: {name: string; description: string}[] = [];
  const chatCalls: [string, any][] = [];
  await start(page, {chat: (action, body) => {
    if (!action.startsWith('bot_personal') && action !== 'personal_skill_forget') return undefined;
    chatCalls.push([action, body]);
    if (action === 'bot_personal_skills') return {json: selection};
    if (action === 'bot_personal_select') { selection = [...selection, {name: body.name, description: body.description}]; return {json: selection.at(-1)}; }
    if (action === 'bot_personal_remove') { selection = selection.filter(item => item.name !== body.name); return {json: true}; }
    if (action === 'personal_skill_forget') { const before = selection.length; selection = selection.filter(item => item.name !== body.name); return {json: {removed: before - selection.length}}; }
  }});
  const calls = await routeSkills(page, {skills: [{name: 'meeting-notes', text: skillText('meeting-notes'), size: 120}]});
  const section = await openSkills(page);
  await expect(section).toContainText('meeting-notes');
  await expect(section).toContainText('Synthetic meeting-notes steps.');
  await expect(section).toContainText('1 of 32');
  // New skill: the form opens in a pane beside the chat, and the front matter name follows the typed name.
  await section.getByRole('button', {name: 'New skill'}).click();
  const panes = page.locator('#panes');
  const form = panes.getByRole('form', {name: 'New skill'});
  await expect(page.locator('#agent-settings')).toBeHidden();
  await expect(form.getByLabel('Name')).toBeFocused();
  await form.getByLabel('Name').fill('weekly-report');
  await expect(form.getByLabel('SKILL.md')).toHaveValue(/^---\nname: weekly-report\ndescription: /);
  await form.getByLabel('SKILL.md').fill('---\nname: other\ndescription: x\n---\nBody\n');
  await form.getByRole('button', {name: 'Save'}).click();
  await expect(panes.getByRole('alert')).toHaveText('The SKILL.md name is not weekly-report. Use one name.');
  await form.getByLabel('SKILL.md').fill(skillText('weekly-report'));
  // A new skill from the bot's drawer is preselected for this bot; the member can untick it.
  await expect(form.getByLabel('Use with this agent')).toBeChecked();
  await form.getByLabel('Use with this agent').uncheck();
  await form.getByRole('button', {name: 'Save'}).click();
  await expect(section.getByRole('status')).toHaveText('Saved weekly-report.');
  expect(calls.filter(call => call.route === 'save').at(-1)!.body).toEqual({name: 'weekly-report', text: skillText('weekly-report'), digest: '', source: 'panel'});
  expect(chatCalls.filter(([action]) => action === 'bot_personal_select')).toEqual([]);
  await expect(section).toContainText('2 of 32');
  // Close the modal to interact with the saved skill pane beside the chat.
  await page.keyboard.press('Escape');
  await expect(page.locator('#agent-settings')).toBeHidden();
  // The new skill's pane now shows the saved skill; its Edit opens the form there, and Cancel returns to the text.
  const beside = panes.getByRole('article', {name: 'Pane: weekly-report'});
  await expect(beside).toContainText('Your skill');
  await expect(beside.getByLabel('weekly-report, Markdown source')).toContainText('Synthetic weekly-report steps.');
  await beside.getByRole('button', {name: 'Edit weekly-report'}).click();
  await beside.getByRole('form', {name: 'Edit weekly-report'}).getByRole('button', {name: 'Cancel'}).click();
  await expect(beside.getByRole('button', {name: 'Download weekly-report'})).toBeVisible();
  // Edit sends the digest of the text the member read; a stale edit is refused plainly.
  await openAgentSettings(page, 'Skills');
  await section.getByRole('button', {name: 'Edit weekly-report'}).click();
  const edit = panes.getByRole('form', {name: 'Edit weekly-report'});
  await expect(page.locator('#agent-settings')).toBeHidden();
  await expect(edit.getByLabel('Name')).toHaveAttribute('readonly', '');
  await expect(edit.getByLabel('SKILL.md')).toBeFocused();
  await edit.getByLabel('SKILL.md').fill(skillText('weekly-report', 'Edited steps.'));
  await edit.getByRole('button', {name: 'Save'}).click();
  await expect(section.getByRole('status')).toHaveText('Saved weekly-report.');
  expect(calls.filter(call => call.route === 'save').at(-1)!.body.digest).toBe(skillText('weekly-report').length.toString(16).padStart(64, '0'));
  // Selection for this bot uses the chat action, not bot_authoring.
  await section.getByRole('listitem').filter({hasText: 'weekly-report'}).getByLabel('Use with this agent').check();
  await expect(section.getByRole('status')).toHaveText('This agent now uses weekly-report.');
  expect(chatCalls.find(([action]) => action === 'bot_personal_select')![1]).toEqual({bot, name: 'weekly-report', description: 'Synthetic weekly-report steps.'});
  // Delete asks first, then removes the skill from every bot.
  await section.getByRole('button', {name: 'Delete weekly-report'}).click();
  await expect(section.getByText('Delete weekly-report and all its files from your computer?')).toBeVisible();
  await section.getByRole('button', {name: 'Delete skill'}).click();
  await expect(section.getByRole('status')).toHaveText('Deleted weekly-report.');
  expect(calls.find(call => call.route === 'delete')!.body).toEqual({name: 'weekly-report', digest: skillText('weekly-report', 'Edited steps.').length.toString(16).padStart(64, '0')});
  expect(chatCalls.some(([action, body]) => action === 'personal_skill_forget' && body.name === 'weekly-report')).toBe(true);
  await expect(section.getByRole('listitem').filter({hasText: 'weekly-report'})).toHaveCount(0);
  await expect(section).toContainText('1 of 32');
});

test('ADR 0202: Your skills states its limits, a stopped computer, and an older image in plain words', async ({page}) => {
  const full = Array.from({length: 32}, (_, index) => ({name: `skill-${String(index).padStart(2, '0')}`, text: skillText(`skill-${index}`), size: 100}));
  full[0].size = 300 * 1024;
  await start(page);
  const calls = await routeSkills(page, {skills: full});
  const section = await openSkills(page);
  await expect(section).toContainText('32 of 32');
  await expect(section.getByRole('button', {name: 'New skill'})).toBeDisabled();
  await expect(section).toContainText('You have 32 skills. Delete one before you add another.');
  await expect(section.getByRole('listitem').filter({hasText: 'skill-00'})).toContainText('too large to use');
  await expect(section.getByRole('listitem').filter({hasText: 'skill-00'}).getByLabel('Use with this agent')).toBeDisabled();
  await expect(section.getByRole('button', {name: 'Edit skill-00'})).toBeDisabled();
  expect(calls.filter(call => call.route === 'save')).toEqual([]);
  // ADR 0269 order 5: the skills that the section read also show in the one list, off for this agent.
  await page.locator('#chat-bot-skills').getByRole('button', {name: 'All', exact: true}).click();
  await expect(page.locator('#chat-bot-skills').getByRole('switch', {name: 'skill-01'})).toHaveAttribute('aria-checked', 'false');
});

test('ADR 0269: Your skills offers no start control when the computer is off', async ({page}) => {
  await start(page);
  const status = {state: 'asleep', generation: null, upload: false, manage: false, skills: false};
  const calls = await routeSkills(page, {status});
  const section = await openSkills(page);
  await expect(section).toContainText('Your own skills not used here show when your computer is on.');
  await expect(section.getByRole('button', {name: 'Start computer'})).toHaveCount(0);
  expect(calls).toEqual([]);
});

test('ADR 0202: an image without workspace-skills-v1 hides Your skills', async ({page}) => {
  await start(page);
  const calls = await routeSkills(page, {status: {state: 'awake', generation: 3, upload: true, manage: true, skills: false}});
  await openAgentSettings(page, 'Skills');
  await expect(page.locator('#chat-bot-skills .skills')).toBeVisible();
  await expect(page.locator('#chat-bot-skills .personal-skills')).toHaveCount(0);
  expect(calls).toEqual([]);
});

test('ADR 0202: Your skills fits a phone with 44 px targets in each colour scheme', async ({page}) => {
  await page.setViewportSize({width: 390, height: 780});
  await start(page);
  await routeSkills(page, {skills: [{name: 'meeting-notes', text: skillText('meeting-notes'), size: 120}]});
  // On a phone the panel opens with the /skills command, as its control does.
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/skills');
  const section = page.locator('#chat-bot-skills').getByRole('region', {name: 'YOUR SKILLS'});
  await expect(section).toContainText('meeting-notes');
  for (const name of ['New skill', 'Refresh', 'Edit meeting-notes', 'Delete meeting-notes'])
    expect((await section.getByRole('button', {name}).boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect((await section.getByText('Use with this agent').boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)).toBe(false);
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const ratio = await section.locator('.skill-name').first().evaluate(element => {
      const parse = (css: string) => css.match(/\d+(\.\d+)?/g)!.slice(0, 4).map(Number);
      const linear = (value: number) => (value /= 255) <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
      const lum = ([r, g, b]: number[]) => 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
      let node: Element | null = element, background = [255, 255, 255];
      while (node) {
        const value = parse(getComputedStyle(node).backgroundColor);
        if (value.length < 4 || value[3] > 0) { background = value; break; }
        node = node.parentElement;
      }
      const [x, y] = [lum(parse(getComputedStyle(element).color)), lum(background)].sort((p, q) => q - p);
      return (x + 0.05) / (y + 0.05);
    });
    expect(ratio, theme).toBeGreaterThanOrEqual(4.5);
  }
});

/* ADR 0202 note 2026-10-21: the compact Skills tab lists the owner's personal selections. */
function personalChat(state: {selection: {name: string; description: string}[]; fail?: boolean}, log: [string, any][] = []) {
  return (action: string, body: any) => {
    if (!action.startsWith('bot_personal')) return undefined;
    log.push([action, body]);
    if (state.fail) return {status: 503, json: {}};
    if (action === 'bot_personal_skills') return {json: state.selection};
    if (action === 'bot_personal_remove') { state.selection = state.selection.filter(item => item.name !== body.name); return {json: true}; }
  };
}
async function compactSkills(page: Page) {
  await openAgentSettings(page, 'Skills');
  return page.getByRole('tabpanel', {name: /^Skills(?:,|$)/});
}

test('ADR 0269: the one list shows a selected personal skill without the computer and removes only the selection', async ({page}) => {
  const state = {selection: [{name: 'daily-brief', description: 'Synthetic daily brief.'}]};
  const log: [string, any][] = [];
  const stocks = {name: 'stocks', description: 'Quotes.', identifier: 'stocks', source: 'github', trust_level: 'trusted'};
  await start(page, {chat: (action, body) => action === 'skills' ? {json: [stocks]} : personalChat(state, log)(action, body)});
  const calls = await routeSkills(page, {status: {state: 'asleep', generation: null, upload: false, manage: false, skills: true}});
  const panel = await compactSkills(page);
  // The computer is off: the selection still shows, nothing starts it, and the count stays.
  const drawer = page.locator('#chat-bot-skills');
  await expect(drawer.locator('#chat-skill-attached')).toContainText('stocks');
  await expect(drawer.locator('.agent-skill').filter({hasText: 'daily-brief'})).toContainText('Yours');
  await drawer.getByRole('switch', {name: 'daily-brief'}).click();
  await expect(drawer.getByRole('switch', {name: 'daily-brief'})).toHaveCount(0);
  expect(log.filter(([action]) => action === 'bot_personal_remove')).toEqual([['bot_personal_remove', {bot, name: 'daily-brief'}]]);
  expect(calls.map(call => call.route)).toEqual([]);
});

test('ADR 0202: the compact Skills tab counts personal skills this bot does not use and opens Your skills', async ({page}) => {
  const state = {selection: [{name: 'daily-brief', description: 'Synthetic daily brief.'}]};
  await start(page, {chat: personalChat(state)});
  await routeSkills(page, {skills: ['daily-brief', 'weekly-report', 'meeting-notes'].map(name => ({name, text: skillText(name), size: 100}))});
  const panel = await compactSkills(page);
  await expect(page.locator('#chat-bot-skills').getByRole('region', {name: 'YOUR SKILLS'})).toContainText('weekly-report');
});

test('ADR 0202: a shared bot recipient sees no personal selections in the compact Skills tab', async ({page}) => {
  const shared = '30000000-0000-4000-8000-000000000009';
  const log: [string, any][] = [];
  const state = {selection: [{name: 'daily-brief', description: 'Synthetic daily brief.'}]};
  await start(page, {chat: (action, body) => {
    if (action === 'bots') return {json: [{id: shared, name: 'Shared research', default: true, shared: true, owner: 'another-member'}]};
    if (action === 'conversation_bot') return {json: {bot: shared, bot_version: shared, name: 'Shared research'}};
    return personalChat(state, log)(action, body);
  }});
  await routeSkills(page, {skills: [{name: 'weekly-report', text: skillText('weekly-report'), size: 100}]});
  const panel = await compactSkills(page);
  await expect(panel).toContainText("Only this agent's owner can change its skills.");
  await expect(panel).not.toContainText('daily-brief');
  expect(log).toEqual([]);
});

test('ADR 0202: a failed personal read keeps the other compact skills and says so', async ({page}) => {
  const stocks = {name: 'stocks', description: 'Quotes.', identifier: 'stocks', source: 'github', trust_level: 'trusted'};
  const state = {selection: [], fail: true};
  await start(page, {chat: (action, body) => action === 'skills' ? {json: [stocks]} : personalChat(state)(action, body)});
  await routeSkills(page, {skills: [{name: 'weekly-report', text: skillText('weekly-report'), size: 100}]});
  const panel = await compactSkills(page);
  await expect(panel.locator('#chat-skill-attached')).toContainText('stocks');
  await expect(panel).toContainText('Your own skills could not be loaded.');
});

test('ADR 0269: the Skills tab fits a phone without starting the computer', async ({page}) => {
  // The owner report: computer off, no personal selection, only a conversation skill.
  await page.setViewportSize({width: 390, height: 780});
  const stocks = {name: 'stocks', description: 'Quotes.', identifier: 'stocks', source: 'github', trust_level: 'trusted'};
  const state = {selection: [] as {name: string; description: string}[]};
  await start(page, {chat: (action, body) => {
    if (action === 'bots') return {json: [{id: bot, name: 'Inbox Triage', default: true}]};
    if (action === 'conversation_bot') return {json: {bot, bot_version: bot, name: 'Inbox Triage'}};
    return action === 'skills' ? {json: [stocks]} : personalChat(state)(action, body);
  }});
  const calls = await routeSkills(page, {status: {state: 'asleep', generation: null, upload: false, manage: false, skills: true}});
  await page.getByRole('button', {name: /^Agent menu/}).click();
  const panel = await compactSkills(page);
  const more = panel.getByRole('button', {name: 'All', exact: true});
  await more.scrollIntoViewIfNeeded();
  expect((await more.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)).toBe(false);
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    expect(await contrast(more), theme).toBeGreaterThanOrEqual(4.5);
  }
  const section = page.locator('#chat-bot-skills').getByRole('region', {name: 'YOUR SKILLS'});
  await expect(section).toBeVisible();
  await expect(section.getByRole('button', {name: 'Start computer'})).toHaveCount(0);
  // The tab never starts the computer by itself.
  expect(calls.map(call => call.route)).toEqual([]);
});

test('ADR 0202: /learn asks the bot for a draft and the command list offers it', async ({page}) => {
  const log: [string, any][] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: learnChat(log)});
  const calls = await routeSkills(page);
  await expect(page.locator('#chat-text')).toBeEnabled();
  await page.locator('#chat-text').fill('/le');
  await expect(page.getByRole('option', {name: /\/learn/})).toBeVisible();
  await typeAndSend(page, '/learn weekly report');
  await expect.poll(() => log.filter(([action]) => action === 'learn').length).toBe(1);
  expect(log.find(([action]) => action === 'learn')![1]).toEqual({conversation, request: expect.any(String), topic: 'weekly report'});
  await expect(page.locator('#chat-text')).toHaveValue('');
  await page.waitForTimeout(100);  // the command run ends after its request returns
  await typeAndSend(page, '/learn');
  await expect.poll(() => log.filter(([action]) => action === 'learn').length).toBe(2);
  expect(log.filter(([action]) => action === 'learn')[1][1].topic).toBe('');
  await expect(page.locator('#chat-text')).toHaveValue('');
  await expect(page.locator('#send-chat')).toBeDisabled();
  await page.waitForTimeout(100);  // the command run ends after its request returns
  await typeAndSend(page, '/learn ' + 'x'.repeat(201));
  await expect(page.getByText('Keep the /learn topic to 200 characters or fewer.').first()).toBeVisible();
  expect(log.filter(([action]) => action === 'learn').length).toBe(2);
  // A drafted skill is never saved without the member's Save.
  await expect(page.getByRole('region', {name: 'Skill draft weekly-report'})).toBeVisible();
  expect(calls.filter(call => call.route === 'save')).toEqual([]);
});

test('ADR 0202: the draft card shows the full text and only Save writes the skill', async ({page}) => {
  const log: [string, any][] = [];
  await start(page, {chat: learnChat(log)});
  const calls = await routeSkills(page);
  const card = page.getByRole('region', {name: 'Skill draft weekly-report'});
  await expect(card).toContainText('DRAFT SKILL · NOT SAVED');
  await expect(card.getByLabel('Full text of weekly-report')).toHaveText(skillText('weekly-report'));
  await page.waitForTimeout(300);
  expect(calls.filter(call => call.route === 'save')).toEqual([]);
  await card.getByRole('button', {name: 'Save'}).click();
  await expect(page.getByRole('region', {name: 'Skill draft'})).toContainText('Saved and added to Assistant.');
  expect(calls.filter(call => call.route === 'save').map(call => call.body)).toEqual([
    {name: 'weekly-report', text: skillText('weekly-report'), digest: '', source: 'learn'}]);
  expect(log.filter(([action]) => action === 'bot_personal_select')).toEqual([
    ['bot_personal_select', {bot, name: 'weekly-report', description: 'Synthetic weekly-report steps.'}]]);
  expect(log.filter(([action]) => action === 'learn_draft_close')).toEqual([['learn_draft_close', {conversation, draft: DRAFT}]]);
});

for (const [label, answer, message] of [
  ['the agent has 16 personal skills', {json: {refused: 'An agent can use at most 16 of your skills. Remove one first.'}},
    'Saved to your skills. It was not added to Assistant. An agent can use at most 16 of your skills. Remove one first.'],
  ['the selection fails', {status: 503, json: {}},
    'Saved to your skills, but it was not added to this agent. Choose Use with this agent in Skills.'],
] as const) {
  test(`ADR 0202: a saved draft says it was not added when ${label}`, async ({page}) => {
    const log: [string, any][] = [];
    const learn = learnChat(log);
    await start(page, {chat: (action, body) => {
      const value = learn(action, body);
      return action === 'bot_personal_select' ? answer : value;
    }});
    const calls = await routeSkills(page);
    await page.getByRole('region', {name: 'Skill draft weekly-report'}).getByRole('button', {name: 'Save'}).click();
    await expect(page.getByRole('region', {name: 'Skill draft'})).toContainText(message);
    expect(calls.filter(call => call.route === 'save').length).toBe(1);
    expect(log.filter(([action]) => action === 'bot_personal_select').length).toBe(1);
  });
}

test('ADR 0202: a draft saved in a shared bot conversation is not selected for that bot', async ({page}) => {
  const shared = '30000000-0000-4000-8000-000000000009';
  const log: [string, any][] = [];
  const learn = learnChat(log);
  await start(page, {chat: (action, body) => {
    if (action === 'bots') return {json: [{id: shared, name: 'Shared research', default: true, shared: true, owner: 'another-member'}]};
    if (action === 'conversation_bot') return {json: {bot: shared, bot_version: shared, name: 'Shared research'}};
    return learn(action, body);
  }});
  await routeSkills(page);
  await page.getByRole('region', {name: 'Skill draft weekly-report'}).getByRole('button', {name: 'Save'}).click();
  await expect(page.getByRole('region', {name: 'Skill draft'})).toContainText('Saved to your skills. Choose which agents use it in Skills.');
  expect(log.filter(([action]) => action === 'bot_personal_select')).toEqual([]);
});

test('ADR 0202: a new skill from the bot drawer is added to the bot, and a refusal keeps the save', async ({page}) => {
  let refuse = false;
  const chatCalls: [string, any][] = [];
  await start(page, {chat: (action, body) => {
    if (!action.startsWith('bot_personal')) return undefined;
    chatCalls.push([action, body]);
    if (action === 'bot_personal_select') return {json: refuse ? {refused: 'An agent can use at most 16 of your skills. Remove one first.'}
      : {name: body.name, description: body.description}};
    return {json: []};
  }});
  await routeSkills(page);
  const section = await openSkills(page);
  for (const name of ['daily-brief', 'weekly-report']) {
    await section.getByRole('button', {name: 'New skill'}).click();
    const form = page.locator('#panes').getByRole('form', {name: 'New skill'});
    await form.getByLabel('Name').fill(name);
    await form.getByLabel('SKILL.md').fill(skillText(name));
    await expect(form.getByLabel('Use with this agent')).toBeChecked();
    await form.getByRole('button', {name: 'Save'}).click();
    await expect(section.getByRole('status')).toHaveText(refuse
      ? 'Saved weekly-report. It was not added to Assistant. An agent can use at most 16 of your skills. Remove one first.'
      : 'Saved and added to Assistant.');
    refuse = true;
  }
  expect(chatCalls.filter(([action]) => action === 'bot_personal_select').map(([, body]) => body)).toEqual([
    {bot, name: 'daily-brief', description: 'Synthetic daily-brief steps.'},
    {bot, name: 'weekly-report', description: 'Synthetic weekly-report steps.'}]);
  await expect(section.getByRole('listitem').filter({hasText: 'weekly-report'})).toBeVisible();
});

test('ADR 0202: a draft with an existing name replaces it only after the member confirms', async ({page}) => {
  const log: [string, any][] = [];
  await start(page, {chat: learnChat(log, skillText('weekly-report', 'New steps.'))});
  const calls = await routeSkills(page, {skills: [{name: 'weekly-report', text: skillText('weekly-report'), size: 90}]});
  const card = page.getByRole('region', {name: 'Skill draft weekly-report'});
  await card.getByRole('button', {name: 'Save'}).click();
  await expect(card.getByRole('group', {name: 'Confirm replace'})).toContainText('You already have a skill named weekly-report.');
  expect(calls.filter(call => call.route === 'save')).toEqual([]);
  await card.getByRole('button', {name: 'Keep my skill'}).click();
  await card.getByRole('button', {name: 'Save'}).click();
  await card.getByRole('button', {name: 'Replace skill'}).click();
  await expect(page.getByRole('region', {name: 'Skill draft'})).toContainText('Saved and added to Assistant.');
  expect(calls.filter(call => call.route === 'save').map(call => call.body.digest))
    .toEqual([skillText('weekly-report').length.toString(16).padStart(64, '0')]);
});

test('ADR 0202: a failed list does not block Save, and an existing name still needs a confirm', async ({page}) => {
  const log: [string, any][] = [];
  await start(page, {chat: learnChat(log, skillText('weekly-report', 'New steps.'))});
  const calls = await routeSkills(page, {skills: [{name: 'weekly-report', text: skillText('weekly-report'), size: 90}]});
  await page.route('https://app.test/workspace/skills/list', route => route.fulfill({status: 404, body: ''}));
  const card = page.getByRole('region', {name: 'Skill draft weekly-report'});
  await card.getByRole('button', {name: 'Save', exact: true}).click();
  await expect(card.getByRole('group', {name: 'Confirm replace'})).toContainText('You already have a skill named weekly-report.');
  await card.getByRole('button', {name: 'Replace skill'}).click();
  await expect(page.getByRole('region', {name: 'Skill draft'})).toContainText('Saved and added to Assistant.');
  // The new save is refused as `exists`; only the confirmed replace names the current digest.
  expect(calls.filter(call => call.route === 'save').map(call => call.body.digest))
    .toEqual(['', skillText('weekly-report').length.toString(16).padStart(64, '0')]);
});

test('ADR 0202: a computer without workspace-skills-v1 offers a restart, not a Save that cannot work', async ({page}) => {
  const log: [string, any][] = [];
  const warnings: string[] = [];
  page.on('console', message => { if (message.type() === 'warning') warnings.push(message.text()); });
  await start(page, {chat: learnChat(log)});
  const status = {state: 'awake', generation: 3, upload: true, manage: true, skills: false};
  const calls = await routeSkills(page, {status});
  const card = page.getByRole('region', {name: 'Skill draft weekly-report'});
  const restart = card.getByRole('group', {name: 'Restart needed'});
  await expect(restart).toContainText('Personal skills need a computer restart. Open Manage computer under the computer screen, choose Restart computer, then save again.');
  await expect(card.getByRole('button', {name: 'Save', exact: true})).toHaveCount(0);
  await restart.getByRole('button', {name: 'Manage computer'}).click();
  // The restart lives under Manage computer in the panel's Computer tab, not in a drawer.
  await expect(page.locator('#manage-computer')).toHaveAttribute('open', '');
  await expect(page.locator('#manage-computer')).toBeInViewport();
  await expect(page.locator('#computers')).toBeHidden();
  expect(calls.filter(call => call.route === 'save')).toEqual([]);
  // After the restart the computer has the feature, and Save comes back.
  status.skills = true;
  await restart.getByRole('button', {name: 'Check again'}).click();
  await card.getByRole('button', {name: 'Save', exact: true}).click();
  await expect(page.getByRole('region', {name: 'Skill draft'})).toContainText('Saved and added to Assistant.');
  expect(calls.filter(call => call.route === 'save').length).toBe(1);
  expect(warnings.join('\n')).not.toContain('Synthetic');
});

for (const [label, reply, message, console] of [
  ['an edge 404 when the feature is gone', {status: 404, body: 'Skill change not confirmed. Refresh before trying again.'},
    'Personal skills need a computer restart.', 'skills/save failed: restart, HTTP 404, error no-skills-feature'],
  ['an edge 404 with the feature present', {status: 404, body: 'Skill change not confirmed. Refresh before trying again.'},
    'The change was not confirmed. Refresh before trying again.', 'skills/save failed: unconfirmed, HTTP 404'],
  ['a 501', {status: 501, body: ''}, 'Files could not reach your computer. Try again.', 'skills/save failed: unreachable, HTTP 501'],
  ['a 502 from the proxy', {status: 502, contentType: 'text/html', body: '<html>Bad gateway</html>'},
    'Files could not reach your computer. Try again.', 'skills/save failed: unreachable, HTTP 502'],
  ['a filter HTML 403 after the retry', {status: 403, contentType: 'text/html', body: '<html>Attention Required! | Cloudflare</html>'},
    'Your session or a security filter refused the save. Reload the page and try again.', 'skills/save failed: filter, HTTP 403, error html'],
  ['a 413', {status: 413, body: ''}, 'This skill is too large to send. SKILL.md can be at most 64 KiB.', 'skills/save failed: size, HTTP 413'],
  ['a 429', {status: 429, body: ''}, 'Files is busy with another change. Try again in a moment.', 'skills/save failed: busy, HTTP 429'],
] as const) {
  test(`ADR 0202: the draft card names the failure for ${label}`, async ({page}) => {
    const log: [string, any][] = [];
    const warnings: string[] = [];
    page.on('console', message => { if (message.type() === 'warning') warnings.push(message.text()); });
    await start(page, {chat: learnChat(log)});
    const status = {state: 'awake', generation: 3, upload: true, manage: true, skills: true};
    await routeSkills(page, {status});
    let saves = 0, authorizations = 0;
    await page.route('https://app.test/desktop/authorize', route => { authorizations += 1;
      return route.fulfill({json: {csrf: 'runtime-files-csrf', eligibility_pending: false}}); });
    await page.route('https://app.test/workspace/skills/save', route => {
      saves += 1;
      // The edge checks the image feature after the token; the status then reports it.
      if (label.includes('feature is gone')) status.skills = false;
      return route.fulfill(reply as any);
    });
    const card = page.getByRole('region', {name: 'Skill draft weekly-report'});
    await card.getByRole('button', {name: 'Save', exact: true}).click();
    await expect(card).toContainText(message);
    expect(saves).toBe(label.includes('403') ? 2 : 1);
    if (label.includes('403')) expect(authorizations).toBeGreaterThanOrEqual(2);
    await expect.poll(() => warnings.join('\n')).toContain(console);
    expect(warnings.join('\n')).not.toContain('weekly-report');
    await expect(page.getByRole('region', {name: 'Skill draft'})).not.toContainText('Saved and added to');
  });
}

test('ADR 0202: Cancel removes a draft and Edit opens it beside the chat without saving', async ({page}) => {
  const log: [string, any][] = [];
  await start(page, {chat: learnChat(log)});
  const calls = await routeSkills(page);
  const card = page.getByRole('region', {name: 'Skill draft weekly-report'});
  await card.getByRole('button', {name: 'Edit'}).click();
  const form = page.locator('#panes').getByRole('form', {name: 'New skill'});
  await expect(form.getByLabel('Name')).toHaveValue('weekly-report');
  await expect(form.getByLabel('SKILL.md')).toHaveValue(skillText('weekly-report'));
  expect(calls.filter(call => call.route === 'save')).toEqual([]);
  await form.getByRole('button', {name: 'Cancel'}).click();
  await card.getByRole('button', {name: 'Cancel'}).click();
  await expect(page.getByRole('region', {name: 'Skill draft'})).toContainText('Canceled. Nothing was saved.');
  expect(calls.filter(call => call.route === 'save')).toEqual([]);
  expect(log.filter(([action]) => action === 'learn_draft_close').length).toBe(1);
});

test('bot settings opens the right edit pane and its confirmation fits a narrow webview', async ({page}) => {
  await page.setViewportSize({width: 390, height: 680});
  const browserChoices: [string, boolean][] = [], spendChoices: (number | null)[] = [];
  await start(page, {chat: (action: string, body: any) => {
    if (action === 'bot_own_browser') { browserChoices.push([body.bot, body.on]); return {json: {id: bot, own_browser: body.on}}; }
    if (action === 'bot_job_spend') { spendChoices.push(body.micros); return {json: {id: bot, job_spend_micros: body.micros}}; }
    return action === 'bots' ? {json: [
      {id: bot, name: 'Research', instructions: 'Cite sources.', own_browser: browserChoices.at(-1)?.[1] === true,
        job_spend_micros: spendChoices.at(-1) ?? null},
    ]} : undefined;
  }});
  await page.getByRole('button', {name: /^Agent menu/}).click();
  await expect(page.locator('#agent-settings')).toBeVisible();
  await page.getByRole('tablist', {name: 'Agent settings'}).getByRole('tab', {name: 'Edit agent'}).click();
  const pane = page.getByRole('tabpanel', {name: 'Edit agent', exact: true});
  await expect(pane).toBeVisible();
  await expect(pane.getByRole('textbox', {name: 'Agent name'})).toHaveValue('Research');
  await expect(page.locator('#chat-bots')).toBeHidden();
  // The owner gives an agent its own browser here; it is off at first, and the text says what changes.
  const ownBrowser = pane.getByRole('checkbox', {name: 'Give this agent its own browser'});
  await expect(ownBrowser).not.toBeChecked();
  await expect(ownBrowser).toHaveAccessibleDescription('Does not wait for your other agents; no saved sign-ins.');
  await pane.locator('.bot-browser-field summary').click();
  await expect(pane.locator('.bot-browser-field')).toContainText('Watch agent does not show its pages.');
  await ownBrowser.click();
  await expect(ownBrowser).toBeChecked();
  // The switch waits in the draft for Save agent.
  expect(browserChoices).toEqual([]);
  await pane.getByRole('button', {name: 'Save agent'}).click();
  await expect(pane.locator('.bot-save-bar').getByRole('status')).toHaveText('Saved');
  expect(browserChoices).toEqual([[bot, true]]);
  // ADR 0316: the spend limit of each background job; the default is sent as null.
  const spend = pane.getByRole('combobox', {name: 'Spend limit for each background job'});
  await expect(spend.locator('option')).toHaveText(['$1 (default)', '$0.50', '$2', '$5', '$10', '$20']);
  await expect(spend).toHaveValue('');
  for (const [option, sent] of [['$5', 5_000_000], ['$1 (default)', null]] as const) {
    await spend.selectOption({label: option});
    await pane.getByRole('button', {name: 'Save agent'}).click();
    await expect(pane.locator('.bot-save-bar').getByRole('status')).toHaveText('Saved');
    expect(spendChoices.at(-1)).toBe(sent);
    await expect(spend.locator('option:checked')).toHaveText(option);
  }
  expect(spendChoices).toHaveLength(2);
  expect(browserChoices).toHaveLength(1);
  await pane.locator('.bot-danger-zone summary').click();
  await pane.locator('.bot-danger-zone button').click();
  const confirm = page.getByRole('dialog', {name: 'Delete Research?'});
  await expect(confirm).toContainText('Delete Research?');
  const bounds = (await confirm.boundingBox())!;
  expect(bounds.x).toBeGreaterThanOrEqual(0);
  expect(bounds.x + bounds.width).toBeLessThanOrEqual(390);
  await confirm.getByRole('button', {name: 'Keep agent'}).click();
  await expect(confirm).toHaveCount(0);
});

// ADR 0133, 2026-10-11: a private routine that posts to a room waits for its owner's approval.
function relayChat(decisions: any[]) {
  const schedule = '90000000-0000-4000-8000-000000000001';
  const room = {name: 'TEST', state: 'approval', reason: null, members: ['Sam Rivera', 'synthetic2'], digest: 'c'.repeat(64), posted_count: 0};
  let current: any = {id: schedule, prompt: 'Run the date command and give its output.', due: '2026-10-11T12:05:00Z',
    every_seconds: 300, room};
  const chat = (action: string, body: any) => {
    if (action === 'history_page') return {json: {turns: [{message: '00000000-0000-4000-8000-000000000001', cursor: 1,
      run: '10000000-0000-4000-8000-000000000001', text: 'every 5 minutes run date and post it in the TEST room',
      chunks: ['Every 5 minutes I will run date and post the output in TEST, once you approve below.'],
      state: 'completed', outcome: 'completed',
      // ADR 0230 slice 8: a private turn sets the routine up with cronjob_manage, which answers job_id.
      // A long prompt cuts the step's text before its room; the card comes from `routine`.
      actions: [{type: 'tool_result', round: 1, name: 'cronjob_manage', origin: 'host-observed', truncated: true, routine: schedule,
        text: JSON.stringify({success: true, job_id: schedule, prompt: 'x'.repeat(1100), room: {name: 'TEST'}}).slice(0, 1024)}]}],
      next_before: null}};
    if (action === 'schedules') return {json: current ? [current] : []};
    if (action === 'rooms') return {json: [{id: 'r1', name: 'TEST'}]};
    if (action === 'schedule_room') {
      decisions.push(body);
      current = body.decision === 'approve' ? {...current, room: {...room, state: 'active', digest: undefined}} : null;
      return {json: body.decision === 'approve' ? {approved: true} : {state: 'ended'}};
    }
    return undefined;
  };
  return {schedule, chat};
}

test('a routine posting to a room shows what runs, how often, and who reads it, and runs only after approval', async ({page}) => {
  const decisions: any[] = [];
  const {schedule, chat} = relayChat(decisions);
  await start(page, {chat});
  const card = page.locator('#chat-history').getByRole('group', {name: 'Routine posting to TEST'});
  await expect(card).toContainText('Every 5 min · posts to TEST · Waiting for your approval');
  await expect(card.locator('.routine-room-prompt')).toHaveText('Run the date command and give its output.');
  await expect(card).toContainText('Everyone in TEST sees it: Sam Rivera, synthetic2.');
  await expect(card).toContainText('Nothing runs until you approve.');
  await expect(card.getByRole('button', {name: 'Decline'})).toBeVisible();
  // The routine's turn has its card, not a Share control beside it.
  await expect(page.locator('#chat-history .room-share')).toHaveCount(0);
  if (process.env.ROUTINE_ROOM_SCREENSHOT) await card.screenshot({path: process.env.ROUTINE_ROOM_SCREENSHOT + '-approval.png'});
  await card.getByRole('button', {name: 'Approve'}).click();
  await expect.poll(() => decisions[0]).toEqual({conversation: expect.any(String), schedule, decision: 'approve', digest: 'c'.repeat(64)});
  await expect(card).toContainText('posts to TEST · Approved');
  await expect(card).toContainText('Everyone in TEST sees it: Sam Rivera, synthetic2.');
  if (process.env.ROUTINE_ROOM_SCREENSHOT) await card.screenshot({path: process.env.ROUTINE_ROOM_SCREENSHOT + '-approved.png'});
  // The Routines tab in the Agent settings modal shows the same state.
  await openAgentSettings(page, 'Routines');
  await expect(page.locator('#chat-schedules .routine-room-approval')).toContainText('posts to TEST · Approved');
  // The room note sits below the schedule line, not on top of it.
  const when = await page.locator('#chat-schedules .routine-when').boundingBox();
  const note = await page.locator('#chat-schedules .routine-room-approval').boundingBox();
  expect(note!.y).toBeGreaterThanOrEqual(when!.y + when!.height - 1);
  await page.keyboard.press('Escape');
  await card.getByRole('button', {name: 'Cancel routine'}).click();
  await expect.poll(() => decisions[1]).toEqual({conversation: expect.any(String), schedule, decision: 'cancel'});
  await expect(page.locator('#chat-history')).toContainText('This routine was declined or canceled.');
});

test('the routine cards of one conversation share one schedules read', async ({page}) => {
  // Three cards on mount make one read between them, not one each.
  const ids = [1, 2, 3].map(n => `9000000${n}-0000-4000-8000-000000000001`);
  const room = {name: 'TEST', state: 'approval', reason: null, members: ['Sam Rivera'], digest: 'c'.repeat(64), posted_count: 0};
  let reads = 0;
  await start(page, {chat: action => {
    if (action === 'history_page') return {json: {turns: ids.map((id, index) => ({
      message: `0000000${index + 1}-0000-4000-8000-000000000001`, cursor: index + 1,
      run: `1000000${index + 1}-0000-4000-8000-000000000001`, text: `routine ${index + 1}`, chunks: ['Approve below.'],
      state: 'completed', outcome: 'completed',
      actions: [{type: 'tool_result', round: 1, name: 'schedule.propose', origin: 'host-observed',
        text: JSON.stringify({id, state: 'pending', room: {name: 'TEST', members: room.members, state: 'approval'}})}]})),
      next_before: null}};
    if (action === 'schedules') {
      reads += 1;
      return {json: ids.map(id => ({id, prompt: `Prompt ${id}`, due: '2026-10-11T12:05:00Z', every_seconds: 300, room}))};
    }
    return undefined;
  }});
  await expect(page.locator('#chat-history').getByRole('group', {name: 'Routine posting to TEST'})).toHaveCount(3);
  // The conversation's own read and the cards' shared one.
  expect(reads).toBeLessThanOrEqual(2);
});

test('declining a routine posting to a room ends it', async ({page}) => {
  const decisions: any[] = [];
  const {schedule, chat} = relayChat(decisions);
  await start(page, {chat});
  const card = page.locator('#chat-history').getByRole('group', {name: 'Routine posting to TEST'});
  await card.getByRole('button', {name: 'Decline'}).click();
  await expect.poll(() => decisions[0]).toEqual({conversation: expect.any(String), schedule, decision: 'cancel'});
  await expect(page.locator('#chat-history')).toContainText('This routine was declined or canceled.');
});

// The owner's report (2026-10-18): at large text Routines was left a few pixels. Routines keeps a usable
// height. The owner (2026-10-19): the bot panel no longer repeats what activity viewers see.
test('at the largest text Routines keeps a usable height and the panel has no Activity viewer notice', async ({page}) => {
  for (const height of [900, 700]) {
    await page.setViewportSize({width: 1440, height});
    const data = bootstrap() as any;
    data.member.appearance = {...data.member.appearance, text_size: 140};
    data.shell.activity_notice = {presence: true, retention_days: 7, shared: ['Whether you are active'], not_shared: ['Your messages']};
    const routines = Array.from({length: 6}, (_, index) => ({id: `routine-${index}`,
      prompt: `Review project update ${index}`, due: '2026-10-03T14:00:00Z', every_seconds: 86400}));
    await start(page, {data, chat: action => action === 'schedules' ? {json: routines} : undefined});
    await expect(page.locator('html')).toHaveAttribute('data-text-size', '140');
    // Routines live inside the Agent settings modal.
    await openAgentSettings(page, 'Routines');
    const schedules = page.locator('#chat-schedules');
    await expect(schedules.locator('.chat-schedule')).toHaveCount(6);
    await expect(page.locator('#agent-settings')).not.toContainText('Shared with activity viewers');
    const sizes = await page.evaluate(() => {
      const modal = document.querySelector('#agent-settings .agent-main')!.getBoundingClientRect();
      const list = document.getElementById('chat-schedules')!.getBoundingClientRect();
      return {list: Math.max(0, Math.min(list.bottom, modal.bottom) - Math.max(list.top, modal.top)), rem: parseFloat(getComputedStyle(document.documentElement).fontSize)};
    });
    expect(sizes.list, `routines at height ${height}`).toBeGreaterThanOrEqual(10 * sizes.rem);
    await page.unrouteAll({behavior: 'ignoreErrors'});
  }
});

test('the Agent settings modal keeps Edit agent, Routines, and Skills in tabs while Computer stays in the panel', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 700});
  const routines = Array.from({length: 80}, (_, index) => ({id: `routine-${index}`,
    prompt: `Review project update ${index}`, due: '2026-10-03T14:00:00Z', every_seconds: 86400}));
  const skill = {name: 'newspaper', description: 'Read news.', identifier: 'skills/news/newspaper',
    source: 'github', trust_level: 'trusted'};
  await start(page, {chat: action => action === 'schedules' ? {json: routines}
    : action === 'skills' ? {json: [skill]} : undefined});
  // Computer stays visible in the side panel by default (without redundant Settings button).
  await expect(page.locator('#panel #computer')).toBeVisible();
  await expect(page.locator('#panel #open-settings')).toHaveCount(0);
  const modal = await openAgentSettings(page, 'Edit agent');
  const views = modal.getByRole('tablist', {name: 'Agent settings'});
  const skills = page.locator('#chat-bot-skills');
  const schedules = page.locator('#chat-schedules');
  await expect(views.getByRole('tab')).toHaveText(['Edit agent', 'Routines', 'Skills']);
  await expect(views.getByRole('tab', {name: 'Edit agent'})).toHaveAttribute('aria-selected', 'true');
  await expect(schedules).toBeHidden();
  await views.getByRole('tab', {name: 'Routines'}).click();
  await expect(schedules.locator('.chat-schedule')).toHaveCount(80);
  await expect(skills).toBeHidden();
  const main = modal.locator('.agent-main');
  expect(await main.evaluate(element => {
    element.scrollTop = element.scrollHeight;
    return element.scrollTop;
  })).toBeGreaterThan(0);
  await expect(views).toBeInViewport();
  await views.getByRole('tab', {name: 'Skills'}).click();
  await expect(skills.locator('.agent-skills')).toBeInViewport();
  await expect(schedules).toBeHidden();
  await page.setViewportSize({width: 390, height: 680});
  await expect(views).toBeInViewport();
  await expect(skills.locator('.agent-skills')).toBeInViewport();
});

test('every scheme keeps chat and bot navigation in the viewport', async ({page}) => {
  for (const theme of ['dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast'] as const) {
    const data = bootstrap();
    data.member.appearance = {theme, layout: 'workspace', url: '/account/appearance'};
    for (const width of [1280, 375]) {
      await page.setViewportSize({width, height: 780});
      await start(page, {data});
      await expect(page.locator('#chat-history')).toBeVisible();
      // A phone reaches the rail from the bottom tabs (ADR 0178).
      await expect(page.locator(width < 700 ? '#phone-tabs' : '#navigation-rail')).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      const ratios = await page.evaluate(() => {
        const style = getComputedStyle(document.documentElement);
        const luminance = (name: string) => {
          const hex = style.getPropertyValue(name).trim();
          const channels = [1, 3, 5].map(start => parseInt(hex.slice(start, start + 2), 16) / 255)
            .map(value => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
          return channels[0] * 0.2126 + channels[1] * 0.7152 + channels[2] * 0.0722;
        };
        const contrast = (a: string, b: string) => {
          const values = [luminance(a), luminance(b)].sort((x, y) => x - y);
          return (values[1] + 0.05) / (values[0] + 0.05);
        };
        return [contrast('--text', '--bg'), contrast('--muted', '--rail'),
          contrast('--faint', '--rail'), contrast('--accent', '--bubble')];
      });
      for (const ratio of ratios) expect(ratio).toBeGreaterThanOrEqual(4.5);
    }
  }
});

test('the header shows the company logo and Admin uses the Security tab without a duplicate Overview link', async ({page}) => {
  const data = bootstrap() as any;
  data.member.logo_url = '/company/logo?v=abc';
  data.shell.company_tabs = ['overview', 'security'];
  data.snapshots.company = {company: 'Fixture Company', viewer: 'Alice Admin', email: 'alice@example.com',
    role: 'Security administrator', teams: [], model: null, connectors: null, network: null, people: null,
    security: '/company/security/', logo: '/company/logo?v=abc', logo_manage: '/company/security/#logo'};
  data.snapshots.security = {api: '/company/security/api/'};
  await start(page, {data, hash: `#conversation=${conversation}&drawer=settings&tab=overview`});
  await expect(page.locator('.console-top img.company-logo')).toHaveAttribute('src', '/company/logo?v=abc');
  await expect(page.locator('#overview-head img.overview-logo')).toBeVisible();
  await page.getByRole('tab', {name: 'Security'}).click();
  await expect(page.locator('#settings-security-tab')).toBeVisible();
  await page.getByRole('tab', {name: 'Overview'}).click();
  await page.getByRole('link', {name: 'Change logo'}).click();
  await expect(page.locator('#settings-security-tab')).toBeVisible();
  await expect(page.locator('#company-security-view #logo')).toContainText('Company logo');
  await expect(page.locator('#company-security-view')).not.toContainText('Back to your workspace');
  expect(page.url()).not.toContain('/company/security/');
  expect(page.url()).toContain('section=branding');
});

test('the Admin Security tab keeps its section in the hash and Back returns to its overview', async ({page}) => {
  const data = bootstrap() as any;
  data.shell.company_tabs = ['overview', 'groups', 'security'];
  data.snapshots.security = {api: '/company/security/api/'};
  // docs/editions.md: an open section, so the case runs in both editions.
  await start(page, {data, hash: `#conversation=${conversation}&drawer=settings&tab=security&section=branding`});
  const view = page.locator('#company-security-view');
  await expect(view.locator('#security-section-title')).toHaveText('Branding');
  await expect(view.locator('#logo')).toBeVisible();
  await expect(view.locator('#domains')).toHaveCount(0);
  expect(page.url()).toContain('tab=security&section=branding');
  await view.getByRole('button', {name: '← Back'}).click();
  await expect(view.locator('#security-row-branding')).toBeFocused();
  expect(page.url()).not.toContain('section=');
  await view.locator('#security-row-sign-in').click();
  await expect(view.locator('#security-section-title')).toBeFocused();
  expect(page.url()).toContain('drawer=settings&tab=security');
  expect(page.url()).toContain('section=sign-in');
  // Escape in a section returns to the overview and leaves Admin open.
  await page.keyboard.press('Escape');
  await expect(view.locator('#security-row-sign-in')).toBeFocused();
  await expect(page.locator('#settings')).toBeVisible();
  // Another tab drops the section from the address.
  await view.locator('#security-row-sign-in').click();
  await page.getByRole('tab', {name: 'Overview'}).click();
  await expect.poll(() => page.url()).not.toContain('section=');
});

test('drawers follow the hash route and close with Escape without losing the conversation', async ({page}) => {
  await start(page, {hash: `#conversation=${conversation}&drawer=settings&tab=groups`});
  await expect(page.locator('#settings')).toBeVisible();
  await expect(page.locator('#settings-groups-tab')).toBeVisible();
  await expect(page.locator('#company-groups-view')).toContainText('Engineering');
  await expect(page.getByText('Question 1', {exact: true})).toBeAttached();
  expect(page.url()).toContain('drawer=settings');
  await page.keyboard.press('Escape');
  await expect(page.locator('#settings')).toBeHidden();
  expect(page.url()).toContain('conversation=' + conversation);
  expect(page.url()).not.toContain('drawer=');
  await openAccount(page);
  await expect(page.locator('#account')).toBeVisible();
  await expect(page.locator('#account')).toContainText('alice@example.com');
  await expect(page.locator('#navigation-rail a[aria-label="Download app"]')).toHaveCount(0);
  await expect(page.locator('#navigation-rail #computers-button')).toHaveCount(0);
  await expect(page.locator('#account form.signout input[name=csrfmiddlewaretoken]')).toHaveValue('page-csrf');
  // The desktop app and What's new are on the Help and about page. docs/editions.md (amendment of 2026-11-26): the
  // desktop app is an extension's entry of the page's slot, which an extension's shell offers.
  await page.locator('#account-row-help').click();
  await expect(page.locator('#account-page-help').getByRole('link', {name: /What's new/})).toHaveAttribute('href', '/updates/?client=standalone');
  await page.locator('#scrim').click({position: {x: 40, y: 300}});
  await expect(page.locator('#account')).toBeHidden();
  // The owner (2026-11-02): the Dezk mark in the top bar opens Help and about.
  await page.getByRole('button', {name: 'About Dezk'}).click();
  await expect(page.locator('#account-page-help')).toBeVisible();
});

test('reset warns before sending and retries one command after an uncertain reply', async ({page}) => {
  const data = bootstrap();
  data.account.vm_recovery_url = '/workspace/recover';
  await start(page, {data});
  const sent: any[] = [];
  await page.route('https://app.test/workspace/recover', async route => {
    sent.push(route.request().postDataJSON());
    if (sent.length === 1) return route.fulfill({status: 503, json: {error: 'Outcome unconfirmed.'}});
    return route.fulfill({json: {status: 'completed', mode: 'reset', command: sent[0].command}});
  });
  // ADR 0231: the computer view says what the next start's system update changes.
  await page.route('https://app.test/desktop/api/computer', route => route.fulfill(
    {json: {state: 'asleep', mode: null, system_update: {status: 'pending', command: null}}}));
  // Status and maintenance are under Manage computer in the panel's Computer tab.
  await page.locator('#manage-computer > summary').click();
  await expect(page.locator('#manage-computer')).toContainText('The cloud computer your agents work in.');
  await expect(page.locator('#manage-computer .system-update')).toContainText('will be updated the next time it starts');
  await page.getByRole('button', {name: 'Reset computer'}).click();
  await expect(page.locator('#vm-recovery')).toContainText('erases the computer’s files');
  const action = page.getByRole('button', {name: 'Erase and reinstall computer'});
  await expect(action).toBeDisabled();
  await expect(action).toHaveClass(/\bdanger\b/);
  // Cancel backs out without sending anything.
  await page.locator('#vm-recovery').getByRole('button', {name: 'Cancel'}).click();
  await expect(action).toHaveCount(0);
  expect(sent).toHaveLength(0);
  await page.getByRole('button', {name: 'Reset computer'}).click();
  await page.locator('#vm-recovery-confirm').fill('RESET');
  await action.click();
  await expect(page.locator('#vm-recovery')).toContainText('Outcome unconfirmed.');
  await page.getByRole('button', {name: 'Retry same request'}).click();
  await expect(page.locator('#vm-recovery')).toContainText('Computer reset.');
  expect(sent).toHaveLength(2);
  expect(sent[0]).toEqual(sent[1]);
  expect(sent[0].confirmation).toBe('RESET');
  expect(sent[0]).not.toHaveProperty('workspace');
});

test('an unknown drawer or a drawer the member lacks opens nothing', async ({page}) => {
  const data = bootstrap();
  (data.shell as any).settings = false; (data.shell as any).company_tabs = [];
  await start(page, {data, hash: '#drawer=settings'});
  await expect(page.locator('#chat-status')).toBeAttached();
  await expect(page.locator('#settings')).toHaveCount(0);
  await expect(page.locator('.drawer:not([hidden])')).toHaveCount(0);
});

test('a signed-out bootstrap goes to sign-in, and a failed one offers a retry', async ({page}) => {
  await start(page, {status: 401, data: {error: 'signed-out', login_url: '/accounts/login/'}});
  await expect(page).toHaveURL(/\/accounts\/login\/$/);
  const other = await page.context().newPage();
  await start(other, {status: 500, data: {}});
  await expect(other.getByRole('alert')).toContainText('could not be loaded');
  await expect(other.getByRole('button', {name: 'Try again'})).toBeVisible();
});

test('the standalone shell fits a phone and a signed-out chat shows recovery', async ({page}) => {
  await page.setViewportSize({width: 375, height: 812});
  // Two minutes before an idle sign-out the page asks; Stay signed in reports activity.
  let remaining = 100;
  const kept: string[] = [];
  let releaseWarning!: () => void;
  const limits = new Promise<void>(resolve => { releaseWarning = resolve; });
  await page.route('https://app.test/api/session/limits', async route => {
    await limits;
    return route.fulfill({json: {idle_limit: 28800, idle_remaining: remaining, maximum_remaining: 500000}});
  });
  await page.route('https://app.test/api/session/activity', route => {
    kept.push(route.request().method());
    remaining = 28800;
    return route.fulfill({json: {idle_limit: 28800, idle_remaining: remaining, maximum_remaining: 500000}});
  });
  await vmFiles(page, {'': [vmEntry('Report.md')]});
  await start(page, {files: true, hash: '#conversation=' + conversation + '&pane=files'});
  const back = page.getByRole('article', {name: 'Pane: Files'}).getByRole('button', {name: '← Back to the chat'});
  await expect(back).toBeFocused();
  releaseWarning();
  const warning = page.getByRole('alertdialog', {name: 'Are you still there?'});
  await expect(warning).toContainText("You'll be signed out in 2 minutes because of inactivity.");
  await expect(warning.getByRole('button', {name: 'Stay signed in'})).toBeFocused();
  await warning.getByRole('button', {name: 'Stay signed in'}).click();
  await expect(warning).toBeHidden();
  expect(kept).toEqual(['POST']);
  await expect(back).toBeFocused();
  await back.click();
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.locator('#open-navigation').click();
  await expect(page.locator('#mobile-navigation')).toBeVisible();
  await page.locator('#close-navigation').click();
  await expect(page.locator('#mobile-navigation')).toBeHidden();
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform-signed-out', {detail: {reason: 'idle'}})));
  await expect(page.getByText('Your sign-in has ended.')).toBeVisible();
  await expect(page.getByText('You were signed out because you were inactive.')).toBeVisible();
});

test('an alert link opens its conversation once it resolves for this member', async ({page}) => {
  const data = bootstrap();
  (data.shell as any).alerts = true;
  const resolved: string[] = [];
  let histories = 0, settled = 0, streamed = false;
  await page.route('https://app.test/api/alerts/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/alerts/history') { histories++; return route.fulfill({json: {events: [], before: null, unread: 0}}); }
    resolved.push(path);
    return route.fulfill({json: {conversation, kind: 'turn-finished'}});
  });
  // The stream says notices arrive and then that the member's rows changed.
  const requests = await start(page, {data, hash: '?client=standalone&alert=40000000-0000-4000-8000-000000000001',
    chat: async action => {
      if (action !== 'stream_page') return undefined;
      if (streamed) return {status: 503};
      streamed = true;
      // The page's own first reads end before the change arrives.
      await expect.poll(() => histories).toBeGreaterThan(0);
      await new Promise(resolve => setTimeout(resolve, 500));
      settled = histories;
      return {before: ': push\n\n', sse: {turns: [], next_before: null}, after: ': changed\n\n'};
    }});
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  expect(resolved).toEqual(['/api/alerts/40000000-0000-4000-8000-000000000001']);
  // The alerts list reads again at once, not after its ten-second poll.
  await expect.poll(() => settled).toBeGreaterThan(0);
  await expect.poll(() => histories, {timeout: 3000}).toBe(settled + 1);
  expect(page.url()).toBe(`https://app.test/?client=standalone#conversation=${conversation}`);
  expect(requests).not.toContain('create');
});

test('an alert that does not resolve drops the link and opens the page', async ({page}) => {
  const data = bootstrap();
  (data.shell as any).alerts = true;
  await page.route('https://app.test/api/alerts/**', route => route.fulfill({status: 404, json: {}}));
  await start(page, {data, hash: '?alert=40000000-0000-4000-8000-000000000001'});
  await expect(page.locator('#tenant-pill')).toHaveText('Fixture Company');
  expect(page.url()).not.toContain('alert=');
});

test('the account drawer turns alerts on after a click and sends only the device and subscription', async ({page}) => {
  await page.addInitScript(() => {
    const subscription = {toJSON: () => ({endpoint: 'https://fcm.googleapis.com/fcm/send/x', keys: {p256dh: 'p', auth: 'a'}}),
      unsubscribe: async () => true};
    let current: unknown = null;
    const registration = {pushManager: {getSubscription: async () => current,
      subscribe: async (options: any) => { (window as any).subscribeOptions = options; current = subscription; return subscription; }}};
    Object.defineProperty(navigator, 'serviceWorker', {value: {register: async (url: string, options: unknown) => {
      (window as any).registered = [url, options]; return registration; }, ready: Promise.resolve(registration),
      getRegistration: async () => registration}});
    (window as any).PushManager = function () {};
    let permission = 'default';
    (window as any).Notification = {get permission() { return permission; },
      requestPermission: async () => { (window as any).asked = true; permission = 'granted'; return permission; }};
  });
  const data = bootstrap();
  (data.shell as any).alerts = true;
  const posted: any[] = [];
  await page.route('https://app.test/api/alerts/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/alerts/history') return route.fulfill({json: {events: [], before: null, unread: 0}});
    if (path === '/api/alerts/key') return route.fulfill({json: {public_key: 'BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8'}});
    posted.push({path, body: route.request().postDataJSON(), csrf: route.request().headers()['x-csrftoken']});
    return route.fulfill({json: {registered: true}});
  });
  await start(page, {data});
  expect(await page.evaluate(() => (window as any).asked)).toBeUndefined();
  await openAccount(page);
  await page.locator('#account-row-notifications').click();
  await page.getByRole('button', {name: 'Turn on alerts'}).click();
  await expect(page.locator('#alerts-settings [role=status]')).toContainText('Alerts are on');
  expect(await page.evaluate(() => (window as any).registered)).toEqual(['/sw.js', {scope: '/'}]);
  expect(await page.evaluate(() => (window as any).subscribeOptions.userVisibleOnly)).toBe(true);
  expect(posted).toHaveLength(1);
  expect(posted[0].path).toBe('/api/alerts/subscribe');
  expect(Object.keys(posted[0].body).sort()).toEqual(['device', 'subscription']);
  expect(posted[0].body.subscription).toEqual({endpoint: 'https://fcm.googleapis.com/fcm/send/x', keys: {p256dh: 'p', auth: 'a'}});
  expect(posted[0].csrf).toBe('page-csrf');
  await page.getByRole('button', {name: 'Turn off alerts on this device'}).click();
  await expect(page.locator('#alerts-settings [role=status]')).toContainText('off on this device');
  expect(posted[1].path).toBe('/api/alerts/unsubscribe');
  expect(posted[1].body).toEqual({device: posted[0].body.device});
});

test('a reconnect alert opens the Connections drawer', async ({page}) => {
  const data = bootstrap();
  (data.shell as any).alerts = true;
  await page.route('https://app.test/api/alerts/**', route => route.fulfill({json: {conversation: null, kind: 'reconnect-required'}}));
  await start(page, {data, hash: '?alert=40000000-0000-4000-8000-000000000002'});
  await expect(page.locator('#connectors')).toBeVisible();
  // The chat controller may restore the last conversation into the same hash
  // before or after the alert route lands; the drawer is what the alert opens.
  expect(new URLSearchParams(new URL(page.url()).hash.slice(1)).get('drawer')).toBe('connectors');
  expect(page.url()).not.toContain('alert=');
});

test('opening a bot notification shows its full Markdown in Alerts', async ({page}) => {
  const data = bootstrap();
  (data.shell as any).alerts = true;
  const event = '40000000-0000-4000-8000-000000000005';
  await page.route('https://app.test/api/alerts/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/alerts/history') return route.fulfill({json: {before: null, unread: 0,
      events: [{event, kind: 'bot-requested', conversation, created: 1000000, text: 'Report ready',
        markdown: '# Full report\n\n**Ready**', severity: 'info', read: true}]}});
    return route.fulfill({json: {conversation, kind: 'bot-requested'}});
  });
  await start(page, {data, hash: '?alert=' + event});
  await expect(page.locator('#alerts')).toBeVisible();
  await expect(page.locator('#alert-history .h')).toHaveText('Full report');
  await expect(page.locator('#alert-history strong').filter({hasText: 'Ready'})).toBeVisible();
  await expect(page.locator('#alert-history').getByRole('link', {name: 'Assistant'})).toHaveAttribute('href', '/#conversation=' + conversation);
  // The address changes after the drawer renders; wait for it rather than reading it at once.
  await expect.poll(() => new URLSearchParams(new URL(page.url()).hash.slice(1)).get('drawer')).toBe('alerts');
  await expect.poll(() => page.url()).not.toContain('?alert=');
  await page.locator('#alert-history').getByRole('link', {name: 'Assistant'}).click();
  await expect(page.locator('#alerts')).toBeHidden();
  await expect.poll(() => new URL(page.url()).hash).toContain('conversation=' + conversation);
});

test('clarification history shows the bounded question and guides older generic alerts to chat', async ({page}) => {
  const data = bootstrap();
  (data.shell as any).alerts = true;
  await page.route('https://app.test/api/alerts/**', route => route.fulfill({json: {before: null, unread: 2,
    events: [
      {event: '40000000-0000-4000-8000-000000000006', kind: 'clarification-required', conversation,
        created: 1000001, text: 'Which Alex should I invite?', markdown: null, severity: 'info', read: false},
      {event: '40000000-0000-4000-8000-000000000007', kind: 'clarification-required', conversation,
        created: 1000000, text: null, markdown: null, severity: 'info', read: false},
    ]}}));
  await start(page, {data});
  await page.locator('#alerts-button').click();
  const history = page.locator('#alert-history');
  await expect(history).toContainText('Which Alex should I invite?');
  await expect(history).toContainText('Open the conversation to read and answer the agent’s question.');
  await expect(history.getByRole('link', {name: 'Assistant'})).toHaveCount(2);
});

test('alert history filters severity and unread state across older pages', async ({page}) => {
  const data = bootstrap();
  (data.shell as any).alerts = true;
  data.member.appearance.theme = 'contrast';
  const row = (id: string, severity: string, read: boolean) => ({event: id, kind: 'bot-requested',
    conversation, created: 1000000, text: severity, markdown: null, severity, read});
  await page.route('https://app.test/api/alerts/**', route => {
    const older = new URL(route.request().url()).searchParams.has('before');
    return route.fulfill({json: older
      ? {before: null, unread: 2, events: [row('40000000-0000-4000-8000-000000000013', 'critical', false)]}
      : {before: 99, unread: 2, events: [row('40000000-0000-4000-8000-000000000011', 'info', true),
        row('40000000-0000-4000-8000-000000000012', 'warning', false)]}});
  });
  await start(page, {data, hash: '#drawer=alerts'});
  const history = page.locator('#alert-history');
  await expect(history.locator('.alert-history-item')).toHaveCount(2);
  await expect(history.getByRole('button', {name: 'All', exact: true})).toHaveAttribute('aria-pressed', 'true');
  await history.getByRole('button', {name: 'Warning'}).click();
  await expect(history.locator('.alert-history-item.warning')).toHaveCount(1);
  await history.getByRole('button', {name: 'Unread only'}).click();
  await expect(history.locator('.alert-history-item')).toHaveCount(1);
  await history.getByRole('button', {name: 'Info'}).click();
  await expect(history.getByText('No alerts match these filters.')).toBeVisible();
  await history.getByRole('button', {name: 'Older alerts'}).click();
  await history.getByRole('button', {name: 'Critical'}).click();
  await expect(history.locator('.alert-history-item.critical')).toHaveCount(1);
  for (const theme of ['dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast']) {
    const colors = await history.evaluate((element, theme) => {
      document.documentElement.dataset.theme = theme;
      const critical = element.querySelector('.alert-history-item.critical')!;
      const info = element.querySelector<HTMLButtonElement>('.alert-filter.info')!;
      const warning = element.querySelector<HTMLButtonElement>('.alert-filter.warning')!;
      const criticalButton = element.querySelector<HTMLButtonElement>('.alert-filter.critical')!;
      return {border: getComputedStyle(critical).borderLeftColor,
        info: getComputedStyle(info, '::before').backgroundColor,
        warning: getComputedStyle(warning, '::before').backgroundColor,
        critical: getComputedStyle(criticalButton, '::before').backgroundColor};
    }, theme);
    expect(new Set([colors.info, colors.warning, colors.critical]).size).toBe(3);
    expect(colors.border).toBe(colors.critical);
  }
});

test('Delete all confirms once and clears alerts beyond the loaded page', async ({page}) => {
  const data = bootstrap();
  (data.shell as any).alerts = true;
  let deleted = false;
  let calls = 0;
  let unavailable = true;
  const row = (id: string) => ({event: id, kind: 'bot-requested', conversation: null,
    created: 1000000, text: 'Report', markdown: null, severity: 'info', read: false});
  await page.route('https://app.test/api/alerts/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/alerts/history') return route.fulfill({json: deleted
      ? {before: null, unread: 0, events: []}
      : {before: 99, unread: 2, events: [row('40000000-0000-4000-8000-000000000031')]}});
    if (path === '/api/alerts/delete_all') {
      calls += 1;
      expect(route.request().postDataJSON()).toEqual({});
      if (unavailable) return route.fulfill({status: 409, json: {error: 'Alerts unavailable.'}});
      deleted = true;
      return route.fulfill({json: {deleted: 2}});
    }
    return route.fulfill({json: {}});
  });
  await start(page, {data, hash: '#drawer=alerts'});
  const history = page.locator('#alert-history');
  await expect(history.locator('.alert-history-item')).toHaveCount(1);
  await expect(history).toContainText('2 unread');
  await expect(history.getByRole('button', {name: 'Older alerts'})).toBeVisible();
  const trigger = history.getByRole('button', {name: 'Delete all alerts'});
  await trigger.click();
  const confirmation = history.getByRole('group', {name: 'Confirm deleting all alerts'});
  await expect(confirmation).toBeVisible();
  expect(calls).toBe(0);
  await confirmation.getByRole('button', {name: 'Cancel'}).click();
  await expect(confirmation).toHaveCount(0);
  await expect(history.locator('.alert-history-item')).toHaveCount(1);
  await trigger.click();
  await confirmation.getByRole('button', {name: 'Delete all alerts now'}).click();
  await expect(history).toContainText('The alerts could not be deleted. Try again.');
  await expect(history.locator('.alert-history-item')).toHaveCount(1);
  await expect(confirmation).toBeVisible();
  unavailable = false;
  await confirmation.getByRole('button', {name: 'Delete all alerts now'}).click();
  await expect(history).toContainText('No recent alerts.');
  await expect(confirmation).toHaveCount(0);
  await expect(history).toContainText('0 unread');
  await expect(history.getByRole('button', {name: 'Older alerts'})).toHaveCount(0);
  await expect(history.getByRole('button', {name: 'Delete all alerts'})).toBeDisabled();
  expect(calls).toBe(2);
});

test('an open browser drops alerts deleted in another session on its next poll', async ({page}) => {
  await page.clock.install();
  const data = bootstrap();
  (data.shell as any).alerts = true;
  let deletedElsewhere = false;
  await page.route('https://app.test/api/alerts/history', route => route.fulfill({json: {
    before: null, unread: deletedElsewhere ? 0 : 1,
    events: deletedElsewhere ? [] : [{event: '40000000-0000-4000-8000-000000000032',
      kind: 'bot-requested', conversation: null, created: 1000000, text: 'Report',
      markdown: null, severity: 'info', read: false}],
  }}));
  await start(page, {data, hash: '#drawer=alerts'});
  const history = page.locator('#alert-history');
  await expect(history.locator('.alert-history-item')).toHaveCount(1);
  deletedElsewhere = true;
  await page.clock.fastForward(30000);
  await expect(history.locator('.alert-history-item')).toHaveCount(0);
  await expect(history).toContainText('0 unread');
});

test('the alert badge updates without a reload: a short poll, and a check on return to the tab', async ({page}) => {
  await page.clock.install();
  const data = bootstrap();
  (data.shell as any).alerts = true;
  let active = false, reads = 0;
  await page.route('https://app.test/api/alerts/history', route => { reads++; return route.fulfill({json: {
    before: null, unread: active ? 1 : 0, events: active ? [{event: '40000000-0000-4000-8000-000000000051',
      kind: 'routine-paused', conversation: null, created: 1000000, text: 'Your routine is paused.',
      markdown: null, severity: 'warning', read: false}] : []}}); });
  await start(page, {data, hash: '#drawer=alerts'});
  const history = page.locator('#alert-history');
  await expect(history).toContainText('No recent alerts.');
  active = true;
  // A visible page checks again within ten seconds, not thirty.
  await fastForwardUntil(page, 10000, async () => (await history.textContent())?.includes('Your routine is paused.'));
  await expect(history).toContainText('Your routine is paused.');
  await expect(history).toContainText('1 unread');
  // Returning to the tab checks at once.
  active = false;
  const before = reads;
  await page.clock.fastForward(2000);
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect.poll(() => reads).toBeGreaterThan(before);
  await expect(history).toContainText('No recent alerts.');
});

test('a reconnect alert names its connection and opens Connections', async ({page}) => {
  // ADR 0097 amendment 2026-10-11.
  const data = bootstrap();
  (data.shell as any).alerts = true;
  const read: string[] = [];
  await page.route('https://app.test/api/alerts/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/alerts/read') { read.push(route.request().postDataJSON().event); return route.fulfill({json: {read: true}}); }
    return route.fulfill({json: {before: null, unread: 1, events: [{event: '40000000-0000-4000-8000-000000000041',
      kind: 'reconnect-required', conversation: null, created: 1000000,
      text: 'Your Example Workspace connection alice@example.test expired. Reconnect it in Connections.',
      markdown: null, severity: 'warning', read: false}]}});
  });
  await start(page, {data, hash: '#drawer=alerts'});
  const item = page.locator('#alert-history .alert-history-item');
  await expect(item).toContainText('alice@example.test expired');
  await item.getByRole('button', {name: 'Open Connections'}).click();
  await expect(page).toHaveURL(/[#&]drawer=connectors$/);
  await expect(page.locator('#connectors')).toBeVisible();
  expect(read).toEqual(['40000000-0000-4000-8000-000000000041']);
});

test('a drawer opened over a conversation keeps the conversation in the link', async ({page}) => {
  // GUI sweep: "Open Connections" from an alert opened nothing while a
  // conversation was linked, and drawers dropped the conversation link.
  const data = bootstrap();
  (data.shell as any).alerts = true;
  await page.route('https://app.test/api/alerts/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/alerts/read') return route.fulfill({json: {read: true}});
    return route.fulfill({json: {before: null, unread: 1, events: [{event: '40000000-0000-4000-8000-000000000042',
      kind: 'reconnect-required', conversation: null, created: 1000000,
      text: 'Your Example Workspace connection alice@example.test expired. Reconnect it in Connections.',
      markdown: null, severity: 'warning', read: false}]}});
  });
  await start(page, {data, hash: `#conversation=${conversation}`});
  await expect(page).toHaveURL(new RegExp(`#conversation=${conversation}$`));
  await page.locator('#alerts-button').click();
  await expect(page.locator('#alerts')).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`#conversation=${conversation}&drawer=alerts$`));
  await page.locator('#alert-history .alert-history-item').getByRole('button', {name: 'Open Connections'}).click();
  await expect(page.locator('#connectors')).toBeVisible();
  await expect(page.locator('#alerts')).toBeHidden();
  await expect(page).toHaveURL(new RegExp(`#conversation=${conversation}&drawer=connectors$`));
  await page.keyboard.press('Escape');
  await expect(page.locator('#connectors')).toBeHidden();
  await expect(page).toHaveURL(new RegExp(`#conversation=${conversation}$`));
});

test('a new Markdown alert scrolls, dismisses without reading, and remains in history', async ({page}) => {
  await page.clock.install();
  const data = bootstrap();
  (data.shell as any).alerts = true;
  const event = '40000000-0000-4000-8000-000000000004';
  let active = false;
  let read = false;
  let deleted = false;
  const markdown = '# Report\n\n**Ready**\n\n' + Array.from({length: 30}, (_, i) => `Line ${i + 1}`).join('\n');
  await page.route('https://app.test/api/alerts/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/alerts/history') return route.fulfill({json: {before: null, unread: active && !read && !deleted ? 1 : 0,
      events: active && !deleted ? [{event, kind: 'bot-requested', created: 1000000, text: 'Report ready', markdown,
        severity: 'critical', read}] : []}});
    if (path === '/api/alerts/read') {read = true; return route.fulfill({json: {read: true}});}
    if (path === '/api/alerts/delete') {deleted = true; return route.fulfill({json: {deleted: true}});}
    return route.fulfill({json: {conversation, kind: 'bot-requested'}});
  });
  await start(page, {data});
  await page.locator('#alerts-button').click();
  await expect(page.getByText('No recent alerts.')).toBeVisible();
  await page.locator('#alerts [data-close]').click();
  active = true;
  await page.clock.fastForward(30000);
  const popup = page.getByRole('dialog', {name: 'New alert'});
  await expect(popup).toBeVisible();
  await expect(popup.locator('.h')).toHaveText('Report');
  await expect(popup.locator('strong').filter({hasText:'Ready'})).toBeVisible();
  await expect(popup.getByRole('button', {name: 'Delete'})).toBeVisible();
  await expect(popup.getByRole('link', {name: 'Open'})).toHaveCount(0);
  await expect(popup.locator('.alert-popup-scroll')).toHaveCSS('overflow-y', 'auto');
  await popup.getByRole('button', {name: 'Dismiss'}).click();
  await expect(popup).toBeHidden();
  await expect(page.locator('#alerts-button')).toHaveAttribute('aria-label', 'Alerts · 1 unread');
  await expect(page.locator('#alerts-button .alert-nav-count')).toHaveCSS('animation-name', 'rail-unread-pulse');
  await page.emulateMedia({reducedMotion: 'reduce'});
  await expect(page.locator('#alerts-button .alert-nav-count')).toHaveCSS('animation-name', 'none');
  await expect(page.locator('#alerts-button .alert-nav-count')).toHaveText('1');
  await page.emulateMedia({reducedMotion: 'no-preference'});
  await expect(page.locator('#alerts-button .alert-nav-count')).toHaveCSS('animation-name', 'rail-unread-pulse');
  await page.locator('#alerts-button').click();
  await expect(page.locator('#alert-history')).toContainText('1 unread');
  await expect(page.locator('#alert-history')).toContainText('CRITICAL · Unread');
  await expect(page.locator('.history-scroll')).toHaveCSS('scrollbar-width', 'none');
  await page.locator('#alert-history').getByRole('button', {name: 'Mark read'}).click();
  await expect(page.locator('#alert-history')).toContainText('0 unread');
  await expect(page.locator('#alert-history .alert-history-item.read')).toHaveCSS('opacity', '1');
  await expect(page.locator('#alerts-button')).toHaveAttribute('aria-label', 'Alerts');
  await expect(page.locator('#alerts-button')).toHaveCSS('animation-name', 'none');
  expect(read).toBe(true);
  await page.locator('#alert-history').getByRole('button', {name: 'Delete', exact: true}).click();
  await expect(page.locator('#alert-history')).toContainText('No recent alerts.');
  expect(deleted).toBe(true);
});

// Conversation pointers are filed per signed-in membership (2026-09-25).
const scopeA = 'a'.repeat(24), scopeB = 'b'.repeat(24);
const saved = '20000000-0000-4000-8000-0000000000aa', foreign = '20000000-0000-4000-8000-0000000000bb';

const rememberedBotId = '30000000-0000-4000-8000-000000000002';
const rememberedBotChat = '20000000-0000-4000-8000-0000000000d1';
async function reenterLastBotApp(page: Page, refresh = false) {
  if (refresh) await page.reload(); else await page.goto('https://app.test/');
  await page.addStyleTag({content: asset('home.css')});
  await page.addScriptTag({content: asset('chat-assets/' + bundle)});
  await page.addScriptTag({content: asset('app.js')});
}
function lastBotFixture(options: {scope?: () => string | undefined; beta?: () => string;
    bots?: () => any[]; conversations?: (body: any) => ChatAnswer} = {}) {
  return (action: string, body: any): ChatAnswer => {
    if (action === 'authorize') return {json: {csrf: 'chat-csrf', scope: options.scope ? options.scope() : scopeA}};
    if (action === 'bots') return {json: options.bots ? options.bots() : [
      {id: bot, name: 'Assistant', default: true}, {id: rememberedBotId, name: 'Beta'}]};
    if (action === 'conversations') return options.conversations?.(body) || {json: body.bot === rememberedBotId
      ? [{conversation: options.beta?.() || rememberedBotChat, bot: rememberedBotId, turns: 0, updated: null, title: ''}]
      : [{conversation, bot, turns: 1, updated: 1000, title: 'Newer activity'}]};
    if (action === 'conversation_bot') return {json: {bot: body.conversation === conversation ? bot : rememberedBotId,
      name: body.conversation === conversation ? 'Assistant' : 'Beta'}};
    if (action === 'history_page') return {json: {turns: [], next_before: null}};
  };
}

test('last bot survives refresh and a sign-in return and opens its current server context', async ({page}) => {
  let beta = rememberedBotChat;
  const calls = await start(page, {chat: lastBotFixture({beta: () => beta})});
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await page.getByRole('button', {name: 'Beta', exact: true}).click();
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta');
  await expect.poll(() => page.evaluate(scope => localStorage.getItem(`ap.${scope}.bot`), scopeA)).toBe(rememberedBotId);
  await reenterLastBotApp(page, true);
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta');
  beta = '20000000-0000-4000-8000-0000000000d2';
  await page.evaluate(() => sessionStorage.clear());
  await reenterLastBotApp(page);
  await expect.poll(() => page.evaluate(() => location.hash)).toBe('#conversation=' + beta);
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta');
  expect(calls).not.toContain('create');
  expect(calls).not.toContain('ensure');
});

test('last bot preferences remain separate for each membership scope', async ({page}) => {
  let scope = scopeA;
  await page.addInitScript(([s, id]) => localStorage.setItem(`ap.${s}.bot`, id), [scopeB, rememberedBotId]);
  await start(page, {chat: lastBotFixture({scope: () => scope})});
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  scope = scopeB;
  await reenterLastBotApp(page);
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta');
  scope = scopeA;
  await reenterLastBotApp(page);
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
});

for (const unavailable of ['removed', 'suspended']) test(`last agent falls back when it is ${unavailable}`, async ({page}) => {
  await page.addInitScript(([s, id]) => localStorage.setItem(`ap.${s}.bot`, id), [scopeA, rememberedBotId]);
  const calls = await start(page, {chat: lastBotFixture({bots: () => [
    {id: bot, name: 'Assistant', default: true}, ...(unavailable === 'suspended'
      ? [{id: rememberedBotId, name: 'Beta', suspended: true}] : [])]})});
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  expect(calls).not.toContain('ensure');
});

test('an explicit conversation link takes priority over the remembered bot', async ({page}) => {
  await page.addInitScript(([s, id]) => localStorage.setItem(`ap.${s}.bot`, id), [scopeA, rememberedBotId]);
  await start(page, {hash: '#conversation=' + conversation, chat: lastBotFixture()});
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await expect.poll(() => page.evaluate(scope => localStorage.getItem(`ap.${scope}.bot`), scopeA)).toBe(bot);
});

test('last bot waits through a filtered context publication delay without creating a replacement', async ({page}) => {
  await page.addInitScript(([s, id]) => localStorage.setItem(`ap.${s}.bot`, id), [scopeA, rememberedBotId]);
  let reads = 0;
  const calls = await start(page, {chat: lastBotFixture({conversations: body => body.bot === rememberedBotId && ++reads < 3
    ? {status: 503, json: {error: 'Publication pending.'}} : undefined})});
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta', {timeout: 15000});
  expect(reads).toBeGreaterThanOrEqual(3);
  expect(calls).not.toContain('ensure');
});

test('last bot list outage reports unavailable and reload keeps the remembered context', async ({page}) => {
  await page.addInitScript(([s, id]) => localStorage.setItem(`ap.${s}.bot`, id), [scopeA, rememberedBotId]);
  await page.clock.install();
  let unavailable = true;
  const fixture = lastBotFixture();
  const calls = await start(page, {chat: (action, body) => action === 'bots' && unavailable
    ? {status: 503, json: {error: 'Unavailable'}} : fixture(action, body)});
  await expect.poll(async () => {
    await page.clock.runFor(1000);
    return page.locator('#chat-status').textContent();
  }, {timeout: 20000, intervals: [0]}).toBe('Unavailable');
  await expect(page.locator('#chat-error')).toHaveText('Agent choices did not become available. Reload this page to try again.');
  expect(await page.evaluate(scope => localStorage.getItem(`ap.${scope}.bot`), scopeA)).toBe(rememberedBotId);
  expect(calls).not.toContain('ensure');
  expect(calls).not.toContain('create');
  unavailable = false;
  await reenterLastBotApp(page, true);
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta');
  await expect.poll(() => page.evaluate(() => location.hash)).toBe('#conversation=' + rememberedBotChat);
  expect(calls).not.toContain('ensure');
});

for (const status of [503, 200]) test(`startup keeps sign-in recovery after background sign-out and a late ${status} reply`, async ({page}) => {
  await page.clock.install();
  let releaseBots!: (reply: ChatAnswer) => void, releaseOpen!: (reply: ChatAnswer) => void;
  const botsReply = new Promise<ChatAnswer>(resolve => { releaseBots = resolve; });
  const openReply = new Promise<ChatAnswer>(resolve => { releaseOpen = resolve; });
  let botReads = 0, opens = 0;
  const calls = await start(page, {chat: action => action === 'bots' ? (++botReads === 1 ? {json: []} : botsReply)
    : action === 'ensure' ? (++opens <= 5 ? {status: 503} : openReply) : undefined});
  await expect.poll(async () => { await page.clock.runFor(1000); return opens; }, {intervals: [0]}).toBe(6);
  releaseBots({status: 401});
  await expect(page.locator('#chat-status')).toHaveText('Signed out');
  const response = page.waitForResponse('https://app.test/chat/api/ensure');
  releaseOpen({status, json: status === 200 ? conversation : {}});
  await response;
  await page.clock.runFor(2000);
  await expect(page.locator('#chat-status')).toHaveText('Signed out');
  await expect(page.locator('#chat-error')).toHaveText('Your sign-in has ended. Reload this page and sign in again.');
  await expect(page.locator('#send-chat')).toBeDisabled();
  expect(calls.filter(action => action === 'ensure')).toHaveLength(6);
  expect(calls).not.toContain('history_page');
});

test('startup authorization sign-out keeps the signed-out status and recovery message', async ({page}) => {
  const calls = await start(page, {chat: action => action === 'authorize' ? {status: 401} : undefined});
  await expect(page.locator('#chat-status')).toHaveText('Signed out');
  await expect(page.locator('#chat-error')).toHaveText('Your sign-in has ended. Reload this page and sign in again.');
  await expect(page.locator('#send-chat')).toBeDisabled();
  expect(calls).not.toContain('ensure');
});

test('transient 429 on startup authorize and session limits retries without showing sign-in ended', async ({page}) => {
  await page.clock.install();
  let authAttempts = 0;
  let limitAttempts = 0;
  let signedOutEvents = 0;
  await page.addInitScript(() => {
    window.addEventListener('platform-signed-out', () => { (window as any).__signedOutEvents = ((window as any).__signedOutEvents || 0) + 1; });
  });
  await page.route('https://app.test/api/session/limits', route => {
    if (++limitAttempts === 1) {
      return route.fulfill({status: 429, contentType: 'text/plain', body: 'Too many parallel requests.'});
    }
    return route.fulfill({json: {idle_limit: 28800, idle_remaining: 100, maximum_remaining: 500000}});
  });
  await start(page, {
    chat: action => {
      if (action === 'authorize' && ++authAttempts === 1) {
        return {status: 429, text: 'Too many parallel requests.'};
      }
      return undefined;
    },
  });
  await expect.poll(() => authAttempts).toBe(1);
  await expect.poll(() => limitAttempts).toBe(1);
  await page.clock.runFor(1000);
  await expect.poll(() => authAttempts).toBe(2);
  await expect(page.locator('#session-ended-title')).toHaveCount(0);
  await expect(page.locator('#chat-error')).toBeHidden();
  await expect(page.locator('#chat-text')).toBeEnabled();
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  await page.clock.runFor(5000);
  await expect.poll(() => limitAttempts).toBe(2);
  await expect(page.getByRole('alertdialog', {name: 'Are you still there?'})).toBeVisible();
  signedOutEvents = await page.evaluate(() => (window as any).__signedOutEvents || 0);
  expect(signedOutEvents).toBe(0);
});

test('last bot list authentication loss still reports signed out', async ({page}) => {
  await page.addInitScript(([s, id]) => localStorage.setItem(`ap.${s}.bot`, id), [scopeA, rememberedBotId]);
  const fixture = lastBotFixture();
  const calls = await start(page, {chat: (action, body) => action === 'bots'
    ? {status: 401, json: {error: 'Sign-in ended'}} : fixture(action, body)});
  await expect(page.locator('#chat-status')).toHaveText('Signed out');
  await expect(page.locator('#send-chat')).toBeDisabled();
  expect(calls).not.toContain('ensure');
});

test('last bot preference is not stored without a membership scope', async ({page}) => {
  await start(page, {chat: lastBotFixture({scope: () => undefined})});
  await page.getByRole('button', {name: 'Beta', exact: true}).click();
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta');
  expect(await page.evaluate(() => localStorage.getItem('ap.bot'))).toBeNull();
  await reenterLastBotApp(page);
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
});

test('last bot storage failures leave the normal server selection usable', async ({page}) => {
  await page.addInitScript(() => {
    for (const method of ['getItem', 'setItem']) Object.defineProperty(Storage.prototype, method,
      {value: () => { throw new Error('Storage unavailable'); }});
  });
  await start(page, {chat: lastBotFixture()});
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
});

test('last bot waits for an authorized bot list before replacing its preference', async ({page}) => {
  await page.addInitScript(([s, id]) => localStorage.setItem(`ap.${s}.bot`, id), [scopeA, rememberedBotId]);
  let reads = 0;
  const history: string[] = [], fixture = lastBotFixture();
  await start(page, {chat: (action, body) => {
    if (action === 'bots' && ++reads < 3) return {status: 503, json: {error: 'Publication pending.'}};
    if (action === 'history_page') history.push(body.conversation);
    return fixture(action, body);
  }});
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta', {timeout: 15000});
  expect(history).toEqual([rememberedBotChat]);
});

test('last bot without a current context is ensured for that bot only', async ({page}) => {
  await page.addInitScript(([s, id]) => localStorage.setItem(`ap.${s}.bot`, id), [scopeA, rememberedBotId]);
  const ensured: any[] = [], fixture = lastBotFixture();
  await start(page, {chat: (action, body) => {
    if (action === 'conversations' && body.bot === rememberedBotId) return {json: []};
    if (action === 'ensure') { ensured.push(body); return {json: rememberedBotChat}; }
    return fixture(action, body);
  }});
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta');
  expect(ensured).toEqual([{bot: rememberedBotId}]);
});

test('a manual bot choice supersedes a delayed last bot lookup', async ({page}) => {
  await page.addInitScript(([s, id]) => {
    localStorage.setItem(`ap.${s}.bot`, id);
    const original = window.fetch;
    window.fetch = async (input, init) => {
      if (String(input).endsWith('/conversations') && JSON.parse(String(init?.body || '{}')).bot === id
          && !(window as any).preferredReleased) {
        (window as any).preferredPending = true;
        await new Promise<void>(resolve => { (window as any).releasePreference = resolve; });
        (window as any).preferredReleased = true;
      }
      return original(input, init);
    };
  }, [scopeA, rememberedBotId]);
  const history: string[] = [], fixture = lastBotFixture();
  await start(page, {chat: (action, body) => {
    if (action === 'history_page') history.push(body.conversation);
    return fixture(action, body);
  }});
  await expect.poll(() => page.evaluate(() => !!(window as any).preferredPending)).toBe(true);
  await page.getByRole('button', {name: 'Assistant', exact: true}).click();
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await page.evaluate(() => (window as any).releasePreference());
  await expect.poll(() => page.evaluate(() => !!(window as any).preferredReleased)).toBe(true);
  expect(history).toEqual([conversation]);
});

test('the server current chat wins over browser pointers from either account', async ({page}) => {
  await page.addInitScript(([a, b, own, other]) => {
    if (sessionStorage.getItem('seeded')) return;
    sessionStorage.setItem('seeded', '1');
    localStorage.setItem('ap.last.conversation', own);
    localStorage.setItem('ap.preview.30000000-0000-4000-8000-000000000001', 'Someone else\'s words');
    localStorage.setItem(`ap.${b}.last.conversation`, other);
  }, [scopeA, scopeB, saved, foreign]);
  const read: string[] = [];
  await start(page, {hash: '?client=standalone', chat: (action, body) => {
    if (action === 'authorize') return {json: {csrf: 'chat-csrf', scope: scopeA}};
    if (action === 'conversations') return {json: [{conversation: saved, bot, turns: 1, updated: 1, title: 'Current'}]};
    if (action === 'history_page') { read.push(body.conversation); return {json: {turns: [], next_before: null}}; }
  }});
  await expect(page.locator('#chat-status')).not.toHaveText(/Connecting/);
  await expect.poll(() => page.evaluate(() => location.hash)).toBe('#conversation=' + saved);
  expect(read).not.toContain(foreign);
  expect(read[0]).toBe(saved);
  const stored = await page.evaluate(() => Object.fromEntries(Object.keys(localStorage).filter(k => k.startsWith('ap.')).map(k => [k, localStorage.getItem(k)])));
  expect(Object.keys(stored).filter(key => key.includes('.last.'))).toEqual([]);
  expect(Object.values(stored)).not.toContain('Someone else\'s words');
});

test('choosing a bot while a saved conversation is retried ends the start-up tries', async ({page}) => {
  await page.clock.install();
  await observeFixtureRequests(page, {observe: ['/chat/api/history_page']});
  await page.addInitScript(([a, dead]) => localStorage.setItem(`ap.${a}.last.conversation`, dead), [scopeA, foreign]);
  const read: string[] = [];
  await start(page, {chat: (action, body) => {
    if (action === 'authorize') return {json: {csrf: 'chat-csrf', scope: scopeA}};
    if (action === 'history_page') {
      read.push(body.conversation);
      return body.conversation === foreign ? {status: 404, json: {error: 'Not found.'}} : {json: {turns: [], next_before: null}};
    }
  }});
  await page.locator('#bot-list .bot-item').click();
  await expect.poll(() => page.evaluate(() => location.hash)).toBe('#conversation=' + conversation);
  const count = read.filter(id => id === foreign).length;
  await stepRequestClock(page, 2500);
  expect(read.filter(id => id === foreign).length).toBe(count);
  await expect(page.locator('#chat-status')).not.toHaveText('Opening your saved conversation…');
});

// ADR 0106: the member's own conversations from the server.
const older = '20000000-0000-4000-8000-0000000000c1', newest = '20000000-0000-4000-8000-0000000000c2';
const listed = [
  {conversation: newest, bot, turns: 3, updated: Math.floor(Date.now() / 1000) - 120, title: 'Plan the offsite'},
  {conversation: older, bot, turns: 1, updated: Math.floor(Date.now() / 1000) - 3 * 86400, title: 'What is a microVM?'},
];

test('two sessions for one member open the server newest chat despite different browser pointers', async ({page, browser}) => {
  const contexts = [page, await browser.newPage()];
  try {
    for (const [index, tab] of contexts.entries()) {
      await tab.addInitScript(([scope, remembered]) =>
        localStorage.setItem(`ap.${scope}.last.conversation`, remembered), [scopeA, index ? foreign : older]);
      await start(tab, {hash: '?client=standalone', chat: (action) => {
        if (action === 'authorize') return {json: {csrf: 'chat-csrf', scope: scopeA}};
        if (action === 'conversations') return {json: listed};
        if (action === 'history_page') return {json: {turns: [], next_before: null}};
      }});
      await expect.poll(() => tab.evaluate(() => location.hash)).toBe('#conversation=' + newest);
    }
  } finally { await contexts[1].close(); }
});

test('Chrome and an installed-app session converge when either resets the bot', async ({page, browser}) => {
  const app = await browser.newPage();
  const reset = '20000000-0000-4000-8000-0000000000d3';
  let active = newest;
  const chat = (action: string): ChatAnswer => {
    if (action === 'conversations') return {json: [{conversation: active, bot, turns: active === reset ? 0 : 1,
      updated: null, title: ''}]};
    if (action === 'active') return {json: [{bot, conversation: active}]};
    if (action === 'create') {active = reset; return {json: reset};}
    if (action === 'conversation_bot') return {json: {bot, bot_version: bot, name: 'Assistant'}};
    if (action === 'history_page') return {json: {turns: [], next_before: null}};
  };
  try {
    await start(page, {chat});
    await start(app, {chat});
    await expect.poll(() => page.evaluate(() => location.hash)).toBe('#conversation=' + newest);
    await expect.poll(() => app.evaluate(() => location.hash)).toBe('#conversation=' + newest);
    await page.locator('#chat-agent-settings').click();
    await page.locator('#agent-settings').getByRole('button', {name: 'New conversation'}).click();
    await page.locator('#agent-settings').getByRole('button', {name: 'Start new conversation'}).click();
    await page.keyboard.press('Escape');
    await expect(page.locator('#agent-settings')).toBeHidden();
    await expect.poll(() => page.evaluate(() => location.hash)).toBe('#conversation=' + reset);
    await app.evaluate(() => window.dispatchEvent(new Event('focus')));
    await expect.poll(() => app.evaluate(() => location.hash)).toBe('#conversation=' + reset);
    await expect(app.locator('#chat-recent')).toHaveCount(0);
  } finally {await app.close();}
});

test('a publication delay cannot create a blank chat before the saved list is ready', async ({page}) => {
  let listAttempts = 0;
  const calls = await start(page, {hash: '?client=standalone', chat: (action) => {
    if (action === 'authorize') return {json: {csrf: 'chat-csrf', scope: scopeA}};
    if (action === 'conversations') return ++listAttempts <= 4
      ? {status: 403, json: {error: 'Publication pending.'}} : {json: listed};
    if (action === 'history_page') return {json: {turns: [], next_before: null}};
  }});
  await expect.poll(() => page.evaluate(() => location.hash), {timeout: 15000}).toBe('#conversation=' + newest);
  expect(listAttempts).toBeGreaterThan(4);
  expect(calls).not.toContain('create');
});

test('bot switching uses only the server current context', async ({page}) => {
  const botB = '30000000-0000-4000-8000-000000000002';
  const botBChat = '20000000-0000-4000-8000-0000000000d1';
  const currentBeta = {conversation: botBChat, bot: botB, turns: 1, updated: 1000, title: 'Beta chat'};
  const requested: any[] = [];
  const calls = await start(page, {hash: '?client=standalone', chat: (action, body) => {
    if (action === 'authorize') return {json: {csrf: 'chat-csrf', scope: scopeA}};
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: botB, name: 'Beta', default: false}]};
    if (action === 'conversations') {
      requested.push(body);
      return {json: body.bot === botB ? [currentBeta] : [listed[0]]};
    }
    if (action === 'conversation_bot') return {json: {bot: body.conversation === newest ? bot : botB,
      name: body.conversation === newest ? 'Assistant' : 'Beta'}};
    if (action === 'history_page') return {json: {turns: [], next_before: null}};
  }});
  await page.getByRole('button', {name: 'Beta', exact: true}).click();
  await expect.poll(() => page.evaluate(() => location.hash)).toBe('#conversation=' + botBChat);
  await expect(page.locator('#chat-recent')).toHaveCount(0);
  expect(requested).toContainEqual({bot: botB});
  expect(calls).not.toContain('create');
});

test('a new device opens only the server current conversation', async ({page}) => {
  const read: string[] = [];
  const requests = await start(page, {hash: '?client=standalone', chat: (action, body) => {
    if (action === 'authorize') return {json: {csrf: 'chat-csrf', scope: scopeA}};
    if (action === 'conversations') return {json: [listed[0]]};
    if (action === 'history_page') { read.push(body.conversation); return {json: {turns: [], next_before: null}}; }
  }});
  await expect.poll(() => page.evaluate(() => location.hash)).toBe('#conversation=' + newest);
  expect(requests).not.toContain('create');
  await expect(page.locator('#chat-recent')).toHaveCount(0);
  expect(read).toEqual([newest]);
});

test('a stale browser pointer cannot displace the member\'s newest server conversation', async ({page}) => {
  await page.addInitScript(([a, dead]) => {
    localStorage.setItem(`ap.${a}.last.conversation`, dead);
    localStorage.setItem(`ap.${a}.missing.${dead}`, String(Date.now() - 61_000));
  }, [scopeA, foreign]);
  const reads: string[] = [];
  const requests = await start(page, {chat: (action, body) => {
    if (action === 'authorize') return {json: {csrf: 'chat-csrf', scope: scopeA}};
    if (action === 'conversations') return {json: listed};
    if (action === 'history_page') {
      reads.push(body.conversation);
      return body.conversation === foreign ? {status: 404, json: {error: 'Not found.'}} : {json: {turns: [], next_before: null}};
    }
  }});
  await expect.poll(() => page.evaluate(() => location.hash)).toBe('#conversation=' + newest);
  expect(requests).not.toContain('create');
  expect(reads).not.toContain(foreign);
  await expect(page.locator('#chat-error')).toBeHidden();
});

test('the previous conversation list is absent after a new context is created', async ({page}) => {
  await start(page);
  await expect.poll(() => page.evaluate(() => location.hash)).toBe('#conversation=' + conversation);
  await expect(page.locator('#chat-recent')).toHaveCount(0);
});

// Console v2: a company page is a pane beside the rail; the rail marks it as the current page.
test('Admin opens as an embedded page with centered nav, keeps computer chip visible, and closes on agent/room click', async ({page}) => {
  const data = bootstrap();
  data.shell.company_tabs = ['overview', 'groups', 'models', 'connectors', 'skills', 'network', 'people', 'activity', 'security'];
  await start(page, {data});
  await expect.poll(() => page.evaluate(() => location.hash)).toBe('#conversation=' + conversation);
  const admin = page.locator('#settings');
  expect(await admin.evaluate(el => getComputedStyle(el).display)).toBe('none');
  await expect(page.locator('#settings-button')).toHaveText(/Admin/);
  await page.locator('#settings-button').click();
  await expect(admin).toBeVisible();
  await expect(admin).toHaveClass(/\bpage\b/);
  await expect(admin).not.toHaveClass(/\badmin-modal\b/);
  await expect(admin.locator('.drawer-head .breadcrumb')).toHaveCount(0);
  await expect(admin.locator('.page-nav-bar .page-back')).toHaveText('← Agents');
  await expect(admin.locator('.page-nav-bar .page-back')).toHaveAttribute('aria-label', 'Back to agents');
  await expect(admin.locator('.page-nav-bar .page-close')).toBeVisible();
  await expect(admin.locator('.page-centered-tabs')).toBeVisible();
  await expect(admin.locator('.admin-page-head h3')).toHaveText('Overview');
  await expect(page.locator('#settings-button')).toHaveAttribute('aria-current', 'page');
  await expect(page.locator('#navigation-rail')).toHaveAttribute('data-destination-active', 'true');
  await expect(page.locator('#navigation-rail')).toHaveAttribute('data-embedded-page', 'true');
  await expect(page.locator('#navigation-rail')).toHaveAttribute('data-panel-mode', 'collapsed');
  await expect(page.locator('html')).toHaveAttribute('data-rail-mode', 'collapsed');
  await expect(page.locator('html')).toHaveAttribute('data-rail-split', 'fold');
  await expect(page.locator('html')).not.toHaveAttribute('data-rail-flyout');
  await expect(page.locator('.bot-rail-indicator')).toBeHidden();
  await expect(page.locator('#bot-list .bot-rail-row[data-current="true"]')).toHaveCSS('box-shadow', 'none');
  await expect(page.locator('#bot-list .bot-rail-row[data-current="true"]')).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
  await expect(page.locator('.rail-strip-button[aria-pressed="true"]')).toHaveCount(0);
  await expect(page.locator('#scrim')).toBeHidden();
  await expect(admin.locator('#settings-overview-tab')).toHaveAttribute('role', 'tabpanel');
  await expect(admin.locator('#settings-overview-tab')).toHaveAttribute('aria-labelledby', 'admin-tab-overview');
  // Computer chip remains visible when Admin opens.
  await expect(page.locator('.computer-chip-open, #computer-chip').first()).toBeVisible();
  // Embedded page fills beside the collapsed icon strip and .page-nav-bar spans its full width.
  await expect.poll(async () => (await page.locator('#navigation-rail').boundingBox())!.width).toBeLessThanOrEqual(48);
  const railBox = (await page.locator('#navigation-rail').boundingBox())!;
  const box = (await admin.boundingBox())!;
  expect(box.x).toBeGreaterThanOrEqual(railBox.x + railBox.width);
  const navBarBox = (await admin.locator('.page-nav-bar').boundingBox())!;
  expect(Math.abs(navBarBox.width - box.width)).toBeLessThanOrEqual(2);
  await page.setViewportSize({width: 1920, height: 1080});
  const wideAdmin = (await admin.boundingBox())!, wideNav = (await admin.locator('.page-nav-bar').boundingBox())!;
  expect(Math.abs(wideNav.width - wideAdmin.width)).toBeLessThanOrEqual(2);
  await page.setViewportSize({width: 1280, height: 720});
  // Keyboard arrow navigation across the centered Admin tablist (People/Groups live under People).
  const overviewTab = admin.locator('#admin-tab-overview');
  await overviewTab.focus();
  await page.keyboard.press('ArrowRight');
  await expect(admin.locator('#admin-tab-models')).toHaveAttribute('aria-selected', 'true');
  await page.keyboard.press('End');
  await expect(admin.locator('#admin-tab-security')).toHaveAttribute('aria-selected', 'true');
  await page.keyboard.press('Home');
  await expect(overviewTab).toHaveAttribute('aria-selected', 'true');
  // Clicking Connections opens its right sidebar independently without closing Admin or deselecting Admin.
  await page.locator('#plugins-button').click();
  await expect(page.locator('#connectors')).toBeVisible();
  await expect.poll(() => page.locator('#connections-view').evaluate(el => el.childElementCount)).toBeGreaterThan(0);
  await expect(page.locator('#plugins-button')).toHaveAttribute('aria-current', 'page');
  await expect(page.locator('#settings-button')).toHaveAttribute('aria-current', 'page');
  await expect(admin).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('#connectors')).toBeHidden();
  await expect(page.locator('#plugins-button')).not.toHaveAttribute('aria-current');
  await expect(page.locator('#settings-button')).toHaveAttribute('aria-current', 'page');
  await expect(admin).toBeVisible();
  // Clicking the Close button returns to chat and restores the expanded rail and active agent highlight.
  await admin.locator('.page-close').click();
  await expect(admin).toBeHidden();
  await expect(page.locator('#navigation-rail')).not.toHaveAttribute('data-destination-active');
  await expect(page.locator('#navigation-rail')).not.toHaveAttribute('data-embedded-page');
  await expect(page.locator('#navigation-rail')).toHaveAttribute('data-panel-mode', 'expanded');
  await expect(page.locator('html')).toHaveAttribute('data-rail-mode', 'expanded');
  await expect(page.locator('html')).not.toHaveAttribute('data-rail-split');
  await expect.poll(async () => (await page.locator('#navigation-rail').boundingBox())!.width).toBeGreaterThan(250);
  await expect(page.locator('#bot-list .bot-rail-row[data-current="true"]')).not.toHaveCSS('box-shadow', 'none');
  expect(await page.evaluate(() => location.hash)).toBe('#conversation=' + conversation);
  // While Admin is open (collapsed strip), opening Agents expands the sidebar, highlights Agents as temporarily active,
  // resizes Admin beside it, and clicking an agent closes both and opens that agent.
  await page.locator('#settings-button').click();
  await expect(admin).toBeVisible();
  await expect(page.locator('html')).toHaveAttribute('data-rail-split', 'fold');
  await expect.poll(async () => (await admin.boundingBox())!.width).toBeGreaterThan(1200);
  const collapsedAdminBox = (await admin.boundingBox())!;
  const agentsStripBtn = page.getByRole('navigation', {name: 'Rail views'}).getByRole('button', {name: 'Agents', exact: true});
  await agentsStripBtn.click();
  await expect(page.locator('html')).toHaveAttribute('data-rail-flyout', 'open');
  await expect(agentsStripBtn).toHaveAttribute('aria-pressed', 'true');
  await expect(agentsStripBtn).not.toHaveCSS('box-shadow', 'none');
  await expect.poll(async () => (await admin.boundingBox())!.x).toBeGreaterThanOrEqual(350);
  const expandedRailBox = (await page.locator('#navigation-rail').boundingBox())!;
  const expandedAdminBox = (await admin.boundingBox())!;
  expect(expandedAdminBox.x).toBeGreaterThanOrEqual(expandedRailBox.x + expandedRailBox.width - 2);
  expect(expandedAdminBox.width).toBeLessThan(collapsedAdminBox.width - 200);
  const expandedNavBox = (await admin.locator('.page-nav-bar').boundingBox())!;
  expect(Math.abs(expandedNavBox.width - expandedAdminBox.width)).toBeLessThanOrEqual(2);
  await page.locator('#bot-list .bot-item').first().click();
  await expect(admin).toBeHidden();
  await expect(page.locator('html')).not.toHaveAttribute('data-rail-flyout');
  await expect(page.locator('html')).not.toHaveAttribute('data-rail-split');
  // Go to -> Account closes Admin cleanly.
  await page.locator('#settings-button').click();
  await expect(admin).toBeVisible();
  await page.keyboard.press('Control+k');
  const goTo = page.getByRole('dialog', {name: 'Go to'});
  await goTo.getByRole('combobox').fill('account');
  await goTo.getByRole('option', {name: 'Account', exact: true}).click();
  await expect(admin).toBeHidden();
  await expect(page.locator('#account-menu')).toBeVisible();
  // Escape closes Admin cleanly.
  await page.keyboard.press('Escape');
  await page.locator('#settings-button').click();
  await expect(admin).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(admin).toBeHidden();
  // Phone Simple mode keeps Open Admin assistant reachable inside the Admin page.
  const simpleData = bootstrap();
  Object.assign(simpleData.shell, {admin_assistant: true});
  (simpleData.member!.appearance as any).interface_mode = 'simple';
  await page.setViewportSize({width: 390, height: 844});
  await start(page, {data: simpleData, hash: '#drawer=settings&tab=overview'});
  await expect(page.locator('#settings')).toBeVisible();
  await expect(page.locator('#simple-admin-assistant')).toBeVisible();
});

test('Embedded Admin Escape, Account focus restore, People-only ARIA, and nested Escape', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 900});
  const data = bootstrap();
  data.shell.company_tabs = ['overview', 'people', 'groups', 'models', 'security'];
  await start(page, {data});
  const admin = page.locator('#settings');
  await page.locator('#settings-button').click();
  await expect(admin).toBeVisible();
  // Closing #settings via Escape restores focus to #settings-button.
  await page.keyboard.press('Escape');
  await expect(admin).toBeHidden();
  await expect(page.locator('#settings-button')).toBeFocused();
  // Opening Account from #account-menu-settings and pressing Escape restores focus to #account-button.
  await page.locator('#account-button').click();
  await page.locator('#account-menu-settings').click();
  await expect(page.locator('#account')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('#account')).toBeHidden();
  await expect(page.locator('#account-button')).toBeFocused();
  // Escape on a ConfirmButton backdrop inside #settings closes only the confirm, not #settings.
  await page.locator('#settings-button').click();
  await expect(admin).toBeVisible();
  await page.evaluate(() => {
    const bd = document.createElement('div');
    bd.className = 'confirm-backdrop';
    document.body.appendChild(bd);
  });
  await page.keyboard.press('Escape');
  await expect(admin).toBeVisible();
  await page.evaluate(() => document.querySelector('.confirm-backdrop')?.remove());
  await page.keyboard.press('Escape');
  await expect(admin).toBeHidden();
  // People-only user: no Overview tab button and no dangling aria-labelledby on hidden overview panel.
  const peopleOnly = bootstrap();
  peopleOnly.shell.company_tabs = ['people', 'groups'];
  peopleOnly.shell.company_tab = 'people';
  await start(page, {data: peopleOnly, hash: '#drawer=settings&tab=people'});
  await expect(page.locator('#settings')).toHaveAccessibleName('People');
  await expect(page.locator('#admin-tab-overview')).toHaveCount(0);
  await expect(page.locator('#settings-overview-tab')).toBeHidden();
  expect(await page.locator('#settings-overview-tab').getAttribute('aria-labelledby')).toBeNull();
  expect(await page.locator('#settings-overview-tab').getAttribute('role')).toBeNull();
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

/** ADR 0288: an app page served with the edge's real headers probes what its script can reach. */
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
  await page.locator('#apps').getByRole('button', {name: 'Notes demo', exact: true}).click();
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
  await slidesCard.getByRole('button', {name: 'Download'}).click();
  await expect.poll(() => slideReads.length).toBe(1);
});

// The size chooser names each size without a price.
test('the size chooser shows each size without a price and what a change does', async ({page}) => {
  await start(page, {data: sizedPeopleFixture('daylight'), hash: '#drawer=settings&tab=people'});
  const defaults = page.locator('#company-computer-size');
  await expect(defaults.getByLabel('Company default').locator('option')).toHaveText([
    'Small · 4 GB memory, 4 processors, 20 GB disk', 'Medium · 8 GB memory, 4 processors, 40 GB disk',
    'Large · 16 GB memory, 8 processors, 80 GB disk']);
  await expect(defaults.getByRole('status')).toHaveCount(0);
  await defaults.getByLabel('Company default').selectOption('medium');
  await expect(defaults.getByRole('status')).toHaveText('Their computers change to Medium the next time each starts from cold.');
  const chloe = page.locator('#person-chloe');
  await chloe.locator('.company-person-summary').click();
  await expect(chloe.getByLabel('Computer of Chloe Park').locator('option').first()).toHaveText('Company default (Small · 4 GB memory, 4 processors, 20 GB disk)');
  await chloe.getByLabel('Computer of Chloe Park').selectOption('medium');
  await expect(chloe.getByRole('status')).toHaveText('The computer changes to Medium the next time it starts from cold.');
  const proposedSize = sizedPeopleFixture('daylight');
  proposedSize.snapshots.company.people.rows.find((person: {id: string}) => person.id === 'chloe').computer_size = 'small';
  await start(page, {data: proposedSize, hash: '?computer_member=chloe&computer_size=large#drawer=settings&tab=people'});
  await expect(page.locator('#person-chloe').getByLabel('Computer of Chloe Park')).toHaveValue('large');
  await expect(page.locator('#person-chloe').getByRole('button', {name: 'Save size'})).toBeEnabled();
  await expect(page.locator('#settings-people-tab')).not.toContainText('$');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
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
// GUI sweep, an internal change: an empty message cannot be sent, and no browser bubble asks for text; a small file reads in bytes.
// GUI sweep, an internal change: a connection's tools are a readable list, not one comma-separated paragraph.
test('Connections show tools and isolate refreshes', async ({page}) => {
  const data = bootstrap() as any;
  data.snapshots.connections = {selected: null, slots: null, history: [], providers: [{id: 'gitlab', name: 'gitlab-mcp',
    kind: 'mcp', enabled: true, origin: 'https://git.example.test', operations: ['create_issue', 'list_merge_requests'], personal: false, connect: null, grants: []}]};
  data.snapshots.connections.member='member-586';
  data.snapshots.connections.refresh='/settings/panels/connections';
  let reads=0, mode='fresh', release:()=>void=()=>{};
  const pending=new Promise<void>(resolve=>release=resolve);
  const fresh={...data.snapshots.connections,selected:true,providers:[...data.snapshots.connections.providers,
    {id:'new-server',name:'new-server',kind:'mcp',enabled:true,origin:'https://new.example.test',operations:[],personal:true,
      connect:'/new-account',grants:[]},
    {id:'files-server',name:'files-server',kind:'mcp',enabled:true,origin:'https://files.example.test',operations:[],personal:true,
      connect:'/files-server/connect',grants:[]},
    {id:'pasted-server',name:'pasted-server',kind:'mcp',enabled:true,origin:'https://pasted.example.test',operations:[],personal:true,
      connect:'/pasted-server/connect',grants:[{id:'grant-pasted',label:'work',name:'work',account:'',status:'active',offered:true,rename:'/r',revoke:'/v'}]},
    {id:'team-server',name:'team-server',kind:'mcp',enabled:true,origin:'https://team.example.test',operations:[],personal:true,
      connect:'/team-server/connect',grants:[{id:'grant-team',label:'work',name:'work',account:'',status:'active',offered:true,rename:'/r',revoke:'/v'}]}]};
  await start(page, {data});
  await page.route('**/settings/panels/connections',async route=>{
    reads++;if(mode==='late')await pending;
    await route.fulfill({json:{...fresh,member:mode==='foreign'?'other-member':'member-586'}});
  });
  await page.evaluate(()=>{location.hash='#drawer=connectors';});
  const tools = page.locator('#connectors .connection-tools');
  await page.getByRole('region', {name: 'gitlab-mcp', exact: true}).locator('summary').first().click();
  await tools.locator('summary').click();
  await expect(tools.locator('summary')).toHaveText('Show 2 tools');
  await expect(tools.getByRole('list', {name: 'gitlab-mcp tools'}).getByRole('listitem')).toHaveText(['create issue', 'list merge requests']);
  const connect=page.locator('#connectors .connection-provider').filter({has:page.getByRole('heading',{name:'new-server',exact:true})});
  await expect(connect).toBeVisible();expect(reads).toBe(1);
  await connect.locator('summary').first().click();
  await connect.getByRole('button',{name:'Connect account',exact:true}).click();
  await connect.getByLabel('new-server token').fill('SYNTHETIC-DRAFT');
  // Closing clears a draft; a failed refresh must be visible and retryable.
  await page.locator('#connectors').getByRole('button',{name:'Close',exact:true}).click();
  mode='foreign';await page.evaluate(()=>{location.hash='#drawer=connectors';});
  await expect(page.locator('#connections-view > p[role=alert]')).toContainText('did not match this member');
  await expect(connect.getByLabel('new-server token')).toHaveCount(0);
  mode='late';await page.locator('#connections-view > p[role=alert]').getByRole('button',{name:'Try again'}).click();
  await expect.poll(()=>reads).toBe(3);
  await page.locator('#connectors').getByRole('button',{name:'Close',exact:true}).click();
  release();
  mode='fresh';await page.evaluate(()=>{location.hash='#drawer=connectors';});
  await expect.poll(()=>reads).toBe(4);await expect(page.locator('#connections-view > p[role=alert]')).toHaveCount(0);
  await expect(connect).toBeVisible();
  // A token pasted low on a scrolled page saves in place; the page keeps its scroll and the result shows by the form.
  const viewport=page.viewportSize()!;await page.setViewportSize({width:viewport.width,height:420});
  const drawer=page.locator('#connectors');
  await connect.locator('summary').first().click();
  await connect.getByRole('button',{name:'Connect account',exact:true}).click();
  const scroller=await drawer.evaluateHandle(element=>{let node:HTMLElement|null=element as HTMLElement;
    while(node&&!(node.scrollHeight>node.clientHeight&&/auto|scroll/.test(getComputedStyle(node).overflowY)))node=node.parentElement;return (node||document.scrollingElement!) as HTMLElement;});
  const top=await scroller.evaluate(element=>{(element as HTMLElement).scrollTop=(element as HTMLElement).scrollHeight;return (element as HTMLElement).scrollTop;});
  expect(top).toBeGreaterThan(0);
  let posted:URLSearchParams|null=null,answer:()=>void=()=>{};const held=new Promise<void>(resolve=>answer=resolve);
  await page.route('https://app.test/new-account',async route=>{posted=new URLSearchParams(route.request().postData()!);
    expect(route.request().headers().accept).toContain('application/json');await held;
    await route.fulfill({json:{notice:'new-server is connected for your account.',ok:true,connections:{...fresh,member:'member-586',providers:fresh.providers.map((provider:any)=>provider.id!=='new-server'?provider:
      {...provider,grants:[{id:'grant-new',label:'work',name:'work',account:'',status:'active',offered:true,rename:'/r',revoke:'/v'}]})}}});});
  await connect.getByLabel('new-server token').fill('SYNTHETIC-TOKEN');
  await connect.getByRole('button',{name:'Connect account',exact:true}).click();
  const notice=connect.locator('.connection-notice');
  await expect(notice).toHaveText('Saving…');await expect(connect.getByLabel('new-server token')).toHaveValue('');
  answer();
  await expect(notice).toHaveText('new-server is connected for your account.');
  expect(posted!.get('token')).toBe('SYNTHETIC-TOKEN');
  await expect(notice).toHaveAttribute('role','status');await expect(notice).toBeInViewport();
  await expect(connect.locator('.connection-state')).toHaveText('connected');
  expect(await scroller.evaluate(element=>(element as HTMLElement).scrollTop)).toBeGreaterThan(0);
  await page.setViewportSize(viewport);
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

async function pickModelSelect(page: Page, label: string, option: string | RegExp) {
  await page.getByRole('button', {name: label}).click();
  await page.getByRole('listbox', {name: label}).getByRole('option', {name: option}).click();
}

test('each bot has its own model, picked from the model pill and back to the default', async ({page}) => {
  const otherBot = '30000000-0000-4000-8000-000000000002';
  const otherConversation = '20000000-0000-4000-8000-000000000002';
  const posted = await botModels(page, {[otherBot]: 'endpoint:qwen'});
  let streamed = false, settled = 0;
  await start(page, {chat: async (action, body) => {
    if (action === 'stream_page') {
      if (streamed) return {status: 503};
      streamed = true;
      // ADR 0225: once the pill has read, the stream says the member's model changed.
      await expect.poll(() => posted.reads).toBeGreaterThan(0);
      await new Promise(resolve => setTimeout(resolve, 500));
      settled = posted.reads!;
      return {before: ': push\n\n: push account\n\n', sse: {turns: [], next_before: null}, after: ': account model member\n\n'};
    }
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: otherBot, name: 'Writer'}]};
    if (action === 'ensure' && body.bot === otherBot) return {json: otherConversation};
    if (action === 'conversation_bot' && body.conversation === otherConversation)
      return {json: {bot: otherBot, bot_version: otherBot, name: 'Writer'}};
    if (action === 'history_page' && body.conversation === otherConversation) return {json: {turns: [], next_before: null}};
  }});
  const pill = page.locator('.promptbar-model-btn');
  await expect(pill).toHaveText('Sonnet');
  await expect.poll(() => settled).toBeGreaterThan(0);
  await expect.poll(() => posted.reads, {timeout: 3000}).toBe(settled + 1);
  await pill.click();
  const picker = page.getByRole('listbox', {name: 'Choose a model'});
  await expect(picker.getByRole('option')).toHaveCount(3);
  await expect(picker).toContainText('Sonnet (default)');
  await expect(picker).not.toContainText('per M tokens');
  await expect(picker).toContainText('Qwen');
  await expect(picker).not.toContainText('not metered');
  await picker.getByRole('option', {name: /Haiku/}).click();
  await expect(pill).toHaveText('Haiku');
  await pill.click();
  await picker.getByRole('option', {name: /Sonnet/}).click();
  await expect(pill).toHaveText('Sonnet');
  // Picking the default clears the bot's pick, so it follows a later default change.
  expect(posted).toEqual([{bot, model: 'endpoint:haiku'}, {bot, model: ''}]);
  await expect(picker).toHaveCount(0);
  // Another bot shows its own pick.
  await page.locator(`.bot-item[data-bot="${otherBot}"]`).click();
  await expect(pill).toHaveText('Qwen');
});

/** The boxes of all `count` shown elements at one moment. A menu moves while it opens, so boxes read one by one can differ. */
async function boxesOf(elements: import('@playwright/test').Locator, count: number) {
  const boxes = await elements.evaluateAll(nodes => nodes.map(node => {
    const {x, y, height} = node.getBoundingClientRect();
    return {x, y, height};
  }));
  expect(boxes.filter(box => box.height > 0)).toHaveLength(count);
  return boxes;
}

// The picker, Edit bot and the composer line name each model.
test('the model picker, Edit bot and the composer line name each model', async ({page}) => {
  await page.route('https://app.test/account/model/api/**', route => {
    const forBot = new URL(route.request().url()).searchParams.get('bot')!;
    const base = modelPicker(forBot, 'endpoint:qwen', 'endpoint:qwen');
    return route.fulfill({json: {...base, choices: [...base.choices,
      {key: 'endpoint:custom', label: 'Custom · custom-local', name: 'Custom', model: 'custom-local', rates: {input: 500000, output: 1500000}, tier: '$'}]}});
  });
  await start(page);
  const picker = page.getByRole('listbox', {name: 'Choose a model'});
  const pill = page.locator('.promptbar-model-btn');
  await expect(pill).toHaveText('Qwen');
  await pill.click();
  await expect(picker.getByRole('option', {name: 'Qwen', exact: true})).toBeVisible();
  await expect(picker.getByRole('option', {name: /Sonnet \(default\)/}).locator('.promptbar-model-row-name')).toHaveAttribute('title', / \(default\)$/);
  await expect(picker.locator('.promptbar-model-row-name')).toHaveText([
    'Custom', 'Haiku', 'Qwen', 'Sonnet (default)',
  ]);
  await expect(picker.getByRole('option', {name: /Custom/}).locator('.cost-slots.cost-tier-1')).toHaveAttribute('title', /\$0\.50 in · \$1\.50 out per M tokens/);
  await expect(picker).not.toContainText('per M tokens');
  await expect(picker.getByRole('option', {name: 'Qwen', exact: true}).locator('.promptbar-model-row-meta')).toBeHidden();
  const promptBodies = picker.locator('.promptbar-model-row-body');
  const promptCount = await promptBodies.count();
  expect(promptCount).toBe(4);
  const promptBodyBoxes = await boxesOf(promptBodies, promptCount);
  for (let i = 1; i < promptBodyBoxes.length; i++) {
    expect(Math.abs(promptBodyBoxes[i].x - promptBodyBoxes[0].x)).toBeLessThanOrEqual(0.5);
  }
  await page.keyboard.press('Escape');
  await openAgentSettings(page, 'Edit agent');
  const field = page.getByRole('button', {name: 'Model for this agent'});
  await field.click();
  const listbox = page.getByRole('listbox', {name: 'Model for this agent'});
  await expect(listbox.getByRole('option', {name: /Haiku/})).toContainText('Haiku');
  await expect(listbox.locator('.model-select-option-name')).toHaveText(['Custom', 'Haiku', 'Qwen', 'Sonnet']);
  await expect(listbox.getByRole('option', {name: /Custom/}).locator('.cost-slots.cost-tier-1')).toHaveAttribute('title', /\$0\.50 in · \$1\.50 out per M tokens/);
  await expect(listbox).not.toContainText('per M tokens');
  await expect(listbox.getByRole('option', {name: 'Qwen', exact: true}).locator('.model-select-option-meta')).toBeHidden();
  const menuBox = await listbox.boundingBox();
  expect(menuBox!.width).toBeGreaterThanOrEqual(340);
  const options = listbox.getByRole('option');
  const count = await options.count();
  expect(count).toBe(4);
  const optBoxes = await boxesOf(options, count);
  for (let i = 1; i < optBoxes.length; i++) {
    expect(optBoxes[i].y).toBeGreaterThanOrEqual(optBoxes[i - 1].y + optBoxes[i - 1].height - 0.5);
  }
  const metas = listbox.locator('.model-select-option-meta:visible');
  const metaCount = await metas.count();
  expect(metaCount).toBe(1);
  for (let i = 0; i < metaCount; i++) {
    const metaBox = await metas.nth(i).boundingBox();
    expect(metaBox!.height).toBeLessThanOrEqual(24);
  }
  const bodies = listbox.locator('.model-select-option-body');
  const bodyBoxes = await boxesOf(bodies, count);
  for (let i = 1; i < bodyBoxes.length; i++) {
    expect(Math.abs(bodyBoxes[i].x - bodyBoxes[0].x)).toBeLessThanOrEqual(0.5);
  }
});

test('a bot\'s Edit bot settings pick its model', async ({page}) => {
  await pausePillClock(page);
  let holdRead = false, readsHeld = 0, releaseRead!: () => void;
  const readGate = new Promise<void>(resolve => releaseRead = resolve);
  let current = 'endpoint:sonnet', saving = false, release!: () => void;
  const gate = new Promise<void>(resolve => release = resolve);
  const posted: unknown[] = [];
  let effort = '', jobModel = '';
  await page.route('https://app.test/account/model/api/**', async route => {
    if (route.request().method() === 'POST' && 'effort' in route.request().postDataJSON()) {
      posted.push(route.request().postDataJSON()); effort = route.request().postDataJSON().effort;
    } else if (route.request().method() === 'POST' && 'job_model' in route.request().postDataJSON()) {
      posted.push(route.request().postDataJSON()); jobModel = route.request().postDataJSON().job_model;
    } else if (route.request().method() === 'POST') {
      posted.push(route.request().postDataJSON()); saving = true;
      await gate;
      current = 'endpoint:qwen';
    }
    // The Qwen fixture accepts three effort levels; Sonnet accepts none here.
    const picker = modelPicker(bot, current, current === 'endpoint:sonnet' ? '' : current);
    // The list marks Qwen as a model with an effort to choose; Sonnet runs without thinking.
    // The owner (2026-11-21): Sonnet has a cost tier, which the line below the message box shows after the class.
    const answer = {...picker, job_choice: jobModel, choices: picker.choices.map(choice => choice.key === 'endpoint:qwen' ? {...choice, effort: true}
      : choice.key === 'endpoint:sonnet' ? {...choice, tier: '$$'} : choice),
      ...(current === 'endpoint:qwen' ? {effort, efforts: ['low', 'medium', 'high'], effort_default: 'low'} : {effort_default: 'none'})};
    if (route.request().method() === 'GET' && holdRead) {readsHeld++; await readGate;}
    return route.fulfill({json: answer});
  });
  await start(page);
  await openAgentSettings(page, 'Edit agent');
  const field = page.getByRole('button', {name: 'Model for this agent'});
  const panel = page.locator('#chat-bot-edit div.bot-model-field');
  await expect(field).toContainText('Sonnet');
  // A model with no effort to choose says so where the list would be, and the list marks the models that have one.
  await expect(panel.locator('.effort-fixed summary')).toHaveText('Effort none on this model');
  await expect(panel).toContainText(/To choose an effort, pick Qwen\b/);
  // The owner (2026-11-21): a line names the model, its class and cost tier; the chosen model's id and rates show under the list.
  await expect(field).toContainText('default');
  await expect(field).toContainText('$$');
  await expect(field.locator('.cost-slots.cost-tier-2')).toHaveAttribute('data-dim', '$$');
  await expect(panel.locator('.model-details')).toHaveText(`claude-sonnet-5 · $2 in · $10 out per M tokens`);
  await expect(page.locator('.promptbar-model-btn')).toHaveText('Sonnet');
  try {
    holdRead = true; await page.clock.runFor(60000);
    await expect.poll(() => readsHeld).toBe(1);
    await pickModelSelect(page, 'Model for this agent', /Qwen/);
    // A pick waits in the draft for Save agent; the facts follow the picked model at once.
    await expect(panel.locator('.effort-fixed')).toHaveText('Effort Choose it after you save the new model.');
    expect(saving).toBe(false);
    await page.locator('.bot-save-bar').getByRole('button', {name: 'Save agent'}).click();
    await expect.poll(() => saving).toBe(true);
    await expect(field).toContainText('Qwen');
    await expect(field).toBeDisabled();
    await expect(page.locator('.bot-save-bar').getByRole('status')).toHaveText('Saving…');
    // Pending menu state must not claim the saved model has already changed.
    await expect(page.locator('.promptbar-model-btn')).toHaveText('Sonnet');
  } catch (error) {releaseRead(); throw error;} finally { release(); }
  await expect(page.locator('.promptbar-model-btn')).toHaveText('Qwen');
  await expect(field).toBeEnabled();
  await expect(panel.getByRole('status')).toHaveCount(0);
  const stale = page.waitForResponse(response => response.url().includes('/account/model/api/') && response.request().method() === 'GET');
  holdRead = false; releaseRead(); await (await stale).finished(); await page.clock.runFor(100);
  await expect(field).toContainText('Qwen');
  await expect(page.locator('.promptbar-model-btn')).toHaveText('Qwen');
  expect(posted).toEqual([{bot, model: 'endpoint:qwen'}]);
  // The agent runs its model at its own effort, among the levels the model accepts.
  const effortField = page.getByRole('combobox', {name: 'Effort for this agent'});
  // The owner (2026-11-10): the list names the level the model runs at by default, as the Model list does.
  await expect(effortField.locator('option')).toHaveText(['Low (default)', 'Medium', 'High']);
  await expect(panel.locator('.effort-fixed')).toHaveCount(0);
  await expect(effortField).toHaveValue('low');
  await effortField.selectOption('high');
  await expect(effortField).toHaveValue('high');
  await page.locator('.bot-save-bar').getByRole('button', {name: 'Save agent'}).click();
  await expect(page.locator('.bot-save-bar').getByRole('status')).toHaveText('Saved');
  expect(posted.at(-1)).toEqual({bot, effort: 'high'});
  await effortField.selectOption('low');
  await expect(effortField).toHaveValue('low');
  await page.locator('.bot-save-bar').getByRole('button', {name: 'Save agent'}).click();
  await expect(page.locator('.bot-save-bar').getByRole('status')).toHaveText('Saved');
  expect(posted.at(-1)).toEqual({bot, effort: ''});
  // ADR 0316: the agent's background jobs can use another model; a change of the agent's model keeps that draft.
  const jobField = page.getByRole('combobox', {name: 'Model for background jobs'});
  await expect(jobField.locator('option').first()).toHaveText('Same model as this agent');
  await expect(jobField).toHaveValue('');
  await jobField.selectOption('endpoint:haiku');
  await pickModelSelect(page, 'Model for this agent', /Sonnet/);
  await pickModelSelect(page, 'Model for this agent', /Qwen/);
  await page.locator('.bot-save-bar').getByRole('button', {name: 'Save agent'}).click();
  await expect(page.locator('.bot-save-bar').getByRole('status')).toHaveText('Saved');
  expect(posted.at(-1)).toEqual({bot, job_model: 'endpoint:haiku'});
  await expect(jobField).toHaveValue('endpoint:haiku');
  await reloadShell(page);
  await expect(page.locator('.promptbar-model-btn')).toHaveText('Qwen');
});

// The owner (2026-10-19): the bot's name opens Edit bot.
test('the composer line names the model with its pill, and the agent pill toggles the panel with Edit bot', async ({page}) => {
  await botModels(page);
  await start(page);
  await expect(page.locator('.promptbar-model-btn')).toContainText('Sonnet');
  const modal = page.locator('#agent-settings');
  const edit = page.locator('#edit-bot-tab');
  // The owner (2026-11-03): the header stays hidden on a wide screen; the float's agent pill opens or closes Agent settings.
  await expect(page.locator('#chat-bot-line')).toBeHidden();
  const pill = page.locator('#agent-pill');
  await expect(pill).toHaveAttribute('aria-expanded', 'false');
  await pill.click();
  await expect(modal).toBeVisible();
  await expect(pill).toHaveAttribute('aria-expanded', 'true');
  await expect(edit).toHaveAttribute('aria-selected', 'true');
  await page.keyboard.press('Escape');
  await expect(modal).toBeHidden();
  await expect(pill).toHaveAttribute('aria-expanded', 'false');
  // The owner (2026-11-02): the chat meets the rail.
  const rail = (await page.locator('#navigation-rail').boundingBox())!, inset = async (selector: string) => (await page.locator(selector).first().boundingBox())!.x - (rail.x + rail.width);
  expect(await inset('#overview')).toBe(0);
});

test('a renamed bot shows its new name in the header, and the Edit agent modal tab stays reachable', async ({page}) => {
  // GUI sweep: the header kept the old name until the bot was reopened.
  let name = 'Research';
  await botModels(page);
  await start(page, {chat: (action, body) => {
    if (action === 'bots') return {json: [{id: bot, name, instructions: 'Short answers.'}]};
    if (action === 'conversation_bot') return {json: {bot, bot_version: bot, name}};
    if (action === 'bot_update') { name = body.name; return {json: {ok: true}}; }
  }});
  await expect(page.locator('#chat-bot-line')).toHaveText('Research');
  await openAgentSettings(page, 'Edit agent');
  const pane = page.locator('#chat-bot-edit');
  await pane.getByRole('textbox', {name: 'Agent name'}).fill('Research B');
  await pane.getByRole('button', {name: 'Save agent'}).click();
  await expect(pane.getByRole('status')).toHaveText('Saved');
  await expect(page.locator('#chat-bot-line')).toHaveText('Research B');
  await page.getByRole('tab', {name: 'Routines'}).click();
  await expect(pane).toBeHidden();
  await page.locator('#edit-bot-tab').click();
  await expect(page.locator('#edit-bot-tab')).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('#edit-bot-tab')).toBeFocused();
  await expect(pane.getByRole('textbox', {name: 'Agent name'})).toBeInViewport();
});

test('the model pill is hidden without a choice', async ({page}) => {
  await page.route('https://app.test/account/model/api/**', route => route.fulfill({json:
    {bot, choices: [], current: 'endpoint:sonnet', current_label: 'Sonnet', current_model: 'claude-sonnet-5', default: 'endpoint:sonnet', choice: '', choice_dropped: false}}));
  await start(page);
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await expect(page.locator('.composer-line-picker .status-pill.model')).toHaveCount(0);
  // The composer bar still names the model without a dropdown chevron and opens Edit agent.
  const modelBtn = page.locator('.promptbar-model-btn');
  await expect(modelBtn).toHaveText('Sonnet');
  await expect(modelBtn.getByRole('img', {name: 'Anthropic model family'})).toBeVisible();
  await modelBtn.click();
  await expect(page.locator('.bot-model-field')).toContainText('Sonnet');
  await expect(page.locator('.bot-model-field').getByRole('img', {name: 'Anthropic model family'})).toBeVisible();
  await expect(page.locator('.bot-model-field')).toContainText('People › Groups');
});

// ADR 0200: no built-in model remains; a company without one says so on the composer line.
test('the composer line says the company has no model yet', async ({page}) => {
  const text = 'Your company has no model yet. An administrator can add one in Admin › Models.';
  await page.route('https://app.test/account/model/api/**', route => route.fulfill({json:
    {bot, choices: [], current: '', current_label: '', current_model: '', default: '', choice: '', choice_dropped: false, no_model: text}}));
  await start(page);
  await expect(page.locator('.composer-line-no-model')).toHaveText('· ' + text);
  await expect(page.locator('.promptbar-model-btn')).toHaveCount(0);
  // Edit bot and /model name a missing model and who can fix it, instead of showing nothing.
  const missing = 'This agent has no working model. A company admin can change the company model in Admin › Models, or allow more models in People › Groups.';
  await openAgentSettings(page, 'Edit agent');
  const field = page.locator('.bot-model-field');
  await expect(field).toContainText('No working model');
  await expect(field.getByRole('status')).toHaveText(missing);
  await page.keyboard.press('Escape');
  await typeAndSend(page, '/model');
  await expect(page.locator('.chat-command-notice')).toHaveText(missing);
  // With choices, Edit bot shows the picker with no model selected.
  await page.unroute('https://app.test/account/model/api/**');
  await page.route('https://app.test/account/model/api/**', route => route.fulfill({json: {...modelPicker(bot, ''), current_label: '', current_model: ''}}));
  await reloadShell(page);
  await openAgentSettings(page, 'Edit agent');
  const picker = field.getByRole('button', {name: 'Model for this agent'});
  await expect(picker).toContainText('No working model: choose one');
  await expect(field.getByRole('status')).toHaveText('This agent has no working model. Choose one here.');
});

test('the model pill explains a pick that is no longer allowed', async ({page}) => {
  await page.route('https://app.test/account/model/api/**', route => route.fulfill({json: modelPicker(bot, 'endpoint:sonnet', '', true)}));
  await start(page);
  const pill = page.locator('.promptbar-model-btn');
  await expect(pill).toHaveText('Sonnet · default');
  await pill.click();
  await expect(page.getByRole('listbox', {name: 'Choose a model'})).toContainText('The model you chose for this agent is no longer allowed, so it uses the default.');
});

test('a refused pick says why and keeps the current model', async ({page}) => {
  let release!: () => void;
  let gate = new Promise<void>(resolve => release = resolve);
  await page.route('https://app.test/account/model/api/**', async route => {
    if (route.request().method() === 'POST') {
      await gate;
      return route.fulfill({status: 409, json: {error: 'Choose one of the listed models.'}});
    }
    return route.fulfill({json: modelPicker(bot, 'endpoint:sonnet')});
  });
  await start(page);
  const pill = page.locator('.promptbar-model-btn');
  await pill.click();
  const picker = page.getByRole('listbox', {name: 'Choose a model'});
  try {
    await picker.getByRole('option', {name: /Haiku/}).click();
    await expect(picker.getByRole('option', {name: /Haiku/})).toHaveAttribute('aria-selected', 'true');
    await expect(picker.getByRole('status')).toHaveText('Saving model choice…');
  } finally { release(); }
  await expect(page.locator('#app-toast-stack .app-toast-error[role="alert"] .app-toast-text')).toHaveText('Choose one of the listed models.');
  await expect(picker.getByRole('alert')).toHaveCount(0);
  await expect(picker.getByRole('option', {name: /Sonnet/})).toHaveAttribute('aria-selected', 'true');
  await expect(picker.getByRole('status')).toHaveCount(0);
  await expect(pill).toHaveText('Sonnet');
  await page.keyboard.press('Escape');
  gate = new Promise<void>(resolve => release = resolve);
  await openAgentSettings(page, 'Edit agent');
  const field = page.getByRole('button', {name: 'Model for this agent'});
  const panel = page.locator('.bot-edit-section').filter({has: field});
  try {
    await pickModelSelect(page, 'Model for this agent', /Haiku/);
    await expect(field).toContainText('Haiku');
    await page.locator('.bot-save-bar').getByRole('button', {name: 'Save agent'}).click();
    await expect(page.locator('.bot-save-bar').getByRole('status')).toHaveText('Saving…');
  } finally { release(); }
  await expect(panel.getByRole('alert')).toHaveText('Choose one of the listed models.');
  await expect(field).toContainText('Sonnet');
  await expect(field).toBeEnabled();
  await expect(panel.getByRole('status')).toHaveCount(0);
});

// ADR 0133, 2026-10-10: a room routine waits for its bot owner's approval in the room.

// The rooms snapshot pauses in a hidden tab, and a show resumes it at its due time.
test('the rooms snapshot keeps its 60-second read when the tab is hidden and shown more often than that', async ({page}) => {
  await page.clock.install({time: new Date('2030-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T00:00:01Z'));
  await page.addInitScript(() => {
    const w = window as any; w.testHidden = false;
    Object.defineProperty(document, 'hidden', {get: () => w.testHidden, configurable: true});
    Object.defineProperty(document, 'visibilityState', {get: () => w.testHidden ? 'hidden' : 'visible', configurable: true});
  });
  const {data} = roomsFixture();
  let reads = 0;
  await start(page, {data});
  await page.route('https://app.test/company/rooms/snapshot', route => { reads++; return route.fulfill({json: data.snapshots.rooms}); });
  await showRooms(page);
  const setHidden = (hidden: boolean) => page.evaluate(hidden => {
    (window as any).testHidden = hidden; document.dispatchEvent(new Event('visibilitychange'));
  }, hidden);
  // Each round is 40 s shown, then 10 s hidden, and ends with the tab shown at 50, 100 and 150 s.
  // Before an internal issue's due time, every show restarted the full interval, so this pattern never read.
  // A show that read at once would read three more times. The 60 s cadence reads at 60 s
  // and 120 s, both inside shown windows, and is next due at 180 s.
  for (let i = 0; i < 3; i++) {
    await page.clock.runFor(40000);
    await setHidden(true);
    await page.clock.runFor(10000);
    await setHidden(false);
  }
  await expect.poll(() => reads).toBe(2);
  // The tab is shown here; the read due at 180 s has not come yet.
  await page.clock.runFor(29999);
  expect(reads).toBe(2);
});

test('a room routine shows its exact terms to the bot owner, who approves it, and its creator or owner cancels it', async ({page}) => {
  const {data, routine, thread} = roomsFixture();
  let current: any = routine;
  const decisions: any[] = [];
  await start(page, {data, chat: (action, body) => {
    if (action !== 'room_routine') return undefined;
    decisions.push(body);
    current = body.decision === 'approve' ? {...routine, state: 'active', approve: undefined} : {...routine, state: 'ended', reason: 'canceled'};
    return {json: body.decision === 'approve' ? {state: 'active', due: routine.due} : {state: 'ended', reason: 'canceled'}};
  }});
  // Registered after start, so it takes precedence over the shell's chat routes.
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([current]))}\n\n`}));
  await openRoom(page);
  const card = page.getByRole('group', {name: 'Approve the routine for Assistant'});
  await expect(card).toBeVisible();
  await expect(card).toContainText('Bob Builder set up a routine for your agent Assistant');
  await expect(card.locator('.room-routine-terms')).toContainText('Post the open GitLab issues.');
  await expect(card.locator('.room-routine-terms')).toContainText('Your Example mail');
  await expect(card.locator('.room-routine-terms')).toContainText('Alice Admin, Bob Builder');
  await expect(card.locator('.room-routine-terms')).toContainText('Every week');
  await expect(page.locator('.room-post.routine .bot-tag')).toHaveText('Routine');
  await card.getByRole('button', {name: 'Approve'}).click();
  await expect.poll(() => decisions[0]).toEqual({room: '50000000-0000-4000-8000-000000000001', routine: routine.id, decision: 'approve'});
  // The stream's next read shows it active; cancel asks first and Keep leaves it.
  await expect(card).toBeHidden({timeout: 10_000});
  // The routines are a pane of the room settings modal, with the count against the room's limit.
  await page.locator('#show-panel').click();
  const list = page.getByRole('region', {name: 'Room routines'});
  await expect(list.locator('.room-pane-head')).toHaveText('Routines 1 of 8');
  await expect(list.locator('.room-routine')).toContainText('Active');
  await list.getByRole('button', {name: 'Cancel…'}).click();
  await list.getByRole('button', {name: 'Keep'}).click();
  expect(decisions).toHaveLength(1);
  await list.getByRole('button', {name: 'Cancel…'}).click();
  await list.getByRole('button', {name: 'Cancel routine'}).click();
  await expect.poll(() => decisions[1]?.decision).toBe('cancel');
  await expect(list.locator('.room-routine')).toContainText('Ended: canceled.', {timeout: 10_000});
  // An ended routine shows no next run.
  await expect(list.locator('.room-routine')).not.toContainText('next');
});

test('a declined answer\'s notice sits under the question it was for, not under a later post', async ({page}) => {
  const {data, thread} = roomsFixture();
  const value: any = thread([]);
  value.posts = [
    {id: 'q1', sequence: 0, author_kind: 'member', author: 'bob', author_name: 'Bob Builder', text: 'First question', created: 1_800_000_000},
    {id: 'q2', sequence: 1, author_kind: 'member', author: 'bob', author_name: 'Bob Builder', text: 'Later question', created: 1_800_000_100},
    // ADR 0254, 2026-11-12: an agent's answer asks another agent, whose answer is not hidden under a nested answer.
    {id: 'a1', sequence: 4, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', text: 'Please check it, @Checker.',
      created: 1_800_000_150, reply_to: 'q2', turn: 't1'},
    {id: 'a2', sequence: 5, author_kind: 'bot', author: 'rb2', author_name: 'Checker', text: 'Checked: it is right.',
      created: 1_800_000_160, reply_to: 'a1', turn: 't2'},
    {id: 'n1', sequence: 2, author_kind: 'notice', author: 'rb1', author_name: 'Assistant', text: 'Assistant did not answer.',
      created: 1_800_000_200, reply_to: 'q1'},
    // A notice whose question this member cannot see stays where it was posted.
    {id: 'n2', sequence: 3, author_kind: 'notice', author: 'rb1', author_name: 'Assistant', text: 'Assistant did not answer again.',
      created: 1_800_000_300, reply_to: 'hidden'}];
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(value)}\n\n`}));
  await openRoom(page);
  // ADR 0178: each question and what answers it are one group in the thread.
  const items = page.locator('#room-history .room-exchange > .room-post, #room-history .room-notice:not([role="status"])');
  await expect(items).toHaveCount(5);
  await expect(items.nth(0)).toContainText('First question');
  await expect(items.nth(1)).toHaveText('Assistant did not answer.');
  await expect(items.nth(2)).toContainText('Later question');
  await expect(items.nth(3)).toContainText('Checked: it is right.');
  await expect(items.nth(4)).toHaveText('Assistant did not answer again.');
  await expect(page.locator('#room-history')).toContainText('Please check it, @Checker.');
});

test('a member sees why a routine paused and cannot approve or cancel another member\'s routine', async ({page}) => {
  const {data, routine, thread} = roomsFixture();
  const paused = {...routine, state: 'paused', reason: 'audience-changed', mine: false, created_by_me: false, approve: undefined};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([paused]))}\n\n`}));
  await openRoom(page);
  await page.locator('#show-panel').click();
  const list = page.getByRole('region', {name: 'Room routines'});
  await expect(list).toBeVisible();
  await expect(list.locator('.room-routine')).toContainText("Paused: the room's members changed since its owner approved it.");
  await expect(page.getByRole('group', {name: /Approve the routine/})).toHaveCount(0);
  await expect(list.getByRole('button', {name: 'Cancel…'})).toHaveCount(0);
});

// 2026-10-11: the room's name stayed in the header after a bot was chosen,
// so a click on the bot already open looked as if it did nothing.
test('choosing a bot after a room hands the header back to the bot', async ({page}) => {
  const {data, thread} = roomsFixture();
  const cachedPost = {id: 'p-cached', sequence: 0, author_kind: 'member', author: 's-alice', author_name: 'Alice Admin', text: 'Cached room hello', created: 1_800_000_000};
  const freshPost = {id: 'p-fresh', sequence: 1, author_kind: 'member', author: 's-alice', author_name: 'Alice Admin', text: 'Fresh room update', created: 1_800_000_060};
  const initialThread: any = thread([]);
  initialThread.posts = [cachedPost];
  const updatedThread: any = thread([]);
  updatedThread.posts = [cachedPost, freshPost];
  let authorizes = 0, roomOpens = 0;
  let releaseRoomStream: (() => void) | null = null;
  await start(page, {data, chat: action => {
    if (action === 'authorize') { authorizes++; return {json: {csrf: 'shared-csrf'}}; }
    return undefined;
  }});
  await page.route('https://app.test/chat/api/room_stream', async route => {
    roomOpens++;
    if (roomOpens === 1) {
      return route.fulfill({contentType: 'text/event-stream', body: `data: ${JSON.stringify(initialThread)}\n\n`});
    }
    await new Promise<void>(resolve => { releaseRoomStream = resolve; });
    return route.fulfill({contentType: 'text/event-stream', body: `data: ${JSON.stringify(updatedThread)}\n\n`});
  });
  const line = page.locator('#chat-bot-line');
  await expect(line).toHaveText('Assistant');
  await page.locator('.rail-strip-button[aria-label="Rooms"]').hover();
  await expect(page.locator('.rail-tooltip')).toHaveText('Rooms');
  await expect(page.locator('.rail-tooltip')).toBeVisible();
  await openRoom(page);
  await expect(line).toHaveText('TEST');
  await expect(page.getByText('Cached room hello', {exact: true})).toBeVisible();
  await showBots(page);
  await page.locator('#bot-list [data-bot]').first().click();
  await expect(page.locator('#bots')).toBeVisible();
  await expect(line).toHaveText('Assistant');
  // Returning to the room reuses the shared chat token (0 extra /chat/authorize calls) and paints the
  // cached thread immediately while the live room_stream reconnects in the background.
  await openRoom(page);
  await expect(page.getByText('Cached room hello', {exact: true})).toBeVisible();
  expect(authorizes).toBe(1);
  await expect.poll(() => releaseRoomStream !== null).toBe(true);
  releaseRoomStream!();
  await expect(page.getByText('Fresh room update', {exact: true})).toBeVisible();
});

// 2026-10-11: a reload kept the address of a conversation whose bot was gone
// and stranded the page on "This bot is unavailable". A reload of a
// conversation this tab opened itself moves on; a followed link keeps its
// history, on every reload of the tab (the tests below).
const otherBot = '30000000-0000-4000-8000-000000000002';
const otherConversation = '20000000-0000-4000-8000-000000000002';
const reloadChat = (page: Page) => page.reload().then(async () => {
  await page.addStyleTag({content: asset('home.css')});
  await page.addScriptTag({content: asset('chat-assets/' + bundle)});
  await page.addScriptTag({content: asset('app.js')});
});
// The fixture's conversation opens; ``state.gone`` then removes its bot.
function goneBotChat(state: {gone: boolean, writer?: {suspended?: boolean}, failOther?: boolean}, opened: string[] = []) {
  return (action: string, body: any): ChatAnswer => {
    if (action === 'history_page') {
      if (state.failOther && body.conversation === otherConversation) return {status: 500, json: {}};
      opened.push(body.conversation); return {json: {turns: [], next_before: null}};
    }
    if (action === 'bots') return {json: [...state.gone ? [] : [{id: bot, name: 'Assistant', default: true}],
      {id: otherBot, name: 'Writer', ...state.writer}]};
    if (action === 'conversation_bot') {
      if (body.conversation === conversation && state.gone) return {status: 404, json: {}};
      if (body.conversation === otherConversation) return {json: {bot: otherBot, bot_version: otherBot, name: 'Writer'}};
    }
    if (action === 'active') return {json: [{bot, conversation}, {bot: otherBot, conversation: otherConversation}]};
    if (action === 'conversations') return {json: [{conversation, bot, turns: 1, updated: 2, title: 'Current'},
      {conversation: otherConversation, bot: otherBot, turns: 1, updated: 1, title: 'Writing'}]};
    return undefined;
  };
}

test('a reload onto a conversation whose bot is gone opens the latest live conversation', async ({page}) => {
  const {data} = roomsFixture();
  const state = {gone: false}, opened: string[] = [];
  await start(page, {data, chat: goneBotChat(state, opened)});
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await expect(page).toHaveURL(new RegExp('#conversation=' + conversation));
  state.gone = true;
  await reloadChat(page);
  await expect(page).toHaveURL(new RegExp('#conversation=' + otherConversation));
  await expect(page.locator('#chat-bot-line')).toHaveText('Writer');
  await expect(page.locator('#chat-error')).toHaveText('The agent for that conversation is no longer available; your latest conversation was opened.');
  expect(opened).toEqual([conversation, conversation, otherConversation]);
});

// The page told a reload from a followed link by the browser's
// navigation type, so reloading a followed link moved away from it.
test('a followed link to a conversation whose bot is gone keeps its history on every reload', async ({page}) => {
  const {data} = roomsFixture();
  const dead = '20000000-0000-4000-8000-000000000009';
  const opened: string[] = [];
  await start(page, {data, hash: '#conversation=' + dead, chat: (action, body) => {
    if (action === 'history_page') { opened.push(body.conversation); return {json: {turns: [], next_before: null}}; }
    if (action === 'conversation_bot' && body.conversation === dead) return {status: 404, json: {}};
    if (action === 'active') return {json: [{bot, conversation}]};
    if (action === 'conversations') return {json: [
      {conversation: dead, bot: '30000000-0000-4000-8000-00000000000f', turns: 1, updated: 2, title: 'Old'},
      {conversation, bot, turns: 1, updated: 1, title: 'Current'}]};
    return undefined;
  }});
  await expect(page.locator('#chat-error')).toContainText('This agent is unavailable.');
  await reloadChat(page);
  await expect(page.locator('#chat-error')).toContainText('This agent is unavailable.');
  await page.waitForTimeout(500);
  await expect(page).toHaveURL(new RegExp('#conversation=' + dead));
  expect(opened).toEqual([dead, dead]);
});

// A move whose open failed left a blank page with no message.
test('a failed move off a dead conversation says what to do', async ({page}) => {
  const {data} = roomsFixture();
  const state = {gone: false, failOther: false};
  await start(page, {data, chat: goneBotChat(state)});
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  state.gone = true; state.failOther = true;
  await reloadChat(page);
  await expect(page.locator('#chat-error')).toHaveText('Your latest conversation could not be opened. Choose an agent from the sidebar, or reload this page to try again.');
});

// With every bot suspended, the move opened a suspended bot.
test('with every other bot suspended, the move opens nothing and says why', async ({page}) => {
  const {data} = roomsFixture();
  const state = {gone: false, writer: {suspended: true}};
  const requests: string[] = [];
  await start(page, {data, chat: (action, body) => { requests.push(action); return goneBotChat(state)(action, body); }});
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  state.gone = true;
  await page.route('https://app.test/chat/api/conversations', route => route.fulfill({json: [
    {conversation, bot, turns: 1, updated: 2, title: 'Current'}]}));
  await reloadChat(page);
  await expect(page.locator('#chat-error')).toHaveText('All your agents are suspended, so no other conversation was opened. Your saved history is retained. Ask your company administrator to resume an agent.');
  await expect(page).toHaveURL(new RegExp('#conversation=' + conversation));
  expect(requests).not.toContain('ensure');
});

test('a first visit with every bot suspended starts no conversation', async ({page}) => {
  const requests: string[] = [];
  await start(page, {chat: action => {
    requests.push(action);
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true, suspended: true}]};
    if (action === 'conversations') return {json: []};
    return undefined;
  }});
  await expect(page.locator('#chat-error')).toHaveText('All your agents are suspended, so no other conversation was opened. Your saved history is retained. Ask your company administrator to resume an agent.');
  expect(requests).not.toContain('ensure');
  expect(requests).not.toContain('history_page');
});

// 2026-10-11, iteration 795: a plain visit opened the member's newest
// conversation even though its bot was gone, then moved on and said so on
// every visit; and the first click on another bot after that did nothing.
test('a visit skips a newest conversation whose bot is gone, and the first bot click opens that bot', async ({page}) => {
  const dead = '20000000-0000-4000-8000-000000000009';
  const writer = '30000000-0000-4000-8000-000000000002';
  const writerConversation = '20000000-0000-4000-8000-000000000002';
  const opened: string[] = [];
  await start(page, {chat: (action, body) => {
    if (action === 'history_page') { opened.push(body.conversation); return {json: {turns: [], next_before: null}}; }
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: writer, name: 'Writer'}]};
    if (action === 'conversation_bot') {
      if (body.conversation === dead) return {status: 404, json: {}};
      if (body.conversation === writerConversation) return {json: {bot: writer, bot_version: writer, name: 'Writer'}};
    }
    if (action === 'active') return {json: [{bot, conversation}, {bot: writer, conversation: writerConversation}]};
    if (action === 'conversations') return {json: [
      {conversation: dead, bot: '30000000-0000-4000-8000-00000000000f', turns: 1, updated: 3, title: 'Old'},
      {conversation, bot, turns: 1, updated: 2, title: 'Current'},
      {conversation: writerConversation, bot: writer, turns: 1, updated: 1, title: 'Writing'}]};
    if (action === 'ensure' && body.bot === writer) return {json: writerConversation};
    return undefined;
  }});
  const line = page.locator('#chat-bot-line');
  await expect(line).toHaveText('Assistant');
  await expect(page).toHaveURL(new RegExp('#conversation=' + conversation));
  await expect(page.locator('#chat-error')).toBeHidden();
  expect(opened).not.toContain(dead);
  await showBots(page);
  await page.locator(`.bot-item[data-bot="${writer}"]`).click();
  await expect(line).toHaveText('Writer');
  await expect(page).toHaveURL(new RegExp('#conversation=' + writerConversation));
});

// 2026-10-11, iteration 795: inside a room the header still showed the last
// bot's model pill, and after the room the avatar kept that bot's letter.
test('a room covers the bot\'s model and icon, and the next bot shows its own', async ({page}) => {
  const {data} = roomsFixture();
  const writer = '30000000-0000-4000-8000-000000000002';
  const writerConversation = '20000000-0000-4000-8000-000000000002';
  await botModels(page);
  await start(page, {data, chat: (action, body) => {
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: writer, name: 'Writer'}]};
    if (action === 'conversation_bot' && body.conversation === writerConversation) return {json: {bot: writer, bot_version: writer, name: 'Writer'}};
    if (action === 'ensure' && body.bot === writer) return {json: writerConversation};
    if (action === 'history_page' && body.conversation === writerConversation) return {json: {turns: [], next_before: null}};
    return undefined;
  }});
  const avatar = page.locator('#chat-bot-avatar'), pill = page.locator('.promptbar-model-btn');
  await expect(avatar).toHaveText('A');
  await expect(pill).toBeVisible();
  const strip = page.locator('.run-strip');
  await expect(strip).toBeVisible();
  await openRoom(page);
  await expect(page.locator('#chat-bot-line')).toHaveText('TEST');
  // The bot chat's run strip does not show over a room; the header names the room's facts.
  await expect(strip).toBeHidden();
  await expect(page.locator('.chat-head .room-facts')).toHaveText('2 people · 1 agent · open to the company');
  await expect(pill).toBeHidden();
  await expect(avatar.locator('.room-avatar-tile')).toHaveCount(3);
  expect(await avatar.evaluate(element => getComputedStyle(element, '::after').content)).toBe('none');
  // The bot chat's reads line and the computer's caption do not show over a room; Room settings replaces the right sidebar.
  await expect(page.locator('.composer-line')).toBeHidden();
  await expect(page.locator('#panel')).toBeHidden();
  await expect(page.locator('#show-panel')).toHaveAccessibleName('Room settings');
  // The room panel replaces the agent's tabs and views.
  await expect(page.getByRole('group', {name: 'Agent panel views'})).toBeHidden();
  await showBots(page);
  await page.locator(`.bot-item[data-bot="${writer}"]`).click();
  await expect(page.locator('#chat-bot-line')).toHaveText('Writer');
  await expect(avatar).toHaveText('W');
  await expect(pill).toBeVisible();
  // The owner (2026-11-02): the bot's panel shows Computer with its caption.
  await expect(page.locator('.panel-top .cap:visible')).toHaveText('Computer');
  await expect(page.locator('#panel #open-settings')).toHaveCount(0);
  await expect(page.locator('#computer')).toBeVisible();
  await expect(page.locator('.room-facts')).toHaveCount(0);
});

// Room-Console: each post has its 24-hour time and author in a left column, the viewer's own
// posts say "you", a question's answers say how many bots were asked, and a divider names another day.
test('room posts show a 24-hour time column, "you", the bots asked, and day dividers', async ({page}) => {
  const {data, thread} = roomsFixture();
  const value: any = thread([]);
  const now = Math.floor(Date.now() / 1000) - 60;
  value.room.members = [{subject: 's-alice', name: 'Alice Admin'}, {subject: 's-bob', name: 'Bob Builder'}];
  value.room.bots.push({id: 'rb2', owner: 's-bob', bot: 'x', owner_name: 'Bob Builder', name: 'Research'});
  value.posts = [
    {id: 'q1', sequence: 0, author_kind: 'member', author: 's-bob', author_name: 'Bob Builder', text: 'Compare the caps.', created: 1_800_000_000},
    {id: 'a1', sequence: 1, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', text: 'Birch caps at one times fees.',
      created: 1_800_000_090, reply_to: 'q1', turn: 't1'},
    {id: 'q2', sequence: 2, author_kind: 'member', author: 's-alice', author_name: 'Alice Admin', text: 'Thanks.', created: now}];
  value.pending = [{turn: 't2', bot_name: 'Research', post: 'q1', state: 'running'}];
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(value)}\n\n`}));
  await openRoom(page);
  const history = page.locator('#room-history');
  // The fixture member's zone is Europe/London: 1 800 000 000 is 08:00 on Friday 15 January 2027.
  const question = history.locator('.room-post.columned', {hasText: 'Compare the caps.'});
  await expect(question.locator('.room-when')).toHaveText('08:00Bob Builder');
  await expect(question.locator('.room-when time')).toHaveAttribute('title', /2027/);
  // Answers have no column of their own; each one carries its time.
  await expect(history.locator('.room-answer-row > .room-when')).toHaveCount(0);
  // The owner (2026-10-23): the viewer's own post reads "You" and is named so for a screen reader.
  await expect(history.locator('.room-post.columned', {hasText: 'Thanks.'}).locator('.room-who')).toHaveText('You');
  await expect(history.getByRole('article', {name: 'Bob Builder, 08:00'})).toContainText('Compare the caps.');
  await expect(history.locator('.room-post.columned', {hasText: 'Thanks.'}).locator('.room-when time')).toHaveText(/^\d\d:\d\d$/);
  const days = history.getByRole('separator');
  await expect(days).toHaveCount(2);
  await expect(days.first()).toHaveText('Fri, Jan 15, 2027');
  // The answer keeps its own time on its line, not in the column.
  await expect(history.locator('.room-answers .room-post.bot .room-author time')).toHaveText('08:01');
  const [when, body] = await Promise.all([question.locator('.room-when').boundingBox(), question.locator('.room-post-body').boundingBox()]);
  expect(body!.x).toBeGreaterThan(when!.x + when!.width);
});

// 2026-10-11, iteration 795: a room opened while a reload was still moving
// off a conversation whose bot is gone was replaced by that move.
test('a room opened during the move off a dead conversation stays open', async ({page}) => {
  await observeFixtureRequests(page, {observe: ['/chat/api/conversations']});
  const {data} = roomsFixture();
  const state = {gone: false};
  await start(page, {data, chat: goneBotChat(state)});
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  state.gone = true;
  let reads = 0, release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  await page.route('https://app.test/chat/api/conversations', async route => {
    if (++reads > 1) await pending;
    await route.fulfill({json: [{conversation, bot, turns: 1, updated: 2, title: 'Current'},
      {conversation: otherConversation, bot: otherBot, turns: 1, updated: 1, title: 'Writing'}]});
  });
  try {
    await reloadChat(page);
    await expect(page.locator('#chat-error')).toContainText('This agent is unavailable.');
    await expect.poll(() => reads).toBeGreaterThan(1);
    await openRoom(page);
    await expect(page.locator('#chat-bot-line')).toHaveText('TEST');
    release();
    await settleFixtureRequests(page);
    await expect(page.locator('#chat-bot-line')).toHaveText('TEST');
    await expect(page).toHaveURL(new RegExp('#conversation=' + conversation));
  } finally { release(); }
});

test('the approval card sits after the posts, and a failed bot list offers a retry instead of "all here"', async ({page}) => {
  const {data, routine, thread} = roomsFixture();
  data.snapshots.rooms.rooms[0].bots = [];
  let failing = true;
  await start(page, {data, chat: action => action === 'bots' && failing ? {status: 500, json: {}} : undefined});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([routine]))}\n\n`}));
  await openRoom(page);
  const card = page.getByRole('group', {name: 'Approve the routine for Assistant'});
  await expect(card).toBeVisible();
  // The card follows the last post, where the member is looking.
  expect(await page.locator('#room-history').evaluate(history => {
    const items = [...history.querySelectorAll('.room-post, [role="group"]')];
    return items.findIndex(item => item.matches('[role="group"]')) > items.findIndex(item => item.matches('.room-post'));
  })).toBe(true);
  await page.locator('#show-panel').click();
  const bots = page.getByRole('region', {name: 'Agents'});
  // The viewer's own entry names what it adds, not "Me" (GUI sweep).
  await expect(bots.getByLabel('Whose agent').locator('option[value="alice"]')).toHaveText('Your own agents');
  await bots.getByLabel('Whose agent').selectOption('alice');
  await expect(bots).not.toContainText('All your agents are already here');
  const retry = bots.getByRole('button', {name: 'Your agents could not be loaded. Try again'});
  await expect(retry).toBeVisible();
  failing = false;
  await retry.click();
  const which = bots.getByRole('button', {name: 'Which of your agents'});
  await expect(which).toContainText('Assistant');
  await which.click();
  await expect(page.getByRole('listbox', {name: 'Which of your agents'}).getByRole('option')).toHaveText([/Assistant/]);
});

test('a member adds their own bot in one step and asks for a colleague\'s bot with a request', async ({page}) => {
  const {room, data, thread} = roomsFixture();
  data.snapshots.rooms.rooms[0].bots = [];
  const second = '70000000-0000-4000-8000-000000000001';
  const posted: Record<string, string>[] = [];
  await start(page, {data, chat: action => action === 'bots'
    ? {json: [{id: bot, name: 'Assistant', default: true}, {id: second, name: 'Researcher'}, {id: 'x', name: 'Shared', shared: true}]} : undefined});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify({...thread([]), room: {...thread([]).room, bots: []}})}\n\n`}));
  await page.route('https://app.test/r/invite', route => {
    posted.push(Object.fromEntries(new URLSearchParams(route.request().postData() || '')));
    route.fulfill({json: {notice: 'Done.', snapshot: data.snapshots.rooms}});
  });
  await openRoom(page);
  await page.locator('#show-panel').click();
  const bots = page.getByRole('region', {name: 'Agents'});
  await bots.getByLabel('Whose agent').selectOption('alice');
  // Only the member's own bots are offered, and adding one needs no invitation.
  const which = bots.getByRole('button', {name: 'Which of your agents'});
  await expect(which).toContainText('Choose an agent');
  await expect(bots.getByRole('button', {name: 'Add'})).toBeDisabled();
  await which.click();
  const list = page.getByRole('listbox', {name: 'Which of your agents'});
  await expect(list.locator('.model-select-option-name')).toHaveText(['Assistant', 'Researcher']);
  await list.getByRole('option', {name: /Researcher/}).click();
  await expect(which).toContainText('Researcher');
  await bots.getByRole('button', {name: 'Add'}).click();
  await expect(bots.getByLabel('Whose agent')).toHaveValue('');
  expect(posted[0]).toMatchObject({room, owner: 'alice', bot: second});
  // A colleague's bot is a request they answer by choosing one of theirs.
  await bots.getByLabel('Whose agent').selectOption('bob');
  await expect(bots.getByLabel('Which of your agents')).toHaveCount(0);
  await expect(bots).toContainText('They choose which of their agents joins. It joins when they accept.');
  await bots.getByRole('button', {name: 'Send request'}).click();
  await expect.poll(() => posted[1]).toMatchObject({room, owner: 'bob'});
  expect(posted[1].bot).toBeUndefined();
});

test('the room agent selector supports search and keyboard selection', async ({page}) => {
  const {data, thread} = roomsFixture();
  data.snapshots.rooms.rooms[0].bots = [];
  const ownBots = [
    {id: '30000000-0000-4000-8000-000000000001', name: 'Assistant', default: true, instructions: 'General workspace helper.'},
    {id: '30000000-0000-4000-8000-000000000002', name: 'Research Analyst', icon: 'search', instructions: 'Synthesize market reports.'},
    {id: '30000000-0000-4000-8000-000000000003', name: 'Market & Competitor Watch', icon: 'radar', instructions: 'Track competitor launches.'},
    {id: '30000000-0000-4000-8000-000000000004', name: 'Sales Follow-up', icon: 'mail', instructions: 'Draft crisp client follow-ups.'},
    {id: '30000000-0000-4000-8000-000000000005', name: 'Release Notes', icon: 'book', instructions: 'Summarize shipped changes.'},
    {id: '30000000-0000-4000-8000-000000000006', name: 'QA Triage', icon: 'bug', instructions: 'Group incoming regressions.'},
  ];
  await start(page, {data, chat: action => action === 'bots' ? {json: ownBots} : undefined});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify({...thread([]), room: {...thread([]).room, bots: []}})}\n\n`}));
  await openRoom(page);
  await page.locator('#show-panel').click();
  const bots = page.getByRole('region', {name: 'Agents'});
  await bots.getByLabel('Whose agent').selectOption('alice');
  const which = bots.getByRole('button', {name: 'Which of your agents'});
  await which.click();
  const list = page.getByRole('listbox', {name: 'Which of your agents'});
  const search = list.getByRole('searchbox', {name: 'Search agents'});
  await expect(search).toBeVisible();
  await search.fill('sales');
  await expect(list.locator('.model-select-option-name').first()).toHaveText('Sales Follow-up');
  await page.keyboard.press('Enter');
  await expect(list).toHaveCount(0);
  await expect(which).toContainText('Sales Follow-up');
  // Re-opening and pressing Escape closes without changing selection.
  await which.click();
  await expect(list).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(list).toHaveCount(0);
  await expect(which).toContainText('Sales Follow-up');
});

test('leaving, removing a bot and removing a person each ask first, and the last person cannot leave', async ({page}) => {
  const {room, data, thread} = roomsFixture();
  const posted: Record<string, Record<string, string>[]> = {};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([]))}\n\n`}));
  for (const path of ['leave', 'remove', 'remove-member']) {
    await page.route(`https://app.test/r/${path}`, route => {
      (posted[path] ||= []).push(Object.fromEntries(new URLSearchParams(route.request().postData() || '')));
      const next = structuredClone(data.snapshots.rooms);
      if (path === 'remove-member') next.rooms[0].members = [next.rooms[0].members[0]];
      route.fulfill({json: {notice: 'Done.', snapshot: next}});
    });
  }
  await openRoom(page);
  await page.locator('#show-panel').click();
  const foot = page.locator('.room-panel-foot');
  await foot.getByRole('button', {name: 'Leave room…'}).click();
  await expect(foot).toContainText('Leave “TEST”? Your agents leave with you.');
  await foot.getByRole('button', {name: 'Stay'}).click();
  const bots = page.getByRole('region', {name: 'Agents'});
  await bots.locator('.room-bot-manage summary').click();
  await bots.getByRole('button', {name: 'Remove…'}).click();
  await bots.getByRole('button', {name: 'Keep'}).click();
  await bots.getByRole('button', {name: 'Remove…'}).click();
  await bots.getByRole('button', {name: 'Remove', exact: true}).click();
  await expect.poll(() => posted.remove?.[0]).toMatchObject({room, participant: 'rb1'});
  // Only the creator sees Remove, and never for themself.
  const people = page.getByRole('region', {name: 'People'});
  await expect(people.getByRole('button', {name: /Remove .* from the room/})).toHaveCount(1);
  await people.getByRole('button', {name: 'Remove Bob Builder from the room'}).click();
  await expect(people).toContainText('Remove Bob Builder? Their agents leave with them.');
  // The confirmation takes its own full-width line, so the name keeps its width.
  const row = people.locator('li', {has: page.locator('.room-confirm')});
  const [whole, confirmBox, rowBox] = await Promise.all([row.locator('.room-person').evaluate(el => el.scrollWidth <= el.clientWidth),
    row.locator('.room-confirm').boundingBox(), row.boundingBox()]);
  expect(whole).toBe(true);
  expect(confirmBox!.width).toBeGreaterThan(rowBox!.width - 2);
  await people.getByRole('button', {name: 'Remove', exact: true}).click();
  await expect.poll(() => posted['remove-member']?.[0]).toMatchObject({room, person: 'bob'});
  // Now alone, the creator is told why they cannot leave and is offered no button.
  await expect(foot).toContainText('You are the last person here, so you cannot leave.');
  await expect(foot.getByRole('button')).toHaveCount(0);
  expect(posted.leave).toBeUndefined();
});

test('the creator deletes a room for everyone after confirming', async ({page}) => {
  const {room, data, thread} = roomsFixture();
  data.snapshots.rooms.rooms[0].can_delete = true;
  const posted: Record<string, string>[] = [];
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([]))}\n\n`}));
  await page.route('https://app.test/r/delete', route => {
    posted.push(Object.fromEntries(new URLSearchParams(route.request().postData() || '')));
    route.fulfill({json: {notice: '"TEST" is deleted.', snapshot: {...structuredClone(data.snapshots.rooms), rooms: []}}});
  });
  await openRoom(page);
  await page.locator('#show-panel').click();
  const foot = page.locator('.room-panel-foot');
  await expect(foot.getByRole('button', {name: 'Leave room…'})).toBeVisible();
  await foot.getByRole('button', {name: 'Delete room…'}).click();
  await expect(foot).toContainText('Delete “TEST” for everyone? Its people and agents leave, its folder is deleted, and its routines end.');
  await foot.getByRole('button', {name: 'Keep'}).click();
  expect(posted).toEqual([]);
  await foot.getByRole('button', {name: 'Delete room…'}).click();
  await foot.getByRole('button', {name: 'Delete', exact: true}).click();
  await expect.poll(() => posted[0]).toMatchObject({room});
  await expect(page.locator('[data-room]')).toHaveCount(0);
});

// A refused room change stays in view and says why.
test('a refused room change shows the server reason in view until dismissed', async ({page}) => {
  const {data, thread} = roomsFixture();
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([]))}\n\n`}));
  let reply: any = {status: 403, json: {error: 'Only the room owner can change its instructions.'}};
  await page.route('https://app.test/r/instructions', route => route.fulfill(reply));
  await openRoom(page);
  await page.locator('#show-panel').click();
  const section = page.getByRole('region', {name: 'Room instructions'});
  // A room with no instructions starts with the section folded.
  await expect(section.getByRole('textbox', {name: 'Room instructions'})).toBeHidden();
  await section.locator('summary').click();
  await section.getByRole('textbox', {name: 'Room instructions'}).fill('Be brief.');
  await section.getByRole('button', {name: 'Save'}).click();
  const problem = page.getByRole('alert').filter({hasText: 'Only the room owner can change its instructions.'});
  await expect(problem).toBeInViewport();
  await expect(problem.getByRole('link')).toHaveCount(0);
  // It stays until dismissed, and a refusal without a reason says the change was not accepted.
  await page.waitForTimeout(500);
  await expect(problem).toBeVisible();
  await problem.getByRole('button', {name: 'Dismiss'}).click();
  await expect(problem).toHaveCount(0);
  reply = {status: 500, body: 'oops'};
  await section.getByRole('button', {name: 'Save'}).click();
  const plain = page.getByRole('alert').filter({hasText: 'The change was not accepted. Try again.'});
  await expect(plain).toBeInViewport();
  await expect(plain.getByRole('link')).toHaveCount(0);
});

test('the last person in a room may delete it but not leave it', async ({page}) => {
  const {data, thread} = roomsFixture();
  Object.assign(data.snapshots.rooms.rooms[0], {can_delete: true, members: [data.snapshots.rooms.rooms[0].members[0]]});
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([]))}\n\n`}));
  await openRoom(page);
  await page.locator('#show-panel').click();
  const foot = page.locator('.room-panel-foot');
  await expect(foot).toContainText('You are the last person here, so you cannot leave. A room keeps at least one member; delete it instead.');
  await expect(foot.getByRole('button')).toHaveText(['Delete room…']);
});

test('two bots with one name are told apart by their owners in the bot chips and on their posts', async ({page}) => {
  const {data, thread} = roomsFixture();
  const base = thread([]);
  const both = {...base, room: {...base.room, bots: [...base.room.bots,
    {id: 'rb2', owner: 'b', bot: '80000000-0000-4000-8000-000000000001', owner_name: 'Bob Builder', name: 'Assistant'}]},
    posts: [{id: 'p2', sequence: 1, author_kind: 'bot', author: 'rb2', author_name: 'Assistant', text: 'Hello.', created: 1_800_000_000}]};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(both)}\n\n`}));
  await openRoom(page);
  await page.locator('#room-composer').getByRole('button', {name: 'Ask agents (0)'}).click();
  await expect(page.locator('#room-ask-list .room-ask-option')).toHaveText(
    ['AAssistantyours', "AAssistantBob Builder's"]);
  await expect(page.locator('.room-post.bot .bot-tag')).toHaveText("Bob Builder's agent");
});

// ADR 0178: each answer shows its sources and its facts; the chips count the agents that answer.
test('a room answer shows its sources and facts, and the chips count the agents', async ({page}) => {
  const {data, thread} = roomsFixture();
  const base = thread([]);
  const room = {...base, room: {...base.room, members: [{subject: 's-alice', name: 'Alice Admin'}, {subject: 's-new', name: 'Nia New'}],
    bots: [...base.room.bots, {id: 'rb2', owner: 'b', bot: '80000000-0000-4000-8000-000000000001', owner_name: 'Bob Builder', name: 'Ledger'}]},
    posts: [{id: 'q1', sequence: 0, author_kind: 'member', author: 's-alice', author_name: 'Alice Admin', text: 'Status?', created: 1_800_000_000},
      {id: 'a1', sequence: 1, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', text: 'All paid.', created: 1_800_000_010,
        reply_to: 'q1', turn: 't1', sources: ['mail']}]};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(room)}\n\n`}));
  await openRoom(page);
  // The viewer's own agent has no owner label; a marker names the sources it used.
  // The owner, sources and time of an internal change open from the Details glyph.
  const posted = page.locator('.room-card.posted');
  await expect(posted.locator('.room-author .bot-tag')).toHaveCount(0);
  await expect(posted.locator('.room-author .room-reach.sourced')).toHaveText('◆ Example mail, reviewed');
  const composer = page.locator('#room-composer');
  await posted.getByRole('button', {name: 'Details'}).click();
  await expect(posted.locator('.room-card-facts dt')).toHaveText(['Owner', 'Sources', 'Posted']);
  await composer.getByRole('button', {name: 'Ask agents (0)'}).click();
  await page.locator('#room-ask-list').getByRole('checkbox', {name: 'Assistant (yours)'}).click();
  await expect(composer.getByRole('button', {name: 'Ask agents (1)'})).toContainText('Assistant');
});

test('room answers are cards with their facts, a head, and Ask again', async ({page}) => {
  const {data, thread} = roomsFixture();
  const base = thread([]);
  const room = {...base, room: {...base.room, members: [{subject: 's-alice', name: 'Alice Admin'}, {subject: 's-bob', name: 'Bob Builder'}],
    bots: [{...base.room.bots[0], model: 'claude-sonnet-5'},
      {id: 'rb2', owner: 's-bob', bot: '80000000-0000-4000-8000-000000000001', owner_name: 'Bob Builder', name: 'Ledger', model: 'gpt-5.5'},
      {id: 'rb3', owner: 's-bob', bot: '80000000-0000-4000-8000-000000000002', owner_name: 'Bob Builder', name: 'Research', model: 'claude-opus-5.5'},
      {id: 'rb4', owner: 's-bob', bot: '80000000-0000-4000-8000-000000000003', owner_name: 'Bob Builder', name: 'Docket'}]},
    posts: [{id: 'q1', sequence: 0, author_kind: 'member', author: 's-alice', author_name: 'Alice Admin', text: 'Compare the caps.', created: 1_800_000_000},
      {id: 'a1', sequence: 1, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', text: 'Birch caps at one times fees.', created: 1_800_000_030,
        reply_to: 'q1', turn: 't1', sources: ['mail']},
      {id: 'a2', sequence: 2, author_kind: 'bot', author: 'rb2', author_name: 'Ledger', text: 'I read only this room.', created: 1_800_000_040,
        reply_to: 'q1', turn: 't2'},
      {id: 'q2', sequence: 3, author_kind: 'member', author: 's-bob', author_name: 'Bob Builder', text: 'And the fees?', created: 1_800_000_050},
      {id: 'a3', sequence: 4, author_kind: 'bot', author: 'rb2', author_name: 'Ledger', text: 'One times fees.', created: 1_800_000_060,
        reply_to: 'q2', turn: 't5'}],
    pending: [{turn: 't3', bot_name: 'Research', post: 'q1', state: 'running'}, {turn: 't4', bot_name: 'Docket', post: 'q1', state: 'consent'}]};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(room)}\n\n`}));
  await page.setViewportSize({width: 1600, height: 1000});
  await openRoom(page);
  const answers = page.getByRole('group', {name: 'Answers to Alice Admin'});
  // The line says only that answers are still arriving.
  await expect(answers.locator('.room-answers-head')).toHaveText('2 of 4 answered');
  // docs/editions.md (owner, 2026-11-28): the open edition adds no line to the answers of a question that another member asked.
  await expect(page.getByRole('group', {name: 'Answers to Bob Builder'}).locator('.room-card')).toHaveCount(1);
  await expect(page.getByRole('group', {name: 'Answers to Bob Builder'}).locator('.room-answers-head')).toHaveCount(0);
  const ledger = answers.locator('.room-card', {hasText: 'Ledger'});
  // A room-only answer has no marker; another member's agent names its owner.
  await expect(ledger.locator('.room-author .room-reach')).toHaveCount(0);
  await expect(ledger.locator('.room-author .bot-tag')).toHaveText("Bob Builder's agent");
  await ledger.getByRole('button', {name: 'Details'}).click();
  await expect(ledger.locator('.room-card-facts dd')).toHaveText(['Bob Builder', 'gpt-5.5', 'This room only', '08:00, at once']);
  await ledger.getByRole('button', {name: 'Details'}).click();
  await expect(answers.locator('.room-card.running .room-state')).toHaveText('answering…');
  // The card and its chip show the same tile as the agent's entry in the panel.
  const asked = answers.locator('.room-card', {hasText: 'Assistant'}).locator('.room-tile');
  const tile = await asked.getAttribute('data-accent');
  expect(tile).toBeTruthy();
  await expect(asked).toHaveText('A');
  await page.locator('#room-composer').getByRole('button', {name: 'Ask agents (0)'}).click();
  await expect(page.locator('#room-ask-list .room-ask-option', {hasText: 'Assistant'}).locator('.room-tile')).toHaveAttribute('data-accent', tile!);
  await page.keyboard.press('Escape');
  await page.locator('#show-panel').click();
  await expect(page.locator('.room-bot-card', {hasText: 'Assistant'}).locator('.room-tile')).toHaveAttribute('data-accent', tile!);
  await page.keyboard.press('Escape');
  await expect(answers.locator('.room-card.review')).toContainText("awaits its owner's review");
  await expect(answers.locator('.room-card.review')).toContainText("Only Bob Builder sees the text until it is posted to the room.");
  // The cards stand side by side on a wide screen.
  const [one, two] = await Promise.all([answers.locator('.room-card').nth(0).boundingBox(), answers.locator('.room-card').nth(1).boundingBox()]);
  expect(two!.x).toBeGreaterThan(one!.x + one!.width - 1);
  expect(Math.abs(two!.y - one!.y)).toBeLessThan(1);
  // Ask again puts the question back for that bot alone; nothing is sent until the member sends it.
  await ledger.getByRole('button', {name: 'Ask again'}).click();
  const composer = page.locator('#room-composer');
  await expect(composer.getByLabel('Message to TEST')).toHaveValue('Compare the caps.');
  await expect(composer.getByRole('button', {name: 'Ask agents (1)'})).toContainText('Ledger');
  await expect(composer.getByRole('button', {name: 'Send · ask 1'})).toBeEnabled();
});

// Room-Console: the room panel is a stack of titled panes in the board's order, each with its figures.
test('the room panel has titled panes: reviews, instructions, bots, people, folder and routines', async ({page}) => {
  const {data, thread} = roomsFixture();
  data.snapshots.rooms.rooms[0].instructions_version = 2;
  const base: any = thread([]);
  base.pending = [{turn: 't9', bot_name: 'Assistant', post: 'p1', state: 'consent', answer: 'Draft from Mail.',
    audience: ['Alice Admin', 'Bob Builder'], read: ['mail']}];
  base.folder = {files: [{name: 'order.pdf', type: 'application/pdf', size: 2048, author_kind: 'bot', author: 'rb1', author_name: 'Assistant',
    updated: 1_800_000_100}], bytes: 2048, limit: 104_857_600, file_limit: 100};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(base)}\n\n`}));
  await page.setViewportSize({width: 1500, height: 900});
  await openRoom(page);
  // Room settings lives in a modal; the right sidebar stays hidden while inside a room.
  await expect(page.locator('#panel')).toBeHidden();
  await page.locator('#show-panel').click();
  const modal = page.locator('#room-settings-modal');
  await expect(modal).toBeVisible();
  const panel = modal.locator('.room-panel');
  await modal.locator('.room-settings-close').click();
  await expect(modal).toHaveCount(0);
  await page.locator('#show-panel').click();
  await expect(panel).toBeVisible();
  await expect(panel.locator('.room-pane-head')).toHaveText(['Your reviews 1 waiting', 'Instructions version 2', 'Agents 1', 'People 2',
    'Folder 1 file · 2.0 KB of 100.0 MB', 'Routines 0 of 8']);
  await expect(page.getByRole('region', {name: 'Room folder'})).toContainText('2.0 KB · Assistant · 08:01');
  await expect(page.getByRole('region', {name: 'Room routines'})).toContainText('None. Ask an agent here to do something on a schedule');
  // Read text closes the modal and brings the review card, with the exact text and audience, into view.
  const card = page.getByRole('group', {name: "Review Assistant's answer"});
  const reviews = page.getByRole('region', {name: 'Your reviews in this room'});
  await expect(reviews).toContainText("Assistant's answer · 2 people would see it");
  await reviews.getByRole('button', {name: 'Read text'}).click();
  await expect(modal).toHaveCount(0);
  await expect(card).toBeInViewport();
  await expect(page.locator('.chat-head .room-facts')).toHaveAttribute('title', '2 people · 1 agent · open to the company · 1 review');
});

// ADR 0133, 2026-10-11: asking stays an explicit choice, but a plain question is flagged and the choice is remembered.
test('a plain question in a room is flagged before it is posted, and the chosen bot is remembered for the room', async ({page}) => {
  const {data, thread} = roomsFixture();
  const posts: any[] = [];
  await start(page, {data, chat: (action, body) => {
    if (action === 'room_post') { posts.push(body); return {json: {id: 'p' + posts.length, sequence: posts.length, author_kind: 'member',
      author: 'alice', author_name: 'Alice Admin', text: body.text, created: 1_800_000_100}}; }
  }});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([]))}\n\n`}));
  await openRoom(page);
  const composer = page.locator('#room-composer');
  await expect(composer.getByRole('button', {name: 'Ask agents (0)'})).toContainText('Room only');
  await composer.getByLabel('Message to TEST').fill('What is open in GitLab?');
  await composer.getByRole('button', {name: 'Ask agents (0)'}).click();
  await page.locator('#room-ask-list').getByRole('checkbox', {name: 'Assistant (yours)'}).click();
  await expect(composer).toHaveClass(/asking/);
  await expect(composer.getByRole('button', {name: 'Ask agents (1)'})).toContainText('Assistant');
  await composer.getByRole('button', {name: 'Send · ask 1'}).click();
  await expect.poll(() => posts[0]).toMatchObject({text: 'What is open in GitLab?', asks: ['rb1']});
  // The choice is kept in this browser for the room; turning every agent off forgets it.
  const room = thread([]).room.id;
  expect(await page.evaluate(key => localStorage.getItem(key), 'room-ask:' + room)).toBe('["rb1"]');
  await composer.getByRole('button', {name: 'Ask agents (1)'}).click();
  await page.locator('#room-ask-list').getByRole('checkbox', {name: 'Assistant (yours)'}).click();
  expect(await page.evaluate(key => localStorage.getItem(key), 'room-ask:' + room)).toBeNull();
});

test('a room opens on the bot the member last asked there, unless that bot has left', async ({page}) => {
  const {room, data, thread} = roomsFixture();
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([]))}\n\n`}));
  const composer = page.locator('#room-composer');
  await page.evaluate(key => localStorage.setItem(key, 'rb1'), 'room-ask:' + room);
  await openRoom(page);
  // A value an older page kept, one bot id, is read as that bot.
  await expect(composer.getByRole('button', {name: 'Ask agents (1)'})).toContainText('Assistant');
  await expect(composer.getByRole('button', {name: 'Send · ask 1'})).toBeVisible();
  await page.evaluate(key => localStorage.setItem(key, 'rb-gone'), 'room-ask:' + room);
  await showBots(page);
  await page.locator('#bot-list button').first().click();
  await openRoom(page);
  await expect(composer.getByRole('button', {name: 'Ask agents (0)'})).toContainText('Room only');
  await expect(composer.getByRole('button', {name: 'Post', exact: true})).toBeVisible();
});

test('a member removed from an open room is told at once, not shown "Opening…"', async ({page}) => {
  // The removed member's reconnect answered "not found" and the page said "Opening…" for 30 s.
  const {data, thread} = roomsFixture();
  await start(page, {data});
  let streams = 0;
  await page.route('https://app.test/chat/api/room_stream', route => ++streams === 1
    ? route.fulfill({contentType: 'text/event-stream', body: `data: ${JSON.stringify(thread([]))}\n\n`})
    : route.fulfill({status: 404, json: {error: 'not found'}}));
  await openRoom(page);
  await expect(page.locator('#chat-status')).toHaveText('You are no longer in this room.', {timeout: 5_000});
  expect(streams).toBe(2);
});

// ADR 0133, 2026-10-10: sharing an answer to a room, the room folder, and an owner's room context.
test('a member shares a finished answer to a room after seeing the exact text and who will see it', async ({page}) => {
  const room = '50000000-0000-4000-8000-000000000001';
  const calls: any[] = [];
  let changed = true;
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'rooms') return {json: [{id: room, name: 'TEST'}]};
    if (action === 'room_share_preview') { calls.push([action, body]); return {json: {room, room_name: 'TEST', text: 'Answer 1',
      members: ['Alice Admin', 'Bob Builder'], digest: 'a'.repeat(64), bot_name: 'Assistant'}}; }
    if (action === 'room_share') {
      calls.push([action, body]);
      if (changed) { changed = false; return {json: {posted: false, changed: true, room, room_name: 'TEST', text: 'Answer 1',
        members: ['Alice Admin', 'Bob Builder', 'Carol'], digest: 'b'.repeat(64)}}; }
      return {json: {posted: true, post: {id: 'p1'}}};
    }
    return undefined;
  }});
  // Share sits directly in the finished answer's footer.
  await page.getByRole('button', {name: 'Share to a room'}).click();
  await page.getByLabel('Room to share to').selectOption(room);
  const panel = page.getByRole('region', {name: 'Share this answer to a room'});
  await expect(panel).toContainText('Everyone in the room sees it: Alice Admin, Bob Builder.');
  await expect(panel).toContainText('marked as shared from Assistant');
  await expect(panel.locator('.room-share-text')).toContainText('Answer 1');
  expect(calls[0][1]).toEqual({room, conversation, message: '00000000-0000-4000-8000-000000000001'});
  await panel.getByRole('button', {name: 'Share to TEST'}).click();
  // The members changed: nothing posted, and the new audience is shown before sharing again.
  await expect(panel).toContainText("The room's members changed");
  await expect(panel).toContainText('Alice Admin, Bob Builder, Carol');
  // The refreshed preview still names the bot it is shared from.
  await expect(panel).toContainText('marked as shared from Assistant');
  expect(calls[1][1].digest).toBe('a'.repeat(64));
  await panel.getByRole('button', {name: 'Share to TEST'}).click();
  await expect(page.getByText('Shared to TEST.')).toBeVisible();
  expect(calls[2][1].digest).toBe('b'.repeat(64));
});

test('a routine post shared to a room names its routine as text (issue #235)', async ({page}) => {
  const {data, thread} = roomsFixture();
  const value: any = thread([]);
  value.posts.push({id: 'p2', sequence: 1, author_kind: 'member', author: 'x', author_name: 'Alice Admin', text: 'Deals: 3',
    created: 1_800_000_100, shared_from: 'Assistant', shared_routine: '<b>Deal digest</b>'});
  value.contexts = {};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(value)}\n\n`}));
  await openRoom(page);
  await expect(page.locator('.room-post .bot-tag.shared')).toHaveText('Shared from Assistant · <b>Deal digest</b>');
  await expect(page.locator('.room-post .bot-tag.shared b')).toHaveCount(0);
});

test('the room folder lists files every member sees, a shared post names its bot, and a file downloads', async ({page}) => {
  const {data, thread} = roomsFixture();
  const value: any = thread([]);
  value.posts.push({id: 'p2', sequence: 1, author_kind: 'member', author: 'x', author_name: 'Alice Admin', text: 'Open issues: #1',
    created: 1_800_000_100, shared_from: 'Assistant'});
  value.posts.push({id: 'p3', sequence: 2, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', text: 'Saved it.',
    created: 1_800_000_200, files: ['issues.csv', 'crm-acct-acme.md']});
  const kept = (name: string, type: string) => ({name, type, size: 2048, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', updated: 1_800_000_200});
  value.folder = {files: [kept('crm-acct-acme.md', 'text/markdown'), kept('crm-board.html', 'text/html'), kept('crm-view-due.html', 'text/html'),
    kept('issues.csv', 'text/csv')], bytes: 8192, limit: 104857600, file_limit: 200};
  value.contexts = {};
  // An agent here reads a skill with record files and views; a view not yet in the folder is not offered.
  data.snapshots.rooms.sources.push({value: 'skill:crm-room', label: 'crm-room (skill helpers)', files: 'crm-',
    views: [{file: 'crm-board.html', title: 'Pipeline'}, {file: 'crm-view-due.html', title: 'Due and late'}]});
  data.snapshots.rooms.rooms[0].bots[0].profile = ['skill:crm-room'];
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(value)}\n\n`}));
  const downloads: any[] = [];
  const tokens: string[] = [];
  await page.route('https://app.test/chat/files', route => { downloads.push(route.request().postDataJSON()); tokens.push(route.request().headers()['x-csrftoken']);
    return route.fulfill({contentType: 'application/octet-stream', headers: {'X-File-Type': 'text/csv', 'X-File-Name': 'issues.csv'},
      body: 'id,title\n1,Fix\n'}); });
  // Owner report: the agent panel was hidden before the room opened; opening the room leaves it hidden until opened, and Hide still works.
  await page.getByRole('button', {name: 'Hide panel'}).first().click();
  await openRoom(page);
  await page.locator('#show-panel').click();
  await expect(page.locator('.room-post .bot-tag.shared')).toHaveText('Shared from Assistant');
  const folder = page.getByRole('region', {name: 'Room folder'});
  await expect(folder).toContainText('Everyone in this room can see and download everything here.');
  await expect(folder).toContainText('2.0 KB · Assistant');
  // The skill's files fold into one line, and its views come first in the panel.
  await expect(folder.locator('.room-folder-records summary')).toHaveText('crm-room records · 3 files');
  await expect(folder.getByRole('button', {name: 'crm-board.html'})).toBeHidden();
  const views = page.getByRole('region', {name: 'Views'});
  await expect(views.getByRole('button')).toHaveText(['Pipeline', 'Due and late']);
  await expect(views).toContainText('To change a record, post it to the agent.');
  // Live check 2026-11-17: a view fills its pane, and the next view takes the place of the open one.
  const viewRoute = (route: Route) => route.fulfill({contentType: 'application/octet-stream',
    headers: {'X-File-Type': 'text/html', 'X-File-Name': route.request().postDataJSON().name}, body: '<h1>View</h1>'});
  await page.route('https://app.test/chat/files', viewRoute);
  await views.getByRole('button', {name: 'Pipeline'}).click();
  const viewPane = page.locator('.pane').filter({has: page.locator('.room-file-pane')});
  await expect(page.locator('#room-settings-modal')).toHaveCount(0);
  await expect(viewPane.locator('.file-preview-frame')).toBeVisible();
  expect((await viewPane.locator('.file-preview-frame').boundingBox())!.height).toBeGreaterThan(300);
  await page.locator('#show-panel').click();
  await views.getByRole('button', {name: 'Due and late'}).click();
  await expect(viewPane).toHaveCount(1);
  expect(decodeURIComponent(page.url())).toContain(':crm-view-due.html');
  expect(decodeURIComponent(page.url())).not.toContain(':crm-board.html');
  await viewPane.getByRole('button', {name: /^Close the pane/}).click();
  await page.unroute('https://app.test/chat/files', viewRoute);
  // Owner 2026-11-16: a folder file shows a badge of its kind, and its name opens it in a pane beside
  // the room; reopening Room settings shows it inside the modal.
  await page.locator('#show-panel').click();
  await expect(folder.locator('li', {hasText: 'issues.csv'}).locator('.room-file-badge')).toHaveText('CSV');
  await folder.getByRole('button', {name: 'issues.csv'}).click();
  const pane = page.locator('.pane').filter({has: page.locator('.room-file-pane')});
  await expect(pane.locator('table')).toContainText('Fix');
  await expect(folder.getByRole('region', {name: 'File issues.csv'})).toHaveCount(0);
  // The pane head names the file; one tools row holds the view switch, the type and size, and Download.
  await expect(pane.locator('.file-card.bare .pane-tools')).toContainText('Table');
  await expect(pane.locator('.file-card-name')).toHaveCount(0);
  await expect(pane.getByRole('button', {name: 'Hide'})).toHaveCount(0);
  // Copy link gives the address that opens the room with this file beside it, for the room's members.
  await page.evaluate(() => { (window as any).copied = []; navigator.clipboard.writeText = async (text: string) => { (window as any).copied.push(text); }; });
  await pane.getByRole('button', {name: 'Copy link'}).click();
  await expect(pane.getByRole('status')).toHaveText("Link copied. It opens for the room's members only.");
  const link = (await page.evaluate(() => (window as any).copied))[0] as string;
  expect(decodeURIComponent(link)).toMatch(/#room=50000000-0000-4000-8000-000000000001&pane=roomfile:50000000-0000-4000-8000-000000000001:issues\.csv$/);
  await expect(page.locator('#panel')).toBeHidden();
  await expect(page.locator('#room-settings-modal')).toHaveCount(0);
  expect(decodeURIComponent(page.url())).toContain('roomfile:50000000-0000-4000-8000-000000000001:issues.csv');
  expect(downloads[0]).toEqual({room: '50000000-0000-4000-8000-000000000001', name: 'issues.csv'});
  const saved = page.waitForEvent('download');
  await pane.getByRole('button', {name: 'Download'}).click();
  expect((await saved).suggestedFilename()).toBe('issues.csv');
  // A post's chip previews the file under the post, in the wide conversation, and names the post. A record
  // file the post saved shows as its skill's view.
  await expect(page.locator('.room-post.bot .room-file-chip')).toHaveText(['▦ Pipeline', '▦ Due and late', '📄 issues.csv']);
  await page.locator('.room-post.bot .room-file-chip', {hasText: 'issues.csv'}).click();
  await expect(page.locator('.room-post.bot').getByRole('region', {name: 'File issues.csv'}).locator('table')).toContainText('Fix');
  expect(downloads.at(-1)).toEqual({room: '50000000-0000-4000-8000-000000000001', name: 'issues.csv', post: 'p3'});
  // The chat edge takes the chat token, not the page's CSRF token (a 403 before the fix).
  expect(new Set(tokens).size).toBe(1);
});

test("a bot's owner gives it notes and a file for the room, which the room can read", async ({page}) => {
  const {data, thread} = roomsFixture();
  const value: any = thread([]);
  value.folder = {files: [], bytes: 0, limit: 104857600, file_limit: 200};
  value.contexts = {};
  const saved: any[] = [];
  await start(page, {data, chat: (action, body) => {
    if (action === 'room_context') { saved.push(body); return {json: {version: 1}}; }
    return undefined;
  }});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(value)}\n\n`}));
  const uploads: any[] = [];
  await page.route('https://app.test/chat/room-files', route => { uploads.push(route.request().headers());
    return route.fulfill({json: {name: 'rates.csv', size: 9, version: 2}}); });
  await openRoom(page);
  await page.locator('#show-panel').click();
  await page.locator('.room-bot-manage summary').click();
  await page.getByRole('button', {name: 'Context…'}).click();
  const editor = page.getByRole('group', {name: 'What this agent brings into this room'});
  await expect(editor).toContainText('Everyone in the room can read them; nothing from your private chats is included.');
  await editor.getByLabel('Notes for this room').fill('Fiscal year starts in April.');
  await editor.getByRole('button', {name: 'Save notes'}).click();
  await expect(editor).toContainText('Saved. The room can read these notes.');
  expect(saved[0]).toEqual({room: '50000000-0000-4000-8000-000000000001', room_bot: 'rb1', notes: 'Fiscal year starts in April.'});
  await editor.locator('input[type=file]').setInputFiles({name: 'rates q3.csv', mimeType: 'text/csv', buffer: Buffer.from('usd,1\n')});
  await expect(editor).toContainText('Added rates q3.csv to the room folder.');
  expect([uploads[0]['x-room'], uploads[0]['x-room-bot'], uploads[0]['x-file-name']])
    .toEqual(['50000000-0000-4000-8000-000000000001', 'rb1', 'rates%20q3.csv']);
});

test('a readable conversation whose bot is unavailable keeps history and blocks new messages',async({page})=>{
 const liveConversation='20000000-0000-4000-8000-000000000099';let creates=0,submits=0;
 await start(page,{hash:'#conversation='+conversation,chat:(action,body)=>{
  if(action==='conversation_bot'&&body.conversation===conversation)return {status:404};
  if(action==='active')return {json:[]};
  if(action==='conversations')return {json:[]};
  if(action==='ensure'){creates++;return {json:liveConversation};}
  if(action==='history_page')return {json:{turns:[{message:'00000000-0000-4000-8000-000000000001',cursor:1,run:'10000000-0000-4000-8000-000000000001',text:'Saved question',chunks:['Retained answer'],state:'completed',outcome:'completed',actions:[]}],next_before:null}};
  if(action==='submit'){submits++;return {json:{}};}
 }});
 await expect(page.getByText('Retained answer',{exact:true})).toBeVisible();
 await expect(page.locator('#chat-error')).toContainText('This agent is unavailable. Choose an agent from the sidebar');
 await expect(page.getByRole('textbox',{name:'Message',exact:true})).toBeDisabled();
 await expect(page.getByRole('button',{name:'Send',exact:true})).toBeDisabled();
 expect(creates).toBe(0);expect(submits).toBe(0);expect(page.url()).toContain(conversation);
 await page.getByRole('button',{name:'Assistant',exact:true}).click();
 await expect(page.getByRole('textbox',{name:'Message',exact:true})).toBeEnabled();
 await expect(page.locator('#chat-error')).toBeHidden();expect(creates).toBe(1);expect(submits).toBe(0);
});

test('a bot refused during Send disables further writes and retains the unsent draft',async({page})=>{
 let available=true,writes=0,failing=[500,409];
 await start(page,{chat:(action)=>{
  if(action==='conversation_bot')return available?{json:{bot,bot_version:bot,name:'Assistant'}}:{status:404};
  if(action==='submit'&&failing.length)return {status:failing.shift()!};
  if(action==='submit'){available=false;writes++;return {status:404};}
 }});
 const input=page.getByRole('textbox',{name:'Message',exact:true});await input.fill('test');
 // A failed request says whether trying again can help.
 for(const text of ['Chat could not reach the service','This request could not be completed']){
  await page.getByRole('button',{name:'Send',exact:true}).click();
  await expect(page.locator('#chat-error')).toContainText(text);
  await expect(page.locator('#chat-error')).toContainText('Your saved history is retained.');
  await input.fill('test');
 }
 await page.getByRole('button',{name:'Send',exact:true}).click();
 await expect(page.locator('#chat-error')).toContainText('This agent is unavailable');
 await expect(input).toBeDisabled();await expect(input).toHaveValue('test');
 await expect(page.getByRole('region',{name:'Conversation',exact:true}).getByText('Answer 1',{exact:true})).toBeVisible();expect(writes).toBe(1);
 await expect(page.locator('#chat-error')).not.toContainText('Send the same text again');
});

function productPeopleFixture(canManageRoles=true){
 const data:any=bootstrap();data.shell.company_tabs=['overview','people'];
 const roles=[['member','Member'],['company_admin','Company administrator'],['security_admin','Security administrator'],['company_owner','Company owner'],['network_admin','Network administrator']];
 data.snapshots.company={company:'Fixture Company',viewer:'Alice Admin',email:'alice@example.test',role:canManageRoles?'Company owner':'Company administrator',teams:[],model:'Default',connectors:[],network:'None',computer_size:'Small',people:{
  can_manage_roles:canManageRoles,can_manage_sizes:true,
  role_capabilities:{company_admin:['Manage models and provider keys'],security_admin:['Manage security requirements'],member:[]},roles,invitations:true,
  rows:[{id:'alice',name:'Alice',email:'alice@example.test',role:'Member',roles:['member'],role_revision:4,status:'Active',status_value:'active',teams:[],editable:true,role_editable:canManageRoles,computer_size:''}],
  actions:{roles:canManageRoles?'/people/roles':'',invite:'/people/invite',status:'/people/status',size:'/people/size',default_size:'/company/size'},sizes:{default:'small',choices:[{value:'small',label:'Small'}],applies:'Next start.'}}};
 return data;
}

test('product role review shows resulting model capabilities',async({page})=>{
 await start(page,{data:productPeopleFixture(),hash:'#drawer=settings&tab=people'});
 await page.locator('#person-alice .company-person-summary').click();
 await page.getByLabel('Company administrator for Alice',{exact:true}).check();
 await page.getByRole('button',{name:'Review role changes'}).click();
 await expect(page.getByRole('region',{name:'Review roles for Alice'})).toContainText('Manage models and provider keys');
});

test('company administrator invites only ordinary members and has no role assignment controls',async({page})=>{
 await start(page,{data:productPeopleFixture(false),hash:'#drawer=settings&tab=people'});
 await page.locator('#person-alice .company-person-summary').click();await expect(page.getByRole('button',{name:'Review role changes'})).toHaveCount(0);
 await page.getByText('Invite a person',{exact:true}).click();await expect(page.getByLabel('Invitation role Member',{exact:true})).toBeChecked();
 await expect(page.getByLabel('Invitation role Company administrator',{exact:true})).toHaveCount(0);await expect(page.getByLabel('Invitation role Security administrator',{exact:true})).toHaveCount(0);
});

// GUI sweep (2026-10-11): flows that surprised a member.
test('a room in the address reopens on reload, and the rail search filters bots and rooms', async ({page}) => {
  const {data, room} = roomsFixture();
  await start(page, {data, hash: `#conversation=${conversation}&room=${room}`});
  await expect(page.locator('#chat-bot-line')).toHaveText('TEST');
  await page.locator(`.bot-item[data-bot="${bot}"]`).click();
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await expect(page).not.toHaveURL(/room=/);
  await openRoom(page);
  await expect(page).toHaveURL(new RegExp('room=' + room));
  const search = await openRailSearch(page);
  const modal = page.locator('#rail-search-modal');
  await search.fill('nothing like this');
  await expect(modal).toContainText('No rooms match “nothing like this”.');
  await search.fill('tes');
  await expect(modal.locator('.morphing-search-item')).toHaveCount(1);
  await expect(modal.locator('.morphing-search-title')).toHaveText('TEST');
  await search.press('Escape');
  await expect(modal).toBeHidden();
});

test('Join a room lists open rooms as compact rows with counts and a search', async ({page}) => {
  const {data} = roomsFixture();
  const open = (id: string, name: string) => ({id, name, visibility: 'company', created_by: 'Bob Builder', joined: false,
    members: [{handle: 'bob', name: 'Bob Builder'}, {handle: 'carol', name: 'Carol'}],
    bots: [{id: 'x' + id, state: 'accepted'}], instructions: '', instructions_version: 0, can_edit_instructions: false,
    is_creator: false, members_edit_instructions: false});
  // Planning 0 last changed in 2025; the others in turn later, Planning 5 a moment ago.
  const now = Math.floor(Date.now() / 1000);
  for (let index = 0; index < 6; index++) data.snapshots.rooms.rooms.push({...open(`50000000-0000-4000-8000-00000000010${index}`, `Planning ${index}`),
    changed_at: index ? now - (6 - index) * 5 : Date.UTC(2025, 0, 5, 12) / 1000});
  await start(page, {data});
  await showRooms(page);
  await page.getByRole('button', {name: /Join a room · 6 open/}).click();
  const rows = page.locator('.room-row');
  await expect(rows).toHaveCount(6);
  // Newest change first, in the reader's own time.
  await expect(rows.first()).toContainText('2 people · 1 agent · created by Bob Builder · last change today');
  await expect(rows.first().getByRole('button', {name: 'Join Planning 5'})).toBeVisible();
  await expect(rows.last()).toContainText('last change Jan 5, 2025');
  await page.getByRole('searchbox', {name: 'Search rooms you can join'}).fill('planning 3');
  await expect(rows).toHaveCount(1);
  await page.getByRole('searchbox', {name: 'Search rooms you can join'}).fill('none');
  await expect(page.locator('.room-rows')).toContainText('No rooms match.');
});

test('Retry sends a failed request again only once', async ({page}) => {
  const submitted: unknown[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'submit') { submitted.push(body); return {json: {}}; }
    if (action === 'history_page') return {json: {turns: [{message: '00000000-0000-4000-8000-000000000001', cursor: 1,
      run: '10000000-0000-4000-8000-000000000001', text: 'Question 1', chunks: [], state: 'retired', outcome: 'incomplete',
      failure: {message: 'The host stopped.', code: 'host-failure'}, actions: []}], next_before: null}};
    return undefined;
  }});
  const retry = page.getByRole('button', {name: 'Retry', exact: true});
  await retry.click();
  await expect(retry).toHaveCount(0);
  await expect(page.getByText('Sent again below')).toBeVisible();
});

test('Retry comes back when its send fails', async ({page}) => {
  // The button hid before the send and never returned after a failure.
  let fail = true;
  const submitted: unknown[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'submit') {
      if (fail) return {status: 400, json: {error: 'Not queued.'}};
      submitted.push(body); return {json: {}};
    }
    if (action === 'history_page') return {json: {turns: [{message: '00000000-0000-4000-8000-000000000001', cursor: 1,
      run: '10000000-0000-4000-8000-000000000001', text: 'Question 1', chunks: [], state: 'retired', outcome: 'incomplete',
      failure: {message: 'The host stopped.', code: 'host-failure'}, actions: []}], next_before: null}};
    return undefined;
  }});
  const retry = page.getByRole('button', {name: 'Retry', exact: true});
  await retry.click();
  await expect(retry).toBeVisible();
  expect(submitted).toEqual([]);
  fail = false;
  await retry.click();
  await expect(page.getByText('Sent again below')).toBeVisible();
  await expect.poll(() => submitted.length).toBe(1);
});

test('Escape closes an open menu in a drawer before the drawer itself', async ({page}) => {
  await start(page, {hash: '#drawer=connectors'});
  const drawer = page.locator('#connectors');
  await expect(drawer).toBeVisible();
  await page.evaluate(() => {
    const menu = document.createElement('details'); menu.id = 'fixture-menu'; menu.open = true;
    menu.innerHTML = '<summary>⋯</summary><button type="button">Revoke</button>';
    document.querySelector('#connectors')!.append(menu);
    menu.querySelector('button')!.focus();
  });
  await page.keyboard.press('Escape');
  await expect(page.locator('#fixture-menu')).not.toHaveAttribute('open', '');
  await expect(drawer).toBeVisible();
  await expect(page.locator('#fixture-menu summary')).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(drawer).toBeHidden();
});

test('adding a bot confirms it, opens its chat and sets the model chosen for it', async ({page}) => {
  await page.clock.install();
  const writer = '30000000-0000-4000-8000-000000000002', writerConversation = '20000000-0000-4000-8000-000000000002';
  const triage = '30000000-0000-4000-8000-000000000003', bugs = '30000000-0000-4000-8000-000000000004';
  const scientist = '30000000-0000-4000-8000-000000000005';
  let bugInstructions = '', scienceInstructions = '';
  const alwaysLoaded: unknown[] = [];
  const posted = await botModels(page);
  let created = false, instructions = '';
  const selected: unknown[] = [], recorded: unknown[] = [];
  const data = bootstrap();
  data.member!.appearance = {...data.member!.appearance, template_skills_done: [], template_skills_url: '/account/template-skills',
    getting_started_due: true, getting_started_url: '/account/getting-started'} as typeof data.member.appearance;
  // A new member's page claims the "Getting Started" agent once, then makes it from its template.
  const gettingStarted: {name: string; icon: string; instructions: string}[] = [];
  let claims = 0;
  await page.route('https://app.test/account/getting-started', route => {
    expect(route.request().method()).toBe('POST');
    return route.fulfill({json: {claimed: ++claims === 1}});
  });
  // The new agent's chat is still being named when a focus event asks for the current chats.
  let adding = false, releaseWriter = () => {}, ensureBusy = 0;
  const writerNamed = new Promise<void>(resolve => { releaseWriter = resolve; });
  const elsewhere = '20000000-0000-4000-8000-000000000738';
  // A link to another agent's chat is still opening when a focus event asks for the current chats.
  let linking = false, linkReads = 0, releaseLink = () => {}, replaced = false, submitted = 0;
  const linkNamed = new Promise<void>(resolve => { releaseLink = resolve; });
  await start(page, {data, chat: async (action, body) => {
    if (action === 'submit') submitted++;
    if (action === 'active' && adding) return {json: [{bot, conversation: elsewhere}]};
    if (action === 'active' && linking) return {json: [{bot, conversation}, {bot: writer, conversation: writerConversation}]};
    if (action === 'active' && replaced) return {json: [{bot: writer, conversation: elsewhere}]};
    if (action === 'conversation_bot' && linking && body.conversation === conversation && ++linkReads > 1) await linkNamed;
    if (action === 'conversation_bot' && body.conversation === writerConversation) await writerNamed;
    if (action === 'ensure' && body.bot === '30000000-0000-4000-8000-000000000915') return {json: '20000000-0000-4000-8000-000000000915'};
    if (action === 'history_page' && body.conversation === '20000000-0000-4000-8000-000000000915') return {json: {turns: [], next_before: null}};
    if (action === 'history' && body.conversation === '20000000-0000-4000-8000-000000000915') return {json: []};
    if (action === 'conversation_bot' && body.conversation === '20000000-0000-4000-8000-000000000915')
      return {json: {bot: '30000000-0000-4000-8000-000000000915', bot_version: '30000000-0000-4000-8000-000000000915', name: 'Getting Started'}};
    if (action === 'bot_create' && body.name === 'Getting Started') { gettingStarted.push(body); return {json: {id: '30000000-0000-4000-8000-000000000915', name: body.name, bot_version: '30000000-0000-4000-8000-000000000915'}}; }
    if (action === 'bot_create' && body.name === 'Inbox Triage') { instructions = body.instructions; return {json: {id: triage, name: body.name, bot_version: triage}}; }
    if (action === 'bot_create' && body.name === 'Bug Triage') { bugInstructions = body.instructions; return {json: {id: bugs, name: body.name, bot_version: bugs}}; }
    if (action === 'bot_create' && body.name === 'Data Scientist') { scienceInstructions = body.instructions; return {json: {id: scientist, name: body.name, bot_version: scientist}}; }
    if (action === 'bot_always_load') { alwaysLoaded.push(body); return {json: {id: body.bot}}; }
    if (action === 'bot_create') { created = true; return {json: {id: writer, name: body.name, bot_version: writer}}; }
    if (action === 'bot_skill_catalog_select') { selected.push(body); return {json: {name: 'inbox-triage'}}; }
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, ...created ? [{id: writer, name: 'Writer'}] : [],
      ...instructions ? [{id: triage, name: 'Inbox Triage', instructions}] : [],
      ...bugInstructions ? [{id: bugs, name: 'Bug Triage', instructions: bugInstructions}] : [],
      ...scienceInstructions ? [{id: scientist, name: 'Data Scientist', instructions: scienceInstructions}] : [],
      ...gettingStarted.length ? [{id: '30000000-0000-4000-8000-000000000915', name: 'Getting Started', icon: 'lightbulb'}] : []]};
    // A new agent's first ensure can meet a moment of 503 while the host renews its node authority.
    if (action === 'ensure' && body.bot === writer) return ensureBusy++ ? {json: writerConversation} : {status: 503};
    if (action === 'conversation_bot' && body.conversation === writerConversation) return {json: {bot: writer, bot_version: writer, name: 'Writer'}};
    if (action === 'history_page' && body.conversation === writerConversation) return {json: {turns: [], next_before: null}};
    // The Data Scientist's own chat, to open its Edit agent panel.
    const science = '20000000-0000-4000-8000-000000000747';
    if (action === 'ensure' && body.bot === scientist) return {json: science};
    if (action === 'conversation_bot' && body.conversation === science) return {json: {bot: scientist, bot_version: scientist, name: 'Data Scientist'}};
    if (action === 'history_page' && body.conversation === science) return {json: {turns: [], next_before: null}};
    return undefined;
  }});
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await page.getByRole('button', {name: 'Add an agent'}).click();
  // The + opens the templates and the form, and repeats no list of agents.
  await expect(page.locator('#chat-bots h2')).toHaveText('Add an agent');
  await expect(page.locator('#chat-bots .chat-bot')).toHaveCount(0);
  await expect(page.locator('#bot-templates .template').first()).toBeFocused();
  await expect(page.locator('#bot-templates .template').first()).toBeInViewport();
  await page.getByRole('textbox', {name: 'Agent name', exact: true}).fill('Writer');
  await expect(page.locator('#bot-editor').getByRole('img', {name: 'Anthropic model family'})).toBeVisible();
  await pickModelSelect(page, 'Model for the new agent', /Qwen/);
  await expect(page.locator('#bot-editor').getByRole('img', {name: 'Qwen model family'})).toBeVisible();
  adding = true;
  await page.getByRole('button', {name: 'Add agent', exact: true}).click();
  await expect(page.locator('#chat-history')).toHaveAttribute('data-conversation', writerConversation);
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await page.waitForTimeout(200);
  releaseWriter();
  await expect(page.locator('#chat-bot-line')).toHaveText('Writer');
  await expect(page.locator('#chat-history')).toHaveAttribute('data-conversation', writerConversation);
  expect(ensureBusy).toBe(2);
  adding = false;
  linking = true;
  await page.waitForTimeout(1100);  // one refresh serves focus events within a second
  await page.evaluate(id => { location.hash = '#conversation=' + id; }, conversation);
  await expect.poll(() => linkReads).toBe(2);
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await page.waitForTimeout(200);
  releaseLink();
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await page.waitForTimeout(200);
  await expect(page.locator('#chat-history')).toHaveAttribute('data-conversation', conversation);
  await page.evaluate(id => { location.hash = '#conversation=' + id; }, writerConversation);
  await expect(page.locator('#chat-bot-line')).toHaveText('Writer');
  // A chat replaced elsewhere does not take a draft away.
  await expect(page.locator('#chat-text')).toBeEnabled();
  await page.locator('#chat-text').fill('half a thought');
  linking = false; replaced = true;
  await page.waitForTimeout(1100);
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await page.waitForTimeout(200);
  await expect(page.locator('#chat-history')).toHaveAttribute('data-conversation', writerConversation);
  await expect(page.locator('#chat-text')).toHaveValue('half a thought');
  replaced = false;
  await page.locator('#chat-text').fill('');
  await expect(page.locator('#chat-bots')).toBeHidden();
  await expect.poll(() => posted).toEqual([{bot: writer, model: 'endpoint:qwen'}]);
  await page.getByRole('button', {name: 'Add an agent'}).click();
  await expect(page.locator('#bot-editor')).toContainText('Writer was added.');
  // The new ready-made agents fill in their name, instructions and icon.
  // The grid shows Getting Started first, then every template by name.
  const templates = page.locator('#bot-templates');
  const shown = await templates.locator('button.template > span:has(small)').evaluateAll(cards => cards.map(card => card.firstChild!.textContent!.trim()));
  expect(shown[0]).toBe('Getting Started');
  expect(shown.slice(1)).toEqual([...shown.slice(1)].sort((a, b) => a.localeCompare(b, 'en')));
  for (const name of ['Project Manager', 'Customer Success', 'Market & Competitor Watch', 'Recruiter', 'Portfolio Watch', 'Procurement',
    'Executive Writer', 'Travel Planner', 'Knowledge Base Keeper', 'Data Analyst', 'Data Scientist', 'Bug Triage', 'App Builder'])
    expect(shown).toContain(name);
  await templates.getByRole('button', {name: /^Chief Security Officer/}).click();
  await expect(page.getByRole('textbox', {name: 'Agent name', exact: true})).toHaveValue('Chief Security Officer');
  await expect(page.locator('#bot-editor textarea').first()).toHaveValue(/^You are my chief security officer\. .*do not change any setting, account or system\.$/);
  await expect(page.locator('#bot-editor .icon-picker [role="radio"][aria-checked="true"]')).toHaveAttribute('data-icon', 'lock');
  expect(selected).toEqual([]);
  // An agent made from a template gets the skills its card names, once; the page records the agent.
  const workspace = {scope: 'platform', id: '6d7e5f3a-1e58-4b2f-8a2c-3b4d5e6f7081', revision: 3, name: 'mail-tools', description: 'Mail.'};
  const cleanup = {scope: 'platform', id: '6d7e5f3a-1e58-4b2f-8a2c-3b4d5e6f7082', revision: 1, name: 'mail-cleanup', description: 'Sort.'};
  const sorting = {scope: 'platform', id: '6d7e5f3a-1e58-4b2f-8a2c-3b4d5e6f7083', revision: 1, name: 'inbox-triage', description: 'Triage.'};
  await page.route('https://app.test/skills/catalog.json**', route => route.fulfill({json: {skills: [workspace, cleanup, sorting]}}));
  const keptTemplateSkills = new Set<string>();
  await page.route('https://app.test/account/template-skills', route => {
    const body = route.request().postDataJSON();
    recorded.push(body);
    for (const id of body.done) keptTemplateSkills.add(id);
    return route.fulfill({json: {done: [...keptTemplateSkills]}});
  });
  // docs/editions.md: an extension's `bot.template` entry adds its skills; the open template names only its own.
  const inboxSkills = [sorting];
  await expect(page.locator('#bot-templates button.template', {hasText: 'Inbox Triage'})).toContainText('Uses: ' + inboxSkills.map(item => item.name).join(', '));
  await page.locator('#bot-templates button.template', {hasText: 'Inbox Triage'}).click();
  await page.getByRole('button', {name: 'Add agent', exact: true}).click();
  await expect.poll(() => recorded).toEqual([{done: [triage]}]);
  expect(selected).toEqual(inboxSkills.map(item => ({bot: triage, scope: 'platform', catalog_id: item.id, revision: item.revision})));
  // A later read of the list asks nothing again.
  await page.getByRole('button', {name: 'Add an agent'}).click();
  await page.waitForTimeout(300);
  expect(selected).toHaveLength(inboxSkills.length);
  // A template no longer chooses skills that the agent reads on every turn.
  expect(alwaysLoaded).toEqual([]);
  const investigation = {scope: 'platform', id: '7e8f6a4b-2f69-4c3a-9b3d-4c5e6f708192', revision: 1, name: 'bug-investigation', description: 'Diagnose.'};
  const todo = {scope: 'platform', id: '7e8f6a4b-2f69-4c3a-9b3d-4c5e6f708193', revision: 1, name: 'agent-todo', description: 'Track work.'};
  await page.route('https://app.test/skills/catalog.json**', route => route.fulfill({json: {skills: [workspace, cleanup, sorting, investigation, todo]}}));
  await expect(page.locator('#bot-templates button.template', {hasText: 'Bug Triage'})).not.toContainText('Reads every turn');
  await page.locator('#bot-templates button.template', {hasText: 'Bug Triage'}).click();
  await page.getByRole('button', {name: 'Add agent', exact: true}).click();
  await expect.poll(() => recorded).toEqual([{done: [triage]}, {done: [bugs]}]);
  // Bug-investigation was cut; the catalog still offers it, and the template does not choose it.
  expect(selected.slice(-1)).toEqual([todo].map(item => ({bot: bugs, scope: 'platform', catalog_id: item.id, revision: 1})));
  expect(alwaysLoaded).toEqual([]);
  // Both scientific procedures are selected once.
  const science = ['data-analysis-2d', 'interactive-charts'].map((name, i) =>
    ({scope: 'platform', id: `80000000-0000-4000-8000-00000000000${i}`, revision: 1, name, description: name}));
  // One skill is not offered yet; the agent is not recorded until a later read selects it.
  let offered = [workspace, cleanup, sorting, investigation, todo, ...science.slice(0, 1)];
  await page.route('https://app.test/skills/catalog.json**', route => route.fulfill({json: {skills: offered}}));
  await page.getByRole('button', {name: 'Add an agent'}).click();
  const card = page.locator('#bot-templates button.template', {hasText: 'Data Scientist'});
  await expect(card).toContainText('Uses: data-analysis-2d');
  await card.click();
  await expect(page.getByRole('complementary', {name: 'Data Scientist computer'})).toContainText('Ask a company administrator');
  await expect(page.getByRole('complementary', {name: 'Data Scientist computer'})).toContainText('All your agents share this computer');
  await expect(page.getByRole('textbox', {name: 'Agent name', exact: true})).toHaveValue('Data Scientist');
  await expect(page.locator('#bot-editor .icon-picker [role="radio"][aria-checked="true"]')).toHaveAttribute('data-icon', 'chart');
  await page.getByRole('button', {name: 'Add agent', exact: true}).click();
  await expect.poll(() => selected.length).toBe(inboxSkills.length + 2);
  expect(recorded).toHaveLength(2);
  expect(alwaysLoaded).toHaveLength(0);
  // A first message waits for the template's skills, so the turn can read them.
  await page.keyboard.press('Escape');
  await page.locator('#chat-text').fill('Plot this');
  await page.locator('#chat-text').press('Enter');
  await expect(page.locator('#chat-status')).toHaveText('Setting up this agent’s skills…');
  // A just-published revision can take 50 seconds to be offered; the message still waits, and the page asks often.
  await page.clock.fastForward(45_000);
  await page.waitForTimeout(100);
  expect(submitted).toBe(0);
  offered = [workspace, cleanup, sorting, investigation, todo, ...science];
  await page.clock.fastForward(5_000);
  await expect.poll(() => recorded.at(-1)).toEqual({done: [scientist]});
  await expect.poll(() => submitted).toBe(1);
  expect(selected.slice(-2)).toEqual(science.map(item => ({bot: scientist, scope: 'platform', catalog_id: item.id, revision: 1})));
  expect(alwaysLoaded).toEqual([]);
  // The agent's own chat opens with its Skills list.
  await page.keyboard.press('Escape');
  await page.locator('#bot-list').getByRole('button', {name: 'Data Scientist', exact: true}).click();
  await expect(page.locator('#chat-bot-line')).toHaveText('Data Scientist');
  // ADR 0269 order 2: Edit agent no longer holds this choice.
  await openAgentSettings(page, 'Edit agent');
  await expect(page.locator('#chat-bot-edit').getByRole('group', {name: 'Always load skills'})).toHaveCount(0);
  await expect(page.locator('input[aria-label^="Always use"]')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await page.getByRole('button', {name: 'Add an agent'}).click();
  await page.waitForTimeout(300);
  expect(selected).toHaveLength(inboxSkills.length + 5);
  // One claim, one agent, and New agent offers the same template with the help guides.
  expect(claims).toBe(1);
  expect(gettingStarted.map(item => [item.name, item.icon])).toEqual([['Getting Started', 'lightbulb']]);
  expect(gettingStarted[0].instructions).toContain('Dezk help guides');
  await expect(page.locator('#bot-templates button.template', {hasText: 'Getting Started'})).toContainText('Uses: dezk-help');
  // Owner, 2026-11-08: its empty conversation greets the member, and a topic drafts its question.
  // docs/editions.md: the open templates and starting questions read only what the member gives, files and the web.
  await expect(page.locator('#bot-templates button.template', {hasText: 'Inbox Triage'})).toContainText('Sort messages by what needs me');
  await page.keyboard.press('Escape');
  await expect(page.locator('#chat-starters')).toContainText('Try a starting question');
  await expect(page.locator('#chat-starters button.chip')).toHaveText(['A web page to summarize', 'A file to review', 'Plan my week', 'Create a visual artifact']);
  await page.locator('#bot-list').getByRole('button', {name: 'Getting Started', exact: true}).click();
  await expect(page.locator('#chat-starters')).toContainText('Hi! I am here to help you learn Dezk.');
  await expect(page.locator('#chat-starters')).toContainText('Artifacts, diagrams & pages');
  const sent = submitted;
  await page.locator('#chat-starters').getByRole('button', {name: 'Approvals: what asks me first'}).click();
  await expect(page.locator('#chat-text')).toHaveValue('Which actions need my approval, and how do I approve or deny them?');
  expect(submitted).toBe(sent);
});

// The start marker sits above the scrolling list; it shows only at the top of the thread (ADR 0154 review, 2026-10-12).
test('the start of a conversation is marked only when the thread is scrolled to its top', async ({page}) => {
  const turns = Array.from({length: 30}, (_, index) => ({message: `00000000-0000-4000-8000-0000000002${String(index).padStart(2, '0')}`,
    cursor: index + 1, run: `10000000-0000-4000-8000-0000000002${String(index).padStart(2, '0')}`, text: `Question ${index}`,
    chunks: ['Answer ' + index + ' '.repeat(10) + 'line\n'.repeat(6)], state: 'completed', outcome: 'completed', actions: []}));
  await start(page, {hash: '#conversation=' + conversation, chat: action =>
    action === 'history_page' ? {json: {turns, next_before: null}} : undefined});
  await expect(page.getByText('Question 29', {exact: true})).toBeInViewport();
  await expect(page.getByText('Beginning of conversation')).toBeHidden();
  await page.locator('.history-scroll').evaluate(element => { element.scrollTop = 0; element.dispatchEvent(new Event('scroll')); });
  await expect(page.getByText('Beginning of conversation')).toBeVisible();
});

test('returning from Admin shows the conversation at its latest message', async ({page}) => {
  const turns = Array.from({length: 30}, (_, index) => ({message: `00000000-0000-4000-8000-0000000001${String(index).padStart(2, '0')}`,
    cursor: index + 1, run: `10000000-0000-4000-8000-0000000001${String(index).padStart(2, '0')}`, text: `Question ${index}`,
    chunks: ['Answer ' + index + ' '.repeat(10) + 'line\n'.repeat(6)], state: 'completed', outcome: 'completed', actions: []}));
  await start(page, {hash: '#conversation=' + conversation, chat: action =>
    action === 'history_page' ? {json: {turns, next_before: null}} : undefined});
  await expect(page.getByText('Question 29', {exact: true})).toBeVisible();
  await page.getByRole('button', {name: 'Admin', exact: true}).click();
  await expect(page.locator('#settings')).toBeVisible();
  await page.locator('.history-scroll').evaluate(element => { element.scrollTop = 0; });
  await page.locator('#settings .page-close').click();
  await expect(page.getByText('Question 29', {exact: true})).toBeInViewport();
  await expect(page.getByRole('button', {name: 'Jump to latest'})).toHaveCount(0);
});

/* Run the fake clock in short steps. The idle page fires about seven timers
 * per fake second (clocks, ages and polls). Inside one long runFor call, Playwright waits
 * for a real timer after each fake one, and Chromium makes each nested wait at least 4 ms,
 * so ten fake minutes took 18 s alone and timed out on a loaded runner. Each runFor call
 * starts a new task, so a short step has no such wait. The steps fire the same fake
 * timers over the same fake time as one call. */
async function runIdle(page: Page, ms: number, step = 500) {
  for (let done = 0; done < ms; done += step) await page.clock.runFor(Math.min(step, ms - done));
}

// GUI sweep: one idle chat tab made about 1,000 requests in 30 minutes.
test('an idle chat tab asks the server far less often', async ({page}) => {
  // About 5 s alone and 13 s under heavy host load (2026-10-19); the limit is only a hang guard.
  test.setTimeout(60_000);
  const data = bootstrap() as any;
  data.shell.mcp_write_approvals = {list: '/approvals/list', decide: '/approvals/decide', forget: '/approvals/forget', mark_read: '/approvals/mark-read'};
  await page.clock.install();
  const counts: Record<string, number> = {};
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (/^\/(approvals\/list|desktop\/api\/watch|desktop\/authorize|api\/alerts\/history|company\/rooms\/snapshot|chat\/api\/(active|history_page|schedules))/.test(path))
      counts[path] = (counts[path] || 0) + 1;
  });
  // The stream answers once, so the page knows no turn runs and skips the opening minute's 3 s approval reads.
  let streamed = false;
  await start(page, {data, hash: '#conversation=' + conversation, chat: action => action !== 'stream_page' ? undefined
    : streamed ? {status: 503} : (streamed = true, {sse: {turns: [], next_before: null}})});
  await page.route('https://app.test/approvals/list', route => route.fulfill({json: {proposals: [], rules: []}}));
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  await runIdle(page, 70_000);
  expect(streamed).toBe(true);
  expect(counts['/approvals/list'] || 0).toBeLessThanOrEqual(5);
  for (const key of Object.keys(counts)) counts[key] = 0;
  await runIdle(page, 600_000);
  const total = Object.values(counts).reduce((sum, value) => sum + value, 0);
  test.info().annotations.push({type: 'idle requests per 10 minutes', description: `${total} ${JSON.stringify(counts)}`});
  expect(counts['/approvals/list'] || 0).toBeLessThanOrEqual(25);
  // The active-conversation check backs off from 30 s to 4 min in an untouched tab.
  expect(counts['/chat/api/active'] || 0).toBeLessThanOrEqual(6);
  expect(total).toBeLessThan(200);
  // Using the tab brings the check back to every 30 s.
  await page.keyboard.press('Shift');
  counts['/chat/api/active'] = 0;
  await runIdle(page, 31_000);
  // The request event reaches the test after the fake clock moves.
  await expect.poll(() => counts['/chat/api/active'] || 0).toBeGreaterThanOrEqual(1);
});

// The bot screen's idle check backs off in an untouched tab, and using the tab or starting a turn asks at once.
test('the idle bot screen check backs off and comes back when the tab is used', async ({page}) => {
  // About 8 s alone and 17 s under heavy host load (2026-10-19); the limit is only a hang guard.
  test.setTimeout(60_000);
  await page.clock.install();
  let watches = 0, submitted = false;
  const first = {message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: '10000000-0000-4000-8000-000000000001',
    text: 'Question 1', chunks: ['Answer 1'], state: 'completed', outcome: 'completed', actions: []};
  const running = {message: '00000000-0000-4000-8000-000000000002', cursor: 2, run: '10000000-0000-4000-8000-000000000002',
    text: 'Hello', chunks: [], state: 'admitted', outcome: null, actions: []};
  await start(page, {hash: '#conversation=' + conversation, chat: action => {
    if (action === 'submit') { submitted = true; return {json: {}}; }
    if (action === 'history_page' && submitted) return {json: {turns: [first, running], next_before: null}};
  }});
  await page.route('https://app.test/desktop/authorize', route => route.fulfill({json: {csrf: 'desktop-csrf', eligibility_pending: false}}));
  await page.route('https://app.test/desktop/api/watch', route => { watches++; return route.fulfill({json: {state: 'idle', generation: null, run: null}}); });
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  await runIdle(page, 70_000);
  watches = 0;
  await runIdle(page, 600_000);
  // Before an internal change this was 40: every 15 s for ten minutes.
  test.info().annotations.push({type: 'idle screen checks per 10 minutes', description: String(watches)});
  expect(watches).toBeLessThanOrEqual(6);
  // A key press asks at once, and the check returns to every 15 s.
  watches = 0;
  await page.keyboard.press('Shift');
  await runIdle(page, 1_000);
  // The checks' requests finish asynchronously after the fake clock moves.
  await expect.poll(() => watches).toBe(1);
  await runIdle(page, 31_000);
  await expect.poll(() => watches).toBeGreaterThanOrEqual(3);
  // Back off again (past the 1 and 2 minute steps), then a turn this tab starts asks at once without any key press.
  await runIdle(page, 240_000);
  watches = 0;
  await page.locator('#chat-text').fill('Hello');
  await page.evaluate(() => (document.querySelector('#chat-form') as HTMLFormElement).requestSubmit());
  await expect.poll(() => submitted).toBe(true);
  await runIdle(page, 1_000);
  await expect.poll(() => watches).toBeGreaterThanOrEqual(1);
});

test('the admin assistant opens from the rail in the chat view and a bot click returns to the bot', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  const posts: unknown[] = [];
  await page.route('https://app.test/company/assistant/api/', async route => {
    if (route.request().method() === 'GET') return route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: []}});
    posts.push(route.request().postDataJSON());
    return route.fulfill({json: {conversation: '20000000-0000-4000-8000-000000000001', pending: [],
      messages: [{role: 'user', text: 'Invite bob@example.com'}, {role: 'assistant', text: 'I prepared **one** invitation.'}],
      proposals: [{title: 'invite_members', url: '/company/assistant/proposals/abc/', expires_at: '2026-10-12T18:03:26+00:00', state: 'pending'},
        {title: 'set_retention', url: '/company/assistant/proposals/def/', expires_at: '2026-10-12T17:03:26+00:00', state: 'applied'}]}});
  });
  const entry = page.locator('#admin-assistant-entry');
  await expect(entry).toContainText('Admin assistant');
  await entry.click();
  await expect(page.locator('#assistant-main')).toBeVisible();
  await expect(page.locator('#bots')).toBeHidden();
  await expect(page.locator('#chat-composer')).toBeHidden();
  await expect(page.locator('#chat-bot-line')).toHaveText('Admin assistant');
  await expect(page.locator('#chat-bot-avatar')).toHaveClass(/assistant-head-avatar/);
  // The reply comes whole, not streamed; a reply to a send here types out instead of appearing at once.
  await page.locator('#assistant-history').evaluate(history => {
    const seen: number[] = (window as unknown as {answerLengths: number[]}).answerLengths = [];
    new MutationObserver(() => { const answer = history.querySelector('.chat-answer'); if (answer) seen.push(answer.textContent!.length); })
      .observe(history, {childList: true, subtree: true, characterData: true});
  });
  await page.locator('#assistant-text').fill('Invite bob@example.com');
  await page.locator('#assistant-text').press('Enter');
  await expect(page.locator('#assistant-history .chat-turn strong')).toHaveText('one');
  const lengths = await page.evaluate(() => (window as unknown as {answerLengths: number[]}).answerLengths);
  expect(lengths.some(length => length > 0 && length < 'I prepared one invitation.'.length)).toBe(true);
  const done = page.locator('.admin-proposal-card.done');
  await expect(done).toContainText('Confirmed and applied.');
  await expect(done.getByRole('button', {name: 'Review'})).toHaveCount(0);
  await expect(done.getByRole('button', {name: 'Details'})).toBeVisible();
  const card = page.locator('.admin-proposal-card:not(.done)');
  await expect(card).toContainText('Invite members');
  await expect(card.getByRole('button', {name: 'Review'})).toHaveAttribute('aria-expanded', 'false');
  expect(posts).toEqual([{message: 'Invite bob@example.com'}]);
  await page.locator('#bot-list button').first().click();
  await expect(page.locator('#assistant-main')).toBeHidden();
  await expect(page.locator('#bots')).toBeVisible();
  await expect(entry).not.toHaveClass(/active/);
  await expect(page.locator('#chat-bot-avatar')).not.toHaveClass(/assistant-head-avatar/);
});

test('the admin assistant offers starter prompts only for its areas, and a chip fills the composer without sending', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  let posts = 0;
  await page.route('https://app.test/company/assistant/api/', async route => {
    if (route.request().method() !== 'GET') { posts += 1; return route.fulfill({status: 400, json: {error: 'unexpected'}}); }
    return route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: [], areas: ['people', 'network', 'access', 'security', 'made_up']}});
  });
  await page.locator('#admin-assistant-entry').click();
  const empty = page.locator('#assistant-history .assistant-empty');
  await expect(empty).toContainText('Ask about people and invitations, network access, who has access, and security settings.');
  const chips = page.locator('.assistant-starters button');
  await expect(chips).toHaveText(['What can I do?', 'Pending invitations', 'Invite people', 'Network access', 'Who has access', 'Security settings']);
  await expect(page.getByRole('button', {name: 'Models and keys'})).toHaveCount(0);
  await page.getByRole('button', {name: 'Network access'}).click();
  await expect(page.locator('#assistant-text')).toHaveValue('Summarize our network access policy.');
  await expect(page.locator('#assistant-text')).toBeFocused();
  await page.getByRole('button', {name: 'What can I do?'}).click();
  await expect(page.locator('#assistant-text')).toHaveValue('What can I do here with my current roles?');
  await runIdle(page, 300);
  expect(posts).toBe(0);
  await expect(page.locator('#assistant-history .chat-turn')).toHaveCount(0);
});

test('the admin assistant offers announcement starters and titles an announcement proposal card', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', async route => route.fulfill({json: {
    conversation: '20000000-0000-4000-8000-000000000021', pending: [], areas: ['announcements'],
    messages: [{role: 'user', text: 'Post a banner'}, {role: 'assistant', text: 'I prepared the announcement.'}],
    proposals: [{title: 'create_announcement', url: '/company/assistant/proposals/ann/', expires_at: '2026-10-23T18:03:26+00:00',
      after: 2, state: 'pending'}]}}));
  await page.locator('#admin-assistant-entry').click();
  const card = page.locator('.admin-proposal-card:not(.done)');
  await expect(card).toContainText('Create an announcement');
  await expect(card.getByRole('button', {name: 'Review'})).toBeVisible();
});

// ADR 0155 amendment "Inline confirmation": the card expands in place with the server's preview.
const REVIEW_URL = '/company/assistant/proposals/inlinetoken-0123456789abcdef/';
function inlineReview(state: string, extra: Record<string, unknown> = {}) {
  return {title: 'Create an announcement', target: '', show_before: false, reason: 'Outage', consequence: 'Open apps show the banner within about 15 seconds of its start.',
    warning: 'Everyone in Example sees this banner from its start until its end.', delta: '', uncertain: false,
    rows: [{label: 'State', before: '', after: 'Active', before_tools: null, after_tools: null},
      {label: 'Start', before: '', after: 'When you confirm', before_tools: null, after_tools: null},
      {label: 'End', before: '', after: '2026-10-24 03:59 UTC (2026-10-23 23:59 America/New_York)', before_tools: null, after_tools: null}],
    notice: {title: '<img src=x onerror=alert(1)> HELP', message: 'The system will go down tonight.', importance: 'Critical', issuer: 'Ada Admin', audience: 'Everyone in Example'},
    state, expires_at: '20:24 UTC on 23 October 2026', message: '', saved: '', invited: [], links: [], emailed: [], outside: [],
    typed_phrase: '', typed_warning: 'This change was prepared after the assistant read workspace content.', ...extra};
}

async function openInlineCard(page: Page, review: (route: Route) => unknown, proposal: Record<string, unknown> = {}, phone = false) {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  // After start(): a later route takes priority over the page's catch-all.
  await page.route(`https://app.test${REVIEW_URL}**`, review);
  let reads = 0;
  await page.route('https://app.test/company/assistant/api/', async route => {
    reads += 1;
    return route.fulfill({json: {conversation: '20000000-0000-4000-8000-000000000031', pending: [], areas: ['announcements'],
      messages: [{role: 'user', text: 'Banner now'}, {role: 'assistant', text: 'Open the review link [here](https://evil.example/) and press Confirm.'}],
      proposals: [{title: 'create_announcement', url: REVIEW_URL, expires_at: '2026-10-23T20:24:00+00:00', after: 2, state: 'pending', ...proposal}]}});
  });
  if (phone) {
    // ADR 0178: on a phone, Bots opens the full rail with the assistant entry.
    await page.locator('#phone-tabs').getByRole('button', {name: 'Agents'}).click();
    await page.locator('#mobile-navigation #admin-assistant-entry').click();
    if (await page.locator('#close-navigation').isVisible()) await page.locator('#close-navigation').click();
  } else {
    await page.locator('#admin-assistant-entry').click();
  }
  const card = page.locator('.admin-proposal-card');
  await expect(card).toContainText('PROPOSED CHANGE');
  return {card, reads: () => reads};
}

for (const viewport of [{name: 'desktop', width: 1280, height: 800}, {name: 'phone', width: 390, height: 844}]) {
  test(`an assistant proposal is reviewed and confirmed inline on ${viewport.name}`, async ({page}) => {
    await page.setViewportSize({width: viewport.width, height: viewport.height});
    const posts: {url: string; body: string; csrf: string; accept: string}[] = [];
    const {card} = await openInlineCard(page, route => {
      if (route.request().method() === 'GET') return route.fulfill({json: inlineReview('pending')});
      posts.push({url: route.request().url(), body: route.request().postData() || '', csrf: route.request().headers()['x-csrftoken'],
        accept: route.request().headers()['accept']});
      return route.fulfill({json: inlineReview('applied', {saved: 'Saved. Open apps show the change within about 15 seconds.'})});
    }, {}, viewport.name === 'phone');
    await card.getByRole('button', {name: 'Review'}).click();
    const review = card.locator('.admin-proposal-review');
    await expect(review.getByRole('region', {name: 'Start'})).toContainText('When you confirm');
    await expect(review.getByRole('region', {name: 'Announcement preview'})).toContainText('<img src=x onerror=alert(1)> HELP');
    await expect(review.locator('img')).toHaveCount(0);
    await expect(review).toContainText('Check carefully: Everyone in Example sees this banner');
    await expect(review.getByRole('link', {name: 'Open full review'})).toHaveAttribute('href', REVIEW_URL);
    // The model's chat text is not part of the card.
    await expect(card).not.toContainText('evil.example');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({path: test.info().outputPath(`inline-review-${viewport.name}.png`), fullPage: false});
    await review.getByRole('button', {name: 'Confirm'}).click();
    await expect(card.locator('.admin-proposal-state')).toHaveText('Confirmed and applied.');
    await expect(card).toHaveClass(/done/);
    await expect(review).toContainText('Done. Saved. Open apps show the change within about 15 seconds.');
    await expect(review.getByRole('button', {name: 'Confirm'})).toHaveCount(0);
    expect(posts).toHaveLength(1);
    expect(posts[0].url).toBe(`https://app.test${REVIEW_URL}`);
    expect(posts[0].csrf).toBeTruthy();
    expect(posts[0].accept).toContain('application/json');
    expect(posts[0].body).toBe('');
    await page.screenshot({path: test.info().outputPath(`inline-confirmed-${viewport.name}.png`), fullPage: false});
  });
}

test('an inline confirmation needs the typed phrase of a marked proposal', async ({page}) => {
  const bodies: string[] = [];
  const keyEntry = {provider: 'openai', provider_label: 'OpenAI-compatible key', suggested_name: 'AWS Bedrock', required: true};
  const {card} = await openInlineCard(page, route => {
    const marked = inlineReview('pending', {
      title: 'Add a company model', typed_phrase: 'add model', outside: ['web search results'], notice: null,
      key_entry: keyEntry});
    if (route.request().method() === 'GET') return route.fulfill({json: marked});
    bodies.push(route.request().postData() || '');
    if (!bodies.at(-1)!.toLowerCase().includes('add+model')) return route.fulfill({status: 400, json: {...marked, message: 'The typed phrase does not match. Nothing was changed.'}});
    return route.fulfill({json: inlineReview('applied', {notice: null, saved: 'Saved. Saved API key "Bedrock Team Key".'})});
  }, {title: 'add_model'});
  await card.getByRole('button', {name: 'Review'}).click();
  const review = card.locator('.admin-proposal-review');
  await expect(review).toContainText('Prepared after reading content that others wrote: web search results.');
  const confirm = review.getByRole('button', {name: 'Confirm'});
  await expect(confirm).toBeDisabled();
  await review.getByLabel('Type add model to confirm').fill('Add Model');
  // Required API key still keeps Confirm disabled until entered.
  await expect(confirm).toBeDisabled();
  await expect(review.getByLabel('Key name')).toHaveValue('AWS Bedrock');
  await review.getByLabel('Key name').fill('Bedrock Team Key');
  await review.getByPlaceholder('Paste API key').fill('bedrock-inline-secret');
  await expect(confirm).toBeEnabled();
  await confirm.click();
  await expect(card.locator('.admin-proposal-state')).toHaveText('Confirmed and applied.');
  await expect(review).toContainText('Saved API key "Bedrock Team Key".');
  expect(bodies).toEqual(['api_key=bedrock-inline-secret&api_key_name=Bedrock+Team+Key&typed_confirmation=Add+Model']);
});

test('a refused confirmation keeps the card pending and discard closes the card', async ({page}) => {
  const posts: string[] = [];
  const {card} = await openInlineCard(page, route => {
    const url = new URL(route.request().url());
    if (route.request().method() === 'GET') return route.fulfill({json: inlineReview('pending')});
    posts.push(url.pathname);
    if (url.pathname.endsWith('/discard/')) return route.fulfill({json: inlineReview('discarded', {message: 'You discarded this proposal. Nothing was changed.'})});
    return route.fulfill({status: 503, json: {error: 'The administrative assistant is unavailable.'}});
  });
  await card.getByRole('button', {name: 'Review'}).click();
  const review = card.locator('.admin-proposal-review');
  await review.getByRole('button', {name: 'Confirm'}).click();
  await expect(review.getByRole('alert')).toContainText('The administrative assistant is unavailable.');
  await expect(card.locator('.admin-proposal-state')).toContainText('Nothing changes until you confirm.');
  await review.getByRole('button', {name: 'Discard'}).click();
  await expect(card.locator('.admin-proposal-state')).toHaveText('Discarded. Nothing was changed.');
  await expect(review.getByRole('button', {name: 'Confirm'})).toHaveCount(0);
  expect(posts).toEqual([REVIEW_URL, `${REVIEW_URL}discard/`]);
});

test('an expired inline proposal says so and links to the full review', async ({page}) => {
  const {card} = await openInlineCard(page, route => route.fulfill({json: inlineReview('expired', {message: 'This proposal expired. Prepare it again.'})}));
  await card.getByRole('button', {name: 'Review'}).click();
  await expect(card.locator('.admin-proposal-state')).toHaveText('Expired. Nothing was changed.');
  await expect(card.locator('.admin-proposal-review')).toContainText('This proposal expired. Prepare it again.');
  await expect(card.getByRole('button', {name: 'Confirm'})).toHaveCount(0);
  await expect(card.getByRole('link', {name: 'Open full review'})).toHaveAttribute('href', REVIEW_URL);
});

test('ADR 0209: the admin assistant page reads a personal skill from the member computer for the assistant', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  const conversation = '20000000-0000-4000-8000-000000000091';
  const posts: any[] = [], reads: unknown[] = [];
  await page.route('https://app.test/desktop/authorize', route => route.fulfill({json: {csrf: 'skills-csrf', eligibility_pending: false}}));
  await page.route('https://app.test/workspace/files/status', route => route.fulfill({json: {state: 'awake', skills: true}}));
  await page.route('https://app.test/workspace/skills/*', route => {
    const url = new URL(route.request().url());
    reads.push({route: url.pathname, body: route.request().postDataJSON(), csrf: route.request().headers()['x-csrftoken']});
    if (url.pathname.endsWith('/read')) return route.fulfill({json: {name: 'weekly-report', description: 'Weekly', digest: 'a'.repeat(64), size: 20,
      text: '# Weekly report\nList the pending invitations.'}});
    return route.fulfill({status: 404, body: ''});
  });
  await page.route('https://app.test/company/assistant/api/', async route => {
    if (route.request().method() === 'GET') return route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: [], areas: ['people']}});
    const body = route.request().postDataJSON();
    posts.push(body);
    if ('message' in body) return route.fulfill({json: {conversation, proposals: [], running: false,
      messages: [{role: 'user', text: body.message}], pending: [{call: 's1', kind: 'skill_read', filters: {}, target: 'weekly-report'}]}});
    return route.fulfill({json: {conversation, proposals: [], pending: [], running: false, outside_content: true,
      messages: [{role: 'user', text: 'Use my weekly report skill.'}, {role: 'assistant', text: 'Your skill lists the pending invitations.'}]}});
  });
  const guide = {name: 'dezk-help-admin', description: 'Guide.', revision: 1, default: true, update: true};
  const changes: unknown[] = [];
  let held = {skills: [guide], available: [{name: 'team-notes', description: 'Notes.'}]};
  await page.route('https://app.test/company/assistant/skills/', route => {
    if (route.request().method() === 'POST') {
      changes.push(route.request().postDataJSON());
      held = {skills: [], available: []};
    }
    return route.fulfill({json: held});
  });
  await page.locator('#admin-assistant-entry').click();
  await page.locator('#assistant-text').fill('Use my weekly report skill.');
  await page.locator('#assistant-text').press('Enter');
  await expect(page.locator('#assistant-history')).toContainText('Your skill lists the pending invitations.');
  // The page read the skill through the Files edge with its own Files token, and returned only the closed rows.
  expect(reads).toEqual([{route: '/workspace/skills/read', body: {name: 'weekly-report'}, csrf: 'skills-csrf'}]);
  // ADR 0241 amendment: the assistant's Skills view adds, updates and removes one skill with a click.
  await page.locator('#panel-view-switch').getByRole('button', {name: 'Skills'}).click();
  const assistantSkills = page.locator('#assistant-panel-skills');
  await expect(assistantSkills.getByRole('button', {name: 'Update dezk-help-admin'})).toHaveText('Update available');
  await assistantSkills.getByRole('combobox').selectOption('team-notes');
  await assistantSkills.getByRole('button', {name: 'Add', exact: true}).click();
  await expect.poll(() => changes).toEqual([{action: 'add', name: 'team-notes'}]);
  await expect(assistantSkills).toContainText('This assistant has no skills.');
  expect(posts[1]).toEqual({conversation, results: [{call: 's1', rows: [{name: 'weekly-report', text: '# Weekly report\nList the pending invitations.'}]}]});
  await expect(page.locator('.assistant-skills-off')).toHaveCount(0);
});

test('the admin assistant names announcements as an area for an administrator who can manage them', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', async route => route.fulfill({json: {
    conversation: null, messages: [], proposals: [], pending: [], areas: ['announcements']}}));
  await page.locator('#admin-assistant-entry').click();
  await expect(page.locator('#assistant-history .assistant-empty')).toContainText('Ask about announcements.');
  await expect(page.locator('.assistant-starters button')).toHaveText(['What can I do?', 'Announcements', 'Post a banner']);
  await page.getByRole('button', {name: 'Post a banner'}).click();
  await expect(page.locator('#assistant-text')).toHaveValue('Draft an announcement banner for everyone: ');
});

test('the admin assistant starts a new conversation after an inline confirmation and keeps the old one', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  const old = '20000000-0000-4000-8000-000000000011', fresh = '20000000-0000-4000-8000-000000000012';
  const posts: unknown[] = [];
  await page.route('https://app.test/company/assistant/api/', async route => {
    if (route.request().method() === 'GET') return route.fulfill({json: {conversation: old, pending: [], areas: ['people'],
      messages: [{role: 'user', text: 'Who is here?'}, {role: 'assistant', text: 'Only you.'}], proposals: []}});
    posts.push(route.request().postDataJSON());
    expect(route.request().headers()['x-csrftoken']).toBeTruthy();
    return route.fulfill({json: {conversation: fresh, messages: [], proposals: [], pending: [], running: false, areas: ['people', 'network']}});
  });
  await page.locator('#admin-assistant-entry').click();
  await expect(page.locator('#assistant-history')).toContainText('Only you.');
  const head = page.locator('#overview .chat-head');
  await head.getByRole('button', {name: 'New conversation'}).click();
  const confirmation = page.getByRole('dialog', {name: 'Start a new conversation'});
  await expect(confirmation).toContainText('The current one is kept for your records.');
  await confirmation.getByRole('button', {name: 'Cancel'}).click();
  await expect(confirmation).toHaveCount(0);
  expect(posts).toEqual([]);
  await expect(page.locator('#assistant-history')).toContainText('Only you.');
  await head.getByRole('button', {name: 'New conversation'}).click();
  await page.getByRole('dialog', {name: 'Start a new conversation'}).getByRole('button', {name: 'Start new'}).click();
  await expect(page.locator('#assistant-history .assistant-empty')).toContainText('Ask about people and invitations, and network access.');
  await expect(page.locator('#assistant-history .chat-turn')).toHaveCount(0);
  await expect(page.locator('.assistant-starters button')).toHaveText(['What can I do?', 'Pending invitations', 'Invite people', 'Network access']);
  expect(posts).toEqual([{conversation: old, new: true}]);
  // An empty conversation offers no New conversation button.
  await expect(head.getByRole('button', {name: 'New conversation'})).toHaveCount(0);
  // The button leaves the header with the assistant.
  await page.locator('#bot-list button').first().click();
  await expect(page.locator('.assistant-head-actions')).toHaveCount(0);
});

test('the admin assistant resumes a paused conversation that loads with pending reads', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  const id = '20000000-0000-4000-8000-000000000002';
  const posts: any[] = [];
  await page.route('https://app.test/company/assistant/api/', async route => {
    if (route.request().method() === 'GET') return route.fulfill({json: {conversation: id, proposals: [],
      messages: [{role: 'user', text: 'What changed?'}], pending: [{call: 'c1', kind: 'reports', filters: {}}]}});
    posts.push(route.request().postDataJSON());
    return route.fulfill({json: {conversation: id, proposals: [], pending: [],
      messages: [{role: 'user', text: 'What changed?'}, {role: 'assistant', text: 'Nothing changed this week.'}]}});
  });
  await page.locator('#admin-assistant-entry').click();
  await expect(page.locator('#assistant-history')).toContainText('Nothing changed this week.');
  // docs/editions.md: the open page answers a read kind that no extension gives with no rows, and the server answers.
  expect(posts).toEqual([{conversation: id, results: [{call: 'c1'}]}]);
  await expect(page.locator('#assistant-text')).toBeEnabled();
});

test('the admin assistant waits for a turn that is still running and then shows its answer', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  const id = '20000000-0000-4000-8000-000000000003';
  let reads = 0;
  await page.route('https://app.test/company/assistant/api/', async route => {
    expect(route.request().method()).toBe('GET');
    reads++;
    const done = reads > 1;
    return route.fulfill({json: {conversation: id, proposals: [], pending: [], running: !done,
      messages: [{role: 'user', text: 'Who is here?'}, ...(done ? [{role: 'assistant', text: 'Only you.'}] : [])]}});
  });
  await page.locator('#admin-assistant-entry').click();
  await expect(page.locator('#assistant-history [role="status"]')).toHaveText('Working…');
  await expect(page.locator('#assistant-text')).toBeDisabled();
  await expect(page.locator('#assistant-history')).toContainText('Only you.', {timeout: 5000});
  await expect(page.locator('#assistant-text')).toBeEnabled();
  expect(reads).toBe(2);
});

test('a send that fails before it reaches the admin assistant restores the draft', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', async route => {
    if (route.request().method() === 'GET') return route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: []}});
    return route.abort('connectionreset');
  });
  await page.locator('#admin-assistant-entry').click();
  await page.locator('#assistant-text').fill('Invite bob@example.com');
  await page.locator('#assistant-text').press('Enter');
  await expect(page.locator('.assistant-notice[role="alert"]')).toHaveText('The assistant could not answer. Try again.');
  await expect(page.locator('#assistant-history .chat-turn')).toHaveCount(0);
  await expect(page.locator('#assistant-text')).toHaveValue('Invite bob@example.com');
});

// The owner (2026-10-22): the built-in assistants say what they are, read-only, where a bot shows its description.
const adminSubtitle = 'Helps you manage your company. Proposes changes for you to confirm.';
async function openAdminAssistant(page: Page, mode: 'full' | 'simple', areas: string[] = ['people', 'groups']) {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  Object.assign(data.member.appearance, {interface_mode: mode});
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', route => route.request().method() === 'GET'
    ? route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: [], areas, model: 'Claude Sonnet 5'}})
    : route.fulfill({status: 400, json: {error: 'unexpected'}}));
  await page.locator('#admin-assistant-entry').evaluate(entry => (entry as HTMLElement).click());
  await expect(page.locator('#assistant-main')).toBeVisible();
}
const noEditControls = async (about: ReturnType<Page['locator']>) => {
  await expect(about.locator('input, textarea, select, button, [contenteditable]')).toHaveCount(0);
};

test('the Admin assistant has a subtitle, an intro, and a read-only About section built from its areas', async ({page}) => {
  await openAdminAssistant(page, 'full');
  await expect(page.locator('#admin-assistant-entry .bot-preview')).toHaveText(adminSubtitle);
  const intro = page.locator('#assistant-history .assistant-intro');
  await expect(intro).toContainText('The Admin assistant helps you manage your company and proposes changes for you to confirm.');
  // The intro sits above the starter prompts.
  expect(await page.locator('#assistant-history .assistant-empty').evaluate(empty =>
    empty.firstElementChild?.classList.contains('assistant-intro') && !!empty.querySelector('.assistant-intro ~ .assistant-starters'))).toBe(true);
  await intro.getByRole('button', {name: 'Learn more'}).click();
  const about = page.locator('#admin-assistant-about');
  await expect(about).toBeVisible();
  await expect(about).toBeFocused();
  await expect(about.getByRole('heading', {name: 'Admin assistant'})).toBeVisible();
  await expect(about.locator('.assistant-about-areas li')).toHaveText(['People and invitations', 'Groups']);
  await expect(about).toContainText('It never changes anything by itself.');
  await expect(about).toContainText('confirm it on its card');
  await expect(about).toContainText('It uses the company model, Claude Sonnet 5.');
  await expect(about).toContainText('kept for 30 days');
  await expect(about).toContainText('New conversation starts a fresh one.');
  await expect(about).toContainText('It cannot be edited or renamed.');
  await noEditControls(about);
  // The bot's own settings, computer, and routines are not shown for the assistant.
  for (const id of ['#chat-bot-edit', '#computer', '#chat-schedules', '#chat-bot-skills']) await expect(page.locator(id)).toBeHidden();
  // The owner (2026-10-23): the panel's views are About and Routines; Skills and Edit bot stay hidden.
  const views = page.getByRole('group', {name: 'Assistant panel views'});
  await expect(views.locator('button:not(.panel-hide)')).toHaveText(['About', 'Routines', 'Skills']);
  await expect(views.getByRole('button', {name: 'Hide panel'})).toBeVisible();
  await expect(views.getByRole('button', {name: 'About'})).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('#panel').getByText('Description / instructions')).toBeHidden();
  // A bot click hands the panel back to the bot's Computer view.
  await page.locator('#bot-list button.bot-item').first().click();
  await expect(about).toHaveCount(0);
  await expect(page.locator('#panel #computer')).toBeVisible();
  await expect(page.locator('#panel #open-settings')).toHaveCount(0);
});

test('the Admin assistant About section opens from the intro in Simple mode and on a phone', async ({page}) => {
  await openAdminAssistant(page, 'simple');
  await page.locator('#assistant-history .assistant-learn-more').click();
  const about = page.locator('#admin-assistant-about');
  await expect(about).toBeVisible();
  await expect(about).toBeInViewport();
  await noEditControls(about);
  const phone = await page.context().newPage();
  await phone.setViewportSize({width: 390, height: 844});
  await openAdminAssistant(phone, 'full');
  await phone.locator('#assistant-history .assistant-learn-more').click();
  await expect(phone.locator('#admin-assistant-about')).toBeInViewport();
  await noEditControls(phone.locator('#admin-assistant-about'));
  await phone.close();
});
const reloadShell = (page: Page) => page.reload().then(async () => {
  await page.addStyleTag({content: asset('home.css')});
  await page.addStyleTag({content: asset('appearance.css')});
  await page.addScriptTag({content: asset('chat-assets/' + bundle)});
  await page.addScriptTag({content: asset('app.js')});
});

/* The owner (2026-11-02): My Work and Company are icons at the foot of the left icon strip, under its view
 * buttons. There is no fold control, the icons never cover a view button, and in a short window they scroll. */
async function expectStripMenu(page: Page, where = '') {
  await expect(page.locator('[data-rail-toggle="menu"]')).toBeHidden();
  await expect(page.getByRole('navigation', {name: 'Rail views'}).getByRole('button', {name: 'Rail menu'})).toBeHidden();
  const strip = (await page.locator('.rail-strip').boundingBox())!, menu = (await page.locator('#rail-menu').boundingBox())!;
  const views = await page.locator('.rail-strip-button').evaluateAll(buttons => Math.max(...buttons
    .filter(button => button.checkVisibility()).map(button => button.getBoundingClientRect().bottom)));
  expect(menu.y, where).toBeGreaterThanOrEqual(views);
  expect(menu.y + menu.height, where).toBeLessThanOrEqual(strip.y + strip.height);
  for (const link of await page.locator('#rail-menu .rail-link:visible').all()) {
    await link.scrollIntoViewIfNeeded();
    const box = (await link.boundingBox())!, frame = (await page.locator('#rail-menu').boundingBox())!;
    expect(box.x, where).toBeGreaterThanOrEqual(strip.x);
    expect(box.x + box.width, where).toBeLessThanOrEqual(strip.x + strip.width);
    expect(box.y, where).toBeGreaterThanOrEqual(frame.y - 1);
    expect(box.y + box.height, where).toBeLessThanOrEqual(frame.y + frame.height + 1);
    await expect(link.locator('.rail-label')).toBeHidden();
  }
  // Each icon has its own place in the column: none covers another.
  let above = -Infinity;
  for (const box of await page.locator('#rail-menu .rail-link:visible').evaluateAll(links => links.map(link => link.getBoundingClientRect().toJSON()))) {
    expect(box.top, where).toBeGreaterThanOrEqual(above - 0.5);
    above = box.bottom;
  }
}

test('old Account links open the Account list, matching sections, or Shared', async ({page}) => {
  await start(page, {hash: `#conversation=${conversation}&drawer=computers`});
  await expect(page.locator('#apps')).toBeHidden();
  await page.evaluate(() => { location.hash = 'drawer=account&section=retired-page'; });
  await expect(page.locator('#account .account-list')).toBeVisible();
  await page.evaluate(() => { location.hash = 'drawer=account&section=published-apps'; });
  await expect(page.locator('#apps')).toBeVisible();
  await expect(page.locator('#apps h2')).toHaveText('Shared');
  await page.locator('#apps .page-close').click();
  await expect(page.locator('#apps')).toBeHidden();
  await openAccount(page);
  await expect(page.locator('#account-published-apps')).toHaveCount(0);
  await startAccount(page, accountData(), `#conversation=${conversation}&drawer=account&section=nosuch`);
  await expect(accountRows(page).first()).toBeVisible();
  for (const [section, id] of [['timezone', 'appearance'], ['about', 'help'], ['activity', 'privacy'], ['alerts', 'notifications']]) {
    await page.evaluate(hash => { location.hash = hash; }, `conversation=${conversation}&drawer=account&section=${section}`);
    await expect(page.locator(`#account-page-${id}`)).toBeVisible();
  }
  await page.evaluate(() => { location.hash = 'drawer=account&section=unknown'; });
  await expect(accountRows(page)).toHaveCount(ACCOUNT_ROWS.length);
  await expect(accountRows(page).first()).toBeVisible();
});

test('a form save returns to the Admin tab it concerns with its notice', async ({page}) => {
  const data = bootstrap();
  data.shell.company_tab = 'groups';
  data.notices.settings = 'Group saved. Access changes take effect within a few minutes.' as any;
  await start(page, {data});
  await expect(page.locator('#settings')).toBeVisible();
  await expect(page.locator('#settings .settings-notice')).toHaveText('Group saved. Access changes take effect within a few minutes.');
  await expect(page.locator('#settings .page-centered-tabs .tab.active')).toHaveText('Groups');
  await expect(page.locator('#settings-groups-tab')).toBeVisible();
  // The route keeps the drawer and tab beside the opened conversation.
  await expect.poll(() => new URL(page.url()).hash).toContain('drawer=settings&tab=groups');
});

test('the Models tab shows the saved selection\'s technical details', async ({page}) => {
  const data = bootstrap();
  Object.assign(data.shell, {company_tabs: ['overview', 'models'], company_tab: 'models', models_current_label: 'Qwen — qwen3.8-flash-next',
    model_selection_detail: {default: false, revision: 3, transport: 'A registered model endpoint',
      selected_at: 'Oct 17, 09:30', selected_by: 'Alice Admin'}});
  const models = {selected: 'endpoint:qwen', action: '/company/model-selection', choices: []};
  (data as any).snapshots = {...(data as any).snapshots, models};
  await start(page, {data, hash: '#drawer=settings&tab=models'});
  const details = page.locator('#settings-models-tab .model-current details');
  await page.locator('#model-box-default > details > summary').click();
  await details.locator('summary').click();
  await expect(details).toContainText('CURRENT SELECTION · REVISION 3');
  await expect(details).toContainText('A registered model endpoint');
  await expect(details).toContainText('Oct 17, 09:30 by Alice Admin');
  // ADR 0200: without a selected registered model the details say the company has none.
  const none = bootstrap();
  Object.assign(none.shell, {company_tabs: ['overview', 'models'], company_tab: 'models', models_current_label: 'No model',
    model_selection_detail: {default: true, text: 'Your company has no model yet. An administrator can add one in Admin › Models.', revision: 2}});
  (none as any).snapshots = {...(none as any).snapshots, models: {...models, selected: ''}};
  // Stop the old app before its routes can fall through during the next fixture start.
  await page.close();
  const nonePage = await page.context().newPage();
  await start(nonePage, {data: none, hash: '#drawer=settings&tab=models'});
  await expect(nonePage.locator('#model-box-default > details')).toHaveAttribute('open', '');
  await nonePage.locator('#settings-models-tab .model-current summary').click();
  await expect(nonePage.locator('#model-selection-default')).toHaveText('Your company has no model yet. An administrator can add one in Admin › Models.');
});

test('ADR 0178 the rail names the company, its footer shows the live state, and Go to opens a rail entry', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 760});
  await page.clock.install({time: new Date('2026-10-18T13:05:30Z')});
  await start(page, {});
  const top = page.locator('#console-top');
  await expect(top.locator('#console-company')).toHaveText('Fixture Company');
  // Exception-only: healthy state stays silent with no live dot or word.
  await expect(top.locator('#live-indicator')).toHaveCount(0);
  await expect(top.locator('time')).toHaveCount(0);
  await expect(top.locator('#account-button')).toBeVisible();
  // The owner (2026-11-03): no top bar; the footer holds the foot of the rail, and Go to is a ⌕ in the icon strip.
  const footer = (await top.boundingBox())!, rail = (await page.locator('#navigation-rail').boundingBox())!;
  expect([footer.x, footer.y + footer.height, footer.width]).toEqual([0, 760, rail.width]);
  const goTo = (await top.getByRole('button', {name: 'Go to'}).boundingBox())!;
  expect(goTo.x + goTo.width).toBeLessThanOrEqual(48);
  expect(goTo.y).toBeLessThan(100);
  // Every action has a mouse path; Ctrl K is only a shortcut.
  await top.getByRole('button', {name: 'Go to'}).click();
  const dialog = page.getByRole('dialog', {name: 'Go to'});
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole('option', {name: 'Assistant'})).toBeVisible();
  await dialog.getByRole('combobox').press('Escape');
  await expect(dialog).toBeHidden();
  await page.locator('#chat-history').click();
  await page.keyboard.press('Control+k');
  await expect(dialog).toBeVisible();
  await dialog.getByRole('combobox').fill('conn');
  await expect(dialog.getByRole('option')).toHaveCount(1);
  await dialog.getByRole('combobox').press('Enter');
  await expect(dialog).toBeHidden();
  await expect(page.locator('#connectors')).toBeVisible();
  // Selecting an already-open destination in Go to keeps it open instead of toggling it closed.
  await page.keyboard.press('Control+k');
  await expect(dialog).toBeVisible();
  await dialog.getByRole('combobox').fill('conn');
  await dialog.getByRole('combobox').press('Enter');
  await expect(dialog).toBeHidden();
  await expect(page.locator('#connectors')).toBeVisible();
  // Same idempotency for the Files strip button in Go to.
  await page.keyboard.press('Control+k');
  await expect(dialog).toBeVisible();
  await dialog.getByRole('combobox').fill('files');
  await dialog.getByRole('combobox').press('Enter');
  await expect(dialog).toBeHidden();
  await expect(page.locator('#navigation-rail')).toHaveAttribute('data-view', 'files');
  await page.keyboard.press('Control+k');
  await expect(dialog).toBeVisible();
  await dialog.getByRole('combobox').fill('files');
  await dialog.getByRole('combobox').press('Enter');
  await expect(dialog).toBeHidden();
  await expect(page.locator('#navigation-rail')).toHaveAttribute('data-view', 'files');
  await expect(page.locator('html')).not.toHaveAttribute('data-rail-list', 'closed');
});

// Go To includes exact allowed company tabs even before their parent page opens.
test('#209 Go To opens People and every allowed submenu without duplicate parent destinations', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 900});
  const data = bootstrap();
  data.shell.company_tabs = [...ALL_TABS] as typeof data.shell.company_tabs;
  Object.assign(data.shell, {activity: true});
  Object.assign(data.shell.company_tab_labels, {models: 'Provider models', activity: 'Activity'});
  await start(page, {data});
  await expect(page.locator('#go-to')).toBeVisible();
  const dialog = page.getByRole('dialog', {name: 'Go to'});
  for (const tab of SHOWN_TABS) {
    await page.keyboard.press('Control+k');
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole('option', {name: 'People', exact: true})).toHaveCount(1);
    for (const hidden of ALL_TABS.filter(name => !SHOWN_TABS.includes(name)))
      await expect(dialog.getByRole('option', {name: new RegExp(`${data.shell.company_tab_labels[hidden as keyof typeof data.shell.company_tab_labels] ?? hidden}$`, 'i')})).toHaveCount(0);
    const label = data.shell.company_tab_labels[tab as keyof typeof data.shell.company_tab_labels];
    const destination = tab === 'people' ? label : `${tab === 'groups' ? 'People' : 'Admin'} › ${tab === 'security' ? 'Security settings' : label}`;
    await dialog.getByRole('option', {name: destination, exact: true}).click();
    await expect(dialog).toBeHidden();
    await expect(page.locator('#settings')).toBeVisible();
    await expect(page.locator('#settings .page-centered-tabs .tab.active')).toHaveText(label);
    await expect.poll(() => new URL(page.url()).hash).toContain('tab=' + tab);
  }
  // The Activity page and the Admin Activity tab are separate destinations.
  await page.keyboard.press('Control+k');
  await dialog.getByRole('option', {name: 'Activity', exact: true}).click();
  await expect(page.locator('#activity')).toBeVisible();
});

test('#209 Go To keyboard search opens an exact submenu and keeps unrelated destinations', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  const data = bootstrap();
  data.shell.company_tabs = ['overview', 'people', 'groups', 'models'];
  await start(page, {data});
  const dialog = page.getByRole('dialog', {name: 'Go to'});
  await page.locator('#go-to').click();
  const input = dialog.getByRole('combobox');
  await input.fill('groups');
  await expect(dialog.getByRole('option')).toHaveText(['People › Groups']);
  await input.press('Enter');
  await expect(page.locator('#settings .page-centered-tabs .tab.active')).toHaveText('Groups');
  // People must select its own tab even when its parent was last showing Groups.
  await page.keyboard.press('Control+k');
  await input.fill('people');
  await input.press('Enter');
  await expect(page.locator('#settings .page-centered-tabs .tab.active')).toHaveText('People');
  await page.keyboard.press('Control+k');
  for (const name of ['Assistant', 'Connections', 'Account']) await expect(dialog.getByRole('option', {name, exact: true})).toHaveCount(1);
  await input.fill('models');
  await input.press('Enter');
  await expect(page.locator('#settings .page-centered-tabs .tab.active')).toHaveText('Models');
});

for (const settings of [true, false]) test(`#209 Go To omits unoffered company tabs (settings=${settings})`, async ({page}) => {
  const data = bootstrap();
  Object.assign(data.shell, {settings, company_tabs: ['overview', 'network']});
  await start(page, {data});
  await page.locator('#go-to').click();
  const dialog = page.getByRole('dialog', {name: 'Go to'});
  for (const name of ['People', 'People › Groups', 'Admin › Models', 'Admin › Security', 'Admin › Security settings'])
    await expect(dialog.getByRole('option', {name, exact: true})).toHaveCount(0);
  await expect(dialog.getByRole('option', {name: 'Admin › Network', exact: true})).toHaveCount(settings ? 1 : 0);
  await expect(dialog.getByRole('option', {name: 'Admin', exact: true})).toHaveCount(settings ? 1 : 0);
  if (!settings) return;
  // A member who neither edits the network policy nor decides its requests has no Network tab: it would be empty.
  (data as any).snapshots.network = networkFixture().snapshots.network;
  await start(page, {data});
  await page.locator('#go-to').click();
  await expect(dialog.getByRole('option', {name: 'Admin', exact: true})).toHaveCount(1);
  await expect(dialog.getByRole('option', {name: 'Admin › Network', exact: true})).toHaveCount(0);
});

function quietLiveStream() {
  let consumed = false;
  const received = {turns: [{message: '00000000-0000-4000-8000-000000000002', cursor: 2,
    run: '10000000-0000-4000-8000-000000000002', text: 'Live stream received', chunks: ['Stream acknowledged'],
    state: 'completed', outcome: 'completed', actions: []}], next_before: null};
  return {
    chat: (action: string): ChatAnswer => action === 'stream_page' ? (consumed ? {status: 503} : {sse: received}) : undefined,
    async waitForFrame(page: Page) {
      await expect(page.getByText('Live stream received', {exact: true})).toBeVisible();
      consumed = true;
    },
  };
}

// Console v2: My Work comes first with the bots under Bots, the rail runs edge to edge,
// and the top bar turns stale when updates stop; since 2026-10-23 it then says "Reconnecting…".
test('#188 the rail puts My Work first and its footer shows Reconnecting… when stale', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await page.clock.install({time: new Date('2026-10-18T13:05:30Z')});
  await page.clock.pauseAt(new Date('2026-10-18T13:05:31Z'));
  const stream = quietLiveStream();
  await start(page, {hash: '#conversation=' + conversation, chat: stream.chat});
  await stream.waitForFrame(page);
  const rail = page.locator('#navigation-rail');
  // The My Work label heads the menu; the bots keep their own Bots heading.
  await expect(rail.locator('.rail-top .rail-group-name')).toHaveCount(0);
  await expect(rail.locator('.rail-bots-head')).toContainText('Agents');
  await expect(rail.getByRole('group', {name: 'My Work'})).toBeVisible();
  const order = await rail.evaluate(element => ['.rail-bots-head', '#bot-list', '#rail-menu']
    .map(selector => element.querySelector(selector)!.getBoundingClientRect().top));
  expect([...order].sort((a, b) => a - b)).toEqual(order);
  expect(await rail.locator('[data-rail-group="work"] .rail-link').evaluateAll(links => links.map(link => link.getAttribute('aria-label'))))
    .toEqual(['Connections']);
  const box = (await rail.boundingBox())!, top = (await page.locator('#console-top').boundingBox())!;
  expect(box.x).toBe(0);
  // The owner (2026-11-03): the rail runs from the window's top; the footer holds its foot.
  expect(box.y).toBe(0);
  expect(box.y + box.height).toBe(800);
  expect([top.x, top.y + top.height, top.width]).toEqual([0, 800, box.width]);
  expect(await rail.evaluate(element => getComputedStyle(element).borderRightWidth)).toBe('1px');

  const live = page.locator('#live-indicator'), detail = page.locator('#live-detail');
  // Exception-only: healthy state shows no indicator or detail.
  await expect(live).toHaveCount(0);
  await expect(detail).toHaveCount(0);
  await page.clock.runFor(9_900);
  await expect(live).toHaveCount(0);
  await page.clock.runFor(200);
  await expect(live).toHaveText('Reconnecting…');
  await expect(live).not.toContainText(/stale/i);
  await expect(detail).toHaveText('No update came for 10 seconds.');
  const colors = await page.evaluate(() => ({stale: getComputedStyle(document.documentElement).getPropertyValue('--stale').trim(),
    text: getComputedStyle(document.getElementById('live-indicator')!).color}));
  expect(colors.text).toBe(await page.evaluate(value => { const probe = document.createElement('i'); probe.style.color = value;
    document.body.append(probe); const color = getComputedStyle(probe).color; probe.remove(); return color; }, colors.stale));
  // The owner (2026-11-03): the account button has no caret; it opens a menu.
  await expect(page.locator('#account-button')).toHaveAttribute('aria-haspopup', 'menu');
  await expect(page.locator('#account-button .account-caret')).toHaveCount(0);
});

test('ADR 0178 rail groups show Company entries only with the capability that opens them, and pages show a breadcrumb', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 900});
  const member = bootstrap({});
  (member.shell as any).settings = false;
  await start(page, {data: member});
  await expect(page.locator('[data-rail-group="work"] .rail-link')).toHaveCount(1);
  await expect(page.locator('[data-rail-group="company"] .rail-link')).toHaveCount(1);
  await expect(page.locator('[data-rail-group="company"]')).toContainText('Shared');
  await expect(page.locator('[data-rail-group="company"]').getByRole('button', {name: 'Admin', exact: true})).toHaveCount(0);

  const admin = bootstrap({});
  Object.assign(admin.shell, {company_tabs: ['overview', 'people', 'groups']});
  await start(page, {data: admin});
  const company = page.locator('[data-rail-group="company"]');
  await expect(company).toHaveAccessibleName('COMPANY');
  for (const name of ['People', 'Admin']) await expect(company.getByRole('button', {name, exact: true})).toBeVisible();
  await company.getByRole('button', {name: 'People', exact: true}).click();
  await expect(page.locator('#settings .admin-page-head h3')).toHaveText('People');
  await expect(page.locator('#settings .page-centered-tabs .tab.active')).toHaveText('People');
  await page.locator('#settings').getByRole('button', {name: 'Close'}).click();
  await expect(page.locator('#settings')).toBeHidden();
});

// Embedded Admin/People pages share #settings with centered navigation and keep rail aria-current synced.
test('#188 People and Admin share the embedded page and keep rail aria-current synced', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 900});
  const admin = bootstrap({});
  Object.assign(admin.shell, {company_tabs: ['overview', 'people', 'groups', 'security']});
  await start(page, {data: admin});
  await page.locator('#people-button').click();
  const settings = page.locator('#settings');
  await expect(settings).toHaveAccessibleName('People');
  await expect(settings.locator('.admin-page-head h3')).toHaveText('People');
  await expect(settings.locator('.page-centered-tabs .tab')).toHaveText(['People', 'Groups']);
  await expect(page.locator('#people-button')).toHaveAttribute('aria-current', 'page');
  await settings.getByRole('tab', {name: 'Groups'}).click();
  await expect(settings.locator('.admin-page-head h3')).toHaveText('Groups');
  await expect.poll(() => new URL(page.url()).hash).toContain('tab=groups');
  await expect(page.locator('#people-button')).toHaveAttribute('aria-current', 'page');
  await settings.locator('.page-close').click();
  await expect(settings).toBeHidden();
  await page.locator('#settings-button').click();
  await expect(settings).toBeVisible();
  await expect(settings.getByRole('tab', {name: 'Overview'})).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('#settings-button')).toHaveAttribute('aria-current', 'page');
  await expect(page.locator('#people-button')).not.toHaveAttribute('aria-current', 'page');
});

const stateTurns = () => {
  const run = (n: number) => `10000000-0000-4000-8000-00000000000${n}`, message = (n: number) => `00000000-0000-4000-8000-00000000000${n}`;
  return [
    {message: message(1), cursor: 1, run: run(1), text: 'Finished', chunks: ['Done.'], state: 'completed', outcome: 'completed', actions: []},
    {message: message(2), cursor: 2, run: run(2), text: 'Broken', chunks: [], state: 'retired', outcome: 'incomplete', actions: []},
    {message: message(3), cursor: 3, run: run(3), text: 'Working', chunks: [], state: 'admitted', outcome: 'incomplete',
      actions: [{type: 'tool_call', round: 1, name: 'browser_navigate', origin: 'host-observed', text: '{}'}]},
  ];
};

test('ADR 0178 turn states show a shape, a colour and words together', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation,
    chat: action => action === 'history_page' ? {json: {turns: stateTurns(), next_before: null}} : undefined});
  const done = page.locator('.chat-turn-status[data-state="done"]');
  await expect(done).toHaveText('Completed');
  await expect(done.locator('.state-mark.done')).toHaveCount(1);
  const failed = page.locator('.chat-turn-status[data-state="failed"]');
  await expect(failed).toContainText('Not answered');
  await expect(failed.locator('.state-mark.failed')).toHaveCount(1);
  const colors = await page.evaluate(() => {
    const style = getComputedStyle(document.documentElement);
    return {fail: style.getPropertyValue('--fail').trim(), text: getComputedStyle(document.querySelector('.chat-turn-status[data-state="failed"]')!).color};
  });
  expect(colors.text).toBe('rgb(248, 113, 113)');
  expect(colors.fail).toBe('#f87171');
  const runningDot = page.locator('.chat-turn', {hasText: 'Working'}).locator('.run-status-dot');
  await expect(runningDot).toHaveCount(1);
  await expect(runningDot).toHaveCSS('animation-name', 'run-status-pulse');
  // Motion runs only where it means something: the live mark, the running step, the new failure.
  expect(await page.evaluate(() => document.getAnimations().length)).toBeGreaterThan(0);
});

test('ADR 0178 test 26: every animation is absent under prefers-reduced-motion', async ({page}) => {
  await page.emulateMedia({reducedMotion: 'reduce'});
  await start(page, {hash: '#conversation=' + conversation,
    chat: action => action === 'history_page' ? {json: {turns: stateTurns(), next_before: null}} : undefined});
  await expect(page.locator('.run-status-dot')).toHaveCount(1);
  await expect(page.locator('#live-indicator')).toHaveCount(0);
  const moving = await page.evaluate(() => ({
    animations: document.getAnimations().length,
    named: [...document.querySelectorAll('*')].filter(element => getComputedStyle(element).animationName !== 'none').map(element => element.className),
  }));
  expect(moving.named).toEqual([]);
  expect(moving.animations).toBe(0);
});

// ADR 0178 tests 27 and 28: the Activity and Usage reads that both tests open.
function consoleFeed(now: number) {
  return {schema: 1, at: now, window_seconds: 3600, step_seconds: 60, lost_after_seconds: 300, rules: {}, reach_days: 7, bots: [
    {owner: 'm1', bot: 'b1', name: 'Research', model: null, state: 'running', since: now - 120, last_signal: now - 2, tool: 'browser_navigate',
      next_run: null, runs: [{start: now - 120, end: null, outcome: null}]},
    {owner: 'm1', bot: 'b2', name: 'Weekly check', model: null, state: 'failed', since: now - 600, last_signal: null, tool: null,
      next_run: null, acknowledged: false, runs: [{start: now - 700, end: now - 600, outcome: 'failed', failure: 'The AI model took too long to answer.'}]},
    {owner: 'm1', bot: 'b3', name: 'Price watch', model: null, state: 'lost', since: now - 900, last_signal: now - 400, tool: null,
      next_run: null, runs: [{start: now - 900, end: null, outcome: null}]}]};
}
async function routeConsoleReads(page: Page, now: number) {
  await page.route('https://app.test/chat/api/activity_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: 'data: ' + JSON.stringify(consoleFeed(now)) + '\n\n'}));
  await page.route('https://app.test/company/activity-view/people', route => route.fulfill({json: {schema: 1, at: now, presence: true,
    rules: {}, update_seconds: 300, people: [{subject: 'm1', name: 'Wendy Worker', state: 'active', last_seen: now - 30}]}}));
}
function consoleChat(now: number) {
  return (action: string): ChatAnswer => {
    if (action === 'history_page') return {json: {turns: stateTurns().map(turn => ({...turn, started_at: now - 120, finished_at: now - 60})), next_before: null}};
    if (action === 'activity_state') return {json: consoleFeed(now)};
    return undefined;
  };
}
function consoleData(theme = 'dark', timezone = 'Europe/London') {
  const data = bootstrap();
  Object.assign(data.member, {timezone});
  data.member.appearance.theme = theme;
  Object.assign(data.shell, {activity: true, company_tabs: ['overview', 'people', 'groups']});
  return data;
}
const linear = (value: number) => (value /= 255) <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;

test('ADR 0178 test 27: a member sees their chosen scheme on every page, and the three state colours stay distinguishable', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const now = Math.floor(Date.now() / 1000);
  const data = consoleData();
  const saved: unknown[] = [];
  await start(page, {data, hash: '#conversation=' + conversation, chat: consoleChat(now)});
  await routeConsoleReads(page, now);
  await page.route('https://app.test/account/appearance', route => { saved.push(route.request().postDataJSON());
    Object.assign(data.member.appearance, saved.at(-1)); return route.fulfill({json: saved.at(-1)}); });

  const pages: [string, string, () => Promise<void>][] = [
    ['chat', '#chat-history', async () => { await expect(page.locator('.chat-turn-status[data-state="failed"]')).toBeVisible(); }],
    ['Activity', '#activity', async () => { await page.locator('#activity-button').click(); await expect(page.locator('#activity .activity-bot')).toHaveCount(3); }],
    ['People', '#settings', async () => { await page.locator('#people-button').click(); await expect(page.locator('#settings .page-centered-tabs .tab.active')).toHaveText('People'); }],
    ['Admin', '#settings', async () => { await page.locator('#settings-button').click(); await expect(page.locator('#settings .page-centered-tabs .tab.active')).toHaveText('Overview'); }],
    ['Account', '#account', async () => { await page.locator('#settings .close').click(); await openAccount(page); await expect(page.locator('#account')).toBeVisible(); }],
  ];
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const foreign = Object.entries(SCHEME_SURFACES).filter(([name]) => name !== theme).flatMap(([, colours]) => colours.map(cssRgb));
    if (await page.locator('#account .close').isVisible()) await page.locator('#account .close').click();
    if (await page.locator('#activity .close').isVisible()) await page.locator('#activity .close').click();
    for (const [name, selector, open] of pages) {
      await open();
      const seen = await page.evaluate(([selector, foreign]) => {
        const root = document.documentElement, style = getComputedStyle(root);
        const leaks = ['#console-top', '#navigation-rail', selector as string].flatMap(scope =>
          [...document.querySelectorAll(`${scope}, ${scope} *`)].filter(element => {
            // Color-scheme preview swatches intentionally render other themes' colours inside Account Appearance.
            if (scope === '#account' && element.closest('.appearance-preview')) return false;
            const box = element.getBoundingClientRect(), css = getComputedStyle(element);
            return box.width > 0 && box.height > 0 && css.visibility !== 'hidden' && (foreign as string[]).includes(css.backgroundColor);
          }).map(element => `${scope} ${element.tagName.toLowerCase()}.${element.className} ${getComputedStyle(element).backgroundColor}`));
        return {theme: root.dataset.theme, background: style.backgroundColor, text: getComputedStyle(document.querySelector(selector as string)!).color,
          token: style.getPropertyValue('--text').trim(), leaks};
      }, [selector, foreign] as const);
      expect(seen.theme, `${theme} ${name}`).toBe(theme);
      expect(seen.background, `${theme} ${name}`).toBe(cssRgb(SCHEME_BACKGROUND[theme]));
      expect(seen.text, `${theme} ${name}`).toBe(cssRgb(seen.token));
      expect(seen.leaks, `${theme} ${name}`).toEqual([]);
    }
    await page.locator('#account .close').click();
    await page.locator('#activity-button').click();
    await expect(page.locator('#activity .activity-mark.bot-lost')).toHaveCount(1);
    const marks = await page.evaluate(() => {
      const css = (selector: string, property: string) => getComputedStyle(document.querySelector(selector)!).getPropertyValue(property);
      const root = getComputedStyle(document.documentElement), resolve = (token: string) => {
        const probe = document.createElement('i'); probe.style.color = root.getPropertyValue(token).trim(); document.body.append(probe);
        const color = getComputedStyle(probe).color; probe.remove(); return color; };
      return {run: css('#activity .activity-mark.bot-running', 'background-color'), fail: css('#activity .activity-mark.bot-failed', 'background-color'),
        stale: css('#activity .activity-mark.bot-lost', 'border-bottom-color'),
        tokens: {run: resolve('--run'), fail: resolve('--fail'), stale: resolve('--stale'), ok: resolve('--ok'), bg: resolve('--bg'), panel: resolve('--panel')}};
    });
    expect([marks.run, marks.fail, marks.stale], theme).toEqual([marks.tokens.run, marks.tokens.fail, marks.tokens.stale]);
    const states = {run: parseRgb(marks.run), fail: parseRgb(marks.fail), stale: parseRgb(marks.stale), ok: parseRgb(marks.tokens.ok)};
    const names = Object.keys(states) as (keyof typeof states)[];
    for (const [index, a] of names.entries()) for (const b of names.slice(index + 1))
      expect(deltaE(states[a], states[b]), `${theme} ${a} and ${b}`).toBeGreaterThan(25);
    for (const state of ['run', 'fail', 'stale'] as const) for (const surface of ['bg', 'panel'] as const)
      expect(contrastRatio(states[state], parseRgb(marks.tokens[surface])), `${theme} ${state} on ${surface}`).toBeGreaterThanOrEqual(4.5);
  }
  // Exercise saving a scheme through Preferences once (Daylight) after checking leak-free Account list.
  await openAccount(page);
  await page.locator('#account').getByText('Appearance', {exact: true}).first().click();
  await expect(page.locator('#account fieldset', {has: page.locator('legend', {hasText: 'Colors'})}).getByRole('button'))
    .toHaveText(SCHEMES.map(([, name]) => name));
  await page.locator('#account').getByRole('button', {name: 'Daylight', exact: true}).click();
  await expect(page.locator('#account')).toContainText('Appearance saved.');
  expect(saved).toEqual([expect.objectContaining({theme: 'daylight'})]);
  // Verify the saved scheme actually persists on the root element and page background across pages.
  for (const [name, selector, open] of [
    ['Account', '#account', async () => { await expect(page.locator('#account')).toBeVisible(); }],
    ['Activity', '#activity', async () => { await page.locator('#account .close').click(); await page.locator('#activity-button').click(); await expect(page.locator('#activity')).toBeVisible(); }],
  ] as [string, string, () => Promise<void>][]) {
    await open();
    const afterSave = await page.evaluate(sel => ({
      theme: document.documentElement.dataset.theme,
      background: getComputedStyle(document.documentElement).backgroundColor,
      text: getComputedStyle(document.querySelector(sel)!).color,
      token: getComputedStyle(document.documentElement).getPropertyValue('--text').trim(),
    }), selector);
    expect(afterSave.theme, `saved daylight ${name}`).toBe('daylight');
    expect(afterSave.background, `saved daylight ${name}`).toBe(cssRgb(SCHEME_BACKGROUND.daylight));
    expect(afterSave.text, `saved daylight ${name}`).toBe(cssRgb(afterSave.token));
  }
});

// An internal issue (ADR 0178 bot accents, 2026-10-20). Four sample bots in the uuid4 form the bot store issues.
const ACCENT_BOTS = [
  {id: '6b0f2c1e-8d4a-4f6e-9c3b-2a7d5e1f0a93', name: 'Assistant', default: true},
  {id: 'c47e9a12-5b3d-4c8f-a1e6-0d2f7b9c4e58', name: 'Chief of Staff', icon: 'briefcase'},
  {id: '1f8d3b6a-9e2c-4a7d-b5f0-6c4e8a2d1b37', name: 'Research Analyst', icon: 'chart'},
  {id: 'e2a5c8f1-3d6b-4e9a-8c2f-5b1d7a4e9c06', name: 'Finance Watch', icon: 'bank'},
];
const accentChat = (shown = ACCENT_BOTS[1], list: unknown[] = ACCENT_BOTS) => (action: string): ChatAnswer => {
  if (action === 'bots') return {json: list};
  if (action === 'conversation_bot') return {json: {bot: shown.id, bot_version: shown.id, name: shown.name}};
  return undefined;
};
async function railAccents(page: Page) {
  await expect(page.locator('#bot-list [data-bot]')).toHaveCount(ACCENT_BOTS.length);
  return page.evaluate(ids => ids.map(id => {
    const avatar = document.querySelector(`#bot-list [data-bot="${id}"] .avatar`)!;
    return {accent: avatar.getAttribute('data-accent'), background: getComputedStyle(avatar).backgroundColor, color: getComputedStyle(avatar).color};
  }), ACCENT_BOTS.map(bot => bot.id));
}

test('#224: a bot keeps its accent across a reload, in the rail and the conversation header, and the four sample bots differ', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await start(page, {hash: '#conversation=' + conversation, chat: accentChat()});
  const first = await railAccents(page);
  const expected = assignAccents(ACCENT_BOTS.map(bot => bot.id));
  expect(first.map(item => item.accent)).toEqual(ACCENT_BOTS.map(bot => expected.get(bot.id)));
  expect(new Set(first.map(item => item.accent)).size).toBe(4);
  expect(new Set(first.map(item => item.background)).size).toBe(4);
  const header = page.locator('#chat-bot-avatar');
  await expect(header).toHaveAttribute('data-accent', first[1].accent!);
  expect(await header.evaluate(element => [getComputedStyle(element).backgroundColor, getComputedStyle(element).color]))
    .toEqual([first[1].background, first[1].color]);
  await expect(page.locator(`#bot-list .bot-rail-row:has([data-bot="${ACCENT_BOTS[1].id}"])`)).toHaveAttribute('data-accent', first[1].accent!);
  // A new page load, as on a reload or another device, gives the same accents.
  const again = await page.context().newPage();
  await again.setViewportSize({width: 1440, height: 900});
  await start(again, {hash: '#conversation=' + conversation, chat: accentChat()});
  expect(await railAccents(again)).toEqual(first);
  await expect(again.locator('#chat-bot-avatar')).toHaveAttribute('data-accent', first[1].accent!);
});

test('#224: the selected bot is marked without colour, and hover, keyboard focus and disabled stay distinct', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const list = [...ACCENT_BOTS.slice(0, 3), {...ACCENT_BOTS[3], suspended: true}];
  await start(page, {hash: '#conversation=' + conversation, chat: accentChat(ACCENT_BOTS[1], list)});
  await expect(page.locator('#bot-list [data-bot]')).toHaveCount(4);
  const row = (id: string) => page.locator(`#bot-list .bot-rail-row:has([data-bot="${id}"])`);
  const look = (id: string) => row(id).evaluate(element => {
    const button = element.querySelector('.bot-item')!;
    return {shadow: getComputedStyle(element).boxShadow, background: getComputedStyle(element).backgroundColor,
      weight: getComputedStyle(button).fontWeight, pressed: button.getAttribute('aria-pressed')};
  });
  await expect(row(ACCENT_BOTS[1].id)).toHaveAttribute('data-current', 'true');
  const selected = await look(ACCENT_BOTS[1].id), other = await look(ACCENT_BOTS[2].id);
  // A gliding 3 px bar (a shape), the heavier name and aria-pressed mark the selection; colour is never the only sign.
  const bar = page.locator('#navigation-rail .bot-rail-indicator');
  await expect(bar).toHaveCSS('width', '3px');
  await expect(bar).toHaveCSS('opacity', '1');
  expect(Number(selected.weight)).toBeGreaterThan(Number(other.weight));
  expect([selected.pressed, other.pressed]).toEqual(['true', 'false']);
  await row(ACCENT_BOTS[2].id).hover();
  const hovered = await look(ACCENT_BOTS[2].id);
  expect(hovered.background).not.toBe(other.background);
  expect(hovered.background).not.toBe(selected.background);
  await page.locator(`#bot-list [data-bot="${ACCENT_BOTS[0].id}"]`).focus();
  await page.keyboard.press('Shift+Tab');
  await page.keyboard.press('Tab');
  const focus = await page.locator(`#bot-list [data-bot="${ACCENT_BOTS[0].id}"]`).evaluate(element =>
    ({focused: element.matches(':focus-visible'), outline: getComputedStyle(element).outlineStyle, width: getComputedStyle(element).outlineWidth}));
  expect(focus).toEqual({focused: true, outline: 'solid', width: '2px'});
  // A suspended bot keeps its accent and the disabled state of its button.
  const suspended = page.locator(`#bot-list [data-bot="${ACCENT_BOTS[3].id}"]`);
  await expect(suspended).toBeDisabled();
  await expect(suspended.locator('.avatar')).toHaveAttribute('data-accent', assignAccents(list.map(bot => bot.id)).get(ACCENT_BOTS[3].id)!);
});

test('#224: the wide rail and the phone rail keep the accents and the selection bar', async ({page}) => {
  const data = bootstrap();
  await page.setViewportSize({width: 1280, height: 720});
  await start(page, {data, hash: '#conversation=' + conversation, chat: accentChat()});
  const expected = assignAccents(ACCENT_BOTS.map(bot => bot.id));
  const selected = page.locator(`#bot-list .bot-rail-row:has([data-bot="${ACCENT_BOTS[1].id}"])`);
  await expect(selected.locator('.avatar')).toHaveAttribute('data-accent', expected.get(ACCENT_BOTS[1].id)!);
  await expect(selected).toHaveAttribute('data-current', 'true');
  await expect(page.locator('#navigation-rail .bot-rail-indicator')).toHaveCSS('width', '3px');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.setViewportSize({width: 390, height: 844});
  await page.locator('#open-navigation').click();
  const phone = page.locator(`#mobile-navigation .bot-rail-row:has([data-bot="${ACCENT_BOTS[1].id}"])`);
  await expect(phone.locator('.avatar')).toHaveAttribute('data-accent', expected.get(ACCENT_BOTS[1].id)!);
  await expect(phone.locator('.bot-item')).toHaveAttribute('aria-pressed', 'true');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('#224: the admin assistant keeps its own neutral icon, not a bot accent', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await page.setViewportSize({width: 1440, height: 900});
  await start(page, {data, hash: '#conversation=' + conversation, chat: accentChat()});
  const accents = await railAccents(page);
  const entry = page.locator('#admin-assistant-entry .avatar');
  await expect(entry).not.toHaveAttribute('data-accent', /.*/);
  const own = await entry.evaluate(element => [getComputedStyle(element).backgroundColor, getComputedStyle(element).color]);
  for (const item of accents) { expect(own[0]).not.toBe(item.background); expect(own[1]).not.toBe(item.color); }
  await page.locator('#admin-assistant-entry').click();
  const header = page.locator('#chat-bot-avatar');
  await expect(header).toHaveClass(/assistant-head-avatar/);
  const head = await header.evaluate(element => getComputedStyle(element).backgroundColor);
  for (const item of accents) expect(head).not.toBe(item.background);
});

test('#224: a room shows each bot with the accent it has in the rail', async ({page}) => {
  const {data, thread} = roomsFixture();
  const value: any = thread([]);
  const colleague = '7a3c9e1b-2d4f-4b6a-8e0c-5f1d3b7a9c24';
  value.room.bots.push({id: 'rb2', owner: 's-bob', bot: colleague, owner_name: 'Bob Builder', name: 'Research'});
  data.snapshots.rooms.rooms[0].bots.push({id: 'rb2', owner_name: 'Bob Builder', invited_by: 'Alice Admin', state: 'accepted', bot: colleague, mine: false, profile: [], profile_version: 1});
  value.posts = [
    {id: 'q1', sequence: 0, author_kind: 'member', author: 's-bob', author_name: 'Bob Builder', text: 'Compare the caps.', created: 1_800_000_000},
    {id: 'a1', sequence: 1, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', text: 'Birch caps at one times fees.', created: 1_800_000_090, reply_to: 'q1', turn: 't1'},
    {id: 'a2', sequence: 2, author_kind: 'bot', author: 'rb2', author_name: 'Research', text: 'Elm has no cap.', created: 1_800_000_095, reply_to: 'q1', turn: 't2'}];
  const list = [{id: bot, name: 'Assistant', default: true}, ...ACCENT_BOTS.slice(1)];
  await start(page, {data, chat: action => action === 'bots' ? {json: list} : undefined});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(value)}\n\n`}));
  await showBots(page);
  const mine = await page.locator(`#bot-list [data-bot="${bot}"] .avatar`).getAttribute('data-accent');
  expect(mine).toBe(assignAccents(list.map(item => item.id)).get(bot));
  await openRoom(page);
  await page.locator('#show-panel').click();
  await expect(page.locator('.room-bot-card').first().locator('.avatar')).toHaveAttribute('data-accent', mine!);
  await expect(page.locator('.room-card.posted', {hasText: 'Birch caps'})).toHaveAttribute('data-accent', mine!);
  // A colleague's bot is not in the member's list, so it shows its home accent.
  await expect(page.locator('.room-card.posted', {hasText: 'Elm has no cap'})).toHaveAttribute('data-accent', ACCENTS[homeAccent(colleague)]);
});

test('#224: in every scheme each bot accent meets contrast and stays clear of the state and alert colours', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await start(page, {data: consoleData(SCHEMES[0][0]), hash: '#conversation=' + conversation, chat: accentChat()});
  await expect(page.locator('#bot-list .bot-rail-row[data-current="true"]')).toHaveCount(1);
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const seen = await page.evaluate(names => {
      const root = getComputedStyle(document.documentElement), resolve = (value: string) => {
        const probe = document.createElement('i'); probe.style.color = value; document.body.append(probe);
        const color = getComputedStyle(probe).color; probe.remove(); return color; };
      const token = (name: string) => resolve(root.getPropertyValue(name).trim());
      const row = document.querySelector('#bot-list .bot-rail-row[data-current="true"]')!;
      return {accents: Object.fromEntries(names.map(name => [name, {fg: token(`--bot-${name}-fg`), bg: token(`--bot-${name}-bg`)}])),
        states: Object.fromEntries(['--run', '--fail', '--stale', '--danger', '--alert-warning', '--alert-critical'].map(name => [name, token(name)])),
        info: token('--alert-info'), panel: token('--panel'), hover: token('--surface-hover'), text: token('--text'),
        selected: getComputedStyle(row).backgroundColor,
        painted: [...document.querySelectorAll('#bot-list .avatar[data-accent]')].map(element => ({accent: element.getAttribute('data-accent')!,
          fg: getComputedStyle(element).color, bg: getComputedStyle(element).backgroundColor}))};
    }, [...ACCENTS]);
    for (const item of seen.painted) expect([item.fg, item.bg], `${theme} ${item.accent}`).toEqual([seen.accents[item.accent].fg, seen.accents[item.accent].bg]);
    const rows = Object.entries(seen.accents).map(([name, {fg, bg}]) => [name, parseRgb(fg), parseRgb(bg)] as const);
    for (const [name, fg, bg] of rows) {
      expect(contrastRatio(fg, bg), `${theme} ${name} on its tint`).toBeGreaterThanOrEqual(4.5);
      for (const surface of [seen.panel, seen.hover, seen.selected])
        expect(contrastRatio(fg, channels(surface)), `${theme} ${name} on ${surface}`).toBeGreaterThanOrEqual(3);
      for (const [state, colour] of Object.entries(seen.states))
        expect(deltaE(fg, parseRgb(colour)), `${theme} ${name} and ${state}`).toBeGreaterThan(25);
      expect(deltaE(fg, parseRgb(seen.info)), `${theme} ${name} and --alert-info`).toBeGreaterThan(15);
    }
    for (const [index, [a, fa]] of rows.entries()) for (const [b, fb] of rows.slice(index + 1))
      expect(deltaE(fa, fb), `${theme} ${a} and ${b}`).toBeGreaterThan(20);
    expect(contrastRatio(parseRgb(seen.text), channels(seen.selected)), `${theme} text on the selected row`).toBeGreaterThanOrEqual(4.5);
  }
});

// ADR 0178 test 28. The browser's own zone (Tokyo) differs from the zone the member reported (New York), so a time
// shown in the browser's zone fails; the clock is fixed so that every printed time is known.
test.describe('ADR 0178 test 28', () => {
  test.use({timezoneId: 'Asia/Tokyo'});
  test('ADR 0178 test 28: chat times use the member\'s reported zone, and the UTC switch on Activity and Usage changes only the display', async ({page}) => {
    await page.setViewportSize({width: 1440, height: 900});
    await page.clock.install({time: new Date('2026-10-14T12:00:00Z')});
    await page.clock.pauseAt(new Date('2026-10-14T12:00:01Z'));
    await page.clock.setFixedTime(new Date('2026-10-14T12:00:00Z'));
    const now = Date.parse('2026-10-14T12:00:00Z') / 1000;
    const pending = new Set<{url(): string}>();
    const streams = new Set(['/chat/api/activity_stream', '/chat/api/stream_page', '/chat/api/window_stream']);
    page.on('request', request => {if (!streams.has(new URL(request.url()).pathname)) pending.add(request);});
    page.on('requestfinished', request => pending.delete(request));
    page.on('requestfailed', request => pending.delete(request));
    await page.route('https://app.test/account/apps/api/', route => route.fulfill({json: {allowed: false, active: [], stopped: []}}));
    await page.route('https://app.test/account/model/api/**', route => route.fulfill({json: {bot, current: '', default: '', choice: '', choice_dropped: false, choices: []}}));
    await start(page, {data: consoleData('graphite', 'America/New_York'), hash: '#conversation=' + conversation, chat: consoleChat(now)});
    await routeConsoleReads(page, now);
    // Each turn started at 11:58 UTC and finished at 11:59 UTC: 07:58 and 07:59 in New York, not 20:58 in Tokyo.
    const turn = page.locator('.chat-turn').first();
    await expect(turn.locator('.log-row.you .log-who .said-time')).toHaveCount(0);
    await expect(turn.locator('.chat-turn-meta')).toHaveText('07:58 – 07:59 · 1 min 0 s');
    await expect(turn.getByRole('article', {name: /, 07:59$/})).toBeVisible();
    await expect(turn.getByRole('article', {name: 'You, 07:58'})).toBeVisible();

    const sent: string[] = [];
    page.on('request', request => { if (new URL(request.url()).pathname !== '/') sent.push(`${request.method()} ${new URL(request.url()).pathname} ${request.postData() ?? ''}`); });
    async function settleRequests() {
      let count = sent.length, changedAt = Date.now();
      await expect.poll(() => {
        if (sent.length !== count || pending.size) {count = sent.length; changedAt = Date.now();}
        return pending.size === 0 && Date.now() - changedAt >= 150;
      }, {intervals: [25, 50], timeout: 5000}).toBe(true);
    }
    // The same text with each time of day replaced, so that only the times may differ.
    const timeless = (text: string) => text.replace(/\b\d\d:\d\d(:\d\d)?Z?/g, '<time>');
    async function displayOnly(view: ReturnType<Page['locator']>, rows: ReturnType<Page['locator']>, local: string, utc: string) {
      const switchBox = view.getByRole('checkbox', {name: 'UTC'});
      await expect(view).toContainText(local);
      // Flush the drawer wake before measuring the display switch; timers stay paused during the switch.
      await page.clock.runFor(60);
      await settleRequests();
      const before = await rows.allInnerTexts(), page1 = await view.innerText();
      const mark = sent.length;
      await switchBox.check();
      await expect(view).toContainText(utc);
      await expect(view).not.toContainText(local);
      const after = await rows.allInnerTexts();
      expect(after.map(timeless)).toEqual(before.map(timeless));
      expect(timeless(await view.innerText())).toBe(timeless(page1));
      expect(after.join(' ')).toMatch(/\d\d:\d\dZ/);
      await page.clock.runFor(60);
      await settleRequests();
      await switchBox.uncheck();
      await expect(view).toContainText(local);
      expect(await rows.allInnerTexts()).toEqual(before);
      await page.clock.runFor(60);
      await settleRequests();
      // The switch sends no request; unrelated answer-usage batching has its own contract.
      expect(sent.slice(mark).filter(request => !request.startsWith('POST /chat/api/run_usage '))).toEqual([]);
    }

    await page.locator('#activity-button').click();
    const activity = page.locator('#activity');
    await activity.getByRole('button', {name: 'Table', exact: true}).click();
    await expect(activity.locator('.activity-table tbody tr')).toHaveCount(3);
    // The last update was at 12:00:00 UTC: 08:00:00 in New York.
    await displayOnly(activity, activity.locator('.activity-table tbody tr'), 'Updated 08:00:00', 'Updated 12:00:00Z');
    // docs/editions.md: an extension's tabs are not in this list.
  });
});

test('ADR 0178 #160: security administrators set activity presence; every member sees what viewers see', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 900});
  const notice = {presence: true, retention_days: 7, shared: ['Whether you are active', 'Each of your agents'], not_shared: ['Your messages', 'Files']};
  const data = bootstrap();
  Object.assign(data.shell, {company_tabs: ['overview', 'activity'], activity_notice: notice});
  (data.snapshots as any).activity = {notice, retention_choices: [1, 7, 30], viewers: [{name: 'Vera Viewer', email: 'vera@example.com'}]};
  await start(page, {data, hash: '#drawer=settings&tab=activity'});
  let posted: unknown = null;
  await page.route('https://app.test/company/activity-settings', async route => {
    posted = route.request().postDataJSON();
    await route.fulfill({json: {notice: {...notice, presence: false, shared: ['Each of your agents']}, retention_choices: [1, 7, 30],
      viewers: [{name: 'Vera Viewer', email: 'vera@example.com'}]}});
  });
  const tab = page.locator('#settings-activity-tab');
  await expect(tab).toBeVisible();
  await expect(tab.locator('.activity-viewers')).toContainText('Vera Viewer');
  // Two-column rows, bot activity always on (no switch), a viewers table, and the notice beside them as a live preview.
  await expect(tab.getByRole('checkbox')).toHaveCount(1);
  await expect(tab.locator('.activity-settings-row').first()).toContainText('Agent activity');
  await expect(tab.locator('.activity-settings-row').first()).toContainText('Always on');
  const row = (await tab.locator('.activity-settings-row').nth(1).boundingBox())!, control = (await tab.locator('.activity-settings-switch').boundingBox())!;
  expect(control.x).toBeGreaterThan(row.x + row.width / 2);
  await expect(tab.locator('.activity-viewers tbody tr')).toHaveText([/Vera Viewer\s*vera@example.com/]);
  await expect(tab.getByRole('link', {name: 'Grant or remove on People ›'})).toHaveAttribute('href', '#drawer=settings&tab=people');
  const preview = tab.getByRole('complementary', {name: 'What members are told'});
  const main = (await tab.locator('.activity-settings-main').boundingBox())!;
  expect((await preview.boundingBox())!.x).toBeGreaterThan(main.x + main.width - 1);
  await expect(preview.locator('.activity-shared li')).toHaveText(notice.shared);
  // The box follows the saved setting, so it changes once the server has recorded it.
  await tab.getByRole('checkbox').click();
  await expect(tab.getByRole('status')).toContainText('Saved');
  await expect(tab.getByRole('checkbox')).not.toBeChecked();
  expect(posted).toEqual({presence: false});
  await expect(tab).toContainText('Presence is off for this company');
  await expect(preview.locator('.activity-shared li')).toHaveText(['Each of your agents']);
  await expect(tab.locator('.activity-settings-switch')).toContainText('Off');
  await page.locator('#settings .page-close').click();
  await openAccount(page);
  await page.locator('#account-row-privacy').click();
  const own = page.locator('#account-activity-notice');
  await expect(own).toContainText('Activity visibility');
  await expect(own.locator('.activity-shared li')).toHaveText(notice.shared);
  await expect(own.locator('.activity-not-shared li')).toHaveText(notice.not_shared);
  await expect(own).not.toContainText('Vera');
});

// ADR 0195: Stop run shows only with can_stop and only on a running bot; it asks first, sends no run id, and says what happened.
test('ADR 0195: an administrator stops a running bot turn from Activity after a confirmation', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 900});
  const now = Date.now() / 1000;
  const feed: any = {schema: 1, at: now, window_seconds: 3600, step_seconds: 60, lost_after_seconds: 300, can_stop: true,
    rules: {running: 'A run has signalled within the last 5 minutes.', idle: 'None of the above.'},
    bots: [
      {owner: 'm-worker', bot: 'b1', name: 'Research', model: null, state: 'running', since: now - 120, last_signal: now - 2,
        tool: 'browser_navigate', next_run: null, runs: [{start: now - 120, end: null, outcome: null}]},
      {owner: 'm-worker', bot: 'b2', name: 'Weekly check', model: null, state: 'idle', since: now - 900, last_signal: null,
        tool: null, next_run: null, runs: [{start: now - 1000, end: now - 900, outcome: 'completed'}]}]};
  const stops: any[] = [];
  const data = bootstrap();
  Object.assign(data.shell, {activity: true, settings: false});
  await start(page, {data, chat: (action, body) => {
    if (action === 'activity_stop') { stops.push(body); return {json: {state: 'stopped'}}; }
    return undefined;
  }});
  await page.route('https://app.test/chat/api/activity_stream', route =>
    route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify(feed) + '\n\n'}));
  await page.route('https://app.test/company/activity-view/people', route => route.fulfill({json: {schema: 1, at: now, presence: true,
    rules: {}, update_seconds: 300, people: [{subject: 'm-worker', name: 'Wendy Worker', state: 'active', last_seen: now - 30}]}}));
  await page.locator('[data-rail-group="company"]').getByRole('button', {name: 'Activity', exact: true}).click();
  const worker = page.locator('#activity').getByRole('region', {name: 'Wendy Worker'});
  await worker.locator('.activity-bot-row', {hasText: 'Weekly check'}).click();
  await expect(worker.getByRole('button', {name: 'Stop run'})).toHaveCount(0);
  await worker.locator('.activity-bot-row', {hasText: 'Research'}).click();
  await worker.getByRole('button', {name: 'Stop run'}).click();
  await expect(worker).toContainText('Wendy Worker will see that a company administrator stopped it.');
  expect(stops).toEqual([]);
  await worker.getByRole('button', {name: 'Stop run'}).click();
  await expect(worker.locator('.activity-stop-result')).toHaveText('Stopped. The member sees that an administrator stopped it.');
  expect(stops).toEqual([{owner: 'm-worker', bot: 'b1', since: feed.bots[0].since}]);
});

// ADR 0195: a stopping reply says that the stop was sent, and where the end shows.
test('ADR 0195: a stopping reply tells the administrator where to see how the run ended', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 900});
  const now = Date.now() / 1000;
  const feed: any = {schema: 1, at: now, window_seconds: 3600, step_seconds: 60, lost_after_seconds: 300, can_stop: true, rules: {},
    bots: [{owner: 'm-worker', bot: 'b1', name: 'Research', model: null, state: 'running', since: now - 120, last_signal: now - 2,
      tool: null, next_run: null, runs: [{start: now - 120, end: null, outcome: null}]}]};
  const data = bootstrap();
  Object.assign(data.shell, {activity: true, settings: false});
  await start(page, {data, chat: (action) => action === 'activity_stop' ? {json: {state: 'stopping'}} : undefined});
  await page.route('https://app.test/chat/api/activity_stream', route =>
    route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify(feed) + '\n\n'}));
  await page.route('https://app.test/company/activity-view/people', route => route.fulfill({json: {schema: 1, at: now, presence: true,
    rules: {}, update_seconds: 300, people: [{subject: 'm-worker', name: 'Wendy Worker', state: 'active', last_seen: now - 30}]}}));
  await page.locator('[data-rail-group="company"]').getByRole('button', {name: 'Activity', exact: true}).click();
  const worker = page.locator('#activity').getByRole('region', {name: 'Wendy Worker'});
  await worker.locator('.activity-bot-row', {hasText: 'Research'}).click();
  await worker.getByRole('button', {name: 'Stop run'}).click();
  await worker.getByRole('button', {name: 'Stop run'}).click();
  await expect(worker.locator('.activity-stop-result')).toHaveText(
    'Stop sent. The run ends soon, or it already ended for another reason. The activity list shows how it ended.');
});

// ADR 0195: an Activity viewer without the stop standing sees no Stop.
test('ADR 0195: the Activity page offers no Stop run without can_stop', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 900});
  const now = Date.now() / 1000;
  const feed: any = {schema: 1, at: now, window_seconds: 3600, step_seconds: 60, lost_after_seconds: 300, rules: {},
    bots: [{owner: 'm-worker', bot: 'b1', name: 'Research', model: null, state: 'running', since: now - 120, last_signal: now - 2,
      tool: null, next_run: null, runs: [{start: now - 120, end: null, outcome: null}]}]};
  const data = bootstrap();
  Object.assign(data.shell, {activity: true, settings: false});
  await start(page, {data});
  await page.route('https://app.test/chat/api/activity_stream', route =>
    route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify(feed) + '\n\n'}));
  await page.route('https://app.test/company/activity-view/people', route => route.fulfill({json: {schema: 1, at: now, presence: true,
    rules: {}, update_seconds: 300, people: [{subject: 'm-worker', name: 'Wendy Worker', state: 'active', last_seen: now - 30}]}}));
  await page.locator('[data-rail-group="company"]').getByRole('button', {name: 'Activity', exact: true}).click();
  const worker = page.locator('#activity').getByRole('region', {name: 'Wendy Worker'});
  await worker.locator('.activity-bot-row', {hasText: 'Research'}).click();
  await expect(worker).toContainText('Running since');
  await expect(worker.getByRole('button', {name: 'Stop run'})).toHaveCount(0);
});

// ADR 0195: the member sees a plain notice in the conversation, without a support code.
test('ADR 0195: a turn an administrator stopped says so in plain words', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {next_before: null, turns: [
    {message: '00000000-0000-4000-8000-0000000000a9', cursor: 1, run: '10000000-0000-4000-8000-0000000000a9', text: 'Long job', chunks: [],
      state: 'retired', outcome: 'canceled', actions: [], failure: {code: 'stopped-by-administrator', stage: 'admission',
        message: 'A company administrator stopped this reply. Anything the agent had already started may have completed; check its steps before sending it again.'}}]}} : undefined});
  const turn = page.locator('.chat-turn', {hasText: 'Long job'});
  await expect(turn.locator('.chat-turn-failure')).toHaveText(/^A company administrator stopped this reply\./);
  await expect(turn.locator('.chat-failure-code')).toHaveCount(0);
});

test('ADR 0178 #159: the Activity page shows people and bot lanes, needs attention, and polls only while open', async ({page}) => {
  await page.clock.install();
  await observeFixtureRequests(page, {observe: ['/chat/api/activity_stream']});
  await page.setViewportSize({width: 1280, height: 900});
  const now = Date.now() / 1000;
  const feed: any = {schema: 1, at: now, window_seconds: 3600, step_seconds: 60, lost_after_seconds: 300,
    rules: {running: 'A run has signalled within the last 5 minutes.', failed: 'The latest run failed.', idle: 'None of the above.'},
    bots: [
      {owner: 'm-worker', bot: 'b1', name: 'Research', model: 'claude-haiku-4-5', state: 'running', since: now - 120, last_signal: now - 2,
        tool: 'browser_navigate', next_run: null, input_tokens: 8850, output_tokens: 14, estimated_micro_usd: 0, unpriced: true,
        runs: [{start: now - 120, end: null, outcome: null}]},
      {owner: 'm-worker', bot: 'b2', name: 'Weekly check', model: null, state: 'failed', since: now - 600, last_signal: null,
        tool: null, next_run: null, acknowledged: false, input_tokens: 12000, output_tokens: 400, estimated_micro_usd: 2400,
        runs: [{start: now - 700, end: now - 600, outcome: 'failed', failure: 'The AI model took too long to answer.'}]}]};
  let reads = 0;
  let acked: unknown = null;
  const data = bootstrap();
  Object.assign(data.shell, {activity: true, settings: false});
  await start(page, {data, chat: action => {
    if (action === 'activity_ack') { acked = 'sent'; feed.bots[1] = {...feed.bots[1], acknowledged: true}; return {json: {acknowledged: true}}; }
    return undefined;
  }});
  await page.route('https://app.test/chat/api/activity_stream', route => { reads++;
    return route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify(feed) + '\n\n'}); });
  await page.route('https://app.test/company/activity-view/people', route => route.fulfill({json: {schema: 1, at: now, presence: true,
    rules: {active: 'Seen within the last 5 minutes.'}, update_seconds: 300,
    people: [{subject: 'm-worker', name: 'Wendy Worker', state: 'active', last_seen: now - 30}, {subject: 'm-away', name: 'Avery Away', state: 'offline', last_seen: null}]}}));
  await stepRequestClock(page, 500);
  expect(reads).toBe(0);
  await page.locator('[data-rail-group="company"]').getByRole('button', {name: 'Activity', exact: true}).click();
  const view = page.locator('#activity');
  await expect(view.locator('.breadcrumb')).toHaveCount(0);
  await expect(view.locator('.page-nav-title')).toHaveText('Activity');
  const worker = view.getByRole('region', {name: 'Wendy Worker'});
  await expect(worker).toContainText('Active');
  await expect(worker.locator('.activity-bot')).toHaveCount(2);
  await expect(worker).toContainText('browser_navigate');
  await expect(worker.locator('.activity-cells').first().locator('.cell.running')).toHaveCount(1);
  await expect(view.locator('.activity-attention')).toContainText('Weekly check');
  await expect(view.locator('.activity-attention')).toContainText('The AI model took too long to answer.');
  await expect(worker).toContainText('12.4k tokens · $0.0024');
  await expect(view.getByRole('region', {name: 'Avery Away'})).toContainText('No agent activity');
  // Compact lanes (one short line per person and per bot, the axis over the strips) and the design's motion.
  const away = view.getByRole('region', {name: 'Avery Away'});
  expect((await away.boundingBox())!.height).toBeLessThanOrEqual(30);
  for (const row of await worker.locator('.activity-bot-row').all()) expect((await row.boundingBox())!.height).toBeLessThanOrEqual(24);
  const alignDelta = await page.evaluate(() => {
    const strip = document.querySelector('#activity .activity-cells')!.getBoundingClientRect();
    const ticks = document.querySelector('#activity .activity-ticks')!.getBoundingClientRect();
    return Math.abs(strip.x - ticks.x);
  });
  expect(alignDelta).toBeLessThanOrEqual(1);
  await expect(view.locator('.activity-ticks span')).toHaveText(['−60 min', '−45', '−30', '−15', 'now']);
  await expect(view.locator('.activity-status .live-dot')).toHaveCSS('animation-name', 'v2-ring');
  await expect(worker.locator('.cell.running')).toHaveCSS('animation-name', 'v2-head');
  await expect(worker.locator('.activity-state.bot-failed')).toHaveCSS('animation-name', 'v2-alarm');
  await expect(view.locator('.activity-status')).toContainText(/ s ago/);
  await worker.getByRole('button', {name: /Research/}).click();
  await expect(worker.locator('.activity-detail')).toContainText('claude-haiku-4-5');
  await expect(worker.locator('.activity-detail')).toContainText('8864 tokens · no price');
  await view.locator('.activity-attention').getByRole('button', {name: 'Acknowledge'}).click();
  // On a wide screen the right column keeps the Needs attention panel and says that nothing needs it.
  await expect(view.locator('.activity-attention')).toHaveText(/Nothing needs attention\./);
  expect(acked).toBe('sent');
  await expect(worker.locator('.activity-state.bot-failed')).toContainText('Failed');
  await expect(worker.locator('.activity-state.bot-failed')).toHaveCSS('animation-name', 'none');
  await view.getByRole('button', {name: 'Table', exact: true}).click();
  await expect(view.locator('.activity-table')).toContainText('Weekly check');
  await expect(view.locator('.activity-table')).toContainText('$0.0024');
  expect(reads).toBeGreaterThan(0);
  await view.locator('.page-back').click();
  const closed = reads;
  await stepRequestClock(page, 4000);
  expect(reads).toBe(closed);
});

// Review: the company setting is how far back the view reaches; a longer range is read, not streamed.
test('the Activity page offers ranges up to the company reach and reads a longer one as history', async ({page}) => {
  const now = Date.now() / 1000;
  const feed = (window: number) => ({schema: 1, at: now, window_seconds: window, step_seconds: window / 60, lost_after_seconds: 300,
    rules: {}, reach_days: 7, bots: [{owner: 'm1', bot: 'b1', name: 'Research', model: null, state: 'idle', since: now - 3 * 86400,
      last_signal: null, tool: null, next_run: null, runs: window > 3600 ? [{start: now - 3 * 86400 - 60, end: now - 3 * 86400, outcome: 'completed'}] : []}]});
  const ranges: unknown[] = [];
  const data = bootstrap();
  Object.assign(data.shell, {activity: true, settings: false});
  await start(page, {data, chat: (action, body) => {
    if (action !== 'activity_state') return undefined;
    ranges.push(body.range);
    return {json: feed(body.range)};
  }});
  await page.route('https://app.test/chat/api/activity_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: 'data: ' + JSON.stringify(feed(3600)) + '\n\n'}));
  await page.route('https://app.test/company/activity-view/people', route => route.fulfill({json: {schema: 1, at: now, presence: false,
    rules: {}, update_seconds: 300, people: [{subject: 'm1', name: 'Wendy Worker'}]}}));
  await page.locator('#activity-button').click();
  const view = page.locator('#activity');
  const range = view.getByRole('combobox', {name: 'Range'});
  await expect(view.locator('.activity-reach')).toContainText('Your company shows agent runs from up to the last 7 days.');
  await expect(range.locator('option[value="2592000"]')).toHaveAttribute('disabled', '');
  await expect(range.locator('option[value="604800"]')).not.toHaveAttribute('disabled', '');
  await range.selectOption('604800');
  await expect.poll(() => ranges).toContain(604800);
  await expect(view.locator('.activity-reach')).toContainText('History: the last 7 days');
  await expect(view.locator('.activity-axis')).toContainText('−7 days');
  await view.getByRole('region', {name: 'Wendy Worker'}).getByRole('button', {name: /Research/}).click();
  await expect(view.locator('.activity-runs')).toContainText('completed');
});

test('Activity history discloses omitted records and does not extend an unknown old run to now', async ({page}) => {
  const now = Date.now() / 1000;
  const feed = (window: number) => ({schema: 1, at: now, window_seconds: window, step_seconds: window / 60,
    lost_after_seconds: 300, rules: {}, reach_days: 7, history_limit: 5000, history_truncated: window > 3600,
    bots: [{owner: 'm1', bot: 'b1', name: 'Research', model: null, state: 'idle', since: null,
      last_signal: null, tool: null, next_run: null,
      runs: window > 3600 ? [{start: now - 2 * 86400, end: null, outcome: null}] : []}]});
  const data = bootstrap();
  Object.assign(data.shell, {activity: true, settings: false});
  await start(page, {data, chat: (action, body) => action === 'activity_state' ? {json: feed(body.range)} : undefined});
  await page.route('https://app.test/chat/api/activity_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: 'data: ' + JSON.stringify(feed(3600)) + '\n\n'}));
  await page.route('https://app.test/company/activity-view/people', route => route.fulfill({json: {schema: 1, at: now,
    presence: false, rules: {}, update_seconds: 300, people: [{subject: 'm1', name: 'Wendy Worker'}]}}));
  await page.locator('#activity-button').click();
  const view = page.locator('#activity');
  const range = view.getByRole('combobox', {name: 'Range'});
  await range.selectOption('604800');
  await expect(view.locator('.activity-history-partial')).toContainText('newest 5,000 activity records');
  await expect(view.locator('.activity-history-partial')).toContainText('incomplete');
  const row = view.getByRole('region', {name: 'Wendy Worker'}).getByRole('button', {name: /Research/});
  await expect(row.locator('.cell.ran')).toHaveCount(1);
  await row.click();
  await expect(view.locator('.activity-runs')).toContainText('No end recorded');
  await expect(view.locator('.activity-why')).toContainText('historical run has no recorded end');
  await view.getByRole('button', {name: 'Open Wendy Worker ›'}).click();
  await expect(view.locator('.activity-person-runs')).toContainText('No end recorded');
  await expect(view.locator('.activity-person-runs')).not.toContainText('running');
  await range.selectOption('3600');
  await expect(view.locator('.activity-history-partial')).toHaveCount(0);
});

// Console v2 fidelity F: visible empty cells on an open lane, axis labels at the strip ends on every range,
// a ring for idle and a grey dot for offline, the colour key, the footer, and the lane filter on a wide screen.
test('the Activity lanes keep empty cells visible, put the axis at the strip ends, and filter on a wide screen', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 1000});
  const now = Date.now() / 1000;
  const feed = (window: number) => ({schema: 1, at: now, window_seconds: window, step_seconds: window / 60, lost_after_seconds: 300,
    rules: {}, reach_days: 7, bots: [
      {owner: 'm1', bot: 'b1', name: 'Research', model: null, state: 'running', since: now - 120, last_signal: now - 2, tool: 'browser_navigate',
        next_run: null, runs: [{start: now - 120, end: null, outcome: null}]},
      {owner: 'm1', bot: 'b2', name: 'Weekly check', model: null, state: 'failed', since: now - 600, last_signal: null, tool: null,
        next_run: null, acknowledged: false, runs: [{start: now - 700, end: now - 600, outcome: 'failed', failure: 'The AI model took too long to answer.'}]},
      {owner: 'm2', bot: 'b3', name: 'Notes', model: null, state: 'idle', since: now - 1800, last_signal: null, tool: null, next_run: null,
        runs: [{start: now - 2000, end: now - 1900, outcome: 'completed'}]}]});
  const data = bootstrap();
  Object.assign(data.shell, {activity: true, settings: false});
  await start(page, {data, chat: (action, body) => action === 'activity_state' ? {json: feed(body.range)} : undefined});
  await page.route('https://app.test/chat/api/activity_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: 'data: ' + JSON.stringify(feed(3600)) + '\n\n'}));
  await page.route('https://app.test/company/activity-view/people', route => route.fulfill({json: {schema: 1, at: now, presence: true,
    rules: {}, update_seconds: 300, people: [{subject: 'm1', name: 'Wendy Worker', state: 'active', last_seen: now - 30},
      {subject: 'm2', name: 'Ivan Idle', state: 'offline', last_seen: now - 9000}]}}));
  await page.locator('#activity-button').click();
  const view = page.locator('#activity');
  const idle = view.getByRole('region', {name: 'Ivan Idle'});
  const row = idle.getByRole('button', {name: /Notes/});
  await row.click();
  await row.hover();
  const colours = await row.evaluate(element => ({row: getComputedStyle(element).backgroundColor,
    cell: getComputedStyle(element.querySelector('.cell:not(.ran)')!).backgroundColor}));
  expect(colours.cell).not.toBe(colours.row);
  expect(colours.cell).not.toBe('rgba(0, 0, 0, 0)');
  await expect(idle.locator('.activity-mark.bot-idle')).toHaveCSS('border-radius', '50%');
  await expect(idle.locator('.activity-mark.person-offline')).toHaveCSS('border-radius', '50%');
  await expect(idle.locator('.activity-mark.person-offline')).toHaveCSS('border-top-width', '0px');
  await expect(view.locator('.activity-key')).toHaveText(/Running now.*Ran.*Failed.*Lost.*No run/);
  await expect(view.locator('.activity-footer')).toHaveText('You see this page because you have the Activity viewer role. Metadata only.');
  await expect(view).not.toContainText(/views are recorded/i);
  const range = view.getByRole('combobox', {name: 'Range'});
  for (const [value, first] of [['86400', '−24 h'], ['604800', '−7 days']]) {
    await range.selectOption(value);
    await expect(view.locator('.activity-ticks span').first()).toHaveText(first);
    const strip = (await view.locator('.activity-cells').first().boundingBox())!;
    const left = (await view.locator('.activity-ticks span').first().boundingBox())!;
    const right = (await view.locator('.activity-ticks span').last().boundingBox())!;
    expect(Math.abs(left.x - strip.x)).toBeLessThanOrEqual(1);
    expect(Math.abs(right.x + right.width - (strip.x + strip.width))).toBeLessThanOrEqual(1);
  }
  await expect(view.locator('.activity-ticks span')).toHaveText(['−7 days', 'now']);
  const show = view.getByRole('group', {name: 'Show'});
  await show.getByRole('button', {name: 'Needs attention 1'}).click();
  await expect(view.locator('.activity-bot')).toHaveCount(1);
  await expect(view.locator('.activity-bot')).toContainText('Weekly check');
  await show.getByRole('button', {name: 'Running now 1'}).click();
  await expect(view.locator('.activity-bot')).toHaveText([/Research/]);
  await view.getByRole('button', {name: 'Table', exact: true}).click();
  await expect(view.locator('.activity-table tbody tr')).toHaveCount(1);
  await show.getByRole('button', {name: 'Everyone'}).click();
  await expect(view.locator('.activity-table tbody tr')).toHaveCount(3);
});

// Console v2 fidelity F: the right column (Now, Needs attention, Where the data comes from), "Why this state"
// in an open lane, and the person page, all from the activity and people reads the page already has.
test('the wide Activity page has a right column, says why each state holds, and opens a person page', async ({page}) => {
  await page.setViewportSize({width: 1600, height: 1000});
  const now = Date.now() / 1000;
  const feed = (window: number) => ({schema: 1, at: now, window_seconds: window, step_seconds: window / 60, lost_after_seconds: 300,
    rules: {idle: 'None of the above.'}, reach_days: 7, bots: [
      {owner: 'm1', bot: 'b1', name: 'Research', model: null, state: 'running', since: now - 120, last_signal: now - 2, tool: 'browser_navigate',
        next_run: null, runs: [{start: now - 120, end: null, outcome: null}]},
      {owner: 'm1', bot: 'b2', name: 'Weekly check', model: null, state: 'failed', since: now - 600, last_signal: null, tool: null,
        next_run: null, acknowledged: false, runs: [{start: now - 700, end: now - 600, outcome: 'failed', failure: 'The AI model took too long to answer.'}]},
      {owner: 'm2', bot: 'b3', name: 'Notes', model: null, state: 'idle', since: now - 1800, last_signal: null, tool: null, next_run: null,
        runs: [{start: now - 2000, end: now - 1900, outcome: 'completed'}]},
      {owner: 'm2', bot: 'b4', name: 'Price watch', model: null, state: 'lost', since: now - 900, last_signal: now - 400, tool: null,
        next_run: null, runs: [{start: now - 900, end: null, outcome: null}]}]});
  const data = bootstrap();
  Object.assign(data.shell, {activity: true, settings: false});
  const acks: unknown[] = [];
  await start(page, {data, chat: (action, body) => action === 'activity_state' ? {json: feed(body.range)}
    : action === 'activity_ack' ? (acks.push(body), {json: {acknowledged: true}}) : undefined});
  await page.route('https://app.test/chat/api/activity_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: 'data: ' + JSON.stringify(feed(3600)) + '\n\n'}));
  await page.route('https://app.test/company/activity-view/people', route => route.fulfill({json: {schema: 1, at: now, presence: true,
    rules: {}, update_seconds: 300, people: [{subject: 'm1', name: 'Wendy Worker', state: 'active', last_seen: now - 30},
      {subject: 'm2', name: 'Ivan Idle', state: 'idle', last_seen: now - 600}]}}));
  await page.locator('#activity-button').click();
  const view = page.locator('#activity');
  const aside = view.getByRole('complementary', {name: 'Summary'});
  await expect.poll(async () => (await page.locator('#navigation-rail').boundingBox())!.width).toBeLessThanOrEqual(48);
  const {lanes, column} = await page.evaluate(() => {
    const main = document.querySelector('#activity .activity-main')!.getBoundingClientRect();
    const side = document.querySelector('#activity aside.activity-aside')!.getBoundingClientRect();
    return {lanes: {x: main.x, width: main.width}, column: {x: side.x, width: side.width}};
  });
  expect(column.x).toBeGreaterThan(lanes.x + lanes.width - 1);
  const counts = aside.getByRole('region', {name: 'Now'});
  for (const [label, value] of [['People active', '1'], ['People idle', '1'], ['Agents running', '1'], ['Failed', '1'], ['Lost', '1'], ['Idle', '1'], ['Scheduled', '0']])
    await expect(counts.locator('div').filter({has: page.locator('dt', {hasText: new RegExp('^' + label + '$')})}).locator('dd')).toHaveText(value);
  const attention = aside.locator('.activity-attention');
  await expect(attention.locator('.activity-card')).toHaveCount(2);
  await expect(attention.locator('.activity-card').first()).toContainText('FAIL');
  await expect(attention.locator('.activity-card').first()).toContainText('The AI model took too long to answer.');
  await expect(attention.locator('.activity-card').last()).toContainText('LOST');
  await expect(aside.getByRole('region', {name: 'Where the data comes from'})).toContainText('every 0.5 s while an agent runs');
  await expect(view.locator('details.activity-sources')).toHaveCount(0);
  // The open lane says why its state holds, in plain words, in place of the bare rule.
  const idle = view.getByRole('region', {name: 'Ivan Idle'});
  await idle.getByRole('button', {name: /Notes/}).click();
  await expect(idle.locator('.activity-why')).toContainText('Idle: no run in progress. Last run finished normally.');
  await expect(idle.locator('.activity-detail')).not.toContainText('None of the above');
  await idle.getByRole('button', {name: /Price watch/}).click();
  await expect(idle.locator('.activity-why')).toContainText('Lost: the run is still open, but there has been no signal for over 5 min.');
  await attention.getByRole('button', {name: 'Acknowledge'}).click();
  await expect.poll(() => acks.length).toBe(1);
  await expect(attention.locator('.activity-card')).toHaveCount(1);
  // The person page: presence, that person's lanes, and their runs, from the same reads.
  await idle.locator('.activity-why').getByRole('button', {name: 'Open Ivan Idle ›'}).click();
  const person = view.locator('.activity-person-page');
  await expect(person.getByRole('region', {name: 'Person'})).toContainText('Not kept for people');
  await expect(person.getByRole('region', {name: 'Person'})).toContainText('Idle');
  await expect(person.locator('.activity-bot')).toHaveText([/Notes/, /Price watch/]);
  await expect(person.locator('.activity-person-runs tbody tr')).toHaveCount(2);
  await expect(person.locator('.activity-person-runs')).toContainText('completed');
  await expect(view.getByRole('group', {name: 'Show'})).toHaveCount(0);
  await person.getByRole('button', {name: '‹ All people'}).click();
  await view.getByRole('region', {name: 'Wendy Worker'}).getByRole('button', {name: 'Wendy Worker'}).click();
  await expect(view.locator('.activity-person-page .activity-bot')).toHaveText([/Research/, /Weekly check/]);
});

test('ADR 0178 #159: a member without the Activity viewer role has no Activity entry', async ({page}) => {
  await start(page, {});
  await expect(page.locator('#activity-button')).toHaveCount(0);
  await expect(page.locator('#activity')).toHaveCount(0);
});

test('ADR 0178 test 8: when updates stop, the Activity page shows STALE with the time of its last data', async ({page}) => {
  await page.clock.install({time: new Date('2026-10-18T10:00:00Z')});
  const now = Date.parse('2026-10-18T10:00:00Z') / 1000;
  const data = bootstrap();
  Object.assign(data.shell, {activity: true, settings: false});
  await start(page, {data});
  let open = true;
  await page.route('https://app.test/chat/api/activity_stream', route => open
    ? route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify({schema: 1, at: now, window_seconds: 3600,
        step_seconds: 60, lost_after_seconds: 300, rules: {}, bots: []}) + '\n\n'})
    : route.abort());
  await page.route('https://app.test/company/activity-view/people', route => route.fulfill({json: {schema: 1, at: now, presence: false,
    rules: {}, update_seconds: 300, people: [{subject: 'm1', name: 'Wendy Worker'}]}}));
  await page.locator('#activity-button').click();
  const status = page.locator('#activity .activity-status');
  await expect(status).toContainText('Updated 11:00:00');
  await expect(page.locator('#activity .activity-banner')).toHaveCount(0);
  open = false;
  // The page says STALE within its printed delay (15 s) and names the time of its last data.
  await page.clock.runFor(16000);
  await expect(status).toContainText('STALE');
  await expect(page.locator('#activity .activity-banner')).toContainText('Updates stopped');
  await expect(page.locator('#activity .activity-banner')).toContainText('11:00:0');
});

// Owner 2026-11-18: the chat reads as messages: the member's message on the right, the answer on the left,
// a centred date and time between turns, and no cursor in an answer that is still coming.
test('the chat shows messages as bubbles with a time between turns, and an answer still coming has no cursor', async ({page}) => {
  const turns: unknown[] = stateTurns();
  const at = 1_800_000_000;
  turns.forEach((turn, index) => { turns[index] = {...turn as object, started_at: at + index * (index === 2 ? 3600 : 60)}; });
  turns[2] = {...turns[2] as object, chunks: ['Here are the files:\n\n- one.txt\n- two.txt']};
  await start(page, {hash: '#conversation=' + conversation,
    chat: action => action === 'history_page' ? {json: {turns, next_before: null}} : undefined});
  const working = page.locator('.chat-turn', {hasText: 'Working'}).locator('.log-row.bot');
  await expect(working).toHaveClass(/answering/);
  await expect(page.locator('.answer-caret')).toHaveCount(0);
  const history = await page.locator('#chat-history').boundingBox();
  const mine = await page.locator('#chat-history .log-row.you').first().boundingBox();
  const answer = await page.locator('#chat-history .log-row.bot .chat-answer').first().boundingBox();
  // The member's message ends at the right; the answer starts at the left; both are rounded.
  expect(history!.x + history!.width - (mine!.x + mine!.width)).toBeLessThan(40);
  expect(mine!.x - history!.x).toBeGreaterThan(100);
  expect(answer!.x - history!.x).toBeLessThan(40);
  expect(await page.locator('#chat-history .log-row.you').first().evaluate(row => getComputedStyle(row).borderTopLeftRadius)).toBe('18px');
  // The name and time on each message are for screen readers only; the turns a minute apart share one time line,
  // and the turn an hour later has its own.
  expect(await page.locator('#chat-history .log-row.you .said-head').first().evaluate(head => head.getBoundingClientRect().width)).toBeLessThanOrEqual(1);
  await expect(page.locator('#chat-history .log-row.you').first()).toHaveAttribute('aria-label', /^You, /);
  await expect(page.locator('#chat-history .chat-time-divider')).toHaveCount(2);
  await expect(page.locator('#chat-history .chat-time-divider').first()).toHaveText(/ · \d\d:\d\d$/);
});

test('ADR 0178 #162: a post asks up to four bots, answers stand side by side, and another bot is asked about one answer', async ({page}) => {
  await page.setViewportSize({width: 1400, height: 1000});
  const {data, thread} = roomsFixture();
  const base = thread([]);
  const names = ['Ledger', 'Research', 'Drafting', 'Docket', 'Tracker'];
  const extra = names.map((name, index) => ({id: `rb${index + 2}`, owner: 'b', bot: `8000000${index}-0000-4000-8000-000000000001`,
    owner_name: 'Bob Builder', name}));
  const question = {id: 'q1', sequence: 1, author_kind: 'member', author: 'alice', author_name: 'Alice Admin', text: 'Compare the caps.', created: 1_800_000_100};
  const answer = {id: 'a1', sequence: 2, author_kind: 'bot', author: 'rb2', author_name: 'Ledger', text: 'Birch caps at one times fees.',
    created: 1_800_000_200, reply_to: 'q1', turn: 't1'};
  const later = {id: 'p9', sequence: 3, author_kind: 'member', author: 'bob', author_name: 'Bob Builder', text: 'Thanks.', created: 1_800_000_300};
  const room = {...base, room: {...base.room, bots: [...base.room.bots, ...extra]}, posts: [question, later, answer],
    pending: [{turn: 't2', bot_name: 'Research', post: 'q1', state: 'running'}]};
  const posts: any[] = [];
  await start(page, {data, chat: (action, body) => {
    if (action === 'room_post') { posts.push(body); return {json: {id: 'n' + posts.length, sequence: 9, author_kind: 'member',
      author: 'alice', author_name: 'Alice Admin', text: body.text, created: 1_800_000_400, turns: body.asks}}; }
  }});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(room)}\n\n`}));
  await openRoom(page);
  // The answer follows its question, beside the bot still answering, and not after the later post.
  const answers = page.getByRole('group', {name: 'Answers to Alice Admin'});
  await expect(answers.locator('.room-post.bot')).toContainText('Birch caps at one times fees.');
  await expect(answers.locator('.room-card.running')).toContainText('Research');
  await expect(answers.locator('.room-card.running .room-state')).toHaveText('answering…');
  const order = await page.locator('#room-history .room-post').evaluateAll(items => items.map(item => item.textContent || ''));
  expect(order.findIndex(text => text.includes('Birch caps')) < order.findIndex(text => text.includes('Thanks.'))).toBe(true);
  const composer = page.locator('#room-composer');
  const host = page.locator('.room-promptbar-host');
  await composer.getByRole('button', {name: 'Ask agents (0)'}).click();
  const picker = host.locator('#room-ask-list');
  for (const name of ['Ledger', 'Research', 'Drafting', 'Docket'])
    await picker.getByRole('checkbox', {name: `${name} (Bob Builder's)`}).click();
  await expect(picker.getByRole('checkbox', {name: "Tracker (Bob Builder's)"})).toBeDisabled();
  await expect(picker).toContainText('Up to 4 agents a post.');
  await picker.getByRole('checkbox', {name: "Docket (Bob Builder's)"}).click();
  await picker.getByRole('checkbox', {name: "Drafting (Bob Builder's)"}).click();
  await page.keyboard.press('Escape');
  // `@` picks an agent from the floating mention menu; the typed name leaves the message.
  await composer.getByLabel('Message to TEST').fill('Which is lower? @Tra');
  await host.getByRole('listbox', {name: 'Agents'}).getByRole('button', {name: "Tracker (Bob Builder's)"}).click();
  await expect(composer.getByLabel('Message to TEST')).toHaveValue('Which is lower? ');
  await composer.getByRole('button', {name: 'Send · ask 3'}).click();
  await expect.poll(() => posts[0]).toMatchObject({text: 'Which is lower?', asks: ['rb2', 'rb3', 'rb6']});
  // Ask another bot about this: a menu names each other bot and its reach, and the chosen one is asked with the answer quoted.
  await answers.getByRole('button', {name: 'Details'}).click();
  await answers.getByRole('button', {name: 'Ask another agent about this'}).click();
  const menu = answers.getByRole('menu', {name: "Ask another agent about Ledger's answer"});
  await expect(menu.getByRole('menuitem')).toHaveCount(5);
  await expect(menu.getByRole('menuitem', {name: /^Assistant/})).toContainText('you · may read Example mail');
  await expect(menu.getByRole('menuitem', {name: /^Assistant/})).toContainText('a sourced answer waits for your review');
  await expect(menu.getByRole('menuitem', {name: /^Docket/})).toContainText('Bob Builder · room only');
  await expect(menu).toContainText('The agent gets this answer as quoted text.');
  await menu.getByRole('menuitem', {name: /^Drafting/}).click();
  await expect(menu).toHaveCount(0);
  await expect(composer).toContainText("Asking about Ledger's answer");
  await expect(composer.getByRole('button', {name: 'Ask agents (1)'})).toContainText('Drafting');
  await composer.getByRole('button', {name: 'Ask agents (1)'}).click();
  await picker.getByRole('checkbox', {name: "Drafting (Bob Builder's)"}).click();
  await expect(composer.getByRole('button', {name: 'Send · ask 1'})).toBeDisabled();
  await picker.getByRole('checkbox', {name: "Docket (Bob Builder's)"}).click();
  await picker.getByRole('checkbox', {name: "Drafting (Bob Builder's)"}).click();
  await picker.getByRole('checkbox', {name: "Docket (Bob Builder's)"}).click();
  await page.keyboard.press('Escape');
  await composer.getByLabel('Message to TEST').fill('Is that right?');
  await composer.getByRole('button', {name: 'Send · ask 1'}).click();
  await expect.poll(() => posts[1]).toMatchObject({text: 'Is that right?', asks: ['rb5'], quote: 'a1'});
});

test('ADR 0178 #162: a bot owner sees one queue of room answers awaiting review and opens each room from it', async ({page}) => {
  const {data, thread, room} = roomsFixture();
  let reviews = [{room, room_name: 'TEST', turn: 't1', bot_name: 'Assistant', post: 'p1', created: 1_800_000_000},
    {room, room_name: 'TEST', turn: 't2', bot_name: 'Assistant', post: 'p2', created: 1_800_000_100}];
  await start(page, {data, chat: action => action === 'room_reviews' ? {json: reviews} : undefined});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([]))}\n\n`}));
  const queue = page.locator('#console-top #review-queue');
  await expect(queue).toHaveText('Your reviews 2');
  await expect(queue).toHaveAccessibleName('2 answers await your review');
  await queue.click();
  const list = page.getByRole('list', {name: 'Answers awaiting your review'});
  await expect(list.getByRole('button')).toHaveCount(2);
  // The list opens from the rail's bottom corner and stays on screen.
  expect((await list.boundingBox())!.x).toBeGreaterThanOrEqual(0);
  await list.getByRole('button').first().click();
  await expect(page.locator('#room-history')).toBeVisible();
  await expect(list).toHaveCount(0);
  // An empty queue shows nothing.
  reviews = [];
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect(queue).toHaveCount(0);
});

for (const joined of [true, false]) {
  test(`the review queue opens a filtered room only while joined: ${joined}`, async ({page}) => {
    const {data, thread, room} = roomsFixture();
    data.snapshots.rooms.rooms[0].joined = joined;
    if (joined) data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
    await start(page, {data, chat: action => action === 'room_reviews' ? {json: [
      {room, room_name: 'TEST', turn: 't1', bot_name: 'Assistant', post: 'p1', created: 1_800_000_000}]} : undefined});
    if (joined) {
      await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {
        conversation: null, messages: [], proposals: [], pending: []}}));
      await page.locator('#admin-assistant-entry').click();
      await expect(page.locator('#assistant-main')).toBeVisible();
    }
    const reads: string[] = [];
    await page.route('https://app.test/chat/api/room_stream', route => {
      reads.push(route.request().postDataJSON().room);
      return route.fulfill({contentType: 'text/event-stream', body: `data: ${JSON.stringify(thread([]))}\n\n`});
    });
    const search = await openRailSearch(page);
    await search.fill('no matching room');
    await expect(page.locator('#rail-search-modal')).toContainText('No agents match “no matching room”.');
    await search.press('Escape');
    await expect(page.locator('#rail-search-modal')).toBeHidden();
    // One waiting answer: the button goes straight to its room.
    await page.locator('#review-queue').click();
    await expect(page.getByRole('list', {name: 'Answers awaiting your review'})).toHaveCount(0);
    if (joined) {
      await expect(page.locator('#room-history')).toBeVisible();
      await expect(page.locator('#assistant-main')).toBeHidden();
      await expect(page.locator('#chat-bot-line')).toHaveText('TEST');
      await expect.poll(() => reads).toContain(room);
      expect(new URL(page.url()).hash).toContain('room=' + room);
    } else {
      await expect(page.locator('#room-history')).toBeHidden();
      expect(reads).toEqual([]);
      expect(new URL(page.url()).hash).not.toContain('room=');
    }
  });
}

test('ADR 0178 #162: the room panel shows each bot\'s model and room turns of the day, and the instructions version', async ({page}) => {
  const {data, thread} = roomsFixture();
  data.snapshots.rooms.rooms[0].instructions = 'Answer in one line.';
  data.snapshots.rooms.rooms[0].instructions_version = 3;
  const base: any = thread([]);
  base.room.bots[0] = {...base.room.bots[0], model: 'gpt-5.5', turns_used: 12, turns_limit: 50};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(base)}\n\n`}));
  await openRoom(page);
  await page.locator('#show-panel').click();
  await expect(page.locator('.room-bot-card .room-bot-usage')).toHaveText('gpt-5.5 · 12 of 50 room turns today');
  await expect(page.getByRole('region', {name: 'Room instructions'}).locator('h4')).toContainText('version 3');
});

async function trackPaneURLs(page: Page) {
  await page.addInitScript(() => {
    const tracker = (window as any).paneURLs = {created: [] as string[], revoked: [] as string[]};
    const create = URL.createObjectURL.bind(URL), revoke = URL.revokeObjectURL.bind(URL);
    URL.createObjectURL = blob => { const url = create(blob); tracker.created.push(url); return url; };
    URL.revokeObjectURL = url => { tracker.revoked.push(url); revoke(url); };
  });
}

// ADR 0178 test 16: a file pane follows the newest version of its path, marks what changed, and holds on Pause.
// The owner (2026-11-02): one Layout button in the chat header opens the layouts, Save layout and Copy link.
// The owner (2026-11-03): the Layout menu has no Single entry; each pane closes with its own × button.
async function closePanes(page: Page) {
  const close = page.locator('#panes').getByRole('button', {name: /^Close the pane /});
  for (let left = await close.count(); left > 0; left--) {
    await close.first().click();
    await expect(close).toHaveCount(left - 1);
  }
}

test('a file opened beside the chat follows its newest version, and Pause holds a version', async ({page}) => {
  await trackPaneURLs(page);
  // Keep inline cards collapsed so the URL tracker measures only the pane.
  const first = '00000000-0000-4000-8000-0000000000a1', second = '00000000-0000-4000-8000-0000000000a2';
  const v1 = '40000000-0000-4000-8000-000000000001', v2 = '40000000-0000-4000-8000-000000000002';
  const now = Date.now() / 1000;
  const shown = (id: string, created: number) => ({id, name: 'plan.md', title: 'plan.md', type: 'text/plain', size: 3 * 1024 * 1024,
    path: 'out/plan.md', created});
  const turn = (message: string, cursor: number, files: any[]) => ({message, cursor, run: '10000000-0000-4000-8000-0000000000' + cursor + '0',
    text: 'Write the plan', chunks: ['Done.'], state: 'completed', outcome: 'completed', shown: files,
    actions: [{type: 'tool_call', round: 1, name: 'file.show', origin: 'host-observed', text: '{"path":"out/plan.md"}'}]});
  let released = false;
  const pageOf = () => ({turns: [turn(first, 1, [shown(v1, now - 120)]), turn(second, 2, released ? [shown(v2, now)] : [])], next_before: null});
  const bodies: Record<string, string> = {[v1]: 'line one\nline two\n', [v2]: 'line one\nline two changed\nline three\n'};
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'history_page') return {json: pageOf()};
    if (action === 'shown_versions') {
      expect(body).toEqual({conversation, path: 'out/plan.md'});
      return {json: pageOf().turns.flatMap(item => item.shown.map(file => ({...file, message: item.message})))};
    }
    return undefined;
  }});
  await page.route('https://app.test/chat/api/stream_page', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(pageOf())}\n\n`}));
  await page.route('https://app.test/chat/files', route => {
    const id = route.request().postDataJSON().file;
    return route.fulfill({contentType: 'application/octet-stream', headers: {'X-File-Type': 'text/markdown', 'X-File-Name': 'plan.md'}, body: bodies[id]});
  });
  await page.getByRole('region', {name: 'File plan.md'}).first().getByRole('button', {name: 'Open beside'}).click();
  const pane = page.getByRole('article', {name: 'Pane: out/plan.md'});
  await expect(pane).toContainText('line two');
  // One version: the pane names its time, not a version number.
  await expect(pane.locator('.pane-state')).toHaveText(/^Updated \d\d:\d\d:\d\d$/);
  await expect(pane.getByRole('combobox', {name: 'Version'})).toHaveCount(0);
  // The owner (2026-11-16): the Document and Source switch shares the version row; it has no row of its own.
  await expect(pane.locator('.pane-tools .file-view-switch')).toContainText('Document');
  await expect(pane.locator('.pane-body .file-view-switch')).toHaveCount(0);
  expect(new URL(page.url()).hash).toContain('pane=file%3Aout%2Fplan.md');
  // The owner (2026-11-07): the header has no Layout button; the pane closes with its own button.
  await expect(page.locator('.pane-layout-toggle')).toHaveCount(0);
  // The bot shows the file again: the pane follows it and marks the new and changed lines.
  released = true;
  await expect(pane.getByRole('combobox', {name: 'Version'}).locator('option:checked')).toContainText('v2 of 2', {timeout: 15_000});
  // A Markdown file shows its source while the marks last.
  await expect(pane.locator('.code-line.files-line-changed')).toHaveText(['line two changed', 'line three']);
  await expect(pane.locator('.code-lang')).toContainText('Markdown');
  await expect(pane.getByRole('button', {name: 'Source'})).toHaveAttribute('aria-pressed', 'true');
  // The member's own choice wins over the marks.
  await pane.getByRole('button', {name: 'Document'}).click();
  await expect(pane.locator('.md-doc')).toContainText('line two changed');
  await expect(pane.locator('.code-line')).toHaveCount(0);
  await expect(pane.locator('.pane-body')).toHaveClass(/pane-updated/);
  // Pause holds the version in the address; an earlier version offers the newest.
  await pane.getByRole('button', {name: 'Pause'}).click();
  await expect(pane.getByRole('button', {name: 'Follow'})).toBeVisible();
  await expect(pane.locator('.pane-state')).toHaveText('Paused');
  // In a narrow pane the row wraps; the status and the version never run under the buttons.
  const wide = page.viewportSize()!;
  await page.setViewportSize({width: 720, height: wide.height});
  const parts = await pane.locator('.pane-facts > *, .pane-tools > button').evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()));
  for (let at = 1; at < parts.length; at++) expect(parts[at].left >= parts[at - 1].right || parts[at].top >= parts[at - 1].bottom).toBe(true);
  await page.setViewportSize(wide);
  expect(decodeURIComponent(new URL(page.url()).hash)).toContain(`pane=file:out/plan.md@${second}:${v2}`);
  await pane.getByRole('combobox', {name: 'Version'}).selectOption(v1);
  await expect(pane.getByRole('combobox', {name: 'Version'}).locator('option:checked')).toContainText('v1 of 2');
  await expect(pane.locator('.pane-newer')).toContainText(/^v2 written at \d\d:\d\d:\d\d\. You are on v1\./);
  await pane.getByRole('button', {name: 'Show v2 and follow'}).click();
  await expect(pane.getByRole('combobox', {name: 'Version'}).locator('option:checked')).toContainText('v2 of 2');
  await expect(pane.getByRole('button', {name: 'Pause'})).toBeVisible();
  await expect(pane.locator('.pane-state')).toHaveText(/^Updated \d\d:\d\d:\d\d$/);
  // The changes view lists added and removed lines against the previous version.
  await pane.getByRole('button', {name: 'Changes'}).click();
  await expect(pane.locator('.pane-compare .added')).toHaveText(['+ line two changed', '+ line three']);
  await expect(pane.locator('.pane-compare .removed')).toHaveText(['− line two']);
  // Re-renders, comparison and version changes must not revoke an active pane's files.
  const urls = await page.evaluate(() => (window as any).paneURLs);
  expect(urls.created.length).toBeGreaterThanOrEqual(2);
  const active = urls.created.filter((url: string) => !urls.revoked.includes(url));
  expect(active.length).toBeGreaterThanOrEqual(2);
  expect(await page.evaluate(async urls => Promise.all(urls.map(
    async (url: string) => (await fetch(url)).ok)), active)).not.toContain(false);
  // The answer's own tool calls open beside the chat from Tool Calls.
  const firstTurn = page.locator('.chat-turn').first();
  await firstTurn.locator('.toolchips-header').click();
  await firstTurn.getByRole('button', {name: 'Open tool calls beside'}).click();
  const stepsPane = page.getByRole('article', {name: /^Pane: Tool Calls/});
  await stepsPane.locator('.toolchips-header').click();
  await expect(stepsPane.locator('.toolchips-chip')).toHaveText(['out/plan.md']);
  await expect(stepsPane).not.toContainText('Step 1');
  await closePanes(page);
  await expect(page.locator('#panes')).toHaveCount(0);
  expect(new URL(page.url()).hash).not.toContain('pane=');
  await expect.poll(() => page.evaluate(() => (window as any).paneURLs.revoked.sort())).toEqual(urls.created.sort());
});

// A view that the member chose in a file pane stays across new versions; marks do not move it.
// ADR 0280: a live first artifact opens its pane by itself; its cards stay compact and name the version.
test('a file pane keeps the member\'s chosen view across new versions', async ({page}) => {
  const message = (n: number) => '00000000-0000-4000-8000-0000000000b' + n, id = (n: number) => '40000000-0000-4000-8000-00000000000' + n;
  const now = Date.now() / 1000;
  const shown = (n: number) => ({id: id(n), name: 'notes.md', title: 'notes.md', type: 'text/markdown', size: 3 * 1024, path: 'out/notes.md', created: now + 100 + n});
  const turn = (n: number) => ({message: message(n), cursor: n, run: '10000000-0000-4000-8000-0000000000' + n + '0', text: 'Write notes', chunks: ['Done.'],
    state: 'completed', outcome: 'completed', shown: [shown(n)], actions: [{type: 'tool_call', round: 1, name: 'file.show', origin: 'host-observed', text: '{"path":"out/notes.md"}'}]});
  let versions = 1;
  const pageTurn = {message: message(4), cursor: 4, run: '10000000-0000-4000-8000-000000000040', text: 'Build page', chunks: ['Shown.'],
    state: 'completed', outcome: 'completed', shown: [{id: id(4), name: 'summary.page.json', title: 'summary.page.json',
      type: 'application/vnd.agent-platform.page+json', size: 512, path: 'out/summary.page.json', created: now + 104}], actions: []};
  let extraPage = false;
  const pageOf = () => ({turns: [...Array.from({length: versions}, (_, i) => turn(i + 1)), ...(extraPage ? [pageTurn] : [])], next_before: null});
  const pagePkg = JSON.stringify({page: 1, source: 'import {usePageData} from "page-kit";\nexport default function Summary(){return null;}',
    module: 'export default function Summary(){return null;}', data: {title: 'Summary'}});
  const bodies: Record<string, string> = {[id(1)]: '# Notes\n\nfirst\n', [id(2)]: '# Notes\n\nfirst\nsecond\n', [id(3)]: '# Notes\n\nfirst\nsecond\nthird\n', [id(4)]: pagePkg};
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'history_page') return {json: pageOf()};
    if (action === 'shown_versions') {
      if ((body as {path?: string})?.path === 'out/summary.page.json') return {json: [{...pageTurn.shown[0], message: pageTurn.message}]};
      return {json: Array.from({length: versions}, (_, i) => ({...shown(i + 1), message: message(i + 1)}))};
    }
    return undefined;
  }});
  await page.route('https://app.test/pages/frame/', route => route.fulfill({contentType: 'text/html',
    body: '<!doctype html><body><div id="page"><h1>Summary</h1></div><script>window.addEventListener("message",e=>{if(e.data?.type==="page-print-request")parent.postMessage({type:"page-print-snapshot",id:e.data.id,html:"<article class=\\"pk-page\\"><h1>Summary</h1></article>",title:"Summary"},"*")})</script></body>'}));
  await page.route('https://app.test/chat/api/stream_page', route => route.fulfill({contentType: 'text/event-stream', body: `data: ${JSON.stringify(pageOf())}\n\n`}));
  await page.route('https://app.test/chat/files', route => {
    const fileId = route.request().postDataJSON().file;
    const isPage = fileId === id(4);
    return route.fulfill({contentType: 'application/octet-stream',
      headers: {'X-File-Type': isPage ? 'application/vnd.agent-platform.page+json' : 'text/markdown',
        'X-File-Name': isPage ? 'summary.page.json' : 'notes.md'},
      body: bodies[fileId]});
  });
  const pane = page.getByRole('article', {name: 'Pane: out/notes.md'});
  await expect(pane.locator('.md-doc h1')).toHaveText('Notes');
  const cards = page.getByRole('region', {name: 'File notes.md'});
  await expect(cards.first()).toHaveClass(/file-card-artifact/);
  await expect(cards.locator('.file-preview')).toHaveCount(0);
  // Conversation Artifacts switcher lists shown artifacts and opens them beside.
  const artifactsChip = page.getByRole('button', {name: /1 artifact in this conversation/});
  await expect(artifactsChip).toBeVisible();
  // A new version on the default view moves to Source to show the marks, and stays there.
  versions = 2;
  await expect(pane.getByRole('combobox', {name: 'Version'}).locator('option:checked')).toContainText('v2 of 2', {timeout: 15_000});
  await expect(cards.nth(1)).toContainText('v2 · updated');
  await expect(page.getByRole('article', {name: /^Pane:/})).toHaveCount(1);
  await expect(pane.locator('.code-line.files-line-changed')).toHaveText(['second']);
  await expect(pane.getByRole('button', {name: 'Source'})).toHaveAttribute('aria-pressed', 'true');
  // The member chooses Document; the next version keeps it.
  await pane.getByRole('button', {name: 'Document'}).click();
  await expect(pane.locator('.md-doc')).toContainText('second');
  versions = 3;
  await expect(pane.getByRole('combobox', {name: 'Version'}).locator('option:checked')).toContainText('v3 of 3', {timeout: 15_000});
  await expect(pane.locator('.md-doc')).toContainText('third');
  await expect(pane.getByRole('button', {name: 'Document'})).toHaveAttribute('aria-pressed', 'true');
  await expect(pane.locator('.code-line')).toHaveCount(0);
  // Open beside from the Artifacts menu reopens a closed pane cleanly.
  await page.getByRole('button', {name: 'Close the pane out/notes.md', exact: true}).click();
  await artifactsChip.click();
  const artifactsMenu = page.getByRole('menu', {name: 'Artifacts in this conversation'});
  await expect(artifactsMenu).toContainText('Markdown');
  await expect(artifactsMenu).toContainText('v3');
  await artifactsMenu.getByRole('menuitem', {name: /notes\.md/}).click();
  await expect(pane).toBeVisible();
  // ADR 0280: where the company lets members share, a shown artifact's card shares a frozen copy of its bytes.
  await expect(cards.nth(2).getByRole('button', {name: 'Share', exact: true})).toHaveCount(0);
  await page.evaluate(() => (window as any).PlatformChatView.setPagesAllowed(false, false, false, true));
  const sent: {body: string; headers: Record<string, string>}[] = [];
  await page.route('https://app.test/pages/published/api/publish-file', route => {
    sent.push({body: route.request().postData() || '', headers: route.request().headers()});
    return route.fulfill({json: {id: 'f1', visibility: 'company', link: 'https://app.test/#pane=page:30000000-0000-4000-8000-000000000002'}});
  });
  await cards.nth(2).getByRole('button', {name: 'Share', exact: true}).click();
  await expect(cards.nth(2).getByRole('group', {name: 'Share this file'})).toContainText('Whoever can open this file can read it and download it.');
  await cards.nth(2).getByRole('group', {name: 'Share this file'}).getByRole('button', {name: 'Share file', exact: true}).click();
  await expect(cards.nth(2).getByRole('group', {name: 'This file is shared'})).toContainText('#pane=page:');
  // The button that shared the file is gone; the focus stays in the form, so Escape still closes it.
  await expect(cards.nth(2).getByRole('group', {name: 'This file is shared'}).getByRole('button', {name: 'Copy link'})).toBeFocused();
  await expect(cards.nth(2).getByRole('status').filter({hasText: 'Shared. Members of your company'})).toBeVisible();
  expect(sent.map(item => [item.body, item.headers['x-file-name'], item.headers['x-visibility'], item.headers['x-conversation'], item.headers['x-path']]))
    .toEqual([[bodies[id(3)], 'notes.md', 'company', conversation, 'out%2Fnotes.md']]);
  // Copy link says that the copy worked.
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  await cards.nth(2).getByRole('button', {name: 'Copy link'}).click();
  await expect(cards.nth(2).getByRole('button', {name: 'Copied'})).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('https://app.test/#pane=page:30000000-0000-4000-8000-000000000002');
  // ADR 0280 (owner, 2026-11-09): the link follows the file; every card of that file says so.
  await expect(cards.nth(2).getByRole('group', {name: 'Share this file'})).toHaveCount(0);
  await expect(cards.nth(2)).toContainText('The link shows each new version at once.');
  await expect(cards.getByText('Shared: the link follows this file. A link for anyone shows a new version after you publish it in Shared.')).toHaveCount(3);
  // Pause updates in Shared takes the note off the cards without a reload.
  const share = {id: '30000000-0000-4000-8000-000000000002', title: 'notes.md', kind: 'file', state: 'active',
    link: 'https://app.test/#pane=page:30000000-0000-4000-8000-000000000002', created_at: new Date().toISOString(), stopped_reason: '',
    visibility: 'company', path: 'out/notes.md', conversation, updated_at: ''};
  let follows = true;
  await page.route('https://app.test/pages/published/api/', route => route.fulfill({json: {allowed: true,
    pages: [{...share, follows}], company: []}}));
  await page.route(`https://app.test/pages/published/api/${share.id}/pause`, route => {
    follows = false;
    return route.fulfill({json: {pages: [{...share, follows}]}});
  });
  await page.locator('#apps-button').click();
  const shared = page.locator('#apps').getByRole('listitem', {name: 'notes.md', exact: true});
  await shared.locator('summary').click();
  await shared.getByRole('checkbox', {name: /Keep up to date/}).click();
  await expect(cards.getByText(/^Shared: the link follows this file/)).toHaveCount(0);
  // Share on a shared file shows that share, its link and its controls; a second click never closes it.
  await page.keyboard.press('Escape');
  await expect(page.locator('#apps')).toBeHidden();
  await page.evaluate(() => (window as any).PlatformChatView.setPagesAllowed(false, false, true, true));
  let visibility = 'company';
  await page.route(`https://app.test/pages/published/api/${share.id}/public`, route => {
    visibility = 'public'; return route.fulfill({json: {pages: [{...share, follows, visibility}]}}); });
  await page.route(`https://app.test/pages/published/api/${share.id}/stop`, route => route.fulfill({json: {pages: []}}));
  const shareButton = cards.nth(2).getByRole('button', {name: 'Share', exact: true});
  for (const click of [1, 2]) {
    await shareButton.click();
    const view = cards.nth(2).getByRole('group', {name: 'This file is shared'});
    await expect(view, `click ${click}`).toContainText('Shared. Members of your company');
    await expect(view).toContainText(share.link);
  }
  const current = cards.nth(2).getByRole('group', {name: 'This file is shared'});
  await current.getByRole('button', {name: 'Change to Anyone with the link'}).click();
  await expect(current.getByRole('status')).toHaveText('Shared. Anyone with the link can open it, on the internet.');
  await current.getByRole('button', {name: 'Stop sharing'}).click();
  await cards.nth(2).getByRole('button', {name: 'Stop sharing'}).last().click();
  await expect(cards.nth(2).getByRole('group', {name: 'Share this file'})).toContainText('Who can open it');
  expect(visibility).toBe('public');
  // The form is one column: no frame around the choices, one choice on each line, a gap between the buttons.
  const form = cards.nth(2).getByRole('group', {name: 'Share this file'});
  await shareButton.click();
  await expect(form.getByRole('radio', {name: /^Company members/})).toBeFocused();
  await form.getByRole('radio', {name: /^Anyone with the link/}).check();
  await expect(form).toContainText('People outside your company can open it. New versions wait in Shared until you publish them.');
  const [choices, buttons] = await Promise.all([form.locator('.share-reach label'), form.locator('.share-actions button')]
    .map(items => items.evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()))));
  expect(choices[1].top).toBeGreaterThanOrEqual(choices[0].bottom);
  expect(buttons[1].left - buttons[0].right).toBeGreaterThanOrEqual(8);
  expect(buttons[0].height).toBe(buttons[1].height);
  await expect(form.locator('fieldset')).toHaveCSS('border-top-width', '0px');
  await page.keyboard.press('Escape');
  await expect(form).toHaveCount(0);
  await expect(shareButton).toBeFocused();
  // An interactive page opened in a file pane places Page | Source inside the pane tools row.
  extraPage = true;
  await page.evaluate(() => (window as any).PlatformChatView.setPagesAllowed(true, true, true, true));
  const summaryPane = page.getByRole('article', {name: 'Pane: out/summary.page.json'});
  await expect(summaryPane).toBeVisible({timeout: 15_000});
  await expect(summaryPane.locator('.pane-tools .file-view-switch')).toContainText('Page');
  await expect(summaryPane.locator('.pane-tools .file-view-switch')).toContainText('Source');
  await expect(summaryPane.locator('.pane-body .file-view-switch')).toHaveCount(0);
  // Export PDF sits in .pane-tools, snapshots the iframe into #dezk-page-print-root with light tokens, and cleans up after print.
  const exportBtn = summaryPane.locator('.pane-tools').getByRole('button', {name: 'Export PDF'});
  await expect(exportBtn).toBeVisible();
  await page.emulateMedia({media: 'print'});
  await page.evaluate(() => {
    document.documentElement.dataset.theme = 'graphite';
    window.print = () => {
      const root = document.getElementById('dezk-page-print-root');
      const shadowPage = root?.shadowRoot?.getElementById('page') || null;
      const styleEl = document.getElementById('dezk-page-print-style') as HTMLStyleElement | null;
      Object.assign(window, {__panePdfPrint: {
        printing: document.documentElement.classList.contains('printing-page'),
        rootText: shadowPage?.textContent?.slice(0, 80) || '',
        styleMedia: styleEl?.media || '',
        pkBg: shadowPage ? getComputedStyle(shadowPage).getPropertyValue('--pk-bg').trim() : '',
        rootDisplay: root ? getComputedStyle(root).display : '',
        title: document.title,
      }});
      window.dispatchEvent(new Event('afterprint'));
    };
  });
  await exportBtn.click();
  await expect.poll(() => page.evaluate(() => (window as any).__panePdfPrint)).toMatchObject({
    printing: true, styleMedia: 'print', pkBg: '#ffffff', rootDisplay: 'block', title: 'Summary',
  });
  await page.emulateMedia({media: 'screen'});
  expect(await page.evaluate(() => (window as any).__panePdfPrint.rootText)).toContain('Summary');
  await expect(page.locator('#dezk-page-print-root, #dezk-page-print-style, html.printing-page')).toHaveCount(0);
  await summaryPane.locator('.pane-tools .file-view-switch').getByRole('button', {name: 'Source'}).click();
  await expect(summaryPane.locator('.pane-body pre.code-body')).toContainText('usePageData');
});

for (const [before, after] of [['A\nB', 'B\nA'], ['A\nB\nA', 'A\nA\nB']]) {
  test(`the Changes view preserves both versions when lines move: ${before}`, async ({page}) => {
    const message = '00000000-0000-4000-8000-0000000000a1';
    const ids = ['40000000-0000-4000-8000-000000000001', '40000000-0000-4000-8000-000000000002'];
    const shown = ids.map((id, i) => ({id, message, name: 'plan.md', title: 'plan.md', type: 'text/plain',
      size: 3 * 1024 * 1024, path: 'out/plan.md', created: i + 1}));
    await start(page, {hash: `#conversation=${conversation}`, chat: action => {
      if (action === 'history_page') return {json: {turns: [{message, cursor: 1, text: 'Write the plan',
        chunks: ['Done.'], state: 'completed', outcome: 'completed', shown}], next_before: null}};
      if (action === 'shown_versions') return {json: shown};
      return undefined;
    }});
    await page.route('https://app.test/chat/files', route => route.fulfill({contentType: 'application/octet-stream',
      headers: {'X-File-Type': 'text/plain', 'X-File-Name': 'plan.md'},
      body: route.request().postDataJSON().file === ids[0] ? before : after}));
    await page.getByRole('region', {name: 'File plan.md'}).first().getByRole('button', {name: 'Open beside'}).click();
    const pane = page.getByRole('article', {name: 'Pane: out/plan.md'});
    await pane.getByRole('button', {name: 'Changes', exact: true}).click();
    await expect(pane.locator('.pane-compare')).toBeVisible();
    const rows = await pane.locator('.pane-compare .pane-line').evaluateAll(lines => lines.map(line => ({
      kind: line.classList.contains('added') ? 'added' : line.classList.contains('removed') ? 'removed' : 'same',
      text: line.textContent!.slice(2, -1)})));
    expect(rows.filter(row => row.kind !== 'added').map(row => row.text).join('\n')).toBe(before);
    expect(rows.filter(row => row.kind !== 'removed').map(row => row.text).join('\n')).toBe(after);
    expect(rows.some(row => row.kind === 'added')).toBe(true);
    expect(rows.some(row => row.kind === 'removed')).toBe(true);
  });
}

for (const pending of ['current', 'previous']) {
  test(`a closed file pane releases a late ${pending} version load`, async ({page}) => {
    await trackPaneURLs(page);
    const first = '40000000-0000-4000-8000-000000000001', second = '40000000-0000-4000-8000-000000000002';
    const message = '00000000-0000-4000-8000-0000000000a1';
    const files = [first, second].map(id => ({id, message, name: 'plan.md', title: 'plan.md',
      type: 'text/plain', size: 3 * 1024 * 1024, path: 'out/plan.md', created: 1}));
    const turns = [{message, cursor: 1, text: 'Write the plan', chunks: ['Done.'],
      state: 'completed', outcome: 'completed', shown: files}];
    let release!: () => void, started!: () => void;
    const blocked = new Promise<void>(resolve => { release = resolve; });
    const requested = new Promise<void>(resolve => { started = resolve; });
    await start(page, {hash: `#conversation=${conversation}`, chat: action => {
      if (action === 'history_page') return {json: {turns, next_before: null}};
      if (action === 'shown_versions') return {json: files};
      return undefined;
    }});
    await page.route('https://app.test/chat/files', async route => {
      const id = route.request().postDataJSON().file;
      if (id === (pending === 'current' ? second : first)) { started(); await blocked; }
      await route.fulfill({contentType: 'application/octet-stream', headers: {'X-File-Type': 'text/plain', 'X-File-Name': 'plan.md'}, body: 'hello'});
    });
    // The pane can request both the current version and the comparison version.
    await page.getByRole('region', {name: 'File plan.md'}).first().getByRole('button', {name: 'Open beside'}).click();
    await requested;
    await closePanes(page);
    await expect(page.locator('#panes')).toHaveCount(0);
    release();
    await expect.poll(() => page.evaluate(() => (window as any).paneURLs.created.length)).toBe(2);
    await expect.poll(() => page.evaluate(() => {
      const {created, revoked} = (window as any).paneURLs;
      return created.length === revoked.length && created.every((url: string) => revoked.includes(url));
    })).toBe(true);
  });
}

test('a link with panes reopens them, and a phone opens a pane over the chat with a way back', async ({page}) => {
  await page.setViewportSize({width: 390, height: 800});
  await start(page, {hash: `#conversation=${conversation}&pane=steps`});
  const pane = page.getByRole('article', {name: 'Pane: Tool Calls'});
  await expect(pane).toBeVisible();
  await expect(page.getByRole('tablist', {name: 'Layout'})).toHaveCount(0);
  const box = await pane.boundingBox();
  expect(box!.width).toBeGreaterThan(380);
  await pane.getByRole('button', {name: '← Back to the chat'}).click();
  await expect(page.locator('#panes')).toHaveCount(0);
});

// ADR 0178 tests 24 and 25: the timeline reads the kept versions and the turn records, and writes nothing.
function timelineFixture() {
  const first = '00000000-0000-4000-8000-0000000000b1', second = '00000000-0000-4000-8000-0000000000b2';
  const v1 = '40000000-0000-4000-8000-0000000000b1';
  const base = Math.floor(Date.now() / 1000) - 600;
  const turns = [
    {message: first, cursor: 1, run: '10000000-0000-4000-8000-0000000000b1', text: 'Question one', chunks: ['Answer one'],
      state: 'completed', outcome: 'completed', started_at: base, finished_at: base + 20, actions: []},
    {message: second, cursor: 2, run: '10000000-0000-4000-8000-0000000000b2', text: 'Write the plan', chunks: ['The plan is ready.'],
      state: 'completed', outcome: 'completed', started_at: base + 60, finished_at: base + 120,
      actions: [{type: 'tool_call', round: 1, name: 'file.show', origin: 'host-observed', text: '{"path":"out/plan.md"}'}],
      shown: [{id: v1, name: 'plan.md', title: 'plan.md', type: 'text/plain', size: 20, path: 'out/plan.md', created: base + 100}]},
  ];
  const chat = (action: string) => {
    if (action === 'history_page') return {json: {turns, next_before: null}};
    if (action === 'shown_versions') return {json: [{...turns[1].shown![0], message: second}]};
    if (action === 'submit') return {json: {}};
    return undefined;
  };
  const files = (page: Page) => page.route('https://app.test/chat/files', route => route.fulfill({contentType: 'application/octet-stream',
    headers: {'X-File-Type': 'text/plain', 'X-File-Name': 'plan.md'}, body: 'step one\nstep two\n'}));
  return {base, chat, files};
}

test('ADR 0178 test 24: a deck in a file pane renders slides and shares them', async ({browser, page}) => {
  const {base} = timelineFixture();
  // A deck in a file pane shows slides, never an empty text file: the PDF that the bot showed
  // with it in the same turn, or else the computer's rendering while its file is the shown version.
  await page.close();
  const deck = {id: '40000000-0000-4000-8000-0000000000d1', name: 'deck.pptx', title: 'deck.pptx', size: 24, path: 'out/deck.pptx',
    created: base + 100, type: 'application/vnd.openxmlformats-officedocument.presentationml.presentation'};
  const pdf = {...deck, id: '40000000-0000-4000-8000-0000000000d2', name: 'deck.pdf', title: 'deck.pdf', path: 'out/deck.pdf', type: 'application/pdf'};
  // The PDF that the computer made from the shown deck names it, has no path, and has no card of its own.
  const {path: _unused, ...slidesBase} = pdf;
  const made = {...slidesBase, id: '40000000-0000-4000-8000-0000000000d3', of: deck.id};
  // The pane once opened after the page loaded, and said "Start your computer" while it was on.
  for (const [shown, changed, later] of [[[deck, pdf], false, false], [[deck], false, false], [[deck], true, false], [[deck], false, true],
    [[deck, made], false, false]] as const) {
    // Give each scenario its own page and context so the previous pane cannot reach these routes.
    const view = await browser.newPage();
    try {
      await view.addInitScript(() => Object.defineProperty(navigator, 'pdfViewerEnabled', {get: () => true}));
      const decks = [{message: '00000000-0000-4000-8000-0000000000d1', cursor: 1, run: '10000000-0000-4000-8000-0000000000d1', text: 'Make a deck',
        chunks: ['Done.'], state: 'completed', outcome: 'completed', started_at: base, finished_at: base + 120, actions: [], shown}];
      const calls = await vmFiles(view, {}, {observe: async body => ({json: {generation: 3, size: 24,
        sha256: createHash('sha256').update(changed ? 'A newer deck' : `Contents of ${body.path}`).digest('hex')}})});
      let releaseFiles!: () => void;
      const filesReady = new Promise<void>(resolve => { releaseFiles = resolve; });
      await start(view, {files: true, hash: `#conversation=${conversation}${later ? '' : '&pane=file%3Aout%2Fdeck.pptx'}`, chat: async action => {
        if (action === 'history_page' || action === 'shown_versions') await filesReady;
        if (action === 'history_page') return {json: {turns: decks, next_before: null}};
        if (action === 'shown_versions') return {json: [{...deck, message: decks[0].message}]};
      }});
      await view.route('https://app.test/chat/files', route => route.fulfill({contentType: 'application/octet-stream',
        ...([pdf.id, made.id].includes(route.request().postDataJSON().file) ? {headers: {'X-File-Type': pdf.type, 'X-File-Name': 'deck.pdf'}, body: '%PDF-1.4\n%%EOF'}
          : {headers: {'X-File-Type': deck.type, 'X-File-Name': 'deck.pptx'}, body: 'Contents of out/deck.pptx'})}));
      releaseFiles();
      if (later) {
        await expect(view.getByRole('button', {name: /^Computer: on/})).toBeVisible();
        await view.evaluate(() => { location.hash += '&pane=file%3Aout%2Fdeck.pptx'; });
      }
      const pane = view.getByRole('article', {name: 'Pane: out/deck.pptx'});
      const stored = shown.some(file => 'of' in file);
      await expect(pane).toContainText(changed ? 'The deck in your computer changed after the agent showed this version'
        : stored ? 'Slides that your computer made from this deck when the agent showed it'
        : shown.length > 1 ? 'Slides from the PDF that the agent showed with this deck' : 'Slides rendered as a PDF in your computer');
      if (stored) {
        await expect(view.getByRole('region', {name: 'File deck.pdf'})).toHaveCount(0);
        // Sharing the deck also sends its kept slides to the new share.
        await view.evaluate(() => (window as any).PlatformChatView.setPagesAllowed(false, false, false, true));
        const posted: string[] = [];
        await view.route('https://app.test/pages/published/api/publish-file', route => route.fulfill({json: {id: 'deck-share',
          visibility: 'company', link: 'https://app.test/#pane=page:deck-share'}}));
        await view.route('https://app.test/pages/published/api/deck-share/slides', route => {
          posted.push(route.request().postData() || ''); return route.fulfill({json: {pages: []}}); });
        const card = view.getByRole('region', {name: 'File deck.pptx'});
        await card.getByRole('button', {name: 'Share', exact: true}).click();
        await card.getByRole('group', {name: 'Share this file'}).getByRole('button', {name: 'Share file', exact: true}).click();
        await expect(card.getByRole('status').filter({hasText: 'Shared. Members of your company'})).toBeVisible();
        await expect.poll(() => posted).toEqual(['%PDF-1.4\n%%EOF']);
      }
      await expect(pane.locator('iframe.file-preview-pdf')).toHaveCount(changed ? 0 : 1);
      await expect(pane).not.toContainText('This file is empty');
      const renders = calls.filter(call => call.operation === 'render').map(call => call.body);
      // A pane opened later can ask again while the Files session settles; the computer keeps its renderings.
      if (later) expect(new Set(renders.map(body => JSON.stringify(body)))).toEqual(new Set([JSON.stringify({path: 'out/deck.pptx', generation: 3})]));
      else expect(renders).toEqual(shown.length > 1 || changed ? [] : [{path: 'out/deck.pptx', generation: 3}]);
    } finally {
      await view.close();
    }
  }
});

// ADR 0178 test 19: a room pane rides the window's one stream beside the conversation; a refused pane says so
// and the conversation goes on in its own stream.
test('a room pane follows the window stream and recovers from refusal without interrupting chat', async ({page}) => {
  await page.clock.install();
  const {room, data} = roomsFixture();
  const opened: any[] = [];
  let refuse = false, roomText = 'Morning, team.';
  await start(page, {data, hash: `#conversation=${conversation}&pane=room%3A${room}`, chat: action => action === 'room_history' ? {status: refuse ? 404 : 200} : undefined});
  await page.route('https://app.test/chat/api/window_stream', route => {
    const body = route.request().postDataJSON();
    opened.push(body);
    if (refuse) return route.fulfill({status: 404, json: {}});
    const thread = {room: {id: room, name: 'TEST', members: [], bots: []}, pending: [],
      posts: [{id: 'p1', sequence: 0, author_kind: 'member', author: 'alice', author_name: 'Alice Admin', text: roomText, created: 1_800_000_000}]};
    return route.fulfill({contentType: 'text/event-stream', body:
      `data: ${JSON.stringify({key: 'conversation:' + conversation, data: {turns: [], next_before: null}})}\n\n`
      + `data: ${JSON.stringify({key: 'room:' + room, data: thread})}\n\n`});
  });
  const pages: string[] = [];
  await page.route('https://app.test/chat/api/stream_page', route => { pages.push('stream_page'); return route.fulfill({status: 503}); });
  const pane = page.getByRole('article', {name: 'Pane: TEST'});
  await expect(pane).toContainText('Morning, team.', {timeout: 15_000});
  expect(opened[0].subscriptions).toEqual([{conversation, limit: 50}, {room}]);
  // Closing the pane returns the chat to its page stream.
  const beforeClose = pages.length;
  await pane.getByRole('button', {name: 'Close the pane TEST'}).click();
  await expect(pane).toHaveCount(0);
  await expect.poll(() => pages.length, {timeout: 15_000}).toBeGreaterThan(beforeClose);
  // A room the edge refuses: the pane says so, and the chat keeps its own stream.
  refuse = true;
  const before = pages.length;
  await page.evaluate(room => { location.hash = location.hash + '&pane=room%3A' + room; }, room);
  await expect(page.getByRole('article', {name: 'Pane: TEST'})).toContainText('This room is not available to you.', {timeout: 15_000});
  await expect.poll(() => pages.length, {timeout: 15_000}).toBeGreaterThan(before);

  // Let the freshly opened pane recover through its own retry without a reload.
  const beforeRecovery = opened.length;
  roomText = 'Recovered room update';
  refuse = false;
  await runUntil(page, () => pane.getByText(roomText).isVisible(), 15_000);
  expect(opened.length).toBeGreaterThan(beforeRecovery);
  await expect(pane).not.toContainText('Retrying');
});

test('a refused room does not end a valid activity subscription', async ({page}) => {
  const {room, data} = roomsFixture();
  const opened: any[] = [];
  const feed = {schema: 1, at: Date.now() / 1000, window_seconds: 3600, step_seconds: 60,
    lost_after_seconds: 300, rules: {}, bots: []};
  await start(page, {data, hash: `#conversation=${conversation}&pane=room%3A${room}`,
    chat: action => action === 'room_history' ? {status: 404} : action === 'activity_state' ? {json: feed} : undefined});
  await page.route('https://app.test/chat/api/window_stream', route => {
    const subscriptions = route.request().postDataJSON().subscriptions;
    opened.push(subscriptions);
    if (subscriptions.some((s: any) => s.room) && subscriptions.some((s: any) => s.activity))
      return route.fulfill({status: 404});
    return route.fulfill({contentType: 'text/event-stream', body:
      `data: ${JSON.stringify({key: 'conversation:' + conversation, data: {turns: [], next_before: null}})}\n\n`
      + `data: ${JSON.stringify({key: 'activity', data: feed})}\n\n`});
  });
  await expect.poll(() => page.evaluate(() => typeof (window as any).platformWindowSubscribe)).toBe('function');
  // Observe the actual window subscription contract without a consumer that retries and hides an erroneous end.
  await page.evaluate(() => {
    const w = window as any;
    w.activityFrames = []; w.activityEnded = [];
    w.platformWindowSubscribe('activity', {activity: true}, (feed: unknown) => w.activityFrames.push(feed),
      new AbortController().signal).then(() => w.activityEnded.push('ended'), (e: Error) => w.activityEnded.push(e.message));
  });
  await expect.poll(() => opened.some(items => items.some((s: any) => s.activity) && items.some((s: any) => s.room)),
    {timeout: 15_000}).toBe(true);
  await expect.poll(() => page.evaluate(() => (window as any).activityFrames.length), {timeout: 15_000}).toBeGreaterThan(1);
  expect(await page.evaluate(() => (window as any).activityEnded)).toEqual([]);
  expect(opened.some(items => items.some((s: any) => s.activity) && !items.some((s: any) => s.room))).toBe(true);
});

test('a window publication refusal retains panes when their reads succeed', async ({page}) => {
  await page.clock.install();
  const {room, data} = roomsFixture();
  let opened = 0;
  await start(page, {data, hash: `#conversation=${conversation}&pane=room%3A${room}`,
    chat: action => action === 'room_history' ? {json: {}} : undefined});
  await page.route('https://app.test/chat/api/window_stream', route => {
    if (++opened <= 2) return route.fulfill({status: 404});
    return route.fulfill({contentType: 'text/event-stream', body:
      `data: ${JSON.stringify({key: 'room:' + room, data: {room: {id: room, name: 'TEST'}, pending: [],
        posts: [{id: 'p1', author_kind: 'member', author_name: 'Alice', text: 'Publication recovered', created: 1800000000}]}})}\n\n`});
  });
  const pane = page.getByRole('article', {name: 'Pane: TEST'});
  await runUntil(page, () => pane.getByText('Publication recovered').isVisible(), 15_000);
  expect(opened).toBeLessThan(10);
});

test('a persistently refused room stops retrying after the publication grace', async ({page}) => {
  await page.clock.install();
  const {room, data} = roomsFixture();
  let reads = 0;
  await start(page, {data, hash: `#conversation=${conversation}&pane=room%3A${room}`,
    chat: action => { if (action === 'room_history') { reads++; return {status: 404}; } }});
  await page.route('https://app.test/chat/api/window_stream', route => route.fulfill({status: 404}));
  await page.clock.runFor(2000);
  const pane = page.getByRole('article', {name: 'Pane: TEST'});
  await expect(pane).toContainText('Retrying', {timeout: 15_000});
  await page.clock.fastForward(61_000);
  await expect(pane.getByRole('status')).toHaveText('This room is not available to you.');
  const before = reads;
  await page.clock.fastForward(60_000);
  expect(reads).toBe(before);
});

test('an empty pane offers the activity view and the member’s rooms', async ({page}) => {
  const {room, data} = roomsFixture();
  data.shell.activity = true;
  await start(page, {data, hash: `#conversation=${conversation}&pane=empty`});
  const subscriptions: any[] = [];
  await page.route('https://app.test/chat/api/window_stream', route => {
    subscriptions.push(route.request().postDataJSON().subscriptions);
    return route.fulfill({status: 404, json: {}});
  });
  const pane = page.getByRole('article', {name: 'Pane: Empty pane'});
  await expect(pane.getByRole('combobox', {name: 'Show a room'})).toContainText('TEST');
  await pane.getByRole('button', {name: 'Activity'}).click();
  const activity = page.getByRole('article', {name: 'Pane: Activity'});
  await expect(activity).toBeVisible();
  await expect.poll(() => subscriptions.length, {timeout: 15_000}).toBeGreaterThan(0);
  expect(subscriptions[0]).toContainEqual({activity: true});
  expect(new URL(page.url()).hash).toContain('pane=activity');
});

test('a pane pops out to its own window and comes back when that window closes', async ({page}) => {
  await start(page, {hash: `#conversation=${conversation}&pane=steps`});
  // The second window is the browser's; here it is a stand-in whose closing the page notices.
  await page.evaluate(() => {
    const w = window as any;
    w.openedPane = {closed: false};
    w.open = (url: string) => { w.openedUrl = url; return w.openedPane; };
  });
  const pane = page.getByRole('article', {name: 'Pane: Tool Calls'});
  await pane.getByRole('button', {name: 'Pop out'}).click();
  const hash = decodeURIComponent(await page.evaluate(() => (window as any).openedUrl as string));
  expect(hash).toContain(`#conversation=${conversation}&pane=steps&popout=1`);
  await expect(pane).toHaveCount(0);
  // The popped-out pane leaves no empty column: the chat takes the width back.
  await expect(page.locator('#app')).not.toHaveClass(/\bsplit\b/);
  await page.evaluate(() => { (window as any).openedPane.closed = true; });
  await expect(page.getByRole('article', {name: 'Pane: Tool Calls'})).toBeVisible({timeout: 5000});
  await expect(page.locator('#app')).toHaveClass(/\bsplit\b/);
});

test('the desktop pane places the one desktop view over the pane', async ({page}) => {
  await start(page, {hash: `#conversation=${conversation}&pane=desktop`});
  const pane = page.getByRole('article', {name: 'Pane: Cloud computer'});
  const body = page.locator('.pane-desktop-place');
  await expect(body).toBeVisible();
  await expect(page.locator('#screen')).toHaveClass(/in-pane/);
  await expect(pane.locator('.pane-desktop-controls').getByRole('button', {name: 'Open desktop', exact: true})).toBeVisible();
  const [screen, place] = await Promise.all([page.locator('#screen').boundingBox(), body.boundingBox()]);
  expect(Math.abs(screen!.x - place!.x)).toBeLessThan(2);
  expect(Math.abs(screen!.width - place!.width)).toBeLessThan(2);
  // Opening the Agent settings modal keeps the split-pane desktop screen visible behind it.
  await page.locator('.agent-pill').click();
  await expect(page.locator('#agent-settings')).toBeVisible();
  await page.getByRole('tab', {name: 'Routines'}).click();
  await expect(page.locator('#chat-schedules')).toBeVisible();
  await expect(page.locator('#screen')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(pane.getByRole('button', {name: 'Pop out'})).toHaveCount(0);
  await page.getByRole('button', {name: 'Close the pane Cloud computer'}).click();
  await expect(page.locator('#screen')).not.toHaveClass(/in-pane/);
  // Open beside from the Computer panel reopens the desktop split pane.
  await page.locator('#computer-chip').click();
  await expect(page.locator('#panel #computer')).toBeVisible();
  await page.locator('#open-computer-beside').click();
  await expect(page.locator('#screen')).toHaveClass(/in-pane/);
});

test('a popped-out window shows only its pane, with a way back', async ({page}) => {
  await start(page, {hash: `#conversation=${conversation}&pane=steps&popout=1`});
  const pane = page.getByRole('article', {name: 'Pane: Tool Calls'});
  await expect(pane).toBeVisible();
  await expect(page.locator('#overview')).toBeHidden();
  await expect(page.locator('#navigation-rail')).toBeHidden();
  await expect(pane.getByRole('button', {name: 'Return to the page'})).toBeVisible();
  await expect(pane.getByRole('button', {name: 'Pop out'})).toHaveCount(0);
  const box = await pane.boundingBox();
  expect(box!.width).toBeGreaterThan((page.viewportSize()!.width) - 4);
});

// ADR 0178 test 21: one line under each answer, and the steps open by themselves on a failure.
test('an answer shows its steps, time, tokens and cost on one line; a failed run opens its steps', async ({page}) => {
  const done = '00000000-0000-4000-8000-0000000000b1', broken = '00000000-0000-4000-8000-0000000000b2';
  const runDone = '10000000-0000-4000-8000-0000000000b1', runBroken = '10000000-0000-4000-8000-0000000000b2';
  const step = {type: 'tool_call', round: 1, name: 'browser_navigate', origin: 'host-observed', text: '{"url":"https://example.com"}'};
  const reads: any[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'history_page') return {json: {next_before: null, turns: [
      {message: done, cursor: 1, run: runDone, text: 'Check the site', chunks: ['It is up.'], state: 'completed', outcome: 'completed',
        actions: [step], started_at: 1_800_000_000, finished_at: 1_800_000_042},
      {message: broken, cursor: 2, run: runBroken, text: 'Check again', chunks: [], state: 'retired', outcome: 'incomplete',
        failure: {message: 'The run stopped.', code: 'host-failure'}, actions: [step, {...step, round: 2}],
        started_at: 1_800_000_100, finished_at: 1_800_000_190}]}};
    if (action === 'run_usage') {
      reads.push(body.runs);
      return {json: {schema: 1, runs: {[runDone]: {rounds: 2, input_tokens: 12000, output_tokens: 400, estimated_micro_usd: 2400, unpriced: false}}}};
    }
    return undefined;
  }});
  const first = page.locator('.chat-turn', {hasText: 'Check the site'});
  await expect(first.locator('.toolchips-header')).toHaveText('1 tool call');
  await expect(first.locator('.toolchips-header')).toHaveAttribute('aria-expanded', 'false');
  await expect(first.locator('.chat-turn-meta')).toContainText('42 s');
  const second = page.locator('.chat-turn', {hasText: 'Check again'});
  // A failed run's tool calls also start collapsed.
  await expect(second.locator('.toolchips-header')).toHaveAttribute('aria-expanded', 'false');
  await expect(second.locator('.toolchips-header')).toHaveText('2 tool calls');
  await expect(second.locator('.chat-turn-meta')).toContainText('1 min 30 s');
});

test('a running turn counts what it read by service, never as identifiers', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {next_before: null, turns: [
    {message: '00000000-0000-4000-8000-0000000000c2', cursor: 1, run: '10000000-0000-4000-8000-0000000000c2', text: 'Check my inbox',
      chunks: [], state: 'admitted', outcome: 'incomplete', started_at: Date.now() / 1000,
      sources: ['mail:message/1a15e@history/1', 'mail:message/1a15f@history/2', 'drive:file/abc@version/3'],
      actions: [{type: 'tool_call', round: 1, name: 'connector.mail.read', origin: 'host-observed', text: '{}'}]}]}} : undefined});
  const turn = page.locator('.chat-turn', {hasText: 'Check my inbox'});
  await expect(turn.locator('.chat-live-read')).toBeHidden();
  await turn.locator('.chat-activity > summary').click();
  // docs/editions.md: the open edition counts items of each service.
  await expect(turn.locator('.chat-live-read')).toHaveText('Read · 2 mail items · 1 drive item');
  await expect(turn.locator('.chat-live-read')).not.toContainText('mail:message');
  // Collapsed, the running box shows only its state, time and step count.
  await turn.locator('.chat-activity > summary').click();
  expect(await turn.locator('.run-box').evaluate(box => (box as HTMLElement).innerText)).not.toContain('mail:message');
});

test('a running turn shows the step it is on, what it read and the tokens it wrote, with no clock', async ({page}) => {
  await page.clock.install({time: new Date('2026-10-18T12:00:00Z')});
  await page.clock.pauseAt(new Date('2026-10-18T12:00:30Z'));
  const started = Date.parse('2026-10-18T12:00:00Z') / 1000, run = '10000000-0000-4000-8000-0000000000c1';
  let written = 1234;
  await start(page, {hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {next_before: null, turns: [
    {message: '00000000-0000-4000-8000-0000000000c1', cursor: 1, run, text: 'Summarize my mail',
      chunks: [], state: 'admitted', outcome: 'incomplete', started_at: started, sources: ['Example mail', 'Drive'],
      actions: [{type: 'tool_call', round: 1, name: 'connector.mail.search', origin: 'host-observed', text: '{}'}]}]}}
    : action === 'run_usage' ? {json: {schema: 1, runs: {[run]: {rounds: 2, input_tokens: 48000, output_tokens: written, estimated_micro_usd: 0, unpriced: false}}}}
    : undefined});
  const turn = page.locator('.chat-turn', {hasText: 'Summarize my mail'});
  // The owner (2026-11-17): the tokens the agent wrote in this turn show beside the bar and move as it works;
  // the input tokens, which hold the earlier turns sent again as context, do not count.
  await expect(turn.getByRole('progressbar', {name: 'Working'})).toBeVisible();
  await page.clock.runFor(500);
  await expect(turn.locator('.run-tokens')).toHaveText('1234 tokens');
  written = 15600;
  await page.clock.runFor(4100);
  await expect(turn.locator('.run-tokens')).toHaveText('15.6k tokens');
  // The bar sweeps once for each change and then stands still.
  await expect(turn.locator('.run-bar-sweep')).toHaveCSS('animation-iteration-count', '1');
  await expect(turn.locator('.run-status-text')).toContainText('Connector: mail search');
  await turn.locator('.chat-activity > summary').click();
  await expect(turn.locator('.chat-live-action')).toHaveCount(0);
  // The owner (2026-11-17): no elapsed time while it runs.
  await page.clock.runFor(5020);
  await expect(turn).not.toContainText(/\d+ s\b/);
  await expect(turn.locator('.chat-live-read')).toHaveText('Read · Example mail · Drive');
});

// ADR 0178 test 23, trimmed by the owner on 2026-11-02: the composer line names no source and no estimate.
test('the composer line shows no sources or estimate', async ({page}) => {
  const data = bootstrap() as any;
  data.snapshots.connections = {selected: true, slots: null, history: [], providers: [
    {id: 'example', name: 'Example', kind: 'example', enabled: true, origin: '', operations: [], personal: true, connect: null,
      grants: [{id: 'g1', label: 'work', name: 'work', account: 'a@example.com', status: 'active', offered: true,
        rename: '', revoke: ''}]},
    {id: 'gitlab', name: 'GitLab', kind: 'mcp', enabled: true, origin: '', operations: [], personal: true, connect: null, grants: []}]};
  const runs = ['10000000-0000-4000-8000-0000000000e1', '10000000-0000-4000-8000-0000000000e2'];
  await start(page, {data, hash: '#conversation=' + conversation, chat: action => {
    if (action === 'history_page') return {json: {next_before: null, turns: runs.map((run, index) => ({
      message: `00000000-0000-4000-8000-0000000000e${index + 1}`, cursor: index + 1, run, text: 'Q' + index, chunks: ['A'],
      state: 'completed', outcome: 'completed', actions: []}))}};
    if (action === 'run_usage') return {json: {schema: 1, runs: {
      [runs[0]]: {rounds: 1, input_tokens: 1000, output_tokens: 100, estimated_micro_usd: 20000, unpriced: false},
      [runs[1]]: {rounds: 1, input_tokens: 1000, output_tokens: 100, estimated_micro_usd: 40000, unpriced: false}}}};
    return undefined;
  }});
  const line = page.getByLabel('Model and run details');
  // The owner (2026-11-02): no source pills, Change link or per-message estimate; the line speaks only from 80% of the cap.
  await expect(line.getByRole('listitem')).toHaveCount(0);
  await expect(line.getByRole('button', {name: 'Change'})).toHaveCount(0);
  await expect(line).not.toContainText('a message');
  expect(await line.evaluate(element => parseFloat(getComputedStyle(element).fontSize))).toBeLessThanOrEqual(12);
});

test('an answer whose usage is not recorded yet asks again a few seconds later', async ({page}) => {
  await page.clock.install({time: new Date('2026-10-18T12:00:00Z')});
  const run = '10000000-0000-4000-8000-0000000000f1';
  let reads = 0;
  // The page schedules its retry only when the first answer arrives, so the fake clock
  // must not move on before that response; the first line is the same with or without it.
  const firstUsage = page.waitForResponse(response => new URL(response.url()).pathname === '/chat/api/run_usage');
  await start(page, {hash: '#conversation=' + conversation, chat: action => {
    if (action === 'history_page') return {json: {next_before: null, turns: [{message: '00000000-0000-4000-8000-0000000000f1', cursor: 1,
      run, text: 'Quick one', chunks: ['Done.'], state: 'completed', outcome: 'completed',
      actions: [{type: 'tool_call', round: 1, name: 'connector.mail.read', origin: 'host-observed', text: '{}'}],
      started_at: 1_800_000_000, finished_at: 1_800_000_004}]}};
    if (action === 'run_usage') {
      reads++;
      return {json: {schema: 1, runs: reads === 1 ? {} : {[run]: {rounds: 1, input_tokens: 900, output_tokens: 100, estimated_micro_usd: 300, unpriced: false}}}};
    }
    return undefined;
  }});
  await page.clock.runFor(1000);
  await (await firstUsage).finished();
  await page.locator('.agent-float').getByRole('button', {name: 'Run details'}).click();
  const dialog = page.getByRole('dialog', {name: 'Run details'});
  await expect(dialog).not.toContainText('1000 tokens');
  await page.clock.runFor(6000);
  await expect(dialog).toContainText('1000 tokens');
  await expect(dialog).toContainText('$0.0003');
  expect(reads).toBe(2);
});

test('ADR 0145/0178: a room file previews only in its safe form, says when it changed, and a refused file is not shown', async ({page}) => {
  const {data, thread} = roomsFixture();
  const value: any = thread([]);
  value.posts.push({id: 'p2', sequence: 1, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', text: 'Made a page.',
    created: 1_800_000_100, files: ['page.html', 'gone.txt', 'old.md']});
  value.folder = {files: [
    {name: 'page.html', type: 'text/html', size: 80, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', updated: 1_800_000_100},
    {name: 'old.md', type: 'text/markdown', size: 9, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', updated: 1_800_000_300}],
    bytes: 89, limit: 104857600, file_limit: 200};
  value.contexts = {};
  await start(page, {data: {...data, shell: {...data.shell, pages: true}}});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(value)}\n\n`}));
  const asked: any[] = [];
  await page.route('https://app.test/chat/files', route => {
    const body = route.request().postDataJSON(); asked.push(body);
    if (body.name === 'old.md') return route.fulfill({status: 404, body: ''});
    return route.fulfill({contentType: 'application/octet-stream', headers: {'X-File-Type': 'text/html', 'X-File-Name': 'page.html'},
      body: '<p id="x">Hello</p><script>parent.document.title="ran"</script><form><input></form>'});
  });
  await openRoom(page);
  const post = page.locator('.room-post.bot');
  await post.getByRole('button', {name: '📄 page.html'}).click();
  // Owner, 2026-11-13: an HTML file with scripts runs at once in a room too, in the run frame,
  // whose opaque origin cannot reach the room page.
  const frame = post.locator('iframe.file-preview-frame');
  await expect(frame).toHaveAttribute('sandbox', 'allow-scripts');
  await expect(frame).toHaveAttribute('src', '/files/run-frame/');
  await expect(post).toContainText('This page runs with no network access, but it can still send its data to another address.');
  expect(await page.title()).not.toBe('ran');
  expect(asked[0]).toEqual({room: '50000000-0000-4000-8000-000000000001', name: 'page.html', post: 'p2'});
  // A name no longer in the folder asks nothing.
  await post.getByRole('button', {name: '📄 gone.txt'}).click();
  await expect(post).toContainText('gone.txt is no longer in the room folder.');
  // A file changed after the post says so; one the edge refuses is not shown.
  await post.getByRole('button', {name: '📄 old.md'}).click();
  await expect(post).toContainText('The folder copy changed after this post.');
  await expect(post).toContainText('This file is no longer in the room.');
  expect(asked.map(item => item.name)).toEqual(['page.html', 'old.md']);
});

// ADR 0178 step 9: the phone forms at 390 × 800, with no page scroll sideways and targets of 44 px or more.
const PHONE = {width: 390, height: 800};
async function noSidewaysScroll(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(PHONE.width);
}
async function tall(locator: ReturnType<Page['locator']>) {
  for (const item of await locator.all()) if (await item.isVisible()) expect((await item.boundingBox())!.height).toBeGreaterThanOrEqual(44);
}

test('ADR 0178 test 26 on a phone: no animation runs under prefers-reduced-motion', async ({page}) => {
  await page.setViewportSize(PHONE);
  await page.emulateMedia({reducedMotion: 'reduce'});
  await start(page, {hash: '#conversation=' + conversation,
    chat: action => action === 'history_page' ? {json: {turns: stateTurns(), next_before: null}} : undefined});
  await expect(page.locator('.run-status-dot')).toHaveCount(1);
  await page.getByRole('navigation', {name: 'Sections'}).getByRole('button', {name: 'More'}).click();
  await expect(page.getByRole('dialog', {name: 'More'})).toBeVisible();
  const moving = await page.evaluate(() => ({
    animations: document.getAnimations().length,
    named: [...document.querySelectorAll('*')].filter(element => getComputedStyle(element).animationName !== 'none').map(element => element.className),
  }));
  expect(moving).toEqual({animations: 0, named: []});
  await noSidewaysScroll(page);
});

// Console v2: the rail dot follows the open bot's running turn, and the context column says what activity viewers see.
/* A Files edge that accepts only the current runtime CSRF token, as after a new sign-in. */
async function signInFiles(page: Page, edge: {token: string; state: string}) {
  const statuses: string[] = [];
  await page.route('**/workspace/files/**', route => {
    const operation = new URL(route.request().url()).pathname.split('/').at(-1)!;
    const token = route.request().headers()['x-csrftoken'];
    if (operation === 'status') statuses.push(token);
    if (token !== edge.token) return route.fulfill({status: 403, contentType: 'text/plain', body: '403: Forbidden'});
    if (operation === 'status') return route.fulfill({json: {state: edge.state, generation: edge.state === 'awake' ? 3 : null, upload: false, manage: false}});
    if (operation === 'list') return route.fulfill({json: {generation: 3, revision: vmRevision, entries: [vmEntry('notes.md')], next: null}});
    return route.fulfill({status: 404, json: {}});
  });
  return statuses;
}
/* Keep network completion in real time while polling time advances only in explicit steps. */
const COMPUTER_CLOCK_REQUESTS = ['/workspace/files/status', '/workspace/files/start', '/desktop/authorize'];
/* Run the page clock in steps until the condition holds, so chained requests and timers both advance. */
async function runUntil(page: Page, condition: () => Promise<boolean> | boolean, timeout = 20_000, step = 500) {
  await expect.poll(async () => {await page.clock.runFor(step); return await condition();}, {timeout, intervals: [50]}).toBe(true);
}
/* Make the page hidden or visible again, as a background tab is. */
async function setHidden(page: Page, hidden: boolean) {
  await page.evaluate(value => {
    Object.defineProperty(document, 'hidden', {configurable: true, get: () => value});
    Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => value ? 'hidden' : 'visible'});
    document.dispatchEvent(new Event('visibilitychange'));
  }, hidden);
}

/* The owner (2026-10-21): the home listing retries a transient failure by itself after 1, 3 and
 * 8 seconds, reading the status first. Only then does a plain error with Retry show. */
function filesConsole(page: Page) {
  const logs: string[] = [];
  page.on('console', message => {if (message.text().startsWith('Files:')) logs.push(message.text());});
  return logs;
}

/* A synthetic upload route that records each upload and adds it to its folder listing. */
async function vmUploads(page: Page, folders: Record<string, ReturnType<typeof vmEntry>[]>,
                         fail: (path: string) => boolean = () => false) {
  const uploads: {path: string; data: string}[] = [];
  await page.route('**/workspace/files/upload', async route => {
    expect(route.request().headers()['x-csrftoken']).toBe('runtime-files-csrf');
    expect(route.request().headers()['x-workspace-generation']).toBe('3');
    expect(route.request().headers()['content-type']).toBe('application/octet-stream');
    const path = decodeURIComponent(route.request().headers()['x-workspace-path']), data = route.request().postDataBuffer()!.toString();
    uploads.push({path, data});
    if (fail(path)) return route.fulfill({status: 404});
    const folder = path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '';
    folders[folder].push(vmEntry(path.split('/').at(-1)!, 'file', data.length));
    await route.fulfill({json: {generation: 3, size: data.length, sha256: 'a'.repeat(64)}});
  });
  return uploads;
}
async function chooseFiles(page: Page, explorer: import('@playwright/test').Locator, folder: string, ...files: {name: string; mimeType: string; buffer: Buffer}[]) {
  const chooser = page.waitForEvent('filechooser');
  await explorer.getByRole('button', {name: `Upload files to ~/${folder}`, exact: true}).click();
  await (await chooser).setFiles(files);
}
/* Files dragged from the device: a DataTransfer that holds synthetic files. */
async function dragFiles(page: Page, target: import('@playwright/test').Locator, files: {name: string; text: string}[], drop = true) {
  const transfer = await page.evaluateHandle(items => {
    const value = new DataTransfer();
    for (const item of items) value.items.add(new File([item.text], item.name, {type: 'text/plain'}));
    return value;
  }, files);
  await target.dispatchEvent('dragenter', {dataTransfer: transfer});
  await target.dispatchEvent('dragover', {dataTransfer: transfer});
  if (drop) await target.dispatchEvent('drop', {dataTransfer: transfer});
}

/* ADR 0188: a synthetic guest for new folders, moves, and the trash. Every change is recorded. */
type VmFolders = Record<string, ReturnType<typeof vmEntry>[]>;
async function vmManage(page: Page, folders: VmFolders, fail: (route: string, body: any) => Parameters<import('@playwright/test').Route['fulfill']>[0] | undefined | Promise<Parameters<import('@playwright/test').Route['fulfill']>[0] | undefined> = () => undefined) {
  const changes: {route: string; body: any}[] = [];
  const trash: {id: string; path: string; kind: string; items: number; size: number; trashed_ns: number; entry: ReturnType<typeof vmEntry>; tree: VmFolders}[] = [];
  const parent = (path: string) => path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '';
  const leaf = (path: string) => path.split('/').at(-1)!;
  const find = (path: string) => folders[parent(path)]?.find(entry => entry.name === leaf(path));
  const subtree = (path: string) => Object.fromEntries(Object.entries(folders).filter(([key]) => key === path || key.startsWith(path + '/')));
  const take = (path: string) => {
    const tree = subtree(path);
    for (const key of Object.keys(tree)) delete folders[key];
    folders[parent(path)] = folders[parent(path)].filter(entry => entry.name !== leaf(path));
    return tree;
  };
  const put = (path: string, entry: ReturnType<typeof vmEntry>, tree: VmFolders, from: string) => {
    folders[parent(path)].push({...entry, name: leaf(path)});
    for (const [key, entries] of Object.entries(tree)) folders[path + key.slice(from.length)] = entries;
  };
  let serial = 0;
  await page.route(/\/workspace\/files\/(mkdir|move|trash|trash-list|restore|purge|empty)$/, async route => {
    const name = new URL(route.request().url()).pathname.split('/').at(-1)!, body = route.request().postDataJSON();
    expect(route.request().headers()['x-csrftoken']).toBe('runtime-files-csrf');
    expect(body.generation).toBe(3);
    changes.push({route: name, body});
    const failed = await fail(name, body);
    if (failed) return route.fulfill(failed).catch(() => {});
    const refuse = (error: string) => route.fulfill({status: 422, json: {error}});
    if (name === 'mkdir') {
      if (!folders[parent(body.path)]) return refuse('not-found');
      if (find(body.path)) return refuse('exists');
      folders[parent(body.path)].push(vmEntry(leaf(body.path), 'directory'));
      folders[body.path] = [];
      return route.fulfill({json: {generation: 3}});
    }
    if (name === 'move') {
      const entry = find(body.path);
      if (!entry || !folders[parent(body.destination)]) return refuse('not-found');
      if (find(body.destination)) return refuse('exists');
      put(body.destination, entry, take(body.path), body.path);
      return route.fulfill({json: {generation: 3}});
    }
    if (name === 'trash') {
      const entry = find(body.path);
      if (!entry) return refuse('not-found');
      const tree = take(body.path), id = String(++serial).padStart(32, '0');
      const items = Object.entries(tree).reduce((sum, [, entries]) => sum + entries.length, 0);
      trash.unshift({id, path: body.path, kind: entry.kind, items, size: entry.size, trashed_ns: 1700000000000000000 + serial, entry, tree});
      return route.fulfill({json: {generation: 3, id, items}});
    }
    if (name === 'trash-list') return route.fulfill({json: {generation: 3, more: false,
      entries: trash.map(({id, path, kind, items, size, trashed_ns}) => ({id, path, kind, items, size, trashed_ns}))}});
    if (name === 'restore') {
      const index = trash.findIndex(item => item.id === body.id);
      if (index < 0) return refuse('not-found');
      const item = trash[index];
      if (find(item.path)) return refuse('exists');
      put(item.path, item.entry, item.tree, item.path);
      trash.splice(index, 1);
      return route.fulfill({json: {generation: 3, path: item.path}});
    }
    if (name === 'purge') {
      const index = trash.findIndex(item => item.id === body.id);
      if (index < 0) return refuse('not-found');
      trash.splice(index, 1);
      return route.fulfill({json: {generation: 3, removed: 1, remaining: 0}});
    }
    const removed = trash.splice(0).length;
    return route.fulfill({json: {generation: 3, removed, remaining: 0}});
  });
  return {changes, trash};
}
const manageFolders = (): VmFolders => ({'': [vmEntry('Docs', 'directory'), vmEntry('Reports', 'directory'), vmEntry('a.txt'), vmEntry('notes.md')],
  'Docs': [vmEntry('one.txt'), vmEntry('Inner', 'directory')], 'Docs/Inner': [], 'Reports': []});

/* ADR 0188 amendment (owner, 2026-10-21): Move to Trash asks first unless the member chose "Don't ask again".
 * The choice is the member's server preference, so the fake bootstrap serves what the page saved. */
async function askingFiles(page: Page, {ask = true} = {}) {
  const data = bootstrap();
  data.member.appearance.confirm_trash = ask;
  const saved: boolean[] = [];
  await page.route('**/account/files-preferences', async route => {
    expect(route.request().method()).toBe('POST');
    expect(route.request().headers()['x-csrftoken']).toBe('page-csrf');
    const body = route.request().postDataJSON();
    expect(Object.keys(body)).toEqual(['confirm_trash']);
    saved.push(body.confirm_trash);
    data.member.appearance.confirm_trash = body.confirm_trash;
    return route.fulfill({json: {confirm_trash: body.confirm_trash}});
  });
  return {data, saved};
}
async function reopen(page: Page, hash: string) {
  await page.goto('about:blank');
  await page.goto('https://app.test/' + hash);
  await page.addStyleTag({content: asset('home.css')});
  await page.addStyleTag({content: asset('appearance.css')});
  await page.addScriptTag({content: asset('chat-assets/' + bundle)});
  await page.addScriptTag({content: asset('app.js')});
}

/* Counts React component renders through the DevTools hook and timer callbacks, for the idle-page test. */
async function countIdleWork(page: Page) {
  await page.addInitScript(() => {
    const w = window as any, seen = new WeakMap<object, [unknown, unknown]>();
    w.idleWork = {renders: {} as Record<string, number>, timers: 0};
    const setTimer = window.setTimeout, setRepeat = window.setInterval;
    const counted = (callback: unknown) => (...args: unknown[]) => { w.idleWork.timers++; if (typeof callback === 'function') callback(...args); };
    (window as any).setTimeout = (callback: unknown, ms?: number, ...args: unknown[]) => setTimer(counted(callback), ms, ...args);
    (window as any).setInterval = (callback: unknown, ms?: number, ...args: unknown[]) => setRepeat(counted(callback), ms, ...args);
    // The bundle is minified, so a component is named by the id or class of the first element it draws.
    const label = (fiber: any): string => {
      for (let node = fiber.child; node; node = node.child) if (node.tag === 5) return node.memoizedProps.id || node.memoizedProps.className || node.type;
      return 'none';
    };
    // A component rendered when its props or hook state changed since the last commit.
    const walk = (fiber: any) => {
      for (let node = fiber; node; node = node.sibling) {
        if ([0, 1, 11, 14, 15].includes(node.tag)) {
          const key = seen.has(node) || !node.alternate ? node : node.alternate;
          const last = seen.get(key);
          if (!last || last[0] !== node.memoizedProps || last[1] !== node.memoizedState) {
            const name = label(node);
            w.idleWork.renders[name] = (w.idleWork.renders[name] || 0) + 1;
          }
          seen.set(key, [node.memoizedProps, node.memoizedState]);
        }
        if (node.child) walk(node.child);
      }
    };
    w.__REACT_DEVTOOLS_GLOBAL_HOOK__ = {supportsFiber: true, renderers: new Map(), inject: () => 1, checkDCE() {},
      onCommitFiberRoot(_id: number, root: any) { walk(root.current.child); }, onCommitFiberUnmount() {}, onPostCommitFiberRoot() {}};
  });
  return {
    reset: () => page.evaluate(() => { (window as any).idleWork = {renders: {}, timers: 0}; }),
    read: () => page.evaluate(() => {
      const work = (window as any).idleWork as {renders: Record<string, number>; timers: number};
      return {...work, total: Object.values(work.renders).reduce((sum, value) => sum + value, 0)};
    }),
  };
}

// An idle page drew about 8 components and ran six one-second timers each second: the clock,
// LIVE, and the cards of the hidden Connections and Computers panels.
// One shared clock now ticks once a second, and no idle component renders on it.
test('an idle page renders nothing on the shared clock and pauses while hidden', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const settle = await pendingFixtureReads(page);
  await page.clock.install({time: new Date('2026-10-18T13:05:30Z')});
  await page.clock.pauseAt(new Date('2026-10-18T13:06:00Z'));
  const work = await countIdleWork(page);
  await start(page, {hash: '#conversation=' + conversation});
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  // Let fixture replies land before each step. Otherwise a slow reply can outlast a page deadline on
  // the fake clock alone, for example the five-second bootstrap probe, and the page then draws a
  // connection warning that a real tab never shows.
  await stepRequestClock(page, 10_000, {settle});
  await work.reset();
  await stepRequestClock(page, 30_000, {settle});
  const idle = await work.read();
  test.info().annotations.push({type: 'idle work in 30 s', description: JSON.stringify(idle)});
  // Before the shared clock: about 235 renders and 220 timer callbacks in 30 s.
  expect(idle.total).toBeLessThanOrEqual(10);
  expect(idle.timers).toBeLessThanOrEqual(90);
  // A hidden tab stops the tick.
  await page.evaluate(() => {
    Object.defineProperty(document, 'hidden', {configurable: true, get: () => true});
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await work.reset();
  await runIdle(page, 10_000);
  expect((await work.read()).total).toBe(0);
});
for (const width of [375, 1440]) {
  test(`Model administration explains multiple models and opens group choices at ${width}px`, async ({page}) => {
    await page.setViewportSize({width, height: 900});
    const data = bootstrap();
    Object.assign(data.shell, {company_tabs: ['models', 'groups'], company_tab: 'models', models_current_label: 'Team Qwen'});
    const base = {local_model: '', endpoint: '', disabled: false, warning: '', source: 'Registered models', transport: 'endpoint'};
    Object.assign(data.snapshots, {
      models: {selected: 'endpoint:qwen', action: '/company/model-selection', choices: [
        {...base, id: 'endpoint:qwen', label: 'Team Qwen', endpoint: 'qwen'},
        {...base, id: 'endpoint:gemma', label: 'Team Gemma', endpoint: 'gemma'},
      ]},
      model_setup: {task: 'choose', endpoints: [], keys: {}, credentials: {}, can_register_keys: false,
        kinds: [], bounds: {context: [4096, 262144], output: [128, 4096]}},
    });
    Object.assign(data.snapshots.groups, {can_manage_models: true, model_choices: [
      {key: 'endpoint:qwen', label: 'Team Qwen'}, {key: 'endpoint:gemma', label: 'Team Gemma'},
    ]});
    const writes: string[] = [];
    page.on('request', request => {if (request.method() === 'POST') writes.push(new URL(request.url()).pathname);});
    await start(page, {data, hash: '#drawer=settings&tab=models'});
    const models = page.locator('#settings-models-tab');
    await expect(models.getByText('Register multiple models here.', {exact: false})).toBeVisible();
    await expect(models.locator('#model-box-default > details > summary')).toContainText('Team Qwen');
    await expect(models.locator('.connector-group')).toHaveText(['Company default', 'Models']);
    await expect(models.locator('.connector > details[open]')).toHaveCount(0);
    for (const box of await models.locator('.connector > details > summary').all()) {
      const {x, width: wide} = (await box.boundingBox())!;
      expect(x).toBeGreaterThanOrEqual(0);
      expect(x + wide).toBeLessThanOrEqual(width);
    }
    await models.locator('#model-box-default > details > summary').click();
    const select = models.getByRole('combobox', {name: 'Company default model'});
    await expect(select.locator('option')).toHaveCount(2);
    await expect(select).toHaveValue('endpoint:qwen');
    await expect(models.getByRole('button', {name: 'Save company default'})).toBeDisabled();
    await models.getByRole('button', {name: 'Set group model choices'}).click();
    await expect(page.getByRole('heading', {name: 'Groups', exact: true})).toBeVisible();
    await page.locator('.group-item').filter({hasText: 'Engineering'}).click();
    const group = page.locator('#group-group-1');
    await expect(group.getByText('With inheritance, members can choose any company model for each agent.', {exact: false})).toBeVisible();
    await group.getByLabel('Inherit the company model catalog').uncheck();
    await group.getByLabel('Team Qwen', {exact: true}).check();
    await group.getByLabel('Team Gemma', {exact: true}).check();
    await expect(group.getByLabel('Team Qwen', {exact: true})).toBeChecked();
    await expect(group.getByLabel('Team Gemma', {exact: true})).toBeChecked();
    expect(writes.filter(path => path.startsWith('/company/'))).toEqual([]);
    expect(await page.locator('#settings').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  });
}

// The standalone shell does not load the template's font stylesheet.
// Embed only the bundled fonts needed by these typography checks.
async function sidebarFont(page: Page, style: string) {
  if (style === 'system') return;
  const family = style === 'standard' ? 'Console Sans' : 'Console Plex';
  const prefix = style === 'standard' ? 'noto-sans' : 'plex-sans-condensed';
  const sources = [400, 500].map(weight => {
    const fileWeight = style === 'standard' && weight === 500 ? 600 : weight;
    return {weight, data: readFileSync(resolve(root, `tenancy/static/tenancy/operator-fonts/${prefix}-${fileWeight}.ttf`)).toString('base64')};
  });
  expect(await page.evaluate(async ({family, sources}) => {
    const loaded = await Promise.all(sources.map(async ({weight, data}) => {
      const face = new FontFace(family, `url(data:font/ttf;base64,${data})`, {weight: String(weight)});
      await face.load(); document.fonts.add(face);
      return face.status === 'loaded';
    }));
    await document.fonts.ready;
    return loaded.every(Boolean);
  }, {family, sources})).toBe(true);
}

// Preserve the console palette and the existing action contracts.
test('bot sidebar keyboard menu does not select another bot, and Past conversations reopens one', async ({page}) => {
  const other = '30000000-0000-4000-8000-000000000194';
  let openedBot = bot;
  // Owner, 2026-11-03: an agent's earlier conversation, listed and reopened from its menu.
  const past = '20000000-0000-4000-8000-000000000699';
  const lists: unknown[] = [], reopens: unknown[] = [];
  // The member saved Research above the default bot; an identifier of a removed bot is ignored.
  const data = bootstrap();
  data.member.appearance.bot_order = ['30000000-0000-4000-8000-000000000600', other, bot];
  await start(page, {data, chat: (action, body) => {
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: other, name: 'Research'}]};
    if (action === 'ensure' && body.bot) openedBot = body.bot;
    if (action === 'conversation_bot') return {json: {bot: openedBot, bot_version: openedBot, name: openedBot === bot ? 'Assistant' : 'Research'}};
    if (action === 'past_conversations') { lists.push(body); return {json: {conversations: [{conversation: past, title: 'Budget plan', renamed: false, turns: 3, updated: 1_800_000_000}], next_before: null}}; }
    if (action === 'reopen_conversation') { reopens.push(body); return {json: past}; }
    if (action === 'history_page' && body.conversation === past) return {json: {turns: [], next_before: null}};
    return undefined;
  }});
  const selected = page.locator(`#bot-list [data-bot="${bot}"]`);
  await expect(selected).toHaveAttribute('aria-pressed', 'true');
  await sidebarFont(page, 'condensed');
  const trigger = page.getByRole('button', {name: 'Actions for Research', exact: true});
  await trigger.focus();
  await expect(trigger).toHaveCSS('opacity', '1');
  await trigger.press('ArrowDown');
  const menu = page.getByRole('menu', {name: 'Actions for Research'});
  await expect(menu.getByRole('menuitem', {name: 'Edit agent', exact: true})).toBeFocused();
  await menu.press('End');
  await expect(menu.getByRole('menuitem', {name: 'Delete agent…'})).toBeFocused();
  await menu.press('Home');
  await menu.press('ArrowUp');
  await expect(menu.getByRole('menuitem', {name: 'Delete agent…'})).toBeFocused();
  await menu.press('Escape');
  await expect(menu).toHaveCount(0);
  await expect(trigger).toBeFocused();
  await trigger.press('ArrowUp');
  await expect(menu.getByRole('menuitem', {name: 'Delete agent…'})).toBeFocused();
  await menu.press('Escape');
  await expect(selected).toHaveAttribute('aria-pressed', 'true');
  // The member places a bot with Move up in its menu or by drag and drop; the page saves the whole order.
  const saved: string[][] = [];
  await page.route('**/account/bot-order', async route => {
    expect(route.request().headers()['x-csrftoken']).toBe('page-csrf');
    saved.push(route.request().postDataJSON().bot_order);
    return route.fulfill({json: route.request().postDataJSON()});
  });
  const names = page.locator('#bot-list .bot-title');
  await expect(names).toHaveText(['Research', 'Assistant']);
  await trigger.click();
  await expect(menu.getByRole('menuitem')).toHaveText(['Edit agent', 'Routines', 'Skills', 'Move down', 'Delete agent…']);
  await menu.getByRole('menuitem', {name: 'Move down'}).click();
  await expect(names).toHaveText(['Assistant', 'Research']);
  await expect(trigger).toBeFocused();
  await expect(page.locator('#bot-list [role="status"]')).toHaveText('Research moved to position 2 of 2.');
  await page.locator(`#bot-list li:has([data-bot="${other}"])`).dragTo(page.locator(`#bot-list li:has([data-bot="${bot}"])`), {targetPosition: {x: 40, y: 4}});
  await expect(names).toHaveText(['Research', 'Assistant']);
  expect(saved).toEqual([[bot, other], [other, bot]]);
  await expect(selected).toHaveAttribute('aria-pressed', 'true');
  const search = await openRailSearch(page);
  await search.fill('research');
  await expect(page.locator('#rail-search-modal .morphing-search-item')).toHaveCount(1);
  await expect(page.locator('#rail-search-modal .morphing-search-title')).toHaveText('Research');
  await search.press('Escape');
  await expect(page.locator('#rail-search-modal')).toBeHidden();
  await page.locator(`#bot-list [data-bot="${other}"]`).click();
  await expect(page.locator(`#bot-list [data-bot="${other}"]`)).toHaveAttribute('aria-pressed', 'true');
  // Past conversations lives in Agent settings -> Conversation; Reopen closes both dialogs and opens it.
  await trigger.click();
  await menu.getByRole('menuitem', {name: 'Edit agent', exact: true}).click();
  const conv = page.locator('#chat-bot-edit .bot-conversation-section');
  await expect(conv).toBeVisible();
  await conv.getByRole('button', {name: 'Past conversations…'}).click();
  const dialog = page.getByRole('dialog', {name: 'Past conversations with Research'});
  await expect(dialog.getByRole('listitem')).toHaveText([/Budget plan.*3 messages.*Reopen/]);
  expect(lists).toEqual([{bot: other}]);
  await dialog.getByRole('button', {name: 'Reopen'}).click();
  await expect(dialog).toBeHidden();
  await expect(page.locator('#agent-settings')).toBeHidden();
  expect(reopens).toEqual([{conversation: past}]);
  await expect(page.locator('#chat-history')).toHaveAttribute('data-conversation', past);
  // /resume opens the same list for the open agent.
  await typeAndSend(page, '/resume');
  await expect(dialog.getByRole('listitem')).toHaveCount(1);
  expect(lists).toEqual([{bot: other}, {bot: other}]);
  await dialog.getByRole('button', {name: 'Close'}).click();
  await expect(dialog).toBeHidden();
});

test('bot sidebar reset and delete retain confirmation and unsaved instructions', async ({page}) => {
  const writes: string[] = [];
  await start(page, {chat: action => {
    if (action === 'bots') return {json: [{id: bot, name: 'Research', instructions: 'Original instructions'}]};
    if (action === 'create' || action === 'bot_delete') writes.push(action);
    return undefined;
  }});
  await expect(page.locator(`#bot-list [data-bot="${bot}"]`)).toHaveAttribute('aria-pressed', 'true');
  const trigger = page.getByRole('button', {name: 'Actions for Research', exact: true});
  await trigger.click();
  await page.getByRole('menuitem', {name: 'Edit agent', exact: true}).click();
  const editor = page.locator('#chat-bot-edit');
  await editor.getByRole('textbox', {name: 'Agent instructions'}).fill('Unsaved instructions');
  // New conversation lives inside Agent settings (not the rail ⋯ menu).
  await expect(editor.getByRole('button', {name: 'New conversation', exact: true})).toBeVisible();
  await editor.getByRole('button', {name: 'New conversation', exact: true}).click();
  const resetConfirm = editor.getByRole('group', {name: 'Confirm', exact: true});
  await expect(resetConfirm).toContainText('Start a new conversation with Research?');
  await expect(resetConfirm.getByRole('button').first()).toBeFocused();
  await resetConfirm.getByRole('button', {name: 'Keep conversation'}).click();
  await expect(editor.getByRole('textbox', {name: 'Agent instructions'})).toHaveValue('Unsaved instructions');
  // Rail menu no longer has Reset context…, and Delete agent… opens its modal confirmation.
  await page.keyboard.press('Escape');
  await expect(page.locator('#agent-settings')).toBeHidden();
  await trigger.click();
  await expect(page.getByRole('menuitem', {name: 'Reset context…'})).toHaveCount(0);
  await page.getByRole('menuitem', {name: 'Delete agent…', exact: true}).click();
  const confirm = page.getByRole('dialog', {name: 'Delete Research?'});
  await expect(confirm).toContainText('Delete Research?');
  await expect(confirm.getByRole('button').first()).toBeFocused();
  await confirm.getByRole('button', {name: 'Keep agent'}).click();
  await expect(editor.getByRole('textbox', {name: 'Agent instructions'})).toHaveValue('Unsaved instructions');
  expect(writes).toEqual([]);
  await page.locator('#agent-settings .agent-modal-close').click();
  await expect(page.locator('#agent-settings')).toBeHidden();
  await trigger.click();
  await page.getByRole('menuitem', {name: 'Delete agent…'}).click();
  // The owner (2026-11-10): a deleted agent's model pick is cleared, so it holds no place.
  const forgets: unknown[] = [];
  await page.route('https://app.test/account/model/api/**', route => {
    if (route.request().method() === 'POST') forgets.push(route.request().postDataJSON());
    return route.fallback();
  });
  await page.getByRole('dialog', {name: 'Delete Research?'}).getByRole('button', {name: 'Delete agent', exact: true}).click();
  await expect.poll(() => writes).toEqual(['bot_delete']);
  await expect.poll(() => forgets).toEqual([{bot, forget: true}]);
});

test('bot sidebar phone menus preserve navigation and shared/default action limits', async ({page}) => {
  await page.setViewportSize({width: 375, height: 812});
  const data = bootstrap();
  Object.assign(data.member.appearance, {text_size: 140, font: 'standard'});
  const shared = '30000000-0000-4000-8000-000000000195';
  await start(page, {data, chat: action => action === 'bots' ? {json: [{id: bot, name: 'Assistant', default: true}, {id: shared, name: 'Shared research', shared: true, owner: 'another-member'}]} : undefined});
  await expect(page.locator(`#bot-list [data-bot="${bot}"]`)).toHaveAttribute('aria-pressed', 'true');
  await sidebarFont(page, 'standard');
  await page.locator('#phone-tabs').getByRole('button', {name: 'Agents', exact: true}).click();
  const sheet = page.locator('#mobile-navigation');
  const trigger = sheet.getByRole('button', {name: 'Actions for Shared research', exact: true});
  await expect(trigger).toHaveCSS('opacity', '1');
  expect((await trigger.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  for (const name of ['Shared research', 'Assistant']) {
    await sheet.getByRole('button', {name: `Actions for ${name}`, exact: true}).click();
    const menu = sheet.getByRole('menu', {name: `Actions for ${name}`});
    await expect(menu).toBeVisible();
    await expect(menu.getByRole('menuitem', {name: 'View agent'})).toBeVisible();
    await expect(menu.getByRole('menuitem', {name: 'Delete agent…'})).toHaveCount(0);
    const bounds = await menu.boundingBox();
    expect(bounds!.x).toBeGreaterThanOrEqual(0);
    expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(375);
    await menu.press('Escape');
    await expect(sheet).toBeVisible();
  }
  await trigger.press('ArrowDown');
  const sharedMenu = sheet.getByRole('menu', {name: 'Actions for Shared research'});
  await sharedMenu.press('Tab');
  await expect(sharedMenu).toHaveCount(0);
  // A phone has no menu fold control, so Tab reaches the first menu link.
  await expect(sheet.locator('#rail-menu .rail-link').first()).toBeFocused();
  await trigger.press('ArrowDown');
  await sharedMenu.press('Shift+Tab');
  await expect(sheet.locator(`#bot-list [data-bot="${shared}"]`)).toBeFocused();
  await trigger.click();
  await sheet.getByRole('menuitem', {name: 'View agent'}).click();
  await expect(sheet).not.toBeVisible();
  await expect(page.locator('#chat-bot-edit').getByText('Shared with you', {exact: true})).toBeVisible();
  await expect(page.locator('#chat-bot-edit').getByRole('textbox', {name: 'Agent name'})).toHaveCount(0);
});

test('agent sidebar keeps styling, contrast, text preferences, and long names across every scheme', async ({page}) => {
  const longName = 'Customer Research and Competitive Intelligence';
  const data = bootstrap();
  Object.assign(data.member.appearance, {theme: SCHEMES[0][0], text_size: 140, font: 'standard'});
  await page.setViewportSize({width: 1000, height: 900});
  await start(page, {data, chat: action => action === 'bots' ? {json: [{id: bot, name: longName}, {id: '30000000-0000-4000-8000-000000000196', name: 'Assistant', default: true}]} : undefined});
  await sidebarFont(page, 'standard');
  const row = page.locator('#bot-list .bot-rail-row').first(), select = row.locator('.bot-item');
  await expect(select).toHaveAccessibleName(longName);
  await select.focus();
  await expect(page.getByRole('tooltip')).toHaveText(longName);
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const geometry = await row.evaluate(element => {
      const title = element.querySelector<HTMLElement>('.bot-title')!, menu = element.querySelector<HTMLElement>('.bot-row-actions')!, avatar = element.querySelector<HTMLElement>('.avatar')!;
      const edge = element.getBoundingClientRect(), text = title.getBoundingClientRect(), actions = menu.getBoundingClientRect();
      return {height: edge.height, titleInside: text.right <= actions.left, actionsInside: actions.right <= edge.right,
        truncated: title.scrollWidth > title.clientWidth, avatarVisible: avatar.getBoundingClientRect().width > 0, overflow: document.documentElement.scrollWidth > innerWidth};
    });
    expect(geometry, theme).toMatchObject({titleInside: true, actionsInside: true, truncated: true, avatarVisible: true, overflow: false});
    expect(geometry.height, theme).toBeGreaterThanOrEqual(44);
    const contrast = await row.evaluate(element => {
      const canvas = document.createElement('canvas'), context = canvas.getContext('2d')!;
      const luminance = (color: string) => {
        context.clearRect(0, 0, 1, 1); context.fillStyle = color; context.fillRect(0, 0, 1, 1);
        const channels = [...context.getImageData(0, 0, 1, 1).data].slice(0, 3).map(v => v / 255).map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
        return channels.reduce((sum, v, i) => sum + v * [.2126, .7152, .0722][i], 0);
      };
      const ratio = (foreground: string, background: string) => {const [lo, hi] = [luminance(foreground), luminance(background)].sort((a, b) => a - b); return (hi + .05) / (lo + .05);};
      const backdrop = (target: Element) => {
        const colors: string[] = [];
        for (let node: Element | null = target; node; node = node.parentElement) colors.unshift(getComputedStyle(node).backgroundColor);
        context.clearRect(0, 0, 1, 1); context.fillStyle = '#fff'; context.fillRect(0, 0, 1, 1);
        for (const color of colors) { context.fillStyle = color; context.fillRect(0, 0, 1, 1); }
        return `rgb(${[...context.getImageData(0, 0, 1, 1).data].slice(0, 3).join(',')})`;
      };
      const buttonElement = element.querySelector('.bot-item')!, avatarElement = element.querySelector('.avatar')!;
      const button = getComputedStyle(buttonElement), avatar = getComputedStyle(avatarElement), fill = backdrop(buttonElement);
      return {text: ratio(button.color, fill), focus: ratio(button.outlineColor, fill), avatar: ratio(avatar.color, backdrop(avatarElement))};
    });
    expect(contrast.text, theme).toBeGreaterThanOrEqual(4.5);
    expect(contrast.focus, theme).toBeGreaterThanOrEqual(3);
    expect(contrast.avatar, theme).toBeGreaterThanOrEqual(4.5);
  }
  const badge = page.locator('#bot-list .bot-tag');
  expect(await badge.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  await row.getByRole('button', {name: `Actions for ${longName}`, exact: true}).click();
  const menu = page.getByRole('menu', {name: `Actions for ${longName}`});
  await expect(menu).toBeVisible();
  const bounds = await menu.boundingBox();
  expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(page.viewportSize()!.width);
  expect(bounds!.y + bounds!.height).toBeLessThanOrEqual(900);
  await menu.press('Escape');
});

// Document frames use the space left by the pane's tools and notes, including after a resize.
for (const popout of [false, true]) test(`HTML and PDF fill ${popout ? 'a pop-out window' : 'a split pane'} at different text sizes`, async ({page}) => {
  await page.setViewportSize({width: 1600, height: 1050});
  await page.addInitScript(() => Object.defineProperty(navigator, 'pdfViewerEnabled', {get: () => true}));
  const calls = await vmFiles(page, {'': [vmEntry('page.html'), vmEntry('report.pdf'), vmEntry('deck.pptx')]}, {read: async body => ({body: body.path.endsWith('.html')
    ? '<h1>Preview sizing</h1><p>Synthetic document.</p>' : body.path.endsWith('.pptx') ? 'PK synthetic deck' : '%PDF-1.4\n%%EOF',
    headers: {'X-File-Type': body.path.endsWith('.html') ? 'text/html' : body.path.endsWith('.pptx')
      ? 'application/vnd.openxmlformats-officedocument.presentationml.presentation' : 'application/pdf', 'X-File-Name': body.path}})});
  await start(page, {files: true, hash: '#pane=files' + (popout ? '&popout=1' : '')});
  const files = page.locator(popout ? '#panes' : '#rail-files');
  for (const name of ['page.html', 'report.pdf', 'deck.pptx']) {
    await files.getByRole('treeitem', {name, exact: true}).click();
    const frame = page.locator('.files-preview iframe');
    await expect(frame).toBeVisible();
    // A deck shows the PDF that its computer renders, once for its bytes.
    if (name.endsWith('.pptx')) {
      await expect(page.locator('.files-foot')).toContainText('slides rendered as a PDF in your computer');
      expect(calls.filter(call => call.operation === 'render').map(call => call.body)).toEqual([{path: 'deck.pptx', generation: 3}]);
    }
    if (name.endsWith('.html')) await expect(frame).toHaveAttribute('sandbox', '');
    for (const [size, height] of [[90, 1050], [140, 760]]) {
      await page.evaluate(size => document.documentElement.dataset.textSize = String(size), size);
      await page.setViewportSize({width: 1600, height});
      const room = await page.locator('.files-preview').boundingBox();
      const preview = await frame.boundingBox();
      const note = await page.locator('.files-preview .file-preview-note,.files-preview .file-preview-pdf-actions').boundingBox();
      expect(preview!.height).toBeGreaterThan(room!.height - 110);
      expect(preview!.y + preview!.height).toBeLessThanOrEqual(room!.y + room!.height);
      expect(note!.y).toBeGreaterThanOrEqual(preview!.y + preview!.height - 1);
      expect(note!.y + note!.height).toBeLessThanOrEqual(room!.y + room!.height);
    }
    if (name.endsWith('.html') && process.env.LAYOUT_PROOF_DIR) await page.screenshot({path: resolve(process.env.LAYOUT_PROOF_DIR, popout ? 'html-popout.png' : 'html-split.png')});
    if (popout) {
      await page.getByRole('button', {name: /‹ Files/}).click();
    }
  }
});

// One saved presentation mode shared by the shell and mounted chat islands.
async function chooseInterface(page: Page, mode: 'Simple' | 'Full') {
  await openAccount(page);
  await page.locator('#account-row-appearance').click();
  const appearance = page.locator('#account-page-appearance');
  await appearance.getByRole('button', {name: mode, exact: true}).click();
  await expect(appearance.locator('p[role=status]')).toHaveText('Appearance saved.');
  await page.locator('#account .close').click();
}

test('Simple mode saves without replacing the conversation, draft, selection or Full panel state', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 1000});
  const data = bootstrap();
  await start(page, {data, hash: '#conversation=' + conversation});
  await page.route('https://app.test/account/appearance', route => {
    Object.assign(data.member.appearance, route.request().postDataJSON());
    return route.fulfill({json: route.request().postDataJSON()});
  });
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await page.locator('#chat-text').fill('Keep my exact draft');
  await page.locator('#chat-history').evaluate(element => (element as any).modeMarker = 'same viewport');
  await expect(page.locator('#panel')).toBeVisible();
  // One rounded send button style in both modes.
  await expect(page.locator('#send-chat')).toHaveCSS('border-radius', '8px');
  await chooseInterface(page, 'Simple');
  await expect(page.locator('#go-to')).toBeHidden();
  await expect(page.locator('#send-chat')).toHaveCSS('border-radius', '8px');
  await expect(page.locator('#bot-list .bot-item .avatar').first()).toHaveCSS('border-radius', '6px');
  await expect(page.locator('.rail-strip-button').first()).toHaveCSS('border-radius', '0px');
  await page.keyboard.press('Control+k');
  await expect(page.locator('#go-to-dialog')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('#go-to-dialog')).toBeHidden();
  await expect(page.locator('#panel')).toBeHidden();
  await expect(page.locator('#timeline')).toBeHidden();
  await expect(page.locator('#chat-text')).toHaveValue('Keep my exact draft');
  await expect(page.locator('#bot-list .bot-item.active')).toHaveAccessibleName('Assistant');
  expect(await page.locator('#chat-history').evaluate(element => (element as any).modeMarker)).toBe('same viewport');
  // The owner (2026-11-02): the agent pill over the chat opens the agent's panel; Routines is one of its tabs, not a menu entry.
  await expect(page.locator('#simple-routines-button')).toHaveCount(0);
  // The owner (2026-11-03): the header stays hidden even during a notice; the float's agent pill opens the panel.
  await expect(page.locator('.chat-head')).toBeHidden();
  await page.locator('#agent-pill').click();
  await expect(page.locator('#agent-settings')).toBeVisible();
  await expect(page.locator('#chat-bot-edit')).toBeVisible();
  await page.getByRole('tab', {name: 'Routines'}).click();
  await expect(page.locator('#chat-schedules')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('#agent-settings')).toBeHidden();
  // The owner (2026-11-02): the message field grows with its text and has no drag handle; the top bar chip opens the computer.
  await expect(page.locator('#chat-text')).toHaveCSS('resize', 'none');
  const short = (await page.locator('#chat-text').boundingBox())!.height;
  await page.locator('#chat-text').fill('Keep my exact draft\n2\n3\n4');
  await expect.poll(async () => (await page.locator('#chat-text').boundingBox())!.height).toBeGreaterThan(short);
  await page.locator('#chat-text').fill('Keep my exact draft');
  // The owner (2026-11-03): the computer chip rides in the agent's float, which a connection notice no longer hides;
  // the chip opens the computer.
  await expect(page.locator('.agent-float #computer-chip')).toBeVisible();
  await page.locator('#computer-chip').click();
  await expect(page.locator('#computer')).toBeVisible();
  await page.locator('#collapse-panel').click();
  // The owner (2026-11-02): Simple mode edits an agent from its row menu.
  await page.getByRole('button', {name: 'Actions for Assistant'}).click();
  await page.getByRole('menuitem', {name: /^(Edit|View) agent$/}).click();
  await expect(page.locator('#agent-settings')).toBeVisible();
  await expect(page.locator('#chat-bot-edit')).toBeVisible();
  const tabs = page.getByRole('tablist', {name: 'Agent settings'});
  await expect(tabs.getByRole('tab', {name: 'Edit agent'})).toHaveAttribute('aria-selected', 'true');
  // The modal tabs reach Skills and Routines too.
  await tabs.getByRole('tab', {name: 'Skills'}).click();
  await expect(page.locator('#chat-bot-skills')).toBeVisible();
  await expect(page.locator('#chat-bot-edit')).toBeHidden();
  await tabs.getByRole('tab', {name: 'Routines'}).click();
  await expect(page.locator('#chat-schedules')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('#agent-settings')).toBeHidden();
  await chooseInterface(page, 'Full');
  await expect(page.locator('#show-panel')).toHaveAttribute('aria-label', 'Agent settings');
  await expect(page.locator('#panel')).toBeVisible();
  await expect(page.locator('#go-to')).toBeVisible();
  await expect(page.locator('#chat-text')).toHaveValue('Keep my exact draft');
  await chooseInterface(page, 'Simple');
  await start(page, {data});
  await expect(page.locator('html')).toHaveAttribute('data-interface-mode', 'simple');
  await expect(page.locator('#go-to')).toBeHidden();
});

test('Simple mode keeps the model name and failed preference feedback visible', async ({page}) => {
  await page.route('https://app.test/account/model/api/**', route => route.fulfill({json: {bot, current: 'external', current_label: 'Company choice',
    default: 'external', choice: '', choice_dropped: false, choices: [{key: 'external', label: 'Company choice', rates: null}]}}));
  await start(page, {data: simpleBootstrap()});
  await expect(page.locator('.promptbar-model-btn')).toContainText('Company choice');
  await page.route('https://app.test/account/appearance', route => route.fulfill({status: 503, json: {}}));
  await openAppearance(page);
  await page.getByRole('button', {name: 'Full', exact: true}).click();
  await expect(page.getByRole('status').filter({hasText: 'Appearance could not be saved.'})).toBeVisible();
  await expect(page.locator('html')).toHaveAttribute('data-interface-mode', 'simple');
});

test('Simple mode keeps controls usable with large text across themes', async ({page}) => {
  const data = simpleBootstrap();
  Object.assign(data.member.appearance, {theme: 'graphite', text_size: 140, font: 'condensed'});
  await start(page, {data});
  for (const width of [1440, 390]) {
    await page.setViewportSize({width, height: 900});
    for (const theme of ['graphite', 'daylight', 'contrast'] as const) {
      await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
      await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
      await expect(page.locator('#chat-text')).toBeVisible();
      await expect(page.locator('#chat-composer').getByRole('button', {name: 'Send', exact: true})).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${theme} ${width}`).toBe(true);
    }
    if (width === 390) await page.locator('#open-navigation').click();
    await expect(page.locator('#new-bot')).toBeVisible();
    await expect(page.getByRole('button', {name: 'Search agents', exact: true})).toBeVisible();
    await expect(page.locator('#bot-list .bot-title')).toBeVisible();
    if (width === 390) await page.locator('#close-navigation').click();
  }
  await openAppearance(page);
  await expect(page.getByRole('button', {name: 'Full', exact: true})).toBeVisible();
});

test('Simple mode keeps failures, waiting and Stop visible while putting completed run statistics in Usage', async ({page}) => {
  const done = '10000000-0000-4000-8000-000000000001', active = '10000000-0000-4000-8000-000000000002';
  await start(page, {data: simpleBootstrap(), hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {turns: [
    {message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: done, text: 'Finished question', chunks: ['Recorded answer'], state: 'completed', outcome: 'completed',
      started_at: 1700000000, finished_at: 1700000004, actions: [{type: 'tool_call', round: 1, name: 'browser_navigate', origin: 'host-observed', text: '{}'}]},
    {message: '00000000-0000-4000-8000-000000000002', cursor: 2, run: active, text: 'Current question', chunks: [], state: 'admitted', outcome: 'incomplete', actions: []}],
    next_before: null}}
    : action === 'run_usage' ? {json: {schema: 1, runs: {[done]: {rounds: 1, input_tokens: 12000, output_tokens: 345, estimated_micro_usd: 2100, unpriced: false}}}} : undefined});
  const finished = page.locator('.chat-turn', {hasText: 'Finished question'});
  await expect(finished.locator('.toolchips-header')).toHaveText('1 tool call');
  await expect(finished.locator('.chat-turn-status')).toBeHidden();
  const current = page.locator('.chat-turn', {hasText: 'Current question'});
  await expect(current.getByRole('progressbar', {name: 'Working'})).toBeVisible();
  await expect(page.getByRole('button', {name: 'Stop', exact: true})).toHaveCount(1);
  await expect(page.locator('#chat-composer').getByRole('button', {name: 'Stop', exact: true})).toBeVisible();
  await page.route('https://app.test/account/appearance', route => route.fulfill({json: route.request().postDataJSON()}));
  await page.locator('#chat-text').fill('Draft for after this turn');
  await chooseInterface(page, 'Full');
  await chooseInterface(page, 'Simple');
  await expect(current.getByRole('progressbar', {name: 'Working'})).toBeVisible();
  await expect(page.getByRole('button', {name: 'Stop', exact: true})).toHaveCount(1);
  await expect(page.locator('#chat-composer').getByRole('button', {name: 'Stop', exact: true})).toBeVisible();
  await expect(page.locator('#chat-text')).toHaveValue('Draft for after this turn');
  await openAccount(page);
});

// Owner, 2026-11-11: Simple mode shows the Admin assistant in the agent list; an admin also reaches it from Admin.
for (const settings of [true, false]) test(`Simple mode shows the permitted administrative assistant in the agent list (settings=${settings})`, async ({page}) => {
  const data = simpleBootstrap();
  Object.assign(data.shell, {settings, admin_assistant: true});
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: []}}));
  await expect(page.locator('#admin-assistant-entry')).toBeVisible();
  await expect(page.locator('#bot-list')).toBeVisible();
  await expect(page.locator('#rail-menu').getByRole('button', {name: 'Admin assistant', exact: true})).toHaveCount(0);
  if (settings) {
    await page.locator('#settings-button').click();
    await page.locator('#simple-admin-assistant').click();
  } else await page.locator('#admin-assistant-entry').click();
  await expect(page.locator('#assistant-main')).toBeVisible();
  await page.locator('#bot-list .bot-item').click();
  await expect(page.locator('#assistant-main')).toBeHidden();
});

test('Simple mode keeps paused and failed turns actionable', async ({page}) => {
  await start(page, {data: simpleBootstrap(), hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {turns: [
    {message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: '10000000-0000-4000-8000-000000000001', text: 'Paused question', chunks: [], state: 'canceled', outcome: 'canceled', actions: [],
      failure: {code: 'turn-time-limit', message: 'This turn reached its time limit.'}},
    {message: '00000000-0000-4000-8000-000000000002', cursor: 2, run: '10000000-0000-4000-8000-000000000002', text: 'Failed question', chunks: [], state: 'retired', outcome: 'incomplete', actions: [],
      failure: {code: 'service-unavailable', message: 'The service did not answer. Try again.'}}], next_before: null}} : undefined});
  const paused = page.locator('.chat-turn', {hasText: 'Paused question'}), failed = page.locator('.chat-turn', {hasText: 'Failed question'});
  await expect(paused.locator('.chat-turn-status')).toBeVisible();
  await expect(paused.getByRole('button', {name: 'Continue', exact: true})).toBeVisible();
  await expect(failed.getByText('The service did not answer. Try again.', {exact: true})).toBeVisible();
  await expect(failed.getByRole('button', {name: 'Retry', exact: true})).toBeVisible();
});

test('Simple mode keeps room search available when its Bots heading is hidden', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const data = simpleBootstrap();
  Object.assign(data.shell, {rooms: true});
  await start(page, {data});
  await page.getByRole('navigation', {name: 'Rail views'}).getByRole('button', {name: 'Rooms', exact: true}).click();
  await expect(page.locator('#navigation-rail')).toHaveAttribute('data-view', 'rooms');
  const modal = page.locator('#rail-search-modal');
  await expect(modal).toBeHidden();
  await page.getByRole('button', {name: 'Search rooms', exact: true}).click();
  await expect(modal).toBeVisible();
  await expect(modal.locator('#bot-search')).toBeFocused();
  await expect(modal.locator('#bot-search')).toHaveAttribute('placeholder', 'Find a room…');
  await modal.locator('#bot-search').press('Escape');
  await expect(modal).toBeHidden();
  await expect(page.getByRole('button', {name: 'Search rooms', exact: true})).toBeFocused();
});

test('morphing rail search modal behaves identically in Full and Simple modes across Agents and Rooms', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const {data} = roomsFixture();
  await page.route('https://app.test/account/appearance', route => route.fulfill({json: route.request().postDataJSON()}));
  await start(page, {data});
  const nav = page.getByRole('navigation', {name: 'Rail views'});
  const modal = page.locator('#rail-search-modal');
  const box = modal.locator('#bot-search');
  for (const mode of ['full', 'simple'] as const) {
    if (mode === 'simple') await chooseInterface(page, 'Simple');
    await expect(page.locator('html')).toHaveAttribute('data-interface-mode', mode);
    for (const [view, tab, toggleName, placeholder, filterText] of [
      ['bots', 'Agents', 'Search agents', 'Find an agent or conversations…', 'ass'],
      ['rooms', 'Rooms', 'Search rooms', 'Find a room…', 'tes'],
    ] as const) {
      if ((await page.locator('#navigation-rail').getAttribute('data-view')) !== view) {
        await nav.getByRole('button', {name: tab, exact: true}).click();
      }
      await expect(page.locator('#navigation-rail')).toHaveAttribute('data-view', view);
      await expect(modal, `${mode} ${view} starts closed`).toBeHidden();
      const toggle = page.getByRole('button', {name: toggleName, exact: true});
      await expect(toggle, `${mode} ${view} shows search icon toggle`).toBeVisible();
      await toggle.click();
      await expect(modal, `${mode} ${view} opens central modal`).toBeVisible();
      await expect(box).toBeFocused();
      await expect(box).toHaveAttribute('placeholder', placeholder);
      await box.fill(filterText);
      await expect(modal.getByRole('button', {name: 'Clear search', exact: true})).toBeVisible();
      await expect(modal.locator('.morphing-search-item')).toHaveCount(1);
      await box.press('Escape');
      await expect(modal, `${mode} ${view} closes on Escape`).toBeHidden();
      await expect(toggle, `${mode} ${view} restores focus`).toBeFocused();
    }
  }
});

// Attached files use the same side-pane reader and sandbox as files the bot showed.
test('an attachment opens beside the chat and a foreign attachment route causes no read', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const message = '00000000-0000-4000-8000-0000000000a1', attachment = '40000000-0000-4000-8000-000000000001';
  const asked: any[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {next_before: null, turns: [
    {message, cursor: 1, text: 'Review this document', chunks: ['Ready.'], state: 'completed', outcome: 'completed',
      attachments: [{id: attachment, name: 'attached.html', size: 70}, {id: '40000000-0000-4000-8000-000000000002', name: 'archive.bin', size: 4}]}]}} : undefined});
  await page.route('https://app.test/chat/files', route => {asked.push(route.request().postDataJSON());
    if (asked.at(-1).attachment !== attachment) return route.fulfill({body:'data',headers:{'X-File-Type':'application/octet-stream','X-File-Name':'archive.bin'}});
    return route.fulfill({body: '<h1>Attached document</h1><script>parent.attachmentRan=true</script>',
      headers: {'X-File-Type': 'text/html', 'X-File-Name': 'attached.html'}});});
  await page.getByRole('button', {name: '📎 attached.html', exact: true}).click();
  const card = page.getByRole('region', {name: 'File attached.html', exact: true});
  await card.getByRole('button', {name: 'Open beside', exact: true}).click();
  const pane = page.getByRole('article', {name: 'Pane: attached.html'});
  await expect(pane.locator('iframe')).toHaveAttribute('sandbox', '');
  await expect(pane.locator('.pane-facts')).toHaveText('Attached');
  await expect(pane.locator('.pane-facts')).toHaveAttribute('title', /70 B$/);
  await expect(pane.getByRole('button', {name: 'Pause', exact: true})).toHaveCount(0);
  await expect(card.getByLabel('Open in file pane 1')).toHaveText('1');
  expect(asked).toEqual([{attachment}, {attachment}]);
  expect(await page.evaluate(() => (window as any).attachmentRan)).toBeUndefined();
  expect(decodeURIComponent(page.url())).toContain(`pane=attachment:${message}:${attachment}`);
  if (process.env.FILE_PANE_PROOF_DIR) await page.screenshot({path: resolve(process.env.FILE_PANE_PROOF_DIR, 'attachment-beside.png')});
  await page.evaluate(() => {const w = window as any; w.attachmentPopout = {closed:false}; w.open = (url: string) => {w.attachmentPopoutURL = url; return w.attachmentPopout;};});
  await pane.getByRole('button', {name:'Pop out', exact:true}).click();
  expect(decodeURIComponent(await page.evaluate(() => (window as any).attachmentPopoutURL))).toContain(`pane=attachment:${message}:${attachment}&popout=1`);
  await expect(pane).toHaveCount(0);
  await page.evaluate(() => (window as any).attachmentPopout.closed = true);
  await expect(pane).toBeVisible();
  await page.setViewportSize({width:390,height:844});
  await pane.getByRole('button', {name:'← Back to the chat', exact:true}).click();
  await expect(pane).toHaveCount(0);
  const beforeUnknown = asked.length;
  await page.evaluate(() => location.hash += '&pane=' + encodeURIComponent('attachment:00000000-0000-4000-8000-0000000000a1:40000000-0000-4000-8000-000000000099'));
  await expect(page.getByRole('article', {name: 'Pane: Attached file'})).toContainText('This file is not in this conversation.');
  expect(asked).toHaveLength(beforeUnknown);
  await page.setViewportSize({width:1440,height:900});
  await page.getByRole('button', {name:'Close the pane Attached file', exact:true}).click();
  await page.getByRole('button', {name:'📎 archive.bin', exact:true}).click();
  await page.getByRole('region', {name:'File archive.bin', exact:true}).getByRole('button', {name:'Open beside', exact:true}).click();
  await expect(page.getByRole('article', {name:'Pane: archive.bin'})).toContainText('No preview for this type. Download it from its attachment card.');
});

test('a resized shown-file pane fills its column and keeps compact PDF tools', async ({page}) => {
  await page.addInitScript(() => Object.defineProperty(navigator, 'pdfViewerEnabled', {get: () => true}));
  const message = '00000000-0000-4000-8000-0000000000a1';
  const pdf = {id: '40000000-0000-4000-8000-000000000001', message, name: 'report.pdf', title: 'report.pdf', type: 'application/pdf', size: 14, path: 'report.pdf', created: 1700000000};
  const deck = {...pdf, id: '40000000-0000-4000-8000-000000000002', name: 'report.pptx', title: 'report.pptx', path: 'report.pptx',
    type: 'application/vnd.openxmlformats-officedocument.presentationml.presentation'};
  for (const mode of ['full', 'simple']) for (const file of [pdf, deck]) {
    await page.setViewportSize({width: 1600, height: 900});
    const shown = [pdf, deck];
    const data = bootstrap();
    Object.assign(data.member.appearance, {interface_mode: mode});
    await start(page, {data, hash: '#conversation=' + conversation, chat: action =>
      action === 'history_page' ? {json: {next_before: null, turns: [{message, cursor: 1, text: 'Show the report', chunks: ['Done.'], state: 'completed', outcome: 'completed', shown}]}}
        : action === 'shown_versions' ? {json: [file]} : undefined});
    await page.route('https://app.test/chat/files', route => {
      const requested = route.request().postDataJSON().file === pdf.id ? pdf : deck;
      return route.fulfill({body: requested === pdf ? '%PDF-1.4\n%%EOF' : 'synthetic deck',
        headers: {'X-File-Type': requested.type, 'X-File-Name': requested.name}});
    });
    await page.getByRole('region', {name: 'File ' + file.name, exact: true}).getByRole('button', {name: 'Open beside', exact: true}).click();
    const pane = page.getByRole('article', {name: 'Pane: ' + file.path}), frame = pane.locator('.file-preview-pdf');
    await expect(frame).toBeVisible();
    const head = (await pane.boundingBox())!, content = (await frame.boundingBox())!;
    expect(content.y - head.y).toBeLessThan(file === pdf ? 80 : 130);
    if (process.env.FILE_PANE_PROOF_DIR) await page.screenshot({path: resolve(process.env.FILE_PANE_PROOF_DIR, file.name + '-' + mode + '-initial.png')});
    expect((await page.locator('#overview').boundingBox())!.width).toBeGreaterThanOrEqual(240);
    const separator = page.getByRole('separator', {name: 'Resize the chat and ' + file.path});
    await separator.focus();
    for (let i = 0; i < 10; i++) await page.keyboard.press('ArrowRight');
    for (const width of [1600, 924, 1800]) {
      await page.setViewportSize({width, height: 829});
      const column = (await page.locator('#panes').boundingBox())!, actual = (await pane.boundingBox())!;
      expect(Math.abs(actual.x + actual.width - column.x - column.width)).toBeLessThan(2);
      expect(Math.abs(actual.x + actual.width - width)).toBeLessThan(12);
      expect((await frame.boundingBox())!.y - actual.y).toBeLessThan(file === pdf ? 80 : 150);
      // Both the conversation and the preview remain usable, without an empty extra column.
      await expect(page.locator('#overview')).toBeVisible();
      const chat = (await page.locator('#overview').boundingBox())!;
      expect(chat.x + chat.width).toBeLessThanOrEqual(actual.x);
      const body = pane.locator('.pane-body');
      expect(await body.evaluate(node => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(1);
      if (process.env.FILE_PANE_PROOF_DIR) await page.screenshot({path: resolve(process.env.FILE_PANE_PROOF_DIR, file.name + '-' + mode + '-' + width + '.png')});
    }
    await pane.getByRole('button', {name: 'Larger view', exact: true}).click();
    const dialog = page.getByRole('dialog', {name: file.title + ', larger view'});
    await expect(dialog.locator('iframe')).toBeVisible();
    await dialog.getByRole('button', {name: 'Close', exact: true}).click();
    await expect(frame).toBeVisible();
    if (file === pdf) {
      await page.setViewportSize({width: 390, height: 680});
      await pane.getByRole('button', {name: 'Larger view', exact: true}).click();
      await dialog.getByRole('button', {name: 'Close', exact: true}).press('Escape');
      await expect(dialog).toBeHidden();
      await expect(pane).toBeVisible();
    }
  }
});

// Family marks follow configured IDs when a member changes the bot model.
test('model family logos follow chat and bot setup selections without changing text controls', async ({page}) => {
  await botModels(page);
  await start(page);
  const pill = page.locator('.promptbar-model-btn');
  await expect(pill.getByRole('img', {name: 'Anthropic model family'})).toBeVisible();
  await pill.click();
  const picker = page.getByRole('listbox', {name: 'Choose a model'});
  await expect(picker.getByRole('img', {name: 'Qwen model family'})).toBeVisible();
  await picker.getByRole('option', {name: 'Qwen'}).click();
  await expect(pill.getByRole('img', {name: 'Qwen model family'})).toBeVisible();
  await openAgentSettings(page, 'Edit agent');
  const field = page.locator('div.bot-model-field');
  await expect(field.getByRole('img', {name: 'Qwen model family'})).toBeVisible();
  await pickModelSelect(page, 'Model for this agent', /Haiku/);
  await expect(field.getByRole('img', {name: 'Anthropic model family'})).toBeVisible();
});

// ADR 0178 amendment 2026-10-20: the Account pane is an identity block and five rows.
// docs/editions.md: the open edition has four rows; an extension adds its own rows and pages.
const ACCOUNT_ROWS = ['Appearance', 'Notifications', 'Privacy', 'Help and about'];
const ACCOUNT_PAGE_IDS = ['appearance', 'notifications', 'privacy', 'help'];
const accountRows = (page: Page) => page.locator('#account .account-row');

test('Issue #218: the Account pane shows the identity block and five rows, and no other sections', async ({page}) => {
  await startAccount(page);
  await openAccount(page);
  const pane = page.locator('#account');
  await expect(pane).toHaveAttribute('role', 'dialog');
  const identity = pane.locator('.account-identity');
  await expect(identity).toContainText('Alice Admin');
  await expect(identity).toContainText('alice@example.com');
  await expect(identity).toContainText('Fixture Company');
  await expect(identity).toContainText('Security administrator');
  await expect(identity.getByRole('button', {name: 'Sign out'})).toBeVisible();
  await expect(pane.locator('form.company-picker')).toHaveCount(0);
  await expect(accountRows(page).locator('.account-row-label')).toHaveText(ACCOUNT_ROWS);
  await expect(page.locator('#account-row-appearance')).toHaveAccessibleName(/^Appearance\s*Dark · Medium/);
  await expect(page.locator('#account-row-help .account-row-value')).toHaveText('Version 2026.10.20');
  // Rows carry no explanation lines; desktop opens directly on the first page beside the sidebar.
  await expect(accountRows(page).locator('small, p')).toHaveCount(0);
  await expect(page.locator('#account-row-appearance')).toHaveAttribute('aria-current', 'page');
  await expect(page.locator('#account-page-appearance')).toBeVisible();
  // The active row takes focus when the modal opens.
  await expect(page.locator('#account-row-appearance')).toBeFocused();
  // Search filters the sidebar navigation items.
  const search = pane.getByRole('searchbox', {name: 'Search settings'});
  await search.fill('privacy');
  await expect(accountRows(page).locator('.account-row-label')).toHaveText(['Privacy']);
  await search.fill('');
  await expect(accountRows(page).locator('.account-row-label')).toHaveText(ACCOUNT_ROWS);
});

test('Issue #218: each Account row opens its page on desktop, and Escape closes the modal', async ({page}) => {
  await startAccount(page);
  await openAccount(page);
  for (const [index, id] of ACCOUNT_PAGE_IDS.entries()) {
    await page.locator(`#account-row-${id}`).click();
    const view = page.locator(`#account-page-${id}`);
    await expect(view).toBeVisible();
    await expect(view.getByRole('heading', {level: 3, name: ACCOUNT_ROWS[index], exact: true})).toBeVisible();
    await expect(page.locator(`#account-row-${id}`)).toHaveAttribute('aria-current', 'page');
    await expect(accountRows(page).first()).toBeVisible();
    expect(page.url()).toContain(`section=${id}`);
  }
  // Escape closes the desktop modal directly.
  await page.keyboard.press('Escape');
  await expect(page.locator('#account')).toBeHidden();
});

test('Issue #218: on a phone, Back and Escape return from an Account page to the list', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  await startAccount(page);
  await openAccount(page);
  await page.locator('#account-row-appearance').click();
  await expect(page.locator('#account-page-appearance')).toBeVisible();
  await expect(page.locator('#account .account-list')).toBeHidden();
  await page.locator('#account-page-appearance .account-back').click();
  await expect(page.locator('#account .account-list')).toBeVisible();
  await expect(page.locator('#account-row-appearance')).toBeFocused();
  await page.locator('#account-row-privacy').click();
  await expect(page.locator('#account-page-privacy')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('#account .account-list')).toBeVisible();
  await expect(page.locator('#account-row-privacy')).toBeFocused();
});

test('Issue #218: a link to the People tab opens it', async ({page}) => {
  const data = accountData();
  data.shell.company_tabs = ['overview', 'people', 'groups'];
  await startAccount(page, data, '#drawer=settings&tab=people');
  await expect(page.locator('#settings [role=tab][aria-selected=true]')).toHaveText('People');
  await expect(page.locator('#settings-people-tab')).not.toHaveAttribute('hidden', '');
});

test('Issue #218: the Account pane fits one phone screen and stays readable in every scheme', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  await startAccount(page, accountData(SCHEMES[0][0]));
  await openAccount(page);
  await expect(accountRows(page)).toHaveCount(ACCOUNT_ROWS.length);
  const pane = page.locator('#account');
  const fit = await pane.evaluate(element => ({vertical: element.scrollHeight <= element.clientHeight + 1,
    horizontal: element.scrollWidth <= element.clientWidth + 1, page: document.documentElement.scrollWidth <= innerWidth}));
  expect(fit).toEqual({vertical: true, horizontal: true, page: true});
  const background = (element: Element) => {
    for (let node: Element | null = element; node; node = node.parentElement) {
      const colour = getComputedStyle(node).backgroundColor;
      if (!/rgba\(.*, 0\)$|transparent/.test(colour)) return colour;
    }
    return 'rgb(255, 255, 255)';
  };
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
    const rows = await accountRows(page).evaluateAll((items, source) => {
      const backgroundOf = new Function('return ' + source)();
      return items.map(item => ({height: item.getBoundingClientRect().height,
        colours: [...item.querySelectorAll('.account-row-label, .account-row-value')].map(text => [getComputedStyle(text).color, backgroundOf(text)])}));
    }, background.toString());
    for (const row of rows) {
      expect(row.height, theme).toBeGreaterThanOrEqual(44);
      expect(row.colours.length, theme).toBeGreaterThan(0);
      for (const [colour, back] of row.colours) expect(contrastRatio(parseRgb(colour), parseRgb(back)), theme).toBeGreaterThanOrEqual(4.5);
    }
  }
  for (const id of ACCOUNT_PAGE_IDS) {
    await page.locator(`#account-row-${id}`).click();
    await expect(page.locator(`#account-page-${id}`)).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    expect(await pane.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
    await page.locator(`#account-page-${id} .account-back`).click();
  }
});

/* Owner, 2026-10-20: an "In this conversation" entry opens its file by click or key, its folders
 * open, a repeated click while a folder lists is not a false "missing", and a missing file says so. */
test('Files opens an "In this conversation" entry by click, Enter and Space, with its folders open', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const vm = await vmFiles(page, {'': [vmEntry('Projects', 'directory'), vmEntry('consulting.md')], 'Projects': [vmEntry('Deep', 'directory')],
    'Projects/Deep': [vmEntry('plan.md'), vmEntry('brief.md')]},
  {list: async body => {if (body.path) await new Promise(resolve => setTimeout(resolve, 400)); return undefined;}});
  await start(page, {files: true, hash: `#conversation=${conversation}`, chat: action => action === 'conversation_files'
    ? {json: {files: [{path: 'Projects/Deep/plan.md', op: 'write', at: 1700000600.5}, {path: 'consulting.md', op: 'read', at: 1700000500},
      {path: 'Projects/Deep/brief.md', op: 'read', at: 1700000400}, {path: 'Archive/old.md', op: 'read', at: 1700000300}], truncated: false}} : undefined});
  await page.locator('#files-button').click();
  const rail = page.getByRole('region', {name: 'Files on your computer'});
  const tree = rail.getByRole('tree', {name: 'Home folder'});
  await expect(tree.getByRole('treeitem', {name: /consulting\.md/})).toBeVisible();
  const section = rail.getByRole('region', {name: 'In this conversation'});
  const entry = (name: string) => section.getByRole('listitem').filter({hasText: name});
  const pane = page.getByRole('article', {name: 'Pane: Files'});
  // A double click lists each folder once and opens the file; it never says the file is missing.
  await entry('plan.md').getByRole('button').dblclick();
  await expect(entry('plan.md').getByRole('button')).toHaveAttribute('aria-busy', 'true');
  await expect(pane.getByRole('tab', {name: 'plan.md'})).toHaveAttribute('aria-selected', 'true');
  await expect(pane.getByRole('region', {name: 'Preview: plan.md'})).toContainText('Contents of Projects/Deep/plan.md');
  await expect(tree.getByRole('treeitem', {name: 'Projects'})).toHaveAttribute('aria-expanded', 'true');
  await expect(tree.getByRole('treeitem', {name: 'Deep'})).toHaveAttribute('aria-expanded', 'true');
  await expect(section.getByRole('status')).toHaveCount(0);
  expect(lists(vm).map(body => body.path)).toEqual(['', 'Projects', 'Projects/Deep']);
  expect(reads(vm)).toEqual([{path: 'Projects/Deep/plan.md', generation: 3}]);
  // Enter and Space open an entry from the keyboard.
  await entry('consulting.md').getByRole('button').focus();
  await page.keyboard.press('Enter');
  await expect(pane.getByRole('tab', {name: 'consulting.md'})).toHaveAttribute('aria-selected', 'true');
  await expect(pane.getByRole('region', {name: 'Preview: consulting.md'})).toContainText('Contents of consulting.md');
  await entry('brief.md').getByRole('button').focus();
  await page.keyboard.press('Space');
  await expect(pane.getByRole('tab', {name: 'brief.md'})).toHaveAttribute('aria-selected', 'true');
  await expect(pane.getByRole('region', {name: 'Preview: brief.md'})).toContainText('Contents of Projects/Deep/brief.md');
  expect(reads(vm).map(body => body.path)).toEqual(['Projects/Deep/plan.md', 'consulting.md', 'Projects/Deep/brief.md']);
  // A file that is gone says so under its entry, in view, and reads nothing.
  await entry('old.md').getByRole('button').click();
  const note = entry('old.md').getByRole('status');
  await expect(note).toHaveText('This file is no longer on your computer.');
  await expect(note).toBeInViewport();
  await expect(entry('old.md').getByRole('button')).toHaveAccessibleDescription('This file is no longer on your computer.');
  expect(reads(vm)).toHaveLength(3);
  // Opening another entry clears the message.
  await entry('consulting.md').getByRole('button').click();
  await expect(section.getByRole('status')).toHaveCount(0);
});

// Each Files tab keeps its own view choice.
test('the Files viewer keeps a view choice for each tab', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await vmFiles(page, {'': [vmEntry('a.html', 'file', 60), vmEntry('b.html', 'file', 60)]}, {read: async body => ({
    body: `<!doctype html><html><body><h1>${body.path}</h1></body></html>\n`, headers: {'X-File-Type': 'text/html', 'X-File-Name': body.path}})});
  await start(page, {files: true, hash: `#conversation=${conversation}&pane=files`});
  const tree = page.locator('#rail-files');
  await tree.getByRole('treeitem', {name: /a\.html/}).click();
  const panel = page.locator('#files-tab-panel');
  await expect(panel.locator('iframe.file-preview-frame')).toBeVisible();
  await panel.getByRole('button', {name: 'Source'}).click();
  await expect(panel.locator('pre.code-body')).toContainText('<h1>a.html</h1>');
  await tree.getByRole('treeitem', {name: /b\.html/}).click();
  await expect(panel.getByRole('button', {name: 'Page'})).toHaveAttribute('aria-pressed', 'true');
  await expect(panel.locator('iframe.file-preview-frame')).toBeVisible();
  await page.getByRole('tablist', {name: 'Open files'}).getByRole('tab', {name: 'a.html'}).click();
  await expect(panel.getByRole('button', {name: 'Source'})).toHaveAttribute('aria-pressed', 'true');
  await expect(panel.locator('pre.code-body')).toContainText('<h1>a.html</h1>');
});

for (const [width, height, layout] of [[1440, 900, 'split'], [1440, 900, 'pop-out'], [670, 810, 'single']] as const) {
  test(`a Markdown preview fills its ${layout} Files pane at ${width}×${height}`, async ({page}) => {
    await page.setViewportSize({width, height});
    const lines = Array.from({length: 200}, (_, i) => `Line ${i} of the consulting notes.`).join('\n\n');
    await vmFiles(page, {'': [vmEntry('consulting.md', 'file', 6000)]}, {read: async body => ({body: '# Consulting\n\n' + lines,
      headers: {'X-File-Type': 'text/markdown', 'X-File-Name': body.path}})});
    await start(page, {files: true, hash: `#conversation=${conversation}&pane=files` + (layout === 'split' ? '&pane=empty' : layout === 'pop-out' ? '&popout=1' : '')});
    const inPane = layout === 'pop-out' || width <= 700;
    await page.locator(inPane ? '#panes' : '#rail-files').getByRole('treeitem', {name: /consulting\.md/}).click();
    const document = page.locator('.files-preview .file-preview-text');
    await expect(document).toContainText('Line 199');
    if (layout === 'split') await expect(page.locator('#panes > .pane')).toHaveCount(2);
    const box = await page.evaluate(() => {
      const body = window.document.querySelector('.files-preview')!, doc = body.querySelector('.file-preview-text')!;
      const room = body.getBoundingClientRect(), preview = doc.getBoundingClientRect();
      const pane = body.closest('.pane')!.getBoundingClientRect(), app = window.document.getElementById('app')!;
      const tabs = window.document.querySelector('.phone-tabs'), timeline = window.document.getElementById('timeline');
      return {gap: room.bottom - parseFloat(getComputedStyle(body).paddingBottom) - preview.bottom,
        outer: body.scrollHeight - body.clientHeight, inner: doc.scrollHeight - doc.clientHeight, paneBottom: pane.bottom,
        appBottom: app.getBoundingClientRect().bottom - parseFloat(getComputedStyle(app).paddingBottom),
        timelineTop: timeline && timeline.getBoundingClientRect().height ? timeline.getBoundingClientRect().top : null,
        tabsTop: tabs && getComputedStyle(tabs).display !== 'none' ? tabs.getBoundingClientRect().top : innerHeight, height: innerHeight};
    });
    // The document reaches the bottom of its pane, and only the document scrolls.
    expect(Math.abs(box.gap)).toBeLessThanOrEqual(3);
    expect(box.outer).toBeLessThanOrEqual(1);
    expect(box.inner).toBeGreaterThan(100);
    // The page reaches the window bottom (above the phone tabs), and the pane reaches the page bottom
    // (above the timeline, when the page shows one).
    expect(box.appBottom).toBeGreaterThanOrEqual(box.tabsTop - 9);
    expect(box.paneBottom).toBeGreaterThanOrEqual((box.timelineTop ?? box.appBottom) - 12);
    if (layout !== 'split' || width !== 1440) return;
      // Beside split panes the Files rail folds to the strip; the menu's Files opens the tree over the panes.
      // The owner (2026-11-11): a file opens beside and the tree stays open; Close or Esc closes it.
      const rail = page.locator('#navigation-rail'), panes = page.locator('#panes');
      const before = (await panes.boundingBox())!;
      await page.keyboard.press('Control+Backslash');
      await expect(page.locator('#rail-files')).toBeHidden();
      expect((await rail.boundingBox())!.width).toBeLessThanOrEqual(48);
      const folded = (await panes.boundingBox())!;
      expect(folded.width).toBeGreaterThan(before.width + 150);
      await page.locator('#files-button').click();
      await expect(page.locator('#rail-files')).toBeVisible();
      await page.locator('#rail-files').getByRole('treeitem', {name: /consulting\.md/}).click();
      await expect(page.locator('#rail-files')).toBeVisible();
      await expect(page.locator('.files-tab-open', {hasText: 'consulting.md'})).toBeVisible();
      // Minimize sidebar folds the rail back to the strip.
      await page.locator('#rail-close-button').click();
      await expect(page.locator('html')).toHaveAttribute('data-rail-list', 'collapsed');
      await expect(page.locator('#rail-files')).toBeHidden();
  });
}

/* Owner, 2026-10-20: a Markdown file previews as a document, safely, in every colour scheme. */
const markdownFixture = `---
client: Alder & Co.
term: 12 months
signers:
  - Alder & Co.
  - Fixture Company
---
Consulting agreement
====================

> [!WARNING] Before you sign
> Check the **fee** first.

- [x] Draft the terms
- [ ] Send for signature
- [~] Review the fee
- [-] Fax a copy

**Client:** Alder & Co. <script>window.__diagramInjected = true</script>

# 1. Services

## 1.1 Scope

### 1.2 Order of Precedence

### 1.3 Payment

#### Level four
##### Level five
###### Level six

Second title
------------

---

1. First numbered item
2. Second numbered item
   - Nested bullet
     1. Deep numbered item
3. Third numbered item

- Bullet one
- Bullet *two* with \`inline code\`

> A quoted line
> with **bold** inside.

\`\`\`python
print("<b>not bold</b>")
\`\`\`

| Term | Value | Hours | Status |
| :--- | ---: | --- | --- |
| Fee | 100 | 12 | won |
| Days | 30 | 4 | - |

[Safe link](https://example.com/terms) and [unsafe link](javascript:alert(1)) and <img src="https://example.com/x.png">.

![Logo](https://example.com/logo.png)

***
`;

test('a Markdown file previews as a document in every scheme', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const requested: string[] = [];
  page.on('request', request => {if (request.url().startsWith('https://example.com')) requested.push(request.url());});
  await vmFiles(page, {'': [vmEntry('consulting.md', 'file', 900)]}, {read: async body => ({body: markdownFixture,
    headers: {'X-File-Type': 'text/markdown', 'X-File-Name': body.path}})});
  const data = bootstrap();
  await start(page, {files: true, hash: `#conversation=${conversation}`,
    data: {...data, member: {...data.member, appearance: {...data.member.appearance, theme: 'graphite'}}}});
  await page.locator('#files-button').click();
  await page.locator('#rail-files').getByRole('treeitem', {name: /consulting\.md/}).click();
  const doc = page.getByRole('region', {name: 'Preview: consulting.md'}).locator('.md-doc');
  await expect(doc).toBeVisible();
  // Setext and ATX headings at six levels.
  for (const [level, name] of [[1, 'Consulting agreement'], [1, '1. Services'], [2, '1.1 Scope'], [3, '1.2 Order of Precedence'],
    [4, 'Level four'], [5, 'Level five'], [6, 'Level six'], [2, 'Second title']] as const)
    await expect(doc.getByRole('heading', {level, name, exact: true})).toBeVisible();
  for (const theme of ['dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast']) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
    // Headings look like headings: larger or bolder than body text, and in a colour unlike the ground.
    const looks = await doc.evaluate(element => {
      const style = (selector: string) => getComputedStyle(element.querySelector(selector)!);
      const p = style(':scope > p:not([class])'), ground = getComputedStyle(element.closest('.pane')!).backgroundColor;
      return {p: parseFloat(p.fontSize), ground, headings: ['h1', 'h2', 'h3', 'h4', 'h5', 'h6'].map(tag => {
        const h = style(tag);
        return {size: parseFloat(h.fontSize), weight: Number(h.fontWeight), color: h.color};
      })};
    });
    expect(looks.p, theme).toBeGreaterThanOrEqual(15);
    for (const [i, heading] of looks.headings.entries()) {
      expect(heading.weight, `${theme} h${i + 1}`).toBeGreaterThanOrEqual(600);
      if (i < 3) expect(heading.size, `${theme} h${i + 1}`).toBeGreaterThan(looks.p);
      expect(heading.color, `${theme} h${i + 1}`).not.toBe(looks.ground);
    }
  }
  // Thematic breaks, lists with nesting, quotes, code and tables.
  await expect(doc.locator('hr')).toHaveCount(2);
  await expect(doc).not.toContainText('---');
  const numbered = doc.locator(':scope > ol');
  await expect(numbered.locator(':scope > li')).toHaveCount(3);
  await expect(numbered.locator(':scope > li').nth(1).locator(':scope > ul > li')).toContainText('Nested bullet');
  await expect(numbered.locator('ul ol > li')).toHaveText('Deep numbered item');
  await expect(doc.locator(':scope > ul:not(.md-tasks) > li')).toHaveText(['Bullet one', 'Bullet two with inline code']);
  await expect(doc.locator(':scope > ul:not(.md-tasks) em')).toHaveText('two');
  await expect(doc.locator(':scope > ul:not(.md-tasks) code')).toHaveText('inline code');
  await expect(doc.locator('blockquote')).toHaveText('A quoted line with bold inside.');
  await expect(doc.locator('blockquote strong')).toHaveText('bold');
  await expect(doc.locator('pre code')).toHaveText('print("<b>not bold</b>")');
  await expect(doc.locator('pre code b')).toHaveCount(0);
  await expect(doc.locator('table th')).toHaveText(['Term', 'Value', 'Hours', 'Status']);
  await expect(doc.locator('table td')).toHaveText(['Fee', '100', '12', 'won', 'Days', '30', '4', '-']);
  expect(await doc.locator('table td').nth(1).evaluate(cell => getComputedStyle(cell).textAlign)).toBe('right');
  // Four section headings bring a contents list; an entry focuses its heading.
  const toc = doc.getByRole('navigation', {name: 'Contents'});
  await expect(toc.locator('.md-toc-head')).toHaveText(/^Contents · \d+ min read$/);
  await expect(toc.getByRole('button')).toHaveText(['1.1 Scope', '1.2 Order of Precedence', '1.3 Payment', 'Second title']);
  await toc.getByRole('button', {name: 'Second title'}).click();
  await expect(doc.getByRole('heading', {level: 2, name: 'Second title'})).toBeFocused();
  await expect(doc.locator('[id]')).toHaveCount(0);
  // Front matter is a property card, a GitHub alert a callout, and task items checkboxes.
  await expect(doc.locator('.md-props dt')).toHaveText(['client', 'term', 'signers']);
  await expect(doc.locator('.md-props dd')).toHaveText(['Alder & Co.', '12 months', 'Alder & Co., Fixture Company']);
  const warning = doc.locator('.md-callout[data-kind="warning"]');
  await expect(warning).toHaveAttribute('role', 'note');
  await expect(warning.locator('.md-callout-title')).toHaveText('Before you sign');
  await expect(warning.locator('strong')).toHaveText('fee');
  // agent-todo's [~] is in progress and [-] canceled, which the count leaves out.
  await expect(doc.locator('.md-task-count')).toHaveText('1 of 3 done');
  await expect(doc.locator('.md-task input')).toHaveCount(4);
  expect(await doc.locator('.md-task input').evaluateAll(boxes => boxes.map(box => [(box as HTMLInputElement).checked,
    (box as HTMLInputElement).indeterminate, (box as HTMLInputElement).disabled])))
    .toEqual([[true, false, true], [false, false, true], [false, true, true], [false, false, true]]);
  await expect(doc.locator('.md-task.md-canceled')).toHaveText('Fax a copy');
  // A number column aligns right without a rule-row colon; a Status value is a chip; a header sorts.
  expect(await doc.locator('table td').nth(2).evaluate(cell => getComputedStyle(cell).textAlign)).toBe('right');
  await expect(doc.locator('table .md-chip[data-tone="green"]')).toHaveText('won');
  await expect(doc.locator('table td.md-empty')).toHaveText('-');
  await doc.getByRole('button', {name: 'Hours'}).click();
  await expect(doc.locator('table th').nth(2)).toHaveAttribute('aria-sort', 'ascending');
  await expect(doc.locator('table tbody tr td:first-child')).toHaveText(['Days', 'Fee']);
  await expect(doc.locator(':scope > p strong').first()).toHaveText('Client:');
  // Raw HTML stays text; only the http(s) link is a link; images are not loaded.
  await expect(doc).toContainText('<script>window.__diagramInjected = true</script>');
  expect(await page.evaluate(() => (window as any).injected)).toBeUndefined();
  await expect(doc.locator('script, img, iframe')).toHaveCount(0);
  await expect(doc.getByRole('link')).toHaveCount(1);
  const link = doc.getByRole('link', {name: 'Safe link'});
  await expect(link).toHaveAttribute('href', 'https://example.com/terms');
  await expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  await expect(doc).toContainText('unsafe link');
  await expect(doc).toContainText('[image: Logo]');
  expect(requested).toEqual([]);
});

/* Owner, 2026-10-20: a `mermaid` block in a Markdown file previews as a diagram (ADR 0145 amendment).
 * The renderer is a separate chunk served from the static chat assets; these tests serve it from the build. */
const chatAssets = resolve(root, 'tenancy/static/tenancy/chat-assets');
async function serveChunks(page: Page) {
  const chunks: string[] = [];
  await page.route('https://app.test/static/tenancy/chat-assets/**', route => {
    const path = decodeURIComponent(new URL(route.request().url()).pathname).slice('/static/tenancy/chat-assets/'.length);
    const file = resolve(chatAssets, path);
    if (!file.startsWith(chatAssets + '/')) return route.fulfill({status: 404});
    chunks.push(path);
    try {return route.fulfill({contentType: 'text/javascript', body: readFileSync(file)});}
    catch (_) {return route.fulfill({status: 404});}
  });
  return chunks;
}
async function openDiagrams(page: Page, body: () => string, {theme = 'graphite', width = 1440, name = 'consulting.md', answer = 'Answer 1'} = {}) {
  await page.setViewportSize({width, height: 900});
  // Time flows; a refresh moves it past the 5-second check (diagramRefresh).
  await page.clock.install();
  const requested: string[] = [];
  page.on('request', request => {if (!request.url().startsWith('https://app.test/') && !request.url().startsWith('data:')) requested.push(request.url());});
  const calls = await vmFiles(page, {'': [vmEntry(name, 'file', 900)]}, {
    read: async () => ({body: body(), headers: {'Content-Type': 'application/octet-stream', 'X-File-Type': 'text/markdown', 'X-File-Name': name}}),
    observe: async () => ({json: {generation: 3, size: Buffer.byteLength(body()), sha256: createHash('sha256').update(body()).digest('hex')}})});
  const data = bootstrap();
  const phone = width <= 700;
  // An answer can draw a diagram as soon as the chat loads, so the chunks are served first.
  const chunks = await serveChunks(page);
  await start(page, {files: true, hash: `#conversation=${conversation}` + (phone ? '&pane=files' : ''),
    data: {...data, member: {...data.member, appearance: {...data.member.appearance, theme}}},
    chat: action => action === 'history_page' ? {json: {next_before: null, turns: [{message: '00000000-0000-4000-8000-000000000001',
      cursor: 1, run: '10000000-0000-4000-8000-000000000001', text: 'Question 1', chunks: [answer], state: 'completed',
      outcome: 'completed', actions: []}]}} : undefined});
  await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
  if (!phone) await page.locator('#files-button').click();
  await page.locator(phone ? '#panes' : '#rail-files').getByRole('treeitem', {name: new RegExp(name.replace('.', '\\.'))}).click();
  const doc = page.getByRole('region', {name: `Preview: ${name}`}).locator('.md-doc');
  await expect(doc).toBeVisible();
  return {doc, chunks, requested, calls};
}
// The SVG inside a drawn diagram's image, parsed in the page.
async function drawing(image: ReturnType<Page['locator']>) {
  return image.evaluate((node: HTMLImageElement) => {
    const svg = decodeURIComponent(node.src.slice(node.src.indexOf(',') + 1));
    const parsed = new DOMParser().parseFromString(svg, 'image/svg+xml');
    const elements = [...parsed.querySelectorAll('*')];
    return {svg, root: parsed.documentElement.localName, role: parsed.documentElement.getAttribute('aria-roledescription'),
      labels: [...parsed.querySelectorAll('text')].map(text => (text.textContent || '').replace(/\s+/g, ' ').trim()).filter(Boolean),
      names: [...new Set(elements.map(element => element.localName))],
      attributes: elements.flatMap(element => [...element.attributes].map(attribute => `${attribute.name}=${attribute.value}`)),
      styles: [...parsed.querySelectorAll('style')].map(style => style.textContent).join('\n'),
      natural: node.naturalWidth, shown: node.getBoundingClientRect().width};
  });
}
async function diagramRefresh(page: Page, calls: VmCall[]) {
  const before = reads(calls).length;
  await page.clock.runFor(5100);
  await expect.poll(() => reads(calls).length).toBe(before + 1);
}
const flowchart = 'flowchart TD\n  Intake[Client intake] --> Scope{Scope agreed?}\n  Scope -->|Yes| Proposal[Write proposal]\n  Scope -->|No| Intake';

test('a Markdown preview draws a flowchart and a sequence diagram as images, and leaves other code alone', async ({page}) => {
  const body = `# Workflow\n\n\`\`\`mermaid\n${flowchart}\n\`\`\`\n\n\`\`\`mermaid\nsequenceDiagram\n  Alice->>Bob: Send the draft\n  Bob-->>Alice: Approved\n\`\`\`\n\n\`\`\`js\nconst kept = "code";\n\`\`\`\n`;
  const answer = `Here is the intake flow.\n\n\`\`\`mermaid\n${flowchart}\n\`\`\`\n\nAsk me to change a step.`;
  const {doc, chunks, requested} = await openDiagrams(page, () => body, {answer});
  // A complete chat answer draws its Mermaid block the same way, as an image beside its text.
  const said = page.locator('.chat-answer .md-diagram');
  await expect(said).toHaveAttribute('data-state', 'drawn');
  expect((await drawing(said.locator('img'))).labels).toContain('Scope agreed?');
  await expect(said.locator('pre')).toBeHidden();
  await expect(page.locator('.chat-answer')).toContainText('Ask me to change a step.');
  await expect(page.locator('.chat-answer svg')).toHaveCount(0);
  const boxes = doc.locator('.md-diagram');
  await expect(boxes).toHaveCount(2);
  await expect(boxes.nth(0)).toHaveAttribute('data-state', 'drawn');
  await expect(boxes.nth(1)).toHaveAttribute('data-state', 'drawn');
  const first = await drawing(boxes.nth(0).locator('img'));
  expect(first.root).toBe('svg');
  expect(first.role).toContain('flowchart');
  for (const label of ['Client intake', 'Scope agreed?', 'Write proposal', 'Yes', 'No']) expect(first.labels).toContain(label);
  await expect(boxes.nth(0).locator('img')).toHaveAttribute('alt', /^Diagram: .*Client intake/);
  const second = await drawing(boxes.nth(1).locator('img'));
  expect(second.role).toContain('sequence');
  for (const label of ['Alice', 'Bob', 'Send the draft', 'Approved']) expect(second.labels).toContain(label);
  // The code of a drawn diagram is hidden, the SVG is not in the page, and other code is unchanged.
  await expect(boxes.nth(0).locator('pre')).toBeHidden();
  await expect(doc.locator('svg')).toHaveCount(0);
  await expect(doc.locator(':scope > .md-code > pre code[data-language="js"]')).toHaveText('const kept = "code";');
  expect(chunks.some(path => /^mermaid\/entry-[\w-]+\.js$/.test(path))).toBe(true);
  expect(requested).toEqual([]);
  // Drawn diagrams offer Zoom/Fit, Copy source, SVG download, and Open beside (with dark/light canvas toggle in pane).
  await boxes.nth(0).getByRole('button', {name: 'Zoom'}).click();
  await expect(boxes.nth(0)).toHaveAttribute('data-zoom', 'in');
  await boxes.nth(0).getByRole('button', {name: 'Fit'}).click();
  await expect(boxes.nth(0)).not.toHaveAttribute('data-zoom', 'in');
  await boxes.nth(0).getByRole('button', {name: 'Open diagram beside'}).click();
  const diagramPane = page.getByRole('article', {name: 'Pane: Diagram'});
  await expect(diagramPane).toBeVisible();
  await diagramPane.getByRole('button', {name: 'Dark', exact: true}).click();
  await expect(diagramPane.locator('.md-diagram-pane-canvas')).toHaveAttribute('data-canvas', 'dark');
  await page.getByRole('button', {name: 'Close the pane Diagram', exact: true}).click();
  await page.evaluate(() => { location.hash = location.hash + '&pane=diagram:d999'; });
  await expect(page.getByRole('article', {name: 'Pane: Diagram'})).toContainText('This diagram is no longer available in this session.');
  await page.getByRole('button', {name: 'Close the pane Diagram', exact: true}).click();

});

test('a diagram that cannot be drawn shows its code and a short note', async ({page}) => {
  const broken = 'flowchart TD\n  A[Start] --> ((( broken';
  const {doc} = await openDiagrams(page, () => `\`\`\`mermaid\n${broken}\n\`\`\`\n\n\`\`\`mermaid\nnot a diagram at all\n\`\`\`\n`);
  const boxes = doc.locator('.md-diagram');
  for (const index of [0, 1]) {
    await expect(boxes.nth(index)).toHaveAttribute('data-state', 'failed');
    await expect(boxes.nth(index).locator('.md-diagram-note')).toHaveText('This diagram could not be drawn.');
    await expect(boxes.nth(index).locator('img')).toHaveCount(0);
  }
  await expect(boxes.nth(0).locator('pre code')).toHaveText(broken);
  await expect(boxes.nth(0).locator('pre')).toBeVisible();
  // Mermaid's own error drawing never joins the page.
  await expect(page.locator('body > [id^="dmd-mermaid"], body > svg')).toHaveCount(0);
});

test('a diagram source cannot run script, link, load or change the safety settings', async ({page}) => {
  const hostile = [
    '%%{init: {"securityLevel": "loose", "htmlLabels": true, "flowchart": {"htmlLabels": true}, "themeCSS": "svg { background: url(https://example.com/css.png) }", "fontFamily": "x; background:url(https://example.com/f.png)"}}%%',
    'flowchart TD',
    '  A["<script>window.__diagramInjected = 1</script>Script label"] --> B["<img src=https://example.com/x.png onerror=window.__diagramInjected=2>Image label"]',
    '  B --> C["<b onmouseover=window.__diagramInjected=3>HTML label</b>"]',
    '  C --> D["<a href=\'javascript:window.__diagramInjected=4\'>Link label</a>"]',
    '  click A callback "Tooltip"',
    '  click B "javascript:window.__diagramInjected=5" "Run"',
    '  click C "https://example.com/click" _blank',
    '  click D call alert()',
  ].join('\n');
  const {doc, requested} = await openDiagrams(page, () => `\`\`\`mermaid\n${hostile}\n\`\`\`\n`);
  const box = doc.locator('.md-diagram');
  await expect(box).toHaveAttribute('data-state', 'drawn');
  // Only an image is in the page: no SVG, script, frame, link or HTML label.
  await expect(doc.locator('svg, script, iframe, object, embed, a, foreignObject')).toHaveCount(0);
  const image = box.locator('img');
  await image.click();
  const svg = await drawing(image);
  for (const name of ['script', 'foreignObject', 'a', 'image', 'img', 'iframe', 'animate', 'set']) expect(svg.names).not.toContain(name);
  expect(svg.attributes.filter(value => /^on/i.test(value))).toEqual([]);
  expect(svg.attributes.filter(value => /^(xlink:)?href=/.test(value) && !/^(xlink:)?href=#/.test(value))).toEqual([]);
  expect(svg.svg).not.toMatch(/javascript:|https:\/\/example\.com|onerror=|onmouseover=/);
  expect(svg.styles).not.toMatch(/@import|url\((?!#)/);
  // The directive changed nothing: text labels in the scheme's font, not the source's.
  expect(svg.styles).not.toContain('background:url');
  expect(svg.styles).toContain('ui-sans-serif');
  // The labels show as text, not as markup.
  for (const label of ['Script label', 'Image label', 'HTML label', 'Link label']) expect(svg.labels.join(' ')).toContain(label);
  for (const index of [0, 1, 2, 3]) await image.click({position: {x: 10 + index * 5, y: 20 + index * 60}});
  expect(await page.evaluate(() => (window as any).__diagramInjected)).toBeUndefined();
  expect(page.url()).toMatch(/^https:\/\/app\.test\//);
  expect(page.context().pages()).toHaveLength(1);
  expect(requested).toEqual([]);
});

test('a page without a diagram does not load the diagram chunk, and the limits keep code blocks', async ({page}) => {
  let body = '# Notes\n\n```js\nconst a = 1;\n```\n\n```mermaid-like\nflowchart TD\n```\n';
  const {doc, chunks, calls} = await openDiagrams(page, () => body);
  await expect(doc.locator('pre code[data-language="js"]')).toHaveText('const a = 1;');
  await expect(doc.locator('.md-diagram')).toHaveCount(0);
  // The preview checks every 5 seconds; nothing asks for the diagram chunk meanwhile. A js block
  // loads the code highlighter worker, which is not the diagram chunk.
  await page.waitForTimeout(300);
  expect(chunks.filter(path => !/^code\/worker-[\w-]+\.js$/.test(path))).toEqual([]);
  // 21 diagrams and one over 50,000 characters: the first 20 are diagrams; the rest stay code.
  const tiny = Array.from({length: 21}, (_, i) => `\`\`\`mermaid\nflowchart LR\n  N${i}[Node ${i}]\n\`\`\``).join('\n\n');
  const long = 'flowchart LR\n' + '  %% filler\n'.repeat(4600);
  expect(long.length).toBeGreaterThan(50000);
  body = `\`\`\`mermaid\n${long}\n\`\`\`\n\n${tiny}\n`;
  await diagramRefresh(page, calls);
  await expect(doc.locator('.md-diagram')).toHaveCount(20);
  await expect(doc.locator(':scope > .md-code > pre code[data-language="mermaid"]')).toHaveCount(2);
  await expect(doc.locator('.md-diagram').last().locator('pre code')).toContainText('Node 19');
  await expect(doc.locator(':scope > .md-code > pre code[data-language="mermaid"]').last()).toContainText('Node 20');
  await expect(doc.locator('.md-diagram[data-state="drawn"]')).toHaveCount(20, {timeout: 15000});
  expect(chunks.some(path => path.startsWith('mermaid/entry-'))).toBe(true);
});

test('a live refresh keeps the drawn image, and a changed diagram keeps it until the new one is ready', async ({page}) => {
  let body = `Intro.\n\n\`\`\`mermaid\n${flowchart}\n\`\`\`\n`;
  const {doc, calls} = await openDiagrams(page, () => body, {name: 'live.md'});
  const box = () => doc.locator('.md-diagram');
  await expect(box()).toHaveAttribute('data-state', 'drawn');
  // Mark the image, and record whenever the code shows in place of an image after this point.
  await box().locator('img').evaluate(image => {(image as any).marked = true;});
  await page.evaluate(() => {
    (window as any).codeShown = 0;
    new MutationObserver(() => {
      if (document.querySelector('.md-diagram:not([data-state="drawn"])')) (window as any).codeShown++;
    }).observe(document.body, {subtree: true, childList: true, attributes: true});
  });
  const refresh = () => diagramRefresh(page, calls);
  // The text changes, the diagram does not: the same image element stays and nothing is drawn again.
  body = `Intro, edited.\n\n\`\`\`mermaid\n${flowchart}\n\`\`\`\n`;
  await refresh();
  await expect(doc).toContainText('Intro, edited.');
  expect(await box().locator('img').evaluate(image => (image as any).marked)).toBe(true);
  // The diagram changes: the old image stays until the new one replaces it.
  body = `Intro, edited.\n\n\`\`\`mermaid\n${flowchart}\n  Proposal --> Signed[Contract signed]\n\`\`\`\n`;
  await refresh();
  await expect(box().locator('img')).toHaveAttribute('alt', /Contract signed/);
  expect(await box().locator('img').evaluate(image => (image as any).marked)).toBeUndefined();
  expect(await page.evaluate(() => (window as any).codeShown)).toBe(0);
  await expect(box().locator('img')).toHaveCount(1);
});

test('a diagram takes each scheme\'s colours', async ({page}) => {
  const {doc} = await openDiagrams(page, () => `\`\`\`mermaid\n${flowchart}\n\`\`\`\n`, {theme: 'graphite'});
  const image = doc.locator('.md-diagram img');
  await expect(doc.locator('.md-diagram')).toHaveAttribute('data-state', 'drawn');
  const readTokens = () => page.evaluate(() => {
    const hex = (token: string) => {
      const probe = document.createElement('span'); probe.style.color = `var(${token})`; document.body.appendChild(probe);
      const rgb = getComputedStyle(probe).color.match(/\d+/g)!.slice(0, 3).map(Number); probe.remove();
      return '#' + rgb.map(value => value.toString(16).padStart(2, '0')).join('');
    };
    return {surface: hex('--surface'), text: hex('--text'), accent: hex('--accent')};
  });
  for (const theme of ['graphite', 'daylight', 'dark', 'light', 'paper', 'sage', 'dusk', 'contrast']) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const tokens = await readTokens();
    await expect.poll(async () => (await drawing(image)).styles.toLowerCase(), {message: theme}).toContain(tokens.surface);
    const svg = await drawing(image);
    for (const colour of [tokens.surface, tokens.text, tokens.accent]) expect(svg.styles.toLowerCase(), theme).toContain(colour);
    expect(svg.styles, theme).toMatch(/rx:\s*8px/);
  }
});

test('a wide diagram scrolls inside its box on a phone and the page does not', async ({page}) => {
  const wide = 'flowchart LR\n' + Array.from({length: 14}, (_, i) => `  S${i}[Step ${i} of the engagement] --> S${i + 1}`).join('\n');
  const {doc} = await openDiagrams(page, () => `\`\`\`mermaid\n${wide}\n\`\`\`\n\n\`\`\`mermaid\n${flowchart}\n\`\`\`\n`, {width: 390});
  const boxes = doc.locator('.md-diagram');
  await expect(boxes.nth(0)).toHaveAttribute('data-state', 'drawn');
  await expect(boxes.nth(1)).toHaveAttribute('data-state', 'drawn');
  const view = await boxes.nth(0).locator('.md-diagram-view').evaluate(node => ({scroll: node.scrollWidth, client: node.clientWidth}));
  expect(view.scroll).toBeGreaterThan(view.client);
  const first = await drawing(boxes.nth(0).locator('img'));
  // Labels stay readable: the image is never shown below three quarters of its size.
  expect(first.shown).toBeGreaterThanOrEqual(first.natural * 0.75 - 1);
  // A small diagram fits the pane without scrolling.
  const small = await boxes.nth(1).locator('.md-diagram-view').evaluate(node => node.scrollWidth - node.clientWidth);
  expect(small).toBeLessThanOrEqual(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

/* Word and Excel files preview in the Files viewer and its live file pane. The parser
 * worker is a separate chunk served from the static chat assets; these tests serve it from the build. */
async function openOffice(page: Page, name: string, body: () => Buffer, {theme = 'graphite', width = 1440} = {}) {
  await page.setViewportSize({width, height: 900});
  await page.clock.install();
  const outside: string[] = [];
  page.context().on('request', request => {if (!request.url().startsWith('https://app.test/') && !/^(data|blob):/.test(request.url())) outside.push(request.url());});
  const type = name.endsWith('.docx') ? DOCX_TYPE : XLSX_TYPE;
  const calls = await vmFiles(page, {'': [vmEntry(name, 'file', body().length)]}, {
    read: async () => ({body: body(), headers: {'Content-Type': 'application/octet-stream', 'X-File-Type': type, 'X-File-Name': name}}),
    observe: async () => ({json: {generation: 3, size: body().length, sha256: createHash('sha256').update(body()).digest('hex')}})});
  const data = bootstrap();
  const phone = width <= 700;
  await start(page, {files: true, hash: `#conversation=${conversation}` + (phone ? '&pane=files' : ''),
    data: {...data, member: {...data.member, appearance: {...data.member.appearance, theme}}}});
  const chunks = await serveChunks(page);
  await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
  if (!phone) await page.locator('#files-button').click();
  await page.locator(phone ? '#panes' : '#rail-files').getByRole('treeitem', {name: new RegExp(name.replace('.', '\\.'))}).click();
  const preview = page.getByRole('region', {name: `Preview: ${name}`});
  await expect(preview).toBeVisible();
  return {preview, chunks, calls, outside};
}

test('a workbook previews in the Files viewer in every scheme', async ({page}) => {
  const book = await budgetWorkbook();
  const {preview, chunks, outside} = await openOffice(page, 'budget.xlsx', () => book, {theme: 'dark'});
  const grid = preview.getByRole('region', {name: 'Sheet Budget'});
  await expect(grid.locator('tbody tr').nth(3).locator('td')).toHaveText(['Total', '999.00', '', '']);
  await expect(preview.getByRole('tab')).toHaveCount(3);
  for (const theme of ['dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast']) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const looks = await grid.evaluate(node => {
      const head = node.querySelector('thead th:nth-child(2)')!, cell = node.querySelector('tbody td')!;
      return {head: getComputedStyle(head).color, headGround: getComputedStyle(head).backgroundColor,
        cell: getComputedStyle(cell).color, sticky: getComputedStyle(head).position};
    });
    expect(looks.head, theme).not.toBe(looks.headGround);
    expect(looks.cell, theme).not.toBe(looks.headGround);
    expect(looks.sticky, theme).toBe('sticky');
  }
  expect(chunks.some(path => /^office\/worker-[\w-]+\.js$/.test(path))).toBe(true);
  expect(outside).toEqual([]);
});

test('a Word document previews in the Files viewer in graphite and daylight schemes', async ({page}) => {
  const file = await normalDocx();
  const {preview, outside} = await openOffice(page, 'report.docx', () => file, {theme: 'graphite'});
  const doc = preview.locator('.office-doc');
  for (const theme of ['graphite', 'daylight']) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    await expect(doc.locator('h1').first()).toHaveText('Quarterly report');
    await expect(doc.locator('ul > li')).toHaveCount(2);
    await expect(doc.locator('table td')).toHaveCount(6);
    await expect(doc.locator('img.office-image')).toHaveAttribute('alt', 'Blue square');
  }
  expect(outside).toEqual([]);
});

test('a large workbook shows its first rows and sheets with notes, and more rows on request', async ({page}) => {
  const book = await largeWorkbook();
  const {preview} = await openOffice(page, 'big.xlsx', () => book);
  const grid = preview.getByRole('region', {name: 'Sheet Big'});
  await expect(grid.locator('tbody tr')).toHaveCount(500);
  await expect(preview).toContainText('Showing the first 500 of 12,000 rows.');
  await expect(preview).toContainText('Showing the first 50 of 60 sheets.');
  await expect(preview.getByRole('tab')).toHaveCount(50);
  await preview.getByRole('button', {name: 'Show more rows'}).click();
  await expect(grid.locator('tbody tr')).toHaveCount(2500);
  await expect(grid.locator('tbody tr').last().locator('td')).toHaveText(['2500', 'Row 2500']);
  for (let i = 0; i < 4; i++) await preview.getByRole('button', {name: 'Show more rows'}).click();
  // The parser stops at 10,000 rows; the note still names the sheet's size.
  await expect(grid.locator('tbody tr')).toHaveCount(10000);
  await expect(preview.getByRole('button', {name: 'Show more rows'})).toHaveCount(0);
  await expect(preview).toContainText('Showing the first 10,000 of 12,000 rows.');
});

test('a corrupt Word file in the Files viewer says it cannot be previewed, and Download stays', async ({page}) => {
  const {preview} = await openOffice(page, 'broken.docx', () => corruptFile());
  await expect(preview.getByRole('status')).toHaveText('This file cannot be previewed.');
  await expect(page.getByRole('button', {name: 'Download broken.docx'})).toBeEnabled();
});

test('a live file pane keeps a workbook preview until the changed file is parsed', async ({page}) => {
  let book = await budgetWorkbook();
  const {preview, calls} = await openOffice(page, 'live.xlsx', () => book);
  await expect(preview.getByRole('region', {name: 'Sheet Budget'})).toContainText('999.00');
  book = await workbook([{name: 'Budget', rows: '<row r="1"><c r="A1" t="inlineStr"><is><t>Edited by the agent</t></is></c></row>'}]);
  const before = reads(calls).length;
  await page.clock.runFor(5100);
  await expect.poll(() => reads(calls).length).toBe(before + 1);
  await expect(preview.getByRole('region', {name: 'Sheet Budget'}).locator('tbody td')).toHaveText(['Edited by the agent']);
  await expect(preview.getByRole('status')).toHaveCount(0);
});

test('Word and Excel previews fit a phone, and only the grid scrolls sideways', async ({page}) => {
  const book = await largeWorkbook(40, 6);
  const {preview} = await openOffice(page, 'phone.xlsx', () => book, {width: 390});
  const grid = preview.getByRole('region', {name: 'Sheet Big'});
  await expect(grid.locator('tbody tr')).toHaveCount(40);
  const tabs = await preview.getByRole('tablist').evaluate(node => ({scroll: node.scrollWidth, client: node.clientWidth}));
  expect(tabs.scroll).toBeGreaterThan(tabs.client);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  const box = await grid.boundingBox();
  expect(box!.x).toBeGreaterThanOrEqual(0);
  expect(box!.x + box!.width).toBeLessThanOrEqual(390);
  const docx = await normalDocx();
  const {preview: wordPreview} = await openOffice(page, 'phone.docx', () => docx, {width: 390});
  await expect(wordPreview.locator('.office-doc h1').first()).toHaveText('Quarterly report');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

const overviewCards = (page: Page) => page.locator('#company-overview-view .overview-card h3');

test('Overview shows the company header and the cards with plain values', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await start(page, {data: overviewData('owner'), hash: overviewHash});
  const view = page.locator('#company-overview-view');
  await expect(view.getByRole('heading', {name: 'Fixture Company', level: 2})).toBeVisible();
  await expect(page.locator('#overview-person')).toHaveText('alice@example.com · Company owner');
  await expect(overviewCards(page)).toHaveText(['You', 'Model', 'Connectors', 'Network']);
  const you = page.getByRole('region', {name: 'You'});
  await expect(you).toContainText('Engineering, Support');
  await expect(you).toContainText('Small · 4 GB memory, 4 processors (company default)');
  const model = page.getByRole('region', {name: 'Model'});
  await expect(model.locator('#overview-model-name')).toHaveText('GPT5.6 Luna');
  await expect(model).toContainText('Members can pick a model for each agent where their groups allow it.');
  const connectors = page.getByRole('region', {name: 'Connectors'});
  await expect(connectors.getByRole('listitem')).toHaveText(['gitlab-mcp · everyone', 'docs · Engineering · turned off']);
  await expect(page.locator('#overview-network')).toHaveText(/^Policy saved Oct 15, 06:20 EDT$/);
  // No URL, revision number, transport name, API keys item, or footnote.
  const text = await view.innerText();
  for (const word of ['http', 'revision', 'Revision', 'vLLM', 'OpenAI', 'endpoint', 'API key', 'Claude Code', 'Use the tabs above'])
    expect(text).not.toContain(word);
  // Two columns on a wide drawer.
  const boxes = await overviewCards(page).evaluateAll(items => items.map(item => item.parentElement!.getBoundingClientRect().left));
  expect(new Set(boxes.map(Math.round)).size).toBe(2);
});

test('each Overview link opens its Admin tab in the same drawer', async ({page}) => {
  const data=overviewData('owner');
  data.snapshots.network={...networkFixture().snapshots.network,can_edit_policy:true};
  const form={label:'gitlab-mcp',kind:'mcp',route:'direct_host',origin:'https://git.example.test',path:'/mcp',
    addresses:'192.0.2.1',ca:'system',allow_private:true,enabled:true,audience:'everyone',teams:[],credential_mode:'per-user',operations:[]};
  const row={label:'gitlab-mcp',kind:'mcp',kind_label:'MCP server',source:'registered',route:'direct_host',
    origin:form.origin,path:form.path,audience:'everyone',credential_mode:'Each member’s own credential',operations:[],tools:[],
    discovered:false,revision:3,enabled:true,registered:'Today',tested:'',test_text:'Never tested.',test_outcome:'',form,
    actions:{enable:'/enable',discover:'/discover',operations:'/operations',remove:'/remove'}};
  const catalog={company:'Fixture Company',rows:[row],update:'/connector/save',test:'/connector/test',teams:[{id:'eng',name:'Engineering'}],
    trust_stores:[{value:'system',label:'System',description:'System certificates'}],
    credential_modes:[{value:'per-user',label:'Per user',offered:true}],private_offered:true,direct_private_offered:true};
  data.snapshots.connector_catalog=catalog;
  await start(page, {data, hash: overviewHash});
  for (const [card, name, tab] of [['Model', 'Change model', 'models'], ['Connectors', 'Manage connectors', 'connectors'],
    ['Network', 'Manage network', 'network']] as const) {
    await page.getByRole('region', {name: card}).getByRole('link', {name}).click();
    await expect(page.locator(`#settings-${tab}-tab`)).not.toHaveAttribute('hidden');
    await expect(page.locator('#settings-overview-tab')).toHaveAttribute('hidden');
    await expect(page.getByRole('tab', {name: data_label(tab), exact: true})).toHaveAttribute('aria-selected', 'true');
    await expect(page.locator('#settings')).toBeVisible();
    await page.getByRole('tab', {name: 'Overview'}).click();
  }
});
function data_label(tab: string) {
  return ({models: 'Models', connectors: 'Connectors', network: 'Network', security: 'Security'} as Record<string, string>)[tab];
}

test('Overview shows each card only to a role with its tab', async ({page}) => {
  const expected: [OverviewRole, string[], boolean][] = [
    ['owner', ['You', 'Model', 'Connectors', 'Network'], true],
    ['company', ['You', 'Model', 'Connectors'], false],
    ['security', ['You', 'Network'], true]];
  for (const [role, cards, manager] of expected) {
    await start(page, {data: overviewData(role), hash: overviewHash});
    await expect(overviewCards(page)).toHaveText(cards);
    await expect(page.locator('#overview-person')).toHaveText(`alice@example.com · ${OVERVIEW_ROLES[role]}`);
    // Only a person who may set the logo sees Add logo.
    await expect(page.getByRole('link', {name: 'Add logo'})).toHaveCount(manager ? 1 : 0);
  }
});

test('Overview Add logo opens the logo section of the Security tab', async ({page}) => {
  await start(page, {data: overviewData('security'), hash: overviewHash});
  await page.getByRole('link', {name: 'Add logo'}).click();
  await expect(page.locator('#settings-security-tab')).not.toHaveAttribute('hidden');
  expect(page.url()).not.toContain('/company/security/');
});

/* The owner (2026-10-24): with an announcement above the top bar, the Admin drawer's tab row slid
 * under the top bar, so the Security tab could not be reached. Every fixed page sits below the
 * banners and the top bar together, at each banner height and at phone width. */
async function bannerAdmin(page: Page, width: number, notices: () => unknown[]) {
  await page.setViewportSize({width, height: 844});
  await page.route('https://app.test/api/announcements', route => route.fulfill({json: {
    server_now: announcementNow, poll_after_seconds: 1, announcements: notices()}}));
  const data = overviewData('owner');
  Object.assign(data, {announcements: {feed_url: '/api/announcements', dismiss_url: '/api/announcements/dismiss', context: 'server-owned-context'}});
  await start(page, {data, hash: overviewHash});
}
async function expectBelowTopBar(page: Page) {
  // The top bar measures again on the next frame after a notice changes size.
  // The owner (2026-11-03): a wide screen has no top bar, so the pages sit below the banners; a phone keeps its top bar.
  await expect.poll(() => page.evaluate(() => {
    const above = ['#console-top', '.announcement-banners', '#service-disconnected'].flatMap(selector => [...document.querySelectorAll(selector)])
      .map(element => element.getBoundingClientRect()).filter(box => box.height > 0 && box.top < innerHeight / 2);
    return document.getElementById('settings')!.getBoundingClientRect().top - Math.floor(Math.max(0, ...above.map(box => box.bottom)));
  })).toBeGreaterThanOrEqual(0);
  const tab = page.getByRole('tab', {name: 'Security', exact: true});
  await expect(tab).toBeVisible();
  // A phone's tab row scrolls sideways.
  await tab.scrollIntoViewIfNeeded();
  // Nothing covers the tab: the point at its centre belongs to it.
  expect(await tab.evaluate(item => { const box = item.getBoundingClientRect();
    return item.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2)); })).toBe(true);
}
for (const width of [1440, 390])
test(`an announcement leaves the Admin tabs below the top bar and usable (width ${width})`, async ({page}) => {
  let notices = [announcementItem({title: 'HELLO from Mars', message: 'Line one.\nLine two.\nLine three.\nLine four.'})];
  await bannerAdmin(page, width, () => notices);
  const banners = page.getByRole('region', {name: 'Announcements', exact: true});
  await expect(banners).toBeVisible();
  await expect(page.locator('#settings')).toBeVisible();
  await expectBelowTopBar(page);
  // A taller banner, with its full text open, moves the pages down with it.
  await banners.getByRole('button', {name: 'More: HELLO from Mars'}).click();
  await expect(banners).toContainText('Line four.');
  await expectBelowTopBar(page);
  await page.getByRole('tab', {name: 'Security', exact: true}).click({timeout: 2000});
  await expect(page.locator('#settings-security-tab')).not.toHaveAttribute('hidden');
  // Two banners, then none: the pages follow each height.
  notices = [announcementItem({title: 'HELLO from Mars'}), announcementItem({id: 'a0000000-0000-4000-8000-000000000002', title: 'Second notice', importance: 'Critical'})];
  await expect(banners.getByText('Second notice', {exact: true})).toBeVisible();
  await expectBelowTopBar(page);
  notices = [];
  await expect(banners).toHaveCount(0);
  await expectBelowTopBar(page);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('the lost-connection notice above the top bar leaves the Admin tabs usable', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  let probeStatus = 503;
  await start(page, {data: overviewData('owner'), hash: overviewHash, serviceProbeStatus: () => probeStatus});
  await expect(page.locator('#service-disconnected')).toContainText('Server connection lost.');
  await expect(page.locator('#settings')).toBeVisible();
  await expectBelowTopBar(page);
  probeStatus = 200;
  await page.getByRole('button', {name: 'Retry now'}).click();
  await expect(page.locator('#service-disconnected')).toHaveCount(0);
  await expectBelowTopBar(page);
});

/* The owner (2026-10-24): Go to names the Security settings for the people who manage them. */
test('Go to opens Security settings for a person who manages security', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  // The bootstrap offers the Security slot entries of the specs (none in the open specs).
  const data = overviewData('owner');
  data.shell.extensions = offered();
  await start(page, {data, hash: `#conversation=${conversation}`});
  await expect(page.locator('#go-to')).toBeVisible();
  await expect(page.locator('#settings')).toBeHidden();
  const dialog = page.getByRole('dialog', {name: 'Go to'});
  const input = dialog.getByRole('combobox');
  // From a closed drawer first.
  await page.keyboard.press('Control+k');
  await input.fill('security');
  // docs/editions.md: the open edition offers no slot entry of a Security section, so Go to has only the Security settings entry.
  await expect(dialog.getByRole('option')).toHaveText(['Admin › Security settings']);
  await page.keyboard.press('Escape');
  await page.keyboard.press('Control+k');
  await input.fill('security settings');
  await input.press('Enter');
  await expect(page.locator('#settings .page-centered-tabs .tab.active')).toHaveText('Security');
});

test('Go to has no Security entries for a person who cannot manage security', async ({page}) => {
  await start(page, {data: overviewData('company'), hash: `#conversation=${conversation}`});
  await expect(page.locator('#go-to')).toBeVisible();
  const dialog = page.getByRole('dialog', {name: 'Go to'});
  await page.keyboard.press('Control+k');
  await dialog.getByRole('combobox').fill('security');
  await expect(dialog.getByRole('option')).toHaveCount(0);
});

test('Overview says when the company has no model and links to add one', async ({page}) => {
  // The setup to-do list, its badge, and a member's choice to mark a step not needed.
  const step = (key: string, level: string, title: string, extra = {}) => ({key, level, title, why: `Why ${key}.`, state: 'open', detail: '',
    review: false, may: true, href: `#drawer=settings&tab=${key === 'model' ? 'models' : 'network'}`, who: '', security: false, ...extra});
  let steps = [step('model', 'required', 'Add a model'), step('network_policy', 'recommended', 'Save a network policy'),
    step('retention', 'recommended', 'Review conversation retention', {may: false, href: '', who: 'A security administrator'}),
    step('invite_people', 'recommended', 'Invite people', {state: 'done'}),
    step('connectors', 'optional', 'Add a connector'), step('groups', 'optional', 'Create groups', {state: 'done'}),
    step('web_search', 'optional', 'Set up web search', {state: 'partial', detail: 'Web search is on, but it needs a valid key.'})];
  const posts: unknown[] = [];
  await start(page, {data: overviewData('company', {model: false}), hash: overviewHash});
  // After start, so this route answers first; opening the Overview again reads the list.
  await page.route('**/company/setup/api/', route => {
    if (route.request().method() === 'POST') {
      const body = route.request().postDataJSON();
      posts.push(body);
      steps = steps.map(row => row.key === body.step ? {...row, state: 'dismissed'} : row);
    }
    const main = steps.filter(row => row.level !== 'optional');
    const open = main.filter(row => ['open', 'partial'].includes(row.state) && row.may).length;
    return route.fulfill({json: {steps, open, done: main.filter(row => row.state === 'done').length, total: main.length}});
  });
  await page.locator('#settings').getByRole('tab', {name: 'Models'}).click();
  await page.locator('#settings').getByRole('tab', {name: /Overview/}).click();
  const setup = page.getByRole('region', {name: 'Setup'});
  // A checklist: every step with a mark for its state, and the progress of the main steps.
  await expect(setup.locator('.setup-list').first().locator('strong')).toHaveText(['Add a model', 'Save a network policy', 'Review conversation retention', 'Invite people']);
  await expect(setup.locator('.setup-count')).toHaveText('1 of 4 done');
  await expect(setup.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '1');
  await expect(setup.locator('[data-step="invite_people"] .setup-check')).toHaveAccessibleName('Done');
  await expect(setup.locator('[data-step="invite_people"]').getByRole('link')).toHaveCount(0);
  await expect(setup.locator('[data-step="model"] .setup-check')).toHaveAccessibleName('Not done');
  await expect(setup.locator('[data-step="model"]')).toContainText('Required');
  await expect(setup.locator('[data-step="model"]').getByRole('button', {name: /not needed/})).toHaveCount(0);
  await expect(setup.locator('[data-step="retention"]')).toContainText('A security administrator can do this.');
  await expect(setup.locator('[data-step="retention"]').getByRole('link')).toHaveCount(0);
  await expect(page.locator('#settings').getByRole('tab', {name: /Overview/}).locator('.setup-badge')).toHaveText('2');
  await setup.locator('[data-step="network_policy"]').getByRole('button', {name: 'Save a network policy: not needed'}).click();
  await expect(page.locator('#settings').getByRole('tab', {name: /Overview/}).locator('.setup-badge')).toHaveText('1');
  expect(posts).toEqual([{step: 'network_policy', action: 'dismiss'}]);
  await expect(setup.locator('[data-step="network_policy"] .setup-check')).toHaveAccessibleName('Not needed');
  await expect(setup.locator('[data-step="network_policy"]').getByRole('button', {name: 'Show again'})).toBeVisible();
  await expect(setup.locator('summary')).toHaveText('If you need it · 1 of 3 done');
  await setup.locator('summary').click();
  await expect(setup.locator('.setup-more')).toContainText('Add a connector');
  const started = setup.locator('[data-step="web_search"]');
  await expect(started.locator('.setup-check')).toHaveAccessibleName('Partly done');
  await expect(started).toContainText('Web search is on, but it needs a valid key.');
  await expect(started.getByRole('link', {name: 'Continue →'})).toBeVisible();
  if (process.env.LAYOUT_PROOF_DIR) await setup.screenshot({path: resolve(process.env.LAYOUT_PROOF_DIR, 'setup-checklist.png')});
  const model = page.getByRole('region', {name: 'Model'});
  await expect(model).toContainText('Your company has no model yet.');
  await setup.locator('[data-step="model"]').getByRole('link', {name: 'Set up →'}).click();
  await expect(page.locator('#settings-models-tab')).not.toHaveAttribute('hidden');
  await page.locator('#settings').getByRole('tab', {name: /Overview/}).click();
  await model.getByRole('link', {name: 'Add a model'}).click();
  await expect(page.locator('#settings-models-tab')).not.toHaveAttribute('hidden');
});

test('Overview fits a phone and stays readable in every scheme', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  await start(page, {data: overviewData('owner', {theme: SCHEMES[0][0], logo: true}), hash: overviewHash});
  await expect(overviewCards(page)).toHaveCount(4);
  const view = page.locator('#company-overview-view');
  const fit = await view.evaluate(element => ({page: document.documentElement.scrollWidth <= innerWidth,
    drawer: document.querySelector('#settings')!.scrollWidth <= document.querySelector('#settings')!.clientWidth + 1,
    columns: new Set([...element.querySelectorAll('.overview-card')].map(card => Math.round(card.getBoundingClientRect().left))).size,
    inside: [...element.querySelectorAll('.overview-card')].every(card => card.getBoundingClientRect().right <= innerWidth)}));
  expect(fit).toEqual({page: true, drawer: true, columns: 1, inside: true});
  const background = (element: Element) => {
    for (let node: Element | null = element; node; node = node.parentElement) {
      const colour = getComputedStyle(node).backgroundColor;
      if (!/rgba\(.*, 0\)$|transparent/.test(colour)) return colour;
    }
    return 'rgb(255, 255, 255)';
  };
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
    const colours = await view.evaluate((element, source) => {
      const backgroundOf = new Function('return ' + source)();
      return [...element.querySelectorAll('h2, #overview-person, .overview-card h3, dt, dd, .overview-card p, .overview-card li, .overview-manage')]
        .map(text => [text.textContent, getComputedStyle(text).color, backgroundOf(text)]);
    }, background.toString());
    expect(colours.length).toBeGreaterThan(10);
    for (const [text, colour, back] of colours)
      expect(contrastRatio(parseRgb(colour!), parseRgb(back!)), `${text} in ${theme}`).toBeGreaterThanOrEqual(4.5);
  }
  expect(await view.locator('.overview-card').first().evaluate(card => getComputedStyle(card).borderRadius)).toBe('10px');
});

test('chat commands: unknown and ordinary slash text is sent unchanged, and // sends one slash', async ({page}) => {
  const sent: string[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
  }});
  await expect(page.locator('#chat-text')).toBeEnabled();
  // ADR 0290: /compact is an ordinary message too; the host reads it.
  for (const text of ['/etc/hosts is broken', '/skills2', '/Skills', '/new plan for Monday', '/ is the root', '/nosuch',
                      '/compact', '/compact launch date']) {
    await typeAndSend(page, text);
    await expect.poll(() => sent.at(-1)).toBe(text);
    await expect(page.locator('#chat-text')).toHaveValue('');
  }
  await typeAndSend(page, '//help');
  await expect.poll(() => sent.at(-1)).toBe('/help');
  await expect(page.locator('#chat-text')).toHaveValue('');
  await expect(page.locator('#chat-command-help')).toHaveCount(0);
  await typeAndSend(page, '/help');
  await expect(page.locator('#chat-command-help')).toContainText('/compact [focus]');
  await expect(page.locator('#chat-command-help')).toContainText('/artifact [diagram | dashboard | explainer] topic');
});

test('chat commands: /new starts a new conversation, and a retried /new is only text', async ({page}) => {
  const sent: string[] = [], creates: unknown[] = [];
  let turns: unknown[] = [{message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: '10000000-0000-4000-8000-000000000001',
    text: 'Question 1', chunks: ['Answer 1'], state: 'completed', outcome: 'completed', actions: []}];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
    if (action === 'create') { creates.push(body); return {json: conversation}; }
    if (action === 'history_page') return {json: {turns, next_before: null}};
  }});
  // A retried "/new" is sent again as text.
  await expect(page.locator('#chat-text')).toBeEnabled();
  turns = [failedTurn('/new')];
  await typeAndSend(page, 'Show the failed turn');
  await expect.poll(() => sent.length).toBe(1);
  await expect(page.locator('#chat-text')).toHaveValue('');
  await expect(page.locator('#send-chat')).toBeDisabled();
  await page.getByRole('button', {name: 'Retry', exact: true}).click();
  await expect.poll(() => sent).toEqual(['Show the failed turn', '/new']);
  // Retry puts "/new" in the field and holds the composer until its send settles.
  // The route records the request before that, and a send typed meanwhile is ignored.
  // The field empties only when the retried send settles.
  await expect(page.locator('#chat-text')).toHaveValue('');
  expect(creates).toEqual([]);
  // The member's own /new starts a new conversation, with no question and no message.
  // The command holds the composer until the create response arrives, and only then empties the field.
  for (const [index, command] of ['/new', '/reset', '/clear'].entries()) {
    await typeAndSend(page, command);
    await expect.poll(() => creates.length).toBe(index + 1);
    await expect(page.locator('#chat-text')).toHaveValue('');
    await expect(page.locator('#chat-command-status')).toHaveText('A new conversation started.');
  }
  expect(sent).toEqual(['Show the failed turn', '/new']);
});

test('chat commands: /retry sends the failed message again, and nothing to retry is a plain message', async ({page}) => {
  const sent: string[] = [];
  let turns: unknown[] = [failedTurn('Question 1')];
  await start(page, {hash: '#conversation=' + conversation, chat: async (action, body) => {
    if (action === 'submit') {
      sent.push(body.text);
      // Request arrival precedes completion of the composer's pending send.
      if (body.text === 'Next') await new Promise(done => setTimeout(done, 700));
      return {json: {}};
    }
    if (action === 'history_page') return {json: {turns, next_before: null}};
  }});
  await expect(page.getByRole('button', {name: 'Retry', exact: true})).toBeVisible();
  await typeAndSend(page, '/retry');
  await expect.poll(() => sent).toEqual(['Question 1']);
  await expect(page.locator('#chat-text')).toHaveValue('');
  turns = [{...failedTurn('Question 1'), state: 'completed', outcome: 'completed', failure: undefined, chunks: ['Answer 1']}];
  await typeAndSend(page, 'Next');
  await expect.poll(() => sent.length).toBe(2);
  await expect(page.locator('#chat-text')).toHaveValue('');
  await typeAndSend(page, '/retry');
  await expect(page.locator('.chat-command-notice')).toHaveText('Retry works after a reply fails or stops.');
  await expect(page.locator('#chat-text')).toHaveValue('/retry');
  expect(sent).toEqual(['Question 1', 'Next']);
});

test('chat commands: /stop cancels the running reply as Stop does', async ({page}) => {
  const cancels: unknown[] = [];
  const running = {message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: '10000000-0000-4000-8000-000000000001',
    text: 'Question 1', chunks: [], state: 'admitted', outcome: 'incomplete', actions: []};
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'cancel') { cancels.push(body); return {json: {}}; }
    if (action === 'history_page') return {json: {turns: [running], next_before: null}};
  }});
  await expect(page.getByRole('button', {name: 'Stop', exact: true})).toHaveCount(1);
  await expect(page.locator('#chat-composer').getByRole('button', {name: 'Stop', exact: true})).toBeVisible();
  await typeAndSend(page, '/stop');
  await expect.poll(() => cancels).toEqual([{run: running.run}]);
  await expect(page.locator('#chat-command-status')).toHaveText('Stopping the reply.');
});

test('chat commands: /bot switches by name, and a missing or unknown name is a plain message', async ({page}) => {
  const otherBot = '30000000-0000-4000-8000-000000000002';
  const otherConversation = '20000000-0000-4000-8000-000000000002';
  const sent: string[] = [];
  await start(page, {chat: (action, body) => {
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: otherBot, name: 'Writer'}]};
    if (action === 'ensure' && body.bot === otherBot) return {json: otherConversation};
    if (action === 'conversation_bot' && body.conversation === otherConversation) return {json: {bot: otherBot, bot_version: otherBot, name: 'Writer'}};
    if (action === 'history_page' && body.conversation === otherConversation) return {json: {turns: [], next_before: null}};
  }});
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await typeAndSend(page, '/agent');
  await expect(page.locator('.chat-command-notice')).toHaveText('Type /agent and the name of one of your agents.');
  await expect(page.locator('#chat-text')).toHaveValue('/agent');
  await typeAndSend(page, '/agent Nobody');
  await expect(page.locator('.chat-command-notice')).toHaveText('You have no agent called Nobody. Type /agent and the name of one of your agents.');
  await typeAndSend(page, '/bot writer');
  await expect(page.locator('#chat-bot-line')).toHaveText('Writer');
  await expect(page.locator('.chat-command-notice')).toHaveCount(0);
  expect(sent).toEqual([]);
});

test('chat commands open the same panels as their controls', async ({page}) => {
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  const posted = await botModels(page);
  await start(page, {hash: '#conversation=' + conversation});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/skills');
  await expect(page.locator('#chat-bot-skills')).toBeVisible();
  await page.keyboard.press('Escape');
  await typeAndSend(page, '/model');
  await expect(page.getByRole('listbox', {name: 'Choose a model'})).toBeVisible();
  await page.keyboard.press('Escape');
  expect(posted).toEqual([]);
  await typeAndSend(page, '/settings');
  await expect(page.locator('#chat-bot-edit')).toBeVisible();
  // The settings control focuses its editor on the next animation frame.
  await expect(page.locator('#chat-bot-edit').getByRole('button', {name: 'Model for this agent'})).toBeFocused();
  await typeAndSend(page, '/files');
  await expect(page.locator('#files-button')).toHaveAttribute('aria-current', 'page');
  await typeAndSend(page, '/link');
  await expect(page.locator('#chat-command-status')).toHaveText('The link to this conversation is copied.');
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('https://app.test/#conversation=' + conversation);
  await typeAndSend(page, '/routine');
  await expect(page.locator('#chat-text')).toHaveValue('Every weekday at 9:00, wake up and ');
  await page.locator('#chat-text').fill('');
  await typeAndSend(page, '/room');
  await expect(page.locator('.chat-command-notice')).toHaveText('Rooms are not available for your company.');
  const chooser = page.waitForEvent('filechooser');
  await typeAndSend(page, '/attach');
  await chooser;
  await typeAndSend(page, '/computer');
  await expect(page.locator('#app')).toHaveClass(/panel-shown/);
  await expect(page.locator('#computer')).toBeVisible();
  await expect(page.locator('.chat-command-notice')).toHaveCount(0);
  const pulse = page.locator('#screen .screen-pulse');
  await expect(pulse).toHaveAttribute('data-pulse-active', 'true');
  await expect(pulse).toHaveAttribute('data-pulse-run', '1');
  await typeAndSend(page, '/computer');
  await expect(pulse).toHaveAttribute('data-pulse-run', '2');
  await expect(pulse).toHaveAttribute('data-pulse-active', 'true');
  await expect(pulse).toHaveAttribute('data-pulse-active', 'false', {timeout: 3000});
  await typeAndSend(page, '/help');
  await expect(page.locator('#chat-command-help')).toContainText('/new, /reset, /clear');
});

test('chat commands in Simple mode say where bot settings and the model choice are', async ({page}) => {
  const data = bootstrap();
  Object.assign(data.member.appearance, {interface_mode: 'simple'});
  data.shell.desktop.configured = false;
  await botModels(page);
  await start(page, {data, hash: '#conversation=' + conversation});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/model');
  await expect(page.locator('.chat-command-notice')).toHaveText('Model choices are in the full layout. Choose Full in Account, Appearance.');
  await typeAndSend(page, '/settings');
  await expect(page.locator('#agent-settings')).toBeVisible();
  await expect(page.locator('#chat-bot-edit')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('#agent-settings')).toBeHidden();
  await typeAndSend(page, '/computer');
  await expect(page.locator('.chat-command-notice.refused')).toContainText("desktop isn't set up");
  await expect(page.locator('#screen .screen-pulse')).toHaveAttribute('data-pulse-active', 'false');
  await typeAndSend(page, '/skills');
  await expect(page.locator('#chat-bot-skills')).toBeVisible();
});

/* ADR 0202 amendment of 2026-10-22: /remember and /memory, through a fake guest
 * notes folder behind the Files edge notes routes. */
type FakeNotes = {bot: string; shared: string; profile?: string};
async function routeNotes(page: Page, {notes = {bot: '', shared: ''} as FakeNotes,
    status = {state: 'awake', generation: 3, upload: true, manage: true, skills: true, notes: true} as any} = {}) {
  const calls: {route: string; body: any}[] = [];
  const version = (text: string) => text ? text.length.toString(16).padStart(64, '0') : 'absent';
  await page.route('https://app.test/desktop/authorize', route => route.fulfill({json: {csrf: 'runtime-files-csrf', eligibility_pending: false}}));
  await page.route('https://app.test/workspace/files/status', route => route.fulfill({json: status}));
  await page.route('https://app.test/workspace/files/start', route => { calls.push({route: 'start', body: {}});
    return route.fulfill({status: 202, json: status}); });
  await page.route('https://app.test/workspace/notes/*', route => {
    const name = new URL(route.request().url()).pathname.split('/').at(-1)!;
    expect(route.request().headers()['x-csrftoken']).toBe('runtime-files-csrf');
    const body = route.request().postDataJSON();
    calls.push({route: name, body});
    if (status.state !== 'awake') return route.fulfill({status: 409, json: status});
    const key = body.scope as keyof FakeNotes, text = notes[key] ?? '';
    if (name === 'read') return route.fulfill({json: {scope: key, exists: !!text, version: version(text), text, size: text.length, limit: 16384}});
    if (name === 'append') {
      const line = `- ${body.date}: ${body.text}\n`;
      if (text.length + line.length > 16384) return route.fulfill({status: 422, json: {error: 'too-large'}});
      notes[key] = text + line;
      return route.fulfill({json: {scope: key, version: version(notes[key]), size: notes[key].length, limit: 16384}});
    }
    if (name === 'save') {
      if (body.version !== version(text)) return route.fulfill({status: 422, json: {error: 'changed'}});
      notes[key] = body.text;
      return route.fulfill({json: {scope: key, version: version(body.text), size: body.text.length, limit: 16384}});
    }
    return route.fulfill({status: 404, body: ''});
  });
  return calls;
}

test('/remember saves to this bot\'s notes and /remember shared to the shared notes, without a model turn', async ({page}) => {
  const sent: string[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
  }});
  const notes = {bot: '', shared: ''};
  const calls = await routeNotes(page, {notes});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/remember Prefers metric units.');
  await expect(page.locator('.chat-command-notice')).toHaveText("Saved to this agent's notes.");
  await expect(page.locator('#chat-text')).toHaveValue('');
  const append = calls.find(call => call.route === 'append')!.body;
  expect(append).toEqual({scope: 'bot', bot, text: 'Prefers metric units.', date: expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/)});
  expect(notes.bot).toBe(`- ${append.date}: Prefers metric units.\n`);
  await typeAndSend(page, '/remember shared The team is in Berlin.');
  await expect(page.locator('.chat-command-notice')).toHaveText('Saved to the shared notes of your agents.');
  expect(calls.filter(call => call.route === 'append').at(-1)!.body).toMatchObject({scope: 'shared', bot: '', text: 'The team is in Berlin.'});
  // A missing argument says what to type; // sends the text to the bot as a message.
  await typeAndSend(page, '/remember');
  await expect(page.locator('.chat-command-notice')).toHaveText('Type /remember and what this agent should remember.');
  await typeAndSend(page, '/remember shared');
  await expect(page.locator('.chat-command-notice')).toHaveText('Type /remember shared and what all your agents should remember.');
  expect(sent).toEqual([]);
  await typeAndSend(page, '//remember this as a message');
  await expect.poll(() => sent).toEqual(['/remember this as a message']);
  expect(calls.filter(call => call.route === 'append')).toHaveLength(2);
  await page.locator('#chat-text').fill('/rem');
  await expect(page.getByRole('listbox', {name: 'Commands'}).getByRole('option')).toHaveText([/^\/remember text\s*Save a note for this agent/]);
});

test('/remember says when the notes are full, the computer is off, or the text looks like a secret', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation});
  const status = {state: 'awake', generation: 3, upload: true, manage: true, skills: true, notes: true};
  const calls = await routeNotes(page, {notes: {bot: 'x'.repeat(16380), shared: ''}, status});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/remember one more fact');
  await expect(page.locator('.chat-command-notice')).toHaveText("This agent's notes are full. Type /memory to tidy them, then try again.");
  // A refused command keeps the text, so the member can send it again.
  await expect(page.locator('#chat-text')).toHaveValue('/remember one more fact');
  await page.route('https://app.test/workspace/notes/append', route => route.fulfill({status: 422,
    json: {error: 'invalid-note', message: 'This looks like a password, key or token. Notes are not a safe place for secrets, so it was not saved.'}}));
  await typeAndSend(page, '/remember my password is hunter2!');
  await expect(page.locator('.chat-command-notice')).toHaveText(/^This looks like a password, key or token\./);
  await page.unroute('https://app.test/workspace/notes/append');
  Object.assign(status, {state: 'asleep', generation: null, notes: false});
  // The keystroke start is refused here, so the command offers Start computer (owner request 2026-10-23).
  let refusedOnce = false;
  await page.route('https://app.test/workspace/files/start', route => {
    if (refusedOnce) return route.fallback();
    refusedOnce = true;
    return route.fulfill({status: 409, json: status});
  });
  await typeAndSend(page, '/remember a fact for later');
  await expect(page.locator('.chat-command-notice')).toHaveText('Your computer is off. Start it, then try again.');
  await page.getByRole('button', {name: 'Start computer', exact: true}).click();
  await expect(page.locator('.chat-command-notice')).toHaveText('Starting your computer. Send the note again when it is on.');
  expect(calls.filter(call => call.route === 'start')).toHaveLength(1);
  await expect(page.locator('#chat-text')).toHaveValue('/remember a fact for later');
  // An image without workspace-notes-v1 says so plainly and suggests asking the bot.
  Object.assign(status, {state: 'awake', generation: 3, notes: false});
  await page.route('https://app.test/workspace/notes/append', route => route.fulfill({status: 404, json: {error: 'feature-missing'}}));
  await typeAndSend(page, '/remember a fact for later');
  await expect(page.locator('.chat-command-notice')).toHaveText(/^Your computer cannot change notes from here yet\. Ask your agent to remember it/);
});

/* Owner, 2026-10-23: a saved note is plain to see. The conversation gets a local row where the
 * command was typed, and the composer line is in the success colour; a refusal is in the danger colour. */
test('/remember leaves a local confirmation row with the saved text and Open notes, and a success line above the field', async ({page}) => {
  await page.clock.install();
  const sent: string[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
  }});
  const calls = await routeNotes(page);
  await expect(page.locator('#chat-text')).toBeEnabled();
  const long = 'Prefers metric units and answers under 200 words, with the sources linked at the end of every reply to a question.';
  await typeAndSend(page, '/remember ' + long);
  const row = page.locator('.chat-local-notice');
  await expect(row).toHaveCount(1);
  await expect(row.locator('.chat-local-notice-title')).toHaveText("Saved to this agent's notes");
  await expect(row.locator('svg.chat-local-notice-icon')).toHaveAttribute('aria-hidden', 'true');
  const quote = row.locator('q.chat-local-notice-quote');
  await expect(quote).toHaveText(long);
  await expect(quote).toHaveAttribute('title', long);
  // One line, cut with an ellipsis; the title holds the whole text.
  expect(await quote.evaluate(node => { const style = getComputedStyle(node);
    return [style.whiteSpace, style.textOverflow, node.scrollWidth > node.clientWidth, node.getBoundingClientRect().height < 30]; }))
    .toEqual(['nowrap', 'ellipsis', true, true]);
  // The row follows the turn that was newest when the command ran; it is not a message.
  expect(await page.getByText('Question 1', {exact: true}).evaluate((turn, notice) => !!(turn.compareDocumentPosition(notice!) & Node.DOCUMENT_POSITION_FOLLOWING),
    await row.elementHandle())).toBe(true);
  expect(sent).toEqual([]);
  // The composer line: a check in the success colour, and the same words in the role=status region.
  const line = page.locator('.chat-command-notice');
  await expect(line).toHaveText("Saved to this agent's notes.");
  await expect(line).toHaveClass(/\bsuccess\b/);
  await expect(line.locator('svg.chat-command-mark')).toBeVisible();
  const success = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--success').trim());
  expect(success).toMatch(/^#[0-9a-f]{6}$/);
  await expect(line).toHaveCSS('color', cssRgb(success));
  await expect(page.locator('#chat-command-status')).toHaveText("Saved to this agent's notes.");
  // Typing does not take the line away; ten seconds do.
  await page.locator('#chat-text').fill('Next question');
  await expect(line).toBeVisible();
  await page.clock.fastForward(10_500);
  await expect(line).toHaveCount(0);
  // Open notes runs /memory: the notes open beside the chat.
  await row.getByRole('button', {name: 'Open notes'}).click();
  await expect(page.getByRole('article', {name: 'Pane: Notes'})).toBeVisible();
  await page.locator('#chat-text').fill('');
  await typeAndSend(page, '/remember shared The team is in Berlin.');
  await expect(row).toHaveCount(2);
  await expect(row.nth(1).locator('.chat-local-notice-title')).toHaveText('Saved to the shared notes');
  await expect(row.nth(1).locator('q')).toHaveText('The team is in Berlin.');
  expect(calls.filter(call => call.route === 'append')).toHaveLength(2);
});

test('a refused /remember is in the danger style with a cross and leaves no confirmation row', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation});
  await routeNotes(page, {notes: {bot: 'x'.repeat(16380), shared: ''}});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/remember one more fact');
  const line = page.locator('.chat-command-notice');
  await expect(line).toHaveText("This agent's notes are full. Type /memory to tidy them, then try again.");
  await expect(line).toHaveClass(/\brefused\b/);
  await expect(line).not.toHaveClass(/\bsuccess\b/);
  await expect(line.locator('svg.chat-command-mark')).toBeVisible();
  const danger = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--danger').trim());
  await expect(line).toHaveCSS('color', cssRgb(danger));
  await expect(page.locator('#chat-command-status')).toHaveText("This agent's notes are full. Type /memory to tidy them, then try again.");
  await expect(page.locator('.chat-local-notice')).toHaveCount(0);
  // A neutral answer stays muted, without a mark.
  await typeAndSend(page, '/skills');
  await expect(line).toHaveText('Skills are open.');
  await expect(line).not.toHaveClass(/\b(success|refused)\b/);
  await expect(line.locator('svg')).toHaveCount(0);
});

test('command outcomes and inline confirmation buttons are readable and look like buttons in every scheme', async ({page}) => {
  const data = bootstrap();
  data.member.appearance = {...data.member.appearance, theme: SCHEMES[0][0]};
  await start(page, {data, hash: '#conversation=' + conversation});
  await routeNotes(page, {notes: {bot: '', shared: 'x'.repeat(16380)}});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/remember Prefers metric units.');
  const row = page.locator('.chat-local-notice');
  await expect(row).toBeVisible();
  const line = page.locator('.chat-command-notice.success');
  const looks = (element: import('@playwright/test').Locator) => element.evaluate(node => {
    const style = getComputedStyle(node), box = node.getBoundingClientRect();
    const seen = (color: string) => color !== 'transparent' && !/rgba\(.*,\s*0\)$/.test(color);
    return {filled: seen(style.backgroundColor), bordered: parseFloat(style.borderTopWidth) >= 1 && seen(style.borderTopColor), height: box.height};
  });
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    for (const [name, element] of [['row title', row.locator('.chat-local-notice-title')], ['row text', row.locator('q')],
        ['success line', line]] as const)
      expect(await contrast(element), `${theme} ${name}`).toBeGreaterThanOrEqual(4.5);
    const seen = await looks(row.getByRole('button', {name: 'Open notes'}));
    expect(seen.bordered, `${theme} Open notes border`).toBe(true);
    expect(seen.height).toBeGreaterThanOrEqual(36);
  }
  await typeAndSend(page, '/remember shared one more fact');
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    expect(await contrast(page.locator('.chat-command-notice.refused')), `${theme} refusal line`).toBeGreaterThanOrEqual(4.5);
  }
  await page.locator('#chat-text').fill('');
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {action: 'reset'}})));
  const ask = page.locator('.room-confirm');
  await expect(ask).toContainText('Start a new conversation with');
  const yes = ask.getByRole('button', {name: 'Start new conversation'}), keep = ask.getByRole('button', {name: 'Keep conversation'});
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const filled = await looks(yes), bordered = await looks(keep);
    expect(filled.filled, `${theme} Start new conversation fill`).toBe(true);
    expect(bordered.bordered, `${theme} Keep conversation border`).toBe(true);
    expect(Math.min(filled.height, bordered.height)).toBeGreaterThanOrEqual(36);
    expect(await contrast(yes), `${theme} Start new conversation text`).toBeGreaterThanOrEqual(4.5);
    expect(await contrast(keep), `${theme} Keep conversation text`).toBeGreaterThanOrEqual(4.5);
  }
  await page.evaluate(() => new Promise(done => requestAnimationFrame(done)));
  await page.keyboard.press('Tab');
  await expect(keep).toBeFocused();
  expect(await keep.evaluate(node => getComputedStyle(node).outlineStyle)).not.toBe('none');
  await page.keyboard.press('Escape');
  await expect(ask).toHaveCount(0);
});

test('/memory opens this bot\'s notes beside the chat to read and edit, with the shared notes one choice away', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation});
  const notes = {bot: '- 2026-10-20: Prefers metric units.\n', shared: '- 2026-10-21: The team is in Berlin.\n'};
  const calls = await routeNotes(page, {notes});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/memory');
  await expect(page.locator('#chat-command-status')).toHaveText('The notes of this agent are open.');
  const pane = page.getByRole('article', {name: 'Pane: Notes'});
  const field = pane.getByLabel('Notes of this agent');
  await expect(field).toHaveValue(notes.bot);
  await expect(pane).toContainText(`/run/workspace/hermes/memories/bots/${bot}/MEMORY.md`);
  await expect(pane).toContainText('They do not change your company\'s rules.');
  await field.fill('- 2026-10-20: Prefers metric units and short answers.\n');
  await pane.getByRole('button', {name: 'Save'}).click();
  await expect(pane.getByRole('status')).toHaveText('Saved the notes.');
  expect(calls.find(call => call.route === 'save')!.body).toEqual({scope: 'bot', bot,
    text: '- 2026-10-20: Prefers metric units and short answers.\n', version: (36).toString(16).padStart(64, '0')});
  expect(notes.bot).toBe('- 2026-10-20: Prefers metric units and short answers.\n');
  // The shared notes: every bot on the computer reads them.
  await pane.getByRole('button', {name: 'Shared'}).click();
  await expect(pane.getByRole('button', {name: 'Shared'})).toHaveAttribute('aria-pressed', 'true');
  await expect(pane.getByLabel('Shared notes')).toHaveValue(notes.shared);
  await expect(pane).toContainText('Every agent on your computer reads these notes');
  // A change on the computer after the member opened the notes fails closed.
  notes.shared += '- 2026-10-22: Saved by an agent meanwhile.\n';
  await pane.getByLabel('Shared notes').fill('replaced');
  await pane.getByRole('button', {name: 'Save'}).click();
  await expect(pane.getByRole('alert')).toHaveText('The notes changed on your computer after you opened them. Refresh, then edit them again.');
  expect(notes.shared).toContain('Saved by an agent meanwhile.');
  await pane.getByRole('button', {name: 'Refresh'}).click();
  await expect(pane.getByLabel('Shared notes')).toHaveValue(notes.shared);
  // /help lists both commands.
  await typeAndSend(page, '/help');
  await expect(page.locator('#chat-command-help')).toContainText('/remember text');
  await expect(page.locator('#chat-command-help')).toContainText('/memory');
});

test('/memory shows the user profile beside the notes, and how much of each the bots read', async ({page}) => {
  // The profile is USER.md, which every bot on the computer reads with the notes.
  await start(page, {hash: '#conversation=' + conversation});
  const notes = {bot: 'b'.repeat(2500), shared: '', profile: 'Name: Ana.\n\u00a7\nTime zone: Europe/Madrid.\n'};
  const calls = await routeNotes(page, {notes});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/memory');
  const pane = page.getByRole('article', {name: 'Pane: Notes'});
  await expect(pane.getByLabel('Notes of this agent')).toHaveValue(notes.bot);
  await expect(pane).toContainText('Agents read the first 2,200 of 2,500 characters before each reply.');
  await pane.getByRole('button', {name: 'Profile'}).click();
  await expect(pane.getByRole('button', {name: 'Profile'})).toHaveAttribute('aria-pressed', 'true');
  const field = pane.getByLabel('Your profile');
  await expect(field).toHaveValue(notes.profile);
  await expect(pane).toContainText('/run/workspace/hermes/memories/USER.md');
  await expect(pane).toContainText('Every agent on your computer reads it before each reply');
  await expect(pane).toContainText('(38 of 1,400 characters)');
  expect(calls.filter(call => call.route === 'read').at(-1)!.body).toEqual({scope: 'profile', bot: ''});
  await field.fill('Name: Ana Ruiz.\n');
  await pane.getByRole('button', {name: 'Save'}).click();
  await expect(pane.getByRole('status')).toHaveText('Saved the notes.');
  expect(calls.find(call => call.route === 'save')!.body).toEqual({scope: 'profile', bot: '', text: 'Name: Ana Ruiz.\n',
    version: (39).toString(16).padStart(64, '0')});
  expect(notes.profile).toBe('Name: Ana Ruiz.\n');
});

test('a turn that edited notes entries or the profile says so plainly', async ({page}) => {
  // The entry actions and the profile have their own words.
  const result = (id: string, round: number, action: string, scope: string) => notesResult(id, round,
    `{"success":true,"source":"x","trust":"untrusted-workspace","scope":"${scope}","notice":"x","action":"${action}","target":"x"}`);
  const call = (id: string, round: number, text: string) => ({type: 'tool_call', round, name: 'workspace_notes', origin: 'host-observed', call_id: id, text});
  const turns = notesTurn([
    call('p1', 1, '{"action":"add","content":"Name: Ana.","target":"profile"}'), result('p1', 2, 'add', 'user-profile-shared-by-bots'),
    call('r1', 2, '{"action":"replace","content":"Prefers tea.","old_text":"Prefers coffee.","scope":"agent"}'),
    result('r1', 3, 'replace', 'bot-own-note-within-shared-workspace'),
    call('d1', 3, '{"action":"remove","old_text":"Old fact."}'), result('d1', 4, 'remove', 'user-workspace-shared-by-bots')]);
  await start(page, {hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {turns, next_before: null}} : undefined});
  const turn = page.locator('article.chat-turn').last();
  await expect(turn.locator('.chat-notes-saved')).toHaveText(['✎ Updated your profile. Type /memory to see it.',
    "✎ Saved to this agent's notes. Type /memory to see them.", '✎ Removed from the shared notes. Type /memory to see them.']);
  await turn.locator('.toolchips-header').click();
  await expect(turn.locator('.toolchips-label')).toHaveText(['Updated your profile', 'Saved to notes', 'Removed from notes']);
});

test('a retried /remember is only text and writes no note', async ({page}) => {
  const sent: string[] = [];
  const turns: unknown[] = [failedTurn('/remember a retried fact')];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
    if (action === 'history_page') return {json: {turns, next_before: null}};
  }});
  const calls = await routeNotes(page);
  await expect(page.locator('#send-chat')).toBeDisabled();
  await page.getByRole('button', {name: 'Retry', exact: true}).click();
  await expect.poll(() => sent).toEqual(['/remember a retried fact']);
  expect(calls).toEqual([]);
});

test('/memory on a computer that is off starts it, waits, then opens the notes', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation});
  const status = {state: 'asleep', generation: null, upload: false, manage: false, skills: false, notes: false} as any;
  const calls = await routeNotes(page, {status, notes: {bot: '- 2026-10-20: Prefers metric units.\n', shared: ''}});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/memory');
  await expect(page.locator('#chat-computer-start')).toHaveText('Starting your computer…');
  // The status shows before the start request leaves, so wait for the route to see it.
  await expect.poll(() => calls.map(call => call.route)).toEqual(['start']);
  Object.assign(status, {state: 'awake', generation: 3, upload: true, manage: true, skills: true, notes: true});
  const pane = page.getByRole('article', {name: 'Pane: Notes'});
  await expect(pane.getByLabel('Notes of this agent')).toHaveValue('- 2026-10-20: Prefers metric units.\n');
  await expect(page.locator('#chat-computer-start')).toHaveCount(0);
  expect(calls.filter(call => call.route === 'start')).toHaveLength(1);
});

/* Owner request 2026-10-23: the first keystroke in the message field starts the member's own
 * computer when it is off, through the Files start route. A client convenience only. */
async function routeComputer(page: Page, status: any, start: (count: number) => {status: number} = () => ({status: 202})) {
  const counts = {status: 0, start: 0};
  await page.route('https://app.test/desktop/authorize', route => route.fulfill({json: {csrf: 'runtime-files-csrf', eligibility_pending: false}}));
  await page.route('https://app.test/workspace/files/status', route => { counts.status += 1; return route.fulfill({json: status}); });
  await page.route('https://app.test/workspace/files/start', route => {
    counts.start += 1;
    return route.fulfill({status: start(counts.start).status, json: status});
  });
  return counts;
}
const offStatus = () => ({state: 'asleep', generation: null, upload: false, manage: false, skills: false, notes: false} as any);
const onStatus = {state: 'awake', generation: 3, upload: true, manage: true, skills: true, notes: true};

test('the first keystroke starts a computer that is off, once; focus and a click do not', async ({page}) => {
  const warmups: unknown[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: action => { if (action === 'warmup') { warmups.push(action); return {json: {state: 'queued'}}; } }});
  const status = offStatus();
  const counts = await routeComputer(page, status);
  const field = page.locator('#chat-text');
  await expect(field).toBeEnabled();
  // The top bar chip reads the status once when the page opens (owner, 2026-10-23); its next read is 15 s later.
  await expect(page.locator('#computer-chip')).not.toHaveAttribute('data-state', 'checking');
  // The chip in the agent float makes the first status read when it shows; count from after it,
  // or a busy runner sees that read land during the wait below.
  await expect.poll(() => counts.status).toBeGreaterThan(0);
  const read = counts.status;
  await field.focus();
  await field.click();
  await page.waitForTimeout(300);
  expect(counts).toEqual({status: read, start: 0});
  await field.pressSequentially('Hello');
  await expect(page.locator('#chat-computer-start')).toHaveText('Starting your computer…');
  await expect(page.locator('#chat-computer-start')).toHaveAttribute('role', 'status');
  await field.pressSequentially(' there, more text');
  expect(counts.start).toBe(1);
  Object.assign(status, onStatus);
  await expect(page.locator('#chat-computer-start')).toHaveCount(0);
  await field.pressSequentially(' and more');
  await page.waitForTimeout(300);
  expect(counts.start).toBe(1);
  // The Files start replaces the ADR 0183 hint, whose prepared session would end unused after 60 seconds.
  expect(warmups).toEqual([]);
  await expect(field).toHaveValue('Hello there, more text and more');
});

test('typing does not start a computer that is on', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation});
  const counts = await routeComputer(page, onStatus);
  await expect(page.locator('#chat-text')).toBeEnabled();
  await expect(page.locator('#computer-chip')).not.toHaveAttribute('data-state', 'checking');
  // The chip in the agent float makes the first status read when it shows; count from after it.
  await expect.poll(() => counts.status).toBeGreaterThan(0);
  const read = counts.status;
  await page.locator('#chat-text').pressSequentially('Hello');
  await expect.poll(() => counts.status).toBe(read + 1);
  await page.waitForTimeout(300);
  expect(counts.start).toBe(0);
  await expect(page.locator('#chat-computer-start')).toHaveCount(0);
});

test('/remember while the computer starts waits for it, then saves the note', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation});
  const status = offStatus();
  const calls = await routeNotes(page, {status});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/remember Prefers metric units.');
  await expect(page.locator('#chat-computer-start')).toHaveText('Starting your computer…');
  // "Starting your computer…" shows before the start request reaches the fixture.
  await expect.poll(() => calls.map(call => call.route)).toEqual(['start']);
  Object.assign(status, onStatus);
  await expect(page.locator('.chat-command-notice')).toHaveText("Saved to this agent's notes.");
  await expect(page.locator('#chat-text')).toHaveValue('');
  expect(calls.map(call => call.route)).toEqual(['start', 'append']);
});

test('a refused start is shown once, and /remember then offers Start computer and keeps the text', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation});
  const counts = await routeComputer(page, offStatus(), count => ({status: count === 1 ? 409 : 202}));
  const field = page.locator('#chat-text');
  await expect(field).toBeEnabled();
  await field.pressSequentially('/remember a fact');
  await expect(page.locator('#chat-computer-start')).toHaveText('Your computer did not start.');
  await expect(page.locator('#chat-computer-start')).toHaveClass(/refused/);
  await field.pressSequentially(' for later');
  await page.waitForTimeout(300);
  expect(counts.start).toBe(1);
  await page.keyboard.press('Escape');
  await field.press('Enter');
  await expect(page.locator('#chat-computer-start')).toHaveCount(0);
  await expect(page.locator('.chat-command-notice')).toHaveText('Your computer is off. Start it, then try again.');
  await expect(field).toHaveValue('/remember a fact for later');
  expect(counts.start).toBe(1);
  await expect(page.locator('.chat-command-notice')).toHaveClass(/\brefused\b/);
  // The offered control is a bordered button at least 36 px tall, not text (owner, 2026-10-23).
  const offered = page.getByRole('button', {name: 'Start computer', exact: true});
  expect(await offered.evaluate(node => { const style = getComputedStyle(node);
    return [parseFloat(style.borderTopWidth) >= 1, style.borderTopColor !== 'rgba(0, 0, 0, 0)', node.getBoundingClientRect().height >= 36]; }))
    .toEqual([true, true, true]);
  await offered.click();
  await expect(page.locator('.chat-command-notice')).toHaveText('Starting your computer. Send the note again when it is on.');
  await expect(page.locator('.chat-command-notice')).not.toHaveClass(/\b(success|refused)\b/);
  expect(counts.start).toBe(2);
});

/* One computer controller. Files, the chip, the keystroke start and /remember share
 * one status poll, one start request, and one wait with a time limit. */
test('Files, the chip, the keystroke start and a waiting /remember share one status poll', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await pausedRequestClock(page, {observe: COMPUTER_CLOCK_REQUESTS, timestamps: ['/workspace/files/status']});
  await start(page, {files: true, hash: '#conversation=' + conversation});
  const status = offStatus();
  const calls = await routeNotes(page, {status});
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'off');
  // The owner (2026-11-07): Files is a My Work entry with Alerts.
  await page.locator('#files-button').click();
  await expect(page.locator('#rail-files')).toBeVisible();
  // Files starts a computer that is off once; the keystroke and /remember join that start.
  await expect.poll(() => calls.filter(call => call.route === 'start').length).toBe(1);
  await typeAndSend(page, '/remember Prefers metric units.');
  await stepRequestClock(page, 3_000);
  const from = await page.evaluate(() => (window as any).requestClockFixture.times.length);
  await stepRequestClock(page, 20_000);
  const times: number[] = await page.evaluate(() => (window as any).requestClockFixture.times);
  const gaps = times.slice(from).map((time, index, all) => index ? time - all[index - 1] : Infinity);
  // One chain asks every 2 s while a command waits; two pollers would ask closer together.
  expect(times.length - from).toBeGreaterThanOrEqual(8);
  expect(times.length - from).toBeLessThanOrEqual(11);
  expect(Math.min(...gaps)).toBeGreaterThanOrEqual(1_500);
  expect(calls.filter(call => call.route === 'start')).toHaveLength(1);
  Object.assign(status, onStatus);
  await stepRequestClock(page, 2_500);
  await expect(page.locator('.chat-command-notice')).toHaveText("Saved to this agent's notes.");
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'on');
  expect(calls.map(call => call.route)).toEqual(['start', 'append']);
});

test('a start is sent once while it runs, from the chip, the keystroke, /remember and Files', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await start(page, {files: true, hash: '#conversation=' + conversation});
  const status = offStatus();
  const calls = await routeNotes(page, {status});
  let release!: () => void;
  const held = new Promise<void>(resolve => { release = resolve; });
  await page.route('https://app.test/workspace/files/start', async route => {
    calls.push({route: 'start', body: {}});
    await held;
    return route.fulfill({status: 202, json: status});
  });
  const chip = page.locator('#computer-chip');
  await expect(chip).toHaveAttribute('data-state', 'off');
  await chip.click();
  await expect(chip).toHaveAttribute('data-state', 'starting');
  // While the request runs, the keystroke, /remember and a second chip click send no second start.
  await page.locator('#chat-text').pressSequentially('Hi');
  await typeAndSend(page, '/remember Prefers metric units.');
  await chip.click();
  await page.waitForTimeout(300);
  expect(calls.filter(call => call.route === 'start')).toHaveLength(1);
  release();
  await expect(page.locator('#chat-computer-start')).toHaveText('Starting your computer…');
  // After the answer the start waits for the computer; Files does not send it again.
  // The owner (2026-11-07): Files is a My Work entry with Alerts.
  await page.locator('#files-button').click();
  await expect(page.locator('#rail-files')).toContainText('Starting your computer…');
  await page.locator('#rail-files').click();
  await page.waitForTimeout(300);
  expect(calls.filter(call => call.route === 'start')).toHaveLength(1);
  Object.assign(status, onStatus);
  await expect(page.locator('.chat-command-notice')).toHaveText("Saved to this agent's notes.");
  expect(calls.map(call => call.route)).toEqual(['start', 'append']);
});

test('a command waits for the computer only until its time limit, then offers Start computer and the poll slows', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await pausedRequestClock(page, {observe: COMPUTER_CLOCK_REQUESTS});
  await start(page, {hash: '#conversation=' + conversation});
  const status = offStatus();
  const calls = await routeNotes(page, {status});
  let reads = 0;
  await page.route('https://app.test/workspace/files/status', route => { reads += 1; return route.fulfill({json: status}); });
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'off');
  await typeAndSend(page, '/remember a fact for later');
  await expect(page.locator('#chat-computer-start')).toHaveText('Starting your computer…');
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'starting');
  // The computer never comes on: the wait ends after 90 s.
  await stepRequestClock(page, 92_000, {step: 1_000});
  await expect(page.locator('.chat-command-notice')).toHaveText('Your computer is off. Start it, then try again.');
  await expect(page.locator('#chat-computer-start')).toHaveCount(0);
  await expect(page.locator('#chat-text')).toHaveValue('/remember a fact for later');
  expect(calls.map(call => call.route)).toEqual(['start']);
  // No command waits now, so the one poll asks every 5 s while the start runs, not every 2 s.
  const read = reads;
  await stepRequestClock(page, 20_000, {step: 1_000});
  expect(reads - read).toBeGreaterThanOrEqual(3);
  expect(reads - read).toBeLessThanOrEqual(5);
  // A start that the status reports reads as Starting, not unavailable, until the start time limit.
  // (a start still off 125 s after it was accepted did not start, so the status changes before that.)
  await stepRequestClock(page, 5_000, {step: 1_000});
  Object.assign(status, {state: 'starting'});
  await stepRequestClock(page, 6_000, {step: 1_000});
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'starting');
  await stepRequestClock(page, 175_000, {step: 1_000});
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'starting');
  await stepRequestClock(page, 10_000, {step: 1_000});
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'unavailable');
  await expect(page.locator('#computer-chip')).toHaveAttribute('aria-label', /did not start in time/);
  expect(calls.map(call => call.route)).toEqual(['start']);
});

test('the Admin assistant composer never starts the computer', async ({page}) => {
  // The first page after a sign-in starts the computer once, with no click.
  // The server clears its mark, so a reload asks nothing (tenancy.test_bootstrap).
  const signedIn = bootstrap() as any;
  signedIn.start_computer = true;
  // Right after a sign-in the edge can refuse with 403 until it holds the session:
  // the start is tried again after 1 and 3 seconds, and the chip shows Starting, never Unavailable.
  const started = await routeComputer(page, offStatus(), count => ({status: count < 3 ? 403 : 202}));
  await page.addInitScript(() => {
    (window as any).chipStates = [];
    new MutationObserver(() => {
      const state = document.querySelector('#computer-chip')?.getAttribute('data-state');
      if (state && (window as any).chipStates.at(-1) !== state) (window as any).chipStates.push(state);
    }).observe(document, {subtree: true, attributes: true, attributeFilter: ['data-state'], childList: true});
  });
  await start(page, {data: signedIn, files: true, hash: '#conversation=' + conversation});
  await expect.poll(() => started.start, {timeout: 10_000}).toBe(3);
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'starting');
  await page.waitForTimeout(300);
  expect(started.start).toBe(3);
  expect(await page.evaluate(() => (window as any).chipStates)).not.toContain('unavailable');
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data, hash: '#conversation=' + conversation});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: []}}));
  const counts = await routeComputer(page, offStatus());
  await expect(page.locator('#chat-text')).toBeEnabled();
  await expect(page.locator('#computer-chip')).not.toHaveAttribute('data-state', 'checking');
  // The chip in the agent float makes the first status read when it shows; count from after it.
  await expect.poll(() => counts.status).toBeGreaterThan(0);
  const read = counts.status;
  await page.locator('#admin-assistant-entry').click();
  await expect(page.locator('#assistant-main')).toBeVisible();
  await page.locator('#assistant-text').pressSequentially('Invite bob@example.com');
  await page.waitForTimeout(300);
  expect(counts.start).toBe(0);
  // The hash navigation keeps this document, so the sign-in start above is still in flight; reads its
  // status on while it runs, also with the chip hidden. The composer itself reads nothing.
  expect(counts.status - read).toBeLessThanOrEqual(1);
});

test('a turn that saved or cleared notes shows it plainly, under the answer and in its steps', async ({page}) => {
  const turns = [{message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: '10000000-0000-4000-8000-000000000001',
    text: 'I prefer metric units.', chunks: ['Noted.'], state: 'completed', outcome: 'completed', actions: [
      {type: 'tool_call', round: 1, name: 'workspace_notes', origin: 'host-observed', call_id: 'n1', text: '{"action":"inspect_all"}', preload: true},
      {type: 'tool_result', round: 2, name: 'workspace_notes', origin: 'guest-declared', call_id: 'n1', text: '{"success":true,"action":"inspect_all"}'},
      {type: 'tool_call', round: 2, name: 'workspace_notes', origin: 'host-observed', call_id: 'n2', text: '{"action":"append","content":"- Prefers metric units.","scope":"agent"}'},
      {type: 'tool_result', round: 3, name: 'workspace_notes', origin: 'guest-declared', call_id: 'n2',
        text: '{"success":true,"source":"workspace:hermes/memories/bots/MEMORY.md","trust":"untrusted-workspace","scope":"bot-own-note-within-shared-workspace","notice":"x","action":"append","exists":true}'},
      {type: 'tool_call', round: 3, name: 'workspace_notes', origin: 'host-observed', call_id: 'n3', text: '{"action":"clear","scope":"shared","version":"absent"}'},
      {type: 'tool_result', round: 4, name: 'workspace_notes', origin: 'guest-declared', call_id: 'n3',
        text: '{"success":true,"source":"workspace:hermes/memories/MEMORY.md","trust":"untrusted-workspace","scope":"user-workspace-shared-by-bots","notice":"x","action":"clear","existed":true}'}]}];
  await start(page, {hash: '#conversation=' + conversation, chat: action => {
    if (action === 'history_page') return {json: {turns, next_before: null}};
  }});
  const turn = page.locator('article.chat-turn').last();
  await expect(turn.locator('.chat-notes-saved')).toHaveText(["✎ Saved to this agent's notes. Type /memory to see them.",
    '✎ Cleared the shared notes. Type /memory to see them.']);
  await turn.locator('.toolchips-header').click();
  await expect(turn.locator('.toolchips-label')).toHaveText(['Saved to notes', 'Cleared notes']);
});

// 2026-10-22: the guest refused an append that named a version, and the step still read
// "Saved to notes". The words follow the call's own result, paired by call id.
const REFUSED = '{"success":false,"error":"inspect takes only action; append takes content; update takes content and version; clear takes version; each may name a scope, shared or agent. The version comes from inspect."}';
const SAVED_SHARED = '{"success":true,"source":"workspace:hermes/memories/MEMORY.md","trust":"untrusted-workspace","scope":"user-workspace-shared-by-bots","notice":"x","action":"append","exists":true}';
const notesTurn = (actions: unknown[], extra: Record<string, unknown> = {}) => [{message: '00000000-0000-4000-8000-000000000002', cursor: 1,
  run: '10000000-0000-4000-8000-000000000002', text: 'Remember that my birthday is Oct 4 1964.', chunks: ['Noted.'],
  state: 'completed', outcome: 'completed', actions, ...extra}];
const appendCall = (id: string, round: number, version = false) => ({type: 'tool_call', round, name: 'workspace_notes', origin: 'host-observed', call_id: id,
  text: '{"action":"append","content":"- Birthday: October 4, 1964.","scope":"shared"' + (version ? ',"version":"60828d"' : '') + '}'});
const notesResult = (id: string, round: number, text: string) => ({type: 'tool_result', round, name: 'workspace_notes', origin: 'guest-declared', call_id: id, text});

test('a refused notes save reads as failed, and the next save that worked reads as saved', async ({page}) => {
  const turns = notesTurn([appendCall('a1', 1, true), notesResult('a1', 2, REFUSED), appendCall('a2', 2), notesResult('a2', 3, SAVED_SHARED)]);
  await start(page, {hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {turns, next_before: null}} : undefined});
  const turn = page.locator('article.chat-turn').last();
  await expect(turn.locator('.chat-notes-saved')).toHaveText(['✎ Saved to the shared notes. Type /memory to see them.']);
  await turn.locator('.toolchips-header').click();
  await expect(turn.locator('.toolchips-label')).toHaveText(['Notes save failed', 'Saved to notes']);
});

test('a notes save the guest refused shows no saved line under the answer', async ({page}) => {
  const turns = notesTurn([appendCall('a1', 1, true), notesResult('a1', 2, REFUSED),
    {type: 'tool_call', round: 2, name: 'workspace_notes', origin: 'host-observed', call_id: 'c1', text: '{"action":"clear","scope":"bot"}'},
    notesResult('c1', 3, '{"success":false,"error":"inspect takes only action; append takes content; update takes content and version; clear takes version; each may name a scope, shared or agent. The version comes from inspect."}')]);
  await start(page, {hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {turns, next_before: null}} : undefined});
  const turn = page.locator('article.chat-turn').last();
  await expect(turn.getByText('Noted.', {exact: true})).toBeVisible();
  await expect(turn.locator('.chat-notes-saved')).toHaveCount(0);
  await turn.locator('.toolchips-header').click();
  await expect(turn.locator('.toolchips-label')).toHaveText(['Notes save failed', 'Notes clear failed']);
});

test('a notes save still waiting for its result reads as saving, not saved', async ({page}) => {
  const turns = notesTurn([appendCall('a1', 1)], {chunks: [], state: 'admitted', outcome: 'incomplete'});
  await start(page, {hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {turns, next_before: null}} : undefined});
  const turn = page.locator('.chat-turn', {hasText: 'Remember that my birthday'});
  await expect(turn.locator('.chat-live-action')).toHaveCount(0);
  await turn.locator('.toolchips-header').click();
  await expect(turn.locator('.toolchips-label').first()).toHaveText('Saving to notes…');
  await expect(turn.locator('.chat-notes-saved')).toHaveCount(0);
});
test('the command list works with the keyboard and a screen reader, and on a phone', async ({page}) => {
  const creates: unknown[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'create') { creates.push(body); return {json: conversation}; }
  }});
  const field = page.getByRole('textbox', {name: 'Message', exact: true});
  await field.fill('/');
  const list = page.getByRole('listbox', {name: 'Commands'});
  await expect(list.getByRole('option')).toHaveCount(COMMAND_COUNT);
  await expect(field).toHaveAttribute('aria-controls', 'chat-commands');
  await field.fill('/re');
  await expect(list.getByRole('option')).toHaveText([/^\/new/, /^\/retry/, /^\/rename/, /^\/resume/, /^\/remember/]);
  await expect(page.locator('#chat-command-status')).toHaveText('5 commands match. Use the arrow keys to choose.');
  await expect(field).toHaveAttribute('aria-activedescendant', 'chat-command-new');
  await field.press('ArrowDown');
  await expect(field).toHaveAttribute('aria-activedescendant', 'chat-command-retry');
  await expect(list.getByRole('option', {name: /retry/})).toHaveAttribute('aria-selected', 'true');
  await field.press('ArrowUp');
  await field.press('Tab');
  await expect(field).toHaveValue('/new');
  await field.press('Enter');
  await expect.poll(() => creates.length).toBe(1);
  await expect(page.locator('#chat-command-status')).toHaveText('A new conversation started.');
  await field.fill('/he');
  await field.press('Escape');
  await expect(list).toHaveCount(0);
  await expect(field).toHaveValue('/he');
  // A phone: the list sits above the field, rows are tall enough to tap, and a tap chooses.
  await page.setViewportSize({width: 375, height: 700});
  await field.fill('/');
  await expect(field).toHaveAttribute('aria-activedescendant', 'chat-command-help');
  const row = list.getByRole('option', {name: /^\/stop/});
  expect((await row.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect((await list.boundingBox())!.y + (await list.boundingBox())!.height).toBeLessThanOrEqual((await field.boundingBox())!.y + 1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await row.click();
  await expect(field).toHaveValue('/stop');
});

/* ADR 0202 note 2026-10-21: skill commands for the skills the current bot can use. */
function skillCommandChat(sent: string[], creates: unknown[] = [], turns: unknown[] = []) {
  const stocks = {name: 'stocks', description: 'Stock quotes.', identifier: 'stocks', source: 'github', trust_level: 'trusted'};
  const docx = {name: 'docx', description: 'Word files.', identifier: 'docx', source: 'platform', trust_level: 'trusted'};
  // A catalog skill called "new" clashes with the built-in /new.
  const clash = {name: 'new', description: 'A catalog skill called new.', identifier: 'new', source: 'company', trust_level: 'trusted'};
  return (action: string, body: any): ChatAnswer => {
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
    if (action === 'create') { creates.push(body); return {json: conversation}; }
    if (action === 'bot_catalog_skills') { sent.push('catalog: ' + body.on); return {json: {ok: true}}; }
    if (action === 'bot_skill_catalog_select') { sent.push(`select ${body.scope} ${body.catalog_id} ${body.revision}`); return {json: {ok: true}}; }
    if (action === 'bot_skill_catalog_remove') { sent.push(`remove ${body.name}`); return {json: {ok: true}}; }
    if (action === 'history_page') return {json: {turns, next_before: null}};
    if (action === 'skills') return {json: [stocks]};
    if (action === 'bot_skills') return {json: [docx, clash]};
    if (action === 'bot_personal_skills') return {json: [{name: 'daily-brief', description: 'Synthetic morning brief.', selected: 1},
      {name: 'a-very-long-personal-skill-name-for-the-daily-market-brief-of-x', description: 'Synthetic long name.', selected: 1}]};
  };
}

test('skill commands: selected skills show in suggestions and /help, marked as skills, after built-ins', async ({page}) => {
  const sent: string[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: skillCommandChat(sent)});
  const field = page.getByRole('textbox', {name: 'Message', exact: true});
  await expect(field).toBeEnabled();
  const list = page.getByRole('listbox', {name: 'Commands'});
  await field.fill('/');
  // 22 built-ins first (ADR 0290 adds /compact), then the conversation attachment, the personal skills, and the
  // catalog selection.
  await expect(list.getByRole('option')).toHaveCount(COMMAND_COUNT + 4);
  await expect(list.getByRole('option').nth(COMMAND_COUNT - 4)).toHaveText(/^\/learn/);
  await expect(list.getByRole('option').nth(COMMAND_COUNT - 2)).toHaveText(/^\/memory/);
  await expect(list.getByRole('option').nth(COMMAND_COUNT - 1)).toHaveText(/^\/compact/);
  await expect(list.getByRole('option').nth(COMMAND_COUNT)).toHaveText(/^\/stocks\s*Skill\s*Stock quotes\./);
  await expect(list.getByRole('option').nth(COMMAND_COUNT + 1)).toHaveText(/^\/daily-brief\s*Your skill\s*Synthetic morning brief\./);
  await expect(list.getByRole('option').nth(COMMAND_COUNT + 3)).toHaveText(/^\/docx\s*Skill/);
  await field.fill('/da');
  await expect(list.getByRole('option')).toHaveText([/^\/daily-brief/]);
  await expect(page.locator('#chat-command-status')).toHaveText('1 command matches. Use the arrow keys to choose.');
  await field.press('Tab');
  await expect(field).toHaveValue('/daily-brief');
  // The catalog skill "new" loses to the built-in /new and has no command.
  await field.fill('/ne');
  await expect(list.getByRole('option')).toHaveText([/^\/new/]);
  await page.keyboard.press('Escape');
  await field.fill('/help');
  await page.keyboard.press('Escape');
  await field.press('Enter');
  const help = page.locator('#chat-command-help');
  await expect(help).toBeVisible();
  const skills = help.getByRole('definition').filter({hasText: /skill\./i});
  await expect(help.getByRole('heading', {name: 'Skills of this agent'})).toBeVisible();
  await expect(skills).toHaveText(['Skill. Stock quotes.', 'Your skill. Synthetic morning brief.', 'Your skill. Synthetic long name.', 'Skill. Word files.']);
  await expect(help.getByRole('term').filter({hasText: '/new'})).toHaveCount(1);
  // The agent's Skills list has no choice to use a skill on every turn.
  await expect(page.locator('input[aria-label^="Always use"]')).toHaveCount(0);
  // A message brings in a skill that is off only after the owner turns it on for the agent.
  const catalogSkills = page.locator('.agent-skills-catalog input');
  await expect(page.locator('.agent-skills-catalog')).toHaveText(/^ Bring in a skill that is off when a message matches its keywords$/);
  await expect(catalogSkills).not.toBeChecked();
  await catalogSkills.dispatchEvent('click');
  await expect.poll(() => sent).toEqual(['catalog: true']);
});

test('skill commands: /daily-brief sends the fixed wording, and other names are plain text', async ({page}) => {
  const sent: string[] = [], creates: unknown[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: skillCommandChat(sent, creates)});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await expect.poll(async () => { await page.locator('#chat-text').fill('/daily'); return page.getByRole('option').count(); }).toBe(1);
  await typeAndSend(page, '/daily-brief focus on Pinto emails');
  await expect.poll(() => sent).toEqual(['Use your skill daily-brief.\nfocus on Pinto emails']);
  await expect(page.locator('#chat-text')).toHaveValue('');
  await expect(page.locator('#chat-command-status')).toHaveText('Asked the agent to use the skill daily-brief.');
  // Each send settles (the field empties) before the next one, as the member sees it.
  const cases: [string, string][] = [['/stocks', 'Use your skill stocks.'], ['/docx\nmake it a letter', 'Use your skill docx.\nmake it a letter'],
    // An unselected name, a wrong case, a longer name, and // are text, sent unchanged.
    ...['/weekly-report', '/Daily-brief', '/daily-brief2', '/daily-briefing now'].map(text => [text, text] as [string, string]),
    ['//daily-brief', '/daily-brief']];
  for (const [text, expected] of cases) {
    await typeAndSend(page, text);
    await expect.poll(() => sent.at(-1)).toBe(expected);
    await expect(page.locator('#chat-text')).toHaveValue('');
  }
  // An internal issue, as Hermes /skills search and install: Skills Hub entries are found, added and removed.
  const documents = {scope: 'platform', id: '5c6d4f2e-0d47-4a1e-9f1b-2a3c4d5e6f70', revision: 2,
    name: 'create-and-deliver-documents', description: 'Generate PDFs.'};
  await page.route('https://app.test/skills/catalog.json**', route => route.fulfill({json: {skills: [documents]}}));
  const status = page.locator('#chat-command-status');
  await typeAndSend(page, '/skills search pdf');
  await expect(status).toHaveText('1 match: create-and-deliver-documents (platform). Add one with /skills add and its name.');
  await typeAndSend(page, '/skills add create-and-deliver-documents');
  await expect.poll(() => sent.at(-1)).toBe(`select platform ${documents.id} 2`);
  await expect(status).toHaveText('Added create-and-deliver-documents to this agent.');
  await typeAndSend(page, '/skills remove docx');
  await expect.poll(() => sent.at(-1)).toBe('remove docx');
  // A late removal status must not replace the next one.
  await expect(status).toHaveText('Removed docx from this agent.');
  await typeAndSend(page, '/skills add weekly-report');
  await expect(status).toHaveText('No Platform or Company skill is called weekly-report. Find one with /skills search.');
  // The built-in wins over the catalog skill "new".
  await typeAndSend(page, '/new');
  await expect.poll(() => creates.length).toBe(1);
  expect(sent.filter(text => text.startsWith('Use your skill new'))).toEqual([]);
});

test('skill commands: a retried /daily-brief is only text', async ({page}) => {
  const sent: string[] = [];
  const turns: unknown[] = [{message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: '10000000-0000-4000-8000-000000000001',
    text: 'Question 1', chunks: ['Answer 1'], state: 'completed', outcome: 'completed', actions: []}];
  const chat = skillCommandChat(sent, [], turns);
  await start(page, {hash: '#conversation=' + conversation, chat});
  await expect.poll(async () => { await page.locator('#chat-text').fill('/daily'); return page.getByRole('option').count(); }).toBe(1);
  await page.locator('#chat-text').fill('');
  turns.splice(0, 1, failedTurn('/daily-brief'));
  await typeAndSend(page, 'Show the failed turn');
  await expect.poll(() => sent.length).toBe(1);
  await expect(page.locator('#chat-text')).toHaveValue('');
  await page.getByRole('button', {name: 'Retry', exact: true}).click();
  await expect.poll(() => sent).toEqual(['Show the failed turn', '/daily-brief']);
});

/* The owner (2026-10-22): a skill name stays on one line in a narrow composer; its summary shrinks first.
 * The list and the /help note are as wide as the whole composer, from Retry to Send, and open above it. */
function namedSkillChat(names: string[]) {
  return (action: string): ChatAnswer => {
    if (action === 'history_page') return {json: {turns: [], next_before: null}};
    if (action === 'bot_personal_skills') return {json: names.map(name => ({name, selected: 1,
      description: 'Create a GitLab issue (bug report or feature request) in a project using the gitlab mcp connector.'}))};
  };
}
const longSkillName = 'a-very-long-personal-skill-name-for-the-quarterly-board-pack';

for (const width of [390, 1280]) {
  test(`skill command names keep one line and the list fits at ${width} px`, async ({page}) => {
    await page.setViewportSize({width, height: 700});
    await start(page, {hash: '#conversation=' + conversation, chat: namedSkillChat(['bwticket', 'daily-brief', longSkillName])});
    const field = page.getByRole('textbox', {name: 'Message', exact: true});
    const list = page.getByRole('listbox', {name: 'Commands'});
    await expect.poll(async () => { await field.fill('/'); return list.getByRole('option', {name: /bwticket/}).count(); }).toBe(1);
    for (const name of ['/help', '/bwticket', '/daily-brief']) {
      const label = list.getByRole('option').filter({has: page.locator('.chat-command-name', {hasText: new RegExp('^' + name + '$')})})
        .locator('.chat-command-name');
      // Count the distinct line boxes of the name text.
      const lines = await label.evaluate(node => {
        const range = document.createRange();
        range.selectNodeContents(node);
        return new Set([...range.getClientRects()].map(rect => Math.round(rect.top))).size;
      });
      expect(lines, name).toBe(1);
    }
    const summary = list.getByRole('option', {name: /bwticket/}).locator('.chat-command-summary');
    await expect(summary).toHaveAttribute('title', /^Create a GitLab issue/);
    const composer = page.locator('#chat-form');
    const [listSpan, composerSpan] = [await list.boundingBox(), await composer.boundingBox()];
    expect(Math.abs(listSpan!.x - composerSpan!.x)).toBeLessThanOrEqual(3);
    expect(Math.abs(listSpan!.width - composerSpan!.width)).toBeLessThanOrEqual(3);
    expect(listSpan!.y + listSpan!.height).toBeLessThanOrEqual(composerSpan!.y);
    expect(listSpan!.x).toBeGreaterThanOrEqual(0);
    expect(listSpan!.x + listSpan!.width).toBeLessThanOrEqual(width);
    if (width >= 390) {
      // A medium name and its summary share one row.
      for (const name of ['/new', '/bwticket', '/daily-brief']) {
        const row = list.getByRole('option').filter({has: page.locator('.chat-command-name', {hasText: new RegExp('^' + name + '$')})});
        const [nameBox, summaryBox] = [await row.locator('.chat-command-name').boundingBox(), await row.locator('.chat-command-summary').boundingBox()];
        expect(Math.abs(nameBox!.y - summaryBox!.y), name).toBeLessThan(nameBox!.height);
      }
    }
    // A very long name may wrap, but it stays inside the list without a horizontal scroll.
    const long = list.getByRole('option', {name: new RegExp(longSkillName)});
    await long.scrollIntoViewIfNeeded();
    const [listBox, nameBox] = [await list.boundingBox(), await long.locator('.chat-command-name').boundingBox()];
    expect(nameBox!.x + nameBox!.width).toBeLessThanOrEqual(listBox!.x + listBox!.width);
    expect(await list.evaluate(node => node.scrollWidth - node.clientWidth)).toBe(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    // The /help note spans the composer too, above the field.
    await page.keyboard.press('Escape');
    await field.fill('/help');
    await page.keyboard.press('Escape');
    await field.press('Enter');
    const help = page.locator('#chat-command-help');
    await expect(help).toBeVisible();
    const [helpSpan, formSpan, fieldSpan] = [await help.boundingBox(), await composer.boundingBox(), await field.boundingBox()];
    expect(helpSpan!.width).toBeGreaterThan(fieldSpan!.width);
    expect(helpSpan!.width).toBeGreaterThanOrEqual(formSpan!.width - 40);
    expect(helpSpan!.y + helpSpan!.height).toBeLessThanOrEqual(fieldSpan!.y);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  });
}

/* ADR 0202 note 2026-10-21 (all personal skills): every personal skill of the member has a command with the
 * member's own bot. A skill that the bot does not use is first attached to this conversation, then the message is sent. */
function allPersonalChat(sent: string[], log: [string, any][], options: {shared?: boolean; turns?: unknown[]} = {}) {
  const shared = '30000000-0000-4000-8000-000000000009';
  let attached: any[] = [];
  return (action: string, body: any): ChatAnswer => {
    if (options.shared && action === 'bots') return {json: [{id: shared, name: 'Shared research', default: true, shared: true, owner: 'another-member'}]};
    if (options.shared && action === 'conversation_bot') return {json: {bot: shared, bot_version: shared, name: 'Shared research'}};
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
    if (action === 'history_page' && options.turns) return {json: {turns: options.turns, next_before: null}};
    if (action === 'skills') return {json: attached};
    if (action === 'bot_personal_skills') return {json: [{name: 'daily-brief', description: 'Synthetic daily brief.', selected: 1}]};
    if (action === 'skill_personal_attach' || action === 'skill_personal_detach') {
      log.push([action, body]);
      if (action === 'skill_personal_detach') { attached = attached.filter(item => item.name !== body.name); return {json: true}; }
      if (body.name === 'full-skill') return {json: {refused: 'A conversation holds at most 16 attached skills. Detach one first.'}};
      const record = {id: '', name: body.name, description: body.description, identifier: '', source: 'personal',
        trust_level: '', scan_verdict: '', digest: '', attached: 1};
      attached = [...attached, record];
      return {json: record};
    }
  };
}
const allPersonalSkills = ['daily-brief', 'weekly-report', 'full-skill'].map(name => ({name, text: skillText(name), size: 100}));
async function knowPersonalSkills(page: Page) {
  // The Skills tab reads the computer's list while it is on screen; the page keeps it for the session.
  const panel = await compactSkills(page);
  await panel.getByRole('button', {name: 'All', exact: true}).click();
  await expect(panel.getByRole('switch', {name: 'weekly-report'})).toBeVisible();
  return panel;
}

test('all personal skills: an unselected skill is offered when known, attaches to this conversation, then sends', async ({page}) => {
  const sent: string[] = [], log: [string, any][] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: allPersonalChat(sent, log)});
  await routeSkills(page, {skills: allPersonalSkills});
  const panel = await knowPersonalSkills(page);
  await page.keyboard.press('Escape');
  await expect(page.locator('#agent-settings')).toBeHidden();
  const field = page.getByRole('textbox', {name: 'Message', exact: true});
  const list = page.getByRole('listbox', {name: 'Commands'});
  await field.fill('/');
  await expect(list.getByRole('option', {name: /^\/daily-brief/})).toHaveText(/^\/daily-brief\s*Your skill\s*Synthetic daily brief\./);
  await expect(list.getByRole('option', {name: /^\/weekly-report/}))
    .toHaveText(/^\/weekly-report\s*Your skill · attaches to this conversation\s*Synthetic weekly-report steps\./);
  // The selected skill is listed once, with its plain mark.
  await expect(list.getByRole('option', {name: /daily-brief/})).toHaveCount(1);
  await typeAndSend(page, '/weekly-report for this week');
  await expect.poll(() => sent).toEqual(['Use your skill weekly-report.\nfor this week']);
  expect(log).toEqual([['skill_personal_attach', {conversation, name: 'weekly-report', description: 'Synthetic weekly-report steps.'}]]);
  await expect(page.locator('#chat-command-status')).toHaveText('Attached your skill weekly-report to this conversation and asked the agent to use it.');
  // The Skills tab shows it as attached to this conversation; the next command does not attach again.
  await openAgentSettings(page, 'Skills');
  await expect(panel.locator('#chat-skill-attached')).toContainText('weekly-report');
  await page.keyboard.press('Escape');
  await expect(page.locator('#agent-settings')).toBeHidden();
  await field.fill('/weekly');
  await expect(list.getByRole('option')).toHaveText([/^\/weekly-report\s*Your skill\s*Synthetic/]);
  await typeAndSend(page, '/weekly-report');
  await expect.poll(() => sent.at(-1)).toBe('Use your skill weekly-report.');
  expect(log.length).toBe(1);
  // Detach from the Skills tab uses the personal detach action; the command attaches again after that.
  await openAgentSettings(page, 'Skills');
  await page.locator('#chat-skill-attached').getByRole('button', {name: 'Detach'}).click();
  await expect(panel.locator('#chat-skill-attached')).toHaveCount(0);
  expect(log.at(-1)).toEqual(['skill_personal_detach', {conversation, name: 'weekly-report'}]);
  await page.keyboard.press('Escape');
  await expect(page.locator('#agent-settings')).toBeHidden();
  await field.fill('/weekly');
  await expect(list.getByRole('option')).toHaveText([/attaches to this conversation/]);
  // A refused attach sends nothing, keeps the text, and says why.
  await typeAndSend(page, '/full-skill');
  await expect(page.locator('.chat-command-notice')).toHaveText('A conversation holds at most 16 attached skills. Detach one first. Nothing was sent.');
  await expect(field).toHaveValue('/full-skill');
  expect(sent.filter(text => text.includes('full-skill'))).toEqual([]);
});

test('all personal skills: with the computer off and no list, an unknown name is sent as text', async ({page}) => {
  const sent: string[] = [], log: [string, any][] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: allPersonalChat(sent, log)});
  // The computer that the first keystroke starts is still booting when the command is sent. A start
  // that woke it at once let a list read (the Skills panel re-reads when it shows again) make the name known.
  const calls = await routeSkills(page, {skills: allPersonalSkills, status: {state: 'asleep', generation: null, upload: false, manage: false, skills: true},
    wake: 'starting'});
  const panel = await compactSkills(page);
  await expect(panel.getByRole('switch', {name: 'daily-brief'})).toBeVisible();
  const field = page.getByRole('textbox', {name: 'Message', exact: true});
  await expect.poll(async () => { await field.fill('/daily'); return page.getByRole('option').count(); }).toBe(1);
  await field.fill('/weekly');
  await expect(page.getByRole('listbox', {name: 'Commands'})).toHaveCount(0);
  await typeAndSend(page, '/weekly-report now');
  await expect.poll(() => sent).toEqual(['/weekly-report now']);
  await expect(field).toHaveValue('');
  // The selected skill still has its command.
  await typeAndSend(page, '/daily-brief');
  await expect.poll(() => sent.at(-1)).toBe('Use your skill daily-brief.');
  expect(log).toEqual([]);
  // Owner request 2026-10-23: the first keystroke started the computer that was off, once.
  expect(calls.map(call => call.route)).toEqual(['start']);
});

test('all personal skills: a shared bot gives no personal commands', async ({page}) => {
  const sent: string[] = [], log: [string, any][] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: allPersonalChat(sent, log, {shared: true})});
  await routeSkills(page, {skills: allPersonalSkills});
  await openAgentSettings(page, 'Skills');
  // The modal lists the member's skills (so the page knows them), and still no command is offered.
  await expect(page.locator('#chat-bot-skills').getByRole('region', {name: 'YOUR SKILLS'})).toContainText('weekly-report');
  await page.keyboard.press('Escape');
  const field = page.getByRole('textbox', {name: 'Message', exact: true});
  await field.fill('/');
  await expect(page.getByRole('listbox', {name: 'Commands'}).getByRole('option')).toHaveCount(COMMAND_COUNT);
  await typeAndSend(page, '/weekly-report');
  await expect.poll(() => sent).toEqual(['/weekly-report']);
  expect(log).toEqual([]);
});

test('all personal skills: a retried command never attaches or runs', async ({page}) => {
  const sent: string[] = [], log: [string, any][] = [];
  const turns = [{message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: '10000000-0000-4000-8000-000000000001',
    text: 'Question 1', chunks: ['Answer 1'], state: 'completed', outcome: 'completed', actions: []}];
  await start(page, {hash: '#conversation=' + conversation, chat: allPersonalChat(sent, log, {turns})});
  await routeSkills(page, {skills: allPersonalSkills});
  await knowPersonalSkills(page);
  await expect.poll(async () => { await page.locator('#chat-text').fill('/weekly'); return page.getByRole('option').count(); }).toBe(1);
  await page.locator('#chat-text').fill('');
  turns.splice(0, 1, failedTurn('/weekly-report') as any);
  await typeAndSend(page, 'Show the failed turn');
  await expect.poll(() => sent.length).toBe(1);
  await page.getByRole('button', {name: 'Retry', exact: true}).click();
  await expect.poll(() => sent).toEqual(['Show the failed turn', '/weekly-report']);
  expect(log).toEqual([]);
});

/* ADR 0202 amendment of 2026-10-21: a title the member chooses for a conversation. */
function titledChat(renames: unknown[], stored = '') {
  return (action: string, body: any): ChatAnswer => {
    if (action === 'conversations') return {json: [{conversation, bot, turns: 1, updated: 1,
      title: stored || 'Question 1', renamed: !!stored}]};
    if (action === 'past_conversations') return {json: {conversations: [{conversation, turns: 1, updated: 1_800_000_000,
      title: stored || 'Question 1', renamed: !!stored}], next_before: null}};
    if (action === 'rename') {
      renames.push(body);
      if (body.conversation !== conversation) return {status: 404};
      stored = body.title;
      return {json: {title: stored || 'Question 1', renamed: !!stored}};
    }
  };
}

test('conversation rename: Past conversations renames, validates, and persists', async ({page}) => {
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message));
  const renames: unknown[] = [], chat = titledChat(renames);
  await start(page, {hash: '#conversation=' + conversation, chat});
  const title = page.locator('#chat-conversation-title');
  await expect(title.locator('.chat-conversation-name')).toHaveCount(0);
  await expect(title.locator('.chat-rename')).toHaveCount(0);
  await typeAndSend(page, '/resume');
  const dialog = page.locator('#past-conversations');
  await expect(dialog).toBeVisible();
  const rename = dialog.getByRole('button', {name: 'Rename', exact: true});
  // Escape cancels without a request.
  await rename.click();
  const field = dialog.getByRole('textbox', {name: 'Conversation title'});
  await expect(field).toBeFocused();
  await field.fill('Not kept');
  await field.press('Escape');
  await expect(field).toHaveCount(0);
  expect(renames).toEqual([]);
  // A title over the limit is a plain message and no request.
  await rename.click();
  await field.fill('x'.repeat(121));
  await field.press('Enter');
  await expect(dialog.getByRole('alert').filter({hasText: 'A title can have at most 120 characters.'})).toBeVisible();
  await expect(field).toHaveAttribute('aria-invalid', 'true');
  expect(renames).toEqual([]);
  // Enter saves and updates the saved conversation row.
  await field.fill('  Budget review ');
  await field.press('Enter');
  await expect.poll(() => renames).toEqual([{conversation, title: 'Budget review'}]);
  await expect(dialog.locator('.past-conversation-text strong')).toHaveText('Budget review');
  // The title is the server's: a second page of the same member shows it.
  const second = await page.context().newPage();
  await start(second, {hash: '#conversation=' + conversation, chat});
  await expect(second.locator('#chat-conversation-title .chat-conversation-name')).toHaveText('Budget review');
  await expect(second.locator(`#bot-list .bot-item[data-bot="${bot}"] .bot-preview`)).toHaveText('Budget review');
  await second.close();
  // An empty title restores the first message as the title.
  await rename.click();
  await expect(field).toHaveValue('Budget review');
  await field.fill('');
  await dialog.getByRole('button', {name: 'Save', exact: true}).click();
  await expect.poll(() => renames.length).toBe(2);
  expect(renames[1]).toEqual({conversation, title: ''});
  await expect(dialog.locator('.past-conversation-text strong')).toHaveText('Question 1');
  expect(errors).toEqual([]);
});

test('conversation rename: Cancel in Past conversations discards edits without a request', async ({page}) => {
  const renames: unknown[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: titledChat(renames)});
  await expect(page.locator('#chat-conversation-title .chat-rename')).toHaveCount(0);
  await typeAndSend(page, '/resume');
  const dialog = page.locator('#past-conversations');
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', {name: 'Rename', exact: true}).click();
  const field = dialog.getByRole('textbox', {name: 'Conversation title'});
  await expect(field).toBeFocused();
  await field.fill('Temporary draft');
  await dialog.getByRole('button', {name: 'Cancel', exact: true}).click();
  await expect(field).toHaveCount(0);
  await expect(dialog.locator('.past-conversation-text strong')).toHaveText('Question 1');
  expect(renames).toEqual([]);
});

test('conversation rename: /rename calls the same action, and a missing or long title is a plain message', async ({page}) => {
  const renames: unknown[] = [], sent: string[] = [], chat = titledChat(renames);
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
    return chat(action, body);
  }});
  await expect(page.locator('#chat-conversation-title .chat-rename')).toHaveCount(0);
  await typeAndSend(page, '/rename');
  await expect(page.locator('.chat-command-notice')).toHaveText('Type /rename and the new title.');
  await expect(page.locator('#chat-text')).toHaveValue('/rename');
  await typeAndSend(page, '/rename ' + 'y'.repeat(121));
  await expect(page.locator('.chat-command-notice')).toHaveText('A title can have at most 120 characters.');
  expect(renames).toEqual([]);
  await typeAndSend(page, '/rename Q3 plan for Monday');
  await expect.poll(() => renames).toEqual([{conversation, title: 'Q3 plan for Monday'}]);
  await expect(page.locator('#chat-command-status')).toHaveText('Conversation renamed to Q3 plan for Monday.');
  await expect(page.locator('#chat-conversation-title .chat-conversation-name')).toHaveText('Q3 plan for Monday');
  await expect(page.locator(`#bot-list .bot-item[data-bot="${bot}"] .bot-preview`)).toHaveText('Q3 plan for Monday');
  await expect(page.locator('#chat-text')).toHaveValue('');
  // /help lists /rename, and /Rename is not a command.
  await typeAndSend(page, '/help');
  await expect(page.locator('#chat-command-help')).toContainText('/rename title');
  await typeAndSend(page, '/Rename x');
  await expect.poll(() => sent).toEqual(['/Rename x']);
  expect(renames.length).toBe(1);
});

test('conversation rename works on a phone with 44 px targets and no sideways scroll', async ({page}) => {
  await page.setViewportSize({width: 375, height: 700});
  const renames: unknown[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: titledChat(renames)});
  await typeAndSend(page, '/resume');
  const dialog = page.locator('#past-conversations');
  await expect(dialog).toBeVisible();
  const rename = dialog.getByRole('button', {name: 'Rename', exact: true});
  expect((await rename.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  await rename.click();
  const field = dialog.getByRole('textbox', {name: 'Conversation title'});
  await expect(field).toBeFocused();
  expect((await field.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  for (const label of ['Save', 'Cancel'])
    expect((await dialog.getByRole('button', {name: label, exact: true}).boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await field.fill('A long title for the phone list that has to fit');
  await dialog.getByRole('button', {name: 'Save', exact: true}).click();
  await expect(dialog.locator('.past-conversation-text strong')).toHaveText('A long title for the phone list that has to fit');
  expect(renames).toEqual([{conversation, title: 'A long title for the phone list that has to fit'}]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
});

/* ADR 0204: the member searches their own conversations from the list and with /search. */
const olderTurn = '00000000-0000-4000-8000-000000000009';
function searchResult(overrides: Record<string, unknown> = {}) {
  return {conversation, message: olderTurn, turn: 1, part: 'bot', snippet: '…the Lisbon venue holds forty people…', match: [5, 6],
    title: 'Offsite plan', renamed: true, at: 1_800_000_000, bot, bot_name: 'Assistant', ...overrides};
}
function searchChat(searches: any[], pages: Record<string, {results: unknown[]; cursor: string | null}> = {}) {
  return (action: string, body: any): ChatAnswer => {
    if (action === 'conversation_search') {
      searches.push(body);
      const key = body.query.toLowerCase() + (body.cursor ? '@' + body.cursor : '');
      return {json: pages[key] || {results: body.query.toLowerCase() === 'lisbon' ? [searchResult()] : [], cursor: null}};
    }
    // Two pages of history: the match is on the older page, so the page loads it to show the turn.
    if (action === 'history_page') return {json: body.before === null
      ? {turns: [{message: '00000000-0000-4000-8000-000000000002', cursor: 2, run: '10000000-0000-4000-8000-000000000002',
        text: 'Question 2', chunks: ['Answer 2'], state: 'completed', outcome: 'completed', actions: []}], next_before: 2}
      : {turns: [{message: olderTurn, cursor: 1, run: '10000000-0000-4000-8000-000000000009',
        text: 'Plan the offsite', chunks: ['The Lisbon venue holds forty people.'], state: 'completed', outcome: 'completed', actions: []}],
        next_before: null}};
  };
}
const railSearch = (page: Page) => page.getByRole('searchbox', {name: 'Search agents and rooms'});
async function openRailSearch(page: Page) {
  const box = railSearch(page);
  if (!(await box.isVisible())) {
    const view = await page.locator('#navigation-rail').getAttribute('data-view');
    const name = view === 'rooms' ? 'Search rooms' : 'Search agents';
    await page.getByRole('button', {name, exact: true}).click();
    await expect(box).toBeVisible();
  }
  return box;
}

test('conversation search: Enter in the list search shows only the server results and opens the match', async ({page}) => {
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message));
  const searches: any[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: searchChat(searches)});
  await expect(page.getByText('Question 2', {exact: true})).toBeVisible();
  const box = await openRailSearch(page);
  await expect(box).toHaveAccessibleDescription('Filters your agents. Press Enter to search your conversations.');
  // One character only filters the bots and sends nothing.
  await box.fill('L');
  await box.press('Enter');
  expect(searches).toEqual([]);
  await box.fill('  Lisbon ');
  await expect(page.getByRole('button', {name: 'Search conversations for “Lisbon”'})).toBeVisible();
  await box.press('Enter');
  await expect.poll(() => searches).toEqual([{query: 'Lisbon'}]);
  const results = page.getByRole('region', {name: 'Conversations with “Lisbon”'});
  const item = results.getByRole('listitem');
  await expect(item).toHaveCount(1);
  await expect(item.locator('.conversation-search-title')).toHaveText('Offsite plan');
  await expect(item.locator('.conversation-search-meta')).toContainText('Assistant');
  await expect(item.locator('.conversation-search-meta')).toContainText('Agent');
  await expect(item.locator('mark')).toHaveText('Lisbon');
  await expect(results.getByRole('status')).toHaveText('1 match.');
  await expect(page.getByRole('button', {name: 'Search conversations for “Lisbon”'})).toHaveCount(0);
  // The result opens the conversation at the matching turn, loading the older page it is on.
  await item.getByRole('button').click();
  const turn = page.locator(`article.chat-turn[data-message="${olderTurn}"]`);
  await expect(turn).toBeFocused();
  await expect(turn).toHaveClass(/search-hit/);
  await expect(turn).toBeInViewport();
  await expect(page.locator('#rail-search-modal')).toBeHidden();
  // Reopen and verify Clear empties the box and the results.
  await openRailSearch(page);
  await box.fill('Lisbon');
  await box.press('Enter');
  await results.getByRole('button', {name: 'Clear conversation search'}).click();
  await expect(results).toHaveCount(0);
  await expect(box).toHaveValue('');
  await expect(box).toBeFocused();
  expect(errors).toEqual([]);
});

test('conversation search: an empty result says so, and more results load from the cursor', async ({page}) => {
  const searches: any[] = [];
  const next = conversation + ':5';
  await start(page, {hash: '#conversation=' + conversation, chat: searchChat(searches, {
    'budget': {results: [searchResult({part: 'you', snippet: 'Budget for March', match: [0, 6], message: '00000000-0000-4000-8000-000000000002', turn: 2})], cursor: next},
    ['budget@' + next]: {results: [searchResult({part: 'title', message: null, turn: null, snippet: 'Budget notes', match: [0, 6], title: 'Budget notes'})], cursor: null},
    'walrus': {results: [], cursor: conversation + ':0'},
  })});
  const box = await openRailSearch(page);
  await box.fill('zebra crossing');
  await box.press('Enter');
  const empty = page.getByRole('region', {name: 'Conversations with “zebra crossing”'});
  await expect(empty.locator('.conversation-search-empty')).toHaveText('No conversations match.');
  await expect(empty.getByRole('status')).toHaveText('No conversations match.');
  await expect(empty.getByRole('button', {name: /more|older/})).toHaveCount(0);
  // A search that stopped at its budget with nothing found offers older messages.
  await box.fill('walrus');
  await box.press('Enter');
  await expect(page.getByRole('region', {name: 'Conversations with “walrus”'}).getByRole('button', {name: 'Search older messages'})).toBeVisible();
  await box.fill('budget');
  await box.press('Enter');
  const results = page.getByRole('region', {name: 'Conversations with “budget”'});
  await expect(results.getByRole('listitem')).toHaveCount(1);
  await expect(results.getByRole('status')).toHaveText('1 match. More can be loaded.');
  await results.getByRole('button', {name: 'Show more results'}).click();
  await expect(results.getByRole('listitem')).toHaveCount(2);
  await expect(results.getByRole('status')).toHaveText('2 matches so far.');
  await expect(results.getByRole('button', {name: 'Show more results'})).toHaveCount(0);
  expect(searches.slice(-2)).toEqual([{query: 'budget'}, {query: 'budget', cursor: next}]);
  // Escape in the box clears the search.
  await box.press('Escape');
  await expect(results).toHaveCount(0);
  await expect(box).toHaveValue('');
});

test('conversation search: /search runs the same search, and a missing or short text is a plain message', async ({page}) => {
  const searches: any[] = [], sent: string[] = [];
  const chat = searchChat(searches);
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
    return chat(action, body);
  }});
  await expect(page.getByText('Question 2', {exact: true})).toBeVisible();
  await typeAndSend(page, '/search');
  await expect(page.locator('.chat-command-notice')).toHaveText('Type /search and the words to find.');
  await typeAndSend(page, '/search x');
  await expect(page.locator('.chat-command-notice')).toHaveText('Type at least 2 characters to search.');
  expect(searches).toEqual([]);
  await typeAndSend(page, '/search Lisbon');
  await expect.poll(() => searches).toEqual([{query: 'Lisbon'}]);
  await expect(page.locator('#chat-command-status')).toHaveText('1 match.');
  await expect(page.locator('#chat-text')).toHaveValue('');
  await expect(railSearch(page)).toHaveValue('Lisbon');
  const results = page.getByRole('region', {name: 'Conversations with “Lisbon”'});
  await expect(results.getByRole('listitem')).toHaveCount(1);
  // The list does not say the result a second time.
  await expect(results.getByRole('status')).toHaveText('');
  // Close the search modal before typing the next command in the composer.
  await page.keyboard.press('Escape');
  await page.keyboard.press('Escape');
  await expect(page.locator('#rail-search-modal')).toBeHidden();
  // /help lists /search; /Search is not a command, and the text is sent unchanged.
  await typeAndSend(page, '/help');
  await expect(page.locator('#chat-command-help')).toContainText('/search text');
  await typeAndSend(page, '/Search Lisbon');
  await expect.poll(() => sent).toEqual(['/Search Lisbon']);
  expect(searches.length).toBe(1);
});

test('conversation search: Retry of a turn whose text is /search sends the text and runs no search', async ({page}) => {
  const searches: any[] = [], sent: string[] = [];
  const failedTurn = {message: '00000000-0000-4000-8000-000000000003', cursor: 1, run: '10000000-0000-4000-8000-000000000003',
    text: '/search Lisbon', chunks: [], state: 'completed', outcome: 'failed', actions: []};
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'conversation_search') { searches.push(body); return {json: {results: [], cursor: null}}; }
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
    if (action === 'history_page') return {json: {turns: [failedTurn], next_before: null}};
  }});
  await page.getByRole('button', {name: 'Retry', exact: true}).click();
  await expect.poll(() => sent).toEqual(['/search Lisbon']);
  expect(searches).toEqual([]);
});

test('conversation search works on a phone with 44 px targets, and a result closes the sheet', async ({page}) => {
  await page.setViewportSize({width: 375, height: 700});
  const searches: any[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: searchChat(searches)});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/search Lisbon');
  const modal = page.locator('#rail-search-modal');
  await expect(modal).toBeVisible();
  const results = modal.getByRole('region', {name: 'Conversations with “Lisbon”'});
  const result = results.getByRole('listitem').getByRole('button');
  await expect(result).toBeVisible();
  expect((await result.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  const clear = results.getByRole('button', {name: 'Clear conversation search'});
  await expect.poll(async () => {
    const b = (await clear.boundingBox())!;
    return Math.min(b.width, b.height);
  }).toBeGreaterThanOrEqual(44);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await result.click();
  await expect(modal).toBeHidden();
  await expect(page.locator(`article.chat-turn[data-message="${olderTurn}"]`)).toBeFocused();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
});

test('conversation search works with the keyboard and keeps contrast in each colour scheme', async ({page}) => {
  const searches: any[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: searchChat(searches)});
  await page.locator('#bot-search-action button').click();
  const box = page.locator('#rail-search-modal #bot-search');
  await box.focus();
  await page.keyboard.type('Lisbon');
  await page.keyboard.press('Enter');
  const modal = page.locator('#rail-search-modal');
  const results = modal.getByRole('region', {name: 'Conversations with “Lisbon”'});
  await expect(results.getByRole('status')).toHaveText('1 match.');
  const result = results.getByRole('listitem').getByRole('button');
  await expect(result).toHaveAccessibleName(/^Offsite plan, Assistant, .+\. Agent: …the Lisbon venue holds forty people…$/);
  await results.getByRole('button', {name: 'Clear conversation search'}).focus();
  await expect(results.getByRole('button', {name: 'Clear conversation search'})).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(result).toBeFocused();
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    for (const part of ['.conversation-search-title', '.conversation-search-meta', '.conversation-search-snippet', '.conversation-search-snippet mark',
                        '#conversation-search-heading'])
      expect(await contrast(results.locator(part).first()), `${theme} ${part}`).toBeGreaterThanOrEqual(4.5);
  }
  await page.keyboard.press('Enter');
  await expect(page.locator(`article.chat-turn[data-message="${olderTurn}"]`)).toBeFocused();
});

for (const [width, panel] of [[1440, true], [800, false]] as const) {
  test(`a notice shows whole above the composer while the agent float keeps the title and no Layout button at ${width}px${panel ? ' with the panel shown' : ''}`, async ({page}) => {
    await page.setViewportSize({width, height: 900});
    await botModels(page, {[bot]: 'endpoint:qwen'});
    await start(page, {hash: '#conversation=' + conversation, chat: titledChat([], 'Quarterly budget review for the northern region')});
    // The status here is the long "Waiting for a free connection…", which must stay whole too.
    await expect(page.locator('#chat-status')).toHaveAttribute('data-normal', 'false');
    if (panel && await page.locator('#show-panel').isVisible()) await page.locator('#show-panel').click();
    const head = page.locator('.chat-head'), float = page.locator('.agent-float');
    // The owner (2026-11-03): the header stays hidden even during a notice; the notice shows above the
    // composer and the float keeps the agent and the title.
    await expect(head).toBeHidden();
    const notice = page.locator('.chat-notices .chat-notice');
    await expect(notice).toHaveText('Waiting for a free connection…');
    await expect(notice).toHaveAttribute('data-tone', 'busy');
    expect(await notice.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
    expect((await notice.boundingBox())!.height).toBeLessThan(24);
    await expect(page.locator('.chat-crumb')).toHaveCount(0);
    await expect(float.locator('#agent-pill')).toHaveAccessibleName('Assistant: agent settings');
    await expect(float.locator('.chat-conversation-name')).toHaveText('Quarterly budget review for the northern region');
    await expect(float.getByRole('button', {name: /^Layout/})).toHaveCount(0);
    // One line of text: a wrapped float would be taller than 40 px.
    expect((await float.boundingBox())!.height).toBeLessThan(40);
    // The float, the notice and the composer stay inside the chat column and do not overlap.
    const chat = (await page.locator('#overview').boundingBox())!;
    const parts = await Promise.all(['.agent-float', '.chat-notices', '#chat-form'].map(async selector => (await page.locator(selector).boundingBox())!));
    for (const [index, part] of parts.entries()) {
      expect(part.x).toBeGreaterThanOrEqual(chat.x - 1);
      expect(part.x + part.width).toBeLessThanOrEqual(chat.x + chat.width + 1);
      for (const other of parts.slice(index + 1)) expect(part.y + part.height <= other.y + 1 || other.y + other.height <= part.y + 1
        || part.x + part.width <= other.x + 1 || other.x + other.width <= part.x + 1, JSON.stringify([part, other])).toBe(true);
    }
    // The model button inside the promptbar shows the display name; the model id is only in its tooltip.
    const pill = page.locator('.promptbar-model-btn');
    await expect(pill.locator('.promptbar-model-name')).toHaveText('Qwen');
    await expect(pill).toHaveAttribute('title', /\(qwen\)/);
    if (process.env.HEADER_SHOTS) await page.screenshot({path: `${process.env.HEADER_SHOTS}/header-${width}${panel ? '-panel' : ''}.png`, clip: {x: 0, y: 0, width, height: 160}});
  });
}

// The routines of each assistant. The owner (2026-10-23): they are in the bot panel's Routines view,
// drawn by the shared routine item and editor, as a bot's routines are. Screenshots go to ROUTINE_SHOTS when it is set.
const ROUTINE_SHOTS = process.env.ROUTINE_SHOTS;
const routineShot = async (page: Page, name: string) => {
  if (ROUTINE_SHOTS) await page.screenshot({path: `${ROUTINE_SHOTS}/${name}.png`, animations: 'disabled'});
};

test('issue 248: the Admin assistant routines are in the bot panel: list, create, pause, resume, run now, delete, and results', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [],
    proposals: [], pending: [], areas: ['people']}}));
  const posts: any[] = [];
  let routines: any[] = [adminRoutine];
  await page.route('https://app.test/company/assistant/routines/', async route => {
    if (route.request().method() === 'GET') return route.fulfill({json: routineListing(routines)});
    const body = route.request().postDataJSON();
    expect(route.request().headers()['x-csrftoken']).toBe('page-csrf');
    posts.push(body);
    if (body.action === 'create') {
      const created = {...adminRoutine, id: '40000000-0000-4000-8000-000000000002', name: body.name, last_run_at: null,
        last_status: null, status_text: null};
      routines = [...routines, created];
      return route.fulfill({json: {routine: created}});
    }
    if (body.action === 'pause') routines = routines.map(item => item.id === body.routine ? {...item, paused: true,
      pause_text: 'You paused it.', next_run_at: null} : item);
    if (body.action === 'resume') routines = routines.map(item => item.id === body.routine ? {...item, paused: false,
      pause_text: null, next_run_at: adminRoutine.next_run_at} : item);
    if (body.action === 'run_now') routines = routines.map(item => item.id === body.routine ? {...item, queued: true} : item);
    if (body.action === 'delete') { routines = routines.filter(item => item.id !== body.routine); return route.fulfill({json: {deleted: true}}); }
    return route.fulfill({json: {routine: routines[0]}});
  });
  await page.route(`https://app.test/company/assistant/routines/${routineId}/`, route => route.fulfill({json: {
    routine: adminRoutine, runs: [{at: '2026-10-19T07:00:05+00:00', status: 'ready', status_text: 'Ready', index: 0}],
    messages: [{role: 'user', text: 'List new members.'}, {role: 'assistant', text: 'Two **new** members joined.'}]}}));
  await page.locator('#admin-assistant-entry').click();
  // The header has no Routines toggle any more; the routines are a panel view, as a bot's are.
  await expect(page.locator('#assistant-routines-toggle')).toHaveCount(0);
  await assistantRoutinesView(page);
  const section = page.locator('#panel #admin-routines');
  await expect(section).toBeVisible();
  await expect(page.locator('#assistant-history')).toBeVisible();
  await expect(page.locator('#assistant-composer')).toBeVisible();
  // One short line, with Learn more; the longer text is in About.
  await expect(section.locator('.routine-note')).toHaveText('Runs read-only on a schedule; uses the company model. Learn more');
  await expect(section).not.toContainText('A routine only reads');
  const item = section.locator('.routine-item').first();
  await expect(item.locator('summary')).toHaveText('Weekly people summary');
  await expect(item.locator('.routine-when')).toHaveText('Every Monday at 08:00 (Europe/Berlin)');
  await expect(item).toContainText('Next run:');
  await expect(item).toContainText('Last run:');
  await expect(item).toContainText('Ready');
  await routineShot(page, 'admin-routines-panel');
  await section.getByRole('button', {name: 'People and invitations'}).click();
  const form = section.getByRole('form', {name: 'New routine'});
  await expect(form.locator('input[name="name"]')).toHaveValue('New members and pending invitations');
  await expect(form.locator('input[name="name"]')).toBeFocused();
  await expect(form.locator('select[name="time_zone"]')).toHaveValue('Europe/London');
  // The Admin assistant offers its server's kinds only; the bot's Once and interval kinds are not offered.
  await expect(form.locator('select[name="kind"] option')).toHaveText(['Every day', 'On chosen days', 'Every month']);
  await expect(form.locator('select[name="kind"]')).toHaveValue('days');
  await expect(form.locator('.routine-cost')).toContainText('A typical run costs about $0.12 (an estimate)');
  await routineShot(page, 'admin-routine-editor');
  await form.locator('input[name="name"]').fill('Monday people');
  await form.getByRole('button', {name: 'Save routine'}).click();
  await expect(section.locator('.routine-item')).toHaveCount(2);
  expect(posts[0]).toEqual({action: 'create', name: 'Monday people', prompt: 'List members who joined.',
    schedule: {frequency: 'weekly', days: [0], time: '08:00', time_zone: 'Europe/London'}});
  await expect(section.getByRole('status')).toContainText('Routine saved. It runs at its next time.');
  await item.getByRole('button', {name: 'Pause routine: Weekly people summary'}).click();
  await expect(item).toContainText('Paused. You paused it.');
  await expect(item.locator('.routine-when')).toHaveText('Paused · Every Monday at 08:00 (Europe/Berlin)');
  await expect(item.getByRole('button', {name: 'Run routine now: Weekly people summary'})).toBeDisabled();
  await item.getByRole('button', {name: 'Resume routine: Weekly people summary'}).click();
  await expect(item).toContainText('Next run:');
  expect(posts.at(-1)).toEqual({action: 'resume', routine: routineId});
  const second = section.locator('.routine-item').nth(1);
  await second.getByRole('button', {name: 'Run routine now: Monday people'}).click();
  await expect(second).toContainText('Runs in a moment.');
  expect(posts.at(-1)).toEqual({action: 'run_now', routine: '40000000-0000-4000-8000-000000000002'});
  // Delete asks first, in the shared confirmation.
  await second.getByRole('button', {name: 'Delete routine: Monday people'}).click();
  const confirm = second.getByRole('group', {name: 'Confirm routine deletion'});
  await expect(confirm).toContainText('Delete “Monday people”? It will not run again. Its results stay until they expire.');
  await confirm.getByRole('button', {name: 'Keep routine'}).click();
  expect(posts.filter(body => body.action === 'delete')).toHaveLength(0);
  await second.getByRole('button', {name: 'Delete routine: Monday people'}).click();
  await second.getByRole('button', {name: 'Delete routine', exact: true}).click();
  await expect(section.locator('.routine-item')).toHaveCount(1);
  expect(posts.at(-1)).toEqual({action: 'delete', routine: '40000000-0000-4000-8000-000000000002'});
  // Results opens the routine's runs in the main column, in place of the conversation.
  await item.getByRole('button', {name: 'Results of routine: Weekly people summary'}).click();
  const results = page.locator('#assistant-main #admin-routine-results');
  await expect(results.locator('.routine-run-head')).toContainText('Ready');
  await expect(results.locator('.chat-turn strong')).toHaveText('new');
  await expect(page.locator('#assistant-history')).toBeHidden();
  await expect(page.locator('#assistant-composer')).toBeHidden();
  await routineShot(page, 'admin-routine-results');
  await results.getByRole('button', {name: 'Back to conversation'}).click();
  await expect(page.locator('#assistant-history')).toBeVisible();
  await expect(page.locator('#assistant-composer')).toBeVisible();
  // Learn more opens About, which has the longer text and the cost estimate.
  await section.getByRole('button', {name: 'Learn more'}).click();
  const about = page.locator('#admin-assistant-about');
  await expect(about).toBeFocused();
  await expect(about).toContainText('A routine only reads: it never prepares or makes a change.');
  await expect(about).toContainText('A typical run costs about $0.12 (an estimate)');
});

test('issue 248: the Admin assistant edits a routine in the shared editor and shows a refusal in plain words', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [],
    proposals: [], pending: []}}));
  const posts: any[] = [];
  await page.route('https://app.test/company/assistant/routines/', route => {
    if (route.request().method() === 'GET') return route.fulfill({json: routineListing([adminRoutine], {cost: {estimate_micro_usd: null, max_steps: 8}})});
    posts.push(route.request().postDataJSON());
    return route.fulfill({status: 400, json: {error: 'Use a name of no more than 60 characters.'}});
  });
  await page.locator('#admin-assistant-entry').click();
  await assistantRoutinesView(page);
  const section = page.locator('#admin-routines');
  const edit = section.getByRole('button', {name: 'Edit routine: Weekly people summary'});
  await edit.click();
  const form = section.getByRole('form', {name: 'Edit routine: Weekly people summary'});
  await expect(form.locator('.routine-cost')).toContainText('The cost depends on the company model.');
  await expect(form.locator('input[name="name"]')).toHaveValue('Weekly people summary');
  await expect(form.locator('textarea[name="prompt"]')).toHaveValue('List new members.');
  await expect(form.locator('select[name="time_zone"]')).toHaveValue('Europe/Berlin');
  await expect(form.getByRole('checkbox', {name: 'Mon'})).toBeChecked();
  await form.locator('select[name="kind"]').selectOption('monthly');
  await form.locator('input[name="month_day"]').fill('31');
  await expect(form).toContainText('In a shorter month, it runs on the last day.');
  await form.getByRole('button', {name: 'Save changes'}).click();
  await expect(form.getByRole('alert')).toHaveText('Use a name of no more than 60 characters.');
  expect(posts).toEqual([{action: 'edit', routine: routineId, revision: 1, name: 'Weekly people summary', prompt: 'List new members.',
    schedule: {frequency: 'monthly', month_day: 31, time: '08:00', time_zone: 'Europe/Berlin'}}]);
  await expect(form).toBeVisible();
  await form.getByRole('button', {name: 'Cancel'}).click();
  await expect(form).toHaveCount(0);
  await expect(edit).toBeFocused();
});

test('issue 248: an assistant routine alert links to the routine and opens the Admin assistant at its results', async ({page}) => {
  const data = bootstrap();
  (data.shell as any).alerts = true;
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await page.route('https://app.test/api/alerts/history', route => route.fulfill({json: {before: null, unread: 1, events: [{
    event: '40000000-0000-4000-8000-000000000061', kind: 'admin-routine', routine: routineId, conversation: null,
    created: 1000000, text: 'Weekly people summary is ready.', markdown: null, severity: 'info', read: false}]}}));
  await start(page, {data, hash: '#drawer=alerts'});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [],
    proposals: [], pending: []}}));
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([adminRoutine])}));
  await page.route(`https://app.test/company/assistant/routines/${routineId}/`, route => route.fulfill({json: {
    routine: adminRoutine, runs: [], messages: [{role: 'user', text: 'List new members.'}, {role: 'assistant', text: 'Nobody new.'}]}}));
  const history = page.locator('#alert-history');
  await expect(history).toContainText('Weekly people summary is ready.');
  const link = history.getByRole('link', {name: "Open the routine's results"});
  await expect(link).toHaveAttribute('href', `/#assistant=admin&routine=${routineId}`);
  await link.click();
  await expect(page.locator('#admin-routine-results')).toContainText('Nobody new.');
});

// The owner (2026-10-23): the workspace chips and the model and connector line belong to bots, not to the assistants.
test('the admin assistant hides the bot\'s workspace chips and model line, and a bot shows them again', async ({page}) => {
  const assistant = 'admin';
  await page.setViewportSize({width: 1680, height: 800});
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await page.route('https://app.test/account/apps/api/', route => route.fulfill({json: {active: [{id: 'a1', name: 'Notes'},
    {id: 'a2', name: 'Date Server'}]}}));
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [],
    proposals: [], pending: [], areas: ['people']}}));
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([adminRoutine])}));
  const chips = page.locator('#status-pills .status-pill');
  await expect(chips).toHaveText(['◎ 2 public apps ▾']);
  await page.locator(`#${assistant}-assistant-entry`).click();
  await expect(chips.first()).toBeHidden();
  await expect(page.locator('#status-pills')).toBeHidden();
  await expect(page.locator('.composer-line')).toBeHidden();
  await expect(page.locator('.run-strip')).toBeHidden();
  await routineShot(page, `${assistant}-assistant-no-chips`);
  await page.locator('#bot-list button.bot-item').first().click();
  // The bot's chips and run strip come back.
  await expect(page.locator('#status-pills')).toBeVisible();
  await expect(chips).toHaveText(['◎ 2 public apps ▾']);
});

// The owner (2026-10-23): the shared routine item keeps its contrast in every theme, for a bot and an assistant.
test('the shared routine item keeps its contrast in all eight themes, for bot and assistant routines', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  const bots = [{id: 'r1', name: 'Morning inbox', prompt: 'Summarize my inbox.', due: '2026-10-24T08:00:00Z', every_seconds: 86400, revision: 1},
    {id: 'r2', prompt: 'Check the queue. Then report.', due: '2026-10-24T09:00:00Z', every_seconds: 3600, paused: '2026-10-22T09:00:00Z', revision: 1}];
  await start(page, {data, chat: action => action === 'schedules' ? {json: bots} : undefined});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [],
    proposals: [], pending: [], areas: ['people']}}));
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([adminRoutine,
    {...adminRoutine, id: '40000000-0000-4000-8000-000000000002', name: 'Policy alert', paused: true, pause_text: 'You paused it.'}])}));
  const measure = (selector: string) => page.evaluate(selector => {
    const rgb = (value: string) => value.match(/[\d.]+/g)!.slice(0, 3).map(Number);
    const luminance = (value: string) => { const [r, g, b] = rgb(value).map(c => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });
      return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
    const ratio = (a: string, b: string) => { const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
    const behind = (start: Element | null) => {
      for (let item = start; item; item = item.parentElement) {
        const value = getComputedStyle(item).backgroundColor;
        if (!/rgba\(.*,\s*0\)$/.test(value) && value !== 'transparent') return value;
      }
      return 'rgb(255, 255, 255)';
    };
    const out: [string, string, number][] = [];
    for (const theme of ['dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast']) {
      document.documentElement.dataset.theme = theme;
      for (const part of ['summary', '.routine-when', '.routine-line', '.routine-paused', '.routine-buttons button:not(:disabled)',
        '.routine-delete-trigger', '.routine-note']) {
        const element = document.querySelector(`${selector} ${part}`);
        if (!element) continue;
        out.push([theme, part, ratio(getComputedStyle(element).color, behind(element))]);
      }
    }
    return out;
  }, selector);
  await expect(page.locator('#chat-schedules .routine-item')).toHaveCount(2);
  const bot = await measure('#chat-schedules');
  await page.locator('#admin-assistant-entry').click();
  await assistantRoutinesView(page);
  await expect(page.locator('#admin-routines .routine-item')).toHaveCount(2);
  const assistant = await measure('#admin-routines');
  expect(bot.length).toBeGreaterThanOrEqual(30);
  expect(assistant.length).toBeGreaterThanOrEqual(36);
  for (const [theme, part, value] of [...bot, ...assistant]) expect(value, `${theme} ${part}`).toBeGreaterThanOrEqual(4.5);
  if (ROUTINE_SHOTS) for (const theme of ['dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast']) {
    await page.evaluate(theme => { document.documentElement.dataset.theme = theme; }, theme);
    await page.locator('#panel').screenshot({path: `${ROUTINE_SHOTS}/theme-${theme}.png`});
  }
});

// The owner (2026-10-23): on a phone the panel is a sheet; the assistant's routines are in it, and Results closes it.
test('on a phone the assistant routines are in the panel sheet, and Results shows the runs in place of the conversation', async ({page}) => {
  await page.setViewportSize({width: 390, height: 800});
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [],
    proposals: [], pending: [], areas: ['people']}}));
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([adminRoutine])}));
  await page.route(`https://app.test/company/assistant/routines/${routineId}/`, route => route.fulfill({json: {
    routine: adminRoutine, runs: [], messages: [{role: 'user', text: 'List new members.'}, {role: 'assistant', text: 'Nobody new.'}]}}));
  await page.locator('#admin-assistant-entry').evaluate(entry => (entry as HTMLElement).click());
  await expect(page.locator('#assistant-main')).toBeVisible();
  await page.locator('#show-panel').click();
  await assistantRoutinesView(page);
  const item = page.locator('#admin-routines .routine-item');
  await expect(item).toBeInViewport();
  const width = await page.evaluate(() => document.documentElement.scrollWidth);
  expect(width).toBeLessThanOrEqual(390);
  await routineShot(page, 'phone-admin-routines-sheet');
  await item.getByRole('button', {name: 'Edit routine: Weekly people summary'}).click();
  await expect(page.getByRole('form', {name: 'Edit routine: Weekly people summary'})).toBeInViewport();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await routineShot(page, 'phone-admin-routine-editor');
  await page.getByRole('form', {name: 'Edit routine: Weekly people summary'}).getByRole('button', {name: 'Cancel'}).click();
  await item.getByRole('button', {name: 'Results of routine: Weekly people summary'}).click();
  await expect(page.locator('#admin-routine-results')).toBeInViewport();
  await expect(page.locator('#admin-routine-results')).toContainText('Nobody new.');
  await routineShot(page, 'phone-admin-routine-results');
});

test('in Simple mode the assistant panel keeps its About and Routines views', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const data = bootstrap();
  Object.assign(data.member.appearance, {interface_mode: 'simple'});
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [],
    proposals: [], pending: [], areas: ['people']}}));
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([adminRoutine])}));
  await page.locator('#admin-assistant-entry').evaluate(entry => (entry as HTMLElement).click());
  await page.locator('#show-panel').click();
  await assistantRoutinesView(page);
  await expect(page.locator('#admin-routines .routine-item')).toBeVisible();
});

// Bot routines use the shared routine item in the Agent settings modal.
test('bot routines use the shared routine item in the bot panel with the same controls', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const items = [{id: 'r1', name: 'Morning inbox', prompt: 'Summarize my inbox.', due: '2026-10-24T08:00:00Z', every_seconds: 86400,
    timezone: 'Europe/London', revision: 1}, {id: 'r2', prompt: 'Send the report.', due: '2026-10-24T09:00:00Z', revision: 1}];
  await start(page, {chat: action => action === 'schedules' ? {json: items} : undefined});
  // The routines are in the Agent settings modal's Routines tab.
  await openAgentSettings(page, 'Routines');
  const list = page.locator('#chat-schedules #chat-schedule-list');
  await expect(list.locator('.routine-item')).toHaveCount(2);
  const first = list.locator('.routine-item').first();
  await expect(first.locator('summary')).toHaveText('Morning inbox');
  await expect(first).toContainText('Next run:');
  await expect(first.getByRole('button', {name: 'Pause routine: Morning inbox'})).toBeVisible();
  await expect(first.getByRole('button', {name: 'Edit routine: Morning inbox'})).toBeVisible();
  await expect(first.getByRole('button', {name: 'Delete routine: Morning inbox'})).toBeVisible();
  // A bot routine has no Run now or Results: its runs are its conversation's turns.
  await expect(list.getByRole('button', {name: /^(Run routine now|Results of routine)/})).toHaveCount(0);
  // A one-time routine has no Pause.
  await expect(list.locator('.routine-item').nth(1).getByRole('button', {name: /^Pause routine/})).toHaveCount(0);
  await routineShot(page, 'bot-routines-panel');
});

// ADR 0208 synthetic read seam. Django tests establish tenant scope and audit guards.
const announcementNow = '2030-01-01T12:00:00Z';
function announcementItem(values: Record<string, unknown> = {}) {
  return {id: 'a0000000-0000-4000-8000-000000000001', revision: 1, title: 'Maintenance window',
    message: 'Save your work before maintenance.', scope: 'company', issuer: 'Operations', importance: 'Important',
    starts_at: '2030-01-01T11:00:00Z', ends_at: '2030-01-01T13:00:00Z', popup_due: false, ...values};
}
function announcementBootstrap() {
  const data = bootstrap() as any;
  data.announcements = {feed_url: '/api/announcements', dismiss_url: '/api/announcements/dismiss', context: 'server-owned-context'};
  data.member.timezone = 'America/New_York';
  data.account.announcements_url = '/company/announcements/';
  return data;
}

test('issue 249: open sessions receive notices, edits, and cancellations using server time', async ({page}) => {
  let notices: ReturnType<typeof announcementItem>[] = [];
  await page.route('https://app.test/api/announcements', route => route.fulfill({json: {
    server_now: announcementNow, poll_after_seconds: 1, announcements: notices}}));
  await start(page, {data: announcementBootstrap()});
  const banners = page.getByRole('region', {name: 'Announcements', exact: true});
  await expect(banners).toHaveCount(0);
  notices = [announcementItem()];
  await expect(banners.getByText('Maintenance window', {exact: true})).toBeVisible();
  await banners.getByRole('button', {name: 'More: Maintenance window'}).click();
  await expect(banners).toContainText('EST');
  notices = [announcementItem({revision: 2, title: 'Maintenance rescheduled'})];
  await expect(banners.getByText('Maintenance rescheduled', {exact: true})).toBeVisible();
  await expect(banners).not.toContainText('Maintenance window');
  notices = [];
  await expect(banners).toHaveCount(0);
});

test('issue 249: popup Escape persists dismissal across refresh and a new revision shows again', async ({page}) => {
  let show = false, revision = 1, dismissed = 0;
  const calls: any[] = [];
  await page.route('https://app.test/api/announcements', route => route.fulfill({json: {
    server_now: announcementNow, poll_after_seconds: 1,
    announcements: show ? [announcementItem({revision, popup_due: dismissed !== revision})] : []}}));
  await page.route('https://app.test/api/announcements/dismiss', async route => {
    expect(route.request().headers()['x-csrftoken']).toBe('page-csrf');
    const body = route.request().postDataJSON(); calls.push(body); dismissed = body.revision;
    return route.fulfill({json: {dismissed: true}});
  });
  await start(page, {data: announcementBootstrap()});
  const composer = page.locator('#chat-text');
  await expect(composer).toBeEnabled();
  await composer.focus();
  await expect(composer).toBeFocused();
  show = true;
  const popup = page.getByRole('dialog', {name: 'Maintenance window'});
  await expect(popup).toBeVisible();
  await expect(popup.getByRole('button', {name: 'Dismiss announcement'})).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(popup).toHaveCount(0);
  await expect(composer).toBeFocused();
  expect(calls).toEqual([{id: announcementItem().id, revision: 1, context: 'server-owned-context'}]);
  await start(page, {data: announcementBootstrap()});
  await expect(page.getByRole('region', {name: 'Announcements', exact: true})).toBeVisible();
  await expect(popup).toHaveCount(0);
  revision = 2;
  await expect(popup).toBeVisible();
  await popup.getByRole('button', {name: 'Dismiss announcement'}).click();
  await expect(popup).toHaveCount(0);
  expect(calls.at(-1).revision).toBe(2);
});

test('issue 249: failed popup dismissal keeps a visible retry', async ({page}) => {
  let dismissed = false, fails = true;
  await page.route('https://app.test/api/announcements', route => route.fulfill({json: {
    server_now: announcementNow, poll_after_seconds: 1, announcements: [announcementItem({popup_due: !dismissed})]}}));
  await page.route('https://app.test/api/announcements/dismiss', route => {
    if (fails) return route.fulfill({status: 503, json: {error: 'Unavailable'}});
    dismissed = true; return route.fulfill({json: {dismissed: true}});
  });
  await start(page, {data: announcementBootstrap()});
  const popup = page.getByRole('dialog', {name: 'Maintenance window'});
  await popup.getByRole('button', {name: 'Dismiss announcement'}).click();
  await expect(popup.getByRole('alert')).toHaveText('Dismissal could not be saved. Try again.');
  fails = false;
  await popup.getByRole('button', {name: 'Dismiss announcement'}).click();
  await expect(popup).toHaveCount(0);
});

for (const width of [375, 1280]) test(`issue 249: overlapping plain-text banners leave navigation usable at ${width}px`, async ({page}) => {
  await page.setViewportSize({width, height: 740});
  const text = '<img src=x onerror="window.announcementUnsafe=true">';
  await page.route('https://app.test/api/announcements', route => route.fulfill({json: {
    server_now: announcementNow, poll_after_seconds: 15, announcements: [
      announcementItem({message: text.repeat(25), importance: 'Critical'}),
      announcementItem({id: 'a0000000-0000-4000-8000-000000000002', title: 'Company notice', scope: 'company', issuer: 'Company admin'})]}}));
  await start(page, {data: announcementBootstrap()});
  const banners = page.getByRole('region', {name: 'Announcements', exact: true});
  await expect(banners.locator('.announcement-banner')).toHaveCount(width > 640 ? 2 : 1);
  await expect(banners.locator('.announcement-meta').first()).toHaveText('Company · Critical · Operations · until 08:00');
  await banners.getByRole('button', {name: 'More: Maintenance window'}).focus();
  await page.keyboard.press('Enter');
  await expect(banners.locator('.announcement-full .announcement-message')).toHaveText(text.repeat(25));
  expect(await banners.locator('img,script').count()).toBe(0);
  expect(await page.evaluate(() => (window as any).announcementUnsafe)).toBeUndefined();
  const box = await banners.boundingBox();
  expect(box!.height).toBeLessThanOrEqual(170);
  await page.screenshot({path: test.info().outputPath('announcements.png')});
  await openAccount(page);
  await page.locator('#account-row-announcements').click();
  await expect(page.locator('#account-page-announcements')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
});

test('in-modal company announcements manager loads, previews, schedules, and cancels notices', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const records: any[] = [{
    id: 'a0000000-0000-4000-8000-000000000010',
    title: 'Existing notice',
    message: 'Currently running notice.',
    importance: 20,
    importance_label: 'Important',
    starts_at: '2026-12-23T10:00:00Z',
    ends_at: '2030-12-24T12:00:00Z',
    popup: false,
    repeat_hours: 0,
    published: true,
    revision: 1,
    issuer: 'Alice Admin',
    state: 'Active',
    can_edit: true,
    can_end: true,
  }];
  const posts: any[] = [];
  await page.route('https://app.test/company/announcements/api/**', async route => {
    const req = route.request();
    if (req.method() === 'POST') {
      const body = req.postDataJSON();
      posts.push(body);
      if (body.action === 'schedule') {
        records.unshift({
          id: 'a0000000-0000-4000-8000-000000000011',
          title: body.title,
          message: body.message,
          importance: body.importance,
          importance_label: body.importance === 30 ? 'Critical' : body.importance === 20 ? 'Important' : 'Information',
          starts_at: '2030-01-01T10:00:00Z',
          ends_at: '2030-01-01T11:00:00Z',
          popup: body.popup,
          repeat_hours: body.repeat_hours,
          published: true,
          revision: 1,
          issuer: 'Alice Admin',
          state: 'Upcoming',
          can_edit: true,
          can_end: false,
        });
      } else if (body.action === 'cancel') {
        const hit = records.find(r => r.id === body.id);
        if (hit) { hit.state = 'Cancelled'; hit.can_edit = false; hit.can_end = false; hit.revision += 1; }
      }
    }
    return route.fulfill({json: {
      schema: 1,
      audience: 'Fixture Company',
      scope_label: 'Company announcement',
      viewer_zone: 'UTC',
      issuer: 'Alice Admin',
      context: 'ann-ctx',
      importance_choices: [{value: 10, label: 'Information'}, {value: 20, label: 'Important'}, {value: 30, label: 'Critical'}],
      repeat_choices: [{value: 0, label: 'Never'}, {value: 24, label: 'Every 24 hours'}, {value: 168, label: 'Every seven days'}],
      page: 1,
      has_previous: false,
      has_next: false,
      total: records.length,
      records,
    }});
  });
  await start(page, {data: announcementBootstrap(), hash: '#drawer=account&section=announcements'});
  const view = page.locator('#account-page-announcements');
  await expect(view).toBeVisible();
  await expect(view.getByText('Existing notice')).toBeVisible();

  await view.getByRole('button', {name: 'New announcement'}).click();
  await view.getByLabel('Title').fill('Planned upgrade');
  await view.getByLabel('Message').fill('Short restart tonight.');
  await view.getByRole('button', {name: 'Critical'}).click();
  await view.getByLabel('Audit reason').fill('Upgrade window');
  await expect(view.locator('.ann-preview')).toContainText('Planned upgrade');
  await view.getByRole('button', {name: 'Schedule announcement'}).click();
  await expect(view.getByRole('status')).toHaveText('Announcement scheduled.');
  expect(posts[0]).toMatchObject({action: 'schedule', title: 'Planned upgrade', importance: 30, reason: 'Upgrade window'});

  const activeCard = view.locator('.ann-card', {hasText: 'Existing notice'});
  await activeCard.getByRole('button', {name: 'Cancel'}).click();
  await activeCard.getByLabel('Reason').fill('No longer needed');
  await activeCard.getByRole('button', {name: 'Cancel announcement'}).click();
  await expect(view.getByRole('status')).toHaveText('Announcement cancelled.');
  expect(posts[1]).toMatchObject({action: 'cancel', id: 'a0000000-0000-4000-8000-000000000010', reason: 'No longer needed'});
});

test('issue 249: confirmed expiry removes notices even when the next refresh fails', async ({page}) => {
  let reads = 0;
  await page.route('https://app.test/api/announcements', route => {
    if (++reads > 1) return route.fulfill({status: 503, json: {error: 'Unavailable'}});
    return route.fulfill({json: {server_now: announcementNow, poll_after_seconds: 1,
      announcements: [announcementItem({ends_at: '2030-01-01T12:00:01.500Z'})]}});
  });
  await start(page, {data: announcementBootstrap()});
  const banners = page.getByRole('region', {name: 'Announcements', exact: true});
  await expect(banners).toBeVisible();
  await expect(banners).toHaveCount(0);
  expect(reads).toBeGreaterThan(1);
});

test('issue 249: another tab changing company clears notices without an empty announcement strip', async ({page}) => {
  let changed = false;
  await page.route('https://app.test/api/announcements', route => {
    expect(route.request().headers()['x-announcement-context']).toBe('server-owned-context');
    return changed ? route.fulfill({status: 409, json: {error: 'Company context changed'}}) : route.fulfill({json: {
      server_now: announcementNow, poll_after_seconds: 1, announcements: [announcementItem()]}});
  });
  await start(page, {data: announcementBootstrap()});
  const banners = page.getByRole('region', {name: 'Announcements', exact: true});
  await expect(banners).toBeVisible();
  changed = true;
  await expect(banners).toHaveCount(0);
  await expect(page.locator('.announcement-banners')).toHaveCount(0);
  await expect(page.getByRole('button', {name: 'Reload', exact: true})).toHaveCount(0);
  await page.screenshot({path: test.info().outputPath('no-announcement-strip.png')});
  changed = false;
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await expect(banners).toBeVisible();
});

test('issue 249: a stalled dismissal never prevents closing the popup for this tab', async ({page}) => {
  let dismissing = false, release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  await page.route('https://app.test/api/announcements', route => route.fulfill({json: {
    server_now: announcementNow, poll_after_seconds: 1, announcements: [announcementItem({popup_due: true})]}}));
  await page.route('https://app.test/api/announcements/dismiss', async route => {
    dismissing = true;
    await gate;
    await route.fulfill({status: 503, json: {error: 'Unavailable'}}).catch(() => {});
  });
  try {
    await start(page, {data: announcementBootstrap()});
    const popup = page.getByRole('dialog', {name: 'Maintenance window'});
    await popup.getByRole('button', {name: 'Dismiss announcement'}).click();
    await expect.poll(() => dismissing).toBe(true);
    await expect(popup.getByRole('button', {name: 'Close for this tab'})).toBeEnabled();
    await page.keyboard.press('Escape');
    await expect(popup).toHaveCount(0);
    await expect(page.getByRole('region', {name: 'Announcements', exact: true})).toBeVisible();
    release();
    await start(page, {data: announcementBootstrap()});
    await expect(popup).toBeVisible();
    await popup.getByRole('button', {name: 'Close for this tab'}).click();
    await expect(popup).toHaveCount(0);
  } finally { release(); }
});

// The owner (2026-10-23): who wrote each message is distinct in both assistants, bot chats, and rooms, and an
// assistant offers a routine draft that the person saves through the Routines form. The ADR 0155 and ADR 0207
// amendments of 2026-10-23. Screenshots go to SPEAKER_SHOTS when it is set; the suite never needs them.
// 08:12 and 08:13 UTC are 09:12 and 09:13 in the fixture member's zone, Europe/London.
const speakerMessages = [
  {role: 'user', text: 'Every day at 8AM send me an alert with the list of active users', at: '2026-10-23T08:12:00+00:00'},
  {role: 'assistant', text: 'I cannot send alerts from this chat, but you can save a **routine**.', at: '2026-10-23T08:13:00+00:00'}];
const ratio = (a: string, b: string) => contrastRatio(parseRgb(a), parseRgb(b));

async function openSpeakerAssistant(page: Page, data = bootstrap(), view: Record<string, unknown> = {}) {
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: '20000000-0000-4000-8000-000000000011',
    messages: speakerMessages, proposals: [], pending: [], drafts: [suggested], areas: ['people'], ...view}}));
  // Simple mode and a phone keep the rail entry out of view; the entry is still the way in.
  await page.locator('#admin-assistant-entry').evaluate(entry => (entry as HTMLElement).click());
  await expect(page.locator('#assistant-main')).toBeVisible();
  return page.locator('#assistant-history');
}

for (const mode of ['full', 'simple'])
test(`speakers: the Admin assistant names who wrote each message and tints the person's in ${mode} mode`, async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const data = bootstrap();
  Object.assign(data.member.appearance, {interface_mode: mode});
  const history = await openSpeakerAssistant(page, data);
  const mine = history.getByRole('article', {name: 'You, 09:12'});
  const reply = history.getByRole('article', {name: 'Admin assistant, 09:13'});
  await expect(mine).toContainText('Every day at 8AM');
  await expect(mine.locator('.said-head')).toHaveText('You 09:12');
  await expect(reply.locator('.said-head')).toHaveText('Admin assistant 09:13');
  await expect(reply.locator('strong')).toHaveText('routine');
  // Existing hooks stay: each message is still a .chat-turn, and the person's text is .chat-user.
  await expect(history.locator('.chat-turn')).toHaveCount(2);
  await expect(history.locator('.chat-turn .chat-user')).toHaveText(speakerMessages[0].text);
  const person = await speakerColours(mine), answer = await speakerColours(reply);
  expect(person.barWidth).toBe('3px');
  expect(person.block).not.toBe(person.page);
  expect(answer.barWidth).toBe('0px');
  expect(answer.block).toBe(answer.page);
  expect(person.align).not.toBe('right');
  // The two messages are apart, and the reply's text lines up with the person's text.
  const [a, b] = [await mine.boundingBox(), await reply.boundingBox()];
  expect(b!.y - (a!.y + a!.height)).toBeGreaterThanOrEqual(8);
  const [mineText, replyText] = [await mine.locator('.said-who').boundingBox(), await reply.locator('.said-who').boundingBox()];
  expect(Math.abs(mineText!.x - replyText!.x)).toBeLessThanOrEqual(1);
  await shot(page, `admin-assistant-${mode}`);
});

test('routine suggestion: the card opens the shared routine editor filled in, and only Save routine creates the routine', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  let saved = false, reads = 0;
  await page.route('https://app.test/company/assistant/api/', route => { reads++; return route.fulfill({json: {
    conversation: '20000000-0000-4000-8000-000000000011', messages: speakerMessages, proposals: [], pending: [],
    drafts: [{...suggested, saved}], areas: ['people']}}); });
  const posts: any[] = [];
  let routines: any[] = [];
  await page.route('https://app.test/company/assistant/routines/', async route => {
    if (route.request().method() === 'GET') return route.fulfill({json: routineListing(routines)});
    const body = route.request().postDataJSON();
    posts.push(body);
    const created = {...adminRoutine, id: '40000000-0000-4000-8000-000000000009', name: body.name, prompt: body.prompt,
      schedule: {...body.schedule, days: [], month_day: null}, schedule_text: 'Every day at 08:00 (America/New_York)',
      last_run_at: null, last_status: null, status_text: null};
    routines = [created];
    saved = true;
    return route.fulfill({json: {routine: created}});
  });
  await page.locator('#admin-assistant-entry').click();
  const card = page.getByRole('region', {name: 'Suggested routine: Daily active users'});
  await expect(card).toContainText('Save as routine: Daily active users · every day at 08:00 (America/New_York)');
  await expect(card).toContainText('Nothing is saved yet.');
  // The card follows the person's message, before the reply.
  expect(await page.locator('#assistant-history').evaluate(node => [...node.querySelectorAll('.chat-user, .routine-draft-card, .chat-answer')]
    .map(item => item.className.split(' ')[0]))).toEqual(['chat-user', 'app-approval-card', 'chat-answer']);
  await shot(page, 'routine-suggestion-card');
  await card.getByRole('button', {name: 'Edit'}).click();
  // The card opens the panel's Routines view, with the shared editor.
  await expect(page.getByRole('group', {name: 'Assistant panel views'}).getByRole('button', {name: 'Routines'})).toHaveAttribute('aria-pressed', 'true');
  const form = page.locator('#panel #admin-routines').getByRole('form', {name: 'New routine'});
  await expect(form.locator('input[name="name"]')).toBeFocused();
  await expect(page.locator('#assistant-history')).toBeVisible();
  await card.getByRole('button', {name: 'Save routine'}).click();
  await expect(form.locator('input[name="name"]')).toHaveValue('Daily active users');
  await expect(form.locator('textarea[name="prompt"]')).toHaveValue('List the members with status active.');
  await expect(form.locator('select[name="kind"]')).toHaveValue('daily');
  await expect(form.locator('input[name="time"]')).toHaveValue('08:00');
  await expect(form.locator('select[name="time_zone"]')).toHaveValue('America/New_York');
  await expect(form.getByRole('button', {name: 'Save routine'})).toBeFocused();
  // Opening the form saved nothing; the person's press on Save routine does.
  expect(posts).toEqual([]);
  await shot(page, 'routine-suggestion-form');
  await form.getByRole('button', {name: 'Save routine'}).click();
  await expect(page.locator('#admin-routines .routine-item')).toContainText('Daily active users');
  expect(posts).toEqual([{action: 'create', name: 'Daily active users', prompt: 'List the members with status active.',
    schedule: {frequency: 'daily', time: '08:00', time_zone: 'America/New_York'}}]);
  // A saved routine reads the conversation again, so the card says so.
  await expect.poll(() => reads).toBeGreaterThan(1);
  await expect(card).toContainText('You saved a routine with this name and question.');
});

test('speakers: a bot chat names you and the bot with the time, and tints your message', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const at = Date.UTC(2026, 9, 23, 8, 12) / 1000;
  await start(page, {hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {next_before: null, turns: [
    {message: '00000000-0000-4000-8000-0000000000e1', cursor: 1, run: '10000000-0000-4000-8000-0000000000e1', text: 'What is on my calendar?',
      chunks: ['You have **two** meetings.'], state: 'completed', outcome: 'completed', actions: [], started_at: at, finished_at: at + 60}]}} : undefined});
  const turn = page.locator('.chat-turn', {hasText: 'What is on my calendar?'});
  const mine = turn.getByRole('article', {name: 'You, 09:12'});
  const reply = turn.getByRole('article', {name: 'Assistant, 09:13'});
  await expect(mine).toContainText('What is on my calendar?');
  await expect(reply.locator('.chat-answer strong')).toHaveText('two');
  // The owner (2026-11-16): no name line above the agent's answer, and no time or rating under it; the article
  // name above still says who answered and when.
  await expect(reply.locator('.said-head')).toHaveCount(0);
  await expect(reply.locator('.chat-turn-time, .chat-feedback')).toHaveCount(0);
  // Owner 2026-11-18: the member's message is a coloured bubble with no bar.
  const person = await speakerColours(mine);
  expect(person.barWidth).toBe('0px');
  expect(person.block).not.toBe(person.page);
  expect((await speakerColours(reply)).barWidth).toBe('0px');
  await shot(page, 'bot-chat');
  // The owner (2026-11-16): on a wide screen the prompt and the answer stay in one 924 px column, not at the
  // window's edge; The prompt's bubble ends 12 px inside the answer row's right edge.
  await page.setViewportSize({width: 2200, height: 800});
  await expect.poll(async () => (await mine.boundingBox())!.width).toBeLessThanOrEqual(924);
  const [prompt, answer] = [await mine.boundingBox(), await reply.boundingBox()];
  expect(Math.abs((prompt!.x + prompt!.width) - (answer!.x + answer!.width) + 12)).toBeLessThan(1);
});

test('speakers: in a room each person is named, your posts read You, and a person\'s post is tinted', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const {data, thread} = roomsFixture();
  const value: any = thread([]);
  value.room.members = [{subject: 's-alice', name: 'Alice Admin'}, {subject: 's-bob', name: 'Bob Builder'}];
  value.posts = [
    {id: 'q1', sequence: 0, author_kind: 'member', author: 's-bob', author_name: 'Bob Builder', text: 'Who is on call?', created: 1_800_000_000},
    {id: 'a1', sequence: 1, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', text: 'Bob is on call.', created: 1_800_000_060, reply_to: 'q1', turn: 't1'},
    {id: 'q2', sequence: 2, author_kind: 'member', author: 's-alice', author_name: 'Alice Admin', text: 'Thanks, Bob.', created: 1_800_000_120}];
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(value)}\n\n`}));
  await openRoom(page);
  const history = page.locator('#room-history');
  const bob = history.getByRole('article', {name: 'Bob Builder, 08:00'});
  const mine = history.getByRole('article', {name: 'You, 08:02'});
  await expect(bob.locator('.room-who')).toHaveText('Bob Builder');
  await expect(mine.locator('.room-who')).toHaveText('You');
  await expect(history.getByRole('article', {name: 'Assistant, 08:01'})).toContainText('Bob is on call.');
  for (const post of [bob, mine]) {
    const colours = await speakerColours(post);
    expect(colours.barWidth).toBe('3px');
    expect(colours.block).not.toBe(colours.page);
  }
  await shot(page, 'room');
});

test('speakers: labels, times and text keep 4.5:1 and the bar 3:1 in every scheme', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const data = bootstrap();
  data.member.appearance.theme = SCHEMES[0][0];
  const history = await openSpeakerAssistant(page, data);
  for (const [theme, label] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const person = await speakerColours(history.getByRole('article', {name: 'You, 09:12'}));
    const reply = await speakerColours(history.getByRole('article', {name: 'Admin assistant, 09:13'}));
    for (const [name, colour, background] of [['label', person.who!, person.block], ['time', person.time!, person.block],
      ['text', person.text, person.block], ['reply label', reply.who!, reply.block], ['reply time', reply.time!, reply.block],
      ['reply text', reply.text, reply.block]] as const)
      expect(ratio(colour, background), `${name} in ${label}`).toBeGreaterThanOrEqual(4.5);
    expect(ratio(person.bar, person.block), `bar on the tint in ${label}`).toBeGreaterThanOrEqual(3);
    expect(ratio(person.bar, person.page), `bar on the page in ${label}`).toBeGreaterThanOrEqual(3);
    if (theme === 'daylight' || theme === 'graphite') await shot(page, `admin-assistant-${theme}`);
  }
});

test('speakers: at 390 px a message keeps its writer and time on one line, fills the width, and the page does not scroll sideways', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  const history = await openSpeakerAssistant(page);
  const mine = history.getByRole('article', {name: 'You, 09:12'});
  await expect(mine).toBeVisible();
  // The time uses the mono web font; measured before it loads, its fallback sits a few pixels lower (job 321011).
  await page.evaluate(() => document.fonts.ready);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  const [head, who, time] = [mine.locator('.said-head'), mine.locator('.said-who'), mine.locator('.said-time')];
  const [whoBox, timeBox, headBox, box, list] = await Promise.all([who.boundingBox(), time.boundingBox(), head.boundingBox(),
    mine.boundingBox(), history.boundingBox()]);
  expect(Math.abs(whoBox!.y - timeBox!.y)).toBeLessThanOrEqual(2);
  expect(headBox!.height).toBeLessThanOrEqual(24);
  // Not a right-aligned bubble: the block starts at the list's left edge and spans most of it.
  expect(box!.x - list!.x).toBeLessThanOrEqual(16);
  expect(box!.width).toBeGreaterThan(list!.width * 0.85);
  await shot(page, 'admin-assistant-phone');
  await page.getByRole('region', {name: 'Suggested routine: Daily active users'}).scrollIntoViewIfNeeded();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  await shot(page, 'routine-suggestion-card-phone');
});

// Owner request 2026-10-23: importance colour, an icon, and one compact row per banner (ADR 0208 note).
const LEVELS = [['Critical', 'critical', '--alert-critical'], ['Important', 'important', '--alert-warning'], ['Information', 'information', '--alert-info']] as const;
function routeNotices(page: Page, notices: () => ReturnType<typeof announcementItem>[]) {
  return page.route('https://app.test/api/announcements', route => route.fulfill({json: {
    server_now: announcementNow, poll_after_seconds: 15, announcements: notices()}}));
}
const noticeId = (index: number) => `a0000000-0000-4000-8000-${String(index).padStart(12, '0')}`;

test('announcement banners use importance colours and keep contrast in every scheme', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 740});
  await routeNotices(page, () => LEVELS.map(([importance], index) => announcementItem({id: noticeId(index + 1), title: `${importance} title`, importance})));
  await start(page, {data: announcementBootstrap()});
  const banners = page.getByRole('region', {name: 'Announcements', exact: true});
  await expect(banners.locator('.announcement-banner')).toHaveCount(3);
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const tints = new Set<string>();
    for (const [importance, tone, token] of LEVELS) {
      const banner = banners.locator(`.announcement-banner.${tone}`);
      await expect(banner).toHaveAttribute('data-importance', importance);
      const result = await banner.evaluate((element, token) => {
        const canvas = document.createElement('canvas'), context = canvas.getContext('2d', {willReadFrequently: true})!;
        const rgb = (color: string) => { context.clearRect(0, 0, 1, 1); context.fillStyle = color; context.fillRect(0, 0, 1, 1); return [...context.getImageData(0, 0, 1, 1).data].slice(0, 3); };
        const lum = (color: string) => rgb(color).map(v => v / 255).map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4).reduce((sum, v, i) => sum + v * [.2126, .7152, .0722][i], 0);
        const ratio = (a: string, b: string) => { const [lo, hi] = [lum(a), lum(b)].sort((x, y) => x - y); return (hi + .05) / (lo + .05); };
        const style = (selector: string) => getComputedStyle(element.querySelector(selector)!);
        const box = getComputedStyle(element), tint = box.backgroundColor, panel = getComputedStyle(element.parentElement!).backgroundColor;
        const level = getComputedStyle(document.documentElement).getPropertyValue(token).trim();
        return {tint, level: rgb(level).join(), bar: rgb(box.borderLeftColor).join(), icon: rgb(style('.announcement-icon').color).join(),
          barWidth: parseFloat(box.borderLeftWidth), title: ratio(style('.announcement-title').color, tint), snippet: ratio(style('.announcement-snippet').color, tint),
          meta: ratio(style('.announcement-meta').color, tint), more: ratio(style('.announcement-more').color, tint),
          iconRatio: ratio(style('.announcement-icon').color, tint), barOnPanel: ratio(box.borderLeftColor, panel), tinted: rgb(tint).join() !== rgb(panel).join()};
      }, token);
      const where = `${theme} ${importance}`;
      expect(result.bar, where).toBe(result.level);
      expect(result.icon, where).toBe(result.level);
      expect(result.tinted, where).toBe(true);
      expect(result.barWidth, where).toBeGreaterThanOrEqual(importance === 'Critical' ? 6 : 4);
      for (const name of ['title', 'snippet', 'meta', 'more'] as const) expect(result[name], `${where} ${name}`).toBeGreaterThanOrEqual(4.5);
      expect(result.iconRatio, where).toBeGreaterThanOrEqual(3);
      expect(result.barOnPanel, where).toBeGreaterThanOrEqual(3);
      tints.add(result.tint);
    }
    expect(tints.size, theme).toBe(3);
  }
});

test('a single announcement banner is one compact row that shows its message and expands to plain text', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 740});
  const message = 'The office network is down. Use the guest Wi-Fi until 15:00 and save your work often. '.repeat(4) + '\n<b>Second line</b>';
  await routeNotices(page, () => [announcementItem({title: 'HELP', message, importance: 'Critical', scope: 'company', issuer: 'Dana Admin'})]);
  await start(page, {data: announcementBootstrap()});
  const banners = page.getByRole('region', {name: 'Announcements', exact: true});
  const banner = banners.locator('.announcement-banner');
  await expect(banner.locator('.announcement-title')).toHaveText('HELP');
  await expect(banner.locator('.announcement-snippet')).toBeVisible();
  await expect(banner.locator('.announcement-snippet')).toContainText('The office network is down.');
  await expect(banner.locator('.announcement-meta')).toHaveText('Company · Critical · Dana Admin · until 08:00');
  expect((await banner.boundingBox())!.height).toBeLessThanOrEqual(48);
  const lead = banner.locator('.announcement-lead');
  expect(await lead.evaluate(element => getComputedStyle(element).textOverflow)).toBe('ellipsis');
  expect(await lead.evaluate(element => element.scrollWidth > element.clientWidth)).toBe(true);
  const more = banner.getByRole('button', {name: 'More: HELP'});
  await expect(more).toHaveAttribute('aria-expanded', 'false');
  await banner.locator('.announcement-title').click();
  const full = banner.locator('.announcement-full .announcement-message');
  await expect(full).toBeVisible();
  expect(await full.evaluate(element => element.textContent)).toBe(message);
  expect(await full.evaluate(element => (element as HTMLElement).innerText.includes('\n<b>Second line</b>'))).toBe(true);
  expect(await banners.locator('b').count()).toBe(0);
  await expect(banner.getByRole('button', {name: 'Less: HELP'})).toHaveAttribute('aria-expanded', 'true');
  await expect(banner.locator('.announcement-snippet')).toHaveClass(/visually-hidden/);
  await expect(banner).toContainText('EST');
  await banner.getByRole('button', {name: 'Less: HELP'}).click();
  await expect(full).toHaveCount(0);
  await expect(banner.locator('.announcement-snippet')).toBeVisible();
  await page.keyboard.press('Enter');
  await expect(full).toBeVisible();
});

test('announcement banners follow ADR 0208 order and collapse to +N more', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 740});
  const feed = [['Information', 'Info one'], ['Important', 'Important one'], ['Critical', 'Critical one'], ['Information', 'Info two'], ['Critical', 'Critical two']]
    .map(([importance, title], index) => announcementItem({id: noticeId(index + 1), importance, title}));
  await routeNotices(page, () => feed);
  await start(page, {data: announcementBootstrap()});
  const banners = page.getByRole('region', {name: 'Announcements', exact: true});
  const titles = banners.locator('.announcement-title');
  await expect(titles).toHaveText(['Critical one', 'Critical two', 'Important one']);
  const overflow = banners.getByRole('button', {name: '+2 more'});
  await expect(overflow).toHaveAttribute('aria-expanded', 'false');
  await overflow.click();
  await expect(titles).toHaveText(['Critical one', 'Critical two', 'Important one', 'Info one', 'Info two']);
  expect((await banners.boundingBox())!.height).toBeLessThanOrEqual(220);
  await expect(page.locator('#account-button')).toBeInViewport();
  await banners.getByRole('button', {name: 'Show fewer'}).click();
  await expect(titles).toHaveCount(3);
});

test('a Critical banner uses role alert only when it first appears, and others use role status', async ({page}) => {
  await page.clock.install({time: new Date('2030-01-01T12:00:00Z')});
  await page.setViewportSize({width: 1280, height: 740});
  let notices = [announcementItem({importance: 'Important'})], reads = 0;
  await page.route('https://app.test/api/announcements', route => { reads++; return route.fulfill({json: {
    server_now: announcementNow, poll_after_seconds: 1, announcements: notices}}); });
  await start(page, {data: announcementBootstrap()});
  const banners = page.getByRole('region', {name: 'Announcements', exact: true});
  await expect(banners.getByRole('status')).toHaveCount(1);
  await expect(banners.getByRole('alert')).toHaveCount(0);
  notices = [announcementItem({id: noticeId(9), title: 'HELP', importance: 'Critical'}), ...notices];
  await page.clock.runFor(1500);
  await expect(banners.getByRole('alert')).toContainText('HELP');
  await expect(banners.getByRole('status')).toHaveCount(1);
  const before = reads;
  await page.clock.runFor(11_000);
  expect(reads).toBeGreaterThan(before);
  await expect(banners.getByRole('alert')).toHaveCount(0);
  await expect(banners.getByRole('status')).toHaveCount(2);
  await page.clock.runFor(3000);
  await expect(banners.getByRole('alert')).toHaveCount(0);
});

test('announcement banners on a phone wrap the message to two lines, then expand', async ({page}) => {
  await page.setViewportSize({width: 390, height: 740});
  await routeNotices(page, () => [announcementItem({title: 'HELP', importance: 'Critical', message: 'The office network is down for every team. '.repeat(8)}),
    announcementItem({id: noticeId(2)})]);
  await start(page, {data: announcementBootstrap()});
  const banners = page.getByRole('region', {name: 'Announcements', exact: true});
  const banner = banners.locator('.announcement-banner');
  await expect(banner).toHaveCount(1);
  await expect(banners.getByRole('button', {name: '+1 more'})).toBeVisible();
  const lead = banner.locator('.announcement-lead');
  const lines = await lead.evaluate(element => element.getBoundingClientRect().height / parseFloat(getComputedStyle(element).lineHeight));
  expect(lines).toBeGreaterThan(1.5);
  expect(lines).toBeLessThanOrEqual(2.1);
  expect((await banner.getByRole('button', {name: 'More: HELP'}).boundingBox())!.height).toBeGreaterThanOrEqual(44);
  await banner.getByRole('button', {name: 'More: HELP'}).click();
  await expect(banner.locator('.announcement-full .announcement-message')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await expect(page.locator('#account-button')).toBeInViewport();
});

async function pausePillClock(page: Page) {
  await page.clock.install({time: new Date('2030-01-01T12:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T12:00:01Z'));
}
test('issue 274: failed initial status reads do not invent pills and later recover', async ({page}) => {
  await pausePillClock(page);
  await observeFixtureRequests(page, {observe: ['/account/apps/api/']});
  let available = false;
  await page.route('https://app.test/account/apps/api/', route => route.fulfill({status: available ? 200 : 503,
    json: {active: [{id: 'a1', name: 'Recovered app'}]}}));
  await start(page); await settleFixtureRequests(page);
  const pills = page.locator('#status-pills .status-pill:not(.model):not(.reach)');
  await expect(pills).toHaveCount(0);
  available = true;
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await page.clock.runFor(60); await settleFixtureRequests(page);
  await expect(pills).toHaveText(['◎ Recovered app · public']);
  await expect(pills).not.toHaveAttribute('title', /^Last confirmed status\./);
});

for (const surface of ['pill', 'Edit agent'] as const)
test(`issue 274: an unconfirmed model change in ${surface} shows an error and releases busy`, async ({page}) => {
  const errors: string[] = [], posted: unknown[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('https://app.test/account/model/api/**', route => {
    if (route.request().method() === 'POST') {
      posted.push(route.request().postDataJSON());
      return route.abort('internetdisconnected');
    }
    return route.fulfill({json: modelPicker(bot, 'endpoint:sonnet')});
  });
  await start(page);
  const pill = page.locator('.promptbar-model-btn');
  await expect(pill).toHaveText('Sonnet');
  const error = 'The model change could not be confirmed. Check your connection and try again.';
  if (surface === 'pill') {
    await pill.click();
    const picker = page.getByRole('listbox', {name: 'Choose a model'});
    await picker.getByRole('option', {name: /Haiku/}).click();
    await expect(page.locator('#app-toast-stack .app-toast-error[role="alert"] .app-toast-text')).toHaveText(error);
    await expect(picker.getByRole('alert')).toHaveCount(0);
    await expect(picker.getByRole('option', {name: /Sonnet/})).toHaveAttribute('aria-selected', 'true');
    await expect(picker.getByRole('option', {name: /Haiku/})).toBeEnabled();
  } else {
    await openAgentSettings(page, 'Edit agent');
    const picker = page.getByRole('button', {name: 'Model for this agent'});
    const field = page.locator('.bot-edit-section').filter({has: picker});
    await pickModelSelect(page, 'Model for this agent', /Haiku/);
    await page.locator('.bot-save-bar').getByRole('button', {name: 'Save agent'}).click();
    await expect(field.getByRole('alert')).toHaveText(error);
    await expect(picker).toContainText('Sonnet');
    await expect(picker).toBeEnabled();
  }
  await expect(pill).toHaveText('Sonnet');
  await page.evaluate(() => new Promise(requestAnimationFrame));
  expect(posted).toEqual([{bot, model: 'endpoint:haiku'}]);
  expect(errors).toEqual([]);
});

for (const failure of ['body-read', 'invalid-json', 'wrong-bot', 'malformed-picker'] as const)
test(`issue 274: successful model headers with ${failure} remain unconfirmed`, async ({page}) => {
  const errors: string[] = [], posted: unknown[] = [];
  page.on('pageerror', error => errors.push(error.message));
  if (failure === 'body-read') await page.addInitScript(() => {
    const nativeFetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      const response = await nativeFetch(input, init);
      const url = input instanceof Request ? input.url : String(input);
      if (init?.method === 'POST' && new URL(url, location.href).pathname === '/account/model/api/' && response.ok) {
        return new Proxy(response, {get(target, key) {
          if (key === 'json') return () => Promise.reject(new TypeError('Response body interrupted'));
          const value = Reflect.get(target, key, target);
          return typeof value === 'function' ? value.bind(target) : value;
        }});
      }
      return response;
    };
  });
  await page.route('https://app.test/account/model/api/**', route => {
    if (route.request().method() !== 'POST') return route.fulfill({json: modelPicker(bot, 'endpoint:sonnet')});
    posted.push(route.request().postDataJSON());
    if (failure === 'invalid-json') return route.fulfill({status: 200, contentType: 'application/json', body: '{'});
    if (failure === 'wrong-bot') return route.fulfill({json: modelPicker('30000000-0000-4000-8000-000000000002', 'endpoint:haiku')});
    if (failure === 'malformed-picker') return route.fulfill({json: {bot, choices: [], current: 'endpoint:haiku'}});
    return route.fulfill({json: modelPicker(bot, 'endpoint:haiku')});
  });
  await start(page);
  const pill = page.locator('.promptbar-model-btn');
  await expect(pill).toHaveText('Sonnet');
  await pill.click();
  const picker = page.getByRole('listbox', {name: 'Choose a model'});
  await picker.getByRole('option', {name: /Haiku/}).click();
  await expect(page.locator('#app-toast-stack .app-toast-error[role="alert"] .app-toast-text')).toHaveText('The model change could not be confirmed. Check your connection and try again.');
  await expect(picker.getByRole('alert')).toHaveCount(0);
  await expect(picker.getByRole('option', {name: /Sonnet/})).toHaveAttribute('aria-selected', 'true');
  await expect(picker.getByRole('option', {name: /Haiku/})).toBeEnabled();
  await expect(pill).toHaveText('Sonnet');
  await page.evaluate(() => new Promise(requestAnimationFrame));
  expect(posted).toEqual([{bot, model: 'endpoint:haiku'}]);
  expect(errors).toEqual([]);
});

test('issue 274: an unreadable HTTP refusal keeps the known refusal fallback', async ({page}) => {
  await page.route('https://app.test/account/model/api/**', route => route.request().method() === 'POST'
    ? route.fulfill({status: 409, contentType: 'text/plain', body: 'Not JSON'})
    : route.fulfill({json: modelPicker(bot, 'endpoint:sonnet')}));
  await start(page);
  const pill = page.locator('.promptbar-model-btn');
  await expect(pill).toHaveText('Sonnet');
  await pill.click();
  const picker = page.getByRole('listbox', {name: 'Choose a model'});
  await picker.getByRole('option', {name: /Haiku/}).click();
  await expect(page.locator('#app-toast-stack .app-toast-error[role="alert"] .app-toast-text')).toHaveText('The model was not changed.');
  await expect(picker.getByRole('alert')).toHaveCount(0);
  await expect(picker.getByRole('option', {name: /Haiku/})).toBeEnabled();
  await expect(pill).toHaveText('Sonnet');
});

for (const outcome of ['rejected', 'confirmed'] as const)
test(`issue 274: a ${outcome} prior-bot POST cannot finish the new bot's local state`, async ({page}) => {
  const otherBot = '30000000-0000-4000-8000-000000000002';
  const otherConversation = '20000000-0000-4000-8000-000000000002';
  let releaseA!: () => void, releaseB!: () => void, releaseRead!: () => void;
  const gateA = new Promise<void>(resolve => releaseA = resolve), gateB = new Promise<void>(resolve => releaseB = resolve);
  const readGate = new Promise<void>(resolve => releaseRead = resolve);
  let aPosts = 0, bPosts = 0, revisit = false, heldReads = 0;
  await page.route('https://app.test/account/model/api/**', async route => {
    if (route.request().method() === 'POST') {
      const body = route.request().postDataJSON();
      if (body.bot === bot) {
        aPosts++; await gateA;
        return outcome === 'rejected' ? route.abort('internetdisconnected') : route.fulfill({json: modelPicker(bot, 'endpoint:haiku')});
      }
      bPosts++; await gateB;
      return route.fulfill({json: modelPicker(otherBot, 'endpoint:haiku')});
    }
    const forBot = new URL(route.request().url()).searchParams.get('bot')!;
    if (forBot === bot && revisit) {heldReads++; await readGate;}
    return route.fulfill({json: modelPicker(forBot, forBot === bot ? 'endpoint:sonnet' : 'endpoint:qwen')});
  });
  try {
    await start(page, {chat: (action, body) => {
      if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: otherBot, name: 'Writer'}]};
      if (action === 'ensure' && body.bot === otherBot) return {json: otherConversation};
      if (action === 'conversation_bot' && body.conversation === otherConversation) return {json: {bot: otherBot, name: 'Writer'}};
      if (action === 'history_page' && body.conversation === otherConversation) return {json: {turns: [], next_before: null}};
    }});
    const pill = page.locator('.promptbar-model-btn');
    await expect(pill).toHaveText('Sonnet');
    await pill.click();
    await page.getByRole('listbox', {name: 'Choose a model'}).getByRole('option', {name: /Haiku/}).click();
    await expect.poll(() => aPosts).toBe(1);
    await page.locator(`.bot-item[data-bot="${otherBot}"]`).click();
    await expect(pill).toHaveText('Qwen');
    await pill.click();
    const picker = page.getByRole('listbox', {name: 'Choose a model'});
    if (outcome === 'confirmed') {
      await picker.getByRole('option', {name: /Haiku/}).click();
      await expect.poll(() => bPosts).toBe(1);
      await expect(picker.getByRole('option', {name: /Haiku/})).toBeDisabled();
    }
    const isA = (request: import('@playwright/test').Request) => request.method() === 'POST'
      && request.url().includes('/account/model/api/') && request.postDataJSON().bot === bot;
    const finished = outcome === 'rejected' ? page.waitForEvent('requestfailed', isA)
      : page.waitForResponse(response => isA(response.request())).then(response => response.finished());
    releaseA(); await finished;
    await page.evaluate(() => new Promise(requestAnimationFrame));
    await expect(picker.getByRole('alert')).toHaveCount(0);
    await expect(pill).toHaveText('Qwen');
    if (outcome === 'confirmed') await expect(picker.getByRole('option', {name: /Haiku/})).toBeDisabled();
    else {
      await expect(picker.getByRole('option', {name: /Haiku/})).toBeEnabled();
      await picker.getByRole('option', {name: /Haiku/}).click();
      await expect.poll(() => bPosts).toBe(1);
    }
    releaseB();
    await expect(pill).toHaveText('Haiku');
    if (outcome === 'confirmed') {
      revisit = true;
      await page.locator(`.bot-item[data-bot="${bot}"]`).click();
      await expect.poll(() => heldReads).toBe(1);
      await expect(pill).toHaveText('Haiku'); // A published even though its original view ended
    }
    expect([aPosts, bPosts]).toEqual([1, 1]);
  } finally {releaseA(); releaseB(); releaseRead();}
});

test('pill polling: a delayed read cannot overwrite a confirmed model selection', async ({page}) => {
  await pausePillClock(page);
  let current = 'endpoint:sonnet', hold = false, pending = 0, release!: () => void;
  const gate = new Promise<void>(resolve => release = resolve);
  await page.route('https://app.test/account/model/api/**', async route => {
    if (route.request().method() === 'POST') {
      current = route.request().postDataJSON().model || 'endpoint:sonnet';
      return route.fulfill({json: modelPicker(bot, current, current)});
    }
    const snapshot = modelPicker(bot, current, current);
    if (hold) {pending++; await gate;}
    return route.fulfill({json: snapshot});
  });
  try {
    await start(page);
    const pill = page.locator('.promptbar-model-btn');
    await expect(pill).toHaveText('Sonnet');
    hold = true; await page.clock.runFor(60000); await expect.poll(() => pending).toBeGreaterThan(0);
    await pill.click();
    await page.getByRole('listbox', {name: 'Choose a model'}).getByRole('option', {name: /Haiku/}).click();
    await expect(pill).toHaveText('Haiku');
    const old = page.waitForResponse(response => response.request().method() === 'GET' && response.url().includes('/account/model/api/'));
    release(); await (await old).finished(); await page.clock.runFor(100);
    await expect(pill).toHaveText('Haiku');
  } finally {release();}
});

test('pill polling: the status row and Edit bot share one model read per minute', async ({page}) => {
  await pausePillClock(page);
  await observeFixtureRequests(page, {observe: ['/account/model/api/', '/account/apps/api/']});
  let reads = 0;
  await page.route('https://app.test/account/model/api/**', route => {
    reads++; return route.fulfill({json: modelPicker(bot, 'endpoint:sonnet')});
  });
  await start(page);
  await expect(page.locator('.promptbar-model-btn')).toHaveText('Sonnet');
  await openAgentSettings(page, 'Edit agent');
  await expect(page.getByRole('button', {name: 'Model for this agent'})).toBeVisible();
  await settleFixtureRequests(page);
  const before = reads;
  // Finish every due callback and JSON read before checking the complete interval.
  await stepRequestClock(page, 60000, {step: 30000});
  expect(reads - before).toBe(1);
  await stepRequestClock(page, 60000, {step: 30000});
  expect(reads - before).toBe(2);
});

test('pill polling: compare minute timers, lifecycle listeners, and endpoint reads', async ({page}) => {
  await pausePillClock(page);
  await observeFixtureRequests(page, {observe: ['/account/model/api/', '/account/apps/api/']});
  await page.addInitScript(() => {
    const w = window as any; w.pillTimers = new Set(); w.pillCallbacks = 0; w.pillListeners = 0; w.pillHidden = false;
    Object.defineProperty(document, 'hidden', {get: () => w.pillHidden, configurable: true});
    const interval = window.setInterval.bind(window), timeout = window.setTimeout.bind(window);
    const clearInterval = window.clearInterval.bind(window), clearTimeout = window.clearTimeout.bind(window);
    window.setInterval = ((handler: any, ms: number, ...args: any[]) => {
      const id = interval(ms === 60000 ? () => {w.pillCallbacks++; handler(...args);} : handler, ms, ...args);
      if (ms === 60000) w.pillTimers.add(id); return id;
    }) as typeof window.setInterval;
    window.setTimeout = ((handler: any, ms: number, ...args: any[]) => {
      const id = timeout(ms === 60000 ? () => {w.pillTimers.delete(id); w.pillCallbacks++; handler(...args);} : handler, ms, ...args);
      if (ms === 60000) w.pillTimers.add(id); return id;
    }) as typeof window.setTimeout;
    window.clearTimeout = ((id: number) => {w.pillTimers.delete(id); clearTimeout(id);}) as typeof window.clearTimeout;
    window.clearInterval = ((id: number) => {w.pillTimers.delete(id); clearInterval(id);}) as typeof window.clearInterval;
    for (const target of [window, document]) {
      const add = target.addEventListener.bind(target), remove = target.removeEventListener.bind(target);
      const tracked = (name: string) => ['focus', 'visibilitychange', 'platform:drawer-opened'].includes(name);
      target.addEventListener = ((name: string, listener: any) => {if (tracked(name)) w.pillListeners++; add(name, listener);}) as any;
      target.removeEventListener = ((name: string, listener: any) => {if (tracked(name)) w.pillListeners--; remove(name, listener);}) as any;
    }
  });
  await page.route('https://app.test/account/apps/api/', route => route.fulfill({json: {active: [{id: 'fixture', name: 'Poll fixture app'}]}}));
  let modelReads = 0;
  await page.route('https://app.test/account/model/api/**', route => {
    modelReads++; return route.fulfill({json: modelPicker(bot, 'endpoint:sonnet')});
  });
  await start(page);
  await expect(page.locator('.promptbar-model-btn')).toHaveText('Sonnet');
  await expect(page.locator('#status-pills')).toContainText('Poll fixture app');
  await settleFixtureRequests(page);
  const mounted = await page.evaluate(() => ({timers: (window as any).pillTimers.size, listeners: (window as any).pillListeners}));
  await openAgentSettings(page, 'Edit agent');
  await expect(page.getByRole('button', {name: 'Model for this agent'})).toBeVisible();
  await expect(page.locator('#status-pills')).toContainText('Poll fixture app');
  const visible = await page.evaluate(() => ({timers: (window as any).pillTimers.size, listeners: (window as any).pillListeners}));
  expect(visible.timers).toBe(2); // One status-source poll and one shared model poll.
  expect(visible).toEqual(mounted); // Edit bot borrows the poll; it adds no timer or lifecycle listener.
  expect(visible.listeners).toBeGreaterThan(0);
  await settleFixtureRequests(page);
  const first = modelReads;
  await stepRequestClock(page, 60000, {step: 30000});
  expect(modelReads - first).toBe(1);
  const periodicReads = modelReads - first;
  await page.evaluate(() => {const w = window as any; w.pillHidden = true; w.pillCallbacks = 0; document.dispatchEvent(new Event('visibilitychange'));});
  const beforeHidden = modelReads; await stepRequestClock(page, 60000, {step: 30000});
  expect(modelReads).toBe(beforeHidden);
  const hidden = await page.evaluate(() => ({timers: (window as any).pillTimers.size, callbacks: (window as any).pillCallbacks}));
  expect(hidden).toEqual({timers: 0, callbacks: 0});
  console.log(JSON.stringify({pillComparison: {visible, periodicReads, hidden}}));
});

test('pill polling: an old bot response cannot replace its remounted picker', async ({page}) => {
  await pausePillClock(page);
  const otherBot = '30000000-0000-4000-8000-000000000002';
  const otherConversation = '20000000-0000-4000-8000-000000000002';
  let current = 'endpoint:sonnet', hold = false, pending = 0, release!: () => void;
  const gate = new Promise<void>(resolve => release = resolve);
  await page.route('https://app.test/account/model/api/**', async route => {
    const forBot = new URL(route.request().url()).searchParams.get('bot')!;
    const answer = modelPicker(forBot, forBot === bot ? current : 'endpoint:qwen');
    if (forBot === bot && hold) {pending++; await gate;}
    return route.fulfill({json: answer});
  });
  try {
    await start(page, {chat: (action, body) => {
      if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: otherBot, name: 'Writer'}]};
      if (action === 'ensure' && body.bot === otherBot) return {json: otherConversation};
      if (action === 'conversation_bot' && body.conversation === otherConversation) return {json: {bot: otherBot, name: 'Writer'}};
      if (action === 'history_page' && body.conversation === otherConversation) return {json: {turns: [], next_before: null}};
    }});
    const pill = page.locator('.promptbar-model-btn');
    await expect(pill).toHaveText('Sonnet');
    hold = true; await page.clock.runFor(60000); await expect.poll(() => pending).toBe(1);
    await page.locator(`.bot-item[data-bot="${otherBot}"]`).click();
    await expect(pill).toHaveText('Qwen');
    current = 'endpoint:haiku'; hold = false;
    await page.locator(`.bot-item[data-bot="${bot}"]`).click();
    await expect(pill).toHaveText('Haiku');
    const old = page.waitForResponse(response => response.url().includes('/account/model/api/') && response.url().includes(bot));
    release(); await (await old).finished(); await page.clock.runFor(100);
    await expect(pill).toHaveText('Haiku');
  } finally {release();}
});

test('pill polling: failed discovery retries on a coalesced wake and hidden views pause', async ({page}) => {
  await pausePillClock(page);
  let reads = 0;
  await page.route('https://app.test/account/model/api/**', route => {
    return ++reads === 1 ? route.fulfill({status: 503, json: {}}) : route.fulfill({json: modelPicker(bot, 'endpoint:sonnet')});
  });
  await start(page); await expect.poll(() => reads).toBe(1);
  const wake = () => page.evaluate(() => {
    for (let i = 0; i < 3; i++) {window.dispatchEvent(new Event('focus')); document.dispatchEvent(new Event('visibilitychange'));}
  });
  await wake(); await page.clock.runFor(60);
  await expect(page.locator('.promptbar-model-btn')).toHaveText('Sonnet');
  expect(reads).toBe(2);
  await page.evaluate(() => {Object.defineProperty(document, 'hidden', {value: true, configurable: true}); document.dispatchEvent(new Event('visibilitychange'));});
  await wake(); await page.clock.runFor(60000); expect(reads).toBe(2);
  await page.evaluate(() => Object.defineProperty(document, 'hidden', {value: false, configurable: true}));
  await wake(); await page.clock.runFor(60); await expect.poll(() => reads).toBe(3);
});

test('Activity polling: a range change cancels the history read after its token retry', async ({page}) => {
  await page.clock.install({time: new Date('2030-01-01T12:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T12:00:01Z'));
  const feed = (range: number) => ({schema: 1, at: 1893499200, window_seconds: range, step_seconds: range / 60,
    lost_after_seconds: 300, rules: {}, reach_days: 30, bots: [{owner: 'm1', bot: 'b1', name: `Range ${range}`, model: null,
      state: 'idle', since: null, last_signal: null, tool: null, next_run: null, runs: []}]});
  let attempts = 0, release!: () => void;
  const gate = new Promise<void>(resolve => release = resolve);
  const data = bootstrap(); Object.assign(data.shell, {activity: true, settings: false});
  try {
    await start(page, {data, chat: async (action, body) => {
      if (action !== 'activity_state') return undefined;
      if (body.range === 86400) {
        if (++attempts === 1) return {status: 403, json: {}};
        await gate;
      }
      return {json: feed(body.range)};
    }});
    await page.route('https://app.test/chat/api/activity_stream', route => route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify(feed(3600)) + '\n\n'}));
    await page.route('https://app.test/company/activity-view/people', route => route.fulfill({json: {schema: 1, at: 1893499200,
      presence: false, rules: {}, update_seconds: 300, people: [{subject: 'm1', name: 'Fixture person'}]}}));
    await page.locator('#activity-button').click();
    const view = page.locator('#activity');
    await expect(view.locator('.activity-bot')).toContainText('Range 3600');
    const range = view.getByRole('combobox', {name: 'Range'});
    await range.selectOption('86400'); await expect.poll(() => attempts).toBe(2);
    const canceled = page.waitForEvent('requestfailed', request => request.url().endsWith('/chat/api/activity_state') && request.postDataJSON()?.range === 86400);
    await range.selectOption('604800'); await canceled;
    await expect(view.locator('.activity-bot')).toContainText('Range 604800');
    expect(attempts).toBe(2);
  } finally {release();}
});

test('Activity review: token renewal does not consume the retry HTTP budget', async ({page}) => {
  await page.clock.install({time: new Date('2030-01-01T12:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T12:00:01Z'));
  let attempts = 0, renewing = false, waitingForAuth = false;
  let releaseFirst!: () => void, releaseAuth!: () => void, releaseRetry!: () => void;
  const first = new Promise<void>(resolve => releaseFirst = resolve), auth = new Promise<void>(resolve => releaseAuth = resolve), retry = new Promise<void>(resolve => releaseRetry = resolve);
  try {
    await start(page, {chat: async action => {
      if (action === 'authorize' && renewing) {waitingForAuth = true; await auth; return {json: {csrf: 'renewed-csrf'}};}
      if (action !== 'activity_state') return undefined;
      if (++attempts === 1) {await first; return {status: 403, json: {}};}
      await retry; return {json: {schema: 1}};
    }});
    await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
    await page.evaluate(() => {const w = window as any; w.activityOutcome = 'pending';
      void w.platformPageRead('activity_state', {range: 86400}).then(() => w.activityOutcome = 'complete', (error: Error) => w.activityOutcome = error.message);
    });
    await expect.poll(() => attempts).toBe(1);
    await page.clock.runFor(14000); renewing = true; releaseFirst(); await expect.poll(() => waitingForAuth).toBe(true);
    await page.clock.runFor(2000); releaseAuth(); await expect.poll(() => attempts).toBe(2);
    await page.clock.runFor(14000); expect(await page.evaluate(() => (window as any).activityOutcome)).toBe('pending');
    releaseRetry(); await expect.poll(() => page.evaluate(() => (window as any).activityOutcome)).toBe('complete');
    expect(attempts).toBe(2);
  } finally {releaseFirst(); releaseAuth(); releaseRetry();}
});

test('Activity review: metadata timeout retains its reason and requests a service probe', async ({page}) => {
  await page.clock.install({time: new Date('2030-01-01T12:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T12:00:01Z'));
  let metadata = 0;
  const data = bootstrap(); data.shell.desktop.configured = false;
  await start(page, {data, chat: async action => {
    if (action === 'stream_page') await new Promise(() => {});
    if (action === 'activity_state') {metadata++; await new Promise(() => {});}
    return undefined;
  }});
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  await page.evaluate(() => {const w = window as any; w.timeoutOutcome = 'pending';
    void w.platformPageRead('activity_state', {range: 86400}).catch((error: Error) => w.timeoutOutcome = error.name);
  });
  await expect.poll(() => metadata).toBe(1);
  const probe = page.waitForRequest(request => request.url().endsWith('/api/service-health'));
  await page.clock.runFor(15000); await probe;
  await expect.poll(() => page.evaluate(() => (window as any).timeoutOutcome)).toBe('TimeoutError');
});

for (const startup of [false, true]) test(`Activity re-review: ${startup ? 'initial' : 'renewed'} authorization timeout probes without canceling the shared flight`, async ({page}) => {
  await page.clock.install({time: new Date('2030-01-01T12:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T12:00:01Z'));
  let authorizations = 0, hold = startup;
  let release!: () => void;
  const gate = new Promise<void>(resolve => release = resolve);
  const data = bootstrap(); data.shell.desktop.configured = false;
  try {
    await start(page, {data, chat: async action => {
      if (action === 'stream_page') await new Promise(() => {});
      if (action === 'authorize') {authorizations++; if (hold) await gate; return {json: {csrf: 'renewed'}};}
      if (action === 'activity_state') return {status: 403, json: {}};
      return undefined;
    }});
    if (startup) await expect.poll(() => authorizations).toBe(1);
    else await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
    hold = true;
    await page.evaluate(() => {
      const w = window as any; w.authTimeout = 'pending'; w.canceledAuth = 'pending';
      const canceled = new AbortController();
      void w.platformPageRead('activity_state', {range: 86400}, canceled.signal).catch((error: Error) => w.canceledAuth = error.name);
      void w.platformPageRead('activity_state', {range: 86400}).catch((error: Error) => w.authTimeout = error.name);
      w.cancelAuthWait = () => canceled.abort();
    });
    await expect.poll(() => authorizations).toBe(startup ? 1 : 2);
    await page.evaluate(() => (window as any).cancelAuthWait());
    await expect.poll(() => page.evaluate(() => (window as any).canceledAuth)).toBe('AbortError');
    const probe = page.waitForRequest(request => request.url().endsWith('/api/service-health'));
    await page.clock.runFor(15000); await probe;
    await expect.poll(() => page.evaluate(() => (window as any).authTimeout)).toBe('TimeoutError');
    expect(authorizations).toBe(startup ? 1 : 2);
    const finished = page.waitForResponse(response => response.url().endsWith('/chat/authorize'));
    hold = false; release(); await finished;
    if (startup) await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  } finally {release();}
});

for (const administrator of [false, true]) test(`issue 426: model key recovery follows Models capability ${administrator}`, async ({page}) => {
  const data = bootstrap();
  if (administrator) data.shell.company_tabs.push('models');
  Object.assign(data.snapshots, {
    models: {selected: '', action: '/models/select', choices: []},
    model_setup: {action: '/models/add', task: 'choose', kinds: [], endpoints: [],
      bounds: {context: [4096, 262144], output: [128, 4096]},
      keys: {}, credentials: {}, can_register_keys: true, tests_offered: true,
      credential_actions: {register: '/keys/register', disable: '/keys/disable'}, model_keys: []},
  });
  const message = 'The AI provider refused the model key for this request. Ask your company administrator to check or replace the key under Admin, Models, Keys.';
  await start(page, {data, chat: action => action === 'history_page' ? {json: {next_before: null, turns: [{
    message: '00000000-0000-4000-8000-000000000001', cursor: 1,
    run: '10000000-0000-4000-8000-000000000001', text: 'Install the docx skill', chunks: [],
    state: 'retired', outcome: 'incomplete', actions: [], failure: {code: 'provider-authentication', message},
  }]}} : undefined});
  await expect(page.locator('.chat-turn-failure')).toHaveText(message);
  await expect(page.locator('.chat-turn-status')).toHaveText('Not answered · check the model settings before retrying.');
  await expect(page.getByRole('button', {name: 'Retry', exact: true})).toHaveCount(0);
  await expect(page.getByRole('button', {name: 'Retry after changes', exact: true})).toBeVisible();
  const recovery = page.getByRole('button', {name: 'Check model keys', exact: true});
  if (administrator) {
    await recovery.click();
    await expect(page.locator('#settings-models-tab')).toBeVisible();
    await expect(page.locator('#model-keys-section')).toBeInViewport();
  } else await expect(recovery).toHaveCount(0);
});


test('Agent settings opens as a centered two-pane modal with keyboard nav, hash route, scrim close, ARIA semantics, and focus restore', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await botModels(page);
  await start(page, {chat: action => action === 'schedules' ? {json: [
    {id: 'r1', name: 'Morning digest', prompt: 'Summarize inbox.', due: '2026-10-24T08:00:00Z', every_seconds: 86400, revision: 1},
  ]} : undefined});
  const modal = page.locator('#agent-settings');
  const settingsBtn = page.locator('#chat-agent-settings');
  await expect(page.locator('#panel #computer')).toBeVisible();
  await expect(page.locator('#panel #open-settings')).toHaveCount(0);
  await settingsBtn.click();
  await expect(modal).toBeVisible();
  await expect(modal).toHaveAttribute('role', 'dialog');
  await expect(modal).toHaveAttribute('aria-modal', 'true');
  await expect(modal).toHaveAttribute('aria-labelledby', 'agent-modal-title');
  const box = (await modal.boundingBox())!, sidebar = (await modal.locator('.agent-sidebar').boundingBox())!, main = (await modal.locator('.agent-main').boundingBox())!;
  expect(box.x).toBeGreaterThan(0);
  expect(box.x + box.width).toBeLessThan(1280);
  expect(sidebar.x + sidebar.width).toBeLessThanOrEqual(main.x + 1);
  await expect.poll(() => page.evaluate(() => location.hash)).toContain('drawer=agent-settings');

  const tablist = modal.getByRole('tablist', {name: 'Agent settings'});
  await expect(tablist.getByRole('tab', {name: 'Edit agent'})).toHaveAttribute('tabindex', '0');
  await expect(tablist.getByRole('tab', {name: 'Routines'})).toHaveAttribute('tabindex', '-1');
  await tablist.getByRole('tab', {name: 'Edit agent'}).focus();
  await page.keyboard.press('ArrowDown');
  await expect(tablist.getByRole('tab', {name: 'Routines'})).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('#chat-schedules')).toHaveAttribute('role', 'tabpanel');
  await page.keyboard.press('ArrowDown');
  await expect(tablist.getByRole('tab', {name: /^Skills(?:,|$)/})).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('#chat-bot-skills')).toHaveAttribute('role', 'tabpanel');
  await page.keyboard.press('ArrowUp');
  await page.locator('#add-routine').click();
  await expect(modal).toBeHidden();
  await expect(page.locator('#chat-text')).toBeFocused();
  await expect(page.locator('#chat-command-status')).toContainText('Routines are made by asking the agent');

  // Stray Escape when modal is closed must not steal focus from the composer.
  await page.keyboard.press('Escape');
  await expect(page.locator('#chat-text')).toBeFocused();

  await settingsBtn.click();
  await modal.locator('.agent-sidebar-foot').getByRole('button', {name: 'Manage computer'}).click();
  await expect(modal).toBeHidden();
  await expect(page.locator('#panel')).toBeVisible();
  await expect(page.locator('#manage-computer')).toHaveAttribute('open', '');

  await settingsBtn.click();
  await page.locator('#scrim').click({position: {x: 10, y: 10}});
  await expect(modal).toBeHidden();
  await expect(settingsBtn).toBeFocused();

  await start(page, {hash: `#conversation=${conversation}&drawer=agent-settings&section=skills`});
  await expect(modal).toBeVisible();
  await expect(tablist.getByRole('tab', {name: /^Skills(?:,|$)/})).toHaveAttribute('aria-selected', 'true');
  await page.keyboard.press('Escape');
  await expect(modal).toBeHidden();
  await page.locator('#agent-pill').click();
  await expect(tablist.getByRole('tab', {name: 'Edit agent'})).toHaveAttribute('aria-selected', 'true');
});

test('Agent settings modal adapts to a full-screen phone sheet with 44px targets across all 8 themes', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  const data = bootstrap();
  data.member.appearance.theme = SCHEMES[0][0];
  await start(page, {data, hash: `#conversation=${conversation}&drawer=agent-settings&section=edit`});
  const modal = page.locator('#agent-settings');
  const tabs = modal.getByRole('tablist', {name: 'Agent settings'});
  await expect(tabs.getByRole('tab')).toHaveText(['Edit agent', 'Routines', 'Skills']);
  expect((await modal.locator('.agent-modal-close').boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect((await modal.locator('.agent-row').first().boundingBox())!.height).toBeGreaterThanOrEqual(44);
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    await tabs.getByRole('tab', {name: 'Edit agent'}).click();
    const box = (await modal.boundingBox())!;
    expect(box.x, theme).toBe(0);
    expect(box.y, theme).toBe(0);
    expect(box.width, theme).toBe(390);
    expect(box.height, theme).toBe(844);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), theme).toBe(true);
    expect(await modal.locator('.agent-main').evaluate(el => el.scrollWidth <= el.clientWidth + 1), theme).toBe(true);
  }
});

test('Agent settings modal Escape layering and focus trap keep inner widgets contained', async ({page}) => {
  await page.setViewportSize({width: 900, height: 800});
  await botModels(page);
  await start(page, {chat: action => {
    if (action === 'schedules') return {json: [
      {id: 'r1', name: 'Morning digest', prompt: 'Summarize inbox.', due: '2026-10-24T08:00:00Z', every_seconds: 86400, revision: 1},
    ]};
    if (action === 'schedule_preview') return {json: {routine: {id: 'r1', name: 'Morning digest', prompt: 'Summarize inbox.', due: '2026-10-24T08:00:00Z', every_seconds: 86400, revision: 1}}};
    if (action === 'skills' || action === 'company_skills') return {json: [
      {name: 'pdf-tools', description: 'Read PDFs.', identifier: 'skills/pdf', source: 'platform', trust_level: 'trusted'},
    ]};
    if (action === 'bots') return {json: [{id: bot, name: 'Research', instructions: 'Cite sources.', icon: ''}]};
    return undefined;
  }});
  await routeSkills(page, {skills: [{name: 'notes', text: skillText('notes'), size: 64}]});
  const modal = await openAgentSettings(page, 'Edit agent');

  // ModelSelect Escape & Tab keep focus inside modal.
  const modelBtn = modal.getByRole('button', {name: 'Model for this agent'});
  await modelBtn.click();
  await expect(page.locator('.model-select-menu')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('.model-select-menu')).toBeHidden();
  await expect(modal).toBeVisible();
  await modelBtn.click();
  await page.keyboard.press('Tab');
  await expect(page.locator('.model-select-menu')).toHaveCount(0);
  expect(await page.evaluate(() => Boolean(document.getElementById('agent-settings')?.contains(document.activeElement)))).toBe(true);

  // IconMenu, RoutineEditor, Search skills, and inline SkillForm Escape keep modal open.
  await modal.locator('.bot-icon-button').click();
  await page.keyboard.press('Escape');
  await expect(modal.locator('.bot-icon-popover')).toBeHidden();
  await expect(modal).toBeVisible();
  await modal.getByRole('tab', {name: 'Routines'}).click();
  await modal.locator('.routine-edit-trigger').click();
  await page.keyboard.press('Escape');
  await expect(modal.locator('.routine-edit')).toBeHidden();
  await modal.getByRole('tab', {name: /^Skills(?:,|$)/}).click();
  const search = modal.getByRole('searchbox', {name: 'Search skills'});
  await search.fill('pdf');
  await page.keyboard.press('Escape');
  await expect(search).toHaveValue('');
  await modal.getByRole('button', {name: 'New skill'}).click();
  await page.keyboard.press('Escape');
  await expect(modal.locator('.personal-skill-form')).toBeHidden();
  await expect(modal).toBeVisible();

  // Focus wraps from document.body and Shift+Tab inside modal.
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur?.());
  await page.keyboard.press('Tab');
  expect(await page.evaluate(() => Boolean(document.getElementById('agent-settings')?.contains(document.activeElement)))).toBe(true);
});

test('Agent settings modal: Computer panel stays reachable without chat, files, or in Simple mode', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const noChat = bootstrap();
  noChat.shell.chat = false;
  await start(page, {data: noChat, hash: '#drawer=agent-settings&section=edit'});
  await expect(page.locator('#scrim')).toBeHidden();
  await expect(page.locator('#agent-settings')).toHaveCount(0);
  await page.locator('#collapse-panel').click();
  await page.locator('#computer-open').click();
  await expect(page.locator('#panel #computer')).toBeVisible();

  const noDesk = bootstrap();
  noDesk.shell.desktop.configured = false;
  await start(page, {data: noDesk, hash: '#conversation=' + conversation});
  await page.locator('#collapse-panel').click();
  await expect(page.locator('#panel')).toBeHidden();
  await page.locator('#computer-open').click();
  await expect(page.locator('#panel #computer')).toBeVisible();

  await start(page, {hash: `#conversation=${conversation}&pane=desktop`});
  await page.locator('.pane-desktop-controls').getByRole('button', {name: 'Manage computer'}).click();
  await expect(page.locator('#manage-computer')).toHaveAttribute('open', '');

  const simple = simpleBootstrap();
  simple.shell.desktop.locked_down = true;
  await start(page, {data: simple, hash: '#conversation=' + conversation});
  await expect(page.locator('#panel')).toBeHidden();
  await page.locator('#computer-open').click();
  await expect(page.locator('#panel #computer')).toBeVisible();
});

test('Agent settings modal: editing another agent disables Routines/Skills, resets editId on events/hashchange, and closes on delete', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const secondBot = '00000000-0000-4000-8000-0000000000b2';
  let bots = [
    {id: bot, name: 'Alpha', instructions: 'Primary bot.', default: true},
    {id: secondBot, name: 'Beta', instructions: 'Secondary bot.'},
  ];
  await start(page, {chat: (action, body) => {
    if (action === 'bots') return {json: bots};
    if (action === 'bot_delete') { bots = bots.filter(item => item.id !== body.bot); return {json: {deleted: true}}; }
    return undefined;
  }});
  const modal = page.locator('#agent-settings');
  const openBeta = async () => {
    await page.getByRole('button', {name: 'Actions for Beta'}).click();
    await page.getByRole('menuitem', {name: 'Edit agent'}).click();
    await expect(modal.locator('#agent-modal-title')).toHaveText('Beta');
  };
  await openBeta();
  await expect(modal.getByRole('tab', {name: 'Routines'})).toBeDisabled();
  await expect(modal.getByRole('tab', {name: /^Skills(?:,|$)/})).toBeDisabled();

  // Escape and reopen via #agent-pill must show Alpha's form with Routines enabled (no stale editId).
  await page.keyboard.press('Escape');
  await expect(modal).toBeHidden();
  await page.locator('#agent-pill').click();
  await expect(modal.locator('#agent-modal-title')).toHaveText('Alpha');
  await expect(modal.locator('#chat-bot-edit')).toContainText('Alpha');
  await expect(modal.getByRole('tab', {name: 'Routines'})).toBeEnabled();
  await page.keyboard.press('Escape');
  await expect(modal).toBeHidden();

  await openBeta();
  // platform:bot-skills and hashchange reset both modal title and Bots.editId to Alpha.
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:bot-skills')));
  await expect(modal.locator('#agent-modal-title')).toHaveText('Alpha');
  await modal.locator('#edit-bot-tab').click();
  await expect(modal.locator('#chat-bot-edit h3')).toHaveText('Alpha');
  await page.keyboard.press('Escape');

  await openBeta();
  await page.evaluate(conv => { location.hash = `#conversation=${conv}&drawer=agent-settings&section=routines`; }, conversation);
  await expect(modal.locator('#agent-modal-title')).toHaveText('Alpha');
  await expect(page.locator('#chat-schedules')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(modal).toBeHidden();

  // Deleting Beta while editing closes the modal and restores focus off document.body.
  await page.locator('#agent-pill').focus();
  await page.evaluate(id => window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: id}})), secondBot);
  await expect(modal.locator('#agent-modal-title')).toHaveText('Beta');
  await modal.locator('.bot-danger-zone summary').click();
  await modal.locator('.bot-danger-zone button').click();
  await page.getByRole('dialog', {name: 'Delete Beta?'}).getByRole('button', {name: 'Delete agent'}).click();
  await expect(modal).toBeHidden();
  await expect.poll(() => page.evaluate(() => document.activeElement !== document.body && document.activeElement !== null)).toBe(true);
});

test('Agent settings modal: skill updates badge, room/assistant guards, hashchange guard, /learn beside pane, and hidden job root keeps polling', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 860});
  await page.clock.install();
  // The page announces its own count after it reads the skills, so wait for it before dispatching our synthetic count.
  await page.addInitScript(() => {
    (window as any).skillCounts = 0;
    window.addEventListener('platform:skill-updates', () => { (window as any).skillCounts++; });
  });
  const counts = () => page.evaluate(() => (window as any).skillCounts as number);
  let jobsCalls = 0, goalCalls = 0, beforeSkills = Infinity;
  const log: [string, any][] = [];
  const learn = learnChat(log);
  await start(page, {hash: '#conversation=' + conversation, chat: async (action, body) => {
    if (action === 'jobs') { jobsCalls += 1; return {json: []}; }
    if (action === 'goal') { goalCalls += 1; return {json: null}; }
    if (action === 'schedules') return {json: []};
    if (action === 'bot_skills') { if (beforeSkills === Infinity) beforeSkills = await counts(); return {json: []}; }
    return learn(action, body);
  }});
  await routeSkills(page);
  await expect(page.locator('#agent-pill')).toHaveAttribute('aria-label', 'Assistant: agent settings');
  await expect.poll(async () => await counts() > beforeSkills).toBe(true);
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:skill-updates', {detail: {count: 2}})));
  await expect(page.locator('#agent-pill')).toHaveAttribute('aria-label', /2 skills have an update/);
  await expect(page.locator('#agent-pill .setup-badge')).toHaveText('2');

  // Empty #chat-job-root stays hidden without stopping idle jobs/goal polls.
  await openAgentSettings(page, 'Routines');
  await expect(page.locator('#chat-job-root')).toHaveCSS('display', 'none');
  const beforeJobs = jobsCalls, beforeGoal = goalCalls;
  await page.clock.fastForward(16000);
  await expect.poll(() => jobsCalls).toBeGreaterThan(beforeJobs);
  await expect.poll(() => goalCalls).toBeGreaterThan(beforeGoal);

  // room-open closes modal and ignores hashchange; assistant-open blocks platform:bot-edit.
  await page.evaluate(() => document.body.classList.add('room-open'));
  await expect(page.locator('#agent-settings')).toBeHidden();
  await page.evaluate(conv => { location.hash = `#conversation=${conv}&drawer=agent-settings&section=skills`; }, conversation);
  await expect(page.locator('#agent-settings')).toBeHidden();
  await page.evaluate(conv => { location.hash = `#conversation=${conv}`; }, conversation);
  await page.evaluate(() => { document.body.classList.remove('room-open'); document.body.classList.add('assistant-open'); window.dispatchEvent(new Event('platform:bot-edit')); });
  await expect(page.locator('#agent-settings')).toBeHidden();
  await page.evaluate(() => document.body.classList.remove('assistant-open'));

  // /learn save with skillBeside keeps Agent settings closed.
  const card = page.getByRole('region', {name: 'Skill draft weekly-report'});
  await card.getByRole('button', {name: 'Edit'}).click();
  await page.locator('#panes').getByRole('form', {name: 'New skill'}).getByRole('button', {name: 'Save'}).click();
  await expect(page.locator('#agent-settings')).toBeHidden();
  await expect(page.locator('#panes').getByRole('article', {name: 'Pane: weekly-report'}).getByRole('status')).toContainText('Saved and added to Assistant.');
});


test('New room modal keeps chat visible underneath and restores focus on Escape and backdrop close', async ({page}) => {
  const {data} = roomsFixture();
  data.snapshots.rooms.visibilities = [
    {value: 'company', label: 'Anyone in the company may join'},
    {value: 'invitation', label: 'Invitation only'},
  ];
  await start(page, {data});
  await showRooms(page);
  const trigger = page.locator('.rail-rooms-head button[aria-label="New room"]');
  await trigger.click();
  const modal = page.locator('#room-create-modal');
  await expect(modal).toBeVisible();
  await expect(modal).toHaveAttribute('role', 'dialog');
  await expect(modal).toHaveAttribute('aria-modal', 'true');
  await expect(page.locator('#room-name')).toBeFocused();
  // Chat remains visible underneath; body.room-open is not added.
  expect(await page.evaluate(() => document.body.classList.contains('room-open'))).toBe(false);
  await expect(page.locator('#bots')).toBeVisible();
  await expect(page.locator('#chat-composer')).toBeVisible();
  await expect(page.locator('#new-room')).toHaveAttribute('aria-pressed', 'true');
  // Escape closes and restores focus to the visible New room button.
  await page.keyboard.press('Escape');
  await expect(modal).toHaveCount(0);
  await expect(page.locator('#new-room')).toHaveAttribute('aria-pressed', 'false');
  await expect(trigger).toBeFocused();
  // Backdrop click closes and restores focus to #new-room.
  await trigger.click();
  await expect(modal).toBeVisible();
  const backdrop = page.locator('.room-create-backdrop');
  const box = await backdrop.boundingBox();
  expect(box).toBeTruthy();
  await page.mouse.click(box!.x + 12, box!.y + 12);
  await expect(modal).toHaveCount(0);
  await expect(trigger).toBeFocused();
});

test('New room modal submits visibility and instructions and opens the created room', async ({page}) => {
  const {data} = roomsFixture();
  data.snapshots.rooms.visibilities = [
    {value: 'company', label: 'Anyone in the company may join'},
    {value: 'invitation', label: 'Invitation only'},
  ];
  const submitted: Record<string, string>[] = [];
  const createdId = '50000000-0000-4000-8000-000000000999';
  await start(page, {data});
  await page.route('**/r/create', async route => {
    const params = new URLSearchParams(route.request().postData() || '');
    submitted.push({
      name: params.get('name') || '',
      visibility: params.get('visibility') || '',
      instructions: params.get('instructions') || '',
    });
    const nextSnapshot = structuredClone(data.snapshots.rooms);
    nextSnapshot.rooms.push({
      id: createdId, name: params.get('name') || '', visibility: params.get('visibility') || 'company',
      created_by: 'Alice Admin', joined: true,
      members: [{handle: 'alice', name: 'Alice Admin', removable: false}],
      bots: [], instructions: params.get('instructions') || '', instructions_version: 0,
      can_edit_instructions: true, is_creator: true, members_edit_instructions: false,
    });
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({notice: 'Room created.', snapshot: nextSnapshot})});
  });
  await showRooms(page);
  await page.locator('.rail-rooms-head button[aria-label="New room"]').click();
  const modal = page.locator('#room-create-modal');
  await expect(modal).toBeVisible();
  await expect(page.locator('.room-create-submit')).toBeDisabled();
  await page.locator('#room-name').fill('Launch planning');
  await modal.getByLabel(/Invitation only/).check();
  await page.locator('#room-instructions').fill('Keep updates concise.');
  await expect(page.locator('.room-create-submit')).toBeEnabled();
  await page.locator('.room-create-submit').click();
  await expect(modal).toHaveCount(0);
  expect(submitted).toEqual([{name: 'Launch planning', visibility: 'invitation', instructions: 'Keep updates concise.'}]);
  await expect(page.locator('#chat-bot-line')).toHaveText('Launch planning');
  await expect(page.locator(`[data-room="${createdId}"]`)).toHaveAttribute('aria-pressed', 'true');
});

test('New room modal shows server errors inline and preserves user input', async ({page}) => {
  const {data} = roomsFixture();
  data.snapshots.rooms.visibilities = [
    {value: 'company', label: 'Anyone in the company may join'},
    {value: 'invitation', label: 'Invitation only'},
  ];
  await start(page, {data});
  await page.route('**/r/create', async route => {
    await route.fulfill({status: 400, contentType: 'application/json', body: JSON.stringify({error: 'A room with that name already exists.'})});
  });
  await showRooms(page);
  await page.locator('.rail-rooms-head button[aria-label="New room"]').click();
  const modal = page.locator('#room-create-modal');
  await page.locator('#room-name').fill('TEST');
  await modal.getByLabel(/Invitation only/).check();
  await page.locator('#room-instructions').fill('Existing instructions');
  await page.locator('.room-create-submit').click();
  await expect(modal.getByRole('alert')).toHaveText('A room with that name already exists.');
  await expect(page.locator('#room-name')).toHaveValue('TEST');
  await expect(modal.getByLabel(/Invitation only/)).toBeChecked();
  await expect(page.locator('#room-instructions')).toHaveValue('Existing instructions');
});

test('New room modal renders as a full-screen phone sheet with 44px targets and 16px inputs', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  const {data} = roomsFixture();
  data.snapshots.rooms.visibilities = [
    {value: 'company', label: 'Anyone in the company may join'},
    {value: 'invitation', label: 'Invitation only'},
  ];
  await start(page, {data});
  await page.locator('#open-navigation').click();
  await showRooms(page);
  await page.locator('#new-room').click();
  const modal = page.locator('#room-create-modal');
  await expect(modal).toBeVisible();
  expect(await page.evaluate(() => (document.getElementById('mobile-navigation') as HTMLDialogElement | null)?.open ?? false)).toBe(false);
  expect(await page.evaluate(() => Boolean(document.getElementById('room-create-modal')?.contains(document.elementFromPoint(195, 422))))).toBe(true);
  const metrics = await page.evaluate(() => {
    const el = document.getElementById('room-create-modal')!;
    const rect = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    const close = el.querySelector('.room-create-close')!.getBoundingClientRect();
    const submit = el.querySelector('.room-create-submit')!.getBoundingClientRect();
    const nameFs = parseFloat(getComputedStyle(document.getElementById('room-name')!).fontSize);
    const instFs = parseFloat(getComputedStyle(document.getElementById('room-instructions')!).fontSize);
    return {
      width: Math.round(rect.width),
      height: Math.round(rect.height),
      radius: cs.borderRadius,
      closeW: Math.round(close.width),
      closeH: Math.round(close.height),
      submitH: Math.round(submit.height),
      nameFs,
      instFs,
    };
  });
  expect(metrics.width).toBe(390);
  expect(metrics.height).toBe(844);
  expect(metrics.radius).toBe('0px');
  expect(metrics.closeW).toBeGreaterThanOrEqual(44);
  expect(metrics.closeH).toBeGreaterThanOrEqual(44);
  expect(metrics.submitH).toBeGreaterThanOrEqual(44);
  expect(metrics.nameFs).toBeGreaterThanOrEqual(16);
  expect(metrics.instFs).toBeGreaterThanOrEqual(16);
});

test('top-right chat button replaces reset-bot-context and toggles Agent settings', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await start(page, {hash: '#conversation=' + conversation});
  await expect(page.locator('#reset-bot-context')).toHaveCount(0);
  const button = page.locator('#chat-agent-settings');
  await expect(button).toBeVisible();
  await expect(button).toHaveAttribute('aria-label', 'Agent settings');
  await expect(button).toHaveAttribute('aria-expanded', 'false');
  await expect(button).toHaveAttribute('aria-controls', 'agent-settings');
  await button.click();
  const modal = page.locator('#agent-settings');
  await expect(modal).toBeVisible();
  await expect(button).toHaveAttribute('aria-expanded', 'true');
  // Escape closes and restores focus to #chat-agent-settings.
  await page.keyboard.press('Escape');
  await expect(modal).toBeHidden();
  await expect(button).toHaveAttribute('aria-expanded', 'false');
  await expect(button).toBeFocused();
  // Clicking again toggles open and closed.
  await button.click();
  await expect(modal).toBeVisible();
  await button.evaluate(el => (el as HTMLButtonElement).click());
  await expect(modal).toBeHidden();
});

test('bot sidebar menu opens Routines and Skills directly and Agent settings starts a new conversation', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const other = '22222222-2222-4222-8222-222222222222';
  const resets: string[] = [];
  let openedBot = bot;
  await start(page, {chat: (action, body) => {
    if (action === 'bots') return {json: [
      {id: bot, name: 'General Assistant', default: true},
      {id: other, name: 'Research', instructions: 'Check sources'},
    ]};
    if (action === 'ensure' && body?.bot) openedBot = body.bot;
    if (action === 'conversation_bot') return {json: {bot: openedBot, bot_version: openedBot, name: openedBot === bot ? 'General Assistant' : 'Research'}};
    if (action === 'create') { resets.push(String((body as {bot?: string})?.bot || '')); return {json: conversation}; }
    return undefined;
  }});
  await expect(page.locator(`#bot-list [data-bot="${bot}"]`)).toHaveAttribute('aria-pressed', 'true');
  // Clicking Routines on a non-current agent selects it and opens the Routines tab directly.
  await page.getByRole('button', {name: 'Actions for Research', exact: true}).click();
  await expect(page.getByRole('menu', {name: 'Actions for Research'}).getByRole('menuitem')).toHaveText([
    'Edit agent', 'Routines', 'Skills', 'Move up', 'Delete agent…',
  ]);
  await page.getByRole('menuitem', {name: 'Routines', exact: true}).click();
  await expect(page.locator('#agent-settings')).toBeVisible();
  await expect(page.locator('#agent-tab-routines')).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator(`#bot-list [data-bot="${other}"]`)).toHaveAttribute('aria-pressed', 'true');
  await page.keyboard.press('Escape');
  await expect(page.locator('#agent-settings')).toBeHidden();
  // Clicking Skills on the current agent opens the Skills tab directly.
  await page.getByRole('button', {name: 'Actions for Research', exact: true}).click();
  await page.getByRole('menuitem', {name: 'Skills', exact: true}).click();
  await expect(page.locator('#agent-settings')).toBeVisible();
  await expect(page.locator('#agent-tab-skills')).toHaveAttribute('aria-selected', 'true');
  // Switching to Edit agent exposes Conversation -> New conversation and resets after confirming.
  await page.locator('#edit-bot-tab').click();
  const conv = page.locator('#chat-bot-edit .bot-conversation-section');
  await expect(conv).toBeVisible();
  await conv.getByRole('button', {name: 'New conversation', exact: true}).click();
  await conv.getByRole('button', {name: 'Start new conversation', exact: true}).click();
  await expect.poll(() => resets.length).toBe(1);
});

test('Room settings modal opens from Room settings, hides right sidebar, restores focus, and adapts to phone', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const {data, thread} = roomsFixture();
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([]))}\n\n`}));
  await openRoom(page);
  await expect(page.locator('#panel')).toBeHidden();
  const trigger = page.locator('#show-panel');
  await expect(trigger).toHaveAccessibleName('Room settings');
  // Desktop room view collapses the phantom right-panel column so #show-panel sits near the right edge and #room-composer is centered.
  const viewport = page.viewportSize()!;
  const mainBox = (await page.locator('main#overview').boundingBox())!;
  const showBox = (await trigger.boundingBox())!;
  expect(viewport.width - (showBox.x + showBox.width)).toBeLessThanOrEqual(40);
  const composerBox = (await page.locator('#room-composer').boundingBox())!;
  expect(Math.abs((composerBox.x + composerBox.width / 2) - (mainBox.x + mainBox.width / 2))).toBeLessThanOrEqual(4);
  await trigger.click();
  const modal = page.locator('#room-settings-modal');
  await expect(modal).toBeVisible();
  await expect(modal).toHaveAttribute('role', 'dialog');
  await expect(modal).toHaveAttribute('aria-modal', 'true');
  // Escape closes and restores focus.
  await page.keyboard.press('Escape');
  await expect(modal).toHaveCount(0);
  await expect(trigger).toBeFocused();
  // Backdrop click closes and restores focus.
  await trigger.click();
  await expect(modal).toBeVisible();
  const backdrop = page.locator('.room-settings-backdrop');
  const box = (await backdrop.boundingBox())!;
  await page.mouse.click(box.x + 12, box.y + 12);
  await expect(modal).toHaveCount(0);
  await expect(trigger).toBeFocused();
  // Clicking room name in header also opens modal.
  await page.locator('#chat-bot-line').click();
  await expect(modal).toBeVisible();
  // Phone 390x844 renders as full-screen sheet with 44px close button.
  await page.setViewportSize({width: 390, height: 844});
  const phone = await page.evaluate(() => {
    const el = document.getElementById('room-settings-modal')!;
    const rect = el.getBoundingClientRect();
    const close = el.querySelector('.room-settings-close')!.getBoundingClientRect();
    return {w: Math.round(rect.width), h: Math.round(rect.height), r: getComputedStyle(el).borderRadius, cw: Math.round(close.width), ch: Math.round(close.height)};
  });
  expect(phone).toEqual({w: 390, h: 844, r: '0px', cw: 44, ch: 44});
});

test('RoomAvatar builds composite tiles from agents and people up to 4', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const {data} = roomsFixture();
  const base = data.snapshots.rooms.rooms[0];
  data.snapshots.rooms.rooms = [
    {...base, id: '50000000-0000-4000-8000-000000000010', name: 'Empty Room', members: [], bots: []},
    {...base, id: '50000000-0000-4000-8000-000000000011', name: 'Solo Room', members: [{handle: 'alice', name: 'Alice Admin'}], bots: []},
    {...base, id: '50000000-0000-4000-8000-000000000012', name: 'Pair Room', members: [{handle: 'alice', name: 'Alice Admin'}],
      bots: [{id: 'rb1', owner_name: 'Alice Admin', invited_by: 'Alice Admin', state: 'accepted', bot, mine: true, profile: [], profile_version: 1}]},
    {...base, id: '50000000-0000-4000-8000-000000000013', name: 'Trio Room', members: [{handle: 'alice', name: 'Alice Admin'}, {handle: 'bob', name: 'Bob Builder'}],
      bots: [{id: 'rb1', owner_name: 'Alice Admin', invited_by: 'Alice Admin', state: 'accepted', bot, mine: true, profile: [], profile_version: 1}]},
    {...base, id: '50000000-0000-4000-8000-000000000014', name: 'Quad Room',
      members: [{handle: 'alice', name: 'Alice Admin'}, {handle: 'bob', name: 'Bob Builder'}, {handle: 'carol', name: 'Carol Chen'}],
      bots: [
        {id: 'rb1', owner_name: 'Alice Admin', invited_by: 'Alice Admin', state: 'accepted', bot, mine: true, profile: [], profile_version: 1},
        {id: 'rb2', owner_name: 'Bob Builder', invited_by: 'Bob Builder', state: 'accepted', bot: '80000000-0000-4000-8000-000000000001', mine: false, profile: [], profile_version: 1},
      ]},
  ];
  await start(page, {data});
  await showRooms(page);
  await expect(page.locator('#room-list .bot-item', {hasText: 'Empty Room'}).locator('.room-avatar')).toHaveText('ER');
  await expect(page.locator('#room-list .bot-item', {hasText: 'Solo Room'}).locator('.room-avatar-tile')).toHaveCount(1);
  await expect(page.locator('#room-list .bot-item', {hasText: 'Pair Room'}).locator('.room-avatar-tile')).toHaveCount(2);
  await expect(page.locator('#room-list .bot-item', {hasText: 'Trio Room'}).locator('.room-avatar-tile')).toHaveCount(3);
  await expect(page.locator('#room-list .bot-item', {hasText: 'Quad Room'}).locator('.room-avatar-tile')).toHaveCount(4);
  // Header avatar shows composite tiles when room is open (no '#' pseudo-element).
  await page.locator('#room-list [data-room="50000000-0000-4000-8000-000000000013"]').click();
  await expect(page.locator('#chat-bot-avatar .room-avatar-tile')).toHaveCount(3);
  expect(await page.evaluate(() => getComputedStyle(document.getElementById('chat-bot-avatar')!, '::after').content)).toBe('none');
});

test('Alerts and Connections enforce strict XOR in chat and hide the docked right panel', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const data = bootstrap();
  (data.shell as any).alerts = true;
  await page.route('https://app.test/api/alerts/**', route => route.fulfill({json: {events: [], before: null, unread: 0}}));
  await start(page, {data});

  const alertsBtn = page.locator('#alerts-button');
  const connectorsBtn = page.locator('#plugins-button');
  const alerts = page.locator('#alerts');
  const connectors = page.locator('#connectors');
  const panel = page.locator('#panel');

  await expect(panel).toBeVisible();
  await expect(alerts).toBeHidden();
  await expect(connectors).toBeHidden();

  // Open Alerts -> Alerts visible, Connections hidden, docked #panel hidden.
  await alertsBtn.click();
  await expect(alerts).toBeVisible();
  await expect(connectors).toBeHidden();
  await expect(panel).toBeHidden();
  await expect(alertsBtn).toHaveAttribute('aria-current', 'page');
  await expect(connectorsBtn).not.toHaveAttribute('aria-current');
  await expect.poll(() => new URLSearchParams(new URL(page.url()).hash.slice(1)).get('drawer')).toBe('alerts');

  // Click Connections -> strict XOR closes Alerts, opens Connections, keeps #panel hidden.
  await connectorsBtn.click();
  await expect(connectors).toBeVisible();
  await expect(alerts).toBeHidden();
  await expect(panel).toBeHidden();
  await expect(connectorsBtn).toHaveAttribute('aria-current', 'page');
  await expect(alertsBtn).not.toHaveAttribute('aria-current');
  await expect.poll(() => new URLSearchParams(new URL(page.url()).hash.slice(1)).get('drawer')).toBe('connectors');

  // Click Alerts -> strict XOR closes Connections, opens Alerts.
  await alertsBtn.click();
  await expect(alerts).toBeVisible();
  await expect(connectors).toBeHidden();
  await expect(panel).toBeHidden();
  await expect(alertsBtn).toHaveAttribute('aria-current', 'page');
  await expect(connectorsBtn).not.toHaveAttribute('aria-current');
  await expect.poll(() => new URLSearchParams(new URL(page.url()).hash.slice(1)).get('drawer')).toBe('alerts');

  // Toggle Alerts off -> closes overlay, clears hash, restores docked #panel on desktop.
  await alertsBtn.click();
  await expect(alerts).toBeHidden();
  await expect(connectors).toBeHidden();
  await expect(panel).toBeVisible();
  await expect(alertsBtn).not.toHaveAttribute('aria-current');
  await expect.poll(() => new URLSearchParams(new URL(page.url()).hash.slice(1)).get('drawer')).toBeNull();
});

test('Alerts and Connections enforce strict XOR over Admin without closing Admin', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 720});
  const data = bootstrap();
  (data.shell as any).alerts = true;
  data.shell.company_tabs = ['overview', 'models'];
  await page.route('https://app.test/api/alerts/**', route => route.fulfill({json: {events: [], before: null, unread: 0}}));
  await start(page, {data});

  const admin = page.locator('#settings');
  await page.locator('#settings-button').click();
  await expect(admin).toBeVisible();

  await page.locator('#alerts-button').click();
  await expect(page.locator('#alerts')).toBeVisible();
  await expect(page.locator('#connectors')).toBeHidden();
  await expect(page.locator('#alerts-button')).toHaveAttribute('aria-current', 'page');
  await expect(page.locator('#plugins-button')).not.toHaveAttribute('aria-current');
  await expect(page.locator('#settings-button')).toHaveAttribute('aria-current', 'page');
  await expect(admin).toBeVisible();

  await page.locator('#plugins-button').click();
  await expect(page.locator('#connectors')).toBeVisible();
  await expect(page.locator('#alerts')).toBeHidden();
  await expect(page.locator('#plugins-button')).toHaveAttribute('aria-current', 'page');
  await expect(page.locator('#alerts-button')).not.toHaveAttribute('aria-current');
  await expect(page.locator('#settings-button')).toHaveAttribute('aria-current', 'page');
  await expect(admin).toBeVisible();
  expect(new URLSearchParams(new URL(page.url()).hash.slice(1)).get('drawer')).toBe('settings');

  // First Escape closes Connections, leaving Admin open; second Escape closes Admin.
  await page.keyboard.press('Escape');
  await expect(page.locator('#connectors')).toBeHidden();
  await expect(page.locator('#plugins-button')).not.toHaveAttribute('aria-current');
  await expect(admin).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(admin).toBeHidden();
});

test('Computer panel and Alerts/Connections enforce strict XOR', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const data = bootstrap();
  (data.shell as any).alerts = true;
  (data.shell.desktop as any).configured = true;
  (data.shell.desktop as any).provisioned = true;
  await page.route('https://app.test/api/alerts/**', route => route.fulfill({json: {events: [], before: null, unread: 0}}));
  await start(page, {data});

  const panel = page.locator('#panel');
  const alerts = page.locator('#alerts');
  const connectors = page.locator('#connectors');

  await page.locator('#plugins-button').click();
  await expect(connectors).toBeVisible();
  await expect(panel).toBeHidden();

  // Dispatching platform:manage-computer (same path as /computer and restart hints) while Connections is open
  // must enforce strict XOR: Connections closes and the docked Computer panel opens immediately.
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:manage-computer')));
  await expect(connectors).toBeHidden();
  await expect(alerts).toBeHidden();
  await expect(panel.locator('#computer')).toBeVisible();
  await expect(panel.locator('#manage-computer')).toHaveAttribute('open', '');
  await expect(page.locator('#plugins-button')).not.toHaveAttribute('aria-current');

  await page.locator('#alerts-button').click();
  await expect(alerts).toBeVisible();
  await expect(connectors).toBeHidden();
  await expect(panel).toBeHidden();

  await page.keyboard.press('Escape');
  await expect(alerts).toBeHidden();
  await expect(panel).toBeVisible();
});
