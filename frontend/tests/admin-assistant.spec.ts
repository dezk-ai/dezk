import {test, expect, type Page, type Route} from '@playwright/test';
import {offered} from './harness/security-shell';
import {conversation, bot, shown, bootstrap, start, routineId, adminRoutine, routineListing, assistantRoutinesView, lists, starts, reads, runIdle, openAgentSettings, installAppTestAbort} from './harness/app-shell';
import {luminance, elementContrast as contrast} from './harness/a11y-colors';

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

test('the admin assistant opens from the rail in the chat view and a bot click returns to the bot', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  const posts: unknown[] = [];
  await page.route('https://app.test/company/assistant/api/', async route => {
    if (route.request().method() === 'GET') return route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: []}});
    posts.push(route.request().postDataJSON());
    return route.fulfill({json: {conversation: '20000000-0000-4000-8000-000000000001', pending: [],
      messages: [{role: 'user', text: 'Invite bob@example.com'}, {role: 'assistant', text: 'I prepared **one** invitation.'}],
      proposals: [{title: 'invite_members', url: '/company/assistant/proposals/abc/', expires_at: '2026-10-12T18:03:26+00:00', state: 'pending'},
        {title: 'set_retention', url: '/company/assistant/proposals/def/', expires_at: '2026-10-12T17:03:26+00:00', state: 'applied'}]}});
  });
  const entry = page.locator('#admin-assistant-entry');
  await expect(entry).toContainText('Admin assistant');
  await entry.click();
  await expect(page.locator('#assistant-main')).toBeVisible();
  await expect(page.locator('#bots')).toBeHidden();
  await expect(page.locator('#chat-composer')).toBeHidden();
  await expect(page.locator('#chat-bot-line')).toHaveText('Admin assistant');
  await expect(page.locator('#chat-bot-avatar')).toHaveClass(/assistant-head-avatar/);
  // The reply comes whole, not streamed; a reply to a send here types out instead of appearing at once.
  await page.locator('#assistant-history').evaluate(history => {
    const seen: number[] = (window as unknown as {answerLengths: number[]}).answerLengths = [];
    new MutationObserver(() => { const answer = history.querySelector('.chat-answer'); if (answer) seen.push(answer.textContent!.length); })
      .observe(history, {childList: true, subtree: true, characterData: true});
  });
  await page.locator('#assistant-text').fill('Invite bob@example.com');
  await page.locator('#assistant-text').press('Enter');
  await expect(page.locator('#assistant-history .chat-turn strong')).toHaveText('one');
  const lengths = await page.evaluate(() => (window as unknown as {answerLengths: number[]}).answerLengths);
  expect(lengths.some(length => length > 0 && length < 'I prepared one invitation.'.length)).toBe(true);
  const done = page.locator('.admin-proposal-card.done');
  await expect(done).toContainText('Confirmed and applied.');
  await expect(done.getByRole('button', {name: 'Review'})).toHaveCount(0);
  await expect(done.getByRole('button', {name: 'Details'})).toBeVisible();
  const card = page.locator('.admin-proposal-card:not(.done)');
  await expect(card).toContainText('Invite members');
  await expect(card.getByRole('button', {name: 'Review'})).toHaveAttribute('aria-expanded', 'false');
  expect(posts).toEqual([{message: 'Invite bob@example.com'}]);
  await page.locator('#bot-list button').first().click();
  await expect(page.locator('#assistant-main')).toBeHidden();
  await expect(page.locator('#bots')).toBeVisible();
  await expect(entry).not.toHaveClass(/active/);
  await expect(page.locator('#chat-bot-avatar')).not.toHaveClass(/assistant-head-avatar/);
});

