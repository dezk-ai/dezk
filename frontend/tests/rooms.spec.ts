import {test, expect, type Route} from '@playwright/test';
import {resolve} from 'node:path';
import {createHash} from 'node:crypto';
import {offered} from './harness/security-shell';
import {conversation, bot, shown, bootstrap, start, botModels, showRooms, openRoom, roomsFixture, vmFiles, lists, starts, reads, runUntil, setHidden, showBots, openAgentSettings, installAppTestAbort} from './harness/app-shell';
import {timelineFixture} from './harness/files-shell';

installAppTestAbort();

function relayChat(decisions: any[]) {
  const schedule = '90000000-0000-4000-8000-000000000001';
  const room = {name: 'TEST', state: 'approval', reason: null, members: ['Sam Rivera', 'synthetic2'], digest: 'c'.repeat(64), posted_count: 0};
  let current: any = {id: schedule, prompt: 'Run the date command and give its output.', due: '2026-10-11T12:05:00Z',
    every_seconds: 300, room};
  const chat = (action: string, body: any) => {
    if (action === 'history_page') return {json: {turns: [{message: '00000000-0000-4000-8000-000000000001', cursor: 1,
      run: '10000000-0000-4000-8000-000000000001', text: 'every 5 minutes run date and post it in the TEST room',
      chunks: ['Every 5 minutes I will run date and post the output in TEST, once you approve below.'],
      state: 'completed', outcome: 'completed',
      // ADR 0230 slice 8: a private turn sets the routine up with cronjob_manage, which answers job_id.
      // A long prompt cuts the step's text before its room; the card comes from `routine`.
      actions: [{type: 'tool_result', round: 1, name: 'cronjob_manage', origin: 'host-observed', truncated: true, routine: schedule,
        text: JSON.stringify({success: true, job_id: schedule, prompt: 'x'.repeat(1100), room: {name: 'TEST'}}).slice(0, 1024)}]}],
      next_before: null}};
    if (action === 'schedules') return {json: current ? [current] : []};
    if (action === 'rooms') return {json: [{id: 'r1', name: 'TEST'}]};
    if (action === 'schedule_room') {
      decisions.push(body);
      current = body.decision === 'approve' ? {...current, room: {...room, state: 'active', digest: undefined}} : null;
      return {json: body.decision === 'approve' ? {approved: true} : {state: 'ended'}};
    }
    return undefined;
  };
  return {schedule, chat};
}

test('a routine posting to a room shows what runs, how often, and who reads it, and runs only after approval', async ({page}) => {
  const decisions: any[] = [];
  const {schedule, chat} = relayChat(decisions);
  await start(page, {chat});
  const card = page.locator('#chat-history').getByRole('group', {name: 'Routine posting to TEST'});
  await expect(card).toContainText('Every 5 min · posts to TEST · Waiting for your approval');
  await expect(card.locator('.routine-room-prompt')).toHaveText('Run the date command and give its output.');
  await expect(card).toContainText('Everyone in TEST sees it: Sam Rivera, synthetic2.');
  await expect(card).toContainText('Nothing runs until you approve.');
  await expect(card.getByRole('button', {name: 'Decline'})).toBeVisible();
  // The routine's turn has its card, not a Share control beside it.
  await expect(page.locator('#chat-history .room-share')).toHaveCount(0);
  if (process.env.ROUTINE_ROOM_SCREENSHOT) await card.screenshot({path: process.env.ROUTINE_ROOM_SCREENSHOT + '-approval.png'});
  await card.getByRole('button', {name: 'Approve'}).click();
  await expect.poll(() => decisions[0]).toEqual({conversation: expect.any(String), schedule, decision: 'approve', digest: 'c'.repeat(64)});
  await expect(card).toContainText('posts to TEST · Approved');
  await expect(card).toContainText('Everyone in TEST sees it: Sam Rivera, synthetic2.');
  if (process.env.ROUTINE_ROOM_SCREENSHOT) await card.screenshot({path: process.env.ROUTINE_ROOM_SCREENSHOT + '-approved.png'});
  // The Routines tab in the Agent settings modal shows the same state.
  await openAgentSettings(page, 'Routines');
  await expect(page.locator('#chat-schedules .routine-room-approval')).toContainText('posts to TEST · Approved');
  // The room note sits below the schedule line, not on top of it.
  const when = await page.locator('#chat-schedules .routine-when').boundingBox();
  const note = await page.locator('#chat-schedules .routine-room-approval').boundingBox();
  expect(note!.y).toBeGreaterThanOrEqual(when!.y + when!.height - 1);
  await page.keyboard.press('Escape');
  await card.getByRole('button', {name: 'Cancel routine'}).click();
  await expect.poll(() => decisions[1]).toEqual({conversation: expect.any(String), schedule, decision: 'cancel'});
  await expect(page.locator('#chat-history')).toContainText('This routine was declined or canceled.');
});

test('the routine cards of one conversation share one schedules read', async ({page}) => {
  // Three cards on mount make one read between them, not one each.
  const ids = [1, 2, 3].map(n => `9000000${n}-0000-4000-8000-000000000001`);
  const room = {name: 'TEST', state: 'approval', reason: null, members: ['Sam Rivera'], digest: 'c'.repeat(64), posted_count: 0};
  let reads = 0;
  await start(page, {chat: action => {
    if (action === 'history_page') return {json: {turns: ids.map((id, index) => ({
      message: `0000000${index + 1}-0000-4000-8000-000000000001`, cursor: index + 1,
      run: `1000000${index + 1}-0000-4000-8000-000000000001`, text: `routine ${index + 1}`, chunks: ['Approve below.'],
      state: 'completed', outcome: 'completed',
      actions: [{type: 'tool_result', round: 1, name: 'schedule.propose', origin: 'host-observed',
        text: JSON.stringify({id, state: 'pending', room: {name: 'TEST', members: room.members, state: 'approval'}})}]})),
      next_before: null}};
    if (action === 'schedules') {
      reads += 1;
      return {json: ids.map(id => ({id, prompt: `Prompt ${id}`, due: '2026-10-11T12:05:00Z', every_seconds: 300, room}))};
    }
    return undefined;
  }});
  await expect(page.locator('#chat-history').getByRole('group', {name: 'Routine posting to TEST'})).toHaveCount(3);
  // The conversation's own read and the cards' shared one.
  expect(reads).toBeLessThanOrEqual(2);
});

test('declining a routine posting to a room ends it', async ({page}) => {
  const decisions: any[] = [];
  const {schedule, chat} = relayChat(decisions);
  await start(page, {chat});
  const card = page.locator('#chat-history').getByRole('group', {name: 'Routine posting to TEST'});
  await card.getByRole('button', {name: 'Decline'}).click();
  await expect.poll(() => decisions[0]).toEqual({conversation: expect.any(String), schedule, decision: 'cancel'});
  await expect(page.locator('#chat-history')).toContainText('This routine was declined or canceled.');
});

test('at the largest text Routines keeps a usable height and the panel has no Activity viewer notice', async ({page}) => {
  for (const height of [900, 700]) {
    await page.setViewportSize({width: 1440, height});
    const data = bootstrap() as any;
    data.member.appearance = {...data.member.appearance, text_size: 140};
    data.shell.activity_notice = {presence: true, retention_days: 7, shared: ['Whether you are active'], not_shared: ['Your messages']};
    const routines = Array.from({length: 6}, (_, index) => ({id: `routine-${index}`,
      prompt: `Review project update ${index}`, due: '2026-10-03T14:00:00Z', every_seconds: 86400}));
    await start(page, {data, chat: action => action === 'schedules' ? {json: routines} : undefined});
    await expect(page.locator('html')).toHaveAttribute('data-text-size', '140');
    // Routines live inside the Agent settings modal.
    await openAgentSettings(page, 'Routines');
    const schedules = page.locator('#chat-schedules');
    await expect(schedules.locator('.chat-schedule')).toHaveCount(6);
    await expect(page.locator('#agent-settings')).not.toContainText('Shared with activity viewers');
    const sizes = await page.evaluate(() => {
      const modal = document.querySelector('#agent-settings .agent-main')!.getBoundingClientRect();
      const list = document.getElementById('chat-schedules')!.getBoundingClientRect();
      return {list: Math.max(0, Math.min(list.bottom, modal.bottom) - Math.max(list.top, modal.top)), rem: parseFloat(getComputedStyle(document.documentElement).fontSize)};
    });
    expect(sizes.list, `routines at height ${height}`).toBeGreaterThanOrEqual(10 * sizes.rem);
    await page.unrouteAll({behavior: 'ignoreErrors'});
  }
});

test('the rooms snapshot keeps its 60-second read when the tab is hidden and shown more often than that', async ({page}) => {
  await page.clock.install({time: new Date('2030-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T00:00:01Z'));
  await page.addInitScript(() => {
    const w = window as any; w.testHidden = false;
    Object.defineProperty(document, 'hidden', {get: () => w.testHidden, configurable: true});
    Object.defineProperty(document, 'visibilityState', {get: () => w.testHidden ? 'hidden' : 'visible', configurable: true});
  });
  const {data} = roomsFixture();
  let reads = 0;
  await start(page, {data});
  await page.route('https://app.test/company/rooms/snapshot', route => { reads++; return route.fulfill({json: data.snapshots.rooms}); });
  await showRooms(page);
  const setHidden = (hidden: boolean) => page.evaluate(hidden => {
    (window as any).testHidden = hidden; document.dispatchEvent(new Event('visibilitychange'));
  }, hidden);
  // Each round is 40 s shown, then 10 s hidden, and ends with the tab shown at 50, 100 and 150 s.
  // Before an internal issue's due time, every show restarted the full interval, so this pattern never read.
  // A show that read at once would read three more times. The 60 s cadence reads at 60 s
  // and 120 s, both inside shown windows, and is next due at 180 s.
  for (let i = 0; i < 3; i++) {
    await page.clock.runFor(40000);
    await setHidden(true);
    await page.clock.runFor(10000);
    await setHidden(false);
  }
  await expect.poll(() => reads).toBe(2);
  // The tab is shown here; the read due at 180 s has not come yet.
  await page.clock.runFor(29999);
  expect(reads).toBe(2);
});

test('a room routine shows its exact terms to the bot owner, who approves it, and its creator or owner cancels it', async ({page}) => {
  const {data, routine, thread} = roomsFixture();
  let current: any = routine;
  const decisions: any[] = [];
  await start(page, {data, chat: (action, body) => {
    if (action !== 'room_routine') return undefined;
    decisions.push(body);
    current = body.decision === 'approve' ? {...routine, state: 'active', approve: undefined} : {...routine, state: 'ended', reason: 'canceled'};
    return {json: body.decision === 'approve' ? {state: 'active', due: routine.due} : {state: 'ended', reason: 'canceled'}};
  }});
  // Registered after start, so it takes precedence over the shell's chat routes.
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([current]))}\n\n`}));
  await openRoom(page);
  const card = page.getByRole('group', {name: 'Approve the routine for Assistant'});
  await expect(card).toBeVisible();
  await expect(card).toContainText('Bob Builder set up a routine for your agent Assistant');
  await expect(card.locator('.room-routine-terms')).toContainText('Post the open GitLab issues.');
  await expect(card.locator('.room-routine-terms')).toContainText('Your Example mail');
  await expect(card.locator('.room-routine-terms')).toContainText('Alice Admin, Bob Builder');
  await expect(card.locator('.room-routine-terms')).toContainText('Every week');
  await expect(page.locator('.room-post.routine .bot-tag')).toHaveText('Routine');
  await card.getByRole('button', {name: 'Approve'}).click();
  await expect.poll(() => decisions[0]).toEqual({room: '50000000-0000-4000-8000-000000000001', routine: routine.id, decision: 'approve'});
  // The stream's next read shows it active; cancel asks first and Keep leaves it.
  await expect(card).toBeHidden({timeout: 10_000});
  // The routines are a pane of the room settings modal, with the count against the room's limit.
  await page.locator('#show-panel').click();
  const list = page.getByRole('region', {name: 'Room routines'});
  await expect(list.locator('.room-pane-head')).toHaveText('Routines 1 of 8');
  await expect(list.locator('.room-routine')).toContainText('Active');
  await list.getByRole('button', {name: 'Cancel…'}).click();
  await list.getByRole('button', {name: 'Keep'}).click();
  expect(decisions).toHaveLength(1);
  await list.getByRole('button', {name: 'Cancel…'}).click();
  await list.getByRole('button', {name: 'Cancel routine'}).click();
  await expect.poll(() => decisions[1]?.decision).toBe('cancel');
  await expect(list.locator('.room-routine')).toContainText('Ended: canceled.', {timeout: 10_000});
  // An ended routine shows no next run.
  await expect(list.locator('.room-routine')).not.toContainText('next');
});

test('a declined answer\'s notice sits under the question it was for, not under a later post', async ({page}) => {
  const {data, thread} = roomsFixture();
  const value: any = thread([]);
  value.posts = [
    {id: 'q1', sequence: 0, author_kind: 'member', author: 'bob', author_name: 'Bob Builder', text: 'First question', created: 1_800_000_000},
    {id: 'q2', sequence: 1, author_kind: 'member', author: 'bob', author_name: 'Bob Builder', text: 'Later question', created: 1_800_000_100},
    // ADR 0254, 2026-11-12: an agent's answer asks another agent, whose answer is not hidden under a nested answer.
    {id: 'a1', sequence: 4, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', text: 'Please check it, @Checker.',
      created: 1_800_000_150, reply_to: 'q2', turn: 't1'},
    {id: 'a2', sequence: 5, author_kind: 'bot', author: 'rb2', author_name: 'Checker', text: 'Checked: it is right.',
      created: 1_800_000_160, reply_to: 'a1', turn: 't2'},
    {id: 'n1', sequence: 2, author_kind: 'notice', author: 'rb1', author_name: 'Assistant', text: 'Assistant did not answer.',
      created: 1_800_000_200, reply_to: 'q1'},
    // A notice whose question this member cannot see stays where it was posted.
    {id: 'n2', sequence: 3, author_kind: 'notice', author: 'rb1', author_name: 'Assistant', text: 'Assistant did not answer again.',
      created: 1_800_000_300, reply_to: 'hidden'}];
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(value)}\n\n`}));
  await openRoom(page);
  // ADR 0178: each question and what answers it are one group in the thread.
  const items = page.locator('#room-history .room-exchange > .room-post, #room-history .room-notice:not([role="status"])');
  await expect(items).toHaveCount(5);
  await expect(items.nth(0)).toContainText('First question');
  await expect(items.nth(1)).toHaveText('Assistant did not answer.');
  await expect(items.nth(2)).toContainText('Later question');
  await expect(items.nth(3)).toContainText('Checked: it is right.');
  await expect(items.nth(4)).toHaveText('Assistant did not answer again.');
  await expect(page.locator('#room-history')).toContainText('Please check it, @Checker.');
});

