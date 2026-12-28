import {test, expect, type Page} from '@playwright/test';
import {resolve} from 'node:path';
import {createHash} from 'node:crypto';
import {bundle, asset, conversation, bot, shown, type ChatAnswer, start, pausedRequestClock, stepRequestClock, shot, roomsFixture, vmEntry, vmRevision, vmFiles, lists, starts, watchDesktopStarts, expectNoDesktop, reads, runUntil, setHidden, reopen, pendingFixtureReads, expectStripMenu, COMPUTER_CLOCK_REQUESTS, installAppTestAbort} from './harness/app-shell';
import {type VmFolders, signInFiles, filesConsole, vmUploads, chooseFiles, dragFiles, vmManage, manageFolders, askingFiles} from './harness/files-shell';

installAppTestAbort();

test('Files authorizes its session again after the sign-in changed and shows the computer state', async ({page}) => {
  const edge = {token: 'runtime-files-csrf', state: 'awake'};
  const statuses = await signInFiles(page, edge);
  await page.clock.install();
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  await expect(files.getByRole('treeitem', {name: 'notes.md'})).toBeVisible();
  // The member signs in again elsewhere: the old runtime token is refused and the computer has stopped.
  const authorizations: string[] = [];
  await page.route('https://app.test/desktop/authorize', route => {
    authorizations.push(route.request().headers()['x-csrftoken']);
    return route.fulfill({json: {csrf: 'fresh-files-csrf', renewable: true, eligibility_pending: false}});
  });
  edge.token = 'fresh-files-csrf'; edge.state = 'asleep';
  await runUntil(page, async () => await files.getByText('Your computer is off. Refresh, or click anywhere here, to start it.').isVisible());
  await expect(files.getByRole('status').first()).toHaveText('off');
  await expect(files.getByText('Files are unavailable. Refresh when your computer is ready.')).toHaveCount(0);
  await expect(files.getByText('Your sign-in changed.', {exact: false})).toHaveCount(0);
  // Every authorization sends the page token; the desktop controls can authorize too.
  expect(authorizations.length).toBeGreaterThanOrEqual(1);
  expect(new Set(authorizations)).toEqual(new Set(['page-csrf']));
  expect(statuses).toContain('runtime-files-csrf');
  expect(statuses.at(-1)).toBe('fresh-files-csrf');
  // The computer wakes; the poll uses the new token and the home folder lists again.
  edge.state = 'awake';
  await runUntil(page, async () => await files.getByRole('treeitem', {name: 'notes.md'}).isVisible());
  // A chip that shows again while the next authorization is held keeps its state; it does not wait
  // in "checking" for a status read that never starts, and it shows On when the authorization ends.
  const chip = page.locator('#computer-chip');
  await expect(chip).toHaveAttribute('data-state', 'on');
  let release!: () => void;
  const held = new Promise<void>(resolve => { release = resolve; });
  let asked = 0;
  await page.route('https://app.test/desktop/authorize', async route => {
    asked++;
    await held;
    return route.fulfill({json: {csrf: 'third-files-csrf', renewable: true, eligibility_pending: false}});
  });
  edge.token = 'third-files-csrf';
  await runUntil(page, async () => asked > 0);
  await expect(chip).toHaveAttribute('data-state', 'unavailable');
  const reads = statuses.length;
  await page.evaluate(() => document.body.classList.add('room-open'));
  await expect(chip).toBeHidden();
  await page.clock.runFor(5_100);
  await page.evaluate(() => document.body.classList.remove('room-open'));
  await expect(chip).toBeVisible();
  await expect(chip).toHaveAttribute('data-state', 'unavailable', {timeout: 750});
  expect(statuses).toHaveLength(reads);
  release();
  await runUntil(page, async () => await chip.getAttribute('data-state') === 'on');
  expect(statuses.at(-1)).toBe('third-files-csrf');
});

test('Files says the sign-in changed when authorization keeps failing, and Refresh authorizes again', async ({page}) => {
  const edge = {token: 'runtime-files-csrf', state: 'awake'};
  const warnings: string[] = [];
  page.on('console', message => {if (message.type() === 'warning') warnings.push(message.text());});
  const statuses = await signInFiles(page, edge);
  await page.clock.install();
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  await expect(files.getByRole('treeitem', {name: 'notes.md'})).toBeVisible();
  // The page token is from before the new sign-in, so the server refuses the authorization too.
  let authorizations = 0, refuse = true;
  await page.route('https://app.test/desktop/authorize', route => {
    authorizations++;
    return refuse ? route.fulfill({status: 403, contentType: 'text/html', body: '<h1>Forbidden</h1>'})
      : route.fulfill({json: {csrf: 'fresh-files-csrf', eligibility_pending: false}});
  });
  edge.token = 'fresh-files-csrf';
  // Files waits calmly while the refusal lasts, and asks again every 15 seconds after the quick retries.
  await runUntil(page, async () => authorizations >= 4);
  await expect(files.getByText('Waiting for your sign-in to be ready…')).toBeVisible();
  await expect(files.getByRole('alert')).toHaveCount(0);
  await page.clock.runFor(5 * 60_000);
  await expect(files.getByText('Waiting for your sign-in to be ready…')).toBeVisible();
  await expect(files.getByRole('alert')).toHaveCount(0);
  // After 10 minutes the refusal is final until the member reloads or refreshes.
  await runUntil(page, async () => await files.getByRole('alert').isVisible(), 20_000, 15_000);
  await expect(files.getByRole('alert')).toHaveText('Your sign-in changed. Reload the page to see your files.');
  await expect(files.getByRole('button', {name: 'Reload', exact: true})).toBeVisible();
  await expect(files.getByText('Files are unavailable. Refresh when your computer is ready.')).toHaveCount(0);
  await expect(files.getByRole('treeitem', {name: 'notes.md'})).toHaveCount(0);
  // Three quick retries, then one every 15 seconds for 10 minutes; the desktop controls can ask too, so these are bounds.
  expect(authorizations).toBeGreaterThanOrEqual(40);
  expect(authorizations).toBeLessThanOrEqual(60);
  // Files then asks nothing by itself: no status poll and no further series.
  const asked = statuses.length;
  await page.clock.runFor(30_000);
  expect(statuses).toHaveLength(asked);
  expect(warnings.filter(text => text === 'Files: the session could not be authorized again (sign-in).')).toHaveLength(1);
  await expect(files.getByRole('alert')).toHaveText('Your sign-in changed. Reload the page to see your files.');
  // Refresh authorizes again after an authorization failure.
  refuse = false;
  const before = authorizations;
  await files.getByRole('button', {name: 'Refresh', exact: true}).click();
  await runUntil(page, async () => await files.getByRole('treeitem', {name: 'notes.md'}).isVisible());
  expect(authorizations).toBeGreaterThan(before);
  expect(statuses.at(-1)).toBe('fresh-files-csrf');
  await expect(files.getByRole('alert')).toHaveCount(0);
});

test('Files waits while a new sign-in is pending at the computer host, then lists the home folder', async ({page}) => {
  const edge = {token: 'runtime-files-csrf', state: 'awake'};
  await signInFiles(page, edge);
  await page.clock.install();
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  await expect(files.getByRole('treeitem', {name: 'notes.md'})).toBeVisible();
  // For 2 minutes the server answers that the new login is not at the host yet, and the edge refuses it.
  const since = await page.evaluate(() => Date.now());
  let authorizations = 0, ready = false;
  await page.route('https://app.test/desktop/authorize', async route => {
    authorizations++;
    if (!ready) return route.fulfill({json: {csrf: 'pending-files-csrf', renewable: true, eligibility_pending: true}});
    edge.token = 'fresh-files-csrf';
    return route.fulfill({json: {csrf: 'fresh-files-csrf', renewable: true, eligibility_pending: false}});
  });
  edge.token = 'not-yet';
  await runUntil(page, async () => authorizations >= 2);
  await expect(files.getByText('Waiting for your sign-in to be ready…')).toBeVisible();
  await expect(files.getByRole('alert')).toHaveCount(0);
  await runUntil(page, async () => await page.evaluate(() => Date.now()) - since >= 120_000, 20_000, 5_000);
  // Quick retries end after 12 seconds; then one try every 15 seconds kept Files waiting, without an error.
  // The desktop controls can authorize too, so these are bounds.
  expect(authorizations).toBeGreaterThanOrEqual(9);
  expect(authorizations).toBeLessThanOrEqual(20);
  await expect(files.getByText('Waiting for your sign-in to be ready…')).toBeVisible();
  await expect(files.getByRole('alert')).toHaveCount(0);
  ready = true;
  await runUntil(page, async () => await files.getByRole('treeitem', {name: 'notes.md'}).isVisible(), 20_000, 1_000);
  await expect(files.getByRole('alert')).toHaveCount(0);
  await expect(files.getByRole('status').first()).toHaveText('awake');
});

test('Files pauses its sign-in retries while the page is hidden and tries again when it is shown', async ({page}) => {
  const edge = {token: 'runtime-files-csrf', state: 'awake'};
  await signInFiles(page, edge);
  await page.clock.install();
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  await expect(files.getByRole('treeitem', {name: 'notes.md'})).toBeVisible();
  let authorizations = 0, ready = false;
  await page.route('https://app.test/desktop/authorize', route => {
    authorizations++;
    if (!ready) return route.fulfill({json: {csrf: 'pending-files-csrf', renewable: true, eligibility_pending: true}});
    edge.token = 'fresh-files-csrf';
    return route.fulfill({json: {csrf: 'fresh-files-csrf', renewable: true, eligibility_pending: false}});
  });
  edge.token = 'not-yet';
  await runUntil(page, async () => authorizations >= 4);
  await expect(files.getByText('Waiting for your sign-in to be ready…')).toBeVisible();
  // A hidden page asks nothing, even for longer than the 10-minute limit.
  await setHidden(page, true);
  const asked = authorizations;
  await page.clock.runFor(15 * 60_000);
  expect(authorizations).toBe(asked);
  // Shown again, it tries at once; the hidden time does not count toward the limit.
  ready = true;
  await setHidden(page, false);
  await runUntil(page, async () => await files.getByRole('treeitem', {name: 'notes.md'}).isVisible(), 20_000, 200);
  expect(authorizations).toBeGreaterThan(asked);
  await expect(files.getByRole('alert')).toHaveCount(0);
});

test('the rail strip switches between Bots and Rooms, Files opens from the menu, and the menu icons sit under the view buttons', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const calls = await vmFiles(page, {'': [vmEntry('notes.md')]});
  const {data} = roomsFixture();
  await start(page, {data, files: true});
  const strip = page.getByRole('navigation', {name: 'Rail views'});
  await expect(strip.getByRole('button', {name: 'Agents', exact: true})).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('#bot-list')).toBeVisible();
  // The product owner (2026-10-19): the Bots view shows bots only.
  await expect(page.locator('#room-rail')).toBeHidden();
  // Files lists nothing until its view is shown; the top bar computer chip reads only the status (2026-10-23).
  expect(calls.filter(call => call.operation !== 'status')).toHaveLength(0);
  await strip.getByRole('button', {name: 'Rooms', exact: true}).click();
  await expect(strip.getByRole('button', {name: 'Rooms', exact: true})).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('#bot-list')).toBeHidden();
  await expect(page.locator('#room-rail')).toBeVisible();
  // Desktop strip holds Agents, Rooms, and Files together as view switches.
  await expect(strip.getByRole('button', {name: 'Files', exact: true})).toHaveCount(1);
  await page.locator('#files-button').click();
  const rail = page.getByRole('region', {name: 'Files on your computer'});
  await expect(rail.getByRole('treeitem', {name: 'notes.md'})).toBeVisible();
  await expect(rail.getByRole('status').first()).toHaveText('awake');
  await expect(page.locator('#room-rail')).toBeHidden();
  await expect(page.locator('#rail-menu')).toBeVisible();
  // The owner (2026-11-02): the menu is the strip's icon column under the view buttons, with no fold button.
  await expectStripMenu(page);
  await expect(page.locator('#files-button')).toHaveAttribute('aria-current', 'page');
  // The viewer's choice holds after a reload; Bots shows the bots again and ends the Files session.
  await page.reload();
  await expect(page.getByRole('region', {name: 'Files on your computer'})).toBeVisible();
  await strip.getByRole('button', {name: 'Agents', exact: true}).click();
  await expect(page.locator('#rail-files')).toHaveCount(0);
  await expect(page.locator('#bot-list')).toBeVisible();
});

test('Files lists folders lazily in a tree, pages, filters loaded entries and opens files as tabs', async ({page}) => {
  await page.setViewportSize({width: 1600, height: 1000});
  const folders = {
    '': [vmEntry('report.md'), vmEntry('Projects', 'directory'), vmEntry('shortcut', 'symlink'), vmEntry('Documents', 'directory'),
      vmEntry('notes.txt'), vmEntry('big.iso', 'file', 21 * 1024 * 1024), vmEntry('.ssh', 'directory')],
    'Documents': [],
    'Projects': [vmEntry('plan.md'), vmEntry('sub', 'directory')],
    'Projects/sub': [vmEntry('deep.txt')],
  };
  let refuseRead = false;
  const calls = await vmFiles(page, folders, {pageSize: 4,
    read: async () => refuseRead ? {status: 404, json: {error: 'delivery-refused'}} : undefined});
  await page.addInitScript(() => localStorage.setItem('ap.utc', '1'));
  await start(page, {files: true});
  await page.locator('#files-button').click();
  const rail = page.getByRole('region', {name: 'Files on your computer'});
  const tree = rail.getByRole('tree', {name: 'Home folder'});
  // Folders come before files; links and dot names are not shown.
  await expect(tree.locator('.files-name')).toHaveText(['Documents', 'Projects', 'report.md']);
  expect(lists(calls)[0]).toEqual({path: '', after: '', revision: null, generation: null});
  await tree.getByRole('button', {name: 'Load more'}).click();
  await expect(tree.locator('.files-name')).toHaveText(['Documents', 'Projects', 'big.iso', 'notes.txt', 'report.md']);
  expect(lists(calls).at(-1)).toEqual({path: '', after: 'Documents', revision: vmRevision, generation: 3});
  await expect(tree.getByRole('button', {name: 'Load more'})).toHaveCount(0);
  // The owner (2026-10-19): no footer with the listing time, generation and hints.
  await expect(rail.locator('.files-foot')).toHaveCount(0);
  // A folder lists itself the first time it opens, at the generation of the tree.
  const projects = tree.getByRole('treeitem', {name: 'Projects'});
  await projects.click();
  await expect(projects).toHaveAttribute('aria-expanded', 'true');
  await expect(tree.getByRole('treeitem', {name: 'plan.md'})).toHaveAttribute('aria-level', '2');
  expect(lists(calls).at(-1)).toEqual({path: 'Projects', after: '', revision: null, generation: 3});
  await tree.getByRole('treeitem', {name: 'Documents'}).click();
  await expect(tree.getByText('This folder is empty.')).toBeVisible();
  await projects.click();
  await expect(projects).toHaveAttribute('aria-expanded', 'false');
  await expect(tree.getByRole('treeitem', {name: 'plan.md'})).toHaveCount(0);
  const listed = lists(calls).length;
  await projects.click();
  await expect(tree.getByRole('treeitem', {name: 'plan.md'})).toHaveAttribute('aria-level', '2');
  expect(lists(calls)).toHaveLength(listed);
  // The filter acts on loaded entries only: deep.txt is not loaded yet.
  await rail.getByLabel('Filter loaded files').fill('deep');
  await expect(tree.getByText('No loaded files match.')).toBeVisible();
  await rail.getByLabel('Filter loaded files').fill('');
  await tree.getByRole('treeitem', {name: 'sub'}).click();
  await expect(tree.getByRole('treeitem', {name: 'deep.txt'})).toHaveAttribute('aria-level', '3');
  expect(lists(calls)).toHaveLength(listed + 1);
  await rail.getByRole('button', {name: 'Collapse all folders'}).click();
  await expect(tree.getByRole('treeitem', {name: 'deep.txt'})).toHaveCount(0);
  await rail.getByLabel('Filter loaded files').fill('deep');
  await expect(tree.locator('.files-name')).toHaveText(['Projects', 'sub', 'deep.txt']);
  await rail.getByLabel('Filter loaded files').fill('');
  // A file over 20 MiB is listed but not read.
  await expect(tree.getByRole('treeitem', {name: /big\.iso/})).toHaveAttribute('aria-disabled', 'true');
  await tree.getByRole('treeitem', {name: /big\.iso/}).click({force: true});
  expect(reads(calls)).toHaveLength(0);
  // A file opens as a tab in the Files pane beside the chat; a read names the listing generation.
  // The owner (2026-10-19): a folder and a file look different: a filled icon, a heavier name and "/", or a size.
  await expect(tree.getByRole('treeitem', {name: 'Projects'})).toHaveClass(/\bfolder\b/);
  await expect(tree.getByRole('treeitem', {name: 'Projects'}).locator('.files-slash')).toHaveText('/');
  await expect(tree.getByRole('treeitem', {name: 'report.md'})).toHaveClass(/\bfile\b/);
  await expect(tree.getByRole('treeitem', {name: 'report.md'}).locator('.files-size')).toHaveText('20 B');
  expect(await tree.getByRole('treeitem', {name: 'Projects'}).locator('.files-icon').getAttribute('fill')).toBe('currentColor');
  expect(await tree.getByRole('treeitem', {name: 'report.md'}).locator('.files-icon').getAttribute('fill')).toBe('none');
  await tree.getByRole('treeitem', {name: 'report.md'}).click();
  const pane = page.getByRole('article', {name: 'Pane: Files'});
  const tabs = pane.getByRole('tablist', {name: 'Open files'});
  await expect(tabs.getByRole('tab', {name: 'report.md'})).toHaveAttribute('aria-selected', 'true');
  await expect(pane.getByRole('region', {name: 'Preview: report.md'})).toContainText('Contents of report.md');
  // Keep the message and file actions usable with both the tree and the preview open on a tablet.
  await page.setViewportSize({width: 768, height: 720});
  const input = page.locator('#chat-text');
  await expect.poll(async () => (await input.boundingBox())!.width).toBeGreaterThanOrEqual(150);
  const download = pane.getByRole('button', {name: 'Download report.md'});
  await expect.poll(async () => {
    const [button, bounds] = await Promise.all([download.boundingBox(), pane.boundingBox()]);
    return button!.x + button!.width <= bounds!.x + bounds!.width;
  }).toBe(true);
  await page.setViewportSize({width: 1600, height: 1000});
  expect(reads(calls)).toEqual([{path: 'report.md', generation: 3}]);
  await expect(pane.getByRole('tabpanel')).toContainText('~ › report.md');
  await expect(pane.getByRole('tabpanel')).toContainText(/21 B · listed change .* · read \d\d:\d\d:\d\d/);
  // The owner (2026-10-19): no wasted rows. The tabs sit in the pane head, and the path line is one row.
  await expect(pane.locator('.pane-head').getByRole('tablist', {name: 'Open files'})).toBeVisible();
  await expect(pane.locator('.pane-head .pane-title')).toHaveCount(0);
  const [head, path] = await Promise.all([pane.locator('.pane-head').boundingBox(), pane.locator('.files-path').boundingBox()]);
  expect(head!.height).toBeLessThanOrEqual(40);
  expect(path!.height).toBeLessThanOrEqual(34);
  await tree.getByRole('treeitem', {name: 'Projects'}).click();
  await tree.getByRole('treeitem', {name: 'plan.md'}).click();
  await expect(tabs.getByRole('tab')).toHaveText(['report.md', 'plan.md']);
  await expect(tabs.getByRole('tab', {name: 'plan.md'})).toHaveAttribute('aria-selected', 'true');
  await expect(pane.getByRole('tabpanel')).toContainText('~ › Projects › plan.md');
  await expect(pane.getByRole('region', {name: 'Preview: plan.md'})).toContainText('Contents of Projects/plan.md');
  expect(reads(calls).at(-1)).toEqual({path: 'Projects/plan.md', generation: 3});
  await tree.getByRole('treeitem', {name: 'notes.txt'}).click();
  // Plain text has line numbers, drawn outside the text.
  await expect(pane.locator('.code-line')).toHaveAttribute('data-line', '1');
  await expect(pane.locator('.code-lang')).toHaveText('Plain text · 1 line');
  await expect(pane.getByRole('region', {name: 'Preview: notes.txt'})).toContainText('Contents of notes.txt');
  // A tab shows its file again without another read; closing a tab shows its neighbour.
  await tabs.getByRole('tab', {name: 'report.md'}).click();
  await expect(pane.getByRole('region', {name: 'Preview: report.md'})).toBeVisible();
  expect(reads(calls)).toHaveLength(3);
  await expect(tree.getByRole('treeitem', {name: 'report.md'})).toHaveAttribute('aria-selected', 'true');
  await tabs.getByRole('tab', {name: 'plan.md'}).click();
  await pane.getByRole('button', {name: 'Close plan.md'}).click();
  await expect(tabs.getByRole('tab')).toHaveText(['report.md', 'notes.txt']);
  await expect(tabs.getByRole('tab', {name: 'notes.txt'})).toHaveAttribute('aria-selected', 'true');
  await tabs.getByRole('tab', {name: 'report.md'}).click();
  // Copy path copies the home path; the saved UTC choice changes the shown times only.
  await page.evaluate(() => {(window as any).copied = []; Object.defineProperty(navigator, 'clipboard',
    {value: {writeText: async (text: string) => {(window as any).copied.push(text);}}, configurable: true});});
  await pane.getByRole('button', {name: 'Copy path'}).click();
  await expect(pane.getByRole('button', {name: 'Copied'})).toBeVisible();
  expect(await page.evaluate(() => (window as any).copied)).toEqual(['~/report.md']);
  await expect(pane.getByRole('tabpanel')).toContainText('2023-11-14 22:13:20.000Z');
  // Download reads the bytes again.
  const saved = page.waitForEvent('download');
  await pane.getByRole('button', {name: 'Download report.md', exact: true}).click();
  expect((await saved).suggestedFilename()).toBe('report.md');
  expect(reads(calls)).toHaveLength(4);
  // Refresh lists the current generation again with the open folders, and reads the shown tab again.
  await rail.getByRole('button', {name: 'Refresh', exact: true}).click();
  await expect.poll(() => reads(calls).length).toBe(5);
  expect(lists(calls).filter(body => body.generation === null)).toHaveLength(2);
  const relisted = lists(calls), fresh = relisted.map(body => body.generation === null).lastIndexOf(true);
  expect(relisted.slice(fresh + 1).some(body => body.path === 'Projects')).toBe(true);
  await expect(pane.getByRole('region', {name: 'Preview: report.md'})).toContainText('Contents of report.md');
  await expect(tree.getByRole('treeitem', {name: 'plan.md'})).toBeVisible();
  // A refusal with a reason that no extension names shows the plain refusal.
  refuseRead = true;
  await pane.getByRole('button', {name: 'Download report.md', exact: true}).click();
  await expect(pane.getByRole('tabpanel')).toContainText('The file is unavailable. Refresh the folder and try again.');
});

