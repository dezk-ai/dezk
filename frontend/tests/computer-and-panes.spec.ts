import {test, expect, type Page} from '@playwright/test';
import {resolve} from 'node:path';
import {offered} from './harness/security-shell';
import {FINE_HOVER_QUERY} from '../src/media-queries';
import {SHORT_WINDOW} from '../src/rail-sections';
import {root, conversation, bot, shown, bootstrap, start, openAccount, modelPicker, botModels, pausedRequestClock, observeFixtureRequests, settleFixtureRequests, stepRequestClock, routineId, adminRoutine, routineListing, shot, SCHEMES, adminBot, adminChat, type ControlAnswer, callId, assistantEvent, signed, resultOf, failedOf, startAssistantBots, slowRecovery, openRecovery, type MenuRole, startMenu, menuNames, showRooms, roomsFixture, vmEntry, vmFiles, starts, reads, runIdle, setHidden, reloadShell, showBots, openAgentSettings, expectStripMenu, simpleBootstrap, quietLiveStream, offStatus, onStatus, COMPUTER_CLOCK_REQUESTS, PHONE, noSidewaysScroll, tall, installAppTestAbort} from './harness/app-shell';
import {luminance, elementContrast as contrast} from './harness/a11y-colors';
import {timelineFixture} from './harness/files-shell';

installAppTestAbort();

test('the expanded computer covers the rail and stays centered in the window', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 720});
  await start(page);
  // The Computer card reaches the bottom of the panel.
  const card = await page.locator('#computer').evaluate(section => {
    const panel = document.getElementById('panel')!.getBoundingClientRect();
    return {gap: Math.round(panel.bottom - section.getBoundingClientRect().bottom),
            hasViewAttr: document.getElementById('panel')!.hasAttribute('data-panel-view')};
  });
  expect(card).toEqual({gap: 0, hasViewAttr: false});
  await page.getByRole('button', {name: 'Expand the screen'}).click();
  const geometry = await page.locator('#screen').evaluate(screen => {
    const bounds = screen.getBoundingClientRect();
    const panel = document.getElementById('panel')!;
    return {
      left: bounds.left,
      right: innerWidth - bounds.right,
      railCovered: screen.contains(document.elementFromPoint(80, innerHeight / 2)),
      panelOverflow: getComputedStyle(panel).overflow,
      panelLayer: Number(getComputedStyle(panel).zIndex),
      railLayer: Number(getComputedStyle(document.querySelector('.rail')!).zIndex),
    };
  });
  expect(geometry.left).toBe(40);
  expect(geometry.right).toBe(40);
  expect(geometry.railCovered).toBe(true);
  expect(geometry.panelOverflow).toBe('visible');
  expect(geometry.panelLayer).toBeGreaterThan(geometry.railLayer);
});

test('the strip icons show tooltips outside the scrolling rail, and a phone leaves none behind', async ({page}) => {
  // The owner (2026-11-03): the Focus layout's collapsed bot icons are gone; the wide rail names its bots,
  // and the strip's icons name themselves outside the rail.
  await page.setViewportSize({width: 1100, height: 680});
  await start(page);
  const tooltip = page.locator('.rail-tooltip');
  await expect(page.locator('#bot-list .bot-item').first()).toBeVisible();
  await page.getByRole('button', {name: 'Connections'}).hover();
  await expect(tooltip).toHaveText('Connections');
  await expect(tooltip).toBeVisible();
  expect(await tooltip.evaluate(element => element.parentElement === document.body)).toBe(true);
  const strip = (await page.locator('.rail-strip').boundingBox())!;
  expect((await tooltip.boundingBox())!.x).toBeGreaterThanOrEqual(strip.x + strip.width);
  await page.locator('.rail-strip-button[aria-label="Agents"]').hover();
  await expect(tooltip).toHaveText('Agents');
  await expect(tooltip).toBeVisible();
  await page.getByRole('button', {name: 'Admin', exact: true}).focus();
  await expect(tooltip).toHaveText('Admin');
  // The member menu is in the rail footer, outside the scrolling rail, and carries its name.
  await expect(page.locator('#console-top #account-button')).toHaveAccessibleName('Account · Alice Admin');
  await page.setViewportSize({width: 390, height: 680});
  // A phone shows the bottom tabs in place of the rail, and no rail tooltip stays behind.
  await expect(page.locator('#phone-tabs')).toBeVisible();
  await expect(tooltip).toBeHidden();
});

function crowdedRail() {
  const {data} = roomsFixture();
  for (let index = 2; index <= 7; index++) data.snapshots.rooms.rooms.push({...data.snapshots.rooms.rooms[0],
    id: `50000000-0000-4000-8000-00000000000${index}`, name: `Room ${index}`});
  const bots = Array.from({length: 12}, (_, index) => ({id: index ? `30000000-0000-4000-8000-0000000001${String(index).padStart(2, '0')}` : bot,
    name: index ? `Agent ${index}` : 'Assistant', default: !index}));
  return {data, chat: (action: string) => action === 'bots' ? {json: bots} : undefined};
}

const listHeight = (page: Page) => page.locator('#bot-list').evaluate(element => ({client: element.clientHeight, scroll: element.scrollHeight}));

test('many bots remain reachable beside the menu icons in the strip; rooms fold away, keep their state on reload, and work from the keyboard', async ({page}) => {
  // The product owner (2026-10-19): on a wide screen the Bots view shows bots only and the Rooms view rooms only.
  await page.setViewportSize({width: 1388, height: 760});
  await start(page, crowdedRail());
  await expect(page.locator('#bot-list .bot-item')).toHaveCount(12);
  await expect(page.locator('#room-rail')).toBeHidden();
  const rooms = page.locator('[data-rail-toggle="rooms"]');
  // The owner (2026-11-02): the menu is the strip's icon column; it has no fold control and takes no room from the list.
  await expectStripMenu(page);
  for (const id of ['#plugins-button', '#settings-button', '#account-button']) await expect(page.locator(id)).toBeVisible();
  await expect(page.getByRole('button', {name: 'Connections'})).toBeVisible();
  // An internal issue keeps 44 px rows. The list reaches the foot of the rail, so here all twelve bots fit.
  // The owner (2026-11-03): the rail footer holds the foot of the rail, so the list ends on its top edge.
  const list = (await page.locator('#bot-list').boundingBox())!, footer = (await page.locator('#console-top').boundingBox())!;
  expect(footer.y + footer.height).toBe(760);
  expect(list.y + list.height).toBeGreaterThanOrEqual(footer.y - 2);
  expect(list.y + list.height).toBeLessThanOrEqual(footer.y + 1);
  const lastBot = page.locator('#bot-list .bot-item').last();
  await expect(lastBot).toBeInViewport();
  // In a shorter window the list scrolls within the rail.
  await page.setViewportSize({width: 1388, height: 560});
  expect((await listHeight(page)).client).toBeGreaterThanOrEqual(160);
  await lastBot.scrollIntoViewIfNeeded();
  await expect(lastBot).toBeInViewport();
  expect(await page.locator('#bot-list').evaluate(el => el.scrollTop)).toBeGreaterThan(0);

  await showRooms(page);
  await expect(page.locator('#bot-list')).toBeHidden();
  await expect(page.locator('.rail-rooms-head h2')).toHaveText('Rooms');
  await expect(page.locator('#room-list')).toBeVisible();
  // On a phone, Rooms sits under Agents and folds via its section toggle.
  await page.setViewportSize({width: 390, height: 700});
  await page.locator('#open-navigation').click();
  await expect(rooms).toHaveAttribute('aria-expanded', 'true');
  await rooms.click();
  await expect(rooms).toHaveAttribute('aria-expanded', 'false');
  await expect(rooms).toHaveAccessibleName('Rooms · 7');
  await expect(page.locator('#room-list')).toBeHidden();

  await reloadShell(page);
  await expect(page.locator('html')).toHaveAttribute('data-rail-rooms', 'collapsed');
  await page.locator('#open-navigation').click();
  await expect(rooms).toHaveAttribute('aria-expanded', 'false');
  await rooms.focus();
  await page.keyboard.press('Enter');
  await expect(rooms).toHaveAttribute('aria-expanded', 'true');
  await expect(page.locator('#room-list')).toBeVisible();
  await page.locator('#close-navigation').click();
  await page.setViewportSize({width: 1388, height: 760});
  await showRooms(page);
  // Composite RoomAvatar joins the room members and agents.
  await expect(page.locator('#room-list .bot-item', {hasText: 'Room 2'}).locator('.room-avatar-composite')).toBeVisible();
  await expectStripMenu(page, 'after reload');
  // The strip icons work from the keyboard too.
  await page.locator('#plugins-button').focus();
  await expect(page.locator('#plugins-button')).toBeFocused();

  // The sidebar minimizes to the stable 48px icon strip (no separate expand/collapse toggle);
  // clicking any sidebar view icon expands it, and clicking the active icon or #rail-close-button minimizes it.
  await page.setViewportSize({width: 1388, height: 760});
  await showBots(page);
  const html = page.locator('html');
  const agentsView = page.getByRole('navigation', {name: 'Rail views'}).getByRole('button', {name: 'Agents'});
  const closeButton = page.locator('#rail-close-button');
  const width = async (selector: string) => (await page.locator(selector).boundingBox())!.width;
  await expect(page.locator('[data-rail-toggle="list"]')).toHaveCount(0);
  const openAt = (await agentsView.boundingBox())!;
  await closeButton.click();
  await expect(html).toHaveAttribute('data-rail-list', 'collapsed');
  await expect.poll(() => width('#navigation-rail')).toBeLessThanOrEqual(48);
  const chat = (await page.locator('#overview').boundingBox())!;
  expect(chat.x).toBeLessThanOrEqual(48);
  await expect(page.getByRole('button', {name: 'Search agents', exact: true})).toBeHidden();
  await expect(agentsView).toBeVisible();
  await expect(agentsView).toHaveAttribute('aria-pressed', 'false');
  const foldedAt = (await agentsView.boundingBox())!;
  expect(Math.abs(openAt.x - foldedAt.x)).toBeLessThan(1);
  expect(Math.abs(openAt.y - foldedAt.y)).toBeLessThan(1);
  await agentsView.click();
  await expect(html).not.toHaveAttribute('data-rail-list');
  await expect(html).not.toHaveAttribute('data-rail-flyout');
  await expect(page.locator('#bot-search-action')).toBeVisible();
  await expect.poll(() => width('#navigation-rail')).toBeGreaterThan(250);
  await expect(agentsView).toHaveAttribute('aria-pressed', 'true');
  // The columns snap: a fold starts no column animation, which would lay out the chat again on every frame.
  await page.keyboard.press('Control+Backslash');
  await expect(html).toHaveAttribute('data-rail-list', 'collapsed');
  expect(await page.locator('#app').evaluate(app => app.getAnimations().length)).toBe(0);
  await reloadShell(page);
  await expect(html).toHaveAttribute('data-rail-list', 'collapsed');
  await page.keyboard.press('Control+Backslash');
  // The contents and the company name arrive over one length, with no delay.
  for (const part of ['.app > .rail > #bot-list', '.console-company']) {
    await expect(page.locator(part)).toHaveCSS('transition-duration', /^0\.24s/);
    await expect(page.locator(part)).toHaveCSS('transition-delay', /^0s(, 0s)*$/);
  }
  await expect(html).not.toHaveAttribute('data-rail-list');
});

test('expanded left sidebar views each have a minimize button inline with the company header and toggle via strip icons', async ({page}) => {
  await page.setViewportSize({width: 1388, height: 760});
  await start(page, {...crowdedRail(), files: true});
  const html = page.locator('html');
  const nav = page.getByRole('navigation', {name: 'Rail views'});
  const agentsButton = nav.getByRole('button', {name: 'Agents'});
  const roomsButton = nav.getByRole('button', {name: 'Rooms'});
  const filesButton = page.locator('#files-button');
  const closeButton = page.locator('#rail-close-button');
  const company = page.locator('#console-company');

  // Inline with #console-company at the right edge of the expanded sidebar
  await showBots(page);
  await expect(closeButton).toBeVisible();
  const [companyBox, closeBox, railBox] = await Promise.all([
    company.boundingBox(), closeButton.boundingBox(), page.locator('#navigation-rail').boundingBox(),
  ]);
  expect(Math.abs((closeBox!.y + closeBox!.height / 2) - (companyBox!.y + companyBox!.height / 2))).toBeLessThan(2);
  expect(closeBox!.x + closeBox!.width).toBeLessThanOrEqual(railBox!.x + railBox!.width + 1);

  // Agents view minimizes via #rail-close-button
  await closeButton.click();
  await expect(html).toHaveAttribute('data-rail-list', 'collapsed');
  await expect(closeButton).toBeHidden();

  // Clicking Rooms while minimized expands straight into Rooms, and clicking Rooms again minimizes
  await roomsButton.click();
  await expect(html).not.toHaveAttribute('data-rail-list');
  await expect(page.locator('#navigation-rail')).toHaveAttribute('data-view', 'rooms');
  await expect(closeButton).toBeVisible();
  await roomsButton.click();
  await expect(html).toHaveAttribute('data-rail-list', 'collapsed');

  // Clicking Files while minimized expands straight into Files, and #rail-close-button minimizes it
  await filesButton.click();
  await expect(html).not.toHaveAttribute('data-rail-list');
  await expect(page.locator('#rail-files')).toBeVisible();
  await expect(closeButton).toBeVisible();
  await closeButton.click();
  await expect(html).toHaveAttribute('data-rail-list', 'collapsed');
  await expect(page.locator('#rail-files')).toBeHidden();

  // Clicking Agents while minimized expands straight back into Agents
  await agentsButton.click();
  await expect(html).not.toHaveAttribute('data-rail-list');
  await expect(page.locator('#navigation-rail')).toHaveAttribute('data-view', 'bots');

  // Go to search dialog closes when clicking outside the modal
  await page.locator('#go-to').click();
  const goToDialog = page.locator('#go-to-dialog');
  await expect(goToDialog).toBeVisible();
  await page.mouse.click(10, 10);
  await expect(goToDialog).toBeHidden();
});

test('rail sections and the strip menu never overlap at any height or rooms fold state', async ({page}) => {
  // 400 px is short enough that the menu icons scroll under the view buttons.
  for (const height of [400, 560, 640, 760, 900]) {
    await page.setViewportSize({width: 1388, height});
    await start(page, crowdedRail());
    await expect(page.locator('#bot-list .bot-item')).toHaveCount(12);
    for (const view of ['bots', 'rooms'] as const) {
      // The chosen view is kept in this browser, so each round chooses it again.
      if (view === 'rooms') await showRooms(page); else await showBots(page);
      const where = `height ${height}, ${view} view`;
      // The owner (2026-11-02): the menu sits in the strip, so the list beside it has the rail's full height.
      await expectStripMenu(page, where);
      const strip = (await page.locator('.rail-strip').boundingBox())!;
      const list = (await page.locator(view === 'bots' ? '#bot-list' : '.room-rail').boundingBox())!;
      expect(list.x, where).toBeGreaterThanOrEqual(strip.x + strip.width - 1);
      expect(list.y + list.height, where).toBeLessThanOrEqual(height + 1);
      if (view === 'rooms') {
        const roomsHead = (await page.locator('.rail-rooms-head').boundingBox())!;
        const listBox = (await page.locator('#room-list').boundingBox())!;
        expect(roomsHead.y + roomsHead.height, where).toBeLessThanOrEqual(listBox.y + 1);
      }
      // The Rooms view gives its list the rail's height, so a tall window shows every room with no scroll.
      if (view === 'rooms' && height >= 760)
        expect(await page.locator('#room-list').evaluate(list => list.scrollHeight - list.clientHeight), where).toBeLessThanOrEqual(1);
      // A short window still leaves the bot list its rows.
      if (view === 'bots' && height >= 560) expect((await listHeight(page)).client, where).toBeGreaterThanOrEqual(140);
    }
  }
});

