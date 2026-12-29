import {test, expect, type Page} from '@playwright/test';
import {resolve} from 'node:path';
import {offered} from './harness/security-shell';
import {root, conversation, bot, shown, bootstrap, start, botModels, pausedRequestClock, stepRequestClock, SCHEMES, cssRgb, lists, starts, reads, offStatus, onStatus, COMPUTER_CLOCK_REQUESTS, tall, installAppTestAbort} from './harness/app-shell';
import {elementContrast as contrast} from './harness/a11y-colors';
import {typeAndSend, failedTurn, COMMAND_COUNT} from './harness/skills-shell';

installAppTestAbort();

test('chat commands: unknown and ordinary slash text is sent unchanged, and // sends one slash', async ({page}) => {
  const sent: string[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
  }});
  await expect(page.locator('#chat-text')).toBeEnabled();
  // ADR 0290: /compact is an ordinary message too; the host reads it.
  for (const text of ['/etc/hosts is broken', '/skills2', '/Skills', '/new plan for Monday', '/ is the root', '/nosuch',
                      '/compact', '/compact launch date']) {
    await typeAndSend(page, text);
    await expect.poll(() => sent.at(-1)).toBe(text);
    await expect(page.locator('#chat-text')).toHaveValue('');
  }
  await typeAndSend(page, '//help');
  await expect.poll(() => sent.at(-1)).toBe('/help');
  await expect(page.locator('#chat-text')).toHaveValue('');
  await expect(page.locator('#chat-command-help')).toHaveCount(0);
  await typeAndSend(page, '/help');
  await expect(page.locator('#chat-command-help')).toContainText('/compact [focus]');
  await expect(page.locator('#chat-command-help')).toContainText('/artifact [diagram | dashboard | explainer] topic');
});

test('chat commands: /new starts a new conversation, and a retried /new is only text', async ({page}) => {
  const sent: string[] = [], creates: unknown[] = [];
  let turns: unknown[] = [{message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: '10000000-0000-4000-8000-000000000001',
    text: 'Question 1', chunks: ['Answer 1'], state: 'completed', outcome: 'completed', actions: []}];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
    if (action === 'create') { creates.push(body); return {json: conversation}; }
    if (action === 'history_page') return {json: {turns, next_before: null}};
  }});
  // A retried "/new" is sent again as text.
  await expect(page.locator('#chat-text')).toBeEnabled();
  turns = [failedTurn('/new')];
  await typeAndSend(page, 'Show the failed turn');
  await expect.poll(() => sent.length).toBe(1);
  await expect(page.locator('#chat-text')).toHaveValue('');
  await expect(page.locator('#send-chat')).toBeDisabled();
  await page.getByRole('button', {name: 'Retry', exact: true}).click();
  await expect.poll(() => sent).toEqual(['Show the failed turn', '/new']);
  // Retry puts "/new" in the field and holds the composer until its send settles.
  // The route records the request before that, and a send typed meanwhile is ignored.
  // The field empties only when the retried send settles.
  await expect(page.locator('#chat-text')).toHaveValue('');
  expect(creates).toEqual([]);
  // The member's own /new starts a new conversation, with no question and no message.
  // The command holds the composer until the create response arrives, and only then empties the field.
  for (const [index, command] of ['/new', '/reset', '/clear'].entries()) {
    await typeAndSend(page, command);
    await expect.poll(() => creates.length).toBe(index + 1);
    await expect(page.locator('#chat-text')).toHaveValue('');
    await expect(page.locator('#chat-command-status')).toHaveText('A new conversation started.');
  }
  expect(sent).toEqual(['Show the failed turn', '/new']);
});

test('chat commands: /retry sends the failed message again, and nothing to retry is a plain message', async ({page}) => {
  const sent: string[] = [];
  let turns: unknown[] = [failedTurn('Question 1')];
  await start(page, {hash: '#conversation=' + conversation, chat: async (action, body) => {
    if (action === 'submit') {
      sent.push(body.text);
      // Request arrival precedes completion of the composer's pending send.
      if (body.text === 'Next') await new Promise(done => setTimeout(done, 700));
      return {json: {}};
    }
    if (action === 'history_page') return {json: {turns, next_before: null}};
  }});
  await expect(page.getByRole('button', {name: 'Retry', exact: true})).toBeVisible();
  await typeAndSend(page, '/retry');
  await expect.poll(() => sent).toEqual(['Question 1']);
  await expect(page.locator('#chat-text')).toHaveValue('');
  turns = [{...failedTurn('Question 1'), state: 'completed', outcome: 'completed', failure: undefined, chunks: ['Answer 1']}];
  await typeAndSend(page, 'Next');
  await expect.poll(() => sent.length).toBe(2);
  await expect(page.locator('#chat-text')).toHaveValue('');
  await typeAndSend(page, '/retry');
  await expect(page.locator('.chat-command-notice')).toHaveText('Retry works after a reply fails or stops.');
  await expect(page.locator('#chat-text')).toHaveValue('/retry');
  expect(sent).toEqual(['Question 1', 'Next']);
});