test('Files tree moves by keyboard and opens a file with Enter', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const calls = await vmFiles(page, {'': [vmEntry('a.md'), vmEntry('clip.mp4', 'file', 300 * 1024 * 1024), vmEntry('Docs', 'directory'), vmEntry('z.txt')],
    'Docs': [vmEntry('inner.md')]}, {stream: () => true});
  await start(page, {files: true, hash: '#pane=files'});
  const tree = page.getByRole('tree', {name: 'Home folder'});
  const item = (name: string) => tree.getByRole('treeitem', {name});
  await expect(item('Docs')).toHaveAttribute('tabindex', '0');
  await expect(item('a.md')).toHaveAttribute('tabindex', '-1');
  await item('Docs').focus();
  await page.keyboard.press('ArrowDown');
  await expect(item('a.md')).toBeFocused();
  await expect(item('a.md')).toHaveAttribute('aria-selected', 'true');
  await page.keyboard.press('End');
  await expect(item('z.txt')).toBeFocused();
  await page.keyboard.press('Home');
  await expect(item('Docs')).toBeFocused();
  await page.keyboard.press('ArrowRight');
  await expect(item('Docs')).toHaveAttribute('aria-expanded', 'true');
  await expect(item('inner.md')).toBeVisible();
  expect(lists(calls).at(-1)!.path).toBe('Docs');
  await page.keyboard.press('ArrowRight');
  await expect(item('inner.md')).toBeFocused();
  await page.keyboard.press('ArrowLeft');
  await expect(item('Docs')).toBeFocused();
  await page.keyboard.press('ArrowLeft');
  await expect(item('Docs')).toHaveAttribute('aria-expanded', 'false');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  const pane = page.getByRole('article', {name: 'Pane: Files'});
  await expect(pane.getByRole('tab', {name: 'a.md'})).toHaveAttribute('aria-selected', 'true');
  await expect(pane.getByRole('region', {name: 'Preview: a.md'})).toContainText('Contents of a.md');
  expect(reads(calls)).toEqual([{path: 'a.md', generation: 3}]);
  // A video over 20 MiB streams from the computer when its image can stream: one stream
  // request, then the player's ranged reads; nothing is read whole, and nothing plays by itself.
  await item('clip.mp4').click();
  await page.keyboard.press('Enter');
  const video = pane.getByRole('region', {name: 'Preview: clip.mp4'}).locator('video');
  await expect(video).toHaveAttribute('src', '/workspace/files/media/' + 'T'.repeat(43));
  await expect(video).toHaveAttribute('controls', '');
  expect(await video.evaluate(element => (element as HTMLVideoElement).autoplay)).toBe(false);
  expect(calls.filter(call => call.operation === 'stream').map(call => call.body)).toEqual([{path: 'clip.mp4', generation: 3}]);
  await expect.poll(() => calls.some(call => call.operation === 'media' && /^bytes=\d+-/.test(call.body.range))).toBe(true);
  // Download saves the whole stream from the same address, without a range and without the 20 MiB read.
  const [download] = await Promise.all([page.waitForEvent('download'), pane.getByRole('button', {name: 'Download clip.mp4'}).click()]);
  expect(download.url()).toMatch(new RegExp('/workspace/files/media/' + 'T'.repeat(43) + '\\?download=[0-9a-f-]{36}$'));
  expect(download.suggestedFilename()).toBe('clip.mp4');
  await expect(video).toBeVisible();
  expect(reads(calls)).toEqual([{path: 'a.md', generation: 3}]);
});

test('Files starts a stopped computer once on first load, then on a click or Refresh, without a desktop', async ({page}) => {
  let vm = 'asleep', refuse = true;
  const calls = await vmFiles(page, {'': [vmEntry('report.md')]}, {state: () => vm,
    start: () => refuse ? {status: 409, json: {state: 'asleep', generation: null}} : undefined});
  await start(page, {files: true, hash: '#pane=files'});
  await watchDesktopStarts(page);
  const files = page.locator('#rail-files');
  // The owner (2026-10-19): when Files first shows, it starts a stopped computer itself, once.
  await expect.poll(() => starts(calls)).toEqual([{}]);
  await expect(files.getByRole('alert')).toHaveText('Your computer did not start. Refresh to try again.');
  await expect(files.getByText('Your computer is off. Refresh, or click anywhere here, to start it.')).toBeVisible();
  // No Start computer button; Refresh starts the computer when it is off.
  await expect(files.getByRole('button', {name: 'Start computer'})).toHaveCount(0);
  await expect(files.getByRole('status').first()).toHaveText('off');
  expect(reads(calls)).toHaveLength(0);
  expect(lists(calls)).toHaveLength(0);
  // The product owner (2026-10-19): a click anywhere in the Files view starts the computer, once,
  // through the Files start route ("Server start route"): no desktop opens and no control slot is taken.
  let release!: () => void;
  const held = new Promise<void>(resolve => {release = resolve;});
  await page.route('**/workspace/files/start', async route => {await held; return route.fallback();});
  await files.getByText('Your computer is off. Refresh, or click anywhere here, to start it.').click();
  await expect(files.getByText('Starting your computer…')).toBeVisible();
  await files.locator('.files-head').click();
  release();
  // A refused start shows its reason in Files; Refresh tries again.
  await expect(files.getByRole('alert')).toHaveText('Your computer did not start. Refresh to try again.');
  expect(starts(calls)).toEqual([{}, {}]);
  expect(reads(calls)).toHaveLength(0);
  refuse = false;
  await files.getByRole('button', {name: 'Refresh'}).click();
  await expect(files.getByText('Starting your computer…')).toBeVisible();
  expect(starts(calls)).toEqual([{}, {}, {}]);
  await expectNoDesktop(page);
  // When the computer that Files started is awake, the home folder lists at once, without a Refresh.
  vm = 'awake';
  await expect(files.getByRole('treeitem', {name: 'report.md'})).toBeVisible({timeout: 12_000});
  expect(lists(calls)).toHaveLength(1);
  await expectNoDesktop(page);
});

test('Files lists only an awake computer and lists the home folder once a start from Files completes', async ({page}) => {
  // Issue 203: a list before the start completed was refused, and the folder error stayed after wake.
  let state = 'asleep';
  const calls = await vmFiles(page, {'': [vmEntry('notes.md')]}, {state: () => state});
  await page.clock.install();
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  await watchDesktopStarts(page);
  // The first status after the page loads starts the stopped computer once (owner, 2026-10-19); it sends no list.
  await expect(files.getByText('Starting your computer…')).toBeVisible();
  await expect.poll(() => starts(calls)).toEqual([{}]);
  expect(lists(calls)).toHaveLength(0);
  await expectNoDesktop(page);
  // While the computer boots, status is unavailable and Files still says it is starting.
  state = 'unavailable';
  await page.clock.runFor(5100);
  await expect(files.getByText('Starting your computer…')).toBeVisible();
  expect(lists(calls)).toHaveLength(0);
  state = 'awake';
  await page.clock.runFor(5100);
  await expect(files.getByRole('treeitem', {name: 'notes.md'})).toBeVisible();
  await expect(files.getByRole('alert')).toHaveCount(0);
  expect(lists(calls)).toEqual([{path: '', after: '', revision: null, generation: null}]);
  // Later polls check the current generation without starting the computer again.
  await page.clock.runFor(5100);
  await expect.poll(() => lists(calls)).toEqual([
    {path: '', after: '', revision: null, generation: null},
    {path: '', after: '', revision: null, generation: 3},
  ]);
  expect(starts(calls)).toHaveLength(1);
  // A computer that sleeps later in the same page is not started again by itself.
  state = 'asleep';
  // A status read that is still open when the clock jumps past its 5 s limit gives unavailable until the next read.
  await expect.poll(async () => {
    await page.clock.runFor(5100);
    return (await files.getByRole('status').first().textContent())?.trim();
  }).toBe('off');
  await page.clock.runFor(5100);
  expect(starts(calls)).toHaveLength(1);
  await expectNoDesktop(page);
});

test('Files shows the computer state, not a folder error, when the edge says the computer is not awake', async ({page}) => {
  let state = 'awake';
  const calls = await vmFiles(page, {'': [vmEntry('notes.md')]}, {state: () => state,
    list: () => state === 'awake' ? undefined : {status: 409, json: {state: 'asleep', generation: null}}});
  await page.clock.install();
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  await expect(files.getByRole('treeitem', {name: 'notes.md'})).toBeVisible();
  // The computer stops between two status polls; the next list is refused with its state.
  state = 'asleep';
  await files.getByRole('button', {name: 'Refresh', exact: true}).click();
  await expect(files.getByText('Your computer is off. Refresh, or click anywhere here, to start it.')).toBeVisible();
  await expect(files.getByText('This folder is unavailable or changed. Refresh and try again.')).toHaveCount(0);
  await expect(files.getByText('Reconnecting to your computer…')).toHaveCount(0);
  await expect(files.getByRole('alert')).toHaveCount(0);
  // When the computer is awake again, the home folder is listed without a further click.
  const before = lists(calls).length;
  state = 'awake';
  await page.clock.runFor(5100);
  await expect(files.getByRole('treeitem', {name: 'notes.md'})).toBeVisible();
  expect(lists(calls)).toHaveLength(before + 1);
});

test('Files discards a delayed read and closes its tabs when the computer stops', async ({page}) => {
  let state = 'awake', started!: () => void, release!: () => void;
  const reading = new Promise<void>(resolve => {started = resolve;});
  const held = new Promise<void>(resolve => {release = resolve;});
  await vmFiles(page, {'': [vmEntry('report.txt')]}, {state: () => state, read: async () => {
    started(); await held;
    return {body: 'late private preview', headers: {'X-File-Type': 'text/plain', 'X-File-Name': 'report.txt'}};
  }});
  await page.clock.install();
  await start(page, {files: true, hash: '#pane=files'});
  await page.getByRole('treeitem', {name: 'report.txt'}).click();
  const pane = page.getByRole('article', {name: 'Pane: Files'});
  await expect(pane.getByRole('tab', {name: 'report.txt'})).toBeVisible();
  await reading;
  state = 'asleep';
  await page.clock.runFor(5100);
  await expect(page.locator('#rail-files').getByText('Your computer is off. Refresh, or click anywhere here, to start it.')).toBeVisible();
  release();
  await expect(pane.getByRole('tab')).toHaveCount(0);
  await expect(page.getByText('late private preview')).toHaveCount(0);
  await expect(page.getByRole('tree', {name: 'Home folder'})).toHaveCount(0);
});

test('Files clears the tree and the open tabs when the computer generation changes, then lists the new one', async ({page}) => {
  let generation = 3, hold = false, release!: () => void;
  const held = new Promise<void>(resolve => {release = resolve;});
  const calls = await vmFiles(page, {'': [vmEntry('report.md'), vmEntry('Docs', 'directory')], 'Docs': [vmEntry('a.md')]}, {generation: () => generation,
    list: async body => {if (hold && body.generation === null) await held;}});
  await page.clock.install();
  await start(page, {files: true, hash: '#pane=files'});
  await page.getByRole('treeitem', {name: 'Docs'}).click();
  await page.getByRole('treeitem', {name: 'report.md'}).click();
  const pane = page.getByRole('article', {name: 'Pane: Files'});
  await expect(pane.getByRole('region', {name: 'Preview: report.md'})).toBeVisible();
  hold = true;
  generation = 4;
  await page.clock.runFor(5100);
  const rail = page.locator('#rail-files');
  // While the new generation is listed, no row or tab of the old one shows, and nothing is red.
  await expect(rail.getByText('Your computer restarted. The list is refreshing…')).toBeVisible();
  await expect(pane.getByRole('tab')).toHaveCount(0);
  await expect(rail.getByRole('treeitem')).toHaveCount(0);
  await expect(rail.getByRole('alert')).toHaveCount(0);
  hold = false; release();
  // The new listing asks for the current generation without a Refresh, and the open folder lists again.
  const tree = rail.getByRole('tree', {name: 'Home folder'});
  await expect(tree.getByRole('treeitem', {name: 'a.md'})).toBeVisible();
  await expect(rail.getByText('Your computer restarted. The list is refreshing…')).toHaveCount(0);
  expect(lists(calls).slice(-2)).toEqual([{path: '', after: '', revision: null, generation: null},
    {path: 'Docs', after: '', revision: null, generation: 4}]);
  await page.getByRole('treeitem', {name: 'report.md'}).click();
  await expect(pane.getByRole('region', {name: 'Preview: report.md'})).toBeVisible();
  expect(reads(calls).at(-1)).toEqual({path: 'report.md', generation: 4});
});

