import {test, expect, Page as BrowserPage} from '@playwright/test';
import {readFileSync} from 'node:fs';
import {register} from '../src/slots';
import {type Turn} from '../src/history';
import {CONTINUE_TEXT} from '../src/text';
import {bundle, script, turn, shell, harness, island, openRow, companyShell, offered} from './harness/chat-shell';
const liveTurn = (cursor: number): Turn => ({...turn(cursor), state: 'admitted', outcome: 'incomplete'});

test('a live answer reveals new words gradually and a finished one appears at once', async ({page}) => {
  await shell(page);
  const live = {...turn(1), state: 'admitted', outcome: 'incomplete', chunks: ['First words.']};
  await page.evaluate(turns => {
    const w = window as any;
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {
      actions: {retry: () => {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}}, loadOlder: async () => {},
    });
    w.view.update('one', turns, false);
  }, [live]);
  const answer = page.locator('.chat-answer');
  await expect(answer).toHaveText('First words.');  // text present on mount is not replayed
  const added = ' ' + Array.from({length: 40}, (_, i) => `word${i}`).join(' ');
  const lengths: number[] = await page.evaluate(async ({turn, added}) => {
    const w = window as any, seen: number[] = [];
    w.view.update('one', [{...turn, chunks: [...turn.chunks, added]}], false);
    const end = performance.now() + 700;
    while (performance.now() < end) {
      seen.push(document.querySelector('.chat-answer')!.textContent!.length);
      await new Promise(r => requestAnimationFrame(r));
    }
    return seen;
  }, {turn: live, added});
  const full = 'First words.'.length + added.length;
  expect(lengths.some(length => length > 'First words.'.length && length < full)).toBe(true);
  expect(lengths.at(-1)).toBe(full);
  // A background tab runs no animation frame, and the words still appear.
  await page.evaluate(({turn, added}) => {
    window.requestAnimationFrame = () => 0;
    (window as any).view.update('one', [{...turn, chunks: [...turn.chunks, added, ' hidden tail']}], false);
  }, {turn: live, added});
  await expect(page.locator('.chat-answer')).toContainText('hidden tail');
  // A finished turn's text is painted whole.
  await page.evaluate(next => (window as any).view.update('one', [next], false),
    {...turn(2), chunks: ['Done ' + 'and dusted '.repeat(30)]});
  await expect(page.locator('.chat-answer')).toHaveText(('Done ' + 'and dusted '.repeat(30)).trim());
});


test('reduced motion shows a live answer without the reveal', async ({page}) => {
  await page.emulateMedia({reducedMotion: 'reduce'});
  await shell(page);
  const live = {...turn(1), state: 'admitted', outcome: 'incomplete', chunks: ['Start.']};
  const first: string = await page.evaluate(async turn => {
    const w = window as any;
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {
      actions: {retry: () => {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}}, loadOlder: async () => {},
    });
    w.view.update('one', [turn], false);
    await new Promise(r => requestAnimationFrame(r));
    w.view.update('one', [{...turn, chunks: ['Start.', ' ' + 'more '.repeat(50)]}], false);
    await new Promise(r => requestAnimationFrame(r));
    return document.querySelector('.chat-answer')!.textContent!;
  }, live);
  const words = (text: string) => text.split(/\s+/).filter(Boolean);
  expect(words(first)).toEqual(words('Start. ' + 'more '.repeat(50)));
});

test('a turn its time or round limit ended is shown paused and Continue sends the continuation', async ({page}) => {
  // ADR 0131.
  await shell(page);
  const timed = {...turn(1), stopped: 'time', chunks: ['Two of three sections are done.']};
  // An answer from the final round that the correction limit forced is not shown as plain Completed.
  const corrected = {...turn(6), stopped: 'corrections', chunks: ['The fetched value is 42.']};
  const limited = {...turn(2), outcome: 'round_limit', chunks: ['Partial findings.']};
  const unanswered = {...turn(3), outcome: 'incomplete', state: 'retired', chunks: [],
    failure: {code: 'turn-time-limit', message: 'The turn reached its time limit before finishing.'}};
  const other = {...turn(4), outcome: 'incomplete', state: 'retired', chunks: [],
    failure: {code: 'provider-response-invalid', message: 'The model provider returned an unsupported or incomplete response.'}};
  await page.evaluate(turns => {
    const w = window as any;
    w.sent = [];
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {
      actions: {retry: (text: string) => w.sent.push(text), queue: async () => {}, cancel: async () => {}, feedback: async () => {}},
      loadOlder: async () => {},
    });
    w.view.update('one', turns, false);
  }, [timed, limited, unanswered, other, corrected]);
  const turns = page.locator('.chat-turn');
  await expect(turns.nth(0).locator('.chat-turn-status')).toHaveText('Paused at the time limit · Continue picks up where it stopped.');
  await expect(turns.nth(0).locator('.chat-answer')).toHaveText('Two of three sections are done.');
  await expect(turns.nth(1).locator('.chat-turn-status')).toContainText('the agent reached its step limit');
  await expect(turns.nth(1).locator('.chat-answer')).toHaveText('Partial findings.');
  await expect(turns.nth(2).locator('.chat-turn-status')).toHaveText('Paused at the time limit · no answer yet. Continue picks up where it stopped.');
  await expect(turns.nth(3).locator('.chat-turn-status')).toHaveText('Not answered · send it again to retry.');
  await expect(turns.nth(4).locator('.chat-turn-status')).toHaveText('Paused at the correction limit · the agent answered '
    + 'from the steps it had already taken. Check the answer; Continue picks up where it stopped.');
  await expect(turns.nth(4).locator('.chat-answer')).toHaveText('The fetched value is 42.');
  for (const index of [0, 1, 2, 4]) {
    await expect(turns.nth(index).getByRole('button', {name: 'Retry'})).toHaveCount(0);
    await turns.nth(index).getByRole('button', {name: 'Continue'}).click();
  }
  await expect(turns.nth(3).getByRole('button', {name: 'Continue'})).toHaveCount(0);
  await turns.nth(3).getByRole('button', {name: 'Retry'}).click();
  expect(await page.evaluate(() => (window as any).sent)).toEqual([CONTINUE_TEXT, CONTINUE_TEXT, CONTINUE_TEXT, CONTINUE_TEXT, 'Question 4']);
});


test('thousands of rows stay bounded; scrolling and updates retain the desktop', async ({page}) => {
  await island(page);
  await expect(page.getByText('Question 3000', {exact: false})).toBeInViewport();
  expect(await page.locator('.chat-turn').count()).toBeLessThan(30);
  await page.waitForTimeout(200); // Initial dynamic row measurements must settle.
  await page.locator('.history-scroll').evaluate(el => { el.scrollTop = 100000; });
  await page.waitForTimeout(200);
  await expect(page.getByRole('button', {name: 'Jump to latest'})).toBeVisible();
  // Styled as a circular elevated surface button, unlike a plain unstyled button.
  await page.addStyleTag({content: script('appearance.css')});
  expect(await page.getByRole('button', {name: 'Jump to latest'}).evaluate(element => {
    const probe = document.createElement('i');
    probe.style.color = 'var(--surface)'; element.append(probe);
    const surface = getComputedStyle(probe).color; probe.remove();
    const plain = document.createElement('button'); element.parentElement!.append(plain);
    const other = getComputedStyle(plain).backgroundColor; plain.remove();
    return getComputedStyle(element).backgroundColor === surface && surface !== other
      && parseFloat(getComputedStyle(element).borderRadius) >= 999;
  })).toBe(true);
  const before = await page.locator('.history-scroll').evaluate(el => el.scrollTop);
  await page.evaluate(next => { const w = window as any; w.turns.push(next); w.view.update('one', [...w.turns], false); }, turn(3001));
  await expect.poll(() => page.locator('.history-scroll').evaluate(el => el.scrollTop)).toBeCloseTo(before, 0);
  expect(await page.evaluate(() => (window as any).frame === document.querySelector('#desktop-frame'))).toBe(true);
  await page.getByRole('button', {name: 'Jump to latest'}).click();
  await expect(page.getByText('Question 3001', {exact: false})).toBeInViewport();
});

test('prepend preserves visible message and pixel position', async ({page}) => {
  await island(page, 100);
  await expect(page.getByText('Question 100', {exact: false})).toBeVisible();
  await page.locator('.history-scroll').evaluate(el => { el.scrollTop = 1500; });
  await page.waitForTimeout(200);
  const anchor = await page.locator('.chat-turn').evaluateAll(nodes => {
    const visible = nodes.find(n => n.getBoundingClientRect().top >= 60)!;
    return {run: (visible as HTMLElement).dataset.run, y: visible.getBoundingClientRect().top};
  });
  await page.evaluate(() => {
    const w = window as any;
    const older = Array.from({length: 50}, (_, i) => ({message: `older-${i}`, cursor: i - 50, run: `older-${i}`, text: `Older ${i}`, chunks: ['Earlier answer']}));
    w.view.update('one', [...older, ...w.turns], false);
  });
  await expect.poll(async () => (await page.locator(`[data-run="${anchor.run}"]`).boundingBox())?.y).toBeCloseTo(anchor.y, 0);
});

test('React desktop controls present recovery, active shortcuts and a phone panel without replacing the viewer', async ({page}) => {
  await page.setViewportSize({width: 375, height: 812});
  await shell(page);
  await page.evaluate(() => {
    const app = document.querySelector('#app')!; app.classList.add('panel-shown');
    const panel = document.querySelector('.panel')!;
    panel.innerHTML = '<div class="panel-top"><button id="collapse-panel">Close computer</button></div><div class="screen"><iframe id="desktop-frame" src="about:blank"></iframe></div><div id="desktop-controls-view"></div>';
    const w = window as any; w.desktopFrame = document.querySelector('#desktop-frame'); w.desktopEvents = [];
    w.desktopControls = w.PlatformChatView.mountDesktopControls(document.querySelector('#desktop-controls-view'), {
      caption: 'Finance Watch’s screen', status: 'Computer off', note: 'Open it when you need the desktop.', error: '', phase: 'off',
      canOpen: true, canWatch: false, canHide: false, botAvailable: false,
      canTake: false, canUse: false, shortcuts: false,
    }, {open: () => w.desktopEvents.push('open'), watch: () => w.desktopEvents.push('watch'),
      hide: () => w.desktopEvents.push('hide'),
      take: () => w.desktopEvents.push('take'), use: () => w.desktopEvents.push('use'),
      release: () => w.desktopEvents.push('release'),
      shortcut: (name: string) => w.desktopEvents.push(name)});
  });
  await expect(page.getByRole('status')).toHaveText('Computer off');
  await expect(page.locator('#screen-caption')).toHaveText('Finance Watch’s screen');
  await page.getByRole('button', {name: 'Open desktop'}).click();
  await page.evaluate(() => (window as any).desktopControls.update({status: 'Computer busy', phase: 'busy', canOpen: true}));
  await expect(page.getByRole('button', {name: 'Try again', exact: true})).toBeVisible();
  await page.evaluate(() => (window as any).desktopControls.update({status: 'Unavailable', error: 'Desktop access is unavailable.', phase: 'failed', canOpen: true}));
  await expect(page.getByRole('button', {name: 'Try opening again'})).toBeVisible();
  await expect(page.locator('#desktop-status')).toHaveText('Unavailable');
  await expect(page.locator('.desktop-controls')).toHaveAttribute('data-phase', 'failed');
  await page.evaluate(() => (window as any).desktopControls.update({status: 'You have control', error: '', phase: 'ready', canOpen: false, shortcuts: true}));
  await page.getByRole('button', {name: 'Browser'}).click();
  // ADR 0110 amendment 2026-10-02: Send no longer hands the computer over, so
  // the member releases it explicitly when the bot needs the browser.
  await page.getByRole('button', {name: 'Release computer'}).click();
  await page.evaluate(() => (window as any).desktopControls.update({status: 'Watching the agent', phase: 'watching', botAvailable: true, canTake: true, canHide: true}));
  await page.getByRole('button', {name: 'Take control'}).click();
  await page.evaluate(() => (window as any).desktopControls.update({canTake: false, canUse: true}));
  await page.getByRole('button', {name: 'Use computer'}).click();
  await page.getByRole('button', {name: 'Hide view'}).click();
  expect(await page.evaluate(() => (window as any).desktopEvents)).toEqual(['open', 'browser', 'release', 'take', 'use', 'hide']);
  expect(await page.evaluate(() => (window as any).desktopFrame === document.querySelector('#desktop-frame'))).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await expect(page.locator('.panel')).toBeVisible();
});

for(const code of [403,503])test(`desktop controller explains failed startup HTTP ${code} and offers retry`, async ({page}) => {
  await shell(page);
  let holdAuth = code === 503;
  let releaseAuth: () => void = () => {};
  let released = 0;
  await page.route('https://chat.test/desktop/api/release', route => { released++; return route.fulfill({json: {released: true}}); });
  await page.route('https://chat.test/desktop/authorize', async route => {
    if (holdAuth) {
      await new Promise<void>(resolve => { releaseAuth = resolve; });
      holdAuth = false;
    }
    await route.fulfill({status: code, contentType: 'application/json', body: '{}'});
  });
  await page.evaluate(() => {
    const panel = document.querySelector('.panel')!;
    panel.innerHTML = `<div id="screen" class="screen"><div id="desktop-placeholder"></div><iframe id="desktop-frame" hidden></iframe></div>
      <div id="desktop-controls-view"><p><span id="desktop-status">Computer off</span></p><div id="desktop-shortcuts" hidden></div>
      <button id="connect-desktop">Open desktop</button><button id="watch-bot" hidden>Watch agent</button>
      <p id="desktop-note">Open it when needed.</p><p id="desktop-error" hidden></p></div>`;
  });
  await page.addScriptTag({content: harness('home.js')});
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform-desktop-caption', {detail: 'Research Analyst’s screen'})));
  await expect(page.locator('#screen-caption')).toHaveText('Research Analyst’s screen');
  if (code === 503) {
    await page.getByRole('button', {name: 'Open desktop'}).click();
    await expect(page.locator('#cancel-desktop')).toBeVisible();
    await page.locator('#cancel-desktop').click();
    releaseAuth();
    await expect(page.locator('#connect-desktop')).toBeEnabled();
    expect(released).toBe(0);
  }
  await page.getByRole('button', {name: 'Open desktop'}).click();
  await expect(page.getByRole('status')).toHaveText('Unavailable');
  await expect(page.getByRole('alert')).toContainText(code === 403 ? 'Computer access was refused.' : 'could not be started or reached.');
  await expect(page.getByRole('alert')).not.toContainText('HTTP');
  await expect(page.getByRole('alert')).toContainText(code===403?'sign in again':'could not be started or reached');
  await expect(page.getByRole('button', {name: 'Try opening again'})).toBeEnabled();
});

test('bot watch opens once the turn uses the browser and Take control waits for the exact run', async ({page}) => {
  await page.clock.install();
  await shell(page);
  const run = '10000000-0000-4000-8000-000000000099';
  const claims: unknown[] = [];
  await page.route('https://chat.test/desktop/authorize', route => route.fulfill({json: {csrf: 'csrf', eligibility_pending: false}}));
  const conversation = '00000000-0000-4000-8000-000000000123';
  let named = false;
  await page.route('https://chat.test/desktop/api/watch', route => route.fulfill({json: {
    state: 'available', generation: 3, run, ...(named ? {conversation} : {})}}));
  await page.route('https://chat.test/desktop/api/take-control', async route => {
    claims.push(route.request().postDataJSON());
    await route.fulfill({json: {state: claims.length === 1 ? 'pending' : 'ready'}});
  });
  await page.route('https://chat.test/desktop/api/ticket', route => route.fulfill({json: {expires_in: 20}}));
  await page.route('https://chat.test/desktop/frame/', route => route.fulfill({contentType: 'text/html', body: '<!doctype html><title>Desktop frame</title>'}));
  await page.evaluate(() => {
    document.querySelector('.panel')!.innerHTML = `<div id="screen" class="screen"><div id="desktop-placeholder"></div>
      <iframe id="desktop-frame" hidden></iframe></div><div id="desktop-controls-view"><button id="connect-desktop">Open desktop</button></div>`;
  });
  // The turn that holds the computer belongs to Law Firm Watch. The member looks at that agent first,
  // then switches to another one after the lookup; the pane once kept the first answer.
  await page.evaluate(id => {
    (window as any).shownAgent = 'law-firm-watch';
    (window as any).PlatformChatView.setAgentLookup(async (asked: string) => asked === id
      ? {name: 'Law Firm Watch', current: () => (window as any).shownAgent === 'law-firm-watch'} : null);
  }, conversation);
  await page.addScriptTag({content: harness('home.js')});
  // GUI sweep: a computer woken by a plain chat turn keeps earlier turns' screen; it is not shown by itself.
  await expect(page.locator('#desktop-note')).toContainText('Its screen opens here when the agent uses its browser');
  const namedWatch = page.waitForResponse(async response => response.url() === 'https://chat.test/desktop/api/watch'
    && (await response.json()).conversation === conversation);
  named = true;
  await page.clock.runFor(3500);
  await namedWatch;
  await expect(page.locator('#desktop-note')).toContainText('Its screen opens here when the agent uses its browser');
  await page.evaluate(() => { (window as any).shownAgent = 'another-agent'; });
  await page.clock.runFor(3500);
  await expect(page.locator('#desktop-note')).toHaveText('Law Firm Watch is working on this computer. Take control stops its turn.');
  await page.evaluate(() => (window as any).PlatformChatView.setAgentLookup(null));
  await expect(page.locator('#desktop-frame')).toBeHidden();
  await expect(page.getByRole('button', {name: 'Watch agent'})).toBeVisible();
  await page.evaluate(() => document.dispatchEvent(new CustomEvent('platform-turn-activity', {detail: ['browser']})));
  await expect(page.locator('#desktop-frame')).toBeVisible();
  await expect(page.getByRole('button', {name: 'Release computer'})).toHaveCount(0);
  await page.clock.runFor(3500);
  await expect(page.getByRole('status')).toHaveText('Agent is working; the screen may stay still');
  await expect(page.locator('#desktop-note')).toContainText('Law Firm Watch is working on this computer. Take control stops its turn');
  // The first choice only warns; the second stops that agent's turn.
  await page.getByRole('button', {name: 'Take control'}).click();
  await expect(page.locator('#desktop-note')).toContainText('Take control stops the turn of Law Firm Watch, a different agent.');
  expect(claims).toEqual([]);
  await page.getByRole('button', {name: 'Take control'}).click();
  await expect.poll(() => claims.length).toBe(2);
  expect(claims).toEqual([{run}, {run}]);
  await expect(page.getByRole('status')).toHaveText('Connecting display…');
});

test('another login watches the interactive desktop and explicitly moves control here', async ({page}) => {
  await shell(page);
  const tickets: unknown[] = [];
  await page.route('https://chat.test/desktop/authorize', route => route.fulfill({json: {csrf: 'csrf', eligibility_pending: false}}));
  await page.route('https://chat.test/desktop/api/watch', route => route.fulfill({json: {
    state: 'available', generation: 4, run: null, mode: 'interactive'}}));
  await page.route('https://chat.test/desktop/api/ticket', route => {
    tickets.push(route.request().postDataJSON());
    return route.fulfill({json: {expires_in: 20}});
  });
  await page.route('https://chat.test/desktop/frame/', route => route.fulfill({contentType: 'text/html', body: '<!doctype html><title>Desktop frame</title>'}));
  await page.evaluate(() => {
    document.querySelector('.panel')!.innerHTML = `<div id="screen" class="screen"><div id="desktop-placeholder"></div>
      <iframe id="desktop-frame" hidden></iframe></div><div id="desktop-controls-view"></div>`;
  });
  await page.addScriptTag({content: harness('home.js')});
  await expect(page.locator('#desktop-frame')).toBeVisible();
  await expect(page.getByRole('status')).toHaveText('Your other browser controls the computer');
  await page.getByRole('button', {name: 'Use computer'}).click();
  await expect.poll(() => tickets.length).toBe(1);
  expect(tickets).toEqual([{takeover: true}]);
  // Cancel aborts a connecting desktop and releases its ticket cleanly.
  let released = 0;
  await page.route('https://chat.test/desktop/api/release', route => { released++; return route.fulfill({json: {released: true}}); });
  await expect(page.locator('#cancel-desktop')).toBeVisible();
  await page.locator('#cancel-desktop').click();
  await expect.poll(() => released).toBe(1);
  await expect(page.locator('#desktop-frame')).toBeHidden();
  await expect(page.locator('#cancel-desktop')).toHaveCount(0);
});

test('desktop card clears its watch note when the computer is idle', async ({page}) => {
  await shell(page);
  let running = true;
  await page.route('https://chat.test/desktop/authorize', route => route.fulfill({json: {csrf: 'csrf'}}));
  await page.route('https://chat.test/desktop/api/watch', route => route.fulfill({json: {
    state: running ? 'available' : 'idle', generation: running ? 4 : null,
    run: null, mode: running ? 'interactive' : null}}));
  await page.route('https://chat.test/desktop/frame/', route => route.fulfill({contentType: 'text/html', body: '<!doctype html><title>Desktop frame</title>'}));
  await page.evaluate(() => {
    document.querySelector('.panel')!.innerHTML = `<div id="screen" class="screen"><div id="desktop-placeholder"></div>
      <iframe id="desktop-frame" hidden></iframe></div><div id="desktop-controls-view"></div>`;
  });
  await page.addScriptTag({content: harness('home.js')});
  await expect(page.locator('#desktop-note')).toContainText('Watching only');
  running = false;
  await expect(page.getByRole('status')).toHaveText('No desktop connected here');
  await expect(page.locator('#desktop-note')).toBeHidden();
});

test('375px layout and keyboard-sized viewport leave composer reachable', async ({page}) => {
  await page.setViewportSize({width: 375, height: 700}); await island(page, 30);
  await page.locator('#chat-text').focus();
  await page.setViewportSize({width: 375, height: 360});
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await expect.poll(async () => {const box = await page.locator('#send-chat').boundingBox(); return box!.y + box!.height;}).toBeLessThanOrEqual(360);
  expect((await page.locator('#send-chat').boundingBox())!.height).toBeGreaterThanOrEqual(44);

});