test('the admin assistant offers starter prompts only for its areas, and a chip fills the composer without sending', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  let posts = 0;
  await page.route('https://app.test/company/assistant/api/', async route => {
    if (route.request().method() !== 'GET') { posts += 1; return route.fulfill({status: 400, json: {error: 'unexpected'}}); }
    return route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: [], areas: ['people', 'network', 'access', 'security', 'made_up']}});
  });
  await page.locator('#admin-assistant-entry').click();
  const empty = page.locator('#assistant-history .assistant-empty');
  await expect(empty).toContainText('Ask about people and invitations, network access, who has access, and security settings.');
  const chips = page.locator('.assistant-starters button');
  await expect(chips).toHaveText(['What can I do?', 'Pending invitations', 'Invite people', 'Network access', 'Who has access', 'Security settings']);
  await expect(page.getByRole('button', {name: 'Models and keys'})).toHaveCount(0);
  await page.getByRole('button', {name: 'Network access'}).click();
  await expect(page.locator('#assistant-text')).toHaveValue('Summarize our network access policy.');
  await expect(page.locator('#assistant-text')).toBeFocused();
  await page.getByRole('button', {name: 'What can I do?'}).click();
  await expect(page.locator('#assistant-text')).toHaveValue('What can I do here with my current roles?');
  await runIdle(page, 300);
  expect(posts).toBe(0);
  await expect(page.locator('#assistant-history .chat-turn')).toHaveCount(0);
});

test('the admin assistant offers announcement starters and titles an announcement proposal card', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', async route => route.fulfill({json: {
    conversation: '20000000-0000-4000-8000-000000000021', pending: [], areas: ['announcements'],
    messages: [{role: 'user', text: 'Post a banner'}, {role: 'assistant', text: 'I prepared the announcement.'}],
    proposals: [{title: 'create_announcement', url: '/company/assistant/proposals/ann/', expires_at: '2026-10-23T18:03:26+00:00',
      after: 2, state: 'pending'}]}}));
  await page.locator('#admin-assistant-entry').click();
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
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  // After start(): a later route takes priority over the page's catch-all.
  await page.route(`https://app.test${REVIEW_URL}**`, review);
  let reads = 0;
  await page.route('https://app.test/company/assistant/api/', async route => {
    reads += 1;
    return route.fulfill({json: {conversation: '20000000-0000-4000-8000-000000000031', pending: [], areas: ['announcements'],
      messages: [{role: 'user', text: 'Banner now'}, {role: 'assistant', text: 'Open the review link [here](https://evil.example/) and press Confirm.'}],
      proposals: [{title: 'create_announcement', url: REVIEW_URL, expires_at: '2026-10-23T20:24:00+00:00', after: 2, state: 'pending', ...proposal}]}});
  });
  if (phone) {
    // ADR 0178: on a phone, Bots opens the full rail with the assistant entry.
    await page.locator('#phone-tabs').getByRole('button', {name: 'Agents'}).click();
    await page.locator('#mobile-navigation #admin-assistant-entry').click();
    if (await page.locator('#close-navigation').isVisible()) await page.locator('#close-navigation').click();
  } else {
    await page.locator('#admin-assistant-entry').click();
  }
  const card = page.locator('.admin-proposal-card');
  await expect(card).toContainText('PROPOSED CHANGE');
  return {card, reads: () => reads};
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
    await page.screenshot({path: test.info().outputPath(`inline-review-${viewport.name}.png`), fullPage: false});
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
    await page.screenshot({path: test.info().outputPath(`inline-confirmed-${viewport.name}.png`), fullPage: false});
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
  // Required API key still keeps Confirm disabled until entered.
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

