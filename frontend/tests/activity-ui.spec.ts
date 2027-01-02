import {test, expect, type Page} from '@playwright/test';
import {resolve} from 'node:path';
import {conversation, bot, bootstrap, start, openAccount, observeFixtureRequests, stepRequestClock, adminRoutine, routineListing, shot, suggested, speakerColours, SCHEMES, openRoom, roomsFixture, starts, reads, fastForwardUntil, openRailSearch, stateTurns, installAppTestAbort} from './harness/app-shell';
import {parseRgb, contrastRatio, elementContrast as contrast} from './harness/a11y-colors';

installAppTestAbort();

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
      ...['write-approval', 'write-approval-expired'].map((kind, index) => ({event: '40000000-0000-4000-8000-00000000006' + index,
        kind, conversation, created: 999999 - index, text: null, markdown: null, severity: 'warning', read: false})),
    ]}}));
  await start(page, {data});
  await page.locator('#alerts-button').click();
  const history = page.locator('#alert-history');
  await expect(history).toContainText('Which Alex should I invite?');
  await expect(history).toContainText('Open the conversation to read and answer the agent’s question.');
  await expect(history.getByRole('link', {name: 'Assistant'})).toHaveCount(4);
  // A write approval names no tool and no argument; its link opens the chat, where the card is.
  await expect(history).toContainText('A request expired before you approved it. Nothing was sent.');
  await expect(history.getByRole('link', {name: 'Open chat'})).toHaveAttribute('href', '/#conversation=' + conversation);
  const waiting = history.locator('.alert-history-item').filter({hasText: 'An agent is waiting for your approval.'});
  await waiting.getByRole('link', {name: 'Review request'}).click();
  await expect(page.locator('#alerts')).toBeHidden();
  await expect.poll(() => new URL(page.url()).hash).toBe('#conversation=' + conversation);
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
  let active = false, reads = 0, approvals: object[] = [], older: number | null = null;
  await page.route('https://app.test/api/alerts/history', route => { reads++; return route.fulfill({json: {
    before: older, unread: active ? 1 : 0, events: active ? [{event: '40000000-0000-4000-8000-000000000051',
      kind: 'routine-paused', conversation: null, created: 1000000, text: 'Your routine is paused.',
      markdown: null, severity: 'warning', read: false}] : approvals}}); });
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
  // The open chat shows its own waiting card, so only a request of another conversation opens the popup. It closes
  // when the request is decided, also on a page of a longer history.
  await page.locator('#alerts [data-close]').click();
  await page.evaluate(id => { location.hash = '#conversation=' + id; }, conversation);
  const waits = (id: string, of: string) => ({event: id, kind: 'write-approval', conversation: of, created: 1000100,
    text: null, markdown: null, severity: 'warning', read: false});
  const kept = {...waits('40000000-0000-4000-8000-000000000071', conversation), kind: 'bot-requested', created: 1000000, read: true};
  const popup = page.getByRole('dialog', {name: 'New alert'});
  older = 99;
  approvals = [waits('40000000-0000-4000-8000-000000000072', conversation), kept];
  await fastForwardUntil(page, 20000, async () => (await history.getByText('No recent alerts.').count()) === 0);
  await expect(history.getByText('No recent alerts.')).toHaveCount(0);
  expect(await popup.count()).toBe(0);
  approvals = [waits('40000000-0000-4000-8000-000000000073', '20000000-0000-4000-8000-0000000000aa'), ...approvals];
  await fastForwardUntil(page, 20000, async () => (await popup.count()) > 0);
  await expect(popup).toContainText('An agent is waiting for your approval.');
  await expect(popup.getByRole('link', {name: 'Review request'})).toBeVisible();
  approvals = [kept];
  await fastForwardUntil(page, 20000, async () => (await popup.count()) === 0);
  await expect(popup).toHaveCount(0);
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
    if (joined) data.shell = {...data.shell, admin_assistant: true, assistant_bots: true} as typeof data.shell;
    const adminBotId = '30000000-0000-4000-8000-0000000000a1';
    const adminChatId = '20000000-0000-4000-8000-0000000000a1';
    await start(page, {data, chat: (action, body) => {
      if (action === 'room_reviews') return {json: [
        {room, room_name: 'TEST', turn: 't1', bot_name: 'Assistant', post: 'p1', created: 1_800_000_000}]};
      if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: adminBotId, name: 'Admin assistant', kind: 'admin_assistant'}]};
      if (action === 'ensure' && body.bot === adminBotId) return {json: adminChatId};
      if (action === 'conversation_bot' && body.conversation === adminChatId) return {json: {bot: adminBotId, bot_version: adminBotId, name: 'Admin assistant'}};
      if (action === 'history_page' && body.conversation === adminChatId) return {json: {turns: [], next_before: null}};
    }});
    if (joined) {
      await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {
        conversation: null, messages: [], proposals: [], pending: []}}));
      await page.route('https://app.test/company/assistant/bot-state/**', route => route.fulfill({json: {proposals: [], drafts: []}}));
      await page.locator('#admin-assistant-entry').click();
      await expect(page.locator('#admin-assistant-info')).toBeVisible();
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
      await expect(page.locator('#admin-assistant-info')).toBeHidden();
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