test('chat commands: /stop, Stop and Escape end the running reply, and a message waiting behind it has its own Cancel', async ({page}) => {
  const otherBot = '30000000-0000-4000-8000-000000000002';
  const otherConversation = '20000000-0000-4000-8000-000000000002';
  const cancels: unknown[] = [];
  const earlier = {message: '00000000-0000-4000-8000-000000000000', cursor: 0, run: '10000000-0000-4000-8000-000000000000',
    text: 'Earlier', chunks: ['Done'], state: 'completed', outcome: 'completed', actions: [], context_percent: 42};
  let running = {message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: '10000000-0000-4000-8000-000000000001',
    text: 'Question 1', chunks: [], state: 'admitted', outcome: 'incomplete', actions: []};
  let waiting = {...running, message: '00000000-0000-4000-8000-000000000002', cursor: 2, run: '10000000-0000-4000-8000-000000000002',
    text: 'Question 2', state: 'queued', waiting: 'agent'};
  const otherRunning = {message: '00000000-0000-4000-8000-000000000003', cursor: 1, run: '10000000-0000-4000-8000-000000000003',
    text: 'Agent B question', chunks: [], state: 'admitted', outcome: 'incomplete', actions: []};
  let holdWaitingCancel = false;
  let releaseSlowCancel!: () => void;
  const slowCancelHeld = new Promise<void>(resolve => { releaseSlowCancel = resolve; });
  let reads = 0;
  let turn1Done = false;
  await start(page, {hash: '#conversation=' + conversation, chat: async (action, body) => {
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: otherBot, name: 'Writer'}]};
    if (action === 'ensure' && body.bot === otherBot) return {json: otherConversation};
    if (action === 'ensure' && body.bot === bot) return {json: conversation};
    if (action === 'conversation_bot' && body.conversation === otherConversation) return {json: {bot: otherBot, bot_version: otherBot, name: 'Writer'}};
    if (action === 'conversation_bot' && body.conversation === conversation) return {json: {bot, bot_version: bot, name: 'Assistant'}};
    if (action === 'cancel') {
      cancels.push(body);
      if (holdWaitingCancel && body.run === waiting.run) { await slowCancelHeld; return {json: {}}; }
      if (cancels.length === 3) running = {...running, state: 'canceling'};
      return {json: {}};
    }
    if (action === 'history_page') {
      reads += 1;
      if (body.conversation === otherConversation) return {json: {turns: [otherRunning], next_before: null}};
      return {json: {turns: turn1Done ? [earlier, {...running, state: 'canceled', outcome: 'canceled'}, waiting] : [earlier, running, waiting], next_before: null}};
    }
  }});
  await expect(page.getByRole('button', {name: 'Stop', exact: true})).toHaveCount(1);
  // Closing the account menu or context meter with Escape does not stop the running reply.
  await page.locator('#account-button').click();
  await expect(page.locator('#account-menu')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('#account-menu')).toHaveCount(0);
  await page.locator('.context-meter').click();
  await expect(page.locator('#context-details')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('#context-details')).toHaveCount(0);
  expect(cancels).toEqual([]);
  const stop = page.locator('#chat-composer').getByRole('button', {name: 'Stop', exact: true});
  const afterStop = reads;
  await stop.click();
  await expect.poll(() => cancels).toEqual([{run: running.run}]);
  await expect.poll(() => reads).toBeGreaterThan(afterStop);
  await expect(stop).toBeEnabled();
  const afterSlash = reads;
  await typeAndSend(page, '/stop');
  await expect.poll(() => cancels).toEqual([{run: running.run}, {run: running.run}]);
  await expect(page.locator('#chat-command-status')).toHaveText('Stopping the reply.');
  await expect.poll(() => reads).toBeGreaterThan(afterSlash);
  await page.locator('#chat-text').blur();
  await page.keyboard.press('Escape');
  await expect.poll(() => cancels).toEqual([{run: running.run}, {run: running.run}, {run: running.run}]);
  // Once Turn 1 is canceling, Stop disables and Escape / /stop leave Turn 2 alone.
  await expect(page.locator('#chat-composer').getByRole('button', {name: 'Stopping…'})).toBeDisabled();
  await page.locator('#chat-text').blur();
  await page.keyboard.press('Escape');
  await typeAndSend(page, '/stop');
  await expect(page.locator('.chat-command-notice')).toHaveText('The reply is already stopping.');
  expect(cancels).toHaveLength(3);
  // Stop leaves the waiting message, so that message has a control of its own; the running one has none.
  const cancel = page.locator('.chat-turn').getByRole('button', {name: 'Cancel message'});
  await expect(cancel).toHaveCount(1);
  // On phone width, Cancel message keeps a 40px+ tap target.
  await page.setViewportSize({width: 390, height: 844});
  const cancelBox = await cancel.boundingBox();
  expect(cancelBox?.height ?? 0).toBeGreaterThanOrEqual(40);
  await page.setViewportSize({width: 1280, height: 800});
  await page.locator('.chat-turn', {hasText: 'Question 2'}).getByRole('button', {name: 'Cancel message'}).click();
  await expect.poll(() => cancels.at(-1)).toEqual({run: waiting.run});
  expect(cancels).toHaveLength(4);
  // Holding Escape (repeat: true) after Turn 1 finishes canceling does not cancel Turn 2.
  turn1Done = true;
  waiting = {...waiting, state: 'admitted'};
  const beforeFocus = reads;
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect.poll(() => reads).toBeGreaterThan(beforeFocus);
  await expect(page.locator('.chat-turn').getByRole('button', {name: 'Cancel message'})).toHaveCount(0);
  await expect(page.locator('#chat-composer').getByRole('button', {name: 'Stop', exact: true})).toBeEnabled();
  await page.evaluate(() => {
    document.body.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', repeat: true, bubbles: true, cancelable: true}));
  });
  await page.waitForTimeout(100);
  expect(cancels).toHaveLength(4);
  // A slow cancel in Agent A does not disable Stop or block Escape / /stop in Agent B.
  holdWaitingCancel = true;
  await page.locator('#chat-composer').getByRole('button', {name: 'Stop', exact: true}).click();
  await expect.poll(() => cancels.at(-1)).toEqual({run: waiting.run});
  await expect(page.locator('#chat-composer').getByRole('button', {name: 'Stopping…'})).toBeDisabled();
  await typeAndSend(page, '/bot writer');
  await expect(page.locator('#chat-bot-line')).toHaveText('Writer');
  const stopB = page.locator('#chat-composer').getByRole('button', {name: 'Stop', exact: true});
  await expect(stopB).toBeEnabled();
  const afterEscB = reads;
  await page.locator('#chat-text').blur();
  await page.keyboard.press('Escape');
  await expect.poll(() => cancels.at(-1)).toEqual({run: otherRunning.run});
  await expect.poll(() => reads).toBeGreaterThan(afterEscB);
  await typeAndSend(page, '/stop');
  await expect.poll(() => cancels.filter(entry => (entry as {run: string}).run === otherRunning.run)).toHaveLength(2);
  await expect(page.locator('#chat-command-status')).toHaveText('Stopping the reply.');
  await typeAndSend(page, '/bot assistant');
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await expect(page.locator('#chat-composer').getByRole('button', {name: 'Stopping…'})).toBeDisabled();
  releaseSlowCancel();
  await expect(page.locator('#chat-composer').getByRole('button', {name: 'Stop', exact: true})).toBeEnabled();
});

test('chat commands: /bot switches by name, and a missing or unknown name is a plain message', async ({page}) => {
  const otherBot = '30000000-0000-4000-8000-000000000002';
  const otherConversation = '20000000-0000-4000-8000-000000000002';
  const sent: string[] = [];
  await start(page, {chat: (action, body) => {
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: otherBot, name: 'Writer'}]};
    if (action === 'ensure' && body.bot === otherBot) return {json: otherConversation};
    if (action === 'conversation_bot' && body.conversation === otherConversation) return {json: {bot: otherBot, bot_version: otherBot, name: 'Writer'}};
    if (action === 'history_page' && body.conversation === otherConversation) return {json: {turns: [], next_before: null}};
  }});
  await expect(page.locator('#chat-bot-line')).toHaveText('Assistant');
  await typeAndSend(page, '/agent');
  await expect(page.locator('.chat-command-notice')).toHaveText('Type /agent and the name of one of your agents.');
  await expect(page.locator('#chat-text')).toHaveValue('/agent');
  await typeAndSend(page, '/agent Nobody');
  await expect(page.locator('.chat-command-notice')).toHaveText('You have no agent called Nobody. Type /agent and the name of one of your agents.');
  await typeAndSend(page, '/bot writer');
  await expect(page.locator('#chat-bot-line')).toHaveText('Writer');
  await expect(page.locator('.chat-command-notice')).toHaveCount(0);
  expect(sent).toEqual([]);
});