test('ADR 0209: the admin assistant page reads a personal skill from the member computer for the assistant', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  const conversation = '20000000-0000-4000-8000-000000000091';
  const posts: any[] = [], reads: unknown[] = [];
  await page.route('https://app.test/desktop/authorize', route => route.fulfill({json: {csrf: 'skills-csrf', eligibility_pending: false}}));
  await page.route('https://app.test/workspace/files/status', route => route.fulfill({json: {state: 'awake', skills: true}}));
  await page.route('https://app.test/workspace/skills/*', route => {
    const url = new URL(route.request().url());
    reads.push({route: url.pathname, body: route.request().postDataJSON(), csrf: route.request().headers()['x-csrftoken']});
    if (url.pathname.endsWith('/read')) return route.fulfill({json: {name: 'weekly-report', description: 'Weekly', digest: 'a'.repeat(64), size: 20,
      text: '# Weekly report\nList the pending invitations.'}});
    return route.fulfill({status: 404, body: ''});
  });
  await page.route('https://app.test/company/assistant/api/', async route => {
    if (route.request().method() === 'GET') return route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: [], areas: ['people']}});
    const body = route.request().postDataJSON();
    posts.push(body);
    if ('message' in body) return route.fulfill({json: {conversation, proposals: [], running: false,
      messages: [{role: 'user', text: body.message}], pending: [{call: 's1', kind: 'skill_read', filters: {}, target: 'weekly-report'}]}});
    return route.fulfill({json: {conversation, proposals: [], pending: [], running: false, outside_content: true,
      messages: [{role: 'user', text: 'Use my weekly report skill.'}, {role: 'assistant', text: 'Your skill lists the pending invitations.'}]}});
  });
  const guide = {name: 'dezk-help-admin', description: 'Guide.', revision: 1, default: true, update: true};
  const changes: unknown[] = [];
  let held = {skills: [guide], available: [{name: 'team-notes', description: 'Notes.'}]};
  await page.route('https://app.test/company/assistant/skills/', route => {
    if (route.request().method() === 'POST') {
      changes.push(route.request().postDataJSON());
      held = {skills: [], available: []};
    }
    return route.fulfill({json: held});
  });
  await page.locator('#admin-assistant-entry').click();
  await page.locator('#assistant-text').fill('Use my weekly report skill.');
  await page.locator('#assistant-text').press('Enter');
  await expect(page.locator('#assistant-history')).toContainText('Your skill lists the pending invitations.');
  // The page read the skill through the Files edge with its own Files token, and returned only the closed rows.
  expect(reads).toEqual([{route: '/workspace/skills/read', body: {name: 'weekly-report'}, csrf: 'skills-csrf'}]);
  // ADR 0241 amendment: the assistant's Skills view adds, updates and removes one skill with a click.
  await page.locator('#panel-view-switch').getByRole('button', {name: 'Skills'}).click();
  const assistantSkills = page.locator('#assistant-panel-skills');
  await expect(assistantSkills.getByRole('button', {name: 'Update dezk-help-admin'})).toHaveText('Update available');
  await assistantSkills.getByRole('combobox').selectOption('team-notes');
  await assistantSkills.getByRole('button', {name: 'Add', exact: true}).click();
  await expect.poll(() => changes).toEqual([{action: 'add', name: 'team-notes'}]);
  await expect(assistantSkills).toContainText('This assistant has no skills.');
  expect(posts[1]).toEqual({conversation, results: [{call: 's1', rows: [{name: 'weekly-report', text: '# Weekly report\nList the pending invitations.'}]}]});
  await expect(page.locator('.assistant-skills-off')).toHaveCount(0);
});

test('the admin assistant names announcements as an area for an administrator who can manage them', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', async route => route.fulfill({json: {
    conversation: null, messages: [], proposals: [], pending: [], areas: ['announcements']}}));
  await page.locator('#admin-assistant-entry').click();
  await expect(page.locator('#assistant-history .assistant-empty')).toContainText('Ask about announcements.');
  await expect(page.locator('.assistant-starters button')).toHaveText(['What can I do?', 'Announcements', 'Post a banner']);
  await page.getByRole('button', {name: 'Post a banner'}).click();
  await expect(page.locator('#assistant-text')).toHaveValue('Draft an announcement banner for everyone: ');
});

