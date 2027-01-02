import {test, expect, type Page} from '@playwright/test';
import {resolve} from 'node:path';
import {ACCENTS, assignAccents, homeAccent} from '../src/bot-accents';
import {offered} from './harness/security-shell';
import {root, bundle, asset, conversation, bot, shown, bootstrap, type ChatAnswer, start, openAccount, sizedPeopleFixture, modelPicker, botModels, accountData, startAccount, observeFixtureRequests, settleFixtureRequests, stepRequestClock, SCHEME_SURFACES, SCHEME_BACKGROUND, SCHEMES, cssRgb, signed, openRoom, roomsFixture, vmEntry, vmFiles, lists, starts, reads, reloadShell, showBots, openAgentSettings, openAppearance, openRailSearch, simpleBootstrap, quietLiveStream, pickModelSelect, pausePillClock, stateTurns, installAppTestAbort} from './harness/app-shell';
import {parseRgb, luminance, contrastRatio, deltaE, elementContrast as contrast, channelsOf as channels} from './harness/a11y-colors';
import {DRAFT, typeAndSend, failedTurn} from './harness/skills-shell';

installAppTestAbort();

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

test('a signed-out bootstrap goes to sign-in, a failed one offers a retry, and a crash in one region leaves the others', async ({page}) => {
  await start(page, {status: 401, data: {error: 'signed-out', login_url: '/accounts/login/'}});
  await expect(page).toHaveURL(/\/accounts\/login\/$/);
  const other = await page.context().newPage();
  await start(other, {status: 500, data: {}});
  await expect(other.getByRole('alert')).toContainText('could not be loaded');
  await expect(other.getByRole('button', {name: 'Try again'})).toBeVisible();

  // A value of a shape that no component can draw stops the region that draws it. The console never holds the value.
  const secret = 'merger with Contoso';
  const lines: string[] = [];
  other.on('console', message => lines.push(message.text()));
  other.on('pageerror', error => lines.push(error.message));
  const broken = {[secret]: secret};
  const stopped = (name: string) => other.getByRole('alert').filter({hasText: `${name} stopped working.`});
  const turn = {message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: '10000000-0000-4000-8000-000000000001', text: 'Question 1',
    chunks: ['Answer 1'], state: 'completed', outcome: 'completed', actions: []};
  // The conversation and a pane stop; the message box, the agent list and the text in the box stay.
  await start(other, {hash: `#conversation=${conversation}&pane=steps`, chat: action => action === 'history_page'
    ? {json: {turns: [{...turn, steering: [{sequence: 1, text: broken}], failure: {code: broken, message: 'x'}, outcome: 'failed'}], next_before: null}} : undefined});
  await expect(stopped('This conversation')).toBeVisible();
  await expect(other.locator('#chat-history')).not.toHaveAttribute('data-loading', 'true');
  await expect(other.locator('#chat-starters')).toBeHidden();
  await expect(stopped('This pane')).toBeVisible();
  await expect(other.locator('#bot-list .bot-item')).toHaveCount(1);
  await other.locator('#chat-text').fill('Not sent yet');
  await expect(other.getByRole('button', {name: 'Send', exact: true})).toBeEnabled();
  await expect(stopped('This conversation').getByRole('button', {name: 'Reload page'})).toBeVisible();
  await stopped('This conversation').getByRole('button', {name: 'Try again'}).click();
  await expect(stopped('This conversation')).toBeVisible();
  // A transient render error recovers with Try again, and an unsafe identifier-shaped error.name is sanitized to Error.
  const unsafeErrorName = 'sk_live_abc123';
  const transient = await page.context().newPage();
  const transientLines: string[] = [];
  transient.on('console', message => transientLines.push(message.text()));
  await transient.addInitScript(({errorMessage, errorName}) => {
    (window as any).__failTransient = true;
    const orig = String.prototype.trimEnd;
    String.prototype.trimEnd = function () {
      if ((window as any).__failTransient && String(this) === 'Transient question 1') {
        const err = new Error(errorMessage);
        err.name = errorName;
        throw err;
      }
      return orig.call(this);
    };
  }, {errorMessage: secret, errorName: unsafeErrorName});
  await start(transient, {hash: '#conversation=' + conversation, chat: action => action === 'history_page'
    ? {json: {turns: [{...turn, text: 'Transient question 1', started_at: 1_700_000_000}], next_before: null}} : undefined});
  await expect(transient.getByRole('alert').filter({hasText: 'This conversation stopped working.'})).toBeVisible();
  await expect(transient.getByRole('alert').filter({hasText: 'This conversation stopped working.'})).not.toContainText('The rest of the page still works.');
  await transient.evaluate(() => { (window as any).__failTransient = false; });
  await transient.getByRole('alert').filter({hasText: 'This conversation stopped working.'}).getByRole('button', {name: 'Try again'}).click();
  await expect(transient.getByText('Transient question 1', {exact: true})).toBeVisible();
  expect(transientLines.some(line => line.includes('region stopped: This conversation Error'))).toBe(true);
  expect(transientLines.join('\n')).not.toContain(secret);
  expect(transientLines.join('\n')).not.toContain(unsafeErrorName);
  await transient.close();
  // A Composer crash keeps the standalone NewChatButton accessible outside the boundary.
  const standaloneComposer = await page.context().newPage();
  await standaloneComposer.route('https://composer.test/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname === '/static/tenancy/chat-assets/' + bundle) {
      return route.fulfill({contentType: 'application/javascript; charset=utf-8', body: asset('chat-assets/' + bundle)});
    }
    return route.fulfill({contentType: 'text/html; charset=utf-8', body: `<!doctype html><html><head><script src="/static/tenancy/chat-assets/${bundle}" defer></script></head><body><div id="chat-form"></div></body></html>`});
  });
  await standaloneComposer.goto('https://composer.test/');
  await standaloneComposer.waitForFunction(() => Boolean((window as any).PlatformChatView?.mountComposer));
  await standaloneComposer.evaluate(() => {
    const orig = DOMTokenList.prototype.contains;
    DOMTokenList.prototype.contains = function (token: string) {
      if (token === 'room-open') throw new Error('composer render crash');
      return orig.call(this, token);
    };
    const w = window as any;
    const composer = w.PlatformChatView.mountComposer(document.getElementById('chat-form'), {
      submit: async () => false,
      create: async () => {},
      error: () => {},
    });
    composer.setAvailability({disabled: false, canCreate: true});
  });
  await expect(standaloneComposer.getByRole('alert').filter({hasText: 'The message box stopped working.'})).toBeVisible();
  await expect(standaloneComposer.getByRole('button', {name: 'New conversation (reset context)'})).toBeEnabled();
  await standaloneComposer.close();
  // Multiple floating crashes stack below the top bar without overlapping, can be dismissed, and reset on resetKey change.
  const stackedData = bootstrap() as any;
  stackedData.member.timezone = broken;
  stackedData.member.announcements_url = 'https://app.test/api/announcements/';
  stackedData.announcements = {context: 'ctx', feed_url: 'https://app.test/api/announcements/feed/', dismiss_url: 'https://app.test/api/announcements/dismiss/'};
  await other.route('https://app.test/api/announcements/feed/', route => route.fulfill({json: {
    server_now: new Date().toISOString(),
    poll_after_seconds: 60,
    announcements: [{id: 'a1', revision: 1, scope: 'company', importance: 'Information', title: broken, message: 'Body', issuer: 'Ops', popup_due: false,
      starts_at: new Date(Date.now() - 1000).toISOString(), ends_at: new Date(Date.now() + 60_000).toISOString()}],
  }}));
  await start(other, {data: stackedData, hash: '#conversation=' + conversation});
  const stack = other.locator('#region-stopped-stack');
  await expect(stack.getByRole('alert').filter({hasText: 'The settings stopped working.'})).toBeVisible();
  await expect(stack.getByRole('alert').filter({hasText: 'The notices stopped working.'})).toBeVisible();
  const topBarBox = await other.locator('.console-top').boundingBox();
  const stackBox = await stack.boundingBox();
  // On desktop .console-top is the vertical left strip; on phone it is the horizontal top bar.
  const overlapsTopBar = stackBox!.x < topBarBox!.x + topBarBox!.width
    && stackBox!.x + stackBox!.width > topBarBox!.x
    && stackBox!.y < topBarBox!.y + topBarBox!.height
    && stackBox!.y + stackBox!.height > topBarBox!.y;
  expect(overlapsTopBar).toBe(false);
  const alerts = await stack.getByRole('alert').all();
  const boxes = await Promise.all(alerts.map(a => a.boundingBox()));
  const sorted = boxes.filter(Boolean).sort((a, b) => a!.y - b!.y);
  expect(sorted[0]!.y + sorted[0]!.height).toBeLessThanOrEqual(sorted[1]!.y + 1);
  await stack.getByRole('button', {name: 'Dismiss The notices notice'}).click();
  await expect(stack.getByRole('alert').filter({hasText: 'The notices stopped working.'})).toHaveCount(0);
  await expect(stack.getByRole('alert').filter({hasText: 'The settings stopped working.'})).toBeVisible();
  // Dismissing The settings hides it until resetKey (drawer/tab/accountPage) changes.
  await stack.getByRole('button', {name: 'Dismiss The settings notice'}).click();
  await expect(stack.getByRole('alert').filter({hasText: 'The settings stopped working.'})).toHaveCount(0);
  await other.evaluate(() => { location.hash = '#drawer=account'; });
  await expect(stack.getByRole('alert').filter({hasText: 'The settings stopped working.'})).toBeVisible();
  await other.unroute('https://app.test/api/announcements/feed/');
  // The agent list stops; the conversation and the message box stay, and a resetKey change recovers it.
  const secondBot = bot.replace(/1$/, '2');
  const secondChat = conversation.replace(/1$/, '2');
  await other.addInitScript(() => {
    (window as any).__failBotList = true;
    const orig = String.prototype.charAt;
    String.prototype.charAt = function (pos) {
      if ((window as any).__failBotList && String(this) === 'Broken Agent') {
        throw new RangeError('bot list crash');
      }
      return orig.call(this, pos);
    };
  });
  await start(other, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true, icon: ''}, {id: secondBot, name: 'Broken Agent', default: false, icon: ''}]};
    if (action === 'conversations') return {json: [{bot, conversation, turns: 1, updated: null, title: ''}, {bot: secondBot, conversation: secondChat, turns: 0, updated: null, title: ''}]};
    if (action === 'history_page') return {json: {turns: [turn], next_before: null}};
    if (action === 'conversation_bot') return {json: body.conversation === secondChat
      ? {bot: secondBot, name: 'Broken Agent'}
      : {bot, name: 'Assistant'}};
    return undefined;
  }});
  await expect(stopped('The agent list')).toBeVisible();
  await expect(other.getByText('Question 1', {exact: true})).toBeVisible();
  await expect(other.locator('#chat-text')).toBeVisible();
  await other.evaluate(() => { (window as any).__failBotList = false; });
  await other.evaluate(hash => { location.hash = hash; }, '#conversation=' + secondChat);
  await expect(stopped('The agent list')).toHaveCount(0);
  await expect(other.locator('#bot-list .bot-item')).toHaveCount(2);
  // The page itself stops.
  const data = bootstrap() as any;
  data.account.email = broken;
  data.member.display_name = '';
  await start(other, {data});
  await expect(stopped('This page')).toContainText('Reload it to continue.');
  await expect(stopped('This page').getByRole('button', {name: 'Reload page'})).toBeVisible();
  await expect(stopped('This page').getByRole('button', {name: 'Try again'})).toHaveCount(0);
  expect(lines.filter(line => line.includes('region stopped')).length).toBeGreaterThanOrEqual(4);
  expect(lines.join('\n')).not.toContain(secret);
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
  // When both limits are off, no idle warning dialog or maximum-length notice is rendered.
  const unlimited = await page.context().newPage();
  await unlimited.route('https://app.test/api/session/limits', route =>
    route.fulfill({json: {idle_limit: null, idle_remaining: null, maximum_remaining: null}}));
  const unlimitedLimits = unlimited.waitForResponse('https://app.test/api/session/limits');
  await start(unlimited);
  await unlimitedLimits;
  await expect(unlimited.getByRole('alertdialog', {name: 'Are you still there?'})).toHaveCount(0);
  await expect(unlimited.locator('.session-maximum-notice')).toHaveCount(0);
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