test('controller uses bounded APIs and submits once', async ({page}) => {
  await shell(page);
  let submissions = 0, steers: Record<string, unknown>[] = [];
  let steerResult = {steered: true, message: turn(2).message, sequence: 0};
  const runningTurn: Turn = {...turn(2), state: 'admitted', outcome: 'incomplete', chunks: ['Working…']};
  let turns: Turn[] = [turn(1)];
  const conversation = '20000000-0000-4000-8000-000000000001';
  let failNextHistory = false;
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    const body = route.request().postDataJSON();
    if (action === 'history' || action === 'stream') throw new Error('Unbounded history requested');
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'create') result = conversation;
    if (action === 'conversation_bot') result = {bot: null, bot_version: null, name: null};
    if (action === 'history_page') {
      if (failNextHistory) return route.fulfill({status: 500});
      expect(body.limit).toBe(50); result = {turns, next_before: null};
    }
    if (action === 'submit') {
      submissions++;
      if (submissions === 1) turns = [turn(1), runningTurn];
      await new Promise(r => setTimeout(r, 100));
      result = {run: turn(2).run, message: turn(2).message, generation: 1};
    }
    if (action === 'steer') {
      steers.push(body);
      if (steerResult.steered) failNextHistory = true;
      result = steerResult;
    }
    if (action === 'stream_page') return route.fulfill({status: 503});
    await route.fulfill({json: result});
  });
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message));
  await page.addScriptTag({content: harness('chat.js')});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  await page.locator('#chat-text').fill('Hello');
  await page.evaluate(() => { const f = document.querySelector('#chat-form') as HTMLFormElement; f.requestSubmit(); f.requestSubmit(); });
  await expect.poll(() => submissions).toBe(1);
  await expect(page.locator('#chat-text')).toHaveValue('');
  // Sending while a turn is admitted steers that turn and renders the note optimistically near the bottom; when finished, moves to the top bubble; if it just finished, falls back to submit.
  await expect(page.locator('#stop-chat')).toBeVisible();
  await page.locator('#chat-text').fill('Focus on staging');
  await expect(page.locator('#send-chat')).toHaveAttribute('title', 'Send follow-up');
  await page.locator('#chat-text').press('Enter');
  await expect.poll(() => steers.length).toBe(1);
  expect(steers[0].text).toBe('Focus on staging');
  await expect(page.locator('.log-row.bot.said .chat-turn-steering')).toHaveText('Focus on staging');
  await expect(page.locator('.chat-turn-steering-label')).toHaveCount(0);
  await expect(page.locator('.log-row.you.said .chat-turn-steering')).toHaveCount(0);
  failNextHistory = false;
  steerResult = {steered: false, message: '', sequence: 0};
  turns = [turn(1), {...runningTurn, state: 'completed', outcome: 'completed', steering: [{sequence: 0, text: 'Focus on staging'}]}, turn(3)];
  await page.locator('#chat-text').fill('Follow up after finish');
  await page.locator('#chat-text').press('Enter');
  await expect.poll(() => steers.length).toBe(2);
  await expect.poll(() => submissions).toBe(2);
  await expect(page.locator('.log-row.you.said .chat-turn-steering')).toHaveText('Focus on staging');
  await expect(page.locator('.chat-turn-steering-label')).toHaveCount(0);
  await expect(page.locator('.log-row.bot.said .chat-turn-steering')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('a stalled conversation stream reconciles a retired turn without resubmitting it', async ({page}) => {
  await page.clock.install();
  await shell(page);
  const conversation = '20000000-0000-4000-8000-000000000001';
  let current: Turn[] = [{...turn(1), state: 'admitted', outcome: 'incomplete', chunks: []}];
  let submissions = 0, historyReads = 0;
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    if (action === 'stream_page') return route.fulfill({status: 503});
    if (action === 'submit') submissions++;
    if (action === 'history_page') historyReads++;
    const result = action === 'authorize' ? {csrf: 'csrf'} : action === 'create' ? conversation
      : action === 'history_page' ? {turns: current, next_before: null} : action === 'conversation_bot' ? {bot: null, bot_version: null, name: null} : [];
    await route.fulfill({json: result});
  });
  await page.evaluate(turns => {
    const observed = window as typeof window & {testStream: {turns: Turn[]; heartbeat: boolean; aborts: number; interruptions: number;
      since: string; dead: boolean; bodies: Record<string, unknown>[]; fail: () => void}};
    observed.testStream = {turns, heartbeat: true, aborts: 0, interruptions: 0, since: '', dead: false, bodies: [], fail: () => {}};
    new MutationObserver(() => {
      if (document.querySelector('#chat-status')?.textContent?.includes('Connection interrupted'))
        observed.testStream.interruptions++;
    }).observe(document.querySelector('#chat-status')!, {childList: true, subtree: true, characterData: true});
    const fetch = window.fetch.bind(window);
    window.fetch = (input, init) => {
      if (!String(input).endsWith('/chat/api/stream_page')) return fetch(input, init);
      const encoder = new TextEncoder();
      observed.testStream.bodies.push(JSON.parse(String(init?.body)));
      const body = new ReadableStream({start(controller) {
        if (observed.testStream.dead) return controller.error(new TypeError('Failed to fetch'));
        controller.enqueue(encoder.encode('data: ' + JSON.stringify({turns: observed.testStream.turns, next_before: null}) + '\n\n'
          + (observed.testStream.since ? ': since ' + observed.testStream.since + '\n\n' : '')));
        const timer = setInterval(() => {
          if (observed.testStream.heartbeat) controller.enqueue(encoder.encode(': current\n\n'));
        }, 3000);
        init?.signal?.addEventListener('abort', () => {
          clearInterval(timer); observed.testStream.aborts++;
          controller.error(init.signal!.reason);
        }, {once: true});
        observed.testStream.fail = () => { clearInterval(timer); controller.error(new TypeError('Failed to fetch')); };
      }});
      return Promise.resolve(new Response(body, {headers: {'Content-Type': 'text/event-stream'}}));
    };
  }, current);
  await page.addScriptTag({content: harness('chat.js')});
  await expect(page.getByRole('progressbar', {name: 'Working'})).toHaveCount(1);
  // A periodic history refresh must not cancel a stream whose heartbeats still arrive.
  for (let second = 0; second < 60; second++) await page.clock.runFor(1000);
  await expect.poll(() => historyReads).toBeGreaterThan(1);
  expect(await page.evaluate(() => (window as any).testStream.aborts)).toBe(0);
  await expect(page.locator('#chat-status')).not.toContainText('Connection interrupted');
  // Once heartbeats stop, recovery still catches a missed terminal state without a submit.
  current = [{...turn(1), state: 'retired', chunks: ['Recovered answer']}];
  await page.evaluate(turns => {
    const state = (window as any).testStream; state.heartbeat = false; state.turns = turns;
  }, current);
  await page.clock.runFor(17_000);
  await expect(page.getByText('Recovered answer')).toBeVisible();
  expect(await page.evaluate(() => (window as any).testStream.aborts)).toBe(1);
  await expect(page.locator('#chat-status')).not.toContainText('Connection interrupted');
  expect(await page.evaluate(() => (window as any).testStream.interruptions)).toBe(0);
  expect(submissions).toBe(0);
  // A proxy drops a stream that was delivering; the page reconnects quietly
  // and then proves its last full read with the edge's token.
  await page.evaluate(() => { const state = (window as any).testStream; state.since = 'resume-token-0000000000001'; state.heartbeat = true; state.fail(); });
  await page.clock.runFor(2000);
  await page.evaluate(() => (window as any).testStream.fail());
  await page.clock.runFor(2000);
  const bodies = await page.evaluate(() => (window as any).testStream.bodies as Record<string, unknown>[]);
  expect(bodies.at(-2)?.since).toBeUndefined();
  expect(bodies.at(-1)).toMatchObject({limit: 50, since: 'resume-token-0000000000001'});
  expect(await page.evaluate(() => (window as any).testStream.interruptions)).toBe(0);
  // A stream that fails again before any byte is news.
  await page.evaluate(() => { const state = (window as any).testStream; state.dead = true; state.fail(); });
  await page.clock.runFor(2000);
  await expect(page.locator('#chat-status')).toContainText('Connection interrupted');
});

test('reset context stays with the same bot and open tabs follow remote resets', async ({page}) => {
  await shell(page);
  const oldConversation = '20000000-0000-4000-8000-000000000001';
  const newConversation = '20000000-0000-4000-8000-000000000002';
  const remote = '20000000-0000-4000-8000-000000000003';
  const delayed = '20000000-0000-4000-8000-000000000004';
  const chosen = '20000000-0000-4000-8000-000000000005';
  let holdActive = false, releaseActive: (() => void) | undefined;
  const bot = '30000000-0000-4000-8000-000000000001';
  const creates: unknown[] = [];
  let current = oldConversation;
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    const body = route.request().postDataJSON();
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'conversations') result = [{conversation: current, bot, turns: current === oldConversation ? 1 : 0, updated: null, title: ''}];
    if (action === 'active') {
      result = [{conversation: current, bot}];
      if (holdActive) {holdActive = false; await new Promise<void>(resolve => {releaseActive = resolve;});}
    }
    if (action === 'create') {creates.push(body); current = newConversation; result = newConversation;}
    if (action === 'conversation_bot') result = {bot, bot_version: bot, name: 'Assistant'};
    if (action === 'bots') result = [{id: bot, name: 'Assistant', default: true}];
    if (action === 'history_page') result = {turns: body.conversation === oldConversation
      ? [turn(1), {...turn(2), origin: 'schedule', outcome: 'completed',
        chunks: ['[SILENT]', 'The export failed.'], set_aside: 1}] : [], next_before: null};
    if (action === 'schedules') result = [];
    if (action === 'stream_page') return route.fulfill({status: body.conversation === current ? 503 : 404});
    await route.fulfill({json: result});
  });
  await page.addScriptTag({content: harness('chat.js')});
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  // ADR 0313 amendment: the agent list's preview never shows the marker that a routine's report replaced.
  await expect.poll(() => page.evaluate(id => localStorage.getItem('ap.preview.' + id), bot)).toBe('The export failed.');
  // A draft's files stay with the conversation they were attached in.
  await page.locator('#chat-form input[type=file]').setInputFiles({name: 'quote.md', mimeType: 'text/markdown', buffer: Buffer.from('quote')});
  await expect(page.getByLabel('Attached files')).toContainText('quote.md');
  await page.locator('#chat-text').fill('Unsent to the first conversation');
  await page.getByRole('button', {name: 'New conversation (reset context)'}).click();
  await expect(page.getByText('This chat will be archived.', {exact: false})).toBeVisible();
  await page.getByRole('button', {name: 'Start new conversation'}).click();
  await expect(page.locator('#chat-history')).toHaveAttribute('data-conversation', newConversation);
  await expect(page.getByText('Question 1', {exact: true})).toHaveCount(0);
  await expect(page.getByLabel('Attached files')).toHaveCount(0);
  await expect(page.locator('#chat-text')).toHaveValue('');
  expect(creates).toEqual([{bot, previous: oldConversation}]);
  // The page clears the bot's preview after the swap it just showed, so read
  // that store when it settles rather than on the first paint.
  await expect.poll(() => page.evaluate(id => localStorage.getItem('ap.preview.' + id), bot)).toBe('');
  // A reset on another device refuses the old stream. Recover immediately,
  // before the 30-second active-context poll, without creating another chat.
  await page.locator('#chat-form input[type=file]').setInputFiles({name: 'other.md', mimeType: 'text/markdown', buffer: Buffer.from('other')});
  await expect(page.getByLabel('Attached files')).toContainText('other.md');
  current = remote;
  await expect(page.locator('#chat-history')).toHaveAttribute('data-conversation', remote, {timeout: 10000});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await expect(page.getByLabel('Attached files')).toHaveCount(0);  // a move to another conversation leaves the file behind
  expect(creates).toEqual([{bot, previous: oldConversation}]);
  // A delayed recovery must not override a newer explicit navigation.
  current = delayed; holdActive = true;
  await expect.poll(() => !!releaseActive, {timeout: 10000}).toBe(true);
  current = chosen;
  await page.evaluate(id => {location.hash = 'conversation=' + id;}, chosen);
  await expect(page.locator('#chat-history')).toHaveAttribute('data-conversation', chosen);
  const recovered = page.waitForResponse(response => response.url().endsWith('/active')
    && response.request().postDataJSON() && response.status() === 200);
  releaseActive!(); await recovered;
  await expect(page.locator('#chat-text')).toBeEnabled();
  await expect(page.locator('#chat-history')).toHaveAttribute('data-conversation', chosen);
  // The unsent text of the first conversation comes back with it.
  current = oldConversation;
  await page.evaluate(id => {location.hash = 'conversation=' + id;}, oldConversation);
  await expect(page.locator('#chat-history')).toHaveAttribute('data-conversation', oldConversation);
  await expect(page.locator('#chat-text')).toHaveValue('Unsent to the first conversation');
});

test('a superseded conversation read cannot render into the newly opened conversation', async ({page}) => {
  await shell(page);
  const oldId = '20000000-0000-4000-8000-000000000001', newId = '20000000-0000-4000-8000-000000000002';
  const bot = '30000000-0000-4000-8000-000000000001';
  let current = oldId;
  let release!: () => void;
  const hold = new Promise<void>(resolve => {release = resolve;});
  let oldRead = false;
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'conversations') result = [{conversation: current, bot, turns: 1, updated: null, title: ''}];
    if (action === 'active') result = [{conversation: current, bot}];
    if (action === 'conversation_bot') result = {bot, bot_version: bot, name: 'Assistant'};
    if (action === 'history_page') {
      const old = route.request().postDataJSON().conversation === oldId;
      if (old) {oldRead = true; await hold;}
      result = {turns: [turn(old ? 1 : 2)], next_before: null};
    }
    if (action === 'stream_page') return route.fulfill({status: 503});
    return route.fulfill({json: result});
  });
  await page.addScriptTag({content: harness('chat.js')});
  await expect.poll(() => oldRead).toBe(true);
  current = newId;
  await page.evaluate(id => { location.hash = 'conversation=' + id; }, newId);
  await expect(page.getByText('Question 2', {exact: true})).toBeVisible();
  release();
  await page.waitForTimeout(100);
  await expect(page.getByText('Question 1', {exact: true})).toHaveCount(0);
  await expect(page.locator('#chat-history')).toHaveAttribute('data-conversation', newId);
});

test('a bot check that fails for a moment is tried again and gives the composer back', async ({page}) => {
  // One failed conversation_bot read disabled the composer until a reload.
  await shell(page);
  const id = '20000000-0000-4000-8000-000000000001', bot = '30000000-0000-4000-8000-000000000001';
  let checks = 0;
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'conversations') result = [{conversation: id, bot, turns: 1, updated: null, title: ''}];
    if (action === 'active') result = [{conversation: id, bot}];
    if (action === 'bots') result = [{id: bot, name: 'Assistant', default: true}];
    if (action === 'history_page') result = {turns: [turn(1)], next_before: null};
    if (action === 'conversation_bot' && ++checks === 1) return route.fulfill({status: 502, json: {error: 'Bad gateway'}});
    if (action === 'conversation_bot') result = {bot, bot_version: bot, name: 'Assistant'};
    if (action === 'stream_page') return route.fulfill({status: 503});
    await route.fulfill({json: result});
  });
  await page.addScriptTag({content: harness('chat.js')});
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  await expect(page.getByText(/could not be checked\. Trying again/)).toBeVisible();
  await expect(page.locator('#chat-text')).toBeDisabled();
  await expect(page.locator('#chat-text')).toBeEnabled();
  await expect(page.getByText(/could not be checked/)).toBeHidden();
  expect(checks).toBe(2);
});

test('revocation while reconnecting clears the conversation and disables submission', async ({page}) => {
  await shell(page);
  let authorization = 0;
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    if (action === 'authorize') {
      authorization++;
      return authorization === 1 ? route.fulfill({json: {csrf: 'csrf'}}) : route.fulfill({status: 401});
    }
    if (action === 'stream_page') return route.fulfill({status: 403});
    if (action === 'create') return route.fulfill({json: '20000000-0000-4000-8000-000000000001'});
    if (action === 'history_page') return route.fulfill({json: {turns: [turn(1)], next_before: null}});
    return route.fulfill({json: []});
  });
  await page.addScriptTag({content: harness('chat.js')});
  await expect(page.locator('#chat-status')).toHaveText('Signed out');
  await expect(page.locator('.chat-turn')).toHaveCount(0);
  await expect(page.locator('#send-chat')).toBeDisabled();
  await expect(page.locator('#chat-text')).toBeDisabled();
});


async function navigation(page: BrowserPage) {
  await page.setViewportSize({width: 375, height: 700});
  await shell(page);
  await page.evaluate(() => {
    const rail = document.querySelector('.rail')!;
    rail.id = 'navigation-rail';
    rail.innerHTML = `<div class="rail-top"><button id="close-navigation" class="icon mobile-navigation-control" aria-label="Close navigation">×</button><button id="new-bot">Add an agent</button></div>
      <label class="search"><input id="bot-search" type="search" aria-label="Search agents"></label><ul id="bot-list" class="bot-list"></ul>
      <div class="rail-bottom"><button id="plugins-button" class="rail-link">Connections</button><button id="account-button" class="rail-link">Account</button></div>`;
    document.querySelector('.chat-head')!.insertAdjacentHTML('afterbegin', '<button id="open-navigation" class="icon mobile-navigation-control" aria-label="Open navigation" aria-controls="mobile-navigation" aria-expanded="false" aria-haspopup="dialog">☰</button>');
    document.body.insertAdjacentHTML('beforeend', `<dialog id="mobile-navigation" aria-label="Navigation"></dialog>
      <div id="connectors" class="drawer" hidden><button data-close aria-label="Close connections">×</button><button class="secondary">Connection control</button></div>
      <div id="account" class="drawer" hidden><button data-close aria-label="Close account">×</button><button class="secondary">Account control</button></div>
      <div id="scrim" class="scrim" hidden></div><button id="connect-desktop" disabled hidden></button><button id="watch-bot" hidden></button><div id="desktop-shortcuts"></div>`);
    (window as any).originalRail = rail;
    (window as any).originalFrame = document.querySelector('#desktop-frame');
  });
  await page.addScriptTag({content: harness('home.js')});
}

test('mobile navigation traps focus, dismisses, and restores the same rail on resize', async ({page}) => {
  await navigation(page);
  const opener = page.getByRole('button', {name: 'Open navigation'});
  await opener.click();
  await expect(page.getByRole('dialog', {name: 'Navigation'})).toBeVisible();
  await expect(page.getByRole('button', {name: 'Close navigation'})).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await expect(page.getByRole('button', {name: 'Account', exact: true})).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(page.getByRole('button', {name: 'Close navigation'})).toBeFocused();
  await page.getByRole('searchbox', {name: 'Search agents'}).fill('remember this search');
  await page.keyboard.press('Escape');
  await expect(opener).toBeFocused();
  await expect(opener).toHaveAttribute('aria-expanded', 'false');
  await opener.click();
  await expect(page.getByRole('searchbox', {name: 'Search agents'})).toHaveValue('remember this search');
  await page.mouse.click(370, 100);
  await expect(page.getByRole('dialog')).not.toBeVisible();
  await opener.click();
  await page.setViewportSize({width: 1280, height: 800});
  await expect(page.locator('#app > #navigation-rail')).toBeVisible();
  expect(await page.evaluate(() => (window as any).originalRail === document.querySelector('#navigation-rail'))).toBe(true);
  expect(await page.evaluate(() => (window as any).originalFrame === document.querySelector('#desktop-frame'))).toBe(true);
  await expect(page.getByRole('dialog')).not.toBeVisible();
});

test('phone navigation reaches Connections and account and returns focus', async ({page}) => {
  await navigation(page);
  for (const [label, drawer, close] of [['Connections', 'connectors', 'Close connections'], ['Account', 'account', 'Close account']]) {
    await page.getByRole('button', {name: 'Open navigation'}).click();
    await page.getByRole('button', {name: label, exact: true}).click();
    await expect(page.getByRole('dialog')).not.toBeVisible();
    await expect(page.locator('#' + drawer)).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
    await page.getByRole('button', {name: close}).click();
    await expect(page.getByRole('button', {name: 'Open navigation'})).toBeFocused();
  }
});

test('the harness page mounts the bundled VM recovery and keeps one command across uncertain replies', async ({page}) => {
  await shell(page);
  const sent: any[] = [];
  await page.route('https://chat.test/workspace/recover', route => {
    sent.push(route.request().postDataJSON());
    if (sent.length === 1) return route.fulfill({json: {status: 'in_progress', mode: 'repair', command: sent[0].command}});
    return route.fulfill({json: {status: 'completed', mode: 'repair', command: sent[0].command}});
  });
  await page.evaluate(() => document.body.insertAdjacentHTML('beforeend', `<section id="vm-recovery" data-url="/workspace/recover" data-member="member-1" aria-labelledby="vm-recovery-title">
    <p class="eyebrow" id="vm-recovery-title">YOUR COMPUTER</p><div class="desktop-actions"><button class="secondary" type="button" disabled>Repair system</button>
    <button class="secondary" type="button" disabled>Reset computer</button></div><p class="muted small" role="status"></p></section>`));
  await page.addScriptTag({content: harness('home.js')});
  const section = page.locator('#vm-recovery');
  await section.getByRole('button', {name: 'Repair system'}).click();
  await expect(section).toContainText('keeps your verified home files');
  await page.locator('#vm-recovery-confirm').fill('REPAIR');
  await section.getByRole('button', {name: 'Repair system'}).last().click();
  await expect(section.getByRole('status')).toHaveText('We’re still checking whether it finished. Choose Retry; it won’t repeat the work.');
  await section.getByRole('button', {name: 'Retry same request'}).click();
  await expect(section.getByRole('status')).toContainText('System repair completed.');
  expect(sent).toHaveLength(2);
  expect(sent[0]).toEqual(sent[1]);
  expect(sent[0]).toMatchObject({mode: 'repair', confirmation: 'REPAIR'});
  expect(await page.locator('[id="vm-recovery"]').count()).toBe(1);
});

test('phone bot switching reopens both saved conversations without creating replacements', async ({page}) => {
  await navigation(page);
  const a = '20000000-0000-4000-8000-000000000001', b = '20000000-0000-4000-8000-000000000002';
  const botA = '30000000-0000-4000-8000-000000000001', botB = '30000000-0000-4000-8000-000000000002';
  let creates = 0;
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message));
  await page.evaluate(a => { location.hash = 'conversation=' + a; }, a);
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    const data = route.request().postDataJSON();
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'conversations') result = [
      {conversation: a, bot: botA, turns: 1, updated: null, title: ''},
      {conversation: b, bot: botB, turns: 1, updated: null, title: ''}];
    if (action === 'active') result = [{conversation: a, bot: botA}, {conversation: b, bot: botB}];
    if (action === 'create') {creates++; result = a;}
    if (action === 'bots') result = [{id: botA, name: 'Alpha', default: true}, {id: botB, name: 'Beta', default: true}];
    if (action === 'conversation_bot') result = {bot: data.conversation === a ? botA : botB, name: data.conversation === a ? 'Alpha' : 'Beta'};
    if (action === 'history_page') result = {turns: [turn(data.conversation === a ? 1 : 2)], next_before: null};
    if (action === 'stream_page') return route.fulfill({status: 503});
    return route.fulfill({json: result});
  });
  await page.addScriptTag({content: harness('chat.js')});
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  await page.getByRole('button', {name: 'Open navigation'}).click();
  await page.keyboard.press('Escape');
  // ADR 0178: a phone shows bottom tabs, not the rail; the navigation sheet holds every bot.
  for (const width of [320, 375, 700]) {
    await page.setViewportSize({width, height: 700});
    await page.getByRole('button', {name: 'Open navigation'}).click();
    const beta = page.getByRole('button', {name: 'Beta', exact: true});
    await expect(beta).toBeVisible();
    const bounds = await beta.boundingBox();
    expect(bounds!.width).toBeGreaterThanOrEqual(44);
    expect(bounds!.height).toBeGreaterThanOrEqual(44);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.keyboard.press('Escape');
  }
  await page.getByRole('button', {name: 'Open navigation'}).click();
  await page.getByRole('button', {name: 'Beta', exact: true}).click();
  await expect(page.getByText('Question 2', {exact: true})).toBeVisible();
  await page.getByRole('button', {name: 'Open navigation'}).click();
  await expect(page.getByRole('button', {name: 'Beta', exact: true})).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', {name: 'Alpha', exact: true}).click();
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  await page.getByRole('button', {name: 'Open navigation'}).click();
  await page.getByRole('searchbox', {name: 'Search agents'}).fill('Beta');
  await expect(page.locator('#bot-list .bot-item')).toHaveCount(1);
  await page.locator(`#bot-list [data-bot="${botB}"]`).click();
  await expect(page.getByRole('dialog')).not.toBeVisible();
  await expect(page.getByText('Question 2', {exact: true})).toBeVisible();
  await page.getByRole('button', {name: 'Open navigation'}).click();
  await page.getByRole('searchbox', {name: 'Search agents'}).fill('');
  await page.locator(`#bot-list [data-bot="${botA}"]`).click();
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  await expect(page.getByText('Question 2', {exact: true})).toHaveCount(0);
  // Stale-while-revalidate: revisiting a cached agent paints its messages and enables the composer immediately
  // even while the background revalidation requests are still in flight, then merges fresh turns when they land.
  const pendingBeta: (() => void)[] = [];
  const waitBeta = () => new Promise<void>(resolve => pendingBeta.push(resolve));
  await page.unroute('https://chat.test/chat/**');
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    const data = route.request().postDataJSON();
    if (action === 'conversations') return route.fulfill({json: [
      {conversation: a, bot: botA, turns: 1, updated: null, title: ''},
      {conversation: b, bot: botB, turns: 2, updated: null, title: ''}]});
    if (action === 'conversation_bot' && data.conversation === b) {
      await waitBeta();
      return route.fulfill({json: {bot: botB, name: 'Beta'}});
    }
    if (action === 'history_page' && data.conversation === b) {
      await waitBeta();
      return route.fulfill({json: {turns: [turn(2), turn(3)], next_before: null}});
    }
    if (action === 'stream_page') return route.fulfill({status: 503});
    return route.fulfill({json: []});
  });
  await page.getByRole('button', {name: 'Open navigation'}).click();
  await page.locator(`#bot-list [data-bot="${botB}"]`).click();
  await expect(page.getByText('Question 2', {exact: true})).toBeVisible();
  await expect(page.locator('#chat-text')).toBeEnabled();
  await expect.poll(() => pendingBeta.length).toBe(2);
  while (pendingBeta.length) pendingBeta.shift()!();
  await expect(page.getByText('Question 3', {exact: true})).toBeVisible();
  // A cached conversation that was deleted elsewhere: the revisit does not stay on it. It opens the agent's
  // latest conversation, as a revisit with nothing cached does.
  const c = '20000000-0000-4000-8000-000000000003';
  let deleted = false;
  await page.unroute('https://chat.test/chat/**');
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1)!;
    const data = route.request().postDataJSON();
    if (action === 'conversations') return route.fulfill({json: [
      {conversation: a, bot: botA, turns: 1, updated: null, title: ''},
      {conversation: deleted ? c : b, bot: botB, turns: 2, updated: null, title: ''}]});
    if (deleted && data?.conversation === b && ['conversation_bot', 'history_page'].includes(action)) {
      return route.fulfill({status: 404, json: {}});
    }
    if (action === 'conversation_bot') {
      return route.fulfill({json: {bot: data.conversation === a ? botA : botB, name: data.conversation === a ? 'Alpha' : 'Beta'}});
    }
    if (action === 'history_page') {
      const number = data.conversation === a ? 1 : data.conversation === c ? 4 : 2;
      return route.fulfill({json: {turns: [turn(number)], next_before: null}, headers: {'X-Chat-Resume': 'resume-token-0000000000002'}});
    }
    if (action === 'stream_page') return route.fulfill({status: 503});
    if (action === 'create' || action === 'ensure') creates++;
    return route.fulfill({json: []});
  });
  for (const [bot, text] of [[botA, 'Question 1'], [botB, 'Question 2'], [botA, 'Question 1']]) {
    await page.getByRole('button', {name: 'Open navigation'}).click();
    await page.locator(`#bot-list [data-bot="${bot}"]`).click();
    await expect(page.getByText(text, {exact: true})).toBeVisible();
  }
  deleted = true;
  await page.evaluate(b => {
    for (const key of Object.keys(localStorage)) if (key.startsWith('ap.') && key.includes('.missing.')) localStorage.removeItem(key);
    localStorage.setItem(`ap.missing.${b}`, String(Date.now() - 61_000));
  }, b);
  await page.getByRole('button', {name: 'Open navigation'}).click();
  await page.locator(`#bot-list [data-bot="${botB}"]`).click();
  await expect(page.getByText('Question 4', {exact: true})).toBeVisible();
  await expect(page.getByText('Question 2', {exact: true})).toHaveCount(0);
  expect(creates).toBe(0); expect(errors).toEqual([]);
  expect(await page.evaluate(() => (window as any).originalFrame === document.querySelector('#desktop-frame'))).toBe(true);
});



test('short history stays pinned to the newest turn across append, resize, and streaming growth', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 720});
  await island(page, 9);
  await expect(page.getByText('Question 9', {exact: false})).toBeInViewport();
  await page.evaluate(next => { const w = window as any; w.turns.push(next); w.view.update('one', [...w.turns], false); }, turn(10));
  await expect(page.getByText('Question 10', {exact: false})).toBeInViewport();
  await expect(page.getByRole('button', {name: 'Jump to latest'})).not.toBeVisible();
  // Survives viewport shrink and streaming growth.
  await page.setViewportSize({width: 1280, height: 1600});
  await expect(page.getByText('Question 10', {exact: false})).toBeInViewport();
  await page.setViewportSize({width: 1280, height: 720});
  await expect(page.getByText('Question 10', {exact: false})).toBeInViewport();
  await page.evaluate(() => {
    const w = window as any;
    w.turns = w.turns.map((t: any, i: number) => i === w.turns.length - 1 ? {...t, chunks: ['A longer streamed answer. '.repeat(150) + 'STREAM_END']} : t);
    w.view.update('one', w.turns, false);
  });
  await expect.poll(() => page.locator('.history-scroll').evaluate(el => el.scrollHeight - el.clientHeight - el.scrollTop)).toBeLessThanOrEqual(2);
});

