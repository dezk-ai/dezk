import {test, expect, type Page} from '@playwright/test';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {offered} from './harness/security-shell';
import {root, conversation, bot, shown, bootstrap, start, botModels, SCHEMES, lists, reads, openAgentSettings, openRailSearch, simpleBootstrap, pickModelSelect, installAppTestAbort} from './harness/app-shell';
import {luminance, elementContrast as contrast, channelsOf as channels} from './harness/a11y-colors';
import {skillText, routeSkills, learnChat, typeAndSend} from './harness/skills-shell';

installAppTestAbort();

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
  let releaseGettingStarted = () => {};
  const gettingStartedReady = new Promise<void>(resolve => { releaseGettingStarted = resolve; });
  await page.route('https://app.test/account/getting-started', async route => {
    expect(route.request().method()).toBe('POST');
    const claimed = ++claims === 1;
    await gettingStartedReady;
    return route.fulfill({json: {claimed}});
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
    if (action === 'history_page' && body.conversation === conversation) return {json: {turns: [], next_before: null}};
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
  // If Getting Started takes longer than 3s to create, startup opens Assistant and switches once creation completes.
  await expect.poll(() => claims).toBe(1);
  await page.clock.fastForward(3500);
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  releaseGettingStarted();
  await expect(page.locator('#chat-bot-line')).toHaveText('Getting Started');
  await expect(page.locator('#chat-starters')).toContainText('Hi! I am here to help you learn Dezk.');
  await page.locator('#bot-list').getByRole('button', {name: 'Assistant', exact: true}).click();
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
  await expect(page.locator('#bot-templates button.template', {hasText: 'Chief of Staff'})).toContainText('Starter routine (paused): Morning briefing');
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
  // Rail menu no longer has Reset context…, and Delete agent… opens only its modal confirmation.
  await page.keyboard.press('Escape');
  await expect(page.locator('#agent-settings')).toBeHidden();
  await trigger.click();
  await expect(page.getByRole('menuitem', {name: 'Reset context…'})).toHaveCount(0);
  await page.getByRole('menuitem', {name: 'Delete agent…', exact: true}).click();
  await expect(page.locator('#agent-settings')).toBeHidden();
  const confirm = page.getByRole('dialog', {name: 'Delete Research?'});
  await expect(confirm).toBeVisible();
  await expect(confirm).toContainText('Delete Research?');
  await expect(confirm.getByRole('button').first()).toBeFocused();
  await confirm.getByRole('button', {name: 'Keep agent'}).click();
  await expect(confirm).toHaveCount(0);
  await expect(page.locator('#agent-settings')).toBeHidden();
  await expect(trigger).toBeFocused();
  expect(writes).toEqual([]);
  await trigger.click();
  await page.getByRole('menuitem', {name: 'Edit agent', exact: true}).click();
  await expect(editor.getByRole('textbox', {name: 'Agent instructions'})).toHaveValue('Unsaved instructions');
  await page.locator('#agent-settings .agent-modal-close').click();
  await expect(page.locator('#agent-settings')).toBeHidden();
  await trigger.click();
  await page.getByRole('menuitem', {name: 'Delete agent…', exact: true}).click();
  await expect(confirm).toBeVisible();
  await expect(page.locator('#agent-settings')).toBeHidden();
  await page.keyboard.press('Escape');
  await expect(confirm).toHaveCount(0);
  await expect(page.locator('#agent-settings')).toBeHidden();
  await expect(trigger).toBeFocused();
  await trigger.click();
  await page.getByRole('menuitem', {name: 'Delete agent…'}).click();
  await expect(page.locator('#agent-settings')).toBeHidden();
  // The owner (2026-11-10): a deleted agent's model pick is cleared, so it holds no place.
  const forgets: unknown[] = [];
  await page.route('https://app.test/account/model/api/**', route => {
    if (route.request().method() === 'POST') forgets.push(route.request().postDataJSON());
    return route.fallback();
  });
  await page.getByRole('dialog', {name: 'Delete Research?'}).getByRole('button', {name: 'Delete agent', exact: true}).click();
  await expect(confirm).toHaveCount(0);
  await expect(page.locator('#agent-settings')).toBeHidden();
  await expect.poll(() => writes).toEqual(['bot_delete']);
  await expect.poll(() => forgets).toEqual([{bot, forget: true}]);
});