const scopeA = 'a'.repeat(24), scopeB = 'b'.repeat(24);

const saved = '20000000-0000-4000-8000-0000000000aa', foreign = '20000000-0000-4000-8000-0000000000bb';

const rememberedBotId = '30000000-0000-4000-8000-000000000002';

const rememberedBotChat = '20000000-0000-4000-8000-0000000000d1';

async function reenterLastBotApp(page: Page, refresh = false) {
  if (refresh) await page.reload(); else await page.goto('https://app.test/');
}

function lastBotFixture(options: {scope?: () => string | undefined; beta?: () => string;
    bots?: () => any[]; conversations?: (body: any) => ChatAnswer; turns?: (body: any) => any[]} = {}) {
  return (action: string, body: any): ChatAnswer => {
    if (action === 'authorize') return {json: {csrf: 'chat-csrf', scope: options.scope ? options.scope() : scopeA}};
    if (action === 'bots') return {json: options.bots ? options.bots() : [
      {id: bot, name: 'Assistant', default: true}, {id: rememberedBotId, name: 'Beta'}]};
    if (action === 'conversations') return options.conversations?.(body) || {json: body.bot === rememberedBotId
      ? [{conversation: options.beta?.() || rememberedBotChat, bot: rememberedBotId, turns: 0, updated: null, title: ''}]
      : [{conversation, bot, turns: 1, updated: 1000, title: 'Newer activity'}]};
    if (action === 'conversation_bot') return {json: {bot: body.conversation === conversation ? bot : rememberedBotId,
      name: body.conversation === conversation ? 'Assistant' : 'Beta'}};
    if (action === 'history_page') return {json: {turns: options.turns ? options.turns(body) : [], next_before: null}};
  };
}