test('computer restart confirms preservation, shows busy and retries one command', async ({page}) => {
  const data = bootstrap();
  data.account.vm_recovery_url = '/workspace/recover';
  await start(page, {data});
  const sent: any[] = [];
  let finish: (() => void) | undefined;
  await page.route('https://app.test/workspace/recover', async route => {
    const value = route.request().postDataJSON();
    sent.push(value);
    if (sent.length === 1) return route.fulfill({status: 409, json: {status: 'busy', mode: value.mode, command: value.command}});
    await new Promise<void>(resolve => {finish = resolve;});
    return route.fulfill({json: {status: 'completed', mode: value.mode, command: value.command}});
  });
  await page.locator('#manage-computer > summary').click();
  const controls = page.locator('#vm-recovery');
  await controls.getByRole('button', {name: 'Restart computer', exact: true}).click();
  await expect(controls).toContainText('unsaved changes can be lost');
  await expect(controls).toContainText('Files, installed software, and browser sign-ins stay');
  await controls.getByRole('button', {name: 'Cancel', exact: true}).click();
  expect(sent).toHaveLength(0);
  await controls.getByRole('button', {name: 'Restart computer', exact: true}).click();
  await controls.getByRole('button', {name: 'Restart now', exact: true}).click();
  await expect(controls).toContainText('Release any open desktop, including this tab');
  await controls.getByRole('button', {name: 'Retry same request'}).click();
  await expect(controls).toContainText('Restarting your computer…');
  await expect(controls.getByRole('button', {name: 'Retry same request'})).toBeDisabled();
  await expect(controls).not.toContainText('Computer restarted.');
  // Loading can render before the retry route installs its release callback.
  await expect.poll(() => sent.length).toBe(2);
  finish!();
  await expect(controls).toContainText('Computer restarted.');
  expect(sent).toHaveLength(2);
  expect(sent[0]).toEqual(sent[1]);
  expect(sent[0].mode).toBe('restart');
  expect(sent[0].confirmation).toBe('RESTART');
  expect(sent[0]).not.toHaveProperty('workspace');
});

test('issue 262: live elapsed displays share the page clock and catch up after visibility returns', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 1000});
  await page.clock.install({time: new Date('2026-10-18T12:00:30Z')});
  await page.clock.pauseAt(new Date('2026-10-18T12:00:31.030Z'));
  // A history read redraws the run strip, so the custom strip events below wait for reads in flight.
  await observeFixtureRequests(page, {observe: ['/chat/api/history_page']});
  await page.addInitScript(() => {
    const active = new Set<number>(), pending = new Map<number, number>();
    const repeat = window.setInterval, clear = window.clearInterval, later = window.setTimeout, cancel = window.clearTimeout;
    (window as any).displayIntervals = () => active.size;
    (window as any).displayTimeouts = () => [...pending.values()].filter(delay => delay > 0 && delay <= 1100);
    (window as any).setInterval = (callback: TimerHandler, delay?: number, ...args: any[]) => {
      const id = repeat(callback, delay, ...args);
      if (delay && delay <= 1100) active.add(id);
      return id;
    };
    (window as any).clearInterval = (id: number) => { active.delete(id); clear(id); };
    (window as any).setTimeout = (callback: (...args: any[]) => void, delay?: number, ...args: any[]) => {
      const id = later(() => {pending.delete(id); callback(...args);}, delay);
      pending.set(id, delay || 0);
      return id;
    };
    (window as any).clearTimeout = (id: number) => { pending.delete(id); cancel(id); };
  });
  const data = bootstrap(), started = Date.parse('2026-10-18T12:00:00Z') / 1000;
  data.account.vm_recovery_url = '/workspace/recover';
  let live = true;
  await start(page, {data, hash: '#conversation=' + conversation, chat: action => {
    if (action === 'history_page') return {json: {next_before: null, turns: live ? [{
      message: '00000000-0000-4000-8000-0000000000e2', cursor: 1,
      run: '10000000-0000-4000-8000-0000000000e2', text: 'Clock test', chunks: [],
      state: 'admitted', outcome: 'incomplete', started_at: started, actions: []}] : []}};
  }});
  const strip = page.getByLabel('Latest run'), runClock = strip.locator('.run-strip-clock');
  await expect(strip.locator('.run-strip-state')).toHaveText('RUNNING');
  await page.locator('#manage-computer > summary').click();
  const controls = page.locator('#vm-recovery');
  const recovery = await slowRecovery(page, body => ({json: {status: 'completed', mode: body.mode, command: body.command}}));
  let finished = false;
  try {
    await controls.getByRole('button', {name: 'Restart computer', exact: true}).click();
    await controls.getByRole('button', {name: 'Restart now', exact: true}).click();
    await expect(controls.getByRole('status')).toHaveText('Restarting your computer…');
    // Start just after the wall-clock tick: floor would remain zero for almost two seconds.
    await runIdle(page, 990);
    await expect(controls.locator('.vm-recovery-elapsed')).toHaveText('Elapsed 0:01');
    await runIdle(page, 2510);
    await expect(controls.locator('.vm-recovery-elapsed')).not.toHaveText('Elapsed 0:00');
    const intervals = await page.evaluate(() => (window as any).displayIntervals());
    test.info().annotations.push({type: 'one-second intervals with both displays live', description: String(intervals)});
    expect(intervals).toBe(0);
    // Includes timeout chains and nearby interval periods, rather than only exact 1000 ms intervals.
    // Drawer reads can finish by scheduling one-shot wake callbacks while the fake clock is paused.
    // Let those callbacks finish before counting the sustained display clocks.
    await expect.poll(async () => {
      await runIdle(page, 100);
      return page.evaluate(() => (window as any).displayTimeouts());
    }).toHaveLength(1);
    const before = [await runClock.textContent(), await controls.locator('.vm-recovery-elapsed').textContent()];
    await setHidden(page, true);
    await runIdle(page, 10_000);
    expect([await runClock.textContent(), await controls.locator('.vm-recovery-elapsed').textContent()]).toEqual(before);
    expect(await page.evaluate(() => (window as any).displayTimeouts())).toHaveLength(0);
    await setHidden(page, false);
    // Sample the expected second and rendered clock together, so a retry never targets an expired second.
    await expect.poll(() => page.evaluate(at => {
      const seconds = Math.max(0, Math.round(Date.now() / 1000 - at));
      const expected = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
      return document.querySelector('.run-strip-clock')?.textContent === expected;
    }, started)).toBe(true);
    await expect(controls.locator('.vm-recovery-elapsed')).not.toHaveText(before[1]!);
    // The visible tab reads the history again; that reply must not redraw the strip after the events below.
    await settleFixtureRequests(page);
    // A newly live display uses current time before the next shared wall-clock tick.
    live = false;
    await page.evaluate(() => document.dispatchEvent(new CustomEvent('platform:run-strip', {detail: null})));
    await expect(strip.locator('.run-strip-state')).toHaveCount(0);
    await expect(runClock).toHaveCount(0);
    await runIdle(page, 1375);
    await settleFixtureRequests(page);
    await page.evaluate(at => document.dispatchEvent(new CustomEvent('platform:run-strip', {detail: {
      run: '10000000-0000-4000-8000-0000000000e2', state: 'running', started_at: at, calls: 0}})), started);
    await expect.poll(() => page.evaluate(at => {
      const seconds = Math.round(Date.now() / 1000 - at);
      return document.querySelector('.run-strip-clock')?.textContent === `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
    }, started)).toBe(true);
    expect(recovery.sent).toHaveLength(1);
    await recovery.finish();
    finished = true;
    await expect(controls.getByRole('status')).toContainText('Computer restarted.');
    await expect(controls.locator('.vm-recovery-elapsed')).toHaveCount(0);
    live = false;
    await page.evaluate(() => document.dispatchEvent(new CustomEvent('platform:run-strip', {detail: null})));
    await expect(strip.locator('.run-strip-state')).toHaveCount(0);
    await expect(runClock).toHaveCount(0);
    expect(await page.evaluate(() => (window as any).displayIntervals())).toBe(0);
  } finally { if (!finished && recovery.sent.length) await recovery.finish().catch(() => {}); }
});

test('choosing Restart computer shows its confirmation in view with focus, then progress, elapsed time and the result', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 600});
  const controls = await openRecovery(page);
  const recovery = await slowRecovery(page, body => ({json: {status: 'completed', mode: body.mode, command: body.command}}));
  const restart = controls.getByRole('button', {name: 'Restart computer', exact: true});
  await expect(restart).toHaveAttribute('aria-pressed', 'false');
  await restart.click();
  await expect(restart).toHaveAttribute('aria-pressed', 'true');
  const panel = controls.getByRole('group', {name: 'Restart computer?'});
  await expect(panel).toBeInViewport();
  await expect(panel).toContainText('Files, installed software, and browser sign-ins stay');
  await expect(controls.getByRole('button', {name: 'Restart now', exact: true})).toBeFocused();
  await page.keyboard.press('Enter');
  const progress = controls.locator('.vm-recovery-outcome.busy');
  await expect(progress).toBeInViewport();
  await expect(controls.getByRole('status')).toHaveText('Restarting your computer…');
  await expect(progress).toContainText('This usually takes about a minute. You can keep this page open.');
  await expect(progress.locator('.vm-recovery-elapsed')).toHaveText(/^Elapsed 0:0\d$/);
  await expect(progress.locator('.vm-recovery-elapsed')).not.toHaveText('Elapsed 0:00');
  // The progress block is not muted text, and it pulses.
  await expect(progress.locator('.vm-recovery-headline')).toHaveCSS('font-size', '14px');
  await expect(progress.locator('.vm-recovery-pulse')).toHaveCSS('animation-name', 'vm-recovery-pulse');
  // Conflicting controls wait; the computer status under Manage computer says what runs.
  for (const name of ['Restart computer', 'Repair system', 'Reset computer', 'Retry same request'])
    await expect(controls.getByRole('button', {name, exact: true})).toBeDisabled();
  await expect(controls.getByRole('button', {name: 'Cancel'})).toHaveCount(0);
  await expect(page.locator('#manage-computer .pill.maintenance')).toHaveText(/^Restarting…/);
  await recovery.finish();
  const done = controls.locator('.vm-recovery-outcome.success');
  await expect(done).toBeVisible();
  // The desktop and its Open desktop control are directly above, so the result names them.
  await expect(controls.getByRole('status')).toHaveText('Computer restarted. Open the desktop above to continue. Files and browser sign-ins were preserved.');
  await expect(done).toBeFocused();
  await expect(page.locator('#manage-computer .pill.maintenance')).toHaveCount(0);
  await expect(restart).toHaveAttribute('aria-pressed', 'false');
  expect(recovery.sent).toEqual([{mode: 'restart', command: recovery.sent[0].command, confirmation: 'RESTART'}]);
  await expect(done.getByRole('button', {name: 'Open its desktop'})).toHaveCount(0);
});

test('Reset and Repair keep their typed confirmations, take focus there, and announce a failure as an alert', async ({page}) => {
  const controls = await openRecovery(page);
  const recovery = await slowRecovery(page, body => body.mode === 'reset' ? {json: {status: 'failed', mode: 'reset', command: body.command}}
    : {status: 503, json: {status: 'unresolved', mode: body.mode, command: body.command}});
  await controls.getByRole('button', {name: 'Repair system', exact: true}).click();
  await expect(controls.locator('#vm-recovery-confirm')).toBeFocused();
  await expect(controls.getByRole('button', {name: 'Repair system', exact: true}).first()).toHaveAttribute('aria-pressed', 'true');
  await controls.getByRole('button', {name: 'Cancel'}).click();
  await controls.getByRole('button', {name: 'Reset computer', exact: true}).click();
  const confirm = controls.locator('#vm-recovery-confirm');
  await expect(confirm).toBeFocused();
  const erase = controls.getByRole('button', {name: 'Erase and reinstall computer'});
  await expect(erase).toBeDisabled();
  await confirm.fill('RESET');
  await erase.click();
  await expect(controls.getByRole('status')).toHaveText('Resetting your computer…');
  await expect(controls.locator('.vm-recovery-outcome.busy')).toContainText('This can take several minutes.');
  await expect(confirm).toBeDisabled();
  await recovery.finish();
  const alert = controls.getByRole('alert');
  await expect(alert).toHaveText('Recovery failed. Your computer remains unavailable until its state is checked.');
  await expect(controls.locator('.vm-recovery-outcome.failure')).toBeVisible();
  expect(recovery.sent).toHaveLength(1);
  expect(recovery.sent[0].confirmation).toBe('RESET');
});

test('an unresolved restart offers Retry of the same request and keeps one command', async ({page}) => {
  const controls = await openRecovery(page);
  const recovery = await slowRecovery(page, body => recovery.sent.length === 1
    ? {status: 503, json: {status: 'unresolved', mode: body.mode, command: body.command}}
    : {json: {status: 'completed', mode: body.mode, command: body.command}});
  await controls.getByRole('button', {name: 'Restart computer', exact: true}).click();
  await controls.getByRole('button', {name: 'Restart now', exact: true}).click();
  await recovery.finish();
  await expect(controls.locator('.vm-recovery-outcome.retry')).toBeVisible();
  await expect(controls.getByRole('status')).toHaveText('We’re still checking whether it finished. Choose Retry; it won’t repeat the work.');
  await expect(controls.getByRole('group', {name: 'Restart computer: retry the same request'})).toBeVisible();
  await controls.getByRole('button', {name: 'Retry same request'}).click();
  await expect(controls.getByRole('status')).toHaveText('Restarting your computer…');
  await recovery.finish();
  await expect(controls.getByRole('status')).toContainText('Computer restarted.');
  expect(recovery.sent).toHaveLength(2);
  expect(recovery.sent[0]).toEqual(recovery.sent[1]);
});

test('computer restart progress has no animation under reduced motion and fits a phone', async ({page}) => {
  await page.emulateMedia({reducedMotion: 'reduce'});
  await page.setViewportSize({width: 375, height: 700});
  const controls = await openRecovery(page, bootstrap(), true);
  const recovery = await slowRecovery(page, body => ({json: {status: 'completed', mode: body.mode, command: body.command}}));
  await controls.getByRole('button', {name: 'Restart computer', exact: true}).click();
  await expect(controls.getByRole('group', {name: 'Restart computer?'})).toBeInViewport();
  await controls.getByRole('button', {name: 'Restart now', exact: true}).click();
  const progress = controls.locator('.vm-recovery-outcome.busy');
  await expect(progress).toBeInViewport();
  await expect(progress.locator('.vm-recovery-pulse')).toHaveCSS('animation-name', 'none');
  await expect(page.locator('#manage-computer .pill.maintenance .vm-recovery-pulse')).toHaveCSS('animation-name', 'none');
  for (const box of [await progress.boundingBox(), await controls.boundingBox()]) expect(box!.x + box!.width).toBeLessThanOrEqual(375);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await recovery.finish();
  await expect(controls.locator('.vm-recovery-outcome.success')).toBeInViewport();
});

test('the Files status chip says the computer is restarting and holds its start control', async ({page}) => {
  await page.setViewportSize({width: 1600, height: 1000});
  await vmFiles(page, {'': [vmEntry('report.md')]});
  const data = bootstrap();
  data.account.vm_recovery_url = '/workspace/recover';
  await start(page, {data, files: true});
  const recovery = await slowRecovery(page, body => ({json: {status: 'completed', mode: body.mode, command: body.command}}));
  await page.locator('#files-button').click();
  const rail = page.getByRole('region', {name: 'Files on your computer'});
  await expect(rail.locator('.files-state')).toHaveText('awake');
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:manage-computer')));
  const controls = page.locator('#vm-recovery');
  await controls.getByRole('button', {name: 'Restart computer', exact: true}).click();
  await controls.getByRole('button', {name: 'Restart now', exact: true}).click();
  await expect(rail.locator('.files-state')).toHaveText('restarting…');
  await expect(rail.getByRole('button', {name: 'Refresh'})).toBeDisabled();
  await recovery.finish();
  await expect(rail.locator('.files-state')).toHaveText('awake');
  await expect(rail.getByRole('button', {name: 'Refresh'})).toBeEnabled();
});

test('computer restart progress and results are readable in every scheme', async ({page}) => {
  const data = bootstrap();
  data.member.appearance = {theme: SCHEMES[0][0], layout: 'workspace', url: '/account/appearance'};
  const controls = await openRecovery(page, data);
  const recovery = await slowRecovery(page, body => body.mode === 'restart' ? {json: {status: 'failed', mode: body.mode, command: body.command}}
    : {json: {status: 'completed', mode: body.mode, command: body.command}});
  const ratios = (selector: string) => page.evaluate(selector => [...document.querySelectorAll(selector)].map(element => {
    const rgb = (value: string) => value.match(/\d+(\.\d+)?/g)!.slice(0, 4).map(Number);
    const linear = (value: number) => (value /= 255) <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
    const lum = ([r, g, b]: number[]) => 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
    let back: Element | null = element, fill = [0, 0, 0, 0];
    while (back) { fill = rgb(getComputedStyle(back).backgroundColor); if (fill.length < 4 || fill[3] > 0) break; back = back.parentElement; }
    const [x, y] = [lum(rgb(getComputedStyle(element).color)), lum(fill)].sort((p, q) => q - p);
    return {text: element.textContent, ratio: (x + 0.05) / (y + 0.05)};
  }), selector);
  await controls.getByRole('button', {name: 'Restart computer', exact: true}).click();
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    for (const item of await ratios('#vm-recovery .vm-recovery-modes button[aria-pressed="true"], #vm-recovery .vm-recovery-confirm h4, #vm-recovery .vm-recovery-confirm p'))
      expect(item.ratio, `${theme}: ${item.text}`).toBeGreaterThanOrEqual(4.5);
  }
  await controls.getByRole('button', {name: 'Restart now', exact: true}).click();
  await expect(controls.locator('.vm-recovery-outcome.busy')).toBeVisible();
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const busy = await ratios('#vm-recovery .vm-recovery-outcome p, #manage-computer .pill.maintenance');
    expect(busy.length).toBe(4);
    for (const item of busy) expect(item.ratio, `${theme}: ${item.text}`).toBeGreaterThanOrEqual(4.5);
  }
  await recovery.finish();
  await expect(controls.getByRole('alert')).toBeVisible();
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    for (const item of await ratios('#vm-recovery .vm-recovery-outcome p'))
      expect(item.ratio, `${theme}: ${item.text}`).toBeGreaterThanOrEqual(4.5);
    for (const item of await ratios('#vm-recovery .vm-recovery-mark'))
      expect(item.ratio, `${theme}: failure mark`).toBeGreaterThanOrEqual(3);
  }
});

test('ADR 0178 test 1 on a phone: Activity is a bottom tab only with the capability, and More holds the Company group', async ({page}) => {
  await page.setViewportSize(PHONE);
  await start(page);
  const tabs = page.getByRole('navigation', {name: 'Sections'});
  await expect(tabs.getByRole('button')).toHaveText(['Agents', 'More']);
  await tabs.getByRole('button', {name: 'More'}).click();
  const more = page.getByRole('dialog', {name: 'More'});
  // Console v2: More is a page above the tabs: who you are, My Work, Company, then the account.
  await expect(more.locator('.phone-more-group')).toHaveText(['My Work', 'Company']);
  await expect(more.locator('.phone-more-who')).toContainText(/ · /);
  await expect(more.getByRole('list', {name: 'Account'}).getByRole('button')).toHaveText(['Account and appearance›', 'About Dezk›', 'Sign out']);
  await expect(more.getByRole('button', {name: 'Activity', exact: true})).toHaveCount(0);
  await expect(tabs).toBeInViewport();
  const box = (await more.boundingBox())!, bar = (await tabs.boundingBox())!, top = (await page.locator('#console-top').boundingBox())!;
  // The page sits between the top bar and the tabs, so its title is not under the top bar (2026-10-19).
  expect(box.y).toBeGreaterThanOrEqual(top.y + top.height - 1);
  expect(box.y + box.height).toBeLessThanOrEqual(bar.y + 1);
  await expect(more.getByRole('heading', {name: 'More', level: 1})).toBeInViewport();
  expect(await page.evaluate(() => { const h = document.getElementById('phone-more-title')!.getBoundingClientRect();
    return document.elementFromPoint(h.left + 4, h.top + h.height / 2)?.id; })).toBe('phone-more-title');
  await tall(more.getByRole('button'));
  await noSidewaysScroll(page);
  await more.getByRole('button', {name: 'Admin', exact: true}).click();
  await expect(more).toBeHidden();
  await expect(page.locator('#settings')).toBeVisible();

  const data = bootstrap();
  Object.assign(data.shell, {activity: true, alerts: true});
  await start(page, {data});
  await expect(tabs.getByRole('button')).toHaveText(['Agents', 'Alerts', 'Activity', 'More']);
  await tall(tabs.getByRole('button'));
  await tabs.getByRole('button', {name: 'More'}).click();
  // Activity and Alerts are tabs, so More does not repeat them; the card names the viewer role.
  await expect(more.getByRole('button', {name: 'Activity', exact: true})).toHaveCount(0);
  await expect(more.locator('.phone-more-who')).toContainText('Activity viewer');
  // A role text that already names Activity viewer does not get it twice.
  const named = bootstrap();
  Object.assign(named.shell, {activity: true});
  named.member.role = 'Activity viewer, Member';
  await start(page, {data: named});
  await tabs.getByRole('button', {name: 'More'}).click();
  await expect(more.locator('.phone-more-who small')).toHaveText('Fixture Company · Activity viewer, Member');
  await tabs.getByRole('button', {name: 'Activity'}).click();
  await expect(more).toBeHidden();
  await expect(page.locator('#activity')).toBeVisible();
  await noSidewaysScroll(page);
});

test('the phone Activity page pins Needs attention first, shows a 15 min strip per bot, and prints the feed delay and rule', async ({page}) => {
  await page.setViewportSize(PHONE);
  const now = Date.now() / 1000;
  const feed = {schema: 1, at: now, window_seconds: 3600, step_seconds: 60, lost_after_seconds: 300,
    rules: {running: 'A run has signalled within the last 5 minutes.', failed: 'The latest run failed.'},
    bots: [
      {owner: 'm-worker', bot: 'b1', name: 'Research', model: 'claude-haiku-4-5', state: 'running', since: now - 120, last_signal: now - 2,
        tool: 'browser_navigate', next_run: null, runs: [{start: now - 1500, end: now - 1400, outcome: 'completed'}, {start: now - 120, end: null, outcome: null}]},
      {owner: 'm-worker', bot: 'b2', name: 'Weekly check', model: null, state: 'failed', since: now - 600, last_signal: null,
        tool: null, next_run: null, acknowledged: false,
        runs: [{start: now - 700, end: now - 600, outcome: 'failed', failure: 'The AI model took too long to answer.'}]}]};
  let acked = false;
  const data = bootstrap();
  Object.assign(data.shell, {activity: true, settings: false});
  await start(page, {data, chat: (action, body) => {
    if (action === 'activity_ack') {
      const lane = feed.bots.find(item => item.owner === body.owner && item.bot === body.bot && item.since === body.at);
      if (!lane) return {status: 404};
      // Subsequent stream snapshots include the accepted acknowledgement.
      lane.acknowledged = true;
      acked = true;
      return {json: {acknowledged: true}};
    }
    return undefined;
  }});
  await page.route('https://app.test/chat/api/activity_stream', route =>
    route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify(feed) + '\n\n'}));
  await page.route('https://app.test/company/activity-view/people', route => route.fulfill({json: {schema: 1, at: now, presence: true,
    rules: {}, update_seconds: 300, people: [{subject: 'm-worker', name: 'Wendy Worker', state: 'active', last_seen: now - 30}]}}));
  await page.getByRole('navigation', {name: 'Sections'}).getByRole('button', {name: 'Activity'}).click();
  const view = page.locator('#activity');
  const attention = view.locator('.activity-attention');
  await expect(attention).toContainText('The AI model took too long to answer.');
  const [first, status] = await Promise.all([attention.boundingBox(), view.locator('.activity-status').boundingBox()]);
  expect(first!.y).toBeLessThan(status!.y);
  await expect(view.locator('.activity-rules-line')).toContainText('Feed delay');
  await expect(view.locator('.activity-rules-line')).toContainText('lost after 5 min with no signal · strips show the last 15 min');
  // Each strip shows its last 15 one-minute cells; the run 25 min ago is not on it.
  const strip = view.locator('.activity-cells').first();
  expect(await strip.locator('.cell').evaluateAll(cells => cells.filter(cell => getComputedStyle(cell).display !== 'none').length)).toBe(15);
  await expect(strip.locator('.cell.running')).toBeVisible();
  await tall(attention.getByRole('button'));
  await tall(view.locator('.activity-bot-row'));
  await noSidewaysScroll(page);
  // Console v2: four summary cells, a filter, run times on the cards, and no wide-only controls.
  await expect(view.locator('.activity-summary > div')).toHaveText(['1running', '1failed', '0lost', '1active']);
  await expect(view.getByRole('button', {name: 'Table', exact: true})).toBeHidden();
  await expect(view.getByRole('combobox', {name: 'Range'})).toBeHidden();
  await expect(view.locator('.activity-bot-row').filter({hasText: 'Research'})).toContainText(/Running 2m0\ds/);
  await expect(view.locator('.activity-person-head')).toContainText(/3\d s$/);
  const show = view.getByRole('group', {name: 'Show'});
  await expect(show.getByRole('button')).toHaveText(['Everyone', 'Attention 1', 'Running 1']);
  await tall(show.getByRole('button'));
  // The chosen filter is marked, as in the design (live check, 2026-10-19).
  await expect(show.getByRole('button', {name: 'Everyone'})).toHaveCSS('color', 'rgb(244, 244, 246)');
  await expect(show.getByRole('button', {name: 'Running 1'})).not.toHaveCSS('color', 'rgb(244, 244, 246)');
  await show.getByRole('button', {name: 'Running 1'}).click();
  await expect(view.locator('.activity-bot-row')).toHaveCount(1);
  await expect(view.locator('.activity-bot-row')).toContainText('Research');
  await show.getByRole('button', {name: 'Attention 1'}).click();
  await expect(view.locator('.activity-bot-row')).toHaveText([/Weekly check/]);
  await show.getByRole('button', {name: 'Everyone'}).click();
  await expect(view.locator('.activity-bot-row')).toHaveCount(2);
  await expect(view.locator('.activity-status')).not.toContainText(/s ago|feed delay/);
  await expect(view.locator('.activity-phone-note')).toHaveText('The lanes, the table and history need a wider screen. Metadata only.');
  await attention.getByRole('button', {name: 'Acknowledge'}).click();
  await expect(attention).toHaveCount(0);
  expect(acked).toBe(true);
  await noSidewaysScroll(page);
});

test('Activity acknowledges two failed bots with one Acknowledge both', async ({page}) => {
  await page.setViewportSize(PHONE);
  const now = Date.now() / 1000;
  const failed = (bot: string, name: string) => ({owner: 'm-worker', bot, name, model: null, state: 'failed', since: now - 600, last_signal: null,
    tool: null, next_run: null, acknowledged: false, runs: [{start: now - 700, end: now - 600, outcome: 'failed', failure: 'The AI model took too long to answer.'}]});
  const feed = {schema: 1, at: now, window_seconds: 3600, step_seconds: 60, lost_after_seconds: 300, rules: {}, bots: [failed('b1', 'Inbox triage'), failed('b2', 'Price watch')]};
  const acked: string[] = [];
  const data = bootstrap();
  Object.assign(data.shell, {activity: true, settings: false});
  await start(page, {data, chat: (action, body) => {
    if (action === 'activity_ack') {
      const lane = feed.bots.find(item => item.owner === body.owner && item.bot === body.bot && item.since === body.at);
      if (!lane) return {status: 404};
      // Subsequent stream snapshots include the accepted acknowledgement.
      lane.acknowledged = true;
      acked.push(body.bot);
      return {json: {acknowledged: true}};
    }
    return undefined;
  }});
  await page.route('https://app.test/chat/api/activity_stream', route =>
    route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify(feed) + '\n\n'}));
  await page.route('https://app.test/company/activity-view/people', route => route.fulfill({json: {schema: 1, at: now, presence: true,
    rules: {}, update_seconds: 300, people: [{subject: 'm-worker', name: 'Wendy Worker', state: 'idle', last_seen: now - 300},
      {subject: 'm-other', name: 'Olive Other', state: 'offline'}]}}));
  await page.getByRole('navigation', {name: 'Sections'}).getByRole('button', {name: 'Activity'}).click();
  // A phone card speaks of the same 15 min as its heading.
  await expect(page.getByRole('region', {name: 'Olive Other'})).toContainText('No agent activity in the last 15 min.');
  const attention = page.locator('#activity .activity-attention');
  await attention.getByRole('button', {name: 'Acknowledge both'}).click();
  await expect(attention).toHaveCount(0);
  expect(acked).toEqual(['b1', 'b2']);
});

test('ADR 0178 test 12 on a phone: Ask bots (n) opens a checklist of four, and answers stack one row per bot', async ({page}) => {
  await page.setViewportSize(PHONE);
  const {data, thread} = roomsFixture();
  const base = thread([]);
  const names = ['Ledger', 'Research', 'Drafting', 'Docket', 'Tracker'];
  const extra = names.map((name, index) => ({id: `rb${index + 2}`, owner: 'b', bot: `8000000${index}-0000-4000-8000-000000000001`,
    owner_name: 'Bob Builder', name}));
  const question = {id: 'q1', sequence: 1, author_kind: 'member', author: 'alice', author_name: 'Alice Admin', text: 'Compare the caps.', created: 1_800_000_100};
  const answer = (id: string, bot: string, name: string, text: string) => ({id, sequence: 2, author_kind: 'bot', author: bot, author_name: name,
    text, created: 1_800_000_200, reply_to: 'q1', turn: 't' + id});
  const room = {...base, room: {...base.room, bots: [...base.room.bots, ...extra]}, pending: [],
    posts: [question, answer('a1', 'rb2', 'Ledger', 'Birch caps at one times fees.'), answer('a2', 'rb3', 'Research', 'Cedar has no cap.')]};
  const posts: any[] = [];
  await start(page, {data, chat: (action, body) => {
    if (action === 'room_post') { posts.push(body); return {json: {id: 'n' + posts.length, sequence: 9, author_kind: 'member',
      author: 'alice', author_name: 'Alice Admin', text: body.text, created: 1_800_000_400, turns: body.asks}}; }
  }});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(room)}\n\n`}));
  await page.getByRole('navigation', {name: 'Sections'}).getByRole('button', {name: 'Agents'}).click();
  await page.locator('#mobile-navigation [data-room]').first().click();
  const answers = page.getByRole('group', {name: 'Answers to Alice Admin'}).locator('.room-post.bot');
  await expect(answers).toHaveCount(2);
  // The room's facts sit under its name, without who may join.
  await expect(page.locator('.chat-head .room-facts')).toBeVisible();
  await expect(page.locator('.chat-head .room-fact-join')).toBeHidden();
  const [one, two] = await Promise.all([answers.nth(0).boundingBox(), answers.nth(1).boundingBox()]);
  expect(Math.abs(one!.x - two!.x)).toBeLessThan(1);
  expect(two!.y).toBeGreaterThanOrEqual(one!.y + one!.height);
  const composer = page.locator('#room-composer');
  const toggle = composer.getByRole('button', {name: 'Ask agents (0)'});
  await tall(toggle);
  await toggle.click();
  const list = page.locator('#room-ask-list');
  for (const name of ['Ledger', 'Research', 'Drafting', 'Docket'])
    await list.getByRole('checkbox', {name: `${name} (Bob Builder's)`}).click();
  await expect(list.getByRole('checkbox', {name: "Tracker (Bob Builder's)"})).toBeDisabled();
  await expect(list).toContainText('Up to 4 agents a post. Clear one to choose another.');
  await tall(list.locator('.room-ask-option'));
  await noSidewaysScroll(page);
  await page.keyboard.press('Escape');
  await expect(composer.getByRole('button', {name: 'Ask agents (4)'})).toBeVisible();
  await composer.getByLabel('Message to TEST').fill('Which is lower?');
  await composer.getByRole('button', {name: 'Send · ask 4'}).click();
  await expect.poll(() => posts[0]).toMatchObject({text: 'Which is lower?', asks: ['rb2', 'rb3', 'rb4', 'rb5']});
  await noSidewaysScroll(page);
});