test('a member sees why a routine paused and cannot approve or cancel another member\'s routine', async ({page}) => {
  const {data, routine, thread} = roomsFixture();
  const paused = {...routine, state: 'paused', reason: 'audience-changed', mine: false, created_by_me: false, approve: undefined};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([paused]))}\n\n`}));
  await openRoom(page);
  await page.locator('#show-panel').click();
  const list = page.getByRole('region', {name: 'Room routines'});
  await expect(list).toBeVisible();
  await expect(list.locator('.room-routine')).toContainText("Paused: the room's members changed since its owner approved it.");
  await expect(page.getByRole('group', {name: /Approve the routine/})).toHaveCount(0);
  await expect(list.getByRole('button', {name: 'Cancel…'})).toHaveCount(0);
});

test('choosing a bot after a room hands the header back to the bot', async ({page}) => {
  const {data, thread} = roomsFixture();
  const cachedPost = {id: 'p-cached', sequence: 0, author_kind: 'member', author: 's-alice', author_name: 'Alice Admin', text: 'Cached room hello', created: 1_800_000_000};
  const freshPost = {id: 'p-fresh', sequence: 1, author_kind: 'member', author: 's-alice', author_name: 'Alice Admin', text: 'Fresh room update', created: 1_800_000_060};
  const initialThread: any = thread([]);
  initialThread.posts = [cachedPost];
  const updatedThread: any = thread([]);
  updatedThread.posts = [cachedPost, freshPost];
  let authorizes = 0, roomOpens = 0;
  let releaseRoomStream: (() => void) | null = null;
  await start(page, {data, chat: action => {
    if (action === 'authorize') { authorizes++; return {json: {csrf: 'shared-csrf'}}; }
    return undefined;
  }});
  await page.route('https://app.test/chat/api/room_stream', async route => {
    roomOpens++;
    if (roomOpens === 1) {
      return route.fulfill({contentType: 'text/event-stream', body: `data: ${JSON.stringify(initialThread)}\n\n`});
    }
    await new Promise<void>(resolve => { releaseRoomStream = resolve; });
    return route.fulfill({contentType: 'text/event-stream', body: `data: ${JSON.stringify(updatedThread)}\n\n`});
  });
  const line = page.locator('#chat-bot-line');
  await expect(line).toHaveText('Assistant');
  await page.locator('.rail-strip-button[aria-label="Rooms"]').hover();
  await expect(page.locator('.rail-tooltip')).toHaveText('Rooms');
  await expect(page.locator('.rail-tooltip')).toBeVisible();
  await openRoom(page);
  await expect(line).toHaveText('TEST');
  await expect(page.getByText('Cached room hello', {exact: true})).toBeVisible();
  await showBots(page);
  await page.locator('#bot-list [data-bot]').first().click();
  await expect(page.locator('#bots')).toBeVisible();
  await expect(line).toHaveText('Assistant');
  // Returning to the room reuses the shared chat token (0 extra /chat/authorize calls) and paints the
  // cached thread immediately while the live room_stream reconnects in the background.
  await openRoom(page);
  await expect(page.getByText('Cached room hello', {exact: true})).toBeVisible();
  expect(authorizes).toBe(1);
  await expect.poll(() => releaseRoomStream !== null).toBe(true);
  releaseRoomStream!();
  await expect(page.getByText('Fresh room update', {exact: true})).toBeVisible();
});

test('a room covers the bot\'s model and icon, and the next bot shows its own', async ({page}) => {
  const {data} = roomsFixture();
  const writer = '30000000-0000-4000-8000-000000000002';
  const writerConversation = '20000000-0000-4000-8000-000000000002';
  await botModels(page);
  await start(page, {data, chat: (action, body) => {
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true}, {id: writer, name: 'Writer'}]};
    if (action === 'conversation_bot' && body.conversation === writerConversation) return {json: {bot: writer, bot_version: writer, name: 'Writer'}};
    if (action === 'ensure' && body.bot === writer) return {json: writerConversation};
    if (action === 'history_page' && body.conversation === writerConversation) return {json: {turns: [], next_before: null}};
    return undefined;
  }});
  const avatar = page.locator('#chat-bot-avatar'), pill = page.locator('.promptbar-model-btn');
  await expect(avatar).toHaveText('A');
  await expect(pill).toBeVisible();
  const strip = page.locator('.run-strip');
  await expect(strip).toBeVisible();
  await openRoom(page);
  await expect(page.locator('#chat-bot-line')).toHaveText('TEST');
  // The bot chat's run strip does not show over a room; the header names the room's facts.
  await expect(strip).toBeHidden();
  await expect(page.locator('.chat-head .room-facts')).toHaveText('2 people · 1 agent · open to the company');
  await expect(pill).toBeHidden();
  await expect(avatar.locator('.room-avatar-tile')).toHaveCount(3);
  expect(await avatar.evaluate(element => getComputedStyle(element, '::after').content)).toBe('none');
  // The bot chat's reads line and the computer's caption do not show over a room; Room settings replaces the right sidebar.
  await expect(page.locator('.composer-line')).toBeHidden();
  await expect(page.locator('#panel')).toBeHidden();
  await expect(page.locator('#show-panel')).toHaveAccessibleName('Room settings');
  // The room panel replaces the agent's tabs and views.
  await expect(page.getByRole('group', {name: 'Agent panel views'})).toBeHidden();
  await showBots(page);
  await page.locator(`.bot-item[data-bot="${writer}"]`).click();
  await expect(page.locator('#chat-bot-line')).toHaveText('Writer');
  await expect(avatar).toHaveText('W');
  await expect(pill).toBeVisible();
  // The owner (2026-11-02): the bot's panel shows Computer with its caption.
  await expect(page.locator('.panel-top .cap:visible')).toHaveText('Computer');
  await expect(page.locator('#panel #open-settings')).toHaveCount(0);
  await expect(page.locator('#computer')).toBeVisible();
  await expect(page.locator('.room-facts')).toHaveCount(0);
});

test('room posts show a 24-hour time column, "you", the bots asked, and day dividers', async ({page}) => {
  const {data, thread} = roomsFixture();
  const value: any = thread([]);
  const now = Math.floor(Date.now() / 1000) - 60;
  value.room.members = [{subject: 's-alice', name: 'Alice Admin'}, {subject: 's-bob', name: 'Bob Builder'}];
  value.room.bots.push({id: 'rb2', owner: 's-bob', bot: 'x', owner_name: 'Bob Builder', name: 'Research'});
  value.posts = [
    {id: 'q1', sequence: 0, author_kind: 'member', author: 's-bob', author_name: 'Bob Builder', text: 'Compare the caps.', created: 1_800_000_000},
    {id: 'a1', sequence: 1, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', text: 'Birch caps at one times fees.',
      created: 1_800_000_090, reply_to: 'q1', turn: 't1'},
    {id: 'q2', sequence: 2, author_kind: 'member', author: 's-alice', author_name: 'Alice Admin', text: 'Thanks.', created: now}];
  value.pending = [{turn: 't2', bot_name: 'Research', post: 'q1', state: 'running'}];
  const add = (count: number) => { for (let i = 0; i < count; i++) { const sequence = value.posts.at(-1).sequence + 1;
    value.posts.push({id: 'n' + sequence, sequence, author_kind: 'member', author: 's-bob', author_name: 'Bob Builder', text: `Note ${sequence}`, created: now}); } };
  await start(page, {data, chat: (action, body) => {
    if (action !== 'room_post') return undefined;
    add(1); Object.assign(value.posts.at(-1), {author: 's-alice', author_name: 'Alice Admin', text: body.text});
    return {json: value.posts.at(-1)};
  }});
  // One stream that stays open, so that a change arrives at once.
  await page.evaluate(() => {
    const w = window as any, real = window.fetch, encoder = new TextEncoder();
    w.fetch = (url: string, init: any) => !String(url).endsWith('/room_stream') ? real(url, init)
      : Promise.resolve(new Response(new ReadableStream({start(controller) {
        w.pushRoom = (thread: unknown) => controller.enqueue(encoder.encode(`data: ${JSON.stringify(thread)}\n\n`)); w.roomOpen = true; }})));
  });
  const push = () => page.evaluate(thread => (window as any).pushRoom(thread), value);
  await openRoom(page);
  await page.waitForFunction(() => (window as any).roomOpen);
  await push();
  const history = page.locator('#room-history');
  // The fixture member's zone is Europe/London: 1 800 000 000 is 08:00 on Friday 15 January 2027.
  const question = history.locator('.room-post.columned', {hasText: 'Compare the caps.'});
  await expect(question.locator('.room-when')).toHaveText('08:00Bob Builder');
  await expect(question.locator('.room-when time')).toHaveAttribute('title', /2027/);
  // Answers have no column of their own; each one carries its time.
  await expect(history.locator('.room-answer-row > .room-when')).toHaveCount(0);
  // The owner (2026-10-23): the viewer's own post reads "You" and is named so for a screen reader.
  await expect(history.locator('.room-post.columned', {hasText: 'Thanks.'}).locator('.room-who')).toHaveText('You');
  await expect(history.getByRole('article', {name: 'Bob Builder, 08:00'})).toContainText('Compare the caps.');
  await expect(history.locator('.room-post.columned', {hasText: 'Thanks.'}).locator('.room-when time')).toHaveText(/^\d\d:\d\d$/);
  const days = history.getByRole('separator');
  await expect(days).toHaveCount(2);
  await expect(days.first()).toHaveText('Fri, Jan 15, 2027');
  // The answer keeps its own time on its line, not in the column.
  await expect(history.locator('.room-answers .room-post.bot .room-author time')).toHaveText('08:01');
  const [when, body] = await Promise.all([question.locator('.room-when').boundingBox(), question.locator('.room-post-body').boundingBox()]);
  expect(body!.x).toBeGreaterThan(when!.x + when!.width);

  // A reader at the end follows new posts. One read holds at most 200 posts, so the count of a busy room stays the same.
  const latest = page.getByRole('button', {name: 'Jump to latest'});
  // The browser tells the page of a scroll on the next frame.
  const scrollUp = () => history.evaluate(element => new Promise<void>(done => {
    element.addEventListener('scroll', () => done(), {once: true}); element.scrollTop = 200; }));
  add(40); await push();
  await expect(history.getByText('Note 42', {exact: true})).toBeInViewport();
  value.posts.splice(0, 20); add(20); await push();
  await expect(history.getByText('Note 62', {exact: true})).toBeInViewport();
  await expect(latest).toHaveCount(0);
  // A reader of older posts gets the Jump to latest button immediately and stays in place when a new post arrives.
  await scrollUp();
  await expect(latest).toBeVisible();
  add(1); await push();
  await expect(latest).toBeVisible();
  expect(await history.evaluate(element => element.scrollTop)).toBe(200);
  await latest.click();
  await expect(history.getByText('Note 63', {exact: true})).toBeInViewport();
  await expect(latest).toHaveCount(0);
  // The member's own post takes them to the end.
  await scrollUp();
  await page.locator('#room-text').fill('My own post');
  await page.locator('#room-text').press('Enter');
  await expect(history.getByText('My own post', {exact: true})).toBeInViewport();
  await expect(latest).toHaveCount(0);

  // Full 200-post sliding window: evicting the 10 oldest posts while scrolled up keeps the visible anchor post in place.
  const needed = 200 - value.posts.length;
  add(needed); await push();
  await expect(history.locator('[data-post-id]')).toHaveCount(200);
  await history.evaluate(element => new Promise<void>(done => {
    element.addEventListener('scroll', () => done(), {once: true});
    element.scrollTop = Math.floor(element.scrollHeight / 2);
  }));
  await expect(latest).toBeVisible();
  const beforeAnchor = await history.evaluate(element => {
    const listTop = element.getBoundingClientRect().top;
    for (const post of element.querySelectorAll<HTMLElement>('[data-post-id]')) {
      const rect = post.getBoundingClientRect();
      if (rect.bottom > listTop) return {id: post.dataset.postId!, offset: rect.top - listTop};
    }
    return null;
  });
  expect(beforeAnchor).not.toBeNull();
  value.posts.splice(0, 10); add(10); await push();
  const newestId = value.posts.at(-1).id;
  await expect(history.locator(`[data-post-id="${newestId}"]`)).toHaveCount(1);
  const afterOffset = await history.evaluate((element, id) => {
    const listTop = element.getBoundingClientRect().top;
    const post = element.querySelector<HTMLElement>(`[data-post-id="${id}"]`);
    return post ? post.getBoundingClientRect().top - listTop : null;
  }, beforeAnchor!.id);
  expect(afterOffset).not.toBeNull();
  expect(Math.abs(afterOffset! - beforeAnchor!.offset)).toBeLessThanOrEqual(1);
  await expect(latest).toBeVisible();

  // Resizing the timeline while following (e.g. a 7-line draft shrinking the thread on phone) keeps it pinned to the end.
  await latest.click();
  await expect(latest).toHaveCount(0);
  const beforeHeight = await history.evaluate(element => element.clientHeight);
  await page.locator('#room-text').fill('Line 1\nLine 2\nLine 3\nLine 4\nLine 5\nLine 6\nLine 7');
  await expect.poll(() => history.evaluate(element => element.clientHeight)).toBeLessThan(beforeHeight);
  await expect.poll(() => history.evaluate(element => element.scrollHeight - element.clientHeight - element.scrollTop)).toBeLessThanOrEqual(1);
  await expect(latest).toHaveCount(0);
  await page.locator('#room-text').fill('');
  await expect.poll(() => history.evaluate(element => element.clientHeight)).toBe(beforeHeight);
  await expect.poll(() => history.evaluate(element => element.scrollHeight - element.clientHeight - element.scrollTop)).toBeLessThanOrEqual(1);
  await expect(latest).toHaveCount(0);
});

test('a member adds their own bot in one step and asks for a colleague\'s bot with a request', async ({page}) => {
  const {room, data, thread} = roomsFixture();
  data.snapshots.rooms.rooms[0].bots = [];
  const second = '70000000-0000-4000-8000-000000000001';
  const posted: Record<string, string>[] = [];
  await start(page, {data, chat: action => action === 'bots'
    ? {json: [{id: bot, name: 'Assistant', default: true}, {id: second, name: 'Researcher'}, {id: 'x', name: 'Shared', shared: true}]} : undefined});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify({...thread([]), room: {...thread([]).room, bots: []}})}\n\n`}));
  await page.route('https://app.test/r/invite', route => {
    posted.push(Object.fromEntries(new URLSearchParams(route.request().postData() || '')));
    route.fulfill({json: {notice: 'Done.', snapshot: data.snapshots.rooms}});
  });
  await openRoom(page);
  await page.locator('#show-panel').click();
  const bots = page.getByRole('region', {name: 'Agents'});
  await bots.getByLabel('Whose agent').selectOption('alice');
  // Only the member's own bots are offered, and adding one needs no invitation.
  const which = bots.getByRole('button', {name: 'Which of your agents'});
  await expect(which).toContainText('Choose an agent');
  await expect(bots.getByRole('button', {name: 'Add'})).toBeDisabled();
  await which.click();
  const list = page.getByRole('listbox', {name: 'Which of your agents'});
  await expect(list.locator('.model-select-option-name')).toHaveText(['Assistant', 'Researcher']);
  await list.getByRole('option', {name: /Researcher/}).click();
  await expect(which).toContainText('Researcher');
  await bots.getByRole('button', {name: 'Add'}).click();
  await expect(bots.getByLabel('Whose agent')).toHaveValue('');
  expect(posted[0]).toMatchObject({room, owner: 'alice', bot: second});
  // A colleague's bot is a request they answer by choosing one of theirs.
  await bots.getByLabel('Whose agent').selectOption('bob');
  await expect(bots.getByLabel('Which of your agents')).toHaveCount(0);
  await expect(bots).toContainText('They choose which of their agents joins. It joins when they accept.');
  await bots.getByRole('button', {name: 'Send request'}).click();
  await expect.poll(() => posted[1]).toMatchObject({room, owner: 'bob'});
  expect(posted[1].bot).toBeUndefined();
});

