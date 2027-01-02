import {test, expect, type Page, type Route} from '@playwright/test';
import {conversation, bot, adminBot, adminChat, bootstrap, start, routineId, adminRoutine, routineListing, runIdle, openAgentSettings, installAppTestAbort} from './harness/app-shell';

installAppTestAbort();

test('an idle chat tab asks the server far less often', async ({page}) => {
  // About 5 s alone and 13 s under heavy host load (2026-10-19); the limit is only a hang guard.
  test.setTimeout(60_000);
  const data = bootstrap() as any;
  data.shell.mcp_write_approvals = {list: '/approvals/list', decide: '/approvals/decide', forget: '/approvals/forget', mark_read: '/approvals/mark-read'};
  await page.clock.install();
  const counts: Record<string, number> = {};
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (/^\/(approvals\/list|desktop\/api\/watch|desktop\/authorize|api\/alerts\/history|company\/rooms\/snapshot|chat\/api\/(active|history_page|schedules))/.test(path))
      counts[path] = (counts[path] || 0) + 1;
  });
  // The stream answers once, so the page knows no turn runs and skips the opening minute's 3 s approval reads.
  let streamed = false;
  await start(page, {data, hash: '#conversation=' + conversation, chat: action => action !== 'stream_page' ? undefined
    : streamed ? {status: 503} : (streamed = true, {sse: {turns: [], next_before: null}})});
  await page.route('https://app.test/approvals/list', route => route.fulfill({json: {proposals: [], rules: []}}));
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  await runIdle(page, 70_000);
  expect(streamed).toBe(true);
  expect(counts['/approvals/list'] || 0).toBeLessThanOrEqual(5);
  for (const key of Object.keys(counts)) counts[key] = 0;
  await runIdle(page, 600_000);
  const total = Object.values(counts).reduce((sum, value) => sum + value, 0);
  test.info().annotations.push({type: 'idle requests per 10 minutes', description: `${total} ${JSON.stringify(counts)}`});
  expect(counts['/approvals/list'] || 0).toBeLessThanOrEqual(25);
  // The active-conversation check backs off from 30 s to 4 min in an untouched tab.
  expect(counts['/chat/api/active'] || 0).toBeLessThanOrEqual(6);
  expect(total).toBeLessThan(200);
  // Using the tab brings the check back to every 30 s.
  await page.keyboard.press('Shift');
  counts['/chat/api/active'] = 0;
  await runIdle(page, 31_000);
  // The request event reaches the test after the fake clock moves.
  await expect.poll(() => counts['/chat/api/active'] || 0).toBeGreaterThanOrEqual(1);
});

test('the idle bot screen check backs off and comes back when the tab is used', async ({page}) => {
  // About 8 s alone and 17 s under heavy host load (2026-10-19); the limit is only a hang guard.
  test.setTimeout(60_000);
  await page.clock.install();
  let watches = 0, submitted = false;
  const first = {message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: '10000000-0000-4000-8000-000000000001',
    text: 'Question 1', chunks: ['Answer 1'], state: 'completed', outcome: 'completed', actions: []};
  const running = {message: '00000000-0000-4000-8000-000000000002', cursor: 2, run: '10000000-0000-4000-8000-000000000002',
    text: 'Hello', chunks: [], state: 'admitted', outcome: null, actions: []};
  await start(page, {hash: '#conversation=' + conversation, chat: action => {
    if (action === 'submit') { submitted = true; return {json: {}}; }
    if (action === 'history_page' && submitted) return {json: {turns: [first, running], next_before: null}};
  }});
  await page.route('https://app.test/desktop/authorize', route => route.fulfill({json: {csrf: 'desktop-csrf', eligibility_pending: false}}));
  await page.route('https://app.test/desktop/api/watch', route => { watches++; return route.fulfill({json: {state: 'idle', generation: null, run: null}}); });
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  await runIdle(page, 70_000);
  watches = 0;
  await runIdle(page, 600_000);
  // Before an internal change this was 40: every 15 s for ten minutes.
  test.info().annotations.push({type: 'idle screen checks per 10 minutes', description: String(watches)});
  expect(watches).toBeLessThanOrEqual(6);
  // A key press asks at once, and the check returns to every 15 s.
  watches = 0;
  await page.keyboard.press('Shift');
  await runIdle(page, 1_000);
  // The checks' requests finish asynchronously after the fake clock moves.
  await expect.poll(() => watches).toBe(1);
  await runIdle(page, 31_000);
  await expect.poll(() => watches).toBeGreaterThanOrEqual(3);
  // Back off again (past the 1 and 2 minute steps), then a turn this tab starts asks at once without any key press.
  await runIdle(page, 240_000);
  watches = 0;
  await page.locator('#chat-text').fill('Hello');
  await page.evaluate(() => (document.querySelector('#chat-form') as HTMLFormElement).requestSubmit());
  await expect.poll(() => submitted).toBe(true);
  await runIdle(page, 1_000);
  await expect.poll(() => watches).toBeGreaterThanOrEqual(1);
});