test('ADR 0178 test 21 on a phone: a failed run keeps its steps collapsed, and the line is one arrow that carries its tokens', async ({page}) => {
  await page.setViewportSize(PHONE);
  const done = '10000000-0000-4000-8000-0000000000a1';
  const step = {type: 'tool_call', round: 1, name: 'browser_navigate', origin: 'host-observed', text: '{"url":"https://example.com"}'};
  await start(page, {hash: '#conversation=' + conversation, chat: action => {
    if (action === 'history_page') return {json: {next_before: null, turns: [
      {message: '00000000-0000-4000-8000-0000000000a1', cursor: 1, run: done, text: 'Check the site', chunks: ['It is up.'], state: 'completed',
        outcome: 'completed', actions: [step], started_at: 1_800_000_000, finished_at: 1_800_000_042},
      {message: '00000000-0000-4000-8000-0000000000a2', cursor: 2, run: '10000000-0000-4000-8000-0000000000a2', text: 'Check again', chunks: [],
        state: 'retired', outcome: 'incomplete', failure: {message: 'The run stopped.', code: 'host-failure'}, actions: [step],
        started_at: 1_800_000_100, finished_at: 1_800_000_190}]}};
    if (action === 'run_usage') return {json: {schema: 1, runs: {[done]: {rounds: 2, input_tokens: 12000, output_tokens: 400, estimated_micro_usd: 2400, unpriced: false}}}};
    return undefined;
  }});
  const first = page.locator('.chat-turn', {hasText: 'Check the site'});
  await expect(first.locator('.toolchips-header')).toHaveText('1 tool call');
  await expect(first.locator('.toolchips-header')).toHaveAttribute('aria-expanded', 'false');
  await expect(first.locator('.chat-turn-meta')).toContainText('42 s');
  // A failed run's tool calls start collapsed too.
  await expect(page.locator('.chat-turn', {hasText: 'Check again'}).locator('.toolchips-header')).toHaveAttribute('aria-expanded', 'false');
  await noSidewaysScroll(page);
});

