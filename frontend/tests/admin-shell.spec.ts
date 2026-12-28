import {test, expect, type Page} from '@playwright/test';
import {resolve} from 'node:path';
import {TABS} from '../src/route';
import {offered} from './harness/security-shell';
import {conversation, bot, bootstrap, start, networkFixture, type OverviewRole, OVERVIEW_ROLES, overviewData, overviewHash, SCHEMES, showRooms, openRoom, roomsFixture, lists, reads, openRailSearch, installAppTestAbort} from './harness/app-shell';
import {parseRgb, contrastRatio} from './harness/a11y-colors';
import {announcementNow, announcementItem} from './harness/announcements-shell';

installAppTestAbort();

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
  Object.assign(simpleData.shell, {admin_assistant: true, assistant_bots: true});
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
  data.snapshots.network={...networkFixture().snapshots.network,can_edit_policy:true,
    team_address_grants:{'removed-group':[{cidr:'203.0.113.31/32',protocol:'tcp',port_start:1194,port_end:1194}]}};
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
    // A warning that stays on the page appears still; only a refused submit shakes.
    if (tab === 'network') await expect(page.locator('#network-retired-rules')).toHaveCSS('animation-name', 'none');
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