test('Files explains the cleared tree on return and waits for explicit Refresh', async ({page}) => {
  const calls = await vmFiles(page, {'': [vmEntry('report.txt')]});
  await start(page, {files: true, hash: '#pane=files'});
  const rail = page.locator('#rail-files');
  await page.getByRole('treeitem', {name: 'report.txt'}).click();
  const pane = page.getByRole('article', {name: 'Pane: Files'});
  await expect(pane.getByRole('region', {name: 'Preview: report.txt'})).toBeVisible();
  const before = lists(calls).length;
  await page.evaluate(() => {
    Object.defineProperty(document, 'hidden', {configurable: true, value: true});
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await expect(rail.getByRole('tree')).toHaveCount(0);
  await expect(pane.getByRole('tab')).toHaveCount(0);
  await expect(pane.getByRole('region', {name: 'Preview: report.txt'})).toHaveCount(0);
  await page.evaluate(() => {
    Object.defineProperty(document, 'hidden', {configurable: true, value: false});
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await expect(rail.getByRole('status').first()).toHaveText('awake');
  await expect(rail.getByText('Refresh to browse your computer’s current files.')).toBeVisible();
  expect(lists(calls)).toHaveLength(before);
  await rail.getByRole('button', {name: 'Refresh', exact: true}).click();
  await expect(rail.getByRole('treeitem', {name: 'report.txt'})).toBeVisible();
  await expect(rail.getByText('Refresh to browse your computer’s current files.')).toHaveCount(0);
  expect(lists(calls)).toHaveLength(before + 1);
  expect(reads(calls)).toHaveLength(1);
});

test('Files refuses a next page of a changed folder until Refresh', async ({page}) => {
  const calls = await vmFiles(page, {'': [vmEntry('a.md'), vmEntry('b.md'), vmEntry('c.md')]}, {pageSize: 2,
    list: body => body.after ? {status: 409, json: {}} : undefined});
  await start(page, {files: true, hash: '#pane=files'});
  const tree = page.getByRole('tree', {name: 'Home folder'});
  await tree.getByRole('button', {name: 'Load more'}).click();
  await expect(tree.getByRole('alert')).toHaveText('This folder changed. Refresh to see its current files.');
  await expect(tree.locator('.files-name')).toHaveText(['a.md', 'b.md']);
  expect(lists(calls).at(-1)).toEqual({path: '', after: 'b.md', revision: vmRevision, generation: 3});
});

test('Files recovers by itself from a transient 502 or network failure of the home listing', async ({page}) => {
  const logs = filesConsole(page);
  const settle = await pendingFixtureReads(page);
  const failures = ['502', 'network'];
  const calls = await vmFiles(page, {'': [vmEntry('notes.md')]});
  await page.route('**/workspace/files/list', route => {
    const failure = failures.shift();
    if (!failure) return route.fallback();
    calls.push({operation: 'list', body: route.request().postDataJSON()});
    return failure === '502' ? route.fulfill({status: 502, body: 'Bad gateway'}) : route.abort('failed');
  });
  await page.clock.install({time: new Date('2026-10-18T13:05:30Z')});
  await page.clock.pauseAt(new Date('2026-10-18T13:06:00Z'));
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  await expect(files.getByText('Reconnecting to your computer…')).toBeVisible();
  await expect(files.getByRole('alert')).toHaveCount(0);
  await stepRequestClock(page, 1100, {settle});
  await expect.poll(() => lists(calls).length).toBe(2);
  await expect(files.getByText('Reconnecting to your computer…')).toBeVisible();
  await stepRequestClock(page, 3100, {settle});
  await expect(files.getByRole('treeitem', {name: 'notes.md'})).toBeVisible();
  await expect(files.getByRole('alert')).toHaveCount(0);
  await expect(files.getByText('Reconnecting to your computer…')).toHaveCount(0);
  // Each retry asked for the status before it listed again.
  const order = calls.map(call => call.operation).filter(operation => operation === 'status' || operation === 'list').join(' ');
  expect(order).toMatch(/list( status)+ list( status)+ list/);
  expect(lists(calls)).toHaveLength(3);
  // The console names the reason class only, never a path or a file name.
  expect(logs.some(line => line.includes('(server)'))).toBe(true);
  expect(logs.some(line => line.includes('(network)'))).toBe(true);
  expect(logs.join('\n')).not.toContain('notes.md');
});

for (const [label, answer, message] of [
  ['an unreachable computer', 'abort', 'Files could not reach your computer. Try again.'],
  ['a failing service', {status: 503, body: ''}, 'The Files service did not answer. Try again.'],
  ['a refusal of the home folder', {status: 404, json: {}}, 'Your computer did not send its files. Try again.'],
] as const) test(`Files shows a plain error with Retry after the automatic retries fail for ${label}`, async ({page}) => {
  const settle = await pendingFixtureReads(page);
  let fail = true;
  const calls = await vmFiles(page, {'': [vmEntry('notes.md')]});
  await page.route('**/workspace/files/list', route => {
    if (!fail) return route.fallback();
    calls.push({operation: 'list', body: route.request().postDataJSON()});
    return answer === 'abort' ? route.abort('failed') : route.fulfill(answer);
  });
  await page.clock.install({time: new Date('2026-10-18T13:05:30Z')});
  // Only explicit advances move the clock; runner load must not spend a status/probe deadline.
  await page.clock.pauseAt(new Date('2026-10-18T13:06:00Z'));
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  await expect(files.getByText('Reconnecting to your computer…')).toBeVisible();
  for (const [delay, count] of [[1100, 2], [3100, 3], [8100, 4]] as const) {
    await expect(files.getByRole('alert')).toHaveCount(0);
    // Steps with settled replies: a one-shot jump can expire the status or probe deadline of a
    // read that is still on the way, and the retry then sees no awake computer.
    await stepRequestClock(page, delay, {settle});
    await expect.poll(() => lists(calls).length).toBe(count);
  }
  await expect(files.getByRole('alert')).toHaveText(message);
  await expect(files.getByText('This folder is unavailable or changed. Refresh and try again.')).toHaveCount(0);
  await expect(files.getByText('Reconnecting to your computer…')).toHaveCount(0);
  // No further automatic list after the last retry.
  // Let successful status/probe replies settle between advances rather than time them out in one jump.
  await stepRequestClock(page, 20000, {step: 4000, settle});
  expect(lists(calls)).toHaveLength(4);
  await expect(files.getByRole('button', {name: 'Retry', exact: true})).toBeVisible();
  fail = false;
  const manualRetry = lists(calls).length;
  await files.getByRole('button', {name: 'Retry', exact: true}).click();
  await expect(files.getByRole('treeitem', {name: 'notes.md'})).toBeVisible();
  await expect(files.getByRole('alert')).toHaveCount(0);
  // Recovery can start polling again. Check the request from the manual click.
  expect(lists(calls)[manualRetry]).toEqual({path: '', after: '', revision: null, generation: null});
});

test('Files retries the home folder when its revision changes while pages are read again', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const logs = filesConsole(page);
  const folders = {'': [vmEntry('a.md'), vmEntry('b.md'), vmEntry('c.md')]};
  let revision = vmRevision, refuse = 0;
  const calls = await vmFiles(page, folders, {pageSize: 2, revision: () => revision,
    list: body => body.after && refuse > 0 && refuse-- ? {status: 404, json: {}} : undefined});
  await page.clock.install();
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files'), tree = files.getByRole('tree', {name: 'Home folder'});
  await tree.getByRole('button', {name: 'Load more'}).click();
  await expect(tree.locator('.files-name')).toHaveText(['a.md', 'b.md', 'c.md']);
  // A bot adds a file, and the directory changes again between the first page and the next one.
  folders[''].splice(1, 0, vmEntry('added.md')); revision = 'b'.repeat(64); refuse = 1;
  await page.clock.runFor(5100);
  await expect.poll(() => logs.some(line => line.includes('(changed)'))).toBe(true);
  // The old rows stay, marked out of date, while the listing retries; nothing is cleared.
  await expect(tree.locator('.files-name')).toHaveText(['a.md', 'b.md', 'c.md']);
  await page.clock.runFor(1100);
  await expect(tree.locator('.files-name')).toHaveText(['a.md', 'added.md', 'b.md', 'c.md']);
  await expect(files.getByRole('alert')).toHaveCount(0);
  // The retry read every page again under one revision and the current generation.
  expect(lists(calls).slice(-2)).toEqual([{path: '', after: '', revision: null, generation: 3},
    {path: '', after: 'added.md', revision: 'b'.repeat(64), generation: 3}]);
});

test('Files lists the home folder again by itself after a visible tree loses the computer for a moment', async ({page}) => {
  let state = 'awake';
  const calls = await vmFiles(page, {'': [vmEntry('notes.md')]}, {state: () => state});
  await page.clock.install();
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  await expect(files.getByRole('treeitem', {name: 'notes.md'})).toBeVisible();
  // For example while the service restarts: the status is unavailable, and the tree is cleared.
  state = 'unavailable';
  await page.clock.runFor(5100);
  await expect(files.getByRole('treeitem')).toHaveCount(0);
  const before = lists(calls).length;
  state = 'awake';
  await page.clock.runFor(5100);
  await expect(files.getByRole('treeitem', {name: 'notes.md'})).toBeVisible();
  await expect(files.getByRole('alert')).toHaveCount(0);
  expect(lists(calls).slice(before)[0]).toEqual({path: '', after: '', revision: null, generation: null});
});

test('Files never shows a listing of another generation as current and lists again when the status agrees', async ({page}) => {
  let status = 3;
  const listed = 4;
  const calls = await vmFiles(page, {'': [vmEntry('new.md')]}, {generation: () => status,
    list: body => ({json: {generation: listed, revision: vmRevision, next: null, entries: [vmEntry(body.path ? 'x' : 'new.md')]}})});
  await page.clock.install();
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  // The list answered a generation that the status does not name yet: no row shows, nothing is red.
  await expect.poll(() => lists(calls).length).toBe(1);
  await expect(files.getByText('Your computer restarted. The list is refreshing…')).toBeVisible();
  await expect(files.getByRole('tree')).toHaveCount(0);
  await expect(files.getByRole('alert')).toHaveCount(0);
  status = 4;
  await page.clock.runFor(1100);
  await expect(files.getByRole('treeitem', {name: 'new.md'})).toBeVisible();
  await files.getByRole('treeitem', {name: 'new.md'}).click();
  await expect(page.getByRole('region', {name: 'Preview: new.md'})).toBeVisible();
  expect(reads(calls).at(-1)).toEqual({path: 'new.md', generation: 4});
});

for (const width of [1440, 390]) test(`Files uploads chosen files into the selected folder at ${width}px`, async ({page}) => {
  await page.setViewportSize({width, height: 900});
  const folders = {'': [vmEntry('Docs', 'directory')], 'Docs': [] as ReturnType<typeof vmEntry>[]};
  await vmFiles(page, folders);
  const uploads = await vmUploads(page, folders, path => /same\.txt$|\.exe$/.test(path));
  await start(page, {files: true, hash: '#pane=files'});
  const explorer = width < 500 ? page.getByRole('article', {name: 'Pane: Files'}) : page.locator('#rail-files');
  await expect(explorer.getByRole('button', {name: 'Upload files to ~/', exact: true})).toBeVisible();
  await explorer.getByRole('treeitem', {name: 'Docs', exact: true}).click();
  const button = explorer.getByRole('button', {name: 'Upload files to ~/Docs/', exact: true});
  await expect(button).toBeVisible();
  await expect(explorer.locator('form')).toHaveCount(0);
  const chooser = page.waitForEvent('filechooser');
  await button.click();
  await (await chooser).setFiles({name: 'new.txt', mimeType: 'text/plain', buffer: Buffer.from('new text')});
  await expect(explorer.getByRole('status').filter({hasText: 'Uploaded new.txt to ~/Docs/.'})).toBeVisible();
  await expect(explorer.getByRole('treeitem', {name: 'new.txt', exact: true})).toBeVisible();
  expect(uploads).toEqual([{path: 'Docs/new.txt', data: 'new text'}]);
  // A file inside a folder is selected: its folder is the destination.
  await explorer.getByRole('treeitem', {name: 'new.txt', exact: true}).click();
  // On a phone the file opens full screen; the way back keeps it selected.
  if (width < 500) await explorer.getByRole('button', {name: '‹ Docs'}).click();
  await expect(explorer.getByRole('button', {name: 'Upload files to ~/Docs/', exact: true})).toBeVisible();
  // A refused upload says so on the same line and is never sent again.
  await chooseFiles(page, explorer, 'Docs/', {name: 'same.txt', mimeType: 'text/plain', buffer: Buffer.from('x')});
  await expect(explorer.getByRole('alert')).toContainText('same.txt: Upload not confirmed. Refresh the folder before trying again.');
  expect(uploads.map(upload => upload.path)).toEqual(['Docs/new.txt', 'Docs/same.txt']);
  await explorer.getByRole('button', {name: 'Dismiss upload message'}).click();
  await expect(explorer.getByRole('alert')).toHaveCount(0);
  // CASA 5.2.1: the server refuses a type that is not on its list, and the page says which types it takes.
  await chooseFiles(page, explorer, 'Docs/', {name: 'run.exe', mimeType: 'application/octet-stream', buffer: Buffer.from('MZ')});
  await expect(explorer.getByRole('alert')).toContainText('run.exe: This type of file is not accepted.');
  await explorer.getByRole('button', {name: 'Dismiss upload message'}).click();
  // Hidden and oversized names are refused in the page and are not sent.
  await chooseFiles(page, explorer, 'Docs/', {name: '.env', mimeType: 'text/plain', buffer: Buffer.from('x')});
  await expect(explorer.getByRole('alert')).toContainText('.env cannot be uploaded.');
  expect(uploads).toHaveLength(3);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(await explorer.evaluate(e => e.scrollWidth <= e.clientWidth)).toBe(true);
});

test('Files uploads files dropped from the device on a folder, a file row, or the tree', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = {'': [vmEntry('Docs', 'directory'), vmEntry('top.txt')], 'Docs': [vmEntry('inside.txt')] as ReturnType<typeof vmEntry>[]};
  await vmFiles(page, folders);
  const uploads = await vmUploads(page, folders, path => path === 'b2.txt');
  await start(page, {files: true, hash: '#pane=files'});
  const rail = page.locator('#rail-files'), tree = rail.getByRole('tree', {name: 'Home folder'});
  const docs = tree.getByRole('treeitem', {name: 'Docs', exact: true});
  // A drag over a folder marks it as the drop target; leaving clears the mark.
  await dragFiles(page, docs, [{name: 'a.txt', text: 'A'}], false);
  await expect(docs).toHaveClass(/drop-target/);
  await docs.dispatchEvent('dragleave');
  await expect(rail.locator('.drop-target')).toHaveCount(0);
  await dragFiles(page, docs, [{name: 'a.txt', text: 'A'}]);
  await expect(rail.getByRole('status').filter({hasText: 'Uploaded a.txt to ~/Docs/.'})).toBeVisible();
  await expect(docs).toHaveAttribute('aria-expanded', 'true');
  await expect(tree.getByRole('treeitem', {name: 'a.txt', exact: true})).toBeVisible();
  // A file row is dropped into its own folder.
  await dragFiles(page, tree.getByRole('treeitem', {name: 'inside.txt'}), [{name: 'b.txt', text: 'B'}, {name: 'c.txt', text: 'C'}]);
  await expect(rail.getByRole('status').filter({hasText: 'Uploaded 2 files to ~/Docs/.'})).toBeVisible();
  // A drop on the tree itself goes to Home and marks the whole tree.
  await dragFiles(page, tree, [{name: 'home.txt', text: 'H'}], false);
  await expect(tree).toHaveClass(/drop-target/);
  await tree.dispatchEvent('drop', {dataTransfer: await page.evaluateHandle(() => {
    const value = new DataTransfer(); value.items.add(new File(['H'], 'home.txt')); return value;})});
  await expect(rail.getByRole('status').filter({hasText: 'Uploaded home.txt to ~/.'})).toBeVisible();
  await expect(rail.locator('.drop-target')).toHaveCount(0);
  // A drop on a home file goes to Home. The first failure stops the rest.
  await dragFiles(page, tree.getByRole('treeitem', {name: 'top.txt'}), [{name: 'b2.txt', text: 'x'}, {name: 'never.txt', text: 'x'}]);
  await expect(rail.getByRole('alert')).toContainText('b2.txt: Upload not confirmed.');
  await expect(rail.getByRole('alert')).toContainText('1 more not sent.');
  expect(uploads.map(upload => upload.path)).toEqual(['Docs/a.txt', 'Docs/b.txt', 'Docs/c.txt', 'home.txt', 'b2.txt']);
  // A drag of text, not files, is not a drop target.
  const text = await page.evaluateHandle(() => {const value = new DataTransfer(); value.setData('text/plain', 'x'); return value;});
  await docs.dispatchEvent('dragover', {dataTransfer: text});
  await expect(rail.locator('.drop-target')).toHaveCount(0);
});

test('Files creates folders, renames and moves with the keyboard, the context menu and Move to…', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = manageFolders();
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const rail = page.locator('#rail-files'), tree = rail.getByRole('tree', {name: 'Home folder'});
  await expect(tree.getByRole('treeitem', {name: /^a\.txt/})).toBeVisible();
  // New folder in Home.
  await rail.getByRole('button', {name: 'New folder in ~/', exact: true}).click();
  const folderName = rail.getByRole('textbox', {name: 'New folder name in ~/'});
  await expect(folderName).toBeFocused();
  await folderName.fill('.hidden');
  await folderName.press('Enter');
  await expect(rail.getByRole('alert')).toHaveText('A name cannot start with a dot.');
  await folderName.fill('Plans');
  await folderName.press('Enter');
  await expect(rail.getByRole('status').filter({hasText: 'Created ~/Plans/.'})).toBeVisible();
  await expect(tree.getByRole('treeitem', {name: /^Plans/})).toBeVisible();
  // F2 renames; Escape cancels without a change.
  const file = tree.getByRole('treeitem', {name: /^a\.txt/});
  await file.focus();
  await file.press('F2');
  const rename = rail.getByRole('textbox', {name: 'New name for a.txt'});
  await expect(rename).toBeFocused();
  await rename.press('Escape');
  await expect(rename).toHaveCount(0);
  await expect(file).toBeFocused();
  await file.press('F2');
  await rename.fill('b.txt');
  await rename.press('Enter');
  await expect(rail.getByRole('status').filter({hasText: 'Renamed a.txt to b.txt.'})).toBeVisible();
  const renamed = tree.getByRole('treeitem', {name: /^b\.txt/});
  await expect(renamed).toBeVisible();
  // A name that exists is refused by the computer and nothing changes.
  await renamed.focus();
  await renamed.press('F2');
  await rail.getByRole('textbox', {name: 'New name for b.txt'}).fill('notes.md');
  await rail.getByRole('textbox', {name: 'New name for b.txt'}).press('Enter');
  await expect(rail.getByRole('alert')).toContainText('That name is already used there. Nothing changed.');
  // Shift+F10 opens the actions menu; Escape closes it and returns to the row.
  await renamed.focus();
  await renamed.press('Shift+F10');
  const menu = page.getByRole('menu', {name: 'Actions for b.txt'});
  await expect(menu.getByRole('menuitem')).toHaveText(['Rename', 'Move to…', 'Move to Trash']);
  await expect(menu.getByRole('menuitem', {name: 'Rename'})).toBeFocused();
  await page.keyboard.press('ArrowDown');
  await expect(menu.getByRole('menuitem', {name: 'Move to…'})).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(menu).toHaveCount(0);
  await expect(renamed).toBeFocused();
  // The context menu offers Move to…, a folder picker.
  await renamed.click({button: 'right'});
  await menu.getByRole('menuitem', {name: 'Move to…'}).click();
  const dialog = page.getByRole('dialog', {name: 'Move b.txt to…'});
  await expect(dialog.getByRole('radio', {name: '~/ (current folder)'})).toBeDisabled();
  await dialog.getByRole('radio', {name: '~/Reports/'}).check();
  await dialog.getByRole('button', {name: 'Move here'}).click();
  await expect(rail.getByRole('status').filter({hasText: 'Moved b.txt to ~/Reports/.'})).toBeVisible();
  await expect(tree.getByRole('treeitem', {name: /^Reports/})).toHaveAttribute('aria-expanded', 'true');
  await expect(tree.getByRole('treeitem', {name: /^b\.txt/})).toHaveAttribute('aria-level', '2');
  // A folder's menu also offers New folder here; a folder cannot move into itself.
  await tree.getByRole('treeitem', {name: /^Docs/}).getByRole('button', {name: 'Actions for Docs'}).click();
  await expect(page.getByRole('menu', {name: 'Actions for Docs'}).getByRole('menuitem')).toHaveText(['Rename', 'Move to…', 'New folder here', 'Move to Trash']);
  await page.getByRole('menu', {name: 'Actions for Docs'}).getByRole('menuitem', {name: 'Move to…'}).click();
  await expect(page.getByRole('dialog', {name: 'Move Docs to…'}).getByRole('radio', {name: '~/Docs/', exact: true})).toBeDisabled();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(changes.map(change => [change.route, change.body])).toEqual([
    ['mkdir', {path: 'Plans', generation: 3}],
    ['move', {path: 'a.txt', destination: 'b.txt', generation: 3}],
    ['move', {path: 'b.txt', destination: 'notes.md', generation: 3}],
    ['move', {path: 'b.txt', destination: 'Reports/b.txt', generation: 3}]]);
});

test('Files moves a file or folder dragged onto a folder, but not into itself or its own folder', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = manageFolders();
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const rail = page.locator('#rail-files'), tree = rail.getByRole('tree', {name: 'Home folder'});
  const docs = tree.getByRole('treeitem', {name: /^Docs/}), reports = tree.getByRole('treeitem', {name: /^Reports/});
  const transfer = await page.evaluateHandle(() => new DataTransfer());
  const file = tree.getByRole('treeitem', {name: /^notes\.md/});
  await file.dispatchEvent('dragstart', {dataTransfer: transfer});
  await tree.dispatchEvent('dragover', {dataTransfer: transfer});
  await expect(rail.locator('.drop-target')).toHaveCount(0);
  await reports.dispatchEvent('dragover', {dataTransfer: transfer});
  await expect(reports).toHaveClass(/drop-target/);
  await reports.dispatchEvent('drop', {dataTransfer: transfer});
  await expect(rail.getByRole('status').filter({hasText: 'Moved notes.md to ~/Reports/.'})).toBeVisible();
  await expect(rail.locator('.drop-target')).toHaveCount(0);
  // A folder is not a target for itself; Home is a target for a folder inside Docs.
  await docs.click();
  const inner = tree.getByRole('treeitem', {name: /^Inner/});
  await docs.dispatchEvent('dragstart', {dataTransfer: transfer});
  await docs.dispatchEvent('dragover', {dataTransfer: transfer});
  await expect(rail.locator('.drop-target')).toHaveCount(0);
  await inner.dispatchEvent('dragover', {dataTransfer: transfer});
  await expect(rail.locator('.drop-target')).toHaveCount(0);
  await docs.dispatchEvent('dragend', {dataTransfer: transfer});
  await inner.dispatchEvent('dragstart', {dataTransfer: transfer});
  await tree.dispatchEvent('dragover', {dataTransfer: transfer});
  await expect(tree).toHaveClass(/drop-target/);
  await tree.dispatchEvent('drop', {dataTransfer: transfer});
  await expect(rail.getByRole('status').filter({hasText: 'Moved Inner to ~/.'})).toBeVisible();
  expect(changes.map(change => change.body)).toEqual([
    {path: 'notes.md', destination: 'Reports/notes.md', generation: 3}, {path: 'Docs/Inner', destination: 'Inner', generation: 3}]);
});