test('a phone chat uses its height: no reserved start row, little space under the last answer, and Hidden removes the timeline', async ({page}) => {
  await page.setViewportSize(PHONE);
  await page.addInitScript(() => { if (!localStorage.getItem('platform-timeline-size')) localStorage.setItem('platform-timeline-size', 'hidden'); });
  const long = Array.from({length: 14}, (_, i) => `- Item ${i}: a long line of answer text that wraps on a phone screen`).join('\n');
  const opts = {hash: '#conversation=' + conversation, chat: (action: string) => action === 'history_page' ? {json: {next_before: null, turns: [
    {message: '00000000-0000-4000-8000-0000000000b1', cursor: 1, run: '10000000-0000-4000-8000-0000000000b1', text: 'Summarise my mail',
      chunks: ['Here is the summary.\n\n' + long], state: 'completed', outcome: 'completed', actions: [], started_at: 1_800_000_000, finished_at: 1_800_000_029}]}} : undefined};
  await start(page, opts);
  await expect(page.locator('.chat-turn')).toHaveCount(1);
  const gaps = await page.evaluate(() => {
    const head = document.querySelector('.chat-head')!.getBoundingClientRect(), scroll = document.querySelector('.history-scroll')!.getBoundingClientRect();
    const turn = document.querySelector('.chat-turn')!.getBoundingClientRect();
    return {above: Math.round(scroll.top - head.bottom), below: Math.round(scroll.bottom - turn.bottom)};
  });
  expect(gaps.above).toBeLessThanOrEqual(8);
  expect(gaps.below).toBeLessThanOrEqual(12);
  await expect(page.locator('#timeline')).toHaveCount(0);
  await expect(page.getByRole('button', {name: 'Show timeline'})).toHaveCount(0);
  await noSidewaysScroll(page);
  await page.setViewportSize({width: 320, height: 380});
  const input = page.locator('#chat-text');
  await input.fill('Please review the release notes for open issues.\nSummarize anything that needs follow-up this week.');
  await expect.poll(async () => (await page.locator('.history-scroll').boundingBox())!.height).toBeGreaterThanOrEqual(100);
  await expect(page.locator('#chat-form').getByRole('button', {name: 'Send', exact: true})).toBeInViewport({ratio: 1});
  await input.blur();
});

test('ADR 0178 test 23 on a phone: the composer holds the model picker and the header controls align', async ({page}) => {
  await page.setViewportSize(PHONE);
  await botModels(page, {});
  await page.route('https://app.test/account/apps/api/', route => route.fulfill({json: {
    allowed: true, share_allowed: true, pending: [], stopped: [],
    active: [{id: 'a1', name: 'Public App 1', share: 'company'}, {id: 'a2', name: 'Private App 1', share: 'private'}],
  }}));
  const data = bootstrap() as any;
  data.snapshots.connections = {selected: true, slots: null, history: [], providers: [
    {id: 'example', name: 'Example', kind: 'example', enabled: true, origin: '', operations: [], personal: true, connect: null,
      grants: [{id: 'g1', label: 'work', name: 'work', account: 'a@example.com', status: 'active', offered: true,
        rename: '', revoke: ''}]}]};
  const turns23 = [
    {message: '00000000-0000-4000-8000-0000000000b2', cursor: 1, run: '10000000-0000-4000-8000-0000000000b2', text: 'Check',
      chunks: ['Draft reply'], state: 'unverified', outcome: 'unverified', actions: [], context_percent: 11, started_at: 1_800_000_000, finished_at: 1_800_000_036}];
  await start(page, {data, hash: '#conversation=' + conversation, chat: action =>
    action === 'history_page' ? {json: {turns: turns23, next_before: null}}
      : action === 'stream_page' ? {sse: {turns: turns23, next_before: null}}
      : undefined});
  const [topBox, goToBox] = await Promise.all([
    page.locator('#console-top').boundingBox(),
    page.locator('#console-top #go-to').boundingBox(),
  ]);
  expect(topBox!.height).toBeGreaterThanOrEqual(50);
  expect(goToBox!.y).toBeGreaterThan(topBox!.y);
  expect(goToBox!.y + goToBox!.height).toBeLessThan(topBox!.y + topBox!.height);
  await page.locator('#status-pills .status-pill.reach').click();
  const reachBox = (await page.locator('#status-reach-list').boundingBox())!;
  expect(reachBox.width).toBeGreaterThanOrEqual(180);
  expect(reachBox.x + reachBox.width).toBeLessThanOrEqual(PHONE.width);
  await page.locator('#status-pills .status-pill.reach').click();
  await page.locator('#status-pills .status-pill.context-meter').click();
  const ctxCard = (await page.locator('.context-meter-card').boundingBox())!;
  expect(ctxCard.y).toBeGreaterThanOrEqual(topBox!.y + topBox!.height);
  await page.locator('.context-meter-min-icon').click();
  await expect(page.locator('.chat-head .status-pill.model')).toHaveCount(0);
  await expect(page.locator('.composer-line-picker .status-pill.model')).toHaveCount(0);
  const runStrip = page.locator('.chat-head .run-strip');
  await expect(runStrip).toBeVisible();
  await expect(page.locator('.chat-head #reset-bot-context')).toHaveCount(0);
  const panelBtn = page.locator('.chat-head #show-panel');
  await tall(panelBtn);
  const layout = await Promise.all([runStrip.boundingBox(), panelBtn.boundingBox()]);
  expect(layout[0]!.height).toBeLessThan(40);
  expect(Math.abs(layout[0]!.y - layout[1]!.y)).toBeLessThanOrEqual(24);
  await page.evaluate(() => document.dispatchEvent(new CustomEvent('platform:run-strip', {
    detail: {run: '10000000-0000-4000-8000-0000000000b2', state: 'done', started_at: 1_800_000_000, finished_at: 1_800_000_036, calls: 0},
  })));
  // The idle strip drops the time of the run, which changes the header.
  await expect(runStrip).not.toContainText('0:36');
  const [headBox, botBox, idleStripBox, navBox] = await Promise.all([
    page.locator('.chat-head').boundingBox(),
    page.locator('#chat-bot-line').boundingBox(),
    runStrip.boundingBox(),
    page.locator('#open-navigation').boundingBox(),
  ]);
  expect(headBox!.height).toBeLessThanOrEqual(58);
  expect(Math.abs(botBox!.y - idleStripBox!.y)).toBeLessThan(14);
  expect(Math.abs((botBox!.y + botBox!.height / 2) - (navBox!.y + navBox!.height / 2))).toBeLessThanOrEqual(4);
  const model = page.locator('.promptbar-model-btn');
  await expect(model).toHaveText('Sonnet');
  // The press scale eases only when the button's own transition names transform.
  await expect(model).toHaveCSS('transition-property', /transform/);
  await model.click();
  await expect(page.getByRole('listbox', {name: 'Choose a model'})).toBeInViewport();
  // The row highlight follows the arrow keys at once.
  await expect(page.locator('.promptbar-glide')).toHaveCSS('transition-duration', '0s');
  await noSidewaysScroll(page);
});

test('the rail dot shows a running turn and the panel shows what activity viewers see', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const otherBot = '30000000-0000-4000-8000-000000000002';
  const data = bootstrap() as any;
  data.shell.activity_notice = {presence: true, retention_days: 7, shared: ['Whether you are active', 'Tool names'], not_shared: ['Your messages', 'Files']};
  await start(page, {data, hash: '#conversation=' + conversation, chat: action => {
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: otherBot, name: 'Contract review'}]};
    if (action === 'history_page') return {json: {next_before: null, turns: [
      {message: '00000000-0000-4000-8000-0000000000c1', cursor: 1, run: '10000000-0000-4000-8000-0000000000c1', text: 'Check the site',
        chunks: [], state: 'admitted', outcome: 'incomplete', started_at: Date.now() / 1000 - 5}]}};
    return undefined;
  }});
  await expect(page.locator(`#bot-list [data-bot="${bot}"] .bot-state-dot`)).toHaveClass(/running/);
  await expect(page.locator(`#bot-list [data-bot="${otherBot}"] .bot-state-dot`)).toHaveClass(/idle/);
  // The owner (2026-10-19): the list of what activity viewers see is in the Account menu, not the bot panel.
  await expect(page.getByRole('region', {name: 'What activity viewers see'})).toHaveCount(0);
  // A running bot's rail dot pulses, as in the design.
  await expect(page.locator(`#bot-list [data-bot="${bot}"] .bot-state-dot`)).toHaveCSS('animation-name', 'v2-ring');
  // The owner (2026-11-02): the panel's Computer header keeps its caption.
  await expect(page.locator('#panel #open-settings')).toHaveCount(0);
  await expect(page.locator('.panel-top .cap:visible')).toHaveText('Computer');
  await openAccount(page);
  await page.locator('#account-row-privacy').click();
  await expect(page.locator('#account-activity-notice')).toContainText('Whether you are active');
});

test('the chat shows run details and stops the turn from the composer or Escape', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await page.clock.install({time: new Date('2026-10-18T12:00:30Z')});
  const started = Date.parse('2026-10-18T12:00:00Z') / 1000;
  const run = '10000000-0000-4000-8000-0000000000d1';
  const cancels: unknown[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'cancel') { cancels.push(body.run); return {json: {}}; }
    if (action === 'history_page') return {json: {next_before: null, turns: [
      {message: '00000000-0000-4000-8000-0000000000d0', cursor: 1, run: '10000000-0000-4000-8000-0000000000d0', text: 'First question',
        chunks: ['First answer.'], state: 'retired', outcome: 'completed', started_at: started - 600, finished_at: started - 540, actions: []},
      {message: '00000000-0000-4000-8000-0000000000d1', cursor: 2, run, text: 'Summarize my mail',
        chunks: [], state: 'admitted', outcome: 'incomplete', started_at: started,
        actions: [{type: 'tool_call', round: 1, name: 'connector.mail.search', origin: 'host-observed', text: '{}'},
          {type: 'tool_call', round: 2, name: 'connector.mail.read', origin: 'host-observed', text: '{}'}]}]}};
    return undefined;
  }});
  const done = page.locator('.chat-turn', {hasText: 'First question'});
  // The log times are in the member's reported zone (Europe/London in the bootstrap), as ADR 0178 test 28 requires.
  const clock = (seconds: number) => new Date(seconds * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: 'Europe/London'});
  // The owner (2026-10-23): a line above the member's part names them and the time. The owner (2026-11-16): the
  // agent's answer has no such line; its article name keeps the agent and the time, and the answer starts under the prompt.
  // The owner (2026-11-17): the prompt line has no time either; it is under the answer's arrow, shown when opened.
  await expect(done.locator('.log-row.you .log-who')).toHaveText('You');
  await expect(done.getByRole('article', {name: `You, ${clock(started - 600)}`})).toHaveCount(1);
  await expect(done.locator('.chat-turn-meta')).toContainText(clock(started - 600));
  await expect(done.locator('.log-row.bot .log-who')).toHaveCount(0);
  await expect(done.locator('.log-row.bot')).toHaveAttribute('aria-label', /, \d\d:\d\d$/);
  const geometry = await done.evaluate(turn => {
    const prompt = turn.querySelector('.log-row.you')!.getBoundingClientRect();
    const answer = turn.querySelector('.chat-answer')!;
    return {gap: Math.round(answer.getBoundingClientRect().top - prompt.bottom) <= 12, bubble: getComputedStyle(answer).backgroundColor};
  });
  // Dark renders borderless assistant prose directly on #000000; other schemes keep a tinted bubble.
  expect(geometry.gap).toBe(true);
  expect(geometry.bubble).toBe('rgba(0, 0, 0, 0)');
  const running = page.locator('.chat-turn', {hasText: 'Summarize my mail'});
  await expect(running.getByRole('progressbar', {name: 'Working'})).toBeVisible();
  // The owner (2026-10-21): the live detail is collapsed by default inside Steps; redundant Now/step lines are removed.
  await expect(running.locator('.run-box-live .chat-live-action')).toHaveCount(0);
  await expect(running.locator('.run-box .run-box-step')).toHaveCount(0);
  await running.locator('.chat-activity > summary').click();
  await expect(running.locator('.chat-activity')).toHaveAttribute('open', '');
  const strip = page.getByLabel('Latest run');
  await expect(strip.locator('.run-strip-state')).toHaveText('RUNNING');
  await expect(strip.locator('.run-strip-dot')).toHaveCSS('animation-name', 'v2-ring');
  await expect(strip.locator('.run-strip-clock')).toHaveText(/^\d+:\d\d$/);
  await strip.getByRole('button', {name: 'Run details'}).click();
  await expect(page.getByRole('dialog', {name: 'Run details'})).toContainText('Tool calls2');
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog', {name: 'Run details'})).toHaveCount(0);
  await expect(page.locator('#chat-form .composer-caption')).toHaveCount(0);
  // Esc inside the message field never stops a run; outside it, it does.
  await page.locator('#chat-text').press('Escape');
  await page.waitForTimeout(200);
  expect(cancels).toEqual([]);
  await page.locator('#chat-history').click({position: {x: 5, y: 5}});
  await page.keyboard.press('Escape');
  await expect.poll(() => cancels).toEqual([run]);
  await expect(page.getByRole('button', {name: 'Stop', exact: true})).toHaveCount(1);
  await page.locator('#chat-composer').getByRole('button', {name: 'Stop', exact: true}).click();
  await expect.poll(() => cancels).toEqual([run, run]);
});

test('the answer line names the model of a run, the header strip shows the run only, and an older run shows no model', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const own = '10000000-0000-4000-8000-0000000000c1', platform = '10000000-0000-4000-8000-0000000000c2', old = '10000000-0000-4000-8000-0000000000c3';
  // docs/editions.md decision 2g: a Community run of a model without a company price has tokens and no cost.
  const community = '10000000-0000-4000-8000-0000000000c4';
  const turn = (index: number, run: string, text: string) => ({message: `00000000-0000-4000-8000-0000000000c${index}`, cursor: index, run, text,
    chunks: ['Done.'], state: 'retired', outcome: 'completed', actions: [{type: 'tool_call', round: 1, name: 'connector.mail.read', origin: 'host-observed', text: '{}'}],
    started_at: 1_800_000_000 + index * 100, finished_at: 1_800_000_004 + index * 100});
  await start(page, {hash: '#conversation=' + conversation, chat: action => {
    if (action === 'history_page') return {json: {next_before: null, turns: [turn(1, old, 'Older question'), turn(2, platform, 'Platform question'), turn(3, own, 'Own key question'), turn(4, community, 'Community question')]}};
    if (action === 'run_usage') return {json: {schema: 1, runs: {
      [own]: {rounds: 1, input_tokens: 900, output_tokens: 100, estimated_micro_usd: 300, unpriced: false,
        models: [{model: 'claude-sonnet-5', label: 'Sales Claude', revision: 3, effort: 'high'}], key_source: 'company'},
      [platform]: {rounds: 1, input_tokens: 900, output_tokens: 100, estimated_micro_usd: 300, unpriced: false,
        models: [{model: 'qwen3.8-flash-next', label: 'qwen3.8-flash-next', revision: null}], key_source: 'platform'},
      [old]: {rounds: 1, input_tokens: 900, output_tokens: 100, estimated_micro_usd: 300, unpriced: false},
      [community]: {rounds: 1, input_tokens: 900, output_tokens: 100,
        models: [{model: 'qwen3.8-flash-next', label: 'qwen3.8-flash-next', revision: null, effort: null}]}}}};
    return undefined;
  }});
  // The answer line stays concise (no per-turn token/cost/model clutter); Run details holds the run's tokens and model.
  for (const text of ['Own key question', 'Platform question', 'Older question', 'Community question']) {
    await expect(page.locator('.chat-turn', {hasText: text}).locator('.toolchips-header')).toHaveText('1 tool call');
    await expect(page.locator('.chat-turn', {hasText: text}).locator('.chat-turn-meta')).toContainText('4 s');
  }
  // The header shows the latest run only: its state, clock and cost; Run details has its calls and tokens.
  const strip = page.getByLabel('Latest run');
  // The owner (2026-11-02): the header shows no cost; Run details has it, and no cost row for a run with no price.
  await expect(strip).toHaveText(/^ⓘ$/);
  await strip.getByRole('button', {name: 'Run details'}).click();
  await expect(page.getByRole('dialog', {name: 'Run details'})).toContainText('Output tokens100');
  await expect(page.getByRole('dialog', {name: 'Run details'})).not.toContainText('Estimated cost');
  // Tokens and no cost row, and no stuck Loading….
  await expect(page.getByRole('dialog', {name: 'Run details'})).toContainText('Tokens1000 tokens');
  await expect(page.getByRole('dialog', {name: 'Run details'})).not.toContainText('Loading');
  await page.keyboard.press('Escape');
  await expect(strip).not.toContainText('Sales Claude');
  await expect(page.locator('body')).not.toContainText('company’s key');
  await expect(page.locator('body')).not.toContainText('Platform key');
  await expect(page.locator('body')).not.toContainText('claude-sonnet-5');
});