test('the room agent selector supports search and keyboard selection', async ({page}) => {
  const {data, thread} = roomsFixture();
  data.snapshots.rooms.rooms[0].bots = [];
  const ownBots = [
    {id: '30000000-0000-4000-8000-000000000001', name: 'Assistant', default: true, instructions: 'General workspace helper.'},
    {id: '30000000-0000-4000-8000-000000000002', name: 'Research Analyst', icon: 'search', instructions: 'Synthesize market reports.'},
    {id: '30000000-0000-4000-8000-000000000003', name: 'Market & Competitor Watch', icon: 'radar', instructions: 'Track competitor launches.'},
    {id: '30000000-0000-4000-8000-000000000004', name: 'Sales Follow-up', icon: 'mail', instructions: 'Draft crisp client follow-ups.'},
    {id: '30000000-0000-4000-8000-000000000005', name: 'Release Notes', icon: 'book', instructions: 'Summarize shipped changes.'},
    {id: '30000000-0000-4000-8000-000000000006', name: 'QA Triage', icon: 'bug', instructions: 'Group incoming regressions.'},
  ];
  await start(page, {data, chat: action => action === 'bots' ? {json: ownBots} : undefined});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify({...thread([]), room: {...thread([]).room, bots: []}})}\n\n`}));
  await openRoom(page);
  await page.locator('#show-panel').click();
  const bots = page.getByRole('region', {name: 'Agents'});
  await bots.getByLabel('Whose agent').selectOption('alice');
  const which = bots.getByRole('button', {name: 'Which of your agents'});
  await which.click();
  const list = page.getByRole('listbox', {name: 'Which of your agents'});
  const search = list.getByRole('searchbox', {name: 'Search agents'});
  await expect(search).toBeVisible();
  await search.fill('sales');
  await expect(list.locator('.model-select-option-name').first()).toHaveText('Sales Follow-up');
  await page.keyboard.press('Enter');
  await expect(list).toHaveCount(0);
  await expect(which).toContainText('Sales Follow-up');
  // Re-opening and pressing Escape closes without changing selection.
  await which.click();
  await expect(list).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(list).toHaveCount(0);
  await expect(which).toContainText('Sales Follow-up');
});

test('leaving, removing a bot and removing a person each ask first, and the last person cannot leave', async ({page}) => {
  const {room, data, thread} = roomsFixture();
  const posted: Record<string, Record<string, string>[]> = {};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([]))}\n\n`}));
  for (const path of ['leave', 'remove', 'remove-member']) {
    await page.route(`https://app.test/r/${path}`, route => {
      (posted[path] ||= []).push(Object.fromEntries(new URLSearchParams(route.request().postData() || '')));
      const next = structuredClone(data.snapshots.rooms);
      if (path === 'remove-member') next.rooms[0].members = [next.rooms[0].members[0]];
      route.fulfill({json: {notice: 'Done.', snapshot: next}});
    });
  }
  await openRoom(page);
  await page.locator('#show-panel').click();
  const foot = page.locator('.room-panel-foot');
  await foot.getByRole('button', {name: 'Leave room…'}).click();
  await expect(foot).toContainText('Leave “TEST”? Your agents leave with you.');
  await foot.getByRole('button', {name: 'Stay'}).click();
  const bots = page.getByRole('region', {name: 'Agents'});
  await bots.locator('.room-bot-manage summary').click();
  await bots.getByRole('button', {name: 'Remove…'}).click();
  await bots.getByRole('button', {name: 'Keep'}).click();
  await bots.getByRole('button', {name: 'Remove…'}).click();
  await bots.getByRole('button', {name: 'Remove', exact: true}).click();
  await expect.poll(() => posted.remove?.[0]).toMatchObject({room, participant: 'rb1'});
  // Only the creator sees Remove, and never for themself.
  const people = page.getByRole('region', {name: 'People'});
  await expect(people.getByRole('button', {name: /Remove .* from the room/})).toHaveCount(1);
  await people.getByRole('button', {name: 'Remove Bob Builder from the room'}).click();
  await expect(people).toContainText('Remove Bob Builder? Their agents leave with them.');
  // The confirmation takes its own full-width line, so the name keeps its width.
  const row = people.locator('li', {has: page.locator('.room-confirm')});
  const [whole, confirmBox, rowBox] = await Promise.all([row.locator('.room-person').evaluate(el => el.scrollWidth <= el.clientWidth),
    row.locator('.room-confirm').boundingBox(), row.boundingBox()]);
  expect(whole).toBe(true);
  expect(confirmBox!.width).toBeGreaterThan(rowBox!.width - 2);
  await people.getByRole('button', {name: 'Remove', exact: true}).click();
  await expect.poll(() => posted['remove-member']?.[0]).toMatchObject({room, person: 'bob'});
  // Now alone, the creator is told why they cannot leave and is offered no button.
  await expect(foot).toContainText('You are the last person here, so you cannot leave.');
  await expect(foot.getByRole('button')).toHaveCount(0);
  expect(posted.leave).toBeUndefined();
});

test('the creator deletes a room for everyone after confirming', async ({page}) => {
  const {room, data, thread} = roomsFixture();
  data.snapshots.rooms.rooms[0].can_delete = true;
  const posted: Record<string, string>[] = [];
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([]))}\n\n`}));
  await page.route('https://app.test/r/delete', route => {
    posted.push(Object.fromEntries(new URLSearchParams(route.request().postData() || '')));
    route.fulfill({json: {notice: '"TEST" is deleted.', snapshot: {...structuredClone(data.snapshots.rooms), rooms: []}}});
  });
  await openRoom(page);
  await page.locator('#show-panel').click();
  const foot = page.locator('.room-panel-foot');
  await expect(foot.getByRole('button', {name: 'Leave room…'})).toBeVisible();
  await foot.getByRole('button', {name: 'Delete room…'}).click();
  await expect(foot).toContainText('Delete “TEST” for everyone? Its people and agents leave, its folder is deleted, and its routines end.');
  await foot.getByRole('button', {name: 'Keep'}).click();
  expect(posted).toEqual([]);
  await foot.getByRole('button', {name: 'Delete room…'}).click();
  await foot.getByRole('button', {name: 'Delete', exact: true}).click();
  await expect.poll(() => posted[0]).toMatchObject({room});
  await expect(page.locator('[data-room]')).toHaveCount(0);
});

test('a refused room change shows the server reason in view until dismissed', async ({page}) => {
  const {data, thread} = roomsFixture();
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([]))}\n\n`}));
  let reply: any = {status: 403, json: {error: 'Only the room owner can change its instructions.'}};
  await page.route('https://app.test/r/instructions', route => route.fulfill(reply));
  await openRoom(page);
  await page.locator('#show-panel').click();
  const section = page.getByRole('region', {name: 'Room instructions'});
  // A room with no instructions starts with the section folded.
  await expect(section.getByRole('textbox', {name: 'Room instructions'})).toBeHidden();
  await section.locator('summary').click();
  await section.getByRole('textbox', {name: 'Room instructions'}).fill('Be brief.');
  await section.getByRole('button', {name: 'Save'}).click();
  const problem = page.getByRole('alert').filter({hasText: 'Only the room owner can change its instructions.'});
  await expect(problem).toBeInViewport();
  await expect(problem.getByRole('link')).toHaveCount(0);
  // It stays until dismissed, and a refusal without a reason says the change was not accepted.
  await page.waitForTimeout(500);
  await expect(problem).toBeVisible();
  await problem.getByRole('button', {name: 'Dismiss'}).click();
  await expect(problem).toHaveCount(0);
  reply = {status: 500, body: 'oops'};
  await section.getByRole('button', {name: 'Save'}).click();
  const plain = page.getByRole('alert').filter({hasText: 'The change was not accepted. Try again.'});
  await expect(plain).toBeInViewport();
  await expect(plain.getByRole('link')).toHaveCount(0);
});

test('the last person in a room may delete it but not leave it', async ({page}) => {
  const {data, thread} = roomsFixture();
  Object.assign(data.snapshots.rooms.rooms[0], {can_delete: true, members: [data.snapshots.rooms.rooms[0].members[0]]});
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([]))}\n\n`}));
  await openRoom(page);
  await page.locator('#show-panel').click();
  const foot = page.locator('.room-panel-foot');
  await expect(foot).toContainText('You are the last person here, so you cannot leave. A room keeps at least one member; delete it instead.');
  await expect(foot.getByRole('button')).toHaveText(['Delete room…']);
});

test('two bots with one name are told apart by their owners in the bot chips and on their posts', async ({page}) => {
  const {data, thread} = roomsFixture();
  const base = thread([]);
  const both = {...base, room: {...base.room, bots: [...base.room.bots,
    {id: 'rb2', owner: 'b', bot: '80000000-0000-4000-8000-000000000001', owner_name: 'Bob Builder', name: 'Assistant'}]},
    posts: [{id: 'p2', sequence: 1, author_kind: 'bot', author: 'rb2', author_name: 'Assistant', text: 'Hello.', created: 1_800_000_000}]};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(both)}\n\n`}));
  await openRoom(page);
  await page.locator('#room-composer').getByRole('button', {name: 'Ask agents (0)'}).click();
  await expect(page.locator('#room-ask-list .room-ask-option')).toHaveText(
    ['AAssistantyours', "AAssistantBob Builder's"]);
  await expect(page.locator('.room-post.bot .bot-tag')).toHaveText("Bob Builder's agent");
});

test('a room answer shows its sources and facts, and the chips count the agents', async ({page}) => {
  const {data, thread} = roomsFixture();
  const base = thread([]);
  const room = {...base, room: {...base.room, members: [{subject: 's-alice', name: 'Alice Admin'}, {subject: 's-new', name: 'Nia New'}],
    bots: [...base.room.bots, {id: 'rb2', owner: 'b', bot: '80000000-0000-4000-8000-000000000001', owner_name: 'Bob Builder', name: 'Ledger'}]},
    posts: [{id: 'q1', sequence: 0, author_kind: 'member', author: 's-alice', author_name: 'Alice Admin', text: 'Status?', created: 1_800_000_000},
      {id: 'a1', sequence: 1, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', text: 'All paid.', created: 1_800_000_010,
        reply_to: 'q1', turn: 't1', sources: ['mail']}]};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(room)}\n\n`}));
  await openRoom(page);
  // The viewer's own agent has no owner label; a marker names the sources it used.
  // The owner, sources and time of an internal change open from the Details glyph.
  const posted = page.locator('.room-card.posted');
  await expect(posted.locator('.room-author .bot-tag')).toHaveCount(0);
  await expect(posted.locator('.room-author .room-reach.sourced')).toHaveText('◆ Example mail, reviewed');
  const composer = page.locator('#room-composer');
  await posted.getByRole('button', {name: 'Details'}).click();
  await expect(posted.locator('.room-card-facts dt')).toHaveText(['Owner', 'Sources', 'Posted']);
  await composer.getByRole('button', {name: 'Ask agents (0)'}).click();
  await page.locator('#room-ask-list').getByRole('checkbox', {name: 'Assistant (yours)'}).click();
  await expect(composer.getByRole('button', {name: 'Ask agents (1)'})).toContainText('Assistant');
});

test('room answers are cards with their facts, a head, and Ask again', async ({page}) => {
  const {data, thread} = roomsFixture();
  const base = thread([]);
  const room = {...base, room: {...base.room, members: [{subject: 's-alice', name: 'Alice Admin'}, {subject: 's-bob', name: 'Bob Builder'}],
    bots: [{...base.room.bots[0], model: 'claude-sonnet-5'},
      {id: 'rb2', owner: 's-bob', bot: '80000000-0000-4000-8000-000000000001', owner_name: 'Bob Builder', name: 'Ledger', model: 'gpt-5.5'},
      {id: 'rb3', owner: 's-bob', bot: '80000000-0000-4000-8000-000000000002', owner_name: 'Bob Builder', name: 'Research', model: 'claude-opus-5.5'},
      {id: 'rb4', owner: 's-bob', bot: '80000000-0000-4000-8000-000000000003', owner_name: 'Bob Builder', name: 'Docket'}]},
    posts: [{id: 'q1', sequence: 0, author_kind: 'member', author: 's-alice', author_name: 'Alice Admin', text: 'Compare the caps.', created: 1_800_000_000},
      {id: 'a1', sequence: 1, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', text: 'Birch caps at one times fees.', created: 1_800_000_030,
        reply_to: 'q1', turn: 't1', sources: ['mail']},
      {id: 'a2', sequence: 2, author_kind: 'bot', author: 'rb2', author_name: 'Ledger', text: 'I read only this room.', created: 1_800_000_040,
        reply_to: 'q1', turn: 't2'},
      {id: 'q2', sequence: 3, author_kind: 'member', author: 's-bob', author_name: 'Bob Builder', text: 'And the fees?', created: 1_800_000_050},
      {id: 'a3', sequence: 4, author_kind: 'bot', author: 'rb2', author_name: 'Ledger', text: 'One times fees.', created: 1_800_000_060,
        reply_to: 'q2', turn: 't5'}],
    pending: [{turn: 't3', bot_name: 'Research', post: 'q1', state: 'running'}, {turn: 't4', bot_name: 'Docket', post: 'q1', state: 'consent'}]};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(room)}\n\n`}));
  await page.setViewportSize({width: 1600, height: 1000});
  await openRoom(page);
  const answers = page.getByRole('group', {name: 'Answers to Alice Admin'});
  // The line says only that answers are still arriving.
  await expect(answers.locator('.room-answers-head')).toHaveText('2 of 4 answered');
  // docs/editions.md (owner, 2026-11-28): the open edition adds no line to the answers of a question that another member asked.
  await expect(page.getByRole('group', {name: 'Answers to Bob Builder'}).locator('.room-card')).toHaveCount(1);
  await expect(page.getByRole('group', {name: 'Answers to Bob Builder'}).locator('.room-answers-head')).toHaveCount(0);
  const ledger = answers.locator('.room-card', {hasText: 'Ledger'});
  // A room-only answer has no marker; another member's agent names its owner.
  await expect(ledger.locator('.room-author .room-reach')).toHaveCount(0);
  await expect(ledger.locator('.room-author .bot-tag')).toHaveText("Bob Builder's agent");
  await ledger.getByRole('button', {name: 'Details'}).click();
  await expect(ledger.locator('.room-card-facts dd')).toHaveText(['Bob Builder', 'gpt-5.5', 'This room only', '08:00, at once']);
  await ledger.getByRole('button', {name: 'Details'}).click();
  await expect(answers.locator('.room-card.running .room-state')).toHaveText('answering…');
  // The card and its chip show the same tile as the agent's entry in the panel.
  const asked = answers.locator('.room-card', {hasText: 'Assistant'}).locator('.room-tile');
  const tile = await asked.getAttribute('data-accent');
  expect(tile).toBeTruthy();
  await expect(asked).toHaveText('A');
  await page.locator('#room-composer').getByRole('button', {name: 'Ask agents (0)'}).click();
  await expect(page.locator('#room-ask-list .room-ask-option', {hasText: 'Assistant'}).locator('.room-tile')).toHaveAttribute('data-accent', tile!);
  await page.keyboard.press('Escape');
  await page.locator('#show-panel').click();
  await expect(page.locator('.room-bot-card', {hasText: 'Assistant'}).locator('.room-tile')).toHaveAttribute('data-accent', tile!);
  await page.keyboard.press('Escape');
  await expect(answers.locator('.room-card.review')).toContainText("awaits its owner's review");
  await expect(answers.locator('.room-card.review')).toContainText("Only Bob Builder sees the text until it is posted to the room.");
  // The cards stand side by side on a wide screen.
  const [one, two] = await Promise.all([answers.locator('.room-card').nth(0).boundingBox(), answers.locator('.room-card').nth(1).boundingBox()]);
  expect(two!.x).toBeGreaterThan(one!.x + one!.width - 1);
  expect(Math.abs(two!.y - one!.y)).toBeLessThan(1);
  // Ask again puts the question back for that bot alone; nothing is sent until the member sends it.
  await ledger.getByRole('button', {name: 'Ask again'}).click();
  const composer = page.locator('#room-composer');
  await expect(composer.getByLabel('Message to TEST')).toHaveValue('Compare the caps.');
  await expect(composer.getByRole('button', {name: 'Ask agents (1)'})).toContainText('Ledger');
  await expect(composer.getByRole('button', {name: 'Send · ask 1'})).toBeEnabled();
});