test('rail menu deletes a non-current agent without opening Edit agent and disables confirm on failure', async ({page}) => {
  const other = '30000000-0000-4000-8000-000000000199';
  const writes: unknown[] = [];
  let bots = [{id: bot, name: 'Alpha', default: true}, {id: other, name: 'Beta'}];
  await start(page, {chat: (action, body) => {
    if (action === 'bots') return {json: bots};
    if (action === 'bot_delete') {
      writes.push(body);
      if (writes.length === 1) return {status: 500, json: {error: 'Temporary failure'}};
      bots = bots.filter(item => item.id !== body.bot);
      return {json: {deleted: true}};
    }
    return undefined;
  }});
  await expect(page.locator(`#bot-list [data-bot="${bot}"]`)).toHaveAttribute('aria-pressed', 'true');
  const trigger = page.getByRole('button', {name: 'Actions for Beta', exact: true});
  await trigger.click();
  await page.getByRole('menuitem', {name: 'Delete agent…', exact: true}).click();
  await expect(page.locator('#agent-settings')).toBeHidden();
  const confirm = page.getByRole('dialog', {name: 'Delete Beta?'});
  await expect(confirm).toBeVisible();
  await confirm.getByRole('button', {name: 'Delete agent', exact: true}).click();
  await expect(confirm.getByRole('alert')).toContainText('Refresh before trying again');
  await expect(confirm.getByRole('button', {name: 'Delete agent', exact: true})).toBeDisabled();
  await expect(confirm.getByRole('button', {name: 'Keep agent'})).toBeFocused();
  await expect(page.locator('#agent-settings')).toBeHidden();
  expect(writes).toEqual([{bot: other}]);
  await confirm.getByRole('button', {name: 'Keep agent'}).click();
  await expect(confirm).toHaveCount(0);
  await expect(page.locator('#agent-settings')).toBeHidden();
  await expect(trigger).toBeFocused();
  // Alpha remains selected and Beta is still in the rail after the failed delete.
  await expect(page.locator(`#bot-list [data-bot="${bot}"]`)).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator(`#bot-list [data-bot="${other}"]`)).toBeVisible();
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

  // One-sentence routine input submits without clobbering an unsent chat draft.
  await page.locator('#chat-text').fill('unsent draft text');
  await settingsBtn.click();
  await modal.getByRole('tab', {name: 'Routines'}).click();
  const quickInput = modal.getByLabel('Type what should happen and when');
  await expect(quickInput).toBeVisible();
  await quickInput.fill('Check calendar every weekday at 8am');
  await quickInput.press('Enter');
  await expect(modal).toBeHidden();
  await expect(page.locator('#chat-text')).toHaveValue('unsent draft text');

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
  await page.keyboard.press('Escape');
  await expect(modal).toBeHidden();
  await page.locator('#chat-text').fill('existing unsent note');
  await page.locator('#agent-pill').click();
  await modal.getByRole('tab', {name: 'Routines'}).click();
  await modal.getByRole('button', {name: 'Ask agent to edit: Morning digest'}).click();
  await expect(modal).toBeHidden();
  await expect(page.locator('#chat-text')).toBeFocused();
  await expect(page.locator('#chat-text')).toHaveValue(/^Edit the routine "Morning digest".*\nexisting unsent note$/);
  // Clicking Ask agent to edit again preserves edits already typed after the prefix.
  const editedDraft = (await page.locator('#chat-text').inputValue()) + ' change it to Fridays';
  await page.locator('#chat-text').fill(editedDraft);
  await page.locator('#agent-pill').click();
  await modal.getByRole('tab', {name: 'Routines'}).click();
  await modal.getByRole('button', {name: 'Ask agent to edit: Morning digest'}).click();
  await expect(modal).toBeHidden();
  await expect(page.locator('#chat-text')).toHaveValue(editedDraft);
  await page.locator('#agent-pill').click();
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

test('template starter routine creates paused and Compare with template previews diff before loading draft', async ({page}) => {
  const pausedCreates: any[] = [];
  let updates = 0;
  const customBot = '00000000-0000-4000-8000-0000000000c5';
  const customConv = '00000000-0000-4000-8000-0000000000d5';
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'bot_create') return {json: {id: customBot, name: 'Chief of Staff'}};
    if (action === 'ensure' && body.bot === customBot) return {json: customConv};
    if (action === 'schedule_create_paused') {
      pausedCreates.push(body);
      return {json: {saved: true, routine: {id: 'r-paused', name: body.spec.name, paused: '2027-01-02T12:00:00Z'}}};
    }
    if (action === 'bot_update') { updates++; return {json: {id: customBot}}; }
    if (action === 'bots') return {json: [
      {id: bot, name: 'Assistant', default: true},
      {id: customBot, name: 'Chief of Staff', instructions: 'My custom morning instructions.'},
    ]};
    if (action === 'conversation_bot' && body.conversation === customConv) return {json: {bot: customBot, bot_version: customBot, name: 'Chief of Staff'}};
    if (action === 'history_page' && body.conversation === customConv) return {json: {turns: [], next_before: null}};
    if (action === 'schedules') return {json: []};
    return undefined;
  }});
  await page.getByRole('button', {name: 'Add an agent'}).click();
  await page.locator('#bot-templates button.template', {hasText: 'Chief of Staff'}).click();
  await page.locator('#bot-create').click();
  await expect.poll(() => pausedCreates.length).toBe(1);
  expect(pausedCreates[0].conversation).toBe(customConv);
  expect(pausedCreates[0].spec.name).toBe('Morning briefing');
  expect(pausedCreates[0].spec.calendar.weekdays).toEqual([0, 1, 2, 3, 4]);
  expect(pausedCreates[0].spec.calendar.start_local).toBe('08:30');
  // Editing a Chief of Staff agent whose instructions differ shows Compare with template.
  await page.locator('#bot-list').getByRole('button', {name: 'Chief of Staff', exact: true}).click();
  const modal = await openAgentSettings(page, 'Edit agent');
  await modal.getByRole('button', {name: 'Compare with template'}).click();
  const diff = modal.getByRole('region', {name: 'Template changes for Chief of Staff'});
  await expect(diff).toContainText('− My custom morning instructions.');
  await expect(diff).toContainText('+ You are my chief of staff.');
  await diff.getByRole('button', {name: 'Load template into draft'}).click();
  await expect(modal.getByRole('group', {name: 'Unsaved changes'})).toBeVisible();
  expect(updates).toBe(0);
  await modal.getByRole('button', {name: 'Discard'}).click();
  await expect(modal.getByLabel('Agent instructions')).toHaveValue('My custom morning instructions.');
});