test('a split layout keeps the icon strip, hides the context panel and opens them on demand', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const {chat, files} = timelineFixture();
  await start(page, {hash: `#conversation=${conversation}&pane=file%3Aout%2Fplan.md`, chat});
  await files(page);
  await expect(page.getByRole('article', {name: 'Pane: out/plan.md'})).toContainText('step two');
  const rail = page.locator('#navigation-rail'), agentsButton = rail.getByRole('button', {name: 'Agents', exact: true});
  await expect(agentsButton).toBeVisible();
  await expect(rail.getByRole('button', {name: 'Search agents', exact: true})).toBeHidden();
  await expect(page.locator('#open-navigation')).toBeHidden();
  const railBox = (await rail.boundingBox())!, top0 = (await page.locator('#console-top').boundingBox())!;
  expect(railBox.width).toBeLessThanOrEqual(48);
  // Owner, 2026-11-14: with a mouse split panes have no top bar; the account sits in the rail footer,
  // only as wide as the strip, and the product mark and Go to head the strip, as without panes.
  expect(top0.y + top0.height).toBe(900);
  expect(top0.width).toBeLessThanOrEqual(56);
  await expect(page.locator('#console-top .account-details')).toBeHidden();
  const mark = (await page.locator('#console-top .console-product').boundingBox())!, goTo = (await page.locator('#console-top .go-to').boundingBox())!;
  expect(mark.y).toBe(0);
  expect((await rail.locator('.rail-strip > *').first().boundingBox())!.y).toBeGreaterThanOrEqual(goTo.y + goTo.height - 1);
  // The chat header hides and the agent floats over the chat, as without panes.
  await expect(page.locator('.chat-head')).toBeHidden();
  await expect(page.locator('.agent-float')).toBeVisible();
  await expect(page.locator('.app > .panel')).toBeHidden();
  const chatBox = (await page.locator('#overview').boundingBox())!;
  expect(chatBox.width).toBeGreaterThan(600);
  expect(chatBox.x).toBeGreaterThanOrEqual(railBox.x + railBox.width - 1);
  const float = (await page.locator('.agent-float').boundingBox())!;
  expect(float.x).toBeGreaterThanOrEqual(chatBox.x);
  expect(float.x + float.width).toBeLessThanOrEqual(chatBox.x + chatBox.width);
  // Open the Computer panel from its chip in the float; Agent settings opens from the pill.
  await page.locator('#computer-chip').click();
  const panel = (await page.locator('.app > .panel').boundingBox())!;
  expect(panel.y).toBeGreaterThanOrEqual(0);
  expect(panel.x + panel.width).toBeLessThanOrEqual(1440);
  const hide = page.getByRole('button', {name: 'Hide panel'});
  await expect(hide).toHaveAccessibleName('Hide panel');
  expect(await page.locator('.panel-top').evaluate(element => getComputedStyle(element).position)).toBe('sticky');
  const topBox = (await page.locator('#panel .panel-top').boundingBox())!, arrow = (await hide.boundingBox())!;
  expect(Math.abs(arrow.y + arrow.height / 2 - (topBox.y + topBox.height / 2))).toBeLessThan(3);
  const hideBox = (await hide.boundingBox())!;
  expect(hideBox.x + hideBox.width).toBeLessThanOrEqual(1440);
  await hide.hover();
  expect(await hide.evaluate(element => getComputedStyle(element).color)).not.toBe(await hide.evaluate(element => getComputedStyle(element).backgroundColor));
  if (process.env.LAYOUT_PROOF_DIR) await page.locator('.panel-top').screenshot({path: resolve(process.env.LAYOUT_PROOF_DIR, 'panel-hide.png')});
  await page.locator('#collapse-panel').click();
  await expect(page.locator('.app > .panel')).toBeHidden();
  // Clicking a view icon in the strip opens it over the panes here; clicking it again, #rail-close-button, or Esc closes it.
  await agentsButton.click();
  await expect(rail.locator('#bot-search-action')).toBeVisible();
  expect((await page.locator('#overview').boundingBox())!.x).toBe(chatBox.x);
  await page.keyboard.press('Escape');
  await expect(rail.locator('#bot-search-action')).toBeHidden();
  await page.keyboard.press('Control+\\');
  await expect(rail.locator('#bot-search-action')).toBeVisible();
  await page.locator('#rail-close-button').click();
  await expect(rail.locator('#bot-search-action')).toBeHidden();
  expect(await page.evaluate(() => localStorage.getItem('ap.rail.list'))).toBeNull();
});

test.describe('#1092 split panes on a touch screen', () => {
test.use({hasTouch: true});
test('Your computer in a Split pane keeps the panes beside the chat and the screen over its pane', async ({page}) => {
  await page.setViewportSize({width: 1560, height: 790});
  await start(page, {hash: `#conversation=${conversation}&pane=desktop&pane=empty`});
  expect(await page.evaluate(query => matchMedia(query).matches, FINE_HOVER_QUERY)).toBe(false);
  expect((await page.locator('#console-top').boundingBox())!.y).toBe(0);
  await expect(page.locator('.agent-float')).toBeHidden();
  await expect(page.locator('#screen')).toHaveClass(/in-pane/);
  const chat = (await page.locator('#overview').boundingBox())!;
  const panes = page.locator('#panes .pane');
  await expect(panes).toHaveCount(2);
  for (const pane of await panes.all()) {
    const box = (await pane.boundingBox())!;
    expect(box.x).toBeGreaterThan(chat.x + chat.width - 1);
    expect(Math.abs(box.y - chat.y)).toBeLessThan(2);
    expect(box.y + box.height).toBeLessThanOrEqual(790);
  }
  await expect(page.locator('#panel .panel-top')).toBeHidden();
  const [screen, place] = await Promise.all([page.locator('#screen').boundingBox(), page.locator('.pane-desktop-place').boundingBox()]);
  for (const key of ['x', 'y', 'width', 'height'] as const) expect(Math.abs(screen![key] - place![key])).toBeLessThan(2);
  expect(screen!.width).toBeGreaterThan(400);
  // The bot's name and Agent settings do not overlap in the narrow chat column.
  const [name, settings] = await Promise.all([page.locator('#chat-bot-line').boundingBox(), page.locator('#show-panel').boundingBox()]);
  expect(name!.x + name!.width <= settings!.x || name!.y + name!.height <= settings!.y).toBe(true);
  // Agent settings opens as a modal overlay while desktop stays in the split pane, and the panes keep their place.
  await page.locator('#show-panel').click();
  await expect(page.locator('#agent-settings')).toBeVisible();
  expect(Math.abs((await panes.first().boundingBox())!.y - chat.y)).toBeLessThan(2);
});
});

test('Files makes no runtime request when desktop authorization fails', async ({page}) => {
  let calls = 0, authorizations = 0;
  await page.route('**/workspace/files/**', route => {calls++; return route.fulfill({status: 403});});
  // The shell answers 503: An internal issue, a down host is not a refusal. The page says so and tries again by itself.
  await start(page, {hash: '#pane=files'});
  const alert = page.locator('#rail-files').getByRole('alert');
  await expect(alert).toContainText('Your computer is not available right now.');
  await expect(alert).not.toContainText('could not be authorized');
  await page.route('https://app.test/desktop/authorize', route => {authorizations++; return route.fulfill({status: 503, json: {}});});
  await expect.poll(() => authorizations, {timeout: 10000}).toBeGreaterThan(0);
  await expect(page.locator('#computer-chip')).toHaveAttribute('title', /Your computer is not available right now/);
  expect(calls).toBe(0);
});

const detailRun = '10000000-0000-4000-8000-0000000000d1';

const detailPage = {next_before: null, turns: [{message: '00000000-0000-4000-8000-0000000000d1', cursor: 1, run: detailRun, text: 'what is your name?',
  chunks: ['I am Assistant.'], state: 'retired', outcome: 'completed', started_at: 1_800_000_000, finished_at: 1_800_000_102,
  actions: Array.from({length: 10}, (_, index) => ({type: 'tool_call', round: index + 1, name: 'connector.mail.search', origin: 'host-observed', text: '{}'}))}]};