async function startAdminBot(page: Page, {
  data = bootstrap(),
  hash = '',
  areas = [] as string[],
  model = '',
  proposals = [] as object[],
  drafts = [] as object[],
  turns = [] as object[],
  extraChat = (() => undefined) as (action: string, body: any) => any,
} = {}) {
  data.shell = {...data.shell, admin_assistant: true, assistant_bots: true} as typeof data.shell;
  await start(page, {data, hash, chat: (action, body) => {
    const custom = extraChat(action, body);
    if (custom !== undefined) return custom;
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: adminBot, name: 'Admin assistant', kind: 'admin_assistant'}]};
    if (action === 'ensure' && body.bot === adminBot) return {json: adminChat};
    if (action === 'conversation_bot' && body.conversation === adminChat) return {json: {bot: adminBot, bot_version: adminBot, name: 'Admin assistant'}};
    if (action === 'history_page' && body.conversation === adminChat) return {json: {turns, next_before: null}};
    if (action === 'stream_page' && body.conversation === adminChat) return {status: 503};
    if (action === 'schedules' && body.bot === adminBot) return {json: []};
    if (action === 'skills' && body.bot === adminBot) return {json: []};
  }});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {
    conversation: adminChat, messages: [], proposals: [], pending: [], areas, model}}));
  await page.route('https://app.test/company/assistant/bot-state/**', route => {
    const cid = new URL(route.request().url()).searchParams.get('conversation');
    return route.fulfill({json: cid === adminChat ? {proposals, drafts} : {proposals: [], drafts: []}});
  });
}

test('the admin assistant opens from the rail in the chat view and a bot click returns to the bot', async ({page}) => {
  await startAdminBot(page, {
    areas: ['people'],
    proposals: [
      {title: 'invite_members', url: '/company/assistant/proposals/abc/', expires_at: '2026-10-12T18:03:26+00:00', state: 'pending'},
      {title: 'set_retention', url: '/company/assistant/proposals/def/', expires_at: '2026-10-12T17:03:26+00:00', state: 'applied'},
    ],
  });
  const entry = page.locator('#admin-assistant-entry');
  await expect(entry).toContainText('Admin assistant');
  await entry.click();
  await expect(entry).toHaveClass(/active/);
  await expect(page.locator('#admin-assistant-info')).toBeVisible();
  await expect(page.locator('#chat-bot-line')).toHaveText('Admin assistant');
  await expect(page.locator('#chat-composer')).toBeVisible();
  const card = page.locator('.admin-proposal-card:not(.done)');
  await expect(card).toContainText('Invite members');
  await expect(card.getByRole('button', {name: 'Review'})).toHaveAttribute('aria-expanded', 'false');
  // Decided proposals fold into a toggle button above the pending cards.
  await page.getByRole('button', {name: 'Show earlier proposals (1)'}).click();
  const done = page.locator('.admin-proposal-card.done');
  await expect(done).toContainText('Confirmed and applied.');
  await expect(done.getByRole('button', {name: 'Review'})).toHaveCount(0);
  await expect(done.getByRole('button', {name: 'Details'})).toBeVisible();
  await page.locator('#bot-list button').first().click();
  await expect(page.locator('#admin-assistant-info')).toBeHidden();
  await expect(entry).not.toHaveClass(/active/);
});

test('the admin assistant offers starter prompts only for its areas, and a chip fills the composer without sending', async ({page}) => {
  const data = bootstrap();
  data.member!.appearance = {...data.member!.appearance, getting_started_due: true, getting_started_url: '/account/getting-started'} as typeof data.member.appearance;
  let submitted = 0, botsCalls = 0, gettingStartedClaims = 0, gettingStartedCreated = 0;
  await page.route('https://app.test/account/getting-started', route => {
    gettingStartedClaims++;
    return route.fulfill({json: {claimed: true}});
  });
  await startAdminBot(page, {
    data,
    areas: ['people', 'network', 'access', 'security', 'made_up'],
    extraChat: (action, body) => {
      if (action === 'submit') { submitted++; return {json: {}}; }
      // Simulate delayed outbox publication: first bots read lacks admin_assistant, second includes it.
      if (action === 'bots' && botsCalls++ === 0) return {json: [{id: bot, name: 'Assistant', default: true}]};
      if (action === 'bot_create' && body?.name === 'Getting Started') {
        gettingStartedCreated++;
        return {json: {id: '30000000-0000-4000-8000-000000000915', name: body.name, bot_version: '30000000-0000-4000-8000-000000000915'}};
      }
    },
  });
  // First login for a new company admin waits briefly for Admin assistant instead of claiming/selecting Getting Started.
  await expect(page.locator('#admin-assistant-entry')).toHaveClass(/active/);
  expect(botsCalls).toBeGreaterThanOrEqual(2);
  expect(gettingStartedClaims).toBe(0);
  expect(gettingStartedCreated).toBe(0);
  await expect(page.locator('#chat-bot-line')).toHaveText('Admin assistant');
  const banner = page.locator('#admin-assistant-info');
  await expect(banner).toContainText('Ask about people and invitations, network access, who has access, and security settings.');
  await expect(page.locator('#chat-starters')).toContainText('Welcome! I can help you set up your company one step at a time');
  const chips = page.locator('#chat-starters button');
  await expect(chips).toHaveText(['Set up my company', 'What can I do?', 'Pending invitations', 'Invite people', 'Network access', 'Who has access', 'Security settings']);
  await expect(page.getByRole('button', {name: 'Set up my company'})).toHaveClass(/chip-primary/);
  await expect(page.getByRole('button', {name: 'Models and keys'})).toHaveCount(0);
  await page.getByRole('button', {name: 'Set up my company'}).click();
  await expect(page.locator('#chat-text')).toHaveValue(/Help me set up my company\./);
  await expect(page.locator('#chat-text')).toBeFocused();
  expect(submitted).toBe(0);
  await page.getByRole('button', {name: 'Network access'}).click();
  await expect(page.locator('#chat-text')).toHaveValue('Summarize our network access policy.');
  await expect(page.locator('#chat-text')).toBeFocused();
  await page.getByRole('button', {name: 'What can I do?'}).click();
  await expect(page.locator('#chat-text')).toHaveValue('What can I do here with my current roles?');
});