test('after an absence one line says what happened and what waits, and /recap says it on demand', async ({page}) => {
  const now = Math.floor(Date.now() / 1000), hour = 3600;
  const turn = (cursor: number, ago: number, extra: Record<string, unknown>) => ({message: `00000000-0000-4000-8000-00000000000${cursor}`,
    cursor, run: `10000000-0000-4000-8000-00000000000${cursor}`, text: 'Do the work', chunks: [`Answer ${cursor}. ` + 'A line of the answer. '.repeat(60)],
    state: 'completed', outcome: 'completed', actions: [], started_at: now - ago, finished_at: now - ago + 60, ...extra});
  let turns: Record<string, unknown>[] = [
    turn(1, 5 * hour, {origin: 'schedule', routine: 'Before the member left'}),
    turn(2, 4 * hour, {text: 'Porównaj trzy oferty'}),
    turn(3, 3 * hour, {origin: 'schedule', routine: 'Inbox check', silent: true, chunks: ['[SILENT]']}),
    turn(4, 2.5 * hour, {origin: 'schedule', routine: 'Morning brief'}),
    turn(5, 2.2 * hour, {origin: 'job-report', text: 'Background job finished.'}),
    turn(6, 2 * hour, {origin: 'schedule', routine: 'Morning brief', clarification: [{question: 'Which client?', choices: ['A', 'B'], multi_select: false}]})];
  const job = {stopping: false, outcome: null, detail: null, created: now - 3 * hour, run_seconds: 1800, step: null, usage: null};
  let jobs = [{...job, id: 'j1', state: 'finished', task: 'Sort the archive\nby year', ended: now - 2.3 * hour},
    {...job, id: 'j2', state: 'failed', task: 'Read the feed', ended: now - 2.1 * hour},
    {...job, id: 'j3', state: 'failed', task: 'An old job', ended: now - 4.5 * hour}];
  const asked: string[] = [], cancels: unknown[] = [];
  // Seed a stale `seen` timestamp (> 1 hour ago, matching turn 2) so the first pointerdown/keydown exercises comeBack() -> arrive().
  await page.addInitScript(({key, value}) => {
    if (localStorage.getItem(key) === null) localStorage.setItem(key, value);
  }, {key: 'ap.seen.' + conversation, value: String((now - 4 * hour) * 1000)});
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    asked.push(action);
    if (action === 'history_page') return {json: {turns, next_before: null}};
    if (action === 'jobs') return {json: jobs};
    if (action === 'cancel') { cancels.push(body); return {json: {}}; }
  }});
  const line = page.locator('.chat-recap'), item = (name: string | RegExp) => line.getByRole('button', {name});
  const lead = line.locator('.chat-recap-lead'), more = line.getByRole('button', {name: /^\+\d+ more$/});
  await expect(lead).toHaveText('While you were away');
  await expect(line).not.toContainText('You asked');
  await expect(line).not.toContainText('·');
  await expect(line.locator('.chat-recap-item')).toHaveText(['1 question for you', 'Read the feed failed']);
  await expect(more).toHaveText('+2 more');
  await expect(line.locator('svg')).toHaveCount(1);
  expect(await line.locator('.chat-recap-item').first().evaluate(node => getComputedStyle(node).borderTopWidth)).toBe('0px');
  // The bar lies over the end of the list, which gets the same room, so it hides no text and moves none.
  const last = page.locator('article.chat-turn').last(), clear = async () => {
    const lb = await last.boundingBox(), rb = await line.boundingBox();
    return !!lb && !!rb && lb.y + lb.height <= rb.y + 1;
  };
  await expect.poll(clear).toBe(true);
  const list = (await page.locator('.history-scroll').boundingBox())!.height;
  // Track the mounted bar node: the first pointerdown/keydown must not replace `until` or remount RecapLine.
  await line.evaluate(el => {
    (window as any).__recapEl = el;
    (window as any).__recapAnims = 0;
    el.addEventListener('animationstart', () => { (window as any).__recapAnims += 1; });
  });
  // Opening +2 more works on the first click without remounting and checks contrast across all 8 themes.
  await more.click();
  await page.mouse.move(0, 0);
  const popover = line.locator('.chat-recap-popover');
  await expect(popover.locator('.chat-recap-popover-item')).toHaveText(['2 routine runs', 'Sort the archive finished']);
  expect(await line.evaluate(el => el === (window as any).__recapEl)).toBe(true);
  expect(await page.evaluate(() => (window as any).__recapAnims)).toBe(0);
  await expect(popover.getByRole('button', {name: 'Sort the archive finished'})).toHaveAttribute('title', 'Sort the archive');
  const startTheme = await page.evaluate(() => document.documentElement.dataset.theme || '');
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    for (const part of ['.chat-recap-lead', '.chat-recap-item.waits', '.chat-recap-more', '.chat-recap-close', '.chat-recap-popover-item.done'])
      expect(await contrast(line.locator(part).first()), `${theme} ${part}`).toBeGreaterThanOrEqual(4.5);
  }
  await page.evaluate(value => { if (value) document.documentElement.dataset.theme = value; else delete document.documentElement.dataset.theme; }, startTheme);
  // Escape closes the popover first without dismissing the bar.
  await page.keyboard.press('Escape');
  await expect(popover).toHaveCount(0);
  await expect(line).toBeVisible();
  // Heading stays visible and unclipped on 1280px with the Computer panel open and on a 375x667 phone.
  const checkFits = async (label: string, maxRight: number, stacked: boolean) => {
    await expect(lead, `${label} lead`).toBeVisible();
    const rb = (await line.boundingBox())!, lb = (await lead.boundingBox())!;
    expect(lb.width, `${label} lead width`).toBeGreaterThan(80);
    expect(lb.height, `${label} lead height`).toBeGreaterThan(10);
    expect(rb.x, `${label} left`).toBeGreaterThanOrEqual(0);
    expect(rb.x + rb.width, `${label} right`).toBeLessThanOrEqual(maxRight + 1);
    expect(await line.evaluate(el => el.scrollWidth <= el.clientWidth + 1), `${label} no overflow`).toBe(true);
    if (stacked) {
      const ib = (await line.locator('.chat-recap-items').boundingBox())!;
      expect(ib.y, `${label} stacked below heading`).toBeGreaterThanOrEqual(lb.y + lb.height - 2);
    }
  };
  await typeAndSend(page, '/computer');
  await expect(page.locator('#computer')).toBeVisible();
  await checkFits('1280px split', 1280, true);
  await page.locator('#collapse-panel').click();
  await expect(page.locator('#computer')).toBeHidden();
  await page.setViewportSize({width: 375, height: 667});
  await checkFits('375x667 phone', 375, true);
  await more.click();
  const pb = (await popover.boundingBox())!;
  expect(pb.x).toBeGreaterThanOrEqual(0);
  expect(pb.x + pb.width).toBeLessThanOrEqual(376);
  await page.keyboard.press('Escape');
  await page.setViewportSize({width: 1280, height: 720});
  // Opening all waiting items works on the first click each and auto-dismisses the bar.
  await item('1 question for you').click();
  await expect(page.locator('article.chat-turn:focus .clarify-card')).toBeInViewport();
  await expect(line).toBeVisible();
  expect(await line.evaluate(el => el === (window as any).__recapEl)).toBe(true);
  await item('Read the feed failed').click();
  await expect(page.locator('#chat-job-list')).toContainText('Read the feed');
  await expect(line).toHaveCount(0);
  expect((await page.locator('.history-scroll').boundingBox())!.height).toBe(list);
  await page.keyboard.press('Escape');
  // The member was here a moment ago, so a reload shows no line. /recap shows a single named routine run;
  // while a reply is running, Escape stops it instead of being swallowed by the bar, and Dismiss closes the bar.
  turns = [
    turn(2, 4 * hour, {text: 'Check status'}),
    turn(4, 2.5 * hour, {origin: 'schedule', routine: 'Daily briefing'}),
    turn(7, 0.05 * hour, {origin: 'schedule', routine: 'Live check', state: 'admitted', outcome: 'incomplete', chunks: [], finished_at: null})];
  jobs = [];
  await page.reload();
  await expect(page.locator('#chat-text')).toBeEnabled();
  await expect(page.getByRole('button', {name: 'Stop', exact: true})).toBeVisible();
  await expect(line).toHaveCount(0);
  await typeAndSend(page, '/recap');
  await expect(lead).toHaveText('Since your last message');
  await expect(line.locator('.chat-recap-item')).toHaveText(['Daily briefing ran']);
  await page.locator('.history-scroll').focus();
  await page.keyboard.press('Escape');
  await expect.poll(() => cancels).toEqual([{run: '10000000-0000-4000-8000-000000000007'}]);
  await expect(line).toBeVisible();
  await line.getByRole('button', {name: 'Dismiss'}).click();
  await expect(line).toHaveCount(0);
  expect(asked.filter(action => ['submit', 'create', 'learn'].includes(action))).toEqual([]);
});

test('chat commands open the same panels as their controls', async ({page}) => {
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  const posted = await botModels(page);
  await start(page, {hash: '#conversation=' + conversation});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/skills');
  await expect(page.locator('#chat-bot-skills')).toBeVisible();
  await page.keyboard.press('Escape');
  await typeAndSend(page, '/model');
  await expect(page.getByRole('listbox', {name: 'Choose a model'})).toBeVisible();
  await page.keyboard.press('Escape');
  expect(posted).toEqual([]);
  await typeAndSend(page, '/settings');
  await expect(page.locator('#chat-bot-edit')).toBeVisible();
  // The settings control focuses its editor on the next animation frame.
  await expect(page.locator('#chat-bot-edit').getByRole('button', {name: 'Model for this agent'})).toBeFocused();
  await typeAndSend(page, '/files');
  await expect(page.locator('#files-button')).toHaveAttribute('aria-current', 'page');
  await typeAndSend(page, '/link');
  await expect(page.locator('#chat-command-status')).toHaveText('The link to this conversation is copied.');
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('https://app.test/#conversation=' + conversation);
  await typeAndSend(page, '/routine');
  await expect(page.locator('#chat-text')).toHaveValue('Every weekday at 9:00, wake up and ');
  await page.locator('#chat-text').fill('');
  await typeAndSend(page, '/room');
  await expect(page.locator('.chat-command-notice')).toHaveText('Rooms are not available for your company.');
  const chooser = page.waitForEvent('filechooser');
  await typeAndSend(page, '/attach');
  await chooser;
  await typeAndSend(page, '/computer');
  await expect(page.locator('#app')).toHaveClass(/panel-shown/);
  await expect(page.locator('#computer')).toBeVisible();
  await expect(page.locator('.chat-command-notice')).toHaveCount(0);
  const pulse = page.locator('#screen .screen-pulse');
  await expect(pulse).toHaveAttribute('data-pulse-active', 'true');
  await expect(pulse).toHaveAttribute('data-pulse-run', '1');
  await typeAndSend(page, '/computer');
  await expect(pulse).toHaveAttribute('data-pulse-run', '2');
  await expect(pulse).toHaveAttribute('data-pulse-active', 'true');
  await expect(pulse).toHaveAttribute('data-pulse-active', 'false', {timeout: 3000});
  await typeAndSend(page, '/help');
  await expect(page.locator('#chat-command-help')).toContainText('/new, /reset, /clear');
});

test('chat commands in Simple mode say where bot settings and the model choice are', async ({page}) => {
  const data = bootstrap();
  Object.assign(data.member.appearance, {interface_mode: 'simple'});
  data.shell.desktop.configured = false;
  await botModels(page);
  await start(page, {data, hash: '#conversation=' + conversation});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/model');
  await expect(page.locator('.chat-command-notice')).toHaveText('Model choices are in the full layout. Choose Full in Account, Appearance.');
  await typeAndSend(page, '/settings');
  await expect(page.locator('#agent-settings')).toBeVisible();
  await expect(page.locator('#chat-bot-edit')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('#agent-settings')).toBeHidden();
  await typeAndSend(page, '/computer');
  await expect(page.locator('.chat-command-notice.refused')).toContainText("desktop isn't set up");
  await expect(page.locator('#screen .screen-pulse')).toHaveAttribute('data-pulse-active', 'false');
  await typeAndSend(page, '/skills');
  await expect(page.locator('#chat-bot-skills')).toBeVisible();
});