const speakerAt = Date.UTC(2026, 9, 23, 8, 12) / 1000;
const speakerTurns = [{
  message: '00000000-0000-4000-8000-0000000000e9', cursor: 1, run: '10000000-0000-4000-8000-0000000000e9',
  text: 'Every day at 8AM send me an alert with the list of active users',
  chunks: ['I cannot send alerts from this chat, but you can save a **routine**.'],
  state: 'completed', outcome: 'completed', actions: [], started_at: speakerAt, finished_at: speakerAt + 60,
}];

const ratio = (a: string, b: string) => contrastRatio(parseRgb(a), parseRgb(b));

async function openSpeakerAssistant(page: Page, data = bootstrap(), state: Record<string, unknown> = {}) {
  const adminBotId = '30000000-0000-4000-8000-0000000000a1';
  const adminChatId = '20000000-0000-4000-8000-000000000011';
  data.shell = {...data.shell, admin_assistant: true, assistant_bots: true} as typeof data.shell;
  await start(page, {data, chat: (action, body) => {
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: adminBotId, name: 'Admin assistant', kind: 'admin_assistant'}]};
    if (action === 'ensure' && body.bot === adminBotId) return {json: adminChatId};
    if (action === 'conversation_bot' && body.conversation === adminChatId) return {json: {bot: adminBotId, bot_version: adminBotId, name: 'Admin assistant'}};
    if (action === 'history_page' && body.conversation === adminChatId) return {json: {turns: speakerTurns, next_before: null}};
    if (action === 'stream_page' && body.conversation === adminChatId) return {status: 503};
  }});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: adminChatId,
    messages: [], proposals: [], pending: [], areas: ['people']}}));
  await page.route('https://app.test/company/assistant/bot-state/**', route => route.fulfill({json: {
    proposals: [], drafts: [suggested], ...state}}));
  // Simple mode and a phone keep the rail entry out of view; the entry is still the way in.
  await page.locator('#admin-assistant-entry').evaluate(entry => (entry as HTMLElement).click());
  await expect(page.locator('#admin-assistant-info')).toBeVisible();
  return page.locator('#chat-history');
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
  await expect(reply.locator('strong')).toHaveText('routine');
  await expect(history.locator('.chat-turn')).toHaveCount(1);
  await expect(history.locator('.chat-turn .chat-user')).toHaveText(speakerTurns[0].text);
  const person = await speakerColours(mine), answer = await speakerColours(reply);
  expect(person.block).not.toBe(person.page);
  expect(answer.barWidth).toBe('0px');
  await shot(page, `admin-assistant-${mode}`);
});