test('incremental short conversations keep every latest turn in view', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 720});
  await island(page, 0);
  for (let i = 1; i <= 12; i++) {
    await page.evaluate(next => {
      const w = window as any;
      w.turns = [...w.turns, next]; w.view.update('one', w.turns, false);
    }, {...turn(i), chunks: [String(i)]});
    await expect(page.getByText(`Question ${i}`, {exact: false})).toBeInViewport();
  }
});

test('real turns retain expanded details across snapshots and show the newest answer', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 720});
  await shell(page);
  const turns: Turn[] = Array.from({length: 9}, (_, i) => ({...turn(i + 1), chunks: ['Hello.']}));
  turns[8].actions = [{type: 'tool_result', round: 1, name: 'terminal.run', origin: 'host-observed', text: 'Recorded result'}];
  let snapshots = 0;
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'create') result = '20000000-0000-4000-8000-000000000001';
    if (action === 'conversation_bot') result = {bot: null, bot_version: null, name: null};
    if (action === 'history_page') result = {turns, next_before: null};
    if (action === 'stream_page') {
      snapshots++;
      return route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify({turns, next_before: null}) + '\n\n'});
    }
    await route.fulfill({json: result});
  });
  await page.addScriptTag({content: harness('chat.js')});
  await expect(page.getByText('Question 9', {exact: true})).toBeInViewport();
  const toggle = page.locator('.toolchips-header').last();
  // A click event, not a pointer click: Playwright scrolls a covered or clipped toggle into view, and that scroll
  // takes the list away from its end, so the newest answer would arrive out of view.
  await toggle.dispatchEvent('click');
  const before = snapshots;
  await expect.poll(() => snapshots).toBeGreaterThan(before);
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  // The bubble keeps line breaks, so blank lines around a message are not drawn (owner 2026-11-22).
  turns.push({...turn(10), text: '\n  Question 10\nSecond line\n\n', chunks: ['**Newest answer.**']});
  await expect(page.getByText('Newest answer.', {exact: true})).toBeInViewport();
  expect(await page.locator('.chat-user').last().textContent()).toBe('  Question 10\nSecond line');
  turns[9].outcome = 'unverified';
  await expect(page.locator('.chat-answer').last()).toHaveClass(/unverified/);
  await expect(page.locator('.chat-answer').last()).toHaveClass(/\bmd\b/);
});

test('a bot\'s proposed instructions are applied only from the card', async ({page}) => {
  await shell(page);
  const id = '30000000-0000-4000-8000-000000000003';
  const createId = '30000000-0000-4000-8000-000000000004';
  const turns = [{...turn(1), actions: [
    {type: 'tool_call', round: 1, name: 'bot.propose_instructions', origin: 'host-observed', text: '{}'},
    {type: 'tool_result', round: 2, name: 'bot.propose_instructions', origin: 'guest-declared',
     text: JSON.stringify({id, state: 'pending'})},
    {type: 'tool_call', round: 3, name: 'bot.propose_create', origin: 'host-observed', text: '{}'},
    {type: 'tool_result', round: 4, name: 'bot.propose_create', origin: 'guest-declared',
     text: JSON.stringify({id: createId, state: 'pending'})}]}] as Turn[];
  const proposal = {id, bot: 'b', name: 'Clerk', state: 'pending', current: 'Be thorough.',
    proposed: 'Answer in one line.', reason: 'You asked for brevity.', applied_version: null};
  const createProposal = {id: createId, kind: 'create', bot: 'b', name: 'Clerk', proposed_name: 'News Desk',
    icon: 'chart', state: 'pending', current: '', proposed: 'Summarize morning news.',
    reason: 'Migrated from export.', applied_version: null, created_bot: null, created_name: null};
  const decided: string[] = [];
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    const body = route.request().postDataJSON() || {};
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'create') result = '20000000-0000-4000-8000-000000000001';
    if (action === 'conversation_bot') result = {bot: null, bot_version: null, name: null};
    if (action === 'history_page') result = {turns, next_before: null};
    if (action === 'bot_proposal') result = body.proposal === createId ? createProposal : proposal;
    if (action === 'bot_proposal_decide') {
      decided.push(`${body.proposal}:${body.decision}`);
      result = body.proposal === createId
        ? {...createProposal, state: 'approved', applied_version: 'v3', created_bot: 'b-new', created_name: 'News Desk'}
        : {...proposal, state: 'approved', applied_version: 'v2'};
    }
    if (action === 'stream_page') return route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify({turns, next_before: null}) + '\n\n'});
    await route.fulfill({json: result});
  });
  await page.addScriptTag({content: harness('chat.js')});
  const card = page.getByRole('region', {name: 'Instruction proposal'});
  await expect(card).toContainText('Clerk proposes new instructions: You asked for brevity.');
  await expect(card).toContainText('Answer in one line.');
  await card.getByRole('button', {name: 'Apply'}).click();
  await expect(card).toContainText('Applied. The agent uses these instructions from its next turn.');
  const createCard = page.getByRole('region', {name: 'New agent proposal'});
  await expect(createCard).toContainText('CREATE NEW AGENT');
  await expect(createCard).toContainText('News Desk: Migrated from export.');
  await expect(createCard).toContainText('Summarize morning news.');
  await createCard.getByRole('button', {name: 'Create agent'}).click();
  await expect(createCard).toContainText('Created News Desk.');
  await expect(createCard.getByRole('button', {name: 'Open agent'})).toBeVisible();
  expect(decided).toEqual([`${id}:approve`, `${createId}:approve`]);
});

test('the workspace context the platform loaded is not shown as the bot\'s choice', async ({page}) => {
  await shell(page);
  const actions = [
    {type: 'tool_call', round: 1, name: 'workspace_notes', origin: 'host-observed', text: '{"action":"inspect"}', preload: true},
    {type: 'tool_result', round: 2, name: 'workspace_notes', origin: 'guest-declared', text: '{"success":true}'},
    {type: 'tool_call', round: 2, name: 'terminal', origin: 'host-observed', text: '{}'},
  ];
  const turns = [{...turn(1), chunks: [], state: 'admitted', outcome: 'incomplete', actions}] as Turn[];
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'create') result = '20000000-0000-4000-8000-000000000001';
    if (action === 'conversation_bot') result = {bot: null, bot_version: null, name: null};
    if (action === 'history_page') result = {turns, next_before: null};
    if (action === 'stream_page') return route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify({turns, next_before: null}) + '\n\n'});
    await route.fulfill({json: result});
  });
  await page.addScriptTag({content: harness('chat.js')});
  // While active, ToolResultList counts only the bot's own calls; Background information loaded lives separately.
  await expect(page.locator('.toolchips')).toHaveCount(1);
  await expect(page.locator('.chat-activity .toolchips')).toHaveCount(0);
  await expect(page.locator('.toolchips details.chat-loaded-only')).toHaveCount(0);
  await expect(page.locator('.chat-activity details.chat-loaded-only')).toHaveCount(1);
  await expect(page.locator('.toolchips-header')).toHaveText('Working · 1 tool call');
  // Once finished, ToolResultList keeps only bot calls and Background information loaded sits separately in the footer.
  turns[0] = {...turn(1), actions};
  // Platform-preloaded workspace_notes is not counted or listed as the bot's own tool call.
  const chips = page.locator('.toolchips').last();
  await expect(chips.locator('.toolchips-header')).toHaveText('1 tool call');
  await expect(chips.locator('details.chat-loaded-only')).toHaveCount(0);
  await chips.locator('.toolchips-header').click();
  await expect(chips.locator('.toolchips-label')).toHaveText(['Ran a command']);
  await expect(chips.locator('.toolchips-chip')).toHaveText(['terminal']);
  await expect(chips.locator('.toolchips-rows')).not.toContainText('workspace_notes');
  // The recorded payload stays one click away.
  await expect(chips.locator('.toolchips-detail-wrap').first()).toHaveAttribute('aria-hidden', 'true');
  await chips.locator('.toolchips-row').first().click();
  await expect(chips.locator('.toolchips-detail-wrap').first()).toHaveAttribute('aria-hidden', 'false');
  // Background context loaded by the platform stays inspectable as styled tool cards in its own collapsed disclosure.
  const loaded = page.locator('details.chat-loaded-only');
  await page.locator('.chat-turn').last().getByRole('button', {name: 'More actions'}).click();
  await page.getByRole('menuitem', {name: 'Background information'}).click();
  await loaded.locator('.toolchips-row').first().click();
  await expect(loaded.locator('.toolchips-detail-lines').first()).toContainText('"action": "inspect"');
  // Host-observed tool refusals (such as vision_analyze with outcome=refused) count as failed, not success.
  turns.push({
    ...turn(2),
    actions: [
      {type: 'tool_call', round: 1, name: 'vision_analyze', origin: 'host-observed', call_id: 'v1', text: '{"image_url":"records/sheets/p1.png","question":"Check"}'},
      {type: 'tool_result', round: 1, name: 'vision_analyze', origin: 'host-observed', call_id: 'v1', text: '{"outcome":"refused","reason":"source-unavailable"}'},
      {type: 'tool_call', round: 2, name: 'file.show', origin: 'host-observed', call_id: 'f1', text: '{"path":"out.docx"}'},
      {type: 'tool_result', round: 2, name: 'file.show', origin: 'host-observed', call_id: 'f1', text: '{"outcome":"shown","path":"out.docx"}'},
    ],
  } as Turn);
  const nextChips = page.locator('.toolchips').last();
  await expect(nextChips.locator('.toolchips-header')).toHaveText('2 tool calls · 1 failed');
  await nextChips.locator('.toolchips-header').click();
  await expect(nextChips.locator('.toolchips-label')).toHaveText(['Analyzed an image', 'Showed a file']);
  await expect(nextChips.locator('.toolchips-chip')).toHaveText(['records/sheets/p1.png', 'out.docx']);
});

test('a running turn offers one animated activity disclosure for its recorded details', async ({page}) => {
  await page.setViewportSize({width: 375, height: 812});
  await shell(page);
  const turns: Turn[] = [{...turn(1), chunks: [], state: 'admitted', outcome: 'incomplete',
    sources: ['mail/example'],
    actions: [{type: 'tool_call', round: 1, name: 'browser.navigate', origin: 'host-observed', text: 'https://portal.example.com/'}]}];
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'create') result = '20000000-0000-4000-8000-000000000001';
    if (action === 'conversation_bot') result = {bot: null, bot_version: null, name: null};
    if (action === 'history_page') result = {turns, next_before: null};
    if (action === 'stream_page') return route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify({turns, next_before: null}) + '\n\n'});
    if (action === 'cancel') canceled.push(route.request().postDataJSON().run);
    await route.fulfill({json: result});
  });
  const canceled: string[] = [];
  // A Stop belongs to an open conversation.
  await page.evaluate(() => { location.hash = 'conversation=20000000-0000-4000-8000-000000000001'; });
  await page.addScriptTag({content: harness('chat.js')});
  await page.addStyleTag({content: script('appearance.css')});
  const activity = page.locator('.chat-activity');
  // The owner (2026-11-17): closed, a running turn is one arrow and a moving bar, with no Working text and no box.
  await expect(activity.locator(':scope > summary')).toHaveAccessibleName('Tool Calls');
  await expect(activity.locator(':scope > summary')).toHaveText('Tool Calls');
  const marker = await activity.locator(':scope > summary').evaluate(node => {
    const shape = getComputedStyle(node, '::before');
    return {width: shape.borderLeftWidth, height: parseFloat(shape.borderTopWidth) + parseFloat(shape.borderBottomWidth),
      targetHeight: node.getBoundingClientRect().height};
  });
  expect(marker).toEqual({width: '8px', height: 8, targetHeight: 44});
  await expect(activity).not.toHaveAttribute('open', '');
  await expect(activity.getByRole('progressbar', {name: 'Working'}).locator('.run-bar-sweep')).toHaveCSS('animation-name', 'run-bar-sweep');
  // The owner (2026-11-17): the bar moves on progress, not on a timer: one sweep, then still until the next step.
  await expect(activity.locator('.run-bar-sweep')).toHaveCSS('animation-iteration-count', '1');
  // Each tool call the agent makes drops a tick onto the bar.
  const ticks = activity.locator('.run-ticks > i');
  await expect(ticks).toHaveCount(1);
  await expect(ticks.first()).toHaveCSS('animation-name', 'run-tick-drop');
  const sweep = await activity.locator('.run-bar-sweep').elementHandle();
  await expect(page.locator('.run-box')).toHaveCSS('border-top-width', '0px');
  // Console v2: live tool calls render once above the answer, never duplicated inside .chat-activity.
  await expect(page.locator('.chat-live-action')).toHaveCount(0);
  await expect(activity.locator('.toolchips')).toHaveCount(0);
  await expect(page.locator('.chat-turn .toolchips')).toHaveCount(1);
  await expect(page.locator('.chat-turn .toolchips-header')).toHaveText('Working · 1 tool call');
  // Collapsed, the running box surfaces the active phase and recent paired trail without needing to expand.
  const statusText = page.locator('.run-status-text');
  await expect(statusText).toHaveText('Opening a web page · https://portal.example.com/');
  await expect(page.locator('.run-trail-row')).toHaveCount(1);
  await expect(page.locator('.run-trail-row')).toHaveClass(/is-running/);
  // Stop is in the place of Send; a typed next message brings Send back beside it.
  // The owner (2026-11-17): only there, and in the alert colour.
  await expect(page.locator('.chat-turn').getByRole('button', {name: 'Stop'})).toHaveCount(0);
  const stop = page.locator('#stop-chat'), send = page.locator('#send-chat');
  await expect(stop).toHaveAccessibleName('Stop');
  expect(await stop.evaluate(element => getComputedStyle(element).backgroundColor === getComputedStyle(element).getPropertyValue('--fail').trim()
    || getComputedStyle(element).backgroundColor !== getComputedStyle(document.querySelector('#chat-text')!).backgroundColor)).toBe(true);
  await expect(send).toHaveCount(0);
  await page.locator('#chat-text').fill('Next question');
  await expect(send).toBeEnabled();
  await expect(stop).toHaveClass(/secondary/);
  await page.locator('#chat-text').fill('');
  await expect(send).toHaveCount(0);
  await expect(stop).not.toHaveClass(/secondary/);
  await stop.click();
  await expect.poll(() => canceled).toEqual([turns[0].run]);
  await activity.locator(':scope > summary').click();
  await expect(activity.locator('.toolchips')).toHaveCount(0);
  await expect(page.locator('.chat-turn .toolchips-row')).toHaveCount(1);
  await activity.locator('details.chat-loaded-only > summary').click();
  await expect(activity.locator('.chat-source')).toContainText('mail/example');
  (turns[0] as any).actions.push({type: 'tool_result', round: 1, name: 'terminal.run', origin: 'guest-declared', text: 'ok'});
  await expect(page.locator('.chat-turn .toolchips-chip').nth(1)).toHaveText('terminal.run (unconfirmed)');
  await expect(statusText).toHaveText('Opening a web page · https://portal.example.com/');
  await expect(activity).toHaveAttribute('open', '');
  await page.emulateMedia({reducedMotion: 'reduce'});
  // Reduced motion: the bar stands still and full instead of sliding.
  await expect(activity.locator('.run-bar-sweep')).toHaveCSS('animation-name', 'none');
  await expect(ticks.first()).toHaveCSS('animation-name', 'none');
  // A result is not a call: still one tick.
  await expect(ticks).toHaveCount(1);
  expect(await activity.locator('.run-bar-sweep').evaluate(el => el.getBoundingClientRect().width === el.parentElement!.getBoundingClientRect().width)).toBe(true);
  // A new step started a new sweep: the bar's moving part is a new element.
  await expect.poll(() => sweep!.evaluate(el => el.isConnected)).toBe(false);
  // The live status text shows the bot's latest call and what it works on; a guest report does not move it.
  await expect(page.locator('.run-box-step')).toHaveCount(0);
  await expect(page.locator('.run-box-plan')).toHaveCount(0);
  const plan = [['Read the portal', 'completed'], ['Draft the summary', 'in_progress'], ['Old idea', 'cancelled'], ['Send it', 'pending']];
  (turns[0] as any).actions.push(
    {type: 'tool_call', round: 2, name: 'todo_list', origin: 'host-observed', call_id: 'plan',
      text: JSON.stringify({todos: plan.map(([content, status], index) => ({id: String(index), content, status}))})},
    {type: 'tool_call', round: 3, name: 'connector.mail.search', origin: 'host-observed', text: '{"query":"invoice from Northwind","limit":5}'});
  await expect(statusText).toHaveText(/Connector: mail search for “invoice from Northwind”/);
  // A proxy MCP tool (ADR 0230) reads as server · tool, not its raw name.
  (turns[0] as any).actions.push({type: 'tool_call', round: 4, name: 'mcp__gitlab-mcp__get_repository_tree', origin: 'host-observed', text: '{"path":"dev/broker_link","ref":"main"}'});
  await expect(statusText).toHaveText(/gitlab-mcp · get repository tree · dev\/broker_link/);
  // Three more calls: four ticks, each further along the bar.
  await expect(ticks).toHaveCount(4);
  const lefts = await ticks.evaluateAll(items => items.map(item => item.getBoundingClientRect().left));
  expect(lefts).toEqual([...lefts].sort((a, b) => a - b));
  expect(new Set(lefts).size).toBe(4);
  // A cancelled item does not count; with a plan the bar fills to the plan's own count, and the live checklist stays visible.
  await expect(page.locator('.run-box-plan')).toHaveText('Plan 1 of 3 done · Draft the summary');
  await expect(page.locator('.run-plan-list .run-plan-item')).toHaveText([
    '✓Read the portal', '●Draft the summary', '○Send it',
  ]);
  const bar = page.getByRole('progressbar', {name: 'Working'});
  await expect(bar).toHaveAttribute('aria-valuenow', '1');
  await expect(bar).toHaveAttribute('aria-valuemax', '3');
  await expect(bar.locator('.run-bar-done')).toHaveAttribute('style', /width: 33\./);
  // Collapsing the details shows the status dot without animation under reduced motion, and surfaces Thinking once calls settle.
  await activity.locator(':scope > summary').click();
  await expect(statusText).toHaveText(/gitlab-mcp · get repository tree.*\(\+3 more\)/);
  await expect(page.locator('.run-status-dot')).toHaveCSS('animation-name', 'none');
  await expect(statusText).toHaveCSS('animation-name', 'none');
  await expect(page.locator('.run-trail-row')).toHaveCount(3);
  // Clicking the overflow link expands the single live ToolResultList above the answer.
  await page.locator('.run-trail-more').click();
  await expect(page.locator('.chat-turn .toolchips-header')).toHaveAttribute('aria-expanded', 'true');
  (turns[0] as any).actions.push(
    {type: 'tool_result', round: 1, name: 'browser.navigate', origin: 'host-observed', text: 'ok'},
    {type: 'tool_result', round: 2, name: 'todo_list', origin: 'host-observed', call_id: 'plan', text: '{"ok":true}'},
    {type: 'tool_result', round: 3, name: 'connector.mail.search', origin: 'host-observed', text: 'ok'},
    {type: 'tool_result', round: 4, name: 'mcp__gitlab-mcp__get_repository_tree', origin: 'host-observed', text: 'ok'});
  await expect(statusText).toHaveText('Thinking · Draft the summary');
  turns[0] = {...turns[0], state: 'retired', outcome: 'completed', chunks: ['Done.']};
  await expect(page.getByText('Done.', {exact: true})).toBeVisible();
  await expect(activity).toHaveCount(0);
  await expect(stop).toHaveCount(0);
  await expect(send).toBeVisible();
  expect(await page.locator('#chat-history').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
});

test('streamed chunks do not re-read schedules; an outcome change does', async ({page}) => {
  await shell(page);
  const turns: Turn[] = [{...turn(1), chunks: [], state: 'admitted', outcome: 'incomplete'}];
  let frames = 0, scheduleReads = 0;
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'create') result = '20000000-0000-4000-8000-000000000001';
    if (action === 'conversation_bot') result = {bot: null, bot_version: null, name: null};
    if (action === 'history_page') result = {turns, next_before: null};
    if (action === 'schedules') scheduleReads += 1;
    if (action === 'stream_page') {
      frames += 1;
      turns[0] = {...turns[0], chunks: [...(turns[0].chunks as string[]), `part ${frames} `]};
      return route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify({turns, next_before: null}) + '\n\n'});
    }
    await route.fulfill({json: result});
  });
  await page.addScriptTag({content: harness('chat.js')});
  // Frames arrive on the stream's reconnect interval; a loaded runner needs more than the default 5 s.
  await expect.poll(() => frames, {timeout: 20000}).toBeGreaterThanOrEqual(3);
  await expect(page.getByText('part 3', {exact: false})).toBeVisible();
  // One read when the conversation opened, none per streamed chunk.
  expect(scheduleReads).toBe(1);
  turns[0] = {...turns[0], state: 'retired', outcome: 'completed'};
  await expect.poll(() => scheduleReads, {timeout: 20000}).toBe(2);
});

test('a turn names the company plugin revisions the host offered it', async ({page}) => {
  await page.setViewportSize({width: 375, height: 812});
  await shell(page);
  const turns: Turn[] = [{...turn(1), chunks: ['Counted.'], outcome: 'completed',
    plugins: [{name: 'word-count', revision: 2, reported: 'loaded'}, {name: 'lint-report', revision: 1, reported: 'refused'}, {name: 'hooks', revision: 3}]} as Turn];
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'create') result = '20000000-0000-4000-8000-000000000001';
    if (action === 'conversation_bot') result = {bot: null, bot_version: null, name: null};
    if (action === 'history_page') result = {turns, next_before: null};
    if (action === 'stream_page') return route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify({turns, next_before: null}) + '\n\n'});
    await route.fulfill({json: result});
  });
  await page.addScriptTag({content: harness('chat.js')});
  // Company add-ons live inside the Background information drawer opened from the 3-dot menu.
  await page.getByRole('button', {name: 'More actions'}).click();
  await page.getByRole('menuitem', {name: 'Background information'}).click();
  // Names in the summary; version and load state one click away, in plain words.
  await expect(page.locator('.chat-plugins summary')).toHaveText('Company add-ons available to this reply: word-count, lint-report, hooks');
  await expect(page.locator('.chat-plugins')).not.toContainText('host');
  await page.locator('.chat-plugins summary').click();
  await expect(page.locator('.chat-plugins p')).toHaveText(['word-count · version 2 · loaded', 'lint-report · version 1 · did not load', 'hooks · version 3']);
  expect(await page.locator('#chat-history').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
});

test('repeated failed reads show one notice each and the turn is not a plain success', async ({page}) => {
  // Three identical connector failures showed three notices under a plain Completed.
  await page.setViewportSize({width: 375, height: 812});
  await shell(page);
  const turns: Turn[] = [{...turn(1), chunks: ['I could not read the file.'], outcome: 'completed',
    connector_health: [{outcome: 'read'}, {outcome: 'connector-failure'}, {outcome: 'connector-failure'},
      {outcome: 'connector-failure'}, {outcome: 'missing-permission'}]} as Turn,
    {...turn(2), chunks: ['Done.'], outcome: 'completed', connector_health: [{outcome: 'read'}]} as Turn];
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'create') result = '20000000-0000-4000-8000-000000000001';
    if (action === 'conversation_bot') result = {bot: null, bot_version: null, name: null};
    if (action === 'history_page') result = {turns, next_before: null};
    if (action === 'stream_page') return route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify({turns, next_before: null}) + '\n\n'});
    await route.fulfill({json: result});
  });
  await page.addScriptTag({content: harness('chat.js')});
  await expect(page.locator('.chat-connector-health')).toHaveText([
    'Connected account: The connector could not complete this read. Try again later. · 3 reads',
    // docs/editions.md: an extension's text of a refused read or of a file it reads is checked in the specs of that extension.
    'Connected account: Your company or the account connection did not allow this read. Ask your company administrator, or reconnect. Reconnect in Connections']);
  const status = page.locator('.chat-turn-status');
  await expect(status.first()).toHaveText('Completed with 4 failed reads · The agent could not read what it asked for, so the answer does not include it.');
  await expect(status.first()).toHaveAttribute('data-state', 'check');
  await expect(status.first()).toHaveClass(/warning/);
  await expect(status.nth(1)).toHaveText('Completed');
  await expect(status.nth(1)).toHaveAttribute('data-state', 'done');
});


test('older-page button retries a failure and preserves the reader when prepending', async ({page}) => {
  await island(page, 100);
  await expect(page.getByText('Question 100', {exact: true})).toBeInViewport();
  await page.evaluate(() => {
    const w = window as any;
    w.olderCalls = 0;
    w.loadOlder = async () => {
      if (++w.olderCalls === 1) throw new Error('temporary');
      const older = Array.from({length: 50}, (_, i) => ({message: `older-${i}`, cursor: i - 50, run: `older-${i}`, text: `Older ${i}`, chunks: ['Earlier answer']}));
      w.turns = [...older, ...w.turns]; w.view.update('one', w.turns, true);
    };
    w.view.update('one', w.turns, true);
  });
  const button = page.getByRole('button', {name: 'Load older messages'});
  await expect(button).toBeVisible();
  await button.click();
  await expect(page.getByRole('alert')).toHaveText('Older messages could not be loaded. Try again.');
  await page.locator('.history-scroll').hover();
  await page.mouse.wheel(0, -2000);
  await expect(page.getByRole('button', {name: 'Jump to latest'})).toBeVisible();
  const anchor = await page.locator('.history-scroll').evaluate(el => {
    const row = [...el.querySelectorAll<HTMLElement>('.chat-turn')].find(n => n.getBoundingClientRect().top >= el.getBoundingClientRect().top)!;
    return {run: row.dataset.run, y: row.getBoundingClientRect().top - el.getBoundingClientRect().top};
  });
  await button.click();
  await expect(page.getByRole('alert')).not.toBeVisible();
  await expect.poll(() => page.locator(`[data-run="${anchor.run}"]`).evaluate(el => el.getBoundingClientRect().top - el.closest('.history-scroll')!.getBoundingClientRect().top)).toBeCloseTo(anchor.y, 0);
  expect(await page.evaluate(() => (window as any).olderCalls)).toBe(2);
  expect(await page.evaluate(() => (window as any).frame === document.querySelector('#desktop-frame'))).toBe(true);
  // When no older page exists, the button stays hidden.
  await page.evaluate(() => { const w = window as any; w.view.update('one', w.turns, false); });
  await expect(button).toHaveCount(0);
});