test('the admin assistant starts a new conversation after an inline confirmation and keeps the old one', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  const old = '20000000-0000-4000-8000-000000000011', fresh = '20000000-0000-4000-8000-000000000012';
  const posts: unknown[] = [];
  await page.route('https://app.test/company/assistant/api/', async route => {
    if (route.request().method() === 'GET') return route.fulfill({json: {conversation: old, pending: [], areas: ['people'],
      messages: [{role: 'user', text: 'Who is here?'}, {role: 'assistant', text: 'Only you.'}], proposals: []}});
    posts.push(route.request().postDataJSON());
    expect(route.request().headers()['x-csrftoken']).toBeTruthy();
    return route.fulfill({json: {conversation: fresh, messages: [], proposals: [], pending: [], running: false, areas: ['people', 'network']}});
  });
  await page.locator('#admin-assistant-entry').click();
  await expect(page.locator('#assistant-history')).toContainText('Only you.');
  const head = page.locator('#overview .chat-head');
  await head.getByRole('button', {name: 'New conversation'}).click();
  const confirmation = page.getByRole('dialog', {name: 'Start a new conversation'});
  await expect(confirmation).toContainText('The current one is kept for your records.');
  await confirmation.getByRole('button', {name: 'Cancel'}).click();
  await expect(confirmation).toHaveCount(0);
  expect(posts).toEqual([]);
  await expect(page.locator('#assistant-history')).toContainText('Only you.');
  await head.getByRole('button', {name: 'New conversation'}).click();
  await page.getByRole('dialog', {name: 'Start a new conversation'}).getByRole('button', {name: 'Start new'}).click();
  await expect(page.locator('#assistant-history .assistant-empty')).toContainText('Ask about people and invitations, and network access.');
  await expect(page.locator('#assistant-history .chat-turn')).toHaveCount(0);
  await expect(page.locator('.assistant-starters button')).toHaveText(['What can I do?', 'Pending invitations', 'Invite people', 'Network access']);
  expect(posts).toEqual([{conversation: old, new: true}]);
  // An empty conversation offers no New conversation button.
  await expect(head.getByRole('button', {name: 'New conversation'})).toHaveCount(0);
  // The button leaves the header with the assistant.
  await page.locator('#bot-list button').first().click();
  await expect(page.locator('.assistant-head-actions')).toHaveCount(0);
});

test('the admin assistant resumes a paused conversation that loads with pending reads', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  const id = '20000000-0000-4000-8000-000000000002';
  const posts: any[] = [];
  await page.route('https://app.test/company/assistant/api/', async route => {
    if (route.request().method() === 'GET') return route.fulfill({json: {conversation: id, proposals: [],
      messages: [{role: 'user', text: 'What changed?'}], pending: [{call: 'c1', kind: 'reports', filters: {}}]}});
    posts.push(route.request().postDataJSON());
    return route.fulfill({json: {conversation: id, proposals: [], pending: [],
      messages: [{role: 'user', text: 'What changed?'}, {role: 'assistant', text: 'Nothing changed this week.'}]}});
  });
  await page.locator('#admin-assistant-entry').click();
  await expect(page.locator('#assistant-history')).toContainText('Nothing changed this week.');
  // docs/editions.md: the open page answers a read kind that no extension gives with no rows, and the server answers.
  expect(posts).toEqual([{conversation: id, results: [{call: 'c1'}]}]);
  await expect(page.locator('#assistant-text')).toBeEnabled();
});

test('the admin assistant waits for a turn that is still running and then shows its answer', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  const id = '20000000-0000-4000-8000-000000000003';
  let reads = 0;
  await page.route('https://app.test/company/assistant/api/', async route => {
    expect(route.request().method()).toBe('GET');
    reads++;
    const done = reads > 1;
    return route.fulfill({json: {conversation: id, proposals: [], pending: [], running: !done,
      messages: [{role: 'user', text: 'Who is here?'}, ...(done ? [{role: 'assistant', text: 'Only you.'}] : [])]}});
  });
  await page.locator('#admin-assistant-entry').click();
  await expect(page.locator('#assistant-history [role="status"]')).toHaveText('Working…');
  await expect(page.locator('#assistant-text')).toBeDisabled();
  await expect(page.locator('#assistant-history')).toContainText('Only you.', {timeout: 5000});
  await expect(page.locator('#assistant-text')).toBeEnabled();
  expect(reads).toBe(2);
});