type FakeNotes = {bot: string; shared: string; profile?: string};

async function routeNotes(page: Page, {notes = {bot: '', shared: ''} as FakeNotes,
    status = {state: 'awake', generation: 3, upload: true, manage: true, skills: true, notes: true} as any} = {}) {
  const calls: {route: string; body: any}[] = [];
  const version = (text: string) => text ? text.length.toString(16).padStart(64, '0') : 'absent';
  await page.route('https://app.test/desktop/authorize', route => route.fulfill({json: {csrf: 'runtime-files-csrf', eligibility_pending: false}}));
  await page.route('https://app.test/workspace/files/status', route => route.fulfill({json: status}));
  await page.route('https://app.test/workspace/files/start', route => { calls.push({route: 'start', body: {}});
    return route.fulfill({status: 202, json: status}); });
  await page.route('https://app.test/workspace/notes/*', route => {
    const name = new URL(route.request().url()).pathname.split('/').at(-1)!;
    expect(route.request().headers()['x-csrftoken']).toBe('runtime-files-csrf');
    const body = route.request().postDataJSON();
    calls.push({route: name, body});
    if (status.state !== 'awake') return route.fulfill({status: 409, json: status});
    const key = body.scope as keyof FakeNotes, text = notes[key] ?? '';
    if (name === 'read') return route.fulfill({json: {scope: key, exists: !!text, version: version(text), text, size: text.length, limit: 16384}});
    if (name === 'append') {
      const line = `- ${body.date}: ${body.text}\n`;
      if (text.length + line.length > 16384) return route.fulfill({status: 422, json: {error: 'too-large'}});
      notes[key] = text + line;
      return route.fulfill({json: {scope: key, version: version(notes[key]), size: notes[key].length, limit: 16384}});
    }
    if (name === 'save') {
      if (body.version !== version(text)) return route.fulfill({status: 422, json: {error: 'changed'}});
      notes[key] = body.text;
      return route.fulfill({json: {scope: key, version: version(body.text), size: body.text.length, limit: 16384}});
    }
    return route.fulfill({status: 404, body: ''});
  });
  return calls;
}

test('/remember saves to this bot\'s notes and /remember shared to the shared notes, without a model turn', async ({page}) => {
  const sent: string[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
  }});
  const notes = {bot: '', shared: ''};
  const calls = await routeNotes(page, {notes});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/remember Prefers metric units.');
  await expect(page.locator('.chat-command-notice')).toHaveText("Saved to this agent's notes.");
  await expect(page.locator('#chat-text')).toHaveValue('');
  const append = calls.find(call => call.route === 'append')!.body;
  expect(append).toEqual({scope: 'bot', bot, text: 'Prefers metric units.', date: expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/)});
  expect(notes.bot).toBe(`- ${append.date}: Prefers metric units.\n`);
  await typeAndSend(page, '/remember shared The team is in Berlin.');
  await expect(page.locator('.chat-command-notice')).toHaveText('Saved to the shared notes of your agents.');
  expect(calls.filter(call => call.route === 'append').at(-1)!.body).toMatchObject({scope: 'shared', bot: '', text: 'The team is in Berlin.'});
  // A missing argument says what to type; // sends the text to the bot as a message.
  await typeAndSend(page, '/remember');
  await expect(page.locator('.chat-command-notice')).toHaveText('Type /remember and what this agent should remember.');
  await typeAndSend(page, '/remember shared');
  await expect(page.locator('.chat-command-notice')).toHaveText('Type /remember shared and what all your agents should remember.');
  expect(sent).toEqual([]);
  await typeAndSend(page, '//remember this as a message');
  await expect.poll(() => sent).toEqual(['/remember this as a message']);
  expect(calls.filter(call => call.route === 'append')).toHaveLength(2);
  await page.locator('#chat-text').fill('/rem');
  await expect(page.getByRole('listbox', {name: 'Commands'}).getByRole('option')).toHaveText([/^\/remember text\s*Save a note for this agent/]);
});

test('/remember says when the notes are full, the computer is off, or the text looks like a secret', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation});
  const status = {state: 'awake', generation: 3, upload: true, manage: true, skills: true, notes: true};
  const calls = await routeNotes(page, {notes: {bot: 'x'.repeat(16380), shared: ''}, status});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/remember one more fact');
  await expect(page.locator('.chat-command-notice')).toHaveText("This agent's notes are full. Type /memory to tidy them, then try again.");
  // A refused command keeps the text, so the member can send it again.
  await expect(page.locator('#chat-text')).toHaveValue('/remember one more fact');
  await page.route('https://app.test/workspace/notes/append', route => route.fulfill({status: 422,
    json: {error: 'invalid-note', message: 'This looks like a password, key or token. Notes are not a safe place for secrets, so it was not saved.'}}));
  await typeAndSend(page, '/remember my password is hunter2!');
  await expect(page.locator('.chat-command-notice')).toHaveText(/^This looks like a password, key or token\./);
  await page.unroute('https://app.test/workspace/notes/append');
  Object.assign(status, {state: 'asleep', generation: null, notes: false});
  // The keystroke start is refused here, so the command offers Start computer (owner request 2026-10-23).
  let refusedOnce = false;
  await page.route('https://app.test/workspace/files/start', route => {
    if (refusedOnce) return route.fallback();
    refusedOnce = true;
    return route.fulfill({status: 409, json: status});
  });
  await typeAndSend(page, '/remember a fact for later');
  await expect(page.locator('.chat-command-notice')).toHaveText('Your computer is off. Start it, then try again.');
  await page.getByRole('button', {name: 'Start computer', exact: true}).click();
  await expect(page.locator('.chat-command-notice')).toHaveText('Starting your computer. Send the note again when it is on.');
  expect(calls.filter(call => call.route === 'start')).toHaveLength(1);
  await expect(page.locator('#chat-text')).toHaveValue('/remember a fact for later');
  // An image without workspace-notes-v1 says so plainly and suggests asking the bot.
  Object.assign(status, {state: 'awake', generation: 3, notes: false});
  await page.route('https://app.test/workspace/notes/append', route => route.fulfill({status: 404, json: {error: 'feature-missing'}}));
  await typeAndSend(page, '/remember a fact for later');
  await expect(page.locator('.chat-command-notice')).toHaveText(/^Your computer cannot change notes from here yet\. Ask your agent to remember it/);
});

test('/remember leaves a local confirmation row with the saved text and Open notes, and a success line above the field', async ({page}) => {
  await page.clock.install();
  const sent: string[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
  }});
  const calls = await routeNotes(page);
  await expect(page.locator('#chat-text')).toBeEnabled();
  const long = 'Prefers metric units and answers under 200 words, with the sources linked at the end of every reply to a question.';
  await typeAndSend(page, '/remember ' + long);
  const row = page.locator('.chat-local-notice');
  await expect(row).toHaveCount(1);
  await expect(row.locator('.chat-local-notice-title')).toHaveText("Saved to this agent's notes");
  await expect(row.locator('svg.chat-local-notice-icon')).toHaveAttribute('aria-hidden', 'true');
  const quote = row.locator('q.chat-local-notice-quote');
  await expect(quote).toHaveText(long);
  await expect(quote).toHaveAttribute('title', long);
  // One line, cut with an ellipsis; the title holds the whole text.
  expect(await quote.evaluate(node => { const style = getComputedStyle(node);
    return [style.whiteSpace, style.textOverflow, node.scrollWidth > node.clientWidth, node.getBoundingClientRect().height < 30]; }))
    .toEqual(['nowrap', 'ellipsis', true, true]);
  // The row follows the turn that was newest when the command ran; it is not a message.
  expect(await page.getByText('Question 1', {exact: true}).evaluate((turn, notice) => !!(turn.compareDocumentPosition(notice!) & Node.DOCUMENT_POSITION_FOLLOWING),
    await row.elementHandle())).toBe(true);
  expect(sent).toEqual([]);
  // The composer line: a check in the success colour, and the same words in the role=status region.
  const line = page.locator('.chat-command-notice');
  await expect(line).toHaveText("Saved to this agent's notes.");
  await expect(line).toHaveClass(/\bsuccess\b/);
  await expect(line.locator('svg.chat-command-mark')).toBeVisible();
  const success = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--success').trim());
  expect(success).toMatch(/^#[0-9a-f]{6}$/);
  await expect(line).toHaveCSS('color', cssRgb(success));
  await expect(page.locator('#chat-command-status')).toHaveText("Saved to this agent's notes.");
  // Typing does not take the line away; ten seconds do.
  await page.locator('#chat-text').fill('Next question');
  await expect(line).toBeVisible();
  await page.clock.fastForward(10_500);
  await expect(line).toHaveCount(0);
  // Open notes runs /memory: the notes open beside the chat.
  await row.getByRole('button', {name: 'Open notes'}).click();
  await expect(page.getByRole('article', {name: 'Pane: Notes'})).toBeVisible();
  await page.locator('#chat-text').fill('');
  await typeAndSend(page, '/remember shared The team is in Berlin.');
  await expect(row).toHaveCount(2);
  await expect(row.nth(1).locator('.chat-local-notice-title')).toHaveText('Saved to the shared notes');
  await expect(row.nth(1).locator('q')).toHaveText('The team is in Berlin.');
  expect(calls.filter(call => call.route === 'append')).toHaveLength(2);
});