test('typing warm-up sends no draft, is bounded, and a failed hint does not block Send', async ({page}) => {
  await shell(page);
  const warmups: unknown[] = [], submits: any[] = [];
  let onDemand = false;
  const answer = async (route: any) => {
    const action = route.request().url().split('/').at(-1);
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'ensure' || action === 'create') result = '20000000-0000-4000-8000-000000000001';
    if (action === 'conversation_bot') result = {bot: null, bot_version: null, name: null, computer_on_demand: onDemand};
    if (action === 'history_page') result = {turns: [], next_before: null};
    if (action === 'stream_page') return route.fulfill({contentType: 'text/event-stream', body: 'data: {"turns":[],"next_before":null}\n\n'});
    if (action === 'warmup') { warmups.push(route.request().postDataJSON()); return route.fulfill({status: 404, json: {}}); }
    if (action === 'submit') { submits.push(route.request().postDataJSON()); result = {run: '10000000-0000-4000-8000-000000000001'}; }
    await route.fulfill({json: result});
  };
  await page.route('https://chat.test/chat/**', answer);
  await page.addScriptTag({content: harness('chat.js')});
  const input = page.getByRole('textbox', {name: 'Message', exact: true});
  await expect(input).toBeEnabled();
  await input.focus();
  expect(warmups).toEqual([]);
  await input.fill(' ');
  expect(warmups).toEqual([]);
  await input.pressSequentially('private draft');
  await expect.poll(() => warmups.length).toBe(1);
  expect(warmups).toEqual([{}]);
  expect(submits).toEqual([]);
  await input.fill('pasted replacement');
  expect(warmups).toEqual([{}]);
  await expect(page.getByRole('button', {name: 'Send', exact: true})).toBeEnabled();
  await input.press('Enter');
  await expect.poll(() => submits.length).toBe(1);
  expect(submits[0].text).toBe('pasted replacement');
  // ADR 0243: typing to an agent that starts its computer on demand starts nothing.
  await shell(page);
  await page.route('https://chat.test/chat/**', answer);
  warmups.length = 0;
  onDemand = true;
  await page.addScriptTag({content: harness('chat.js')});
  await expect(input).toBeEnabled();
  await input.pressSequentially('private draft');
  await page.waitForTimeout(200);
  expect(warmups).toEqual([]);
});


test('React composer handles IME, newlines, single submission and edits during send', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any; w.sent = []; w.composerErrors = [];
    w.resetCalls = 0;
    w.composer = w.PlatformChatView.mountComposer(document.querySelector('#chat-form'), {
      submit: (text: string) => {w.sent.push(text); return new Promise(resolve => {w.resolveSend = resolve;});},
      create: async () => {w.resetCalls++;}, error: (text: string) => w.composerErrors.push(text),
    });
    w.composer.setAvailability({disabled: false, canCreate: true});
  });
  const input = page.getByRole('textbox', {name: 'Message', exact: true});
  await input.fill('First line');
  await input.press('Shift+Enter');
  await expect(input).toHaveValue('First line\n');
  await input.dispatchEvent('keydown', {key: 'Enter', code: 'Enter', isComposing: true});
  expect(await page.evaluate(() => (window as any).sent)).toEqual([]);
  await input.press('Enter'); await input.press('Enter');
  expect(await page.evaluate(() => (window as any).sent)).toEqual(['First line\n']);
  await input.fill('A draft typed while sending');
  await page.evaluate(() => (window as any).resolveSend(true));
  await expect(page.getByRole('button', {name: 'Send', exact: true})).toBeEnabled();
  await expect(input).toHaveValue('A draft typed while sending');
  await input.press('Enter');
  await page.evaluate(() => (window as any).resolveSend(true));
  await expect(input).toHaveValue('');
  await input.fill('é'.repeat(9000)); await input.press('Enter');
  expect(await page.evaluate(() => (window as any).sent.length)).toBe(2);
  expect(await page.evaluate(() => (window as any).composerErrors)).toEqual(['Use at most 16 KiB of text.']);
  // The owner (2026-11-17): Up goes back through the sent messages; Down returns to the unsent draft.
  await input.fill('Half typed');
  await input.press('ArrowUp');
  await expect(input).toHaveValue('A draft typed while sending');
  await input.press('ArrowUp');
  await expect(input).toHaveValue('First line\n');
  // On a second line, Up moves the caret as usual; at the oldest message it stops.
  await input.press('ArrowUp'); await input.press('ArrowUp');
  await expect(input).toHaveValue('First line\n');
  await input.press('ArrowDown'); await input.press('End');
  await input.press('ArrowDown');
  await expect(input).toHaveValue('A draft typed while sending');
  await input.press('ArrowDown');
  await expect(input).toHaveValue('Half typed');
  await input.fill('');
  await page.getByRole('button', {name: 'New conversation (reset context)'}).click();
  await page.getByRole('button', {name: 'Keep conversation'}).click();
  await expect(page.getByRole('button', {name: 'New conversation (reset context)'})).toBeFocused();
  expect(await page.evaluate(() => (window as any).resetCalls)).toBe(0);
  await page.getByRole('button', {name: 'New conversation (reset context)'}).click();
  await page.keyboard.press('Escape');
  expect(await page.evaluate(() => (window as any).resetCalls)).toBe(0);
  await page.getByRole('button', {name: 'New conversation (reset context)'}).click();
  await expect(page.getByText('This chat will be archived.', {exact: false})).toBeVisible();
  await page.getByRole('button', {name: 'Start new conversation'}).click();
  await expect.poll(() => page.evaluate(() => (window as any).resetCalls)).toBe(1);
});


test('attached files and the new-conversation confirmation sit above the composer without narrowing it', async ({page}) => {
  await page.setViewportSize({width: 900, height: 700});
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.composer = w.PlatformChatView.mountComposer(document.querySelector('#chat-form'), {
      submit: async () => true, create: async () => {}, error: () => {},
    });
    w.composer.setAvailability({disabled: false, canCreate: true});
  });
  const input = page.getByRole('textbox', {name: 'Message', exact: true});
  const before = (await input.boundingBox())!.width;
  await page.locator('#chat-attach').setInputFiles({name: 'Michael-Snoyman-resume-with-a-long-name.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4')});
  await expect(page.locator('.composer-attachments .chip')).toHaveCount(1);
  const chip = (await page.locator('.composer-attachments').boundingBox())!, boxWithFile = (await input.boundingBox())!;
  expect(boxWithFile.width).toBeGreaterThan(before * 0.9);
  expect(chip.y + chip.height).toBeLessThanOrEqual(boxWithFile.y + 1);
  await page.getByRole('button', {name: 'New conversation (reset context)'}).click();
  const ask = page.getByRole('dialog', {name: 'Start a new conversation?'});
  await expect(ask).toBeVisible();
  await expect(ask.getByRole('button', {name: 'Start new conversation'})).toBeFocused();
  expect((await input.boundingBox())!.width).toBeGreaterThan(before * 0.9);
});

async function mountComposerForFiles(page: BrowserPage) {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any; w.sent = [];
    w.composer = w.PlatformChatView.mountComposer(document.querySelector('#chat-form'), {
      submit: async (text: string, files: File[]) => { w.sent.push([text, (files || []).map(file => file.name)]); w.files = files; return true; },
      create: async () => {}, error: () => {},
    });
    w.composer.setAvailability({disabled: false, canCreate: true});
  });
}

test('pasting a screenshot attaches it under its own name, pasted text still pastes, and text that does not fit becomes an inline marker', async ({page}) => {
  await mountComposerForFiles(page);
  const paste = (name: string, text = '') => page.evaluate(([name, text]) => {
    const data = new DataTransfer();
    data.items.add(new File([new Uint8Array([137, 80, 78, 71])], name, {type: 'image/png'}));
    if (text) data.setData('text/plain', text);
    document.querySelector('#chat-text')!.dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true}));
  }, [name, text]);
  await paste('image.png');
  await expect(page.locator('.composer-attachments .chip')).toHaveCount(1);
  await expect(page.locator('.composer-attachments .chip').first()).toContainText(/^Pasted image \d{4}-\d{2}-\d{2} /);
  await page.waitForTimeout(1100);
  await paste('image.png');
  await expect(page.locator('.composer-attachments .chip')).toHaveCount(2);
  await paste('diagram.png');
  await expect(page.locator('.composer-attachments .chip').nth(2)).toContainText('diagram.png');
  const input = page.getByRole('textbox', {name: 'Message', exact: true});
  await input.focus();
  await page.evaluate(() => {
    const data = new DataTransfer(); data.setData('text/plain', 'just words');
    document.querySelector('#chat-text')!.dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true}));
  });
  await expect(page.locator('.composer-attachments .chip')).toHaveCount(3);
  // A real copy and paste, so the browser applies the field's own limit.
  const pasteText = async (text: string) => {
    await page.evaluate(value => {
      const source = document.body.appendChild(document.createElement('textarea'));
      source.id = 'paste-source'; source.value = value; source.select(); document.execCommand('copy'); source.remove();
    }, text);
    await input.focus();
    await page.keyboard.press('ControlOrMeta+V');
  };
  await pasteText('just words');
  await expect(input).toHaveValue('just words');
  // Pasting >16 KiB into an empty composer inserts an inline marker, shows no file chip or banner, and enables Send.
  await page.evaluate(() => (window as any).composer.clearFiles());
  await input.fill('');
  await expect(page.locator('.composer-attachments .chip')).toHaveCount(0);
  await expect(page.getByRole('button', {name: 'Send'})).toBeDisabled();
  // The limit is in bytes: 9,000 of these letters are 18,000 bytes.
  const long = 'ż'.repeat(9000) + '\nline two\nAAAA';
  const long2 = 'ż'.repeat(9000) + '\nline two\nBBBB';
  // Pasting inserts via execCommand so Undo (Ctrl/Cmd+Z) removes the marker cleanly.
  await pasteText(long);
  await expect(input).toHaveValue('[pasted 3 lines]');
  await expect(page.locator('.composer-attachments .chip')).toHaveCount(0);
  await expect(page.locator('#chat-command-status')).toHaveText('');
  await expect(page.getByRole('button', {name: 'Send'})).toBeEnabled();
  await page.keyboard.press('ControlOrMeta+Z');
  await expect(input).toHaveValue('');
  // Two same-line-count pastes get distinct markers and distinct filenames.
  await pasteText(long);
  await expect(input).toHaveValue('[pasted 3 lines]');
  await pasteText(long2);
  await expect(input).toHaveValue('[pasted 3 lines]\n[pasted 3 lines #2]');
  await expect(page.locator('.composer-attachments .chip')).toHaveCount(0);
  // Single Backspace at the end of a marker deletes the entire marker atomically.
  await page.keyboard.press('Backspace');
  await expect(input).toHaveValue('[pasted 3 lines]\n');
  // Single Backspace inside the remaining marker deletes it atomically too.
  await input.evaluate((el: HTMLTextAreaElement) => { el.setSelectionRange(5, 5); });
  await page.keyboard.press('Backspace');
  await expect(input).toHaveValue('\n');
  await input.fill('');
  // Send two same-line-count pastes and verify distinct filenames and contents.
  await pasteText(long);
  await pasteText(long2);
  await expect(input).toHaveValue('[pasted 3 lines]\n[pasted 3 lines #2]');
  await page.keyboard.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).sent)).toEqual([['[pasted 3 lines]\n[pasted 3 lines #2]', ['pasted-3-lines.txt', 'pasted-3-lines-2.txt']]]);
  await expect.poll(() => page.evaluate(() => Promise.all((window as any).files.map((f: File) => f.text())))).toEqual([long, long2]);
  await expect(page.locator('.composer-attachments .chip')).toHaveCount(0);
  // Up-arrow recall + Send preserves the backing paste files.
  await input.press('ArrowUp');
  await expect(input).toHaveValue('[pasted 3 lines]\n[pasted 3 lines #2]');
  await page.keyboard.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).sent.length)).toBe(2);
  expect(await page.evaluate(() => (window as any).sent[1])).toEqual(['[pasted 3 lines]\n[pasted 3 lines #2]', ['pasted-3-lines.txt', 'pasted-3-lines-2.txt']]);
  expect(await page.evaluate(() => Promise.all((window as any).files.map((f: File) => f.text())))).toEqual([long, long2]);
  // Literal marker-shaped text with no live paste entry deletes normally and submits normally.
  await input.fill('[pasted 5 lines]');
  await page.keyboard.press('Backspace');
  await expect(input).toHaveValue('[pasted 5 lines');
  await input.pressSequentially(']');
  await expect(input).toHaveValue('[pasted 5 lines]');
  await page.keyboard.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).sent.length)).toBe(3);
  expect(await page.evaluate(() => (window as any).sent[2])).toEqual(['[pasted 5 lines]', []]);
  await expect(page.locator('#chat-command-status')).toHaveText('');
  // Retrying a turn with server attachments skips local files and clears the composer text.
  await page.locator('#chat-attach').setInputFiles([{name: 'keep.txt', mimeType: 'text/plain', buffer: Buffer.from('k')}]);
  await expect(page.locator('.composer-attachments .chip')).toHaveCount(1);
  await page.evaluate(() => (window as any).composer.submit('retry [pasted 3 lines]', {hasServerAttachments: true}));
  await expect.poll(() => page.evaluate(() => (window as any).sent.length)).toBe(4);
  expect(await page.evaluate(() => (window as any).sent[3])).toEqual(['retry [pasted 3 lines]', []]);
  await expect(input).toHaveValue('');
  await expect(page.locator('.composer-attachments .chip')).toHaveCount(1);
  await page.evaluate(() => (window as any).composer.clearFiles());
  // Switching conversations and back keeps each conversation's backing paste contents.
  await page.evaluate(() => (window as any).composer.setConversation('conv-a'));
  await pasteText(long);
  await expect(input).toHaveValue('[pasted 3 lines]');
  await page.evaluate(() => {
    const c = (window as any).composer;
    c.clearFiles();
    c.setConversation('conv-b');
    c.showDraft('');
  });
  await pasteText(long2);
  await page.keyboard.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).sent.length)).toBe(5);
  expect(await page.evaluate(() => (window as any).files[0].text())).toBe(long2);
  await page.evaluate(() => {
    const c = (window as any).composer;
    c.clearFiles();
    c.setConversation('conv-a');
    c.showDraft('[pasted 3 lines]');
  });
  await input.focus();
  await page.keyboard.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).sent.length)).toBe(6);
  expect(await page.evaluate(() => (window as any).files[0].text())).toBe(long);
  // Switching to a new unsaved chat (null) keeps the previous conversation's paste separate and moves unsaved entries when saved.
  await page.evaluate(() => {
    const c = (window as any).composer;
    c.clearFiles();
    c.setConversation('conv-a');
    c.showDraft('');
  });
  await pasteText(long);
  await expect(input).toHaveValue('[pasted 3 lines]');
  await page.evaluate(() => {
    const c = (window as any).composer;
    c.setConversation(null);
    c.showDraft('');
  });
  await pasteText(long2);
  await expect(input).toHaveValue('[pasted 3 lines]');
  await page.evaluate(() => {
    const c = (window as any).composer;
    c.setConversation('conv-new', true);
    c.showDraft('[pasted 3 lines]');
  });
  await input.focus();
  await page.keyboard.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).sent.length)).toBe(7);
  expect(await page.evaluate(() => (window as any).files[0].text())).toBe(long2);
  await page.evaluate(() => {
    const c = (window as any).composer;
    c.clearFiles();
    c.setConversation('conv-a');
    c.showDraft('[pasted 3 lines]');
  });
  await input.focus();
  await page.keyboard.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).sent.length)).toBe(8);
  expect(await page.evaluate(() => (window as any).files[0].text())).toBe(long);
  // Without room for another file (including extra clipboard files), nothing is attached or pasted.
  await page.locator('#chat-attach').setInputFiles([1, 2, 3, 4, 5, 6, 7].map(n => ({name: `${n}.txt`, mimeType: 'text/plain', buffer: Buffer.from('x')})));
  await page.evaluate(value => {
    const data = new DataTransfer();
    data.items.add(new File([new Uint8Array([137, 80, 78, 71])], 'extra.png', {type: 'image/png'}));
    data.setData('text/plain', value);
    document.querySelector('#chat-text')!.dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true}));
  }, long);
  await expect(page.locator('#chat-command-status')).toHaveText('At most 8 files per message. Nothing was pasted.');
  await expect(page.locator('.composer-attachments .chip')).toHaveCount(7);
  await expect(input).toHaveValue('');
  await page.locator('#chat-attach').setInputFiles([1, 2, 3, 4, 5, 6, 7, 8].map(n => ({name: `${n}.txt`, mimeType: 'text/plain', buffer: Buffer.from('x')})));
  await pasteText(long);
  await expect(page.locator('#chat-command-status')).toHaveText('At most 8 files per message. Nothing was pasted.');
  await expect(page.locator('.composer-attachments .chip')).toHaveCount(8);
  await expect(input).toHaveValue('');
  // Sent message bubble hides paste file chips matching inline markers while keeping other attachments.
  await page.evaluate(() => {
    const w = window as any;
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {
      actions: {retry: async () => true, queue: async () => {}, cancel: async () => {}, feedback: async () => {}},
      loadOlder: async () => {},
    });
    w.view.update('one', [{
      message: '10000000-0000-4000-8000-000000000001', cursor: 1, run: 'r1',
      text: 'Review this:\n[pasted 3 lines]', chunks: ['Done.'], outcome: 'completed',
      attachments: [
        {id: '20000000-0000-4000-8000-000000000001', name: 'pasted-3-lines.txt', size: 18014},
        {id: '20000000-0000-4000-8000-000000000002', name: 'notes.pdf', size: 400},
      ],
    }], false);
  });
  await expect(page.locator('.chat-user')).toContainText('[pasted 3 lines]');
  await expect(page.locator('.chat-attachments .chip')).toHaveCount(1);
  await expect(page.locator('.chat-attachments .chip')).toContainText('notes.pdf');
  // After a failed send, replacing a paste with a different text of the exact same line count and byte size uploads the new text.
  await shell(page);
  const uploads: string[] = [];
  const submits: any[] = [];
  await page.route('https://chat.test/chat/attachments', async route => {
    uploads.push(route.request().postData() || '');
    await route.fulfill({json: {id: `att-${uploads.length}`}});
  });
  await page.route('https://chat.test/chat/api/**', async route => {
    const action = route.request().url().split('/').at(-1);
    if (action === 'ensure' || action === 'create') return route.fulfill({json: '20000000-0000-4000-8000-000000000001'});
    if (action === 'conversation_bot') return route.fulfill({json: {bot: null, bot_version: null, name: null, computer_on_demand: true}});
    if (action === 'history_page') return route.fulfill({json: {turns: [], next_before: null}});
    if (action === 'stream_page') return route.fulfill({contentType: 'text/event-stream', body: 'data: {"turns":[],"next_before":null}\n\n'});
    if (action === 'submit') {
      submits.push(route.request().postDataJSON());
      if (submits.length === 1) return route.fulfill({status: 500, json: {}});
      return route.fulfill({json: {run: '10000000-0000-4000-8000-000000000001'}});
    }
    await route.fulfill({json: []});
  });
  await page.route('https://chat.test/chat/authorize', route => route.fulfill({json: {csrf: 'csrf'}}));
  await page.addScriptTag({content: harness('chat.js')});
  await expect(input).toBeEnabled();
  await pasteText(long);
  await expect(input).toHaveValue('[pasted 3 lines]');
  await page.keyboard.press('Enter');
  await expect.poll(() => submits.length).toBe(1);
  expect(submits[0].attachments).toEqual(['att-1']);
  expect(uploads[0]).toContain('AAAA');
  await page.keyboard.press('Backspace');
  await expect(input).toHaveValue('');
  await pasteText(long2);
  await expect(input).toHaveValue('[pasted 3 lines]');
  await page.keyboard.press('Enter');
  await expect.poll(() => submits.length).toBe(2);
  expect(uploads.length).toBe(2);
  expect(uploads[1]).toContain('BBBB');
  expect(submits[1].attachments).toEqual(['att-2']);
});

test('files dropped over the chat attach to the message, with a visible drop target', async ({page}) => {
  await mountComposerForFiles(page);
  const drag = (type: string) => page.evaluate(type => {
    const data = new DataTransfer();
    data.items.add(new File(['report body'], 'report.pdf', {type: 'application/pdf'}));
    (window as any).dragData = (window as any).dragData || data;
    document.querySelector('#bots')!.dispatchEvent(new DragEvent(type, {dataTransfer: (window as any).dragData, bubbles: true, cancelable: true}));
  }, type);
  await drag('dragenter'); await drag('dragover');
  await expect(page.locator('#chat-form')).toHaveClass(/dropping/);
  await expect(page.locator('#chat-text')).toHaveAttribute('placeholder', 'Drop files to attach');
  await drag('drop');
  await expect(page.locator('#chat-form')).not.toHaveClass(/dropping/);
  await expect(page.locator('.composer-attachments .chip')).toHaveCount(1);
  await expect(page.locator('.composer-attachments .chip')).toContainText('report.pdf');
  await page.getByRole('textbox', {name: 'Message', exact: true}).fill('Summarize this');
  await page.getByRole('button', {name: 'Send', exact: true}).click();
  await expect.poll(() => page.evaluate(() => (window as any).sent)).toEqual([['Summarize this', ['report.pdf']]]);
});