test('last bot and the unsent text of each conversation survive refresh, and a sign-in return opens the current server context', async ({page}) => {
  let beta = rememberedBotChat;
  let assistantTurns: any[] = [];
  const calls = await start(page, {chat: lastBotFixture({beta: () => beta, turns: body => body.conversation === conversation ? assistantTurns : []})});
  const text = page.locator('#chat-text');
  const draftKey = `ap.${scopeA}.draft.${conversation}`;
  const readDraft = () => page.evaluate(key => {
    const raw = sessionStorage.getItem(key);
    return raw ? JSON.parse(raw) : null;
  }, draftKey);
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await text.fill('Unsent to Assistant');
  await page.getByRole('button', {name: 'Beta', exact: true}).click();
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta');
  await expect(text).toHaveValue('');
  await text.fill('Unsent to Beta');
  await expect.poll(() => page.evaluate(scope => localStorage.getItem(`ap.${scope}.bot`), scopeA)).toBe(rememberedBotId);
  await reenterLastBotApp(page, true);
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta');
  await expect(text).toHaveValue('Unsent to Beta');
  // Emptied text stays empty, and the other conversation keeps its own.
  await text.fill('');
  await reenterLastBotApp(page, true);
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta');
  await expect(text).toHaveValue('');
  await page.getByRole('button', {name: 'Assistant', exact: true}).click();
  await expect(text).toHaveValue('Unsent to Assistant');
  // A message that is accepted after the member has left the conversation is not unsent any more.
  let accept = () => {};
  await page.route('https://app.test/chat/api/submit', async route => {
    await new Promise<void>(resolve => { accept = resolve; });
    await route.fulfill({json: {}}).catch(() => {});
  });
  const submitting = page.waitForRequest(/\/chat\/api\/submit$/), accepted = page.waitForResponse(/\/chat\/api\/submit$/);
  await page.getByRole('button', {name: 'Send', exact: true}).click();
  await submitting;
  await page.getByRole('button', {name: 'Beta', exact: true}).click();
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta');
  accept(); await accepted;
  await page.getByRole('button', {name: 'Assistant', exact: true}).click();
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await expect(text).toHaveValue('');
  await expect.poll(() => page.evaluate(scope => localStorage.getItem(`ap.${scope}.bot`), scopeA)).toBe(bot);
  // Reload while a send is in flight, Case A: history already contains the turn with the saved request UUID.
  let releaseInFlight = () => {};
  const submittedRequests: string[] = [];
  await page.unroute('https://app.test/chat/api/submit');
  await page.route('https://app.test/chat/api/submit', async route => {
    submittedRequests.push(route.request().postDataJSON().request);
    await new Promise<void>(resolve => { releaseInFlight = resolve; });
    await route.fulfill({json: {}}).catch(() => {});
  });
  await text.fill('In flight saved');
  await page.getByRole('button', {name: 'Send', exact: true}).click();
  await expect.poll(() => submittedRequests.length).toBe(1);
  const reqA = submittedRequests[0];
  await expect.poll(readDraft).toEqual({text: 'In flight saved', spoken: false, request: reqA});
  assistantTurns = [{message: '10000000-0000-4000-8000-000000000001', run: '10000000-0000-4000-8000-000000000001',
    request: reqA, cursor: 1, text: 'In flight saved', chunks: ['Saved answer'], actions: [],
    state: 'completed', outcome: 'completed'}];
  await reenterLastBotApp(page, true);
  releaseInFlight();
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await expect(page.locator('#chat-history').getByText('In flight saved', {exact: true})).toBeVisible();
  await expect(text).toHaveValue('');
  await expect.poll(readDraft).toBeNull();
  // Reload while a send is in flight, Case B: history does not contain the turn yet, so retry reuses the same request UUID.
  await text.fill('In flight unsaved');
  await page.getByRole('button', {name: 'Send', exact: true}).click();
  await expect.poll(() => submittedRequests.length).toBe(2);
  const reqB = submittedRequests[1];
  await expect.poll(readDraft).toEqual({text: 'In flight unsaved', spoken: false, request: reqB});
  await reenterLastBotApp(page, true);
  releaseInFlight();
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await expect(text).toHaveValue('In flight unsaved');
  await expect.poll(readDraft).toEqual({text: 'In flight unsaved', spoken: false, request: reqB});
  await page.unroute('https://app.test/chat/api/submit');
  await page.route('https://app.test/chat/api/submit', async route => {
    submittedRequests.push(route.request().postDataJSON().request);
    await route.fulfill({json: {}});
  });
  await page.getByRole('button', {name: 'Send', exact: true}).click();
  await expect.poll(() => submittedRequests.length).toBe(3);
  expect(submittedRequests[2]).toBe(reqB);
  await expect(text).toHaveValue('');
  await expect.poll(readDraft).toBeNull();
  await page.getByRole('button', {name: 'Beta', exact: true}).click();
  // The header names the bot before its conversation has opened, which is when the browser remembers it.
  await expect.poll(() => page.evaluate(scope => localStorage.getItem(`ap.${scope}.bot`), scopeA)).toBe(rememberedBotId);
  beta = '20000000-0000-4000-8000-0000000000d2';
  await page.evaluate(() => sessionStorage.clear());
  await reenterLastBotApp(page);
  await expect.poll(() => page.evaluate(() => location.hash)).toBe('#conversation=' + beta);
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta');
  expect(calls).not.toContain('create');
  expect(calls).not.toContain('ensure');
});