test('a refused /remember is in the danger style with a cross and leaves no confirmation row', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation});
  await routeNotes(page, {notes: {bot: 'x'.repeat(16380), shared: ''}});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/remember one more fact');
  const line = page.locator('.chat-command-notice');
  await expect(line).toHaveText("This agent's notes are full. Type /memory to tidy them, then try again.");
  await expect(line).toHaveClass(/\brefused\b/);
  await expect(line).not.toHaveClass(/\bsuccess\b/);
  await expect(line.locator('svg.chat-command-mark')).toBeVisible();
  const danger = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--danger').trim());
  await expect(line).toHaveCSS('color', cssRgb(danger));
  await expect(page.locator('#chat-command-status')).toHaveText("This agent's notes are full. Type /memory to tidy them, then try again.");
  await expect(page.locator('.chat-local-notice')).toHaveCount(0);
  // A neutral answer stays muted, without a mark.
  await typeAndSend(page, '/skills');
  await expect(line).toHaveText('Skills are open.');
  await expect(line).not.toHaveClass(/\b(success|refused)\b/);
  await expect(line.locator('svg')).toHaveCount(0);
});

test('command outcomes and inline confirmation buttons are readable and look like buttons in every scheme', async ({page}) => {
  const data = bootstrap();
  data.member.appearance = {...data.member.appearance, theme: SCHEMES[0][0]};
  await start(page, {data, hash: '#conversation=' + conversation});
  await routeNotes(page, {notes: {bot: '', shared: 'x'.repeat(16380)}});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/remember Prefers metric units.');
  const row = page.locator('.chat-local-notice');
  await expect(row).toBeVisible();
  const line = page.locator('.chat-command-notice.success');
  const looks = (element: import('@playwright/test').Locator) => element.evaluate(node => {
    const style = getComputedStyle(node), box = node.getBoundingClientRect();
    const seen = (color: string) => color !== 'transparent' && !/rgba\(.*,\s*0\)$/.test(color);
    return {filled: seen(style.backgroundColor), bordered: parseFloat(style.borderTopWidth) >= 1 && seen(style.borderTopColor), height: box.height};
  });
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    for (const [name, element] of [['row title', row.locator('.chat-local-notice-title')], ['row text', row.locator('q')],
        ['success line', line]] as const)
      expect(await contrast(element), `${theme} ${name}`).toBeGreaterThanOrEqual(4.5);
    const seen = await looks(row.getByRole('button', {name: 'Open notes'}));
    expect(seen.bordered, `${theme} Open notes border`).toBe(true);
    expect(seen.height).toBeGreaterThanOrEqual(36);
  }
  await typeAndSend(page, '/recap');
  const recap = page.locator('.chat-recap');
  await expect(recap.locator('.chat-recap-lead')).toHaveText('Since your last message: nothing new');
  await typeAndSend(page, '/remember shared one more fact');
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    for (const part of ['.chat-recap-lead', '.chat-recap-close'])
      expect(await contrast(recap.locator(part)), `${theme} ${part}`).toBeGreaterThanOrEqual(4.5);
    expect(await contrast(page.locator('.chat-command-notice.refused')), `${theme} refusal line`).toBeGreaterThanOrEqual(4.5);
  }
  await page.locator('#chat-text').fill('');
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {action: 'reset'}})));
  const ask = page.locator('.room-confirm');
  await expect(ask).toContainText('Start a new conversation with');
  const yes = ask.getByRole('button', {name: 'Start new conversation'}), keep = ask.getByRole('button', {name: 'Keep conversation'});
  for (const [theme] of SCHEMES) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const filled = await looks(yes), bordered = await looks(keep);
    expect(filled.filled, `${theme} Start new conversation fill`).toBe(true);
    expect(bordered.bordered, `${theme} Keep conversation border`).toBe(true);
    expect(Math.min(filled.height, bordered.height)).toBeGreaterThanOrEqual(36);
    expect(await contrast(yes), `${theme} Start new conversation text`).toBeGreaterThanOrEqual(4.5);
    expect(await contrast(keep), `${theme} Keep conversation text`).toBeGreaterThanOrEqual(4.5);
  }
  await page.evaluate(() => new Promise(done => requestAnimationFrame(done)));
  await page.keyboard.press('Tab');
  await expect(keep).toBeFocused();
  expect(await keep.evaluate(node => getComputedStyle(node).outlineStyle)).not.toBe('none');
  await page.keyboard.press('Escape');
  await expect(ask).toHaveCount(0);
});

test('/memory opens this bot\'s notes beside the chat to read and edit, with the shared notes one choice away', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation});
  const notes = {bot: '- 2026-10-20: Prefers metric units.\n', shared: '- 2026-10-21: The team is in Berlin.\n'};
  const calls = await routeNotes(page, {notes});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/memory');
  await expect(page.locator('#chat-command-status')).toHaveText('The notes of this agent are open.');
  const pane = page.getByRole('article', {name: 'Pane: Notes'});
  const field = pane.getByLabel('Notes of this agent');
  await expect(field).toHaveValue(notes.bot);
  await expect(pane).toContainText(`/run/workspace/hermes/memories/bots/${bot}/MEMORY.md`);
  await expect(pane).toContainText('They do not change your company\'s rules.');
  await field.fill('- 2026-10-20: Prefers metric units and short answers.\n');
  await pane.getByRole('button', {name: 'Save'}).click();
  await expect(pane.getByRole('status')).toHaveText('Saved the notes.');
  expect(calls.find(call => call.route === 'save')!.body).toEqual({scope: 'bot', bot,
    text: '- 2026-10-20: Prefers metric units and short answers.\n', version: (36).toString(16).padStart(64, '0')});
  expect(notes.bot).toBe('- 2026-10-20: Prefers metric units and short answers.\n');
  // The shared notes: every bot on the computer reads them.
  await pane.getByRole('button', {name: 'Shared'}).click();
  await expect(pane.getByRole('button', {name: 'Shared'})).toHaveAttribute('aria-pressed', 'true');
  await expect(pane.getByLabel('Shared notes')).toHaveValue(notes.shared);
  await expect(pane).toContainText('Every agent on your computer reads these notes');
  // A change on the computer after the member opened the notes fails closed.
  notes.shared += '- 2026-10-22: Saved by an agent meanwhile.\n';
  await pane.getByLabel('Shared notes').fill('replaced');
  await pane.getByRole('button', {name: 'Save'}).click();
  await expect(pane.getByRole('alert')).toHaveText('The notes changed on your computer after you opened them. Refresh, then edit them again.');
  expect(notes.shared).toContain('Saved by an agent meanwhile.');
  await pane.getByRole('button', {name: 'Refresh'}).click();
  await expect(pane.getByLabel('Shared notes')).toHaveValue(notes.shared);
  // /help lists both commands.
  await typeAndSend(page, '/help');
  await expect(page.locator('#chat-command-help')).toContainText('/remember text');
  await expect(page.locator('#chat-command-help')).toContainText('/memory');
});