test('an MCP tool write shows its connector, tool and exact arguments and sends only the decision', async ({page}) => {
  // An MCP tool marked Write waits for this card. It can be remembered for the
  // agent, and an administrator can mark the tool Read from it.
  const proposal = {kind: 'mcp', nonce: 'mcp-proposal', revision: 1, conversation: 'one', run: turn(1).run, state: 'waiting',
    expires_at: Date.now() / 1000 + 200, can_remember: true,
    payload: {operation: 'tracker.create_issue', connector: 'tracker', tool: 'create_issue',
      arguments: {title: 'Printer jam', body: 'Line one.\nLine two.', labels: ['ops', 'urgent']}},
    destination: {connector: 'tracker', origin: 'https://tracker.example.test', revision: 4}, effect_outcome: null};
  await shell(page);
  let decision: unknown;
  let approvalState = 'waiting', jobs: object[] = [];
  await page.route('https://chat.test/approvals', route => route.fulfill({json: {proposals: [], rules: []}}));
  await page.route('https://chat.test/mcp-approvals', route => route.fulfill({json: {proposals: [...jobs, {...proposal, state: approvalState}], rules: [], can_mark_read: true}}));
  await page.route('https://chat.test/mcp-decide', route => {
    decision = route.request().postDataJSON();
    approvalState = 'approved';
    return route.fulfill({json: {}});
  });
  let marked: unknown;
  await page.route('https://chat.test/mcp-mark-read', route => { marked = route.request().postDataJSON(); return route.fulfill({json: {}}); });
  await page.route('https://chat.test/decide', route => route.abort());
  await page.evaluate(value => {
    const panel = document.getElementById('write-approvals')!;
    panel.dataset.mcpListUrl = '/mcp-approvals'; panel.dataset.mcpDecideUrl = '/mcp-decide'; panel.dataset.mcpMarkReadUrl = '/mcp-mark-read';
    const w = window as any;
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {loadOlder: async () => {}, actions: {retry() {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}}});
    w.view.update('one', [value], false);
  }, liveTurn(1));
  const card = page.locator('.approval-card[data-kind="mcp"]');
  await expect(card.locator('h3')).toHaveText('Allow create_issue');
  await expect(card.locator('.approval-status')).toContainText('min left');
  await expect(card.locator('.approval-status')).not.toContainText('·');
  await expect(card.locator('.approval-icon')).toHaveCount(0);
  await expect(card.locator('.approval-badge')).toHaveCount(0);
  await expect(card.locator('.approval-context-pill')).toHaveCount(0);
  await expect(card.locator('.approval-connector')).toHaveText('tracker');
  await expect(card.locator('.approval-connector')).toHaveAttribute('title', 'https://tracker.example.test');
  await expect(card.locator('.approval-mcp-fields dt')).toHaveText(['title', 'body', 'labels']);
  await expect(card.locator('.approval-mcp-fields dd').first()).toHaveText('Printer jam');
  expect(await card.locator('.approval-mcp-fields dd').nth(1).evaluate(element => (element as HTMLElement).innerText)).toBe('Line one.\nLine two.');
  await expect(card).toContainText('Always allow skips future prompts for this tool with any details.');
  await expect(card).not.toContainText('Sends this exact request once with your connection.');
  await page.evaluate(() => window.addEventListener('platform:connector-changed', () => { (window as any).connectorChanged = true; }));
  // Mark this tool Read requires an inline confirmation step before calling the endpoint.
  await card.getByRole('button', {name: 'Mark this tool Read'}).click();
  await expect(card).toContainText('Lets everyone in your company run this tool without approval.');
  await card.getByRole('button', {name: 'Cancel'}).click();
  expect(marked).toBeUndefined();
  await card.getByRole('button', {name: 'Mark this tool Read'}).click();
  await card.getByRole('button', {name: 'Confirm'}).click();
  await expect.poll(() => page.evaluate(() => (window as any).connectorChanged)).toBe(true);
  await expect.poll(() => marked).toEqual({connector: 'tracker', tool: 'create_issue', nonce: 'mcp-proposal', revision: 1});
  await expect(page.locator('#write-approvals-status')).toHaveText('create_issue is now Read: this request and later ones run without an approval.');
  await card.getByRole('button', {name: 'Raw JSON'}).click();
  await expect(card.locator('.approval-raw pre')).toContainText('"title": "Printer jam"');
  expect(await card.locator('.approval-raw pre').evaluate(el => getComputedStyle(el).borderTopWidth)).toBe('0px');
  await card.getByRole('button', {name: 'Always allow', exact: true}).click();
  await expect.poll(() => decision).toEqual({nonce: 'mcp-proposal', revision: 1, approved: true, remember: true});
  await expect(card).toContainText('Approved. Waiting for the agent to send this request.');
  await expect(card).not.toContainText('Waiting for the server to answer.');
  await expect(card.locator('.approval-details-panel')).toHaveCount(0);
  // A background job runs in a conversation that no chat opens. Its waiting card shows in the open chat of its agent,
  // and in no chat of another agent; a member's other open chat and an ended job show nowhere.
  const elsewhere = {...proposal, conversation: 'job', run: turn(9).run, unattended: true};
  jobs = [{...elsewhere, nonce: 'job-waits', bot_version: 'v1'}, {...elsewhere, nonce: 'job-waits-2', bot_version: 'v1'},
    {...elsewhere, nonce: 'other-agent', bot_version: 'v2'},
    {...elsewhere, nonce: 'other-chat', bot_version: 'v1', unattended: false},
    {...elsewhere, nonce: 'job-ended', bot_version: 'v1', state: 'expired'}];
  await page.setViewportSize({width: 375, height: 667});
  await page.evaluate(value => (window as any).view.update('one', [value], false, {v1: 'Helper', v2: 'Scout'}, 'Helper'), liveTurn(1));
  const bar = page.locator('.approval-elsewhere-bar');
  await expect(bar).toContainText('2 approvals waiting', {timeout: 7000});
  await expect(page.locator('#write-approvals .approval-card')).toHaveCount(0);
  await expect(page.locator('#chat-starters')).toBeHidden();
  await bar.getByRole('button', {name: 'Review'}).click();
  const jobCards = page.locator('#write-approvals .approval-card');
  await expect(jobCards).toHaveCount(2);
  await expect(jobCards.first()).toHaveAttribute('data-approval', 'job-waits');
  await expect(jobCards.first().locator('.approval-context')).toHaveText('Background task');
  await expect(page.locator('#chat-history')).toBeVisible();
  const historyBox = await page.locator('#chat-history').boundingBox();
  expect(historyBox!.height).toBeGreaterThan(80);
  const firstAllow = await jobCards.first().getByRole('button', {name: 'Allow once'}).boundingBox();
  expect(firstAllow!.x).toBeGreaterThanOrEqual(0);
  expect(firstAllow!.x + firstAllow!.width).toBeLessThanOrEqual(375);
  await expect(page.locator('#chat-history .approval-card')).toHaveCount(1);
  // Per-card pending state: only the clicked card shows Declining… and disables its buttons.
  let unblock!: () => void;
  const gate = new Promise<void>(resolve => { unblock = resolve; });
  await page.unroute('https://chat.test/mcp-decide');
  await page.route('https://chat.test/mcp-decide', async route => {
    decision = route.request().postDataJSON();
    await gate;
    await route.fulfill({json: {}});
  });
  await jobCards.first().getByRole('button', {name: 'Deny', exact: true}).click();
  await expect(jobCards.first().locator('.approval-status')).toHaveText('Declining\u2026');
  await expect(jobCards.first().getByRole('button', {name: 'Allow once'})).toBeDisabled();
  await expect(jobCards.nth(1).locator('.approval-status')).toContainText('min left');
  await expect(jobCards.nth(1).getByRole('button', {name: 'Allow once'})).toBeEnabled();
  unblock();
  await expect.poll(() => decision).toEqual({nonce: 'job-waits', revision: 1, approved: false});
  // The jobs were stopped: their requests are withdrawn, and the bar goes.
  jobs = [{...elsewhere, nonce: 'job-waits', bot_version: 'v1', state: 'refused'},
    {...elsewhere, nonce: 'job-waits-2', bot_version: 'v1', state: 'refused'}];
  await expect(bar).toHaveCount(0, {timeout: 7000});
});

test('a declined MCP card says Declined once, with no second status line', async ({page}) => {
  // The card carries the declined state; the status line under it stays empty.
  let proposal: Record<string, unknown> = {kind: 'mcp', nonce: 'deny-me', revision: 1, conversation: 'one', run: turn(1).run, state: 'waiting',
    expires_at: Date.now() / 1000 + 200, can_remember: false, payload: {operation: 'tracker.close', connector: 'tracker', tool: 'close', arguments: {id: '7'}},
    destination: {connector: 'tracker', origin: 'https://tracker.example.test', revision: 4}, effect_outcome: null};
  await shell(page);
  await page.route('https://chat.test/approvals', route => route.fulfill({json: {proposals: [], rules: []}}));
  await page.route('https://chat.test/mcp-approvals', route => route.fulfill({json: {proposals: [proposal], rules: []}}));
  await page.route('https://chat.test/mcp-decide', route => {
    proposal = {...proposal, state: 'denied'}; return route.fulfill({json: {}}); });
  await page.evaluate(value => {
    const panel = document.getElementById('write-approvals')!;
    panel.dataset.mcpListUrl = '/mcp-approvals'; panel.dataset.mcpDecideUrl = '/mcp-decide';
    const w = window as any;
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {loadOlder: async () => {}, actions: {retry() {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}}});
    w.view.update('one', [value], false);
  }, liveTurn(1));
  await page.getByRole('button', {name: 'Deny', exact: true}).click();
  await expect(page.locator('.approval-card')).toContainText('Declined. No action was taken.');
  await expect(page.getByText('Action denied.')).toHaveCount(0);
  await expect(page.locator('#write-approvals-status')).toHaveText('');
});

test('a finished MCP write card says what the server reported, in words', async ({page}) => {
  const base = {kind: 'mcp', revision: 1, conversation: 'one', run: turn(1).run, expires_at: Date.now() / 1000 - 10, can_remember: false,
    payload: {operation: 'tracker.close', connector: 'tracker', tool: 'close', arguments: {id: '7'}},
    destination: {connector: 'tracker', origin: 'https://tracker.example.test', revision: 4}};
  const proposals = [{...base, nonce: 'a', state: 'completed', effect_outcome: {outcome: 'confirmed'}},
    {...base, nonce: 'b', state: 'denied', effect_outcome: null}, {...base, nonce: 'c', state: 'expired', effect_outcome: null},
    {...base, nonce: 'd', state: 'completed', effect_outcome: {outcome: 'unknown'}},
    // A turn that ended cannot run its proposals, so it offers no decision on them.
    {...base, nonce: 'e', state: 'waiting', expires_at: Date.now() / 1000 + 200, effect_outcome: null},
    {...base, nonce: 'f', state: 'approved', expires_at: Date.now() / 1000 + 200, effect_outcome: null},
    // A card whose tool was marked Read ran as a Read call, outside the card.
    {...base, nonce: 'g', state: 'approved', expires_at: Date.now() / 1000 + 200, effect_outcome: null, marked_read: true},
    // The end of the turn withdrew this request while it waited.
    {...base, nonce: 'h', state: 'refused', expires_at: Date.now() / 1000 + 200, effect_outcome: null}];
  await shell(page);
  await page.route('https://chat.test/approvals', route => route.fulfill({json: {proposals: [], rules: []}}));
  await page.route('https://chat.test/mcp-approvals', route => route.fulfill({json: {proposals, rules: []}}));
  await page.evaluate(value => {
    document.getElementById('write-approvals')!.dataset.mcpListUrl = '/mcp-approvals';
    const w = window as any;
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {loadOlder: async () => {}, actions: {retry() {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}}});
    w.view.update('one', [value], false);
  }, turn(1));
  const cards = page.locator('.approval-card[data-kind="mcp"]');
  await expect(cards).toHaveCount(8);
  // Decided MCP write cards render directly under the finished turn.
  await expect(cards.first()).toBeVisible();
  await expect(cards.nth(4)).toContainText('The turn ended, so nothing was sent.');
  await expect(cards.nth(5)).toContainText('The turn ended, so nothing was sent.');
  await expect(cards.nth(7)).toContainText('The turn ended, so nothing was sent.');
  await expect(cards.nth(6)).toContainText('Marked Read, so it runs without an approval. The agent\u2019s answer shows its result.');
  await expect(page.getByRole('button', {name: 'Deny'})).toHaveCount(0);
  await expect(cards.nth(0)).toContainText('Result: confirmed. The server reported success.');
  await expect(cards.nth(1)).toContainText('Declined. No action was taken.');
  await expect(cards.nth(2)).toContainText('Expired without approval. No action was taken.');
  await expect(cards.nth(3)).toContainText('Result unknown.');
  await expect(page.getByRole('button', {name: 'Allow once'})).toHaveCount(0);
  await expect(page.getByRole('button', {name: 'Always allow'})).toHaveCount(0);
});

test('approval polling clears a temporary error after the service recovers', async ({page}) => {
  await shell(page);
  let unavailable = true;
  await page.route('https://chat.test/approvals', route => unavailable
    ? route.fulfill({status: 503}) : route.fulfill({json: {proposals: [], rules: []}}));
  await page.route('https://chat.test/chat/**', route => {
    const action = route.request().url().split('/').at(-1);
    if (action === 'stream_page') return route.fulfill({status: 503});
    return route.fulfill({json: action === 'authorize' ? {csrf: 'csrf'}
      : action === 'create' ? '20000000-0000-4000-8000-000000000001'
      : action === 'history_page' ? {turns: [], next_before: null} : []});
  });
  await page.addScriptTag({content: harness('chat.js')});
  await expect(page.locator('#write-approvals-status')).toHaveText('Approvals are temporarily unavailable.');
  unavailable = false;
  await expect(page.locator('#write-approvals-status')).toHaveText('', {timeout: 7000});
});


test('a turn the member canceled says so, without an internal code', async ({page}) => {
  // GUI sweep 2026-10-11: Cancel turn showed "outcome could not be confirmed… (outcome-unconfirmed)".
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], outcome: 'incomplete', state: 'canceled',
      sources: ['mail:message/m1@history/1'],
      actions: [{type: 'tool_call', round: 1, name: 'workspace_notes', origin: 'host-observed', preload: true, text: '{}'}],
      failure: {code: 'canceled-by-member',
        message: 'You canceled this turn. Anything it had already started may have completed; check the recorded results before sending it again.'}};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-turn-status')).toHaveText('Canceled · send it again to run it.');
  await expect(page.locator('.chat-turn-failure')).toHaveText(/^You canceled this turn\..*sending it again\.$/);
  await expect(page.locator('.chat-failure-code')).toHaveCount(0);
  // Canceled turns keep the footer clean: no sources list or background-loaded disclosure.
  await expect(page.locator('.chat-turn-footer .chat-sources')).toHaveCount(0);
  await expect(page.locator('details.chat-loaded-only')).toHaveCount(0);
  // Any other reason keeps its code for support, behind a disclosure.
  await page.evaluate(() => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], failure: {code: 'outcome-unconfirmed', message: 'The operation\u2019s outcome could not be confirmed.'}};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-turn-failure')).toHaveText('The operation\u2019s outcome could not be confirmed.');
  await expect(page.locator('.chat-failure-code code')).toHaveText('outcome-unconfirmed');
  await expect(page.locator('.chat-turn-status')).toHaveText('Not answered · send it again to retry.');
  // Non-canceled failures keep their compact sources disclosure so members can inspect what was read before retrying.
  const sourcesSummary = page.locator('.chat-turn-footer details.chat-sources > summary');
  await expect(sourcesSummary).toHaveText('1 source');
  // Background information starts closed out of the footer and opens on its own full-width line below it without shifting the footer controls.
  const footer = page.locator('.chat-turn-footer');
  const moreButton = footer.getByRole('button', {name: 'More actions'});
  await expect(page.locator('details.chat-loaded-only')).toHaveCount(0);
  const footerBefore = await footer.boundingBox();
  const sourcesBefore = await sourcesSummary.boundingBox();
  const moreBefore = await moreButton.boundingBox();
  expect(footerBefore).not.toBeNull();
  expect(sourcesBefore).not.toBeNull();
  expect(moreBefore).not.toBeNull();
  await moreButton.click();
  await page.getByRole('menuitem', {name: 'Background information'}).click();
  const loadedDetails = page.locator('details.chat-loaded-only');
  const loadedSummary = loadedDetails.locator('summary');
  await expect(loadedDetails).toHaveAttribute('open', '');
  await expect(loadedSummary).toBeFocused();
  await expect(loadedSummary).toHaveText('Background information loaded');
  const footerAfter = await footer.boundingBox();
  const sourcesAfter = await sourcesSummary.boundingBox();
  const moreAfter = await moreButton.boundingBox();
  const loadedBox = await loadedSummary.boundingBox();
  expect(footerAfter).not.toBeNull();
  expect(sourcesAfter).not.toBeNull();
  expect(moreAfter).not.toBeNull();
  expect(loadedBox).not.toBeNull();
  expect(loadedBox!.y).toBeGreaterThanOrEqual(footerBefore!.y + footerBefore!.height);
  expect(footerAfter!.height).toBe(footerBefore!.height);
  expect(sourcesAfter!.x).toBe(sourcesBefore!.x);
  expect(sourcesAfter!.y).toBe(sourcesBefore!.y);
  expect(moreAfter!.x).toBe(moreBefore!.x);
  expect(moreAfter!.y).toBe(moreBefore!.y);
});


test('an unverified answer without a notice of its check code shows the generic notice', async ({page}) => {
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], outcome: 'unverified', verification: {code: 'other-check', checks: ['notes.read']}};
    w.view.update('one', [...w.turns], false);
  });
  // docs/editions.md: an extension gives the notice of each of its own check codes.
  await expect(page.locator('.chat-turn-status')).toHaveText('Check this answer · The agent may not have read the sources it needed. Ask it to look again, or check the sources yourself.');
  await page.evaluate(() => {
    const w = window as any; delete w.turns[0].verification; w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-turn-status')).toContainText('The agent may not have read the sources it needed.');
  await expect(page.locator('.chat-feedback')).toHaveCount(0);
  // Alignment-notice visibility: quiet when advisory is unconfigured; visible for other unavailable/concern/hold states.
  for (const [alignment, count] of [
    [{mode: 'advisory', decision: 'unavailable', reason: 'No company alignment checker is configured.', statement_version: 1}, 0],
    [{mode: 'advisory', decision: 'unavailable', reason: 'The advisory checker was unavailable.', statement_version: 1}, 1],
    [{mode: 'advisory', decision: 'concern', reason: 'A concern was found.', statement_version: 1}, 1],
    [{mode: 'required', decision: 'hold', reason: 'No company alignment checker is configured.', statement_version: 1}, 1],
  ] as const) {
    await page.evaluate(value => {
      const w = window as any;
      w.turns[0] = {...w.turns[0], outcome: 'completed', alignment: value, sources: [], citations: ['drive:file/f9@version/1']};
      w.view.update('one', [...w.turns], false);
    }, alignment);
    await expect(page.locator('.chat-alignment')).toHaveCount(count);
    await expect(page.locator('.chat-sources')).toContainText('The answer cites sources the agent did not read in this reply.');
  }
});

// The recorded steps are the oracle for the label and the earlier draft.
test('text written before the bot used its tools is kept apart from the answer, and Copy gives the answer alone', async ({page, context}) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin: 'https://chat.test'});
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], chunks: ['You are signed in to GitLab as mallory.', '\n\nGitLab says you are alice.\n',
      '\n<tool_call>\n<function=catalog_skills>\n<parameter=name>\ngitlab\n</parameter>\n</function>\n</tool_call>'], set_aside: 1,
      compacted: true,
      actions: [{type: 'tool_call', round: 2, name: 'connector.gitlab-private-test.get_current_user', origin: 'host-observed', text: '{}'}]};
    w.view.update('one', [...w.turns], false);
  });
  // ADR 0290: a turn that summarized the earlier messages says so.
  await expect(page.locator('.chat-compacted')).toHaveText('Earlier messages were summarized to keep this conversation going.');
  // Copy gives the answer as the member sees it, in Markdown: no draft, no written tool call.
  const footer = page.locator('.chat-turn-footer');
  const copy = footer.getByRole('button', {name: 'Copy answer'});
  const more = footer.getByRole('button', {name: 'More actions'});
  await expect(footer.locator('.chat-listen')).toHaveCount(0);
  await expect(page.locator('.room-share')).toHaveCount(0);
  await expect(page.locator('details.chat-loaded-only')).toHaveCount(0);
  await expect(page.locator('details.chat-set-aside-details')).toHaveCount(0);
  await page.evaluate(() => { const w = window as any; w.kept = w.turns[0];
    w.turns[0] = {...w.kept, chunks: [w.kept.chunks[0], '\n\n**GitLab** says you are alice.\n', w.kept.chunks[2]]}; w.view.update('one', [...w.turns], false); });
  await copy.click();
  await expect(copy).toHaveClass(/is-copied/);
  await expect(copy).toHaveAttribute('title', 'Copied');
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('**GitLab** says you are alice.');
  // Only a finished answer has it.
  for (const change of [{state: 'admitted', outcome: 'incomplete'}, {outcome: 'failed'}, {silent: true}, {chunks: []}]) {
    await page.evaluate(change => { const w = window as any; w.turns[0] = {...w.kept, ...change}; w.view.update('one', [...w.turns], false); }, change);
    await expect(copy).toHaveCount(0);
  }
  await page.evaluate(() => { const w = window as any; w.turns[0] = w.kept; w.view.update('one', [...w.turns], false); });
  await expect(copy).toHaveCount(1);
  // The earlier draft is opened from the 3-dot menu while the tool call sits above the answer.
  await expect(page.locator('.toolchips-header')).toHaveText('1 tool call');
  await expect(page.locator('.chat-turn details')).toHaveCount(0);
  await more.click();
  const menu = page.getByRole('menu', {name: 'More actions for this answer'});
  await expect(menu.getByRole('menuitem')).toHaveText(['Earlier draft']);
  await expect(menu).not.toContainText('beside');
  await menu.getByRole('menuitem', {name: 'Earlier draft'}).click();
  const details = page.locator('details.chat-set-aside-details');
  await expect(details).toHaveCount(1);
  await expect(details.locator('summary')).toBeFocused();
  const draft = details.getByRole('region', {name: 'Earlier draft'});
  await expect(draft.locator('.chat-set-aside-label')).toHaveText('Earlier draft, before the agent used its tools · not checked against your data');
  await expect(page.locator('.chat-set-aside .chat-answer')).toHaveClass(/unverified/);
  await expect(page.locator('.chat-set-aside .chat-answer')).toHaveText('You are signed in to GitLab as mallory.');
  // The blank lines between the draft and the answer do not show as empty lines at the top of a plain answer.
  // A tool call the model wrote as text after the answer ran nothing and is not shown.
  expect(await page.locator('.chat-answer').first().evaluate(node => node.textContent)).toBe('GitLab says you are alice.');
  const call = '<atem:invoke name="catalog_skills">\n</atem:invoke>';
  for (const written of [`<atem:function_calls>\n${call}\n</atem:function_calls>`, call]) {
    await page.evaluate(text => {
      const w = window as any;
      w.turns[0] = {...w.turns[0], chunks: [w.turns[0].chunks[0], w.turns[0].chunks[1], '\n' + text]};
      w.view.update('one', [...w.turns], false);
    }, written);
    await expect(page.locator('.chat-answer').first()).toHaveText('GitLab says you are alice.');
  }
  // A member who asks about such a tag gets the whole answer.
  await page.evaluate(() => {
    const w = window as any; w.asked = w.turns[0].text;
    w.turns[0] = {...w.turns[0], text: 'What does <atem:invoke name="a"> mean?'}; w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-answer').first()).toContainText('<atem:invoke name="catalog_skills">');
  await page.evaluate(() => {
    const w = window as any; w.turns[0] = {...w.turns[0], text: w.asked}; w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-no-actions')).toHaveCount(0);
  await expect(page.locator('.chat-answer-restarted')).toHaveCount(0);
  // Owner, 2026-11-19: a reply stream broke and the agent started the answer again. The page shows
  // only the new answer, says that it restarted, and keeps the interrupted text as a draft under the steps.
  await page.evaluate(() => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], chunks: ['The three largest invoices are', 'The three largest invoices are A, B and C.'],
      set_aside: 1, answer_restarted: true, compacted: false};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-answer-restarted')).toHaveText(
    'The connection to the model dropped, so the agent started this answer again.');
  expect(await page.locator('.chat-answer').first().evaluate(node => node.textContent))
    .toBe('The three largest invoices are A, B and C.');
  const interrupted = details.getByRole('region', {name: 'Interrupted draft'});
  await expect(interrupted.locator('.chat-set-aside-label')).toHaveText(
    'Interrupted draft, before the connection to the model dropped · not checked against your data');
  await expect(interrupted.locator('.chat-answer')).toHaveText('The three largest invoices are');
  await expect(details.getByRole('region', {name: 'Earlier draft'})).toHaveCount(0);
  // Short landscape viewports (667x375) keep the 3-dot menu scrollable inside the screen with 44px
  // touch targets and omit redundant "beside" items even when sources and tool calls exist.
  await page.addStyleTag({content: script('home.css')});
  await page.addStyleTag({content: script('appearance.css')});
  await page.setViewportSize({width: 667, height: 375});
  await page.evaluate(() => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], sources: ['wiki:page/1'], plugins: [{name: 'lint', revision: 1}]};
    w.view.update('one', [...w.turns], false);
  });
  await more.click();
  const landscapeMenu = page.getByRole('menu', {name: 'More actions for this answer'});
  await expect(landscapeMenu.getByRole('menuitem')).toHaveText(['Background information', 'Hide interrupted draft']);
  await expect(landscapeMenu).not.toContainText('beside');
  const menuMetrics = await landscapeMenu.evaluate(el => {
    const style = getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    const itemHeights = [...el.querySelectorAll('[role="menuitem"]')].map(item => item.getBoundingClientRect().height);
    return {
      overflowY: style.overflowY,
      maxHeight: parseFloat(style.maxHeight),
      top: rect.top,
      bottom: rect.bottom,
      itemHeights,
    };
  });
  expect(menuMetrics.overflowY).toBe('auto');
  expect(Number.isFinite(menuMetrics.maxHeight)).toBe(true);
  expect(menuMetrics.top).toBeGreaterThanOrEqual(8);
  expect(menuMetrics.bottom).toBeLessThanOrEqual(367);
  for (const height of menuMetrics.itemHeights) expect(height).toBeGreaterThanOrEqual(44);
  await page.keyboard.press('End');
  await expect(landscapeMenu.getByRole('menuitem').last()).toBeInViewport();
  await page.keyboard.press('Escape');
});

// The owner (2026-11-16): only the steps have value under an answer; no turn says that it used no tools.
test('no answer carries a no-tools label, with or without steps', async ({page}) => {
  await island(page, 1);
  const step = {type: 'tool_call', round: 1, name: 'connector.gitlab-private-test.get_project', origin: 'host-observed', text: '{}'};
  const notGrounded = {code: 'answer-not-grounded', message: 'The agent answered without reading the connected account this request needed.'};
  for (const change of [
    {}, {actions: [step]}, {outcome: 'unverified'}, {outcome: 'unverified', actions: [step]},
    {outcome: 'failed', failure: notGrounded}, {outcome: 'failed', failure: notGrounded, actions: [step]},
    {outcome: 'failed', failure: {code: 'action-not-completed', message: 'x'}}, {actions_omitted: 2}]) {
    await page.evaluate(change => {
      const w = window as any;
      w.view.update('one', [{...w.turns[0], ...change}], false);
    }, change);
    await expect(page.locator('.chat-turn')).toBeVisible();
    await expect(page.locator('.chat-turn')).not.toContainText('without using any tools');
  }
});

test('an answer written without its connector read is labelled above the text', async ({page}) => {
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], outcome: 'failed', chunks: ['Three merge requests are assigned to you.'],
      failure: {code: 'answer-not-grounded', message: 'The model answered without reading the connector this request needed.'}};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-ungrounded')).toHaveText(/^Not based on your connected data/);
  await expect(page.locator('.chat-answer').first()).toHaveClass(/unverified/);
  // The banner says it once; the failure message does not repeat it.
  await expect(page.locator('.chat-turn-failure')).toHaveCount(0);
  // The code is for support only, hidden in Simple mode.
  await expect(page.locator('.chat-failure-code code')).toHaveText('answer-not-grounded');
  // The owner (2026-10-21): Simple mode hides it (appearance.css hides every .full-only there).
  await expect(page.locator('.chat-failure-code')).toHaveClass(/full-only/);
  await page.evaluate(() => {
    const w = window as any; w.turns[0] = {...w.turns[0], failure: {code: 'action-not-completed', message: 'x'}};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-ungrounded')).toHaveCount(0);
});


test('Company shows overview and filters safe member cards with protected memberships', async ({page}) => {
  await companyShell(page);
  await expect(page.locator('#overview-company')).toHaveText('Fixture Company');
  await expect(page.locator('#overview-card-you')).toContainText('Groups');
  await expect(page.locator('#overview-groups')).toHaveText('Operations');
  await expect(page.locator('#overview-model-name')).toHaveText('Qwen');
  await expect(page.locator('#overview-card-model')).toContainText('Members can pick a model for each agent where their groups allow it.');
  await expect(page.locator('.company-person-details')).toHaveCount(0);
  await page.locator('#person-self .company-person-summary').click();
  // A protected membership keeps its role and status; only its computer size may be set (ADR 0139).
  await expect(page.locator('#person-self form.people-role, #person-self form.people-status')).toHaveCount(0);
  await expect(page.locator('#person-self form.people-size')).toHaveCount(1);
  await expect(page.locator('#person-self')).toContainText('another security administrator');
  await page.locator('#person-alice .company-person-summary').click();
  await expect(page.locator('.company-person-details')).toHaveCount(1);
  await expect(page.locator('#person-alice .company-person-groups')).toHaveText('Groups: Engineering');
  const roles=page.locator('.company-role-help');
  await roles.getByText('What each role can do').click();
  await expect(roles.getByText('The Admin Network tab only.')).toBeVisible();
  await expect(page.locator('#person-html')).toContainText('<img src=x onerror=alert(1)>');
  await expect(page.locator('#person-html img')).toHaveCount(0);
  await page.getByLabel('Find people').fill('alice@');
  await expect(page.locator('#people-rows > li')).toHaveCount(1);
  await page.getByLabel('Find people').fill('support');
  await expect(page.locator('#people-rows > li')).toHaveCount(1);
  await page.getByLabel('Membership status').selectOption('suspended');
  await expect(page.getByText('No people match these filters.')).toBeVisible();
  await page.getByLabel('Find people').fill('');
  await expect(page.locator('#people-rows > li')).toHaveCount(1);
  await expect(page.locator('#person-bob')).toBeVisible();
});