test('a send that fails before it reaches the admin assistant restores the draft', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', async route => {
    if (route.request().method() === 'GET') return route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: []}});
    return route.abort('connectionreset');
  });
  await page.locator('#admin-assistant-entry').click();
  await page.locator('#assistant-text').fill('Invite bob@example.com');
  await page.locator('#assistant-text').press('Enter');
  await expect(page.locator('.assistant-notice[role="alert"]')).toHaveText('The assistant could not answer. Try again.');
  await expect(page.locator('#assistant-history .chat-turn')).toHaveCount(0);
  await expect(page.locator('#assistant-text')).toHaveValue('Invite bob@example.com');
});

const adminSubtitle = 'Helps you manage your company. Proposes changes for you to confirm.';

async function openAdminAssistant(page: Page, mode: 'full' | 'simple', areas: string[] = ['people', 'groups']) {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  Object.assign(data.member.appearance, {interface_mode: mode});
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', route => route.request().method() === 'GET'
    ? route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: [], areas, model: 'Claude Sonnet 5'}})
    : route.fulfill({status: 400, json: {error: 'unexpected'}}));
  await page.locator('#admin-assistant-entry').evaluate(entry => (entry as HTMLElement).click());
  await expect(page.locator('#assistant-main')).toBeVisible();
}

const noEditControls = async (about: ReturnType<Page['locator']>) => {
  await expect(about.locator('input, textarea, select, button, [contenteditable]')).toHaveCount(0);
};

test('the Admin assistant has a subtitle, an intro, and a read-only About section built from its areas', async ({page}) => {
  await openAdminAssistant(page, 'full');
  await expect(page.locator('#admin-assistant-entry .bot-preview')).toHaveText(adminSubtitle);
  const intro = page.locator('#assistant-history .assistant-intro');
  await expect(intro).toContainText('The Admin assistant helps you manage your company and proposes changes for you to confirm.');
  // The intro sits above the starter prompts.
  expect(await page.locator('#assistant-history .assistant-empty').evaluate(empty =>
    empty.firstElementChild?.classList.contains('assistant-intro') && !!empty.querySelector('.assistant-intro ~ .assistant-starters'))).toBe(true);
  await intro.getByRole('button', {name: 'Learn more'}).click();
  const about = page.locator('#admin-assistant-about');
  await expect(about).toBeVisible();
  await expect(about).toBeFocused();
  await expect(about.getByRole('heading', {name: 'Admin assistant'})).toBeVisible();
  await expect(about.locator('.assistant-about-areas li')).toHaveText(['People and invitations', 'Groups']);
  await expect(about).toContainText('It never changes anything by itself.');
  await expect(about).toContainText('confirm it on its card');
  await expect(about).toContainText('It uses the company model, Claude Sonnet 5.');
  await expect(about).toContainText('kept for 30 days');
  await expect(about).toContainText('New conversation starts a fresh one.');
  await expect(about).toContainText('It cannot be edited or renamed.');
  await noEditControls(about);
  // The bot's own settings, computer, and routines are not shown for the assistant.
  for (const id of ['#chat-bot-edit', '#computer', '#chat-schedules', '#chat-bot-skills']) await expect(page.locator(id)).toBeHidden();
  // The owner (2026-10-23): the panel's views are About and Routines; Skills and Edit bot stay hidden.
  const views = page.getByRole('group', {name: 'Assistant panel views'});
  await expect(views.locator('button:not(.panel-hide)')).toHaveText(['About', 'Routines', 'Skills']);
  await expect(views.getByRole('button', {name: 'Hide panel'})).toBeVisible();
  await expect(views.getByRole('button', {name: 'About'})).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('#panel').getByText('Description / instructions')).toBeHidden();
  // A bot click hands the panel back to the bot's Computer view.
  await page.locator('#bot-list button.bot-item').first().click();
  await expect(about).toHaveCount(0);
  await expect(page.locator('#panel #computer')).toBeVisible();
  await expect(page.locator('#panel #open-settings')).toHaveCount(0);
});