test('/memory shows the user profile beside the notes, and how much of each the bots read', async ({page}) => {
  // The profile is USER.md, which every bot on the computer reads with the notes.
  await start(page, {hash: '#conversation=' + conversation});
  const notes = {bot: 'b'.repeat(2500), shared: '', profile: 'Name: Ana.\n\u00a7\nTime zone: Europe/Madrid.\n'};
  const calls = await routeNotes(page, {notes});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/memory');
  const pane = page.getByRole('article', {name: 'Pane: Notes'});
  await expect(pane.getByLabel('Notes of this agent')).toHaveValue(notes.bot);
  await expect(pane).toContainText('Agents read the first 2,200 of 2,500 characters before each reply.');
  await pane.getByRole('button', {name: 'Profile'}).click();
  await expect(pane.getByRole('button', {name: 'Profile'})).toHaveAttribute('aria-pressed', 'true');
  const field = pane.getByLabel('Your profile');
  await expect(field).toHaveValue(notes.profile);
  await expect(pane).toContainText('/run/workspace/hermes/memories/USER.md');
  await expect(pane).toContainText('Every agent on your computer reads it before each reply');
  await expect(pane).toContainText('(38 of 1,400 characters)');
  expect(calls.filter(call => call.route === 'read').at(-1)!.body).toEqual({scope: 'profile', bot: ''});
  await field.fill('Name: Ana Ruiz.\n');
  await pane.getByRole('button', {name: 'Save'}).click();
  await expect(pane.getByRole('status')).toHaveText('Saved the notes.');
  expect(calls.find(call => call.route === 'save')!.body).toEqual({scope: 'profile', bot: '', text: 'Name: Ana Ruiz.\n',
    version: (39).toString(16).padStart(64, '0')});
  expect(notes.profile).toBe('Name: Ana Ruiz.\n');
});

test('a turn that edited notes entries or the profile says so plainly', async ({page}) => {
  // The entry actions and the profile have their own words.
  const result = (id: string, round: number, action: string, scope: string) => notesResult(id, round,
    `{"success":true,"source":"x","trust":"untrusted-workspace","scope":"${scope}","notice":"x","action":"${action}","target":"x"}`);
  const call = (id: string, round: number, text: string) => ({type: 'tool_call', round, name: 'workspace_notes', origin: 'host-observed', call_id: id, text});
  const turns = notesTurn([
    call('p1', 1, '{"action":"add","content":"Name: Ana.","target":"profile"}'), result('p1', 2, 'add', 'user-profile-shared-by-bots'),
    call('r1', 2, '{"action":"replace","content":"Prefers tea.","old_text":"Prefers coffee.","scope":"agent"}'),
    result('r1', 3, 'replace', 'bot-own-note-within-shared-workspace'),
    call('d1', 3, '{"action":"remove","old_text":"Old fact."}'), result('d1', 4, 'remove', 'user-workspace-shared-by-bots')]);
  await start(page, {hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {turns, next_before: null}} : undefined});
  const turn = page.locator('article.chat-turn').last();
  await expect(turn.locator('.chat-notes-saved')).toHaveText(['✎ Updated your profile. Type /memory to see it.',
    "✎ Saved to this agent's notes. Type /memory to see them.", '✎ Removed from the shared notes. Type /memory to see them.']);
  await turn.locator('.toolchips-header').click();
  await expect(turn.locator('.toolchips-label')).toHaveText(['Updated your profile', 'Saved to notes', 'Removed from notes']);
});

test('a retried /remember is only text and writes no note', async ({page}) => {
  const sent: string[] = [];
  const turns: unknown[] = [failedTurn('/remember a retried fact')];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'submit') { sent.push(body.text); return {json: {}}; }
    if (action === 'history_page') return {json: {turns, next_before: null}};
  }});
  const calls = await routeNotes(page);
  await expect(page.locator('#send-chat')).toBeDisabled();
  await page.getByRole('button', {name: 'Retry', exact: true}).click();
  await expect.poll(() => sent).toEqual(['/remember a retried fact']);
  expect(calls).toEqual([]);
});

test('/memory on a computer that is off starts it, waits, then opens the notes', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation});
  const status = {state: 'asleep', generation: null, upload: false, manage: false, skills: false, notes: false} as any;
  const calls = await routeNotes(page, {status, notes: {bot: '- 2026-10-20: Prefers metric units.\n', shared: ''}});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/memory');
  await expect(page.locator('#chat-computer-start')).toHaveText('Starting your computer…');
  // The status shows before the start request leaves, so wait for the route to see it.
  await expect.poll(() => calls.map(call => call.route)).toEqual(['start']);
  Object.assign(status, {state: 'awake', generation: 3, upload: true, manage: true, skills: true, notes: true});
  const pane = page.getByRole('article', {name: 'Pane: Notes'});
  await expect(pane.getByLabel('Notes of this agent')).toHaveValue('- 2026-10-20: Prefers metric units.\n');
  await expect(page.locator('#chat-computer-start')).toHaveCount(0);
  expect(calls.filter(call => call.route === 'start')).toHaveLength(1);
});

async function routeComputer(page: Page, status: any, start: (count: number) => {status: number} = () => ({status: 202})) {
  const counts = {status: 0, start: 0};
  await page.route('https://app.test/desktop/authorize', route => route.fulfill({json: {csrf: 'runtime-files-csrf', eligibility_pending: false}}));
  await page.route('https://app.test/workspace/files/status', route => { counts.status += 1; return route.fulfill({json: status}); });
  await page.route('https://app.test/workspace/files/start', route => {
    counts.start += 1;
    return route.fulfill({status: start(counts.start).status, json: status});
  });
  return counts;
}

test('the first keystroke starts a computer that is off, once; focus and a click do not', async ({page}) => {
  const warmups: unknown[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: action => { if (action === 'warmup') { warmups.push(action); return {json: {state: 'queued'}}; } }});
  const status = offStatus();
  const counts = await routeComputer(page, status);
  const field = page.locator('#chat-text');
  await expect(field).toBeEnabled();
  // The top bar chip reads the status once when the page opens (owner, 2026-10-23); its next read is 15 s later.
  await expect(page.locator('#computer-chip')).not.toHaveAttribute('data-state', 'checking');
  // The chip in the agent float makes the first status read when it shows; count from after it,
  // or a busy runner sees that read land during the wait below.
  await expect.poll(() => counts.status).toBeGreaterThan(0);
  const read = counts.status;
  await field.focus();
  await field.click();
  await page.waitForTimeout(300);
  expect(counts).toEqual({status: read, start: 0});
  await field.pressSequentially('Hello');
  await expect(page.locator('#chat-computer-start')).toHaveText('Starting your computer…');
  await expect(page.locator('#chat-computer-start')).toHaveAttribute('role', 'status');
  await field.pressSequentially(' there, more text');
  expect(counts.start).toBe(1);
  Object.assign(status, onStatus);
  await expect(page.locator('#chat-computer-start')).toHaveCount(0);
  await field.pressSequentially(' and more');
  await page.waitForTimeout(300);
  expect(counts.start).toBe(1);
  // The Files start replaces the ADR 0183 hint, whose prepared session would end unused after 60 seconds.
  expect(warmups).toEqual([]);
  await expect(field).toHaveValue('Hello there, more text and more');
});

test('typing does not start a computer that is on', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation});
  const counts = await routeComputer(page, onStatus);
  await expect(page.locator('#chat-text')).toBeEnabled();
  await expect(page.locator('#computer-chip')).not.toHaveAttribute('data-state', 'checking');
  // The chip in the agent float makes the first status read when it shows; count from after it.
  await expect.poll(() => counts.status).toBeGreaterThan(0);
  const read = counts.status;
  await page.locator('#chat-text').pressSequentially('Hello');
  await expect.poll(() => counts.status).toBe(read + 1);
  await page.waitForTimeout(300);
  expect(counts.start).toBe(0);
  await expect(page.locator('#chat-computer-start')).toHaveCount(0);
});

test('/remember while the computer starts waits for it, then saves the note', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation});
  const status = offStatus();
  const calls = await routeNotes(page, {status});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await typeAndSend(page, '/remember Prefers metric units.');
  await expect(page.locator('#chat-computer-start')).toHaveText('Starting your computer…');
  // "Starting your computer…" shows before the start request reaches the fixture.
  await expect.poll(() => calls.map(call => call.route)).toEqual(['start']);
  Object.assign(status, onStatus);
  await expect(page.locator('.chat-command-notice')).toHaveText("Saved to this agent's notes.");
  await expect(page.locator('#chat-text')).toHaveValue('');
  expect(calls.map(call => call.route)).toEqual(['start', 'append']);
});