test('Company directory composes filters, sorts names and limits expanded user panels',async({page})=>{
  await companyShell(page,true,true,{count:25});
  await expect(page.locator('#people-rows > li')).toHaveCount(20);
  await expect(page.locator('.company-person-details')).toHaveCount(0);
  await page.getByRole('button',{name:'Next people'}).click();
  await expect(page.locator('#people-rows > li')).toHaveCount(9);
  await page.getByLabel('Sort people').selectOption('za');
  await expect(page.locator('#people-rows > li').first()).toContainText('User 24');
  await expect(page.getByRole('button',{name:'Previous people'})).toBeDisabled();
  await page.getByLabel('Find people').fill('Engineering');
  await page.getByLabel('Membership status').selectOption('suspended');
  await page.getByLabel('Role',{exact:true}).selectOption('member');
  await page.getByLabel('Group',{exact:true}).selectOption('Engineering');
  await expect(page.locator('#people-rows > li')).toHaveCount(1);
  await expect(page.locator('#person-bob')).toBeVisible();
  await page.getByRole('button',{name:'Clear filters'}).click();
  await page.locator('#person-self .company-person-summary').click();
  await page.locator('#person-alice .company-person-summary').click();
  await expect(page.locator('.company-person-details')).toHaveCount(1);
  await expect(page.locator('#person-self .company-person-summary')).toHaveAttribute('aria-expanded','false');
  await page.getByLabel('Find people').fill('unknown-person');
  await expect(page.getByText('No people match these filters.')).toBeVisible();
  await expect(page.locator('.company-person-details')).toHaveCount(0);
});

test('Company role sets preserve secondary roles through filtering and reviewed writes',async({page})=>{
  await companyShell(page,true,true,{count:0,multiple:true});
  await page.getByLabel('Role',{exact:true}).selectOption('network_admin');
  await expect(page.locator('#people-rows > li')).toHaveCount(1);
  await page.locator('#person-alice .company-person-summary').click();
  await expect(page.locator('#person-alice .company-person-role')).toContainText('Activity viewer');
  // Several roles read as a list, not run together (GUI sweep).
  await expect(page.locator('#person-alice .company-person-role')).toHaveText(/\w, \w/);
  await page.getByLabel('Security administrator for Alice',{exact:true}).check();
  await page.getByRole('button',{name:'Review role changes'}).click();
  await expect(page.getByRole('region',{name:'Review roles for Alice'})).toContainText('Added: Security administrator');
  await page.getByRole('button',{name:'Save roles',exact:true}).click();
  expect(await page.evaluate(()=>(window as any).submitted)).toEqual({action:'/people/roles',body:{csrfmiddlewaretoken:'csrf',membership:'alice',expected_role_revision:'3',roles:'["activity_viewer","network_admin","security_admin"]'}});
  await expect(page.getByLabel('Company owner for Alice',{exact:true})).toHaveCount(0);
});

test('Company ownership and owner self permission require separate acknowledgement',async({page})=>{
  await companyShell(page,true,true,{count:0,multiple:true});
  await page.locator('#person-self .company-person-summary').click();
  await expect(page.getByRole('button',{name:'Remove owner',exact:true})).toBeDisabled();
  await page.locator('#person-alice .company-person-summary').click();
  await page.getByRole('button',{name:'Add owner',exact:true}).click();
  await page.getByRole('button',{name:'Confirm owner assignment'}).click();
  expect(await page.evaluate(()=>(window as any).submitted?.action)).toBe(undefined);
  await page.getByLabel('I confirm this ownership change').check();
  await page.getByRole('button',{name:'Confirm owner assignment'}).click();
  expect(await page.evaluate(()=>(window as any).submitted)).toEqual({action:'/people/ownership',body:{csrfmiddlewaretoken:'csrf',membership:'alice',expected_role_revision:'3',enabled:'true',acknowledged:'true'}});
});

test('Company invitation sends a role set and keeps checkbox controls compact',async({page})=>{
  await companyShell(page,true,true,{count:0,multiple:true,signIn:'password'});
  await page.getByText('Invite a person',{exact:true}).click();
  // Under the authenticator policy with no company provider, the link opens the password page.
  await expect(page.getByText('Create a private link to set a password and an authenticator app, shown once and valid for 24 hours.')).toBeVisible();
  await page.getByLabel('Invitation role Activity viewer',{exact:true}).check();
  await page.getByLabel('Invitation role Network administrator',{exact:true}).check();
  await expect(page.getByLabel('Invitation role Company owner',{exact:true})).toHaveCount(0);
  const checkbox=page.getByLabel('Invitation role Activity viewer',{exact:true});
  const box=await checkbox.boundingBox();expect(box!.width).toBeLessThan(30);
  await page.getByLabel('Email',{exact:true}).fill('invite@example.test');
  await page.getByRole('button',{name:'Create invitation',exact:true}).click();
  const submitted=await page.evaluate(()=>(window as any).submitted);
  expect(submitted.body.roles).toBe('["activity_viewer","member","network_admin"]');
  expect(submitted.body.csrfmiddlewaretoken).toBe('csrf');
});

test('Company member actions and invites retain native targets, exact membership and CSRF', async ({page}) => {
  await companyShell(page, true, true, {count: 0, deleted: true});
  const alice = page.locator('#person-alice');
  await alice.locator('.company-person-summary').click();
  const dialogs: string[] = [];
  page.on('dialog', dialog => {dialogs.push(dialog.type()); void dialog.dismiss();});
  // Suspending asks first, naming the person; keeping submits nothing.
  await alice.getByRole('button', {name: 'Suspend'}).click();
  await expect(alice).toContainText('Suspend Alice? Their access');
  await alice.getByRole('button', {name: 'Keep access'}).click();
  expect(await page.evaluate(() => (window as any).submitted)).toBeUndefined();
  await alice.getByRole('button', {name: 'Suspend'}).click();
  await alice.getByRole('button', {name: 'Suspend Alice'}).click();
  expect(dialogs).toEqual([]);
  expect(await page.evaluate(() => (window as any).submitted)).toEqual({action: '/people/status', body: {csrfmiddlewaretoken: 'csrf', membership: 'alice', action: 'suspend'}});
  await page.locator('#person-bob .company-person-summary').click();
  await page.locator('#person-bob').getByRole('button', {name: 'Reactivate'}).click();
  expect(await page.evaluate(() => (window as any).submitted.body)).toEqual({csrfmiddlewaretoken: 'csrf', membership: 'bob', action: 'reactivate'});
  // ADR 0150: a suspended member is deleted only after their email is typed.
  const bob = page.locator('#person-bob');
  await bob.getByRole('button', {name: 'Delete…'}).click();
  await expect(bob).toContainText('cannot be recovered');
  // N17-FD-1: the open daily expiry run erases a deleted member's records once their computer is freed.
  await expect(bob).toContainText('erased by the daily cleanup after their computer is freed');
  const email = 'b'.repeat(110) + '@example.test';
  await expect(bob.getByRole('button', {name: 'Delete member'})).toBeDisabled();
  await bob.getByLabel(`Type ${email} to confirm`).fill('wrong@example.test');
  await expect(bob.getByRole('button', {name: 'Delete member'})).toBeDisabled();
  await bob.getByLabel(`Type ${email} to confirm`).fill(email.toUpperCase());
  await bob.getByRole('button', {name: 'Delete member'}).click();
  expect(await page.evaluate(() => (window as any).submitted.body)).toEqual({csrfmiddlewaretoken: 'csrf', membership: 'bob', confirm: email.toUpperCase(), action: 'delete'});
  await expect(alice.getByRole('button', {name: 'Delete…'})).toHaveCount(0);
  // Resetting a member's computer requires typing their email and submits to reset_computer.
  await alice.locator('.company-person-summary').click();
  await alice.getByRole('button', {name: 'Reset computer…'}).click();
  await expect(alice).toContainText('cannot be recovered');
  await expect(alice.getByRole('button', {name: 'Reset computer'})).toBeDisabled();
  await alice.getByLabel('Type alice@example.test to confirm').fill('wrong@example.test');
  await expect(alice.getByRole('button', {name: 'Reset computer'})).toBeDisabled();
  await alice.getByLabel('Type alice@example.test to confirm').fill('ALICE@example.test');
  await alice.getByRole('button', {name: 'Reset computer'}).click();
  const resetSub = await page.evaluate(() => (window as any).submitted);
  expect(resetSub.action).toBe('/people/computer-reset');
  expect(resetSub.body).toEqual({csrfmiddlewaretoken: 'csrf', membership: 'alice', confirm: 'ALICE@example.test', command: expect.stringMatching(/^[0-9a-f-]{36}$/)});
  await page.locator('#person-self .company-person-summary').click();
  await expect(page.locator('#person-self').getByRole('button', {name: 'Reset computer…'})).toHaveCount(0);
  // ADR 0150 slice 2: a deleted member whose computer is not yet freed offers only the retry.
  const carol = page.locator('#person-carol');
  await carol.locator('.company-person-summary').click();
  await expect(carol).toContainText('Their computer couldn\'t be removed yet');
  for (const name of ['Suspend', 'Reactivate', 'Delete…', 'Reset computer…']) await expect(carol.getByRole('button', {name, exact: true})).toHaveCount(0);
  await carol.getByRole('button', {name: 'Retry freeing the computer'}).click();
  expect(await page.evaluate(() => (window as any).submitted.body)).toEqual({csrfmiddlewaretoken: 'csrf', membership: 'carol', action: 'free'});
  await page.getByText('Invite a person', {exact: true}).click();
  await expect(page.getByText('Create a private sign-in link, shown once and valid for 24 hours.')).toBeVisible();
  await page.getByLabel('Email', {exact: true}).fill('new@example.test');
  await page.getByLabel('Invitation role').selectOption('network_admin');
  await page.getByRole('button', {name: 'Create invitation'}).click();
  expect(await page.evaluate(() => (window as any).submitted)).toEqual({action: '/people/invite', body: {csrfmiddlewaretoken: 'csrf', email: 'new@example.test', role: 'network_admin'}});
  await page.evaluate(() => window.dispatchEvent(new Event('platform-signed-out')));
  await expect(page.locator('#company-overview-view')).toBeEmpty();
  await expect(page.locator('#company-people-view')).toBeEmpty();
});

test('People lists pending invitations and revokes one', async ({page}) => {
  await companyShell(page);
  const pending = page.getByRole('region', {name: 'Pending invitations'});
  await expect(pending).toContainText('Pending invitations (1)');
  await expect(pending).toContainText('waiting@example.test');
  await expect(pending).toContainText('Invited by Admin');
  await pending.getByRole('button', {name: 'Revoke the invitation for waiting@example.test'}).click();
  expect(await page.evaluate(() => (window as any).submitted)).toEqual({action: '/people/invitations/revoke', body: {csrfmiddlewaretoken: 'csrf', invitation: 'inv-1'}});
});

test('Company computer sizes: every member sees theirs, and an administrator sets any member and the default', async ({page}) => {
  await companyShell(page);
  await expect(page.locator('#overview-computer-size')).toHaveText('Small · 4 GB memory, 4 processors (company default)');
  const self = page.locator('#person-self');
  await self.locator('.company-person-summary').click();
  await expect(self.getByLabel('Computer of Admin')).toHaveValue('');
  await expect(self.getByLabel('Computer of Admin').locator('option').first()).toHaveText('Company default (Small · 4 GB memory, 4 processors)');
  await expect(self.getByRole('button', {name: 'Save size'})).toBeDisabled();
  await self.getByLabel('Computer of Admin').selectOption('medium');
  await self.getByRole('button', {name: 'Save size'}).click();
  expect(await page.evaluate(() => (window as any).submitted)).toEqual({action: '/people/size', body: {csrfmiddlewaretoken: 'csrf', membership: 'self', size: 'medium'}});
  await page.locator('#person-alice .company-person-summary').click();
  await page.locator('#person-alice').getByLabel('Computer of Alice').selectOption('large');
  await page.locator('#person-alice').getByRole('button', {name: 'Save size'}).click();
  expect(await page.evaluate(() => (window as any).submitted.body)).toEqual({csrfmiddlewaretoken: 'csrf', membership: 'alice', size: 'large'});
  const defaults = page.locator('#company-computer-size');
  // docs/editions.md: an open size has no rate, so the open text names none.
  await expect(defaults).not.toContainText('own rate');
  await expect(defaults.getByRole('button', {name: 'Save default'})).toBeDisabled();
  await defaults.getByLabel('Company default').selectOption('medium');
  await defaults.getByRole('button', {name: 'Save default'}).click();
  expect(await page.evaluate(() => (window as any).submitted)).toEqual({action: '/company/size', body: {csrfmiddlewaretoken: 'csrf', size: 'medium'}});
});

test('Company fits phone width and explains disabled invitations', async ({page}) => {
  await page.setViewportSize({width: 375, height: 812});
  await companyShell(page, false);
  await page.getByText('Invite a person', {exact: true}).click();
  await expect(page.locator('#people-invite-disabled')).toBeVisible();
  await expect(page.locator('#people-invite-form')).toHaveCount(0);
  expect(await page.locator('#settings').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  await page.getByLabel('Find people').fill('Alice');
  await page.locator('#person-alice .company-person-summary').click();
});

test('Company overview does not create a People editor for a restricted role', async ({page}) => {
  await companyShell(page, false, false);
  await expect(page.locator('#overview-network')).toContainText('Policy saved Oct 15');
  await expect(page.locator('#overview-network')).not.toContainText('revision');
  await expect(page.locator('#company-people-view')).toBeEmpty();
});

test('skills: existing attachment controls remain available, with no separate Hub link', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    const root = document.createElement('div'); root.id = 'chat-skills-root'; document.body.append(root);
    w.calls = [];
    const pdf = {name: 'pdf', description: 'Read and fill PDFs. <img src=x onerror=alert(1)>', identifier: 'anthropics/skills/skills/pdf', source: 'github', trust_level: 'trusted', scan_verdict: 'safe'};
    w.skills = w.PlatformChatView.mountSkills(root, {
      remind: async (conversation: string, name: string) => { w.calls.push(['remind', conversation, name]); },
      detach: async (conversation: string, name: string) => { w.calls.push(['detach', conversation, name]); },
    });
    w.skills.update('one', [pdf]);
    w.skills.bot('shared', false, []);
  });
  const attached = page.locator('#chat-skill-attached');
  await expect(attached.getByRole('button', {name: /pdf/})).toBeVisible();
  await expect(attached.locator('img')).toHaveCount(0);
  await expect(page.getByRole('link', {name: 'Browse skills in Skills Hub'})).toHaveCount(0);
  await expect(page.getByRole('searchbox', {name: 'Search Hermes skills'})).toHaveCount(0);
  await attached.getByRole('button', {name: /pdf/}).click();
  await expect(page.locator('.skill-note')).toContainText('Reminded the agent about pdf');
  await attached.getByRole('button', {name: 'Detach', exact: true}).click();
  await expect(page.locator('.skill-note')).toContainText('Detached pdf');
  await expect(page.locator('#chat-skill-company')).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).calls)).toEqual([
    ['remind', 'one', 'pdf'], ['detach', 'one', 'pdf']]);
  // ADR 0269: on an agent that the member does not own, the page says who can change its skills and offers no attachment.
  await page.evaluate(() => (window as any).skills.update('one', []));
  await expect(page.getByText("Only this agent's owner can change its skills.")).toBeVisible();
  await expect(page.locator('#chat-skill-attached')).toHaveCount(0);
});

test('skills drawer: one list has one switch for each skill of an owned agent', async ({page}) => {
  // At tablet width a skill's text opens in its row; a wider screen opens it beside the chat (app.spec.ts).
  await page.setViewportSize({width: 1000, height: 800});
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    const root = document.createElement('div'); root.id = 'chat-skills-root'; document.body.append(root);
    w.calls = [];
    const docx = {name: 'docx', description: 'Word files.', identifier: 'platform:abc@3', source: 'platform', trust_level: 'trusted', scan_verdict: 'safe'};
    w.skills = w.PlatformChatView.mountSkills(root, {
      remind: async () => {}, detach: async () => {}, selectForBot: async () => ({}),
      removeFromBot: async (bot: string, name: string, source: string) => { w.calls.push(['off', bot, name, source]); },
      catalog: async (query: string) => { w.calls.push(['search', query]);
        return [{name: 'docx', description: 'Word files.', scope: 'platform'}, {name: 'recap', description: 'Meeting notes.', scope: 'company'},
          {name: 'copied', description: 'From the hub.', scope: 'platform', hub: true}]; },
      publicSkills: async (query: string) => { w.calls.push(['public', query]);
        if (query === 'off') return {skills: [], error: 'Public skills are off for this company.'};
        const blocked = {name: 'lost', description: 'Blocked.', identifier: 'x/lost', source: 'x',
          installable: false, reason: 'The source did not provide a publisher identity.'};
        if (query === 'lost') return {error: null, skills: [blocked]};
        if (query === 'empty') return {error: null, skills: []};
        return {error: null, skills: [
          blocked,
          {name: 'web', description: 'Search.', identifier: 'official/web', source: 'official', source_label: 'Official Hermes',
            installable: true, reason: ''},
          {name: 'gmail', description: 'Read mail.', identifier: 'skills-sh/googleworkspace/cli/gws-gmail-read',
            source: 'skills.sh', source_label: 'googleworkspace/cli', installable: true, reason: '',
            install_test: {url: 'https://github.com/googleworkspace/cli/blob/tested/skills/gws-gmail-read/SKILL.md',
              description: 'The checkout tested installation and file contents only.'}},
          {name: 'flaky', description: 'No reply.', identifier: 'x/flaky', source: 'x', installable: true, reason: ''}]}; },
      installPublic: async (bot: string, identifier: string) => { w.calls.push(['install', bot, identifier]);
        if (identifier === 'x/flaky') throw new Error('lost reply'); },
      skillText: async (scope: string, name: string) => { w.calls.push(['read', scope, name]);
        if (name === 'recap') throw new Error('gone'); return '# Word files\nUse <b>this</b>.'; },
      addToBot: async (bot: string, name: string) => { w.calls.push(['on', bot, name]); return {}; },
      updateSkill: async (bot: string, name: string) => { w.calls.push(['update', bot, name]); },
      personal: {list: async () => w.yours, select: async (bot: string, name: string) => { w.calls.push(['mine on', bot, name]); return {}; },
        remove: async () => {}, forget: async () => {}, botName: () => 'this agent'},
    });
    w.yours = [{name: 'brief', description: 'My brief.'}];
    w.skills.update('one', []);
    w.skills.bot('b1', true, [docx]);
  });
  const root = page.locator('#chat-skills-root');
  const on = root.getByRole('switch', {name: 'docx'}), off = root.getByRole('switch', {name: 'recap'});
  await expect(on).toHaveAttribute('aria-checked', 'true');
  // The list opens on the skills that are on.
  await expect(root.getByRole('button', {name: 'On for this agent'})).toHaveAttribute('aria-pressed', 'true');
  await expect(off).toHaveCount(0);
  await root.getByRole('button', {name: 'All', exact: true}).click();
  await expect(off).toHaveAttribute('aria-checked', 'false');
  // Order 5: the member's own skills and a newer revision are in the same list.
  await expect(root.locator('.agent-skill')).toHaveCount(4);
  await expect(root.locator('.agent-skill').first()).toContainText('brief');
  await expect(root.locator('.agent-skill').first()).toContainText('Yours');
  // The Platform filter keeps the Platform skills, on or off, and drops the member's own and the company's.
  await root.getByRole('button', {name: 'Platform', exact: true}).click();
  await expect(root.locator('.agent-skill .agent-skill-name')).toHaveText(['docx', 'copied']);
  await expect(on).toHaveAttribute('aria-checked', 'true');
  await root.getByRole('button', {name: 'All', exact: true}).click();
  // A row opens the skill's text as plain text. A hub skill has no text here yet.
  await root.getByRole('button', {name: 'docx', exact: true}).click();
  await expect(root.locator('.agent-skill-body pre')).toHaveText('# Word files\nUse <b>this</b>.');
  await root.getByRole('button', {name: 'recap', exact: true}).click();
  await expect(root.locator('.agent-skill-body')).toHaveText("This skill's text is unavailable. Try again.");
  await root.getByRole('button', {name: 'recap', exact: true}).click();
  await expect(root.locator('.agent-skill-body')).toHaveCount(0);
  await expect(root.getByRole('switch', {name: 'copied'})).toHaveAttribute('aria-checked', 'false');
  await expect(root.getByRole('button', {name: 'copied', exact: true})).toHaveCount(0);
  await page.evaluate(() => (window as any).skills.updates(['docx']));
  await root.getByRole('button', {name: 'Update docx'}).click();
  await expect(page.locator('.skill-note')).toContainText('Updated docx');
  await expect(root.locator('.agent-skill').filter({hasText: 'recap'})).toContainText('Company');
  // One meaning of on: no attach section, no raw identifier and no scan label.
  await expect(root.getByText('ATTACHED TO THIS CONVERSATION')).toHaveCount(0);
  await expect(root).not.toContainText('platform:abc@3');
  await expect(root).not.toContainText('scan');
  await expect(root).toContainText('can still look up');
  // No row offers to use a skill on every turn.
  await expect(root.getByRole('checkbox', {name: /^Always use/})).toHaveCount(0);
  await off.click();
  await expect(page.locator('.skill-note')).toContainText('recap is on for this agent');
  await on.click();
  await expect(page.locator('.skill-note')).toContainText('docx is off for this agent');
  await root.getByRole('button', {name: 'On for this agent'}).click();
  await expect(root.locator('.agent-skill')).toHaveCount(2);
  await root.getByRole('button', {name: 'All', exact: true}).click();
  await root.getByRole('searchbox', {name: 'Search skills'}).fill('meet');
  await expect.poll(async () => (await page.evaluate(() => (window as any).calls)).some((row: string[]) => row[0] === 'search' && row[1] === 'meet')).toBe(true);
  // A public skill keeps its own action, and nothing leaves the install until the member searches.
  await root.getByRole('searchbox', {name: 'Search skills'}).fill('');
  await root.getByRole('button', {name: 'Public', exact: true}).click();
  await expect(root).toContainText('Enter a search to find public skills.');
  await expect(root.getByRole('switch')).toHaveCount(0);
  await root.getByRole('searchbox', {name: 'Search skills'}).fill('off');
  await expect(root.getByRole('status').filter({hasText: 'off for this company'})).toBeVisible();
  await root.getByRole('searchbox', {name: 'Search skills'}).fill('web');
  await expect(root.getByText('Official Hermes', {exact: true})).toBeVisible();
  await expect(root.getByText('googleworkspace/cli', {exact: true})).toBeVisible();
  await expect(root.getByRole('link', {name: 'Revision tested by Dezk'})).toHaveAttribute('href',
    'https://github.com/googleworkspace/cli/blob/tested/skills/gws-gmail-read/SKILL.md');
  await expect(root.getByText('The checkout tested installation and file contents only.')).toBeVisible();
  await root.getByRole('button', {name: 'Ask agent to install web'}).click();
  await expect(root.locator('.agent-skill').filter({hasText: 'web'})).toContainText('Installation requested.');
  await expect(root.getByRole('button', {name: 'Ask agent to install web'})).toBeDisabled();
  const unavailable = root.getByText('Unavailable results (1)', {exact: true});
  await expect(unavailable).toBeVisible();
  await expect(root.getByText('lost', {exact: true})).toBeHidden();
  await unavailable.press('Enter');
  await expect(root.getByText('lost', {exact: true})).toBeVisible();
  await expect(root.getByText('The source did not provide a publisher identity.')).toBeVisible();
  await expect(root.getByRole('button', {name: 'Ask agent to install lost'})).toHaveCount(0);
  await root.getByRole('button', {name: 'Ask agent to install flaky'}).click();
  await expect(root.getByRole('button', {name: 'Ask agent to install flaky'})).toHaveText('Check chat');
  await expect(root.getByRole('button', {name: 'Ask agent to install flaky'})).toBeDisabled();
  await root.getByRole('searchbox', {name: 'Search skills'}).fill('lost');
  await expect(root.getByRole('status').filter({hasText: 'No matching skills can be installed.'})).toBeVisible();
  await expect(unavailable).toBeVisible();
  await expect(root.getByText('lost', {exact: true})).toBeHidden();
  await root.getByRole('searchbox', {name: 'Search skills'}).fill('empty');
  await expect(root.getByRole('status').filter({hasText: 'No matching skills.'})).toBeVisible();
  await expect(unavailable).toHaveCount(0);
  const calls = await page.evaluate(() => (window as any).calls);
  expect(calls.filter((row: unknown[]) => row[0] === 'public').map((row: string[]) => row[1])).toEqual(['off', 'web', 'lost', 'empty']);
  expect(calls.filter((row: unknown[]) => row[0] === 'install')).toEqual([['install', 'b1', 'official/web'], ['install', 'b1', 'x/flaky']]);
  expect(calls.filter((row: unknown[]) => !['search', 'read', 'public', 'install'].includes(row[0] as string))).toEqual([['update', 'b1', 'docx'], ['on', 'b1', 'recap'],
    ['off', 'b1', 'docx', 'platform']]);
});