test('Files moves items to Trash with Undo, and restores or deletes them for ever from Trash after a confirmation', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = manageFolders();
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const rail = page.locator('#rail-files'), tree = rail.getByRole('tree', {name: 'Home folder'});
  const docs = tree.getByRole('treeitem', {name: /^Docs/});
  // The Delete key moves a folder and everything in it to Trash; Undo puts it back.
  await docs.focus();
  await docs.press('Delete');
  const status = rail.getByRole('status').filter({hasText: 'Moved Docs and 2 items in it to Trash.'});
  await expect(status).toBeVisible();
  await expect(docs).toHaveCount(0);
  await rail.getByRole('button', {name: 'Undo'}).click();
  await expect(rail.getByRole('status').filter({hasText: 'Restored Docs to ~/.'})).toBeVisible();
  await expect(docs).toBeVisible();
  // The menu moves a file to Trash; Trash lists both with their original place.
  await docs.getByRole('button', {name: 'Actions for Docs'}).click();
  await page.getByRole('menu', {name: 'Actions for Docs'}).getByRole('menuitem', {name: 'Move to Trash'}).click();
  await tree.getByRole('treeitem', {name: /^notes\.md/}).click({button: 'right'});
  await page.getByRole('menu', {name: 'Actions for notes.md'}).getByRole('menuitem', {name: 'Move to Trash'}).click();
  await expect(rail.getByRole('status').filter({hasText: 'Moved notes.md to Trash.'})).toBeVisible();
  await rail.getByRole('button', {name: 'Trash', exact: true}).click();
  const trash = rail.getByRole('region', {name: 'Trash'});
  await expect(trash.getByRole('list', {name: 'Items in Trash'}).getByRole('listitem')).toHaveCount(2);
  await expect(trash.getByRole('listitem').first()).toContainText('notes.md');
  await expect(trash.getByRole('listitem').nth(1)).toContainText('Docs/');
  await expect(trash.getByRole('listitem').nth(1)).toContainText('from ~/ · 2 items');
  await expect(rail.getByRole('tree')).toHaveCount(0);
  await trash.getByRole('button', {name: 'Restore Docs'}).click();
  await expect(trash.getByRole('listitem')).toHaveCount(1);
  // Delete for ever asks first; Cancel sends nothing.
  await trash.getByRole('button', {name: 'Delete notes.md for ever'}).click();
  const confirm = trash.getByRole('alertdialog');
  await expect(confirm).toContainText('Delete notes.md for ever? This cannot be undone.');
  await confirm.getByRole('button', {name: 'Cancel'}).click();
  expect(changes.filter(change => change.route === 'purge')).toHaveLength(0);
  await trash.getByRole('button', {name: 'Delete notes.md for ever'}).click();
  await confirm.getByRole('button', {name: 'Delete for ever'}).click();
  await expect(rail.getByRole('status').filter({hasText: 'Deleted notes.md for ever.'})).toBeVisible();
  await expect(trash.getByText('Trash is empty.')).toBeVisible();
  // Empty trash asks with the count.
  await trash.getByRole('button', {name: '‹ Files'}).click();
  await tree.getByRole('treeitem', {name: /^Docs/}).focus();
  await page.keyboard.press('Delete');
  await expect(rail.getByRole('status').filter({hasText: 'Moved Docs and 2 items in it to Trash.'})).toBeVisible();
  await rail.getByRole('button', {name: 'Trash', exact: true}).click();
  await trash.getByRole('button', {name: 'Empty trash'}).click();
  await expect(confirm).toContainText('Delete everything in Trash for ever? 1 entry with 3 items. This cannot be undone.');
  await confirm.getByRole('button', {name: 'Delete for ever'}).click();
  await expect(trash.getByText('Trash is empty.')).toBeVisible();
  expect(changes.map(change => change.route)).toEqual(['trash', 'restore', 'trash', 'trash', 'trash-list', 'restore', 'purge', 'trash', 'trash-list', 'empty', 'trash-list']);
});

test('Files asks before Move to Trash from the Delete key, the menu, the selection button and a selected row', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = manageFolders();
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders);
  const {data, saved} = await askingFiles(page);
  await start(page, {data, files: true, hash: '#pane=files'});
  const rail = page.locator('#rail-files'), tree = rail.getByRole('tree', {name: 'Home folder'});
  const ask = rail.getByRole('alertdialog'), docs = tree.getByRole('treeitem', {name: /^Docs/});
  const confirm = ask.getByRole('button', {name: 'Move to Trash', exact: true});
  // The Delete key asks; Escape and Cancel change nothing and return focus to the row.
  await docs.focus();
  await docs.press('Delete');
  await expect(ask).toHaveAccessibleName('Move Docs to Trash?');
  await expect(ask).toContainText('Trash keeps it with everything in it until you delete it for ever, and Undo is available.');
  await expect(ask.getByRole('checkbox', {name: "Don't ask again"})).not.toBeChecked();
  await expect(confirm).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(ask).toHaveCount(0);
  await expect(docs).toBeFocused();
  await docs.press('Delete');
  await ask.getByRole('button', {name: 'Cancel', exact: true}).click();
  await expect(ask).toHaveCount(0);
  await expect(docs).toBeFocused();
  expect(changes).toEqual([]);
  // Enter confirms; Undo stays; focus returns to the tree.
  await docs.press('Delete');
  await expect(confirm).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(rail.getByRole('status').filter({hasText: 'Moved Docs and 2 items in it to Trash.'})).toBeVisible();
  await expect(docs).toHaveCount(0);
  await expect(tree.locator('[role=treeitem][tabindex="0"]')).toBeFocused();
  await rail.getByRole('button', {name: 'Undo'}).click();
  await expect(docs).toBeVisible();
  // The row menu asks too.
  await tree.getByRole('treeitem', {name: /^notes\.md/}).click({button: 'right'});
  await page.getByRole('menu', {name: 'Actions for notes.md'}).getByRole('menuitem', {name: 'Move to Trash'}).click();
  await expect(ask).toHaveAccessibleName('Move notes.md to Trash?');
  await expect(ask).toContainText('Trash keeps it until you delete it for ever, and Undo is available.');
  await expect(confirm).toBeFocused();
  expect(changes.map(change => change.route)).toEqual(['trash', 'restore']);
  await confirm.click();
  await expect(rail.getByRole('status').filter({hasText: 'Moved notes.md to Trash.'})).toBeVisible();
  // A selection asks with its count from the toolbar, the Delete key and a selected row's menu.
  await rail.getByRole('checkbox', {name: 'Select a.txt', exact: true}).check();
  await rail.getByRole('checkbox', {name: 'Select Reports', exact: true}).check();
  const selection = rail.getByRole('group', {name: 'Selected files'});
  const toolbar = selection.getByRole('button', {name: 'Move to Trash', exact: true});
  await toolbar.click();
  await expect(ask).toHaveAccessibleName('Move 2 items to Trash?');
  await expect(ask).toContainText('Trash keeps them until you delete them for ever, and Undo is available.');
  await ask.getByRole('button', {name: 'Cancel', exact: true}).click();
  await expect(toolbar).toBeFocused();
  await expect(selection).toContainText('2 selected');
  await tree.getByRole('treeitem', {name: /^a\.txt/}).focus();
  await page.keyboard.press('Delete');
  await expect(ask).toHaveAccessibleName('Move 2 items to Trash?');
  await page.keyboard.press('Escape');
  await expect(selection).toContainText('2 selected');
  await tree.getByRole('treeitem', {name: /^a\.txt/}).click({button: 'right'});
  await page.getByRole('menu', {name: 'Actions for a.txt'}).getByRole('menuitem', {name: 'Move 2 items to Trash'}).click();
  await expect(ask).toHaveAccessibleName('Move 2 items to Trash?');
  expect(changes.map(change => change.route)).toEqual(['trash', 'restore', 'trash']);
  await confirm.click();
  await expect(rail.getByRole('status').filter({hasText: '2 of 2 items moved to Trash.'})).toBeVisible();
  expect(changes.slice(-2).map(change => change.body.path).sort()).toEqual(['Reports', 'a.txt']);
  await expect(rail.getByRole('button', {name: 'Undo'})).toBeVisible();
  expect(saved).toEqual([]);
});

test("Files keeps Don't ask again across a reload, Appearance turns the question back on, and Delete for ever always asks", async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = manageFolders();
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders);
  const {data, saved} = await askingFiles(page);
  await start(page, {data, files: true, hash: '#pane=files'});
  const rail = page.locator('#rail-files'), tree = rail.getByRole('tree', {name: 'Home folder'});
  const ask = rail.getByRole('alertdialog', {name: /to Trash\?$/});
  await tree.getByRole('treeitem', {name: /^a\.txt/}).focus();
  await page.keyboard.press('Delete');
  await ask.getByRole('checkbox', {name: "Don't ask again"}).check();
  await ask.getByRole('button', {name: 'Move to Trash', exact: true}).click();
  await expect(rail.getByRole('status').filter({hasText: 'Moved a.txt to Trash.'})).toBeVisible();
  await expect.poll(() => saved).toEqual([false]);
  // After a reload the Delete key and the menu move at once, with Undo.
  await reopen(page, '#pane=files');
  await tree.getByRole('treeitem', {name: /^notes\.md/}).focus();
  await page.keyboard.press('Delete');
  await expect(rail.getByRole('status').filter({hasText: 'Moved notes.md to Trash.'})).toBeVisible();
  await expect(rail.getByRole('button', {name: 'Undo'})).toBeVisible();
  await tree.getByRole('treeitem', {name: /^Reports/}).click({button: 'right'});
  await page.getByRole('menu', {name: 'Actions for Reports'}).getByRole('menuitem', {name: 'Move to Trash'}).click();
  await expect(rail.getByRole('status').filter({hasText: /^Moved Reports( and 0 items in it)? to Trash\./})).toBeVisible();
  await expect(ask).toHaveCount(0);
  expect(changes.map(change => change.route)).toEqual(['trash', 'trash', 'trash']);
  // Delete for ever and Empty trash still ask.
  await rail.getByRole('button', {name: 'Trash', exact: true}).click();
  const trash = rail.getByRole('region', {name: 'Trash'});
  await trash.getByRole('button', {name: 'Delete notes.md for ever'}).click();
  await expect(trash.getByRole('alertdialog')).toContainText('Delete notes.md for ever? This cannot be undone.');
  await trash.getByRole('alertdialog').getByRole('button', {name: 'Cancel'}).click();
  await trash.getByRole('button', {name: 'Empty trash'}).click();
  await expect(trash.getByRole('alertdialog')).toContainText('Delete everything in Trash for ever?');
  await trash.getByRole('alertdialog').getByRole('button', {name: 'Cancel'}).click();
  expect(changes.filter(change => ['purge', 'empty'].includes(change.route))).toEqual([]);
  // The Appearance page shows the choice and turns the question back on for every device.
  await reopen(page, '#drawer=account&section=appearance');
  const choice = page.locator('#account-page-appearance').getByRole('checkbox', {name: 'Ask before moving files to Trash'});
  await expect(choice).not.toBeChecked();
  // The owner (2026-11-02): the checkbox sits before its words on one row.
  const words = (await page.locator('#account-page-appearance .files-preference-choice > span').boundingBox())!, box = (await choice.boundingBox())!;
  expect(box.x + box.width).toBeLessThanOrEqual(words.x);
  expect(Math.abs(box.y + box.height / 2 - (words.y + words.height / 2))).toBeLessThan(4);
  await choice.check();
  await expect(page.locator('#account-page-appearance').getByRole('status').filter({hasText: 'Files will ask before moving items to Trash.'})).toBeVisible();
  expect(saved).toEqual([false, true]);
  await reopen(page, '#pane=files');
  await tree.getByRole('treeitem', {name: /^Docs/}).focus();
  await page.keyboard.press('Delete');
  await expect(ask).toHaveAccessibleName('Move Docs to Trash?');
  expect(changes.filter(change => change.route === 'trash')).toHaveLength(3);
});

test('Files says an unconfirmed change was not confirmed and never sends it again', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = manageFolders();
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders, route => route === 'trash' ? {status: 404, body: 'Change not confirmed.'} : undefined);
  await start(page, {files: true, hash: '#pane=files'});
  const rail = page.locator('#rail-files'), file = rail.getByRole('treeitem', {name: /^notes\.md/});
  await file.focus();
  await file.press('Delete');
  await expect(rail.getByRole('alert')).toHaveText('Change not confirmed. Refresh before trying again.×');
  await expect(rail.getByRole('button', {name: 'Undo'})).toHaveCount(0);
  await page.waitForTimeout(300);
  expect(changes).toHaveLength(1);
});