test('a refused start is shown once, and /remember then offers Start computer and keeps the text', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation});
  const counts = await routeComputer(page, offStatus(), count => ({status: count === 1 ? 409 : 202}));
  const field = page.locator('#chat-text');
  await expect(field).toBeEnabled();
  await field.pressSequentially('/remember a fact');
  await expect(page.locator('#chat-computer-start')).toHaveText('Your computer did not start.');
  await expect(page.locator('#chat-computer-start')).toHaveClass(/refused/);
  await field.pressSequentially(' for later');
  await page.waitForTimeout(300);
  expect(counts.start).toBe(1);
  await page.keyboard.press('Escape');
  await field.press('Enter');
  await expect(page.locator('#chat-computer-start')).toHaveCount(0);
  await expect(page.locator('.chat-command-notice')).toHaveText('Your computer is off. Start it, then try again.');
  await expect(field).toHaveValue('/remember a fact for later');
  expect(counts.start).toBe(1);
  await expect(page.locator('.chat-command-notice')).toHaveClass(/\brefused\b/);
  // The offered control is a bordered button at least 36 px tall, not text (owner, 2026-10-23).
  const offered = page.getByRole('button', {name: 'Start computer', exact: true});
  expect(await offered.evaluate(node => { const style = getComputedStyle(node);
    return [parseFloat(style.borderTopWidth) >= 1, style.borderTopColor !== 'rgba(0, 0, 0, 0)', node.getBoundingClientRect().height >= 36]; }))
    .toEqual([true, true, true]);
  await offered.click();
  await expect(page.locator('.chat-command-notice')).toHaveText('Starting your computer. Send the note again when it is on.');
  await expect(page.locator('.chat-command-notice')).not.toHaveClass(/\b(success|refused)\b/);
  expect(counts.start).toBe(2);
});

test('Files, the chip, the keystroke start and a waiting /remember share one status poll', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await pausedRequestClock(page, {observe: COMPUTER_CLOCK_REQUESTS, timestamps: ['/workspace/files/status']});
  await start(page, {files: true, hash: '#conversation=' + conversation});
  const status = offStatus();
  const calls = await routeNotes(page, {status});
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'off');
  // The owner (2026-11-07): Files is a My Work entry with Alerts.
  await page.locator('#files-button').click();
  await expect(page.locator('#rail-files')).toBeVisible();
  // Files starts a computer that is off once; the keystroke and /remember join that start.
  await expect.poll(() => calls.filter(call => call.route === 'start').length).toBe(1);
  await typeAndSend(page, '/remember Prefers metric units.');
  await stepRequestClock(page, 3_000);
  const from = await page.evaluate(() => (window as any).requestClockFixture.times.length);
  await stepRequestClock(page, 20_000);
  const times: number[] = await page.evaluate(() => (window as any).requestClockFixture.times);
  const gaps = times.slice(from).map((time, index, all) => index ? time - all[index - 1] : Infinity);
  // One chain asks every 2 s while a command waits; two pollers would ask closer together.
  expect(times.length - from).toBeGreaterThanOrEqual(8);
  expect(times.length - from).toBeLessThanOrEqual(11);
  expect(Math.min(...gaps)).toBeGreaterThanOrEqual(1_500);
  expect(calls.filter(call => call.route === 'start')).toHaveLength(1);
  Object.assign(status, onStatus);
  await stepRequestClock(page, 2_500);
  await expect(page.locator('.chat-command-notice')).toHaveText("Saved to this agent's notes.");
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'on');
  expect(calls.map(call => call.route)).toEqual(['start', 'append']);
});

test('a start is sent once while it runs, from the chip, the keystroke, /remember and Files', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await start(page, {files: true, hash: '#conversation=' + conversation});
  const status = offStatus();
  const calls = await routeNotes(page, {status});
  let release!: () => void;
  const held = new Promise<void>(resolve => { release = resolve; });
  await page.route('https://app.test/workspace/files/start', async route => {
    calls.push({route: 'start', body: {}});
    await held;
    return route.fulfill({status: 202, json: status});
  });
  const chip = page.locator('#computer-chip');
  await expect(chip).toHaveAttribute('data-state', 'off');
  await chip.click();
  await expect(chip).toHaveAttribute('data-state', 'starting');
  // While the request runs, the keystroke, /remember and a second chip click send no second start.
  await page.locator('#chat-text').pressSequentially('Hi');
  await typeAndSend(page, '/remember Prefers metric units.');
  await chip.click();
  await page.waitForTimeout(300);
  expect(calls.filter(call => call.route === 'start')).toHaveLength(1);
  release();
  await expect(page.locator('#chat-computer-start')).toHaveText('Starting your computer…');
  // After the answer the start waits for the computer; Files does not send it again.
  // The owner (2026-11-07): Files is a My Work entry with Alerts.
  await page.locator('#files-button').click();
  await expect(page.locator('#rail-files')).toContainText('Starting your computer…');
  await page.locator('#rail-files').click();
  await page.waitForTimeout(300);
  expect(calls.filter(call => call.route === 'start')).toHaveLength(1);
  Object.assign(status, onStatus);
  await expect(page.locator('.chat-command-notice')).toHaveText("Saved to this agent's notes.");
  expect(calls.map(call => call.route)).toEqual(['start', 'append']);
});

test('a command waits for the computer only until its time limit, then offers Start computer and the poll slows', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await pausedRequestClock(page, {observe: COMPUTER_CLOCK_REQUESTS});
  await start(page, {hash: '#conversation=' + conversation});
  const status = offStatus();
  const calls = await routeNotes(page, {status});
  let reads = 0;
  await page.route('https://app.test/workspace/files/status', route => { reads += 1; return route.fulfill({json: status}); });
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'off');
  await typeAndSend(page, '/remember a fact for later');
  await expect(page.locator('#chat-computer-start')).toHaveText('Starting your computer…');
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'starting');
  // The computer never comes on: the wait ends after 90 s.
  await stepRequestClock(page, 92_000, {step: 1_000});
  await expect(page.locator('.chat-command-notice')).toHaveText('Your computer is off. Start it, then try again.');
  await expect(page.locator('#chat-computer-start')).toHaveCount(0);
  await expect(page.locator('#chat-text')).toHaveValue('/remember a fact for later');
  expect(calls.map(call => call.route)).toEqual(['start']);
  // No command waits now, so the one poll asks every 5 s while the start runs, not every 2 s.
  const read = reads;
  await stepRequestClock(page, 20_000, {step: 1_000});
  expect(reads - read).toBeGreaterThanOrEqual(3);
  expect(reads - read).toBeLessThanOrEqual(5);
  // A start that the status reports reads as Starting, not unavailable, until the start time limit.
  // (a start still off 125 s after it was accepted did not start, so the status changes before that.)
  await stepRequestClock(page, 5_000, {step: 1_000});
  Object.assign(status, {state: 'starting'});
  await stepRequestClock(page, 6_000, {step: 1_000});
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'starting');
  await stepRequestClock(page, 175_000, {step: 1_000});
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'starting');
  await stepRequestClock(page, 10_000, {step: 1_000});
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'unavailable');
  await expect(page.locator('#computer-chip')).toHaveAttribute('aria-label', /did not start in time/);
  expect(calls.map(call => call.route)).toEqual(['start']);
});

test('sign-in starts the computer once, and typing in the Admin assistant bot composer starts it when off', async ({page}) => {
  // The first page after a sign-in starts the computer once, with no click.
  // The server clears its mark, so a reload asks nothing (tenancy.test_bootstrap).
  const signedIn = bootstrap() as any;
  signedIn.start_computer = true;
  // Right after a sign-in the edge can refuse with 403 until it holds the session:
  // the start is tried again after 1 and 3 seconds, and the chip shows Starting, never Unavailable.
  const started = await routeComputer(page, offStatus(), count => ({status: count < 3 ? 403 : 202}));
  await page.addInitScript(() => {
    (window as any).chipStates = [];
    new MutationObserver(() => {
      const state = document.querySelector('#computer-chip')?.getAttribute('data-state');
      if (state && (window as any).chipStates.at(-1) !== state) (window as any).chipStates.push(state);
    }).observe(document, {subtree: true, attributes: true, attributeFilter: ['data-state'], childList: true});
  });
  await start(page, {data: signedIn, files: true, hash: '#conversation=' + conversation});
  await expect.poll(() => started.start, {timeout: 10_000}).toBe(3);
  await expect(page.locator('#computer-chip')).toHaveAttribute('data-state', 'starting');
  await page.waitForTimeout(300);
  expect(started.start).toBe(3);
  expect(await page.evaluate(() => (window as any).chipStates)).not.toContain('unavailable');
  const data = bootstrap();
  data.shell = {...data.shell, admin_assistant: true, assistant_bots: true} as typeof data.shell;
  const adminBotId = '30000000-0000-4000-8000-0000000000a1';
  const adminChatId = '20000000-0000-4000-8000-0000000000a1';
  await start(page, {data, hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: adminBotId, name: 'Admin assistant', kind: 'admin_assistant'}]};
    if (action === 'ensure' && body.bot === adminBotId) return {json: adminChatId};
    if (action === 'conversation_bot' && body.conversation === adminChatId) return {json: {bot: adminBotId, bot_version: adminBotId, name: 'Admin assistant'}};
    if (action === 'history_page' && body.conversation === adminChatId) return {json: {turns: [], next_before: null}};
  }});
  await page.route('https://app.test/company/assistant/api/', route => route.fulfill({json: {conversation: null, messages: [], proposals: [], pending: []}}));
  await page.route('https://app.test/company/assistant/bot-state/**', route => route.fulfill({json: {proposals: [], drafts: []}}));
  const counts = await routeComputer(page, offStatus());
  await expect(page.locator('#chat-text')).toBeEnabled();
  await expect(page.locator('#computer-chip')).not.toHaveAttribute('data-state', 'checking');
  // The chip in the agent float makes the first status read when it shows; count from after it.
  await expect.poll(() => counts.status).toBeGreaterThan(0);
  const read = counts.status;
  await page.locator('#admin-assistant-entry').click();
  await expect(page.locator('#admin-assistant-info')).toBeVisible();
  await page.locator('#chat-text').pressSequentially('Invite bob@example.com');
  await page.waitForTimeout(300);
  // The Admin assistant runs as a bot on the member's computer, so typing in its composer starts the computer once.
  expect(counts.start).toBe(1);
});

