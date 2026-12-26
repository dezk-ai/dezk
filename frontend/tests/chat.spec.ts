import {test, expect, Page as BrowserPage, Request as BrowserRequest} from '@playwright/test';
import {readFileSync} from 'node:fs';
import {PageHistory, type Turn} from '../src/history';
import {formatRoute, parseRoute} from '../src/route';
import {register} from '../src/slots';
import {CONTINUE_TEXT} from '../src/text';
import {bundle, script, turn, shell, harness, catalogShell, groupsShell as groupsShellOf, island, openRow, connectionsShell, companyShell, modelsFlowShell, offered} from './harness/chat-shell';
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

test('Listen and Auto-read speak a reply with a local browser voice, silent code and no request (ADR 0305)', async ({page}) => {
  // A fake speech engine: one local voice and one online voice that is the browser default.
  await page.addInitScript(() => {
    const w = window as any;
    const voices = [{name: 'Cloud US', lang: 'en-US', localService: false, default: true, voiceURI: 'cloud'},
      {name: 'Local GB', lang: 'en-GB', localService: true, default: false, voiceURI: 'local'}];
    w.spoken = []; w.cancels = 0; w.utterances = []; w.voices = voices;
    const engine = {speaking: false, pending: false, getVoices: () => voices, addEventListener() {},
      cancel() { w.cancels++; w.spoken.push('|'); w.utterances = []; },
      speak(u: SpeechSynthesisUtterance) { w.utterances.push(u); w.spoken.push(u.text ? `${(u.voice as any)?.voiceURI}:${u.text}` : '(prime)'); }};
    // The engine finishes what it holds: each utterance ends in order.
    w.finish = () => { for (const u of w.utterances.splice(0)) u.onend?.(); };
    w.hide = (hidden: boolean) => {
      Object.defineProperty(document, 'hidden', {value: hidden, configurable: true});
      document.dispatchEvent(new Event('visibilitychange'));
    };
    Object.defineProperty(window, 'speechSynthesis', {value: engine});
    // The browser's utterance accepts only its own voice objects.
    w.SpeechSynthesisUtterance = class { text: string; voice = null; lang = ''; rate = 1; onend = null; onerror = null; constructor(text: string) { this.text = text; } };
  });
  await shell(page);
  const reply = 'Your **Q3 invoice run** finished:\n\n```python\ntotal += Decimal(row["amount"])\n```\n\n~~~sh\nrm -rf build_dir\n~~~\n\n'
    + '| Region | Orders |\n|---|---|\n| North | 1,204 |\n\nSaved as `reports/q3_v2.csv`, log at https://example.com/logs/7f3a9c 📞. '
    + 'The deploy hash was 4e1c9b2a7d. ' + 'This sentence is long enough to need its own part of the speech. '.repeat(5);
  const history = {...turn(1), chunks: [reply]};
  await page.evaluate(turns => {
    const w = window as any;
    w.PlatformChatView.setReadAloudCompany('local_and_online', 'member-1');
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {
      actions: {retry: () => {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}}, loadOlder: async () => {},
    });
    w.view.update('one', turns, false);
  }, [history]);
  const requests: string[] = [];
  // The page's own background polls go on; Listen adds no request to Dezk or anywhere else.
  page.on('request', request => { if (!/\/(approvals|api\/service-health)$/.test(request.url())) requests.push(request.url()); });
  const listen = page.locator('.chat-listen');
  await expect(listen).toHaveText('Listen');
  // A reply that was complete when it opened is not read by itself.
  expect(await page.evaluate(() => (window as any).spoken)).toEqual([]);
  await listen.click();
  await expect(listen).toHaveText('Stop reading');
  const parts: string[] = (await page.evaluate(() => (window as any).spoken)).filter((part: string) => part.includes(':'));
  expect(parts.length).toBeGreaterThan(2);
  for (const part of parts) {
    expect(part.startsWith('local:')).toBe(true);
    expect(part.length - 'local:'.length).toBeLessThanOrEqual(200);
    for (const silent of ['Decimal', 'build_dir', '~', 'https', 'example.com', 'q3_v2', '4e1c9b2a7d', '📞', '```', '**', '|'])
      expect(part).not.toContain(silent);
  }
  expect(parts[0].startsWith('local:Your Q3 invoice run finished. Region, Orders. Saved as, log at. The deploy hash was.')).toBe(true);
  expect(requests).toEqual([]);
  // The local voice needs no notice; an online voice is named at the control that starts it.
  await expect(page.locator('.chat-listen-online')).toHaveCount(0);
  await listen.click();
  await expect(listen).toHaveText('Listen');
  // 0x hex numbers, bare domain/path URLs, full UUIDs, and long numeric IDs stay silent while markdown link labels read aloud.
  await page.evaluate(turns => {
    const w = window as any;
    w.spoken = [];
    w.view.update('one', turns, false);
  }, [{
    ...turn(4),
    chunks: [
      'Open [the login page](https://app.example.com/accounts/login/), not app.example.com/accounts/login/. '
      + 'Address 0xdeadbeef12345678 on stack a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d account 123456789012 is ready.',
    ],
  }]);
  await listen.click();
  await expect(listen).toHaveText('Stop reading');
  const sanitizedSpoken = ((await page.evaluate(() => (window as any).spoken)) as string[])
    .filter((part: string) => part.startsWith('local:'))
    .join(' ');
  expect(sanitizedSpoken).toContain('Open the login page, not. Address on stack account is ready.');
  for (const hidden of ['app.example.com', '0xdeadbeef12345678', 'a1b2c3d4', 'e5f6', '123456789012']) {
    expect(sanitizedSpoken).not.toContain(hidden);
  }
  await listen.click();
  await expect(listen).toHaveText('Listen');
  // With Auto-read on, each reply that completes in the open conversation is spoken in order, also when the list
  // has not mounted its row; a hidden page cuts a reply and keeps it; the policy limits the voices.
  await page.evaluate(() => {
    localStorage.setItem('dezk.read-aloud.member-1', JSON.stringify({auto: true}));
    (window as any).spoken = [];
  });
  const live = {...turn(2), state: 'admitted', outcome: 'incomplete', chunks: ['Working.']};
  const older = Array.from({length: 30}, (_, index) => ({...turn(100 + index), cursor: index - 40, chunks: [reply]}));
  const second = {...turn(3), state: 'admitted', outcome: 'incomplete', chunks: ['Still working.']};
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, live, second]);
  await page.locator('.history-scroll').evaluate(element => { element.scrollTop = 0; });
  expect(await page.evaluate(() => (window as any).spoken)).toEqual([]);
  // Two replies complete in one update, before the first can be spoken to its end.
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history,
    {...live, state: 'completed', outcome: 'completed', chunks: ['All done.']}, {...second, state: 'completed', outcome: 'completed', chunks: ['Second reply.']}]);
  const said = () => page.evaluate(() => (window as any).spoken.filter((part: string) => part.includes(':')));
  await expect.poll(said).toEqual(['local:All done.']);
  // The page goes to the background: the cut reply is kept and starts again first when the page is in front.
  await page.evaluate(() => { (window as any).hide(true); (window as any).hide(false); });
  expect(await said()).toEqual(['local:All done.', 'local:All done.']);
  await page.evaluate(() => (window as any).finish());
  expect(await said()).toEqual(['local:All done.', 'local:All done.', 'local:Second reply.']);
  await page.evaluate(() => (window as any).finish());
  expect(await said()).toEqual(['local:All done.', 'local:All done.', 'local:Second reply.']);
  // A reply that completes while the member listens to another waits for the end of that reading.
  const third = {...turn(4), state: 'admitted', outcome: 'incomplete', chunks: ['Third.']};
  const done = [{...live, state: 'completed', outcome: 'completed', chunks: ['All done.']},
    {...second, state: 'completed', outcome: 'completed', chunks: ['Second reply.']}];
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, third]);
  await page.locator('.chat-listen').first().click();
  const listened = (await said()).length;
  expect(listened).toBeGreaterThan(3);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...third, state: 'completed', outcome: 'completed', chunks: ['Third reply.']}]);
  expect((await said()).length).toBe(listened);
  await page.evaluate(() => (window as any).finish());
  expect((await said()).slice(listened)).toEqual(['local:Third reply.']);
  await page.evaluate(() => (window as any).finish());
  // Streaming read-aloud: with Auto-read on, a running reply begins speaking as soon as a complete sentence
  // has enough words (keeping decimals and filenames intact), appends settled sentences, and flushes the tail.
  const streamA = {...turn(5), state: 'admitted', outcome: 'incomplete',
    chunks: ['Sure, the total is $12.50 for all three items in your order today. ', 'First']};
  const beforeStream = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, streamA]);
  await expect.poll(async () => (await said()).slice(beforeStream))
    .toEqual(['local:Sure, the total is $12.50 for all three items in your order today.']);
  // Second sentence streams in while first is still speaking, then turn completes with a short tail.
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...streamA, state: 'completed', outcome: 'completed', chunks: [
      'Sure, the total is $12.50 for all three items in your order today. ',
      'First, you have a design review at nine with the platform team. ',
      'All set.']}]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeStream)).toEqual([
    'local:Sure, the total is $12.50 for all three items in your order today.',
    'local:First, you have a design review at nine with the platform team.',
  ]);
  // Stopping after the turn already finalized removes it from streams so it is never replayed later.
  await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
  await page.evaluate(() => (window as any).hide(false));
  expect((await said()).slice(beforeStream)).toEqual([
    'local:Sure, the total is $12.50 for all three items in your order today.',
    'local:First, you have a design review at nine with the platform team.',
  ]);
  // Mid-stream set_aside resets playback from part 0 of the replacement chunks.
  const streamReset = {...turn(8), state: 'admitted', outcome: 'incomplete',
    chunks: ['Initial draft sentence with enough words to start speaking right away. ', 'More']};
  const beforeReset = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, streamReset]);
  await expect.poll(async () => (await said()).slice(beforeReset))
    .toEqual(['local:Initial draft sentence with enough words to start speaking right away.']);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...streamReset, set_aside: 2, chunks: [
      'Initial draft sentence with enough words to start speaking right away. ', 'More',
      'Corrected answer sentence with enough words to begin speaking cleanly now. ', 'Tail']}]);
  await expect.poll(async () => (await said()).slice(beforeReset)).toEqual([
    'local:Initial draft sentence with enough words to start speaking right away.',
    'local:Corrected answer sentence with enough words to begin speaking cleanly now.',
  ]);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...streamReset, state: 'completed', outcome: 'completed', set_aside: 2, chunks: [
      'Initial draft sentence with enough words to start speaking right away. ', 'More',
      'Corrected answer sentence with enough words to begin speaking cleanly now. ', 'Done.']}]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeReset)).toEqual([
    'local:Initial draft sentence with enough words to start speaking right away.',
    'local:Corrected answer sentence with enough words to begin speaking cleanly now.',
    'local:Done.',
  ]);
  await page.evaluate(() => (window as any).finish());
  // An unclosed Markdown image with long (>240 char) alt text is held back until closed so later text is not skipped.
  const longAlt = 'chart description '.repeat(20);
  const streamMd = {...turn(10), state: 'admitted', outcome: 'incomplete',
    chunks: [`Here is the opening summary with enough words to speak now. Look: ![${longAlt}`]};
  const beforeMd = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, streamMd]);
  await expect.poll(async () => (await said()).slice(beforeMd))
    .toEqual(['local:Here is the opening summary with enough words to speak now.']);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...streamMd, chunks: [
      `Here is the opening summary with enough words to speak now. Look: ![sales < target ${longAlt}](https://example.com/my__chart.png) `,
      'Use `arr[` for the array index right here now. Trailing']}]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeMd)).toEqual([
    'local:Here is the opening summary with enough words to speak now.',
    'local:Look: Use for the array index right here now.',
  ]);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...streamMd, state: 'completed', outcome: 'completed', chunks: [
      `Here is the opening summary with enough words to speak now. Look: ![sales < target ${longAlt}](https://example.com/my__chart.png) `,
      'Use `arr[` for the array index right here now. Trailing']}]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeMd)).toEqual([
    'local:Here is the opening summary with enough words to speak now.',
    'local:Look: Use for the array index right here now.',
    'local:Trailing',
  ]);
  await page.evaluate(() => (window as any).finish());
  // A short opening sentence speaks as soon as trailing whitespace arrives, and a long opening sentence starts at its first clause break.
  const streamFast = {...turn(12), state: 'admitted', outcome: 'incomplete', chunks: ['You have three meetings today. ']};
  const beforeFast = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, streamFast]);
  await expect.poll(async () => (await said()).slice(beforeFast)).toEqual(['local:You have three meetings today.']);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...streamFast, state: 'completed', outcome: 'completed', chunks: ['You have three meetings today. ', 'First is at 9 AM.']}]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeFast)).toEqual([
    'local:You have three meetings today.',
    'local:First is at 9 AM.',
  ]);
  await page.evaluate(() => (window as any).finish());
  const streamClause = {...turn(13), state: 'admitted', outcome: 'incomplete',
    chunks: ['Here is a quick breakdown of the latest updates, starting']};
  const beforeClause = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, streamClause]);
  await expect.poll(async () => (await said()).slice(beforeClause))
    .toEqual(['local:Here is a quick breakdown of the latest updates,']);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...streamClause, state: 'completed', outcome: 'completed',
      chunks: ['Here is a quick breakdown of the latest updates, starting with the deploy.']}]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeClause)).toEqual([
    'local:Here is a quick breakdown of the latest updates,',
    'local:starting with the deploy.',
  ]);
  await page.evaluate(() => (window as any).finish());
  // A short pre-tool acknowledgment flushes immediately while a tool call is running, then continues with the answer.
  const streamAck = {...turn(11), state: 'admitted', outcome: 'incomplete',
    chunks: ['Working on that.'], actions: [{type: 'tool_call', call_id: 'c1', round: 1, name: 'calendar', origin: 'host', text: ''}]};
  const beforeAck = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, streamAck]);
  await expect.poll(async () => (await said()).slice(beforeAck)).toEqual(['local:Working on that.']);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...streamAck, state: 'completed', outcome: 'completed',
      chunks: ['Working on that.', '\n\nYou have two meetings today.'],
      actions: [...streamAck.actions, {type: 'tool_result', call_id: 'c1', round: 1, name: 'calendar', origin: 'host', text: 'ok'}]}]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeAck)).toEqual([
    'local:Working on that.',
    'local:You have two meetings today.',
  ]);
  await page.evaluate(() => (window as any).finish());
  // Stopping mid-stream suppresses the remaining chunks of that same running turn.
  const streamB = {...turn(6), state: 'admitted', outcome: 'incomplete',
    chunks: ['Here is the first streaming sentence with enough words to begin speaking now. ', 'Next']};
  const beforeStop = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, streamB]);
  await expect.poll(async () => (await said()).slice(beforeStop))
    .toEqual(['local:Here is the first streaming sentence with enough words to begin speaking now.']);
  await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...streamB, state: 'completed', outcome: 'completed', chunks: [
      'Here is the first streaming sentence with enough words to begin speaking now. ',
      'Next sentence should not speak after stop.']}]);
  expect((await said()).slice(beforeStop)).toEqual([
    'local:Here is the first streaming sentence with enough words to begin speaking now.',
  ]);
  // Steering a suppressed running turn un-suppresses it, skips multi-chunk pre-steer text, and speaks only post-steer parts.
  const streamSteer = {...turn(14), state: 'admitted', outcome: 'incomplete',
    chunks: ['Opening the email now.'],
    actions: [{type: 'tool_call', call_id: 'c2', round: 1, name: 'mail', origin: 'host', text: ''}]};
  const beforeSteer = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, streamSteer]);
  await expect.poll(async () => (await said()).slice(beforeSteer)).toEqual(['local:Opening the email now.']);
  await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
  // Pre-steer chunks that arrive while suppressed stay synced without speaking, and are skipped when steered.
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...streamSteer, chunks: ['Opening the email now.', '\n\nReading the latest thread from your inbox right now. ']}]);
  expect((await said()).slice(beforeSteer)).toEqual(['local:Opening the email now.']);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...streamSteer, state: 'completed', outcome: 'completed',
      steering: [{sequence: 0, text: 'Just summarize it'}],
      chunks: ['Opening the email now.', '\n\nReading the latest thread from your inbox right now. ', '\n\nHere is the short summary.'],
      actions: [...streamSteer.actions, {type: 'tool_result', call_id: 'c2', round: 1, name: 'mail', origin: 'host', text: 'ok'}]}]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeSteer)).toEqual([
    'local:Opening the email now.',
    'local:Here is the short summary.',
  ]);
  await page.evaluate(() => (window as any).finish());
  // resumeSteeredReply ignores an already-observed 0-indexed sequence so post-steer chunks and a later steer still speak,
  // and ignores already-completed turns.
  const streamSeq = {...turn(15), state: 'admitted', outcome: 'incomplete',
    chunks: ['Checking calendar first.'],
    actions: [{type: 'tool_call', call_id: 'c3', round: 1, name: 'calendar', origin: 'host', text: ''}]};
  const beforeSeq = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, streamSeq]);
  await expect.poll(async () => (await said()).slice(beforeSeq)).toEqual(['local:Checking calendar first.']);
  await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
  const steeredFirst = {...streamSeq, steering: [{sequence: 0, text: 'List free slots'}],
    chunks: ['Checking calendar first.', '\n\nYour morning calendar schedule is completely open today. ']};
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, steeredFirst]);
  await expect.poll(async () => (await said()).slice(beforeSeq)).toEqual([
    'local:Checking calendar first.',
    'local:Your morning calendar schedule is completely open today.',
  ]);
  await page.evaluate(([turns, msg]) => (window as any).PlatformChatView.resumeSteeredReply('one', msg, turns, 0),
    [[...older, history, ...done, steeredFirst], streamSeq.message]);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...steeredFirst, chunks: ['Checking calendar first.', '\n\nYour morning calendar schedule is completely open today. ',
      'Your afternoon calendar schedule is completely open as well. ']}]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeSeq)).toEqual([
    'local:Checking calendar first.',
    'local:Your morning calendar schedule is completely open today.',
    'local:Your afternoon calendar schedule is completely open as well.',
  ]);
  await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
  const completedSeq = {...streamSeq, state: 'completed', outcome: 'completed',
    steering: [{sequence: 0, text: 'List free slots'}, {sequence: 1, text: 'Include tomorrow'}],
    chunks: ['Checking calendar first.', '\n\nYour morning calendar schedule is completely open today. ',
      'Your afternoon calendar schedule is completely open as well. ', 'Tomorrow is free.'],
    actions: [...streamSeq.actions, {type: 'tool_result', call_id: 'c3', round: 1, name: 'calendar', origin: 'host', text: 'ok'}]};
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, completedSeq]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeSeq)).toEqual([
    'local:Checking calendar first.',
    'local:Your morning calendar schedule is completely open today.',
    'local:Your afternoon calendar schedule is completely open as well.',
    'local:Tomorrow is free.',
  ]);
  await page.evaluate(() => (window as any).finish());
  const afterSeqCompleted = (await said()).length;
  await page.evaluate(([turns, msg]) => (window as any).PlatformChatView.resumeSteeredReply('one', msg, turns, 2),
    [[...older, history, ...done, completedSeq], streamSeq.message]);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, completedSeq]);
  expect((await said()).slice(afterSeqCompleted)).toEqual([]);
  // resumeSteeredReply when not suppressed does not skip queued unsuppressed parts, and when Auto-read is off creates no stray stream.
  const streamUnsuppressed = {...turn(16), state: 'admitted', outcome: 'incomplete',
    chunks: ['First unsuppressed sentence with enough words to start. ', 'Second unsuppressed sentence with enough words is queued here. ']};
  const beforeUnsuppressed = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, streamUnsuppressed]);
  await expect.poll(async () => (await said()).slice(beforeUnsuppressed))
    .toEqual(['local:First unsuppressed sentence with enough words to start.']);
  await page.evaluate(([turns, msg]) => (window as any).PlatformChatView.resumeSteeredReply('one', msg, turns, 0),
    [[...older, history, ...done, streamUnsuppressed], streamUnsuppressed.message]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeUnsuppressed)).toEqual([
    'local:First unsuppressed sentence with enough words to start.',
    'local:Second unsuppressed sentence with enough words is queued here.',
  ]);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...streamUnsuppressed, state: 'completed', outcome: 'completed'}]);
  await page.evaluate(() => (window as any).finish());
  await page.evaluate(() => localStorage.setItem('dezk.read-aloud.member-1', JSON.stringify({auto: false})));
  const streamAutoOff = {...turn(17), state: 'admitted', outcome: 'incomplete',
    chunks: ['Should not skip when auto-read is off. ']};
  const beforeAutoOff = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, streamAutoOff]);
  await page.evaluate(([turns, msg]) => (window as any).PlatformChatView.resumeSteeredReply('one', msg, turns, 0),
    [[...older, history, ...done, streamAutoOff], streamAutoOff.message]);
  await page.evaluate(() => localStorage.setItem('dezk.read-aloud.member-1', JSON.stringify({auto: true})));
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...streamAutoOff, state: 'completed', outcome: 'completed'}]);
  await expect.poll(async () => (await said()).slice(beforeAutoOff))
    .toEqual(['local:Should not skip when auto-read is off.']);
  await page.evaluate(() => (window as any).finish());
  await page.evaluate(() => localStorage.setItem('dezk.read-aloud.member-1', JSON.stringify({auto: false, voice: 'cloud'})));
  await page.locator('.history-scroll').evaluate(element => { element.scrollTop = element.scrollHeight; });
  await page.evaluate(() => (window as any).PlatformChatView.setReadAloudCompany('local_and_online', 'member-2'));
  await page.evaluate(() => (window as any).PlatformChatView.setReadAloudCompany('local_and_online', 'member-1'));
  await expect(page.locator('.chat-listen-online').first()).toHaveText('online voice');
  // Chrome on Linux lists Google Deutsch first (and marks it default) with no local English voice. Browser-language
  // matching must pick Google US English over foreign-language default Google Deutsch, and the Account list puts the
  // browser language (en-US) first, then English of other regions, then the rest in the browser's order.
  await page.evaluate(() => { const w = window as any;
    w.voices.splice(0, w.voices.length, ...[['Google Deutsch', 'de-DE'], ['Google US English', 'en-US'], ['Google UK English Male', 'en-GB'],
      ['Google español', 'es-ES']].map(([name, lang]) => ({name, lang, localService: false,
      default: name === 'Google Deutsch', voiceURI: name})));
    const root = document.createElement('div'); root.id = 'test-ra-online-default'; document.body.append(root);
    w.PlatformChatView.mountReadAloudSettings(root); });
  await expect(page.locator('#read-aloud-voice')).toContainText('Google US English');
  await page.evaluate(() => { const w = window as any;
    document.getElementById('test-ra-online-default')?.remove();
    w.voices.push({name: 'Local US', lang: 'en-US', localService: true, default: false, voiceURI: 'Local US'});
    const root = document.createElement('div'); document.body.append(root); w.PlatformChatView.mountReadAloudSettings(root); });
  // React renders the settings after mountReadAloudSettings returns, so the check waits for the voice picker.
  await expect(page.locator('#read-aloud-voice')).toContainText('Local US');
  await page.locator('#read-aloud-voice').click();
  const voiceList = page.getByRole('listbox', {name: 'Voice'});
  await expect(voiceList.locator('.model-select-option-name')).toHaveText(['Google US English',
    'Local US', 'Google UK English Male', 'Google Deutsch', 'Google español']);
  await expect(voiceList.locator('.model-select-option-meta')).toHaveText([/en-US/, /en-US/, /en-GB/, /de-DE/, /es-ES/]);
  await expect(voiceList.locator('[role="option"]').nth(0)).toContainText('online');
  await expect(voiceList.locator('[role="option"]').nth(1)).not.toContainText('online');
  await page.evaluate(() => (window as any).PlatformChatView.setReadAloudCompany('off', 'member-1'));
  await expect(page.locator('.chat-listen')).toHaveCount(0);
  expect(requests).toEqual([]);
  // ADR 0305 slice 2: with the company voice, Listen asks the chat edge for each part of the stored reply by its
  // conversation, message and part, asks for the next part while one plays, and plays the audio in order. The page
  // sends no text and uses no browser voice, also with browser voices off.
  await page.evaluate(() => { const w = window as any;
    w.reads = []; w.played = []; w.spoken = [];
    w.platformSpeechRead = async (values: any) => { w.reads.push(values); if (w.speechFails) throw new Error(w.speechFails);
      return {audio: new Blob(['ID3'], {type: 'audio/mpeg'}), parts: 2}; };
    w.Audio = class { src = ''; playbackRate = 1; onended: any = null; onerror: any = null;
      play() { w.played.push(this.src.startsWith('blob:') ? 'audio' : this.src.startsWith('data:') ? 'silence' : this.src); w.player = this; return Promise.resolve(); }
      pause() { w.played.push('pause'); }
      removeAttribute() { this.src = ''; } };
    w.PlatformChatView.setReadAloudCompany('off', 'member-1', true); });
  const company = page.locator('.chat-listen').last();
  await expect(company).toHaveText('Listen');
  await expect(page.locator('.chat-listen-online')).toHaveCount(0);
  await company.click();
  await expect(company).toHaveText('Stop reading');
  await expect.poll(() => page.evaluate(() => (window as any).reads.map((read: any) => [read.conversation, read.part, 'text' in read])))
    .toEqual([['one', 0, false], ['one', 1, false]]);
  await expect.poll(() => page.evaluate(() => (window as any).played.filter((item: string) => item === 'audio'))).toEqual(['audio']);
  await page.evaluate(() => (window as any).player.onended());
  await expect.poll(() => page.evaluate(() => (window as any).played.filter((item: string) => item === 'audio').length)).toBe(2);
  await page.evaluate(() => (window as any).player.onended());
  await expect(company).toHaveText('Listen');
  expect(await page.evaluate(() => (window as any).spoken)).toEqual([]);
  // Stop reading stops the audio at once; a refusal of the edge shows its plain sentence by the control.
  await company.click();
  await expect(company).toHaveText('Stop reading');
  await company.click();
  await expect(company).toHaveText('Listen');
  await page.evaluate(() => { (window as any).speechFails = 'The company voice is busy. Try again in a moment.'; });
  await company.click();
  await expect(page.locator('#app-toast-stack .app-toast-error')).toContainText('The company voice is busy. Try again in a moment.');
  await expect(page.locator('.chat-listen-problem')).toHaveCount(0);
  await expect(company).toHaveText('Listen');
  // Member-selected provider voice style: Account -> Read aloud selector passes `voice` in platformSpeechRead.
  await page.evaluate(() => {
    const w = window as any;
    w.speechFails = ''; w.reads = [];
    w.PlatformChatView.setReadAloudCompany('off', 'member-1', true, 'alloy', ['alloy', 'nova', 'shimmer']);
  });
  await expect(page.locator('#read-aloud-provider-voice')).toHaveValue('');
  await page.locator('#read-aloud-provider-voice').selectOption('shimmer');
  // Test voice button requests a server-fixed preview for the chosen style and highlights preview failures as alerts.
  await page.evaluate(() => { (window as any).speechFails = 'TTS upstream returned 400.'; });
  await page.locator('#read-aloud-provider-test').click();
  await expect(page.locator('.voice-test-error')).toHaveText('TTS upstream returned 400.');
  await page.evaluate(() => { (window as any).speechFails = ''; (window as any).reads = []; });
  await page.locator('#read-aloud-provider-test').click();
  await expect.poll(() => page.evaluate(() => (window as any).reads)).toEqual([{preview: true, voice: 'shimmer'}]);
  await page.locator('#read-aloud-provider-test').click();
  await page.evaluate(() => { (window as any).reads = []; });
  await company.click();
  await expect.poll(() => page.evaluate(() => (window as any).reads.map((read: any) => [read.part, read.voice])))
    .toEqual([[0, 'shimmer'], [1, 'shimmer']]);
  await company.click();
  await expect(company).toHaveText('Listen');
  await page.evaluate(() => {
    localStorage.setItem('dezk.read-aloud.member-1', JSON.stringify({auto: true}));
    (window as any).PlatformChatView.setReadAloudCompany('off', 'member-1', true);
  });
  // Company voice streaming: Auto-read starts fetching part 0 with stream: true while the turn is still running,
  // prefetches part 1 when the next sentence settles, and finishes cleanly on completion.
  await page.evaluate(() => { const w = window as any;
    w.speechFails = ''; w.reads = []; w.played = [];
    localStorage.setItem('dezk.read-aloud.member-1', JSON.stringify({auto: true}));
    w.platformSpeechRead = async (values: any) => { w.reads.push(values);
      return {audio: new Blob(['ID3'], {type: 'audio/mpeg'}), parts: values.part + 1}; };
  });
  const providerStream = {...turn(7), state: 'admitted', outcome: 'incomplete',
    chunks: ['Sure, I checked your calendar and found three meetings scheduled for today. ', 'Next']};
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, providerStream]);
  await expect.poll(() => page.evaluate(() => (window as any).reads)).toEqual([
    {conversation: 'one', message: providerStream.message, part: 0, stream: true},
  ]);
  await expect.poll(() => page.evaluate(() => (window as any).played.filter((item: string) => item === 'audio'))).toEqual(['audio']);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...providerStream, state: 'completed', outcome: 'completed', chunks: [
      'Sure, I checked your calendar and found three meetings scheduled for today. ',
      'Next, you have a quick sync at noon.']}]);
  await expect.poll(() => page.evaluate(() => (window as any).reads)).toEqual([
    {conversation: 'one', message: providerStream.message, part: 0, stream: true},
    {conversation: 'one', message: providerStream.message, part: 1, stream: true},
  ]);
  await page.evaluate(() => (window as any).player.onended());
  await expect.poll(() => page.evaluate(() => (window as any).played.filter((item: string) => item === 'audio').length)).toBe(2);
  await page.evaluate(() => (window as any).player.onended());
  // A mid-stream provider speech refusal suppresses the turn so later chunks and completion do not re-fetch part 0.
  await page.evaluate(() => { const w = window as any;
    w.reads = [];
    w.platformSpeechRead = async (values: any) => { w.reads.push(values); throw new Error('Allowance reached.'); };
  });
  const providerFail = {...turn(9), state: 'admitted', outcome: 'incomplete',
    chunks: ['Here is a streaming sentence with enough words to trigger speech now. ', 'More']};
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, providerFail]);
  await expect.poll(() => page.evaluate(() => (window as any).reads.length)).toBe(1);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...providerFail, chunks: [
      'Here is a streaming sentence with enough words to trigger speech now. ',
      'Second sentence also has enough words to settle while still streaming. ', 'Tail']}]);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...providerFail, state: 'completed', outcome: 'completed', chunks: [
      'Here is a streaming sentence with enough words to trigger speech now. ',
      'Second sentence also has enough words to settle while still streaming. ', 'Done.']}]);
  expect(await page.evaluate(() => (window as any).reads.length)).toBe(1);
  expect(requests).toEqual([]);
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
  const limited = {...turn(2), outcome: 'round_limit', chunks: []};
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

test('reconnect fills a gap and retries do not duplicate turns', async () => {
  const requests: number[] = [];
  const history = new PageHistory(async before => {
    requests.push(before!);
    return {turns: [turn(before! - 2), turn(before! - 1)], next_before: before! - 2};
  });
  await history.snapshot({turns: [turn(1), turn(2)], next_before: null});
  await history.snapshot({turns: [turn(7), turn(8)], next_before: 7});
  expect(history.turns.map(t => t.cursor)).toEqual([1, 2, 3, 4, 5, 6, 7, 8]);
  expect(requests).toEqual([7, 5, 3]);
  await history.snapshot({turns: [turn(7), {...turn(8), chunks: ['Updated']}], next_before: 7});
  expect(history.turns).toHaveLength(8);
  expect(history.turns.at(-1)!.chunks).toEqual(['Updated']);
});

test('older reads are single flight and malformed continuation fails without changing history', async () => {
  let calls = 0;
  const history = new PageHistory(async () => { calls++; return {turns: [turn(1)], next_before: 3}; });
  await history.snapshot({turns: [turn(3)], next_before: 3});
  const first = history.older(), second = history.older();
  expect(first).toBe(second);
  await expect(first).rejects.toThrow('cursor did not advance');
  expect(calls).toBe(1); expect(history.turns).toHaveLength(1);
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
  await expect(page.locator('#send-chat')).toHaveAttribute('title', 'Steer the running turn');
  await page.locator('#chat-text').press('Enter');
  await expect.poll(() => steers.length).toBe(1);
  expect(steers[0].text).toBe('Focus on staging');
  await expect(page.locator('.log-row.bot.said .chat-turn-steering')).toContainText('Focus on staging');
  await expect(page.locator('.log-row.you.said .chat-turn-steering')).toHaveCount(0);
  failNextHistory = false;
  steerResult = {steered: false, message: '', sequence: 0};
  turns = [turn(1), {...runningTurn, state: 'completed', outcome: 'completed', steering: [{sequence: 0, text: 'Focus on staging'}]}, turn(3)];
  await page.locator('#chat-text').fill('Follow up after finish');
  await page.locator('#chat-text').press('Enter');
  await expect.poll(() => steers.length).toBe(2);
  await expect.poll(() => submissions).toBe(2);
  await expect(page.locator('.log-row.you.said .chat-turn-steering')).toContainText('Focus on staging');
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

test('initially empty history retains an older-page cursor after a long disconnect', async () => {
  const history = new PageHistory(async () => ({turns: [turn(1)], next_before: null}));
  await history.snapshot({turns: [], next_before: null});
  await history.snapshot({turns: [turn(50)], next_before: 50});
  expect(history.before).toBe(50);
  await history.older();
  expect(history.turns.map(t => t.cursor)).toEqual([1, 50]);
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


test('short history reaches the newest row at laptop height and after append', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 720});
  await island(page, 9);
  await expect(page.getByText('Question 9', {exact: false})).toBeInViewport();
  await page.evaluate(next => { const w = window as any; w.turns.push(next); w.view.update('one', [...w.turns], false); }, turn(10));
  await expect(page.getByText('Question 10', {exact: false})).toBeInViewport();
  await expect(page.getByRole('button', {name: 'Jump to latest'})).not.toBeVisible();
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
  const turns = [{...turn(1), actions: [
    {type: 'tool_call', round: 1, name: 'bot.propose_instructions', origin: 'host-observed', text: '{}'},
    {type: 'tool_result', round: 2, name: 'bot.propose_instructions', origin: 'guest-declared',
     text: JSON.stringify({id, state: 'pending'})}]}] as Turn[];
  const proposal = {id, bot: 'b', name: 'Clerk', state: 'pending', current: 'Be thorough.',
    proposed: 'Answer in one line.', reason: 'You asked for brevity.', applied_version: null};
  const decided: string[] = [];
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1);
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'create') result = '20000000-0000-4000-8000-000000000001';
    if (action === 'conversation_bot') result = {bot: null, bot_version: null, name: null};
    if (action === 'history_page') result = {turns, next_before: null};
    if (action === 'bot_proposal') result = proposal;
    if (action === 'bot_proposal_decide') {
      decided.push(route.request().postDataJSON().decision);
      result = {...proposal, state: 'approved', applied_version: 'v2'};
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
  expect(decided).toEqual(['approve']);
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
  const loaded = page.locator('.chat-turn-footer details.chat-loaded-only');
  await loaded.locator('summary').click();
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
  // Company add-ons live inside the collapsed Background information loaded disclosure.
  await page.locator('details.chat-loaded-only > summary').click();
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

test('following the latest answer survives shrink and streaming growth', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 1600});
  await island(page, 9);
  await expect(page.getByText('Question 9', {exact: false})).toBeInViewport();
  await page.setViewportSize({width: 1280, height: 720});
  await expect(page.getByText('Question 9', {exact: false})).toBeInViewport();
  await page.evaluate(() => {
    const w = window as any;
    w.turns = w.turns.map((t: any, i: number) => i === 8 ? {...t, chunks: ['A longer streamed answer. '.repeat(150) + 'STREAM_END']} : t);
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

test('Hold to dictate puts the transcript in the message box and sends nothing by itself (ADR 0305)', async ({page}) => {
  // One run steps through dictation, voice mode and wake standby; it takes about 26 s alone, near the 30 s default.
  test.setTimeout(60_000);
  // A fake microphone and recorder: each recording is one WebM clip.
  await page.addInitScript(() => {
    const w = window as any;
    w.micDenied = false; w.tracksStopped = 0; w.cancels = 0;
    // A reply that is spoken now: the microphone stops it before it records.
    w.spoken = [];
    const voices = [{name: 'Local GB', lang: 'en-GB', localService: true, default: true, voiceURI: 'local'}];
    Object.defineProperty(window, 'speechSynthesis', {value: {speaking: true, pending: false, getVoices: () => voices,
      addEventListener() {}, speak(u: any) { if (u.text) { w.spoken.push(u.text); w.utterances.push(u); } }, cancel() { w.cancels++; }}});
    // Voice mode's level meter: `level` is what the microphone hears now.
    w.utterances = []; w.level = 0; w.contexts = 0; w.audioOpen = 0; w.meterFails = false; w.hiddenPage = false; w.cueTones = [];
    Object.defineProperty(document, 'hidden', {configurable: true, get: () => w.hiddenPage});
    // With `gestureAudio`, a context works as in Safari: it starts or resumes only within a second of a key press or tap.
    w.gestureAt = -Infinity; w.gestureAudio = false;
    for (const name of ['keydown', 'pointerdown']) window.addEventListener(name, () => { w.gestureAt = Date.now(); }, true);
    const gesture = () => !w.gestureAudio || Date.now() - w.gestureAt < 1000;
    w.AudioContext = class {
      currentTime = 0; state = gesture() ? 'running' : 'suspended'; destination = {};
      mic = false;
      // `contexts` counts open microphone contexts; `audioOpen` counts every open context.
      constructor() { if (w.meterFails) throw new Error('no audio'); w.audioOpen++; }
      resume() { if (!gesture()) return new Promise(() => undefined); this.state = 'running'; return Promise.resolve(); }
      createAnalyser() { return {fftSize: 32, getFloatTimeDomainData(samples: Float32Array) { samples.fill(w.level); }}; }
      createMediaStreamSource() { if (!this.mic) { this.mic = true; w.contexts++; } return {connect() {}}; }
      createOscillator() {
        let freq = 0;
        const osc: any = {
          type: 'sine', onended: null,
          frequency: {setValueAtTime(v: number) { freq = v; }},
          connect() {}, disconnect() {},
          start() { w.cueTones.push(freq); },
          stop() { window.setTimeout(() => osc.onended?.(), 150); },
        };
        return osc;
      }
      createGain() {
        return {
          gain: {setValueAtTime() {}, linearRampToValueAtTime() {}, exponentialRampToValueAtTime() {}},
          connect() {}, disconnect() {},
        };
      }
      close() { w.audioOpen--; if (this.mic) w.contexts--; return Promise.resolve(); }
    };
    w.SpeechSynthesisUtterance = class { text: string; voice = null; lang = ''; rate = 1; onend = null; onerror = null; constructor(text: string) { this.text = text; } };
    w.opened = 0; w.deferMic = false; w.pendingMic = []; w.lastTracks = [];
    const stream = () => {
      w.opened++;
      const tracks = [{onended: null as any, stop() { w.tracksStopped++; }}];
      w.lastTracks = tracks;
      return {getTracks: () => tracks};
    };
    Object.defineProperty(navigator, 'mediaDevices', {value: {getUserMedia: async () => {
      if (w.micDenied) throw new DOMException('denied', 'NotAllowedError');
      // A permission prompt that the test answers later.
      if (w.deferMic) return new Promise(resolve => w.pendingMic.push(() => resolve(stream())));
      return stream();
    }}});
    w.MediaRecorder = class {
      static isTypeSupported(type: string) { return type === 'audio/webm;codecs=opus'; }
      state = 'inactive'; mimeType: string; ondataavailable: any = null; onstop: any = null;
      constructor(_stream: unknown, options: {mimeType: string}) { this.mimeType = options.mimeType; }
      start() { if (w.recorderFails) throw new DOMException('busy', 'NotSupportedError'); this.state = 'recording'; }
      stop() {
        this.state = 'inactive';
        this.ondataavailable?.({data: new Blob([new Uint8Array([0x1a, 0x45, 0xdf, 0xa3, 1, 2, 3])], {type: this.mimeType})});
        this.onstop?.();
      }
    };
  });
  await shell(page);
  await page.addStyleTag({content: script('appearance.css')});
  const posts: {type: string; seconds: number; body: number[]}[] = [];
  const answers: {status: number; body: unknown; gate?: Promise<void>}[] = [];
  await page.route('**/api/speech/transcribe', async route => {
    const request = route.request();
    posts.push({type: request.headers()['content-type'], seconds: Number(request.headers()['x-clip-seconds']),
      body: [...(request.postDataBuffer() || [])].slice(0, 4)});
    const answer = answers.shift()!;
    await answer.gate;
    await route.fulfill({status: answer.status, contentType: 'application/json', body: JSON.stringify(answer.body)});
  });
  await page.evaluate(() => {
    const w = window as any; w.sent = []; w.spoken = []; w.stopCalls = 0; w.warmups = 0;
    w.composer = w.PlatformChatView.mountComposer(document.querySelector('#chat-form'), {
      submit: async (text: string, files?: File[], spoken?: boolean) => { w.sent.push(text); w.spoken.push(spoken === true); return true; }, create: async () => {}, error: () => {},
      warmup: () => { w.warmups++; },
      stop: async () => { w.stopCalls++; },
      typed: (text: string, spoken: boolean) => { w.typed = [text, spoken]; },
    });
    w.composer.setAvailability({disabled: false, canCreate: true});
  });
  const mic = page.locator('#dictate'), input = page.getByRole('textbox', {name: 'Message', exact: true});
  const status = page.locator('#dictation-status');
  // Dictation is off until the company turns it on.
  await expect(mic).toHaveCount(0);
  await page.evaluate(() => (window as any).PlatformChatView.setDictation(true));
  await expect(mic).toHaveAccessibleName('Start dictation');
  const recordClip = async () => {
    await mic.click();
    await expect(mic).toHaveAttribute('aria-pressed', 'true');
    await page.waitForTimeout(450);
    await mic.click();
  };
  // The transcript joins the typed text for review; nothing is sent until the member presses Send.
  await input.fill('Note:');
  answers.push({status: 200, body: {text: 'book the room for Friday'}});
  await recordClip();
  await expect(input).toHaveValue('Note: book the room for Friday');
  expect(await page.evaluate(() => (window as any).sent)).toEqual([]);
  expect(posts).toHaveLength(1);
  expect(posts[0].type).toBe('audio/webm');
  expect(posts[0].seconds).toBeGreaterThanOrEqual(0.4);
  expect(posts[0].seconds).toBeLessThanOrEqual(120);
  expect(posts[0].body).toEqual([0x1a, 0x45, 0xdf, 0xa3]);
  expect(await page.evaluate(() => (window as any).tracksStopped)).toBe(1);
  expect(await page.evaluate(() => (window as any).cancels)).toBeGreaterThan(0);
  // Space in the message box types a space; held elsewhere on the page it records. A refusal keeps the text.
  await input.press('End'); await input.press('Space');
  await expect(input).toHaveValue('Note: book the room for Friday ');
  expect(posts).toHaveLength(1);
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  answers.push({status: 424, body: {error: 'The speech service refused the company key. Ask your company administrator to check the dictation key.'}});
  await page.keyboard.down('Space');
  await expect(mic).toHaveAttribute('aria-pressed', 'true');
  await page.waitForTimeout(450);
  await page.keyboard.up('Space');
  const toast = page.locator('#app-toast-stack .app-toast-error');
  await expect(toast).toContainText(/refused the company key/);
  await expect(status).toBeHidden();
  await expect(input).toHaveValue('Note: book the room for Friday ');
  // A clip too short to hold speech, and a blocked microphone, send nothing and say what to do.
  await mic.click();
  await expect(mic).toHaveAttribute('aria-pressed', 'true');
  await mic.click();
  await expect(status).toHaveText('Recording was too short. Click the microphone, speak, and click again to stop.');
  const dismissNotice = status.locator('.composer-dictation-dismiss');
  await expect(dismissNotice).toBeVisible();
  await dismissNotice.click();
  await expect(status).toBeHidden();
  await page.evaluate(() => { (window as any).micDenied = true; });
  await mic.click();
  await expect(toast).toContainText(/The microphone is blocked/);
  await expect(status).toBeHidden();
  expect(posts).toHaveLength(2);
  expect(await page.evaluate(() => (window as any).sent)).toEqual([]);
  await page.evaluate(() => { (window as any).micDenied = false; });
  // A reply that completes while the microphone records is not spoken into the recording; it follows the stop.
  await page.evaluate(running => {
    const w = window as any;
    localStorage.setItem('dezk.read-aloud.member-1', JSON.stringify({auto: true}));
    w.PlatformChatView.setReadAloudCompany('local_and_online', 'member-1');
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {
      actions: {retry: () => {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}}, loadOlder: async () => {}});
    w.view.update('one', [running], false);
  }, {...turn(2), state: 'admitted', outcome: 'incomplete', chunks: ['Working.']});
  let release = () => {};
  answers.push({status: 200, body: {text: 'late words'}, gate: new Promise<void>(resolve => { release = resolve; })});
  await mic.click();
  await expect(mic).toHaveAttribute('aria-pressed', 'true');
  await page.evaluate(done => (window as any).view.update('one', [done], false),
    {...turn(2), state: 'completed', outcome: 'completed', chunks: ['Reply done.']});
  expect(await page.evaluate(() => (window as any).spoken)).toEqual([]);
  await page.waitForTimeout(450);
  await mic.click();
  await expect.poll(() => page.evaluate(() => (window as any).spoken)).toEqual(['Reply done.']);
  // The member moves to another conversation before the text comes back: it stays out of the other draft.
  await expect(status).toHaveText('Turning speech into text…');
  await page.evaluate(() => (window as any).composer.showDraft('Another draft'));
  release();
  await expect.poll(() => posts.length).toBe(3);
  await page.waitForTimeout(100);
  await expect(input).toHaveValue('Another draft');
  await expect(status).toBeHidden();
  // A recording stopped while the microphone opens, then a second start: the first stream closes at once, and
  // stopping the second leaves no microphone open.
  await page.evaluate(() => { (window as any).deferMic = true; });
  await mic.click(); await mic.click(); await mic.click();
  await expect.poll(() => page.evaluate(() => (window as any).pendingMic.length)).toBe(2);
  await page.evaluate(() => { for (const answer of (window as any).pendingMic.splice(0)) answer(); });
  await expect(mic).toHaveAttribute('aria-pressed', 'true');
  await mic.click();
  await expect(mic).toHaveAttribute('aria-pressed', 'false');
  expect(await page.evaluate(() => [(window as any).opened, (window as any).tracksStopped]))
    .toEqual(await page.evaluate(() => [(window as any).opened, (window as any).opened]));
  expect(posts).toHaveLength(3);
  // The administrator's Voice rows: choosing a key fills the suggested model as a value, and a radio sits by its label.
  const saves: unknown[] = [];
  await page.route('**/company/voice-settings', async route => {
    const change = route.request().postDataJSON(); saves.push(change);
    await route.fulfill({json: {...snapshot, ...change, dictation: true, working: true, voice_working: Boolean(change.provider_voice)}});
  });
  const snapshot = {browser_voices: 'local_and_online', dictation: false, wake_word: true, key: '', base_url: '', model: '', working: false,
    provider_voice: false, voice_key: '', voice_base_url: '', voice_model: '', voice_name: '', voice_working: false,
    suggested_voice_models: {'openai-api': 'gpt-4o-mini-tts', openai: 'tts-1'}, suggested_voice: 'alloy',
    browser_voice_choices: [{value: 'local_and_online', label: 'Local and online', help: 'Any voice of the browser.'},
      {value: 'local_only', label: 'Local only', help: 'Only voices on the device.'}, {value: 'off', label: 'Off', help: 'No Listen button.'}],
    keys: [{id: 'k1', name: 'OPENAI 2', provider: 'openai-api', kind: 'OpenAI API'}, {id: 'k2', name: 'Team speech server', provider: 'openai', kind: 'OpenAI-compatible'}],
    openai_api_base: 'https://api.openai.com',
    suggested_models: {'openai-api': 'gpt-4o-mini-transcribe', openai: 'whisper-1'}};
  await page.evaluate(data => { const root = document.createElement('div'); root.id = 'voice-settings-view'; document.body.append(root);
    (window as any).PlatformChatView.mountVoiceSettings(root, data, 'csrf'); }, snapshot);
  const dictationRow = page.locator('#voice-dictation');
  await expect(dictationRow.locator('.connector-status')).toHaveText('Off');
  await dictationRow.locator('> details > summary').click();
  const providerField = page.getByLabel('Speech provider');
  const presetField = page.getByLabel('Model', {exact: true});
  const keyField = page.getByLabel('Key', {exact: true});
  const destination = dictationRow.locator('#voice-destination');
  const model = page.getByLabel('Transcription model');
  // Starts on OpenAI with preset model filled, fixed destination visible before Save, and Key filtered to OpenAI API keys.
  await expect(providerField).toHaveValue('openai');
  await expect(presetField).toHaveValue('gpt-4o-mini-transcribe');
  await expect(keyField.locator('option')).toHaveText(['Choose a key', 'OPENAI 2 (OpenAI API)']);
  await expect(destination).toHaveText('Recordings go to https://api.openai.com.');
  await expect(page.getByLabel('Server URL')).toHaveCount(0);
  // Dezk Managed AI hides the manual Key selector in Dictation without inheriting a previously selected third-party key.
  await providerField.selectOption('groq');
  await keyField.selectOption('k2');
  await providerField.selectOption('dezk-managed-ai');
  await expect(page.locator('#voice-key')).toHaveCount(0);
  await expect(page.locator('#voice-dictation-managed-status')).toContainText('Dezk Managed AI is not set up yet.');
  await expect(page.getByRole('button', {name: 'Turn dictation on'})).toBeDisabled();
  // Switching to Groq keeps its URL fixed (no Server URL input), shows its destination, and filters keys to OpenAI-compatible keys.
  await providerField.selectOption('groq');
  await expect(presetField).toHaveValue('whisper-large-v3-turbo');
  await expect(keyField.locator('option')).toHaveText(['Choose a key', 'Team speech server (OpenAI-compatible)']);
  await expect(destination).toHaveText('Recordings go to https://api.groq.com/openai/v1.');
  await expect(page.getByLabel('Server URL')).toHaveCount(0);
  await dictationRow.locator('.model-connection summary').click();
  expect(await model.getAttribute('placeholder')).toBeNull();
  await expect(model).toHaveValue('whisper-large-v3-turbo');
  // A custom model edited by the administrator survives a provider switch, and clearing refills on the next switch.
  await model.fill('large-v3');
  await providerField.selectOption('openai');
  await expect(model).toHaveValue('large-v3');
  await model.fill('');
  // Self-hosted/other shows Server URL; changing the destination clears the chosen key and disables Save.
  await providerField.selectOption('own');
  await expect(model).toHaveValue('whisper-1');
  const serverUrl = page.getByLabel('Server URL');
  await expect(serverUrl).toHaveValue('');
  await expect(destination).toHaveText('Enter a server URL to choose where recordings go.');
  await serverUrl.fill('https://speech-a.example.com/v1');
  await expect(destination).toHaveText('Recordings go to https://speech-a.example.com/v1.');
  await keyField.selectOption('k2');
  await expect(page.getByRole('button', {name: 'Turn dictation on'})).toBeEnabled();
  await serverUrl.fill('https://speech-b.example.com/v1');
  await expect(keyField).toHaveValue('');
  await expect(page.getByRole('button', {name: 'Turn dictation on'})).toBeDisabled();
  await expect(destination).toHaveText('Recordings go to https://speech-b.example.com/v1.');
  await providerField.selectOption('groq');
  await keyField.selectOption('k2');
  await page.getByRole('button', {name: 'Turn dictation on'}).click();
  await expect(dictationRow.locator('.connector-status')).toHaveText('On · Team speech server · whisper-large-v3-turbo');
  expect(saves).toEqual([{dictation: true, key: 'k2', base_url: 'https://api.groq.com/openai/v1', model: 'whisper-large-v3-turbo'}]);
  // Switching to OpenAI clears the Groq key selection and saves cleanly with the OpenAI API key.
  await providerField.selectOption('openai');
  await expect(keyField).toHaveValue('');
  await keyField.selectOption('k1');
  await page.getByRole('button', {name: 'Save changes'}).click();
  await expect(dictationRow.locator('.connector-status')).toHaveText('On · OPENAI 2 · gpt-4o-mini-transcribe');
  expect(saves[1]).toEqual({dictation: true, key: 'k1', base_url: '', model: 'gpt-4o-mini-transcribe'});
  // ADR 0305 unified Read aloud card: Off / Browser voices / Company voice in one row.
  // For OpenAI, Voice name is hidden because members choose their own voice style in Account -> Read aloud;
  // for Self-hosted servers, Voice name appears so the admin can supply the server's voice ID.
  const readAloudRow = page.locator('#voice-read-aloud');
  await expect(readAloudRow.locator('.connector-status')).toHaveText('Browser voices · Local and online');
  await readAloudRow.locator('> details > summary').click();
  const [radio, words] = [(await page.getByRole('radio', {name: /Local only/}).boundingBox())!, (await page.getByText('Local only', {exact: true}).boundingBox())!];
  expect([Math.abs(radio.y + radio.height / 2 - (words.y + words.height / 2)) < 12, radio.x + radio.width <= words.x]).toEqual([true, true]);
  await readAloudRow.getByRole('radio', {name: /^Company voice/}).check();
  await expect(page.getByLabel('Voice provider')).toHaveValue('openai');
  await expect(page.getByLabel('Speech model')).toHaveValue('gpt-4o-mini-tts');
  await expect(page.getByLabel('Speech model').locator('option')).toHaveCount(4);
  await expect(page.locator('#voice-output-voice')).toHaveCount(0);
  // ElevenLabs and Deepgram presets use an OpenAI-compatible key with fixed URLs and curated voices.
  await expect(providerField.locator('option')).toHaveCount(6);
  await expect(providerField.locator('option[value="dezk-managed-ai"]')).toHaveText('Dezk Managed AI');
  await expect(page.getByLabel('Voice provider').locator('option[value="dezk-managed-ai"]')).toHaveText('Dezk Managed AI');
  await page.getByLabel('Voice provider').selectOption('dezk-managed-ai');
  await expect(page.locator('#voice-output-key')).toHaveCount(0);
  await expect(page.locator('#voice-output-managed-status')).toContainText('Dezk Managed AI is not set up yet.');
  await expect(page.locator('#voice-output-model option[value="tts-1-hd"]')).toHaveCount(0);
  await page.getByLabel('Voice provider').selectOption('elevenlabs');
  await expect(page.getByLabel('Speech model')).toHaveValue('eleven_flash_v2_5');
  await expect(readAloudRow.locator('#voice-output-destination')).toHaveText('Reply text goes to https://api.elevenlabs.io.');
  await expect(page.locator('#voice-output-voice')).toHaveCount(0);
  await page.getByLabel('Voice provider').selectOption('deepgram');
  await expect(page.getByLabel('Speech model')).toHaveValue('aura-2');
  await expect(readAloudRow.locator('#voice-output-destination')).toHaveText('Reply text goes to https://api.deepgram.com.');
  await expect(page.locator('#voice-output-voice')).toHaveCount(0);
  await page.getByLabel('Voice provider').selectOption('openai');
  // "Other model…" lets admins enter a newly released OpenAI model ID.
  await page.locator('#voice-output-model').selectOption('');
  await expect(page.locator('#voice-output-model-custom')).toBeVisible();
  await page.locator('#voice-output-model-custom').fill('gpt-4o-mini-tts-2026');
  await page.locator('#voice-output-model').selectOption('gpt-4o-mini-tts');
  await expect(page.locator('#voice-output-model-custom')).toHaveCount(0);
  // Switching to Self-hosted shows the Voice name input; switching back to OpenAI hides it again.
  await page.getByLabel('Voice provider').selectOption('own');
  await expect(page.locator('#voice-output-voice')).toBeVisible();
  await page.getByLabel('Voice provider').selectOption('openai');
  await expect(page.locator('#voice-output-voice')).toHaveCount(0);
  await expect(page.getByLabel('Voice key').locator('option')).toHaveText(['Choose a key', 'OPENAI 2 (OpenAI API)']);
  await expect(readAloudRow.locator('#voice-output-destination')).toHaveText('Reply text goes to https://api.openai.com.');
  await expect(page.getByRole('button', {name: 'Use the company voice'})).toBeDisabled();
  await page.getByLabel('Voice key').selectOption('k1');
  await page.getByRole('button', {name: 'Use the company voice'}).click();
  await expect(readAloudRow.locator('.connector-status')).toHaveText('Company voice · OPENAI 2 · gpt-4o-mini-tts');
  expect(saves[2]).toEqual({provider_voice: true, voice_key: 'k1', voice_base_url: '', voice_model: 'gpt-4o-mini-tts', voice_name: 'alloy'});
  await expect(page.locator('#voice-provider-test')).toBeEnabled();
  await page.evaluate(() => { (window as any).platformSpeechRead = async () => { throw new Error('Voice service returned 503.'); }; });
  await page.locator('#voice-provider-test').click();
  await expect(readAloudRow.locator('.voice-test-error')).toHaveText('Voice service returned 503.');
  // Switching back to Browser voices saves immediately and syncs live read-aloud state.
  await readAloudRow.getByRole('radio', {name: /^Browser voices/}).check();
  await expect(readAloudRow.locator('.connector-status')).toHaveText('Browser voices · Local and online');
  expect(saves[3]).toEqual({browser_voices: 'local_and_online', provider_voice: false, voice_key: 'k1', voice_base_url: '', voice_model: 'gpt-4o-mini-tts', voice_name: 'alloy'});
  // Turning Read aloud Off and then back to Browser voices defaults to local_only (privacy-first).
  await readAloudRow.getByRole('radio', {name: /^Off/}).check();
  await expect(readAloudRow.locator('.connector-status')).toHaveText('Off');
  expect(saves[4]).toEqual({browser_voices: 'off'});
  await readAloudRow.getByRole('radio', {name: /^Browser voices/}).check();
  await expect(readAloudRow.locator('.connector-status')).toHaveText('Browser voices · Local only');
  expect(saves[5]).toEqual({browser_voices: 'local_only'});
  // ADR 0312: Admin -> Voice wake-word policy row defaults to Allowed and toggles cleanly.
  const wakePolicyRow = page.locator('#voice-wake-policy');
  await expect(wakePolicyRow.locator('.connector-status')).toHaveText('Allowed');
  await wakePolicyRow.locator('> details > summary').click();
  await wakePolicyRow.getByRole('button', {name: 'Disable wake word'}).click();
  await expect(wakePolicyRow.locator('.connector-status')).toHaveText('Off');
  expect(saves[6]).toEqual({wake_word: false});
  // External platform:voice-changed refreshes the Voice tab from /api/bootstrap without a page reload.
  await page.route('https://chat.test/api/bootstrap', async route => {
    await route.fulfill({json: {snapshots: {voice: {
      ...snapshot,
      dictation: true,
      key: 'k2',
      base_url: 'https://api.groq.com/openai/v1',
      model: 'whisper-large-v3',
      working: true,
    }}}});
  });
  await page.evaluate(() => window.dispatchEvent(new Event('platform:voice-changed')));
  await expect(dictationRow.locator('.connector-status')).toHaveText('On · Team speech server · whisper-large-v3');
  await dictationRow.locator('> details > summary').click();
  await expect(providerField).toHaveValue('groq');
  await expect(keyField).toHaveValue('k2');
  await expect(presetField).toHaveValue('whisper-large-v3');
  await page.unroute('https://chat.test/api/bootstrap');
  // The member's Auto-read checkbox sits before its words on one row.
  await page.evaluate(() => {
    const drawer = document.createElement('section'); drawer.className = 'drawer wide'; drawer.id = 'account';
    const root = document.createElement('div'); drawer.append(root); document.body.prepend(drawer);
    (window as any).PlatformChatView.setReadAloudCompany('local_and_online', 'member-1', true, '21m00Tcm4TlvDq8ikWAM',
      ['EXAVITQu4vr4xnSDxMaL', '21m00Tcm4TlvDq8ikWAM', 'aura-2-thalia-en']);
    (window as any).PlatformChatView.mountReadAloudSettings(root);
  });
  await expect(page.locator('#read-aloud-provider-voice option')).toHaveText(['Default (Rachel)', 'Sarah', 'Rachel', 'Thalia']);
  await page.evaluate(() => {
    (window as any).PlatformChatView.setReadAloudCompany('local_and_online', 'member-1', false, '', []);
  });
  const auto = page.getByRole('checkbox', {name: /Auto-read replies/});
  const [check, label] = [(await auto.boundingBox())!, (await page.locator('#read-aloud-auto + span').boundingBox())!];
  expect([check.x + check.width <= label.x, Math.abs(check.y - label.y) < 12]).toEqual([true, true]);
  // Voice mode, typed as /voice: the microphone listens, a pause after speech ends the recording, the text waits in the
  // message box, the reply is read aloud although Auto-read is off, and then the microphone listens again.
  await page.evaluate(() => { localStorage.setItem('dezk.read-aloud.member-1', JSON.stringify({auto: false, interrupt: false}));
    Object.assign(window as any, {utterances: [], deferMic: false}); });
  await page.clock.install();
  await input.fill('/voice');
  await expect(page.locator('#chat-commands')).toContainText('wake on|off');
  await input.press('Enter');
  await expect(status).toContainText('Listening…');
  await expect(page.locator('#voice-mode-off')).toBeVisible();
  const opened = await page.evaluate(() => (window as any).opened);
  answers.push({status: 200, body: {text: 'what is on my calendar'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(800);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(1600);
  await expect(input).toHaveValue('what is on my calendar');
  await expect(status).toContainText('Voice mode · the microphone listens again after the reply');
  await expect(input).toHaveAttribute('placeholder', 'Message your agent');
  await expect(page.locator('#voice-listen-now')).toBeVisible();
  expect(await page.evaluate(() => [(window as any).opened, (window as any).contexts])).toEqual([opened, 0]);
  expect(posts).toHaveLength(4);
  expect(await page.evaluate(() => (window as any).sent)).toEqual([]);
  // The reply completes and is read; at its end the microphone listens again.
  await page.evaluate(done => (window as any).view.update('one', [done], false),
    {...turn(3), state: 'admitted', outcome: 'incomplete', chunks: ['…']});
  await page.evaluate(done => (window as any).view.update('one', [done], false),
    {...turn(3), state: 'completed', outcome: 'completed', chunks: ['You have two meetings.']});
  await expect.poll(() => page.evaluate(() => (window as any).spoken.at(-1))).toBe('You have two meetings.');
  expect(await page.evaluate(() => (window as any).opened)).toBe(opened);
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(opened + 1);
  await expect(status).toContainText('Listening');
  await expect(input).toHaveAttribute('placeholder', 'listening...');
  // A recording without speech is never sent, and 30 seconds of it end voice mode and close the microphone.
  await page.clock.runFor(30_500);
  await expect(status).toHaveText('Voice mode is off: no speech for 30 seconds.');
  expect(posts).toHaveLength(4);
  expect(await page.evaluate(() => [(window as any).opened, (window as any).tracksStopped, (window as any).contexts]))
    .toEqual(await page.evaluate(() => [(window as any).opened, (window as any).opened, 0]));
  // /voice again while it listens turns it off at once and drops the recording.
  await input.fill('/voice'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(500);
  await input.fill('/voice'); await input.press('Enter');
  await expect(page.locator('#voice-mode-off')).toHaveCount(0);
  await page.clock.runFor(3000);
  expect(posts).toHaveLength(4);
  // Stop reading in voice mode: the microphone listens at once instead of waiting for a reading that never ends.
  const listenAgain = async (said: string, reply: number) => {
    answers.push({status: 200, body: {text: said}});
    await page.evaluate(() => { (window as any).level = 0.2; });
    await page.clock.runFor(300);
    await page.evaluate(() => { (window as any).level = 0.03; });
    await page.clock.runFor(1600);
    await expect(input).toHaveValue(new RegExp(said + '$'));
    await page.evaluate(() => { (window as any).level = 0; });
    await page.evaluate(([running, done]) => { const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false); },
      [{...turn(reply), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(reply), state: 'completed', outcome: 'completed', chunks: [`Reply ${reply}.`]}]);
    await expect.poll(() => page.evaluate(() => (window as any).spoken.at(-1))).toBe(`Reply ${reply}.`);
  };
  // Immediate 0.05 RMS speech right after empty startup buffers still opens capture instead of being
  // swallowed as ambient noise, while sub-speech 0.03 ambient, distant chatter, and spikes stay quiet.
  await page.evaluate(() => { (window as any).level = 0; });
  await input.fill('/voice'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  const warmupsBeforeImmediate = await page.evaluate(() => (window as any).warmups);
  await page.clock.runFor(150);
  await page.evaluate(() => { (window as any).level = 0.05; });
  await page.clock.runFor(2500);
  await expect(status).toContainText('Listening');
  expect(await page.evaluate(() => (window as any).warmups)).toBe(warmupsBeforeImmediate + 1);
  expect(posts).toHaveLength(4);
  await input.fill('/voice'); await input.press('Enter');
  await expect(page.locator('#voice-mode-off')).toHaveCount(0);
  expect(posts).toHaveLength(4);
  await page.evaluate(() => { (window as any).level = 0.03; });
  await input.fill('/voice'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  const warmupsBeforeChatter = await page.evaluate(() => (window as any).warmups);
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0.075; });
  await page.clock.runFor(500);
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(100);
  await page.evaluate(() => { (window as any).level = 0.03; });
  await page.clock.runFor(400);
  await expect(status).toContainText('Listening');
  expect(await page.evaluate(() => (window as any).warmups)).toBe(warmupsBeforeChatter);
  expect(posts).toHaveLength(4);
  await listenAgain('read me the news', 4);
  expect(await page.evaluate(() => (window as any).warmups)).toBe(warmupsBeforeChatter + 1);
  let before = await page.evaluate(() => (window as any).opened);
  await page.getByRole('button', {name: 'Stop reading'}).click();
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(before + 1);
  await expect(status).toContainText('Listening');
  // Clicking Listen while hands-free listening is active yields the microphone and speaks the reply; Stop reading resumes listening.
  await page.getByRole('button', {name: 'Listen'}).click();
  await expect(page.getByRole('button', {name: 'Stop reading'})).toBeVisible();
  await expect.poll(() => page.evaluate(() => (window as any).spoken.at(-1))).toBe('Reply 4.');
  before = await page.evaluate(() => (window as any).opened);
  await page.getByRole('button', {name: 'Stop reading'}).click();
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(before + 1);
  await expect(status).toContainText('Listening');
  // Clicking Listen and letting playback finish naturally also resumes hands-free listening.
  await page.getByRole('button', {name: 'Listen'}).click();
  await expect(page.getByRole('button', {name: 'Stop reading'})).toBeVisible();
  before = await page.evaluate(() => (window as any).opened);
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(before + 1);
  await expect(status).toContainText('Listening');
  // A page in the background ends voice mode and drops its recording; a reply that completes there opens no microphone.
  await page.evaluate(() => { (window as any).level = 0.2; (window as any).hiddenPage = true; document.dispatchEvent(new Event('visibilitychange')); });
  await expect(status).toBeHidden();
  before = await page.evaluate(() => (window as any).opened);
  await page.evaluate(([running, done]) => { const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false); },
    [{...turn(5), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(5), state: 'completed', outcome: 'completed', chunks: ['Reply 5.']}]);
  await page.clock.runFor(3000);
  expect(await page.evaluate(() => [(window as any).opened, (window as any).tracksStopped, (window as any).contexts]))
    .toEqual([before, before, 0]);
  expect(posts).toHaveLength(5);
  // A browser that cannot measure the microphone closes it at once and ends voice mode; Talk still records.
  await page.evaluate(() => { Object.assign(window as any, {hiddenPage: false, level: 0, meterFails: true}); });
  await input.fill('/voice'); await input.press('Enter');
  await expect(status).toHaveText('Voice mode is off: this browser could not measure the microphone. Hold Talk to dictate.');
  expect(await page.evaluate(() => [(window as any).opened, (window as any).tracksStopped])).toEqual([before + 1, before + 1]);
  await page.clock.runFor(130_000);
  expect(posts).toHaveLength(5);
  // A recorder that cannot start closes the microphone and its meter and says so, for Talk and for voice mode.
  await page.evaluate(() => { Object.assign(window as any, {meterFails: false, recorderFails: true}); });
  // Held with Enter: the panels mounted above cover the button for the mouse.
  await mic.focus();
  await page.keyboard.down('Enter');
  await expect(toast).toContainText('The microphone could not start recording. Try again, or type your message.');
  await expect(status).toBeHidden();
  await page.keyboard.up('Enter');
  await input.fill('/voice'); await input.press('Enter');
  await expect(status).toHaveText('Voice mode is off: the microphone could not start recording. Try again, or type your message.');
  await page.clock.runFor(130_000);
  expect(await page.evaluate(() => [(window as any).opened - (window as any).tracksStopped, (window as any).contexts, (window as any).opened]))
    .toEqual([0, 0, before + 3]);
  await expect(mic).toHaveAttribute('aria-pressed', 'false');
  expect(posts).toHaveLength(5);
  // Continuous 0.05 RMS speech past 2 s does not elevate ambientFloor or cut off mid-utterance,
  // whereas an empty/ambient 0.05 clip teaches ambientFloor so re-armed listening stays quiet.
  const postsBeforeElevated = posts.length;
  answers.push({status: 200, body: {text: 'quiet sentence'}});
  await page.evaluate(() => { (window as any).recorderFails = false; (window as any).level = 0.05; });
  await input.fill('/voice'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  await page.clock.runFor(2500);
  await expect(status).toContainText('Listening');
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(1600);
  await expect(input).toHaveValue('quiet sentence');
  expect(posts).toHaveLength(postsBeforeElevated + 1);
  await input.fill('/voice'); await input.press('Enter');
  await expect(page.locator('#voice-mode-off')).toHaveCount(0);
  answers.push({status: 200, body: {text: ''}});
  await page.evaluate(() => { (window as any).level = 0.05; });
  await input.fill('/voice'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(900);
  await expect(status).toContainText('Listening');
  expect(posts).toHaveLength(postsBeforeElevated + 2);
  await page.evaluate(() => { (window as any).level = 0.05; });
  await page.clock.runFor(30_500);
  await expect(status).toHaveText('Voice mode is off: no speech for 30 seconds.');
  expect(posts).toHaveLength(postsBeforeElevated + 2);
  // A gradual quiet onset (100 ms at 0.03 before 0.05 speech) does not lock the noise floor prematurely.
  await input.fill('');
  answers.push({status: 200, body: {text: 'gradual quiet onset'}});
  await page.evaluate(() => { (window as any).level = 0.03; });
  await input.fill('/voice'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  await page.clock.runFor(100);
  await page.evaluate(() => { (window as any).level = 0.05; });
  await page.clock.runFor(500);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(1600);
  await expect(input).toHaveValue('gradual quiet onset');
  expect(posts).toHaveLength(postsBeforeElevated + 3);
  await input.fill('/voice'); await input.press('Enter');
  await expect(page.locator('#voice-mode-off')).toHaveCount(0);
  await page.evaluate(() => { (window as any).level = 0; });
  // Send on release, the member's choice on the Account Voice page: defaults to instant send (0 s) and 0.7 s pause;
  // setting send delay to 1 s shows the cancelable countdown.
  await page.evaluate(() => { const root = document.createElement('div'); document.querySelector('#account')!.append(root);
    (window as any).PlatformChatView.mountDictationSettings(root); (window as any).recorderFails = false; });
  await page.getByRole('checkbox', {name: /Auto-send dictation/}).check();
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('dezk.read-aloud.member-1')!).send)).toBe(true);
  await page.locator('.voice-advanced > summary').click();
  await page.locator('#dictation-send-delay').selectOption('1');
  await page.locator('.voice-advanced > summary').click();
  const dictate = async (said: string) => {
    answers.push({status: 200, body: {text: said}});
    await mic.focus(); await page.keyboard.press('Enter');
    await expect(mic).toHaveAttribute('aria-pressed', 'true');
    await page.clock.runFor(1000); await page.keyboard.press('Enter');
  };
  const sent = () => page.evaluate(() => (window as any).sent as string[]);
  const already = (await sent()).length;
  await input.fill('');
  await dictate('book the meeting room');
  await expect(status).toContainText('Sending in 1 s');
  await expect(input).not.toBeFocused();
  await page.clock.runFor(1100);
  await expect.poll(sent).toEqual([...(await sent()).slice(0, already), 'book the meeting room']);
  await expect(input).toHaveValue('');
  await expect(input).not.toBeFocused();
  // Voice mode is off: sending dictated text plays no acknowledgment cue.
  expect(await page.evaluate(() => (window as any).cueTones)).toEqual([]);
  // Edit, typing, or typed text before the words stop the send: the words wait for Send.
  await dictate('call the bank');
  await expect(status).toContainText('Sending in');
  await page.locator('#dictation-edit').click();
  await dictate('and');
  await expect(input).toHaveValue('call the bank and');
  await page.clock.runFor(3000);
  expect((await sent()).length).toBe(already + 1);
  // Any change during the wait stops the send, and the end of the wait checks again: a space typed, the choice
  // turned off, dictation turned off, or a file removed. The words stay in the box.
  const stopsTheSend = async (said: string, act: () => Promise<unknown>) => {
    await input.fill(''); await dictate(said);
    await expect(status).toContainText('Sending in');
    await act();
    await page.clock.runFor(3000);
    expect((await sent()).length).toBe(already + 1);
  };
  await stopsTheSend('first words', async () => { await input.press('End'); await input.pressSequentially(' '); });
  await expect(input).toHaveValue('first words ');
  await expect(status).not.toContainText('Sending in');
  const choice = page.getByRole('checkbox', {name: /Auto-send dictation/});
  await stopsTheSend('second words', () => choice.uncheck());
  await choice.check();
  await stopsTheSend('third words', () => page.evaluate(() => (window as any).PlatformChatView.setDictation(false)));
  await expect(input).toHaveValue('third words');
  await page.evaluate(() => (window as any).PlatformChatView.setDictation(true));
  await page.locator('#chat-attach').setInputFiles({name: 'note.txt', mimeType: 'text/plain', buffer: Buffer.from('x')});
  await stopsTheSend('fourth words', () => page.getByRole('button', {name: 'Remove note.txt'}).click());
  // A new recording during the wait stops the send; the new words join the old ones and wait for Send.
  await stopsTheSend('fifth words', async () => {
    answers.push({status: 200, body: {text: 'and more'}});
    await mic.focus(); await page.keyboard.press('Enter');
    await expect(mic).toHaveAttribute('aria-pressed', 'true');
  });
  await mic.focus(); await page.keyboard.press('Enter');
  await expect(input).toHaveValue('fifth words and more');
  await page.clock.runFor(3000);
  expect((await sent()).length).toBe(already + 1);
  // Words that read as a command wait for Send: the host reads /compact in an ordinary message too.
  await input.fill(''); await dictate('/compact');
  await expect(input).toHaveValue('/compact');
  await page.clock.runFor(3000);
  await expect(status).not.toContainText('Sending in');
  expect((await sent()).length).toBe(already + 1);
  // Voice mode uses the same choice: the pause after speech ends the recording, and the words send after the wait.
  await page.evaluate(() => { (window as any).gestureAudio = true; });
  await input.fill('/voice'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  await expect(input).not.toBeFocused();
  answers.push({status: 200, body: {text: 'what is the weather'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(1600);
  await expect(status).toContainText('Sending in');
  await expect(input).not.toBeFocused();
  await page.clock.runFor(2100);
  await expect.poll(async () => (await sent()).slice(already + 1)).toEqual(['what is the weather']);
  await expect(input).toHaveValue('');
  await expect(input).not.toBeFocused();
  // Voice mode plays a short synthesized cue on the automatic send, with no key press near it: the /voice Enter unlocked
  // the cue's AudioContext. It stays open until voice mode is off.
  await page.clock.runFor(200);
  expect(await page.evaluate(() => { const w = window as any; return [w.cueTones, w.contexts, w.audioOpen]; }))
    .toEqual([[987.77, 1975.53], 0, 1]);
  await input.fill('/voice'); await input.press('Enter');
  expect(await page.evaluate(() => { const w = window as any; w.gestureAudio = false; return w.audioOpen; })).toBe(0);
  // The host tells the model that a dictated message was spoken; a typed one is not (dev, 2026-12-07).
  await input.fill('typed words'); await input.press('Enter');
  await expect.poll(async () => (await sent()).slice(already)).toEqual(['book the meeting room', 'what is the weather', 'typed words']);
  expect(await page.evaluate(() => (window as any).spoken.slice(-3))).toEqual([true, true, false]);
  expect(await page.evaluate(() => (window as any).cueTones)).toEqual([987.77, 1975.53]);
  // The page keeps the mark with the draft it saves and restores. A correction keeps the mark; a replacement of the
  // whole draft is typed.
  await choice.uncheck();
  await dictate('fix the heater');
  await expect(input).toHaveValue('fix the heater');
  await expect(input).toBeFocused();
  expect(await page.evaluate(() => (window as any).typed)).toEqual(['fix the heater', true]);
  await input.press('End'); await input.pressSequentially(' now'); await input.press('Enter');
  await dictate('call the bank');
  await expect(input).toHaveValue('call the bank');
  await input.press('ControlOrMeta+a'); await input.pressSequentially('typed instead');
  expect(await page.evaluate(() => (window as any).typed)).toEqual(['typed instead', false]);
  await input.press('Enter');
  await dictate('call the bank');
  await expect(input).toHaveValue('call the bank');
  await input.press('ControlOrMeta+a'); await page.keyboard.insertText('call the dentist');
  expect(await page.evaluate(() => (window as any).typed)).toEqual(['call the dentist', false]);
  await input.fill('');
  await page.evaluate(() => (window as any).composer.showDraft('kept words', true)); await input.press('Enter');
  await page.evaluate(() => (window as any).composer.showDraft('typed draft')); await input.press('Enter');
  await expect.poll(async () => (await sent()).slice(-4)).toEqual(['fix the heater now', 'typed instead', 'kept words', 'typed draft']);
  expect(await page.evaluate(() => (window as any).spoken.slice(-4))).toEqual([true, false, true, false]);
  // Extended /voice subcommands, inline read-back toggle, playback controls, and configurable timers.
  await page.evaluate(() => { const account = document.querySelector<HTMLElement>('#account'); if (account) account.hidden = true; });
  const cmdNotice = page.locator('.chat-command-notice:not(.composer-dictation)');
  await input.fill('/voice read on'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Read-back is on');
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('dezk.read-aloud.member-1')!).auto)).toBe(true);
  await input.fill('/voice speed 1.25'); await input.press('Enter');
  await expect(cmdNotice).toContainText('1.25×');
  await input.fill('/voice speed faster'); await input.press('Enter');
  await expect(cmdNotice).toContainText('1.5×');
  await input.fill('/voice speed slower'); await input.press('Enter');
  await expect(cmdNotice).toContainText('1.25×');
  await input.fill('/voice replay'); await input.press('Enter');
  await expect(page.locator('#voice-stop-reading')).toHaveCount(0);
  const stopReply = page.getByRole('button', {name: 'Stop reading'});
  await expect(stopReply).toBeVisible();
  await expect(input).not.toBeFocused();
  await stopReply.click();
  await expect(stopReply).toHaveCount(0);
  await input.fill('/voice stop'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Stopped reading aloud');
  await input.fill('/voice read off'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Read-back is off');
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('dezk.read-aloud.member-1')!).auto)).toBe(false);
  // Configurable timers in Account -> Voice and via /voice delay, pause, timeout.
  await page.evaluate(() => { const account = document.querySelector<HTMLElement>('#account'); if (account) account.hidden = false; });
  await page.locator('.voice-advanced > summary').click();
  await expect(page.locator('#account')).toContainText('Silence after you finish speaking');
  await expect(page.locator('#account')).toContainText('Wait after transcription before sending');
  await expect(page.locator('#account')).toContainText('How long voice mode waits for you to start speaking');
  await page.locator('#dictation-send-delay').selectOption('3');
  await page.locator('#voice-pause').selectOption('2');
  await page.locator('#voice-timeout').selectOption('15');
  await page.evaluate(() => { const account = document.querySelector<HTMLElement>('#account'); if (account) account.hidden = true; });
  expect(await page.evaluate(() => {
    const p = JSON.parse(localStorage.getItem('dezk.read-aloud.member-1')!);
    return [p.sendDelay, p.pause, p.noSpeech];
  })).toEqual([3, 2, 15]);
  // Exercise /voice delay, /voice pause, and /voice timeout slash commands (and extra-token rejection).
  await input.fill('/voice delay 0'); await input.press('Enter');
  await expect(cmdNotice).toContainText('0 seconds (sends immediately)');
  await input.fill('/voice send on'); await input.press('Enter');
  await expect(cmdNotice).toContainText('sends immediately');
  await input.fill(''); await dictate('send right now');
  await expect(status).not.toContainText('Sending in');
  await expect.poll(async () => (await sent()).at(-1)).toBe('send right now');
  await input.fill('/voice delay 3'); await input.press('Enter');
  await expect(cmdNotice).toContainText('3 seconds');
  await input.fill('/voice pause 3'); await input.press('Enter');
  await expect(cmdNotice).toContainText('3 seconds');
  await input.fill('/voice timeout 30'); await input.press('Enter');
  await expect(cmdNotice).toContainText('30 seconds');
  await input.fill('/voice timeout 15 minutes'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Choose an idle timeout');
  expect(await page.evaluate(() => {
    const p = JSON.parse(localStorage.getItem('dezk.read-aloud.member-1')!);
    return [p.sendDelay, p.pause, p.noSpeech];
  })).toEqual([3, 3, 30]);
  await input.fill('/voice delay 3'); await input.press('Enter');
  await input.fill('/voice pause 2'); await input.press('Enter');
  await input.fill('/voice timeout 15'); await input.press('Enter');
  await input.fill('/voice send on'); await input.press('Enter');
  await expect(cmdNotice).toContainText('sends after 3 s');
  await input.fill(''); await dictate('wait three seconds');
  await expect(status).toContainText('Sending in 3 s');
  await page.clock.runFor(1500);
  expect((await sent()).at(-1)).not.toBe('wait three seconds');
  await page.clock.runFor(1700);
  await expect.poll(async () => (await sent()).at(-1)).toBe('wait three seconds');
  await input.fill('/voice send off'); await input.press('Enter');
  // In voice mode, turning read-back off silences playback, and a completed reply still re-arms the microphone;
  // the configured 15 s idle timeout then ends voice mode cleanly.
  await page.evaluate(() => document.querySelector('#account')?.remove());
  await input.fill('/voice on'); await input.press('Enter');
  await expect(page.locator('#voice-read-toggle')).toHaveText('Read-back: On');
  // Turning voice mode on relies on #dictation-status instead of a redundant command notice.
  await expect(cmdNotice).toHaveCount(0);
  await page.locator('#voice-read-toggle').click();
  await expect(page.locator('#voice-read-toggle')).toHaveText('Read-back: Off');
  // Speak one utterance so voice mode finishes recording and waits for the reply with read-back off.
  answers.push({status: 200, body: {text: 'quiet reply check'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(status).toContainText('Voice mode · read-back is off');
  const openedBeforeQuietReply = await page.evaluate(() => (window as any).opened);
  await page.evaluate(([running, done]) => { const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false); },
    [{...turn(6), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(6), state: 'completed', outcome: 'completed', chunks: ['Silent reply 6.']}]);
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(openedBeforeQuietReply + 1);
  await expect(status).toContainText('Listening');
  // Ambient STT hallucinations are dropped locally without touching the composer or sending anything.
  await input.fill('');
  answers.push({status: 200, body: {text: 'Thanks for watching.'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(input).toHaveValue('');
  await expect(status).toContainText('Listening');
  // A model NO_RESPONSE sentinel for background chatter renders a muted note, skips read-aloud, and keeps voice mode listening.
  await input.fill('/voice read on'); await input.press('Enter');
  await expect(page.locator('#voice-read-toggle')).toHaveText('Read-back: On');
  const spokenCountBeforeIgnore = await page.evaluate(() => (window as any).spoken.length);
  const openedBeforeIgnore = await page.evaluate(() => (window as any).opened);
  answers.push({status: 200, body: {text: 'background chatter nearby'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await page.evaluate(([running, done]) => { const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false); },
    [{...turn(16), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(16), state: 'completed', outcome: 'completed', chunks: ['NO_RESPONSE']}]);
  await expect(page.locator('.chat-ignored-chatter')).toHaveText('Ignored background speech.');
  await expect(page.locator('article.chat-turn')).not.toContainText('NO_RESPONSE');
  await expect(page.locator('.chat-listen')).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).spoken.length)).toBe(spokenCountBeforeIgnore);
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(openedBeforeIgnore + 1);
  await expect(status).toContainText('Listening');
  // Pausing on a draft clears the listening placeholder and shows "Listen now"; Listen now and /voice on resume listening,
  // and local voice commands ("Read-back off." / "Read-back on.") re-arm the microphone automatically.
  await input.fill('');
  answers.push({status: 200, body: {text: 'hold this draft'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(input).toHaveValue('hold this draft');
  await expect(input).toHaveAttribute('placeholder', 'Message your agent');
  const openedBeforeResume = await page.evaluate(() => (window as any).opened);
  await page.locator('#voice-listen-now').click();
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(openedBeforeResume + 1);
  await expect(status).toContainText('Listening');
  await expect(input).toHaveAttribute('placeholder', 'listening...');
  await input.fill('');
  answers.push({status: 200, body: {text: 'Read-back off.'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(page.locator('#voice-read-toggle')).toHaveText('Read-back: Off');
  await expect(status).toContainText('Listening');
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(openedBeforeResume + 2);
  answers.push({status: 200, body: {text: 'Read-back on.'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(page.locator('#voice-read-toggle')).toHaveText('Read-back: On');
  await expect(status).toContainText('Listening');
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(openedBeforeResume + 3);
  await input.fill('/voice status'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Idle timeout: 15 seconds');
  // Dictation status stays in-flow above the promptbar and never overlaps a command notice above it.
  const noticeBox = await cmdNotice.boundingBox();
  const statusBox = await status.boundingBox();
  expect(noticeBox).not.toBeNull();
  expect(statusBox).not.toBeNull();
  expect(statusBox!.y).toBeGreaterThanOrEqual(noticeBox!.y + noticeBox!.height - 1);
  await page.clock.runFor(15_500);
  await expect(status).toHaveText('Voice mode is off: no speech for 15 seconds.');
  await input.fill('/voice bogus'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Unknown /voice option');
  // Talk-back interruption (barge-in): /voice interrupt on|off, Account checkbox, grace window, confirmation and WAV capture.
  await page.evaluate(() => {
    const drawer = document.createElement('section'); drawer.id = 'account';
    const root = document.createElement('div'); drawer.append(root); document.body.prepend(drawer);
    (window as any).PlatformChatView.mountDictationSettings(root);
  });
  const interruptCheck = page.locator('#voice-interrupt');
  await expect(interruptCheck).not.toBeChecked();
  await interruptCheck.check();
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('dezk.read-aloud.member-1')!).interrupt)).toBe(true);
  await input.fill('/voice interrupt off'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Talk-back interruption is off');
  await expect(interruptCheck).not.toBeChecked();
  await input.fill('/voice interrupt on'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Talk-back interruption is on');
  await expect(interruptCheck).toBeChecked();
  await input.fill('/voice status'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Interrupt: on');
  await page.evaluate(() => {
    document.querySelector('#account')?.remove();
    const w = window as any;
    w.vadMessages = []; w.workletPort = null; w.vadWorker = null;
    // Extend fake AudioContext with audioWorklet and fake AudioWorkletNode + Worker for deterministic VAD frames.
    const BaseCtx = w.AudioContext;
    w.AudioContext = class extends BaseCtx {
      get audioWorklet() { return {addModule: async () => undefined}; }
      resume() { return Promise.resolve(); }
    };
    w.AudioWorkletNode = class {
      port: any = {
        onmessage: null as any,
        postMessage() {},
      };
      constructor() { w.workletPort = this.port; }
      disconnect() {}
    };
    w.Worker = class {
      onmessage: any = null; onerror: any = null;
      constructor() { w.vadWorker = this; }
      postMessage(msg: any) {
        w.vadMessages.push(msg.type);
        if (msg.type === 'init') queueMicrotask(() => this.onmessage?.({data: {type: 'ready', neural: true}}));
        else if (msg.type === 'capture-stop') {
          // Valid 44-byte RIFF/WAVE header + 16000 zero samples (1.0 s).
          const buf = new ArrayBuffer(44 + 32000);
          const v = new DataView(buf);
          [0x52, 0x49, 0x46, 0x46].forEach((b, i) => v.setUint8(i, b));
          v.setUint32(4, 36 + 32000, true);
          [0x57, 0x41, 0x56, 0x45, 0x66, 0x6d, 0x74, 0x20].forEach((b, i) => v.setUint8(8 + i, b));
          queueMicrotask(() => this.onmessage?.({data: {type: 'wav', buffer: buf, seconds: 1.0}}));
        }
      }
      terminate() { w.vadMessages.push('terminate'); }
    };
  });
  await input.fill('/voice read on'); await input.press('Enter');
  await input.fill('/voice on'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  // Finish an initial utterance so voice mode awaits the reply.
  answers.push({status: 200, body: {text: 'start reading'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  // Reply streams while the turn is still running; barge-in mutes read-aloud immediately but keeps
  // the running turn alive until the member either cancels explicitly ("stop") or adds a follow-up.
  await page.evaluate(running => {
    (window as any).composer.setAvailability({running: 'admitted'});
    (window as any).view.update('one', [running], false);
  }, {...turn(7), state: 'admitted', outcome: 'incomplete', chunks: ['Long reply to interrupt while the turn is still running. More words are still arriving']});
  await expect(status).toContainText('Reading · speak to interrupt');
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('reset'))).toBe(true);
  const cancelsBeforeBarge = await page.evaluate(() => (window as any).cancels);
  const stopsBeforeBarge = await page.evaluate(() => (window as any).stopCalls);
  // Speech during the 350 ms startup grace window does NOT interrupt or cancel the turn.
  await page.evaluate(() => {
    const worker = (window as any).vadWorker;
    for (let i = 0; i < 10; i++) worker.onmessage({data: {type: 'prob', p: 0.95, rms: 0.2, neural: true}});
  });
  expect(await page.evaluate(() => [(window as any).cancels, (window as any).stopCalls])).toEqual([cancelsBeforeBarge, stopsBeforeBarge]);
  await expect(status).toContainText('Reading · speak to interrupt');
  // After the grace window, 7 sustained speech frames confirm barge-in, mute read-aloud, keep the turn running and switch to Listening.
  await page.clock.runFor(400);
  await page.evaluate(() => {
    const worker = (window as any).vadWorker;
    for (let i = 0; i < 7; i++) worker.onmessage({data: {type: 'prob', p: 0.85, rms: 0.15, neural: true}});
  });
  expect(await page.evaluate(() => (window as any).cancels)).toBeGreaterThan(cancelsBeforeBarge);
  expect(await page.evaluate(() => (window as any).stopCalls)).toBe(stopsBeforeBarge);
  await expect(status).toContainText('Listening…');
  // A conversational backchannel ("uh-huh.") during barge-in is ignored: does not fill the composer or cancel the turn.
  await input.fill('');
  answers.push({status: 200, body: {text: 'uh-huh.'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('Working · speak to steer, or say "stop"');
  await expect(input).toHaveValue('');
  expect(await page.evaluate(() => (window as any).stopCalls)).toBe(stopsBeforeBarge);
  expect(posts.at(-1)?.type).toBe('audio/wav');
  expect(posts.at(-1)?.body).toEqual([0x52, 0x49, 0x46, 0x46]);
  // Speaking an explicit cancel command ("Stop.") while the turn is running cancels it locally without filling the composer.
  await page.clock.runFor(400);
  await page.evaluate(() => {
    const worker = (window as any).vadWorker;
    for (let i = 0; i < 7; i++) worker.onmessage({data: {type: 'prob', p: 0.85, rms: 0.15, neural: true}});
  });
  await expect(status).toContainText('Listening…');
  answers.push({status: 200, body: {text: 'Stop.'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('Stopped the running turn.');
  await expect(input).toHaveValue('');
  expect(await page.evaluate(() => (window as any).stopCalls)).toBe(stopsBeforeBarge + 1);
  // When the canceled turn finishes transitioning, it neither speaks nor spuriously re-arms the microphone.
  const openedAfterCancel = await page.evaluate(() => (window as any).opened);
  await page.evaluate(canceled => {
    (window as any).composer.setAvailability({running: null});
    (window as any).view.update('one', [canceled], false);
  }, {...turn(7), state: 'canceled', outcome: 'incomplete', chunks: ['Long reply to interrupt while the turn is still running.']});
  await page.clock.runFor(300);
  expect(await page.evaluate(() => (window as any).opened)).toBe(openedAfterCancel);
  await expect(mic).toHaveAttribute('aria-pressed', 'false');
  // Barge-in also works while a turn is running silently (before read-aloud starts): a real follow-up
  // fills the composer to queue cleanly without killing the in-flight turn.
  const stopsBeforeSilent = await page.evaluate(() => (window as any).stopCalls);
  await page.evaluate(running => {
    (window as any).vadMessages = [];
    (window as any).composer.setAvailability({running: 'admitted'});
    (window as any).view.update('one', [running], false);
  }, {...turn(11), state: 'admitted', outcome: 'incomplete', chunks: ['…']});
  await expect(status).toContainText('Working · speak to steer, or say "stop"');
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('reset'))).toBe(true);
  await page.evaluate(() => {
    const worker = (window as any).vadWorker;
    for (let i = 0; i < 7; i++) worker.onmessage({data: {type: 'prob', p: 0.85, rms: 0.15, neural: true}});
  });
  expect(await page.evaluate(() => (window as any).stopCalls)).toBe(stopsBeforeSilent);
  await expect(status).toContainText('Listening…');
  await input.fill('');
  answers.push({status: 200, body: {text: 'check staging instead'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('check staging instead');
  expect(await page.evaluate(() => (window as any).stopCalls)).toBe(stopsBeforeSilent);
  await input.fill('');
  await page.evaluate(() => {
    const worker = (window as any).vadWorker;
    for (let i = 0; i < 7; i++) worker.onmessage({data: {type: 'prob', p: 0.85, rms: 0.15, neural: true}});
  });
  await expect(status).toContainText('Listening…');
  answers.push({status: 200, body: {text: 'Never mind.'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('Stopped the running turn.');
  await expect(input).toHaveValue('');
  expect(await page.evaluate(() => (window as any).stopCalls)).toBe(stopsBeforeSilent + 1);
  await page.evaluate(done => {
    (window as any).composer.setAvailability({running: null});
    (window as any).view.update('one', [done], false);
  }, {...turn(11), state: 'canceled', outcome: 'incomplete', chunks: ['…']});
  // When a barge-in is followed by a steer (not a cancel or backchannel), the steered completion is spoken without
  // re-reading the pre-steer prefix, and completing playback re-arms voice mode.
  await input.fill('');
  await page.evaluate(() => {
    const w = window as any;
    w.utterances.splice(0);
    w.spokenStart = w.spoken.length;
    w.vadMessages = [];
  });
  const steerRun = {...turn(17), state: 'admitted', outcome: 'incomplete',
    chunks: ['Checking the logs now.'],
    actions: [{type: 'tool_call', call_id: 'c-steer', round: 1, name: 'logs', origin: 'host', text: ''}]};
  await page.evaluate(running => {
    (window as any).composer.setAvailability({running: 'admitted'});
    (window as any).view.update('one', [running], false);
  }, steerRun);
  await expect(status).toContainText('Reading · speak to interrupt');
  await expect.poll(() => page.evaluate(() => (window as any).spoken.slice((window as any).spokenStart))).toEqual(['Checking the logs now.']);
  await page.clock.runFor(400);
  await page.evaluate(() => {
    const worker = (window as any).vadWorker;
    for (let i = 0; i < 7; i++) worker.onmessage({data: {type: 'prob', p: 0.85, rms: 0.15, neural: true}});
  });
  await expect(status).toContainText('Listening…');
  answers.push({status: 200, body: {text: 'focus on production'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('Working · speak to steer, or say "stop"');
  await expect(input).toHaveValue('focus on production');
  expect(await page.evaluate(() => (window as any).stopCalls)).toBe(stopsBeforeSilent + 1);
  expect(await page.evaluate(() => (window as any).spoken.slice((window as any).spokenStart))).toEqual(['Checking the logs now.']);
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('reset'))).toBe(true);
  await page.evaluate(done => {
    (window as any).composer.setAvailability({running: null});
    (window as any).view.update('one', [done], false);
  }, {
    ...steerRun,
    state: 'completed',
    outcome: 'completed',
    steering: [{sequence: 0, text: 'focus on production'}],
    chunks: ['Checking the logs now.', '\n\nProduction is healthy.'],
    actions: [...steerRun.actions, {type: 'tool_result', call_id: 'c-steer', round: 1, name: 'logs', origin: 'host', text: 'ok'}],
  });
  await expect.poll(() => page.evaluate(() => (window as any).spoken.slice((window as any).spokenStart))).toEqual([
    'Checking the logs now.',
    'Production is healthy.',
  ]);
  await expect(status).toContainText('Reading · speak to interrupt');
  const openedBeforeSteerReply = await page.evaluate(() => (window as any).opened);
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(openedBeforeSteerReply + 1);
  await expect(status).toContainText('Listening');
  answers.push({status: 200, body: {text: 'next question'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(input).toHaveValue('focus on production next question');
  // Spoken local voice control commands: affirmative answers during read-aloud ("Yes.") and questions
  // still go to the agent, while "Turn off voice mode." turns off voice mode locally.
  await input.fill('');
  await page.evaluate(() => { (window as any).vadMessages = []; });
  await page.evaluate(([running, done]) => { const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false); },
    [{...turn(12), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(12), state: 'completed', outcome: 'completed', chunks: ['Should I deploy that now?']}]);
  await expect(status).toContainText('Reading · speak to interrupt');
  await page.clock.runFor(400);
  await page.evaluate(() => {
    const worker = (window as any).vadWorker;
    for (let i = 0; i < 7; i++) worker.onmessage({data: {type: 'prob', p: 0.85, rms: 0.15, neural: true}});
  });
  await expect(status).toContainText('Listening…');
  answers.push({status: 200, body: {text: 'Yes.'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('Yes.');
  await input.fill('');
  await page.evaluate(([running, done]) => { const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false); },
    [{...turn(14), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(14), state: 'completed', outcome: 'completed', chunks: ['Reply 14 for spoken command test.']}]);
  await expect(status).toContainText('Reading · speak to interrupt');
  await page.clock.runFor(400);
  await page.evaluate(() => {
    const worker = (window as any).vadWorker;
    for (let i = 0; i < 7; i++) worker.onmessage({data: {type: 'prob', p: 0.85, rms: 0.15, neural: true}});
  });
  await expect(status).toContainText('Listening…');
  answers.push({status: 200, body: {text: 'How do I turn off voice mode?'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('How do I turn off voice mode?');
  await expect(page.locator('#voice-mode-off')).toHaveCount(1);
  await input.fill('');
  await page.evaluate(([running, done]) => { const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false); },
    [{...turn(15), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(15), state: 'completed', outcome: 'completed', chunks: ['Reply 15 for explanation question test.']}]);
  await expect(status).toContainText('Reading · speak to interrupt');
  await page.clock.runFor(400);
  await page.evaluate(() => {
    const worker = (window as any).vadWorker;
    for (let i = 0; i < 7; i++) worker.onmessage({data: {type: 'prob', p: 0.85, rms: 0.15, neural: true}});
  });
  await expect(status).toContainText('Listening…');
  answers.push({status: 200, body: {text: 'Can you explain how to turn off voice mode?'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('Can you explain how to turn off voice mode?');
  await expect(page.locator('#voice-mode-off')).toHaveCount(1);
  await input.fill('');
  await page.evaluate(([running, done]) => { const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false); },
    [{...turn(13), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(13), state: 'completed', outcome: 'completed', chunks: ['Reply 13 to turn off voice mode by voice.']}]);
  await expect(status).toContainText('Reading · speak to interrupt');
  await page.clock.runFor(400);
  await page.evaluate(() => {
    const worker = (window as any).vadWorker;
    for (let i = 0; i < 7; i++) worker.onmessage({data: {type: 'prob', p: 0.85, rms: 0.15, neural: true}});
  });
  await expect(status).toContainText('Listening…');
  answers.push({status: 200, body: {text: 'Okay, I want you to stop the voice mode now.'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(page.locator('#voice-mode-off')).toHaveCount(0);
  await expect(input).toHaveValue('');
  await expect(status).toContainText('Voice mode is off.');
  await input.fill('/voice on'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  // Idle "Stop." and "Dezk, stop listening to me." leave voice mode locally without filling the composer.
  answers.push({status: 200, body: {text: 'Stop.'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(page.locator('#voice-mode-off')).toHaveCount(0);
  await expect(input).toHaveValue('');
  await expect(status).toHaveText('Voice mode is off. Type /voice to start it again.');
  await input.fill('/voice on'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  answers.push({status: 200, body: {text: 'Dezk, stop listening to me.'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(page.locator('#voice-mode-off')).toHaveCount(0);
  await expect(input).toHaveValue('');
  await expect(status).toHaveText('Voice mode is off. Type /voice to start it again.');
  // Saying "Stop." while read-aloud is speaking stops playback locally and keeps the composer empty.
  await input.fill('/voice on'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  answers.push({status: 200, body: {text: 'read something aloud'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(input).toHaveValue('read something aloud');
  await input.fill('');
  await page.evaluate(([running, done]) => { const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false); },
    [{...turn(18), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(18), state: 'completed', outcome: 'completed', chunks: ['Reply 18 to stop reading by voice.']}]);
  await expect(status).toContainText('Reading · speak to interrupt');
  await page.clock.runFor(400);
  await page.evaluate(() => {
    const worker = (window as any).vadWorker;
    for (let i = 0; i < 7; i++) worker.onmessage({data: {type: 'prob', p: 0.85, rms: 0.15, neural: true}});
  });
  await expect(status).toContainText('Listening…');
  const cancelsBeforeStopRead = await page.evaluate(() => (window as any).cancels);
  answers.push({status: 200, body: {text: 'Stop.'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('');
  await expect.poll(() => page.evaluate(() => (window as any).cancels)).toBeGreaterThan(cancelsBeforeStopRead);
  await expect(status).toContainText('Listening');
  await expect(page.locator('#voice-mode-off')).toHaveCount(1);
  // /voice on while already paused in voice mode also resumes listening immediately.
  answers.push({status: 200, body: {text: 'pause before voice on'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(input).toHaveValue('pause before voice on');
  await expect(input).toHaveAttribute('placeholder', 'Message your agent');
  const openedBeforeVoiceOn = await page.evaluate(() => (window as any).opened);
  await input.fill('/voice on'); await input.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(openedBeforeVoiceOn + 1);
  await expect(status).toContainText('Listening');
  // A suppressed non-canceled turn (muted by barge-in backchannel) still re-arms voice mode when the turn completes.
  await input.fill('');
  await page.evaluate(() => { (window as any).vadMessages = []; });
  const suppressedRun = {...turn(19), state: 'admitted', outcome: 'incomplete',
    chunks: ['Streaming part before backchannel barge-in.'],
    actions: [{type: 'tool_call', call_id: 'c-suppressed', round: 1, name: 'logs', origin: 'host', text: ''}]};
  await page.evaluate(running => {
    (window as any).composer.setAvailability({running: 'admitted'});
    (window as any).view.update('one', [running], false);
  }, suppressedRun);
  await expect(status).toContainText('Reading · speak to interrupt');
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('reset'))).toBe(true);
  await page.clock.runFor(400);
  await page.evaluate(() => {
    const worker = (window as any).vadWorker;
    for (let i = 0; i < 7; i++) worker.onmessage({data: {type: 'prob', p: 0.85, rms: 0.15, neural: true}});
  });
  await expect(status).toContainText('Listening…');
  answers.push({status: 200, body: {text: 'uh-huh.'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('Working · speak to steer, or say "stop"');
  const openedBeforeSuppressedDone = await page.evaluate(() => (window as any).opened);
  await page.evaluate(done => {
    (window as any).composer.setAvailability({running: null});
    (window as any).view.update('one', [done], false);
  }, {
    ...suppressedRun,
    state: 'completed',
    outcome: 'completed',
    chunks: ['Streaming part before backchannel barge-in. Finished silently.'],
    actions: [...suppressedRun.actions, {type: 'tool_result', call_id: 'c-suppressed', round: 1, name: 'logs', origin: 'host', text: 'ok'}],
  });
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(openedBeforeSuppressedDone + 1);
  await expect(status).toContainText('Listening');
  answers.push({status: 200, body: {text: 'continue testing'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  // Turning voice mode off mid-barge-in capture resets the recording state, drops the clip, and releases holdReading.
  const postsBeforeCancel = posts.length;
  await page.evaluate(([running, done]) => { const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false); },
    [{...turn(8), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(8), state: 'completed', outcome: 'completed', chunks: ['Reply 8 to cancel mid-capture.']}]);
  await expect(status).toContainText('Reading · speak to interrupt');
  await page.clock.runFor(400);
  await page.evaluate(() => {
    const worker = (window as any).vadWorker;
    for (let i = 0; i < 7; i++) worker.onmessage({data: {type: 'prob', p: 0.85, rms: 0.15, neural: true}});
  });
  await expect(status).toContainText('Listening…');
  // A reply arriving mid-barge-in capture is held while the user is speaking, then plays once capture ends.
  await page.evaluate(() => { (window as any).spoken = []; });
  await page.evaluate(([running, done]) => { const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false); },
    [{...turn(88), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(88), state: 'completed', outcome: 'completed', chunks: ['Queued during barge-in.']}]);
  expect(await page.evaluate(() => (window as any).spoken)).toEqual([]);
  await page.locator('#voice-mode-off').click();
  await expect(page.locator('#voice-mode-off')).toHaveCount(0);
  await expect(mic).toHaveAttribute('aria-pressed', 'false');
  expect(posts).toHaveLength(postsBeforeCancel);
  expect(await page.evaluate(() => (window as any).vadMessages.includes('terminate'))).toBe(true);
  await expect.poll(() => page.evaluate(() => (window as any).spoken.at(-1))).toBe('Queued during barge-in.');
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  // Read-aloud is no longer held after mid-capture cancel.
  await page.evaluate(() => { (window as any).spoken = []; });
  await page.evaluate(([running, done]) => { const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false); },
    [{...turn(9), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(9), state: 'completed', outcome: 'completed', chunks: ['After cancel reply 9.']}]);
  await expect.poll(() => page.evaluate(() => (window as any).spoken.at(-1))).toBe('After cancel reply 9.');
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  // A worker that hangs during init (>15 s without ready) is terminated and the microphone is released.
  await page.evaluate(() => {
    const w = window as any;
    w.vadMessages = []; w.hangWorkerInit = true;
    const PrevWorker = w.Worker;
    w.Worker = class extends PrevWorker {
      postMessage(msg: any) {
        if (msg.type === 'init' && w.hangWorkerInit) { w.vadMessages.push('init-hung'); return; }
        super.postMessage(msg);
      }
    };
  });
  await input.fill('/voice on'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  answers.push({status: 200, body: {text: 'test hung worker'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await page.evaluate(([running, done]) => { const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false); },
    [{...turn(10), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(10), state: 'completed', outcome: 'completed', chunks: ['Reply 10 hung worker.']}]);
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('init-hung'))).toBe(true);
  await page.clock.runFor(15_500);
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('terminate'))).toBe(true);
  expect(await page.evaluate(() => (window as any).opened - (window as any).tracksStopped)).toBe(0);
  await input.fill('/voice off'); await input.press('Enter');
  // ADR 0312: Always-on local wake-word standby ("Hey Dezk").
  await page.evaluate(() => {
    const w = window as any;
    w.hangWorkerInit = false; w.vadMessages = []; w.wakeInitCalls = []; w.initMeta = []; w.wakeInitMeta = [];
    w.wakeNextText = ''; w.previewNextText = ''; w.deferWorkerReady = true; w.wakeFailOnce = false; w.deferWakeInit = false;
    const PrevWorker = w.Worker;
    w.Worker = class extends PrevWorker {
      postMessage(msg: any) {
        if (msg.type === 'init') {
          w.vadMessages.push('init');
          w.initMeta.push({baseUrl: msg.baseUrl, fileHashes: msg.fileHashes, preload: msg.preload});
          w.emitWorkerProgress = (loaded: number, total: number) => {
            this.onmessage?.({data: {type: 'load-progress', loaded, total}});
          };
          if (w.deferWorkerReady) {
            queueMicrotask(() => this.onmessage?.({data: {type: 'alive'}}));
            w.flushWorkerReady = () => {
              w.deferWorkerReady = false;
              this.onmessage?.({data: {type: 'ready', neural: true}});
            };
            return;
          }
        }
        if (msg.type === 'wake-init') {
          w.vadMessages.push('wake-init');
          w.wakeInitCalls.push({needOww: msg.needOww, needHeyDezk: msg.needHeyDezk, needAsr: msg.needAsr});
          w.wakeInitMeta.push({baseUrl: msg.baseUrl, fileHashes: msg.fileHashes});
          if (w.wakeFailOnce) {
            w.wakeFailOnce = false;
            queueMicrotask(() => this.onmessage?.({data: {
              type: 'wake-ready', ok: false, owwReady: false, heyDezkReady: false, asrReady: false,
            }}));
            return;
          }
          const reply = {data: {
            type: 'wake-ready',
            ok: true,
            owwReady: !!w.fakeOwwReady,
            heyDezkReady: !!w.fakeOwwReady,
            asrReady: true,
          }};
          if (w.deferWakeInit) {
            w.flushWakeInit = () => { w.deferWakeInit = false; this.onmessage?.(reply); };
          } else {
            queueMicrotask(() => this.onmessage?.(reply));
          }
          return;
        }
        if (msg.type === 'wake-config') {
          w.vadMessages.push(`wake-config:${msg.mode}:${Array.isArray(msg.templates) ? msg.templates.length : 0}`);
          return;
        }
        if (msg.type === 'wake-enroll-extract') {
          w.vadMessages.push('wake-enroll-extract');
          const tmpl = new Array(12 * 96).fill(0);
          tmpl[0] = 1;
          queueMicrotask(() => this.onmessage?.({data: {
            type: 'wake-enroll-result',
            sessionId: msg.sessionId,
            requestId: msg.requestId,
            ok: true,
            template: tmpl,
          }}));
          return;
        }
        if (msg.type === 'wake-check') {
          w.vadMessages.push('wake-check');
          const reply = {data: {
            type: 'wake-result',
            sessionId: msg.sessionId,
            requestId: msg.requestId,
            text: w.wakeNextText,
            ...(typeof w.wakeNextStartSeq === 'number' ? {startSeq: w.wakeNextStartSeq} : {}),
            ...(typeof w.wakeNextEndSeq === 'number' ? {checkedEndSeq: w.wakeNextEndSeq} : {}),
          }};
          if (w.deferWake) {
            w.flushWake = () => { w.deferWake = false; this.onmessage?.(reply); };
          } else {
            queueMicrotask(() => this.onmessage?.(reply));
          }
          return;
        }
        if (msg.type === 'capture-preview') {
          w.vadMessages.push(msg.forPause ? 'capture-preview:pause' : 'capture-preview');
          const reply = {data: {type: 'capture-preview-result', sessionId: msg.sessionId, requestId: msg.requestId,
            text: w.previewNextText, ...(w.previewNextResumed ? {resumed: true} : {})}};
          if (w.deferPreview && msg.forPause) {
            w.flushPreview = () => { w.deferPreview = false; this.onmessage?.(reply); };
          } else {
            queueMicrotask(() => this.onmessage?.(reply));
          }
          return;
        }
        if (msg.type === 'wake-mode') w.vadMessages.push(`wake-mode:${msg.active}`);
        if (msg.type === 'wake-clear') w.vadMessages.push(typeof msg.upToSeq === 'number' ? `wake-clear:${msg.upToSeq}` : 'wake-clear');
        if (msg.type === 'capture-start') {
          w.vadMessages.push(`capture-start:${msg.useWakeFrames ? 'wake' : 'fresh'}${typeof msg.afterSeq === 'number' ? `:after${msg.afterSeq}` : ''}`);
        }
        super.postMessage(msg);
      }
    };
  });
  // 1) Enable wake-word standby: an 'alive' ack keeps WASM/Silero download from timing out at 15 s,
  //    then once ready it shows persistent status line and never sends ambient speech to /api/speech/transcribe.
  const postsBeforeWake = posts.length;
  await input.fill('/voice wake on'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Wake-word standby is on');
  await expect(cmdNotice).toContainText('Auto-send dictation was turned on.');
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('dezk.read-aloud.member-1')!).send)).toBe(true);
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('init'))).toBe(true);
  await page.clock.runFor(20_000);
  expect(await page.evaluate(() => (window as any).vadMessages.includes('terminate'))).toBe(false);
  await page.evaluate(() => (window as any).emitWorkerProgress(50, 100));
  await expect(status).toContainText('Loading wake word… 50%');
  await page.clock.runFor(20_000);
  await page.evaluate(() => (window as any).emitWorkerProgress(75, 100));
  await page.clock.runFor(25_000);
  expect(await page.evaluate(() => (window as any).vadMessages.includes('terminate'))).toBe(false);
  await page.evaluate(() => (window as any).flushWorkerReady());
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await expect(page.locator('#voice-wake-off')).toBeVisible();
  expect(await page.evaluate(() => (window as any).initMeta.at(-1)?.preload)).toEqual({
    needOww: true, needHeyDezk: true, needAsr: false,
  });
  expect(await page.evaluate(() => (window as any).wakeInitCalls.at(-1))).toEqual({
    needOww: true, needHeyDezk: true, needAsr: false,
  });
  // 1a) Falling back from OWW failure to Moonshine keeps progress reporting and extends the deadline past 125 s.
  await input.fill('/voice wake off'); await input.press('Enter');
  await page.evaluate(() => {
    const w = window as any;
    w.vadMessages = [];
    w.wakeFailOnce = true;
    w.deferWakeInit = true;
  });
  await input.fill('/voice wake on'); await input.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).wakeInitCalls.at(-1))).toEqual({
    needOww: false, needHeyDezk: false, needAsr: true,
  });
  await page.clock.runFor(95_000);
  await page.evaluate(() => (window as any).emitWorkerProgress(40, 100));
  await expect(status).toContainText('Loading wake word… 40%');
  await page.clock.runFor(40_000);
  expect(await page.evaluate(() => (window as any).vadMessages.includes('terminate'))).toBe(false);
  await page.evaluate(() => (window as any).flushWakeInit());
  await expect(status).toContainText('Listening for "Hey Dezk"');
  expect(await page.evaluate(() => {
    const w = window as any;
    const files = ['silero_vad_v5.onnx', 'ort-wasm-simd-threaded.wasm', 'ort-wasm-simd-threaded.mjs', 'moonshine-tiny-decoder-int8.onnx'];
    return [w.initMeta.at(-1), w.wakeInitMeta.at(-1)].every(m =>
      typeof m?.baseUrl === 'string' && new URL(m.baseUrl).pathname === '/static/tenancy/chat-assets/vad/'
      && files.every(name => /^[0-9a-f]{16}$/.test(m?.fileHashes?.[name] || '')));
  })).toBe(true);
  // Ambient speech that does not contain the wake phrase produces zero /api/speech/transcribe requests (even past idle timeout).
  await page.evaluate(() => {
    const w = window as any; w.wakeNextText = 'just talking about my desk later';
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await page.clock.runFor(35_000);
  expect(posts).toHaveLength(postsBeforeWake);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // 1b) Ordinary phrases like "Okay, does...", "Okay, test...", "A test...", "A dev...", "A disk...", "A desk lamp...", "Hi Dev...", "He put a desk...", "They desk..." and "Hey, does..." stay in standby without false-waking.
  for (const nonWake of ['Okay, does the meeting start at 3?', 'Okay, test the build', 'A test of the build', 'A dev build failed', 'A disk is full', 'A desk lamp fell over', 'Hi Dev, how are you?', 'He put a desk in the corner', 'They desk is messy', 'I said hey test', 'Hey, does it work?']) {
    await page.evaluate(text => {
      const w = window as any; w.wakeNextText = text;
      for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
    }, nonWake);
    await page.clock.runFor(600);
    await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
    await expect(status).toContainText('Listening for "Hey Dezk"');
  }
  const liveMeter = status.locator('.voice-live-meter');
  await expect(liveMeter).toBeVisible();
  await expect(liveMeter).toHaveAttribute('data-audio', 'quiet');
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.1, rms: 0.015, neural: true}}); });
  await expect(liveMeter).toHaveAttribute('data-audio', 'noise');
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.08, neural: true}}); });
  await expect(liveMeter).toHaveAttribute('data-audio', 'speech');
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(liveMeter).toHaveAttribute('data-audio', 'quiet');
  await input.fill('/voice status'); await input.press('Enter');
  await expect(cmdNotice).toContainText('VAD 0.90');
  await expect(cmdNotice).toContainText('last heard "Hey, does it work?"');
  await expect(cmdNotice).toContainText('Noise:');
  expect(posts).toHaveLength(postsBeforeWake);
  // 2) Speaking only "Hey Dezk" with read-back on prompts "How can I help you today?" and opens voice-mode listening;
  //    with read-back off, wake-only variants return to standby cleanly without calling /api/speech/transcribe.
  await page.evaluate(() => {
    const w = window as any; w.wakeNextText = 'Hey desk.'; w.cueTones = [];
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('Listening…');
  expect(await page.evaluate(() => (window as any).cueTones)).toEqual([587.33, 880]);
  await page.clock.runFor(1600);
  await expect.poll(() => page.evaluate(() => (window as any).spoken.at(-1))).toBe('How can I help you today?');
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await expect(status).toContainText('Listening…');
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(31_000);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await input.fill('/voice read off'); await input.press('Enter');
  for (const wakeOnly of ['Hey. Desk.', 'A desk.', 'Um, hey desk.', 'So, hey desk.', 'Wait, hey desk.']) {
    await page.evaluate(text => {
      const w = window as any; w.wakeNextText = text; w.cueTones = [];
      for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
    }, wakeOnly);
    await page.clock.runFor(600);
    await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
    await expect(status).toContainText('Listening…');
    expect(await page.evaluate(() => (window as any).cueTones)).toEqual([587.33, 880]);
    await page.clock.runFor(5200);
    await expect(status).toContainText('Listening for "Hey Dezk"');
  }
  await input.fill('/voice read on'); await input.press('Enter');
  expect(posts).toHaveLength(postsBeforeWake);
  // 3) Wake phrase + command with auto-send on enters active follow-up voice mode after the reply, then returns to standby on idle.
  await input.fill('/voice send on'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Auto-send is on');
  await input.fill('');
  answers.push({status: 200, body: {text: 'Hey, Dezk, check my calendar'}});
  await page.evaluate(() => {
    const w = window as any; w.vadMessages = []; w.wakeNextText = 'Hey, desk, check my calendar';
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('check my calendar');
  await page.clock.runFor(3500);
  // Single-breath wake capture copies wakeFrames before disabling standby (wake-mode:false clears wakeFrames).
  expect(await page.evaluate(() => {
    const msgs: string[] = (window as any).vadMessages;
    return msgs.indexOf('capture-start:wake') >= 0 && msgs.indexOf('capture-start:wake') < msgs.indexOf('wake-mode:false');
  })).toBe(true);
  expect(posts).toHaveLength(postsBeforeWake + 1);
  // Reply completes and finishes reading; stays in active voice listening mode for follow-ups without needing "Hey Dezk",
  // then returns automatically to wake-word standby after the idle timeout with no speech.
  await page.evaluate(([running, done]) => { const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false); },
    [{...turn(12), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(12), state: 'completed', outcome: 'completed', chunks: ['You are free at noon.']}]);
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await expect(status).toContainText('Listening…');
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(31_000);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // Closing phrases return follow-up voice mode straight to wake-word standby without waiting out the idle timeout,
  // while negative answers like "No thanks" stay normal replies to the agent.
  const sentBeforeClosing = await page.evaluate(() => (window as any).sent.length);
  await input.fill('/voice send off'); await input.press('Enter');
  await input.fill('/voice on'); await input.press('Enter');
  await expect(status).toContainText('Listening…');
  answers.push({status: 200, body: {text: 'No thanks'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(input).toHaveValue('No thanks');
  await input.fill('');
  await input.fill('/voice off'); await input.press('Enter');
  await input.fill('/voice on'); await input.press('Enter');
  await expect(status).toContainText('Listening…');
  answers.push({status: 200, body: {text: 'Okay, thanks.'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await expect(input).toHaveValue('');
  expect(await page.evaluate(() => (window as any).sent.length)).toBe(sentBeforeClosing);
  // 3b) Custom Unicode + hyphenated wake phrase with manual send: matches "Hey café-1", strips prefix, and stays in standby when auto-send is off.
  await input.fill('/voice send off'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Auto-send is off');
  await input.fill('/voice wake phrase Hey café-1'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Wake phrase set to "Hey café-1"');
  await expect(status).toContainText('Listening for "Hey café-1"');
  // An ordinary sentence starting "A café-1 ..." without punctuation stays in standby, while both canonical "Hey, café-1, ..." and punctuated "A café-1, ..." wake.
  await page.evaluate(() => {
    const w = window as any; w.wakeNextText = 'A café-1 crashed today';
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('Listening for "Hey café-1"');
  for (const customWake of ['Hey, café-1, open my notes', 'A café-1, open my notes', 'Sorry, hey café-1, open my notes']) {
    await input.fill('');
    answers.push({status: 200, body: {text: customWake}});
    await page.evaluate(text => {
      const w = window as any; w.vadMessages = []; w.wakeNextText = text;
      for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
    }, customWake);
    await page.clock.runFor(600);
    await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
    await expect(input).toHaveValue('open my notes');
    await expect(status).toContainText('Listening for "Hey café-1"');
  }
  // Custom "Yo <word>" phrase: guarded near-homophones "Your <word>" / "You're <word>" wake on end-of-utterance/punctuation,
  // while an ordinary sentence "Your baby is sleeping" / "You're baby is sleeping" stays in standby.
  await input.fill('/voice wake phrase Yo Baby'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Wake phrase set to "Yo Baby"');
  for (const nonYo of ['Your baby is sleeping', "You're baby is sleeping"]) {
    await page.evaluate(text => {
      const w = window as any; w.wakeNextText = text;
      for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
    }, nonYo);
    await page.clock.runFor(600);
    await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
    await expect(status).toContainText('Listening for "Yo Baby"');
  }
  await input.fill('');
  answers.push({status: 200, body: {text: "You're baby, open my notes"}});
  await page.evaluate(() => {
    const w = window as any; w.wakeNextText = "You're baby, open my notes";
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('open my notes');
  await input.fill('');
  answers.push({status: 200, body: {text: 'Your baby, open my notes'}});
  await page.evaluate(() => {
    const w = window as any; w.wakeNextText = 'Your baby, open my notes';
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('open my notes');
  await expect(status).toContainText('Listening for "Yo Baby"');
  // Custom "OK Computer" matches start-anchored "Okay, computer" but does not false-wake on mid-sentence "okay, computer".
  await input.fill('/voice wake phrase OK Computer'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Wake phrase set to "OK Computer"');
  await page.evaluate(() => {
    const w = window as any; w.wakeNextText = "That's okay, computer crashed again";
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('Listening for "OK Computer"');
  await input.fill('/voice wake phrase reset'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Wake phrase reset to "Hey Dezk"');
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // 3c) Speech-onset VM warm-up + local live preview + semantic endpointing:
  // waking triggers warmup immediately, an incomplete trailing clause ("... and") keeps listening past 550 ms,
  // and a complete utterance finishes early without waiting the full 2 s pauseSeconds().
  await input.fill('');
  const warmupsBefore = await page.evaluate(() => (window as any).warmups);
  const postsBeforePreview = posts.length;
  await page.evaluate(() => {
    const w = window as any; w.wakeNextText = 'Hey desk.'; w.previewNextText = 'Can you check my calendar and';
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('Listening…');
  expect(await page.evaluate(() => (window as any).warmups)).toBeGreaterThan(warmupsBefore);
  // Speak incomplete clause, then pause 650 ms (> EARLY_PAUSE_MS 550 ms, < pauseSeconds 2000 ms): shows preview, stays open.
  await page.evaluate(() => {
    const w = window as any;
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(650);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('Listening · “Can you check my calendar and”');
  expect(posts).toHaveLength(postsBeforePreview);
  // An unpunctuated multi-word fragment without terminal punctuation also stays open past 550 ms.
  await page.evaluate(() => {
    const w = window as any; w.previewNextText = 'Set a timer for five';
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(650);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('Listening · “Set a timer for five”');
  expect(posts).toHaveLength(postsBeforePreview);
  // If the speaker resumes while a pause preview is in flight, even a punctuated stale preview result arriving
  // after a subsequent >=650 ms pause must NOT cut off capture (guarded by captureLastSpeechAt === speechAtRequest).
  await page.evaluate(() => {
    const w = window as any; w.vadMessages = []; w.deferPreview = true; w.previewNextText = 'Check my calendar today.';
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(650);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('capture-preview:pause');
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}}); });
  await page.clock.runFor(650);
  await page.evaluate(() => { (window as any).flushPreview?.(); });
  await expect(status).toContainText('Listening · “Check my calendar today.”');
  expect(posts).toHaveLength(postsBeforePreview);
  // A worker-flagged resumed pause preview (msg.resumed === true, with no main-thread speech prob) also stays open.
  await page.evaluate(() => {
    const w = window as any; w.vadMessages = []; w.previewNextResumed = true; w.previewNextText = 'Check my calendar now.';
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(650);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('capture-preview:pause');
  await expect(status).toContainText('Listening · “Check my calendar now.”');
  expect(posts).toHaveLength(postsBeforePreview);
  await page.evaluate(() => { (window as any).previewNextResumed = false; });
  // Complete the sentence, then pause 650 ms: semantic endpointing finishes early without waiting 2000 ms.
  answers.push({status: 200, body: {text: 'Can you check my calendar and email today?'}});
  await page.evaluate(() => {
    const w = window as any; w.previewNextText = 'Can you check my calendar and email today?';
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(650);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('Can you check my calendar and email today?');
  expect(posts).toHaveLength(postsBeforePreview + 1);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // A speech service error in wake standby drops listening state, hides the live dot, and offers Try again.
  await input.fill('');
  await expect(input).toHaveAttribute('placeholder', 'listening...');
  answers.push({status: 503, body: {error: 'The speech service had a problem. Try again, or type your message.'}});
  await page.evaluate(() => {
    const w = window as any; w.wakeNextText = 'Hey, desk, check my inbox'; w.previewNextText = '';
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('The speech service had a problem. Try again, or type your message.');
  await expect(status).toHaveClass(/refused/);
  await expect(status).not.toHaveClass(/is-live/);
  await expect(status.locator('.composer-dictation-dot')).toHaveCount(0);
  await expect(input).toHaveAttribute('placeholder', 'Message your agent');
  await page.locator('#voice-wake-retry').click();
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await expect(input).toHaveAttribute('placeholder', 'listening...');
  // 3d) Plain /voice mode lazy-loads Moonshine even when wake standby is turned off, shows live preview WHILE
  // still speaking (before any pause), holds on an unpunctuated mid-thought pause, and finishes early once punctuated.
  await input.fill('/voice wake off'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Wake-word standby is off');
  await input.fill('');
  const warmupsBeforeVoice = await page.evaluate(() => (window as any).warmups);
  const postsBeforeVoicePreview = posts.length;
  await input.fill('/voice on'); await input.press('Enter');
  await expect(status).toContainText('Listening…');
  await page.evaluate(() => { (window as any).previewNextText = 'set a timer for five'; (window as any).level = 0.2; });
  await page.clock.runFor(600);
  expect(await page.evaluate(() => (window as any).warmups)).toBeGreaterThan(warmupsBeforeVoice);
  // Live preview appears while the member is STILL talking (level === 0.2, zero pause yet).
  await expect(status).toContainText('Listening · “set a timer for five”');
  expect(posts).toHaveLength(postsBeforeVoicePreview);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(700);
  await expect(status).toContainText('Listening · “set a timer for five”');
  expect(posts).toHaveLength(postsBeforeVoicePreview);
  answers.push({status: 200, body: {text: 'Set a timer for five minutes.'}});
  await page.evaluate(() => { (window as any).previewNextText = 'Set a timer for five minutes.'; (window as any).level = 0.2; });
  await page.clock.runFor(250);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(700);
  await expect(input).toHaveValue('Set a timer for five minutes.');
  expect(posts).toHaveLength(postsBeforeVoicePreview + 1);
  await page.locator('#voice-mode-off').click();
  // 3e) Streaming STT over same-origin /chat/speech/stream streams binary PCM16 frames, shows live server deltas
  // while still talking, waits for every committed segment (even when an earlier completed arrives after commit),
  // completes with ZERO /api/speech/transcribe uploads, and falls back to HTTP upload if pre-handshake buffer overflows.
  await page.evaluate(() => {
    const w = window as any;
    w.streamSockets = []; w.streamSentBinary = 0; w.streamSentText = []; w.streamHoldReady = false;
    w.WebSocket = class {
      static OPEN = 1;
      readyState = 1; binaryType = 'arraybuffer';
      url: string; onmessage: any = null; onerror: any = null; onclose: any = null;
      constructor(url: string) {
        this.url = url;
        w.streamSockets.push(this);
        if (!w.streamHoldReady) {
          queueMicrotask(() => this.onmessage?.({data: JSON.stringify({type: 'ready'})}));
        }
      }
      send(data: any) {
        if (data instanceof ArrayBuffer) { w.streamSentBinary += data.byteLength; return; }
        w.streamSentText.push(String(data));
        const parsed = JSON.parse(String(data));
        if (parsed.type === 'commit' && w.streamCommitSegments) {
          const segments = w.streamCommitSegments.slice();
          queueMicrotask(() => {
            // Simulate earlier segment completing BEFORE final segment is committed and completed.
            this.onmessage?.({data: JSON.stringify({type: 'completed', item_id: 's1', text: segments[0]})});
            this.onmessage?.({data: JSON.stringify({type: 'committed', item_id: 's2'})});
            this.onmessage?.({data: JSON.stringify({type: 'commit_synced'})});
            this.onmessage?.({data: JSON.stringify({type: 'completed', item_id: 's2', text: segments[1]})});
          });
        }
      }
      close() { this.readyState = 3; this.onclose?.(); }
    };
    w.PlatformChatView.setStreamingDictation(true);
  });
  await input.fill('');
  const postsBeforeStream = posts.length;
  await input.fill('/voice on'); await input.press('Enter');
  await expect(status).toContainText('Listening…');
  await page.evaluate(() => {
    const w = window as any;
    w.streamCommitSegments = ['Check my inbox', 'today.'];
    w.level = 0.2;
  });
  await page.clock.runFor(250);
  await expect.poll(() => page.evaluate(() => (window as any).streamSockets.length)).toBe(1);
  expect(await page.evaluate(() => (window as any).streamSockets[0].url)).toBe('wss://chat.test/chat/speech/stream');
  // Feed one 16 kHz audio frame and emit an earlier server-VAD commit + delta while still talking (zero pause).
  await page.evaluate(() => {
    const w = window as any;
    w.workletPort?.onmessage?.({data: new Float32Array(512).fill(0.1)});
    w.streamSockets[0].onmessage({data: JSON.stringify({type: 'committed', item_id: 's1'})});
    w.streamSockets[0].onmessage({data: JSON.stringify({type: 'delta', item_id: 's1', text: 'Check my', replace: true})});
    w.streamSockets[0].onmessage({data: JSON.stringify({type: 'delta', item_id: 's1', text: 'Check my inbox', replace: true})});
  });
  expect(await page.evaluate(() => (window as any).streamSentBinary)).toBe(768 * 2); // 512 @ 16 kHz -> 768 @ 24 kHz PCM16
  await expect(status).toContainText('Listening (live) · “Check my inbox”');
  // Send a second audio frame, then pause 700 ms: commit must wait for s2 after s1 completes, with ZERO HTTP uploads.
  await page.evaluate(() => {
    const w = window as any;
    w.workletPort?.onmessage?.({data: new Float32Array(512).fill(0.1)});
    w.level = 0;
  });
  await page.clock.runFor(700);
  await expect(input).toHaveValue('Check my inbox today.');
  expect(posts).toHaveLength(postsBeforeStream);
  expect(await page.evaluate(() => (window as any).streamSentText.some((m: string) => m.includes('"commit"')))).toBe(true);
  await page.locator('#voice-mode-off').click();
  // Pre-handshake buffer overflow (>160 frames before ready) must fail the stream and fall back to /api/speech/transcribe.
  await input.fill('');
  answers.push({status: 200, body: {text: 'Fallback full clip.'}});
  await page.evaluate(() => { (window as any).streamHoldReady = true; });
  await input.fill('/voice on'); await input.press('Enter');
  await expect(status).toContainText('Listening…');
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(250);
  await expect.poll(() => page.evaluate(() => (window as any).streamSockets.length)).toBe(2);
  await page.evaluate(() => {
    const w = window as any;
    const frame = new Float32Array(512).fill(0.1);
    for (let i = 0; i < 165; i++) w.workletPort?.onmessage?.({data: frame});
    w.level = 0;
  });
  await page.clock.runFor(1600);
  await expect(input).toHaveValue('Fallback full clip.');
  expect(posts).toHaveLength(postsBeforeStream + 1);
  await page.locator('#voice-mode-off').click();
  // 3f) Tier-1 wake resilience: quick retry during a non-wake decode preserves post-check frames (`wake-clear:<seq>`),
  // post-wake speech spoken during decode is kept (`capture-start:fresh:after<seq>`) and replayed to streaming STT,
  // and single-breath mid-utterance wake streams over /chat/speech/stream without HTTP upload.
  await page.evaluate(() => { (window as any).streamHoldReady = false; (window as any).previewNextText = ''; });
  await input.fill('');
  await input.fill('/voice wake on'); await input.press('Enter');
  await input.fill('/voice send off'); await input.press('Enter');
  await expect(status).toContainText('Listening for "Hey Dezk"');
  const postsBeforeTier1 = posts.length;
  // Retry during non-wake decode: deferred non-wake check returns while user already spoke "Hey desk.".
  await page.evaluate(() => {
    const w = window as any;
    w.vadMessages = []; w.deferWake = true; w.wakeNextText = 'random background noise'; w.wakeNextEndSeq = 10;
    for (let i = 0; i < 4; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(300);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('wake-check');
  await page.evaluate(() => {
    const w = window as any;
    w.wakeNextText = 'Hey desk.'; w.wakeNextEndSeq = 20;
    for (let i = 0; i < 4; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
    w.flushWake?.();
  });
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('wake-clear:10');
  // Now pause on the retry AND start speaking the command while the wake decode is in flight.
  await page.evaluate(() => { (window as any).deferWake = true; });
  await page.clock.runFor(300);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await page.evaluate(() => {
    const w = window as any;
    w.streamSentBinary = 0; w.streamCommitSegments = ['Summarize my inbox', 'now.'];
    // Send 25 standby frames (seqs 1..25) so seqs 21..25 are strictly after checkedEndSeq=20.
    for (let i = 0; i < 25; i++) w.workletPort?.onmessage?.({data: new Float32Array(512).fill(0.1)});
    for (let i = 0; i < 3; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
    w.flushWake?.();
  });
  await expect(status).toContainText('Listening…');
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('capture-start:fresh:after20');
  await expect.poll(() => page.evaluate(() => (window as any).streamSentBinary)).toBe(5 * 768 * 2);
  // Pause past pauseSeconds() (2 s): completes via streaming STT with ZERO HTTP uploads.
  await page.clock.runFor(2100);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('Summarize my inbox now.');
  expect(posts).toHaveLength(postsBeforeTier1);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // Post-pause ASR follow-up must not strip a mid-sentence wake phrase ("write hey desk on the sign").
  await input.fill('');
  await page.evaluate(() => {
    const w = window as any;
    w.deferWake = false; w.wakeNextText = 'Hey desk.'; w.wakeNextStartSeq = 1; w.wakeNextEndSeq = 10;
    w.streamCommitSegments = ['write hey desk', 'on the sign'];
    for (let i = 0; i < 4; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true, seq: i + 1}});
  });
  await page.clock.runFor(300);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true, seq: 10}}); });
  await expect(status).toContainText('Listening…');
  await page.evaluate(() => {
    const w = window as any;
    for (let i = 0; i < 4; i++) w.workletPort?.onmessage?.({data: new Float32Array(512).fill(0.1)});
    for (let i = 0; i < 3; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(2100);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('write hey desk on the sign');
  expect(posts).toHaveLength(postsBeforeTier1);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // Single-breath continuous wake (650 ms mid-utterance check) streams over /chat/speech/stream and strips wake prefix.
  await input.fill('');
  await page.evaluate(() => {
    const w = window as any;
    w.vadMessages = []; w.streamSentBinary = 0;
    w.wakeNextText = 'Hey desk, check'; w.wakeNextStartSeq = 1; w.wakeNextEndSeq = 3;
    w.streamCommitSegments = ['Hey desk, check my', 'calendar today.'];
    for (let i = 0; i < 4; i++) w.workletPort?.onmessage?.({data: new Float32Array(512).fill(0.1)});
    for (let i = 0; i < 3; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(700);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}}); });
  await expect(status).toContainText('Listening · “check”');
  await expect.poll(() => page.evaluate(() => (window as any).streamSentBinary)).toBe(4 * 768 * 2);
  await page.evaluate(() => {
    const w = window as any;
    w.streamSockets.at(-1).onmessage({data: JSON.stringify({type: 'delta', item_id: 's1', text: 'Hey desk, check my'})});
  });
  await expect(status).toContainText('Listening (live) · “check my”');
  await page.clock.runFor(2100);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('check my calendar today.');
  expect(posts).toHaveLength(postsBeforeTier1);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // Speech prob frames with seq <= checkedEndSeq drained during checking must NOT count as post-wake command speech.
  await page.evaluate(() => {
    const w = window as any;
    w.deferWake = true; w.wakeNextText = 'Hey desk.'; w.wakeNextStartSeq = 1; w.wakeNextEndSeq = 15;
    for (let i = 0; i < 4; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true, seq: i + 1}});
  });
  await page.clock.runFor(300);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true, seq: 10}}); });
  await page.evaluate(() => {
    const w = window as any;
    // Delayed pre-snapshot frames (seq 12..14 <= checkedEndSeq 15) arrive while checking is true.
    for (let seq = 12; seq <= 14; seq++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true, seq}});
    w.flushWake?.();
  });
  await expect(status).toContainText('Listening…');
  await page.clock.runFor(1600);
  await expect.poll(() => page.evaluate(() => (window as any).spoken.at(-1))).toBe('How can I help you today?');
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await expect(status).toContainText('Listening…');
  await input.fill('/voice off'); await input.press('Enter');
  expect(posts).toHaveLength(postsBeforeTier1);
  await page.evaluate(() => {
    const w = window as any;
    w.wakeNextStartSeq = undefined; w.wakeNextEndSeq = undefined; w.deferWake = false;
  });
  await input.fill('/voice wake off'); await input.press('Enter');
  // 3g) Tier-2 openWakeWord neural spotting ("Hey Dezk") + 3-sample local custom phrase enrollment ("Yo Baby").
  await page.evaluate(() => {
    const w = window as any;
    w.fakeOwwReady = true; w.vadMessages = []; w.streamHoldReady = false;
  });
  await input.fill('/voice wake on'); await input.press('Enter');
  await input.fill('/voice send off'); await input.press('Enter');
  await expect(status).toContainText('Listening for "Hey Dezk"');
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('wake-config:hey_dezk:0');
  await input.fill('/voice status'); await input.press('Enter');
  await expect(cmdNotice).toContainText('neural');
  // When neural openWakeWord is active, speech bursts do NOT run Moonshine wake-check, and wake-spot triggers immediately.
  await page.evaluate(() => {
    const w = window as any;
    w.vadMessages = []; w.streamSentBinary = 0; w.streamCommitSegments = ['Open my', 'tasks.'];
    for (let i = 0; i < 25; i++) w.workletPort?.onmessage?.({data: new Float32Array(512).fill(0.1)});
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true, seq: i + 1}});
  });
  await page.clock.runFor(700);
  expect(await page.evaluate(() => (window as any).vadMessages.includes('wake-check'))).toBe(false);
  await page.evaluate(() => {
    const w = window as any;
    w.vadWorker.onmessage({data: {type: 'wake-spot', seq: 25, score: 0.99, source: 'hey_dezk'}});
  });
  await expect(status).toContainText('Listening…');
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('capture-start:fresh:after20');
  await page.evaluate(() => {
    const w = window as any;
    for (let i = 0; i < 3; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(2100);
  await page.evaluate(() => {
    (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}});
  });
  await expect(input).toHaveValue('Open my tasks.');
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // Neural wake-spot uses leading-only stripping: a mid-sentence wake phrase stays intact,
  // while a bare leading wake phrase still strips to empty and enters Voice mode.
  await input.fill('');
  await page.evaluate(() => {
    const w = window as any;
    w.streamCommitSegments = ['write hey desk', 'on the sign'];
    w.vadWorker.onmessage({data: {type: 'wake-spot', seq: 30, score: 0.99, source: 'hey_dezk'}});
  });
  await page.clock.runFor(300);
  await page.evaluate(() => {
    const w = window as any;
    for (let i = 0; i < 4; i++) w.workletPort?.onmessage?.({data: new Float32Array(512).fill(0.1)});
    for (let i = 0; i < 3; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(2100);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('write hey desk on the sign');
  await input.fill('');
  const spokenBeforeNeuralBareText = await page.evaluate(() => (window as any).spoken.length);
  answers.push({status: 200, body: {text: 'Hey Dezk.'}});
  await page.evaluate(() => {
    const w = window as any;
    w.streamCommitSegments = ['Hey Dezk.', ''];
    w.vadWorker.onmessage({data: {type: 'wake-spot', seq: 35, score: 0.99, source: 'hey_dezk'}});
  });
  await page.clock.runFor(300);
  await page.evaluate(() => {
    const w = window as any;
    for (let i = 0; i < 3; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(2100);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect.poll(() => page.evaluate(before => {
    const w = window as any;
    return w.spoken.length > before ? w.spoken.at(-1) : null;
  }, spokenBeforeNeuralBareText)).toBe('How can I help you today?');
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await expect(status).toContainText('Listening…');
  await input.fill('/voice off'); await input.press('Enter');
  await input.fill('/voice wake on'); await input.press('Enter');
  await input.fill('/voice send off'); await input.press('Enter');
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // Bare "Hey Dezk" followed by trailing frames below MIN_COMMAND_SPEECH_FRAMES enters Voice mode
  // with "How can I help you today?" and zero /api/speech/transcribe uploads.
  const postsBeforeBareNeural = posts.length;
  const spokenBeforeBareNeural = await page.evaluate(() => (window as any).spoken.length);
  await page.evaluate(() => {
    const w = window as any;
    w.vadWorker.onmessage({data: {type: 'wake-spot', seq: 40, score: 0.99, source: 'hey_dezk'}});
    w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
    w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(1600);
  await expect.poll(() => page.evaluate(before => {
    const w = window as any;
    return w.spoken.length > before ? w.spoken.at(-1) : null;
  }, spokenBeforeBareNeural)).toBe('How can I help you today?');
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await expect(status).toContainText('Listening…');
  expect(posts).toHaveLength(postsBeforeBareNeural);
  await input.fill('/voice off'); await input.press('Enter');
  await input.fill('/voice wake on'); await input.press('Enter');
  await input.fill('/voice send off'); await input.press('Enter');
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // Empty post-wake STT fallback enters Voice mode instead of showing "No speech was heard" and stalling standby.
  const spokenBeforeEmptyWakeStt = await page.evaluate(() => (window as any).spoken.length);
  answers.push({status: 200, body: {text: ''}});
  await page.evaluate(() => {
    const w = window as any;
    w.streamCommitSegments = ['', ''];
    w.vadWorker.onmessage({data: {type: 'wake-spot', seq: 50, score: 0.99, source: 'hey_dezk'}});
  });
  await page.clock.runFor(300);
  await page.evaluate(() => {
    const w = window as any;
    for (let i = 0; i < 3; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(2100);
  await page.evaluate(() => {
    (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}});
  });
  await expect.poll(() => page.evaluate(before => {
    const w = window as any;
    return w.spoken.length > before ? w.spoken.at(-1) : null;
  }, spokenBeforeEmptyWakeStt)).toBe('How can I help you today?');
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await expect(status).toContainText('Listening…');
  await input.fill('/voice off'); await input.press('Enter');
  await input.fill('/voice wake on'); await input.press('Enter');
  await input.fill('/voice send off'); await input.press('Enter');
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // Training is refused for the default "Hey Dezk" phrase since it already uses the built-in neural model.
  await input.fill('/voice wake train'); await input.press('Enter');
  await expect(cmdNotice).toContainText('built-in neural wake model');
  // Custom phrase switches to local ASR until trained with 3 local samples via /voice wake train, then activates custom neural spotting.
  await input.fill('/voice wake phrase Yo Baby'); await input.press('Enter');
  await expect(status).toContainText('Listening for "Yo Baby"');
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('wake-config:asr:0');
  await input.fill('/voice wake train'); await input.press('Enter');
  await expect(status).toContainText('Say "Yo Baby" (1 of 3)');
  expect(await page.evaluate(() => (window as any).wakeInitCalls.at(-1))).toEqual({
    needOww: true, needHeyDezk: false, needAsr: false,
  });
  for (let sample = 1; sample <= 3; sample++) {
    await page.evaluate(() => {
      const w = window as any;
      for (let i = 0; i < 8; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
    });
    await page.clock.runFor(500);
    await page.evaluate(() => {
      (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}});
    });
    if (sample < 3) await expect(status).toContainText(`Got ${sample} of 3`);
  }
  // Automatically resumes wake standby using the 3 locally saved templates.
  await expect(status).toContainText('Listening for "Yo Baby"');
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('wake-config:custom:3');
  await input.fill('/voice status'); await input.press('Enter');
  await expect(cmdNotice).toContainText('trained (3 samples)');
  await input.fill('/voice wake train clear'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Cleared local wake-phrase training for "Yo Baby"');
  // Storage write failure during enrollment surfaces the failure message instead of reporting saved templates.
  await page.evaluate(() => {
    const proto = Object.getPrototypeOf(localStorage);
    (window as any).__origSetItem = proto.setItem;
    proto.setItem = function(key: string, value: string) {
      if (String(key).includes('wake-templates')) throw new DOMException('Quota exceeded', 'QuotaExceededError');
      return (window as any).__origSetItem.call(this, key, value);
    };
  });
  await input.fill('/voice wake train'); await input.press('Enter');
  await expect(status).toContainText('Say "Yo Baby" (1 of 3)');
  expect(await page.evaluate(() => (window as any).wakeInitCalls.at(-1))).toEqual({
    needOww: true, needHeyDezk: false, needAsr: false,
  });
  for (let sample = 1; sample <= 3; sample++) {
    await page.evaluate(() => {
      for (let i = 0; i < 8; i++) (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
    });
    await page.clock.runFor(500);
    await page.evaluate(() => {
      (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}});
    });
  }
  await expect(status).toContainText('Could not save wake-phrase samples in this browser.');
  await page.evaluate(() => {
    const proto = Object.getPrototypeOf(localStorage);
    if ((window as any).__origSetItem) proto.setItem = (window as any).__origSetItem;
  });
  await input.fill('/voice wake phrase reset'); await input.press('Enter');
  await input.fill('/voice wake off'); await input.press('Enter');
  await page.evaluate(() => {
    const w = window as any;
    w.fakeOwwReady = false;
    w.streamHoldReady = false;
    w.PlatformChatView.setStreamingDictation(false);
  });
  // Checking Always-on wake word in Account -> Dictation also enables Auto-send dictation when it was off.
  await page.evaluate(() => {
    const drawer = document.createElement('section'); drawer.id = 'account';
    const root = document.createElement('div'); drawer.append(root); document.body.prepend(drawer);
    (window as any).PlatformChatView.mountDictationSettings(root);
  });
  await page.locator('#dictation-send').uncheck();
  await expect(page.locator('#voice-wake-word')).not.toBeChecked();
  await expect(page.locator('#voice-wake-phrase')).toHaveCount(0);
  await page.locator('#voice-wake-word').check();
  await expect(page.locator('#voice-wake-phrase')).toBeVisible();
  await expect(page.locator('#dictation-send')).toBeChecked();
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('dezk.read-aloud.member-1')!).send)).toBe(true);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await page.evaluate(() => document.querySelector('#account')?.remove());
  // 4) Revoking mic permission (track.onended), hiding tab, or Turn off stops all tracks and terminates the worker.
  await expect.poll(() => page.evaluate(() => typeof (window as any).lastTracks[0]?.onended)).toBe('function');
  await page.evaluate(() => { (window as any).vadMessages = []; (window as any).lastTracks[0].onended?.(); });
  await expect(status).toContainText('Wake-word standby is off: microphone access ended.');
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('terminate'))).toBe(true);
  expect(await page.evaluate(() => (window as any).opened - (window as any).tracksStopped)).toBe(0);
  await input.fill('/voice wake on'); await input.press('Enter');
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await page.evaluate(() => { (window as any).vadMessages = []; (window as any).hiddenPage = true; document.dispatchEvent(new Event('visibilitychange')); });
  await expect(status).toBeHidden();
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('terminate'))).toBe(true);
  expect(await page.evaluate(() => (window as any).opened - (window as any).tracksStopped)).toBe(0);
  await page.evaluate(() => { (window as any).hiddenPage = false; document.dispatchEvent(new Event('visibilitychange')); });
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // 4b) With wake word enabled, hitting the /voice idle timeout or switching chats returns to wake-word standby,
  // and the composer wake button toggles wake-word standby on and off cleanly.
  const wakeBtn = page.locator('#wake-toggle');
  await expect(wakeBtn).toBeVisible();
  await expect(wakeBtn).toHaveAttribute('aria-pressed', 'true');
  await wakeBtn.click();
  await expect(wakeBtn).toHaveAttribute('aria-pressed', 'false');
  await expect(status).toBeHidden();
  await wakeBtn.click();
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await expect(wakeBtn).toHaveAttribute('aria-pressed', 'true');
  await input.fill('/voice on'); await input.press('Enter');
  await expect(status).toContainText('Listening…');
  await expect(wakeBtn).toHaveAttribute('aria-pressed', 'true');
  const voiceMeter = status.locator('.voice-live-meter');
  const micEq = page.locator('#dictate .promptbar-eq');
  await expect(voiceMeter).toBeVisible();
  await expect(micEq).toBeVisible();
  await page.evaluate(() => { (window as any).level = 0.015; });
  await page.clock.runFor(500);
  await expect(voiceMeter).toHaveAttribute('data-audio', 'noise');
  await expect(micEq).toHaveAttribute('data-audio', 'noise');
  await input.fill('/voice status'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Noise gate: normal, floor 0.015, trigger 0.054');
  await input.fill('/voice noise noisy'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Noisy room (stricter)');
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('dezk.read-aloud.member-1')!).noiseFilter)).toBe('noisy');
  await input.fill('/voice status'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Noise gate: noisy, floor 0.015, trigger 0.070');
  await page.evaluate(() => {
    const drawer = document.createElement('section'); drawer.id = 'account';
    const root = document.createElement('div'); drawer.append(root); document.body.prepend(drawer);
    (window as any).PlatformChatView.mountDictationSettings(root);
  });
  await page.locator('.voice-advanced > summary').click();
  const noiseSelect = page.locator('#voice-noise-filter');
  await expect(noiseSelect).toHaveValue('noisy');
  await noiseSelect.selectOption('quiet');
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('dezk.read-aloud.member-1')!).noiseFilter)).toBe('quiet');
  await noiseSelect.selectOption('normal');
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('dezk.read-aloud.member-1')!).noiseFilter)).toBe('normal');
  await page.evaluate(() => document.querySelector('#account')?.remove());
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(31_000);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // Bare "Hey Dezk" -> voice mode -> failed background Moonshine preview wake-init -> idle timeout -> returns to wake standby.
  const spokenBeforeTimeout = await page.evaluate(() => (window as any).spoken.length);
  await page.evaluate(() => {
    const w = window as any;
    w.vadWorker.onmessage({data: {type: 'wake-spot', seq: 60, score: 0.99, source: 'hey_dezk'}});
  });
  await page.clock.runFor(1600);
  await expect.poll(() => page.evaluate(before => {
    const w = window as any;
    return w.spoken.length > before ? w.spoken.at(-1) : null;
  }, spokenBeforeTimeout)).toBe('How can I help you today?');
  await page.evaluate(() => {
    const w = window as any;
    for (const utterance of w.utterances.splice(0)) utterance.onend?.();
    w.vadWorker.onmessage?.({data: {type: 'wake-ready', sessionId: 0, ok: false, owwReady: false, heyDezkReady: false, asrReady: false}});
  });
  await expect(status).toContainText('Listening…');
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(31_000);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await expect(wakeBtn).toHaveAttribute('aria-pressed', 'true');
  // Switching conversations during wake-invoked voice mode returns to wake standby instead of turning voice off.
  const spokenBeforeSwitch = await page.evaluate(() => (window as any).spoken.length);
  await page.evaluate(() => {
    (window as any).vadWorker.onmessage({data: {type: 'wake-spot', seq: 65, score: 0.99, source: 'hey_dezk'}});
  });
  await page.clock.runFor(1600);
  await expect.poll(() => page.evaluate(before => {
    const w = window as any;
    return w.spoken.length > before ? w.spoken.at(-1) : null;
  }, spokenBeforeSwitch)).toBe('How can I help you today?');
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await expect(status).toContainText('Listening…');
  await page.evaluate(() => { (window as any).composer.showDraft(''); });
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await expect(wakeBtn).toHaveAttribute('aria-pressed', 'true');
  // Returning from a hidden tab after wake-invoked voice mode stops mic/worker while hidden and resumes wake standby on return.
  const spokenBeforeHide = await page.evaluate(() => (window as any).spoken.length);
  await page.evaluate(() => {
    (window as any).vadWorker.onmessage({data: {type: 'wake-spot', seq: 70, score: 0.99, source: 'hey_dezk'}});
  });
  await page.clock.runFor(1600);
  await expect.poll(() => page.evaluate(before => {
    const w = window as any;
    return w.spoken.length > before ? w.spoken.at(-1) : null;
  }, spokenBeforeHide)).toBe('How can I help you today?');
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await expect(status).toContainText('Listening…');
  await page.evaluate(() => { (window as any).vadMessages = []; (window as any).hiddenPage = true; document.dispatchEvent(new Event('visibilitychange')); });
  await expect(status).toBeHidden();
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('terminate'))).toBe(true);
  expect(await page.evaluate(() => (window as any).opened - (window as any).tracksStopped)).toBe(0);
  await page.evaluate(() => { (window as any).hiddenPage = false; document.dispatchEvent(new Event('visibilitychange')); });
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await expect(wakeBtn).toHaveAttribute('aria-pressed', 'true');
  // 5) Company wake-word policy off refuses activation and stops active standby immediately.
  await page.evaluate(() => { (window as any).vadMessages = []; (window as any).PlatformChatView.setWakeWordPolicy(false); });
  await expect(status).toContainText('Wake-word standby is off: disabled by your company.');
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('terminate'))).toBe(true);
  await input.fill('/voice wake on'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Wake-word standby is off for your company');
  await page.evaluate(() => (window as any).PlatformChatView.setWakeWordPolicy(true));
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

test('an attached file sits above the composer and leaves the message box its width', async ({page}) => {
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
  const chip = (await page.locator('.composer-attachments').boundingBox())!, box = (await input.boundingBox())!;
  expect(box.width).toBeGreaterThan(before * 0.9);
  expect(chip.y + chip.height).toBeLessThanOrEqual(box.y + 1);
});

test('the new-conversation confirmation sits above the message box and leaves it its width', async ({page}) => {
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
  await page.getByRole('button', {name: 'New conversation (reset context)'}).click();
  const ask = page.getByRole('dialog', {name: 'Start a new conversation?'});
  await expect(ask).toBeVisible();
  await expect(ask.getByRole('button', {name: 'Start new conversation'})).toBeFocused();
  const box = (await input.boundingBox())!;
  expect(box.width).toBeGreaterThan(before * 0.9);
});

async function mountComposerForFiles(page: BrowserPage) {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any; w.sent = [];
    w.composer = w.PlatformChatView.mountComposer(document.querySelector('#chat-form'), {
      submit: async (text: string, files: File[]) => { w.sent.push([text, (files || []).map(file => file.name)]); return true; },
      create: async () => {}, error: () => {},
    });
    w.composer.setAvailability({disabled: false, canCreate: true});
  });
}

test('pasting a screenshot attaches it under its own name and pasted text still pastes', async ({page}) => {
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
  let approvalState = 'waiting';
  await page.route('https://chat.test/approvals', route => route.fulfill({json: {proposals: [], rules: []}}));
  await page.route('https://chat.test/mcp-approvals', route => route.fulfill({json: {proposals: [{...proposal, state: approvalState}], rules: [], can_mark_read: true}}));
  await page.route('https://chat.test/mcp-decide', route => { decision = route.request().postDataJSON(); approvalState = 'approved'; return route.fulfill({json: {}}); });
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
  await expect(card.locator('h3')).toHaveText('Approval needed · tracker wants to run create_issue');
  await expect(card.locator('.approval-connector')).toHaveAttribute('title', 'https://tracker.example.test');
  await expect(card.locator('.approval-mcp-fields dt')).toHaveText(['title', 'body', 'labels']);
  await expect(card.locator('.approval-mcp-fields dd').first()).toHaveText('Printer jam');
  expect(await card.locator('.approval-mcp-fields dd').nth(1).evaluate(element => (element as HTMLElement).innerText)).toBe('Line one.\nLine two.');
  await expect(card).toContainText('The platform cannot check what the server does.');
  await expect(card).toContainText('Later requests can have different details, and they run without asking.');
  await page.evaluate(() => window.addEventListener('platform:connector-changed', () => { (window as any).connectorChanged = true; }));
  await card.getByRole('button', {name: 'Mark this tool Read'}).click();
  await expect.poll(() => page.evaluate(() => (window as any).connectorChanged)).toBe(true);
  await expect.poll(() => marked).toEqual({connector: 'tracker', tool: 'create_issue', nonce: 'mcp-proposal', revision: 1});
  await expect(page.locator('#write-approvals-status')).toHaveText('create_issue is now Read: this request and later ones run without an approval.');
  await card.getByText('Raw request').click();
  await expect(card.locator('.approval-raw pre')).toContainText('"title": "Printer jam"');
  await card.getByRole('checkbox', {name: 'Always allow create_issue on tracker for this agent'}).check();
  await card.getByRole('button', {name: 'Approve', exact: true}).click();
  await expect.poll(() => decision).toEqual({nonce: 'mcp-proposal', revision: 1, approved: true, remember: true});
  await expect(card).toContainText('Approved. Waiting for the agent to send this request.');
  await expect(card).not.toContainText('Waiting for the server to answer.');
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
    {...base, nonce: 'g', state: 'approved', expires_at: Date.now() / 1000 + 200, effect_outcome: null, marked_read: true}];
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
  await expect(cards).toHaveCount(7);
  // Decided MCP write cards render directly under the finished turn.
  await expect(cards.first()).toBeVisible();
  await expect(cards.nth(4)).toContainText('The turn ended, so nothing was sent.');
  await expect(cards.nth(5)).toContainText('The turn ended, so nothing was sent.');
  await expect(cards.nth(6)).toContainText('Marked Read, so it runs without an approval. The agent\u2019s answer shows its result.');
  await expect(page.getByRole('button', {name: 'Deny'})).toHaveCount(0);
  await expect(cards.nth(0)).toContainText('Result: confirmed. The server reported success.');
  await expect(cards.nth(1)).toContainText('Declined. No action was taken.');
  await expect(cards.nth(2)).toContainText('Expired without approval. No action was taken.');
  await expect(cards.nth(3)).toContainText('Result unknown.');
  await expect(page.getByRole('button', {name: 'Approve'})).toHaveCount(0);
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

test('React bot editor preserves drafts and scopes management to owned bots', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    document.querySelector('#chat-bots')!.removeAttribute('hidden');
    w.botMutations = [];
    w.botState = {current: 'owned', disabled: false, previews: {}, bots: [
      {id: 'default', name: 'Assistant', default: true},
      {id: 'owned', name: '<img src=x onerror=alert(1)>', instructions: 'Owned instructions', shares: ['colleague']},
      {id: 'shared', name: 'Shared agent', shared: true, owner: 'Other owner'},
    ]};
    w.botResets = [];
    w.botsView = w.PlatformChatView.mountBots({choose: () => {}, reset: async (bot: string) => {w.botResets.push(bot);}, mutate: (action: string, payload: any) => {
      w.botMutations.push({action, payload}); return new Promise((resolve, reject) => {w.resolveBot = resolve; w.rejectBot = reject;});
    }});
    w.botsView.update(w.botState);
  });
  await expect(page.locator('#chat-bot-edit').getByRole('textbox', {name: 'Agent name', exact: true})).toHaveValue('<img src=x onerror=alert(1)>');
  await expect(page.locator('#chat-bot-edit img')).toHaveCount(0);
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: 'shared'}})));
  await page.evaluate(() => document.querySelector('#chat-bots')!.setAttribute('hidden', ''));
  const pane = page.locator('#chat-bot-edit');
  // The pane has no Reset context button; the agent's menu (Reset context…) opens its confirmation here.
  await expect(pane.getByRole('button', {name: 'Reset context', exact: true})).toHaveCount(0);
  await expect(pane.getByRole('button', {name: /Delete/})).toHaveCount(0);
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: 'shared', action: 'reset'}})));
  await expect(pane.getByText("This conversation moves to the agent's Past conversations, where you can reopen it.", {exact: false})).toBeVisible();
  await pane.getByRole('button', {name: 'Start new conversation'}).click();
  await expect.poll(() => page.evaluate(() => (window as any).botResets)).toEqual(['shared']);
  await page.evaluate(() => document.querySelector('#chat-bots')!.removeAttribute('hidden'));
  await page.getByRole('button', {name: 'Meeting Prep Who, what and what to bring'}).click();
  await expect(page.getByRole('textbox', {name: 'Agent name', exact: true})).toHaveValue('Meeting Prep');
  await expect(page.getByRole('textbox', {name: 'Agent name', exact: true})).toBeFocused();
  await page.getByRole('button', {name: 'Add agent', exact: true}).click();
  await expect(page.getByRole('button', {name: 'Add agent', exact: true})).toBeDisabled();
  await page.evaluate(() => (window as any).rejectBot(new Error('uncertain')));
  await expect(page.getByRole('alert')).toContainText('could not be confirmed');
  await expect(page.getByRole('textbox', {name: 'Agent name', exact: true})).toHaveValue('Meeting Prep');
  await page.evaluate(() => (window as any).botsView.update({... (window as any).botState, previews: {owned: 'Changed preview'}}));
  await expect(page.getByRole('textbox', {name: 'Agent name', exact: true})).toHaveValue('Meeting Prep');
  await page.evaluate(() => {document.querySelector('#chat-bots')!.setAttribute('hidden', ''); window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: 'owned'}}));});
  await pane.getByRole('button', {name: 'Stop sharing'}).click();
  expect(await page.evaluate(() => (window as any).botMutations.at(-1))).toEqual({action: 'bot_unshare', payload: {bot: 'owned', subject: 'colleague'}});
  await page.evaluate(() => (window as any).resolveBot());
  await page.evaluate(() => (window as any).botsView.update({... (window as any).botState, bots: [], disabled: true}));
  await page.evaluate(() => document.querySelector('#chat-bots')!.removeAttribute('hidden'));
  await expect(page.getByRole('button', {name: 'Add agent', exact: true})).toBeDisabled();
  await expect(page.getByRole('textbox', {name: 'Agent name', exact: true})).toHaveValue('');
});

test('a bot is shared by choosing a colleague, never by typing a subject id', async ({page}) => {
  await shell(page);
  await page.route('https://chat.test/account/colleagues/api/', route => route.fulfill({json: {colleagues: [
    {subject: 'sub-ada', name: 'Ada Lovelace', handle: 'ada@example.com'},
    {subject: 'sub-bea', name: 'Bea', handle: 'bea@example.com'},
  ]}}));
  await page.evaluate(() => {
    const w = window as any;
    w.botMutations = [];
    w.botState = {current: 'owned', disabled: false, previews: {}, bots: [
      {id: 'default', name: 'Assistant', default: true},
      {id: 'owned', name: 'Research', instructions: 'Cite sources.', shares: ['sub-bea']},
      {id: 'shared', name: 'Shared agent', shared: true, owner: 'sub-ada'},
    ]};
    w.botsView = w.PlatformChatView.mountBots({choose: () => {}, reset: async () => {}, mutate: async (action: string, payload: any) => { w.botMutations.push({action, payload}); }});
    w.botsView.update(w.botState);
    window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: 'owned'}}));
  });
  const pane = page.locator('#chat-bot-edit');
  await expect(pane.getByText('Shared with Bea')).toBeVisible();
  await expect(pane.getByText(/sub-/)).toHaveCount(0);
  const input = pane.getByRole('combobox', {name: 'Share with a colleague'});
  await expect(input).toBeEnabled();
  await expect(pane.locator('datalist option')).toHaveCount(1);
  await expect(pane.locator('datalist option')).toHaveAttribute('value', 'Ada Lovelace (ada@example.com)');
  await input.fill('nobody@example.com');
  await pane.getByRole('button', {name: 'Share', exact: true}).click();
  await expect(pane.getByRole('alert')).toHaveText('Choose a colleague from the list.');
  await expect(input).toHaveAttribute('aria-invalid', 'true');
  await input.fill('bea@example.com');
  await input.press('Enter');
  await expect(pane.getByRole('alert')).toHaveText('This agent is already shared with that colleague.');
  await input.fill('ADA@example.com');
  await input.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).botMutations)).toEqual([{action: 'bot_share', payload: {bot: 'owned', subject: 'sub-ada'}}]);
  await expect(input).toHaveValue('');
  await pane.getByRole('button', {name: 'Stop sharing Research with Bea'}).click();
  expect(await page.evaluate(() => (window as any).botMutations.at(-1))).toEqual({action: 'bot_unshare', payload: {bot: 'owned', subject: 'sub-bea'}});
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: 'shared'}})));
  await expect(pane.getByText('Shared by Ada Lovelace')).toBeVisible();
});

test('a colleague who joins later can be picked without reloading the page', async ({page}) => {
  // The colleague list was read once for the page's life.
  await shell(page);
  let colleagues = [{subject: 'sub-ada', name: 'Ada Lovelace', handle: 'ada@example.com'}];
  await page.route('https://chat.test/account/colleagues/api/', route => route.fulfill({json: {colleagues}}));
  await page.evaluate(() => {
    const w = window as any;
    w.botMutations = [];
    w.botsView = w.PlatformChatView.mountBots({choose: () => {}, reset: async () => {}, mutate: async (action: string, payload: any) => { w.botMutations.push({action, payload}); }});
    w.botsView.update({current: 'owned', disabled: false, previews: {}, bots: [
      {id: 'default', name: 'Assistant', default: true}, {id: 'owned', name: 'Research', instructions: '', shares: []}]});
    window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: 'owned'}}));
  });
  const pane = page.locator('#chat-bot-edit');
  const input = pane.getByRole('combobox', {name: 'Share with a colleague'});
  await expect(input).toBeEnabled();
  await expect(pane.locator('datalist option')).toHaveCount(1);
  colleagues = [...colleagues, {subject: 'sub-cy', name: 'Cy', handle: 'cy@example.com'}];
  await input.focus();
  await expect(pane.locator('datalist option')).toHaveCount(2);
  await input.fill('cy@example.com');
  await input.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).botMutations)).toEqual([{action: 'bot_share', payload: {bot: 'owned', subject: 'sub-cy'}}]);
});

test('bot deletion is only in the edit pane and requires an in-app confirmation', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    document.querySelector('.rail')!.innerHTML = '<ul id="bot-list"></ul>';
    w.botDeletes = [];
    w.bots = [{id: 'default', name: 'Assistant', default: true},
      {id: 'owned', name: 'Research', instructions: 'Cite sources.'},
      {id: 'shared', name: 'Shared', shared: true, owner: 'Another owner'}];
    w.botsView = w.PlatformChatView.mountBots({choose: () => {}, reset: async () => {},
      mutate: (action: string, payload: any) => {
        w.botDeletes.push({action, payload}); return new Promise(resolve => {w.resolveDelete = resolve;});
      }});
    w.botsView.update({current: 'owned', disabled: false, previews: {}, bots: w.bots});
  });
  await expect(page.locator('#bot-list').getByRole('button', {name: /Delete/})).toHaveCount(0);
  const pane = page.locator('#chat-bot-edit');
  const zone = pane.locator('.bot-danger-zone');
  const openDelete = zone.getByRole('button', {name: 'Delete agent', exact: true});
  // Delete agent is folded at the bottom of the pane.
  await zone.locator('summary').click();
  await openDelete.click();
  // The in-app confirmation opens as a centered modal dialog.
  const confirmation = page.getByRole('dialog', {name: 'Delete Research?'});
  await expect(confirmation).toContainText('Delete Research?');
  await expect(confirmation).toContainText('stops its routines');
  await expect(confirmation).toContainText('Past conversations remain in history');
  await expect(confirmation.getByRole('button', {name: 'Delete agent', exact: true})).toBeFocused();
  expect(await page.evaluate(() => (window as any).botDeletes)).toEqual([]);
  await page.keyboard.press('Escape');
  await expect(confirmation).toHaveCount(0);
  await expect(openDelete).toBeFocused();
  await openDelete.click();
  await confirmation.getByRole('button', {name: 'Keep agent'}).click();
  expect(await page.evaluate(() => (window as any).botDeletes)).toEqual([]);
  await openDelete.click();
  await confirmation.getByRole('button', {name: 'Delete agent', exact: true}).click();
  await expect(zone.getByRole('button', {name: 'Deleting…'})).toBeDisabled();
  expect(await page.evaluate(() => (window as any).botDeletes)).toEqual([{action: 'bot_delete', payload: {bot: 'owned'}}]);
  await page.evaluate(() => (window as any).resolveDelete());
  for (const current of ['default', 'shared']) {
    await page.evaluate(current => (window as any).botsView.update({current, disabled: false, previews: {}, bots: (window as any).bots}), current);
    await expect(pane.getByRole('button', {name: 'Delete agent', exact: true})).toHaveCount(0);
  }
});

test('bot deletion confirmation closes on a bot switch and an uncertain delete cannot be repeated', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.calls = [];
    w.bots = [{id: 'one', name: 'One'}, {id: 'two', name: 'Two'}];
    w.botsView = w.PlatformChatView.mountBots({choose: () => {}, reset: async () => {}, mutate: async (action: string, payload: any) => {
      w.calls.push({action, payload}); throw new Error('Unknown outcome');
    }});
    w.botsView.update({current: 'one', disabled: false, previews: {}, bots: w.bots});
  });
  const pane = page.locator('#chat-bot-edit');
  const zone = pane.locator('.bot-danger-zone');
  await zone.locator('summary').click();
  await zone.getByRole('button', {name: 'Delete agent', exact: true}).click();
  await expect(page.getByRole('dialog', {name: 'Delete One?'})).toContainText('Delete One?');
  await page.evaluate(() => (window as any).botsView.update({current: 'two', disabled: false, previews: {}, bots: (window as any).bots}));
  await expect(page.getByRole('dialog', {name: 'Delete One?'})).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).calls)).toEqual([]);
  if (!await zone.evaluate(element => (element as HTMLDetailsElement).open)) await zone.locator('summary').click();
  await zone.getByRole('button', {name: 'Delete agent', exact: true}).click();
  await page.getByRole('dialog', {name: 'Delete Two?'}).getByRole('button', {name: 'Delete agent', exact: true}).click();
  await expect(zone.getByRole('alert')).toContainText('Refresh before trying again');
  await expect(zone.getByRole('button', {name: 'Delete agent', exact: true})).toBeDisabled();
  expect(await page.evaluate(() => (window as any).calls)).toEqual([{action: 'bot_delete', payload: {bot: 'two'}}]);
});

test('bot owner edits in the right pane and can view another bot without switching chat', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.botChanges = []; w.chosen = [];
    w.botsView = w.PlatformChatView.mountBots({choose: (id: string) => w.chosen.push(id), reset: async () => {},
      mutate: async (action: string, payload: any) => {w.botChanges.push({action, payload});}});
    w.botsView.update({current: 'owned', disabled: false, previews: {}, bots: [
      {id: 'owned', name: 'Research', instructions: 'Cite the sources.\nKeep the answer short.', icon: 'brain'},
      {id: 'other', name: 'Other', instructions: 'Different instructions.', suspended: true},
    ]});
  });
  const pane = page.locator('#chat-bot-edit');
  await expect(pane.getByRole('textbox', {name: 'Agent instructions'})).toHaveValue('Cite the sources.\nKeep the answer short.');
  await pane.getByRole('textbox', {name: 'Agent instructions'}).fill('Discard this edit.');
  await pane.getByRole('button', {name: 'Discard'}).click();
  await expect(pane.getByRole('textbox', {name: 'Agent instructions'})).toHaveValue('Cite the sources.\nKeep the answer short.');
  expect(await page.evaluate(() => (window as any).botChanges)).toEqual([]);
  await pane.getByRole('textbox', {name: 'Agent instructions'}).fill('Cite each source.');
  await pane.getByRole('button', {name: 'Save agent'}).click();
  await expect.poll(() => page.evaluate(() => (window as any).botChanges)).toEqual([
    {action: 'bot_update', payload: {bot: 'owned', name: 'Research', instructions: 'Cite each source.', icon: 'brain'}},
  ]);
  // GUI sweep: a save says so, and the note clears on the next edit.
  await expect(pane.getByRole('status')).toHaveText('Saved');
  await pane.getByRole('textbox', {name: 'Agent instructions'}).fill('Cite every source.');
  await expect(pane.getByRole('status')).toHaveCount(0);
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: 'other'}})));
  await expect(pane.getByRole('textbox', {name: 'Agent name'})).toHaveValue('Other');
  expect(await page.evaluate(() => (window as any).chosen)).toEqual([]);
});

test('harness bot settings uses the same right edit pane', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const panel = document.querySelector('.panel')!;
    panel.insertAdjacentHTML('afterbegin', '<button id="open-settings">Agent settings</button><div id="panel-view-switch"><button aria-controls="chat-bot-skills">Skills</button><button aria-controls="chat-schedules">Routines</button><button id="edit-bot-tab" aria-controls="chat-bot-edit">Edit agent</button></div><section id="chat-bot-skills">Skills content</section>');
    document.querySelector('#chat-bot-edit')!.setAttribute('hidden', '');
    (window as any).PlatformChatView.startDesktop = () => {};
    const view = (window as any).PlatformChatView.mountBots({choose: () => {}, reset: async () => {}, mutate: async () => {}});
    view.update({current: 'owned', disabled: false, previews: {}, bots: [{id: 'owned', name: 'Research'}]});
  });
  await page.addScriptTag({content: harness('home.js')});
  await page.getByRole('button', {name: 'Agent settings', exact: true}).click();
  await expect(page.locator('#chat-bot-edit')).toBeVisible();
  await expect(page.locator('#chat-bot-edit').getByRole('textbox', {name: 'Agent name'})).toHaveValue('Research');
  await expect(page.locator('#chat-bots')).toBeHidden();
  await page.locator('#panel-view-switch button').filter({hasText: 'Skills'}).click();
  await expect(page.locator('#chat-bot-edit')).toBeHidden();
  await expect(page.locator('#chat-bot-skills')).toBeVisible();
});

test('React routines retain expanded instructions and bind cancellation to their conversation', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.cancelCalls = [];
    w.routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'), {
      add: () => {}, cancel: (conversation: string, id: string) => {
        w.cancelCalls.push({conversation, id}); return new Promise((_resolve, reject) => {w.rejectCancel = reject;});
      },
    });
    w.routineItems = [{id: 'schedule-one', prompt: 'Review the important updates in our project every five minutes and explain what changed. <img src=x onerror=alert(1)>', due: '2026-09-21T20:00:00Z', every_seconds: 300, timezone: 'America/New_York'}];
    w.routines.update('one', w.routineItems);
  });
  const summary = page.locator('#chat-schedule-list summary');
  expect(Array.from((await summary.textContent())!).length).toBeLessThanOrEqual(48);
  await expect(page.getByText('Every 5 min', {exact: true})).toBeVisible();
  await summary.focus(); await page.keyboard.press('Enter');
  await expect(page.locator('#chat-schedule-list details')).toHaveAttribute('open', '');
  await page.evaluate(() => (window as any).routines.update('one', [...(window as any).routineItems]));
  await expect(page.locator('#chat-schedule-list details')).toHaveAttribute('open', '');
  await expect(page.locator('#chat-schedule-list img')).toHaveCount(0);
  expect((await page.locator('#chat-schedule-list').getByRole('button', {name: /^Delete routine:/}).boundingBox())!.width).toBeLessThanOrEqual(32);
  await page.locator('#chat-schedule-list').getByRole('button', {name: /^Delete routine:/}).click();
  await expect(page.getByRole('group', {name: 'Confirm routine deletion'})).toBeVisible();
  expect(await page.evaluate(() => (window as any).cancelCalls)).toEqual([]);
  // The shared confirmation (ConfirmButton) puts focus on its confirming button; Escape keeps the routine.
  await expect(page.getByRole('button', {name: 'Delete routine', exact: true})).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('group', {name: 'Confirm routine deletion'})).toHaveCount(0);
  await expect(page.getByRole('button', {name: /^Delete routine:/})).toBeFocused();
  await page.locator('#chat-schedule-list').getByRole('button', {name: /^Delete routine:/}).click();
  await page.getByRole('button', {name: 'Keep routine'}).click();
  await expect(page.getByRole('group', {name: 'Confirm routine deletion'})).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).cancelCalls)).toEqual([]);
  await page.locator('#chat-schedule-list').getByRole('button', {name: /^Delete routine:/}).click();
  await page.getByRole('button', {name: 'Delete routine', exact: true}).click();
  await expect(page.getByRole('button', {name: 'Delete routine', exact: true})).toBeDisabled();
  expect(await page.evaluate(() => (window as any).cancelCalls)).toEqual([{conversation: 'one', id: 'schedule-one'}]);
  await page.evaluate(() => (window as any).rejectCancel(new Error('uncertain')));
  await expect(page.getByRole('alert')).toContainText('could not be confirmed');
  await page.evaluate(() => (window as any).routines.update('two', null));
  await expect(page.locator('#chat-schedule-list details')).toHaveCount(0);
  await expect(page.getByText('Loading routines…')).toBeVisible();
});

test('a routine says its runs have not started because its computer did not start (#1515)', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const routines = (window as any).PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'),
      {add: () => {}, cancel: async () => {}, limits: async () => {}});
    routines.update('one', [
      {id: 'news', prompt: 'Summarize the news', due: '2027-03-15T14:00:00Z'},
      // A routine whose computer does not start says so and still shows its next, later run.
      {id: 'time', prompt: 'Current UTC time', due: '2027-03-15T15:00:00Z', every_seconds: 300,
       stopped: {reason: 'computer-not-started', at: '2027-03-15T11:43:00Z'}},
      // ADR 0313: a routine whose last run reported problems shows closed category labels.
      {id: 'inbox', prompt: 'Check daily inbox', due: '2027-03-15T16:00:00Z', every_seconds: 3600,
       problem: {count: 2, categories: ['missing_input', 'tool_failure'], at: '2027-03-15T12:00:00Z'}},
      {id: 'unknown', prompt: 'Check unknown', due: '2027-03-15T17:00:00Z', every_seconds: 3600,
       problem: {count: 1, categories: ['raw-untrusted-string'], at: '2027-03-15T12:05:00Z'}},
      // ADR 0313 amendment: the latest run completed and had nothing to report.
      {id: 'quiet', prompt: 'Watch the queue', due: '2027-03-15T18:00:00Z', every_seconds: 3600, nothing_to_report: true}]);
  });
  const notes = page.locator('.routine-stopped');
  await expect(notes).toHaveCount(1);
  await expect(notes).toContainText('because your computer did not start');
  await expect(notes).toContainText('open Manage computer and reset the computer');
  const problems = page.locator('.routine-problem');
  await expect(problems).toHaveCount(2);
  await expect(problems.nth(0)).toContainText('Last run reported 2 problems (missing input, tool failure)');
  await expect(problems.nth(0)).toContainText('Open the conversation for details.');
  await expect(problems.nth(1)).toContainText('Last run reported a problem (reported issue)');
  await expect(problems.nth(1)).not.toContainText('raw-untrusted-string');
  await expect(page.locator('.routine-quiet')).toHaveText(['The last run completed with nothing to report.']);
  // The note takes the full row, as the other notes do, and not the narrow icon column.
  await expect(page.locator('.routine-quiet')).toHaveCSS('grid-column-end', '-1');
  await expect(page.locator('#chat-schedule-list')).toContainText('Next run:');
});

test('the owner pauses and resumes a repeating routine; a one-time one has no pause (ADR 0042)', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.pauseCalls = []; w.failNext = false;
    w.routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'), {
      add: () => {}, cancel: async () => {},
      pause: async (conversation: string, id: string, paused: boolean) => {
        if (w.failNext) { w.failNext = false; throw new Error('uncertain'); }
        w.pauseCalls.push({conversation, id, paused});
      },
    });
    w.routines.update('one', [
      {id: 'brief', prompt: 'Prepare the client brief', due: '2027-03-15T13:00:00Z', every_seconds: 86400},
      {id: 'news', prompt: 'Summarize the news', due: '2027-03-15T14:00:00Z'}]);
  });
  const list = page.locator('#chat-schedule-list');
  await expect(list.getByRole('button', {name: /^Pause routine/})).toHaveCount(1);
  await list.getByRole('button', {name: 'Pause routine: Prepare the client brief'}).click();
  expect(await page.evaluate(() => (window as any).pauseCalls)).toEqual([{conversation: 'one', id: 'brief', paused: true}]);
  await page.evaluate(() => (window as any).routines.update('one', [
    {id: 'brief', prompt: 'Prepare the client brief', due: '2027-03-15T13:00:00Z', every_seconds: 86400,
     paused: '2027-03-14T15:00:00Z'}]));
  await expect(page.locator('.chat-schedule.paused .routine-when')).toContainText('Paused · ');
  await expect(page.locator('.routine-paused')).toContainText('It does not run until you resume it; times it missed are skipped.');
  await page.evaluate(() => { (window as any).failNext = true; });
  await list.getByRole('button', {name: 'Resume routine: Prepare the client brief'}).click();
  await expect(page.getByRole('alert')).toContainText('It was not resumed.');
  await list.getByRole('button', {name: 'Resume routine: Prepare the client brief'}).click();
  expect(await page.evaluate(() => (window as any).pauseCalls)).toEqual([
    {conversation: 'one', id: 'brief', paused: true}, {conversation: 'one', id: 'brief', paused: false}]);
  await expect(list.getByRole('button', {name: 'Delete routine: Prepare the client brief'})).toBeVisible();
});

test('the owner edits a routine after a host preview; Cancel sends nothing (issue #201)', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.previews = []; w.saves = []; w.answer = null;
    const routine = (spec: any, zone: string, revision: number) => ({id: 'brief', prompt: spec.prompt,
      due: '2027-03-16T13:00:00Z', every_seconds: spec.every ?? (spec.calendar ? 86400 : undefined),
      calendar: spec.calendar, timezone: zone, revision});
    w.routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'), {
      add: () => {}, cancel: async () => {}, pause: async () => {},
      preview: async (conversation: string, id: string, spec: any, zone: string) => {
        w.previews.push({conversation, id, spec, zone});
        if (w.paused && !spec.every && !spec.calendar) return {saved: false,
          refused: 'A paused routine must keep repeating. Resume it first, or cancel it.', field: 'every'};
        if (spec.every === 60) return {saved: false, refused: 'Schedule interval is out of bounds.', field: 'every'};
        return {routine: routine(spec, zone, 3)};
      },
      edit: async (conversation: string, id: string, revision: number, spec: any, zone: string) => {
        w.saves.push({conversation, id, revision, spec, zone});
        return w.answer ? w.answer : {saved: true, routine: routine(spec, zone, revision + 1)};
      },
    });
    w.routines.update('one', [{id: 'brief', prompt: 'Prepare the client brief', due: '2027-03-15T13:00:00Z',
      every_seconds: 86400, timezone: 'America/New_York', revision: 3}]);
  });
  const list = page.locator('#chat-schedule-list');
  const editButton = list.getByRole('button', {name: 'Edit routine: Prepare the client brief'});
  await editButton.click();
  const form = page.getByRole('form', {name: /^Edit routine/});
  await expect(form.getByLabel('Task')).toHaveValue('Prepare the client brief');
  await expect(form.getByLabel('Runs')).toHaveValue('interval');
  await expect(form.getByLabel('Interval', {exact: true})).toHaveValue('1');
  await expect(form.getByLabel('Interval unit')).toHaveValue('86400');
  await expect(form.getByLabel('Time zone')).toHaveValue('America/New_York');
  await expect(form.getByRole('status')).toContainText('Next run:');
  await form.getByRole('button', {name: 'Cancel'}).click();
  await expect(form).toHaveCount(0);
  await expect(editButton).toBeFocused();
  expect(await page.evaluate(() => (window as any).saves)).toEqual([]);

  await editButton.click();
  await form.getByLabel('Task').fill('Prepare the client brief and the agenda');
  await form.getByLabel('Interval unit').selectOption('60');
  // The host refuses the interval; the error sits beside the field and Save waits.
  await expect(form.getByRole('alert')).toContainText('Schedule interval is out of bounds.');
  await expect(form.getByLabel('Interval', {exact: true})).toHaveAttribute('aria-invalid', 'true');
  await expect(form.getByRole('button', {name: 'Save'})).toBeDisabled();
  await form.getByLabel('Interval unit').selectOption('3600');
  await form.getByLabel('Interval', {exact: true}).fill('2');
  await expect(form.getByRole('status')).toContainText('Every 2 h');
  await form.getByRole('button', {name: 'Save'}).click();
  await expect(form).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).saves)).toEqual([{conversation: 'one', id: 'brief', revision: 3,
    spec: {prompt: 'Prepare the client brief and the agenda', name: '', every: 7200, due: '2027-03-15T09:00:00'},
    zone: 'America/New_York'}]);
  // A refusal can name a field that the selected schedule kind does not render.
  await page.evaluate(() => {
    const w = window as any; w.paused = true;
    w.routines.update('one', [{id: 'brief', prompt: 'Prepare the client brief', due: '2027-03-15T13:00:00Z',
      every_seconds: 86400, timezone: 'America/New_York', revision: 4, paused: true}]);
  });
  await editButton.click();
  await form.getByLabel('Runs').selectOption('once');
  await expect(form.getByRole('status')).toContainText('A paused routine must keep repeating. Resume it first, or cancel it.');
  await expect(form.getByLabel('Interval', {exact: true})).toHaveCount(0);
  await expect(form.getByRole('button', {name: 'Save'})).toBeDisabled();
  await expect(form.getByLabel('Task')).toHaveValue('Prepare the client brief');
  await form.getByRole('button', {name: 'Cancel'}).click();
  expect(await page.evaluate(() => (window as any).saves.length)).toBe(1);

});

test('a stale routine edit is a conflict that loads the current settings before saving (issue #201)', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.saves = [];
    const newer = {id: 'brief', prompt: 'Edited in another window', due: '2027-03-16T13:00:00Z', every_seconds: 3600,
      timezone: 'UTC', revision: 4};
    w.routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'), {
      add: () => {}, cancel: async () => {},
      preview: async (_c: string, _i: string, spec: any, zone: string) => ({routine: {...newer, prompt: spec.prompt, timezone: zone}}),
      edit: async (_c: string, _i: string, revision: number, spec: any) => {
        w.saves.push({revision, prompt: spec.prompt});
        return revision === 3 ? {saved: false, conflict: true, routine: newer} : {saved: true, routine: {...newer, revision: 5}};
      },
    });
    w.routines.update('one', [{id: 'brief', prompt: 'Original', due: '2027-03-15T13:00:00Z', every_seconds: 3600,
      timezone: 'UTC', revision: 3}]);
  });
  await page.getByRole('button', {name: 'Edit routine: Original'}).click();
  const form = page.getByRole('form', {name: /^Edit routine/});
  await form.getByLabel('Task').fill('My stale change');
  await expect(form.getByRole('button', {name: 'Save'})).toBeEnabled();
  await form.getByRole('button', {name: 'Save'}).click();
  await expect(form.getByRole('alert')).toContainText('This routine changed since you opened it.');
  await expect(form.getByRole('button', {name: 'Save'})).toBeDisabled();
  await form.getByRole('button', {name: 'Load the current settings'}).click();
  await expect(form.getByLabel('Task')).toHaveValue('Edited in another window');
  await expect(form.getByRole('button', {name: 'Save'})).toBeEnabled();
  await form.getByRole('button', {name: 'Save'}).click();
  await expect(form).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).saves)).toEqual([
    {revision: 3, prompt: 'My stale change'}, {revision: 4, prompt: 'Edited in another window'}]);
});

test('a routine is called by its name everywhere it is identified, as text (issue #235)', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'), {
      add: () => {}, cancel: async () => {}, pause: async () => {},
      preview: async () => ({}), edit: async () => ({saved: true}),
    });
    w.routines.update('one', [
      {id: 'named', name: '<img src=x onerror="window.hacked=1"> Brief', prompt: 'Prepare the client brief. Then mail it.',
       due: '2027-03-15T13:00:00Z', every_seconds: 86400, revision: 1},
      {id: 'plain', prompt: 'Check the queue. Then report.', due: '2027-03-15T14:00:00Z', every_seconds: 3600, revision: 0}]);
  });
  const list = page.locator('#chat-schedule-list');
  const named = '<img src=x onerror="window.hacked=1"> Brief';
  // The name is the label; a routine without one keeps its first sentence.
  await expect(list.locator('summary')).toHaveText([named, 'Check the queue']);
  await expect(list.getByRole('button', {name: `Edit routine: ${named}`})).toBeVisible();
  await expect(list.getByRole('button', {name: `Pause routine: ${named}`})).toBeVisible();
  await expect(list.getByRole('button', {name: `Delete routine: ${named}`})).toBeVisible();
  await expect(list.getByRole('button', {name: 'Edit routine: Check the queue'})).toBeVisible();
  await expect(list.locator('img')).toHaveCount(0);
  // The task stays readable under its name.
  await list.locator('summary').first().click();
  await expect(list.locator('.routine-instructions').first()).toHaveText('Prepare the client brief. Then mail it.');
  await list.getByRole('button', {name: `Delete routine: ${named}`}).click();
  await expect(page.getByRole('group', {name: 'Confirm routine deletion'})).toContainText(`Delete “${named}”?`);
  expect(await page.evaluate(() => (window as any).hacked)).toBeUndefined();

  // A scheduled turn says which routine woke it.
  await page.evaluate(() => {
    const w = window as any;
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {
      actions: {retry: () => {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}}, loadOlder: async () => {},
    });
    const base = {chunks: ['Done.'], outcome: 'completed', origin: 'schedule'};
    w.view.update('one', [
      {...base, message: '00000000-0000-4000-8000-000000000001', text: 'Prepare the client brief', routine: '<b>Brief</b>'},
      {...base, message: '00000000-0000-4000-8000-000000000002', text: 'Check the queue'}], false);
  });
  await expect(page.locator('#chat-history .chat-origin')).toHaveText(['From a routine · <b>Brief</b> · ', 'From a routine · ']);
  await expect(page.locator('#chat-history .chat-origin b')).toHaveCount(0);

  // ADR 0313 amendment: a run that had nothing to report says so in one line; its marker never shows, also not while
  // it streams in. The same text in the member's own turn is shown as written.
  await page.evaluate(() => {
    const run = {text: 'Check the queue', origin: 'schedule'};
    (window as any).view.update('quiet', [
      {...run, message: '00000000-0000-4000-8000-000000000006', outcome: 'completed', chunks: ['I will check.', '[SILENT]'], working: 1, silent: true},
      {message: '00000000-0000-4000-8000-000000000007', text: 'What ends a run quietly?', outcome: 'completed', chunks: ['[SILENT]']},
      {...run, message: '00000000-0000-4000-8000-000000000008', state: 'admitted', outcome: 'incomplete', chunks: ['Checked it. ', '[SIL']},
      {...run, message: '00000000-0000-4000-8000-000000000009', outcome: 'failed', chunks: ['[SILENT]'],
        failure: {code: 'action-not-completed', message: 'The requested action was not completed.'}},
      {...run, message: '00000000-0000-4000-8000-000000000010', outcome: 'unverified', chunks: ['The page explains [SILENT] here.']}], false);
  });
  const quiet = page.locator('article.chat-turn');
  await expect(quiet).toHaveCount(5);
  await expect(quiet.nth(4)).toContainText('The page explains [SILENT] here.');
  await expect(quiet.nth(3)).toContainText('The requested action was not completed.');
  await expect(quiet.nth(3)).not.toContainText('SILENT');
  await expect(quiet.nth(0).locator('.chat-silent-run')).toHaveText('Nothing to report.');
  await expect(quiet.nth(0)).not.toContainText('SILENT');
  await expect(quiet.nth(0).locator('.chat-listen')).toHaveCount(0);
  await expect(quiet.nth(1)).toContainText('[SILENT]');
  await expect(quiet.nth(2)).toContainText('Checked it.');
  await expect(quiet.nth(2)).not.toContainText('[SIL');
  await page.evaluate(() => {
    const run = {text: 'Check the queue', origin: 'schedule'};
    (window as any).view.update('quiet failed', [
      {...run, message: '00000000-0000-4000-8000-000000000011', outcome: 'failed', chunks: ['NO_REPLY'],
        failure: {code: 'action-not-completed', message: 'The requested action was not completed.'}},
      {...run, message: '00000000-0000-4000-8000-000000000012', outcome: 'failed', chunks: ['Read the list ['],
        failure: {code: 'action-not-completed', message: 'The requested action was not completed.'}}], false);
  });
  await expect(quiet).toHaveCount(2);
  await expect(quiet.nth(0)).not.toContainText('NO_REPLY');
  await expect(quiet.nth(1)).toContainText('Read the list [');

  // ADR 0260 section 3: text from another agent names that agent, and never reads as the member's.
  await page.evaluate(() => {
    const delivered = {chunks: ['Done.'], outcome: 'completed'};
    (window as any).view.update('two', [
      {...delivered, message: '00000000-0000-4000-8000-000000000003', text: 'What is 7 times 6?', origin: 'agent-message', agent: '<b>Mail</b>'},
      {...delivered, message: '00000000-0000-4000-8000-000000000004', text: '42.', origin: 'agent-reply', agent: 'Web'},
      {...delivered, message: '00000000-0000-4000-8000-000000000005', text: 'Thanks.'},
      // ADR 0316 section 4: so does the report of a background job, which the host wrote.
      {...delivered, message: '00000000-0000-4000-8000-000000000006', text: 'Background job 1 finished.', origin: 'job-report',
        reports: [['00000000-0000-4000-8000-000000000007', 'finished']]}], false);
  });
  await expect(page.locator('#chat-history .chat-origin')).toHaveText(['Message from <b>Mail</b> · ', 'Reply from Web · ', 'Background job report · ']);
  await expect(page.locator('#chat-history .log-row.you .log-who')).toHaveText(['<b>Mail</b>', 'Web', 'You', 'Background job']);
  await expect(page.locator('#chat-history .chat-origin b')).toHaveCount(0);
  await expect(page.locator('#chat-history .from-agent')).toHaveCount(3);
});

test('the owner names a routine in the edit form, sees a duplicate warning, and a refused name is marked (issue #235)', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.previews = []; w.saves = [];
    const routine = (spec: any, revision: number) => ({id: 'brief', prompt: spec.prompt, ...(spec.name ? {name: spec.name} : {}),
      due: '2027-03-16T13:00:00Z', every_seconds: spec.every, timezone: 'UTC', revision});
    w.routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'), {
      add: () => {}, cancel: async () => {}, pause: async () => {},
      preview: async (_c: string, _i: string, spec: any) => {
        w.previews.push(spec);
        if (spec.name.length > 60 || spec.name.includes('!')) return {saved: false, refused: 'Use one line of plain text for the name.', field: 'name'};
        return {routine: routine(spec, 2)};
      },
      edit: async (_c: string, _i: string, revision: number, spec: any) => {
        w.saves.push({revision, spec});
        return {saved: true, routine: routine(spec, revision + 1)};
      },
    });
    w.routines.update('one', [
      {id: 'brief', prompt: 'Prepare the client brief', due: '2027-03-15T13:00:00Z', every_seconds: 86400, timezone: 'UTC', revision: 2},
      {id: 'other', name: 'Morning inbox', prompt: 'Summarise the inbox', due: '2027-03-15T08:00:00Z', every_seconds: 86400, revision: 0}]);
  });
  const list = page.locator('#chat-schedule-list');
  await list.getByRole('button', {name: 'Edit routine: Prepare the client brief'}).click();
  const form = page.getByRole('form', {name: /^Edit routine/});
  const name = form.getByLabel(/^Name/);
  await expect(name).toHaveValue('');
  await expect(name).toBeFocused();
  await expect(name).toHaveAttribute('maxlength', '60');
  await name.fill('morning INBOX');
  await expect(form.locator('.routine-name-duplicate')).toHaveText('Another routine of this agent has this name.');
  await name.fill('Bad!');
  await expect(form.getByRole('alert')).toHaveText('Use one line of plain text for the name.');
  await expect(name).toHaveAttribute('aria-invalid', 'true');
  await expect(form.getByRole('button', {name: 'Save'})).toBeDisabled();
  await name.fill('  Client brief  ');
  await expect(form.locator('.routine-name-duplicate')).toHaveCount(0);
  await expect(form.getByRole('status')).toContainText('Client brief');
  await form.getByRole('button', {name: 'Save'}).click();
  await expect(form).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).saves)).toEqual([{revision: 2,
    spec: {prompt: 'Prepare the client brief', name: 'Client brief', every: 86400, due: '2027-03-15T13:00:00'}}]);
});

test('a weekday routine edits as days and a time in its zone, and fits a phone at large text (issue #201)', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  await shell(page);
  await page.evaluate(() => {
    document.documentElement.style.fontSize = '140%';
    const w = window as any;
    w.saves = [];
    w.routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'), {
      add: () => {}, cancel: async () => {},
      preview: async (_c: string, _i: string, spec: any, zone: string) => ({routine: {id: 'm', prompt: spec.prompt,
        due: '2027-03-15T13:00:00Z', every_seconds: spec.every ?? 86400, calendar: spec.calendar, timezone: zone, revision: 0}}),
      edit: async (_c: string, _i: string, revision: number, spec: any, zone: string) => {
        w.saves.push({revision, spec, zone}); return {saved: true};
      },
    });
    w.routines.update('one', [{id: 'm', prompt: 'Morning note', due: '2027-03-15T13:00:00Z', every_seconds: 86400,
      timezone: 'America/New_York', revision: 0,
      calendar: {weekdays: [0, 1, 2, 3, 4], start_local: '09:00', end_local: '09:00', timezone: 'America/New_York'}}]);
  });
  await page.getByRole('button', {name: 'Edit routine: Morning note'}).click();
  const form = page.getByRole('form', {name: /^Edit routine/});
  await expect(form.getByLabel('Runs')).toHaveValue('days');
  await expect(form.getByLabel('Fri')).toBeChecked();
  await expect(form.getByLabel('Sat')).not.toBeChecked();
  await form.getByLabel('Sat').check();
  await form.getByLabel('At', {exact: true}).fill('08:30');
  await form.getByLabel('Time zone').selectOption('Europe/London');
  await expect(form.getByRole('status')).toContainText('(Europe/London)');
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
  await form.getByRole('button', {name: 'Save'}).click();
  expect(await page.evaluate(() => (window as any).saves)).toEqual([{revision: 0, zone: 'Europe/London',
    spec: {prompt: 'Morning note', name: '', calendar: {weekdays: [0, 1, 2, 3, 4, 5], start_local: '08:30', end_local: '08:30',
      timezone: 'Europe/London'}}}]);
});

test('a routine says that a stopped run waits for Continue and offers no continuation limits (ADR 0131, #305)', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const routines = (window as any).PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'),
      {add: () => {}, cancel: async () => {}});
    routines.update('one', [{id: 'brief', prompt: 'Prepare the client brief', due: '2027-03-15T13:00:00Z'}]);
  });
  await page.locator('#chat-schedule-list summary').click();
  await expect(page.locator('#chat-schedule-list .routine-paused-note')).toHaveText(
    'If a run stops at its time or step limit, you get an alert. Open the conversation and press Continue to finish it.');
  await expect(page.getByLabel('Automatic continuations')).toHaveCount(0);
  await expect(page.getByLabel('Continuation time cap')).toHaveCount(0);
});

test('a weekday business-hours routine shows its actual local recurrence', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    const routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'),
      {add: () => {}, cancel: async () => {}});
    routines.update('one', [{id: 'business-hours', prompt: 'Regenerate the report',
      due: '2027-03-15T13:00:00Z', every_seconds: 3600, timezone: 'America/New_York',
      calendar: {weekdays: [0, 1, 2, 3, 4], start_local: '09:00', end_local: '17:00',
        timezone: 'America/New_York'}}]);
  });
  await expect(page.locator('#chat-schedule-list .muted')).toContainText(/Mon–Fri.*every hour.*America\/New_York/);
});

test('a weekday routine at one time reads as that time, not a window', async ({page}) => {
  // GUI sweep 2026-10-11: "Every weekday at 9:00" read "Mon–Fri, 9:00 AM–9:05 AM, every hour".
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    const routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'),
      {add: () => {}, cancel: async () => {}});
    routines.update('one', [{id: 'morning', prompt: 'Say good morning',
      due: '2027-03-15T13:00:00Z', every_seconds: 3600, timezone: 'America/New_York',
      calendar: {weekdays: [0, 1, 2, 3, 4], start_local: '09:00', end_local: '09:05',
        timezone: 'America/New_York'}}]);
  });
  const text = page.locator('#chat-schedule-list .muted');
  await expect(text).toContainText(/Mon–Fri at 9:00\sAM \(America\/New_York\)/);
  await expect(text).not.toContainText('every hour');
});

test('late routine reads cannot replace the newly opened conversation list', async ({page}) => {
  await shell(page);
  const a = '20000000-0000-4000-8000-000000000001', b = '20000000-0000-4000-8000-000000000002';
  const bot = '30000000-0000-4000-8000-000000000001';
  let current = a;
  let releaseOld: (() => void) | undefined;
  // ADR 0316 section 3: the agent's background jobs are above its routines, and only when it has some.
  const job = {id: 'job-b', state: 'running', stopping: false, outcome: null, detail: null, created: Date.now() / 1000 - 125,
    ended: null as number | null, run_seconds: 1800, task: 'Sort the archive <img src=x>\nby year', step: {name: 'read_file', text: '{"path":"/w/a.log"}'},
    usage: {models: ['Ours'], estimated_micro_usd: 42000 as number | null, unpriced: false}};
  let jobs: unknown[] = [{...job, id: 'job-c', task: null, usage: null, step: null, state: 'failed', ended: job.created + 5, detail: 'It reached its limit.'}];
  const stops: unknown[] = [];
  let jobReads = 0, refuseJobs = false;
  // ADR 0316 section 8: the goal that the agent proposed on this turn, and what the member decides.
  const goalId = '40000000-0000-4000-8000-000000000001';
  let goal: Record<string, unknown> | null = null;
  const decisions: Record<string, unknown>[] = [];
  let jobModel = 'free';
  await page.route('https://chat.test/account/model/api/**', route => route.fulfill({json: {bot, current: 'paid', default: 'paid', choice: '',
    choice_dropped: false, job_choice: jobModel, choices: [{key: 'paid', label: 'Ours', rates: {input: 2_000_000, output: 10_000_000}},
      {key: 'free', label: 'Theirs', rates: null}]}}));
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1), body = route.request().postDataJSON();
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'conversations') result = [{conversation: current, bot, turns: 1, updated: null, title: ''}];
    if (action === 'active') result = [{conversation: current, bot}];
    if (action === 'conversation_bot') result = {bot, name: 'Assistant'};
    // The resume token lets a conversation that opens again show its cached turns and routines.
    if (action === 'history_page') return route.fulfill({headers: {'X-Chat-Resume': 'resume-' + body.conversation},
      json: {turns: [body.conversation === a ? turn(1) : {...turn(2), actions: [{type: 'tool_result', name: 'goal', sequence: 1,
        text: JSON.stringify({status: 'proposed', goal: goalId, note: 'n'})}]}], next_before: null}});
    if (action === 'stream_page') return route.fulfill({status: 503});
    if (action === 'schedules') {
      if (body.conversation === a) await new Promise<void>(resolve => {releaseOld = resolve;});
      result = [{id: body.conversation, prompt: body.conversation === a ? 'Old routine' : 'Current routine', due: '2026-09-21T20:00:00Z', every_seconds: 300}];
    }
    if (action === 'jobs') jobReads += 1;
    if (action === 'jobs' && refuseJobs) return route.fulfill({status: 503});
    if (action === 'jobs') result = body.conversation === a ? [{...job, id: 'job-a', task: 'Old job'}] : jobs;
    if (action === 'job_stop') { stops.push(body); jobs = [{...job, stopping: true}]; result = {stopping: true}; }
    if (action === 'goal') result = body.conversation === a ? null : goal;
    if (action === 'goal_decide') {
      decisions.push(body);
      result = {changed: body.decision !== 'decline' || goal?.state === 'proposed'};
      if (body.decision !== 'decline') goal = body.decision === 'clear' ? null : {...goal, state: 'active', runs: 1, running: true};
    }
    await route.fulfill({json: result});
  });
  await page.clock.install();
  await page.addScriptTag({content: harness('chat.js')});
  await expect.poll(() => !!releaseOld).toBe(true);
  await expect(page.locator('#chat-job-list summary')).toHaveText('Old job');
  current = b;
  await page.evaluate(id => {location.hash = 'conversation=' + id;}, b);
  await expect(page.locator('#chat-schedule-list summary')).toHaveText('Current routine');
  const oldResponse = page.waitForResponse(response => response.url().endsWith('/schedules') && response.request().postDataJSON().conversation === a);
  releaseOld!(); await oldResponse;
  await expect(page.locator('#chat-schedule-list summary')).toHaveText('Current routine');
  await expect(page.getByText('Old routine', {exact: true})).toHaveCount(0);
  const list = page.locator('#chat-job-list');
  await expect(list.locator('summary')).toHaveText('Background job');
  await expect(list).toContainText('Failed');
  await expect(list).toContainText('It reached its limit.');
  await expect(list.getByRole('button')).toHaveCount(0);
  // An ended job is not read again; a job that runs is, until it ends. A routine read brings the new job.
  jobs = [job];
  current = a;
  await page.evaluate(id => {location.hash = 'conversation=' + id;}, a);
  await expect(list.locator('summary')).toHaveText('Old job');
  current = b;
  await page.evaluate(id => {location.hash = 'conversation=' + id;}, b);
  await expect(list.locator('summary')).toHaveText('Sort the archive <img src=x>');
  await expect(list.locator('.routine-when')).toHaveText(/^Running · 2 min \d+ s of 30 min$/);
  await expect(list.locator('.routine-line')).toHaveText(['Ours · $0.04', 'Last step: Reading a file · /w/a.log']);
  jobs = [{...job, usage: {models: ['Ours'], estimated_micro_usd: null, unpriced: true}}];
  await page.clock.fastForward(5000);
  await expect(list.locator('.routine-line').first()).toHaveText('Ours · cost not metered');
  await list.getByRole('button', {name: 'Stop background job: Sort the archive <img src=x>'}).click();
  await page.getByRole('button', {name: 'Keep running'}).click();
  expect(stops).toEqual([]);
  await list.getByRole('button', {name: /^Stop background job:/}).click();
  await page.getByRole('button', {name: 'Stop job', exact: true}).click();
  await expect(list.locator('.routine-when')).toHaveText(/^Stopping… · /);
  expect(stops).toEqual([{conversation: b, job: 'job-b'}]);
  await expect(list.getByRole('button')).toHaveCount(0);
  jobs = [{...job, state: 'stopped', outcome: 'canceled-by-member', ended: job.created + 130}];
  await page.clock.fastForward(5000);
  await expect(list.locator('.routine-when')).toHaveText(/^Stopped by you .* · 2 min 10 s$/);
  jobs = [];
  current = a;
  await page.evaluate(id => {location.hash = 'conversation=' + id;}, a);
  await expect(list.locator('summary')).toHaveText('Old job');
  current = b;
  await page.evaluate(id => {location.hash = 'conversation=' + id;}, b);
  await expect(page.getByRole('heading', {name: 'Background jobs'})).toHaveCount(0);
  // Another conversation of the agent starts a job: the open panel finds it, also after a read that failed, and a
  // panel that was closed finds it when it opens. A closed panel reads nothing.
  jobs = [job]; refuseJobs = true;
  const before = jobReads;
  // The page sets its next read after it handles the last answer, so the clock moves until each read.
  await expect(async () => {
    await page.clock.fastForward(15000);
    await expect.poll(() => jobReads, {timeout: 250}).toBeGreaterThan(before);
  }).toPass({timeout: 5000});
  refuseJobs = false;
  await expect(async () => {
    await page.clock.fastForward(15000);
    await expect(list.locator('summary')).toHaveText('Sort the archive <img src=x>', {timeout: 250});
  }).toPass({timeout: 5000});
  const show = (shown: boolean) => page.evaluate(value => {
    document.getElementById('chat-job-root')!.style.display = value ? '' : 'none';
    // The observer reports after the next frame.
    return new Promise<void>(done => new IntersectionObserver((_, own) => { own.disconnect(); done(); }).observe(document.body));
  }, shown);
  await show(false);
  await expect(list).toBeHidden();
  const reads = jobReads;
  jobs = [{...job, id: 'job-d', task: 'New job'}];
  await page.clock.fastForward(30000);
  expect(jobReads).toBe(reads);
  await show(true);
  await expect(list.locator('summary')).toHaveText('New job');
  // ADR 0316 section 8: a proposed goal shows on its turn and in the panel, and runs only after the member starts it.
  const card = page.locator('.goal-card'), panel = page.locator('#chat-goal');
  await page.addStyleTag({content: script('home.css')});
  await expect(card.or(panel)).toHaveCount(0);
  goal = {id: goalId, state: 'proposed', reason: null, objective: 'Move <b>each</b> page', check: 'No page uses old.css.', runs: 0,
    limits: {runs: 10, budget_micros: 5_000_000, wait_seconds: 60}, spent_micros: 0, running: false, next_run: null, ended: null, last: null};
  jobs = [];
  const again = async () => {
    for (const id of [a, b]) {
      current = id;
      await page.evaluate(value => {location.hash = 'conversation=' + value;}, id);
      await expect(page).toHaveURL(new RegExp(id));
      if (id === a) await expect(list.locator('summary')).toHaveText('Old job');
    }
  };
  await again();
  await expect(card).toContainText('Up to 10 runs · up to $5.00');
  await expect(card).toContainText('Done when: No page uses old.css.');
  await expect(card.locator('summary')).toHaveText('Move <b>each</b> page');
  await expect(panel).toContainText('Waiting for you to start it');
  // A budget cannot stop a goal on a model with no price, and the goal runs on the model of the background jobs.
  const warning = 'so the budget will not stop it. It stops after 10 runs.';
  await expect(card).toContainText(warning);
  await expect(panel).toContainText(warning);
  jobModel = 'paid';
  await page.clock.fastForward(61_000);
  await expect(card).not.toContainText('has no price');
  await expect(panel).not.toContainText('has no price');
  jobModel = 'free';
  await page.clock.fastForward(61_000);
  await expect(card).toContainText(warning);
  const [said, start] = await Promise.all([panel.locator('.routine-line').last(), panel.getByRole('button', {name: 'Start goal'})]
    .map(part => part.boundingBox()));
  expect(start!.x).toBeGreaterThanOrEqual(said!.x - 1);
  expect(decisions).toEqual([]);
  // Another tab started the goal: Decline on this older card asks only to decline, and the card then shows the goal.
  const proposed = goal;
  goal = {...proposed, state: 'active', runs: 1, running: true};
  await card.getByRole('button', {name: 'Decline'}).click();
  await expect(card).toContainText('Working on run 1');
  expect(decisions.splice(0)).toEqual([{conversation: b, goal: goalId, decision: 'decline'}]);
  // A jobs read that fails does not hide what the goal's read found, and external goal changes refresh the card.
  goal = proposed; refuseJobs = true;
  await page.clock.fastForward(15000);
  await expect(panel).toContainText('Waiting for you to start it');
  await expect(card).toContainText('Up to 10 runs · up to $5.00');
  await expect(card.getByRole('button', {name: 'Start goal'})).toHaveCount(1);
  refuseJobs = false;
  await again();
  await card.getByRole('button', {name: 'Start goal'}).click();
  await expect(card).toContainText('Working on run 1');
  await expect(card.getByRole('button')).toHaveCount(0);
  await expect(panel).toContainText('1 of 10 runs · up to $5.00');
  await expect(panel).not.toContainText('has no price');
  await expect(panel.getByRole('button', {name: /^Resume/})).toHaveCount(0);
  // A goal that used a limit resumes with a higher total; one at the host's highest limit can only be cleared.
  goal = {...goal!, state: 'limited', reason: 'run-limit', runs: 10, running: false, spent_micros: 1_250_000, last: 'Moved 9.'};
  await again();
  await expect(panel).toContainText('Stopped: all its runs are used');
  await expect(panel).toContainText('10 of 10 runs · $1.25 of $5.00');
  await expect(panel).toContainText('so the budget will not stop it. It stops after 20 runs.');
  await expect(panel).toContainText('Moved 9.');
  // The last result stands under the goal's text, not over it.
  const [text, last] = await Promise.all(['.prompt', 'details.routine-line'].map(name => panel.locator(name).boundingBox()));
  expect(last!.y).toBeGreaterThanOrEqual(text!.y + text!.height);
  await panel.getByRole('button', {name: /^Resume goal:/}).click();
  await expect(panel).toContainText('It can use up to 20 runs and $5.00 in total.');
  await panel.getByRole('button', {name: 'Resume goal', exact: true}).click();
  await expect(panel).toContainText('Working on run 1');
  await expect(card).toContainText('Working on run 1');
  await expect(card.getByRole('button')).toHaveCount(0);
  // A budget with too little left for one more run is used up, so a resume adds to it, at most 5 dollars.
  goal = {...goal!, state: 'limited', reason: 'budget', runs: 7, limits: {runs: 20, budget_micros: 10_000_000, wait_seconds: 60}, spent_micros: 9_200_000, running: false};
  await again();
  await expect(panel).toContainText('Stopped: its budget is used');
  await panel.getByRole('button', {name: /^Resume goal:/}).click();
  await expect(panel).toContainText('It can use up to 20 runs and $15.00 in total.');
  // A small budget grows by its own size, not by 5 dollars.
  goal = {...goal!, id: goalId + '-small', limits: {runs: 20, budget_micros: 10_000, wait_seconds: 60}, spent_micros: 9_885};
  await again();
  await panel.getByRole('button', {name: /^Resume goal:/}).click();
  await expect(panel).toContainText('It can use up to 20 runs and $0.02 in total.');
  goal = {...goal!, id: goalId};
  goal = {...goal!, limits: {runs: 20, budget_micros: 50_000_000, wait_seconds: 60}, spent_micros: 49_000_000};
  await again();
  await expect(panel).toContainText('It has used the most that one goal can use.');
  goal = {...goal!, state: 'limited', reason: 'run-limit', runs: 100, limits: {runs: 100, budget_micros: 5_000_000, wait_seconds: 60}, running: false};
  await again();
  await expect(panel).toContainText('It has used the most that one goal can use.');
  await expect(panel.getByRole('button')).toHaveCount(1);
  await panel.getByRole('button', {name: /^Clear goal:/}).click();
  await panel.getByRole('button', {name: 'Clear goal', exact: true}).click();
  await expect(panel).toHaveCount(0);
  await expect(card).toHaveCount(0);
  expect(decisions).toEqual([{conversation: b, goal: goalId, decision: 'start'},
    {conversation: b, goal: goalId, decision: 'resume', runs: 20, budget_micros: 5_000_000},
    {conversation: b, goal: goalId, decision: 'clear'}]);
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
  // Background information loaded starts on its own full-width line so expanding it does not shift it.
  const loadedDetails = page.locator('.chat-turn-footer details.chat-loaded-only');
  const loadedSummary = loadedDetails.locator('summary');
  await expect(loadedSummary).toHaveText('Background information loaded');
  const sourcesBox = await sourcesSummary.boundingBox();
  const before = await loadedSummary.boundingBox();
  expect(sourcesBox).not.toBeNull();
  expect(before).not.toBeNull();
  expect(before!.y).toBeGreaterThanOrEqual(sourcesBox!.y + sourcesBox!.height);
  await loadedSummary.click();
  await expect(loadedDetails).toHaveAttribute('open', '');
  const after = await loadedSummary.boundingBox();
  expect(after).not.toBeNull();
  expect(after!.x).toBe(before!.x);
  expect(after!.y).toBe(before!.y);
});

test('the routine + says a routine is made by asking the bot', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.added = 0;
    const routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'),
      {add: () => { w.added += 1; }, cancel: async () => {}});
    routines.update('one', []);
    w.routines = routines;
  });
  await expect(page.locator('.routine-hint')).toHaveCount(0);
  await page.locator('#add-routine').click();
  expect(await page.evaluate(() => (window as any).added)).toBe(1);
  await expect(page.locator('.routine-hint')).toHaveText('Routines are made by asking the agent. Finish the request in the message box and send it.');
  // Another conversation does not inherit the hint.
  await page.evaluate(() => (window as any).routines.update('two', []));
  await expect(page.locator('.routine-hint')).toHaveCount(0);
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
});

// The recorded steps are the oracle for the label and the earlier draft.
test('text written before the bot used its tools is kept apart from the answer', async ({page}) => {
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
  // The earlier draft is collapsed under the answer while the tool call sits above it.
  await expect(page.locator('.toolchips-header')).toHaveText('1 tool call');
  const details = page.locator('details.chat-set-aside-details');
  await expect(details).toHaveCount(1);
  await expect(page.locator('.chat-turn details')).toHaveCount(1);
  await expect(page.locator('.chat-set-aside')).toBeHidden();
  await details.locator('summary').click();
  const draft = details.getByRole('region', {name: 'Earlier draft'});
  await expect(draft.locator('.chat-set-aside-label')).toHaveText('Earlier draft, before the agent used its tools · not checked against your data');
  await expect(page.locator('.chat-set-aside .chat-answer')).toHaveClass(/unverified/);
  await expect(page.locator('.chat-set-aside .chat-answer')).toHaveText('You are signed in to GitLab as mallory.');
  // The blank lines between the draft and the answer do not show as empty lines at the top of a plain answer.
  // A tool call the model wrote as text after the answer ran nothing and is not shown.
  expect(await page.locator('.chat-answer').first().evaluate(node => node.textContent)).toBe('GitLab says you are alice.');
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

test('an earlier Example connection that Example did not confirm as revoked says how to remove it', async ({page}) => {
  // ADR 0035 amendment 2026-10-21: the history row carries the server's hint.
  await connectionsShell(page);
  await page.evaluate(()=>{
    const snapshot=JSON.parse(document.getElementById('connections-data')!.textContent!);
    const hint='Example did not confirm that access is removed. To remove it at Example, open https://accounts.example.test/connections and remove Dezk.';
    snapshot.history=[{provider:'Example',account:'old@example.test',status:'Revoked',revocation:'Revocation failed',hint,at:'2026-10-21T10:00:00Z'},
      {provider:'Example',account:'done@example.test',status:'Revoked',revocation:'Confirmed by the provider',hint:'',at:'2026-10-21T11:00:00Z'}];
    const container=document.createElement('div');document.getElementById('connections-view')!.replaceWith(container);
    (window as any).PlatformChatView.mountConnections(container,snapshot,'csrf');
  });
  await page.getByText('2 earlier connections').click();
  const rows=page.locator('#connector-history li');
  await expect(rows.nth(0)).toContainText('https://accounts.example.test/connections and remove Dezk.');
  await expect(rows.nth(1)).not.toContainText('accounts.example.test');
});

test('a connector state differs by colour and by shape in every theme', async ({page}) => {
  await connectionsShell(page);
  await page.addStyleTag({content: script('appearance.css')});
  await page.evaluate(() => {
    const rows = document.querySelectorAll<HTMLElement>('.connector:not([hidden])');
    rows[0].dataset.tone = 'warn';
    rows[1].dataset.tone = 'off';
  });
  for (const theme of ['dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast']) {
    await page.evaluate(value => {document.documentElement.dataset.theme = value;}, theme);
    const states = await page.evaluate(() => {
      const channels = (color: string) => {
        const context = document.createElement('canvas').getContext('2d', {willReadFrequently: true})!;
        context.fillStyle = color; context.fillRect(0, 0, 1, 1);
        return [...context.getImageData(0, 0, 1, 1).data].slice(0, 3);
      };
      const luminance = (color: string) => {
        const [r, g, b] = channels(color).map(value => value / 255).map(value => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4);
        return r * .2126 + g * .7152 + b * .0722;
      };
      const contrast = (a: string, b: string) => { const values = [luminance(a), luminance(b)].sort((x, y) => x - y); return (values[1] + .05) / (values[0] + .05); };
      return Object.fromEntries(['ok', 'off', 'warn'].map(tone => {
        const row = document.querySelector<HTMLElement>(`.connector[data-tone="${tone}"]:not([hidden])`)!, mark = row.querySelector<HTMLElement>('.connector-mark')!;
        const style = getComputedStyle(mark), panel = getComputedStyle(row).backgroundColor;
        return [tone, {glyph: getComputedStyle(mark, '::before').content, border: style.borderStyle, radius: style.borderRadius,
          text: contrast(getComputedStyle(row.querySelector('.connector-status')!).color, panel), mark: contrast(style.borderTopColor, panel)}];
      }));
    });
    // An account's word has the colour of its mark in the same three states.
    const accounts = await page.evaluate(() => [...document.querySelectorAll<HTMLElement>('.connection')].map(row => [
      getComputedStyle(row.querySelector('.connection-dot')!).borderTopColor, getComputedStyle(row.querySelector('.connection-state')!).color]));
    expect(accounts.length, theme).toBeGreaterThan(1);
    for (const [mark, word] of accounts) expect(word, theme).toBe(mark);
    expect(states.ok.glyph, theme).toBe('"✓"');
    expect(states.off.glyph, theme).toBe('"–"');
    expect(states.warn.glyph, theme).toBe('"!"');
    expect(states.off.border, theme).toBe('dashed');
    expect(states.ok.border, theme).toBe('solid');
    expect(states.warn.radius, theme).not.toBe(states.ok.radius);
    for (const state of Object.values(states) as {text: number; mark: number}[]) {
      expect(state.text, theme).toBeGreaterThanOrEqual(4.5);
      expect(state.mark, theme).toBeGreaterThanOrEqual(3);
    }
  }
});

test('Connections token forms preserve replacement choice and clear drafts on close at phone width', async ({page}) => {
  await page.setViewportSize({width:375,height:812});await connectionsShell(page);
  await openRow(page,'Research');
  await page.getByRole('button',{name:'Add another account',exact:true}).click();
  await page.getByLabel('Research token',{exact:true}).fill('synthetic-mcp-credential-12345');
  await page.locator('#mcp-connect-research [name=name]').fill('projects');
  await page.getByRole('combobox',{name:'Account to replace',exact:true}).selectOption('lab');
  await page.locator('#mcp-connect-research').getByRole('button',{name:'Connect account',exact:true}).click();
  expect(await page.evaluate(()=>(window as any).submissions.at(-1))).toEqual({action:'/connectors/mcp/research/connect',fields:[['csrfmiddlewaretoken','csrf'],['token','synthetic-mcp-credential-12345'],['name','projects'],['reconnect','lab']]});
  expect(await page.locator('#connectors').evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true);
  await page.locator('#mcp-connect-research').getByRole('button',{name:'Cancel',exact:true}).click();await page.getByRole('button',{name:'Add another account',exact:true}).click();
  await expect(page.getByLabel('Research token',{exact:true})).toHaveValue('');
  await page.getByLabel('Research token',{exact:true}).fill('another-synthetic-credential');
  await page.evaluate(()=>{document.getElementById('connectors')!.hidden=true;});
  await expect(page.locator('#connectors input[type=password]')).toHaveCount(0);
  await page.evaluate(()=>{document.getElementById('connectors')!.hidden=false;});
  await expect(page.getByRole('region',{name:'Public',exact:true}).locator('form')).toHaveCount(0);
  expect(await page.evaluate(()=>Object.keys(localStorage).length)).toBe(0);
  await page.evaluate(()=>window.dispatchEvent(new Event('platform-signed-out')));
  await expect(page.locator('#connections-view')).toBeEmpty();
});

const NO_MODEL = 'Your company has no model yet. An administrator can add one in Admin › Models.';

async function modelsShell(page: BrowserPage, selected = 'endpoint:abc', extra: Record<string, unknown> = {}) {
  await shell(page);
  await page.evaluate(({selected, extra}) => {
    const root = document.createElement('section'); root.id = 'settings-models-tab'; root.className = 'tab-panel';
    root.innerHTML = '<h2>Models</h2><div id="model-setup-view"></div>';
    const main = document.createElement('div'); main.className = 'admin-main'; main.append(root);
    const drawer = document.createElement('section'); drawer.id = 'settings'; drawer.className = 'drawer page';
    drawer.append(main);
    document.body.append(drawer);
    const base = {local_model: '', endpoint: '', disabled: false, warning: '', source: 'Registered models', transport: 'endpoint'};
    // ADR 0200: only the company's registered models are choices.
    (window as any).PlatformChatView.mountModelsPage(root.querySelector('#model-setup-view'), {saved: 'Saved model', savedStatus: {text: 'Team server', tone: 'warn'}, models: {selected, action: '/company/model-selection', choices: [
      {...base, id: 'endpoint:abc', label: 'Team server — Qwen', endpoint: 'abc'},
      {...base, id: 'endpoint:def', label: 'Team server — Gemma', endpoint: 'def'},
      {...base, id: 'endpoint:old', label: 'Retired key model', endpoint: 'old', disabled: true, warning: 'This model uses a retired key.'},
    ], ...extra}}, 'csrf');
    document.addEventListener('submit', event => {event.preventDefault(); const form = event.target as HTMLFormElement;
      (window as any).submitted = {action: form.getAttribute('action'), body: Object.fromEntries(new FormData(form))};});
  }, {selected, extra});
}

test('Models use one picker and post only the chosen model fields with CSRF', async ({page}) => {
  await modelsShell(page);
  const save = page.getByRole('button', {name: 'Save company default'});
  const select = page.getByRole('combobox', {name: 'Company default model'});
  await expect(save).toBeDisabled();
  await expect(page.getByRole('combobox')).toHaveCount(1);
  for (const endpoint of ['def', 'abc']) {
    await select.selectOption('endpoint:' + endpoint);
    if (endpoint === 'def') await expect(page.getByText('Not saved yet')).toBeVisible();
    await expect(page.getByText('Saved model')).toBeVisible();
    if (endpoint === 'abc') { await expect(save).toBeDisabled(); continue; }
    await save.click();
    expect(await page.evaluate(() => (window as any).submitted)).toEqual({action: '/company/model-selection',
      body: {csrfmiddlewaretoken: 'csrf', transport: 'endpoint', local_model: '', endpoint}});
  }
  await expect(select.locator('option[value="endpoint:old"]')).toBeDisabled();
  await expect(page.getByRole('status')).toHaveCount(0);
  // External platform:models-changed reloads ModelsPage from /api/bootstrap without a page reload.
  await page.route('https://chat.test/api/bootstrap', async route => {
    await route.fulfill({json: {
      shell: {models_current_label: 'Team server — Gemma', model_selection_available: true},
      snapshots: {models: {
        selected: 'endpoint:def',
        action: '/company/model-selection',
        choices: [
          {local_model: '', endpoint: 'abc', disabled: false, warning: '', source: 'Registered models', transport: 'endpoint', id: 'endpoint:abc', label: 'Team server — Qwen'},
          {local_model: '', endpoint: 'def', disabled: false, warning: '', source: 'Registered models', transport: 'endpoint', id: 'endpoint:def', label: 'Team server — Gemma'},
          {local_model: '', endpoint: 'new', disabled: false, warning: '', source: 'Registered models', transport: 'endpoint', id: 'endpoint:new', label: 'Team server — Updated'},
        ],
      }},
    }});
  });
  await page.evaluate(() => window.dispatchEvent(new Event('platform:models-changed')));
  await expect(page.locator('#model-box-default .connector-status')).toHaveText('Team server — Gemma');
  await page.locator('#model-box-default > details > summary').click();
  await expect(select).toHaveValue('endpoint:def');
  await expect(select.locator('option[value="endpoint:new"]')).toBeAttached();
});

test('Models without a company model say so and show each notice', async ({page}) => {
  // docs/editions.md: an extension may add notices to Admin › Models; the page shows each one.
  await modelsShell(page, '', {notices: [
    {setting: 'first', text: 'The first notice.'}, {setting: 'second', text: 'The second notice.'}], no_model: NO_MODEL});
  await expect(page.locator('#model-selection-none')).toHaveText(NO_MODEL);
  await expect(page.locator('.model-notice')).toHaveText(['The first notice.', 'The second notice.']);
  const select = page.getByRole('combobox', {name: 'Company default model'});
  await expect(select).toHaveValue('');
  await expect(page.getByRole('button', {name: 'Save company default'})).toBeDisabled();
  await select.selectOption('endpoint:abc');
  await page.getByRole('button', {name: 'Save company default'}).click();
  expect(await page.evaluate(() => (window as any).submitted.body)).toEqual(
    {csrfmiddlewaretoken: 'csrf', transport: 'endpoint', local_model: '', endpoint: 'abc'});
});

test('Models show a retired saved model honestly and allow recovery on a phone', async ({page}) => {
  await page.setViewportSize({width: 375, height: 812});
  await modelsShell(page, 'endpoint:old');
  await expect(page.getByRole('status')).toContainText('retired key');
  await expect(page.getByRole('button', {name: 'Save company default'})).toBeDisabled();
  await page.getByRole('combobox', {name: 'Company default model'}).selectOption('endpoint:abc');
  await page.getByRole('button', {name: 'Save company default'}).click();
  expect(await page.evaluate(() => (window as any).submitted.body)).toEqual({csrfmiddlewaretoken: 'csrf', transport: 'endpoint', local_model: '', endpoint: 'abc'});
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(await page.locator('#settings').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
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
  await page.screenshot({path: '/tmp/react-company-phone.png', fullPage: true});
});

test('Company overview does not create a People editor for a restricted role', async ({page}) => {
  await companyShell(page, false, false);
  await expect(page.locator('#overview-network')).toContainText('Policy saved Oct 15');
  await expect(page.locator('#overview-network')).not.toContainText('revision');
  await expect(page.locator('#company-people-view')).toBeEmpty();
});

// ADR 0080 amendment 2026-10-24: the company web search card.
const webSearch = {available: true, configured: false, provider: 'brave', provider_label: 'Brave Search', enabled: false, audience: 'everyone',
  audience_names: [], daily_cap: 500, daily_cap_max: 10000, has_key: false, key_added_at: null, control_on: true, network_open: true,
  notice: 'Web search sends each query to Brave. The query and the results are kept in the conversation and, for 24 hours, in the connector call log.',
  actions: {save: '/connector/web-search', key: '/connector/web-search/key', remove: '/connector/web-search/key/remove', test: '/connector/web-search/key/test'}};

async function searchFields(request: BrowserRequest) {
  const fields = await new Response(request.postData() ?? '', {headers: {'Content-Type': request.headers()['content-type']}}).formData();
  return [...fields.entries()].sort(([a], [b]) => a.localeCompare(b));
}

test('The web search card saves a key without showing it and says what else is needed', async ({page}) => {
  await page.setViewportSize({width: 375, height: 812});
  const writes: BrowserRequest[] = [];
  page.on('request', request => {if (request.url().includes('/connector/web-search')) writes.push(request);});
  await catalogShell(page, null, [data => ({result: {label: 'web-search', ok: true, text: 'Brave Search key verified and saved. Web search is on.'},
    catalog: {...data, web_search: {...data.web_search, configured: true, enabled: true, has_key: true, audience: ['eng'], audience_names: ['Engineering'], daily_cap: 12}}})], {}, true, webSearch);
  const card = page.locator('#web-search-card');
  await expect(card).toContainText('Web search sends each query to Brave.');
  await expect(card.locator('.connector-status')).toContainText('Needs a valid key');
  await expect(card.getByRole('checkbox', {name: 'Web search on', exact: true})).toBeChecked();
  await expect(card.getByRole('button', {name: 'Test saved key', exact: true})).toHaveCount(0);
  await expect(card).toContainText("up to two requests from today's searches");
  const field = card.getByLabel('Brave Search API key');
  await expect(field).toHaveAttribute('type', 'password');
  await expect(field).toBeEnabled();
  await card.getByLabel('Selected groups', {exact: true}).check();
  await card.getByLabel('Engineering', {exact: true}).check();
  await card.getByLabel('Most searches a day for the whole company').fill('12');
  await field.fill('BSA-secret-key-123');
  await card.getByRole('button', {name: 'Test and save web search', exact: true}).click();
  await expect(card.locator('.catalog-result.is-ok')).toHaveText('Brave Search key verified and saved. Web search is on.');
  expect(writes).toHaveLength(1);
  expect(writes[0].url()).toBe('https://chat.test/connector/web-search/key');
  expect(await searchFields(writes[0])).toEqual([
    ['api_key', 'BSA-secret-key-123'], ['audience', 'teams'], ['csrfmiddlewaretoken', 'csrf'],
    ['daily_cap', '12'], ['enabled', 'on'], ['provider', 'brave'], ['teams', 'eng'],
  ]);
  await expect(card.getByLabel('Brave Search API key')).toHaveValue('');
  await expect(card.locator('.connector-status')).toContainText('On');
  await expect(card.getByRole('button', {name: 'Test saved key', exact: true})).toBeEnabled();
  await expect(page.locator('body')).not.toContainText('BSA-secret-key-123');
  expect(await card.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true);
  await page.screenshot({path: '/tmp/issue447-ui-web-search-phone.png', fullPage: true});
  await card.locator('.connector-status').scrollIntoViewIfNeeded();
  await page.screenshot({path: '/tmp/issue447-ui-web-search-phone-top.png', fullPage: true});
  await card.screenshot({path: '/tmp/issue447-ui-web-search-phone-card.png'});
});

test('The web search card selects Tavily, shows its setup, and keeps the Brave key state', async ({page}) => {
  const braveNotice = webSearch.notice;
  const tavilyNotice = 'Web search sends each query to Tavily. The query and the results are kept in the conversation and, for 24 hours, in the connector call log.';
  const providers = [
    {name: 'brave', label: 'Brave Search', available: true, has_key: true, notice: braveNotice,
      help: 'Create a Brave Search API key in the Brave Search API dashboard. Paste that key here.'},
    {name: 'tavily', label: 'Tavily', available: true, has_key: false, notice: tavilyNotice,
      help: 'Create a Tavily API key at https://app.tavily.com/home. Paste that key here. Keyless Tavily access is not used.'},
    {name: 'dezk', label: 'Dezk Managed AI', available: true, has_key: false, managed_key: true, manage_tab: 'models', manage_tab_label: 'Manage in Models',
      notice: 'Web search sends each query through Dezk Managed AI.',
      help: 'Managed automatically by Dezk Managed AI. No separate search API key is needed.'},
    {name: 'searxng', label: 'SearXNG', available: true, has_key: false, keyless: true,
      notice: "Web search sends each query to this install's SearXNG instance.",
      help: 'Your operator runs this SearXNG instance for the install. It needs no key.'}];
  let keyPost = '';
  const withTavilyKey = (data: {web_search: {providers: {name: string}[]}}) => ({...data, web_search: {...data.web_search, provider: 'tavily', provider_label: 'Tavily',
    providers: data.web_search.providers.map(item => item.name === 'tavily' ? {...item, has_key: true} : item)}});
  await catalogShell(page, null, [
    data => ({result: {label: 'web-search', ok: true, action: '', text: 'Saved the web search key. It is stored securely and never shown again.'}, catalog: withTavilyKey(data)}),
  ], {}, true, {...webSearch, configured: true, enabled: true, has_key: true, providers, unavailable: [{name: 'exa', label: 'Exa', available: false, reason: 'No qualified HTTP adapter.'}]});
  page.on('request', request => {
    if (request.url().endsWith('/connector/web-search/key')) keyPost = request.postData() ?? '';
  });
  const card = page.locator('#web-search-card');
  await expect(card.locator('#web-search-notice')).toContainText('Web search sends each query to Brave.');
  await expect(card.locator('#web-search-setup')).toContainText('Brave Search API dashboard');
  await expect(card.getByRole('button', {name: 'Test saved key', exact: true})).toBeVisible();
  await card.getByLabel('Brave Search API key').fill('BRAVE-DRAFT-MUST-NOT-REACH-TAVILY');
  await card.getByRole('combobox', {name: 'Search provider', exact: true}).selectOption('tavily');
  await expect(card.getByLabel('Tavily API key')).toHaveValue('');
  await expect(card.locator('.connector-status')).toContainText('On · Brave Search');
  await expect(card.locator('#web-search-notice')).toHaveText(tavilyNotice);
  await expect(card.locator('#web-search-setup')).toContainText('https://app.tavily.com/home');
  await expect(card.locator('#web-search-setup')).toContainText('Keyless Tavily access is not used.');
  await expect(card.getByRole('button', {name: 'Test saved key', exact: true})).toHaveCount(0);
  await expect(card.getByRole('checkbox', {name: 'Web search on', exact: true})).toBeChecked();
  await expect(card.getByRole('list', {name: 'Unavailable search providers'})).toContainText('Exa is not available.');
  await card.getByLabel('Tavily API key').fill('tvly-secret-key-123');
  await card.getByRole('button', {name: 'Test and save web search', exact: true}).click();
  await expect(card.getByLabel('Tavily API key')).toHaveValue('');
  await expect(page.locator('body')).not.toContainText('tvly-secret-key-123');
  expect(keyPost).toContain('name="provider"');
  expect(keyPost).toContain('tavily');
  expect(keyPost).toContain('tvly-secret-key-123');
  expect(keyPost).not.toContain('BRAVE-DRAFT-MUST-NOT-REACH-TAVILY');
  await card.getByRole('combobox', {name: 'Search provider', exact: true}).selectOption('brave');
  await expect(card.getByRole('button', {name: 'Test saved key', exact: true})).toBeVisible();
  await expect(card.locator('.connector-status')).toContainText('On · Tavily');
  await expect(card.locator('#web-search-notice')).toContainText('Web search sends each query to Brave.');
  // SearXNG is the install's instance; it has no key field, no key removal, and a test of the instance.
  await card.getByRole('combobox', {name: 'Search provider', exact: true}).selectOption('searxng');
  await expect(card.getByLabel('SearXNG API key')).toHaveCount(0);
  await expect(card.getByRole('button', {name: 'Test the instance', exact: true})).toBeVisible();
  await expect(card.getByRole('button', {name: 'Remove key', exact: true})).toHaveCount(0);
  await expect(card.locator('#web-search-setup')).toContainText('It needs no key.');
  // Dezk Managed AI hides the search API key field and points admins to the single Managed AI setup.
  await card.getByRole('combobox', {name: 'Search provider', exact: true}).selectOption('dezk');
  await expect(card.locator('#web-search-api-key')).toHaveCount(0);
  await expect(card.locator('#web-search-managed-status')).toContainText('Dezk Managed AI is not set up yet.');
  await expect(card.locator('#web-search-managed-status').getByRole('button', {name: 'Set up Dezk Managed AI'})).toBeVisible();
  // An external catalog refresh updates saved provider, status, enabled flag, notice, and daily cap.
  const customNotice = 'Web search uses Company Search Proxy.';
  await page.route('https://chat.test/catalog-refresh', async route => {
    const current = await page.evaluate(() => JSON.parse(document.getElementById('connector-catalog-data')!.textContent!));
    await route.fulfill({json: {
      ...current,
      web_search: {
        ...current.web_search,
        provider: 'brave',
        provider_label: 'Company Search Proxy',
        enabled: true,
        daily_cap: 42,
        notice: customNotice,
        providers: providers.map(item => item.name === 'brave'
          ? {...item, label: 'Company Search Proxy', notice: customNotice, help: 'Managed externally.'}
          : item),
      },
    }});
  });
  await page.evaluate(() => window.dispatchEvent(new Event('platform:connector-changed')));
  await expect(card.locator('.connector-status')).toHaveText('On · Company Search Proxy');
  await card.locator('details').evaluate((details: HTMLDetailsElement) => { details.open = true; });
  await expect(card.getByRole('combobox', {name: 'Search provider', exact: true})).toHaveValue('brave');
  await expect(card.locator('#web-search-notice')).toHaveText(customNotice);
  await expect(card.getByRole('checkbox', {name: 'Web search on', exact: true})).toBeChecked();
  await expect(card.getByLabel('Most searches a day for the whole company')).toHaveValue('42');
});

test('Web search Off blocks keys and a refused On save retains drafts and the old configuration', async ({page}) => {
  const writes: BrowserRequest[] = [];
  page.on('request', request => {if (request.url().includes('/connector/web-search')) writes.push(request);});
  await catalogShell(page, null, [
    data => ({result: {label: 'web-search', ok: false, text: 'The provider refused this key. The previous key and settings were kept.'}, catalog: data}),
    data => ({result: {label: 'web-search', ok: false, text: 'The settings changed elsewhere. Review them before saving again.'}, catalog: {...data, web_search: {...data.web_search, enabled: true}}}),
    data => ({result: {label: 'web-search', ok: true, text: 'Saved web search: off.'}, catalog: {...data, web_search: {...data.web_search, daily_cap: 17}}}),
  ], {}, true, {...webSearch, configured: true, has_key: true, audience: ['eng'], audience_names: ['Engineering'], daily_cap: 9});
  const card = page.locator('#web-search-card'), on = card.getByRole('checkbox', {name: 'Web search on', exact: true});
  const field = card.getByLabel('Brave Search API key');
  await expect(on).not.toBeChecked();
  await expect(field).toBeDisabled();
  await expect(card.getByRole('button', {name: 'Test saved key', exact: true})).toBeDisabled();
  expect(writes).toHaveLength(0);
  await on.check();
  await field.fill('BSA-rejected-key-123');
  await card.getByLabel('Most searches a day for the whole company').fill('17');
  await card.getByRole('button', {name: 'Test and save web search', exact: true}).click();
  await expect(card.locator('.catalog-result.is-failed')).toContainText('previous key and settings were kept');
  await expect(field).toHaveValue('BSA-rejected-key-123');
  await expect(on).toBeChecked();
  await expect(card.locator('.connector-status')).toContainText('Off');
  await expect(card.getByLabel('Engineering', {exact: true})).toBeChecked();
  await expect(card.getByLabel('Most searches a day for the whole company')).toHaveValue('17');
  await on.uncheck();
  await card.getByRole('button', {name: 'Save web search', exact: true}).click();
  await expect(card.locator('.catalog-result.is-failed')).toContainText('settings changed elsewhere');
  await expect(on).not.toBeChecked();
  await expect(field).toBeDisabled();
  await expect(card.locator('.connector-status')).toContainText('On · Brave Search');
  await card.getByRole('button', {name: 'Save web search', exact: true}).click();
  await expect(card.locator('.catalog-result.is-ok')).toHaveText('Saved web search: off.');
  expect(writes).toHaveLength(3);
  expect(writes[1].url()).toBe('https://chat.test/connector/web-search');
  expect(await searchFields(writes[1])).toEqual([
    ['audience', 'teams'], ['csrfmiddlewaretoken', 'csrf'], ['daily_cap', '17'], ['provider', 'brave'], ['teams', 'eng'],
  ]);
  await expect(field).toBeDisabled();
  await page.route('https://chat.test/connector/web-search', route => route.abort('failed'));
  await card.getByRole('button', {name: 'Save web search', exact: true}).click();
  await expect(card.locator('.catalog-result.is-failed')).toContainText('The request did not complete');
});

test('Web search saved-key testing excludes unsaved fields and locks the card during the request', async ({page}) => {
  const providers = [{name: 'brave', label: 'Brave Search', available: true, has_key: true}, {name: 'tavily', label: 'Tavily', available: true, has_key: true}];
  await catalogShell(page, null, [], {}, true, {...webSearch, configured: true, has_key: true, providers});
  let release!: () => void;
  const gate = new Promise<void>(resolve => release = resolve);
  const requests: BrowserRequest[] = [];
  await page.route('https://chat.test/connector/web-search/key/test', async route => {
    requests.push(route.request());
    await gate;
    const data = await page.evaluate(() => JSON.parse(document.getElementById('connector-catalog-data')!.textContent!));
    await route.fulfill({json: {result: {label: 'web-search', ok: true, text: 'The saved key was verified. Settings were not changed.'}, catalog: data}});
  });
  const card = page.locator('#web-search-card'), on = card.getByRole('checkbox', {name: 'Web search on', exact: true});
  try {
    await on.check();
    await card.getByLabel('Brave Search API key').fill('UNSAVED-SECRET-123');
    await card.getByLabel('Most searches a day for the whole company').fill('0');
    await card.getByRole('button', {name: 'Test saved key', exact: true}).click();
    await expect.poll(() => requests.length).toBe(1);
    expect(await searchFields(requests[0])).toEqual([['csrfmiddlewaretoken', 'csrf'], ['enabled', 'on'], ['provider', 'brave']]);
    for (const control of [on, card.getByLabel('Brave Search API key'), card.getByRole('combobox', {name: 'Search provider', exact: true}),
      card.getByLabel('Most searches a day for the whole company'), card.getByRole('button', {name: 'Remove key', exact: true})]) await expect(control).toBeDisabled();
    release();
    await expect(card.locator('.catalog-result.is-ok')).toContainText('Settings were not changed');
    await expect(card.getByLabel('Brave Search API key')).toHaveValue('UNSAVED-SECRET-123');
    await expect(card.getByLabel('Most searches a day for the whole company')).toHaveValue('0');
    await expect(on).toBeChecked();
    await expect(card.locator('.connector-status')).toContainText('Off');
    expect(requests).toHaveLength(1);
    await expect(page.locator('body')).not.toContainText('UNSAVED-SECRET-123');
    await card.getByLabel('Brave Search API key').fill('');
    await card.getByLabel('Most searches a day for the whole company').fill('13');
    await page.route('https://chat.test/connector/web-search', async route => {
      const data = await page.evaluate(() => JSON.parse(document.getElementById('connector-catalog-data')!.textContent!));
      await route.fulfill({json: {result: {label: 'web-search', ok: true, text: 'The saved key was verified. Web search is on.'},
        catalog: {...data, web_search: {...data.web_search, enabled: true, daily_cap: 13}}}});
    });
    const saved = page.waitForRequest(request => request.url().endsWith('/connector/web-search'));
    await card.getByRole('button', {name: 'Test and save web search', exact: true}).click();
    expect(await searchFields(await saved)).toEqual([
      ['audience', 'everyone'], ['csrfmiddlewaretoken', 'csrf'], ['daily_cap', '13'], ['enabled', 'on'], ['provider', 'brave'],
    ]);
    await expect(card.locator('.catalog-result.is-ok')).toContainText('Web search is on');
    await expect(card.locator('.connector-status')).toContainText('On');
    expect(requests).toHaveLength(1);
  } finally {release();}
});

test('Without web search in the deployment the Connectors page shows no web search card', async ({page}) => {
  await catalogShell(page);
  await expect(page.locator('#connector-endpoint-docs')).toBeVisible();
  await expect(page.locator('#web-search-card')).toHaveCount(0);
});

test('Connector origin help explains private HTTP without a public-only refusal', async ({page}) => {
  await catalogShell(page);
  await page.getByRole('button', {name: 'Edit docs'}).click();
  const form = page.locator('#connector-form');
  await expect(form.locator('#connector-origin-help')).toContainText('HTTP if you select the private address option and pin its addresses');
  await form.getByText('Advanced connection settings', {exact: true}).click();
  const privateServer = form.getByRole('checkbox', {name: 'Server on a private company address'});
  await privateServer.check();
  await form.getByLabel('Server origin', {exact: true}).fill('http://git.example.test:18090');
  await form.getByLabel('Pinned addresses (comma-separated)').fill('10.20.27.33');
  await expect(form).toContainText('credentials and results travel unencrypted');
  await expect(form).not.toContainText('Private and local destinations are refused');
  await form.getByRole('button', {name: 'Save connector'}).click();
  const fields = new Map((await page.evaluate(() => (window as any).submitted)).fields);
  expect(fields.get('origin')).toBe('http://git.example.test:18090');
  expect(fields.get('allow_private')).toBe('on');
});

test('Connector private settings say when the deployment allows only public HTTPS', async ({page}) => {
  await catalogShell(page, null, [], {}, false);
  await page.getByRole('button', {name: 'Edit docs'}).click();
  let form = page.locator('#connector-form');
  await form.getByText('Advanced connection settings', {exact: true}).click();
  await expect(form.getByRole('checkbox', {name: 'Server on a private company address'})).toHaveCount(0);
  await expect(form).toContainText('Servers on private addresses are not available on this deployment');
  await expect(form.locator('#connector-origin-help')).not.toContainText('you can use HTTP');
  // An existing connector with allow_private saved keeps the checkbox so an admin can uncheck it.
  await catalogShell(page, null, [], {form: {allow_private: true, addresses: '10.20.27.33'}}, false);
  await page.getByRole('button', {name: 'Edit docs'}).click();
  form = page.locator('#connector-form');
  await form.getByText('Advanced connection settings', {exact: true}).click();
  const privateServer = form.getByRole('checkbox', {name: 'Server on a private company address'});
  await expect(privateServer).toBeVisible();
  await expect(privateServer).toBeChecked();
  await privateServer.uncheck();
  await form.getByLabel('Pinned addresses (comma-separated)').fill('');
  await form.getByRole('button', {name: 'Save connector'}).click();
  const fields = new Map((await page.evaluate(() => (window as any).submitted)).fields);
  expect(fields.get('allow_private')).toBeUndefined();
  expect(fields.get('addresses')).toBe('');
});

test('A connector action applies its answer in place without reloading or scrolling', async ({page}) => {
  await catalogShell(page, null, [data => ({result: {label: 'docs', ok: true, action: 'test', text: 'Test of docs: Reachable.'},
    catalog: {...data, rows: data.rows.map((row: any) => row.label === 'docs' ? {...row, test_text: 'Reachable: the server opened a session.', test_outcome: 'reachable'} : row)}})]);
  await page.evaluate(() => { (window as any).marker = true; });
  const docs = page.locator('#connector-endpoint-docs');
  await docs.getByRole('button', {name: 'Test connection'}).click();
  await expect(docs.locator('.catalog-test')).toContainText('Last test: Reachable: the server opened a session.');
  await expect(docs.locator('.catalog-test')).toHaveClass(/is-ok/);
  await expect(docs.getByRole('button', {name: 'Test connection'})).toBeEnabled();
  expect(await page.evaluate(() => (window as any).marker)).toBe(true);  // the page was not reloaded
});

test('A failed request is named on the card and the buttons come back', async ({page}) => {
  await catalogShell(page);
  await page.route(/https:\/\/chat\.test\/connector\//, route => route.fulfill({status: 502, body: 'bad gateway'}));
  const docs = page.locator('#connector-endpoint-docs');
  await docs.getByRole('button', {name: 'Discover tools again'}).click();
  await expect(docs.locator('.catalog-result.is-failed')).toContainText('The request did not complete (the server answered 502)');
  await expect(docs.getByRole('button', {name: 'Discover tools again'})).toBeEnabled();
});

test('Editing a connector replaces its card in place, and a refused save stays in the editor', async ({page}) => {
  await catalogShell(page, null, [data => ({result: {label: 'docs', ok: false, action: '', text: 'The endpoint path is not valid.'}, catalog: data})]);
  await page.getByRole('button', {name: 'Edit docs'}).click();
  const docs = page.locator('#connector-endpoint-docs');
  await expect(docs.locator('#connector-form')).toBeVisible();
  await expect(page.locator('#connector-form')).toHaveCount(1);
  await expect(page.locator('#connector-rows > section#connector-endpoint-docs')).toHaveCount(1);
  await expect(docs.getByRole('button', {name: 'Edit docs'})).toHaveCount(0);
  await docs.getByRole('button', {name: 'Save connector'}).click();
  await expect(docs.getByRole('alert')).toHaveText('The endpoint path is not valid.');
  await expect(docs.locator('#connector-form')).toBeVisible();
  await expect(docs.locator('.catalog-result:not([role=alert])')).toHaveCount(0);
  await docs.getByRole('button', {name: 'Cancel editing'}).click();
  await expect(docs.getByRole('button', {name: 'Edit docs'})).toBeVisible();
});

test('Catalog actions say they are working and the result lands on the card that acted', async ({page}) => {
  // The page reloads after an action; its result is shown on the card that
  // submitted it, which a notice above the tabs never was (2026-09-23).
  await catalogShell(page, {label: 'off', ok: false, action: '', text: 'The server proved none of the protocol revisions.'});
  const off = page.locator('#connector-endpoint-off');
  await expect(off.locator('.catalog-result.is-failed')).toHaveText('The server proved none of the protocol revisions.');
  await expect(page.locator('#connector-endpoint-docs .catalog-result')).toHaveCount(0);
  const docs = page.locator('#connector-endpoint-docs');
  await docs.getByRole('button', {name: 'Test connection'}).click();
  await expect(docs.getByRole('button', {name: 'Testing…'})).toBeDisabled();
  await expect(docs.getByRole('button', {name: 'Discover tools again'})).toBeDisabled();
});

test('Connections show the member\'s own MCP tool budget and mark an overrun', async ({page}) => {
  await connectionsShell(page);
  // docs/editions.md: the page has one row for each server. A row that waits hidden for its own state is an
  // extension's, and the open page has none.
  await expect(page.locator('#connections-view .connector')).toHaveCount(3);
  await expect(page.locator('#connections-view .connector[hidden]')).toHaveCount(0);
  await expect(page.locator('#mcp-member-budget')).toHaveCount(0);
  await page.evaluate(() => {
    const data = document.getElementById('connections-data')!;
    const snapshot = JSON.parse(data.textContent!);
    snapshot.mcp_budget = {bytes: 300 * 1024, tools: 300, limit_bytes: 512 * 1024, limit_tools: 256};
    document.getElementById('connections-view')!.replaceChildren();
    data.textContent = JSON.stringify(snapshot);
  });
  await page.addScriptTag({content: harness('connections.js')});
  const budget = page.locator('#mcp-member-budget');
  await expect(budget).toContainText('Your agents can carry up to 300 MCP tools');
  await expect(budget).toHaveClass(/connection-slots-over/);
});

test('A test result is the card’s Last test line, not a second banner', async ({page}) => {
  await catalogShell(page, {label: 'docs', ok: true, action: 'test', text: 'Test of docs: Reachable.'});
  await expect(page.locator('#connector-endpoint-docs .catalog-result')).toHaveCount(0);
  const docs = page.locator('#connector-endpoint-docs');
  await docs.getByRole('button', {name: 'Discover tools again'}).click();
  await expect(docs.getByRole('button', {name: 'Discovering tools…'})).toBeDisabled();
});

test('Catalog edit preserves server settings and group choices; new servers start clean', async ({page}) => {
  // Both saves are refused, so the editor stays open between them.
  const refused = (data: any) => ({result: {label: 'docs', ok: false, action: '', text: 'Refused for the test.'}, catalog: data});
  await catalogShell(page, null, [refused, refused]);
  await page.getByRole('button', {name: 'Edit docs', exact: true}).click();
  await expect(page.getByLabel('Label', {exact: true})).toHaveAttribute('readonly', '');
  await expect(page.getByLabel('Server origin')).toHaveValue('https://docs.example.test');
  await expect(page.getByLabel('Endpoint path')).toHaveValue('/api/mcp');
  await expect(page.getByLabel('Engineering', {exact: true})).toBeChecked();
  await page.getByLabel('Support', {exact: true}).check();
  await page.getByRole('button', {name: 'Save connector', exact: true}).click();
  const saved = await page.evaluate(() => (window as any).submitted);
  expect(saved.action).toBe('/connector/save');
  expect(saved.fields).toEqual(expect.arrayContaining([['csrfmiddlewaretoken','csrf'],['label','docs'],['kind','mcp'],['teams','eng'],['teams','support'],['path','/api/mcp'],['addresses','192.0.2.1'],['credential_mode','per-user'],['enabled','on']]));
  await expect(page.getByRole('alert')).toHaveText('Refused for the test.');
  await page.getByLabel('Everyone in Example').check();
  await page.getByRole('button', {name: 'Save connector', exact: true}).click();
  await expect(page.getByRole('button', {name: 'Save connector', exact: true})).toBeEnabled();
  expect(await page.evaluate(() => (window as any).submitted.fields.some(([key]: string[]) => key === 'teams'))).toBe(false);
  await page.getByRole('button', {name: 'Cancel editing'}).click();
  await page.getByRole('button', {name: 'Add MCP server'}).click();
  await expect(page.getByLabel('Label', {exact: true})).toHaveValue('');
  await expect(page.getByLabel('Server origin')).toHaveValue('');
  await expect(page.getByLabel('Authentication').locator('option[value="team"]')).toBeDisabled();
  await expect(page.getByText('Allow a private origin without pinned addresses')).toHaveCount(0);
});

test('Catalog tool choices preserve effects, escape metadata and explicitly re-enable changed schemas', async ({page}) => {
  await catalogShell(page);
  const card = page.locator('#connector-endpoint-docs');
  await card.locator('summary').filter({hasText: 'Tools ·'}).click();
  await expect(card.locator('input[value="search"]')).toBeChecked();
  await expect(card.locator('input[value="changed"]')).not.toBeChecked();
  await expect(card.locator('input[value="unsafe"]')).toBeDisabled();
  await expect(card.getByText('Suspended: schema changed.', {exact: false})).toBeVisible();
  await expect(card.locator('img')).toHaveCount(0);
  await card.locator('input[value="changed"]').check();
  await card.getByRole('button', {name: 'Save enabled tools'}).click();
  const saved = await page.evaluate(() => (window as any).submitted);
  expect(saved.action).toBe('/connector/docs/operations');
  expect(saved.fields).toEqual(expect.arrayContaining([['operations','search'],['operations','changed'],['effect:search','read'],['effect:changed','write'],['csrfmiddlewaretoken','csrf'],['revision','3']]));
  expect(saved.fields).not.toContainEqual(['operations','unsafe']);
  // A change made outside the page (an approval card's Mark this tool Read) reloads the list.
  await page.route('https://chat.test/catalog-refresh', async route => {
    const data = await page.evaluate(() => JSON.parse(document.getElementById('connector-catalog-data')!.textContent!));
    const docs = data.rows[0];
    await route.fulfill({json: {...data, rows: [{...docs, revision: 4, tools: docs.tools.map((tool: any) => tool.name === 'search' ? {...tool, effect: 'write'} : tool)}, ...data.rows.slice(1)]}});
  });
  await page.evaluate(() => window.dispatchEvent(new Event('platform:connector-changed')));
  await expect(card.getByLabel('connector.docs.search: read or write')).toHaveValue('write');
  await expect(card.locator('input[name="revision"]')).toHaveValue('4');
});

test('Catalog lets an administrator mark each tool Read or Write and says the Read label is not checked', async ({page}) => {
  await catalogShell(page);
  const card = page.locator('#connector-endpoint-docs');
  await card.locator('summary').filter({hasText: 'Tools ·'}).click();
  // The page shows each tool's saved class: search was saved as Read, changed as Write.
  await expect(card.getByLabel('connector.docs.search: read or write')).toHaveValue('read');
  await expect(card.getByLabel('connector.docs.changed: read or write')).toHaveValue('write');
  await expect(card.getByLabel('connector.docs.changed: read or write').locator('option:checked')).toHaveText('Write: approval required');
  await expect(card.locator('select[name="effect:unsafe"]')).toHaveCount(0);
  await expect(card.locator('.tool-effect-help')).toContainText('The platform cannot check what a tool does');
  await expect(card.locator('.tool-effect-help')).toContainText('Each new tool starts as Write, even when the server calls it read-only');
  await expect(card.locator('.tool-effect-help')).toContainText('a saved approval they made earlier covers it');
  await expect(card.locator('.tool-effect-help')).not.toContainText('effect class');
  await card.getByLabel('connector.docs.search: read or write').selectOption('write');
  await card.getByRole('button', {name: 'Save enabled tools'}).click();
  const saved = await page.evaluate(() => (window as any).submitted);
  expect(saved.fields).toContainEqual(['effect:search', 'write']);
});

test('Catalog asks the administrator to review tools the approval change made Write', async ({page}) => {
  await catalogShell(page);
  const card = page.locator('#connector-endpoint-docs');
  const notice = card.locator('.tool-review-notice');
  await expect(notice).toContainText('1 tool changed to Write on');
  await expect(notice).toContainText('Each use now needs a member’s approval. Review them and choose Read for the ones that only read');
  await expect(notice).not.toContainText(/migration|revision|effect class/);
  await notice.getByRole('button', {name: 'Review this tool'}).click();
  await expect(card.locator('.catalog-tool-list li:not([hidden])')).toHaveCount(1);
  await expect(card.getByLabel('connector.docs.list_issues: read or write')).toBeVisible();
  await expect(card.locator('.changed-to-write')).toContainText('Changed to Write on');
  // Each tool keeps its own choice; nothing is chosen for the administrator.
  await expect(card.getByLabel('connector.docs.list_issues: read or write')).toHaveValue('write');
  await card.getByLabel('connector.docs.list_issues: read or write').selectOption('read');
  await card.getByRole('button', {name: 'Save enabled tools'}).click();
  const saved = await page.evaluate(() => (window as any).submitted);
  expect(saved.fields).toContainEqual(['effect:list_issues', 'read']);
  await card.getByRole('button', {name: 'Show all tools'}).click();
  await expect(card.locator('.catalog-tool-list li:not([hidden])')).toHaveCount(4);
});

test('Catalog hints an unmarked tool whose name reads like a read and chooses nothing', async ({page}) => {
  await catalogShell(page);
  const card = page.locator('#connector-endpoint-docs');
  await card.locator('summary').filter({hasText: 'Tools ·'}).click();
  const row = card.locator('li', {has: page.locator('input[value="list_issues"]')});
  await expect(row.locator('.tool-name-hint')).toHaveText('Looks read-only (name starts with get_/list_/search_/read_)');
  await expect(row.getByLabel('connector.docs.list_issues: read or write')).toHaveValue('write');
  await expect(card.locator('li', {has: page.locator('input[value="search"]')}).locator('.tool-name-hint')).toHaveCount(0);
});

test('Catalog Select all ticks every offerable tool and Clear unticks them', async ({page}) => {
  await catalogShell(page);
  const card = page.locator('#connector-endpoint-docs');
  await card.locator('summary').filter({hasText: 'Tools ·'}).click();
  await card.getByRole('button', {name: 'Select all'}).click();
  await expect(card.locator('input[value="search"]')).toBeChecked();
  await expect(card.locator('input[value="changed"]')).toBeChecked();
  await expect(card.locator('input[value="unsafe"]')).not.toBeChecked();
  await card.getByRole('button', {name: 'Clear'}).click();
  await expect(card.locator('input[name="operations"]:checked')).toHaveCount(0);
  await expect(card.locator('li', {has: page.locator('input[value="search"]')}).locator('.tool-access')).toHaveText('Server says read-only (not checked)');
  await expect(card.locator('li', {has: page.locator('input[value="changed"]')}).locator('.tool-access')).toHaveText('Server does not say read-only');
  await card.getByRole('button', {name: 'Select all'}).click();
  await card.getByRole('button', {name: 'Save enabled tools'}).click();
  const saved = await page.evaluate(() => (window as any).submitted);
  expect(saved.fields).toEqual(expect.arrayContaining([['operations','search'],['operations','changed']]));
  expect(saved.fields).not.toContainEqual(['operations','unsafe']);
});

test('Catalog Select Read tools only ticks the Read tools and clears the Write ones', async ({page}) => {
  await catalogShell(page);
  const card = page.locator('#connector-endpoint-docs');
  await card.locator('summary').filter({hasText: 'Tools ·'}).click();
  await card.getByRole('button', {name: 'Select all'}).click();
  await expect(card.locator('input[value="changed"]')).toBeChecked();
  await card.getByRole('button', {name: 'Select Read tools only'}).click();
  // search was saved as Read; changed is Write.
  await expect(card.locator('input[value="search"]')).toBeChecked();
  await expect(card.locator('input[value="changed"]')).not.toBeChecked();
  await expect(card.locator('input[value="unsafe"]')).not.toBeChecked();
  // A tool the administrator sets to Read counts as Read.
  await card.locator('li', {has: page.locator('input[value="changed"]')}).locator('.tool-effect').selectOption('read');
  await card.getByRole('button', {name: 'Select Read tools only'}).click();
  await expect(card.locator('input[value="changed"]')).toBeChecked();
});

test('Catalog tools filter to a compact list, and select only what is shown', async ({page}) => {
  await catalogShell(page);
  const card = page.locator('#connector-endpoint-docs');
  await card.locator('summary').filter({hasText: 'Tools ·'}).click();
  await expect(card.locator('.tool-details').first()).not.toHaveAttribute('open', '');
  await card.getByRole('button', {name: 'Clear'}).click();
  await card.getByLabel('Filter docs tools').fill('changed');
  await expect(card.locator('li', {has: page.locator('input[name="operations"][value="search"]')})).toBeHidden();
  await card.getByRole('button', {name: 'Select shown'}).click();
  await expect(card.locator('input[name="operations"][value="changed"]')).toBeChecked();
  await expect(card.locator('input[name="operations"][value="search"]')).not.toBeChecked();
});

test('Removing a connector asks for confirmation in place', async ({page}) => {
  await catalogShell(page);
  const card = page.locator('#connector-endpoint-docs');
  await card.getByRole('button', {name: 'Remove docs'}).click();
  await expect(card.getByRole('region', {name: 'Remove docs?'})).toContainText('stored token');
  await card.getByRole('button', {name: 'Cancel'}).click();
  await expect(card.getByRole('region', {name: 'Remove docs?'})).toHaveCount(0);
  await card.getByRole('button', {name: 'Remove docs'}).click();
  await card.getByRole('button', {name: 'Confirm removal'}).click();
  expect((await page.evaluate(() => (window as any).submitted)).action).toBe('/connector/docs/remove');
});

test('Catalog discovery tokens use native submission and sign-out clears unsent secrets', async ({page}) => {
  await catalogShell(page);
  const card = page.locator('#connector-endpoint-docs');
  // Discovery sits beside Test connection; its optional token folds away.
  await expect(card.locator('.catalog-connection').getByRole('button', {name: 'Test connection'})).toBeVisible();
  await expect(card.locator('.catalog-connection').getByRole('button', {name: 'Discover tools again'})).toBeVisible();
  await card.locator('summary').filter({hasText: 'Server needs a token to list its tools'}).click();
  await card.getByLabel('Token for this discovery only').fill('synthetic-discovery-token');
  await card.getByRole('button', {name: 'Discover tools again'}).click();
  expect(await page.evaluate(() => (window as any).submitted)).toEqual({action: '/connector/docs/discover', fields: [['csrfmiddlewaretoken','csrf'],['token','synthetic-discovery-token']]});
  expect(await page.evaluate(() => JSON.stringify(localStorage) + JSON.stringify(sessionStorage))).not.toContain('synthetic-discovery-token');
  const disabled = page.locator('#connector-endpoint-off');
  await openRow(page, 'off');
  await expect(card.getByRole('button', {name: 'Discover tools again'})).toBeHidden();
  await expect(disabled.getByRole('button', {name: 'Discover tools again'})).toBeDisabled();
  await page.evaluate(() => window.dispatchEvent(new Event('platform-signed-out')));
  await expect(page.locator('#connector-catalog-view')).toBeEmpty();
});

test('Catalog tests and enable actions keep their exact targets', async ({page}) => {
  await catalogShell(page);
  const off = page.locator('#connector-endpoint-off');
  await openRow(page, 'off');
  await off.getByRole('button', {name: 'Enable', exact: true}).click();
  expect(await page.evaluate(() => (window as any).submitted)).toEqual({action: '/connector/off/enable', fields: [['csrfmiddlewaretoken','csrf'],['enabled','on']]});
  const card = page.locator('#connector-endpoint-docs');
  await openRow(page, 'docs');
  // The last result and the button sit on the card itself: a test reloads the
  // page, and a result inside a collapsed section was never seen (2026-09-23).
  await expect(card.getByRole('status')).toContainText('Last test: Never tested.');
  await expect(card.getByRole('button', {name: 'Test connection'})).toBeVisible();
  await card.getByRole('button', {name: 'Test connection'}).click();
  expect(await page.evaluate(() => (window as any).submitted)).toEqual({action: '/connector/test', fields: [['csrfmiddlewaretoken','csrf'],['label','docs']]});
});

test('Catalog cards, tool schemas and group editor fit a phone', async ({page}) => {
  await page.setViewportSize({width:375,height:812});
  await catalogShell(page, null, [], {}, true, webSearch, null);
  await page.addStyleTag({content: script('appearance.css')});
  // Closed rows, as in Connections. A row that needs the administrator leads, with its reason.
  await expect(page.locator('#connector-rows details[open]')).toHaveCount(0);
  await expect(page.locator('#connector-rows .connector-group')).toHaveText(['Needs attention', 'Web search', 'Tool servers']);
  await expect(page.locator('#connector-endpoint-docs')).toHaveAttribute('data-tone', 'warn');
  await expect(page.locator('#connector-endpoint-docs .connector-status')).toHaveText('A tool schema changed · review tools');
  await expect(page.locator('#connector-endpoint-off .connector-status')).toHaveText('Disabled · Engineering');
  await expect(page.locator('#web-search-card .connector-status')).toHaveText('Needs a valid key');
  await page.screenshot({path:'/tmp/react-connectors-rows.png',fullPage:true});
  await openRow(page, 'docs');
  await page.getByLabel('Find connectors').fill('docs');
  await expect(page.locator('#connector-rows > section[id^="connector-endpoint-"]')).toHaveCount(1);
  await page.getByRole('button', {name: 'Edit docs'}).click();
  expect(await page.locator('#settings').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  await page.getByRole('button', {name: 'Cancel editing'}).click();
  await page.locator('#connector-endpoint-docs summary').filter({hasText: 'Tools ·'}).click();
  await page.screenshot({path:'/tmp/react-connectors-phone.png',fullPage:true});
});

// The ADR 0120 review step: the preview answers one finding and a token; the
// save is the same form posted again with that token.
const CONFIRM='c'.repeat(32);
const NO_COUNTS={'mode-widened':0,'new-hostname':0,'new-address':0,'private-reach':0,'platform-adjacent':0,'credentialed-reach':0,restriction:0};
async function previewRoute(page: BrowserPage, finding={class:'new-hostname',subject:'person-1',kind:'hostname',value:'new.example.com',detail:'https 443 not-granted->allowed'}) {
  await page.route('https://chat.test/network/preview', route => route.fulfill({contentType:'application/json',body:JSON.stringify({
    delta:{schema:1,findings:[finding],counts:{...NO_COUNTS,[finding.class]:1},refused:false,truncated:false},
    confirm:CONFIRM})}));
}
async function reviewAndConfirm(page: BrowserPage, scope: BrowserPage | ReturnType<BrowserPage['locator']> = page) {
  await scope.getByRole('button',{name:'Review and save'}).click();
  await expect(scope.getByText('Newly reachable hostnames · 1')).toBeVisible();
  await scope.getByRole('button',{name:'Confirm save'}).click();
}

async function networkShell(page: BrowserPage, servedMode = '', extra: Record<string, unknown> = {}, report: unknown = null) {
  await shell(page);
  await previewRoute(page);
  // Registered after the shell's catch-all so it answers first; the panel fetches on mount.
  if (report) await page.route('https://chat.test/network/observe/report',route=>route.fulfill({contentType:'application/json',body:JSON.stringify(report)}));
  await page.evaluate(([servedMode, extra]) => {
    const drawer = document.createElement('section'); drawer.className='drawer wide'; drawer.id='settings';
    drawer.innerHTML='<h2>Network</h2><div id="network-view"></div>';document.body.append(drawer);
    const data={action:'/network/save',preview:'/network/preview',observe_action:'/network/observe',observation:null,...(extra as object),
      revision:4,saved_at:'2026-09-21T12:00:00Z',mode:'defaults-plus-team',served_mode:servedMode,
      company_defaults:['*.example.com'],company_restrictions:['blocked.example.com'],company_locks:['locked.example.com'],
      team_grants:{eng:['group.example.com']},teams:[{id:'eng',name:'Engineering'}],
      company_address_grants:[{cidr:'203.0.113.0/24',protocol:'tcp',port_start:443,port_end:443}],
      company_address_restrictions:[],company_address_locks:[],
      team_address_grants:{eng:[{cidr:'192.0.2.8/32',protocol:'tcp',port_start:22,port_end:22}]},
      groups:[{name:'Engineering',members:['Alice'],connectors:['docs']}],...(extra as Record<string, unknown>)};
    const script=document.createElement('script');script.id='network-data';script.type='application/json';script.textContent=JSON.stringify(data);document.body.append(script);
    // A submit the page cancelled never leaves it; only a real one is recorded.
    document.addEventListener('submit',event=>{if(event.defaultPrevented)return;event.preventDefault();const form=event.target as HTMLFormElement;(window as any).submitted={action:form.getAttribute('action'),body:Object.fromEntries(new FormData(form))};});
  },[servedMode, extra] as const);
  await page.addScriptTag({content:harness('network.js')});
}
const OBSERVATION={state:'observing',started_at:'2026-10-01T09:00:00Z',expires_at:'2026-10-15T09:00:00Z',base_revision:4,observed_revision:5,
  delta_counts:{...NO_COUNTS,restriction:2},candidate_digest:'d'.repeat(64),observe_url:'/network/observe',enforce_url:'/network/observe/enforce',
  withdraw_url:'/network/observe/withdraw',report_url:'/network/observe/report'};

test('Network offers observe mode only for a change that removes access and posts the reviewed form to the observe action',async({page})=>{
  await networkShell(page);
  await page.getByLabel('Default policy').selectOption('team-only');
  await page.getByRole('button',{name:'Review and save'}).click();
  await expect(page.getByText('Newly reachable hostnames · 1')).toBeVisible();
  await expect(page.getByRole('button',{name:'Observe this restriction'})).toBeDisabled();
  await expect(page.getByText('Only a change that removes access can be observed.')).toBeVisible();
  await previewRoute(page,{class:'restriction',subject:'person-1',kind:'hostname',value:'blocked.example.com',detail:'https 443 allowed->restricted'});
  await page.getByRole('button',{name:'Review again'}).click();
  await expect(page.getByText('Access removed · 1')).toBeVisible();
  await expect(page.getByRole('button',{name:'Observe this restriction'})).toBeEnabled();
  await page.getByRole('button',{name:'Observe this restriction'}).click();
  const submitted=await page.evaluate(()=>(window as any).submitted);
  expect(submitted.action).toBe('/network/observe');
  expect(submitted.body.mode).toBe('team-only');
  expect(submitted.body.company_defaults).toBe('*.example.com');
  await expect(page.locator('#network-form')).toHaveAttribute('action','/network/save');
});

test('Network shows the observation with its report, overflow, and its two ends',async({page})=>{
  await networkShell(page,'',{observation:OBSERVATION},{
    candidate_digest:'d'.repeat(64),observed_revision:5,since:'2026-10-01T09:00:00Z',configured:true,unavailable:false,overflow:3,rows_total:2,
    rows:[{subject:'11111111-2222-3333-4444-555555555555',kind:'hostname',destination:'blocked.example.com',reason:'restricted',count:7,first_seen:1790000000,last_seen:1790003600},
      {subject:'11111111-2222-3333-4444-555555555555',kind:'address',destination:'203.0.113.9:443',reason:'not-granted',count:1,first_seen:1790000000,last_seen:1790000000}]});
  const panel=page.locator('#network-observation');
  await expect(panel.getByText('Trying out a restriction')).toBeVisible();
  await expect(panel.getByText('Access removed · 2')).toBeVisible();
  await expect(panel.locator('#network-observation-rows tr')).toHaveCount(2);
  await expect(panel.locator('#network-observation-rows tr').first()).toContainText('blocked.example.com');
  await expect(panel.locator('#network-observation-rows tr').first()).toContainText('7');
  await expect(panel.locator('#network-observation-overflow')).toContainText('3 more connections');
  // An active observation stops a second one from the editor.
  await page.getByLabel('Default policy').selectOption('team-only');
  await previewRoute(page,{class:'restriction',subject:'person-1',kind:'hostname',value:'blocked.example.com',detail:'https 443 allowed->restricted'});
  await page.getByRole('button',{name:'Review and save'}).click();
  await expect(page.getByRole('button',{name:'Observe this restriction'})).toBeDisabled();
  await expect(page.getByText('A restriction is already on trial; apply or cancel it first.')).toBeVisible();
  await page.route('https://chat.test/network/observe/report',route=>route.fulfill({contentType:'application/json',body:JSON.stringify({
    configured:true,unavailable:true,overflow:0,rows_total:0,rows:[]})}));
  await panel.getByRole('button',{name:'Refresh'}).click();
  await expect(panel.locator('#network-observation-unavailable')).toBeVisible();
  await page.route('https://chat.test/network/observe/report',route=>route.fulfill({contentType:'application/json',body:JSON.stringify({
    configured:false,unavailable:true,overflow:0,rows_total:0,rows:[]})}));
  await panel.getByRole('button',{name:'Refresh'}).click();
  await expect(panel.locator('#network-observation-unconfigured')).toBeVisible();
  await panel.getByRole('button',{name:'Apply the restriction'}).click();
  expect(await page.evaluate(()=>(window as any).submitted)).toEqual({action:'/network/observe/enforce',body:{csrfmiddlewaretoken:'csrf'}});
  await panel.getByRole('button',{name:'Cancel the trial'}).click();
  expect(await page.evaluate(()=>(window as any).submitted)).toEqual({action:'/network/observe/withdraw',body:{csrfmiddlewaretoken:'csrf'}});
});

test('Network preserves every policy category while changing the mode',async({page})=>{
  await networkShell(page);
  await expect(page.getByRole('button',{name:'Review and save'})).toBeDisabled();
  await expect(page.getByText('Saved revision 4',{exact:false})).toBeVisible();
  await expect(page.locator('#network-rules > li')).toHaveCount(4);
  for(const mode of ['none','allow-all','team-only']){
    await page.getByLabel('Default policy').selectOption(mode);
    await reviewAndConfirm(page);
    expect(await page.evaluate(()=>(window as any).submitted)).toEqual({action:'/network/save',body:{csrfmiddlewaretoken:'csrf',confirm:CONFIRM,mode,
      company_defaults:'*.example.com',company_restrictions:'blocked.example.com',company_locks:'locked.example.com',team_grants:JSON.stringify({eng:['group.example.com']}),
      company_address_grants:JSON.stringify([{cidr:'203.0.113.0/24',protocol:'tcp',port_start:443,port_end:443}]),
      company_address_restrictions:'[]',company_address_locks:'[]',
      team_address_grants:JSON.stringify({eng:[{cidr:'192.0.2.8/32',protocol:'tcp',port_start:22,port_end:22}]})}});
  }
  await page.getByRole('button',{name:'Discard changes'}).click();
  await expect(page.getByLabel('Default policy')).toHaveValue('defaults-plus-team');
  await expect(page.getByRole('button',{name:'Review and save'})).toBeDisabled();
});

// A rule kept for a removed group applies to no one and the server refuses it, so the
// editor names it and asks for a current group, Company or removal before review.
test('Network names rules of a removed group and asks to reassign them before saving',async({page})=>{
  const retired='e2616c9d-0b30-4382-95d4-5c7e6e0a0663';
  await networkShell(page,'',{retired_teams:[retired],team_address_grants:{[retired]:[{cidr:'203.0.113.31/32',protocol:'tcp',port_start:1194,port_end:1194}]}});
  await expect(page.locator('#network-retired-rules')).toHaveText('1 IP rule still belongs to a removed group and applies to no one. Choose a current group or Company for each, or remove it.');
  await page.getByRole('tab',{name:'IP addresses · 2',exact:true}).click();
  const card=page.locator('#network-address-rules > li').nth(1);
  await expect(card.getByLabel('Applies to')).toHaveValue(retired);
  await expect(card.getByLabel('Applies to').locator('option:checked')).toHaveText('Removed group e2616c9d — applies to no one');
  await expect(card.getByRole('note')).toContainText('applies to no one');
  await page.getByRole('tab',{name:'Hostnames · 4',exact:true}).click();
  await page.getByLabel('Default policy').selectOption('team-only');
  await page.getByRole('button',{name:'Review and save'}).click();
  await expect(page.getByText('Some rules still belong to a removed group.',{exact:false})).toBeVisible();
  await expect(page.getByRole('tab',{name:'IP addresses · 2',exact:true})).toHaveAttribute('aria-selected','true');
  expect(await page.evaluate(()=>(window as any).submitted ?? null)).toBeNull();
  await page.locator('#network-address-rules > li').nth(1).getByLabel('Applies to').selectOption('eng');
  await expect(page.locator('#network-retired-rules')).toHaveCount(0);
  await reviewAndConfirm(page);
  const body=await page.evaluate(()=>(window as any).submitted.body);
  expect(JSON.parse(body.team_address_grants)).toEqual({eng:[{cidr:'203.0.113.31/32',protocol:'tcp',port_start:1194,port_end:1194}]});
});

test('Network group grants cannot become locked denies and add/remove/discard keeps exact fields',async({page})=>{
  await networkShell(page);
  const locked=page.locator('#network-rules > li').nth(2);
  await locked.getByLabel('Applies to').selectOption('eng');
  await expect(locked.getByLabel('Action',{exact:true})).toHaveValue('allow');
  await expect(locked.getByLabel('Action',{exact:true})).toBeDisabled();
  await expect(locked.getByLabel('Locked company deny')).not.toBeChecked();
  await expect(locked.getByLabel('Locked company deny')).toBeDisabled();
  await page.getByRole('button',{name:'Add rule',exact:true}).click();
  await page.getByLabel('Hostname for rule 5').fill('new.example.com');
  const added=page.locator('#network-rules > li').nth(4);
  await added.getByLabel('Action',{exact:true}).selectOption('deny');
  await added.getByLabel('Locked company deny').check();
  await page.getByRole('button',{name:'Remove rule 2',exact:true}).click();
  await reviewAndConfirm(page);
  const body=await page.evaluate(()=>(window as any).submitted.body);
  expect(body.confirm).toBe(CONFIRM);
  expect(body.company_restrictions).toBe('');expect(body.company_locks).toBe('new.example.com');
  expect(JSON.parse(body.team_grants)).toEqual({eng:['locked.example.com','group.example.com']});
  await page.getByRole('button',{name:'Discard changes'}).click();
  await expect(page.getByLabel('Hostname for rule 2')).toHaveValue('blocked.example.com');
  await expect(page.locator('#network-rules > li').nth(2).getByLabel('Locked company deny')).toBeChecked();
});

test('Network edits IPv4 TCP company and group address ranges without offering future transports',async({page})=>{
  await networkShell(page);
  await page.getByRole('tab',{name:/IP addresses/}).click();
  await expect(page.locator('#network-address-rules > li')).toHaveCount(2);
  await expect(page.getByText('IPv6 and UDP are not available yet.')).toBeHidden();
  await page.getByRole('button',{name:'Add IP rule'}).click();
  const added=page.locator('#network-address-rules > li').nth(2);
  await added.getByLabel('IPv4 range for IP rule 3').fill('198.51.100.0/24');
  await added.getByLabel('Start port').fill('8000');
  await added.getByLabel('End port').fill('8010');
  await added.getByLabel('Action',{exact:true}).selectOption('deny');
  await added.getByLabel('Locked company deny').check();
  const group=page.locator('#network-address-rules > li').nth(1);
  await expect(group.getByLabel('Action',{exact:true})).toBeDisabled();
  await expect(group.getByText('TCP only')).toBeVisible();
  await reviewAndConfirm(page);
  const body=await page.evaluate(()=>(window as any).submitted.body);
  expect(JSON.parse(body.company_address_grants)).toEqual([
    {cidr:'203.0.113.0/24',protocol:'tcp',port_start:443,port_end:443}]);
  expect(JSON.parse(body.company_address_locks)).toEqual([
    {cidr:'198.51.100.0/24',protocol:'tcp',port_start:8000,port_end:8010}]);
  expect(JSON.parse(body.team_address_grants)).toEqual({eng:[
    {cidr:'192.0.2.8/32',protocol:'tcp',port_start:22,port_end:22}]});
  await page.getByRole('button',{name:'Discard changes'}).click();
  await expect(page.locator('#network-address-rules > li')).toHaveCount(2);
});

test('Network keeps hostname and IP rules on separate tabs and explains how they combine',async({page})=>{
  await networkShell(page);
  await expect(page.getByRole('tab',{name:'Hostnames · 4'})).toHaveAttribute('aria-selected','true');
  await expect(page.locator('#network-address-rules')).toHaveCount(0);
  await page.getByRole('button',{name:'Add rule',exact:true}).click();
  await page.getByLabel('Hostname for rule 5').fill('kept.example.com');
  await page.getByRole('tab',{name:'IP addresses · 2'}).click();
  await expect(page.locator('#network-rules')).toHaveCount(0);
  await expect(page.getByText('The default hostname policy does not apply here',{exact:false})).toBeVisible();
  await page.getByRole('button',{name:'Add IP rule'}).click();
  // How the sets combine is help under both tabs, closed until asked for.
  const help=page.locator('.network-help');
  await expect(help.getByText('Allowing a hostname does not open its server’s IP address',{exact:false})).toBeHidden();
  await help.getByText('How hostname and IP rules combine').click();
  await expect(help.getByText('Allowing a hostname does not open its server’s IP address',{exact:false})).toBeVisible();
  await expect(page.getByRole('tablist',{name:'Network rules',exact:true}).getByRole('tab')).toHaveCount(2);
  // An unfinished IP rule is shown, not saved, when saving from another tab.
  await page.getByRole('tab',{name:'Hostnames · 5'}).click();
  await page.getByRole('button',{name:'Review and save'}).click();
  expect(await page.evaluate(()=>(window as any).submitted)).toBeUndefined();
  await expect(page.getByRole('tab',{name:'IP addresses · 3'})).toHaveAttribute('aria-selected','true');
  await page.getByLabel('IPv4 range for IP rule 3').fill('198.51.100.7/32');
  // The review informs; the form is posted only after "Confirm save".
  await page.getByRole('button',{name:'Review and save'}).click();
  await expect(page.getByText('Newly reachable hostnames · 1')).toBeVisible();
  expect(await page.evaluate(()=>(window as any).submitted)).toBeUndefined();
  await page.getByRole('button',{name:'Confirm save'}).click();
  const body=await page.evaluate(()=>(window as any).submitted.body);
  expect(body.company_defaults).toBe('*.example.com\nkept.example.com');
  expect(JSON.parse(body.company_address_grants)).toHaveLength(2);
  expect(body.mode).toBe('defaults-plus-team');
});

test('Network refuses unsupported deployment modes and clears on sign-out',async({page})=>{
  await networkShell(page,'allow-all');
  await expect(page.getByRole('alert')).toContainText('Choose the policy available for your company');
  await expect(page.getByRole('button',{name:'Review and save'})).toBeDisabled();
  await expect(page.locator('#network-mode option[value="team-only"]')).toBeDisabled();
  await page.getByLabel('Default policy').selectOption('allow-all');
  await reviewAndConfirm(page);
  expect(await page.evaluate(()=>(window as any).submitted.body.mode)).toBe('allow-all');
  await page.evaluate(()=>window.dispatchEvent(new Event('platform-signed-out')));
  await expect(page.locator('#network-view')).toBeEmpty();
});

test('Network rule cards and group summaries fit a phone and require a hostname',async({page})=>{
  await page.setViewportSize({width:375,height:812});await networkShell(page);
  await page.getByRole('button',{name:'Add rule',exact:true}).click();
  const host=page.getByLabel('Hostname for rule 5');await expect(host).toBeFocused();
  await page.getByRole('button',{name:'Review and save'}).click();
  expect(await page.evaluate(()=>(window as any).submitted)).toBeUndefined();
  await host.fill('example.com/path with spaces');
  expect(await host.evaluate(el=>(el as HTMLInputElement).checkValidity())).toBe(false);
  await host.fill('news.example.com');
  await page.getByText('Groups and access',{exact:true}).click();
  await expect(page.locator('#policy-team-rows')).toContainText('Alice');
  expect(await page.locator('#settings').evaluate(el=>el.scrollWidth<=el.clientWidth)).toBe(true);
  await page.locator('#network-rules > li').first().scrollIntoViewIfNeeded();
  await page.screenshot({path:'/tmp/react-network-phone.png',fullPage:true});
});

// ADR 0120 egress access requests on the Network tab: the approver sees the
// bot's reason as text, the exact grant, the delta, and posts the decision
// with the revision the page showed; a request outside the company ceiling
// cannot be approved, and a multi-group request needs a chosen group.
const EGRESS_DELTA={schema:1,findings:[{class:'new-hostname',subject:'person-1',kind:'hostname',value:'example.org',detail:'https 443 not-granted->allowed'}],
  counts:{'mode-widened':0,'new-hostname':1,'new-address':0,'private-reach':0,'platform-adjacent':0,'credentialed-reach':0,restriction:0},refused:false,truncated:false};
function egressRequest(overrides: Record<string, unknown> = {}) {
  return {id:'req-1',subject:{id:'person-1',name:'Alice'},team:'eng',candidate_teams:[{id:'eng',name:'Engineering'}],kind:'hostname',
    destination:'example.org',rule:{hostname:'example.org'},reason:'<b>docs</b> for the build',created_at:'2026-10-01T10:00:00Z',
    expires_at:'2026-10-08T10:00:00Z',policy_revision:4,stale:false,ceiling_refusal:null,grant_preview:{team_grants:{eng:['example.org']}},
    delta_team:'eng',delta:EGRESS_DELTA,...overrides};
}
// A decision posts in place and answers with the fresh snapshot; the test
// records each posted body and answers with `answer(body)`.
async function egressDecisions(page: BrowserPage, answer: (body: Record<string, string>) => unknown) {
  const posted: Record<string, string>[] = [];
  await page.route('https://chat.test/network/egress/decide', route => {
    const body = Object.fromEntries(new URLSearchParams(route.request().postData() ?? '')) as Record<string, string>;
    posted.push(body);
    route.fulfill({contentType: 'application/json', body: JSON.stringify(answer(body))});
  });
  return posted;
}
test('Network lists egress access requests and approves one with the shown revision',async({page})=>{
  const requests=[egressRequest(),
    egressRequest({id:'req-2',destination:'locked.example.com',ceiling_refusal:'company-locked',delta:null,grant_preview:{team_grants:{eng:['locked.example.com']}}}),
    egressRequest({id:'req-3',destination:'multi.example.org',team:null,candidate_teams:[{id:'eng',name:'Engineering'},{id:'ops',name:'Operations'}],delta:null,stale:true,policy_revision:3})];
  await networkShell(page,'',{egress_action:'/network/egress/decide',egress_requests:requests});
  const posted=await egressDecisions(page,body=>({ok:true,text:`Egress request ${body.decision==='approve'?'approved':'rejected'}.`,network:null}));
  await page.getByRole('tab',{name:'Access requests · 3',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Access requests · 3'})).toBeVisible();
  const first=page.locator('#egress-req-1');
  await expect(first.getByText('<b>docs</b> for the build')).toBeVisible();
  expect(await first.locator('b').count()).toBe(0);
  await expect(first.getByText('team_grants[Engineering] += example.org')).toBeVisible();
  await expect(first.getByText('Newly reachable hostnames · 1')).toBeVisible();
  await expect(first.getByRole('button',{name:'Confirm save'})).toHaveCount(0);
  await first.getByLabel('Note to the requester (optional)').fill('ok');
  await first.getByRole('button',{name:'Approve'}).click();
  await expect.poll(()=>posted.length).toBe(1);
  expect(posted[0]).toEqual({csrfmiddlewaretoken:'csrf',request_id:'req-1',network_revision:'4',team:'eng',note:'ok',decision:'approve'});
  const locked=page.locator('#egress-req-2');
  await expect(locked.getByRole('alert')).toContainText('a locked company deny covers it');await expect(locked.getByRole('alert')).not.toContainText('company-locked');
  await expect(locked.getByRole('button',{name:'Approve'})).toBeDisabled();
  await expect(locked.getByRole('button',{name:'Reject'})).toBeEnabled();
  const multi=page.locator('#egress-req-3');
  await expect(multi.getByText('policy changed since this request',{exact:false})).toBeVisible();
  await expect(multi.getByRole('button',{name:'Approve'})).toBeDisabled();
  await multi.getByLabel('Group that receives this grant').selectOption('ops');
  await expect(multi.getByRole('button',{name:'Approve'})).toBeEnabled();
  await multi.getByRole('button',{name:'Reject'}).click();
  await expect.poll(()=>posted.length).toBe(2);
  expect(posted[1]).toMatchObject({request_id:'req-3',team:'ops',note:'',decision:'reject'});
});

test('Approving an access request keeps the Requests tab, the scroll and the other requests in place',async({page})=>{
  const requests=['req-1','req-2','req-3','req-4'].map((id,index)=>egressRequest({id,destination:`host${index+1}.example.org`}));
  await networkShell(page,'',{egress_action:'/network/egress/decide',egress_requests:requests});
  const fresh=(left: string[], revision: number)=>({action:'/network/save',preview:'/network/preview',observe_action:'/network/observe',observation:null,
    egress_action:'/network/egress/decide',egress_requests:requests.filter(item=>left.includes(item.id as string)).map(item=>({...item,stale:true})),
    revision,saved_at:'2026-10-11T12:00:00Z',mode:'defaults-plus-team',served_mode:'',
    company_defaults:['*.example.com'],company_restrictions:['blocked.example.com'],company_locks:['locked.example.com'],
    team_grants:{eng:['group.example.com','host3.example.org']},teams:[{id:'eng',name:'Engineering'}],
    company_address_grants:[{cidr:'203.0.113.0/24',protocol:'tcp',port_start:443,port_end:443}],company_address_restrictions:[],company_address_locks:[],
    team_address_grants:{eng:[{cidr:'192.0.2.8/32',protocol:'tcp',port_start:22,port_end:22}]},groups:[{name:'Engineering',members:['Alice'],connectors:['docs']}]});
  let reloads=0;page.on('framenavigated',()=>{reloads+=1;});
  await egressDecisions(page,body=>body.request_id==='req-3'
    ? {ok:true,text:'Egress request approved: host3.example.org granted to Engineering in revision 5.',network:fresh(['req-1','req-2','req-4'],5)}
    : body.request_id==='req-2'
    ? {ok:false,text:'Another administrator already decided this request.',network:fresh(['req-1','req-4'],5)}
    : {ok:false,text:'The network policy changed. Reload before deciding.',network:fresh(['req-1','req-2','req-4'],5)});
  await page.getByRole('tab',{name:'Access requests · 4',exact:true}).click();
  const settings=page.locator('#settings');
  const third=page.locator('#egress-req-3');
  await third.scrollIntoViewIfNeeded();
  await page.locator('#egress-req-4').getByLabel('Note to the requester (optional)').fill('half typed');
  await third.getByRole('button',{name:'Approve'}).click();
  await expect(third.getByRole('status')).toContainText('host3.example.org · Egress request approved: host3.example.org granted to Engineering in revision 5.');
  await expect(page.getByRole('tab',{name:'Access requests · 3',exact:true})).toHaveAttribute('aria-selected','true');
  await expect(page.locator('#network-section-panel-requests')).toBeVisible();
  await expect(page.locator('#egress-requests > li')).toHaveCount(4);
  await expect(page.locator('#egress-req-4').getByLabel('Note to the requester (optional)')).toHaveValue('half typed');
  // The other cards post the new revision and show the policy moved.
  await expect(page.locator('#egress-req-1 input[name=network_revision]')).toHaveValue('5');
  await expect(page.locator('#egress-req-1').getByText('policy changed since this request',{exact:false})).toBeVisible();
  // The drawer is not reloaded to its top: the decided row is still in view.
  expect(await settings.evaluate(el=>el.scrollTop)).toBeGreaterThan(0);
  await expect(third).toBeInViewport();
  // A refused decision stays on its card with the reason.
  await page.locator('#egress-req-1').getByRole('button',{name:'Approve'}).click();
  await expect(page.locator('#egress-req-1').getByRole('alert')).toContainText('Reload before deciding');
  await expect(page.locator('#egress-requests > li')).toHaveCount(4);
  // A refusal for a request that left the list keeps its line and reason.
  await page.locator('#egress-req-2').getByRole('button',{name:'Approve'}).click();
  await expect(page.locator('#egress-req-2').getByRole('alert')).toContainText('host2.example.org · Another administrator already decided this request.');
  await expect(page.locator('#egress-requests > li')).toHaveCount(4);
  // The policy tab follows the new revision when it had no unsaved edits.
  await page.getByRole('tab',{name:'Access policy',exact:true}).click();
  await expect(page.getByText('Saved revision 5')).toBeVisible();
  expect(reloads).toBe(0);
});

test('An approval while the policy has unsaved edits keeps the edits and says the policy moved',async({page})=>{
  await networkShell(page,'',{egress_action:'/network/egress/decide',egress_requests:[egressRequest()]});
  await egressDecisions(page,()=>({ok:true,text:'Egress request approved.',network:{action:'/network/save',preview:'/network/preview',
    observe_action:'/network/observe',observation:null,egress_action:'/network/egress/decide',egress_requests:[],revision:5,
    saved_at:'2026-10-11T12:00:00Z',mode:'defaults-plus-team',served_mode:'',company_defaults:['*.example.com'],
    company_restrictions:['blocked.example.com'],company_locks:['locked.example.com'],team_grants:{eng:['group.example.com','example.org']},
    teams:[{id:'eng',name:'Engineering'}],company_address_grants:[],company_address_restrictions:[],company_address_locks:[],
    team_address_grants:{},groups:[]}}));
  await page.getByLabel('Default policy').selectOption('allow-all');
  await page.getByRole('tab',{name:'Access requests · 1',exact:true}).click();
  await page.locator('#egress-req-1').getByRole('button',{name:'Approve'}).click();
  await expect(page.locator('#egress-req-1').getByRole('status')).toContainText('Egress request approved.');
  await page.getByRole('tab',{name:'Access policy',exact:true}).click();
  await expect(page.getByLabel('Default policy')).toHaveValue('allow-all');
  await expect(page.locator('#network-base-stale')).toContainText('saved revision 5 while you were editing');
  await page.getByRole('button',{name:'Discard changes'}).click();
  await expect(page.locator('#network-base-stale')).toHaveCount(0);
  await expect(page.getByLabel('Default policy')).toHaveValue('defaults-plus-team');
});

// docs/editions.md: the specs of an extension use the Groups shell too, so it is in the harness.
const groupsShell = (page: BrowserPage) => groupsShellOf(page, page => previewRoute(page));

test('Groups edits members, network, and model policy through one native form',async({page})=>{
  await groupsShell(page);
  await page.locator('.group-item').filter({hasText:'Engineering'}).click();
  const card=page.locator('#group-group-1');
  await card.getByLabel('Group name').fill('Product Engineering');
  await card.getByLabel(/Alice Admin/).uncheck();
  await card.getByLabel(/Bob Builder/).check();
  await card.getByLabel('Allowed hostnames').fill('docs.example.com\napi.example.com');
  await card.getByLabel('Inherit the company model catalog').uncheck();
  await card.getByLabel('Fast model').check();
  await card.getByLabel('Default model').selectOption('fast');
  // A hostname change is reviewed first (ADR 0120); the confirmed form posts natively.
  await reviewAndConfirm(page,card);
  const submission=await page.evaluate(()=>(window as any).submitted);
  expect(submission.action).toBe('/company/groups');
  const body=Object.fromEntries(submission.entries);
  expect(body).toMatchObject({csrfmiddlewaretoken:'csrf',confirm:CONFIRM,group:'group-1',revision:'3',name:'Product Engineering',subjects:'person-2',hostnames:'docs.example.com\napi.example.com',network_revision:'7',model_policy:'1',allowed_models:'fast',default_model:'fast'});
  expect(body).not.toHaveProperty('inherit_models');
});

test('Groups lists groups beside one editor and creates a group with its members in one form',async({page})=>{
  await groupsShell(page);
  await expect(page.locator('.group-item')).toHaveCount(1);
  await expect(page.locator('.group-item.active')).toContainText('1 member');
  await expect(page.locator('#group-group-1 h3')).toHaveText('Engineering');
  await expect(page.getByText('A person can belong to several groups.',{exact:false})).toBeVisible();
  await page.getByRole('button',{name:'+ New group'}).click();
  const form=page.locator('#group-new');
  await expect(form.getByLabel('Group name')).toBeFocused();
  await expect(form.getByRole('button',{name:'Create group'})).toBeDisabled();
  await form.getByLabel('Group name').fill('Support');
  await form.getByLabel(/Bob Builder/).check();
  await expect(form.getByText('Members · 1 selected')).toBeVisible();
  await expect(form.getByRole('button',{name:/browser tools/})).toHaveCount(0);
  await form.getByRole('button',{name:'Create group'}).click();
  const body=Object.fromEntries((await page.evaluate(()=>(window as any).submitted)).entries);
  expect(body).toMatchObject({name:'Support',subjects:'person-2',model_policy:'1',inherit_models:'on',review_policy:'1',review_shell:'inherit',network_revision:'7'});
  expect(body).not.toHaveProperty('group');
  expect(body).not.toHaveProperty('revision');
  await form.getByRole('button',{name:'Cancel'}).click();
  await expect(page.locator('#group-group-1')).toBeVisible();
});

test('Groups requires an in-page confirmation before removal',async({page})=>{
  await page.addInitScript(()=>{(window as any).groupHostnames=[];});
  await groupsShell(page);
  const card=page.locator('#group-group-1');
  await card.getByRole('button',{name:'Remove group'}).click();
  await expect(card.getByRole('region',{name:'Remove Engineering?'})).toContainText('1 member');
  expect(await page.evaluate(()=>(window as any).submitted ?? null)).toBeNull();
  await card.getByRole('button',{name:'Cancel'}).click();
  await expect(card.getByRole('button',{name:'Confirm removal'})).toHaveCount(0);
  expect(await page.evaluate(()=>(window as any).submitted ?? null)).toBeNull();
  await card.getByRole('button',{name:'Remove group'}).click();
  await card.getByRole('button',{name:'Confirm removal'}).click();
  const body=Object.fromEntries((await page.evaluate(()=>(window as any).submitted)).entries);
  expect(body).toMatchObject({csrfmiddlewaretoken:'csrf',remove_group:'group-1',revision:'3'});
});

test('Groups explains every setting that keeps a group from being removed yet',async({page})=>{
  const blocked='This group is still in use: it still grants 1 hostname and 2 IP address rules in Network → Access policy; connector "files" in Connectors. Move these to other groups or remove them before removing the group; a removed group would apply them to no one.';
  await page.addInitScript(text=>{(window as any).groupAddressGrants=2;(window as any).groupRemovalBlocked=text;},blocked);
  await groupsShell(page);
  const card=page.locator('#group-group-1');
  await card.getByRole('button',{name:'Remove group'}).click();
  await expect(card.getByRole('alert')).toHaveText(blocked);
  await expect(card.getByRole('button',{name:'Confirm removal'})).toHaveCount(0);
  await card.getByRole('button',{name:'Cancel'}).click();
  await expect(card.getByRole('button',{name:'Remove group'})).toBeVisible();
});

test('Groups raises review for a group and saves the company baseline separately',async({page})=>{
  await groupsShell(page);
  await page.locator('.group-item').filter({hasText:'Engineering'}).click();
  const card=page.locator('#group-group-1');
  const connector=card.getByLabel('Connector actions');
  await expect(connector).toHaveValue('inherit');
  await expect(connector.locator('option[value="off"]')).toHaveCount(0);
  await connector.selectOption('required');
  await card.getByRole('button',{name:'Save group'}).click();
  let body=Object.fromEntries((await page.evaluate(()=>(window as any).submitted)).entries);
  expect(body).toMatchObject({group:'group-1',review_policy:'1',review_revision:'',review_shell:'inherit',review_connector:'required'});
  const company=page.locator('.company-review');
  await expect(company.getByRole('button',{name:'Save review settings'})).toBeDisabled();
  await expect(company.getByLabel('Workspace commands').locator('option[value="advisory"]')).toHaveCount(1);
  await company.getByLabel('Workspace commands').selectOption('required');
  await company.getByRole('button',{name:'Save review settings'}).click();
  body=Object.fromEntries((await page.evaluate(()=>(window as any).submitted)).entries);
  expect(body).toEqual({csrfmiddlewaretoken:'csrf',company_review:'1',review_revision:'12',review_shell:'required',review_connector:'required'});
});

test('Groups names the selected review model and the classes it reviews',async({page})=>{
  await groupsShell(page);
  const company=page.locator('.company-review');
  await expect(company).toContainText('Review model: Claude Haiku 4.5 (claude-haiku-4-5-20251001)');
  await expect(company).toContainText('It reviews workspace commands and connector actions in the modes set below. It always reviews browser actions, schedules and delegation in required mode.');
  await expect(company).not.toContainText('A reviewer model checks each action before it runs');
  await company.getByLabel('Review model').selectOption('');
  await company.getByRole('button',{name:'Save review model'}).click();
  const body=Object.fromEntries((await page.evaluate(()=>(window as any).submitted)).entries);
  expect(body).toEqual({csrfmiddlewaretoken:'csrf',review_model_select:'1',review_model_revision:'20',review_model_endpoint:''});
});

test('Groups states that automated review is not active without a review model and offers no mode',async({page})=>{
  await page.addInitScript(()=>{(window as any).reviewModel={revision:null,selected:null,supported:['Claude Haiku 4.5 (claude-haiku-4-5-20251001)'],choices:[
    {id:'endpoint-1',label:'Haiku',model:'claude-haiku-4-5-20251001',name:'Claude Haiku 4.5 (claude-haiku-4-5-20251001)',eligible:true,reason:''},
    {id:'endpoint-2',label:'Untested',model:'claude-haiku-4-5-20251001',name:'Claude Haiku 4.5 (claude-haiku-4-5-20251001)',eligible:false,reason:'Test required'}]};});
  await groupsShell(page);
  const company=page.locator('.company-review');
  await expect(company).toContainText('Automated review is off.');
  await expect(company).toContainText("add the company's Anthropic key and an endpoint for Claude Haiku 4.5 (claude-haiku-4-5-20251001), and test it");
  await expect(company.locator('details', {hasText: 'More'})).toContainText('not judged while review is off');
  const why = company.locator('.review-model-unavailable');
  await expect(why.locator('summary')).toHaveText("Why other endpoints can't be chosen (1)");
  await expect(why).toContainText('Test required: Untested');
  await expect(company.getByLabel('Workspace commands')).toHaveCount(0);
  await expect(company.getByRole('button',{name:'Save review settings'})).toHaveCount(0);
  await expect(company.getByLabel('Review model').locator('option')).toHaveCount(2);
  const card=page.locator('#group-group-1');
  await expect(card.getByLabel('Connector actions')).toHaveCount(0);
  await expect(card).toContainText('Automated review is not active because no review model is selected.');
  await card.getByLabel('Group name').fill('Renamed');
  await card.getByRole('button',{name:'Save group'}).click();
  let body=Object.fromEntries((await page.evaluate(()=>(window as any).submitted)).entries);
  expect(body).not.toHaveProperty('review_policy');
  await company.getByLabel('Review model').selectOption('endpoint-1');
  await company.getByRole('button',{name:'Save review model'}).click();
  body=Object.fromEntries((await page.evaluate(()=>(window as any).submitted)).entries);
  expect(body).toEqual({csrfmiddlewaretoken:'csrf',review_model_select:'1',review_model_revision:'',review_model_endpoint:'endpoint-1'});
});

test('Groups shows no review model picker when no endpoint can be chosen',async({page})=>{
  await page.addInitScript(()=>{(window as any).reviewModel={revision:null,selected:null,supported:['Claude Haiku 4.5 (claude-haiku-4-5-20251001)'],choices:[
    {id:'endpoint-1',label:'anthropic',model:'claude-sonnet-5',name:'Claude Sonnet 5',eligible:false,reason:'its model is not a supported review model'},
    {id:'endpoint-2',label:'anthropic-check',model:'claude-sonnet-5',name:'Claude Sonnet 5',eligible:false,reason:'its model is not a supported review model'},
    {id:'endpoint-3',label:'haiku-live',model:'claude-haiku-4-5-20251001',name:'Claude Haiku 4.5',eligible:false,reason:'disabled'}]};});
  await groupsShell(page);
  const company=page.locator('.company-review');
  await expect(company).toContainText('No endpoint can be the review model yet.');
  await expect(company.getByLabel('Review model')).toHaveCount(0);
  await expect(company.getByRole('button',{name:'Save review model'})).toHaveCount(0);
  const why=company.locator('.review-model-unavailable');
  await expect(why.locator('li')).toHaveCount(2);
  await expect(why).toContainText('Its model is not a supported review model: anthropic, anthropic-check');
  await expect(why).toContainText('Disabled: haiku-live');
});

test('Groups omits the retired browser entitlement from display and save',async({page})=>{
  await groupsShell(page);
  await page.locator('.group-item').filter({hasText:'Engineering'}).click();
  const card=page.locator('#group-group-1');
  await expect(card.getByLabel('Allow browser tools for this group')).toHaveCount(0);
  await card.getByLabel('Group name').fill('Engineering team');
  await card.getByRole('button',{name:'Save group'}).click();
  const submission=await page.evaluate(()=>(window as any).submitted);
  expect(submission.action).toBe('/company/groups');
  const body=Object.fromEntries(submission.entries);
  expect(body).toMatchObject({csrfmiddlewaretoken:'csrf'});
  expect(body).not.toHaveProperty('browser_policy');
  expect(body).not.toHaveProperty('browser_revision');
  expect(body).not.toHaveProperty('browser_enabled');
});

test('Groups ignores the retired company browser setting',async({page})=>{
  await page.addInitScript(()=>{(window as any).browserCompanyEnabled=false;});
  await groupsShell(page);
  await page.locator('.group-item').filter({hasText:'Engineering'}).click();
  const card=page.locator('#group-group-1');
  await expect(card.getByText('Enable browser tools in Security to set group restrictions.')).toHaveCount(0);
  await expect(card.getByLabel('Allow browser tools for this group')).toHaveCount(0);
});

test('Groups shows effective settings, fits a phone, and clears on sign-out',async({page})=>{
  await page.setViewportSize({width:375,height:812});await groupsShell(page);
  await page.getByLabel('Member').selectOption('person-1');
  await expect(page.getByRole('heading',{name:'Alice Admin'})).toBeVisible();
  // Plain rows; the raw policy stays in its closed disclosure.
  await expect(page.getByText('Network hostname',{exact:true})).toBeVisible();
  await expect(page.getByText('docs.example.com',{exact:true})).toBeVisible();
  await expect(page.locator('.effective-result pre').first()).toBeHidden();
  await expect(page.getByText('fast · Engineering')).toBeVisible();
  await expect(page.getByText('required · Engineering')).toBeVisible();
  expect(await page.locator('#settings').evaluate(el=>el.scrollWidth<=el.clientWidth)).toBe(true);
  await page.evaluate(()=>window.dispatchEvent(new Event('platform-signed-out')));
  await expect(page.locator('#company-groups-view')).toBeEmpty();
});


test('Models shows one list of boxes, keeps one open, and reopens the box a form posted from',async({page})=>{
  await modelsFlowShell(page);
  const box=(id:string)=>page.locator('#'+id),summary=(id:string)=>box(id).locator('> details > summary');
  await expect(page.locator('.connector-group')).toHaveText(['Company default','Models']);
  await expect(summary('model-box-default')).toContainText('Deployment default');
  await expect(summary('model-box-endpoint-endpoint-1')).toContainText('Team vLLM');
  await expect(summary('model-box-endpoint-endpoint-1')).toContainText('Enabled');
  await expect(summary('model-key-key-spark')).toContainText('OpenAI-compatible · default · version 2');
  await expect(page.locator('.connector details[open]')).toHaveCount(0);
  await expect(page.locator('#model-box-add')).toHaveCount(0);
  await expect(page.getByLabel('Provider')).not.toBeVisible();
  await page.getByRole('button',{name:'+ Add a model'}).click();
  await expect(page.locator('#model-box-add > details')).toHaveAttribute('open','');
  // A provider and a model come first; a template keeps the connection details folded.
  await expect(page.getByLabel('Provider')).toHaveValue('anthropic');
  await expect(page.getByLabel('Model',{exact:true})).toHaveValue('claude-fable-5-2');
  await expect(page.getByLabel('Name shown to members')).toHaveValue('Claude Fable 5.2');
  await expect(page.getByLabel('Model',{exact:true}).locator('option')).toHaveText(
    ['Claude Fable 5.2', 'Claude Fable 5.1', 'Claude Opus 5.6', 'Claude Opus 5.5', 'Claude Sonnet 5.5', 'Claude Haiku 5.5', 'Other model…']);
  await page.getByLabel('Provider').selectOption('openai');
  await expect(page.getByLabel('Model',{exact:true})).toHaveValue('gpt-6.1-sol');
  await page.getByLabel('Provider').selectOption('anthropic');
  // Owner, 2026-11-12: the token limits stay in view; only the API address and model ID fold.
  await expect(page.getByLabel('API address',{exact:true})).toBeHidden();
  await expect(page.getByLabel('Context window (tokens)')).toBeVisible();
  await expect(page.getByLabel('Context window (tokens)')).toHaveValue('262144');
  await page.getByLabel('Provider').selectOption('own');
  await expect(page.getByLabel('Server software')).toHaveValue('openai');
  await expect(page.getByLabel('Context window (tokens)')).toBeVisible();
  await expect(page.getByLabel('Maximum response (tokens)')).toBeVisible();
  // A known model's published output limit fills Maximum response, within the bounds and the
  // context window; an unknown model leaves it, and a typed value is never replaced.
  await page.getByLabel('Context window (tokens)').fill('8192');
  await page.getByLabel('Model ID',{exact:true}).fill('claude-haiku-4.5');
  await expect(page.getByLabel('Maximum response (tokens)')).toHaveValue('4096');
  await expect(page.getByText('Suggested from the model’s published output limit. You can change it.')).toBeVisible();
  await page.getByLabel('Model ID',{exact:true}).fill('my-model');
  await expect(page.getByLabel('Maximum response (tokens)')).toHaveValue('4096');
  await page.getByLabel('Maximum response (tokens)').fill('1000');
  await page.getByLabel('Model ID',{exact:true}).fill('qwen3-32b');
  await expect(page.getByLabel('Maximum response (tokens)')).toHaveValue('1000');
  await page.getByLabel('Name shown to members').fill('Kept draft');
  await summary('model-box-default').click();
  await expect(page.getByText('Saved company model')).toBeVisible();
  await expect(page.getByLabel('Provider')).not.toBeVisible();
  await expect(page.locator('.connector > details[open]')).toHaveCount(1);
  await page.getByRole('button',{name:'+ Add a model'}).click();
  await expect(page.getByLabel('Name shown to members')).toHaveValue('Kept draft');
  await summary('model-box-endpoint-endpoint-1').click();
  // A test posts in place; its card stays open with its result.
  await box('model-box-endpoint-endpoint-1').getByRole('button',{name:'Test connection'}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted?.action)).toBe('/models/test');
  await expect(box('model-box-endpoint-endpoint-1').locator('> details')).toHaveAttribute('open','');
  // The test result shows in the card from the fresh page data, with no reload.
  await page.evaluate(()=>{
    const setup=JSON.parse(document.getElementById('model-setup-data')!.textContent!);
    setup.endpoints[0]={...setup.endpoints[0],test_ok:false,test_text:'Unreachable: connection refused.'};
    (window as any).bootstrapReply={notices:{settings:'Test of Team vLLM: Connectivity failed.'},snapshots:{model_setup:setup}};
  });
  await box('model-box-endpoint-endpoint-1').getByRole('button',{name:'Test connection'}).click();
  await expect(box('model-box-endpoint-endpoint-1').getByRole('alert').filter({hasText:'Connectivity failed'})).toBeVisible();
  await expect(box('model-box-endpoint-endpoint-1')).toContainText('Unreachable: connection refused.');
  await expect(box('model-box-endpoint-endpoint-1').locator('> details')).toHaveAttribute('open','');
  expect(await page.evaluate(()=>sessionStorage.getItem('platform:model-box'))).toBeNull();
  // A form that still reloads (the company default) reopens the box it posted from.
  await box('model-box-endpoint-endpoint-1').getByRole('button',{name:'Set as company default'}).click();
  expect(await page.evaluate(()=>sessionStorage.getItem('platform:model-box'))).toBe('model-box-endpoint-endpoint-1');
  await page.evaluate(()=>window.dispatchEvent(new Event('platform-signed-out')));
  await page.evaluate(()=>{const script=document.createElement('script');script.textContent=(window as any).modelsHarness;document.body.append(script);});
  await expect(box('model-box-endpoint-endpoint-1').locator('> details')).toHaveAttribute('open','');
  expect(await page.evaluate(()=>sessionStorage.getItem('platform:model-box'))).toBeNull();
});

test('Models registration shows one server type and posts its exact native fields',async({page})=>{
  await modelsFlowShell(page,true,'add');
  await page.getByLabel('Provider').selectOption('own');
  await page.getByLabel('Name shown to members').fill('Team vLLM');
  await page.getByLabel('Context window (tokens)').fill('65536');
  await page.getByLabel('Maximum response (tokens)').fill('1024');
  await page.getByLabel('API address',{exact:true}).fill('http://10.0.0.5:8888/v1');
  await page.getByLabel('Model ID',{exact:true}).fill('qwen3.8-flash-next');
  // ADR 0199: the provider's default key is preselected; another key of the type can be chosen.
  await expect(page.getByLabel('Other service or your own server key')).toHaveValue('key-spark');
  await expect(page.getByLabel('Other service or your own server key').locator('option')).toHaveText(
    ['No key (server without authentication)','GPU vLLM (default)','lab vLLM','Add a new key…']);
  await page.locator('#model-endpoint-form').getByRole('button',{name:'Add model',exact:true}).click();
  // GUI sweep: a display name in use replaces that model, so it asks first.
  const replace=page.getByRole('group',{name:'Confirm replacing a model'});
  await expect(replace).toContainText('A model named “Team vLLM” is already registered.');
  expect(await page.evaluate(()=>(window as any).submitted)).toBeUndefined();
  await replace.getByRole('button',{name:'Keep the existing model'}).click();
  await expect(replace).toHaveCount(0);
  expect(await page.evaluate(()=>(window as any).submitted)).toBeUndefined();
  await page.locator('#model-endpoint-form').getByRole('button',{name:'Add model',exact:true}).click();
  await page.getByRole('button',{name:'Replace Team vLLM'}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted)).toEqual({action:'/models/add',body:{csrfmiddlewaretoken:'csrf',kind:'openai',label:'Team vLLM',base_url:'http://10.0.0.5:8888/v1',model:'qwen3.8-flash-next',model_key:'key-spark',context_tokens:'65536',max_output_tokens:'1024',reads_images:'off',enabled:'on'}});
  // A saved model leaves an empty form; A later submission of the same name asks again.
  await expect(page.getByLabel('Provider')).toHaveValue('anthropic');
  // ADR 0289: an Anthropic model has prompt caching, on by default; the self-hosted model above posted no such field.
  await expect(page.getByLabel('Prompt caching')).toHaveValue('on');
  await page.evaluate(()=>{(window as any).submitted=undefined;});
  await page.getByLabel('Provider').selectOption('own');
  // ADR 0289: no switch where the provider or the server caches by itself, only a note.
  await expect(page.locator('#model-prompt-cache-note')).toContainText('nothing to switch here');
  await expect(page.getByLabel('Prompt caching')).toHaveCount(0);
  await page.getByLabel('Name shown to members').fill('Team vLLM');
  await page.getByLabel('API address',{exact:true}).fill('http://10.0.0.5:8888/v1');
  await page.getByLabel('Model ID',{exact:true}).fill('qwen3.8-flash-next');
  await page.getByLabel('Context window (tokens)').fill('65536');
  await page.getByLabel('Maximum response (tokens)').fill('1024');
  await page.locator('#model-endpoint-form').getByRole('button',{name:'Add model',exact:true}).click();
  await expect(replace).toContainText('A model named “Team vLLM” is already registered.');
  expect(await page.evaluate(()=>(window as any).submitted)).toBeUndefined();
  await replace.getByRole('button',{name:'Keep the existing model'}).click();
  await page.getByLabel('Server software').selectOption('ollama');
  await expect(page.locator('#model-endpoint-form [name="model_key"]')).toHaveCount(0);
  await expect(page.getByText('Authentication',{exact:true})).toHaveCount(0);
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('');
  await page.getByLabel('Provider').selectOption('anthropic');
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('https://api.anthropic.com');
  await expect(page.getByLabel('Anthropic (Claude) key')).toHaveValue('key-anthropic');
  await expect(page.getByLabel('Anthropic (Claude) key').locator('option[value=""]')).toHaveCount(0);
  // Owner, 2026-11-12: a saved model closes the form and opens its own box, which says it was added.
  // Prominent "+ Add a model" toolbar opens Add a model; Edit runs inline inside the endpoint card with Cancel edit.
  await page.getByRole('button', {name: '+ Add a model'}).click();
  await expect(page.locator('#model-box-add > details')).toHaveAttribute('open','');
  await page.evaluate(()=>{
    const data=JSON.parse(document.getElementById('model-setup-data')!.textContent!);
    data.endpoints.push({...data.endpoints[0],id:'endpoint-2',label:'Lab Qwen',actions:{...data.endpoints[0].actions,enable:'/models/endpoint-2/enable',remove:'/models/endpoint-2/remove'}});
    (window as any).bootstrapReply={snapshots:{model_setup:data},notices:{settings:'Saved model Lab Qwen.'}};
  });
  await page.getByLabel('Provider').selectOption('own');
  await page.getByLabel('Name shown to members').fill('Lab Qwen');
  await page.getByLabel('API address',{exact:true}).fill('http://10.0.0.6:8888/v1');
  await page.getByLabel('Model ID',{exact:true}).fill('qwen3.8-flash-next');
  await page.getByLabel('Context window (tokens)').fill('65536');
  await page.getByLabel('Maximum response (tokens)').fill('1024');
  await page.locator('#model-endpoint-form').getByRole('button',{name:'Add model',exact:true}).click();
  await expect(page.locator('#model-box-add')).toHaveCount(0);
  await expect(page.locator('#model-box-endpoint-endpoint-2 > details')).toHaveAttribute('open','');
  await expect(page.locator('#model-box-endpoint-endpoint-2').getByRole('status')).toHaveText('Model Lab Qwen added.');
  // Inline Cancel edit restores the endpoint card without showing Add a model; saving an edit creates a new revision.
  await page.locator('#model-box-endpoint-endpoint-2').getByRole('button',{name:'Edit Lab Qwen'}).click();
  await expect(page.locator('#model-box-add')).toHaveCount(0);
  await expect(page.locator('#model-box-endpoint-endpoint-2 .model-edit-head')).toContainText('Editing Lab Qwen');
  await page.locator('#model-box-endpoint-endpoint-2').getByRole('button',{name:'Cancel edit'}).click();
  await expect(page.locator('#model-box-endpoint-endpoint-2 .model-edit-head')).toHaveCount(0);
  await page.evaluate(()=>{
    const data=JSON.parse(document.getElementById('model-setup-data')!.textContent!);
    data.endpoints=[data.endpoints[0],{...data.endpoints[0],id:'endpoint-3',label:'Lab Qwen',base_url:'http://10.0.0.7:8888',
      actions:{...data.endpoints[0].actions,enable:'/models/endpoint-3/enable',remove:'/models/endpoint-3/remove'}}];
    (window as any).bootstrapReply={snapshots:{model_setup:data},notices:{settings:'Saved model Lab Qwen. Agents that used it now use these settings.'}};
  });
  await page.locator('#model-box-endpoint-endpoint-2').getByRole('button',{name:'Edit Lab Qwen'}).click();
  await page.getByLabel('API address',{exact:true}).fill('http://10.0.0.7:8888/v1');
  await page.locator('#model-endpoint-form').getByRole('button',{name:'Save changes'}).click();
  await expect(page.locator('#model-box-add')).toHaveCount(0);
  await expect(page.locator('#model-box-endpoint-endpoint-3').getByRole('status')).toHaveText('Model Lab Qwen saved.');
});

test('Models Authentication follows the exact OpenAI API URL and lists only keys of that type',async({page})=>{
  await modelsFlowShell(page,true,'add');
  // Add a model sits at the top of the Models section, ahead of uniform provider cards and endpoints.
  const boxOrder = await page.locator('.model-boxes [id^="model-box-"]').evaluateAll(nodes => nodes.map(n => n.id));
  expect(boxOrder.indexOf('model-box-add')).toBeLessThan(boxOrder.indexOf('model-box-endpoint-endpoint-1'));
  await expect(page.locator('.model-provider-card[data-provider="own"]')).toContainText('Self-hosted & other servers');
  // The menu names providers, not wire protocols; OpenAI (GPT) fills the OpenAI API address.
  await expect(page.getByLabel('Provider').locator('option')).toHaveText(['Anthropic (Claude)','OpenAI (GPT)','Qwen (Alibaba Cloud)',
    'Kimi (Moonshot)','DeepSeek','AWS Bedrock (IAM / Access Key)','AWS Bedrock (API key)','OpenRouter','Dezk Managed AI','Google Gemini','Groq','xAI (Grok)','Mistral','Together AI',
    'Other OpenAI-compatible or self-hosted server']);
  await page.getByLabel('Provider').selectOption('bedrock-converse');
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('https://bedrock-runtime.us-east-1.amazonaws.com');
  await expect(page.getByLabel('Model ID')).toHaveValue('us.anthropic.claude-sonnet-4-5-20250929-v1:0');
  await expect(page.getByLabel('Prompt caching')).toHaveValue('on');
  await expect(page.getByLabel('Reads images')).toHaveValue('off');
  await expect(page.getByLabel('AWS Bedrock (IAM / Access Key) key')).toHaveValue('key-bedrock');
  await page.getByLabel('AWS Bedrock (IAM / Access Key) key').selectOption('new');
  await page.locator('#model-endpoint-form').getByLabel('Key name',{exact:true}).fill('Bedrock IAM');
  await page.locator('#model-endpoint-form').getByLabel('Access Key ID',{exact:true}).fill('AKIAIOSFODNN7EXAMPLE');
  await page.locator('#model-endpoint-form').getByLabel('Secret Access Key',{exact:true}).fill('bedrockSecretExample');
  await page.locator('#model-endpoint-form').getByLabel('Session Token (optional)',{exact:true}).fill('bedrockSessionExample');
  await page.locator('#model-endpoint-form').getByLabel('IAM Role ARN (optional)',{exact:true}).fill('arn:aws:iam::123456789012:role/BedrockRole');
  await page.locator('#model-endpoint-form').getByLabel('External ID (optional)',{exact:true}).fill('ext-123');
  await expect(page.locator('#model-endpoint-form .bedrock-credentials input[type="hidden"][name="new_key"]')).toHaveCount(0);
  const inlineBedrockHtml=await page.locator('#model-endpoint-form .bedrock-credentials').innerHTML();
  expect(inlineBedrockHtml).not.toContain('bedrockSecretExample');
  expect(inlineBedrockHtml).not.toContain('bedrockSessionExample');
  await page.evaluate(()=>{
    const form=document.getElementById('model-endpoint-form')!;
    form.addEventListener('platform:clear-secrets',()=>{
      (window as any).clearedSecrets=Array.from(form.querySelectorAll<HTMLInputElement>('input[type="password"]'),el=>el.value);
    },{once:true});
  });
  await page.locator('#model-endpoint-form').getByRole('button',{name:'Add model',exact:true}).click();
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('https://api.anthropic.com');
  expect(await page.evaluate(()=>(window as any).clearedSecrets)).toEqual(['','']);
  const bedrockSubmit=(await page.evaluate(()=>(window as any).submitted)).body;
  expect(bedrockSubmit.kind).toBe('bedrock');
  expect(JSON.parse(bedrockSubmit.new_key)).toEqual({
    mode:'access_key',access_key_id:'AKIAIOSFODNN7EXAMPLE',secret_access_key:'bedrockSecretExample',
    session_token:'bedrockSessionExample',role_arn:'arn:aws:iam::123456789012:role/BedrockRole',external_id:'ext-123',
  });
  await page.getByLabel('Provider').selectOption('bedrock');
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('https://bedrock-runtime.us-east-2.amazonaws.com/openai/v1');
  await expect(page.getByLabel('Name shown to members')).toHaveValue('Amazon Ergo 1.0 (Global)');
  await expect(page.getByLabel('Model ID')).toHaveValue('global.amazon.ergo-1.0');
  await expect(page.getByLabel('Context window (tokens)')).toHaveValue('262144');
  await expect(page.getByLabel('Maximum response (tokens)')).toHaveValue('4096');
  await page.getByLabel('Provider').selectOption('gemini');
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('https://generativelanguage.googleapis.com/v1beta/openai');
  await expect(page.getByLabel('Name shown to members')).toHaveValue('');
  await expect(page.getByLabel('Context window (tokens)')).toHaveValue('');
  await expect(page.getByLabel('Maximum response (tokens)')).toHaveValue('');
  await page.getByLabel('Provider').selectOption('dezk-managed-ai');
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('https://models.dezk.ai/v1');
  await expect(page.locator('#model-endpoint-template')).toHaveValue('anthropic/claude-sonnet-5.5');
  await expect(page.getByLabel('Name shown to members')).toHaveValue('Claude Sonnet 5.5');
  await expect(page.getByLabel('Model ID')).toHaveValue('anthropic/claude-sonnet-5.5');
  await page.locator('#model-endpoint-template').selectOption('xai/grok-4.7');
  await expect(page.getByLabel('Model ID')).toHaveValue('xai/grok-4.7');
  await expect(page.getByLabel('Name shown to members')).toHaveValue('Grok 4.7');
  await page.getByLabel('Provider').selectOption('openrouter');
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('https://openrouter.ai/api/v1');
  // Loading models from the provider lists searchable options, surfaces new ones in Model, and fills Model ID, name, and bounds.
  await page.evaluate(()=>{
    (window as any).postReply={outcome:'ok',message:'',models:[
      {id:'anthropic/claude-sonnet-4.5',label:'Anthropic: Claude Sonnet 4.5',context_tokens:1000000,max_output_tokens:64000},
      {id:'deepseek/deepseek-v4-pro',label:'DeepSeek V4 Pro',context_tokens:1048576,max_output_tokens:32768},
      {id:'qwen/qwen3.8-max',label:'Qwen 3.8 Max',context_tokens:1000000,max_output_tokens:65536}]};
  });
  await page.getByRole('button',{name:'Load models from server'}).click();
  await expect(page.getByText('Loaded 3 models from the server.')).toBeVisible();
  await expect(page.locator('#model-endpoint-template optgroup[label="Loaded from server"] option')).toHaveText(['Qwen 3.8 Max (qwen/qwen3.8-max)']);
  await page.locator('#model-endpoint-template').selectOption('qwen/qwen3.8-max');
  await expect(page.locator('#model-endpoint-template')).toHaveValue('qwen/qwen3.8-max');
  await expect(page.getByLabel('Model ID')).toHaveValue('qwen/qwen3.8-max');
  await expect(page.getByLabel('Name shown to members')).toHaveValue('Qwen 3.8 Max');
  await page.getByLabel('Filter loaded models').fill('deepseek');
  await page.getByLabel('Loaded models (1)').selectOption('deepseek/deepseek-v4-pro');
  await expect(page.getByLabel('Model ID')).toHaveValue('deepseek/deepseek-v4-pro');
  await expect(page.getByLabel('Name shown to members')).toHaveValue('DeepSeek V4 Pro');
  await expect(page.getByLabel('Context window (tokens)')).toHaveValue('262144');
  await expect(page.getByLabel('Maximum response (tokens)')).toHaveValue('4096');
  // Changing the API address invalidates and clears the loaded model list.
  await page.getByLabel('API address',{exact:true}).fill('https://other.example.test/v1');
  await expect(page.getByLabel('Filter loaded models')).toHaveCount(0);
  await page.getByLabel('API address',{exact:true}).fill('https://openrouter.ai/api/v1');
  await page.evaluate(()=>{delete (window as any).postReply;});
  await page.getByLabel('Provider').selectOption('openai');
  await expect(page.getByLabel('OpenAI (GPT) key')).toHaveValue('key-gpt');
  await page.getByLabel('Provider').selectOption('own');
  await expect(page.getByLabel('Other service or your own server key')).toBeVisible();
  await page.getByLabel('API address',{exact:true}).fill('https://api.openai.com/v1');
  await expect(page.getByLabel('OpenAI (GPT) key')).toHaveValue('key-gpt');
  await expect(page.getByLabel('OpenAI (GPT) key').locator('option')).toHaveText(['No key (server without authentication)','GPT project (default)','Add a new key…']);
  await expect(page.getByLabel('Other service or your own server key')).toHaveCount(0);
  await page.getByLabel('API address',{exact:true}).fill('https://api.openai.com.example.net');
  await expect(page.getByLabel('Other service or your own server key')).toHaveValue('key-spark');
  // A new key typed in the form is named and posted with the model; nothing else is kept.
  await page.getByLabel('Other service or your own server key').selectOption('new');
  await page.locator('#model-endpoint-form').getByLabel('Key name',{exact:true}).fill('edge vLLM');
  await page.locator('#model-endpoint-form').getByLabel('Bearer key',{exact:true}).fill('synthetic-bearer');
  // N17-FD-4: the open edition keeps the key in a host file, and says no more than that.
  await expect(page.locator('#model-endpoint-form')).toContainText('The key is kept on the host, outside members\' computers, when you save.');
  await page.getByLabel('Name shown to members').fill('Edge');
  await page.getByLabel('Context window (tokens)').fill('65536');
  await page.getByLabel('Maximum response (tokens)').fill('1024');
  await page.getByLabel('Model ID',{exact:true}).fill('edge-model');
  await page.locator('#model-endpoint-form').getByRole('button',{name:'Add model',exact:true}).click();
  const body=(await page.evaluate(()=>(window as any).submitted)).body;
  expect([body.model_key,body.new_key_name,body.new_key]).toEqual(['new','edge vLLM','synthetic-bearer']);
  // A deployment that offers no Dezk Managed AI hides its preset.
  await expect(page.getByLabel('Provider').locator('option[value="dezk-managed-ai"]')).toHaveCount(1);
  await page.evaluate(()=>{
    const raw=JSON.parse(document.getElementById('model-setup-data')!.textContent!);
    (window as any).bootstrapReply={snapshots:{model_setup:{...raw,managed_ai:null}},notices:{settings:''}};
    delete (window as any).postReply;
  });
  await page.locator('#model-box-endpoint-endpoint-1 > details > summary').click();
  await page.locator('#model-box-endpoint-endpoint-1').getByRole('button',{name:'Disable'}).click();
  await page.getByRole('button',{name:'+ Add a model'}).click();
  await expect(page.getByLabel('Provider').locator('option[value="anthropic"]')).toHaveCount(1);
  await expect(page.getByLabel('Provider').locator('option[value="dezk-managed-ai"]')).toHaveCount(0);
  // A deployment override URL + matching provider key preselects that key and shows discovery refusal as a failed alert.
  await page.evaluate(()=>{
    const raw=JSON.parse(document.getElementById('model-setup-data')!.textContent!);
    raw.provider_urls={'dezk-managed-ai':'https://managed-ai.example.test/v1'};
    raw.managed_ai={action:'/company/managed-ai/connect',origin:'https://managed-ai.example.test',portal_url:'/managed-ai/portal/',
      portal_tab:'overview',portal_tab_label:'Manage in Overview',key_managed:true,has_key:true,
      rates:{'anthropic/claude-sonnet-5.5':{input:3450000,output:17250000,cache_read:345000}},
      models:{enabled:true,model:'anthropic/claude-sonnet-5.5'},voice:{mode:'off',dictation:false,read_aloud:false},
      web_search:{available:true,mode:'off',has_key:false,provider_label:''}};
    raw.model_rates={'claude-sonnet-5-5':{input:2000000,output:10000000,cache_read:200000}};
    raw.model_keys=[...raw.model_keys,
      {id:'key-managed-retired',name:'Dezk Managed AI',provider:'openai',provider_label:'OpenAI-compatible',
        default:false,managed:true,state:'retired',version:1,key_id:'dezk_gw_old',workspace:'managed',registered:'yesterday by Admin',models:[],stale_models:[]},
      {id:'key-managed',name:'Dezk Managed AI',provider:'openai',provider_label:'OpenAI-compatible',
        default:false,managed:true,state:'active',version:1,key_id:'dezk_gw_test1',workspace:'managed',registered:'today by Admin',models:[],stale_models:[]}];
    raw.endpoints=[...raw.endpoints,
      {id:'endpoint-managed-retired',label:'Legacy Managed Model',kind:'openai',
        kind_label:'OpenAI API or compatible server (vLLM)',base_url:'https://managed-ai.example.test/v1',model:'anthropic/claude-sonnet-5',
        context_tokens:131072,max_output_tokens:2048,use_key:true,enabled:true,revision:1,selectable:true,reason:'',selected:false,
        digest:'',test_text:'',tested:'',key:{id:'key-managed-retired',version:1,state:'Retired',named_key:'key-managed-retired',name:'Dezk Managed AI'},
        registered:'yesterday by Admin',actions:{select:'/models/select',test:'/models/test',enable:'/models/mr/enable',remove:'/models/mr/remove'}},
      {id:'endpoint-openrouter',label:'Company OpenRouter',kind:'openai',
      kind_label:'OpenAI API or compatible server (vLLM)',base_url:'https://openrouter.ai/api',model:'openai/gpt-5',
      context_tokens:131072,max_output_tokens:2048,use_key:true,enabled:true,revision:1,selectable:true,reason:'',selected:false,
      digest:'',test_text:'',tested:'',key:{id:'key-lab',version:1,state:'Active',named_key:'key-lab',name:'lab vLLM'},
      registered:'today by Admin',actions:{select:'/models/select',test:'/models/test',enable:'/models/or/enable',remove:'/models/or/remove'}},
      {id:'endpoint-tenant-a',label:'TenantA Server',kind:'openai',
      kind_label:'OpenAI API or compatible server (vLLM)',base_url:'https://selfhosted.example.test/TenantA',model:'qwen3',
      context_tokens:131072,max_output_tokens:2048,use_key:true,enabled:true,revision:1,selectable:true,reason:'',selected:false,
      digest:'',test_text:'',tested:'',key:{id:'key-lab',version:1,state:'Active',named_key:'key-lab',name:'lab vLLM'},
      registered:'today by Admin',actions:{select:'/models/select',test:'/models/test',enable:'/models/ta/enable',remove:'/models/ta/remove'}}];
    (window as any).bootstrapReply={snapshots:{model_setup:raw},notices:{settings:''}};
    delete (window as any).postReply;
  });
  await page.locator('#model-box-endpoint-endpoint-1 > details > summary').click();
  await page.locator('#model-box-endpoint-endpoint-1').getByRole('button',{name:'Disable'}).click();
  await page.getByRole('button',{name:'+ Add a model'}).click();
  await page.evaluate(()=>{
    (window as any).postReply={outcome:'denied',code:'key-refused',message:'The server refused the selected company key. Choose a valid key or enter a Model ID.'};
  });
  await page.getByLabel('Provider').selectOption('dezk-managed-ai');
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('https://managed-ai.example.test/v1');
  await expect(page.locator('#model-endpoint-form')).not.toContainText('console.dezk.ai/managed-ai/portal');
  await expect(page.locator('#model-endpoint-form')).toContainText('Uses your company’s Dezk Managed AI credit balance automatically.');
  await expect(page.locator('#model-endpoint-template option[value="anthropic/claude-sonnet-5.5"]')).toContainText('$3.45 in / $17.25 out per M');
  await expect(page.locator('#model-endpoint-form .model-add-pricing')).toContainText('Pricing: $3.45 in · $17.25 out per M tokens · $0.345 cache read · Dezk Managed AI');
  await page.getByLabel('Provider').selectOption('anthropic');
  await page.locator('#model-endpoint-template').selectOption('claude-sonnet-5-5');
  await expect(page.locator('#model-endpoint-form .model-add-pricing')).toContainText('Pricing: $2 in · $10 out per M tokens · $0.20 cache read · Estimated rate');
  await page.getByLabel('Provider').selectOption('dezk-managed-ai');
  await expect(page.locator('#model-endpoint-key')).toHaveCount(0);
  await expect(page.locator('#model-endpoint-managed-auth')).toContainText('Dezk Managed AI credit balance. No separate API key is needed.');
  await expect(page.locator('#model-endpoint-form input[name="model_key"]')).toHaveValue('key-managed');
  await page.getByRole('button',{name:'Load models from server'}).click();
  expect((await page.evaluate(()=>(window as any).submitted)).body.model_key).toBe('key-managed');
  const discoverAlert=page.locator('#model-endpoint-form .model-discover [role="alert"]');
  await expect(discoverAlert).toHaveText('The server refused the selected company key. Choose a valid key or enter a Model ID.');
  await expect(discoverAlert).toHaveClass(/\bis-failed\b/);
  await page.getByLabel('Provider').selectOption('openrouter');
  await expect(page.getByLabel('Other service or your own server key')).toHaveValue('key-lab');
  // Editing a self-hosted address updates key preselection while preserving path case and explicit user picks.
  await page.getByLabel('Provider').selectOption('own');
  await page.getByLabel('API address',{exact:true}).fill('https://selfhosted.example.test/TenantA/v1');
  await expect(page.getByLabel('Other service or your own server key')).toHaveValue('key-lab');
  await page.getByLabel('API address',{exact:true}).fill('https://selfhosted.example.test/tenanta/v1');
  await expect(page.getByLabel('Other service or your own server key')).toHaveValue('key-spark');
  await page.getByLabel('Other service or your own server key').selectOption('key-managed');
  await page.getByLabel('API address',{exact:true}).fill('https://selfhosted.example.test/TenantA/v1');
  await expect(page.getByLabel('Other service or your own server key')).toHaveValue('key-managed');
  // When key_managed is enabled, ManagedAiBox hides the manual API key form and Company keys hides Dezk Managed AI.
  const managedCard=page.locator('.model-provider-card[data-provider="dezk-managed-ai"]');
  await expect(managedCard.locator('.managed-ai-service-badge')).toHaveText('Managed service');
  await expect(managedCard.locator('.model-provider-subhead')).toHaveText('Models');
  await expect(page.locator('#model-box-managed-ai')).toHaveClass(/\bmanaged-ai-account-panel\b/);
  await expect(page.locator('#model-box-managed-ai')).not.toHaveClass(/\bconnector\b/);
  await expect(page.locator('#model-box-managed-ai .managed-ai-capability-pill[data-active="true"]')).toHaveText(['Models']);
  await expect(page.locator('#model-box-managed-ai #managed-ai-api-key')).toHaveCount(0);
  await expect(page.locator('#model-box-managed-ai')).toContainText('No API key is needed here.');
  await expect(page.locator('#model-keys-section')).not.toContainText('Dezk Managed AI');
  await page.locator('#model-box-endpoint-endpoint-openrouter > details > summary').click();
  await page.locator('#model-box-endpoint-endpoint-openrouter').getByRole('button',{name:'Edit'}).click();
  await page.locator('#model-box-endpoint-endpoint-openrouter').getByLabel('Provider').selectOption('dezk-managed-ai');
  await expect(page.locator('#model-box-endpoint-endpoint-openrouter input[name="model_key"]')).toHaveValue('key-managed');
  await page.locator('#model-box-endpoint-endpoint-managed-retired > details > summary').click();
  await page.locator('#model-box-endpoint-endpoint-managed-retired').getByRole('button',{name:'Edit'}).click();
  await expect(page.locator('#model-box-endpoint-endpoint-managed-retired input[name="model_key"]')).toHaveValue('key-managed');
  // When key_managed is false and connect_start_action + external portal_url are present, 1-click connect form mirrors checkboxes.
  await page.evaluate(()=>{
    const raw=JSON.parse(document.getElementById('model-setup-data')!.textContent!);
    raw.managed_ai={action:'/company/managed-ai/connect',connect_start_action:'/company/managed-ai/connect/start',
      origin:'https://models.dezk.ai',portal_url:'https://console.dezk.ai/managed-ai/portal/',has_key:false,
      models:{enabled:false,model:'anthropic/claude-sonnet-5.5'},voice:{mode:'off',dictation:false,read_aloud:false},
      web_search:{available:true,mode:'off',has_key:false,provider_label:''}};
    (window as any).bootstrapReply={snapshots:{model_setup:raw},notices:{settings:''}};
  });
  await page.locator('#model-box-endpoint-endpoint-1 > details > summary').click();
  await page.locator('#model-box-endpoint-endpoint-1').getByRole('button',{name:'Disable'}).click();
  const oneClickForm=page.locator('#model-box-managed-ai form[action="/company/managed-ai/connect/start"]');
  await expect(oneClickForm).toHaveCount(1);
  await expect(oneClickForm.getByRole('button',{name:'Connect with console.dezk.ai'})).toBeVisible();
  await expect(page.locator('#model-box-managed-ai a.setup-go')).toContainText('Manage credits on console.dezk.ai');
  await expect(page.locator('#model-box-managed-ai .managed-ai-capability-pill')).toHaveText(['Models','Dictation','Read aloud','Web search']);
  await expect(page.locator('#model-box-managed-ai #managed-ai-api-key')).toBeHidden();
  await page.locator('#model-box-managed-ai > details > summary').click();
  await expect(page.locator('#model-box-managed-ai #managed-ai-api-key')).toBeVisible();
  await expect(oneClickForm.locator('input[name="enable_search"]')).toHaveValue('on');
  await page.locator('#model-box-managed-ai').getByLabel('Use for Web search').uncheck();
  await expect(oneClickForm.locator('input[name="enable_search"]')).toHaveCount(0);
  // The model choice is part of the first setup only; a saved managed model, also a disabled one, changes in the model list.
  const firstModel=page.locator('#model-box-managed-ai').getByLabel('First model to add');
  await expect(firstModel).toHaveValue('anthropic/claude-sonnet-5.5');
  await expect(oneClickForm.locator('input[name="model"]')).toHaveValue('anthropic/claude-sonnet-5.5');
  await page.evaluate(()=>{
    const reply=(window as any).bootstrapReply;
    reply.snapshots.model_setup.managed_ai={...reply.snapshots.model_setup.managed_ai,has_key:true,
      models:{enabled:false,exists:true,model:'anthropic/claude-sonnet-5.5'}};
  });
  await page.locator('#model-box-endpoint-endpoint-1').getByRole('button',{name:'Disable'}).click();
  await expect(oneClickForm.getByRole('button',{name:'Reconnect with console.dezk.ai'})).toBeVisible();
  await page.locator('#model-box-managed-ai').getByLabel('Use for Models').check();
  await expect(oneClickForm.locator('input[name="enable_models"]')).toHaveValue('on');
  await expect(firstModel).toHaveCount(0);
  await expect(page.locator('#model-box-managed-ai [name="model"]')).toHaveCount(0);
  // A save that did not connect Web search keeps the choices for the next try; a good save shows the saved ones.
  const managedBox=page.locator('#model-box-managed-ai'),searchChoice=managedBox.getByLabel('Use for Web search');
  await searchChoice.check();
  for(const reply of [{ok:false,notice:'Web search was not updated: the key was refused.'},{ok:true,notice:'Saved Dezk Managed AI settings.'}]){
    await page.evaluate(value=>{(window as any).postReply=value;},reply);
    await managedBox.getByRole('button',{name:'Update Dezk Managed AI'}).click();
    await expect(managedBox.getByRole(reply.ok?'status':'alert')).toHaveText(reply.notice);
    await expect(searchChoice).toBeChecked({checked:!reply.ok});
    await expect(managedBox.getByLabel('Use for Models')).toBeChecked({checked:!reply.ok});
  }
});

test('Models Add has Cancel, and a new display name submits without asking',async({page})=>{
  await modelsFlowShell(page,true,'add');
  await page.locator('#model-endpoint-form').getByRole('button',{name:'Cancel',exact:true}).click();
  await expect(page.locator('#model-box-add')).toHaveCount(0);
  await page.getByRole('button',{name:'+ Add a model'}).click();
  await page.getByLabel('Provider').selectOption('own');
  await page.getByLabel('Name shown to members').fill('Another model');
  await page.getByLabel('Context window (tokens)').fill('65536');
  await page.getByLabel('Maximum response (tokens)').fill('1024');
  await page.getByLabel('API address',{exact:true}).fill('http://10.0.0.6:8888/v1');
  await page.getByLabel('Model ID',{exact:true}).fill('gemma');
  // Owner, 2026-11-12: a refused add shows its error in the open form, with the values kept.
  await page.evaluate(()=>{
    const setup=JSON.parse(document.getElementById('model-setup-data')!.textContent!);
    (window as any).bootstrapReply={notices:{settings:'Server unreachable.'},snapshots:{model_setup:{...setup,task:'add',draft:{error:'Server unreachable.',
      values:{label:'Another model',kind:'openai',base_url:'http://10.0.0.6:8888/v1',model:'gemma',context_tokens:'65536',max_output_tokens:'1024',enabled:'on'}}}}};
  });
  await page.locator('#model-endpoint-form').getByRole('button',{name:'Add model',exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted?.body.label)).toBe('Another model');
  const refused=page.getByRole('alert').filter({hasText:'Changes were not saved.'});
  await expect(refused).toContainText('Server unreachable.');
  // Owner, 2026-11-22: a refused save reads as an error, in the danger colour, not as a note.
  await expect(refused).toHaveCSS('border-left-color','rgb(255, 107, 94)');
  await expect(page.locator('#model-box-add > details')).toHaveAttribute('open','');
  await expect(page.getByLabel('Name shown to members')).toHaveValue('Another model');
  await expect(page.getByLabel('Model ID',{exact:true})).toHaveValue('gemma');
});

test('Models Manage separates the company default from other enabled models',async({page},testInfo)=>{
  const base={kind:'anthropic',kind_label:'Anthropic',base_url:'https://api.anthropic.com',context_tokens:200000,max_output_tokens:2048,use_key:true,revision:1,digest:'',tested:'',registered:'today',key:null,actions:{select:'/s',test:'/t',enable:'/e'}};
  const used={...base,id:'used',label:'anthropic',model:'claude-sonnet-5',test_ok:true,generation:{status:'passed',response:'OK <script>untrusted output</script>'},enabled:true,selectable:true,reason:'',selected:true,test_text:'Reachable, model present.'};
  await modelsFlowShell(page,true,'manage',[
    {...base,id:'retired',label:'Haiku live',model:'claude-haiku-4-5',test_ok:false,generation:{status:'not-run',connection_error:'The key could not be loaded for this test. Try again in a minute.'},enabled:true,selectable:false,reason:'Unavailable: its key is retired.',selected:false,test_text:'Never tested.'},
    {...base,id:'off',label:'Opus diagnostic',model:'claude-opus-5-5',enabled:false,selectable:false,reason:'Disabled.',selected:false,test_text:'Never tested.'},
    used]);
  const card=(id:string)=>page.locator('#model-endpoint-'+id);
  const state=(id:string)=>page.locator(`#model-box-endpoint-${id} .connector-status`);
  await expect(state('endpoint-1')).toContainText('Enabled');
  const open=(id:string)=>page.locator(`#model-box-endpoint-${id} > details > summary`).click();
  await open('endpoint-1');
  await expect(card('endpoint-1').getByText('Context window: 131,072 tokens · Maximum response: 2,048 tokens · Prompt caching: on your server',{exact:true})).toBeVisible();
  await expect(card('endpoint-1').getByRole('button',{name:'Set as company default'})).toBeEnabled();
  await expect(state('retired')).toContainText('Unavailable');
  await expect(card('retired').getByRole('button',{name:'Set as company default'})).toHaveCount(0);
  await expect(state('off')).toContainText('Disabled');
  await expect(card('off').getByRole('button',{name:'Set as company default'})).toHaveCount(0);
  await expect(state('used')).toContainText('Company default');
  await expect(card('used')).toContainText('Default for agents that inherit it');
  await expect(card('used')).toContainText('Reachable, model present.');
  await expect(card('retired')).toContainText('The key could not be loaded for this test.');
  await open('used');
  await expect(card('used').getByRole('status')).toContainText('Test prompt: Passed');
  await expect(card('used').locator('.model-test-result pre')).toHaveText('OK <script>untrusted output</script>');
  await expect(card('used').locator('.model-test-result script')).toHaveCount(0);
  await open('retired');
  await expect(card('retired').getByRole('alert').filter({hasText:'Connectivity:'})).toContainText('could not be loaded');
  await expect(card('retired').locator('.model-test-error')).toHaveCSS('border-top-style','solid');
  await expect(card('retired').locator('.model-test-error')).toContainText('Test prompt: Not run');
  await open('endpoint-1');
  await card('endpoint-1').getByRole('button',{name:'Test model',exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted)).toEqual({action:'/models/test',body:{csrfmiddlewaretoken:'csrf',endpoint:'endpoint-1',prompt:'1'}});
  await open('retired');
  await card('retired').screenshot({path:testInfo.outputPath('model-test-error.png')});
  await open('used');
  await card('used').screenshot({path:testInfo.outputPath('model-test-response.png')});
  await open('endpoint-1');
  await card('endpoint-1').getByRole('button',{name:'Set as company default'}).click();
  expect(await page.evaluate(()=>(window as any).submitted)).toEqual({action:'/models/select',body:{csrfmiddlewaretoken:'csrf',transport:'endpoint',local_model:'',endpoint:'endpoint-1'}});
  await expect(state('used')).toHaveText('Company default');
  await expect(page.locator('#model-choice option[value="default"]')).toHaveText('Deployment default');
  // ADR 0310 (2026-12-11): tuning freshness badges, bulk tuning of only untuned/stale enabled models,
  // and opt-out auto-tune on Add model.
  const tuneBase={...base,actions:{...base.actions,tune:'/models/tune',apply_tune:'/models/tune/apply'}};
  await modelsFlowShell(page,true,'manage',[
    {...tuneBase,id:'tuned-1',label:'Tuned Opus',registration_label:'tuned-opus',enabled:true,
      rates:{input:3450000,output:17250000,cache_read:345000},
      tuning_state:{status:'tuned',needs_tuning:false,summary:'Tuned for the current model configuration.',pending_count:0,suite_version:1}},
    {...tuneBase,id:'stale-1',label:'Stale Sonnet',registration_label:'stale-sonnet',enabled:true,
      tuning_state:{status:'stale',needs_tuning:true,summary:'Model settings changed since last tuning.',pending_count:0,suite_version:1},
      tuning:{tested:'earlier by Alice',report:{status:'completed',message:'Completed 4 tuning probes: 1 setting change recommended.',rounds_run:4,elapsed_ms:900,probes:[],advisories:[],
        recommendations:[{field:'strict_tool_rules',label:'Strict tool rules',current:true,recommended:false,changed:true,reason:'Passed without strict rules.'}]}}},
    {...tuneBase,id:'untuned-1',label:'New Haiku',registration_label:'new-haiku',enabled:true,
      tuning_state:{status:'untuned',needs_tuning:true,summary:'This model has not been tuned yet.',pending_count:0,suite_version:1}},
    {...tuneBase,id:'failed-1',label:'Broken Local',registration_label:'broken-local',enabled:true,test_ok:false,
      tuning_state:{status:'untuned',needs_tuning:true,summary:'This model has not been tuned yet.',pending_count:0,suite_version:1}},
    {...tuneBase,id:'disabled-1',label:'Off Model',registration_label:'off-model',enabled:false,selectable:false,
      tuning_state:{status:'untuned',needs_tuning:true,summary:'This model has not been tuned yet.',pending_count:0,suite_version:1}},
  ]);
  await open('tuned-1');
  await expect(card('tuned-1').locator('.model-card-pricing')).toContainText('Pricing: $3.45 in · $17.25 out per M tokens · $0.345 cache read');
  await expect(state('tuned-1')).toContainText('Tuned');
  await expect(state('stale-1')).toContainText('Needs re-tuning');
  await expect(state('untuned-1')).toContainText('Not tuned');
  await open('stale-1');
  await expect(card('stale-1')).toContainText('Run Tune settings again before applying changes.');
  await expect(card('stale-1').getByRole('button',{name:/Apply selected/})).toHaveCount(0);
  await page.evaluate(()=>{
    const orig=window.fetch.bind(window);
    (window as any).tunePosts=[];
    window.fetch=(async(input:RequestInfo|URL,init?:RequestInit)=>{
      const url=String(input instanceof Request?input.url:input);
      if(url.endsWith('/models/tune')&&init?.body instanceof FormData){
        const body=Object.fromEntries(init.body.entries());
        (window as any).tunePosts.push({endpoint:String(body.endpoint||''),auto_apply:body.auto_apply??null});
        return new Response('',{status:200});
      }
      return orig(input,init);
    }) as typeof window.fetch;
  });
  const bulkTune=page.getByRole('region',{name:'Untuned models'});
  await expect(bulkTune).toContainText('2 enabled models need tuning');
  await expect(bulkTune).toContainText('Stale Sonnet, New Haiku');
  await expect(bulkTune).toContainText('1 untuned model failed its last test and is skipped: Broken Local');
  await expect(bulkTune).toContainText('Apply recommended settings automatically');
  await expect(bulkTune).not.toContainText('ergonomic');
  await page.getByRole('button',{name:'Tune 2 untuned models'}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).tunePosts.length)).toBe(2);
  expect(await page.evaluate(()=>(window as any).tunePosts)).toEqual([
    {endpoint:'stale-1',auto_apply:'1'},
    {endpoint:'untuned-1',auto_apply:'1'},
  ]);
  // Add a model has "Tune settings automatically" checked by default and runs tune with auto_apply=1 after save.
  await page.getByRole('button',{name:'+ Add a model'}).click();
  const autoBox=page.locator('#model-endpoint-form input[name="auto_tune"]');
  await expect(autoBox).toBeChecked();
  await page.evaluate(()=>{
    const data=JSON.parse(document.getElementById('model-setup-data')!.textContent!);
    const added={...data.endpoints[0],id:'added-auto-1',label:'Auto Model',registration_label:'auto-model',enabled:true,
      actions:{...data.endpoints[0].actions,tune:'/models/tune',apply_tune:'/models/tune/apply'},
      tuning_state:{status:'untuned',needs_tuning:true,summary:'This model has not been tuned yet.',pending_count:0,suite_version:1}};
    data.endpoints.push(added);
    (window as any).bootstrapReply={snapshots:{model_setup:data},notices:{settings:'Tuning of Auto Model: Completed 4 tuning probes. Applied 1 recommended setting.'}};
  });
  await page.getByLabel('Provider').selectOption('own');
  await page.getByLabel('Name shown to members').fill('Auto Model');
  await page.getByLabel('API address',{exact:true}).fill('http://10.0.0.9:8888/v1');
  await page.getByLabel('Model ID',{exact:true}).fill('qwen-auto');
  await page.getByLabel('Context window (tokens)').fill('65536');
  await page.getByLabel('Maximum response (tokens)').fill('4096');
  await page.locator('#model-endpoint-form').getByRole('button',{name:'Add model',exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).tunePosts.length)).toBe(3);
  expect(await page.evaluate(()=>(window as any).tunePosts[2])).toEqual({endpoint:'added-auto-1',auto_apply:'1'});
});

test('Models Manage edits a registered model as a prefilled replacement revision',async({page})=>{
  await modelsFlowShell(page,true,'manage');
  await page.locator('#model-box-endpoint-endpoint-1 > details > summary').click();
  await expect(page.locator('#model-box-endpoint-endpoint-1 .model-facts')).toContainText('API addresshttp://10.0.0.5:8888/v1');
  await page.getByRole('button',{name:'Edit Team vLLM'}).click();
  await expect(page.locator('#model-box-endpoint-endpoint-1 .model-edit-head')).toContainText('Editing Team vLLM');
  await expect(page.getByLabel('Name shown to members')).toHaveValue('Team vLLM');
  await expect(page.getByLabel('Name shown to members')).toBeEditable();
  await expect(page.getByLabel('Provider')).toHaveValue('own');
  await expect(page.getByLabel('Server software')).toHaveValue('openai');
  // Owner, 2026-11-13: the server keeps the origin and adds /v1 to each call; the form shows the address with /v1.
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('http://10.0.0.5:8888/v1');
  await expect(page.getByLabel('Model ID',{exact:true})).toHaveValue('qwen3.8-flash-next');
  await page.getByLabel('Model ID',{exact:true}).fill('qwen3.8-flash-next-v2');
  await expect(page.getByLabel('Context window (tokens)')).toBeVisible();
  await expect(page.getByLabel('Context window (tokens)')).toHaveValue('131072');
  await expect(page.getByLabel('Maximum response (tokens)')).toHaveValue('2048');
  await expect(page.getByLabel('Other service or your own server key')).toHaveValue('key-spark');
  // ADR 0289: empty keeps the tested default; a set step limit is sent with the save.
  await expect(page.getByLabel('Run time (seconds)')).toHaveValue('');
  await page.getByLabel('Step limit').fill('40');
  await page.getByText('Advanced sampling').click();
  await page.getByLabel('Temperature').fill('0.6');
  // ADR 0289: Strict tool rules are on unless an administrator turns them off for this model.
  await expect(page.getByLabel('Strict tool rules')).toHaveValue('on');
  await page.getByLabel('Strict tool rules').selectOption('off');
  await expect(page.getByLabel('Skill list')).toHaveValue('described');
  await page.getByLabel('Skill list').selectOption('matches');
  await expect(page.getByLabel('Compact at (% of context window)')).toHaveValue('');
  await page.getByLabel('Compact at (% of context window)').fill('70');
  await expect(page.getByLabel('Cache warm-up')).toHaveValue('off');
  await page.getByLabel('Cache warm-up').selectOption('on');
  await expect(page.getByLabel('Check before ending')).toHaveValue('off');
  await page.getByLabel('Check before ending').selectOption('on');
  await expect(page.getByLabel('Maximum corrections per turn')).toHaveValue('');
  await page.getByLabel('Maximum corrections per turn').fill('3');
  await page.evaluate(()=>{
    const raw=JSON.parse(document.getElementById('model-setup-data')!.textContent!);
    const ep=raw.endpoints[0];
    raw.endpoints=[{...ep,id:'endpoint-1-v2',model:'qwen3.8-flash-next-v2',revision:3,selected:true}];
    (window as any).bootstrapReply={
      shell:{models_current_label:'Team vLLM — qwen3.8-flash-next-v2',model_selection_available:true},
      snapshots:{
        models:{
          selected:'endpoint:endpoint-1-v2',
          action:'/models/select',
          choices:[
            {id:'endpoint:other',label:'Other model — other-1',source:'Registered models',transport:'endpoint',local_model:'',endpoint:'other',warning:'',disabled:false},
            {id:'endpoint:endpoint-1-v2',label:'Team vLLM — qwen3.8-flash-next-v2',source:'Registered models',transport:'endpoint',local_model:'',endpoint:'endpoint-1-v2',warning:'',disabled:false},
          ],
        },
        model_setup:raw,
      },
      notices:{settings:''},
    };
  });
  await page.getByRole('button',{name:'Save changes'}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted)).toEqual({action:'/models/add',body:{csrfmiddlewaretoken:'csrf',endpoint:'endpoint-1',kind:'openai',label:'Team vLLM',base_url:'http://10.0.0.5:8888/v1',model:'qwen3.8-flash-next-v2',model_key:'key-spark',context_tokens:'131072',max_output_tokens:'2048',enabled:'on',reads_images:'off',round_limit:'40',run_seconds:'',sampling_temperature:'0.6',sampling_top_p:'',sampling_top_k:'',sampling_min_p:'',sampling_presence_penalty:'',strict_tool_rules:'off',skill_list:'matches',compact_at:'70',cache_warmup:'on',check_ending:'on',correction_limit:'3'}});
  await expect(page.locator('#model-box-default .connector-status')).toHaveText('Team vLLM — qwen3.8-flash-next-v2');
  await page.locator('#model-box-default > details > summary').click();
  await expect(page.locator('#model-choice')).toHaveValue('endpoint:endpoint-1-v2');
  await expect(page.locator('#model-selection-form .model-unsaved')).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Save company default'})).toBeDisabled();
});

test('Models restores a failed edit with its entered values and a focused visible error',async({page})=>{
  await modelsFlowShell(page,true,'add',[],{values:{endpoint:'endpoint-1',label:'Friendly model',kind:'openai',base_url:'http://10.0.0.5:8888',model:'qwen3.8-flash-next',context_tokens:'4096',max_output_tokens:'4096',use_key:'on',enabled:'on'},error:'The maximum reply length must be smaller than the context size.'});
  const saved=page.getByRole('alert').filter({hasText:'Changes were not saved.'});
  await expect(saved).toContainText('The maximum reply length');
  await expect(saved).toBeFocused();
  await expect(page.getByLabel('Name shown to members')).toHaveValue('Friendly model');
  await expect(page.getByLabel('Maximum response (tokens)')).toHaveValue('4096');
  // The limits are checked as they are typed; there is no Check limits button.
  await expect(page.getByRole('button',{name:'Check limits'})).toHaveCount(0);
  await expect(page.getByRole('alert').filter({hasText:'Enter whole numbers'})).toBeVisible();
  await page.getByLabel('Maximum response (tokens)').fill('1e3');
  await expect(page.getByRole('alert').filter({hasText:'Enter whole numbers'})).toBeVisible();
  await page.getByLabel('Maximum response (tokens)').fill('1024');
  await expect(page.getByRole('status').filter({hasText:'tokens remain'})).toContainText('3,072 tokens remain');
  await expect(page.getByRole('status').filter({hasText:'tokens remain'})).toContainText('Provider capacity is not verified');
  await page.getByRole('button',{name:'Save changes',exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted?.body.endpoint)).toBe('endpoint-1');
});

test('Models removal asks first and leaves keys outside its submitted fields',async({page})=>{
  await modelsFlowShell(page,true,'manage');
  const card=page.locator('#model-endpoint-endpoint-1');
  await expect(card).toContainText('Uses company key GPU vLLM · version 1');
  await page.locator('#model-box-endpoint-endpoint-1 > details > summary').click();
  await card.getByRole('button',{name:'Remove',exact:true}).click();
  await expect(card).toContainText('Company, group and review defaults that use it become unavailable');
  await expect(card).toContainText('Agents with a saved choice of this model follow their permitted default');
  expect(await page.evaluate(()=>(window as any).submitted)).toBeUndefined();
  await card.getByRole('button',{name:'Keep model',exact:true}).click();
  await card.getByRole('button',{name:'Remove',exact:true}).click();
  await card.getByRole('button',{name:'Remove model',exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted)).toEqual({action:'/models/endpoint-1/remove',body:{csrfmiddlewaretoken:'csrf'}});
});

test('Models identifies known families without branding an arbitrary compatible server as OpenAI',async({page})=>{
  const families=[['anthropic','claude-haiku-4-5-20251001','Anthropic'],['bedrock-claude','us.anthropic.claude-sonnet-4-5-20250929-v1:0','Anthropic'],['gpt','gpt-5.5','OpenAI'],['deepseek','deepseek-ai/DeepSeek-R1','DeepSeek'],['gemini','gemini-2.5-pro','Gemini'],['gemma','gemma4:26b','Gemma'],['llama','meta-llama/Llama-3.1','Llama'],['mistral','mistralai/Mistral-Small','Mistral'],['unknown','private-model','']];
  const extra=families.map(([id,model])=>({id,label:`Fixture ${id}`,kind:'openai',kind_label:'Compatible server',base_url:'https://models.example.test',model,context_tokens:65536,max_output_tokens:2048,use_key:false,enabled:true,revision:1,selectable:true,reason:'',selected:false,digest:'',test_text:'Never tested.',tested:'',key:null,registered:'today',actions:{select:'/s',test:'/t',enable:'/e'}}));
  await modelsFlowShell(page,true,'manage',extra);
  await expect(page.locator('#model-box-endpoint-endpoint-1').getByRole('img',{name:'Qwen model family'})).toBeVisible();
  for (const [id,,family] of families) {
    const card=page.locator('#model-box-endpoint-'+id);
    if(family) await expect(card.getByRole('img',{name:family+' model family'})).toHaveCount(1);
    else await expect(card.getByRole('img')).toHaveCount(0);
  }
  await page.setViewportSize({width:390,height:844});
  expect(await page.locator('#settings').evaluate(el=>el.scrollWidth<=el.clientWidth)).toBe(true);
});

test('Models allows a name-only save while the original Anthropic key is unavailable',async({page})=>{
  await modelsFlowShell(page,false,'manage',[{id:'retired-name',label:'Unavailable Haiku',kind:'anthropic',kind_label:'Anthropic',base_url:'https://api.anthropic.com',model:'claude-haiku-4-5-20251001',context_tokens:200000,max_output_tokens:4096,use_key:true,enabled:true,revision:1,selectable:false,reason:'Its key is retired.',selected:false,digest:'',test_text:'Never tested.',tested:'',key:{id:'old-key',version:1,state:'Retired',named_key:'key-old',name:'Old Anthropic'},registered:'today',actions:{select:'/s',test:'/t',enable:'/e'}}],null,
    [{id:'key-old',name:'Old Anthropic',provider:'anthropic',provider_label:'Anthropic',default:true,state:'retired',version:null,key_id:null,workspace:null,registered:'',models:['Unavailable Haiku'],stale_models:['Unavailable Haiku']}]);
  await page.locator('#model-box-endpoint-retired-name > details > summary').click();
  await page.getByRole('button',{name:'Edit Unavailable Haiku',exact:true}).click();
  await page.getByLabel('Name shown to members',{exact:true}).fill('Friendly Haiku');
  await expect(page.getByRole('button',{name:'Save changes',exact:true})).toBeEnabled();
  await expect(page.getByLabel('Anthropic (Claude) key')).toHaveValue('key-old');
  await expect(page.getByText('A name-only change keeps it.',{exact:false})).toBeVisible();
  await page.getByRole('button',{name:'Save changes',exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted?.body.label)).toBe('Friendly Haiku');
  const submitted=await page.evaluate(()=>(window as any).submitted);
  expect(submitted.body.model_key).toBe('key-old');
  expect(submitted.body.endpoint).toBe('retired-name');
});

test('Models asks for a new key when a required key type has none, and keeps no secret after sign-out',async({page})=>{
  await modelsFlowShell(page,false,'add');
  await page.getByLabel('Provider').selectOption('anthropic');
  await expect(page.getByLabel('Anthropic (Claude) key')).toHaveValue('new');
  const form=page.locator('#model-endpoint-form');
  await expect(form.getByLabel('Key name',{exact:true})).toBeVisible();
  await form.getByLabel('API key',{exact:true}).fill('synthetic-key-not-to-retain');
  await expect(page.locator('#model-endpoint-form').getByRole('button',{name:'Add model',exact:true})).toBeEnabled();
  await page.evaluate(()=>window.dispatchEvent(new Event('platform-signed-out')));
  await expect(page.locator('#model-setup-view')).toBeEmpty();
  await page.evaluate(()=>window.dispatchEvent(new Event('platform-signed-out')));
});

test('Keys lists named keys, rotates one, saves its stale models and adds another',async({page})=>{
  await modelsFlowShell(page,true,'keys',[],null,[
    {id:'key-spark',name:'GPU vLLM',provider:'openai',provider_label:'OpenAI-compatible',default:true,state:'active',version:3,key_id:'spark',workspace:'gpu-lab',registered:'today by Admin',models:['Team vLLM','Qwen small'],stale_models:['Team vLLM','Qwen small']},
    {id:'key-lab',name:'lab vLLM',provider:'openai',provider_label:'OpenAI-compatible',default:false,deletable:true,state:'active',version:4,key_id:'lab',workspace:'lab',registered:'today by Admin',models:[],stale_models:[]}]);
  const keys=page.locator('#model-keys-section');
  const ownCard=keys.locator('.model-provider-card[data-provider="own"]');
  await expect(page.locator('#model-key-add-section')).toHaveCount(0);
  const spark=ownCard.locator('#model-key-key-spark');
  await expect(spark.locator('details')).toHaveAttribute('open','');
  await expect(spark).toContainText('Team vLLM, Qwen small still use an earlier version and are unavailable.');
  await spark.getByRole('button',{name:'Save these 2 models with the new version'}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted)).toEqual({action:'/keys/rebind',body:{csrfmiddlewaretoken:'csrf',model_key:'key-spark'}});
  const lab=ownCard.locator('#model-key-key-lab');
  await lab.locator('summary').click();
  await expect(lab).toContainText('No models');
  await expect(lab.getByRole('button',{name:/Save .* with the new version/})).toHaveCount(0);
  await lab.getByRole('button',{name:'Rotate key'}).click();
  await lab.getByLabel('New secret for lab vLLM').fill('synthetic-rotated');
  await lab.getByRole('button',{name:'Save new version'}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted)).toEqual({action:'/keys/register',body:{csrfmiddlewaretoken:'csrf',model_key:'key-lab',api_key:'synthetic-rotated'}});
  await expect(lab.getByLabel('New secret for lab vLLM')).toHaveValue('');
  await lab.getByRole('button',{name:'Retire lab vLLM'}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted)).toEqual({action:'/keys/disable',body:{csrfmiddlewaretoken:'csrf',model_key:'key-lab'}});
  // ADR 0199: rename and default change post only the key and the new value.
  await lab.getByRole('button',{name:'Rename',exact:true}).click();
  await lab.getByLabel('New name for lab vLLM').fill('Lab server');
  await lab.getByRole('button',{name:'Save name'}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted)).toEqual({action:'/keys/rename',body:{csrfmiddlewaretoken:'csrf',model_key:'key-lab',name:'Lab server'}});
  await lab.getByRole('button',{name:'Make lab vLLM the default OpenAI-compatible key'}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted)).toEqual({action:'/keys/default',body:{csrfmiddlewaretoken:'csrf',model_key:'key-lab'}});
  await expect(spark.getByRole('button',{name:/^Make .* default/})).toHaveCount(0);
  // An unused, non-default key can be deleted after a confirmation; a key in use says what to do first.
  await expect(spark.getByRole('button',{name:'Delete GPU vLLM'})).toHaveCount(0);
  await expect(spark).toContainText('To delete this key, make another key the default first.');
  await lab.getByRole('button',{name:'Delete lab vLLM'}).click();
  await lab.getByRole('group',{name:'Confirm deleting lab vLLM'}).getByRole('button',{name:'Delete lab vLLM'}).click();
  expect(await page.evaluate(()=>(window as any).submitted)).toEqual({action:'/keys/delete',body:{csrfmiddlewaretoken:'csrf',model_key:'key-lab'}});
  await page.getByRole('button',{name:'+ Add a key'}).click();
  await expect(page.locator('#model-key-add-section > details')).toHaveAttribute('open','');
  await page.getByLabel('Key type').selectOption('anthropic');
  await keys.getByLabel('Key name',{exact:true}).fill('Anthropic research');
  await keys.getByLabel('Secret',{exact:true}).fill('sk-ant-synthetic');
  // A refusal the page has no words for keeps the form open with its message, also when another administrator's new
  // key and notice arrive in the same refresh: only the key that this post's own answer names closes the form.
  await page.evaluate(()=>{
    const setup=JSON.parse(document.getElementById('model-setup-data')!.textContent!);
    setup.model_keys=[...setup.model_keys,{id:'key-other',name:'Their key',provider:'anthropic',provider_label:'Anthropic',default:false,state:'active',version:1,key_id:'o',workspace:'',registered:'today by Another Admin',models:[],stale_models:[]}];
    // An unrelated model draft in the same refresh does not take over the key form's answer.
    setup.draft={error:'Server unreachable.',values:{label:'Another model',kind:'openai',base_url:'http://10.0.0.6:8888/v1',model:'gemma',context_tokens:'65536',max_output_tokens:'1024',enabled:'on'}};
    // The bootstrap's notice and key belong to another request; this post's own answer is the refusal.
    (window as any).bootstrapReply={snapshots:{model_setup:setup},notices:{settings:'Key Their key added.'}};
    (window as any).postReply={notice:'Enter the workspace that the key belongs to.',saved_key:null};
  });
  await page.getByRole('button',{name:'Add key',exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted)).toEqual({action:'/keys/register',body:{csrfmiddlewaretoken:'csrf',provider:'anthropic',name:'Anthropic research',api_key:'sk-ant-synthetic'}});
  await expect(page.locator('#model-key-add-section')).toContainText('Enter the workspace that the key belongs to.');
  await expect(page.locator('#model-key-add-section > details')).toHaveAttribute('open','');
  await expect(keys.getByLabel('Key name',{exact:true})).toHaveValue('Anthropic research');
  // A saved key closes the form even when its name has a word such as "failed" in it.
  await page.evaluate(()=>{
    const setup=JSON.parse(document.getElementById('model-setup-data')!.textContent!);
    setup.model_keys=[...setup.model_keys,{id:'key-other',name:'Their key',provider:'anthropic',provider_label:'Anthropic',default:false,state:'active',version:1,key_id:'o',workspace:'',registered:'today by Another Admin',models:[],stale_models:[]},{id:'key-new',name:'failed experiments',provider:'anthropic',provider_label:'Anthropic',default:false,state:'active',version:1,key_id:'n',workspace:'',registered:'today by Admin',models:[],stale_models:[]}];
    (window as any).bootstrapReply={snapshots:{model_setup:setup},notices:{settings:null}};
    (window as any).postReply={notice:'Key failed experiments added.',saved_key:'key-new'};
  });
  await keys.getByLabel('Key name',{exact:true}).fill('failed experiments');
  await keys.getByLabel('Secret',{exact:true}).fill('sk-ant-synthetic');
  await page.getByRole('button',{name:'Add key',exact:true}).click();
  await expect(keys.locator('.model-provider-card[data-provider="anthropic"] #model-key-key-new')).toBeVisible();
  await expect(page.locator('#model-key-add-section')).toHaveCount(0);
  // Opening "+ Add a key" after an Anthropic add resets the type to OpenAI-compatible and Cancel closes the form cleanly.
  await page.getByRole('button',{name:'+ Add a key'}).click();
  await expect(page.locator('#model-key-add-type')).toHaveValue('openai');
  await expect(page.locator('#model-key-add-secret')).toHaveValue('');
  await page.locator('#model-key-add-section').getByRole('button',{name:'Cancel',exact:true}).click();
  await expect(page.locator('#model-key-add-section')).toHaveCount(0);
  // Adding an AWS Bedrock key serializes structured fields to compact JSON and clears secrets on save.
  await page.getByRole('button',{name:'+ Add a key'}).click();
  await page.getByLabel('Key type').selectOption('aws-bedrock');
  await keys.getByLabel('Key name',{exact:true}).fill('Bedrock team');
  await keys.getByLabel('Access Key ID',{exact:true}).fill('AKIAIOSFODNN7EXAMPLE');
  await keys.getByLabel('Secret Access Key',{exact:true}).fill('bedrockSecretExample');
  await keys.getByLabel('Session Token (optional)',{exact:true}).fill('sessionTokenExample');
  await keys.getByLabel('IAM Role ARN (optional)',{exact:true}).fill('arn:aws:iam::123456789012:role/BedrockRole');
  await keys.getByLabel('External ID (optional)',{exact:true}).fill('ext-123');
  await expect(keys.locator('#model-key-add-form .bedrock-credentials input[type="hidden"][name="api_key"]')).toHaveCount(0);
  const addBedrockHtml=await keys.locator('#model-key-add-form .bedrock-credentials').innerHTML();
  expect(addBedrockHtml).not.toContain('bedrockSecretExample');
  expect(addBedrockHtml).not.toContain('sessionTokenExample');
  await page.evaluate(()=>{
    const setup=JSON.parse(document.getElementById('model-setup-data')!.textContent!);
    setup.model_keys=[...setup.model_keys,{id:'key-bedrock-new',name:'Bedrock team',provider:'aws-bedrock',provider_label:'AWS Bedrock',default:true,state:'active',version:1,key_id:'AKIA…MPLE',workspace:'Bedrock team',registered:'today by Admin',models:[],stale_models:[]}];
    (window as any).bootstrapReply={snapshots:{model_setup:setup},notices:{settings:null}};
    (window as any).postReply={notice:'AWS Bedrock key AKIA…MPLE saved as Bedrock team, version 1.',saved_key:'key-bedrock-new'};
  });
  await page.getByRole('button',{name:'Add key',exact:true}).click();
  const bedrockCard=keys.locator('.model-provider-card[data-provider="aws-bedrock"] #model-key-key-bedrock-new');
  await expect(bedrockCard).toBeVisible();
  await expect(bedrockCard.locator('> details')).toHaveAttribute('open','');
  await expect(page.locator('#model-key-add-section')).toHaveCount(0);
  const bedrockKeySubmitted=await page.evaluate(()=>(window as any).submitted);
  expect(bedrockKeySubmitted.action).toBe('/keys/register');
  expect(bedrockKeySubmitted.body.provider).toBe('aws-bedrock');
  expect(bedrockKeySubmitted.body.name).toBe('Bedrock team');
  expect(JSON.parse(bedrockKeySubmitted.body.api_key)).toEqual({
    mode:'access_key',access_key_id:'AKIAIOSFODNN7EXAMPLE',secret_access_key:'bedrockSecretExample',
    session_token:'sessionTokenExample',role_arn:'arn:aws:iam::123456789012:role/BedrockRole',external_id:'ext-123',
  });
  // Rotating an AWS Bedrock key serializes the new credentials and clears secrets on submit.
  await bedrockCard.getByRole('button',{name:'Rotate key'}).click();
  await bedrockCard.getByLabel('Access Key ID',{exact:true}).fill('TESTBEDROCKKEY000002');
  await bedrockCard.getByLabel('Secret Access Key',{exact:true}).fill('rotated-synthetic-bedrock-secret');
  await expect(bedrockCard.locator('.bedrock-credentials input[type="hidden"][name="api_key"]')).toHaveCount(0);
  expect(await bedrockCard.locator('.bedrock-credentials').innerHTML()).not.toContain('rotated-synthetic-bedrock-secret');
  await bedrockCard.getByRole('button',{name:'Save new version'}).click();
  await expect(bedrockCard.getByLabel('Secret Access Key',{exact:true})).toHaveValue('');
  await expect(bedrockCard.getByLabel('Session Token (optional)',{exact:true})).toHaveValue('');
  const bedrockRotate=await page.evaluate(()=>(window as any).submitted);
  expect(bedrockRotate.action).toBe('/keys/register');
  expect(bedrockRotate.body.model_key).toBe('key-bedrock-new');
  expect(JSON.parse(bedrockRotate.body.api_key)).toEqual({
    mode:'access_key',access_key_id:'TESTBEDROCKKEY000002',secret_access_key:'rotated-synthetic-bedrock-secret',
  });
  await page.setViewportSize({width:375,height:812});
  expect(await page.locator('#settings').evaluate(el=>el.scrollWidth<=el.clientWidth)).toBe(true);
});

test('Models type-specific setup fits a phone with its connection details open',async({page})=>{
  await page.setViewportSize({width:375,height:812});await modelsFlowShell(page,true,'add');
  await page.locator('#model-endpoint-form summary').filter({hasText:'Connection details'}).click();
  await expect(page.getByLabel('Context window (tokens)')).toBeVisible();
  await page.getByLabel('Maximum response (tokens)').fill('2048');
  await page.getByLabel('Available for selection').uncheck();
  expect(await page.locator('#settings').evaluate(el=>el.scrollWidth<=el.clientWidth)).toBe(true);
  await page.screenshot({path:'/tmp/models-flows-phone.png',fullPage:true});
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

test('hash routes keep conversation links and open only known drawers and tabs', () => {
  const id = '00000000-0000-4000-8000-000000000001';
  expect(parseRoute('#conversation=' + id)).toEqual({conversation: id, drawer: null, tab: null, room: null, section: null, panes: [], popout: false});
  expect(parseRoute('#conversation=' + id + '&drawer=settings&tab=groups')).toEqual({conversation: id, drawer: 'settings', tab: 'groups', room: null, section: null, panes: [], popout: false});
  expect(parseRoute('#conversation=not-a-uuid&drawer=admin&tab=secrets&room=x')).toEqual({conversation: null, drawer: null, tab: null, room: null, section: null, panes: [], popout: false});
  expect(parseRoute('')).toEqual({conversation: null, drawer: null, tab: null, room: null, section: null, panes: [], popout: false});
  const edit='#drawer=settings&tab=connectors&edit_connector=gitlab_mcp';
  expect(formatRoute(parseRoute(edit))).toBe(edit.slice(1));
  expect(parseRoute('#drawer=settings&tab=connectors&edit_connector=../foreign').editConnector).toBeUndefined();
  expect(parseRoute('#drawer=settings&tab=network&edit_connector=docs').editConnector).toBeUndefined();
  expect(parseRoute('#conversation=' + id + '&room=' + id).room).toBe(id);
  expect(formatRoute({conversation: id, room: id})).toBe('conversation=' + id + '&room=' + id);
  expect(formatRoute({conversation: id, drawer: 'activity'})).toBe('conversation=' + id + '&drawer=activity');
  // docs/editions.md: a Company page, an Admin tab or an old drawer name of an extension is a known name only when the
  // extension registers its entry. The open edition registers none, so such a name opens nothing.
  expect(formatRoute({conversation: id, drawer: 'reports'})).toBe('conversation=' + id);
  expect(parseRoute('#drawer=settings&tab=metrics')).toMatchObject({drawer: 'settings', tab: null});
  expect(parseRoute('#drawer=gadgets').drawer).toBe(null);
  register([{slot: 'shell.drawer', id: 'reports'}, {slot: 'settings.tab', id: 'metrics'},
    {slot: 'account.page', id: 'tools', data: {drawers: ['gadgets']}}]);
  expect(formatRoute({conversation: id, drawer: 'reports'})).toBe('conversation=' + id + '&drawer=reports');
  expect(parseRoute('#drawer=settings&tab=metrics').tab).toBe('metrics');
  expect(parseRoute('#drawer=gadgets').drawer).toBe('gadgets');
  expect(formatRoute({drawer: 'admin' as any, tab: 'people'})).toBe('tab=people');
  expect(parseRoute('#drawer=settings&tab=security&section=sign-in').section).toBe('sign-in');
  expect(parseRoute('#section=Sign%20in').section).toBe(null);
  expect(formatRoute({drawer: 'settings', tab: 'security', section: 'retention'})).toBe('drawer=settings&tab=security&section=retention');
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
  const [download] = await Promise.all([page.waitForEvent('download', {timeout: 3000}),
    page.getByRole('region', {name: 'File data.csv'}).getByRole('button', {name: 'Download'}).click()]);
  expect(download.suggestedFilename()).toBe('data.csv');
  // A browser does not report whether its save completed.
  await expect(page.getByRole('region', {name: 'File data.csv'})).toContainText('Download started — check your downloads');
  await page.getByRole('button', {name: '📎 gone.txt'}).click();
  const gone = page.getByRole('region', {name: 'File gone.txt'});
  await gone.getByRole('button', {name: 'Download'}).click();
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
  const downloadBtn = card.getByRole('button', {name: 'Download', exact: true});
  await expect(downloadBtn).toHaveAttribute('title', 'Download');
  await expect(downloadBtn.locator('svg.control-icon')).toHaveCount(1);
  await downloadBtn.click();
  await expect(card).toContainText('File access was refused.');
  await expect(card.getByRole('button', {name: 'Download', exact: true})).toBeEnabled();
  await page.evaluate(() => {
    const w = window as any;
    w.platformFileRead = (_source: unknown, progress: (received: number, total: number) => void) => {
      w.readCount++; progress(128 * 1024, 44 * 1024 * 1024);
      return new Promise(resolve => { w.finishRead = () => resolve({data: new ArrayBuffer(44 * 1024 * 1024), name: 'manual.pdf', type: 'application/pdf'}); });
    };
  });
  await card.getByRole('button', {name: 'Download', exact: true}).click();
  await expect(card).toContainText('128 KiB of 44.0 MiB received');
  await card.screenshot({path: '/tmp/download-feedback-preparing.png'});
  const busyBtn = card.getByRole('button', {name: 'Downloading…'});
  await expect(busyBtn).toBeDisabled();
  await expect(busyBtn).toHaveAttribute('title', 'Downloading…');
  await expect(busyBtn).toHaveAttribute('aria-busy', 'true');
  await busyBtn.evaluate(button => (button as HTMLButtonElement).click());
  expect(await page.evaluate(() => (window as any).readCount)).toBe(1);
  const download = page.waitForEvent('download');
  await page.evaluate(() => (window as any).finishRead());
  await download;
  await expect(card).toContainText('Download started — check your downloads.');
  await expect(card).toContainText('Download started — check your downloads to confirm.');
  await expect(card.getByRole('button', {name: 'Download', exact: true})).toBeEnabled();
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

test('a PDF previews in the chat only when asked, with a larger view that closes back to the card', async ({page}) => {
  const card = await pdfCard(page, true);
  await expect(card.locator('iframe')).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).reads)).toBe(0);
  await card.getByRole('button', {name: 'Preview'}).click();
  const inline = card.getByTitle('manual.pdf, PDF preview');
  await expect(inline).toBeVisible();
  expect(await inline.getAttribute('src')).toMatch(/^blob:/);
  await expect(card.getByRole('button', {name: 'Open', exact: true})).toBeVisible();
  await expect(card.getByRole('button', {name: 'Download', exact: true})).toBeVisible();
  await card.getByRole('button', {name: 'Larger view'}).click();
  const dialog = page.getByRole('dialog', {name: 'manual.pdf, larger view'});
  await expect(dialog.getByTitle('manual.pdf, PDF larger view')).toBeVisible();
  await expect(inline).toHaveCount(0);
  await dialog.getByRole('button', {name: 'Close'}).click();
  await expect(dialog).toBeHidden();
  await expect(card.getByTitle('manual.pdf, PDF preview')).toBeVisible();
  await card.getByRole('button', {name: 'Hide'}).click();
  await expect(card.locator('iframe')).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).reads)).toBe(1);
});

test('without a built-in PDF viewer the card keeps Open and Download and offers no preview', async ({page}) => {
  const card = await pdfCard(page, false);
  await expect(card.getByRole('button', {name: 'Preview'})).toHaveCount(0);
  await expect(card.getByRole('button', {name: 'Open', exact: true})).toBeVisible();
  await expect(card.getByRole('button', {name: 'Download', exact: true})).toBeVisible();
});

test('a large PDF says how much it is loading before its preview appears', async ({page}) => {
  const card = await pdfCard(page, true, 44 * 1024 * 1024, true);
  await card.getByRole('button', {name: 'Preview'}).click();
  await expect(card).toContainText('Loading the PDF (44.0 MiB)');
  await page.evaluate(() => (window as any).finishRead());
  await expect(card.getByTitle('manual.pdf, PDF preview')).toBeVisible();
});

test('Network offers every mode a node-authority deployment serves, and only those otherwise',async({page})=>{
  // ADR 0026 amendment 2026-10-13: each company keeps its own default rule.
  await networkShell(page,'',{served_modes:['allow-all','defaults-plus-team','none','team-only']});
  const select=page.getByLabel('Default policy');
  for(const value of ['none','team-only','defaults-plus-team','allow-all'])
    await expect(select.locator(`option[value="${value}"]`)).toBeEnabled();
  await expect(page.getByText('This deployment supports')).toHaveCount(0);
});

test('Network keeps a single-mode deployment to its one mode',async({page})=>{
  await networkShell(page,'defaults-plus-team');
  const select=page.getByLabel('Default policy');
  await expect(select.locator('option[value="allow-all"]')).toBeDisabled();
  await expect(select.locator('option[value="defaults-plus-team"]')).toBeEnabled();
  await expect(page.getByText('Your company can use')).toBeVisible();
});

// Trusted citation spans link to the exact current-turn record.
test('model citation wrappers become clean Calendar and mail source links', async ({page}) => {
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    const sources = ['calendar:event/e1@updated/2026-10-16T10:00:00.123Z', 'mail:message/m1@history/9'];
    const text = `😀 Meeting cite${sources[0]}. Mail cite${sources[1]}cite${sources[0]}.`;
    const references = [...text.matchAll(/calendar:event\/[^]+|mail:message\/[^]+/g)]
      .map(match => ({start: match.index, end: match.index + match[0].length, citation: match[0], source: match[0], reason: null}));
    w.turns[0] = {...w.turns[0], chunks: [text], sources, citations: sources,
      citation_details: {omitted: 0, references}};
    w.view.update('one', [...w.turns], false);
  });
  const answer = page.locator('.chat-answer');
  await expect(answer).toHaveText(`😀 Meeting Connector source 1. Mail Connector source 2Connector source 1.`);
  await expect(answer.getByRole('link')).toHaveCount(3);
  await expect(answer.getByRole('link', {name: `Connector source 1`}).first())
    .toHaveAttribute('href', '#citation-source-00000000-0000-4000-8000-000000000001-0');
  // A citation opens its source card at the link; a recorded source has no page link.
  await answer.getByRole('link', {name: `Connector source 2`}).click();
  const card = page.getByRole('dialog', {name: `Connector source 2`});
  await expect(card).toContainText('mail:message/m1@history/9');
  await expect(card).toContainText('Cited');
  await expect(card.getByRole('link')).toHaveCount(0);
  await page.mouse.click(5, 5);
  await expect(card).toHaveCount(0);
  await expect(page.locator('.chat-citation-warnings')).toHaveCount(0);
});

test('citation wrappers do not verify unread, mismatched, or forged references', async ({page}) => {
  await island(page, 1);
  const named = [
    'calendar:event/previous@updated/2026-10-15T10:00:00Z',
    'mail:message/m1@history/99',
    'connector:%2Fmail%2Fv1%2Fmessages%2F1a2a75cbbe7c3525%3Fformat%3Dfull',
    'connector:%2Fmail%2F%5Bclick%5D(https%3A%2F%2Fevil.test)',
    'connector:%2Fmail%2Fv1%2Fmessages%2Fm1',
  ];
  const text = named.slice(0, 4).map(citation => `cite${citation}`).join(' ')
    + ` [Mail](cite${named[4]}) citeturn0search0`;
  await page.evaluate(({text, named}) => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], outcome: 'unverified', chunks: [text],
      sources: ['mail:message/m1@history/9'], citations: [], verification: {code: 'unread-citations', checks: []},
      citation_details: {omitted: 0, references: named.map((citation, i) => ({start: text.indexOf(citation),
        end: text.indexOf(citation) + citation.length, citation, source: null, reason: i === 1 ? 'version-mismatch' : 'unread'}))}};
    w.view.update('one', [...w.turns], false);
  }, {text, named});
  await expect(page.locator('.chat-answer')).toHaveText(
    `calendar:event/previous@updated/2026-10-15T10:00:00Z mail:message/m1@history/99 connector:/mail/v1/messages/1a2a75cbbe7c3525?format=full connector:%2Fmail%2F%5Bclick%5D(https%3A%2F%2Fevil.test) [Mail](cite${named[4]}) citeturn0search0`);
  await expect(page.locator('.chat-answer a')).toHaveCount(0);
  await expect(page.locator('.chat-citation-warnings li')).toHaveCount(5);
  await expect(page.locator('.chat-citation-warnings')).toContainText('connector:/mail/v1/messages/1a2a75cbbe7c3525?format=full');
  await expect(page.locator('.chat-citation-warnings')).toContainText('connector:%2Fmail%2F%5Bclick%5D(https%3A%2F%2Fevil.test)');
  await expect(page.locator('.chat-citation-warnings')).toContainText('A listing or an earlier reply does not verify this item.');
  await expect(page.locator('.chat-citation-warnings')).toContainText('This version does not match the version read during this reply.');
});

test('incomplete and unsupported citation wrappers retain their surrounding text', async ({page}) => {
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any, source = 'mail:message/m1@history/9';
    const text = `Extra citelabel ${source}. Incomplete cite${source}`;
    w.turns[0] = {...w.turns[0], chunks: [text], sources: [source], citations: [source],
      citation_details: {omitted: 0, references: [...text.matchAll(/mail:message\/m1@history\/9/g)]
        .map(match => ({start: match.index, end: match.index + source.length, citation: source, source, reason: null}))}};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-answer')).toHaveText(`Extra citelabel Connector source 1. Incomplete citeConnector source 1`);
  await expect(page.locator('.chat-answer a')).toHaveCount(2);
});

test('verified connector citations open recorded sources without guessing provider accounts', async ({page}) => {
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    const sources = ['calendar:event/e1@updated/2026-10-16T10:00:00.123Z', 'mail:message/m1@history/9', 'drive:file/f1@version/3',
      'https://www.python.org/downloads/', 'https://docs.python.org/3/'];
    const text = `😀 Meeting \`${sources[0]}\`. Mail ${sources[1]}. File [Document](${sources[2]}). Latest **[3.14.7](${sources[3]})**, see [notes [Docs.python.org](${sources[4]})].`;
    w.turns[0] = {...w.turns[0], chunks: [text], sources, citations: sources,
      citation_details: {omitted: 0, references: sources.map(citation => ({start: text.indexOf(citation), end: text.indexOf(citation) + citation.length, citation, source: citation, reason: null}))}};
    w.view.update('one', [...w.turns], false);
  });
  const answer = page.locator('.chat-answer');
  await expect(answer.getByRole('link')).toHaveCount(5);
  // The words of a link stay in the answer, unless they only name the source.
  await expect(answer).toHaveText(`😀 Meeting Connector source 1. Mail Connector source 2. File Document Connector source 3. Latest 3.14.7 Web source 4 (www.python.org), see [notes Web source 5 (docs.python.org)].`);
  await answer.getByRole('link', {name: `Connector source 2`}).click();
  await expect(page.getByRole('dialog', {name: `Connector source 2`})).toContainText('mail:message/m1@history/9');
  await expect(page.getByRole('dialog', {name: `Connector source 2`})).toContainText('It is not the current item.');
  expect(page.url()).toBe('https://chat.test/');
  await expect(answer.locator('a[target="_blank"]')).toHaveCount(0);
});

test('matching citation counts still show each unread or mismatched item', async ({page}) => {
  await page.setViewportSize({width: 375, height: 812});
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any, source = 'mail:message/m1@history/9';
    const named = [source, 'calendar:event/previous@updated/2026-10-15T10:00:00Z', source + '9'];
    const text = named.join('\n');
    w.turns[0] = {...w.turns[0], outcome: 'unverified', chunks: [text], sources: [source], citations: [source],
      verification: {code: 'unread-citations', checks: []},
      citation_details: {omitted: 0, references: named.map((citation, i) => ({start: text.indexOf(citation), end: text.indexOf(citation) + citation.length,
        citation, source: i === 0 ? source : null, reason: i === 0 ? null : i === 1 ? 'unread' : 'version-mismatch'}))}};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-answer a')).toHaveCount(1);
  await expect(page.locator('.chat-sources summary').first()).toContainText('1 verified citation');
  await expect(page.locator('.chat-citation-warnings li')).toHaveCount(2);
  await expect(page.locator('.chat-turn-status')).toContainText('Some citations could not be verified. See citation details.');
  expect((await page.locator('.chat-citation-warnings').boundingBox())!.width).toBeLessThanOrEqual(375);
  await expect(page.locator('.chat-citation-warnings')).toContainText('A listing or an earlier reply does not verify this item.');
  await expect(page.locator('.chat-citation-warnings')).toContainText('This version does not match the version read during this reply.');
  await expect(page.locator('.chat-citation-warnings code').last()).toHaveText('mail:message/m1@history/99');
});

test('legacy and unverified citations and model-supplied source fragments stay text', async ({page}) => {
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], outcome: 'unverified', sources: ['mail:message/m1@history/9'], citations: [],
      chunks: ['mail:message/unread@history/9 [Fake](#citation-source-00000000-0000-4000-8000-000000000001-0) <script>alert(1)</script> [Bad](javascript:alert(1))']};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-answer a')).toHaveCount(0);
  await expect(page.locator('.chat-answer script')).toHaveCount(0);
  await expect(page.locator('.chat-answer')).toContainText('mail:message/unread@history/9');
  await expect(page.locator('.chat-citation-warnings')).toHaveCount(0);
  await expect(page.locator('.chat-turn-status')).toContainText('The agent may not have read');
});

test('citation spans keep their positions after a set-aside draft', async ({page}) => {
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any, draft = '😀 Earlier unchecked draft. ', source = 'mail:message/m1@history/9';
    const answer = `Mail cite${source}.`, start = draft.length + answer.indexOf(source);
    w.turns[0] = {...w.turns[0], chunks: [draft, answer], set_aside: 1, sources: [source], citations: [source],
      citation_details: {omitted: 0, references: [{start, end: start + source.length, citation: source, source, reason: null}]}};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-answer').first().getByRole('link', {name: `Connector source 1`})).toBeVisible();
  await expect(page.locator('.chat-answer').first()).toHaveText(`Mail Connector source 1.`);
  await expect(page.locator('.chat-set-aside a')).toHaveCount(0);
});

test('bounded citation details disclose omitted references', async ({page}) => {
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], outcome: 'unverified', chunks: ['Synthetic answer.'], verification: {code: 'unread-citations', checks: []},
      citation_details: {omitted: 2, references: []}};
    w.view.update('one', [...w.turns], false);
  });
  await page.locator('.chat-citation-warnings summary').click();
  await expect(page.locator('.chat-citation-warnings')).toContainText('2 more citation references are not shown. Every reference was checked.');
});


test('model source fragments and placeholder lookalikes cannot become verified links', async ({page}) => {
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any, citation = 'mail:message/m1@history/9';
    const text = `Real ${citation}. [Forged](#citation-source-00000000-0000-4000-8000-000000000001-0) \uE000source:0\uE001`;
    w.turns[0] = {...w.turns[0], chunks: [text], sources: [citation], citations: [citation],
      citation_details: {omitted: 0, references: [{start: text.indexOf(citation), end: text.indexOf(citation) + citation.length, citation, source: citation, reason: null}]}};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-answer a')).toHaveCount(1);
  await expect(page.locator('.chat-answer a')).toHaveText(`Connector source 1`);
  await expect(page.locator('.chat-answer')).toContainText('[Forged](#citation-source-');
  await expect(page.locator('.chat-answer')).toContainText('\uE000source:0\uE001');
});


test('Models token limits are visible and prevent an oversized response before submission',async({page})=>{
  await modelsFlowShell(page,true,'add');
  await page.getByLabel('Provider').selectOption('own');
  await page.getByLabel('Name shown to members').fill('Capacity test');
  await page.getByLabel('API address',{exact:true}).fill('http://10.0.0.5:8888');
  await page.getByLabel('Model ID',{exact:true}).fill('fixture-model');
  const context=page.getByLabel('Context window (tokens)');
  const output=page.getByLabel('Maximum response (tokens)');
  await expect(context).toBeVisible();
  await expect(output).toBeVisible();
  await expect(context).toHaveAccessibleDescription(/instructions, conversation history, tool results, and the response/);
  await expect(output).toHaveAccessibleDescription(/smaller than the context window/);
  await context.fill('4096');
  await output.fill('4096');
  const submit=page.locator('#model-endpoint-form').getByRole('button',{name:'Add model',exact:true});
  await submit.click();
  expect(await page.evaluate(()=>(window as any).submitted)).toBeUndefined();
  await output.fill('2048');
  await submit.click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted?.body.context_tokens)).toBe('4096');
  const submitted=await page.evaluate(()=>(window as any).submitted);
  expect(submitted.body.max_output_tokens).toBe('2048');
});


for (const code of ['model-context-limit','model-context-size-limit']) test(`context failure ${code} explains recovery instead of suggesting an unchanged retry`,async({page})=>{
  await shell(page);
  const message=code==='model-context-limit'
    ? 'The next model request could not fit within the configured context limit. Start a new conversation or choose a model with more context. A company administrator can open Admin → Models → Edit and check Context window (tokens) and Maximum response (tokens) against the model or server’s capacity. Earlier steps may have completed; check them before retrying.'
    : 'The conversation and tool definitions exceed the platform request-size limit. Start a new conversation or turn off unused connections under Connections. A larger model context setting does not change this platform limit. Earlier steps may have completed; check them before retrying.';
  await page.evaluate(turn=>{
    const w=window as any;w.sent=[];
    w.view=w.PlatformChatView.mount(document.querySelector('#chat-history'),{
      actions:{retry:(text:string)=>w.sent.push(text),queue:async()=>{},cancel:async()=>{},feedback:async()=>{}},loadOlder:async()=>{},
    });
    w.view.update('one',[turn],false);
  },{...turn(1),state:'retired',outcome:'incomplete',chunks:['I read the file.'],failure:{code,message}});
  await expect(page.locator('.chat-turn-failure')).toHaveText(message);
  await expect(page.locator('.chat-turn-status')).toHaveText('Not answered · address the context limit before retrying.');
  await expect(page.getByRole('button',{name:'Retry',exact:true})).toHaveCount(0);
  expect(await page.evaluate(()=>(window as any).sent)).toEqual([]);
  await page.getByRole('button',{name:'Retry after changes',exact:true}).click();
  expect(await page.evaluate(()=>(window as any).sent)).toEqual(['Question 1']);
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
  const text = [
    'Code: `https://httpbin.org` and ``a `tick` https://example.com``.',
    'Unclosed: https://httpbin.org` here.',
    'Bare: httpbin.org and www.example.com/path.',
    'Relative: [site](httpbin.org) and [root](/admin).',
    'Other: [mail](mailto:a@example.com) [run](javascript:alert(1)) [file](file:///etc/passwd).',
    'Fine: [docs](https://example.com/docs) and https://example.org/a.',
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
  await expect(links).toHaveText(['httpbin.org', 'docs', 'example.org', 'bank.example.com/login (evil.test)', 'www.example.org']);
  expect(await links.evaluateAll(all => all.map(a => a.getAttribute('href')))).toEqual(
    ['https://httpbin.org/', 'https://example.com/docs', 'https://example.org/a', 'https://evil.test/login', 'https://example.org/']);
  await expect(answer).toContainText('Unclosed: httpbin.org` here.');
  await expect(answer).toContainText('Bare: httpbin.org and www.example.com/path.');
  await expect(answer).toContainText('Relative: [site](httpbin.org) and [root](/admin).');
  await expect(answer).toContainText('Other: mail [run](javascript:alert(1)) file.');
  await expect(answer.locator('code a, pre a')).toHaveCount(0);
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