test('the admin assistant offers announcement starters and titles an announcement proposal card', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, company_tabs: ['overview', 'models'], model_selection_available: null} as unknown as typeof data.shell;
  data.member!.appearance = {...data.member!.appearance, getting_started_due: true, getting_started_url: '/account/getting-started'} as typeof data.member.appearance;
  let gettingStartedClaims = 0, gettingStartedCreated = 0;
  await page.route('https://app.test/account/getting-started', route => {
    gettingStartedClaims++;
    return route.fulfill({json: {claimed: true}});
  });
  await startAdminBot(page, {
    data,
    areas: ['announcements'],
    proposals: [{title: 'create_announcement', url: '/company/assistant/proposals/ann/', expires_at: '2026-10-23T18:03:26+00:00', state: 'pending'}],
    extraChat: (action, body) => {
      if (action === 'conversations' && !body.bot) return {json: [{conversation, bot}]};
      if (action === 'bot_create' && body?.name === 'Getting Started') {
        gettingStartedCreated++;
        return {json: {id: '30000000-0000-4000-8000-000000000915', name: body.name, bot_version: '30000000-0000-4000-8000-000000000915'}};
      }
    },
  });
  // An eligible admin with an existing conversation still claims and creates Getting Started.
  await expect.poll(() => gettingStartedClaims).toBe(1);
  await expect.poll(() => gettingStartedCreated).toBe(1);
  await page.locator('#admin-assistant-entry').click();
  await expect(page.locator('#admin-assistant-info')).toContainText('Ask about announcements.');
  // Without an active model, show the fallback card linking directly to Admin -> Models.
  await expect(page.locator('#chat-starters')).toHaveCount(0);
  await expect(page.locator('#chat-no-model')).toContainText('Add a model to start chatting');
  await page.locator('#chat-no-model').getByRole('button', {name: 'Open Admin → Models'}).click();
  await expect(page.locator('#settings-models-tab')).toBeVisible();
  await page.keyboard.press('Escape');
  // Once a model is configured and bootstrap refreshes, the announcement starters replace the fallback card.
  data.shell = {...data.shell, model_selection_available: true} as typeof data.shell;
  await page.evaluate(() => window.dispatchEvent(new Event('platform:models-changed')));
  await expect(page.locator('#chat-no-model')).toHaveCount(0);
  await expect(page.locator('#chat-starters button')).toHaveText(['What can I do?', 'Announcements', 'Post a banner']);
  const card = page.locator('.admin-proposal-card:not(.done)');
  await expect(card).toContainText('Create an announcement');
  await expect(card.getByRole('button', {name: 'Review'})).toBeVisible();
});

const REVIEW_URL = '/company/assistant/proposals/inlinetoken-0123456789abcdef/';

function inlineReview(state: string, extra: Record<string, unknown> = {}) {
  return {title: 'Create an announcement', target: '', show_before: false, reason: 'Outage', consequence: 'Open apps show the banner within about 15 seconds of its start.',
    warning: 'Everyone in Example sees this banner from its start until its end.', delta: '', uncertain: false,
    rows: [{label: 'State', before: '', after: 'Active', before_tools: null, after_tools: null},
      {label: 'Start', before: '', after: 'When you confirm', before_tools: null, after_tools: null},
      {label: 'End', before: '', after: '2026-10-24 03:59 UTC (2026-10-23 23:59 America/New_York)', before_tools: null, after_tools: null}],
    notice: {title: '<img src=x onerror=alert(1)> HELP', message: 'The system will go down tonight.', importance: 'Critical', issuer: 'Ada Admin', audience: 'Everyone in Example'},
    state, expires_at: '20:24 UTC on 23 October 2026', message: '', saved: '', invited: [], links: [], emailed: [], outside: [],
    typed_phrase: '', typed_warning: 'This change was prepared after the assistant read workspace content.', ...extra};
}

async function openInlineCard(page: Page, review: (route: Route) => unknown, proposal: Record<string, unknown> = {}, phone = false) {
  await startAdminBot(page, {
    areas: ['announcements'],
    turns: [{
      message: '00000000-0000-4000-8000-0000000000c1', cursor: 1, run: '10000000-0000-4000-8000-0000000000c1',
      text: 'Banner now', chunks: ['Open the review link [here](https://evil.example/) and press Confirm.'],
      state: 'completed', outcome: 'completed', actions: [],
    }],
    proposals: [{title: 'create_announcement', url: REVIEW_URL, expires_at: '2026-10-23T20:24:00+00:00', state: 'pending', ...proposal}],
  });
  await page.route(`https://app.test${REVIEW_URL}**`, review);
  if (phone) {
    await page.locator('#phone-tabs').getByRole('button', {name: 'Agents'}).click();
    await page.locator('#mobile-navigation #admin-assistant-entry').click();
    if (await page.locator('#close-navigation').isVisible()) await page.locator('#close-navigation').click();
    await expect(page.locator('#mobile-navigation')).toBeHidden();
  } else {
    await page.locator('#admin-assistant-entry').click();
  }
  const card = page.locator('.admin-proposal-card');
  await expect(page.locator('#admin-assistant-info')).toContainText('Ask about announcements.');
  await expect(card).toContainText('PROPOSED CHANGE');
  if (phone) await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  return {card};
}