test('a turn that saved or cleared notes shows it plainly, under the answer and in its steps', async ({page}) => {
  const turns = [{message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: '10000000-0000-4000-8000-000000000001',
    text: 'I prefer metric units.', chunks: ['Noted.'], state: 'completed', outcome: 'completed', actions: [
      {type: 'tool_call', round: 1, name: 'workspace_notes', origin: 'host-observed', call_id: 'n1', text: '{"action":"inspect_all"}', preload: true},
      {type: 'tool_result', round: 2, name: 'workspace_notes', origin: 'guest-declared', call_id: 'n1', text: '{"success":true,"action":"inspect_all"}'},
      {type: 'tool_call', round: 2, name: 'workspace_notes', origin: 'host-observed', call_id: 'n2', text: '{"action":"append","content":"- Prefers metric units.","scope":"agent"}'},
      {type: 'tool_result', round: 3, name: 'workspace_notes', origin: 'guest-declared', call_id: 'n2',
        text: '{"success":true,"source":"workspace:hermes/memories/bots/MEMORY.md","trust":"untrusted-workspace","scope":"bot-own-note-within-shared-workspace","notice":"x","action":"append","exists":true}'},
      {type: 'tool_call', round: 3, name: 'workspace_notes', origin: 'host-observed', call_id: 'n3', text: '{"action":"clear","scope":"shared","version":"absent"}'},
      {type: 'tool_result', round: 4, name: 'workspace_notes', origin: 'guest-declared', call_id: 'n3',
        text: '{"success":true,"source":"workspace:hermes/memories/MEMORY.md","trust":"untrusted-workspace","scope":"user-workspace-shared-by-bots","notice":"x","action":"clear","existed":true}'}]}];
  await start(page, {hash: '#conversation=' + conversation, chat: action => {
    if (action === 'history_page') return {json: {turns, next_before: null}};
  }});
  const turn = page.locator('article.chat-turn').last();
  await expect(turn.locator('.chat-notes-saved')).toHaveText(["✎ Saved to this agent's notes. Type /memory to see them.",
    '✎ Cleared the shared notes. Type /memory to see them.']);
  await turn.locator('.toolchips-header').click();
  await expect(turn.locator('.toolchips-label')).toHaveText(['Saved to notes', 'Cleared notes']);
});

const REFUSED = '{"success":false,"error":"inspect takes only action; append takes content; update takes content and version; clear takes version; each may name a scope, shared or agent. The version comes from inspect."}';

const SAVED_SHARED = '{"success":true,"source":"workspace:hermes/memories/MEMORY.md","trust":"untrusted-workspace","scope":"user-workspace-shared-by-bots","notice":"x","action":"append","exists":true}';

const notesTurn = (actions: unknown[], extra: Record<string, unknown> = {}) => [{message: '00000000-0000-4000-8000-000000000002', cursor: 1,
  run: '10000000-0000-4000-8000-000000000002', text: 'Remember that my birthday is Oct 4 1964.', chunks: ['Noted.'],
  state: 'completed', outcome: 'completed', actions, ...extra}];

const appendCall = (id: string, round: number, version = false) => ({type: 'tool_call', round, name: 'workspace_notes', origin: 'host-observed', call_id: id,
  text: '{"action":"append","content":"- Birthday: October 4, 1964.","scope":"shared"' + (version ? ',"version":"60828d"' : '') + '}'});

const notesResult = (id: string, round: number, text: string) => ({type: 'tool_result', round, name: 'workspace_notes', origin: 'guest-declared', call_id: id, text});

test('a refused notes save reads as failed and shows no saved line, and the next save that worked reads as saved', async ({page}) => {
  const turns = [
    ...notesTurn([appendCall('a1', 1, true), notesResult('a1', 2, REFUSED), appendCall('a2', 2), notesResult('a2', 3, SAVED_SHARED)]),
    ...notesTurn([appendCall('a1', 1, true), notesResult('a1', 2, REFUSED),
      {type: 'tool_call', round: 2, name: 'workspace_notes', origin: 'host-observed', call_id: 'c1', text: '{"action":"clear","scope":"bot"}'},
      notesResult('c1', 3, REFUSED)], {message: '00000000-0000-4000-8000-000000000003', cursor: 2, chunks: ['Not saved.']})];
  await start(page, {hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {turns, next_before: null}} : undefined});
  const saved = page.locator('article.chat-turn').first(), refused = page.locator('article.chat-turn').last();
  await expect(saved.locator('.chat-notes-saved')).toHaveText(['✎ Saved to the shared notes. Type /memory to see them.']);
  await saved.locator('.toolchips-header').click();
  await expect(saved.locator('.toolchips-label')).toHaveText(['Notes save failed', 'Saved to notes']);
  await expect(refused.getByText('Not saved.', {exact: true})).toBeVisible();
  await expect(refused.locator('.chat-notes-saved')).toHaveCount(0);
  await refused.locator('.toolchips-header').click();
  await expect(refused.locator('.toolchips-label')).toHaveText(['Notes save failed', 'Notes clear failed']);
});

test('a notes save still waiting for its result reads as saving, not saved', async ({page}) => {
  const turns = notesTurn([appendCall('a1', 1)], {chunks: [], state: 'admitted', outcome: 'incomplete'});
  await start(page, {hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {turns, next_before: null}} : undefined});
  const turn = page.locator('.chat-turn', {hasText: 'Remember that my birthday'});
  await expect(turn.locator('.chat-live-action')).toHaveCount(0);
  await turn.locator('.toolchips-header').click();
  await expect(turn.locator('.toolchips-label').first()).toHaveText('Saving to notes…');
  await expect(turn.locator('.chat-notes-saved')).toHaveCount(0);
});

test('the command list works with the keyboard and a screen reader, and on a phone', async ({page}) => {
  const creates: unknown[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'create') { creates.push(body); return {json: conversation}; }
  }});
  const field = page.getByRole('textbox', {name: 'Message', exact: true});
  await field.fill('/');
  const list = page.getByRole('listbox', {name: 'Commands'});
  await expect(list.getByRole('option')).toHaveCount(COMMAND_COUNT);
  await expect(list).toHaveCSS('animation-name', 'none');
  await expect(field).toHaveAttribute('aria-controls', 'chat-commands');
  await field.fill('/re');
  await expect(list.getByRole('option')).toHaveText([/^\/new/, /^\/retry/, /^\/rename/, /^\/resume/, /^\/recap/, /^\/remember/]);
  await expect(page.locator('#chat-command-status')).toHaveText('6 commands match. Use the arrow keys to choose.');
  await expect(field).toHaveAttribute('aria-activedescendant', 'chat-command-new');
  await field.press('ArrowDown');
  await expect(field).toHaveAttribute('aria-activedescendant', 'chat-command-retry');
  await expect(list.getByRole('option', {name: /retry/})).toHaveAttribute('aria-selected', 'true');
  await field.press('ArrowUp');
  await field.press('Tab');
  await expect(field).toHaveValue('/new');
  await field.press('Enter');
  await expect.poll(() => creates.length).toBe(1);
  await expect(page.locator('#chat-command-status')).toHaveText('A new conversation started.');
  await field.fill('/he');
  await field.press('Escape');
  await expect(list).toHaveCount(0);
  await expect(field).toHaveValue('/he');
  // A phone: the list sits above the field, rows are tall enough to tap, and a tap chooses.
  await page.setViewportSize({width: 375, height: 700});
  await field.fill('/');
  await expect(field).toHaveAttribute('aria-activedescendant', 'chat-command-help');
  const row = list.getByRole('option', {name: /^\/stop/});
  expect((await row.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect((await list.boundingBox())!.y + (await list.boundingBox())!.height).toBeLessThanOrEqual((await field.boundingBox())!.y + 1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await row.click();
  await expect(field).toHaveValue('/stop');
});
