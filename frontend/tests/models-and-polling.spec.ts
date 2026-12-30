import {test, expect} from '@playwright/test';
import {conversation, bot, bootstrap, start, modelPicker, botModels, observeFixtureRequests, settleFixtureRequests, stepRequestClock, runIdle, reloadShell, pendingFixtureReads, openAgentSettings, boxesOf, pickModelSelect, pausePillClock, countIdleWork, installAppTestAbort} from './harness/app-shell';
import {typeAndSend} from './harness/skills-shell';

installAppTestAbort();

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
  const approve = page.getByRole('button', {name: 'Allow once', exact: true});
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

test('the model picker, Edit bot and the composer line name each model', async ({page}) => {
  await page.route('https://app.test/account/model/api/**', route => {
    const forBot = new URL(route.request().url()).searchParams.get('bot')!;
    const base = modelPicker(forBot, 'endpoint:qwen', 'endpoint:qwen');
    return route.fulfill({json: {...base,
      current_lifecycle: 'retiring', current_retires_on: '2027-01-30',
      current_replacement: 'endpoint:sonnet', current_replacement_label: 'Sonnet',
      choices: [...base.choices.map(c => c.key === 'endpoint:qwen' ? {...c, lifecycle: 'retiring', retires_on: '2027-01-30', replacement_label: 'Sonnet'} : c),
      {key: 'endpoint:legacy', label: 'Old · old-local', name: 'Old', model: 'old-local', rates: null, lifecycle: 'legacy'},
      {key: 'endpoint:custom', label: 'Custom · custom-local', name: 'Custom', model: 'custom-local', rates: {input: 500000, output: 1500000}, tier: '$'}]}});
  });
  await start(page);
  const picker = page.getByRole('listbox', {name: 'Choose a model'});
  const pill = page.locator('.promptbar-model-btn');
  await expect(pill).toHaveText('Qwen (retiring Jan 30, 2027)');
  await expect(page.locator('.composer-line')).toContainText('Qwen stops on Jan 30, 2027. Switch this agent to Sonnet.');
  await pill.click();
  await expect(picker.getByRole('option', {name: 'Qwen (retiring Jan 30, 2027)', exact: true})).toBeVisible();
  await expect(picker.getByRole('option', {name: /Sonnet \(default\)/}).locator('.promptbar-model-row-name')).toHaveAttribute('title', / \(default\)$/);
  await expect(picker.locator('.promptbar-model-row-name')).toHaveText([
    'Custom', 'Haiku', 'Qwen (retiring Jan 30, 2027)', 'Sonnet (default)',
  ]);
  await expect(picker.getByRole('option', {name: /Old/})).toHaveCount(0);
  await expect(picker.getByRole('option', {name: /Custom/}).locator('.cost-slots.cost-tier-1')).toHaveAttribute('title', /\$0\.50 in · \$1\.50 out per M tokens/);
  await expect(picker).not.toContainText('per M tokens');
  await expect(picker.getByRole('option', {name: 'Qwen (retiring Jan 30, 2027)', exact: true}).locator('.promptbar-model-row-meta')).toBeHidden();
  const promptBodies = picker.locator('.promptbar-model-row-body');
  const promptBodyBoxes = await promptBodies.evaluateAll(nodes => nodes.map(node => {
    const r = node.getBoundingClientRect();
    return {x: r.x, height: r.height};
  }));
  expect(promptBodyBoxes.filter(b => b.height > 0)).toHaveLength(4);
  for (let i = 1; i < promptBodyBoxes.length; i++) {
    expect(Math.abs(promptBodyBoxes[i].x - promptBodyBoxes[0].x)).toBeLessThanOrEqual(0.5);
  }
  await page.keyboard.press('Escape');
  await openAgentSettings(page, 'Edit agent');
  const field = page.getByRole('button', {name: 'Model for this agent'});
  await field.click();
  const listbox = page.getByRole('listbox', {name: 'Model for this agent'});
  await expect(listbox.getByRole('option', {name: /Haiku/})).toContainText('Haiku');
  await expect(listbox.locator('.model-select-option-name')).toHaveText(['Custom', 'Haiku', 'Qwen (retiring Jan 30, 2027)', 'Sonnet']);
  await expect(listbox.getByRole('option', {name: /Custom/}).locator('.cost-slots.cost-tier-1')).toHaveAttribute('title', /\$0\.50 in · \$1\.50 out per M tokens/);
  await expect(listbox).not.toContainText('per M tokens');
  await expect(listbox.getByRole('option', {name: 'Qwen (retiring Jan 30, 2027)', exact: true}).locator('.model-select-option-meta')).toBeHidden();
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
  const bodyBoxes = await bodies.evaluateAll(nodes => nodes.map(node => {
    const r = node.getBoundingClientRect();
    return {x: r.x, height: r.height};
  }));
  expect(bodyBoxes.filter(b => b.height > 0)).toHaveLength(count);
  for (let i = 1; i < bodyBoxes.length; i++) {
    expect(Math.abs(bodyBoxes[i].x - bodyBoxes[0].x)).toBeLessThanOrEqual(0.5);
  }
});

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