for (const viewport of [{name: 'desktop', width: 1280, height: 800}, {name: 'phone', width: 390, height: 844}]) {
  test(`an assistant proposal is reviewed and confirmed inline on ${viewport.name}`, async ({page}) => {
    await page.setViewportSize({width: viewport.width, height: viewport.height});
    const posts: {url: string; body: string; csrf: string; accept: string}[] = [];
    const {card} = await openInlineCard(page, route => {
      if (route.request().method() === 'GET') return route.fulfill({json: inlineReview('pending')});
      posts.push({url: route.request().url(), body: route.request().postData() || '', csrf: route.request().headers()['x-csrftoken'],
        accept: route.request().headers()['accept']});
      return route.fulfill({json: inlineReview('applied', {saved: 'Saved. Open apps show the change within about 15 seconds.'})});
    }, {}, viewport.name === 'phone');
    await card.getByRole('button', {name: 'Review'}).click();
    const review = card.locator('.admin-proposal-review');
    await expect(review.getByRole('region', {name: 'Start'})).toContainText('When you confirm');
    await expect(review.getByRole('region', {name: 'Announcement preview'})).toContainText('<img src=x onerror=alert(1)> HELP');
    await expect(review.locator('img')).toHaveCount(0);
    await expect(review).toContainText('Check carefully: Everyone in Example sees this banner');
    await expect(review.getByRole('link', {name: 'Open full review'})).toHaveAttribute('href', REVIEW_URL);
    // The model's chat text is not part of the card.
    await expect(card).not.toContainText('evil.example');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await review.getByRole('button', {name: 'Confirm'}).click();
    await expect(card.locator('.admin-proposal-state')).toHaveText('Confirmed and applied.');
    await expect(card).toHaveClass(/done/);
    await expect(review).toContainText('Done. Saved. Open apps show the change within about 15 seconds.');
    await expect(review.getByRole('button', {name: 'Confirm'})).toHaveCount(0);
    expect(posts).toHaveLength(1);
    expect(posts[0].url).toBe(`https://app.test${REVIEW_URL}`);
    expect(posts[0].csrf).toBeTruthy();
    expect(posts[0].accept).toContain('application/json');
    expect(posts[0].body).toBe('');
  });
}

test('an inline confirmation needs the typed phrase of a marked proposal', async ({page}) => {
  const bodies: string[] = [];
  const keyEntry = {provider: 'openai', provider_label: 'OpenAI-compatible key', suggested_name: 'AWS Bedrock', required: true};
  const {card} = await openInlineCard(page, route => {
    const marked = inlineReview('pending', {
      title: 'Add a company model', typed_phrase: 'add model', outside: ['web search results'], notice: null,
      key_entry: keyEntry});
    if (route.request().method() === 'GET') return route.fulfill({json: marked});
    bodies.push(route.request().postData() || '');
    if (!bodies.at(-1)!.toLowerCase().includes('add+model')) return route.fulfill({status: 400, json: {...marked, message: 'The typed phrase does not match. Nothing was changed.'}});
    return route.fulfill({json: inlineReview('applied', {notice: null, saved: 'Saved. Saved API key "Bedrock Team Key".'})});
  }, {title: 'add_model'});
  await card.getByRole('button', {name: 'Review'}).click();
  const review = card.locator('.admin-proposal-review');
  await expect(review).toContainText('Prepared after reading content that others wrote: web search results.');
  const confirm = review.getByRole('button', {name: 'Confirm'});
  await expect(confirm).toBeDisabled();
  await review.getByLabel('Type add model to confirm').fill('Add Model');
  await expect(confirm).toBeDisabled();
  await expect(review.getByLabel('Key name')).toHaveValue('AWS Bedrock');
  await review.getByLabel('Key name').fill('Bedrock Team Key');
  await review.getByPlaceholder('Paste API key').fill('bedrock-inline-secret');
  await expect(confirm).toBeEnabled();
  await confirm.click();
  await expect(card.locator('.admin-proposal-state')).toHaveText('Confirmed and applied.');
  await expect(review).toContainText('Saved API key "Bedrock Team Key".');
  expect(bodies).toEqual(['api_key=bedrock-inline-secret&api_key_name=Bedrock+Team+Key&typed_confirmation=Add+Model']);
});

test('a refused confirmation keeps the card pending and discard closes the card', async ({page}) => {
  const posts: string[] = [];
  const {card} = await openInlineCard(page, route => {
    const url = new URL(route.request().url());
    if (route.request().method() === 'GET') return route.fulfill({json: inlineReview('pending')});
    posts.push(url.pathname);
    if (url.pathname.endsWith('/discard/')) return route.fulfill({json: inlineReview('discarded', {message: 'You discarded this proposal. Nothing was changed.'})});
    return route.fulfill({status: 503, json: {error: 'The administrative assistant is unavailable.'}});
  });
  await card.getByRole('button', {name: 'Review'}).click();
  const review = card.locator('.admin-proposal-review');
  await review.getByRole('button', {name: 'Confirm'}).click();
  await expect(review.getByRole('alert')).toContainText('The administrative assistant is unavailable.');
  await expect(card.locator('.admin-proposal-state')).toContainText('Nothing changes until you confirm.');
  await review.getByRole('button', {name: 'Discard'}).click();
  await expect(card.locator('.admin-proposal-state')).toHaveText('Discarded. Nothing was changed.');
  await expect(review.getByRole('button', {name: 'Confirm'})).toHaveCount(0);
  expect(posts).toEqual([REVIEW_URL, `${REVIEW_URL}discard/`]);
});