test('the Admin assistant About section opens from the intro in Simple mode and on a phone', async ({page}) => {
  await openAdminAssistant(page, 'simple');
  await page.locator('#assistant-history .assistant-learn-more').click();
  const about = page.locator('#admin-assistant-about');
  await expect(about).toBeVisible();
  await expect(about).toBeInViewport();
  await noEditControls(about);
  const phone = await page.context().newPage();
  await phone.setViewportSize({width: 390, height: 844});
  await openAdminAssistant(phone, 'full');
  await phone.locator('#assistant-history .assistant-learn-more').click();
  await expect(phone.locator('#admin-assistant-about')).toBeInViewport();
  await noEditControls(phone.locator('#admin-assistant-about'));
  await phone.close();
});

const ROUTINE_SHOTS = process.env.ROUTINE_SHOTS;

const routineShot = async (page: Page, name: string) => {
  if (ROUTINE_SHOTS) await page.screenshot({path: `${ROUTINE_SHOTS}/${name}.png`, animations: 'disabled'});
};

test('issue 248: the Admin assistant routines are in the bot panel: list, create, pause, resume, run now, delete, and results', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [],
    proposals: [], pending: [], areas: ['people']}}));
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
  // The header has no Routines toggle any more; the routines are a panel view, as a bot's are.
  await expect(page.locator('#assistant-routines-toggle')).toHaveCount(0);
  await assistantRoutinesView(page);
  const section = page.locator('#panel #admin-routines');
  await expect(section).toBeVisible();
  await expect(page.locator('#assistant-history')).toBeVisible();
  await expect(page.locator('#assistant-composer')).toBeVisible();
  // One short line, with Learn more; the longer text is in About.
  await expect(section.locator('.routine-note')).toHaveText('Runs read-only on a schedule; uses the company model. Learn more');
  await expect(section).not.toContainText('A routine only reads');
  const item = section.locator('.routine-item').first();
  await expect(item.locator('summary')).toHaveText('Weekly people summary');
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
  // The Admin assistant offers its server's kinds only; the bot's Once and interval kinds are not offered.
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
  // Delete asks first, in the shared confirmation.
  await second.getByRole('button', {name: 'Delete routine: Monday people'}).click();
  const confirm = second.getByRole('group', {name: 'Confirm routine deletion'});
  await expect(confirm).toContainText('Delete “Monday people”? It will not run again. Its results stay until they expire.');
  await confirm.getByRole('button', {name: 'Keep routine'}).click();
  expect(posts.filter(body => body.action === 'delete')).toHaveLength(0);
  await second.getByRole('button', {name: 'Delete routine: Monday people'}).click();
  await second.getByRole('button', {name: 'Delete routine', exact: true}).click();
  await expect(section.locator('.routine-item')).toHaveCount(1);
  expect(posts.at(-1)).toEqual({action: 'delete', routine: '40000000-0000-4000-8000-000000000002'});
  // Results opens the routine's runs in the main column, in place of the conversation.
  await item.getByRole('button', {name: 'Results of routine: Weekly people summary'}).click();
  const results = page.locator('#assistant-main #admin-routine-results');
  await expect(results.locator('.routine-run-head')).toContainText('Ready');
  await expect(results.locator('.chat-turn strong')).toHaveText('new');
  await expect(page.locator('#assistant-history')).toBeHidden();
  await expect(page.locator('#assistant-composer')).toBeHidden();
  await routineShot(page, 'admin-routine-results');
  await results.getByRole('button', {name: 'Back to conversation'}).click();
  await expect(page.locator('#assistant-history')).toBeVisible();
  await expect(page.locator('#assistant-composer')).toBeVisible();
  // Learn more opens About, which has the longer text and the cost estimate.
  await section.getByRole('button', {name: 'Learn more'}).click();
  const about = page.locator('#admin-assistant-about');
  await expect(about).toBeFocused();
  await expect(about).toContainText('A routine only reads: it never prepares or makes a change.');
  await expect(about).toContainText('A typical run costs about $0.12 (an estimate)');
});