test('Files on a phone offers the row actions and Move to… with 44 px targets', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  const folders = manageFolders();
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders);
  await start(page, {files: true});
  await page.getByRole('button', {name: 'More', exact: true}).click();
  await page.getByRole('dialog', {name: 'More', exact: true}).getByRole('button', {name: 'Files', exact: true}).click();
  const files = page.getByRole('article', {name: 'Pane: Files'});
  const tree = files.getByRole('tree', {name: 'Home folder'});
  const actions = tree.getByRole('button', {name: 'Actions for notes.md'});
  await expect(actions).toBeVisible();
  for (const control of [actions, files.getByRole('button', {name: 'Trash', exact: true}), files.getByRole('button', {name: 'New folder in ~/', exact: true})]) {
    const box = (await control.boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(44);
    expect(box.width).toBeGreaterThanOrEqual(44);
  }
  await actions.click();
  const menu = page.getByRole('menu', {name: 'Actions for notes.md'});
  for (const item of await menu.getByRole('menuitem').all()) expect((await item.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  await menu.getByRole('menuitem', {name: 'Move to…'}).click();
  const dialog = page.getByRole('dialog', {name: 'Move notes.md to…'});
  await dialog.getByText('~/Docs/').click();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await dialog.getByRole('button', {name: 'Move here'}).click();
  await expect(files.getByRole('status').filter({hasText: 'Moved notes.md to ~/Docs/.'})).toBeVisible();
  await files.getByRole('button', {name: 'Trash', exact: true}).click();
  await expect(files.getByRole('region', {name: 'Trash'})).toContainText('Trash is empty.');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(changes.map(change => change.route)).toEqual(['move', 'trash-list']);
});

test('Files shows no manage actions when the image does not accept them', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = manageFolders();
  await vmFiles(page, folders, {manage: () => false});
  const {changes} = await vmManage(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const rail = page.locator('#rail-files'), file = rail.getByRole('treeitem', {name: /^notes\.md/});
  await expect(file).toBeVisible();
  await expect(rail.getByRole('button', {name: /^New folder/})).toHaveCount(0);
  await expect(rail.getByRole('button', {name: 'Trash', exact: true})).toHaveCount(0);
  await expect(rail.getByRole('button', {name: /^Actions for/})).toHaveCount(0);
  await file.focus();
  for (const key of ['F2', 'Delete', 'Shift+F10']) await file.press(key);
  await file.click({button: 'right'});
  await expect(page.getByRole('menu')).toHaveCount(0);
  await expect(rail.getByRole('textbox')).toHaveCount(0);
  await expect(file).not.toHaveAttribute('draggable', 'true');
  await expect(rail.getByRole('checkbox')).toHaveCount(0);
  expect(changes).toHaveLength(0);
});

test('Files hides upload and refuses drops when the image does not accept uploads', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = {'': [vmEntry('Docs', 'directory')], 'Docs': [] as ReturnType<typeof vmEntry>[]};
  await vmFiles(page, folders, {upload: () => false});
  const uploads = await vmUploads(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const rail = page.locator('#rail-files'), docs = rail.getByRole('treeitem', {name: 'Docs', exact: true});
  await expect(docs).toBeVisible();
  await expect(rail.getByRole('button', {name: /^Upload files/})).toHaveCount(0);
  await dragFiles(page, docs, [{name: 'a.txt', text: 'A'}]);
  await expect(rail.locator('.drop-target')).toHaveCount(0);
  expect(uploads).toHaveLength(0);
});

test('Files on a phone opens the tree from More and each file full screen with Download', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  const prefix = 'Release readiness review for the reporting workspace rollout – ';
  const name = prefix + 'final approved.txt';
  const draft = prefix + 'internal draft.txt';
  const calls = await vmFiles(page, {'': [vmEntry('Contracts', 'directory'), vmEntry(name), vmEntry(draft)], 'Contracts': [vmEntry('indemnity.md')]});
  let releaseHistory!: () => void;
  const history = new Promise<void>(resolve => { releaseHistory = resolve; });
  await start(page, {files: true, hash: '#conversation=' + conversation, chat: async action => {
    if (action !== 'history_page') return;
    await history;
    return {json: {turns: [{message: '00000000-0000-4000-8000-000000000001', cursor: 1,
      run: '10000000-0000-4000-8000-000000000001', text: 'Question', chunks: ['Answer'], state: 'completed', outcome: 'completed',
      started_at: Date.now() / 1000 - 60, finished_at: Date.now() / 1000 - 30, actions: []}], next_before: null}};
  }});
  await expect(page.getByRole('navigation', {name: 'Rail views'})).toBeHidden();
  await page.getByRole('button', {name: 'More', exact: true}).click();
  await page.getByRole('dialog', {name: 'More', exact: true}).getByRole('button', {name: 'Files', exact: true}).click();
  const files = page.getByRole('article', {name: 'Pane: Files'});
  const tree = files.getByRole('tree', {name: 'Home folder'});
  await expect(page.getByRole('dialog', {name: 'Files', exact: true})).toHaveAttribute('aria-modal', 'true');
  await expect(files.getByRole('button', {name: '← Back to the chat'})).toBeFocused();
  releaseHistory();
  await expect(page.locator('#timeline')).toHaveCount(0);
  for (let step = 0; step < 12; step++) {
    await page.keyboard.press('Tab');
    expect(await page.evaluate(() => document.activeElement === document.body || !!document.activeElement?.closest('#panes'))).toBe(true);
  }
  for (const filename of [name, draft]) {
    const label = tree.getByRole('treeitem', {name: filename}).locator('.files-name');
    await expect(label).toHaveCSS('white-space', 'normal');
    expect(await label.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true);
  }
  await tree.getByRole('treeitem', {name: 'Contracts'}).click();
  await expect(tree.getByRole('treeitem', {name: 'indemnity.md'})).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  for (const control of [...await files.locator('button,input,select').all(), ...await tree.getByRole('treeitem').all()]) {
    const box = (await control.boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(44);
    expect(box.width).toBeGreaterThanOrEqual(44);
  }
  await tree.getByRole('treeitem', {name: 'indemnity.md'}).click();
  await expect(files.getByRole('region', {name: 'Preview: indemnity.md'})).toContainText('Contents of Contracts/indemnity.md');
  await expect(files.getByRole('tree')).toHaveCount(0);
  await expect(files.getByRole('button', {name: 'Download indemnity.md'})).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  for (const control of await files.locator('button').all()) {
    const box = (await control.boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(44);
  }
  const saved = page.waitForEvent('download');
  await files.getByRole('button', {name: 'Download indemnity.md'}).click();
  expect((await saved).suggestedFilename()).toBe('indemnity.md');
  await files.getByRole('button', {name: '‹ Contracts'}).click();
  await expect(tree.getByRole('treeitem', {name: 'indemnity.md'})).toBeVisible();
  // A long name stays inside the screen.
  await tree.getByRole('treeitem', {name}).click();
  await expect(files.getByRole('button', {name: 'Download ' + name})).toBeVisible();
  // Download shows before the preview read reaches the fixture, so measure the loaded preview.
  await expect(files.getByRole('region', {name: 'Preview: ' + name})).toContainText('Contents of ' + name);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await expect.poll(() => reads(calls).map(body => body.path)).toEqual(['Contracts/indemnity.md', 'Contracts/indemnity.md', name]);
  await files.getByRole('button', {name: '← Back to the chat'}).press('Escape');
  await expect(files).toHaveCount(0);
});

const fileTurn = (n: number, outcome: string, state: string) => ({message: `00000000-0000-4000-8000-00000000000${n}`, cursor: n,
  run: `10000000-0000-4000-8000-00000000000${n}`, text: `Question ${n}`, chunks: outcome === 'completed' ? [`Answer ${n}`] : [],
  state, outcome, actions: []});

test('Files marks the files of this conversation and lists them, newest first, opening one through the Files routes', async ({page}) => {
  await page.setViewportSize({width: 1600, height: 1000});
  const vm = await vmFiles(page, {'': [vmEntry('Contracts', 'directory'), vmEntry('notes.txt')],
    'Contracts': [vmEntry('2026', 'directory'), vmEntry('old.md')], 'Contracts/2026': [vmEntry('indemnity.md'), vmEntry('alder.pdf')]});
  const asked: any[] = [];
  let finished = false;
  const listed = () => ({files: [
    ...(finished ? [{path: 'Contracts/2026/new.md', op: 'write', at: 1700000900}] : []),
    {path: 'Contracts/2026/indemnity.md', op: 'write', at: 1700000600}, {path: 'notes.txt', op: 'read', at: 1700000500},
    {path: 'Contracts/2026/alder.pdf', op: 'read', at: null}, {path: 'gone/missing.md', op: 'read', at: 1700000400}], truncated: false});
  await start(page, {files: true, hash: `#conversation=${conversation}`, chat: (action, body) => {
    if (action === 'history_page') return {json: {turns: [fileTurn(1, 'completed', 'completed'), fileTurn(2, 'incomplete', 'running')], next_before: null}};
    if (action === 'conversation_files') {asked.push(body); return {json: listed()};}
    return undefined;
  }});
  await page.locator('#files-button').click();
  const rail = page.getByRole('region', {name: 'Files on your computer'});
  const section = rail.getByRole('region', {name: 'In this conversation'});
  const toggle = section.getByRole('button', {name: /In this conversation/});
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  await expect(toggle).toContainText('4');
  const entries = section.getByRole('listitem');
  await expect(entries.locator('.files-name')).toHaveText(['indemnity.md', 'notes.txt', 'alder.pdf', 'missing.md']);
  await expect(entries.locator('.files-mark')).toHaveText(['W', 'R', 'R', 'R']);
  await expect(entries.first().getByRole('img', {name: 'written by the agent in this conversation'})).toHaveClass(/\bwrite\b/);
  await expect(entries.nth(1).getByRole('img', {name: 'read by the agent in this conversation'})).toHaveClass(/\bread\b/);
  await expect(entries.first()).toContainText(/\d\d:\d\d/);
  expect(asked).toEqual([{conversation}]);
  // The list came from the chat, not the computer: only the home folder was listed, and nothing was read.
  expect(lists(vm).map(body => body.path)).toEqual(['']);
  expect(reads(vm)).toEqual([]);
  // A loaded file in the tree has its mark; a folder has none.
  const tree = rail.getByRole('tree', {name: 'Home folder'});
  await expect(tree.getByRole('treeitem', {name: /notes\.txt/}).locator('.files-mark')).toHaveText('R');
  await expect(tree.getByRole('treeitem', {name: 'Contracts'}).locator('.files-mark')).toHaveCount(0);
  // A click opens the folders in order through the list route, then reads the file as a tab.
  await entries.first().getByRole('button').click();
  const pane = page.getByRole('article', {name: 'Pane: Files'});
  await expect(pane.getByRole('tab', {name: 'indemnity.md'})).toHaveAttribute('aria-selected', 'true');
  await expect(pane.getByRole('region', {name: 'Preview: indemnity.md'})).toContainText('Contents of Contracts/2026/indemnity.md');
  expect(lists(vm).map(body => [body.path, body.generation])).toEqual([['', null], ['Contracts', 3], ['Contracts/2026', 3]]);
  expect(reads(vm)).toEqual([{path: 'Contracts/2026/indemnity.md', generation: 3}]);
  await expect(tree.getByRole('treeitem', {name: 'Contracts'})).toHaveAttribute('aria-expanded', 'true');
  await expect(tree.getByRole('treeitem', {name: '2026'})).toHaveAttribute('aria-expanded', 'true');
  await expect(tree.getByRole('treeitem', {name: /indemnity\.md/}).getByRole('img', {name: 'written by the agent in this conversation'})).toBeVisible();
  await expect(pane.getByRole('tabpanel')).toContainText(/Written by the agent in this conversation at \d\d:\d\d:\d\d/);
  // A path the computer does not have says so and reads nothing.
  await entries.nth(3).getByRole('button').click();
  await expect(entries.nth(3).getByRole('status')).toHaveText('This file is no longer on your computer.');
  expect(reads(vm)).toHaveLength(1);
  // The section collapses by its heading, and the keyboard reaches it.
  await toggle.focus();
  await page.keyboard.press('Enter');
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await expect(entries).toHaveCount(0);
  await page.keyboard.press('Space');
  await expect(entries).toHaveCount(4);
  // When the running turn finishes, the list is read again.
  finished = true;
  await page.route('https://app.test/chat/api/stream_page', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify({turns: [fileTurn(1, 'completed', 'completed'), fileTurn(2, 'completed', 'completed')], next_before: null})}\n\n`}));
  await expect(entries.locator('.files-name')).toHaveText(['new.md', 'indemnity.md', 'notes.txt', 'alder.pdf', 'missing.md'], {timeout: 15000});
  expect(asked).toEqual([{conversation}, {conversation}]);
});

for (const [label, answer] of [['has no file events', {json: {files: [], truncated: false}}], ['read is refused', {status: 404}],
  ['answer is outside the closed shape', {json: {files: [{path: '.ssh/id_ed25519', op: 'read', at: 1}], truncated: false}}]] as [string, ChatAnswer][]) {
  test(`Files shows no conversation list or marks when the conversation ${label}`, async ({page}) => {
    await page.setViewportSize({width: 1600, height: 1000});
    await vmFiles(page, {'': [vmEntry('notes.txt')]});
    await start(page, {files: true, hash: `#conversation=${conversation}`, chat: action => action === 'conversation_files' ? answer : undefined});
    await page.locator('#files-button').click();
    const rail = page.getByRole('region', {name: 'Files on your computer'});
    await expect(rail.getByRole('treeitem', {name: /notes\.txt/})).toBeVisible();
    await expect(rail.getByRole('region', {name: 'In this conversation'})).toHaveCount(0);
    await expect(rail.locator('.files-mark')).toHaveCount(0);
  });
}

test('Files on a phone shows the conversation list in the full-screen tree and opens a file full screen', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  const vm = await vmFiles(page, {'': [vmEntry('Contracts', 'directory')], 'Contracts': [vmEntry('indemnity.md')]});
  await start(page, {files: true, hash: `#conversation=${conversation}`, chat: action => action === 'conversation_files'
    ? {json: {files: [{path: 'Contracts/indemnity.md', op: 'write', at: 1700000600}], truncated: false}} : undefined});
  await page.getByRole('button', {name: 'More', exact: true}).click();
  await page.getByRole('dialog', {name: 'More', exact: true}).getByRole('button', {name: 'Files', exact: true}).click();
  const files = page.getByRole('article', {name: 'Pane: Files'});
  const section = files.getByRole('region', {name: 'In this conversation'});
  await expect(section.getByRole('listitem')).toHaveCount(1);
  for (const control of await section.getByRole('button').all()) {
    const box = (await control.boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(44);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await section.getByRole('button', {name: /indemnity\.md/}).click();
  await expect(files.getByRole('region', {name: 'Preview: indemnity.md'})).toContainText('Contents of Contracts/indemnity.md');
  await expect(files.getByRole('tree')).toHaveCount(0);
  expect(reads(vm)).toEqual([{path: 'Contracts/indemnity.md', generation: 3}]);
});

test('Files shares one status poll and stops it when the last Files view closes', async ({page}) => {
  await page.setViewportSize({width: 1600, height: 1000});
  await page.clock.install();
  let statuses = 0;
  await page.route('**/workspace/files/**', route => {
    if (new URL(route.request().url()).pathname.endsWith('/status')) {
      statuses++;
      return route.fulfill({json: {state: 'awake', generation: 3}});
    }
    return route.fulfill({json: {generation: 3, revision: vmRevision, next: null, entries: []}});
  });
  await start(page, {files: true, hash: '#pane=files&pane=files'});
  await expect(page.getByRole('article', {name: 'Pane: Files'})).toHaveCount(2);
  await expect(page.locator('#rail-files')).toBeVisible();
  await expect.poll(() => statuses).toBe(1);
  // Remove a subscriber while others remain.
  await page.evaluate(() => {location.hash = '#pane=empty&pane=files';});
  await expect(page.getByRole('article', {name: 'Pane: Files'})).toHaveCount(1);
  await page.clock.runFor(5100);
  await expect.poll(() => statuses).toBe(2);
  await page.getByRole('article', {name: 'Pane: Files'}).getByRole('button', {name: 'Close the pane Files', exact: true}).click();
  await expect(page.getByRole('article', {name: 'Pane: Files'})).toHaveCount(0);
  await page.getByRole('navigation', {name: 'Rail views'}).getByRole('button', {name: 'Agents', exact: true}).click();
  await expect(page.locator('#rail-files')).toHaveCount(0);
  // The top bar computer chip keeps the one poll, every 15 s instead of every 5 s (2026-10-23).
  await page.clock.runFor(10000);
  expect(statuses).toBeLessThanOrEqual(3);
});

const driveSource = 'Connector source 2';

test('ADR 0080: a web search result source shows its host name and opens the page link', async ({page}) => {
  const message = '00000000-0000-4000-8000-0000000000c2';
  const address = 'https://news.example.org/release?context=' + 'release2026'.repeat(41);
  const title = '<b>Release</b> notes <img src=x onerror="window.injected=1">';
  const snippet = '<script>window.injected=2</script> Version 2 is out. ' + 'The new workspace includes updated reporting tools. '.repeat(8).trim();
  const turns = [{message, cursor: 1, run: '10000000-0000-4000-8000-0000000000c2', text: 'What is new?', chunks: ['A release came out.'],
    state: 'completed', outcome: 'completed', sources: [address, 'drive:acme@1'], citations: [],
    // The title and snippet are untrusted provider text and show only as text.
    source_details: [{title, snippet}, null],
    actions: [{type: 'tool_call', round: 1, name: 'web_search', origin: 'host-observed', text: '{"query":"release"}'}]}];
  await start(page, {hash: '#conversation=' + conversation + '&pane=steps', chat: action => action === 'history_page' ? {json: {turns, next_before: null}} : undefined});
  const sources = page.locator('details.chat-sources');
  await expect(sources.locator(':scope > summary')).toHaveText('2 sources');
  await sources.locator(':scope > summary').click();
  await expect(sources.locator('.chat-sources-detail')).toHaveText('2 sources read from the web and your connected accounts, none cited in the answer');
  const line = page.locator('.chat-turn .chat-no-actions');
  await expect(line).toContainText(`read Web source 1 (news.example.org), ${driveSource}`);
  // A source link opens a card at the link with the page link, and All sources opens the pane.
  const link = line.getByRole('link', {name: 'Web source 1 (news.example.org)'});
  await link.click();
  const card = page.getByRole('dialog', {name: 'Web source 1 (news.example.org)'});
  await expect(card.locator('.source-card-title strong')).toHaveText(title);
  await expect(card.locator('.source-card-site')).toHaveText('news.example.org');
  await expect(card.locator('.source-card-snippet')).toHaveText(snippet);
  await expect(card.locator('b, img, script')).toHaveCount(0);
  expect(await page.evaluate(() => (window as unknown as {injected?: number}).injected)).toBeUndefined();
  await expect(card).toContainText('https://news.example.org/release');
  await expect(card).toContainText('Read, not cited');
  await expect(card).toContainText('The page may have changed since.');
  if (process.env.LAYOUT_PROOF_DIR) await page.screenshot({path: resolve(process.env.LAYOUT_PROOF_DIR, 'source-card.png')});
  const page_link = card.getByRole('link', {name: 'Open page ↗'});
  await expect(page_link).toHaveAttribute('href', address);
  await expect(page_link).toHaveAttribute('target', '_blank');
  await expect(page_link).toHaveAttribute('rel', 'noopener noreferrer nofollow');
  await expect(page.locator(`#citation-source-${message}-0`)).not.toHaveAttribute('open', '');
  // A short window can fit the controls while the preview text scrolls.
  await page.setViewportSize({width: 844, height: 390});
  await expect.poll(async () => {
    const box = (await card.boundingBox())!;
    return box.y >= 0 && box.y + box.height <= 390;
  }).toBe(true);
  await expect(page_link).toBeInViewport();
  await expect(card.getByRole('button', {name: 'Close'})).toBeInViewport();
  const preview = card.getByRole('region', {name: 'Source preview'});
  await expect.poll(() => preview.evaluate(node => node.scrollHeight > node.clientHeight)).toBe(true);
  await preview.press('End');
  await expect.poll(() => preview.evaluate(node => node.scrollTop)).toBeGreaterThan(0);
  await page.setViewportSize({width: 1280, height: 720});
  await page.keyboard.press('Escape');
  await expect(card).toHaveCount(0);
  await expect(link).toBeFocused();
  await link.click();
  await page.getByRole('dialog').getByRole('button', {name: 'All 2 sources'}).press('Enter');
  const pane = page.getByRole('article', {name: 'Pane: Sources'});
  await expect(pane.locator('.source-item')).toHaveCount(2);
  await expect(pane.locator('.source-selected')).toBeFocused();
  await expect(pane.locator('.source-selected')).toHaveId(`pane-citation-source-${message}-0`);
  await expect(pane.locator('.source-item').first()).toContainText('news.example.org');
  await expect(pane.locator('.source-item').first().locator('.source-card-snippet')).toHaveText(snippet);
  await expect(pane.locator('.source-item').first().locator('b, img, script')).toHaveCount(0);
  // A source with no title keeps the card of an internal issue.
  await expect(pane.locator('.source-item').nth(1).locator('.source-card-title strong')).toHaveText(driveSource);
  await expect(pane.locator('.source-item').nth(1).locator('.source-card-site, .source-card-snippet')).toHaveCount(0);
  await expect(pane.locator('.source-item').nth(1).getByRole('link')).toHaveCount(0);
  if (process.env.LAYOUT_PROOF_DIR) await page.screenshot({path: resolve(process.env.LAYOUT_PROOF_DIR, 'sources-pane.png')});
  // The second pane disappears on a narrower screen. Remounting it must leave focus in the chat.
  await page.setViewportSize({width: 1000, height: 720});
  await expect(pane).toHaveCount(0);
  await page.locator('#chat-text').focus();
  await page.setViewportSize({width: 1280, height: 720});
  await expect(pane).toBeVisible();
  await expect(page.locator('#chat-text')).toBeFocused();
  await page.setViewportSize({width: 1000, height: 720});
  await expect(pane).toHaveCount(0);
  // All sources brings the second pane into view and focuses the requested item.
  await line.getByRole('link', {name: driveSource}).click();
  await page.getByRole('dialog').getByRole('button', {name: 'All 2 sources'}).click();
  await expect(pane.locator('.source-selected')).toHaveId(`pane-citation-source-${message}-1`);
  await expect(pane.locator('.source-selected')).toBeFocused();
  await pane.getByRole('button', {name: 'Close the pane Sources'}).click();
  await page.getByRole('button', {name: 'Close the pane Tool Calls'}).click();
  const connector = sources.locator('details.chat-source').nth(1);
  await connector.locator(':scope > summary').click();
  await expect(connector.locator('p').last()).toHaveText('Recorded source and version read during this reply.');
  await page.setViewportSize({width: 390, height: 570});
  await page.getByRole('button', {name: 'Show sources', exact: true}).click();
  await expect(pane.getByRole('button', {name: '← Back to the chat'})).toBeVisible();
});

test('#190: an open finished turn shows its steps as a table and links what it read, with no rating', async ({page}) => {
  const message = '00000000-0000-4000-8000-0000000000c1';
  const turns = [{message, cursor: 1, run: '10000000-0000-4000-8000-0000000000c1', text: 'Compare the clauses', chunks: ['Birch caps it at 1x.'],
    state: 'completed', outcome: 'completed', sources: ['drive:acme@1', 'drive:birch@2'], citations: [],
    actions: [
      {type: 'tool_call', round: 1, name: 'documents.read', origin: 'host-observed', text: '{"path":"Contracts/Acme.pdf"}'},
      {type: 'tool_result', round: 1, name: 'documents.read', origin: 'host-observed', text: '{"ok":true}', omitted_after: 5},
      {type: 'tool_call', round: 2, name: 'documents.compare', origin: 'host-observed', text: '{"query":"section 12"}'}], actions_omitted: 5}];
  await start(page, {hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {turns, next_before: null}} : undefined});
  const turn = page.locator('.chat-turn');
  const head = turn.locator('.toolchips-header');
  await expect(head).toHaveText('7 tool calls · 5 not shown');
  await expect(head).toHaveAttribute('aria-expanded', 'false');
  // Read links sit inside the compact sources disclosure and open the source card at the link.
  await turn.locator('details.chat-sources > summary').click();
  await turn.getByRole('link', {name: driveSource}).click();
  await expect(page.getByRole('dialog', {name: driveSource})).toContainText('drive:birch@2');
  await page.keyboard.press('Escape');
  // Expand tool calls: paired rows show tool labels, arguments, and raw recorded details on click.
  await head.click();
  await expect(turn.locator('.toolchips-label')).toHaveText(['Documents read', 'Documents compare']);
  await expect(turn.locator('.toolchips-chip')).toHaveText(['Contracts/Acme.pdf', 'section 12']);
  await expect(turn).not.toContainText('Step 1');
  await expect(turn.getByRole('button', {name: 'Open tool calls beside'})).toBeVisible();
  await turn.locator('.toolchips-row').first().click();
  await expect(turn.locator('.toolchips-detail-tree').first()).toContainText('Contracts/Acme.pdf');
  await expect(page.getByRole('button', {name: 'Useful answer', exact: true})).toHaveCount(0);
});

test('#190: file panes match the file cards, resize with splitters, and the timeline Full shows Turns, Steps and File rows', async ({page}) => {
  await page.setViewportSize({width: 1600, height: 1000});
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  const first = '00000000-0000-4000-8000-0000000000d1', second = '00000000-0000-4000-8000-0000000000d2';
  const plan = '40000000-0000-4000-8000-0000000000d1', memo = '40000000-0000-4000-8000-0000000000d2';
  const base = Math.floor(Date.now() / 1000) - 600;
  const file = (id: string, path: string, created: number) => ({id, name: path.split('/').pop(), title: path.split('/').pop(),
    type: 'text/plain', size: 20, path, created});
  const show = (path: string) => [{type: 'tool_call', round: 1, name: 'file.show', origin: 'host-observed', text: JSON.stringify({path})}];
  const turns = [
    {message: first, cursor: 1, run: '10000000-0000-4000-8000-0000000000d1', text: 'Write the plan', chunks: ['Done.'], state: 'completed',
      outcome: 'completed', started_at: base, finished_at: base + 60, actions: show('out/plan.md'), shown: [file(plan, 'out/plan.md', base + 50)]},
    {message: second, cursor: 2, run: '10000000-0000-4000-8000-0000000000d2', text: 'Draft the memo', chunks: ['Done.'], state: 'completed',
      outcome: 'completed', started_at: base + 120, finished_at: base + 180, actions: show('out/memo.md'), shown: [file(memo, 'out/memo.md', base + 170)]},
  ];
  await start(page, {hash: `#conversation=${conversation}&pane=file%3Aout%2Fmemo.md&pane=file%3Aout%2Fplan.md`, chat: action =>
    action === 'history_page' ? {json: {turns, next_before: null}} : action === 'shown_versions' ? {json: []} : undefined});
  await page.route('https://app.test/chat/files', route => route.fulfill({contentType: 'application/octet-stream',
    headers: {'X-File-Type': 'text/plain', 'X-File-Name': 'file.md'}, body: 'some text\n'}));
  const memoPane = page.getByRole('article', {name: 'Pane: out/memo.md'}), planPane = page.getByRole('article', {name: 'Pane: out/plan.md'});
  // The file panes are numbered in page order, and each file card shows its pane's number in place of Open beside.
  await expect(memoPane.locator('.pane-number')).toHaveText('1');
  await expect(planPane.locator('.pane-number')).toHaveText('2');
  await expect(memoPane.getByLabel('Linked to the chat')).toHaveCount(0);
  await expect(page.getByRole('region', {name: 'File memo.md'}).getByLabel('Open in file pane 1')).toHaveText('1');
  await expect(page.getByRole('region', {name: 'File plan.md'}).getByLabel('Open in file pane 2')).toHaveText('2');
  await expect(page.getByRole('region', {name: 'File memo.md'}).getByRole('button', {name: 'Open beside'})).toHaveCount(0);
  // A following pane says when its version was written, as a time and not as a counting age.
  await expect(memoPane.locator('.pane-state')).toHaveText(/^Updated \d\d:\d\d:\d\d$/);
  await expect(memoPane).not.toContainText(' ago');
  // A splitter moves the edge between the chat and the first pane; the keyboard moves the edge between panes.
  const chat = page.locator('#app > .chat');
  const before = (await chat.boundingBox())!.width;
  const handle = (await page.getByRole('separator', {name: 'Resize the chat and out/memo.md'}).boundingBox())!;
  await page.mouse.move(handle.x + handle.width / 2, handle.y + handle.height / 2);
  await page.mouse.down();
  await page.mouse.move(handle.x + handle.width / 2 + 120, handle.y + handle.height / 2, {steps: 4});
  await page.mouse.up();
  expect((await chat.boundingBox())!.width).toBeGreaterThan(before + 80);
  const memoWidth = (await memoPane.boundingBox())!.width;
  await page.getByRole('separator', {name: 'Resize out/memo.md and out/plan.md'}).focus();
  await page.keyboard.press('ArrowLeft');
  expect((await memoPane.boundingBox())!.width).toBeLessThan(memoWidth - 16);
  expect(new URL(page.url()).hash).toBe(`#conversation=${conversation}&pane=file%3Aout%2Fmemo.md&pane=file%3Aout%2Fplan.md`);
  await expect(page.locator('#timeline')).toHaveCount(0);
});

for (const width of [1440, 390]) test(`Files live preview checks bytes, pauses and marks changes at ${width}px`, async ({page}) => {
  await page.setViewportSize({width, height: 900});
  // A one-shot jump can pass a status deadline while its reply is still on the way and clear the preview.
  await pausedRequestClock(page, {observe: [...COMPUTER_CLOCK_REQUESTS, '/workspace/files/list', '/workspace/files/observe']});
  let text = 'Keep this line.\nFirst draft.\n', observations = 0;
  const calls = await vmFiles(page, {'': [vmEntry('live.txt')]}, {
    read: async () => ({body: text, headers: {'Content-Type': 'application/octet-stream', 'X-File-Type': 'text/plain', 'X-File-Name': 'live.txt'}}),
    observe: async () => {observations++; return {json: {generation: 3, size: Buffer.byteLength(text), sha256: createHash('sha256').update(text).digest('hex')}};},
  });
  await start(page, {files: true, hash: '#pane=files'});
  const tree = width < 600 ? page.locator('.pane-files').getByRole('tree') : page.locator('#rail-files').getByRole('tree');
  await tree.getByRole('treeitem', {name: 'live.txt'}).click();
  const preview = page.getByRole('region', {name: 'Preview: live.txt'});
  await expect(preview).toContainText('First draft.');
  await stepRequestClock(page, 5100);
  await expect.poll(() => observations).toBe(1);
  expect(reads(calls)).toHaveLength(1);
  await page.getByRole('button', {name: 'Pause updates for live.txt'}).click();
  text = 'Keep this line.\nFinal draft.\n';
  await stepRequestClock(page, 10100);
  expect(observations).toBe(1);
  await expect(preview).toContainText('First draft.');
  await expect(page.locator('.files-live')).toHaveText('PAUSED');
  await page.getByRole('button', {name: 'Resume updates for live.txt'}).click();
  await expect(preview).toContainText('Final draft.');
  expect(reads(calls)).toHaveLength(2);
  await expect(page.locator('.files-live')).toContainText('UPDATED');
  await expect(preview.locator('.files-line-changed')).toHaveText(['Final draft.']);
  await expect(preview.locator('.files-line-changed')).toHaveAttribute('data-line', '2');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  if (width === 390) expect((await page.getByRole('button', {name: 'Pause updates for live.txt'}).boundingBox())!.height).toBeGreaterThanOrEqual(44);
  await stepRequestClock(page, 10100);
  await expect(preview.locator('.files-line-changed')).toHaveCount(0);
  await expect(page.locator('.files-live')).toContainText('UPDATED');
});

test('Files rejects a late automatic read after pause and clears bytes when observation fails', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await page.clock.install();
  let text = 'Old bytes', fail = false, release!: () => void;
  const held = new Promise<void>(resolve => {release = resolve;});
  let contentReads = 0;
  await vmFiles(page, {'': [vmEntry('live.txt')]}, {
    read: async () => {if (++contentReads === 2) await held;
      return {body: text, headers: {'Content-Type': 'application/octet-stream', 'X-File-Type': 'text/plain', 'X-File-Name': 'live.txt'}};},
    observe: async () => fail ? {status: 404} : {json: {generation: 3, size: text.length, sha256: createHash('sha256').update(text).digest('hex')}},
  });
  await start(page, {files: true, hash: '#pane=files'});
  await page.locator('#rail-files').getByRole('treeitem', {name: 'live.txt'}).click();
  const preview = page.getByRole('region', {name: 'Preview: live.txt'});
  await expect(preview).toHaveText(/Old bytes/);
  text = 'New bytes';
  await page.clock.runFor(5100);
  await expect.poll(() => contentReads).toBe(2);
  await page.getByRole('button', {name: 'Pause updates for live.txt'}).click();
  release();
  await expect(page.getByRole('button', {name: 'Download live.txt'})).toBeEnabled();
  await expect(preview).toHaveText(/Old bytes/);
  await page.clock.runFor(5100);
  await page.getByRole('button', {name: 'Resume updates for live.txt'}).click();
  await expect(preview).toHaveText(/New bytes/);
  fail = true;
  // The next observation runs on the 5 s cadence, which can start late after the resume;
  // advance the clock until the failed observation has been handled.
  const alert = page.locator('.pane-files').getByRole('alert');
  await expect(async () => {
    await page.clock.runFor(1000);
    await expect(alert).toContainText('Refresh to read it again.', {timeout: 250});
  }).toPass({timeout: 20000});
  await expect(preview).toHaveCount(0);
});