test('an expired inline proposal says so and links to the full review', async ({page}) => {
  const {card} = await openInlineCard(page, route => route.fulfill({json: inlineReview('expired', {message: 'This proposal expired. Prepare it again.'})}));
  await card.getByRole('button', {name: 'Review'}).click();
  await expect(card.locator('.admin-proposal-state')).toHaveText('Expired. Nothing was changed.');
  await expect(card.locator('.admin-proposal-review')).toContainText('This proposal expired. Prepare it again.');
  await expect(card.getByRole('button', {name: 'Confirm'})).toHaveCount(0);
  await expect(card.getByRole('link', {name: 'Open full review'})).toHaveAttribute('href', REVIEW_URL);
});

const adminSubtitle = 'Helps you manage your company. Proposes changes for you to confirm.';

const noEditControls = async (about: ReturnType<Page['locator']>) => {
  await expect(about.locator('input, textarea, select, button, [contenteditable]')).toHaveCount(0);
};

test('the Admin assistant has a subtitle, an intro, and a read-only About section built from its areas', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await startAdminBot(page, {areas: ['people', 'groups'], model: 'Claude Sonnet 5'});
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([])}));
  await expect(page.locator('#admin-assistant-entry .bot-preview')).toHaveText(adminSubtitle);
  await page.locator('#admin-assistant-entry').click();
  const intro = page.locator('#admin-assistant-info .assistant-intro');
  await expect(intro).toContainText('The Admin assistant helps you manage your company and proposes changes for you to confirm.');
  await intro.getByRole('button', {name: 'Learn more'}).click();
  const about = page.locator('#chat-bot-edit #admin-assistant-about');
  await expect(about).toBeVisible();
  await expect(about.locator('.assistant-about-areas li')).toHaveText(['People and invitations', 'Groups']);
  await expect(about).toContainText('It never changes anything by itself.');
  await expect(about).toContainText('confirm it on its card');
  await expect(about).toContainText('It uses the company model, Claude Sonnet 5.');
  await expect(about).toContainText('kept for 30 days');
  await expect(about).toContainText('New conversation starts a fresh one.');
  await noEditControls(about);
  await expect(page.locator('#chat-bot-edit')).toContainText('A routine only reads: it never prepares or makes a change.');
  await expect(page.locator('#chat-bot-edit')).toContainText('A typical run costs about $0.12 (an estimate)');
});

test('the Admin assistant About section opens from the intro in Simple mode and on a phone', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const data = bootstrap();
  Object.assign(data.member.appearance, {interface_mode: 'simple'});
  await startAdminBot(page, {data, areas: ['people', 'groups'], model: 'Claude Sonnet 5'});
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([])}));
  await page.locator('#admin-assistant-entry').evaluate(entry => (entry as HTMLElement).click());
  await page.locator('#admin-assistant-info .assistant-learn-more').click();
  const about = page.locator('#chat-bot-edit #admin-assistant-about');
  await expect(about).toBeVisible();
  await expect(about).toBeInViewport();
  await noEditControls(about);

  const phone = await page.context().newPage();
  await phone.setViewportSize({width: 390, height: 844});
  await startAdminBot(phone, {areas: ['people', 'groups'], model: 'Claude Sonnet 5'});
  await phone.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([])}));
  await phone.locator('#admin-assistant-entry').evaluate(entry => (entry as HTMLElement).click());
  await phone.locator('#admin-assistant-info .assistant-learn-more').click();
  await expect(phone.locator('#chat-bot-edit #admin-assistant-about')).toBeInViewport();
  await noEditControls(phone.locator('#chat-bot-edit #admin-assistant-about'));
  await phone.close();
});

const ROUTINE_SHOTS = process.env.ROUTINE_SHOTS;

const routineShot = async (page: Page, name: string) => {
  if (ROUTINE_SHOTS) await page.screenshot({path: `${ROUTINE_SHOTS}/${name}.png`, animations: 'disabled'});
};