test('company plugins: an editor whose stored group is no longer active says so before saving', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    const plugins = document.createElement('div'); document.body.append(plugins);
    w.PlatformChatView.mountCompanyPlugins(plugins, {
      company: 'Fixture Company', add: '/company/plugin', teams: [{id: 't1', name: 'Engineering'}], hooks: [], scanner: true,
      rows: [{name: 'lint', version: '1.0', description: 'Lint.', revision: 1, enabled: true, digest: 'abc', scan_verdict: 'safe', acknowledged: false,
        findings: [], files: [], tools: [], tools_json: '[]', hooks: [], audience: 'teams a retired team', audience_value: 'teams', team_ids: ['t9'],
        registered: 'Sep 23, 10:00 by Sam', enable: '/company/plugin/lint/enable', update: '/company/plugin/lint/update'}],
    }, 'csrf');
  });
  const notice = 'A removed group is still assigned here and applies to no one. It is left out when you save; choose current groups or everyone.';
  await page.locator('#company-plugin-lint').getByRole('button', {name: 'Edit lint'}).click();
  await expect(page.locator('#company-plugin-lint form').getByText(notice)).toHaveCount(1);
});

test('React authentication shell keeps native credentials and CSRF out of client state', async ({page}) => {
  const posts: string[] = [];
  let state = '"username":"remembered@example.test","invalid":true';
  await page.route('https://chat.test/accounts/login/**', async route => {
    if (route.request().method() === 'POST') { posts.push(route.request().postData() || ''); await route.fulfill({status: 200, body: 'ok'}); return; }
    await route.fulfill({contentType: 'text/html', body: `<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"></head><body>
      <div id="auth-shell-view"><form><input name="csrfmiddlewaretoken" value="csrf-value"></form></div>
      <script id="auth-shell-data" type="application/json">{"mode":"login","extensions":{"offered":${JSON.stringify(offered)}},"passwordResetUrl":"/accounts/password/recovery/",${state}}</script></body></html>`});
  });
  const open = async () => {
    await page.goto('https://chat.test/accounts/login/?next=/');
    await page.addStyleTag({content: script('home.css')});
    await page.addScriptTag({content: script('chat-assets/' + bundle)});
    await page.addScriptTag({content: script('auth.js')});
  };
  const kept = async () => (await page.context().cookies('https://chat.test/accounts/login/')).filter(cookie => cookie.name === 'dezk_last_sign_in');
  await page.setViewportSize({width: 375, height: 812});
  await open();
  await expect(page.getByRole('alert')).toContainText('not recognized');
  await expect(page.getByRole('alert')).toHaveClass(/submit-refused/);
  await expect(page.getByLabel('Email or username')).toHaveValue('remembered@example.test');
  await expect(page.getByRole('link',{name:'Forgot your password?',exact:true})).toHaveAttribute('href','/accounts/password/recovery/');
  // The owner (2026-12-18): nothing is kept unless the person chooses it, and the choice stays in the browser.
  const remember = page.getByLabel('Remember me on this device');
  await expect(remember).not.toBeChecked();
  await expect(page.getByText('Remembers how you sign in here for next time.')).toBeVisible();
  // The owner (2026-12-19): the box is above every way to sign in, outside the password form.
  expect(await remember.evaluate(box => [!!box.closest('form'),
    !!(box.compareDocumentPosition(document.getElementById('id_username')!) & Node.DOCUMENT_POSITION_FOLLOWING)])).toEqual([false, true]);
  await remember.check();
  await expect(page.getByText('Do not use this on a shared computer.')).toBeVisible();
  // Non-password refusals keep the checked choice across retry renders.
  state = '"username":"remembered@example.test","invalid":false,"adminRequired":true';
  await open();
  await expect(remember).toBeChecked();
  expect(await page.evaluate(() => sessionStorage.getItem('dezk-remember-sign-in'))).toBe('1');
  await page.getByLabel('Password').fill('browser-only-password');
  await page.getByRole('button', {name: /Sign in/}).click();
  await expect.poll(() => posts.length).toBe(1);
  expect([...new URLSearchParams(posts[0]).entries()]).toEqual([['csrfmiddlewaretoken', 'csrf-value'],
    ['username', 'remembered@example.test'], ['password', 'browser-only-password']]);
  expect(await page.evaluate(() => sessionStorage.getItem('dezk-remember-sign-in'))).toBe('1');
  // The choice is of one attempt: a new sign-in page without a kept hint shows the box clear, so the next person never
  // inherits it.
  state = '"username":"","invalid":false';
  await open();
  await expect(remember).not.toBeChecked();
  // CASA 6.6.1: after a sign-out every stored item goes, but the hint cookie that the person chose to keep stays, and
  // the page shows the last sign-in with the choice still made.
  await page.context().addCookies([{name: 'dezk_last_sign_in', value: encodeURIComponent('{"method":"password","name":"alice"}'),
    url: 'https://chat.test/accounts/login/'}]);
  await page.evaluate(() => localStorage.setItem('ap.0123456789abcdef01234567.preview.bot', 'Message text'));
  state = '"username":"","invalid":false,"clearStorage":true';
  await open();
  await expect(page.locator('.auth-last')).toContainText('You last signed in here as alice.');
  await expect(page.locator('.auth-last')).not.toContainText('On a shared computer');
  await expect(page.getByLabel('Email or username')).toHaveValue('alice');
  await expect(remember).toBeChecked();
  expect(await page.evaluate(() => [Object.keys(localStorage), sessionStorage.getItem('dezk-remember-sign-in')])).toEqual([[], '1']);
  expect(await page.locator('body').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  // Standalone sign-in routes reflect and toggle the same tab choice and clear the hint on /accounts/login/.
  await page.route('https://chat.test/accounts/other/', route => route.fulfill({contentType: 'text/html', body: `<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"></head><body>
    <main class="login-card auth-card"><div id="auth-remember-view" data-login-url="/accounts/login/"></div><form></form></main></body></html>`}));
  await page.goto('https://chat.test/accounts/other/');
  await page.addStyleTag({content: script('home.css')});
  await page.addScriptTag({content: script('chat-assets/' + bundle)});
  await page.addScriptTag({content: script('auth.js')});
  await expect(remember).toBeChecked();
  expect(await page.locator('body').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  await remember.uncheck();
  expect([await kept(), await page.evaluate(() => sessionStorage.getItem('dezk-remember-sign-in'))]).toEqual([[], null]);
  await remember.check();
  expect(await page.evaluate(() => sessionStorage.getItem('dezk-remember-sign-in'))).toBe('1');
  await page.context().addCookies([{name: 'dezk_last_sign_in', value: encodeURIComponent('{"method":"password","name":"alice"}'),
    url: 'https://chat.test/accounts/login/'}]);
  // Another person clears the box and keeps the hint of the person who chose it; clearing the box forgets the hint.
  await open();
  await page.getByRole('button', {name: 'Not you? Use another account'}).click();
  await expect(remember).not.toBeChecked();
  expect(await kept()).toHaveLength(1);
  await remember.check();
  await remember.uncheck();
  await expect(page.locator('.auth-last')).toHaveCount(0);
  expect([await kept(), await page.evaluate(() => sessionStorage.getItem('dezk-remember-sign-in'))]).toEqual([[], null]);
});

test('React invitation and ended-session recovery remain usable at phone width', async ({page}) => {
  await page.route('https://chat.test/**', route => route.fulfill({contentType: 'text/html', body: `<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"></head><body>
    <div class="app"><main>Workspace</main></div><div id="session-recovery-view" data-login-url="/accounts/login/"></div>
    <div id="auth-shell-view"></div><script id="auth-shell-data" type="application/json">{"mode":"invitation-created","invitationUrl":"https://chat.test/accounts/example/start?invitation=private-token","invitedRole":"Member","homeUrl":"/"}</script></body></html>`}));
  await page.setViewportSize({width: 375, height: 812});
  await page.goto('https://chat.test/invitation');
  await page.addStyleTag({content: script('home.css')});
  await page.addScriptTag({content: script('chat-assets/' + bundle)});
  await page.addScriptTag({content: script('auth.js')});
  await expect(page.getByRole('heading', {name: 'Invitation created.'})).toBeVisible();
  await expect(page.getByRole('link', {name: /private-token/})).toHaveAttribute('href', /private-token/);
  await expect(page.getByRole('button', {name: 'Copy invitation link'})).toBeVisible();
  // CASA 6.6.1: when the page finds that the session ended, every stored item goes, the choice to keep the last
  // sign-in too (the sign-in page restores it from the hint cookie that the person chose to keep).
  await page.evaluate(() => { localStorage.setItem('dezk.read-aloud.member-1', '{}');
    sessionStorage.setItem('dezk-remember-sign-in', '1');
    sessionStorage.setItem('draft', 'private text'); });
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform-signed-out', {detail: {reason: 'idle'}})));
  expect(await page.evaluate(() => [Object.keys(localStorage), sessionStorage.length]))
    .toEqual([[], 0]);
  const ended = page.getByRole('alertdialog');
  await expect(ended.getByRole('heading', {name: 'Your sign-in has ended.'})).toBeVisible();
  await expect(ended.getByRole('link', {name: /Sign in again/})).toHaveAttribute('href', '/accounts/login/');
  expect(await ended.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
});


test('a refused conversation stream backs off and a sustained not-found ends it', async ({page}) => {
  // A stream the host keeps refusing used to reconnect every 1.5 s forever.
  await shell(page);
  const conversation = '20000000-0000-4000-8000-000000000001';
  let streams = 0;
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'create') result = conversation;
    if (action === 'conversation_bot') result = {bot: null, bot_version: null, name: null};
    if (action === 'history_page') result = {turns: [turn(1)], next_before: null};
    if (action === 'stream_page') { streams++; return route.fulfill({status: 404}); }
    return route.fulfill({json: result});
  });
  await page.clock.install();
  await page.evaluate(() => {
    // Pin midpoint jitter: maximum jitter can put the terminal retry after 90 s.
    Math.random = () => 0.5;
    const observed = window as typeof window & {streamStatusUpdates: number};
    observed.streamStatusUpdates = 0;
    new MutationObserver(() => {
      const status = document.querySelector('#chat-status')?.textContent;
      if (status === 'Connection interrupted. Reconnecting…' || status === 'Unavailable')
        observed.streamStatusUpdates++;
    }).observe(document.querySelector('#chat-status')!, {childList: true, subtree: true, characterData: true});
  });
  await page.addScriptTag({content: harness('chat.js')});
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  const handled = () => page.evaluate(() => (window as typeof window & {streamStatusUpdates: number}).streamStatusUpdates);
  await expect.poll(handled).toBe(1);
  for (let second = 0; second < 90; second++) {
    await page.clock.runFor(1000);
    // Let the browser handle each refused response before advancing its clock.
    await expect.poll(async () => (await handled()) >= streams).toBe(true);
  }
  // Preserve main's bounded wait for the last asynchronous refusal.
  await expect.poll(async () => { await page.clock.runFor(1000);
    return page.getByText('This conversation is no longer available.', {exact: false}).isVisible(); }, {timeout: 20000}).toBe(true);
  const ended = streams;
  expect(ended).toBeLessThanOrEqual(10);  // a fixed 1.5 s retry made about 60 in 90 s
  for (let second = 0; second < 120; second++) await page.clock.runFor(1000);
  expect(streams).toBe(ended);
});

test('a followed link is asked again while the host is still publishing the login', async ({page}) => {
  // A link followed during the first seconds after a restart dead-ended.
  await shell(page);
  const first = '20000000-0000-4000-8000-000000000001', linked = '20000000-0000-4000-8000-000000000002';
  let refusals = 2;
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    const body = route.request().postDataJSON() || {};
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'create') result = first;
    if (action === 'conversation_bot') result = {bot: null, bot_version: null, name: null};
    if (action === 'history_page') {
      if (body.conversation === linked && refusals > 0) { refusals--; return route.fulfill({status: 404}); }
      result = {turns: [turn(body.conversation === linked ? 2 : 1)], next_before: null};
    }
    if (action === 'stream_page') return route.fulfill({status: 503});
    return route.fulfill({json: result});
  });
  await page.addScriptTag({content: harness('chat.js')});
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  await page.evaluate(id => { location.hash = 'conversation=' + id; }, linked);
  await expect(page.getByText('Question 2', {exact: true})).toBeVisible({timeout: 10000});
  await expect(page.locator('#chat-history')).toHaveAttribute('data-conversation', linked);
  expect(refusals).toBe(0);
});

test('shown and attached files preview by type and nothing they carry runs in the page', async ({page}) => {
  // ADR 0145 tests 7 and 9.
  await shell(page);
  const id = (n: number) => `40000000-0000-4000-8000-00000000000${n}`;
  const files: Record<string, {type: string; name: string; body: string}> = {
    [id(1)]: {type: 'text/html', name: 'page.html', body: '<h1>Report page</h1><script>parent.pwned = 1</script><form action="https://evil.test"><input name="q"></form>'},
    [id(2)]: {type: 'image/svg+xml', name: 'logo.svg', body: '<svg xmlns="http://www.w3.org/2000/svg" onload="parent.pwned = 2" width="10" height="10"><script>parent.pwned = 3</script></svg>'},
    [id(3)]: {type: 'text/markdown', name: 'notes.md', body: '# Notes heading\n\n- first point'},
    [id(4)]: {type: 'text/csv', name: 'data.csv', body: 'name,total\nalpha,3\n'},
    [id(7)]: {type: 'text/html', name: 'chart.html', body: '<html><head><meta charset="utf-8"></head><body><div><script>parent.pwned = 4</script><div id="plot"></div></div></body></html>'},
  };
  const turns = [{...turn(1), attachments: [{id: id(5), name: 'plan.txt', size: 9}, {id: id(6), name: 'gone.txt', size: 4}],
    shown: Object.entries(files).map(([file, item]) => ({id: file, name: item.name, title: item.name, type: item.type, size: item.body.length}))}] as Turn[];
  const reads: unknown[] = [];
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    if (action === 'files') {
      const body = route.request().postDataJSON();
      reads.push(body);
      expect(route.request().headers()['x-csrftoken']).toBe('csrf');
      if (body.attachment === id(5)) return route.fulfill({body: 'Plan text', headers: {'X-File-Type': 'text/plain', 'X-File-Name': 'plan.txt'}, contentType: 'application/octet-stream'});
      const item = files[body.file];
      if (!item) return route.fulfill({status: 404, body: ''});
      return route.fulfill({body: item.body, headers: {'X-File-Type': item.type, 'X-File-Name': item.name}, contentType: 'application/octet-stream'});
    }
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'create') result = '20000000-0000-4000-8000-000000000001';
    if (action === 'conversation_bot') result = {bot: null, bot_version: null, name: null};
    if (action === 'history_page') result = {turns, next_before: null};
    if (action === 'stream_page') return route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify({turns, next_before: null}) + '\n\n'});
    await route.fulfill({json: result});
  });
  await page.addScriptTag({content: harness('chat.js')});
  const html = page.getByRole('region', {name: 'File page.html'});
  await expect(html.locator('iframe')).toHaveAttribute('sandbox', '');
  await expect(page.frameLocator('iframe[title="page.html"]').getByRole('heading', {name: 'Report page'})).toBeVisible();
  await expect(html).toContainText('Shown without its scripts');
  // A file with nothing to show without its scripts says so, in place of an empty frame.
  const chart = page.getByRole('region', {name: 'File chart.html'});
  await expect(chart).toContainText('This page needs its scripts, so it cannot be shown here.');
  await expect(chart.locator('iframe')).toHaveCount(0);
  const svg = page.getByRole('region', {name: 'File logo.svg'});
  // An SVG preview is a data URL (opaque origin), never a blob URL of the platform origin.
  await expect(svg.locator('img')).toHaveAttribute('src', /^data:image\/svg\+xml;base64,/);
  await expect(page.getByRole('region', {name: 'File notes.md'}).getByRole('listitem')).toHaveText('first point');
  await expect(page.getByRole('region', {name: 'File data.csv'}).getByRole('cell', {name: 'alpha'})).toBeVisible();
  expect(await page.evaluate(() => (window as any).pwned)).toBeUndefined();
  // An attached file's chip opens the same preview; a missing one falls back to download.
  await page.getByRole('button', {name: '📎 plan.txt'}).click();
  await expect(page.getByRole('region', {name: 'File plan.txt'})).toContainText('Plan text');
  const dataCsv = page.getByRole('region', {name: 'File data.csv'});
  await dataCsv.getByRole('button', {name: 'More actions'}).click();
  const [download] = await Promise.all([page.waitForEvent('download', {timeout: 3000}),
    page.getByRole('menu', {name: 'More actions for data.csv'}).getByRole('menuitem', {name: 'Download'}).click()]);
  expect(download.suggestedFilename()).toBe('data.csv');
  // A browser does not report whether its save completed.
  await expect(dataCsv).toContainText('Download started — check your downloads');
  await page.getByRole('button', {name: '📎 gone.txt'}).click();
  const gone = page.getByRole('region', {name: 'File gone.txt'});
  await gone.getByRole('button', {name: 'More actions'}).click();
  await page.getByRole('menu', {name: 'More actions for gone.txt'}).getByRole('menuitem', {name: 'Download'}).click();
  await expect(gone).toContainText('This file is no longer available.');
  expect(reads).toContainEqual(expect.objectContaining({message: turn(1).message, file: id(1)}));
  expect(await page.evaluate(() => (window as any).pwned)).toBeUndefined();
});

test('large file download shows preparation, blocks duplicate starts, and a failed read restores retry', async ({page}) => {
  await shell(page);
  await page.evaluate(t => {
    const w = window as any;
    w.readCount = 0;
    w.platformFileRead = async () => { throw new Error('File access was refused.'); };
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {actions: {retry() {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}}, loadOlder: async () => {}});
    w.view.update('one', [{...t, shown: [{id: '40000000-0000-4000-8000-000000000001', name: 'manual.pdf', title: 'manual.pdf', type: 'application/pdf', size: 44 * 1024 * 1024}]}], false);
  }, turn(1));
  const card = page.getByRole('region', {name: 'File manual.pdf'});
  const moreBtn = card.getByRole('button', {name: 'More actions'});
  const menu = page.getByRole('menu', {name: 'More actions for manual.pdf'});
  await moreBtn.click();
  const downloadItem = menu.getByRole('menuitem', {name: 'Download', exact: true});
  await expect(downloadItem).toHaveAttribute('title', 'Download');
  await expect(downloadItem.locator('svg.control-icon')).toHaveCount(1);
  await downloadItem.click();
  await expect(card).toContainText('File access was refused.');
  await moreBtn.click();
  await expect(menu.getByRole('menuitem', {name: 'Download', exact: true})).toBeEnabled();
  await page.evaluate(() => {
    const w = window as any;
    w.platformFileRead = (_source: unknown, progress: (received: number, total: number) => void) => {
      w.readCount++; progress(128 * 1024, 44 * 1024 * 1024);
      return new Promise(resolve => { w.finishRead = () => resolve({data: new ArrayBuffer(44 * 1024 * 1024), name: 'manual.pdf', type: 'application/pdf'}); });
    };
  });
  await menu.getByRole('menuitem', {name: 'Download', exact: true}).click();
  await expect(card).toContainText('128 KiB of 44.0 MiB received');
  await expect(moreBtn).toHaveAttribute('aria-busy', 'true');
  await moreBtn.click();
  const busyItem = menu.getByRole('menuitem', {name: 'Downloading…'});
  await expect(busyItem).toBeDisabled();
  await expect(busyItem).toHaveAttribute('title', 'Downloading…');
  await expect(busyItem).toHaveAttribute('aria-busy', 'true');
  await busyItem.evaluate(button => (button as HTMLButtonElement).click());
  expect(await page.evaluate(() => (window as any).readCount)).toBe(1);
  const download = page.waitForEvent('download');
  await page.evaluate(() => (window as any).finishRead());
  await download;
  await expect(card).toContainText('Download started — check your downloads.');
  await expect(card).toContainText('Download started — check your downloads to confirm.');
  await expect(moreBtn).toHaveAttribute('aria-busy', 'false');
  await expect(menu.getByRole('menuitem', {name: 'Download', exact: true})).toBeEnabled();
});

async function pdfCard(page: BrowserPage, viewer: boolean, size = 2048, hold = false) {
  // The browser reports whether it has a built-in PDF viewer.
  await page.addInitScript(enabled => Object.defineProperty(navigator, 'pdfViewerEnabled', {get: () => enabled}), viewer);
  await shell(page);
  await page.evaluate(([t, bytes, wait]) => {
    const w = window as any; w.reads = 0;
    w.platformFileRead = async () => {
      w.reads++;
      if (wait) await new Promise(resolve => { w.finishRead = resolve; });
      return {data: new TextEncoder().encode('%PDF-1.4 manual').buffer, type: 'application/pdf', name: 'manual.pdf'};
    };
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {actions: {retry() {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}}, loadOlder: async () => {}});
    w.view.update('one', [{...t, shown: [{id: '40000000-0000-4000-8000-000000000001', name: 'manual.pdf', title: 'manual.pdf', type: 'application/pdf', size: bytes}]}], false);
  }, [turn(1), size, hold] as const);
  return page.getByRole('region', {name: 'File manual.pdf'});
}


test('a PDF previews in the chat only when asked, reports loading size, and closes back to the card', async ({page}) => {
  const card = await pdfCard(page, true, 44 * 1024 * 1024, true);
  const moreBtn = card.getByRole('button', {name: 'More actions'});
  const menu = page.getByRole('menu', {name: 'More actions for manual.pdf'});
  await expect(card.locator('iframe')).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).reads)).toBe(0);
  await moreBtn.click();
  await menu.getByRole('menuitem', {name: 'Preview'}).click();
  await expect(card).toContainText('Loading the PDF (44.0 MiB)');
  await page.evaluate(() => (window as any).finishRead());
  const inline = card.getByTitle('manual.pdf, PDF preview');
  await expect(inline).toBeVisible();
  expect(await inline.getAttribute('src')).toMatch(/^blob:/);
  await moreBtn.click();
  await expect(menu.getByRole('menuitem', {name: 'Open', exact: true})).toBeVisible();
  await expect(menu.getByRole('menuitem', {name: 'Download', exact: true})).toBeVisible();
  await page.keyboard.press('Escape');
  await card.getByRole('button', {name: 'Larger view'}).click();
  const dialog = page.getByRole('dialog', {name: 'manual.pdf, larger view'});
  await expect(dialog.getByTitle('manual.pdf, PDF larger view')).toBeVisible();
  await expect(inline).toHaveCount(0);
  await dialog.getByRole('button', {name: 'Close'}).click();
  await expect(dialog).toBeHidden();
  await expect(card.getByTitle('manual.pdf, PDF preview')).toBeVisible();
  await moreBtn.click();
  await menu.getByRole('menuitem', {name: 'Hide'}).click();
  await expect(card.locator('iframe')).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).reads)).toBe(1);
});

test('without a built-in PDF viewer the card keeps Open and Download and offers no preview', async ({page}) => {
  const card = await pdfCard(page, false);
  await card.getByRole('button', {name: 'More actions'}).click();
  const menu = page.getByRole('menu', {name: 'More actions for manual.pdf'});
  await expect(menu.getByRole('menuitem', {name: 'Preview'})).toHaveCount(0);
  await expect(menu.getByRole('menuitem', {name: 'Open', exact: true})).toBeVisible();
  await expect(menu.getByRole('menuitem', {name: 'Download', exact: true})).toBeVisible();
});

test('a model service error offers Retry and one Details with its support code', async ({page}) => {
  // An HTTP 500 from the model provider showed "Incomplete" with no Retry and two Details.
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    w.sent = [];
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {
      actions: {retry: async (text: string, attachments?: string[]) => { w.sent.push(text, attachments); return true; }, queue: async () => {}, cancel: async () => {}, feedback: async () => {}},
      loadOlder: async () => {}});
    w.view.update('one', [{...w.turns[0], outcome: 'failed', state: 'retired', chunks: [],
      attachments: [{id: 'file-1', name: 'plan.md', size: 4}],  // A retry keeps the turn's files
      actions: [{type: 'tool_call', round: 1, name: 'terminal', origin: 'host-observed', text: '{}'}],
      failure: {code: 'model-service-error', message: 'The model service had an error. Try again.'}}], false);
  });
  await expect(page.locator('.chat-turn-failure')).toHaveText('The model service had an error. Try again.');
  await expect(page.locator('.chat-turn-status')).toHaveText('Not answered · send it again to retry.');
  await expect(page.locator('.toolchips-header')).toHaveText('1 tool call');
  await expect(page.locator('.chat-failure-code code')).toHaveText('model-service-error');
  await page.getByRole('button', {name: 'Retry'}).click();
  await expect.poll(() => page.evaluate(() => (window as any).sent)).toEqual([await page.evaluate(() => (window as any).turns[0].text), ['file-1']]);
});