async function startDetailedRun(page: Page, data: unknown = bootstrap(),
  models: {model: string; label: string; revision: number}[] = [{model: 'qwen', label: 'Qwen', revision: 1}]) {
  await start(page, {data, hash: '#conversation=' + conversation, chat: action => {
    if (action === 'history_page') return {json: detailPage};
    if (action === 'conversations') return {json: [{conversation, bot, turns: 1, updated: 1, title: 'what is your name?', renamed: false}]};
    if (action === 'run_usage') return {json: {schema: 1, runs: {[detailRun]: {rounds: 11, input_tokens: 220000, output_tokens: 9600,
      estimated_micro_usd: 10000, unpriced: false, models}}}};
    return undefined;
  }});
  await page.route('https://app.test/chat/api/stream_page', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(detailPage)}\n\n`}));
}

for (const [width, panel] of [[1440, true], [390, false]] as const) {
  test(`the chat header is short when healthy at ${width}px${panel ? ' with the panel shown' : ''}: no status, no Layout label, and no cost`, async ({page}) => {
    await page.setViewportSize({width, height: 900});
    await startDetailedRun(page);
    const status = page.locator('#chat-status');
    await expect(status).toHaveText('Up to date');
    // The healthy text stays in the live region for a screen reader, but takes no room on screen.
    await expect(status).toHaveAttribute('role', 'status');
    await expect(status).toHaveAttribute('data-normal', 'true');
    if (panel && await page.locator('#show-panel').isVisible()) await page.locator('#show-panel').click();
    const head = page.locator('.chat-head');
    if (width > 700) {
      // The owner (2026-11-03): a healthy chat on a wide screen hides its header. The float names the agent and holds
      // no Layout button (owner, 2026-11-07), and the composer line keeps Run details; the cost and the counts stay in Run details.
      await expect(head).toBeHidden();
      const float = page.locator('.agent-float');
      await expect(float.locator('#agent-pill')).toHaveAccessibleName('Assistant: agent settings');
      await expect(float.getByRole('button', {name: /^Layout/})).toHaveCount(0);
      await expect(float.getByRole('tab')).toHaveCount(0);
      await expect(float.getByRole('button', {name: 'Copy link'})).toHaveCount(0);
      await expect(float.getByRole('button', {name: 'Run details'})).toBeVisible();
      for (const word of ['calls', 'tokens', '$']) await expect(float).not.toContainText(word);
    } else {
      expect((await status.boundingBox())!.width).toBeLessThanOrEqual(1);
      const headText = await head.evaluate(element => (element as HTMLElement).innerText);
      expect(headText).not.toMatch(/layout|\b(Single|Split|Debug)\b/i);
      const strip = page.getByLabel('Latest run');
      // The owner (2026-11-02): a finished run shows no state or clock; Run details has them.
      await expect(strip.locator('.run-strip-state, .run-strip-clock')).toHaveCount(0);
      await expect(strip.locator('.run-strip-cost')).toHaveCount(0);
      await expect(strip).not.toContainText('calls');
      await expect(strip).not.toContainText('tokens');
      await expect(strip.getByRole('button', {name: 'Run details'})).toBeVisible();
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    if (process.env.HEADER_SHOTS) await page.screenshot({path: `${process.env.HEADER_SHOTS}/healthy-${width}${panel ? '-panel' : ''}.png`, clip: {x: 0, y: 0, width, height: 170}});
  });
}

test('Run details opens from the composer line with the calls, tokens, cost and model, and closes with Escape or an outside click', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  let renamed = false;
  await page.route('https://app.test/account/model/api/**', route => {
    if (!renamed) return route.fulfill({status: 404, json: {}});
    const picker = modelPicker(bot, 'endpoint:qwen', 'endpoint:qwen');
    return route.fulfill({json: {
      ...picker,
      current_label: 'Qwen Display', current_registration_label: 'Qwen',
      choices: picker.choices.map(item =>
        item['key'] === 'endpoint:qwen'
          ? {...item, name: 'Qwen Display', registration_label: 'Qwen'}
          : item),
    }});
  });
  await startDetailedRun(page);
  // A finished run's header hides on a wide screen, so the agent float holds its Run details.
  const info = page.locator('.agent-float').getByRole('button', {name: 'Run details'});
  await expect(info).toHaveAttribute('aria-expanded', 'false');
  await info.click();
  const details = page.getByRole('dialog', {name: 'Run details'});
  await expect(details).toBeVisible();
  await expect(details).toBeFocused();
  await expect(info).toHaveAttribute('aria-expanded', 'true');
  await expect(details.locator('dl > div')).toHaveText(['StateDone', 'Duration1 min 42 s', 'Model calls11', 'Tool calls10', 'Tokens229.6k tokens',
    'Input tokens220,000', 'Output tokens9,600', 'Estimated cost$0.01', 'ModelQwen', /^Started/, /^Finished/]);
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    for (const part of ['dt', 'dd', '.run-details-title'])
      expect(await contrast(details.locator(part).first()), `${theme} ${part}`).toBeGreaterThanOrEqual(4.5);
  }
  await page.keyboard.press('Escape');
  await expect(details).toHaveCount(0);
  await expect(info).toBeFocused();
  // The keyboard opens it again; a click outside closes it.
  await page.keyboard.press('Enter');
  await expect(details).toBeVisible();
  await page.locator('#chat-history').click({position: {x: 5, y: 5}});
  await expect(details).toHaveCount(0);
  // Renamed endpoints resolve their display name while unmapped recorded labels stay unchanged.
  renamed = true;
  await page.unroute('https://app.test/**');
  await page.unroute('https://app.test/chat/api/stream_page');
  await page.goto('about:blank');
  await startDetailedRun(page, bootstrap(), [
    {model: 'qwen', label: 'Qwen', revision: 1},
    {model: 'legacy', label: 'Legacy Label', revision: 1},
  ]);
  await page.locator('.agent-float').getByRole('button', {name: 'Run details'}).click();
  await expect(page.getByRole('dialog', {name: 'Run details'}).locator('dl > div').filter({has: page.locator('dt', {hasText: /^Model$/})}))
    .toHaveText(['ModelQwen Display + Legacy Label']);
});

test('Run details fits a phone screen and Simple mode keeps the short run line', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  await startDetailedRun(page, simpleBootstrap());
  await expect(page.locator('html')).toHaveAttribute('data-interface-mode', 'simple');
  await expect(page.locator('#chat-status')).toHaveText('Up to date');
  expect((await page.locator('#chat-status').boundingBox())!.width).toBeLessThanOrEqual(1);
  const strip = page.getByLabel('Latest run');
  await expect(strip.locator('.run-strip-clock')).toHaveCount(0);
  await expect(strip.locator('.run-strip-cost')).toHaveCount(0);
  await strip.getByRole('button', {name: 'Run details'}).click();
  const details = page.getByRole('dialog', {name: 'Run details'});
  await expect(details).toContainText('Tool calls10');
  const box = (await details.boundingBox())!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(390);
  await page.keyboard.press('Escape');
  await expect(details).toHaveCount(0);
  // The owner (2026-11-02): on a wide screen an idle Simple chat has no header and meets every edge.
  // The owner (2026-11-03): the account button shows its round initial.
  await page.setViewportSize({width: 1440, height: 1000});
  await expect(page.locator('.chat-head')).toBeHidden();
  await expect(page.locator('#account-button .avatar')).toBeVisible();
  // Measured once the layout settles after the resize.
  await expect.poll(() => page.locator('#account-button .avatar').evaluate(element => {
    const box = element.getBoundingClientRect();
    return Math.abs(box.width - box.height) < 1 && parseFloat(getComputedStyle(element).borderRadius) >= box.width / 2;
  })).toBe(true);
  await expect.poll(async () => {
    const f = (await page.locator('#overview').boundingBox())!, r = (await page.locator('#navigation-rail').boundingBox())!;
    return [Math.round(1440 - (f.x + f.width)), Math.round(r.y + r.height - (f.y + f.height)), Math.round(f.y - r.y)];
  }).toEqual([0, 0, 0]);
  const frame = (await page.locator('#overview').boundingBox())!, rail = (await page.locator('#navigation-rail').boundingBox())!;
  // The owner (2026-11-02): no top bar; the account and the computer chip sit in the rail's footer, and the chat starts at the top.
  const footer = (await page.locator('#console-top').boundingBox())!;
  expect([frame.y, footer.x, Math.round(footer.y + footer.height), footer.width]).toEqual([0, 0, 1000, rail.x + rail.width]);
  await expect(page.locator('#console-top #account-button')).toBeInViewport();
  // The owner (2026-11-02): the idle chat shows the agent pill at its top, and the pill opens the Agent settings modal.
  const pill = page.locator('#agent-pill');
  await expect(pill).toBeVisible();
  expect((await pill.boundingBox())!.y).toBeLessThan(frame.y + 20);
  await pill.click();
  await expect(page.locator('#agent-settings')).toBeVisible();
  await expect(page.getByRole('tab', {name: 'Edit agent'})).toHaveAttribute('aria-selected', 'true');
  // A second click on the pill (or Escape) closes the modal.
  await expect(pill).toHaveAttribute('aria-expanded', 'true');
  await page.keyboard.press('Escape');
  await expect(page.locator('#agent-settings')).toBeHidden();
  await expect(pill).toHaveAttribute('aria-expanded', 'false');
  // The owner (2026-11-02): the account sits at the footer's left; the computer chip is an icon in the agent's float.
  expect((await page.locator('#console-top #account-button').boundingBox())!.x).toBeLessThan(footer.x + 16);
  // The owner (2026-11-03): in the rail's footer the account menu opens upward and stays in the window.
  await page.locator('#account-button').click();
  const accountMenu = (await page.locator('#account-menu').boundingBox())!, accountButton = (await page.locator('#account-button').boundingBox())!;
  expect(accountMenu.y + accountMenu.height).toBeLessThanOrEqual(accountButton.y + 1);
  expect(accountMenu.y).toBeGreaterThanOrEqual(0);
  await page.keyboard.press('Escape');
  await expect(page.locator('#console-top #computer-chip')).toHaveCount(0);
  const chip = page.locator('.agent-float #computer-chip');
  if (await chip.count()) {
    await expect(chip.locator('.computer-chip-text')).toBeHidden();
    expect(Math.abs((await chip.boundingBox())!.y - (await pill.boundingBox())!.y)).toBeLessThan(12);
  }
  expect(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--banner-h'))).toBe('0px');
  // Without the header, the agent float keeps Run details, and the popover opens inside the window.
  await expect(page.locator('#status-pills')).toBeHidden();
  await page.locator('.agent-float').getByRole('button', {name: 'Run details'}).click();
  await expect(page.getByRole('dialog', {name: 'Run details'})).toContainText('Tool calls10');
});

test('the chat status shows above the composer, with its tone, only while the chat is not healthy', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  // The default stream answers 503: the chat waits for a free connection.
  await start(page, {hash: '#conversation=' + conversation});
  const status = page.locator('#chat-status');
  await expect(status).toHaveText('Waiting for a free connection…');
  await expect(status).toHaveAttribute('data-tone', 'busy');
  // The owner (2026-11-03): the wide header stays hidden; the notices line above the composer mirrors the status.
  await expect(page.locator('.chat-head')).toBeHidden();
  const notice = page.locator('.chat-notices .chat-notice');
  await expect(notice).toHaveText('Waiting for a free connection…');
  await expect(notice).toHaveAttribute('data-tone', 'busy');
  await expect(notice).toHaveAttribute('role', 'status');
  expect((await notice.boundingBox())!.width).toBeGreaterThan(100);
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    expect(await contrast(notice), `${theme} busy`).toBeGreaterThanOrEqual(4.5);
  }
  // A room writes its own texts; they are classified the same way.
  await page.evaluate(() => { document.getElementById('chat-status')!.textContent = 'You are no longer in this room.'; });
  await expect(status).toHaveAttribute('data-tone', 'error');
  await expect(status).toHaveAttribute('data-normal', 'false');
  await expect(notice).toHaveText('You are no longer in this room.');
  await expect(notice).toHaveAttribute('data-tone', 'error');
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    expect(await contrast(notice), `${theme} error`).toBeGreaterThanOrEqual(4.5);
  }
  await page.evaluate(() => { document.getElementById('chat-status')!.textContent = 'Live'; });
  await expect(status).toHaveAttribute('data-normal', 'true');
  await expect(notice).toHaveCount(0);
  await expect(page.locator('.agent-float #agent-pill')).toBeVisible();
});

const CHIP_SHOTS = process.env.COMPUTER_CHIP_SHOTS;

async function chipShot(page: Page, name: string, clip = true) {
  if (!CHIP_SHOTS) return;
  if (!clip) { await page.screenshot({path: `${CHIP_SHOTS}/${name}.png`}); return; }
  const box = (await page.locator('#console-top').boundingBox())!;
  await page.screenshot({path: `${CHIP_SHOTS}/${name}.png`, clip: {x: box.x + box.width / 2, y: 0, width: box.width / 2, height: box.height + 120}});
}

async function chipPage(page: Page, status: any, {startStatus = 202, data = bootstrap() as unknown, hash = '#conversation=' + conversation} = {}) {
  const counts = {status: 0, start: 0};
  await page.route('https://app.test/workspace/files/status', route => { counts.status += 1; return route.fulfill({json: status}); });
  await page.route('https://app.test/workspace/files/start', route => { counts.start += 1; return route.fulfill({status: startStatus, json: status}); });
  await start(page, {files: true, data, hash});
  return counts;
}

async function stepUntil(page: Page, read: () => unknown, expected: unknown) {
  for (let step = 0; step < 200; step++) {
    // Each step waits for the page's status reads in flight, so the page clock never runs ahead of an answer.
    await expect.poll(() => page.evaluate(() => (window as any).statusReads ?? 0)).toBe(0);
    if (await read() === expected) return;
    await page.clock.runFor(1_000);
  }
  expect(await read()).toBe(expected);
}

async function countStatusReads(page: Page) {
  await page.addInitScript(() => {
    const original = window.fetch.bind(window);
    (window as any).statusReads = 0;
    window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
      if (!String(input instanceof Request ? input.url : input).includes('/workspace/files/status')) return original(input, init);
      (window as any).statusReads += 1;
      return original(input, init).then(async response => { await response.clone().text().catch(() => ''); return response; })
        .finally(() => { (window as any).statusReads -= 1; });
    };
  });
}

async function recheckChip(page: Page) {
  await page.clock.runFor(5_100);
  await page.evaluate(() => document.body.classList.add('room-open'));
  await expect(page.locator('#computer-chip')).toBeHidden();
  await page.evaluate(() => document.body.classList.remove('room-open'));
}

test('the computer chip in the agent float names each computer state with an icon, a short word, and an accessible name', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await page.clock.install();
  const status = {...onStatus} as any;
  await chipPage(page, status);
  const chip = page.locator('#computer-chip');
  await expect(chip).toHaveAttribute('data-state', 'on');
  await expect(chip.locator('.computer-chip-icon svg')).toBeVisible();
  await expect(chip.locator('.computer-chip-text')).toHaveText('On');
  await expect(chip.locator('.computer-chip-text')).toHaveCSS('text-transform', 'uppercase');
  await expect(chip).toHaveAttribute('aria-label', 'Computer: on. Open computer');
  await expect(chip).toHaveAttribute('title', 'Your computer is on. Select to open it.');
  await expect(page.locator('.computer-chip-place [role=status]')).toHaveText('Computer on.');
  // The owner (2026-11-03): it rides at the end of the agent float; the rail footer holds the live indicator.
  expect(await page.locator('.agent-float').evaluate(float => float.lastElementChild!.className)).toBe('computer-chip-place');
  await expect(page.locator('#console-top #computer-chip')).toHaveCount(0);
  await chipShot(page, 'desktop-on');

  Object.assign(status, offStatus());
  await recheckChip(page);
  await expect(chip).toHaveAttribute('data-state', 'off');
  await expect(chip.locator('.computer-chip-icon svg')).toBeVisible();
  await expect(chip.locator('.computer-chip-text')).toHaveText('Off');
  await expect(chip).toHaveAttribute('aria-label', 'Computer: off. Start computer');
  await expect(page.locator('.computer-chip-place [role=status]')).toHaveText('Computer off.');
  await chipShot(page, 'desktop-off');

  Object.assign(status, {state: 'unavailable', generation: null});
  await recheckChip(page);
  await expect(chip).toHaveAttribute('data-state', 'unavailable');
  await expect(chip.locator('.computer-chip-icon svg')).toBeVisible();
  await expect(chip.locator('.computer-chip-text')).toHaveText('Unavailable');
  await expect(chip).toHaveAttribute('title', 'The state of your computer cannot be read now.');
  await expect(chip).toHaveAttribute('aria-label', 'Computer: unavailable. The state of your computer cannot be read now. Open computer');
  await chipShot(page, 'desktop-unavailable');

  // The first system image is only stored; a new one after a start tells the member once.
  const updated = page.locator('.computer-updated[role=note]');
  Object.assign(status, onStatus, {image: '0123456789abcdef'});
  await recheckChip(page);
  await expect(chip).toHaveAttribute('data-state', 'on');
  await expect(updated).toHaveCount(0);
  Object.assign(status, {image: 'fedcba9876543210'});
  await recheckChip(page);
  await expect(updated).toContainText('Your computer was updated when it last started');
  await expect(updated).toContainText('Programs that you installed yourself in the system are removed.');
  await chipShot(page, 'desktop-updated', false);
  await updated.getByRole('button', {name: 'OK'}).click();
  await expect(updated).toHaveCount(0);
  await recheckChip(page);
  await expect(updated).toHaveCount(0);
});

test('the computer chip starts a computer that is off once, says Starting, and then opens the computer panel', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const status = offStatus();
  const counts = await chipPage(page, status);
  const chip = page.locator('#computer-chip');
  await expect(chip).toHaveAttribute('data-state', 'off');
  await page.locator('#collapse-panel').click();
  await expect(page.locator('#app')).toHaveClass(/panel-hidden/);
  const read = counts.status;
  await chip.click();
  await expect(chip).toHaveAttribute('data-state', 'starting');
  await expect(chip.locator('.computer-chip-icon svg')).toBeVisible();
  await expect(chip.locator('.computer-chip-text')).toHaveText('Starting');
  await expect(chip).toHaveAttribute('aria-label', 'Computer: starting. Open computer');
  await expect(page.locator('.computer-chip-place [role=status]')).toHaveText('Computer starting.');
  // The optimistic state can render before the asynchronous request reaches the fixture.
  await expect.poll(() => counts.start).toBe(1);
  // Purposeful motion: the dot fades slowly while the computer starts, and not under reduced motion.
  await expect(chip.locator('.computer-chip-dot')).not.toHaveClass(/pulse/);
  expect(await chip.locator('.computer-chip-dot').evaluate(node => getComputedStyle(node).animationName)).toBe('computer-chip-fade');
  await chipShot(page, 'desktop-starting');
  await page.emulateMedia({reducedMotion: 'reduce'});
  expect(await chip.locator('.computer-chip-dot').evaluate(node => getComputedStyle(node).animationName)).toBe('none');
  await page.emulateMedia({reducedMotion: 'no-preference'});
  // Starting: a click opens the computer panel and does not start again.
  await chip.click();
  await expect(page.locator('#app')).toHaveClass(/panel-shown/);
  await expect(page.locator('#computer')).toBeVisible();
  expect(counts.start).toBe(1);
  // The start reads the status every five seconds until the computer is on.
  Object.assign(status, onStatus);
  await expect(chip).toHaveAttribute('data-state', 'on', {timeout: 8000});
  expect(counts.status - read).toBeLessThanOrEqual(3);
  await page.locator('#collapse-panel').click();
  await chip.click();
  await expect(page.locator('#app')).toHaveClass(/panel-shown/);
  expect(counts.start).toBe(1);
});

test('the computer chip shows a refused start as unavailable with its reason', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await page.clock.install();
  await countStatusReads(page);
  const status = offStatus();
  const counts = await chipPage(page, status, {startStatus: 429});
  const chip = page.locator('#computer-chip');
  await expect(chip).toHaveAttribute('data-state', 'off');
  await chip.click();
  await expect(chip).toHaveAttribute('data-state', 'unavailable');
  await expect(chip).toHaveAttribute('title', 'Your computer is busy.');
  await expect(chip).toHaveAttribute('aria-label', 'Computer: unavailable. Your computer is busy. Manage computer');
  expect(counts.start).toBe(1);
  await chipShot(page, 'desktop-refused');
  // A click opens Manage computer, where Reset computer is, and does not start the computer again.
  await chip.click();
  await expect(page.locator('#manage-computer')).toHaveAttribute('open', '');
  expect(counts.start).toBe(1);
  // An accepted start whose boot then fails (starting, then off again) shows the same way.
  await page.locator('#manage-computer > summary').click();
  Object.assign(status, onStatus);
  await recheckChip(page);
  await expect(chip).toHaveAttribute('data-state', 'on');
  Object.assign(status, offStatus());
  await recheckChip(page);
  await expect(chip).toHaveAttribute('data-state', 'off');
  // The live sequence: the status has no failed value. The start is a queued wake, so it
  // answers 202 with the computer still off. Still off after the host's queued-start limit, it did not start.
  await page.unroute('https://app.test/workspace/files/start');
  await page.route('https://app.test/workspace/files/start', route => {
    counts.start += 1; return route.fulfill({status: 202, json: status}); });
  await chip.click();
  await expect.poll(() => counts.start).toBe(2);
  const accepted = await page.evaluate(() => performance.now());
  await page.clock.runFor(60_000);
  await expect(chip).toHaveAttribute('data-state', 'starting');
  // The page clock moves one second at a time until the label changes, so no poll can race the expect under load.
  const failed = 'Computer: unavailable. Your computer did not start. Manage computer';
  await stepUntil(page, () => chip.getAttribute('aria-label'), failed);
  const elapsed = await page.evaluate(() => performance.now()) - accepted;
  expect(elapsed).toBeGreaterThanOrEqual(125_000);
  expect(elapsed).toBeLessThanOrEqual(140_000);
  await chip.click();
  await expect(page.locator('#manage-computer')).toHaveAttribute('open', '');
  expect(counts.start).toBe(2);
  // A start whose starting window is read, then off, shows it at the next read.
  await page.locator('#manage-computer > summary').click();
  Object.assign(status, onStatus);
  await recheckChip(page);
  await expect(chip).toHaveAttribute('data-state', 'on');
  Object.assign(status, offStatus());
  await recheckChip(page);
  await expect(chip).toHaveAttribute('data-state', 'off');
  await chip.click();
  await expect.poll(() => counts.start).toBe(3);
  Object.assign(status, {state: 'starting'});
  // Two reads served: the page has handled the first one, since it asks again only after an answer.
  const reads = counts.status;
  await stepUntil(page, () => counts.status >= reads + 2, true);
  await expect(chip).toHaveAttribute('data-state', 'starting');
  Object.assign(status, offStatus());
  const off = await page.evaluate(() => performance.now());
  await stepUntil(page, () => chip.getAttribute('aria-label'), failed);
  // At the next read after the boot failed, not at a time limit.
  expect(await page.evaluate(() => performance.now()) - off).toBeLessThanOrEqual(12_000);
  await chip.click();
  await expect(page.locator('#manage-computer')).toHaveAttribute('open', '');
  expect(counts.start).toBe(3);
});

test('the computer chip hides for an assistant of an extension, a room and keeps visible for the company pages', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: []}}));
  await chipPage(page, onStatus, {data});
  const chip = page.locator('#computer-chip');
  await expect(chip).toBeVisible();
  // The classes that a room and an assistant of an extension set on the page hide it too.
  for (const name of ['room-open', 'extension-assistant-open']) {
    await page.evaluate(value => document.body.classList.add(value), name);
    await expect(chip).toBeHidden();
    await page.evaluate(value => document.body.classList.remove(value), name);
    await expect(chip).toBeVisible();
  }
  await page.locator('#settings-button').click();
  await expect(page.locator('#settings')).toBeVisible();
  // Opening Admin/company pages intentionally keeps the computer chip visible.
  await expect(chip).toBeVisible();
});

test('a phone shows only the computer icon, with the full state in its name and on a tap', async ({page}) => {
  await page.setViewportSize({width: 390, height: 800});
  await chipPage(page, onStatus);
  const chip = page.locator('#computer-chip');
  await expect(chip).toHaveAttribute('data-state', 'on');
  await expect(chip.locator('.computer-chip-icon svg')).toBeVisible();
  await expect(chip.locator('.computer-chip-text')).toBeHidden();
  await expect(chip).toHaveAttribute('aria-label', 'Computer: on. Show details');
  await expect(chip).toHaveAttribute('aria-expanded', 'false');
  const box = (await chip.boundingBox())!;
  expect(box.width).toBeGreaterThanOrEqual(44);
  expect(box.height).toBeGreaterThanOrEqual(44);
  await chipShot(page, 'phone-dot', false);
  await chip.click();
  await expect(chip).toHaveAttribute('aria-expanded', 'true');
  const popover = page.locator('.computer-chip-popover');
  await expect(popover).toContainText('Computer on');
  await expect(popover.locator('.computer-chip-icon svg')).toBeVisible();
  await chipShot(page, 'phone-popover', false);
  await popover.getByRole('button', {name: 'Open computer'}).click();
  await expect(popover).toHaveCount(0);
  await expect(page.locator('#app')).toHaveClass(/panel-shown/);
});

test('the computer chip shares the Files status poll and adds no second poller', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await pausedRequestClock(page, {observe: COMPUTER_CLOCK_REQUESTS});
  const counts = await chipPage(page, onStatus);
  const chip = page.locator('#computer-chip');
  await expect(chip).toHaveAttribute('data-state', 'on');
  // The chip alone reads the status every 15 s.
  let read = counts.status;
  await stepRequestClock(page, 31_000, {step: 1_000});
  await expect.poll(() => counts.status - read).toBe(2);
  // With Files open, the one poll reads every 5 s, as Files did without the chip.
  // The owner (2026-11-07): Files is a My Work entry with Alerts.
  await page.locator('#files-button').click();
  await expect(page.locator('#rail-files')).toBeVisible();
  await stepRequestClock(page, 1_000);
  read = counts.status;
  await stepRequestClock(page, 20_000, {step: 1_000});
  await expect.poll(() => counts.status - read).toBeGreaterThanOrEqual(3);
  expect(counts.status - read).toBeLessThanOrEqual(5);
  await expect(chip).toHaveAttribute('data-state', 'on');
});

test('the computer chip shows its icon in every state and pulses its dot only while the computer is on, like the LIVE mark', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  // A held clock and settled status reads: a read must answer before the clock passes its 5 s abort,
  // and the real time of the steps between the jumps must not move the next read into a jump.
  await pausedRequestClock(page, {observe: COMPUTER_CLOCK_REQUESTS});
  const status = {...onStatus} as any;
  let answer = false;
  await page.route('https://app.test/workspace/files/status', async route => {
    while (!answer) await new Promise(resolve => setTimeout(resolve, 20));
    return route.fulfill({json: status});
  });
  await page.route('https://app.test/workspace/files/start', route => route.fulfill({status: 202, json: status}));
  await start(page, {files: true, hash: '#conversation=' + conversation});
  const chip = page.locator('#computer-chip'), dot = chip.locator('.computer-chip-dot');
  const motion = () => dot.evaluate(node => getComputedStyle(node).animationName);
  // Before the first status: a muted placeholder with the icon and no motion.
  await expect(chip).toHaveAttribute('data-state', 'checking');
  await expect(chip.locator('.computer-chip-icon svg')).toBeVisible();
  await expect(chip.locator('.computer-chip-text')).toHaveText('…');
  await expect(dot).not.toHaveClass(/pulse/);
  answer = true;
  await stepRequestClock(page, 16_000);
  await expect(chip).toHaveAttribute('data-state', 'on');
  await expect(dot).toHaveClass(/pulse/);
  expect(await motion()).toBe('computer-chip-ring');
  expect(await dot.evaluate(node => getComputedStyle(node).animationDuration)).toBe('1.6s');
  await page.emulateMedia({reducedMotion: 'reduce'});
  expect(await motion()).toBe('none');
  await page.emulateMedia({reducedMotion: 'no-preference'});
  Object.assign(status, offStatus());
  await stepRequestClock(page, 16_000);
  await expect(chip).toHaveAttribute('data-state', 'off');
  await expect(chip.locator('.computer-chip-icon svg')).toBeVisible();
  await expect(dot).not.toHaveClass(/pulse/);
  expect(await motion()).toBe('none');
  for (const [mode, word] of [['restart', 'Restarting'], ['repair', 'Repairing'], ['reset', 'Resetting']]) {
    await page.evaluate(value => window.dispatchEvent(new CustomEvent('platform-computer-maintenance', {detail: {mode: value}})), mode);
    await expect(chip.locator('.computer-chip-text')).toHaveText(word);
    await expect(chip).toHaveAttribute('data-state', 'starting');
    await expect(chip).toHaveAttribute('aria-label', `Computer: ${word.toLowerCase()}. Open computer`);
    await expect(chip.locator('.computer-chip-icon svg')).toBeVisible();
    await expect(dot).not.toHaveClass(/pulse/);
  }
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform-computer-maintenance', {detail: {mode: null}})));
  Object.assign(status, {state: 'unavailable', generation: null});
  await stepRequestClock(page, 16_000);
  await expect(chip).toHaveAttribute('data-state', 'unavailable');
  await expect(chip.locator('.computer-chip-icon svg')).toBeVisible();
  await expect(dot).not.toHaveClass(/pulse/);
  expect(await motion()).toBe('none');
  // The owner (2026-11-03): the chip rides in the agent float: monospace uppercase, no border box,
  // and centred on the agent's name.
  const look = await page.evaluate(() => {
    const chip = document.getElementById('computer-chip')!, pill = document.getElementById('agent-pill')!;
    const chipStyle = getComputedStyle(chip);
    const monoProbe = document.createElement('span');
    monoProbe.style.fontFamily = 'var(--mono)';
    document.body.append(monoProbe);
    const mono = getComputedStyle(monoProbe).fontFamily;
    monoProbe.remove();
    const middle = (node: Element) => { const box = node.getBoundingClientRect(); return box.top + box.height / 2; };
    return {font: chipStyle.fontFamily, mono, transform: chipStyle.textTransform, border: chipStyle.borderTopWidth, offset: Math.abs(middle(chip) - middle(pill))};
  });
  expect(look.font).toBe(look.mono);
  expect(look.transform).toBe('uppercase');
  expect(look.border).toBe('0px');
  expect(look.offset).toBeLessThanOrEqual(1);
});

test('the computer chip and the live indicator keep their contrast in every theme', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await chipPage(page, onStatus);
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'on');
  const results = await page.evaluate(() => {
    const rgb = (value: string) => value.match(/[\d.]+/g)!.slice(0, 3).map(Number);
    const luminance = (value: string) => { const [r, g, b] = rgb(value).map(c => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });
      return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
    const ratio = (a: string, b: string) => { const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
    const chip = document.getElementById('computer-chip')!, text = chip.querySelector('.computer-chip-text')!;
    const top = document.getElementById('console-top')!;
    const liveProbe = document.createElement('span');
    top.append(liveProbe);
    const out: [string, string, number, number][] = [];
    try {
      for (const theme of ['dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast']) {
        document.documentElement.dataset.theme = theme;
        const background = getComputedStyle(top).backgroundColor;
        for (const kind of ['on', 'starting', 'off', 'unavailable', 'checking']) {
          chip.className = 'computer-chip ' + kind;
          out.push([theme, kind, ratio(getComputedStyle(text).color, background), ratio(getComputedStyle(chip).color, background)]);
        }
        for (const kind of ['stale', 'lost']) {
          liveProbe.className = 'live-indicator ' + kind;
          const color = getComputedStyle(liveProbe).color;
          out.push([theme, 'indicator ' + kind, ratio(color, background), ratio(color, background)]);
        }
      }
    } finally {
      liveProbe.remove();
    }
    return out;
  });
  for (const [theme, kind, text, mark] of results) {
    expect(text, `${theme} ${kind} text`).toBeGreaterThanOrEqual(4.5);
    expect(mark, `${theme} ${kind} icon`).toBeGreaterThanOrEqual(3);
  }
  expect(results).toHaveLength(56);
});

test('the live indicator stays hidden when healthy and shows Reconnecting… beside the computer chip', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await page.clock.install({time: new Date('2026-10-23T13:05:30Z')});
  await page.clock.pauseAt(new Date('2026-10-23T13:05:31Z'));
  const stream = quietLiveStream();
  await page.route('https://app.test/workspace/files/status', route => route.fulfill({json: onStatus}));
  await start(page, {files: true, hash: '#conversation=' + conversation,
    chat: stream.chat});
  await stream.waitForFrame(page);
  await expect(page.locator('#live-indicator')).toHaveCount(0);
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'on');
  await chipShot(page, 'live-tooltip');
  await page.clock.runFor(9_900);
  await expect(page.locator('#live-indicator')).toHaveCount(0);
  await page.clock.runFor(200);
  await expect(page.locator('#live-indicator')).toHaveText('Reconnecting…');
  await expect(page.locator('#live-state')).toHaveAttribute('title', 'No update came for a while — reconnecting');
  await chipShot(page, 'reconnecting');
});

const COMPANY_PAGE = '#people-button';

for (const [role, company] of [['owner', ['Shared', 'People', 'Admin']], ['administrator', ['Shared', 'People', 'Admin']],
  ['member', ['Shared']]] as [MenuRole, string[] | null][])
  test(`#285 a ${role} sees exactly the menu entries the role allows, each a named icon in the strip`, async ({page}) => {
    await page.setViewportSize({width: 1440, height: 900});
    await startMenu(page, role);
    // Files sits with Agents and Rooms in the top rail view switcher; My Work holds Alerts, Connections, Saved, and Routines; Company holds full-page views.
    expect(await menuNames(page, 'work')).toEqual(['Alerts · 3 unread', 'Connections', 'Saved', 'Routines']);
    if (company) {
      expect(await menuNames(page, 'company')).toEqual(company);
      await expect(page.getByRole('group', {name: 'COMPANY'})).toBeVisible();
    } else await expect(page.locator('#rail-menu [data-rail-group="company"]')).toHaveCount(0);
    for (const hidden of ['People', 'Admin'].filter(name => !company?.includes(name)))
      await expect(page.locator('#rail-menu').getByRole('button', {name: hidden, exact: true})).toHaveCount(0);
    for (const link of await page.locator('#rail-menu .rail-link:visible').all()) {
      await expect(link.locator('.glyph svg')).toBeVisible();
      await expect(link.locator('.glyph')).toHaveAttribute('aria-hidden', 'true');
      // The owner (2026-11-02): each entry is a 40 x 36 icon in the 48 px strip; its aria-label names it.
      const box = (await link.boundingBox())!;
      expect([box.width, box.height]).toEqual([40, 36]);
      expect(box.x + box.width).toBeLessThanOrEqual(48);
    }
  });