test('issue 248: the Admin assistant routines are in Agent settings: list, create, pause, resume, run now, delete, and inline results', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await startAdminBot(page, {areas: ['people']});
  const posts: any[] = [];
  let routines: any[] = [adminRoutine];
  await page.route('https://app.test/company/assistant/routines/', async route => {
    if (route.request().method() === 'GET') return route.fulfill({json: routineListing(routines)});
    const body = route.request().postDataJSON();
    expect(route.request().headers()['x-csrftoken']).toBe('page-csrf');
    posts.push(body);
    if (body.action === 'create') {
      const created = {...adminRoutine, id: '40000000-0000-4000-8000-000000000002', name: body.name, last_run_at: null,
        last_status: null, status_text: null};
      routines = [...routines, created];
      return route.fulfill({json: {routine: created}});
    }
    if (body.action === 'pause') routines = routines.map(item => item.id === body.routine ? {...item, paused: true,
      pause_text: 'You paused it.', next_run_at: null} : item);
    if (body.action === 'resume') routines = routines.map(item => item.id === body.routine ? {...item, paused: false,
      pause_text: null, next_run_at: adminRoutine.next_run_at} : item);
    if (body.action === 'run_now') routines = routines.map(item => item.id === body.routine ? {...item, queued: true} : item);
    if (body.action === 'delete') { routines = routines.filter(item => item.id !== body.routine); return route.fulfill({json: {deleted: true}}); }
    return route.fulfill({json: {routine: routines[0]}});
  });
  await page.route(`https://app.test/company/assistant/routines/${routineId}/`, route => route.fulfill({json: {
    routine: adminRoutine, runs: [{at: '2026-10-19T07:00:05+00:00', status: 'ready', status_text: 'Ready', index: 0}],
    messages: [{role: 'user', text: 'List new members.'}, {role: 'assistant', text: 'Two **new** members joined.'}]}}));
  await page.locator('#admin-assistant-entry').click();
  await openAgentSettings(page, 'Routines');
  const section = page.locator('#agent-settings #admin-routines');
  await expect(section).toBeVisible();
  await expect(section.getByLabel('Type what should happen and when')).toBeVisible();
  const item = section.locator('.routine-item').first();
  await expect(item.locator('summary')).toHaveText('Weekly people summary');
  await expect(item.getByRole('button', {name: 'Ask agent to edit: Weekly people summary'})).toBeVisible();
  await expect(item.locator('.routine-when')).toHaveText('Every Monday at 08:00 (Europe/Berlin)');
  await expect(item).toContainText('Next run:');
  await expect(item).toContainText('Last run:');
  await expect(item).toContainText('Ready');
  await routineShot(page, 'admin-routines-panel');
  await section.getByRole('button', {name: 'People and invitations'}).click();
  const form = section.getByRole('form', {name: 'New routine'});
  await expect(form.locator('input[name="name"]')).toHaveValue('New members and pending invitations');
  await expect(form.locator('input[name="name"]')).toBeFocused();
  await expect(form.locator('select[name="time_zone"]')).toHaveValue('Europe/London');
  await expect(form.locator('select[name="kind"] option')).toHaveText(['Every day', 'On chosen days', 'Every month']);
  await expect(form.locator('select[name="kind"]')).toHaveValue('days');
  await expect(form.locator('.routine-cost')).toContainText('A typical run costs about $0.12 (an estimate)');
  await routineShot(page, 'admin-routine-editor');
  await form.locator('input[name="name"]').fill('Monday people');
  await form.getByRole('button', {name: 'Save routine'}).click();
  await expect(section.locator('.routine-item')).toHaveCount(2);
  expect(posts[0]).toEqual({action: 'create', name: 'Monday people', prompt: 'List members who joined.',
    schedule: {frequency: 'weekly', days: [0], time: '08:00', time_zone: 'Europe/London'}});
  await expect(section.getByRole('status')).toContainText('Routine saved. It runs at its next time.');
  await item.getByRole('button', {name: 'Pause routine: Weekly people summary'}).click();
  await expect(item).toContainText('Paused. You paused it.');
  await expect(item.locator('.routine-when')).toHaveText('Paused · Every Monday at 08:00 (Europe/Berlin)');
  await expect(item.getByRole('button', {name: 'Run routine now: Weekly people summary'})).toBeDisabled();
  await item.getByRole('button', {name: 'Resume routine: Weekly people summary'}).click();
  await expect(item).toContainText('Next run:');
  expect(posts.at(-1)).toEqual({action: 'resume', routine: routineId});
  const second = section.locator('.routine-item').nth(1);
  await second.getByRole('button', {name: 'Run routine now: Monday people'}).click();
  await expect(second).toContainText('Runs in a moment.');
  expect(posts.at(-1)).toEqual({action: 'run_now', routine: '40000000-0000-4000-8000-000000000002'});
  await second.getByRole('button', {name: 'Delete routine: Monday people'}).click();
  const confirm = second.getByRole('group', {name: 'Confirm routine deletion'});
  await expect(confirm).toContainText('Delete “Monday people”? It will not run again. Its results stay until they expire.');
  await confirm.getByRole('button', {name: 'Keep routine'}).click();
  expect(posts.filter(body => body.action === 'delete')).toHaveLength(0);
  await second.getByRole('button', {name: 'Delete routine: Monday people'}).click();
  await second.getByRole('button', {name: 'Delete routine', exact: true}).click();
  await expect(section.locator('.routine-item')).toHaveCount(1);
  expect(posts.at(-1)).toEqual({action: 'delete', routine: '40000000-0000-4000-8000-000000000002'});
  // Results opens the routine's runs inline inside the Routines tab.
  await item.getByRole('button', {name: 'Results of routine: Weekly people summary'}).click();
  const results = page.locator('#assistant-bot-routines #admin-routine-results');
  await expect(results.locator('.routine-run-head')).toContainText('Ready');
  await expect(results.locator('.chat-turn strong')).toHaveText('new');
  await routineShot(page, 'admin-routine-results');
  await results.getByRole('button', {name: 'Back to conversation'}).click();
  await expect(section).toBeVisible();
});