test('issue 248: the Admin assistant edits a routine in the shared editor and shows a refusal in plain words', async ({page}) => {
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [],
    proposals: [], pending: []}}));
  const posts: any[] = [];
  await page.route('https://app.test/company/assistant/routines/', route => {
    if (route.request().method() === 'GET') return route.fulfill({json: routineListing([adminRoutine], {cost: {estimate_micro_usd: null, max_steps: 8}})});
    posts.push(route.request().postDataJSON());
    return route.fulfill({status: 400, json: {error: 'Use a name of no more than 60 characters.'}});
  });
  await page.locator('#admin-assistant-entry').click();
  await assistantRoutinesView(page);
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
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await page.route('https://app.test/api/alerts/history', route => route.fulfill({json: {before: null, unread: 1, events: [{
    event: '40000000-0000-4000-8000-000000000061', kind: 'admin-routine', routine: routineId, conversation: null,
    created: 1000000, text: 'Weekly people summary is ready.', markdown: null, severity: 'info', read: false}]}}));
  await start(page, {data, hash: '#drawer=alerts'});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [],
    proposals: [], pending: []}}));
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([adminRoutine])}));
  await page.route(`https://app.test/company/assistant/routines/${routineId}/`, route => route.fulfill({json: {
    routine: adminRoutine, runs: [], messages: [{role: 'user', text: 'List new members.'}, {role: 'assistant', text: 'Nobody new.'}]}}));
  const history = page.locator('#alert-history');
  await expect(history).toContainText('Weekly people summary is ready.');
  const link = history.getByRole('link', {name: "Open the routine's results"});
  await expect(link).toHaveAttribute('href', `/#assistant=admin&routine=${routineId}`);
  await link.click();
  await expect(page.locator('#admin-routine-results')).toContainText('Nobody new.');
});

test('the admin assistant hides the bot\'s workspace chips and model line, and a bot shows them again', async ({page}) => {
  const assistant = 'admin';
  await page.setViewportSize({width: 1680, height: 800});
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await page.route('https://app.test/account/apps/api/', route => route.fulfill({json: {active: [{id: 'a1', name: 'Notes'},
    {id: 'a2', name: 'Date Server'}]}}));
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [],
    proposals: [], pending: [], areas: ['people']}}));
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([adminRoutine])}));
  const chips = page.locator('#status-pills .status-pill');
  await expect(chips).toHaveText(['◎ 2 public apps ▾']);
  await page.locator(`#${assistant}-assistant-entry`).click();
  await expect(chips.first()).toBeHidden();
  await expect(page.locator('#status-pills')).toBeHidden();
  await expect(page.locator('.composer-line')).toBeHidden();
  await expect(page.locator('.run-strip')).toBeHidden();
  await routineShot(page, `${assistant}-assistant-no-chips`);
  await page.locator('#bot-list button.bot-item').first().click();
  // The bot's chips and run strip come back.
  await expect(page.locator('#status-pills')).toBeVisible();
  await expect(chips).toHaveText(['◎ 2 public apps ▾']);
});