test('last bot preferences remain separate for each membership scope, and unsent text ends with its scope and with the sign-in', async ({page}) => {
  let scope = scopeA, ended = false;
  const fixture = lastBotFixture({scope: () => scope});
  // Unsent text is kept for the tab only, never in the storage that the browser keeps.
  const stored = () => page.evaluate(() => [JSON.stringify({...sessionStorage}), JSON.stringify({...localStorage})].map(value => value.includes('Unsent')));
  await page.addInitScript(([s, id]) => localStorage.setItem(`ap.${s}.bot`, id), [scopeB, rememberedBotId]);
  await start(page, {chat: (action, body) => ended ? {status: 401, json: {error: 'Sign in.'}} : fixture(action, body)});
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await page.locator('#chat-text').fill('Unsent in A');
  await expect.poll(stored).toEqual([true, false]);
  scope = scopeB;
  await reenterLastBotApp(page);
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta');
  await expect.poll(stored).toEqual([false, false]);
  scope = scopeA;
  await reenterLastBotApp(page);
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await expect(page.locator('#chat-text')).toHaveValue('');
  await page.locator('#chat-text').fill('Unsent in A again');
  await expect.poll(stored).toEqual([true, false]);
  ended = true;
  await page.getByRole('button', {name: 'Beta', exact: true}).click();
  await expect.poll(stored).toEqual([false, false]);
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
  await page.locator('#chat-text').fill('Unsent');
  expect(await page.evaluate(() => JSON.stringify({...sessionStorage}))).not.toContain('Unsent');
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

const otherBot = '30000000-0000-4000-8000-000000000002';

const otherConversation = '20000000-0000-4000-8000-000000000002';
// Assets load automatically from the harness HTML on reload.
const reloadChat = (page: Page) => page.reload();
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

test('a failed move off a dead conversation says what to do', async ({page}) => {
  const {data} = roomsFixture();
  const state = {gone: false, failOther: false};
  await start(page, {data, chat: goneBotChat(state)});
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  state.gone = true; state.failOther = true;
  await reloadChat(page);
  await expect(page.locator('#chat-error')).toHaveText('Your latest conversation could not be opened. Choose an agent from the sidebar, or reload this page to try again.');
});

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
    .toEqual(['Connections', 'Saved', 'Routines']);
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
  await expect(page.locator('[data-rail-group="work"] .rail-link')).toHaveCount(3);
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
  data.shell = {...data.shell, admin_assistant: true, assistant_bots: true} as typeof data.shell;
  await page.setViewportSize({width: 1440, height: 900});
  const baseChat = accentChat();
  const adminBotId = '30000000-0000-4000-8000-0000000000a1';
  const adminChatId = '20000000-0000-4000-8000-0000000000a1';
  await start(page, {data, hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'bots') {
      const res = baseChat(action) as {json: object[]};
      return {json: [...res.json, {id: adminBotId, name: 'Admin assistant', kind: 'admin_assistant'}]};
    }
    if (action === 'ensure' && body.bot === adminBotId) return {json: adminChatId};
    if (action === 'conversation_bot' && body.conversation === adminChatId) return {json: {bot: adminBotId, bot_version: adminBotId, name: 'Admin assistant'}};
    if (action === 'history_page' && body.conversation === adminChatId) return {json: {turns: [], next_before: null}};
    return baseChat(action);
  }});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: []}}));
  await page.route('https://app.test/company/assistant/bot-state/**', route => route.fulfill({json: {proposals: [], drafts: []}}));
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