test('#285 My Work and Company stay named groups with no heading row in the strip, and the bots keep their own heading', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await startMenu(page, 'owner');
  // The owner (2026-11-02): the icons sit in the strip, so the My Work heading and its fold chevron are not shown;
  // the groups keep their names for a screen reader.
  // My Work holds Alerts, Connections, Saved, and Routines; Company holds Shared, People and Admin (full pages).
  await expect(page.getByRole('group', {name: 'My Work'}).getByRole('button')).toHaveCount(4);
  await expect(page.getByRole('group', {name: 'COMPANY'}).getByRole('button')).toHaveCount(3);
  await expect(page.locator('#rail-menu .rail-menu-head')).toBeHidden();
  await expect(page.locator('[data-rail-toggle="menu"]')).toBeHidden();
  await expect(page.locator('.rail-bots-head h2')).toHaveText('Agents');
  const headings = await page.locator('#navigation-rail').evaluate(rail => [...rail.querySelectorAll<HTMLElement>('*')]
    .filter(element => element.checkVisibility() && parseFloat(getComputedStyle(element).fontSize) > 0 && element.children.length === 0
      && /^(my work|company)$/i.test(element.textContent!.trim())).length);
  // The Company name is drawn as a line with no text.
  expect(headings).toBe(0);
});

test('#285 the unread pill shows the count in the corner of the Alerts icon, pulses, and stops under reduced motion', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await startMenu(page, 'owner', {unread: 120});
  const alerts = page.locator('#alerts-button'), pill = alerts.locator('.alert-nav-count');
  await expect(alerts).toHaveAccessibleName('Alerts · 120 unread');
  await expect(pill).toHaveText('99+');
  await expect(pill).toHaveAttribute('aria-hidden', 'true');
  // The owner (2026-11-02): in the strip the pill sits in the icon's top-right corner, inside the icon.
  const row = (await alerts.boundingBox())!, badge = (await pill.boundingBox())!, glyph = (await alerts.locator('.glyph svg').boundingBox())!;
  expect(badge.x + badge.width).toBeLessThanOrEqual(row.x + row.width);
  expect(badge.y).toBeGreaterThanOrEqual(row.y);
  expect(badge.y + badge.height / 2).toBeLessThan(glyph.y + glyph.height / 2);
  expect(badge.x + badge.width / 2).toBeGreaterThan(glyph.x + glyph.width / 2);
  expect(await pill.evaluate(element => getComputedStyle(element).animationName)).toBe('rail-unread-pulse');
  await page.emulateMedia({reducedMotion: 'reduce'});
  expect(await pill.evaluate(element => getComputedStyle(element).animationName)).toBe('none');
});

test('#285 no unread alerts shows no pill', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await startMenu(page, 'owner', {unread: 0});
  await expect(page.locator('#alerts-button')).toHaveAccessibleName('Alerts');
  await expect(page.locator('#alerts-button .alert-nav-count')).toHaveCount(0);
});

test('#285 every strip menu entry is an icon whose name shows just right of the strip on hover', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await startMenu(page, 'owner');
  // The owner (2026-11-02): the menu is always icons in the strip, so hovering each one names it.
  const strip = (await page.locator('.rail-strip').boundingBox())!;
  // Files sits with Agents and Rooms in the top rail view switcher.
  await expect(page.getByRole('navigation', {name: 'Rail views'}).getByRole('button', {name: 'Files', exact: true})).toHaveCount(1);
  for (const name of ['Alerts · 3 unread', 'Connections', 'People', 'Admin']) {
    const link = page.locator('#rail-menu').getByRole('button', {name, exact: true});
    await expect(link).toBeVisible();
    const icon = (await link.locator('.glyph svg').boundingBox())!;
    expect(icon.width).toBe(16);
    await expect(link.locator('.rail-label')).toBeHidden();
    await link.hover();
    const tooltip = page.getByRole('tooltip');
    await expect(tooltip).toHaveText(name);
    const tip = (await tooltip.boundingBox())!, box = (await link.boundingBox())!;
    expect(tip.x).toBeGreaterThanOrEqual(strip.x + strip.width);
    expect(tip.x).toBeLessThanOrEqual(strip.x + strip.width + 16);
    expect(Math.abs(tip.y + tip.height / 2 - (box.y + box.height / 2))).toBeLessThanOrEqual(1);
  }
  await expect(page.locator('#alerts-button .alert-nav-count')).toBeVisible();
  // Opening Files keeps the Agents view switch where it was, so it does not seem to disappear.
  const agents = page.getByRole('navigation', {name: 'Rail views'}).getByRole('button', {name: 'Agents', exact: true});
  const before = (await agents.boundingBox())!;
  await page.getByRole('navigation', {name: 'Rail views'}).getByRole('button', {name: 'Files', exact: true}).click();
  await expect(page.locator('#navigation-rail')).toHaveAttribute('data-view', 'files');
  await expect(agents).toBeVisible();
  expect(await agents.boundingBox()).toEqual(before);
});

test('#285 a 99+ pill and a long name fit the strip icons at the narrowest wide layout with large text', async ({page}) => {
  // Rail names are fixed product text; this checks the longest shape a name and the pill can take.
  await page.setViewportSize({width: 701, height: 900});
  await startMenu(page, 'owner', {unread: 120, appearance: {text_size: 140}});
  // The owner (2026-11-02): the strip shows icons only, so the pill must fit the icon and a long name shows whole on hover.
  await expectStripMenu(page);
  const alerts = (await page.locator('#alerts-button').boundingBox())!, pill = (await page.locator('#alerts-button .alert-nav-count').boundingBox())!;
  expect(pill.x).toBeGreaterThanOrEqual(alerts.x);
  expect(pill.x + pill.width).toBeLessThanOrEqual(alerts.x + alerts.width);
  await expect(page.locator('#alerts-button')).toHaveAccessibleName('Alerts · 120 unread');
  const long = 'Administration, company security settings, models, connectors and network';
  await page.locator('#settings-button').evaluate((element, name) => element.setAttribute('data-rail-tooltip', name), long);
  await page.locator('#settings-button').hover();
  const tooltip = page.getByRole('tooltip');
  await expect(tooltip).toHaveText(long);
  const tip = (await tooltip.boundingBox())!;
  expect(tip.x).toBeGreaterThanOrEqual(48);
  expect(tip.x + tip.width).toBeLessThanOrEqual(701);
});

