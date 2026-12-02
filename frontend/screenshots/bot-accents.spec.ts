import {test, expect, Page} from '@playwright/test';
import {mkdirSync, readFileSync} from 'node:fs';
import {resolve} from 'node:path';

// An internal change screenshots: the bot rail and the conversation header with several bots, from sample data.
// No Django, model or guest. SHOTS_LABEL names the set (before or after); SHOTS_DIR overrides the folder.
const root = resolve(import.meta.dirname, '../..');
const include = readFileSync(resolve(root, 'tenancy/templates/tenancy/chat_assets.html'), 'utf8');
const bundle = include.match(/chat-assets\/([^']+)/)![1];
const asset = (name: string) => readFileSync(resolve(root, 'tenancy/static/tenancy', name), 'utf8');
const out = resolve(process.env.SHOTS_DIR || resolve(root, 'docs/screenshots/2026-10-20-bot-accents'), process.env.SHOTS_LABEL || 'after');

const conversation = '20000000-0000-4000-8000-000000000001';
// Fixed sample identifiers in the uuid4 form the bot store issues.
const bots = [
  {id: '6b0f2c1e-8d4a-4f6e-9c3b-2a7d5e1f0a93', name: 'Assistant', default: true, instructions: "The platform's own instructions."},
  {id: 'c47e9a12-5b3d-4c8f-a1e6-0d2f7b9c4e58', name: 'Chief of Staff', icon: 'briefcase', instructions: 'Morning briefing, calendar and inbox'},
  {id: '1f8d3b6a-9e2c-4a7d-b5f0-6c4e8a2d1b37', name: 'Research Analyst', icon: 'chart', instructions: 'Summaries with sources'},
  {id: 'e2a5c8f1-3d6b-4e9a-8c2f-5b1d7a4e9c06', name: 'Finance Watch', icon: 'bank', instructions: 'Invoices, bills and renewals'},
];
const chosen = bots[1];

function bootstrap(theme: string, layout: string) {
  return {
    schema: 1, bundle,
    member: {display_name: 'Dana Reyes', role: 'Company administrator', organization: 'Fixture Company', timezone: 'America/New_York',
      appearance: {theme, layout, url: '/account/appearance'}},
    account: {email: 'dana@example.com', memberships: [{id: 'm1', organization: 'Fixture Company', role: 'Company administrator', selected: true}],
      logout_url: '/accounts/logout/', vm_recovery_url: null},
    shell: {chat: true, admin_assistant: true, desktop: {configured: true, renewable: true, locked_down: false, provisioned: true, state: 'Awake'},
      settings: false, company_tabs: [], company_tab_labels: {},
      company_tab: 'overview', models_task: 'choose', models_current_label: '', model_selection_available: false},
    notices: {connector: null, settings: null, network: null, connector_result: null},
    snapshots: {connections: {selected: null, slots: [], providers: [], history: []}},
  };
}

async function render(page: Page, theme: string, layout = 'workspace') {
  const now = Math.floor(Date.now() / 1000);
  const turns = [{message: '00000000-0000-4000-8000-000000000001', run: '10000000-0000-4000-8000-000000000001', cursor: 1,
    text: 'What do I owe before the 10:00 budget review?', state: 'completed', outcome: 'completed', actions: [],
    chunks: ['Two items. Send the revised Q4 forecast to Priya, and confirm the room booking for Thursday.']}];
  await page.route('https://app.test/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/bootstrap') return route.fulfill({json: bootstrap(theme, layout)});
    if (url.pathname.startsWith('/chat/')) {
      const action = url.pathname.split('/').at(-1)!;
      const body = route.request().method() === 'POST' ? route.request().postDataJSON() : {};
      if (action === 'authorize') return route.fulfill({json: {csrf: 'chat-csrf'}});
      if (action === 'bots') return route.fulfill({json: bots});
      if (action === 'conversation_bot') return route.fulfill({json: {bot: chosen.id, bot_version: chosen.id, name: chosen.name}});
      if (action === 'create' || action === 'ensure') return route.fulfill({json: conversation});
      if (action === 'conversations') return route.fulfill({json: body.bot === chosen.id
        ? [{conversation, bot: chosen.id, turns: 1, updated: now, title: turns[0].text}] : []});
      if (action === 'history_page') return route.fulfill({json: {turns, next_before: null}});
      if (action === 'stream_page') return route.fulfill({status: 503});
      return route.fulfill({json: []});
    }
    if (url.pathname.startsWith('/desktop/')) return route.fulfill({status: 503, json: {}});
    if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/company/') || url.pathname.startsWith('/account/'))
      return route.fulfill({status: 404, json: {}});
    return route.fulfill({contentType: 'text/html', body: `<!doctype html><html><head>
      <meta name="viewport" content="width=device-width, initial-scale=1"></head><body>
      <form id="csrf-source" hidden><input name="csrfmiddlewaretoken" value="page-csrf"></form>
      <div id="app-root" data-bootstrap="/api/bootstrap" data-login-url="/accounts/login/"><p>Loading your workspace…</p></div></body></html>`});
  });
  await page.goto('https://app.test/#conversation=' + conversation);
  await page.addStyleTag({content: asset('home.css')});
  await page.addStyleTag({content: asset('appearance.css')});
  await page.addScriptTag({content: asset('chat-assets/' + bundle)});
  await page.addScriptTag({content: asset('app.js')});
  await expect(page.locator('#chat-bot-line')).toHaveText(chosen.name);
  await expect(page.locator('#chat-history .chat-answer').first()).toContainText('Send the revised Q4 forecast');
}

async function shoot(page: Page, name: string) {
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  await page.mouse.move(0, 0);
  await page.waitForTimeout(300);
  mkdirSync(out, {recursive: true});
  await page.screenshot({path: resolve(out, name + '.png')});
}

const themes = process.env.SHOTS_LABEL === 'before' ? ['graphite', 'daylight'] : ['graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast'];
for (const theme of themes) {
  test(`${theme}: the bot rail and the conversation header at 1280 px`, async ({page}) => {
    await render(page, theme);
    await shoot(page, `${theme}-wide`);
  });
}
for (const theme of ['graphite', 'daylight']) {
  test(`${theme}: the compact rail`, async ({page}) => {
    await render(page, theme, 'focus');
    await shoot(page, `${theme}-compact`);
  });
  test(`${theme}: the phone navigation at 390 px`, async ({page}) => {
    await page.setViewportSize({width: 390, height: 844});
    await render(page, theme);
    await page.locator('#open-navigation').click();
    await expect(page.locator('#mobile-navigation [data-bot]').first()).toBeVisible();
    await shoot(page, `${theme}-phone`);
  });
}