// ADR 0178 step 9: the phone forms at 390 × 800, with no page scroll sideways and targets of 44 px or more.
const PHONE = {width: 390, height: 800};
async function noSidewaysScroll(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(PHONE.width);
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

for (const settings of [true, false]) test(`Simple mode shows the permitted administrative assistant in the agent list (settings=${settings})`, async ({page}) => {
  const data = simpleBootstrap();
  Object.assign(data.shell, {settings, admin_assistant: true, assistant_bots: true});
  const adminBotId = '30000000-0000-4000-8000-0000000000a1';
  const adminChatId = '20000000-0000-4000-8000-0000000000a1';
  await start(page, {data, chat: (action, body) => {
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: adminBotId, name: 'Admin assistant', kind: 'admin_assistant'}]};
    if (action === 'ensure' && body.bot === adminBotId) return {json: adminChatId};
    if (action === 'conversation_bot' && body.conversation === adminChatId) return {json: {bot: adminBotId, bot_version: adminBotId, name: 'Admin assistant'}};
    if (action === 'history_page' && body.conversation === adminChatId) return {json: {turns: [], next_before: null}};
  }});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: []}}));
  await page.route('https://app.test/company/assistant/bot-state/**', route => route.fulfill({json: {proposals: [], drafts: []}}));
  await expect(page.locator('#admin-assistant-entry')).toBeVisible();
  await expect(page.locator('#bot-list')).toBeVisible();
  await expect(page.locator('#rail-menu').getByRole('button', {name: 'Admin assistant', exact: true})).toHaveCount(0);
  if (settings) {
    await page.locator('#settings-button').click();
    await page.locator('#simple-admin-assistant').click();
  } else await page.locator('#admin-assistant-entry').click();
  await expect(page.locator('#admin-assistant-entry')).toHaveClass(/active/);
  await expect(page.locator('#admin-assistant-info')).toBeVisible();
  await page.locator('#bot-list .bot-item').click();
  await expect(page.locator('#admin-assistant-entry')).not.toHaveClass(/active/);
  await expect(page.locator('#admin-assistant-info')).toBeHidden();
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

