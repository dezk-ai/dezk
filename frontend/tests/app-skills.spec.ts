import {test, expect, type Page} from '@playwright/test';
import {offered} from './harness/security-shell';
import {conversation, bot, type ChatAnswer, start, observeFixtureRequests, settleFixtureRequests, stepRequestClock, SCHEMES, lists, starts, reads, showBots, openAgentSettings, installAppTestAbort} from './harness/app-shell';
import {elementContrast as contrast} from './harness/a11y-colors';
import {skillText, routeSkills, DRAFT, learnChat, typeAndSend, failedTurn, COMMAND_COUNT} from './harness/skills-shell';

installAppTestAbort();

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
  // Review changes loads the pinned revision and latest revision and renders an inline diff before updating.
  await page.route('https://app.test/skills/text.json**', route => {
    const rev = new URL(route.request().url()).searchParams.get('revision');
    return route.fulfill({json: {name: 'meeting-recap', revision: rev ? Number(rev) : 2,
      text: rev === '1' ? 'Line one\nOld line\n' : 'Line one\nNew line\n'}});
  });
  await page.locator('#chat-bot-skills').getByRole('button', {name: 'Review changes for meeting-recap'}).click();
  const diff = page.getByRole('region', {name: 'Changes for meeting-recap'});
  await expect(diff).toContainText('Revision 1 → latest');
  await expect(diff).toContainText('− Old line');
  await expect(diff).toContainText('+ New line');
  await diff.getByRole('button', {name: 'Close'}).first().click();
  await expect(diff).toHaveCount(0);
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
  const browserChoices: [string, boolean][] = [], spendChoices: (number | null)[] = [], memoryCalls: unknown[] = [];
  await start(page, {chat: (action: string, body: any) => {
    if (action === 'bot_own_browser') { browserChoices.push([body.bot, body.on]); return {json: {id: bot, own_browser: body.on}}; }
    if (action === 'bot_memory_capture') { memoryCalls.push(body); return {json: {id: bot, on: body.on === true}}; }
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
  // ADR 0317: the member's own choice for this agent. It is read, off at first, and saved with the agent.
  const memory = pane.getByRole('checkbox', {name: 'Save lasting facts from my messages'});
  await expect(memory).not.toBeChecked();
  await expect(memory).toBeEnabled();
  await expect(pane.locator('.bot-memory-field label.check')).toHaveAttribute(
    'title', "Reads your messages every 4 turns and saves lasting facts to this agent's notes. Off while notes are shared with a room.");
  await expect(pane.locator('.bot-memory-field details')).toHaveCount(0);
  expect(memoryCalls).toEqual([{bot}]);
  await memory.click();
  expect(memoryCalls).toHaveLength(1);
  await pane.getByRole('button', {name: 'Save agent'}).click();
  await expect(pane.locator('.bot-save-bar').getByRole('status')).toHaveText('Saved');
  await expect(memory).toBeChecked();
  expect(memoryCalls.slice(1)).toEqual([{bot, on: true}]);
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