for (const width of [1440, 390]) test(`Files tree updates visible folders in turn and preserves the filter at ${width}px`, async ({page}) => {
  await page.setViewportSize({width, height: 900});
  await page.clock.install();
  const folders = {'': [vmEntry('Docs', 'directory'), vmEntry('old.txt')], 'Docs': [vmEntry('inside.txt')]};
  const revisions: Record<string, string> = {'': vmRevision, 'Docs': vmRevision};
  const calls = await vmFiles(page, folders, {revision: path => revisions[path]});
  await start(page, {files: true, hash: '#pane=files'});
  const explorer = width < 600 ? page.locator('.pane-files') : page.locator('#rail-files');
  const tree = explorer.getByRole('tree', {name: 'Home folder'});
  await expect(tree.getByRole('treeitem', {name: 'old.txt'})).toBeVisible();
  await explorer.getByLabel('Filter loaded files').fill('new');
  folders[''].push(vmEntry('new.txt')); folders[''].sort((a,b) => a.name.localeCompare(b.name)); revisions[''] = 'b'.repeat(64);
  await page.clock.runFor(5100);
  await expect(tree.getByRole('treeitem', {name: 'new.txt'})).toBeVisible();
  await expect(explorer.getByLabel('Filter loaded files')).toHaveValue('new');
  expect(lists(calls).filter(body => body.generation === 3)).toContainEqual({path: '', after: '', revision: null, generation: 3});
  await explorer.getByLabel('Filter loaded files').fill('');
  await tree.getByRole('treeitem', {name: 'Docs'}).click();
  await expect(tree.getByRole('treeitem', {name: 'inside.txt'})).toBeVisible();
  folders.Docs.push(vmEntry('new-child.txt')); revisions.Docs = 'c'.repeat(64);
  await page.clock.runFor(5100);
  await expect(tree.getByRole('treeitem', {name: 'new-child.txt'})).toBeVisible();
  await expect(tree.getByRole('treeitem', {name: 'Docs'})).toHaveAttribute('aria-expanded', 'true');
  await tree.getByRole('treeitem', {name: 'Docs'}).click();
  const childReads = lists(calls).filter(body => body.path === 'Docs').length;
  await page.clock.runFor(10100);
  expect(lists(calls).filter(body => body.path === 'Docs')).toHaveLength(childReads);
  folders[''] = folders[''].filter(entry => entry.name !== 'new.txt'); revisions[''] = 'd'.repeat(64);
  await page.clock.runFor(5100);
  await expect(tree.getByRole('treeitem', {name: 'new.txt'})).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('Files tree closes a removed paused preview and clears a failed background listing', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await page.clock.install();
  const folders = {'': [vmEntry('gone.txt'), vmEntry('keep.txt')]};
  let revision = vmRevision, fail = false;
  const calls = await vmFiles(page, folders, {revision: () => revision,
    list: body => fail && body.generation !== null ? {status: 404} : undefined});
  await start(page, {files: true, hash: '#pane=files'});
  const tree = page.locator('#rail-files').getByRole('tree');
  await tree.getByRole('treeitem', {name: 'gone.txt'}).click();
  await expect(page.getByRole('region', {name: 'Preview: gone.txt'})).toBeVisible();
  await page.getByRole('button', {name: 'Pause updates for gone.txt'}).click();
  folders[''] = [vmEntry('keep.txt')]; revision = 'b'.repeat(64);
  await page.clock.runFor(5100);
  await expect(tree.getByRole('treeitem', {name: 'gone.txt'})).toHaveCount(0);
  await expect(page.getByRole('tab', {name: 'gone.txt', exact: true})).toHaveCount(0);
  await expect(page.getByRole('region', {name: 'Preview: gone.txt'})).toHaveCount(0);
  fail = true;
  await page.clock.runFor(5100);
  // The owner (2026-10-21): the rows stay, marked out of date, while the home listing retries
  // after 1, 3 and 8 seconds; then the tree is cleared and a plain error offers Retry.
  await expect(tree.getByRole('alert')).toHaveText('This list may be out of date. It could not be read again.');
  await expect(tree.getByRole('treeitem', {name: 'keep.txt'})).toBeVisible();
  const failed = lists(calls).length;
  await page.clock.runFor(1100);
  await expect.poll(() => lists(calls).length).toBe(failed + 1);
  await page.clock.runFor(3100);
  await expect.poll(() => lists(calls).length).toBe(failed + 2);
  await expect(tree.getByRole('treeitem', {name: 'keep.txt'})).toBeVisible();
  await page.clock.runFor(8100);
  await expect(page.locator('#rail-files').getByRole('alert')).toHaveText('Your computer did not send its files. Try again.');
  await expect(page.locator('#rail-files').getByRole('button', {name: 'Retry', exact: true})).toBeVisible();
  await expect(tree).toHaveCount(0);
  expect(lists(calls)).toHaveLength(failed + 3);
  const before = lists(calls).length;
  await page.clock.runFor(10100);
  expect(lists(calls)).toHaveLength(before);
  fail = false;
  await page.locator('#rail-files').getByRole('button', {name:'Refresh',exact:true}).click();
  await expect(tree.getByRole('treeitem', {name:'keep.txt'})).toBeVisible();
});

test('Files tree publishes paged changes atomically and discards a foreground paging race', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await page.clock.install();
  const original = Array.from({length: 300}, (_,i) => vmEntry(`f${String(i).padStart(3,'0')}.txt`));
  const folders = {'': [...original]};
  let revision = vmRevision, hold = false, release!: () => void, refusePaging = false;
  const held = new Promise<void>(resolve => {release=resolve;});
  const calls = await vmFiles(page, folders, {revision: () => revision, list: async body => {
    if (body.after && refusePaging && body.revision !== revision) return {status:404};
    if (!body.after || !hold) return undefined;
    const first = folders[''].findIndex(entry => entry.name === body.after)+1;
    const entries = folders[''].slice(first,first+128), captured = revision;
    hold=false; await held;
    return {json:{generation:3,revision:captured,entries,next:first+128<folders[''].length?entries.at(-1)!.name:null}};
  }});
  await start(page, {files:true,hash:'#pane=files'});
  const tree = page.locator('#rail-files').getByRole('tree');
  await tree.getByRole('button',{name:'Load more'}).click();
  await tree.getByRole('treeitem',{name:'f255.txt'}).click();
  await expect(page.getByRole('region',{name:'Preview: f255.txt'})).toBeVisible();
  await page.getByRole('button',{name:'Pause updates for f255.txt'}).click();
  folders[''] = [vmEntry('000-new.txt'),...original]; revision='b'.repeat(64); hold=true;
  await page.clock.runFor(5100);
  await expect.poll(() => lists(calls).filter(body => body.revision === revision).length).toBe(1);
  await expect(tree.getByRole('treeitem',{name:'000-new.txt'})).toHaveCount(0);
  await expect(tree.getByRole('treeitem',{name:'f255.txt'})).toBeVisible();
  release();
  await expect(tree.getByRole('treeitem',{name:'000-new.txt'})).toBeVisible();
  await expect(tree.getByRole('treeitem',{name:'f255.txt'})).toHaveCount(0);
  await expect(page.getByRole('region',{name:'Preview: f255.txt'})).toBeVisible();
  const download = page.waitForEvent('download');
  await page.getByRole('button',{name:'Download f255.txt'}).click();
  expect((await download).suggestedFilename()).toBe('f255.txt');
  // A changed directory can refuse the member's old cursor. The delayed background
  // result must not replace that foreground failure or combine the two revisions.
  let releaseRace!:()=>void;
  const race = new Promise<void>(resolve=>{releaseRace=resolve;});
  let racing = false;
  await page.route('**/workspace/files/list', async route => {
    const body=route.request().postDataJSON();
    if (!racing || body.after) return route.fallback();
    racing=false;
    const entries=[vmEntry('000-ahead.txt'),...folders['']].slice(0,128);
    await race;
    return route.fulfill({json:{generation:3,revision:'c'.repeat(64),entries,next:entries.at(-1)!.name}}).catch(()=>{});
  });
  revision='c'.repeat(64); refusePaging=true; racing=true;
  await page.clock.runFor(5100);
  await expect.poll(()=>racing).toBe(false);
  await tree.getByRole('button',{name:'Load more'}).click();
  await expect(tree.getByRole('alert')).toContainText('This folder changed.');
  releaseRace();
  await page.clock.runFor(100);
  await expect(tree.getByRole('treeitem',{name:'000-ahead.txt'})).toHaveCount(0);
  await expect(tree.getByRole('alert')).toContainText('This folder changed.');
});

test('Files tree checks wait for a name edit and reject a check overtaken by a management action', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  // Settle status JSON before advancing across its deadline; an unavailable status correctly clears an edit.
  // Exclude the deliberately held list, which must remain pending across the management action.
  await pausedRequestClock(page, {observe: COMPUTER_CLOCK_REQUESTS});
  const folders = {'': [vmEntry('old.txt')]};
  let held = false, release: (() => void) | undefined;
  const calls = await vmFiles(page, folders, {manage: () => true, list: async body => {
    if (!held || body.generation === null) return;
    held = false;
    const entries = folders[''].slice();
    await new Promise<void>(resolve => {release = resolve;});
    return {json: {generation: 3, revision: vmRevision, entries, next: null}};
  }});
  const {changes} = await vmManage(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const rail = page.locator('#rail-files'), row = rail.getByRole('treeitem', {name: /^old\.txt/});
  await expect(row).toBeVisible();
  await row.press('F2');
  const edit = rail.getByRole('textbox', {name: 'New name for old.txt'});
  await edit.fill('renamed.txt');
  await stepRequestClock(page, 10100);
  expect(lists(calls)).toHaveLength(1);
  await expect(edit).toHaveValue('renamed.txt');
  await edit.press('Escape');
  held = true;
  await stepRequestClock(page, 5100);
  await expect.poll(() => Boolean(release)).toBe(true);
  await row.press('F2');
  await edit.fill('renamed.txt');
  await edit.press('Enter');
  await expect(rail.getByRole('treeitem', {name: /^renamed\.txt/})).toBeVisible();
  release!();
  await stepRequestClock(page, 5100);
  await expect(row).toHaveCount(0);
  await expect(rail.getByRole('treeitem', {name: /^renamed\.txt/})).toBeVisible();
  expect(changes).toEqual([{route: 'move', body: {path: 'old.txt', destination: 'renamed.txt', generation: 3}}]);
});

for (const width of [1440, 390]) test(`Files multiple selection moves, trashes and undoes files at ${width}px`, async ({page}) => {
  await page.setViewportSize({width, height: 900});
  const folders = manageFolders();
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const files = width < 700 ? page.locator('.pane-files') : page.locator('#rail-files');
  await files.getByRole('checkbox', {name: 'Select a.txt', exact: true}).check();
  await files.getByRole('checkbox', {name: 'Select notes.md', exact: true}).check();
  const selection = files.getByRole('group', {name: 'Selected files'});
  await expect(selection).toContainText('2 selected');
  await expect(files.getByRole('tree')).toHaveAttribute('aria-multiselectable', 'true');
  await expect(page.locator('.pane-files [role=tab]')).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  if (width < 700) {
    expect((await files.locator('.files-pick').first().boundingBox())!.height).toBeGreaterThanOrEqual(44);
    for (const button of await selection.getByRole('button').all()) expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  }
  await selection.getByRole('button', {name: 'Move…', exact: true}).click();
  const dialog = page.getByRole('dialog', {name: 'Move 2 items to…'});
  await expect(dialog.getByRole('radio', {name: '~/ (current folder)'})).toBeDisabled();
  await dialog.getByRole('radio', {name: '~/Reports/', exact: true}).check();
  await dialog.getByRole('button', {name: 'Move here', exact: true}).click();
  await expect(files.getByRole('status').filter({hasText: '2 of 2 items moved to ~/Reports/.'})).toBeVisible();
  expect(changes).toEqual([
    {route: 'move', body: {path: 'a.txt', destination: 'Reports/a.txt', generation: 3}},
    {route: 'move', body: {path: 'notes.md', destination: 'Reports/notes.md', generation: 3}},
  ]);
  await files.getByRole('checkbox', {name: 'Select Reports/a.txt', exact: true}).check();
  await files.getByRole('checkbox', {name: 'Select Reports/notes.md', exact: true}).check();
  await selection.getByRole('button', {name: 'Move to Trash', exact: true}).click();
  await expect(files.getByRole('status').filter({hasText: '2 of 2 items moved to Trash.'})).toBeVisible();
  expect(folders.Reports).toEqual([]);
  await files.getByRole('button', {name: 'Undo', exact: true}).click();
  await expect(files.getByRole('status').filter({hasText: '2 of 2 items restored.'})).toBeVisible();
  expect(folders.Reports.map(entry => entry.name).sort()).toEqual(['a.txt', 'notes.md']);
  expect(changes.slice(-2).map(change => change.body.id)).toEqual(['2'.padStart(32, '0'), '1'.padStart(32, '0')]);
});

test('Files multiple selection supports modifiers, ranges, keyboard and visible-only selection', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await vmFiles(page, {'': ['a.txt', 'b.txt', 'c.txt'].map(name => vmEntry(name))}, {manage: () => true});
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files'), row = (name: string) => files.getByRole('treeitem', {name, exact: true});
  // On macOS, Control+click triggers contextmenu; keep Control on Linux CI.
  await row('a.txt').click({modifiers: [process.platform === 'darwin' ? 'Meta' : 'Control']});
  await row('b.txt').click({modifiers: ['Meta']});
  await expect(files.getByRole('status').filter({hasText: '2 selected'})).toBeVisible();
  await row('c.txt').click({modifiers: ['Shift']});
  await expect(files.getByRole('checkbox', {name: 'Select a.txt', exact: true})).not.toBeChecked();
  await expect(files.getByRole('checkbox', {name: 'Select b.txt', exact: true})).toBeChecked();
  await expect(files.getByRole('checkbox', {name: 'Select c.txt', exact: true})).toBeChecked();
  await row('c.txt').press('Space');
  await expect(files.getByRole('checkbox', {name: 'Select c.txt', exact: true})).not.toBeChecked();
  await row('c.txt').press('ControlOrMeta+a');
  await expect(files.getByRole('status').filter({hasText: '3 selected'})).toBeVisible();
  await files.getByRole('searchbox').fill('a.txt');
  await expect(files.getByRole('status').filter({hasText: '1 selected'})).toBeVisible();
  await files.getByRole('searchbox').fill('');
  await row('a.txt').click();
  await expect(files.getByRole('group', {name: 'Selected files'})).toHaveCount(0);
  await expect(page.getByRole('region', {name: 'Preview: a.txt'})).toBeVisible();
});

test('Files multiple selection trashes a selected parent only once and undoes the batch', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = manageFolders();
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files'), docs = files.getByRole('treeitem', {name: 'Docs', exact: true});
  await docs.click();
  for (const path of ['Docs', 'Docs/one.txt', 'notes.md']) await files.getByRole('checkbox', {name: `Select ${path}`, exact: true}).check();
  await docs.press('Delete');
  await expect(files.getByRole('status').filter({hasText: '2 of 2 items moved to Trash.'})).toBeVisible();
  expect(changes.map(change => change.body.path)).toEqual(['Docs', 'notes.md']);
  await files.getByRole('button', {name: 'Undo', exact: true}).click();
  await expect(files.getByRole('status').filter({hasText: '2 of 2 items restored.'})).toBeVisible();
  expect(folders.Docs.map(entry => entry.name)).toEqual(['one.txt', 'Inner']);
});