test('routine suggestion: the card opens the shared routine editor filled in, and only Save routine creates the routine', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const data = bootstrap();
  const adminBotId = '30000000-0000-4000-8000-0000000000a1';
  const adminChatId = '20000000-0000-4000-8000-000000000011';
  data.shell = {...data.shell, admin_assistant: true, assistant_bots: true} as typeof data.shell;
  await start(page, {data, chat: (action, body) => {
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: adminBotId, name: 'Admin assistant', kind: 'admin_assistant'}]};
    if (action === 'ensure' && body.bot === adminBotId) return {json: adminChatId};
    if (action === 'conversation_bot' && body.conversation === adminChatId) return {json: {bot: adminBotId, bot_version: adminBotId, name: 'Admin assistant'}};
    if (action === 'history_page' && body.conversation === adminChatId) return {json: {turns: speakerTurns, next_before: null}};
    if (action === 'stream_page' && body.conversation === adminChatId) return {status: 503};
  }});
  let saved = false, reads = 0;
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {
    conversation: adminChatId, messages: [], proposals: [], pending: [], areas: ['people']}}));
  await page.route('https://app.test/company/assistant/bot-state/**', route => { reads++; return route.fulfill({json: {
    proposals: [], drafts: [{...suggested, saved}]}}); });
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
  await shot(page, 'routine-suggestion-card');
  await card.getByRole('button', {name: 'Edit'}).click();
  // The card opens the Agent settings Routines tab, with the shared editor.
  const form = page.locator('#agent-settings #admin-routines').getByRole('form', {name: 'New routine'});
  await expect(form.locator('input[name="name"]')).toBeFocused();
  await expect(page.locator('#chat-history')).toBeVisible();
  await page.locator('#agent-settings .drawer-close, #agent-settings [data-close]').first().click();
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
  // A saved routine reads bot-state again, so the card says so.
  await expect.poll(() => reads).toBeGreaterThan(1);
  await expect(card).toContainText('You saved a routine with this name and question.');
  // Ask agent to edit opens a pre-filled, unsent draft naming that routine.
  await page.locator('#admin-routines .routine-item').getByRole('button', {name: 'Ask agent to edit: Daily active users'}).click();
  await expect(page.locator('#agent-settings')).toBeHidden();
  await expect(page.locator('#chat-text')).toHaveValue(/^Edit the routine "Daily active users"/);
  await page.locator('#chat-text').fill('unsent admin draft');
  await page.locator('#agent-pill').click();
  await page.locator('#agent-settings').getByRole('tab', {name: 'Routines'}).click();
  const quick = page.locator('#admin-routines').getByLabel('Type what should happen and when');
  await quick.fill('Summarize new invites every Monday at 9am');
  await quick.press('Enter');
  await expect(page.locator('#agent-settings')).toBeHidden();
  await expect(page.locator('#chat-text')).toHaveValue('unsent admin draft');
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
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([adminRoutine])}));
  await page.route(`https://app.test/company/assistant/routines/${adminRoutine.id}/`, route => route.fulfill({json: {
    routine: adminRoutine, runs: [{at: '2026-10-23T08:12:00+00:00', status: 'ready', status_text: 'Ready', index: 0}],
    messages: [
      {role: 'user', text: 'Every day at 8AM send me an alert with the list of active users', at: '2026-10-23T08:12:00+00:00'},
      {role: 'assistant', text: 'I cannot send alerts from this chat, but you can save a **routine**.', at: '2026-10-23T08:13:00+00:00'}]}}));
  for (const [theme, label] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const person = await speakerColours(history.getByRole('article', {name: 'You, 09:12'}));
    const reply = await speakerColours(history.getByRole('article', {name: 'Admin assistant, 09:13'}));
    for (const [name, colour, background] of [['text', person.text, person.block], ['reply text', reply.text, reply.block]] as const)
      expect(ratio(colour, background), `${name} in ${label}`).toBeGreaterThanOrEqual(4.5);
    if (theme === 'daylight' || theme === 'graphite') await shot(page, `admin-assistant-${theme}`);
  }
  // Routine results use the shared Said speaker header and 3 px left bar; verify all contrast thresholds across all 8 schemes.
  await page.evaluate(id => { location.hash = `#assistant=admin&routine=${id}`; }, adminRoutine.id);
  const results = page.locator('#admin-routine-results');
  await expect(results.getByRole('article', {name: 'You, 09:12'})).toBeVisible();
  for (const [theme, label] of SCHEMES) {
    await page.evaluate(next => { document.documentElement.dataset.theme = next; }, theme);
    const person = await speakerColours(results.getByRole('article', {name: 'You, 09:12'}));
    const reply = await speakerColours(results.getByRole('article', {name: 'Admin assistant, 09:13'}));
    for (const [name, colour, background] of [
      ['label', person.who!, person.block], ['time', person.time!, person.block], ['text', person.text, person.block],
      ['reply label', reply.who!, reply.block], ['reply time', reply.time!, reply.block], ['reply text', reply.text, reply.block],
    ] as const)
      expect(ratio(colour, background), `${name} in ${label}`).toBeGreaterThanOrEqual(4.5);
    expect(ratio(person.bar, person.block), `bar on the tint in ${label}`).toBeGreaterThanOrEqual(3);
    expect(ratio(person.bar, person.page), `bar on the page in ${label}`).toBeGreaterThanOrEqual(3);
  }
});

test('speakers: at 390 px the Admin assistant and routine suggestion card do not scroll sideways', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  const history = await openSpeakerAssistant(page);
  const mine = history.getByRole('article', {name: 'You, 09:12'});
  await expect(mine).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  await shot(page, 'admin-assistant-phone');
  await page.getByRole('region', {name: 'Suggested routine: Daily active users'}).scrollIntoViewIfNeeded();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  await shot(page, 'routine-suggestion-card-phone');
});