async function installMenuColors(page: Page) {
  await page.evaluate(() => {
    const parse = (value: string) => {
      const modern = value.match(/color\(srgb ([\d.]+) ([\d.]+) ([\d.]+)(?: \/ ([\d.]+))?\)/);
      if (modern) return {rgb: modern.slice(1, 4).map(Number), alpha: modern[4] === undefined ? 1 : Number(modern[4])};
      const legacy = value.match(/[\d.]+/g)!.map(Number);
      return {rgb: legacy.slice(0, 3).map(v => v / 255), alpha: legacy.length > 3 ? legacy[3] : 1};
    };
    const over = (top: {rgb: number[]; alpha: number}, under: number[]) => under.map((value, index) => top.rgb[index] * top.alpha + value * (1 - top.alpha));
    const ground = (element: Element | null): number[] => element ? over(parse(getComputedStyle(element).backgroundColor), ground(element.parentElement)) : [1, 1, 1];
    const lum = (c: number[]) => { const l = c.map(v => v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
      return 0.2126 * l[0] + 0.7152 * l[1] + 0.0722 * l[2]; };
    const ratio = (a: number[], b: number[]) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
    (window as any).menuColors = {
      // The text colour of an element against the ground behind its text.
      text: (element: Element) => ratio(over(parse(getComputedStyle(element).color), ground(element)), ground(element)),
      // The selected bar against the element's own background. The owner (2026-11-02): in the strip the bar is an inset shadow.
      bar: (element: Element) => { const style = getComputedStyle(element);
        const color = style.boxShadow === 'none' ? style.borderLeftColor : style.boxShadow.match(/^(?:rgba?|color)\([^)]*\)/)![0];
        return ratio(over(parse(color), ground(element)), ground(element)); },
      // An element's own background against the ground around it.
      tint: (element: Element) => ratio(ground(element), ground(element.parentElement)),
    };
  });
}

test('#285 every theme keeps menu text, the selected state and hover readable', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await page.emulateMedia({reducedMotion: 'reduce'});
  await startMenu(page, 'owner', {appearance: {theme: 'dark'}});
  await installMenuColors(page);
  await page.locator(COMPANY_PAGE).click();
  await expect(page.locator(COMPANY_PAGE)).toHaveAttribute('aria-current', 'page');
  await page.mouse.move(1000, 10);
  for (const theme of ['dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast']) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const ratios = await page.locator('#rail-menu').evaluate((menu, selected) => {
      const colors = (window as any).menuColors;
      return {text: colors.text(menu.querySelector('#plugins-button')), label: colors.text(menu.querySelector('#rail-company-name')),
        selectedText: colors.text(menu.querySelector(selected)), bar: colors.bar(menu.querySelector(selected))};
    }, COMPANY_PAGE);
    expect(ratios.text, theme).toBeGreaterThanOrEqual(4.5);
    expect(ratios.label, theme).toBeGreaterThanOrEqual(4.5);
    expect(ratios.selectedText, theme).toBeGreaterThanOrEqual(4.5);
    expect(ratios.bar, theme).toBeGreaterThanOrEqual(3);
  }
  await page.keyboard.press('Escape');
  await expect(page.locator('#settings')).toBeHidden();
  await page.locator('#plugins-button').hover();
  expect(await page.locator('#plugins-button').evaluate(element => (window as any).menuColors.tint(element))).toBeGreaterThanOrEqual(1.1);
});

test('#285 simple mode keeps its own entries with icons', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await startMenu(page, 'member', {overrides: {admin_assistant: true, assistant_bots: true}, appearance: {interface_mode: 'simple'}});
  // Routine Inbox is a My Work entry with an icon; the old simple-only routines button stays absent.
  await expect(page.locator('#simple-routines-button')).toHaveCount(0);
  await expect(page.locator('#rail-menu #routines-button')).toHaveAccessibleName('Routines');
  await expect(page.locator('#rail-menu #routines-button .glyph svg')).toBeVisible();
  // The Admin assistant is in the agent list, so the menu has no second entry for it.
  await expect(page.locator('#rail-menu').getByRole('button', {name: 'Admin assistant', exact: true})).toHaveCount(0);
  await expect(page.locator('#admin-assistant-entry')).toBeVisible();
});

test('#285 the phone More page and tabs use the menu icons and keep their names', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  await startMenu(page, 'owner');
  const tabs = page.locator('#phone-tabs');
  await expect(tabs.getByRole('button', {name: 'Alerts · 3 unread'})).toBeVisible();
  await expect(tabs.locator('.phone-tab-count')).toHaveText('3');
  await tabs.getByRole('button', {name: 'More'}).click();
  const more = page.locator('#phone-more');
  for (const name of ['Files', 'Connections', 'People', 'Admin']) {
    const item = more.getByRole('button', {name, exact: true});
    await expect(item).toBeVisible();
    await expect(item.locator('.phone-more-icon svg')).toBeVisible();
    // The page draws the icon of the rail link itself, so the page of an extension shows its own icon here.
    expect(await item.locator('.phone-more-icon path').getAttribute('d'))
      .toBe(await page.locator(`#navigation-rail .rail-link[aria-label="${name}"] .glyph path`).getAttribute('d'));
    expect((await item.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  }
});

test('#285 the Rooms toggle shows its name as text and no tooltip', async ({page}) => {
  await page.setViewportSize({width: 390, height: 700});
  await start(page, roomsFixture());
  await page.locator('#open-navigation').click();
  const rooms = page.locator('[data-rail-toggle="rooms"]');
  await expect(rooms).toContainText('ROOMS');
  await rooms.hover();
  await expect(page.getByRole('tooltip')).toBeHidden();
});

test.describe('#285 on a touch screen in landscape', () => {
  test.use({viewport: {width: 844, height: 390}, isMobile: true, hasTouch: true});
  test('the menu keeps its names and has no fold control', async ({page}) => {
    await startMenu(page, 'owner');
    expect(await page.evaluate(query => matchMedia(query).matches, FINE_HOVER_QUERY)).toBe(false);
    // A short window folds the menu for a mouse; a touch screen cannot hover for the names, so it keeps them.
    expect(await page.evaluate(() => innerHeight)).toBeLessThan(SHORT_WINDOW);
    await expect(page.locator('#rail-menu')).not.toHaveAttribute('data-icon-menu');
    await expect(page.locator('#rail-menu [data-rail-toggle="menu"]')).toHaveCount(0);
    await expect(page.getByRole('navigation', {name: 'Rail views'}).getByRole('button', {name: 'Rail menu'})).toHaveCount(0);
    for (const id of ['#files-button', '#people-button', '#settings-button']) await expect(page.locator(`${id} .rail-label`)).toBeVisible();
  });
});

test('#285 a wide short window keeps the strip icons under the view buttons, each named just right of the strip', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 700});
  await startMenu(page, 'owner');
  // The owner (2026-11-02): the menu is the strip's icon column at every height, with no fold control to offer.
  await expectStripMenu(page);
  await page.locator('#plugins-button').hover();
  await expect(page.getByRole('tooltip')).toHaveText('Connections');
  // An icon's name shows outside the strip, so it covers no neighbouring icon.
  const strip = (await page.locator('.rail-strip').boundingBox())!, tip = (await page.getByRole('tooltip').boundingBox())!;
  expect(tip.x).toBeGreaterThanOrEqual(strip.x + strip.width);
});

test('ADR 0209: each assistant bot opens from its rail entry, with no list row, and shows its routines in the agent panel', async ({page}) => {
  await startAssistantBots(page);
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: []}}));
  await page.route('https://app.test/company/assistant/skills/', route => route.fulfill({status: 404}));
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([adminRoutine])}));
  await page.route(`https://app.test/company/assistant/routines/${routineId}/`, route => route.fulfill({json: {
    routine: adminRoutine, runs: [], messages: [{role: 'user', text: 'List new members.'}, {role: 'assistant', text: 'Nobody new.'}]}}));
  await expect(page.locator('#bot-list .bot-item')).toHaveCount(1);
  await expect(page.locator('#bot-list')).not.toContainText('Admin assistant');
  const entry = page.locator('#admin-assistant-entry');
  await entry.click();
  await expect(entry).toHaveClass(/active/);
  await expect(page.locator('#admin-assistant-info')).toBeVisible();
  // The owner (2026-11-25): no button in the conversation; the routines are in the panel's Routines view, as an agent's are.
  await expect(page.locator('#assistant-bot-side button')).toHaveCount(0);
  await openAgentSettings(page, 'Routines');
  await expect(page.locator('#chat-schedule-root')).toBeHidden();
  await expect(page.locator('#chat-schedules #admin-routine-list')).toContainText('Weekly people summary');
  // Admin routine results render inline inside the Routines tab.
  await page.getByRole('button', {name: 'Results of routine: Weekly people summary'}).click();
  await expect(page.locator('#assistant-bot-routines #admin-routine-results')).toBeVisible();
  await expect(page.locator('#admin-routine-results')).toContainText('Nobody new.');
  await page.locator('#admin-routine-results').getByRole('button', {name: 'Back to conversation'}).click();
  await expect(page.locator('#admin-routines')).toHaveCount(1);
});

test('ADR 0209: with the assistant bots off the page shows no assistant bot and relays nothing', async ({page}) => {
  await page.clock.install();
  await observeFixtureRequests(page, {observe: ['/chat/api/assistant_calls']});
  const event = assistantEvent('list_records');
  const {relayed, posts} = await startAssistantBots(page, {flag: false, events: [event]});
  await expect(page.locator('#bot-list .bot-item')).toHaveCount(1);
  await expect(page.locator('#bot-list')).not.toContainText('Admin assistant');
  await expect(page.locator('#assistant-bot-side')).toHaveCount(0);
  expect(await page.evaluate(() => 'platformAssistantRelay' in window)).toBe(false);
  await stepRequestClock(page, 2500);
  expect(relayed).toEqual([]);
  expect(posts).toEqual([]);
});

test('ADR 0209: the page relays a call to the control plane and posts the signed answer unchanged', async ({page}) => {
  const event = assistantEvent('list_records');
  const answer = signed(event);
  const {relayed, posts} = await startAssistantBots(page, {events: [event], control: () => ({json: {answer}})});
  await expect.poll(() => resultOf(relayed, event.call)).toEqual({answer});
  expect(posts).toEqual([{url: '/company/assistant/call/', body: {event}, csrf: expect.any(String)}]);
  expect(posts[0].csrf).not.toBe('');
  expect(relayed.filter(item => item.action === 'assistant_unavailable')).toEqual([]);
});

test('ADR 0209: unsigned refusals and unexpected replies end the call plainly', async ({page}) => {
  const cases: [string, {status?: number; json?: unknown}][] = [
    ['invalid', {status: 400, json: {error: 'This call is not for you.', code: 'invalid'}}],
    ['expired', {status: 400, json: {error: 'This call is no longer waiting.', code: 'expired'}}],
    ['not found', {status: 404, json: {}}],
    ['server error', {status: 500, json: {}}],
    ['another call', {json: {answer: signed({call: callId(99), name: 'list_records'})}}],
    ['extra field', {json: {answer: signed({call: callId(16), name: 'list_records'}), routine: null}}],
    ['empty', {json: {}}],
    ['signed out', {status: 401, json: {error: 'Your sign-in has ended. Reload this page and sign in again.'}}]];
  const events = cases.map((_, index) => assistantEvent('list_records', callId(10 + index)));
  const {relayed} = await startAssistantBots(page, {events, control: (_url, body) => cases[events.findIndex(item => item.call === body.event.call)][1]});
  for (const event of events) await expect.poll(() => failedOf(relayed, event.call)).toEqual({call: event.call});
  expect(relayed.filter(item => item.action === 'assistant_result')).toEqual([]);
});

test('ADR 0209: an already-answered call relays the fixed unavailable reply as its answer', async ({page}) => {
  const event = assistantEvent('list_records');
  const answer = signed(event, JSON.stringify({error: 'unavailable', message: 'This call was answered before. Its result may not have reached you.'}), 'refused');
  const {relayed} = await startAssistantBots(page, {events: [event], control: () => ({json: {answer}})});
  await expect.poll(() => resultOf(relayed, event.call)).toEqual({answer});
  await page.waitForTimeout(300);
  expect(failedOf(relayed, event.call)).toBeUndefined();
});

test('ADR 0209: a listed call of another shape is not sent to the control plane', async ({page}) => {
  const event = {...assistantEvent('list_records'), routine: null};
  const {relayed, posts} = await startAssistantBots(page, {events: [event], control: () => ({json: {answer: signed(event)}})});
  await expect.poll(() => failedOf(relayed, event.call)).toEqual({call: event.call});
  expect(posts).toEqual([]);
});

test('ADR 0209: the chat edge refusing a second answer ends nothing more', async ({page}) => {
  const event = assistantEvent('list_records');
  const answer = signed(event);
  const {relayed} = await startAssistantBots(page, {events: [event], control: () => ({json: {answer}}),
    chat: action => action === 'assistant_result' ? {json: {refused: 'answered'}} : undefined});
  await expect.poll(() => resultOf(relayed, event.call)).toEqual({answer});
  await page.waitForTimeout(300);
  expect(failedOf(relayed, event.call)).toBeUndefined();
});

test('ADR 0209: an assistant bot conversation shows its proposal cards from the server records', async ({page}) => {
  await startAssistantBots(page, {state: url => url.searchParams.get('conversation') === adminChat ? {proposals: [{title: 'invite_members',
      url: '/company/assistant/proposals/token-1/', expires_at: '2026-10-24T20:00:00Z', state: 'pending'},
      // The owner (2026-11-21): decided cards fold into one line, so they do not fill the screen.
      {title: 'set_group_models', url: '/company/assistant/proposals/token-2/', expires_at: '2026-10-24T19:00:00Z', state: 'discarded',
        subject: 'Research'},
      {title: 'revoke_invitation', url: '/company/assistant/proposals/token-3/', expires_at: '2026-10-24T18:00:00Z', state: 'applied'}]}
    : {proposals: []}});
  await page.locator('#admin-assistant-entry').click();
  const card = page.getByRole('region', {name: 'Proposed change', exact: true});
  await expect(card).toHaveCount(1);
  await expect(card).toContainText('Invite members');
  await expect(card.getByRole('button', {name: 'Review'})).toBeVisible();
  const earlier = page.getByRole('button', {name: 'Show earlier proposals (2)'});
  await earlier.click();
  await expect(card).toHaveCount(3);
  // Each card has its own title and names what it changes, so folded cards are told apart.
  await expect(card.filter({hasText: "Change a group's models · Research"})).toContainText('Discarded.');
  await page.getByRole('button', {name: 'Hide earlier proposals (2)'}).click();
  await expect(card).toHaveCount(1);
  // The card area scrolls on its own, so an open card never pushes the conversation and the composer away.
  await expect(page.getByRole('region', {name: 'Proposed changes'})).toHaveCSS('overflow-y', 'auto');
});

test('ADR 0209: one open page relays each call, and another page takes it only after the first closes', async ({page}) => {
  const event = assistantEvent('list_records');
  const answer = signed(event);
  // The first page posts the call, and the control plane does not reply before that page closes.
  const first = await startAssistantBots(page, {events: [event], repeat: true, control: () => new Promise<ControlAnswer>(() => {})});
  await expect.poll(() => first.posts.length).toBe(1);
  const other = await page.context().newPage();
  const second = await startAssistantBots(other, {events: [event], repeat: true, control: () => ({json: {answer}})});
  await expect.poll(() => second.relayed.filter(item => item.action === 'assistant_calls').length).toBeGreaterThan(1);
  expect(second.posts).toEqual([]);
  await page.close();
  await expect.poll(() => resultOf(second.relayed, event.call)).toEqual({answer});
  expect(second.posts).toHaveLength(1);
  expect(failedOf(first.relayed, event.call)).toBeUndefined();
});

test('ADR 0209: an idle page looks for calls slowly, and an assistant bot turn wakes it at once', async ({page}) => {
  await page.clock.install();
  // An internal issue, review 1 of an internal merge request: count each listing in the page when the relay loop asks for it. The loop asks
  // in the microtasks of the timer that `runFor` fires, so the count is current at the next evaluate,
  // with no wait for the network events.
  await page.addInitScript(() => {
    const scope = window as any;
    let inner: any;
    scope.__assistantListings = 0;
    Object.defineProperty(scope, 'platformAssistantRelay', {configurable: true,
      get: () => inner,
      set: (relay: any) => { inner = relay && ((action: string, values: unknown) => {
        if (action === 'assistant_calls') scope.__assistantListings++;
        return relay(action, values);
      }); }});
  });
  const {relayed} = await startAssistantBots(page);
  const asked = () => page.evaluate(() => (window as any).__assistantListings as number);
  const listings = () => relayed.filter(item => item.action === 'assistant_calls').length;
  await expect.poll(listings).toBe(1);
  expect(await asked()).toBe(1);
  // Idle: the next look comes after 15 seconds, not 2. A 2-second wait would ask a second time here.
  await page.clock.runFor(2_500);
  expect(await asked()).toBe(1);
  // The installed clock also flows with real time, so this check stays well before the 15-second look.
  await page.clock.runFor(8_000);
  expect(await asked()).toBe(1);
  expect(listings()).toBe(1);
  await page.clock.runFor(5_000);
  await expect.poll(listings).toBe(2);
  // A running assistant bot turn wakes the relay at once, with no clock step.
  await page.evaluate(admin => window.dispatchEvent(new CustomEvent('platform-bots', {detail: {bots: [
    {id: admin, name: 'Admin assistant', kind: 'admin_assistant'}], current: admin, running: [admin]}})), adminBot);
  await expect.poll(listings).toBe(3);
});