test('clarifying-question turns render interactive cards and revert to Markdown once answered', async ({page}) => {
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    w.sent = [];
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {
      actions: {retry: async (text: string, attachments?: string[]) => { w.sent.push(text, attachments); return true; }, queue: async () => {}, cancel: async () => {}, feedback: async () => {}},
      loadOlder: async () => {}});
  });
  // A latest clarifying turn with choices renders an interactive card and hides duplicate bulleted Markdown,
  // then reverts to static Markdown once a follow-up turn arrives.
  await page.evaluate(() => {
    const w = window as any;
    w.sent = [];
    w.view.update('one', [{
      ...w.turns[0], message: '00000000-0000-4000-8000-000000000002', cursor: 2, outcome: 'completed', state: 'completed',
      chunks: ['I checked your contacts.\n\nWhich Alex?\n\n- Alex Chen *(recommended)*\n\n- Alex Rivera\n\nReply with one choice, or type another answer.'],
      clarification: [{question: 'Which Alex?', choices: ['Alex Chen', 'Alex Rivera'], multi_select: false}],
    }], false);
  });
  await expect(page.locator('.clarify-card')).toHaveCount(1);
  await expect(page.locator('.chat-answer')).toHaveText('I checked your contacts.');
  await expect(page.locator('.clarify-recommended')).toHaveText('Recommended');
  const sendAnswer = page.getByRole('button', {name: 'Send answer'});
  await expect(sendAnswer).toBeDisabled();
  await page.locator('.clarify-option', {hasText: 'Alex Chen'}).click();
  await expect(sendAnswer).toBeEnabled();
  await sendAnswer.click();
  await expect.poll(() => page.evaluate(() => (window as any).sent)).toEqual(['Alex Chen', undefined]);
  // Multi-question with multi_select, "Other" custom input, and free-text question.
  await page.evaluate(() => {
    const w = window as any;
    w.sent = [];
    w.view.update('one', [{
      ...w.turns[0], message: '00000000-0000-4000-8000-000000000003', cursor: 3, outcome: 'completed', state: 'completed',
      chunks: ['1. Where should I post?\n\n- Slack *(recommended)*\n\n- Email\n\nReply with one or more choices, or type another answer.\n\n2. Any extra note?'],
      clarification: [
        {question: 'Where should I post?', choices: ['Slack', 'Email'], multi_select: true},
        {question: 'Any extra note?', choices: [], multi_select: false},
      ],
    }], false);
  });
  const sendAnswers = page.getByRole('button', {name: 'Send answers'});
  await expect(sendAnswers).toBeDisabled();
  await page.locator('.clarify-option', {hasText: 'Slack'}).click();
  await page.locator('.clarify-other-toggle').click();
  await expect(page.getByLabel('Other answer for Where should I post?')).toBeFocused();
  await page.getByLabel('Other answer for Where should I post?').fill('Jira');
  await page.getByLabel('Any extra note?').fill('Keep it brief');
  await sendAnswers.click();
  await expect.poll(() => page.evaluate(() => (window as any).sent)).toEqual(['1. Slack, Jira\n2. Keep it brief', undefined]);
  // Multiple free-text questions render an interactive mini-form with placeholders and hide duplicate Markdown.
  await page.evaluate(() => {
    const w = window as any;
    w.sent = [];
    w.view.update('one', [{
      ...w.turns[0], message: '00000000-0000-4000-8000-000000000005', cursor: 5, outcome: 'completed', state: 'completed',
      chunks: ['I need two details.\n\n1. What is the project name?\n\n2. When is the deadline?'],
      clarification: [
        {question: 'What is the project name?', choices: [], multi_select: false, placeholder: 'e.g. Q1 Launch'},
        {question: 'When is the deadline?', choices: [], multi_select: false, placeholder: 'e.g. Friday'},
      ],
    }], false);
  });
  await expect(page.locator('.clarify-card')).toHaveCount(1);
  await expect(page.locator('.chat-answer')).toHaveText('I need two details.');
  await expect(page.getByLabel('What is the project name?')).toHaveAttribute('placeholder', 'e.g. Q1 Launch');
  await expect(page.getByLabel('When is the deadline?')).toHaveAttribute('placeholder', 'e.g. Friday');
  await page.getByLabel('What is the project name?').fill('Launch');
  await page.getByLabel('When is the deadline?').fill('Friday');
  await page.getByRole('button', {name: 'Send answers'}).click();
  await expect.poll(() => page.evaluate(() => (window as any).sent)).toEqual(['1. Launch\n2. Friday', undefined]);
  // Single free-text question with a placeholder renders the card, while a bare single free-text question does not.
  await page.evaluate(() => {
    const w = window as any;
    w.view.update('one', [{
      ...w.turns[0], message: '00000000-0000-4000-8000-000000000006', cursor: 6, outcome: 'completed', state: 'completed',
      chunks: ['When is the deadline?'],
      clarification: [{question: 'When is the deadline?', choices: [], multi_select: false, placeholder: 'e.g. Friday'}],
    }], false);
  });
  await expect(page.locator('.clarify-card')).toHaveCount(1);
  await expect(page.getByLabel('When is the deadline?')).toHaveAttribute('placeholder', 'e.g. Friday');
  await page.evaluate(() => {
    const w = window as any;
    w.view.update('one', [{
      ...w.turns[0], message: '00000000-0000-4000-8000-000000000007', cursor: 7, outcome: 'completed', state: 'completed',
      chunks: ['Can you share more context?'],
      clarification: [{question: 'Can you share more context?', choices: [], multi_select: false}],
    }], false);
  });
  await expect(page.locator('.clarify-card')).toHaveCount(0);
  // Historical clarifying turn renders static Markdown only once a follow-up turn exists.
  await page.evaluate(() => {
    const w = window as any;
    w.view.update('one', [
      {
        ...w.turns[0], message: '00000000-0000-4000-8000-000000000002', cursor: 2, outcome: 'completed', state: 'completed',
        chunks: ['Which Alex?\n\n- Alex Chen *(recommended)*\n\n- Alex Rivera\n\nReply with one choice, or type another answer.'],
        clarification: [{question: 'Which Alex?', choices: ['Alex Chen', 'Alex Rivera'], multi_select: false}],
      },
      {...w.turns[0], message: '00000000-0000-4000-8000-000000000004', cursor: 4, text: 'Alex Chen', outcome: 'completed', state: 'completed', chunks: ['Booked with Alex Chen.']},
    ], false);
  });
  await expect(page.locator('.clarify-card')).toHaveCount(0);
  await expect(page.locator('.chat-answer').first()).toContainText('Alex Chen');
});


test('a failed read names its service and links to Connections instead of the not-grounded banner', async ({page}) => {
  // "Reconnect it below" pointed nowhere, and an MCP connector had the name of another provider.
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    w.view.update('one', [{...w.turns[0], outcome: 'failed', chunks: ['I could not read your mail.'],
      failure: {code: 'answer-not-grounded', message: 'The agent answered without reading the connected account this request needed.'},
      connector_health: [{name: 'connector.mail', outcome: 'credential-expired'},
        {name: 'connector.gitlab-mcp.get_project', outcome: 'credential-expired'},
        {name: 'connector.gitlab-mcp.get_project', outcome: 'credential-expired'},
        {name: 'connector.work.calendar', outcome: 'throttled'}]}], false);
  });
  const notices = page.locator('.chat-connector-health');
  // docs/editions.md: the open edition names the first part of the tool.
  await expect(notices).toHaveText([
    'Could not read mail · Your mail connection has expired or was revoked. Reconnect in Connections',
    'Could not read gitlab-mcp · Your gitlab-mcp connection has expired or was revoked. · 2 reads Reconnect in Connections',
    'Could not read work · work is limiting requests right now. Try again in a few minutes.']);
  await expect(page.locator('.chat-ungrounded')).toHaveCount(0);
  await expect(page.locator('.chat-turn-failure')).toHaveCount(0);
  await notices.first().getByRole('button', {name: 'Reconnect in Connections'}).click();
  await expect.poll(() => page.evaluate(() => location.hash)).toContain('connectors');
});

test('the step count includes steps not shown', async ({page}) => {
  // "0 steps the bot took · 2 more not shown".
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    w.view.update('one', [{...w.turns[0], outcome: 'failed', actions: [], actions_omitted: 2,
      failure: {code: 'turn-failed', message: 'Something went wrong.'}}], false);
  });
  // Steps held back from the page are included in the ToolResultList header count.
  await expect(page.locator('.toolchips-header')).toHaveText('2 tool calls · 2 not shown');
  await expect(page.locator('.toolchips-header')).not.toContainText('0 tool calls');
});

test('a Markdown link to a non-web target shows its label as plain text', async ({page}) => {
  // "[Everyone room messages](chat:space/AAAA…)" showed as raw Markdown.
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    w.view.update('one', [{...w.turns[0], chunks: ['See [Everyone room messages](chat:space/AAAA1234) and [the site](https://example.test/x).']}], false);
  });
  const answer = page.locator('.chat-answer');
  await expect(answer).toHaveText('See Everyone room messages and the site.');
  await expect(answer.locator('a')).toHaveCount(1);
  await expect(answer.locator('a')).toHaveAttribute('href', 'https://example.test/x');
});

// Owner report of 2026-10-23: a reply after 32 browser steps showed its JSON
// block as literal fence lines and its inline code as literal backticks.
const BROWSER_REPLY = 'Submitted successfully. The page returned JSON from `https://httpbin.org` showing:\n\n'
  + '```json\n{\n  "form": {\n    "custname": "Ada",\n    "topping": ["bacon", "onion"]\n  }\n}\n```\n\n'
  + 'Note: although `18:30` was entered, the returned `delivery` field was empty.';
const BROWSER_ACTIONS = [
  {type: 'tool_call', round: 1, name: 'browser.read', origin: 'host-observed', text: '{"url": "https://httpbin.org/forms/post"}'},
  {type: 'tool_result', round: 1, name: 'browser.read', origin: 'host-observed', text: 'https://httpbin.org/post {"form": {"custname": "Ada"}}'},
];

for (const outcome of ['completed', 'unverified']) test(`a ${outcome} browser reply streamed in pieces renders its code block and inline code`, async ({page}) => {
  await island(page, 1);
  // The stream stores deltas that split the fence and its lines.
  const cuts = [40, 75, 96, 101, 140, 170];
  const chunks = cuts.map((cut, i) => BROWSER_REPLY.slice(i ? cuts[i - 1] : 0, cut)).concat(BROWSER_REPLY.slice(cuts.at(-1)));
  await page.evaluate(({chunks, outcome, actions}) => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], outcome, chunks, actions};
    w.view.update('one', [...w.turns], false);
  }, {chunks, outcome, actions: BROWSER_ACTIONS});
  const answer = page.locator('.chat-answer');
  await expect(answer).toHaveClass(/\bmd\b/);
  await expect(answer.locator('pre > code')).toHaveText('{\n  "form": {\n    "custname": "Ada",\n    "topping": ["bacon", "onion"]\n  }\n}');
  await expect(answer.locator('pre > code')).toHaveAttribute('data-language', 'json');
  await expect(answer.locator(':not(pre) > code')).toHaveText(['https://httpbin.org', '18:30', 'delivery']);
  await expect(answer).not.toContainText('`');
  await expect(answer.locator('a')).toHaveCount(0);
  await expect(answer.locator('pre')).toHaveCSS('white-space', 'pre');
});

test('a live answer shows an open code block before its closing fence arrives', async ({page}) => {
  await shell(page);
  const live = {...turn(1), state: 'admitted', outcome: 'incomplete', chunks: ['Result:\n\n```\nline one\n  line two']};
  await page.evaluate(turns => {
    const w = window as any;
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {
      actions: {retry: () => {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}}, loadOlder: async () => {},
    });
    w.turns = turns;
    w.view.update('one', turns, false);
  }, [live]);
  await expect(page.locator('.chat-answer pre > code')).toHaveText('line one\n  line two');
  await page.evaluate(() => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], state: 'completed', outcome: 'completed', chunks: [...w.turns[0].chunks, '\n```\nDone.']};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-answer pre > code')).toHaveText('line one\n  line two');
  await expect(page.locator('.chat-answer > p').last()).toHaveText('Done.');
});

test('answer links are absolute http or https, and code, bare domains and other schemes stay text', async ({page}) => {
  await island(page, 1);
  const longUrl = 'https://news.example.test/rss/articles/' + 'abc123'.repeat(40) + '?lang=en';
  const text = [
    'Code: `https://httpbin.org` and ``a `tick` https://example.com``.',
    'Unclosed: https://httpbin.org` here.',
    'Bare: httpbin.org and www.example.com/path.',
    'Relative: [site](httpbin.org) and [root](/admin).',
    'Other: [mail](mailto:a@example.com) [run](javascript:alert(1)) [data](data:text/html,bad) [file](file:///etc/passwd) https://user:secret@evil.example.test/.',
    'Markup: <img src=x onerror="window.injected=true">.',
    `Fine: [docs](https://example.com/docs), https://example.org/a, and ${longUrl}.`,
    'Shown: [bank.example.com/login](https://evil.test/login) and [www.example.org](https://example.org/).',
    '```',
    'https://inside.example/fence',
    '```',
  ].join('\n');
  await page.evaluate(text => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], chunks: [text]};
    w.view.update('one', [...w.turns], false);
  }, text);
  const answer = page.locator('.chat-answer');
  await expect(answer.locator(':not(pre) > code')).toHaveText(['https://httpbin.org', 'a `tick` https://example.com']);
  await expect(answer.locator('pre > code')).toHaveText('https://inside.example/fence');
  const links = answer.locator('a');
  // A label that reads as another host's address shows the host that the link opens.
  await expect(links).toHaveText(['httpbin.org', 'docs', 'example.org', 'news.example.test', 'bank.example.com/login (evil.test)', 'www.example.org']);
  expect(await links.evaluateAll(all => all.map(a => a.getAttribute('href')))).toEqual(
    ['https://httpbin.org/', 'https://example.com/docs', 'https://example.org/a', longUrl, 'https://evil.test/login', 'https://example.org/']);
  await expect(links.nth(3)).toHaveAttribute('title', longUrl);
  expect(await links.evaluateAll(all => all.map(a => [a.getAttribute('target'), a.getAttribute('rel')]))).toEqual(
    Array(6).fill(['_blank', 'noopener noreferrer']));
  await expect(answer.locator('img, script')).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).injected)).toBeUndefined();
  await expect(answer).toContainText('Unclosed: httpbin.org` here.');
  await expect(answer).toContainText('Bare: httpbin.org and www.example.com/path.');
  await expect(answer).toContainText('Relative: [site](httpbin.org) and [root](/admin).');
  await expect(answer).toContainText('Other: mail [run](javascript:alert(1)) data file https://user:secret@evil.example.test/.');
  await expect(answer.locator('code a, pre a')).toHaveCount(0);
  await page.context().route('https://example.com/**', route => route.fulfill({body: 'Synthetic destination'}));
  const [popup] = await Promise.all([page.waitForEvent('popup'), links.filter({hasText: 'docs'}).click()]);
  await popup.waitForLoadState();
  expect(popup.url()).toBe('https://example.com/docs');
  expect(await popup.evaluate(() => window.opener)).toBeNull();
  await popup.close();
});

test('an answer with only a fenced block renders as code', async ({page}) => {
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], chunks: ['~~~\n<b>raw</b>\n~~~']};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-answer pre > code')).toHaveText('<b>raw</b>');
  await expect(page.locator('.chat-answer b')).toHaveCount(0);
});

// Owner report of 2026-10-23: two later browser replies showed inline code
// with raw backticks in bullets and in bold text.
const TAB_REPLY = 'Completed the requested browser sequence.\n\n'
  + '- Open tabs: **The Internet** (`/windows`) and **New Window** (`/windows/new`)\n'
  + '- New tab text: **“New Window”**\n'
  + '- Switched back to the original tab.\n'
  + '- Navigated back to the prior home page, which was **`/iframe`**, then navigated to **`/windows`**.';
const PROMPT_REPLY = '- After dismissing the confirm: **Result: Cancel**\n'
  + '- After entering `hello` in the prompt: **Result: hello**';

for (const live of [false, true]) test(`${live ? 'streamed' : 'finished'} browser replies render inline code in bullets and bold text`, async ({page}) => {
  await island(page, 2);
  await page.evaluate(({live, replies, actions}) => {
    const w = window as any;
    replies.forEach((text: string, i: number) => {
      w.turns[i] = {...w.turns[i], actions, chunks: [text.slice(0, 30), text.slice(30)],
        ...(live && i === 1 ? {state: 'admitted', outcome: 'incomplete'} : {})};
    });
    w.view.update('one', [...w.turns], false);
  }, {live, replies: [TAB_REPLY, PROMPT_REPLY], actions: BROWSER_ACTIONS});
  const [tabs, prompt] = [page.locator('.chat-answer').nth(0), page.locator('.chat-answer').nth(1)];
  await expect(tabs.locator('li')).toHaveText([
    'Open tabs: The Internet (/windows) and New Window (/windows/new)',
    'New tab text: “New Window”',
    'Switched back to the original tab.',
    'Navigated back to the prior home page, which was /iframe, then navigated to /windows.',
  ]);
  await expect(tabs.locator('li code')).toHaveText(['/windows', '/windows/new', '/iframe', '/windows']);
  await expect(tabs.locator('strong > code')).toHaveText(['/iframe', '/windows']);
  await expect(tabs.locator('strong').first()).toHaveText('The Internet');
  await expect(prompt.locator('li')).toHaveText(['After dismissing the confirm: Result: Cancel', 'After entering hello in the prompt: Result: hello']);
  await expect(prompt.locator('code')).toHaveText('hello');
  await expect(prompt.locator('strong')).toHaveText(['Result: Cancel', 'Result: hello']);
  for (const answer of [tabs, prompt]) {
    await expect(answer).not.toContainText('`');
    await expect(answer.locator('a')).toHaveCount(0);
  }
});

for (const code of ['model-not-served', 'model-credential-unavailable', 'model-connection-security']) test(`issue 426: ${code} requires changes before retry`, async ({page}) => {
  await island(page, 1);
  await page.evaluate(code => {
    const w = window as any;
    w.view.update('one', [{...w.turns[0], outcome: 'failed', state: 'retired', chunks: [],
      failure: {code, message: 'Fixed recovery instruction.'}}], false);
  }, code);
  await expect(page.locator('.chat-turn-status')).toHaveText('Not answered · check the model settings before retrying.');
  await expect(page.getByRole('button', {name: 'Retry', exact: true})).toHaveCount(0);
  await expect(page.getByRole('button', {name: 'Retry after changes', exact: true})).toBeVisible();
});

test('agent switching shows optimistic header on cold load and skips duplicate history_page on warm revisit via X-Chat-Resume', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await navigation(page);
  const botA = '30000000-0000-4000-8000-000000000011';
  const botB = '30000000-0000-4000-8000-000000000012';
  const convA = '20000000-0000-4000-8000-000000000011';
  const convB = '20000000-0000-4000-8000-000000000012';
  const historyReads: string[] = [];
  const streamBodies: Record<string, unknown>[] = [];
  let releaseColdB: (() => void) | undefined;
  let holdColdB = true;
  let streamStatus = 200;

  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    const body = route.request().postDataJSON();
    if (action === 'authorize') return route.fulfill({json: {csrf: 'csrf'}});
    if (action === 'bots') return route.fulfill({json: [
      {id: botA, name: 'Alpha Agent', default: true},
      {id: botB, name: 'Beta Agent', default: false},
    ]});
    if (action === 'conversations') return route.fulfill({json: [
      {conversation: convA, bot: botA, turns: 1, updated: 200, title: 'Alpha thread'},
      {conversation: convB, bot: botB, turns: 1, updated: 100, title: 'Beta thread'},
    ]});
    if (action === 'conversation_bot') {
      const isA = body.conversation === convA;
      return route.fulfill({json: {bot: isA ? botA : botB, bot_version: isA ? botA : botB, name: isA ? 'Alpha Agent' : 'Beta Agent'}});
    }
    if (action === 'history_page') {
      historyReads.push(body.conversation);
      if (body.conversation === convB && holdColdB) {
        holdColdB = false;
        await new Promise<void>(resolve => { releaseColdB = resolve; });
      }
      const n = body.conversation === convA ? 1 : 2;
      return route.fulfill({
        json: {turns: [turn(n)], next_before: null},
        headers: {'X-Chat-Resume': `resume-${body.conversation}`},
      });
    }
    if (action === 'stream_page') {
      streamBodies.push(body);
      if (streamStatus !== 200) return route.fulfill({status: streamStatus});
      return route.fulfill({
        status: 200,
        headers: {'Content-Type': 'text/event-stream'},
        body: ': current\n\n',
      });
    }
    return route.fulfill({json: []});
  });

  await page.addScriptTag({content: harness('chat.js')});
  await expect(page.locator('#chat-bot-line')).toHaveText('Alpha Agent');
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  // A stream that answers only `: current` ends the connecting notice.
  await expect(page.locator('#chat-status')).toHaveText('Up to date');
  expect(historyReads).toEqual([convA]);
  await expect.poll(() => streamBodies.length).toBeGreaterThanOrEqual(1);
  expect(streamBodies[0]).toMatchObject({conversation: convA, since: `resume-${convA}`});

  // Cold switch to Beta Agent: optimistic header updates immediately while history_page is still in flight,
  // and composer stays disabled until confirmed.
  await page.getByRole('button', {name: 'Open navigation'}).click();
  await page.locator(`#bot-list .bot-item[data-bot="${botB}"]`).click();
  await expect(page.locator('#chat-bot-line')).toHaveText('Beta Agent');
  await expect(page.locator('#chat-text')).toBeDisabled();
  releaseColdB?.();
  await expect(page.getByText('Question 2', {exact: true})).toBeVisible();
  await expect(page.locator('#chat-text')).toBeEnabled();
  expect(historyReads).toEqual([convA, convB]);

  // Warm revisit back to Alpha Agent: paints from cache and attaches stream_page with `since`
  // WITHOUT firing a duplicate history_page request.
  await page.getByRole('button', {name: 'Open navigation'}).click();
  await page.locator(`#bot-list .bot-item[data-bot="${botA}"]`).click();
  await expect(page.locator('#chat-bot-line')).toHaveText('Alpha Agent');
  await expect(page.getByText('Question 1', {exact: true})).toBeVisible();
  await expect(page.locator('#chat-text')).toBeEnabled();
  await expect.poll(() => streamBodies.filter(b => b.conversation === convA).length).toBeGreaterThanOrEqual(2);
  expect(streamBodies.at(-1)).toMatchObject({conversation: convA, since: `resume-${convA}`});
  expect(historyReads).toEqual([convA, convB]);

  // If stream_page fails on a warm revisit, the client falls back to revalidating history_page.
  streamStatus = 503;
  await page.getByRole('button', {name: 'Open navigation'}).click();
  await page.locator(`#bot-list .bot-item[data-bot="${botB}"]`).click();
  await expect(page.getByText('Question 2', {exact: true})).toBeVisible();
  await expect.poll(() => historyReads.filter(id => id === convB).length).toBe(2);
});

test('open failed turns close once on sight and a denied closure blocks submit', async ({page}) => {
  const conv = '20000000-0000-4000-8000-000000000010';
  const older = '00000000-0000-4000-8000-000000000011';
  const answered = '00000000-0000-4000-8000-000000000012';
  const newer = '00000000-0000-4000-8000-000000000013';
  const failure = {code: 'provider-response-invalid', stage: 'provider-response',
    message: 'The model provider returned an unsupported or incomplete response.'};
  let turns: Turn[] = [
    {message: older, cursor: 1, run: older, text: 'Older canceled turn', chunks: [],
      state: 'canceled', outcome: 'incomplete', actions: [], failure},
    {message: answered, cursor: 2, run: answered, text: 'Answered', chunks: ['Yes.'],
      state: 'retired', outcome: 'completed', actions: []},
    {message: newer, cursor: 3, run: newer, text: 'Newer failed turn', chunks: [],
      state: 'retired', outcome: 'incomplete', actions: [], failure},
  ];
  let denyClose = false;
  let authorizeCalls = 0;
  const closed: string[] = [];
  const submits: string[] = [];
  const routeChat = async (route: any) => {
    const action = route.request().url().split('/').at(-1);
    const body = route.request().postDataJSON();
    if (action === 'authorize') {
      authorizeCalls += 1;
      if (authorizeCalls === 1) {
        return route.fulfill({status: 500, contentType: 'text/html', body: '<h1>Server Error (500)</h1>'});
      }
      return route.fulfill({json: {csrf: 'csrf'}});
    }
    if (action === 'history_page') return route.fulfill({json: {turns, next_before: null}});
    if (action === 'stream_page') return route.fulfill({contentType: 'text/event-stream', body: ': current\n\n'});
    if (action === 'cancel') {
      closed.push(body.run);
      if (denyClose) return route.fulfill({status: 409, json: {error: 'Closure unavailable.'}});
      const match = turns.find(item => item.run === body.run);
      if (match) match.outcome = 'canceled';
      return route.fulfill({json: {state: 'retired'}});
    }
    if (action === 'submit') {
      submits.push(body.text);
      return route.fulfill({json: {message: newer, run: newer}});
    }
    return route.fulfill({json: []});
  };
  await shell(page);
  await page.route('https://chat.test/chat/**', routeChat);
  await page.evaluate(id => { location.hash = 'conversation=' + id; }, conv);
  await page.addScriptTag({content: harness('chat.js')});
  await expect(page.getByRole('button', {name: 'Retry'})).toHaveCount(2, {timeout: 10_000});
  expect(authorizeCalls).toBeGreaterThanOrEqual(2);
  await expect(page.locator('#chat-text')).toBeEnabled();
  await expect(page.locator('#chat-status')).toHaveText('Up to date');
  await expect.poll(() => [...closed].sort()).toEqual([older, newer].sort());
  await page.locator('#chat-text').fill('Next question');
  await page.locator('#send-chat').click();
  await expect.poll(() => submits).toEqual(['Next question']);
  expect([...closed].sort()).toEqual([older, newer].sort());

  // When closing an open failed turn is refused (HTTP 409), submission is blocked and the draft stays.
  denyClose = true;
  closed.length = 0;
  submits.length = 0;
  turns = [{message: older, cursor: 1, run: older, text: 'Blocked turn', chunks: [],
    state: 'canceled', outcome: 'incomplete', actions: [], failure}];
  await page.unroute('https://chat.test/chat/**', routeChat);
  await shell(page);
  await page.route('https://chat.test/chat/**', routeChat);
  await page.evaluate(id => { location.hash = 'conversation=' + id; }, conv);
  await page.addScriptTag({content: harness('chat.js')});
  await expect(page.locator('#chat-text')).toBeEnabled();
  await expect.poll(() => closed.length).toBeGreaterThanOrEqual(1);
  await expect(page.locator('.app-toast, #chat-error').filter({hasText: 'This request could not be completed.'}).first()).toBeVisible();
  await page.locator('#chat-text').fill('Keep this unsent question');
  const cancelOnSubmit = page.waitForRequest(req => req.url().endsWith('/chat/api/cancel'));
  await page.locator('#send-chat').click();
  await cancelOnSubmit;
  await expect(page.locator('#send-chat')).toBeEnabled();
  await expect(page.locator('#chat-text')).toHaveValue('Keep this unsent question');
  expect(submits).toEqual([]);
});