test('the room panel has titled panes: reviews, instructions, bots, people, folder and routines', async ({page}) => {
  const {data, thread} = roomsFixture();
  data.snapshots.rooms.rooms[0].instructions_version = 2;
  const base: any = thread([]);
  base.pending = [{turn: 't9', bot_name: 'Assistant', post: 'p1', state: 'consent', answer: 'Draft from Mail.',
    audience: ['Alice Admin', 'Bob Builder'], read: ['mail']}];
  base.folder = {files: [{name: 'order.pdf', type: 'application/pdf', size: 2048, author_kind: 'bot', author: 'rb1', author_name: 'Assistant',
    updated: 1_800_000_100}], bytes: 2048, limit: 104_857_600, file_limit: 100};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(base)}\n\n`}));
  await page.setViewportSize({width: 1500, height: 900});
  await openRoom(page);
  // Room settings lives in a modal; the right sidebar stays hidden while inside a room.
  await expect(page.locator('#panel')).toBeHidden();
  await page.locator('#show-panel').click();
  const modal = page.locator('#room-settings-modal');
  await expect(modal).toBeVisible();
  const panel = modal.locator('.room-panel');
  await modal.locator('.room-settings-close').click();
  await expect(modal).toHaveCount(0);
  await page.locator('#show-panel').click();
  await expect(panel).toBeVisible();
  await expect(panel.locator('.room-pane-head')).toHaveText(['Your reviews 1 waiting', 'Instructions version 2', 'Agents 1', 'People 2',
    'Folder 1 file · 2.0 KB of 100.0 MB', 'Routines 0 of 8']);
  await expect(page.getByRole('region', {name: 'Room folder'})).toContainText('2.0 KB · Assistant · 08:01');
  await expect(page.getByRole('region', {name: 'Room routines'})).toContainText('None. Ask an agent here to do something on a schedule');
  // Read text closes the modal and brings the review card, with the exact text and audience, into view.
  const card = page.getByRole('group', {name: "Review Assistant's answer"});
  const reviews = page.getByRole('region', {name: 'Your reviews in this room'});
  await expect(reviews).toContainText("Assistant's answer · 2 people would see it");
  await reviews.getByRole('button', {name: 'Read text'}).click();
  await expect(modal).toHaveCount(0);
  await expect(card).toBeInViewport();
  await expect(page.locator('.chat-head .room-facts')).toHaveAttribute('title', '2 people · 1 agent · open to the company · 1 review');
});

test('a plain question in a room is flagged before it is posted, and the chosen bot is remembered for the room', async ({page}) => {
  const {data, thread} = roomsFixture();
  const roomA = thread([]).room.id;
  const roomB = '50000000-0000-4000-8000-000000000002';
  data.snapshots.rooms.rooms.push({
    ...structuredClone(data.snapshots.rooms.rooms[0]),
    id: roomB, name: 'Ops', bots: [],
  });
  const posts: any[] = [];
  let roomAStreams = 0;
  let releaseRoomAStream: (() => void) | null = null;
  let rejectDeferredPost: (() => void) | null = null;
  let deferNextPost = false;
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_post', async route => {
    const body = route.request().postDataJSON();
    if (deferNextPost) {
      deferNextPost = false;
      await new Promise<void>(resolve => { rejectDeferredPost = resolve; });
      await route.fulfill({status: 500, body: 'oops'}).catch(() => {});
      return;
    }
    posts.push(body);
    await route.fulfill({json: {id: 'p' + posts.length, sequence: posts.length, author_kind: 'member',
      author: 'alice', author_name: 'Alice Admin', text: body.text, created: 1_800_000_100}});
  });
  await page.route('https://app.test/chat/api/room_stream', async route => {
    const body = route.request().postDataJSON();
    if (body?.room === roomB) {
      await route.fulfill({contentType: 'text/event-stream',
        body: `data: ${JSON.stringify({room: {id: roomB, name: 'Ops', members: [], bots: []}, posts: [], pending: [], routines: []})}\n\n`});
      return;
    }
    roomAStreams++;
    if (roomAStreams === 1) {
      await route.fulfill({contentType: 'text/event-stream', body: `data: ${JSON.stringify(thread([]))}\n\n`});
      return;
    }
    await new Promise<void>(resolve => { releaseRoomAStream = resolve; });
    await route.fulfill({contentType: 'text/event-stream', body: `data: ${JSON.stringify(thread([]))}\n\n`}).catch(() => {});
  });
  await openRoom(page);
  const composer = page.locator('#room-composer');
  await expect(composer.getByRole('button', {name: 'Ask agents (0)'})).toContainText('Room only');
  // A room post carries no files, so a paste that does not fit is refused, not cut.
  await page.evaluate(() => {
    const source = document.body.appendChild(document.createElement('textarea'));
    source.value = 'x'.repeat(8001); source.select(); document.execCommand('copy'); source.remove();
  });
  await composer.getByLabel('Message to TEST').focus();
  await page.keyboard.press('ControlOrMeta+V');
  await expect(composer.getByRole('alert')).toHaveText('The pasted text is too long for a room post. Nothing was pasted.');
  await expect(composer.getByLabel('Message to TEST')).toHaveValue('');
  await composer.getByLabel('Message to TEST').fill('What is open in GitLab?');
  await expect(composer.getByRole('alert')).toHaveCount(0);
  // A refusal that is still shown when the post is sent clears on submit.
  await composer.getByLabel('Message to TEST').focus();
  await page.keyboard.press('ControlOrMeta+V');
  await expect(composer.getByRole('alert')).toHaveText('The pasted text is too long for a room post. Nothing was pasted.');
  await composer.getByRole('button', {name: 'Ask agents (0)'}).click();
  await page.locator('#room-ask-list').getByRole('checkbox', {name: 'Assistant (yours)'}).click();
  await expect(composer).toHaveClass(/asking/);
  await expect(composer.getByRole('button', {name: 'Ask agents (1)'})).toContainText('Assistant');
  await composer.getByRole('button', {name: 'Send · ask 1'}).click();
  await expect(composer.getByRole('alert')).toHaveCount(0);
  await expect.poll(() => posts[0]).toMatchObject({text: 'What is open in GitLab?', asks: ['rb1']});
  // The choice is kept in this browser for the room; turning every agent off forgets it.
  expect(await page.evaluate(key => localStorage.getItem(key), 'room-ask:' + roomA)).toBe('["rb1"]');
  await composer.getByRole('button', {name: 'Ask agents (1)'}).click();
  await page.locator('#room-ask-list').getByRole('checkbox', {name: 'Assistant (yours)'}).click();
  expect(await page.evaluate(key => localStorage.getItem(key), 'room-ask:' + roomA)).toBeNull();

  // Bug 031.1:b1: switching rooms before a room_post fails must keep the other room's draft untouched,
  // alert which room failed, evict the optimistic post from the cached thread, and restore the draft and error on return.
  deferNextPost = true;
  await page.locator('#room-text').fill('Send this to Room A');
  await page.locator('#room-text').press('Enter');
  await expect(page.locator('#room-history')).toContainText('Send this to Room A');
  await expect.poll(() => rejectDeferredPost !== null).toBe(true);
  await page.locator(`[data-room="${roomB}"]`).click();
  await expect(page.locator('#chat-bot-line')).toHaveText('Ops');
  await page.locator('#room-text').fill('Draft for Room B');
  rejectDeferredPost!();
  const problem = page.locator('.room-problem[role="alert"]');
  await expect(problem).toContainText('In TEST: The post was not accepted. Try again.');
  await expect(page.locator('#room-text')).toHaveValue('Draft for Room B');
  await expect(page.locator('.room-composer-error')).toHaveCount(0);
  await page.locator(`[data-room="${roomA}"]`).click();
  await expect(page.locator('#chat-bot-line')).toHaveText('TEST');
  await expect.poll(() => releaseRoomAStream !== null).toBe(true);
  await expect(page.locator('#room-history')).not.toContainText('Send this to Room A');
  await expect(page.locator('#room-text')).toHaveValue('Send this to Room A');
  await expect(page.locator('.room-composer-error')).toHaveText('The post was not accepted. Try again.');
  await expect(problem).toHaveCount(0);
  // Retrying in Room A succeeds cleanly.
  await page.locator('#room-text').press('Enter');
  await expect(page.locator('#room-history')).toContainText('Send this to Room A');
  await expect(page.locator('.room-composer-error')).toHaveCount(0);
  await expect.poll(() => posts.at(-1)).toMatchObject({room: roomA, text: 'Send this to Room A'});
  releaseRoomAStream!();
});

test('a room opens on the bot the member last asked there, unless that bot has left', async ({page}) => {
  const {room, data, thread} = roomsFixture();
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([]))}\n\n`}));
  const composer = page.locator('#room-composer');
  await page.evaluate(key => localStorage.setItem(key, 'rb1'), 'room-ask:' + room);
  await openRoom(page);
  // A value an older page kept, one bot id, is read as that bot.
  await expect(composer.getByRole('button', {name: 'Ask agents (1)'})).toContainText('Assistant');
  await expect(composer.getByRole('button', {name: 'Send · ask 1'})).toBeVisible();
  await page.evaluate(key => localStorage.setItem(key, 'rb-gone'), 'room-ask:' + room);
  await showBots(page);
  await page.locator('#bot-list button').first().click();
  await openRoom(page);
  await expect(composer.getByRole('button', {name: 'Ask agents (0)'})).toContainText('Room only');
  await expect(composer.getByRole('button', {name: 'Post', exact: true})).toBeVisible();
});

test('a member removed from an open room is told at once, not shown "Opening…"', async ({page}) => {
  // The removed member's reconnect answered "not found" and the page said "Opening…" for 30 s.
  const {data, thread} = roomsFixture();
  await start(page, {data});
  let streams = 0;
  await page.route('https://app.test/chat/api/room_stream', route => ++streams === 1
    ? route.fulfill({contentType: 'text/event-stream', body: `data: ${JSON.stringify(thread([]))}\n\n`})
    : route.fulfill({status: 404, json: {error: 'not found'}}));
  await openRoom(page);
  await expect(page.locator('#chat-status')).toHaveText('You are no longer in this room.', {timeout: 5_000});
  expect(streams).toBe(2);
});

test('a member shares a finished answer to a room after seeing the exact text and who will see it', async ({page}) => {
  const room = '50000000-0000-4000-8000-000000000001';
  const calls: any[] = [];
  let changed = true;
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'rooms') return {json: [{id: room, name: 'TEST'}]};
    if (action === 'room_share_preview') { calls.push([action, body]); return {json: {room, room_name: 'TEST', text: 'Answer 1',
      members: ['Alice Admin', 'Bob Builder'], digest: 'a'.repeat(64), bot_name: 'Assistant'}}; }
    if (action === 'room_share') {
      calls.push([action, body]);
      if (changed) { changed = false; return {json: {posted: false, changed: true, room, room_name: 'TEST', text: 'Answer 1',
        members: ['Alice Admin', 'Bob Builder', 'Carol'], digest: 'b'.repeat(64)}}; }
      return {json: {posted: true, post: {id: 'p1'}}};
    }
    return undefined;
  }});
  // Share sits inside the finished answer's 3-dot menu.
  await page.getByRole('button', {name: 'More actions'}).click();
  await page.getByRole('menuitem', {name: 'Share to a room'}).click();
  await expect(page.getByLabel('Room to share to')).toBeFocused();
  await page.getByLabel('Room to share to').selectOption(room);
  const panel = page.getByRole('region', {name: 'Share this answer to a room'});
  await expect(panel).toContainText('Everyone in the room sees it: Alice Admin, Bob Builder.');
  await expect(panel).toContainText('marked as shared from Assistant');
  await expect(panel.locator('.room-share-text')).toContainText('Answer 1');
  expect(calls[0][1]).toEqual({room, conversation, message: '00000000-0000-4000-8000-000000000001'});
  await panel.getByRole('button', {name: 'Share to TEST'}).click();
  // The members changed: nothing posted, and the new audience is shown before sharing again.
  await expect(panel).toContainText("The room's members changed");
  await expect(panel).toContainText('Alice Admin, Bob Builder, Carol');
  // The refreshed preview still names the bot it is shared from.
  await expect(panel).toContainText('marked as shared from Assistant');
  expect(calls[1][1].digest).toBe('a'.repeat(64));
  await panel.getByRole('button', {name: 'Share to TEST'}).click();
  await expect(page.getByText('Shared to TEST.')).toBeVisible();
  expect(calls[2][1].digest).toBe('b'.repeat(64));
});