test('the shared routine item keeps its contrast in all eight themes, for bot and assistant routines', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  const bots = [{id: 'r1', name: 'Morning inbox', prompt: 'Summarize my inbox.', due: '2026-10-24T08:00:00Z', every_seconds: 86400, revision: 1},
    {id: 'r2', prompt: 'Check the queue. Then report.', due: '2026-10-24T09:00:00Z', every_seconds: 3600, paused: '2026-10-22T09:00:00Z', revision: 1}];
  await start(page, {data, chat: action => action === 'schedules' ? {json: bots} : undefined});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [],
    proposals: [], pending: [], areas: ['people']}}));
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
  await expect(page.locator('#chat-schedules .routine-item')).toHaveCount(2);
  const bot = await measure('#chat-schedules');
  await page.locator('#admin-assistant-entry').click();
  await assistantRoutinesView(page);
  await expect(page.locator('#admin-routines .routine-item')).toHaveCount(2);
  const assistant = await measure('#admin-routines');
  expect(bot.length).toBeGreaterThanOrEqual(30);
  expect(assistant.length).toBeGreaterThanOrEqual(36);
  for (const [theme, part, value] of [...bot, ...assistant]) expect(value, `${theme} ${part}`).toBeGreaterThanOrEqual(4.5);
  if (ROUTINE_SHOTS) for (const theme of ['dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast']) {
    await page.evaluate(theme => { document.documentElement.dataset.theme = theme; }, theme);
    await page.locator('#panel').screenshot({path: `${ROUTINE_SHOTS}/theme-${theme}.png`});
  }
});

test('on a phone the assistant routines are in the panel sheet, and Results shows the runs in place of the conversation', async ({page}) => {
  await page.setViewportSize({width: 390, height: 800});
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [],
    proposals: [], pending: [], areas: ['people']}}));
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([adminRoutine])}));
  await page.route(`https://app.test/company/assistant/routines/${routineId}/`, route => route.fulfill({json: {
    routine: adminRoutine, runs: [], messages: [{role: 'user', text: 'List new members.'}, {role: 'assistant', text: 'Nobody new.'}]}}));
  await page.locator('#admin-assistant-entry').evaluate(entry => (entry as HTMLElement).click());
  await expect(page.locator('#assistant-main')).toBeVisible();
  await page.locator('#show-panel').click();
  await assistantRoutinesView(page);
  const item = page.locator('#admin-routines .routine-item');
  await expect(item).toBeInViewport();
  const width = await page.evaluate(() => document.documentElement.scrollWidth);
  expect(width).toBeLessThanOrEqual(390);
  await routineShot(page, 'phone-admin-routines-sheet');
  await item.getByRole('button', {name: 'Edit routine: Weekly people summary'}).click();
  await expect(page.getByRole('form', {name: 'Edit routine: Weekly people summary'})).toBeInViewport();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await routineShot(page, 'phone-admin-routine-editor');
  await page.getByRole('form', {name: 'Edit routine: Weekly people summary'}).getByRole('button', {name: 'Cancel'}).click();
  await item.getByRole('button', {name: 'Results of routine: Weekly people summary'}).click();
  await expect(page.locator('#admin-routine-results')).toBeInViewport();
  await expect(page.locator('#admin-routine-results')).toContainText('Nobody new.');
  await routineShot(page, 'phone-admin-routine-results');
});

test('in Simple mode the assistant panel keeps its About and Routines views', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  const data = bootstrap();
  Object.assign(data.member.appearance, {interface_mode: 'simple'});
  data.shell = {...data.shell, admin_assistant: true} as typeof data.shell;
  await start(page, {data});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [],
    proposals: [], pending: [], areas: ['people']}}));
  await page.route('https://app.test/company/assistant/routines/', route => route.fulfill({json: routineListing([adminRoutine])}));
  await page.locator('#admin-assistant-entry').evaluate(entry => (entry as HTMLElement).click());
  await page.locator('#show-panel').click();
  await assistantRoutinesView(page);
  await expect(page.locator('#admin-routines .routine-item')).toBeVisible();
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
  // A bot routine has no Run now or Results: its runs are its conversation's turns.
  await expect(list.getByRole('button', {name: /^(Run routine now|Results of routine)/})).toHaveCount(0);
  // A one-time routine has no Pause.
  await expect(list.locator('.routine-item').nth(1).getByRole('button', {name: /^Pause routine/})).toHaveCount(0);
  await routineShot(page, 'bot-routines-panel');
});
