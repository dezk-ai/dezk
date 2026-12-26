import {test, expect} from '@playwright/test';
import {resolve} from 'node:path';
import {start, openAccount, SCHEMES, reads, installAppTestAbort} from './harness/app-shell';
import {elementContrast as contrast} from './harness/a11y-colors';
import {announcementNow, announcementItem, announcementBootstrap, LEVELS, routeNotices, noticeId} from './harness/announcements-shell';

installAppTestAbort();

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