test('a routine post shared to a room names its routine as text (issue #235)', async ({page}) => {
  const {data, thread} = roomsFixture();
  const value: any = thread([]);
  value.posts.push({id: 'p2', sequence: 1, author_kind: 'member', author: 'x', author_name: 'Alice Admin', text: 'Deals: 3',
    created: 1_800_000_100, shared_from: 'Assistant', shared_routine: '<b>Deal digest</b>'});
  value.contexts = {};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(value)}\n\n`}));
  await openRoom(page);
  await expect(page.locator('.room-post .bot-tag.shared')).toHaveText('Shared from Assistant · <b>Deal digest</b>');
  await expect(page.locator('.room-post .bot-tag.shared b')).toHaveCount(0);
});

test('the room folder lists files every member sees, a shared post names its bot, and a file downloads', async ({page}) => {
  const {data, thread} = roomsFixture();
  const value: any = thread([]);
  value.posts.push({id: 'p2', sequence: 1, author_kind: 'member', author: 'x', author_name: 'Alice Admin', text: 'Open issues: #1',
    created: 1_800_000_100, shared_from: 'Assistant'});
  value.posts.push({id: 'p3', sequence: 2, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', text: 'Saved it.',
    created: 1_800_000_200, files: ['issues.csv', 'crm-acct-acme.md']});
  const kept = (name: string, type: string) => ({name, type, size: 2048, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', updated: 1_800_000_200});
  value.folder = {files: [kept('crm-acct-acme.md', 'text/markdown'), kept('crm-board.html', 'text/html'), kept('crm-view-due.html', 'text/html'),
    kept('issues.csv', 'text/csv')], bytes: 8192, limit: 104857600, file_limit: 200};
  value.contexts = {};
  // An agent here reads a skill with record files and views; a view not yet in the folder is not offered.
  data.snapshots.rooms.sources.push({value: 'skill:crm-room', label: 'crm-room (skill helpers)', files: 'crm-',
    views: [{file: 'crm-board.html', title: 'Pipeline'}, {file: 'crm-view-due.html', title: 'Due and late'}]});
  data.snapshots.rooms.rooms[0].bots[0].profile = ['skill:crm-room'];
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(value)}\n\n`}));
  const downloads: any[] = [];
  const tokens: string[] = [];
  await page.route('https://app.test/chat/files', route => { downloads.push(route.request().postDataJSON()); tokens.push(route.request().headers()['x-csrftoken']);
    return route.fulfill({contentType: 'application/octet-stream', headers: {'X-File-Type': 'text/csv', 'X-File-Name': 'issues.csv'},
      body: 'id,title\n1,Fix\n'}); });
  // Owner report: the agent panel was hidden before the room opened; opening the room leaves it hidden until opened, and Hide still works.
  await page.getByRole('button', {name: 'Hide panel'}).first().click();
  await openRoom(page);
  await page.locator('#show-panel').click();
  await expect(page.locator('.room-post .bot-tag.shared')).toHaveText('Shared from Assistant');
  const folder = page.getByRole('region', {name: 'Room folder'});
  await expect(folder).toContainText('Everyone in this room can see and download everything here.');
  await expect(folder).toContainText('2.0 KB · Assistant');
  // The skill's files fold into one line, and its views come first in the panel.
  await expect(folder.locator('.room-folder-records summary')).toHaveText('crm-room records · 3 files');
  await expect(folder.getByRole('button', {name: 'crm-board.html'})).toBeHidden();
  const views = page.getByRole('region', {name: 'Views'});
  await expect(views.getByRole('button')).toHaveText(['Pipeline', 'Due and late']);
  await expect(views).toContainText('To change a record, post it to the agent.');
  // Live check 2026-11-17: a view fills its pane, and the next view takes the place of the open one.
  const viewRoute = (route: Route) => route.fulfill({contentType: 'application/octet-stream',
    headers: {'X-File-Type': 'text/html', 'X-File-Name': route.request().postDataJSON().name}, body: '<h1>View</h1>'});
  await page.route('https://app.test/chat/files', viewRoute);
  await views.getByRole('button', {name: 'Pipeline'}).click();
  const viewPane = page.locator('.pane').filter({has: page.locator('.room-file-pane')});
  await expect(page.locator('#room-settings-modal')).toHaveCount(0);
  await expect(viewPane.locator('.file-preview-frame')).toBeVisible();
  expect((await viewPane.locator('.file-preview-frame').boundingBox())!.height).toBeGreaterThan(300);
  await page.locator('#show-panel').click();
  await views.getByRole('button', {name: 'Due and late'}).click();
  await expect(viewPane).toHaveCount(1);
  expect(decodeURIComponent(page.url())).toContain(':crm-view-due.html');
  expect(decodeURIComponent(page.url())).not.toContain(':crm-board.html');
  await viewPane.getByRole('button', {name: /^Close the pane/}).click();
  await page.unroute('https://app.test/chat/files', viewRoute);
  // Owner 2026-11-16: a folder file shows a badge of its kind, and its name opens it in a pane beside
  // the room; reopening Room settings shows it inside the modal.
  await page.locator('#show-panel').click();
  await expect(folder.locator('li', {hasText: 'issues.csv'}).locator('.room-file-badge')).toHaveText('CSV');
  await folder.getByRole('button', {name: 'issues.csv'}).click();
  const pane = page.locator('.pane').filter({has: page.locator('.room-file-pane')});
  await expect(pane.locator('table')).toContainText('Fix');
  await expect(folder.getByRole('region', {name: 'File issues.csv'})).toHaveCount(0);
  // The pane head names the file; one tools row holds the view switch, the type and size, and Download.
  await expect(pane.locator('.file-card.bare .pane-tools')).toContainText('Table');
  await expect(pane.locator('.file-card-name')).toHaveCount(0);
  await expect(pane.getByRole('button', {name: 'Hide'})).toHaveCount(0);
  // Copy link gives the address that opens the room with this file beside it, for the room's members.
  await page.evaluate(() => { (window as any).copied = []; navigator.clipboard.writeText = async (text: string) => { (window as any).copied.push(text); }; });
  await pane.getByRole('button', {name: 'Copy link'}).click();
  await expect(pane.getByRole('status')).toHaveText("Link copied. It opens for the room's members only.");
  const link = (await page.evaluate(() => (window as any).copied))[0] as string;
  expect(decodeURIComponent(link)).toMatch(/#room=50000000-0000-4000-8000-000000000001&pane=roomfile:50000000-0000-4000-8000-000000000001:issues\.csv$/);
  await expect(page.locator('#panel')).toBeHidden();
  await expect(page.locator('#room-settings-modal')).toHaveCount(0);
  expect(decodeURIComponent(page.url())).toContain('roomfile:50000000-0000-4000-8000-000000000001:issues.csv');
  expect(downloads[0]).toEqual({room: '50000000-0000-4000-8000-000000000001', name: 'issues.csv'});
  const saved = page.waitForEvent('download');
  await pane.getByRole('button', {name: 'Download'}).click();
  expect((await saved).suggestedFilename()).toBe('issues.csv');
  // A post's chip previews the file under the post, in the wide conversation, and names the post. A record
  // file the post saved shows as its skill's view.
  await expect(page.locator('.room-post.bot .room-file-chip')).toHaveText(['▦ Pipeline', '▦ Due and late', '📄 issues.csv']);
  await page.locator('.room-post.bot .room-file-chip', {hasText: 'issues.csv'}).click();
  await expect(page.locator('.room-post.bot').getByRole('region', {name: 'File issues.csv'}).locator('table')).toContainText('Fix');
  expect(downloads.at(-1)).toEqual({room: '50000000-0000-4000-8000-000000000001', name: 'issues.csv', post: 'p3'});
  // The chat edge takes the chat token, not the page's CSRF token (a 403 before the fix).
  expect(new Set(tokens).size).toBe(1);
});

test("a bot's owner gives it notes and a file for the room, which the room can read", async ({page}) => {
  const {data, thread} = roomsFixture();
  const value: any = thread([]);
  value.folder = {files: [], bytes: 0, limit: 104857600, file_limit: 200};
  value.contexts = {};
  const saved: any[] = [];
  await start(page, {data, chat: (action, body) => {
    if (action === 'room_context') { saved.push(body); return {json: {version: 1}}; }
    return undefined;
  }});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(value)}\n\n`}));
  const uploads: any[] = [];
  await page.route('https://app.test/chat/room-files', route => { uploads.push(route.request().headers());
    return route.fulfill({json: {name: 'rates.csv', size: 9, version: 2}}); });
  await openRoom(page);
  await page.locator('#show-panel').click();
  await page.locator('.room-bot-manage summary').click();
  await page.getByRole('button', {name: 'Context…'}).click();
  const editor = page.getByRole('group', {name: 'What this agent brings into this room'});
  await expect(editor).toContainText('Everyone in the room can read them; nothing from your private chats is included.');
  await editor.getByLabel('Notes for this room').fill('Fiscal year starts in April.');
  await editor.getByRole('button', {name: 'Save notes'}).click();
  await expect(editor).toContainText('Saved. The room can read these notes.');
  expect(saved[0]).toEqual({room: '50000000-0000-4000-8000-000000000001', room_bot: 'rb1', notes: 'Fiscal year starts in April.'});
  await editor.locator('input[type=file]').setInputFiles({name: 'rates q3.csv', mimeType: 'text/csv', buffer: Buffer.from('usd,1\n')});
  await expect(editor).toContainText('Added rates q3.csv to the room folder.');
  expect([uploads[0]['x-room'], uploads[0]['x-room-bot'], uploads[0]['x-file-name']])
    .toEqual(['50000000-0000-4000-8000-000000000001', 'rb1', 'rates%20q3.csv']);
});

test('a readable conversation whose bot is unavailable keeps history and blocks new messages',async({page})=>{
 const liveConversation='20000000-0000-4000-8000-000000000099';let creates=0,submits=0;
 await start(page,{hash:'#conversation='+conversation,chat:(action,body)=>{
  if(action==='conversation_bot'&&body.conversation===conversation)return {status:404};
  if(action==='active')return {json:[]};
  if(action==='conversations')return {json:[]};
  if(action==='ensure'){creates++;return {json:liveConversation};}
  if(action==='history_page')return {json:{turns:[{message:'00000000-0000-4000-8000-000000000001',cursor:1,run:'10000000-0000-4000-8000-000000000001',text:'Saved question',chunks:['Retained answer'],state:'completed',outcome:'completed',actions:[]}],next_before:null}};
  if(action==='submit'){submits++;return {json:{}};}
 }});
 await expect(page.getByText('Retained answer',{exact:true})).toBeVisible();
 await expect(page.locator('#chat-error')).toContainText('This agent is unavailable. Choose an agent from the sidebar');
 await expect(page.getByRole('textbox',{name:'Message',exact:true})).toBeDisabled();
 await expect(page.getByRole('button',{name:'Send',exact:true})).toBeDisabled();
 expect(creates).toBe(0);expect(submits).toBe(0);expect(page.url()).toContain(conversation);
 await page.getByRole('button',{name:'Assistant',exact:true}).click();
 await expect(page.getByRole('textbox',{name:'Message',exact:true})).toBeEnabled();
 await expect(page.locator('#chat-error')).toBeHidden();expect(creates).toBe(1);expect(submits).toBe(0);
});

test('a bot refused during Send disables further writes and retains the unsent draft',async({page})=>{
 let available=true,writes=0,failing=[500,409];
 await start(page,{chat:(action)=>{
  if(action==='conversation_bot')return available?{json:{bot,bot_version:bot,name:'Assistant'}}:{status:404};
  if(action==='submit'&&failing.length)return {status:failing.shift()!};
  if(action==='submit'){available=false;writes++;return {status:404};}
 }});
 const input=page.getByRole('textbox',{name:'Message',exact:true});await input.fill('test');
 // A failed request says whether trying again can help.
 for(const text of ['Chat could not reach the service','This request could not be completed']){
  await page.getByRole('button',{name:'Send',exact:true}).click();
  await expect(page.locator('#chat-error')).toContainText(text);
  await expect(page.locator('#chat-error')).toContainText('Your saved history is retained.');
  await input.fill('test');
 }
 await page.getByRole('button',{name:'Send',exact:true}).click();
 await expect(page.locator('#chat-error')).toContainText('This agent is unavailable');
 await expect(input).toBeDisabled();await expect(input).toHaveValue('test');
 await expect(page.getByRole('region',{name:'Conversation',exact:true}).getByText('Answer 1',{exact:true})).toBeVisible();expect(writes).toBe(1);
 await expect(page.locator('#chat-error')).not.toContainText('Send the same text again');
});

function productPeopleFixture(canManageRoles=true){
 const data:any=bootstrap();data.shell.company_tabs=['overview','people'];
 const roles=[['member','Member'],['company_admin','Company administrator'],['security_admin','Security administrator'],['company_owner','Company owner'],['network_admin','Network administrator']];
 data.snapshots.company={company:'Fixture Company',viewer:'Alice Admin',email:'alice@example.test',role:canManageRoles?'Company owner':'Company administrator',teams:[],model:'Default',connectors:[],network:'None',computer_size:'Small',people:{
  can_manage_roles:canManageRoles,can_manage_sizes:true,
  role_capabilities:{company_admin:['Manage models and provider keys'],security_admin:['Manage security requirements'],member:[]},roles,invitations:true,
  rows:[{id:'alice',name:'Alice',email:'alice@example.test',role:'Member',roles:['member'],role_revision:4,status:'Active',status_value:'active',teams:[],editable:true,role_editable:canManageRoles,computer_size:''}],
  actions:{roles:canManageRoles?'/people/roles':'',invite:'/people/invite',status:'/people/status',size:'/people/size',default_size:'/company/size'},sizes:{default:'small',choices:[{value:'small',label:'Small'}],applies:'Next start.'}}};
 return data;
}

test('product role review shows resulting model capabilities',async({page})=>{
 await start(page,{data:productPeopleFixture(),hash:'#drawer=settings&tab=people'});
 await page.locator('#person-alice .company-person-summary').click();
 await page.getByLabel('Company administrator for Alice',{exact:true}).check();
 await page.getByRole('button',{name:'Review role changes'}).click();
 await expect(page.getByRole('region',{name:'Review roles for Alice'})).toContainText('Manage models and provider keys');
});

test('company administrator invites only ordinary members and has no role assignment controls',async({page})=>{
 await start(page,{data:productPeopleFixture(false),hash:'#drawer=settings&tab=people'});
 await page.locator('#person-alice .company-person-summary').click();await expect(page.getByRole('button',{name:'Review role changes'})).toHaveCount(0);
 await page.getByText('Invite a person',{exact:true}).click();await expect(page.getByLabel('Invitation role Member',{exact:true})).toBeChecked();
 await expect(page.getByLabel('Invitation role Company administrator',{exact:true})).toHaveCount(0);await expect(page.getByLabel('Invitation role Security administrator',{exact:true})).toHaveCount(0);
});

test('ADR 0178 #162: the room panel shows each bot\'s model and room turns of the day, and the instructions version', async ({page}) => {
  const {data, thread} = roomsFixture();
  data.snapshots.rooms.rooms[0].instructions = 'Answer in one line.';
  data.snapshots.rooms.rooms[0].instructions_version = 3;
  const base: any = thread([]);
  base.room.bots[0] = {...base.room.bots[0], model: 'gpt-5.5', turns_used: 12, turns_limit: 50};
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(base)}\n\n`}));
  await openRoom(page);
  await page.locator('#show-panel').click();
  await expect(page.locator('.room-bot-card .room-bot-usage')).toHaveText('gpt-5.5 · 12 of 50 room turns today');
  await expect(page.getByRole('region', {name: 'Room instructions'}).locator('h4')).toContainText('version 3');
});