const olderTurn = '00000000-0000-4000-8000-000000000009';

function searchResult(overrides: Record<string, unknown> = {}) {
  return {conversation, message: olderTurn, turn: 1, part: 'bot', snippet: '…the Lisbon venue holds forty people…', match: [5, 6],
    title: 'Offsite plan', renamed: true, at: 1_800_000_000, bot, bot_name: 'Assistant', ...overrides};
}

const recentTurn = (n: number) => `00000000-0000-4000-8000-0000000001${n}`;
function searchChat(searches: any[], pages: Record<string, {results: unknown[]; cursor: string | null}> = {}, recent = 1) {
  return (action: string, body: any): ChatAnswer => {
    if (action === 'conversation_search') {
      searches.push(body);
      const key = body.query.toLowerCase() + (body.cursor ? '@' + body.cursor : '');
      return {json: pages[key] || {results: body.query.toLowerCase() === 'lisbon' ? [searchResult()] : [], cursor: null}};
    }
    // Two pages of history: the match is on the older page, so the page loads it to show the turn.
    if (action === 'history_page') return {json: body.before === null
      ? {turns: [{message: '00000000-0000-4000-8000-000000000002', cursor: 2, run: '10000000-0000-4000-8000-000000000002',
        text: 'Question 2', chunks: ['Answer 2'], state: 'completed', outcome: 'completed', actions: []},
        ...Array.from({length: recent - 1}, (_, i) => i + 10).map(n => ({message: recentTurn(n), cursor: n, run: `10000000-0000-4000-8000-0000000001${n}`,
          text: `Question ${n}`, chunks: [`Answer ${n}`], state: 'completed', outcome: 'completed', actions: []}))], next_before: 2}
      : {turns: [{message: olderTurn, cursor: 1, run: '10000000-0000-4000-8000-000000000009',
        text: 'Plan the offsite', chunks: ['The Lisbon venue holds forty people.'], state: 'completed', outcome: 'completed', actions: []}],
        next_before: null}};
  };
}

const railSearch = (page: Page) => page.getByRole('searchbox', {name: 'Search agents and rooms'});