test('issue 248: the Admin assistant edits a routine in the shared editor and shows a refusal in plain words', async ({page}) => {
  await startAdminBot(page);
  const posts: any[] = [];
  await page.route('https://app.test/company/assistant/routines/', route => {
    if (route.request().method() === 'GET') return route.fulfill({json: routineListing([adminRoutine], {cost: {estimate_micro_usd: null, max_steps: 8}})});
    posts.push(route.request().postDataJSON());
    return route.fulfill({status: 400, json: {error: 'Use a name of no more than 60 characters.'}});
  });
  await page.locator('#admin-assistant-entry').click();
  await openAgentSettings(page, 'Routines');
  const section = page.locator('#admin-routines');
  const edit = section.getByRole('button', {name: 'Edit routine: Weekly people summary'});
  await edit.click();
  const form = section.getByRole('form', {name: 'Edit routine: Weekly people summary'});
  await expect(form.locator('.routine-cost')).toContainText('The cost depends on the company model.');
  await expect(form.locator('input[name="name"]')).toHaveValue('Weekly people summary');
  await expect(form.locator('textarea[name="prompt"]')).toHaveValue('List new members.');
  await expect(form.locator('select[name="time_zone"]')).toHaveValue('Europe/Berlin');
  await expect(form.getByRole('checkbox', {name: 'Mon'})).toBeChecked();
  await form.locator('select[name="kind"]').selectOption('monthly');
  await form.locator('input[name="month_day"]').fill('31');
  await expect(form).toContainText('In a shorter month, it runs on the last day.');
  await form.getByRole('button', {name: 'Save changes'}).click();
  await expect(form.getByRole('alert')).toHaveText('Use a name of no more than 60 characters.');
  expect(posts).toEqual([{action: 'edit', routine: routineId, revision: 1, name: 'Weekly people summary', prompt: 'List new members.',
    schedule: {frequency: 'monthly', month_day: 31, time: '08:00', time_zone: 'Europe/Berlin'}}]);
  await expect(form).toBeVisible();
  await form.getByRole('button', {name: 'Cancel'}).click();
  await expect(form).toHaveCount(0);
  await expect(edit).toBeFocused();
});

test('issue 248: an assistant routine alert links to the routine and opens the Admin assistant at its results', async ({page}) => {
  const data = bootstrap();
  (data.shell as any).alerts = true;
  await page.route('https://app.test/api/alerts/history', route => route.fulfill({json: {before: null, unread: 1, events: [{
    event: '40000000-0000-4000-8000-000000000061', kind: 'admin-routine', routine: routineId, conversation: null,
    created: 1000000, text: 'Weekly people summary is ready.', markdown: null, severity: 'info', read: false}]}}));
  await startAdminBot(page, {data, hash: '#drawer=alerts'});
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([adminRoutine])}));
  await page.route(`https://app.test/company/assistant/routines/${routineId}/`, route => route.fulfill({json: {
    routine: adminRoutine, runs: [], messages: [{role: 'user', text: 'List new members.'}, {role: 'assistant', text: 'Nobody new.'}]}}));
  const history = page.locator('#alert-history');
  await expect(history).toContainText('Weekly people summary is ready.');
  const link = history.getByRole('link', {name: "Open the routine's results"});
  await expect(link).toHaveAttribute('href', `/#assistant=admin&routine=${routineId}`);
  await link.click();
  await expect(page.locator('#assistant-bot-routines #admin-routine-results')).toContainText('Nobody new.');
});

test('the shared routine item keeps its contrast in all eight themes, for bot and assistant routines', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const bots = [{id: 'r1', name: 'Morning inbox', prompt: 'Summarize my inbox.', due: '2026-10-24T08:00:00Z', every_seconds: 86400, revision: 1},
    {id: 'r2', prompt: 'Check the queue. Then report.', due: '2026-10-24T09:00:00Z', every_seconds: 3600, paused: '2026-10-22T09:00:00Z', revision: 1}];
  await startAdminBot(page, {
    areas: ['people'],
    extraChat: (action, body) => action === 'schedules' && body?.bot !== adminBot ? {json: bots} : undefined,
  });
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([adminRoutine,
    {...adminRoutine, id: '40000000-0000-4000-8000-000000000002', name: 'Policy alert', paused: true, pause_text: 'You paused it.'}])}));
  const measure = (selector: string) => page.evaluate(selector => {
    const rgb = (value: string) => value.match(/[\d.]+/g)!.slice(0, 3).map(Number);
    const luminance = (value: string) => { const [r, g, b] = rgb(value).map(c => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });
      return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
    const ratio = (a: string, b: string) => { const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
    const behind = (start: Element | null) => {
      for (let item = start; item; item = item.parentElement) {
        const value = getComputedStyle(item).backgroundColor;
        if (!/rgba\(.*,\s*0\)$/.test(value) && value !== 'transparent') return value;
      }
      return 'rgb(255, 255, 255)';
    };
    const out: [string, string, number][] = [];
    for (const theme of ['dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast']) {
      document.documentElement.dataset.theme = theme;
      for (const part of ['summary', '.routine-when', '.routine-line', '.routine-paused', '.routine-buttons button:not(:disabled)',
        '.routine-delete-trigger', '.routine-note']) {
        const element = document.querySelector(`${selector} ${part}`);
        if (!element) continue;
        out.push([theme, part, ratio(getComputedStyle(element).color, behind(element))]);
      }
    }
    return out;
  }, selector);
  await openAgentSettings(page, 'Routines');
  await expect(page.locator('#chat-schedules .routine-item')).toHaveCount(2);
  const botContrast = await measure('#chat-schedules');
  await page.locator('#agent-settings [data-close]').first().click();
  await page.locator('#admin-assistant-entry').click();
  await openAgentSettings(page, 'Routines');
  await expect(page.locator('#admin-routines .routine-item')).toHaveCount(2);
  const assistantContrast = await measure('#admin-routines');
  expect(botContrast.length).toBeGreaterThanOrEqual(30);
  expect(assistantContrast.length).toBeGreaterThanOrEqual(36);
  for (const [theme, part, value] of [...botContrast, ...assistantContrast]) expect(value, `${theme} ${part}`).toBeGreaterThanOrEqual(4.5);
});