for (const status of [422, 404]) test(`Files multiple selection stops after a ${status} reply and reports partial completion`, async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = {'': ['a.txt', 'b.txt', 'c.txt'].map(name => vmEntry(name))};
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders, (route, body) => {
    if (route !== 'trash' || body.path !== 'b.txt') return;
    // A lost response can follow a completed effect. It must not be repeated or called unchanged.
    if (status === 404) folders[''] = folders[''].filter(entry => entry.name !== 'b.txt');
    return {status, json: status === 422 ? {error: 'changed'} : {}};
  });
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  for (const path of ['a.txt', 'b.txt', 'c.txt']) await files.getByRole('checkbox', {name: `Select ${path}`, exact: true}).check();
  await files.getByRole('group', {name: 'Selected files'}).getByRole('button', {name: 'Move to Trash', exact: true}).click();
  await expect(files.getByRole('alert')).toContainText('1 of 3 items moved to Trash. Stopped at b.txt:');
  await expect(files.getByRole('alert')).toContainText('1 not attempted. Refresh before trying again.');
  if (status === 404) await expect(files.getByRole('alert')).toContainText('Change not confirmed.');
  expect(changes.map(change => change.body.path)).toEqual(['a.txt', 'b.txt']);
  await expect(files.getByRole('group', {name: 'Selected files'})).toHaveCount(0);
  await files.getByRole('button', {name: 'Undo', exact: true}).click();
  await expect(files.getByRole('status').filter({hasText: 'Restored a.txt'})).toBeVisible();
  expect(changes.filter(change => change.route === 'restore')).toHaveLength(1);
  expect(folders[''].some(entry => entry.name === 'c.txt')).toBe(true);
});

for (const loss of ['generation', 'visibility']) test(`Files multiple selection sends no later change after ${loss} loss`, async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await page.clock.install();
  let generation = 3, release: (() => void) | undefined;
  const folders = {'': ['a.txt', 'b.txt'].map(name => vmEntry(name))};
  await vmFiles(page, folders, {manage: () => true, generation: () => generation});
  const {changes} = await vmManage(page, folders, async route => {
    if (route !== 'trash') return;
    await new Promise<void>(resolve => {release = resolve;});
    return {json: {generation: 3, id: '1'.padStart(32, '0'), items: 0}};
  });
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  await files.getByRole('checkbox', {name: 'Select a.txt', exact: true}).check();
  await files.getByRole('checkbox', {name: 'Select b.txt', exact: true}).check();
  await files.getByRole('group', {name: 'Selected files'}).getByRole('button', {name: 'Move to Trash', exact: true}).click();
  await expect.poll(() => Boolean(release)).toBe(true);
  await expect(files.getByRole('button', {name: 'Refresh', exact: true})).toBeDisabled();
  if (loss === 'generation') {
    generation = 4; await page.clock.runFor(5100);
    // The new generation is listed by itself; the selection of the old one is gone.
    await expect(files.getByRole('group', {name: 'Selected files'})).toHaveCount(0);
    await expect(files.getByRole('checkbox', {name: 'Select a.txt', exact: true})).not.toBeChecked();
  } else {
    await page.evaluate(() => {Object.defineProperty(document, 'hidden', {configurable: true, value: true}); document.dispatchEvent(new Event('visibilitychange'));});
    await expect(files.getByRole('tree')).toHaveCount(0);
  }
  release!();
  await page.clock.runFor(5100);
  expect(changes.map(change => change.body)).toEqual([{path: 'a.txt', generation: 3}]);
  await expect(files.getByRole('button', {name: 'Undo', exact: true})).toHaveCount(0);
});

test('Files multiple selection refuses duplicate move names and nested destinations, and clears collapsed rows', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = {'': [vmEntry('Docs', 'directory'), vmEntry('Reports', 'directory'), vmEntry('same.txt')],
    Docs: [vmEntry('Inner', 'directory'), vmEntry('same.txt')], 'Docs/Inner': [], Reports: []};
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  await files.getByRole('treeitem', {name: 'Docs', exact: true}).click();
  for (const path of ['Docs/same.txt', 'same.txt']) await files.getByRole('checkbox', {name: `Select ${path}`, exact: true}).check();
  await files.getByRole('group', {name: 'Selected files'}).getByRole('button', {name: 'Move…', exact: true}).click();
  let dialog = page.getByRole('dialog');
  await dialog.getByRole('radio', {name: '~/Reports/', exact: true}).check();
  await dialog.getByRole('button', {name: 'Move here', exact: true}).click();
  await expect(files.getByRole('alert')).toContainText('Selected items have the same name.');
  expect(changes).toEqual([]);
  // Closing a picker preserves the selection. A selected parent excludes a selected child from the operation.
  await files.getByRole('button', {name: 'Clear selection', exact: true}).click();
  for (const path of ['Docs', 'same.txt']) await files.getByRole('checkbox', {name: `Select ${path}`, exact: true}).check();
  await files.getByRole('group', {name: 'Selected files'}).getByRole('button', {name: 'Move…', exact: true}).click();
  dialog = page.getByRole('dialog');
  await expect(dialog.getByRole('radio', {name: '~/Docs/', exact: true})).toBeDisabled();
  await expect(dialog.getByRole('radio', {name: '~/Docs/Inner/', exact: true})).toBeDisabled();
  await dialog.getByRole('button', {name: 'Cancel', exact: true}).click();
  await expect(files.getByRole('group', {name: 'Selected files'})).toContainText('2 selected');
  await files.getByRole('button', {name: 'Clear selection', exact: true}).click();
  await files.getByRole('checkbox', {name: 'Select Docs/same.txt', exact: true}).check();
  await files.getByRole('button', {name: 'Collapse all folders', exact: true}).click();
  await expect(files.getByRole('group', {name: 'Selected files'})).toHaveCount(0);
});

test('Files multiple selection is bounded and selected rows move together by drag and row menu', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = {'': [vmEntry('Target', 'directory'), ...Array.from({length: 105}, (_, i) => vmEntry(`${String(i).padStart(3, '0')}.txt`))], Target: []};
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files'), tree = files.getByRole('tree');
  await files.getByRole('treeitem', {name: '000.txt', exact: true}).press('ControlOrMeta+a');
  await expect(files.getByRole('checkbox', {checked: true})).toHaveCount(100);
  await files.getByRole('button', {name: 'Clear selection', exact: true}).click();
  for (const path of ['000.txt', '001.txt']) await files.getByRole('checkbox', {name: `Select ${path}`, exact: true}).check();
  await files.getByRole('button', {name: 'Actions for 000.txt', exact: true}).click();
  const menu = page.getByRole('menu');
  await expect(menu.getByRole('menuitem')).toHaveText(['Move 2 items to…', 'Move 2 items to Trash']);
  await menu.press('Escape');
  const transfer = await page.evaluateHandle(() => new DataTransfer());
  await files.getByRole('treeitem', {name: '000.txt', exact: true}).dispatchEvent('dragstart', {dataTransfer: transfer});
  await tree.getByRole('treeitem', {name: 'Target', exact: true}).dispatchEvent('drop', {dataTransfer: transfer});
  await expect(files.getByRole('status').filter({hasText: '2 of 2 items moved to ~/Target/.'})).toBeVisible();
  expect(changes.map(change => change.body)).toEqual([
    {path: '000.txt', destination: 'Target/000.txt', generation: 3}, {path: '001.txt', destination: 'Target/001.txt', generation: 3}]);
});

test('Files multiple selection Undo stops on an uncertain restore and leaves later entries in Trash', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = {'': ['a.txt', 'b.txt', 'c.txt'].map(name => vmEntry(name))};
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders, (route, body) => route === 'restore' && body.id === '2'.padStart(32, '0') ? {status: 404, json: {}} : undefined);
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  for (const path of ['a.txt', 'b.txt', 'c.txt']) await files.getByRole('checkbox', {name: `Select ${path}`, exact: true}).check();
  await files.getByRole('group', {name: 'Selected files'}).getByRole('button', {name: 'Move to Trash', exact: true}).click();
  await expect(files.getByRole('status').filter({hasText: '3 of 3 items moved to Trash.'})).toBeVisible();
  await files.getByRole('button', {name: 'Undo', exact: true}).click();
  await expect(files.getByRole('alert')).toContainText('1 of 3 items restored. Stopped at b.txt: Change not confirmed.');
  await expect(files.getByRole('alert')).toContainText('1 not attempted. Check Trash before another restore.');
  expect(changes.filter(change => change.route === 'restore').map(change => change.body.id)).toEqual(['3'.padStart(32, '0'), '2'.padStart(32, '0')]);
  await expect(files.getByRole('button', {name: 'Undo', exact: true})).toHaveCount(0);
  await files.getByRole('button', {name: 'Trash', exact: true}).click();
  await expect(files.locator('.files-trash-entry .files-name')).toHaveText(['b.txt', 'a.txt']);
  expect(folders[''].map(entry => entry.name)).toEqual(['c.txt']);
});

test('Files multiple selection clears a row removed by an automatic listing without selecting its replacement', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await page.clock.install();
  const folders = {'': [vmEntry('gone.txt'), vmEntry('keep.txt')]};
  await vmFiles(page, folders, {manage: () => true});
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  await files.getByRole('checkbox', {name: 'Select gone.txt', exact: true}).check();
  folders[''] = [vmEntry('keep.txt'), vmEntry('new.txt')];
  await page.clock.runFor(5100);
  await expect(files.getByRole('treeitem', {name: 'gone.txt', exact: true})).toHaveCount(0);
  await expect(files.getByRole('group', {name: 'Selected files'})).toHaveCount(0);
  await expect(files.getByRole('checkbox', {checked: true})).toHaveCount(0);
  await expect(files.getByRole('checkbox', {name: 'Select new.txt', exact: true})).not.toBeChecked();
});

test('Files multiple selection discards a drag after visibility clears the source tree', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = manageFolders();
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  for (const path of ['a.txt', 'notes.md']) await files.getByRole('checkbox', {name: `Select ${path}`, exact: true}).check();
  const transfer = await page.evaluateHandle(() => new DataTransfer());
  await files.getByRole('treeitem', {name: 'a.txt', exact: true}).dispatchEvent('dragstart', {dataTransfer: transfer});
  await page.evaluate(() => {Object.defineProperty(document, 'hidden', {configurable: true, value: true}); document.dispatchEvent(new Event('visibilitychange'));});
  await expect(files.getByRole('tree')).toHaveCount(0);
  await page.evaluate(() => {Object.defineProperty(document, 'hidden', {configurable: true, value: false}); document.dispatchEvent(new Event('visibilitychange'));});
  await files.getByRole('button', {name: 'Refresh', exact: true}).click();
  const target = files.getByRole('treeitem', {name: 'Reports', exact: true});
  await expect(target).toBeVisible();
  await target.dispatchEvent('drop', {dataTransfer: transfer});
  await expect(files.getByRole('group', {name: 'Selected files'})).toHaveCount(0);
  expect(changes).toEqual([]);
});

for (const variant of ['awake', 'asleep', 'another status', 'twice', 'outage', 'closed', 'closed asleep'] as const) test(`Files Refresh during a status read: ${variant}`, async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  let computer = 'awake';
  const calls = await vmFiles(page, {'': [vmEntry('notes.md')]}, {state: () => computer});
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files'), item = files.getByRole('treeitem', {name: 'notes.md', exact: true});
  const refresh = files.getByRole('button', {name: 'Refresh', exact: true});
  await expect(item).toBeVisible();
  let release!: () => void, held = 0, holding = false, reads = 0;
  const reply = new Promise<void>(resolve => {release = resolve;});
  await page.route('**/workspace/files/status', async route => {
    reads++;
    if (!holding) return route.fallback().catch(() => {});
    held++;
    await reply;
    return route.fallback().catch(() => {});
  });
  if (variant === 'outage') {
    // The visible, listed tree loses the computer, then the browser is online again.
    await page.evaluate(() => window.dispatchEvent(new Event('offline')));
    await expect(files.getByRole('tree')).toHaveCount(0);
    holding = true;
    await page.evaluate(() => window.dispatchEvent(new Event('online')));
  } else {
    await setHidden(page, true);
    await expect(files.getByRole('tree')).toHaveCount(0);
    if (variant === 'asleep' || variant === 'closed asleep') computer = 'asleep';
    holding = true;
    await setHidden(page, false);
  }
  await expect.poll(() => held).toBeGreaterThan(0);
  const before = lists(calls).length;
  await refresh.click();
  if (variant === 'twice') await refresh.click();
  // Hiding the tab publishes an unknown status, which ends the waiting Refresh.
  if (variant === 'another status') {await setHidden(page, true); await setHidden(page, false);}
  const closed = variant === 'closed' || variant === 'closed asleep';
  if (closed) {
    const pane = page.getByRole('article', {name: 'Pane: Files'});
    if (await pane.count()) await pane.getByRole('button', {name: 'Close the pane Files', exact: true}).click();
    await page.getByRole('navigation', {name: 'Rail views'}).getByRole('button', {name: 'Agents', exact: true}).click();
    await expect(page.locator('#rail-files')).toHaveCount(0);
    await expect(pane).toHaveCount(0);
  }
  release();
  const home = [{path: '', after: '', revision: null, generation: null}];
  if (variant === 'asleep') {
    await expect.poll(() => starts(calls).length).toBe(1);
    expect(lists(calls).slice(before)).toEqual([]);
    return;
  }
  // A later status read shows that the released read and anything it led to have been handled.
  const later = async () => {
    const seen = reads;
    await page.evaluate(() => window.dispatchEvent(new Event('online')));
    await expect.poll(() => reads).toBeGreaterThan(seen);
  };
  if (closed) {
    await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', variant === 'closed' ? 'on' : 'off');
    await later();
    expect(lists(calls).slice(before)).toEqual([]);
    expect(starts(calls)).toEqual([]);
    return;
  }
  if (variant === 'another status') {
    // The ended Refresh lists nothing: the awake status shows, and only the next Refresh lists.
    await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'on');
    await later();
    expect(lists(calls).slice(before)).toEqual([]);
    await expect(files.getByRole('tree')).toHaveCount(0);
    await refresh.click();
  }
  await expect(item).toBeVisible();
  expect(lists(calls).slice(before)).toEqual(home);
  expect(starts(calls)).toEqual([]);
});