test('ADR 0178 test 24: a deck in a file pane renders slides and shares them', async ({browser, page}) => {
  const {base} = timelineFixture();
  // A deck in a file pane shows slides, never an empty text file: the PDF that the bot showed
  // with it in the same turn, or else the computer's rendering while its file is the shown version.
  await page.close();
  const deck = {id: '40000000-0000-4000-8000-0000000000d1', name: 'deck.pptx', title: 'deck.pptx', size: 24, path: 'out/deck.pptx',
    created: base + 100, type: 'application/vnd.openxmlformats-officedocument.presentationml.presentation'};
  const pdf = {...deck, id: '40000000-0000-4000-8000-0000000000d2', name: 'deck.pdf', title: 'deck.pdf', path: 'out/deck.pdf', type: 'application/pdf'};
  // The PDF that the computer made from the shown deck names it, has no path, and has no card of its own.
  const {path: _unused, ...slidesBase} = pdf;
  const made = {...slidesBase, id: '40000000-0000-4000-8000-0000000000d3', of: deck.id};
  // The pane once opened after the page loaded, and said "Start your computer" while it was on.
  for (const [shown, changed, later] of [[[deck, pdf], false, false], [[deck], false, false], [[deck], true, false], [[deck], false, true],
    [[deck, made], false, false]] as const) {
    // Give each scenario its own page and context so the previous pane cannot reach these routes.
    const view = await browser.newPage();
    try {
      await view.addInitScript(() => Object.defineProperty(navigator, 'pdfViewerEnabled', {get: () => true}));
      const decks = [{message: '00000000-0000-4000-8000-0000000000d1', cursor: 1, run: '10000000-0000-4000-8000-0000000000d1', text: 'Make a deck',
        chunks: ['Done.'], state: 'completed', outcome: 'completed', started_at: base, finished_at: base + 120, actions: [], shown}];
      const calls = await vmFiles(view, {}, {observe: async body => ({json: {generation: 3, size: 24,
        sha256: createHash('sha256').update(changed ? 'A newer deck' : `Contents of ${body.path}`).digest('hex')}})});
      let releaseFiles!: () => void;
      const filesReady = new Promise<void>(resolve => { releaseFiles = resolve; });
      await start(view, {files: true, hash: `#conversation=${conversation}${later ? '' : '&pane=file%3Aout%2Fdeck.pptx'}`, chat: async action => {
        if (action === 'history_page' || action === 'shown_versions') await filesReady;
        if (action === 'history_page') return {json: {turns: decks, next_before: null}};
        if (action === 'shown_versions') return {json: [{...deck, message: decks[0].message}]};
      }});
      await view.route('https://app.test/chat/files', route => route.fulfill({contentType: 'application/octet-stream',
        ...([pdf.id, made.id].includes(route.request().postDataJSON().file) ? {headers: {'X-File-Type': pdf.type, 'X-File-Name': 'deck.pdf'}, body: '%PDF-1.4\n%%EOF'}
          : {headers: {'X-File-Type': deck.type, 'X-File-Name': 'deck.pptx'}, body: 'Contents of out/deck.pptx'})}));
      releaseFiles();
      if (later) {
        await expect(view.getByRole('button', {name: /^Computer: on/})).toBeVisible();
        await view.evaluate(() => { location.hash += '&pane=file%3Aout%2Fdeck.pptx'; });
      }
      const pane = view.getByRole('article', {name: 'Pane: out/deck.pptx'});
      const stored = shown.some(file => 'of' in file);
      await expect(pane).toContainText(changed ? 'The deck in your computer changed after the agent showed this version'
        : stored ? 'Slides that your computer made from this deck when the agent showed it'
        : shown.length > 1 ? 'Slides from the PDF that the agent showed with this deck' : 'Slides rendered as a PDF in your computer');
      if (stored) {
        await expect(view.getByRole('region', {name: 'File deck.pdf'})).toHaveCount(0);
        // Sharing the deck also sends its kept slides to the new share.
        await view.evaluate(() => (window as any).PlatformChatView.setPagesAllowed(false, false, false, true));
        const posted: string[] = [];
        await view.route('https://app.test/pages/published/api/publish-file', route => route.fulfill({json: {id: 'deck-share',
          visibility: 'company', link: 'https://app.test/#pane=page:deck-share'}}));
        await view.route('https://app.test/pages/published/api/deck-share/slides', route => {
          posted.push(route.request().postData() || ''); return route.fulfill({json: {pages: []}}); });
        const card = view.getByRole('region', {name: 'File deck.pptx'});
        await card.getByRole('button', {name: 'More actions'}).click();
        await view.getByRole('menu', {name: 'More actions for deck.pptx'}).getByRole('menuitem', {name: 'Share', exact: true}).click();
        await card.getByRole('group', {name: 'Share this file'}).getByRole('button', {name: 'Share file', exact: true}).click();
        await expect(card.getByRole('status').filter({hasText: 'Shared. Members of your company'})).toBeVisible();
        await expect.poll(() => posted).toEqual(['%PDF-1.4\n%%EOF']);
      }
      await expect(pane.locator('iframe.file-preview-pdf')).toHaveCount(changed ? 0 : 1);
      await expect(pane).not.toContainText('This file is empty');
      const renders = calls.filter(call => call.operation === 'render').map(call => call.body);
      // A pane opened later can ask again while the Files session settles; the computer keeps its renderings.
      if (later) expect(new Set(renders.map(body => JSON.stringify(body)))).toEqual(new Set([JSON.stringify({path: 'out/deck.pptx', generation: 3})]));
      else expect(renders).toEqual(shown.length > 1 || changed ? [] : [{path: 'out/deck.pptx', generation: 3}]);
    } finally {
      await view.close();
    }
  }
});

test('a room pane follows the window stream and recovers from refusal without interrupting chat', async ({page}) => {
  await page.clock.install();
  const {room, data} = roomsFixture();
  const opened: any[] = [];
  let refuse = false, roomText = 'Morning, team.';
  await start(page, {data, hash: `#conversation=${conversation}&pane=room%3A${room}`, chat: action => action === 'room_history' ? {status: refuse ? 404 : 200} : undefined});
  await page.route('https://app.test/chat/api/window_stream', route => {
    const body = route.request().postDataJSON();
    opened.push(body);
    if (refuse) return route.fulfill({status: 404, json: {}});
    const thread = {room: {id: room, name: 'TEST', members: [], bots: []}, pending: [],
      posts: [{id: 'p1', sequence: 0, author_kind: 'member', author: 'alice', author_name: 'Alice Admin', text: roomText, created: 1_800_000_000}]};
    return route.fulfill({contentType: 'text/event-stream', body:
      `data: ${JSON.stringify({key: 'conversation:' + conversation, data: {turns: [], next_before: null}})}\n\n`
      + `data: ${JSON.stringify({key: 'room:' + room, data: thread})}\n\n`});
  });
  const pages: string[] = [];
  await page.route('https://app.test/chat/api/stream_page', route => { pages.push('stream_page'); return route.fulfill({status: 503}); });
  const pane = page.getByRole('article', {name: 'Pane: TEST'});
  await expect(pane).toContainText('Morning, team.', {timeout: 15_000});
  expect(opened[0].subscriptions).toEqual([{conversation, limit: 50}, {room}]);
  // Closing the pane returns the chat to its page stream.
  const beforeClose = pages.length;
  await pane.getByRole('button', {name: 'Close the pane TEST'}).click();
  await expect(pane).toHaveCount(0);
  await expect.poll(() => pages.length, {timeout: 15_000}).toBeGreaterThan(beforeClose);
  // A room the edge refuses: the pane says so, and the chat keeps its own stream.
  refuse = true;
  const before = pages.length;
  await page.evaluate(room => { location.hash = location.hash + '&pane=room%3A' + room; }, room);
  await expect(page.getByRole('article', {name: 'Pane: TEST'})).toContainText('This room is not available to you.', {timeout: 15_000});
  await expect.poll(() => pages.length, {timeout: 15_000}).toBeGreaterThan(before);

  // Let the freshly opened pane recover through its own retry without a reload.
  const beforeRecovery = opened.length;
  roomText = 'Recovered room update';
  refuse = false;
  await runUntil(page, () => pane.getByText(roomText).isVisible(), 15_000);
  expect(opened.length).toBeGreaterThan(beforeRecovery);
  await expect(pane).not.toContainText('Retrying');
});

test('a refused room does not end a valid activity subscription', async ({page}) => {
  const {room, data} = roomsFixture();
  const opened: any[] = [];
  const feed = {schema: 1, at: Date.now() / 1000, window_seconds: 3600, step_seconds: 60,
    lost_after_seconds: 300, rules: {}, bots: []};
  await start(page, {data, hash: `#conversation=${conversation}&pane=room%3A${room}`,
    chat: action => action === 'room_history' ? {status: 404} : action === 'activity_state' ? {json: feed} : undefined});
  await page.route('https://app.test/chat/api/window_stream', route => {
    const subscriptions = route.request().postDataJSON().subscriptions;
    opened.push(subscriptions);
    if (subscriptions.some((s: any) => s.room) && subscriptions.some((s: any) => s.activity))
      return route.fulfill({status: 404});
    return route.fulfill({contentType: 'text/event-stream', body:
      `data: ${JSON.stringify({key: 'conversation:' + conversation, data: {turns: [], next_before: null}})}\n\n`
      + `data: ${JSON.stringify({key: 'activity', data: feed})}\n\n`});
  });
  await expect.poll(() => page.evaluate(() => typeof (window as any).platformWindowSubscribe)).toBe('function');
  // Observe the actual window subscription contract without a consumer that retries and hides an erroneous end.
  await page.evaluate(() => {
    const w = window as any;
    w.activityFrames = []; w.activityEnded = [];
    w.platformWindowSubscribe('activity', {activity: true}, (feed: unknown) => w.activityFrames.push(feed),
      new AbortController().signal).then(() => w.activityEnded.push('ended'), (e: Error) => w.activityEnded.push(e.message));
  });
  await expect.poll(() => opened.some(items => items.some((s: any) => s.activity) && items.some((s: any) => s.room)),
    {timeout: 15_000}).toBe(true);
  await expect.poll(() => page.evaluate(() => (window as any).activityFrames.length), {timeout: 15_000}).toBeGreaterThan(1);
  expect(await page.evaluate(() => (window as any).activityEnded)).toEqual([]);
  expect(opened.some(items => items.some((s: any) => s.activity) && !items.some((s: any) => s.room))).toBe(true);
});

test('a window publication refusal retains panes when their reads succeed', async ({page}) => {
  await page.clock.install();
  const {room, data} = roomsFixture();
  let opened = 0;
  await start(page, {data, hash: `#conversation=${conversation}&pane=room%3A${room}`,
    chat: action => action === 'room_history' ? {json: {}} : undefined});
  await page.route('https://app.test/chat/api/window_stream', route => {
    if (++opened <= 2) return route.fulfill({status: 404});
    return route.fulfill({contentType: 'text/event-stream', body:
      `data: ${JSON.stringify({key: 'room:' + room, data: {room: {id: room, name: 'TEST'}, pending: [],
        posts: [{id: 'p1', author_kind: 'member', author_name: 'Alice', text: 'Publication recovered', created: 1800000000}]}})}\n\n`});
  });
  const pane = page.getByRole('article', {name: 'Pane: TEST'});
  await runUntil(page, () => pane.getByText('Publication recovered').isVisible(), 15_000);
  expect(opened).toBeLessThan(10);
});

test('a persistently refused room stops retrying after the publication grace', async ({page}) => {
  await page.clock.install();
  const {room, data} = roomsFixture();
  let reads = 0;
  await start(page, {data, hash: `#conversation=${conversation}&pane=room%3A${room}`,
    chat: action => { if (action === 'room_history') { reads++; return {status: 404}; } }});
  await page.route('https://app.test/chat/api/window_stream', route => route.fulfill({status: 404}));
  await page.clock.runFor(2000);
  const pane = page.getByRole('article', {name: 'Pane: TEST'});
  await expect(pane).toContainText('Retrying', {timeout: 15_000});
  await page.clock.fastForward(61_000);
  await expect(pane.getByRole('status')).toHaveText('This room is not available to you.');
  const before = reads;
  await page.clock.fastForward(60_000);
  expect(reads).toBe(before);
});

test('an empty pane offers the activity view and the member’s rooms', async ({page}) => {
  const {room, data} = roomsFixture();
  data.shell.activity = true;
  await start(page, {data, hash: `#conversation=${conversation}&pane=empty`});
  const subscriptions: any[] = [];
  await page.route('https://app.test/chat/api/window_stream', route => {
    subscriptions.push(route.request().postDataJSON().subscriptions);
    return route.fulfill({status: 404, json: {}});
  });
  const pane = page.getByRole('article', {name: 'Pane: Empty pane'});
  await expect(pane.getByRole('combobox', {name: 'Show a room'})).toContainText('TEST');
  await pane.getByRole('button', {name: 'Activity'}).click();
  const activity = page.getByRole('article', {name: 'Pane: Activity'});
  await expect(activity).toBeVisible();
  await expect.poll(() => subscriptions.length, {timeout: 15_000}).toBeGreaterThan(0);
  expect(subscriptions[0]).toContainEqual({activity: true});
  expect(new URL(page.url()).hash).toContain('pane=activity');
});

test('a pane pops out to its own window and comes back when that window closes', async ({page}) => {
  await start(page, {hash: `#conversation=${conversation}&pane=steps`});
  // The second window is the browser's; here it is a stand-in whose closing the page notices.
  await page.evaluate(() => {
    const w = window as any;
    w.openedPane = {closed: false};
    w.open = (url: string) => { w.openedUrl = url; return w.openedPane; };
  });
  const pane = page.getByRole('article', {name: 'Pane: Tool Calls'});
  await pane.getByRole('button', {name: 'Pop out'}).click();
  const hash = decodeURIComponent(await page.evaluate(() => (window as any).openedUrl as string));
  expect(hash).toContain(`#conversation=${conversation}&pane=steps&popout=1`);
  await expect(pane).toHaveCount(0);
  // The popped-out pane leaves no empty column: the chat takes the width back.
  await expect(page.locator('#app')).not.toHaveClass(/\bsplit\b/);
  await page.evaluate(() => { (window as any).openedPane.closed = true; });
  await expect(page.getByRole('article', {name: 'Pane: Tool Calls'})).toBeVisible({timeout: 5000});
  await expect(page.locator('#app')).toHaveClass(/\bsplit\b/);
});