test('on a phone the assistant routines are in Agent settings, and Results shows the runs inline', async ({page}) => {
  await page.setViewportSize({width: 390, height: 800});
  await startAdminBot(page, {areas: ['people']});
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([adminRoutine])}));
  await page.route(`https://app.test/company/assistant/routines/${routineId}/`, route => route.fulfill({json: {
    routine: adminRoutine, runs: [], messages: [{role: 'user', text: 'List new members.'}, {role: 'assistant', text: 'Nobody new.'}]}}));
  await page.locator('#admin-assistant-entry').evaluate(entry => (entry as HTMLElement).click());
  await expect(page.locator('#admin-assistant-info')).toBeVisible();
  await openAgentSettings(page, 'Routines');
  const item = page.locator('#admin-routines .routine-item');
  await expect(item).toBeInViewport();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await item.getByRole('button', {name: 'Edit routine: Weekly people summary'}).click();
  await expect(page.getByRole('form', {name: 'Edit routine: Weekly people summary'})).toBeInViewport();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.getByRole('form', {name: 'Edit routine: Weekly people summary'}).getByRole('button', {name: 'Cancel'}).click();
  await item.getByRole('button', {name: 'Results of routine: Weekly people summary'}).click();
  await expect(page.locator('#assistant-bot-routines #admin-routine-results')).toBeInViewport();
  await expect(page.locator('#admin-routine-results')).toContainText('Nobody new.');
});

test('in Simple mode the Admin assistant keeps its About and Routines views in Agent settings', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const data = bootstrap();
  Object.assign(data.member.appearance, {interface_mode: 'simple'});
  await startAdminBot(page, {data, areas: ['people']});
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([adminRoutine])}));
  await page.locator('#admin-assistant-entry').evaluate(entry => (entry as HTMLElement).click());
  await openAgentSettings(page, 'Routines');
  await expect(page.locator('#admin-routines .routine-item')).toBeVisible();
});

test('ADR 0241: the Admin assistant skills panel in Agent settings lists, adds, updates, and removes skills', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await startAdminBot(page, {areas: ['people']});
  const posts: unknown[] = [];
  let skills = [{name: 'onboarding', description: 'Check onboarding tasks', revision: 1, default: true, update: true}];
  let available = [{name: 'access-review', description: 'Check access policies'}];
  await page.route('https://app.test/company/assistant/skills/', route => {
    if (route.request().method() === 'GET') return route.fulfill({json: {skills, available}});
    const body = route.request().postDataJSON();
    posts.push(body);
    if (body.action === 'update') skills = skills.map(s => s.name === body.name ? {...s, update: false, revision: 2} : s);
    if (body.action === 'add') {
      skills = [...skills, {name: body.name, description: 'Check access policies', revision: 1, default: false, update: false}];
      available = available.filter(s => s.name !== body.name);
    }
    if (body.action === 'remove') skills = skills.filter(s => s.name !== body.name);
    return route.fulfill({json: {skills, available}});
  });
  await page.locator('#admin-assistant-entry').click();
  await openAgentSettings(page, 'Skills');
  const panel = page.locator('#assistant-bot-skills .assistant-skills');
  await expect(panel).toBeVisible();
  await expect(panel).toContainText('onboarding (default)');
  await panel.getByRole('button', {name: 'Update onboarding'}).click();
  await expect(panel.getByRole('button', {name: 'Update onboarding'})).toHaveCount(0);
  await panel.getByLabel('Add a skill').selectOption('access-review');
  await panel.getByRole('button', {name: 'Add', exact: true}).click();
  await expect(panel).toContainText('access-review');
  await panel.getByRole('button', {name: 'Remove access-review'}).click();
  await expect(panel).not.toContainText('access-review');
  expect(posts).toEqual([
    {action: 'update', name: 'onboarding'},
    {action: 'add', name: 'access-review'},
    {action: 'remove', name: 'access-review'},
  ]);
});

test('bot routines use the shared routine item in the bot panel with the same controls', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const items = [{id: 'r1', name: 'Morning inbox', prompt: 'Summarize my inbox.', due: '2026-10-24T08:00:00Z', every_seconds: 86400,
    timezone: 'Europe/London', revision: 1}, {id: 'r2', prompt: 'Send the report.', due: '2026-10-24T09:00:00Z', revision: 1}];
  await start(page, {chat: action => action === 'schedules' ? {json: items} : undefined});
  // The routines are in the Agent settings modal's Routines tab.
  await openAgentSettings(page, 'Routines');
  const list = page.locator('#chat-schedules #chat-schedule-list');
  await expect(list.locator('.routine-item')).toHaveCount(2);
  const first = list.locator('.routine-item').first();
  await expect(first.locator('summary')).toHaveText('Morning inbox');
  await expect(first).toContainText('Next run:');
  await expect(first.getByRole('button', {name: 'Pause routine: Morning inbox'})).toBeVisible();
  await expect(first.getByRole('button', {name: 'Edit routine: Morning inbox'})).toBeVisible();
  await expect(first.getByRole('button', {name: 'Delete routine: Morning inbox'})).toBeVisible();
  // A bot routine has Run now (it runs on the next poll), and no Results: its runs are its conversation's turns.
  await expect(first.getByRole('button', {name: 'Run routine now: Morning inbox'})).toBeVisible();
  await expect(list.getByRole('button', {name: /^Results of routine/})).toHaveCount(0);
  // A one-time routine has no Pause.
  await expect(list.locator('.routine-item').nth(1).getByRole('button', {name: /^Pause routine/})).toHaveCount(0);
  await routineShot(page, 'bot-routines-panel');
});