test('conversation search: Enter in the list search shows only the server results and opens the match', async ({page}) => {
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message));
  const searches: any[] = [];
  const beta = '30000000-0000-4000-8000-000000000002';
  const betaChat = '20000000-0000-4000-8000-000000000002';
  const betaTurn = '00000000-0000-4000-8000-000000000201';
  const bots = [{id: bot, name: 'Assistant', default: true}, {id: beta, name: 'Beta', default: false}];
  const baseChat = searchChat(searches, {
    budget: {results: [searchResult({message: recentTurn(50), turn: 50, snippet: 'Budget for March', match: [0, 6]})], cursor: null},
    roadmap: {results: [searchResult({conversation: betaChat, message: betaTurn, turn: 1, bot: beta, bot_name: 'Beta', title: 'Beta notes',
      snippet: 'Roadmap review on Friday', match: [0, 7]})], cursor: null},
  }, 81);
  await start(page, {hash: '#conversation=' + conversation, chat: async (action, body) => {
    if (action === 'bots') return {json: bots};
    if (action === 'conversations') return {json: bots.filter(b => !body.bot || body.bot === b.id).map(b => ({
      bot: b.id, conversation: b.id === bot ? conversation : betaChat, turns: 0, updated: null, title: ''}))};
    if (action === 'active') return {json: [{bot, conversation}, {bot: beta, conversation: betaChat}]};
    if (action === 'conversation_bot') return {json: {bot: body.conversation === betaChat ? beta : bot,
      name: body.conversation === betaChat ? 'Beta' : 'Assistant'}};
    if (action === 'history_page' && body.conversation === betaChat) {
      await new Promise(resolve => setTimeout(resolve, 250));
      return {json: {turns: [{message: betaTurn, cursor: 1, run: '10000000-0000-4000-8000-000000000201',
        text: 'Share the roadmap', chunks: ['Roadmap review on Friday.'], state: 'completed', outcome: 'completed', actions: []}],
        next_before: null}};
    }
    return baseChat(action, body);
  }});
  await expect(page.getByText('Question 89', {exact: true})).toBeVisible();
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
  // The result opens the conversation at the matching turn, loading the older page it is on. The list draws only the
  // turns near the reader, so it must bring that turn into view.
  await item.getByRole('button').click();
  const turn = page.locator(`article.chat-turn[data-message="${olderTurn}"]`);
  await expect(turn).toBeFocused();
  await expect(turn).toHaveClass(/search-hit/);
  await expect(turn).toBeInViewport();
  await expect(page.locator('#rail-search-modal')).toBeHidden();
  // A match among the turns that are loaded already, but not drawn.
  await openRailSearch(page);
  await box.fill('budget');
  await box.press('Enter');
  const loaded = page.locator(`article.chat-turn[data-message="${recentTurn(50)}"]`);
  await expect(loaded).toHaveCount(0);
  await page.getByRole('region', {name: 'Conversations with “budget”'}).getByRole('listitem').getByRole('button').click();
  await expect(loaded).toBeFocused();
  await expect(loaded).toBeInViewport();
  // Reopen and verify Clear empties the box and the results.
  await openRailSearch(page);
  await box.fill('Lisbon');
  await box.press('Enter');
  await results.getByRole('button', {name: 'Clear conversation search'}).click();
  await expect(results).toHaveCount(0);
  await expect(box).toHaveValue('');
  await expect(box).toBeFocused();
  // A match in another conversation whose history loads asynchronously.
  await box.fill('roadmap');
  await box.press('Enter');
  await page.getByRole('region', {name: 'Conversations with “roadmap”'}).getByRole('listitem').getByRole('button').click();
  const other = page.locator(`article.chat-turn[data-message="${betaTurn}"]`);
  await expect(other).toBeFocused();
  await expect(other).toHaveClass(/search-hit/);
  await expect(other).toBeInViewport();
  await expect(page.locator('#rail-search-modal')).toBeHidden();
  expect(errors).toEqual([]);
});