for (const width of [1440, 390]) test(`Files Trash keeps names and details above its actions at ${width}px`, async ({page}) => {
  await page.setViewportSize({width, height: 900});
  const name = 'live-multiselect-acceptance-document-20261019.txt', folder = 'a-folder-with-a-long-name-and-its-original-details';
  const folders = {'': [vmEntry(name), vmEntry(folder, 'directory')], [folder]: [vmEntry('inside.txt')]};
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const files = width < 700 ? page.locator('.pane-files') : page.locator('#rail-files');
  for (const path of [name, folder]) await files.getByRole('checkbox', {name: `Select ${path}`, exact: true}).check();
  await files.getByRole('group', {name: 'Selected files'}).getByRole('button', {name: 'Move to Trash', exact: true}).click();
  await expect(files.getByRole('button', {name: 'Undo', exact: true})).toBeVisible();
  await files.getByRole('button', {name: 'Trash', exact: true}).click();
  const trash = files.getByRole('region', {name: 'Trash'}), entries = trash.getByRole('listitem');
  await expect(entries).toHaveCount(2);
  for (const entry of await entries.all()) {
    const outer = (await entry.boundingBox())!, text = (await entry.locator('.files-trash-text').boundingBox())!;
    const actions = (await entry.locator('.files-trash-actions').boundingBox())!;
    expect(text.width).toBeGreaterThan(outer.width - 60);
    expect(actions.y).toBeGreaterThanOrEqual(text.y + text.height);
    expect(actions.x).toBeGreaterThanOrEqual(text.x - 1);
    expect(actions.x + actions.width).toBeLessThanOrEqual(outer.x + outer.width);
    expect(await entry.locator('.files-name').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await trash.getByRole('button', {name: `Restore ${name}`, exact: true}).click();
  await expect(entries).toHaveCount(1);
  await trash.getByRole('button', {name: `Delete ${folder} for ever`, exact: true}).click();
  await expect(trash.getByRole('alertdialog')).toContainText('This cannot be undone.');
  await trash.getByRole('button', {name: 'Cancel', exact: true}).click();
  expect(changes.filter(change => change.route === 'purge')).toEqual([]);
});

test('Files single delete keeps the loaded pages and scroll position while its listing updates', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await page.clock.install();
  const folders = {'': Array.from({length: 300}, (_, i) => vmEntry(`file-${String(i).padStart(3, '0')}.txt`))};
  let hold = false, release: (() => void) | undefined;
  const calls = await vmFiles(page, folders, {manage: () => true, list: async body => {
    if (!hold || body.after) return;
    hold = false;
    await new Promise<void>(resolve => {release = resolve;});
  }});
  await vmManage(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files'), tree = files.getByRole('tree');
  await files.getByRole('button', {name: 'Load more', exact: true}).click();
  const row = tree.getByRole('treeitem', {name: 'file-220.txt', exact: true});
  await row.scrollIntoViewIfNeeded();
  await row.focus();
  const before = await tree.evaluate(el => el.scrollTop);
  expect(before).toBeGreaterThan(1000);
  hold = true;
  await row.press('Delete');
  await expect.poll(() => Boolean(release)).toBe(true);
  await expect(tree.getByRole('treeitem')).toHaveCount(256);
  expect(await tree.evaluate(el => el.scrollTop)).toBeGreaterThan(before - 50);
  // The owner (2026-10-20): the header tools stay usable while the listing updates.
  await expect(files.getByRole('button', {name: 'Refresh', exact: true})).toBeEnabled();
  release!();
  await expect(row).toHaveCount(0);
  await expect(tree.getByRole('treeitem', {name: 'file-256.txt', exact: true})).toHaveCount(1);
  expect(await tree.evaluate(el => Math.abs(el.scrollTop))).toBeGreaterThan(before - 50);
  expect(lists(calls).slice(-2)).toEqual([
    {path: '', after: '', revision: null, generation: 3},
    {path: '', after: 'file-127.txt', revision: vmRevision, generation: 3},
  ]);
});

const staleFolders = (): VmFolders => ({'': [vmEntry('Docs', 'directory'), vmEntry('Reports', 'directory'),
  ...Array.from({length: 60}, (_, i) => vmEntry(`f${String(i).padStart(3, '0')}.txt`))], 'Docs': [vmEntry('one.txt')], 'Reports': []});

async function staleTree(page: Page, folders: VmFolders) {
  await page.setViewportSize({width: 1440, height: 900});
  await page.clock.install();
  const held = {paths: null as string[] | null, waiting: [] as (() => void)[], fail: false, revision: vmRevision};
  const calls = await vmFiles(page, folders, {manage: () => true, revision: () => held.revision, list: async body => {
    if (!held.paths?.includes(body.path)) return;
    await new Promise<void>(resolve => {held.waiting.push(resolve);});
    if (held.fail) return {status: 404, json: {}};
  }});
  const uploads = await vmUploads(page, folders);
  const {changes} = await vmManage(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const rail = page.locator('#rail-files'), tree = rail.getByRole('tree', {name: 'Home folder'});
  await tree.getByRole('treeitem', {name: /^Docs/}).click();
  await expect(tree.getByRole('treeitem', {name: /^one\.txt/})).toBeVisible();
  await tree.getByRole('treeitem', {name: /^Reports/}).click();
  await expect(tree.getByText('This folder is empty.')).toBeVisible();
  const scrolled = tree.getByRole('treeitem', {name: /^f050\.txt/});
  await scrolled.scrollIntoViewIfNeeded();
  // A focused Home file makes Home the target of New folder and Upload.
  await scrolled.focus();
  let scroll = await tree.evaluate(el => el.scrollTop);
  expect(scroll).toBeGreaterThan(100);
  const names = () => tree.getByRole('treeitem').evaluateAll(rows => rows.map(row => (row as HTMLElement).dataset.path));
  const hold = (...paths: string[]) => {held.paths = paths; held.waiting = [];};
  const release = async () => {
    held.paths = null;
    for (const resume of held.waiting.splice(0)) resume();
    await page.clock.runFor(100);
  };
  /* While the refresh waits: no Loading…, the header tools usable, the old rows, folders and scroll in place. */
  // A background check is not a foreground listing, so only a change's refresh marks the tree busy.
  // A new folder's name field scrolls to its row, so that change compares the scroll from its own start.
  const expectStale = async (rows: (string | undefined)[], busy = true, rescroll = false) => {
    await expect.poll(() => held.waiting.length).toBeGreaterThan(0);
    if (rescroll) scroll = await tree.evaluate(el => el.scrollTop);
    await page.clock.runFor(300);
    await expect(rail.getByText('Loading…')).toHaveCount(0);
    for (const tool of ['Refresh', /^Upload files to/, /^New folder in/, 'Trash', 'Collapse all folders'])
      await expect(rail.locator('.files-head').getByRole('button', {name: tool, exact: typeof tool === 'string'})).toBeEnabled();
    await expect(rail.getByLabel('Filter loaded files')).toBeVisible();
    expect(await names()).toEqual(rows);
    await expect(tree.getByRole('treeitem', {name: /^Docs/})).toHaveAttribute('aria-expanded', 'true');
    await expect(tree.getByRole('treeitem', {name: /^one\.txt/})).toBeVisible();
    if (busy) await expect(tree).toHaveAttribute('aria-busy', 'true');
    expect(Math.abs(await tree.evaluate(el => el.scrollTop) - scroll)).toBeLessThan(30);
  };
  const expectSettled = async () => {
    await expect(tree).not.toHaveAttribute('aria-busy', 'true');
    await expect(rail.getByText('Loading…')).toHaveCount(0);
    await expect(tree.getByRole('treeitem', {name: /^Docs/})).toHaveAttribute('aria-expanded', 'true');
    await expect(tree.getByRole('treeitem', {name: /^one\.txt/})).toBeVisible();
    expect(Math.abs(await tree.evaluate(el => el.scrollTop) - scroll)).toBeLessThan(30);
  };
  return {held, calls, uploads, changes, rail, tree, names, hold, release, expectStale, expectSettled};
}

const staleChanges: [string, (t: Awaited<ReturnType<typeof staleTree>>, page: Page) => Promise<void>, (t: Awaited<ReturnType<typeof staleTree>>) => Promise<void>][] = [
  ['a new folder', async ({rail, hold}) => {
    hold('');
    await rail.getByRole('button', {name: 'New folder in ~/', exact: true}).click();
    await rail.getByRole('textbox', {name: 'New folder name in ~/'}).fill('Plans');
    await rail.getByRole('textbox', {name: 'New folder name in ~/'}).press('Enter');
  }, async ({tree}) => {await expect(tree.getByRole('treeitem', {name: /^Plans/})).toBeVisible();}],
  ['a rename', async ({tree, rail, hold}) => {
    const row = tree.getByRole('treeitem', {name: /^f050\.txt/});
    await row.focus(); await row.press('F2');
    hold('');
    await rail.getByRole('textbox', {name: 'New name for f050.txt'}).fill('renamed.txt');
    await rail.getByRole('textbox', {name: 'New name for f050.txt'}).press('Enter');
  }, async ({tree}) => {
    await expect(tree.getByRole('treeitem', {name: /^renamed\.txt/})).toBeVisible();
    await expect(tree.getByRole('treeitem', {name: /^f050\.txt/})).toHaveCount(0);
  }],
  ['Move to…', async ({tree, hold}, page) => {
    await tree.getByRole('treeitem', {name: /^f050\.txt/}).click({button: 'right'});
    await page.getByRole('menuitem', {name: 'Move to…'}).click();
    const dialog = page.getByRole('dialog', {name: 'Move f050.txt to…'});
    await dialog.getByRole('radio', {name: '~/Docs/'}).check();
    hold('', 'Docs');
    await dialog.getByRole('button', {name: 'Move here'}).click();
  }, async ({tree}) => {
    await expect(tree.getByRole('treeitem', {name: /^f050\.txt/})).toHaveAttribute('aria-level', '2');
  }],
  ['Move to Trash', async ({tree, hold}, page) => {
    await tree.getByRole('treeitem', {name: /^f050\.txt/}).click({button: 'right'});
    hold('');
    await page.getByRole('menuitem', {name: 'Move to Trash'}).click();
  }, async ({tree}) => {await expect(tree.getByRole('treeitem', {name: /^f050\.txt/})).toHaveCount(0);}],
  ['Undo', async ({tree, rail, hold}, page) => {
    await tree.getByRole('treeitem', {name: /^f049\.txt/}).click({button: 'right'});
    await page.getByRole('menuitem', {name: 'Move to Trash'}).click();
    await expect(tree.getByRole('treeitem', {name: /^f049\.txt/})).toHaveCount(0);
    hold('');
    await rail.getByRole('button', {name: 'Undo'}).click();
  }, async ({tree}) => {await expect(tree.getByRole('treeitem', {name: /^f049\.txt/})).toBeVisible();}],
  ['an upload', async ({tree, hold}, page) => {
    hold('');
    await tree.dispatchEvent('drop', {dataTransfer: await page.evaluateHandle(() => {
      const value = new DataTransfer(); value.items.add(new File(['U'], 'uploaded.txt')); return value;})});
  }, async ({tree}) => {await expect(tree.getByRole('treeitem', {name: /^uploaded\.txt/})).toBeVisible();}],
  ['a live update from an agent', async ({held, hold}, page) => {
    hold('');
    held.revision = 'b'.repeat(64);
    await page.clock.runFor(5100);
  }, async ({tree}) => {await expect(tree.getByRole('treeitem', {name: /^f060-bot\.txt/})).toBeVisible();}],
];

for (const [kind, change, changed] of staleChanges) test(`Files keeps the tree and header tools while ${kind} refreshes its listing`, async ({page}) => {
  const folders = staleFolders();
  const t = await staleTree(page, folders);
  if (kind.startsWith('a live')) folders[''].push(vmEntry('f060-bot.txt'));
  // The change acts on the old rows; the rows that the change shows come only from the new listing.
  let rows = await t.names();
  if (kind === 'Undo') {
    await change(t, page);
    rows = rows.filter(path => path !== 'f049.txt');
  } else await change(t, page);
  await t.expectStale(rows, !kind.startsWith('a live'), kind === 'a new folder');
  await t.release();
  await changed(t);
  await t.expectSettled();
});

test('Files keeps the selection, focus, scroll and open folders when a refresh replaces the rows', async ({page}) => {
  const folders = staleFolders();
  const t = await staleTree(page, folders);
  const {tree, rail} = t;
  // Two picked rows and a focused row that the change does not touch.
  await tree.getByRole('treeitem', {name: /^f048\.txt/}).click({modifiers: ['ControlOrMeta']});
  await tree.getByRole('treeitem', {name: /^f052\.txt/}).click({modifiers: ['ControlOrMeta']});
  await expect(rail.getByRole('group', {name: 'Selected files'})).toContainText('2 selected');
  const focused = tree.getByRole('treeitem', {name: /^f052\.txt/});
  await expect(focused).toBeFocused();
  const element = await focused.elementHandle();
  t.hold('');
  await rail.getByRole('button', {name: 'New folder in ~/', exact: true}).click();
  await rail.getByRole('textbox', {name: 'New folder name in ~/'}).fill('Plans');
  await rail.getByRole('textbox', {name: 'New folder name in ~/'}).press('Enter');
  await expect.poll(() => t.held.waiting.length).toBeGreaterThan(0);
  await expect(rail.getByText('Loading…')).toHaveCount(0);
  await expect(rail.getByRole('group', {name: 'Selected files'})).toContainText('2 selected');
  await focused.focus();
  await t.release();
  await expect(tree.getByRole('treeitem', {name: /^Plans/})).toBeVisible();
  // The live check replaces the rows in place: the same row element keeps the focus.
  folders[''].push(vmEntry('f060-bot.txt')); t.held.revision = 'c'.repeat(64);
  t.hold('');
  await page.clock.runFor(5100);
  await t.expectStale(await t.names(), false, true);
  await expect(focused).toBeFocused();
  await t.release();
  await expect(tree.getByRole('treeitem', {name: /^f060-bot\.txt/})).toBeVisible();
  await expect(focused).toBeFocused();
  expect(await element!.evaluate(node => node.isConnected && node === document.activeElement)).toBe(true);
  await expect(tree.getByRole('treeitem', {name: /^f048\.txt/})).toHaveAttribute('aria-selected', 'true');
  await expect(tree.getByRole('treeitem', {name: /^f052\.txt/})).toHaveAttribute('aria-selected', 'true');
  await expect(rail.getByRole('group', {name: 'Selected files'})).toContainText('2 selected');
  await t.expectSettled();
});

test('Files keeps the rows after a failed refresh, says they may be out of date, and retries', async ({page}) => {
  const folders = staleFolders();
  const t = await staleTree(page, folders);
  const {tree, rail, held} = t;
  const before = await t.names();
  held.fail = true;
  await tree.getByRole('treeitem', {name: /^f050\.txt/}).click({button: 'right'});
  t.hold('');
  await page.getByRole('menuitem', {name: 'Move to Trash'}).click();
  await t.expectStale(before);
  await t.release();
  const notice = tree.getByRole('alert');
  await expect(notice).toHaveText('This list may be out of date. It could not be read again.');
  // The old rows stay, marked as possibly out of date; nothing says Refresh failed silently.
  expect(await t.names()).toEqual(before);
  await expect(rail.locator('.files-head').getByRole('button', {name: 'New folder in ~/', exact: true})).toBeEnabled();
  held.fail = false;
  t.hold('');
  await tree.getByRole('button', {name: 'Retry listing ~/', exact: true}).click();
  await expect.poll(() => held.waiting.length).toBeGreaterThan(0);
  await expect(tree.getByRole('button', {name: 'Retry listing ~/', exact: true})).toBeDisabled();
  await expect(rail.getByText('Loading…')).toHaveCount(0);
  await t.release();
  await expect(notice).toHaveCount(0);
  await expect(tree.getByRole('treeitem', {name: /^f050\.txt/})).toHaveCount(0);
  // A failed refresh of an open folder keeps its rows in the same way.
  held.fail = true;
  await tree.getByRole('treeitem', {name: /^f051\.txt/}).click({button: 'right'});
  await page.getByRole('menuitem', {name: 'Move to…'}).click();
  await page.getByRole('dialog', {name: 'Move f051.txt to…'}).getByRole('radio', {name: '~/Docs/'}).check();
  t.hold('Docs');
  await page.getByRole('dialog', {name: 'Move f051.txt to…'}).getByRole('button', {name: 'Move here'}).click();
  await expect.poll(() => held.waiting.length).toBeGreaterThan(0);
  await t.release();
  await expect(tree.getByRole('alert')).toHaveText('This list may be out of date. It could not be read again.');
  await expect(tree.getByRole('treeitem', {name: /^one\.txt/})).toBeVisible();
  held.fail = false;
  await tree.getByRole('button', {name: 'Retry listing ~/Docs/', exact: true}).click();
  await expect(tree.getByRole('treeitem', {name: /^f051\.txt/})).toHaveAttribute('aria-level', '2');
  await expect(tree.getByRole('alert')).toHaveCount(0);
});

test('Files lists a folder once more when a second change lands while its refresh runs', async ({page}) => {
  const folders = staleFolders();
  const t = await staleTree(page, folders);
  const {tree, changes} = t;
  await tree.getByRole('treeitem', {name: /^f050\.txt/}).click({button: 'right'});
  t.hold('');
  await page.getByRole('menuitem', {name: 'Move to Trash'}).click();
  await expect.poll(() => t.held.waiting.length).toBe(1);
  // The header and row actions stay usable, so a second change can start on the old rows.
  await tree.getByRole('treeitem', {name: /^f051\.txt/}).click({button: 'right'});
  await page.getByRole('menuitem', {name: 'Move to Trash'}).click();
  await expect.poll(() => changes.filter(change => change.route === 'trash').length).toBe(2);
  await t.release();
  await expect(tree.getByRole('treeitem', {name: /^f051\.txt/})).toHaveCount(0);
  await expect(tree.getByRole('treeitem', {name: /^f050\.txt/})).toHaveCount(0);
  expect(lists(t.calls).filter(body => body.path === '' && body.generation === 3)).toHaveLength(2);
  await t.expectSettled();
});

test('Files shows Loading… only for the first listing of a folder', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await page.clock.install();
  const folders = staleFolders();
  let held: string | null = '', resume: (() => void) | null = null;
  await vmFiles(page, folders, {manage: () => true, list: async body => {
    if (held !== body.path) return;
    await new Promise<void>(resolve => {resume = resolve;});
  }});
  await vmManage(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const rail = page.locator('#rail-files'), tree = rail.getByRole('tree', {name: 'Home folder'});
  await expect(tree.getByText('Loading…')).toBeVisible();
  await expect.poll(() => Boolean(resume)).toBe(true);
  held = 'Docs'; const home = resume!; resume = null; home();
  await expect(tree.getByRole('treeitem', {name: /^f000\.txt/})).toBeVisible();
  await expect(tree.getByText('Loading…')).toHaveCount(0);
  await tree.getByRole('treeitem', {name: /^Docs/}).click();
  await expect(tree.getByText('Loading…')).toBeVisible();
  await expect.poll(() => Boolean(resume)).toBe(true);
  held = null; resume!();
  await expect(tree.getByRole('treeitem', {name: /^one\.txt/})).toBeVisible();
  await expect(tree.getByText('Loading…')).toHaveCount(0);
});

test('Files Trash confirms and removes an entry in place without jumping to the top', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const folders = {'': Array.from({length: 30}, (_, i) => vmEntry(`file-${String(i).padStart(3, '0')}.txt`))};
  await vmFiles(page, folders, {manage: () => true});
  const {changes} = await vmManage(page, folders);
  await start(page, {files: true, hash: '#pane=files'});
  const files = page.locator('#rail-files');
  await files.getByRole('treeitem', {name: 'file-000.txt', exact: true}).press('ControlOrMeta+a');
  await files.getByRole('group', {name: 'Selected files'}).getByRole('button', {name: 'Move to Trash', exact: true}).click();
  await expect(files.getByRole('button', {name: 'Undo', exact: true})).toBeVisible();
  await files.getByRole('button', {name: 'Trash', exact: true}).click();
  const trash = files.getByRole('region', {name: 'Trash'}), entry = trash.getByRole('listitem').filter({hasText: 'file-015.txt'});
  await entry.scrollIntoViewIfNeeded();
  const before = await trash.evaluate(el => el.scrollTop);
  expect(before).toBeGreaterThan(500);
  await entry.getByRole('button', {name: 'Delete file-015.txt for ever', exact: true}).click();
  await expect(entry.getByRole('alertdialog')).toBeVisible();
  expect(await trash.evaluate(el => el.scrollTop)).toBeGreaterThan(before - 200);
  await entry.getByRole('button', {name: 'Cancel', exact: true}).click();
  expect(await trash.evaluate(el => el.scrollTop)).toBeGreaterThan(before - 200);
  await entry.getByRole('button', {name: 'Delete file-015.txt for ever', exact: true}).click();
  await entry.getByRole('button', {name: 'Delete for ever', exact: true}).click();
  await expect(entry).toHaveCount(0);
  await expect(trash.getByRole('listitem')).toHaveCount(29);
  expect(await trash.evaluate(el => el.scrollTop)).toBeGreaterThan(before - 200);
  expect(changes.filter(change => change.route === 'purge')).toHaveLength(1);
});

for (const width of [1440, 390]) test(`Files reloads an empty tree after an external wake at ${width}px`, async ({page}) => {
  await page.setViewportSize({width, height: 900});
  await page.clock.install({time: new Date('2030-01-01T12:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T12:00:01Z'));
  let state = 'awake', generation = 3;
  const folders = {'': [] as ReturnType<typeof vmEntry>[]};
  const calls = await vmFiles(page, folders, {state: () => state, generation: () => generation});
  // A 503 from the desktop watch asks for a service probe. Its 5 s time limit runs on the fake clock, so a
  // probe still on the network when runFor(5100) starts timed out, marked the service lost and cancelled the status read.
  const requests = await start(page, {files: true, hash: '#pane=files',
    desktop: path => path === '/desktop/api/watch' ? {json: {state: 'idle', generation: null, run: null}} : undefined});
  const files = width < 600 ? page.locator('.pane-files') : page.locator('#rail-files');
  await expect(files.getByText('This folder is empty.')).toBeVisible();
  // An empty folder also receives live checks while the same computer stays awake.
  folders[''].push(vmEntry('live.txt'));
  await page.clock.runFor(5100);
  await expect(files.getByRole('treeitem', {name: 'live.txt'})).toBeVisible();
  state = 'asleep';
  await page.clock.runFor(5100);
  await expect(files.getByRole('status').first()).toHaveText('off');
  expect(starts(calls)).toHaveLength(0);
  state = 'unavailable';
  await page.clock.runFor(5100);
  await expect(files.getByRole('status').first()).toHaveText('unavailable');
  const before = lists(calls).length;
  folders[''] = [vmEntry('after-start.txt')];
  generation = 4; state = 'awake';
  await page.clock.runFor(5100);
  await expect(files.getByRole('treeitem', {name: 'after-start.txt'})).toBeVisible();
  await expect(files.getByRole('treeitem', {name: 'live.txt'})).toHaveCount(0);
  expect(lists(calls).slice(before)).toEqual([{path: '', after: '', revision: null, generation: null}]);
  expect(starts(calls)).toHaveLength(0);
  expect(requests).not.toContain('service-health');
});

for (const width of [1440, 390]) test(`Files sorts loaded entries by name, date and size at ${width}px`, async ({page}) => {
  await page.setViewportSize({width, height: 900});
  await page.clock.install();
  const folders = {'': [vmEntry('Docs', 'directory'),
    {...vmEntry('a.txt', 'file', 30), modified_ns: 3000000000},
    {...vmEntry('b.txt', 'file', 10), modified_ns: 1000000000},
    {...vmEntry('c.txt', 'file', 20), modified_ns: 2000000000}], Docs: [vmEntry('z.txt'), vmEntry('x.txt')]};
  const calls = await vmFiles(page, folders, {pageSize: 3});
  await start(page, {files: true, hash: '#pane=files'});
  const files = width < 600 ? page.locator('.pane-files') : page.locator('#rail-files');
  const names = files.getByRole('tree').locator('.files-name');
  const sort = files.getByLabel('Sort loaded files');
  await expect(names).toHaveText(['Docs', 'a.txt', 'b.txt']);
  await sort.selectOption('size-asc');
  await expect(names).toHaveText(['Docs', 'b.txt', 'a.txt']);
  await files.getByRole('button', {name: 'Load more'}).click();
  await expect(names).toHaveText(['Docs', 'b.txt', 'c.txt', 'a.txt']);
  for (const [order, expected] of [
    ['size-desc', ['Docs', 'a.txt', 'c.txt', 'b.txt']],
    ['date-desc', ['Docs', 'a.txt', 'c.txt', 'b.txt']],
    ['date-asc', ['Docs', 'b.txt', 'c.txt', 'a.txt']],
    ['name-desc', ['Docs', 'c.txt', 'b.txt', 'a.txt']],
    ['name-asc', ['Docs', 'a.txt', 'b.txt', 'c.txt']],
  ] as const) {
    await sort.selectOption(order);
    await expect(names).toHaveText([...expected]);
  }
  await sort.selectOption('name-desc');
  await files.getByRole('treeitem', {name: 'Docs', exact: true}).click();
  await expect(names).toHaveText(['Docs', 'z.txt', 'x.txt', 'c.txt', 'b.txt', 'a.txt']);
  await files.getByLabel('Filter loaded files').fill('txt');
  await page.clock.runFor(5100);
  await expect(sort).toHaveValue('name-desc');
  await expect(names).toHaveText(['Docs', 'z.txt', 'x.txt', 'c.txt', 'b.txt', 'a.txt']);
  expect(lists(calls).filter(body => body.after)).toEqual([{path: '', after: 'b.txt', revision: vmRevision, generation: 3}]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