test('the desktop pane places the one desktop view over the pane', async ({page}) => {
  await start(page, {hash: `#conversation=${conversation}&pane=desktop`});
  const pane = page.getByRole('article', {name: 'Pane: Cloud computer'});
  const body = page.locator('.pane-desktop-place');
  await expect(body).toBeVisible();
  await expect(page.locator('#screen')).toHaveClass(/in-pane/);
  await expect(pane.locator('.pane-desktop-controls').getByRole('button', {name: 'Open desktop', exact: true})).toBeVisible();
  const [screen, place] = await Promise.all([page.locator('#screen').boundingBox(), body.boundingBox()]);
  expect(Math.abs(screen!.x - place!.x)).toBeLessThan(2);
  expect(Math.abs(screen!.width - place!.width)).toBeLessThan(2);
  // Opening the Agent settings modal keeps the split-pane desktop screen visible behind it.
  await page.locator('.agent-pill').click();
  await expect(page.locator('#agent-settings')).toBeVisible();
  await page.getByRole('tab', {name: 'Routines'}).click();
  await expect(page.locator('#chat-schedules')).toBeVisible();
  await expect(page.locator('#screen')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(pane.getByRole('button', {name: 'Pop out'})).toHaveCount(0);
  await page.getByRole('button', {name: 'Close the pane Cloud computer'}).click();
  await expect(page.locator('#screen')).not.toHaveClass(/in-pane/);
  // Open beside from the Computer panel reopens the desktop split pane.
  await page.locator('#computer-chip').click();
  await expect(page.locator('#panel #computer')).toBeVisible();
  await page.locator('#open-computer-beside').click();
  await expect(page.locator('#screen')).toHaveClass(/in-pane/);
});

test('a popped-out window shows only its pane, with a way back', async ({page}) => {
  await start(page, {hash: `#conversation=${conversation}&pane=steps&popout=1`});
  const pane = page.getByRole('article', {name: 'Pane: Tool Calls'});
  await expect(pane).toBeVisible();
  await expect(page.locator('#overview')).toBeHidden();
  await expect(page.locator('#navigation-rail')).toBeHidden();
  await expect(pane.getByRole('button', {name: 'Return to the page'})).toBeVisible();
  await expect(pane.getByRole('button', {name: 'Pop out'})).toHaveCount(0);
  const box = await pane.boundingBox();
  expect(box!.width).toBeGreaterThan((page.viewportSize()!.width) - 4);
});

test('an answer shows its steps, time, tokens and cost on one line; a failed run opens its steps', async ({page}) => {
  const done = '00000000-0000-4000-8000-0000000000b1', broken = '00000000-0000-4000-8000-0000000000b2';
  const runDone = '10000000-0000-4000-8000-0000000000b1', runBroken = '10000000-0000-4000-8000-0000000000b2';
  const step = {type: 'tool_call', round: 1, name: 'browser_navigate', origin: 'host-observed', text: '{"url":"https://example.com"}'};
  const reads: any[] = [];
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'history_page') return {json: {next_before: null, turns: [
      {message: done, cursor: 1, run: runDone, text: 'Check the site', chunks: ['It is up.'], state: 'completed', outcome: 'completed',
        actions: [step], started_at: 1_800_000_000, finished_at: 1_800_000_042},
      {message: broken, cursor: 2, run: runBroken, text: 'Check again', chunks: [], state: 'retired', outcome: 'incomplete',
        failure: {message: 'The run stopped.', code: 'host-failure'}, actions: [step, {...step, round: 2}],
        started_at: 1_800_000_100, finished_at: 1_800_000_190}]}};
    if (action === 'run_usage') {
      reads.push(body.runs);
      return {json: {schema: 1, runs: {[runDone]: {rounds: 2, input_tokens: 12000, output_tokens: 400, estimated_micro_usd: 2400, unpriced: false}}}};
    }
    return undefined;
  }});
  const first = page.locator('.chat-turn', {hasText: 'Check the site'});
  await expect(first.locator('.toolchips-header')).toHaveText('1 tool call');
  await expect(first.locator('.toolchips-header')).toHaveAttribute('aria-expanded', 'false');
  await expect(first.locator('.chat-turn-meta')).toContainText('42 s');
  const second = page.locator('.chat-turn', {hasText: 'Check again'});
  // A failed run's tool calls also start collapsed.
  await expect(second.locator('.toolchips-header')).toHaveAttribute('aria-expanded', 'false');
  await expect(second.locator('.toolchips-header')).toHaveText('2 tool calls');
  await expect(second.locator('.chat-turn-meta')).toContainText('1 min 30 s');
});

test('a running turn counts what it read by service, never as identifiers', async ({page}) => {
  await start(page, {hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {next_before: null, turns: [
    {message: '00000000-0000-4000-8000-0000000000c2', cursor: 1, run: '10000000-0000-4000-8000-0000000000c2', text: 'Check my inbox',
      chunks: [], state: 'admitted', outcome: 'incomplete', started_at: Date.now() / 1000,
      sources: ['mail:message/1a15e@history/1', 'mail:message/1a15f@history/2', 'drive:file/abc@version/3'],
      actions: [{type: 'tool_call', round: 1, name: 'connector.mail.read', origin: 'host-observed', text: '{}'}]}]}} : undefined});
  const turn = page.locator('.chat-turn', {hasText: 'Check my inbox'});
  await expect(turn.locator('.chat-live-read')).toBeHidden();
  await turn.locator('.chat-activity > summary').click();
  // docs/editions.md: the open edition counts items of each service.
  await expect(turn.locator('.chat-live-read')).toHaveText('Read · 2 mail items · 1 drive item');
  await expect(turn.locator('.chat-live-read')).not.toContainText('mail:message');
  // Collapsed, the running box shows only its state, time and step count.
  await turn.locator('.chat-activity > summary').click();
  expect(await turn.locator('.run-box').evaluate(box => (box as HTMLElement).innerText)).not.toContain('mail:message');
});

test('a running turn shows the step it is on, what it read and the tokens it wrote, with no clock', async ({page}) => {
  await page.clock.install({time: new Date('2026-10-18T12:00:00Z')});
  await page.clock.pauseAt(new Date('2026-10-18T12:00:30Z'));
  const started = Date.parse('2026-10-18T12:00:00Z') / 1000, run = '10000000-0000-4000-8000-0000000000c1';
  let written = 1234;
  await start(page, {hash: '#conversation=' + conversation, chat: action => action === 'history_page' ? {json: {next_before: null, turns: [
    {message: '00000000-0000-4000-8000-0000000000c1', cursor: 1, run, text: 'Summarize my mail',
      chunks: [], state: 'admitted', outcome: 'incomplete', started_at: started, sources: ['Example mail', 'Drive'],
      actions: [{type: 'tool_call', round: 1, name: 'connector.mail.search', origin: 'host-observed', text: '{}'}]}]}}
    : action === 'run_usage' ? {json: {schema: 1, runs: {[run]: {rounds: 2, input_tokens: 48000, output_tokens: written, estimated_micro_usd: 0, unpriced: false}}}}
    : undefined});
  const turn = page.locator('.chat-turn', {hasText: 'Summarize my mail'});
  // The owner (2026-11-17): the tokens the agent wrote in this turn show beside the bar and move as it works;
  // the input tokens, which hold the earlier turns sent again as context, do not count.
  await expect(turn.getByRole('progressbar', {name: 'Working'})).toBeVisible();
  await page.clock.runFor(500);
  await expect(turn.locator('.run-tokens')).toHaveText('1234 tokens');
  written = 15600;
  await page.clock.runFor(4100);
  await expect(turn.locator('.run-tokens')).toHaveText('15.6k tokens');
  // The bar sweeps once for each change and then stands still.
  await expect(turn.locator('.run-bar-sweep')).toHaveCSS('animation-iteration-count', '1');
  await expect(turn.locator('.run-status-text')).toContainText('Connector: mail search');
  await turn.locator('.chat-activity > summary').click();
  await expect(turn.locator('.chat-live-action')).toHaveCount(0);
  // The owner (2026-11-17): no elapsed time while it runs.
  await page.clock.runFor(5020);
  await expect(turn).not.toContainText(/\d+ s\b/);
  await expect(turn.locator('.chat-live-read')).toHaveText('Read · Example mail · Drive');
});

test('the composer line shows no sources or estimate', async ({page}) => {
  const data = bootstrap() as any;
  data.snapshots.connections = {selected: true, slots: null, history: [], providers: [
    {id: 'example', name: 'Example', kind: 'example', enabled: true, origin: '', operations: [], personal: true, connect: null,
      grants: [{id: 'g1', label: 'work', name: 'work', account: 'a@example.com', status: 'active', offered: true,
        rename: '', revoke: ''}]},
    {id: 'gitlab', name: 'GitLab', kind: 'mcp', enabled: true, origin: '', operations: [], personal: true, connect: null, grants: []}]};
  const runs = ['10000000-0000-4000-8000-0000000000e1', '10000000-0000-4000-8000-0000000000e2'];
  await start(page, {data, hash: '#conversation=' + conversation, chat: action => {
    if (action === 'history_page') return {json: {next_before: null, turns: runs.map((run, index) => ({
      message: `00000000-0000-4000-8000-0000000000e${index + 1}`, cursor: index + 1, run, text: 'Q' + index, chunks: ['A'],
      state: 'completed', outcome: 'completed', actions: []}))}};
    if (action === 'run_usage') return {json: {schema: 1, runs: {
      [runs[0]]: {rounds: 1, input_tokens: 1000, output_tokens: 100, estimated_micro_usd: 20000, unpriced: false},
      [runs[1]]: {rounds: 1, input_tokens: 1000, output_tokens: 100, estimated_micro_usd: 40000, unpriced: false}}}};
    return undefined;
  }});
  const line = page.getByLabel('Model and run details');
  // The owner (2026-11-02): no source pills, Change link or per-message estimate; the line speaks only from 80% of the cap.
  await expect(line.getByRole('listitem')).toHaveCount(0);
  await expect(line.getByRole('button', {name: 'Change'})).toHaveCount(0);
  await expect(line).not.toContainText('a message');
  expect(await line.evaluate(element => parseFloat(getComputedStyle(element).fontSize))).toBeLessThanOrEqual(12);
});

test('an answer whose usage is not recorded yet asks again a few seconds later', async ({page}) => {
  await page.clock.install({time: new Date('2026-10-18T12:00:00Z')});
  const run = '10000000-0000-4000-8000-0000000000f1';
  let reads = 0;
  // The page schedules its retry only when the first answer arrives, so the fake clock
  // must not move on before that response; the first line is the same with or without it.
  const firstUsage = page.waitForResponse(response => new URL(response.url()).pathname === '/chat/api/run_usage');
  await start(page, {hash: '#conversation=' + conversation, chat: action => {
    if (action === 'history_page') return {json: {next_before: null, turns: [{message: '00000000-0000-4000-8000-0000000000f1', cursor: 1,
      run, text: 'Quick one', chunks: ['Done.'], state: 'completed', outcome: 'completed',
      actions: [{type: 'tool_call', round: 1, name: 'connector.mail.read', origin: 'host-observed', text: '{}'}],
      started_at: 1_800_000_000, finished_at: 1_800_000_004}]}};
    if (action === 'run_usage') {
      reads++;
      return {json: {schema: 1, runs: reads === 1 ? {} : {[run]: {rounds: 1, input_tokens: 900, output_tokens: 100, estimated_micro_usd: 300, unpriced: false}}}};
    }
    return undefined;
  }});
  await page.clock.runFor(1000);
  await (await firstUsage).finished();
  await page.locator('.agent-float').getByRole('button', {name: 'Run details'}).click();
  const dialog = page.getByRole('dialog', {name: 'Run details'});
  await expect(dialog).not.toContainText('1000 tokens');
  await page.clock.runFor(6000);
  await expect(dialog).toContainText('1000 tokens');
  await expect(dialog).toContainText('$0.0003');
  expect(reads).toBe(2);
});