test('conversation search: an empty result says so, and more results load from the cursor', async ({page}) => {
  const searches: any[] = [];
  const next = conversation + ':5';
  await start(page, {hash: '#conversation=' + conversation, chat: searchChat(searches, {
    // Places count characters, so an emoji before a word counts once. A place out of order or outside the text marks nothing.
    'march budget': {results: [searchResult({part: 'you', snippet: '🎉 Budget for März', match: [2, 6],
      matches: [[2, 6], [4, 3], null, [13, 4], [17, 1]], message: '00000000-0000-4000-8000-000000000002', turn: 2})], cursor: next},
    // An answer from before the matches of each word has only the first one.
    ['march budget@' + next]: {results: [searchResult({part: 'title', message: null, turn: null, snippet: 'Budget notes', match: [0, 6], title: 'Budget notes'})], cursor: null},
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
  await box.fill('march budget');
  await box.press('Enter');
  const results = page.getByRole('region', {name: 'Conversations with “march budget”'});
  await expect(results.getByRole('listitem')).toHaveCount(1);
  await expect(results.locator('.conversation-search-snippet')).toHaveText('🎉 Budget for März');
  await expect(results.locator('mark')).toHaveText(['Budget', 'März']);
  await expect(results.getByRole('status')).toHaveText('1 match. More can be loaded.');
  await results.getByRole('button', {name: 'Show more results'}).click();
  await expect(results.getByRole('listitem')).toHaveCount(2);
  await expect(results.locator('mark')).toHaveText(['Budget', 'März', 'Budget']);
  await expect(results.getByRole('status')).toHaveText('2 matches so far.');
  await expect(results.getByRole('button', {name: 'Show more results'})).toHaveCount(0);
  expect(searches.slice(-2)).toEqual([{query: 'march budget'}, {query: 'march budget', cursor: next}]);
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

test('conversation search works on a phone with 44 px targets, and a result closes the sheet', async ({page, browser}) => {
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
  // Touch phones (including iOS WebKit's deferred resize adjustments) must keep the hit centered after settling.
  const touch = await browser.newContext({viewport: {width: 375, height: 667}, isMobile: true, hasTouch: true});
  try {
    const tp = await touch.newPage();
    const target = recentTurn(50);
    await start(tp, {hash: '#conversation=' + conversation, chat: searchChat([], {
      budget: {results: [searchResult({message: target, turn: 50, snippet: 'Budget for March', match: [0, 6]})], cursor: null},
    }, 81)});
    await expect(tp.getByText('Question 89', {exact: true})).toBeVisible();
    await expect(tp.locator(`article.chat-turn[data-message="${target}"]`)).toHaveCount(0);
    await typeAndSend(tp, '/search budget');
    await tp.locator('#rail-search-modal').getByRole('region', {name: 'Conversations with “budget”'}).getByRole('listitem').getByRole('button').click();
    const hit = tp.locator(`article.chat-turn[data-message="${target}"]`);
    await expect(hit).toBeFocused();
    await expect(hit).toHaveClass(/search-hit/);
    await tp.waitForTimeout(500);
    const pos = await tp.evaluate(id => {
      const box = document.querySelector('.history-scroll')?.getBoundingClientRect();
      const rect = document.querySelector(`article.chat-turn[data-message="${id}"]`)?.getBoundingClientRect();
      if (!box || !rect) return null;
      return {top: box.top, bottom: box.bottom, center: rect.top + rect.height / 2, mid: box.top + box.height / 2};
    }, target);
    expect(pos).not.toBeNull();
    expect(pos!.center).toBeGreaterThan(pos!.top);
    expect(pos!.center).toBeLessThan(pos!.bottom);
    expect(Math.abs(pos!.center - pos!.mid)).toBeLessThan(60);
  } finally {
    await touch.close();
  }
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

test('Computer #screen shows minimal spinner and label while starting and connecting, and honors reduced motion', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const data = bootstrap();
  (data.shell.desktop as any).configured = true;
  (data.shell.desktop as any).provisioned = true;
  await start(page, {data});
  let releaseTicket!: () => void;
  let markTicketEntered!: () => void;
  const ticketEntered = new Promise<void>(resolve => { markTicketEntered = resolve; });
  await page.route('https://app.test/desktop/authorize', route => route.fulfill({json: {csrf: 'desk-csrf', eligibility_pending: false}}));
  await page.route('https://app.test/desktop/api/ticket', async route => {
    markTicketEntered();
    await new Promise<void>(resolve => { releaseTicket = resolve; });
    await route.fulfill({json: {expires_in: 120}});
  });
  await page.route('https://app.test/desktop/frame/**', route => route.fulfill({contentType: 'text/html', body: '<!doctype html><title>desk</title>'}));

  const screen = page.locator('#screen');
  await expect(screen).toHaveAttribute('data-screen-state', 'idle');
  await expect(screen.locator('.screen-spinner')).toHaveCount(0);
  await expect(screen.locator('#desktop-placeholder')).toContainText('No desktop is connected in this browser.');
  expect(await screen.evaluate(el => el.getAnimations({subtree: true}).length)).toBe(0);

  // Start desktop -> minimal spinner + status label inside #screen, zero duplicate role="status".
  await page.locator('#connect-desktop').click();
  await expect(screen).toHaveAttribute('data-screen-state', 'starting');
  await expect(screen.locator('#desktop-placeholder')).toBeVisible();
  await expect(screen.locator('.screen-spinner')).toBeVisible();
  await expect(screen.locator('.screen-status-label')).toHaveText('Starting desktop…');
  await expect(screen.locator('[role="status"]')).toHaveCount(0);

  // Reduced motion disables spinner animation even while starting.
  await page.emulateMedia({reducedMotion: 'reduce'});
  const reduced = await page.evaluate(() => ({
    screenAnims: [...document.querySelectorAll('#screen, #screen *')].filter(el => getComputedStyle(el).animationName !== 'none').length,
    subtreeAnims: document.getElementById('screen')!.getAnimations({subtree: true}).length,
  }));
  expect(reduced).toEqual({screenAnims: 0, subtreeAnims: 0});
  await page.emulateMedia({reducedMotion: 'no-preference'});

  // Ticket resolves -> connecting overlay renders minimal spinner + Connecting… label over #desktop-frame.
  await ticketEntered;
  releaseTicket();
  await expect(screen).toHaveAttribute('data-screen-state', 'connecting');
  await expect(screen.locator('.screen-connecting-overlay .screen-spinner')).toBeVisible();
  await expect(screen.locator('.screen-connecting-overlay .screen-status-label')).toHaveText('Connecting…');
  await expect(screen.locator('[role="status"]')).toHaveCount(0);
});