test('ADR 0145/0178: a room file previews only in its safe form, says when it changed, and a refused file is not shown', async ({page}) => {
  const {data, thread} = roomsFixture();
  const value: any = thread([]);
  value.posts.push({id: 'p2', sequence: 1, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', text: 'Made a page.',
    created: 1_800_000_100, files: ['page.html', 'gone.txt', 'old.md']});
  value.folder = {files: [
    {name: 'page.html', type: 'text/html', size: 80, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', updated: 1_800_000_100},
    {name: 'old.md', type: 'text/markdown', size: 9, author_kind: 'bot', author: 'rb1', author_name: 'Assistant', updated: 1_800_000_300}],
    bytes: 89, limit: 104857600, file_limit: 200};
  value.contexts = {};
  await start(page, {data: {...data, shell: {...data.shell, pages: true}}});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(value)}\n\n`}));
  const asked: any[] = [];
  await page.route('https://app.test/chat/files', route => {
    const body = route.request().postDataJSON(); asked.push(body);
    if (body.name === 'old.md') return route.fulfill({status: 404, body: ''});
    return route.fulfill({contentType: 'application/octet-stream', headers: {'X-File-Type': 'text/html', 'X-File-Name': 'page.html'},
      body: '<p id="x">Hello</p><script>parent.document.title="ran"</script><form><input></form>'});
  });
  await openRoom(page);
  const post = page.locator('.room-post.bot');
  await post.getByRole('button', {name: '📄 page.html'}).click();
  // Owner, 2026-11-13: an HTML file with scripts runs at once in a room too, in the run frame,
  // whose opaque origin cannot reach the room page.
  const frame = post.locator('iframe.file-preview-frame');
  await expect(frame).toHaveAttribute('sandbox', 'allow-scripts');
  await expect(frame).toHaveAttribute('src', '/files/run-frame/');
  await expect(post).toContainText('This page runs with no network access, but it can still send its data to another address.');
  expect(await page.title()).not.toBe('ran');
  expect(asked[0]).toEqual({room: '50000000-0000-4000-8000-000000000001', name: 'page.html', post: 'p2'});
  // A name no longer in the folder asks nothing.
  await post.getByRole('button', {name: '📄 gone.txt'}).click();
  await expect(post).toContainText('gone.txt is no longer in the room folder.');
  // A file changed after the post says so; one the edge refuses is not shown.
  await post.getByRole('button', {name: '📄 old.md'}).click();
  await expect(post).toContainText('The folder copy changed after this post.');
  await expect(post).toContainText('This file is no longer in the room.');
  expect(asked.map(item => item.name)).toEqual(['page.html', 'old.md']);
});

test('New room modal keeps chat visible underneath and restores focus on Escape and backdrop close', async ({page}) => {
  const {data} = roomsFixture();
  data.snapshots.rooms.visibilities = [
    {value: 'company', label: 'Anyone in the company may join'},
    {value: 'invitation', label: 'Invitation only'},
  ];
  await start(page, {data});
  await showRooms(page);
  const trigger = page.locator('.rail-rooms-head button[aria-label="New room"]');
  await trigger.click();
  const modal = page.locator('#room-create-modal');
  await expect(modal).toBeVisible();
  await expect(modal).toHaveAttribute('role', 'dialog');
  await expect(modal).toHaveAttribute('aria-modal', 'true');
  await expect(page.locator('#room-name')).toBeFocused();
  // Chat remains visible underneath; body.room-open is not added.
  expect(await page.evaluate(() => document.body.classList.contains('room-open'))).toBe(false);
  await expect(page.locator('#bots')).toBeVisible();
  await expect(page.locator('#chat-composer')).toBeVisible();
  await expect(page.locator('#new-room')).toHaveAttribute('aria-pressed', 'true');
  // Escape closes and restores focus to the visible New room button.
  await page.keyboard.press('Escape');
  await expect(modal).toHaveCount(0);
  await expect(page.locator('#new-room')).toHaveAttribute('aria-pressed', 'false');
  await expect(trigger).toBeFocused();
  // Backdrop click closes and restores focus to #new-room.
  await trigger.click();
  await expect(modal).toBeVisible();
  const backdrop = page.locator('.room-create-backdrop');
  const box = await backdrop.boundingBox();
  expect(box).toBeTruthy();
  await page.mouse.click(box!.x + 12, box!.y + 12);
  await expect(modal).toHaveCount(0);
  await expect(trigger).toBeFocused();
});

test('New room modal submits visibility and instructions and opens the created room', async ({page}) => {
  const {data} = roomsFixture();
  data.snapshots.rooms.visibilities = [
    {value: 'company', label: 'Anyone in the company may join'},
    {value: 'invitation', label: 'Invitation only'},
  ];
  const submitted: Record<string, string>[] = [];
  const createdId = '50000000-0000-4000-8000-000000000999';
  await start(page, {data});
  await page.route('**/r/create', async route => {
    const params = new URLSearchParams(route.request().postData() || '');
    submitted.push({
      name: params.get('name') || '',
      visibility: params.get('visibility') || '',
      instructions: params.get('instructions') || '',
    });
    const nextSnapshot = structuredClone(data.snapshots.rooms);
    nextSnapshot.rooms.push({
      id: createdId, name: params.get('name') || '', visibility: params.get('visibility') || 'company',
      created_by: 'Alice Admin', joined: true,
      members: [{handle: 'alice', name: 'Alice Admin', removable: false}],
      bots: [], instructions: params.get('instructions') || '', instructions_version: 0,
      can_edit_instructions: true, is_creator: true, members_edit_instructions: false,
    });
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({notice: 'Room created.', snapshot: nextSnapshot})});
  });
  await showRooms(page);
  await page.locator('.rail-rooms-head button[aria-label="New room"]').click();
  const modal = page.locator('#room-create-modal');
  await expect(modal).toBeVisible();
  await expect(page.locator('.room-create-submit')).toBeDisabled();
  await page.locator('#room-name').fill('Launch planning');
  await modal.getByLabel(/Invitation only/).check();
  await page.locator('#room-instructions').fill('Keep updates concise.');
  await expect(page.locator('.room-create-submit')).toBeEnabled();
  await page.locator('.room-create-submit').click();
  await expect(modal).toHaveCount(0);
  expect(submitted).toEqual([{name: 'Launch planning', visibility: 'invitation', instructions: 'Keep updates concise.'}]);
  await expect(page.locator('#chat-bot-line')).toHaveText('Launch planning');
  await expect(page.locator(`[data-room="${createdId}"]`)).toHaveAttribute('aria-pressed', 'true');
});

test('New room modal shows server errors inline and preserves user input', async ({page}) => {
  const {data} = roomsFixture();
  data.snapshots.rooms.visibilities = [
    {value: 'company', label: 'Anyone in the company may join'},
    {value: 'invitation', label: 'Invitation only'},
  ];
  await start(page, {data});
  await page.route('**/r/create', async route => {
    await route.fulfill({status: 400, contentType: 'application/json', body: JSON.stringify({error: 'A room with that name already exists.'})});
  });
  await showRooms(page);
  await page.locator('.rail-rooms-head button[aria-label="New room"]').click();
  const modal = page.locator('#room-create-modal');
  await page.locator('#room-name').fill('TEST');
  await modal.getByLabel(/Invitation only/).check();
  await page.locator('#room-instructions').fill('Existing instructions');
  await page.locator('.room-create-submit').click();
  await expect(modal.getByRole('alert')).toHaveText('A room with that name already exists.');
  await expect(page.locator('#room-name')).toHaveValue('TEST');
  await expect(modal.getByLabel(/Invitation only/)).toBeChecked();
  await expect(page.locator('#room-instructions')).toHaveValue('Existing instructions');
});

test('New room modal renders as a full-screen phone sheet with 44px targets and 16px inputs', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  const {data} = roomsFixture();
  data.snapshots.rooms.visibilities = [
    {value: 'company', label: 'Anyone in the company may join'},
    {value: 'invitation', label: 'Invitation only'},
  ];
  await start(page, {data});
  await page.locator('#open-navigation').click();
  await showRooms(page);
  await page.locator('#new-room').click();
  const modal = page.locator('#room-create-modal');
  await expect(modal).toBeVisible();
  expect(await page.evaluate(() => (document.getElementById('mobile-navigation') as HTMLDialogElement | null)?.open ?? false)).toBe(false);
  expect(await page.evaluate(() => Boolean(document.getElementById('room-create-modal')?.contains(document.elementFromPoint(195, 422))))).toBe(true);
  const metrics = await page.evaluate(() => {
    const el = document.getElementById('room-create-modal')!;
    const rect = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    const close = el.querySelector('.room-create-close')!.getBoundingClientRect();
    const submit = el.querySelector('.room-create-submit')!.getBoundingClientRect();
    const nameFs = parseFloat(getComputedStyle(document.getElementById('room-name')!).fontSize);
    const instFs = parseFloat(getComputedStyle(document.getElementById('room-instructions')!).fontSize);
    return {
      width: Math.round(rect.width),
      height: Math.round(rect.height),
      radius: cs.borderRadius,
      closeW: Math.round(close.width),
      closeH: Math.round(close.height),
      submitH: Math.round(submit.height),
      nameFs,
      instFs,
    };
  });
  expect(metrics.width).toBe(390);
  expect(metrics.height).toBe(844);
  expect(metrics.radius).toBe('0px');
  expect(metrics.closeW).toBeGreaterThanOrEqual(44);
  expect(metrics.closeH).toBeGreaterThanOrEqual(44);
  expect(metrics.submitH).toBeGreaterThanOrEqual(44);
  expect(metrics.nameFs).toBeGreaterThanOrEqual(16);
  expect(metrics.instFs).toBeGreaterThanOrEqual(16);
});

test('top-right chat button replaces reset-bot-context and toggles Agent settings', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  await start(page, {hash: '#conversation=' + conversation});
  await expect(page.locator('#reset-bot-context')).toHaveCount(0);
  const button = page.locator('#chat-agent-settings');
  await expect(button).toBeVisible();
  await expect(button).toHaveAttribute('aria-label', 'Agent settings');
  await expect(button).toHaveAttribute('aria-expanded', 'false');
  await expect(button).toHaveAttribute('aria-controls', 'agent-settings');
  await button.click();
  const modal = page.locator('#agent-settings');
  await expect(modal).toBeVisible();
  await expect(button).toHaveAttribute('aria-expanded', 'true');
  // Escape closes and restores focus to #chat-agent-settings.
  await page.keyboard.press('Escape');
  await expect(modal).toBeHidden();
  await expect(button).toHaveAttribute('aria-expanded', 'false');
  await expect(button).toBeFocused();
  // Clicking again toggles open and closed.
  await button.click();
  await expect(modal).toBeVisible();
  await button.evaluate(el => (el as HTMLButtonElement).click());
  await expect(modal).toBeHidden();
});

test('bot sidebar menu opens Routines and Skills directly and Agent settings starts a new conversation', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const other = '22222222-2222-4222-8222-222222222222';
  const resets: string[] = [];
  let openedBot = bot;
  await start(page, {chat: (action, body) => {
    if (action === 'bots') return {json: [
      {id: bot, name: 'General Assistant', default: true},
      {id: other, name: 'Research', instructions: 'Check sources'},
    ]};
    if (action === 'ensure' && body?.bot) openedBot = body.bot;
    if (action === 'conversation_bot') return {json: {bot: openedBot, bot_version: openedBot, name: openedBot === bot ? 'General Assistant' : 'Research'}};
    if (action === 'create') { resets.push(String((body as {bot?: string})?.bot || '')); return {json: conversation}; }
    return undefined;
  }});
  await expect(page.locator(`#bot-list [data-bot="${bot}"]`)).toHaveAttribute('aria-pressed', 'true');
  // Clicking Routines on a non-current agent selects it and opens the Routines tab directly.
  await page.getByRole('button', {name: 'Actions for Research', exact: true}).click();
  await expect(page.getByRole('menu', {name: 'Actions for Research'}).getByRole('menuitem')).toHaveText([
    'Edit agent', 'Routines', 'Skills', 'Move up', 'Delete agent…',
  ]);
  await page.getByRole('menuitem', {name: 'Routines', exact: true}).click();
  await expect(page.locator('#agent-settings')).toBeVisible();
  await expect(page.locator('#agent-tab-routines')).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator(`#bot-list [data-bot="${other}"]`)).toHaveAttribute('aria-pressed', 'true');
  await page.keyboard.press('Escape');
  await expect(page.locator('#agent-settings')).toBeHidden();
  // Clicking Skills on the current agent opens the Skills tab directly.
  await page.getByRole('button', {name: 'Actions for Research', exact: true}).click();
  await page.getByRole('menuitem', {name: 'Skills', exact: true}).click();
  await expect(page.locator('#agent-settings')).toBeVisible();
  await expect(page.locator('#agent-tab-skills')).toHaveAttribute('aria-selected', 'true');
  // Switching to Edit agent exposes Conversation -> New conversation and resets after confirming.
  await page.locator('#edit-bot-tab').click();
  const conv = page.locator('#chat-bot-edit .bot-conversation-section');
  await expect(conv).toBeVisible();
  await conv.getByRole('button', {name: 'New conversation', exact: true}).click();
  await conv.getByRole('button', {name: 'Start new conversation', exact: true}).click();
  await expect.poll(() => resets.length).toBe(1);
});

test('Room settings modal opens from Room settings, hides right sidebar, restores focus, and adapts to phone', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const {data, thread} = roomsFixture();
  await start(page, {data});
  await page.route('https://app.test/chat/api/room_stream', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(thread([]))}\n\n`}));
  await openRoom(page);
  await expect(page.locator('#panel')).toBeHidden();
  const trigger = page.locator('#show-panel');
  await expect(trigger).toHaveAccessibleName('Room settings');
  // Desktop room view collapses the phantom right-panel column so #show-panel sits near the right edge and #room-composer is centered.
  const viewport = page.viewportSize()!;
  const mainBox = (await page.locator('main#overview').boundingBox())!;
  const showBox = (await trigger.boundingBox())!;
  expect(viewport.width - (showBox.x + showBox.width)).toBeLessThanOrEqual(40);
  const composerBox = (await page.locator('#room-composer').boundingBox())!;
  expect(Math.abs((composerBox.x + composerBox.width / 2) - (mainBox.x + mainBox.width / 2))).toBeLessThanOrEqual(4);
  await trigger.click();
  const modal = page.locator('#room-settings-modal');
  await expect(modal).toBeVisible();
  await expect(modal).toHaveAttribute('role', 'dialog');
  await expect(modal).toHaveAttribute('aria-modal', 'true');
  // Escape closes and restores focus.
  await page.keyboard.press('Escape');
  await expect(modal).toHaveCount(0);
  await expect(trigger).toBeFocused();
  // Backdrop click closes and restores focus.
  await trigger.click();
  await expect(modal).toBeVisible();
  const backdrop = page.locator('.room-settings-backdrop');
  const box = (await backdrop.boundingBox())!;
  await page.mouse.click(box.x + 12, box.y + 12);
  await expect(modal).toHaveCount(0);
  await expect(trigger).toBeFocused();
  // Clicking room name in header also opens modal.
  await page.locator('#chat-bot-line').click();
  await expect(modal).toBeVisible();
  // Phone 390x844 renders as full-screen sheet with 44px close button.
  await page.setViewportSize({width: 390, height: 844});
  const phone = await page.evaluate(() => {
    const el = document.getElementById('room-settings-modal')!;
    const rect = el.getBoundingClientRect();
    const close = el.querySelector('.room-settings-close')!.getBoundingClientRect();
    return {w: Math.round(rect.width), h: Math.round(rect.height), r: getComputedStyle(el).borderRadius, cw: Math.round(close.width), ch: Math.round(close.height)};
  });
  expect(phone).toEqual({w: 390, h: 844, r: '0px', cw: 44, ch: 44});
});

test('RoomAvatar builds composite tiles from agents and people up to 4', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const {data} = roomsFixture();
  const base = data.snapshots.rooms.rooms[0];
  data.snapshots.rooms.rooms = [
    {...base, id: '50000000-0000-4000-8000-000000000010', name: 'Empty Room', members: [], bots: []},
    {...base, id: '50000000-0000-4000-8000-000000000011', name: 'Solo Room', members: [{handle: 'alice', name: 'Alice Admin'}], bots: []},
    {...base, id: '50000000-0000-4000-8000-000000000012', name: 'Pair Room', members: [{handle: 'alice', name: 'Alice Admin'}],
      bots: [{id: 'rb1', owner_name: 'Alice Admin', invited_by: 'Alice Admin', state: 'accepted', bot, mine: true, profile: [], profile_version: 1}]},
    {...base, id: '50000000-0000-4000-8000-000000000013', name: 'Trio Room', members: [{handle: 'alice', name: 'Alice Admin'}, {handle: 'bob', name: 'Bob Builder'}],
      bots: [{id: 'rb1', owner_name: 'Alice Admin', invited_by: 'Alice Admin', state: 'accepted', bot, mine: true, profile: [], profile_version: 1}]},
    {...base, id: '50000000-0000-4000-8000-000000000014', name: 'Quad Room',
      members: [{handle: 'alice', name: 'Alice Admin'}, {handle: 'bob', name: 'Bob Builder'}, {handle: 'carol', name: 'Carol Chen'}],
      bots: [
        {id: 'rb1', owner_name: 'Alice Admin', invited_by: 'Alice Admin', state: 'accepted', bot, mine: true, profile: [], profile_version: 1},
        {id: 'rb2', owner_name: 'Bob Builder', invited_by: 'Bob Builder', state: 'accepted', bot: '80000000-0000-4000-8000-000000000001', mine: false, profile: [], profile_version: 1},
      ]},
  ];
  await start(page, {data});
  await showRooms(page);
  await expect(page.locator('#room-list .bot-item', {hasText: 'Empty Room'}).locator('.room-avatar')).toHaveText('ER');
  await expect(page.locator('#room-list .bot-item', {hasText: 'Solo Room'}).locator('.room-avatar-tile')).toHaveCount(1);
  await expect(page.locator('#room-list .bot-item', {hasText: 'Pair Room'}).locator('.room-avatar-tile')).toHaveCount(2);
  await expect(page.locator('#room-list .bot-item', {hasText: 'Trio Room'}).locator('.room-avatar-tile')).toHaveCount(3);
  await expect(page.locator('#room-list .bot-item', {hasText: 'Quad Room'}).locator('.room-avatar-tile')).toHaveCount(4);
  // Header avatar shows composite tiles when room is open (no '#' pseudo-element).
  await page.locator('#room-list [data-room="50000000-0000-4000-8000-000000000013"]').click();
  await expect(page.locator('#chat-bot-avatar .room-avatar-tile')).toHaveCount(3);
  expect(await page.evaluate(() => getComputedStyle(document.getElementById('chat-bot-avatar')!, '::after').content)).toBe('none');
});
