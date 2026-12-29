import {test, expect, shell, turn, installFakeSpeechSynthesis, type Page} from './harness/voice-shell';

const SAMPLE_REPLY = 'Your **Q3 invoice run** finished:\n\n```python\ntotal += Decimal(row["amount"])\n```\n\n~~~sh\nrm -rf build_dir\n~~~\n\n'
  + '| Region | Orders |\n|---|---|\n| North | 1,204 |\n\nSaved as `reports/q3_v2.csv`, log at https://example.com/logs/7f3a9c 📞. '
  + 'The deploy hash was 4e1c9b2a7d. ' + 'This sentence is long enough to need its own part of the speech. '.repeat(5);

async function setupReadAloud(page: Page, {auto = false} = {}) {
  await installFakeSpeechSynthesis(page);
  await shell(page);
  const requests: string[] = [];
  page.on('request', request => {
    if (!/\/(approvals|api\/service-health)$/.test(request.url())) requests.push(request.url());
  });
  const history = {...turn(1), chunks: [SAMPLE_REPLY]};
  await page.evaluate(({turns, auto}) => {
    const w = window as any;
    if (auto) localStorage.setItem('dezk.read-aloud.member-1', JSON.stringify({auto: true}));
    w.PlatformChatView.setReadAloudCompany('local_and_online', 'member-1');
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {
      actions: {retry: () => {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}},
      loadOlder: async () => {},
    });
    w.view.update('one', turns, false);
  }, {turns: [history], auto});
  const said = () => page.evaluate(() => (window as any).spoken.filter((part: string) => part.includes(':')));
  return {requests, history, said};
}

test('Listen speaks a reply with a local browser voice, silent code, voice ordering, and no request (ADR 0305)', async ({page}) => {
  const {requests} = await setupReadAloud(page);
  const more = page.locator('.chat-more').first();
  const stopPill = page.locator('.chat-listen');
  const openListen = async () => {
    await more.click();
    await page.getByRole('menuitem', {name: /Listen/}).click();
  };
  await expect(stopPill).toHaveCount(0);
  // A reply that was complete when it opened is not read by itself.
  expect(await page.evaluate(() => (window as any).spoken)).toEqual([]);
  await openListen();
  await expect(stopPill).toHaveText('Stop reading');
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
  await more.click();
  await expect(page.locator('.action-menu-hint')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await stopPill.click();
  await expect(stopPill).toHaveCount(0);
  await expect(page.locator('.chat-turn').first().locator('.chat-copy, .chat-more').first()).toBeFocused();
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
  await openListen();
  await expect(stopPill).toHaveText('Stop reading');
  const sanitizedSpoken = ((await page.evaluate(() => (window as any).spoken)) as string[])
    .filter((part: string) => part.startsWith('local:'))
    .join(' ');
  expect(sanitizedSpoken).toContain('Open the login page, not. Address on stack account is ready.');
  for (const hidden of ['app.example.com', '0xdeadbeef12345678', 'a1b2c3d4', 'e5f6', '123456789012']) {
    expect(sanitizedSpoken).not.toContain(hidden);
  }
  await stopPill.click();
  await expect(stopPill).toHaveCount(0);
  await expect(page.locator('.chat-turn').first().locator('.chat-copy, .chat-more').first()).toBeFocused();
  // Online voice notice and Account voice picker ordering (browser language first, then other English, then rest).
  await page.evaluate(() => localStorage.setItem('dezk.read-aloud.member-1', JSON.stringify({auto: false, voice: 'cloud'})));
  await page.evaluate(() => (window as any).PlatformChatView.setReadAloudCompany('local_and_online', 'member-2'));
  await page.evaluate(() => (window as any).PlatformChatView.setReadAloudCompany('local_and_online', 'member-1'));
  await more.click();
  await expect(page.locator('.action-menu-hint').first()).toHaveText('online voice');
  await page.keyboard.press('Escape');
  await page.evaluate(() => {
    const w = window as any;
    w.voices.splice(0, w.voices.length, ...[['Google Deutsch', 'de-DE'], ['Google US English', 'en-US'], ['Google UK English Male', 'en-GB'],
      ['Google español', 'es-ES']].map(([name, lang]) => ({name, lang, localService: false,
      default: name === 'Google Deutsch', voiceURI: name})));
    const root = document.createElement('div'); root.id = 'test-ra-online-default'; document.body.append(root);
    w.PlatformChatView.mountReadAloudSettings(root);
  });
  await expect(page.locator('#read-aloud-voice')).toContainText('Google US English');
  await page.evaluate(() => {
    const w = window as any;
    document.getElementById('test-ra-online-default')?.remove();
    w.voices.push({name: 'Local US', lang: 'en-US', localService: true, default: false, voiceURI: 'Local US'});
    const root = document.createElement('div'); document.body.append(root); w.PlatformChatView.mountReadAloudSettings(root);
  });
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
  await expect(page.locator('.chat-more')).toHaveCount(0);
  expect(requests).toEqual([]);
});

test('Auto-read speaks completed replies in order, replays after backgrounding, and waits behind Listen', async ({page}) => {
  const {requests, history, said} = await setupReadAloud(page, {auto: true});
  const live = {...turn(2), state: 'admitted', outcome: 'incomplete', chunks: ['Working.']};
  const older = Array.from({length: 30}, (_, index) => ({...turn(100 + index), cursor: index - 40, chunks: [SAMPLE_REPLY]}));
  const second = {...turn(3), state: 'admitted', outcome: 'incomplete', chunks: ['Still working.']};
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, live, second]);
  await page.locator('.history-scroll').evaluate(element => { element.scrollTop = 0; });
  expect(await page.evaluate(() => (window as any).spoken)).toEqual([]);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history,
    {...live, state: 'completed', outcome: 'completed', chunks: ['All done.']},
    {...second, state: 'completed', outcome: 'completed', chunks: ['Second reply.']}]);
  await expect.poll(said).toEqual(['local:All done.']);
  // Hidden page cuts and keeps the reply so it restarts first when returning to front.
  await page.evaluate(() => { (window as any).hide(true); (window as any).hide(false); });
  expect(await said()).toEqual(['local:All done.', 'local:All done.']);
  await page.evaluate(() => (window as any).finish());
  expect(await said()).toEqual(['local:All done.', 'local:All done.', 'local:Second reply.']);
  await page.evaluate(() => (window as any).finish());
  expect(await said()).toEqual(['local:All done.', 'local:All done.', 'local:Second reply.']);
  // A reply completing during manual Listen waits until Listen ends.
  const third = {...turn(4), state: 'admitted', outcome: 'incomplete', chunks: ['Third.']};
  const done = [{...live, state: 'completed', outcome: 'completed', chunks: ['All done.']},
    {...second, state: 'completed', outcome: 'completed', chunks: ['Second reply.']}];
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done, third]);
  await page.locator('.chat-more').first().click();
  await page.getByRole('menuitem', {name: /Listen/}).click();
  const listened = (await said()).length;
  expect(listened).toBeGreaterThan(3);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...older, history, ...done,
    {...third, state: 'completed', outcome: 'completed', chunks: ['Third reply.']}]);
  expect((await said()).length).toBe(listened);
  await page.evaluate(() => (window as any).finish());
  expect((await said()).slice(listened)).toEqual(['local:Third reply.']);
  expect(requests).toEqual([]);
});

test('Streaming Auto-read handles sentence boundaries, set_aside, Markdown holds, stop, and steering', async ({page}) => {
  const {requests, history, said} = await setupReadAloud(page, {auto: true});
  const base = [history];
  // Decimals and filenames stay intact; finalized turns are removed from streams so pagehide does not replay.
  const streamA = {...turn(5), state: 'admitted', outcome: 'incomplete',
    chunks: ['Sure, the total is $12.50 for all three items in your order today. ', 'First']};
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base, streamA]);
  await expect.poll(said).toEqual(['local:Sure, the total is $12.50 for all three items in your order today.']);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base,
    {...streamA, state: 'completed', outcome: 'completed', chunks: [
      'Sure, the total is $12.50 for all three items in your order today. ',
      'First, you have a design review at nine with the platform team. ', 'All set.']}]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(said).toEqual([
    'local:Sure, the total is $12.50 for all three items in your order today.',
    'local:First, you have a design review at nine with the platform team.',
  ]);
  await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
  await page.evaluate(() => (window as any).hide(false));
  expect(await said()).toHaveLength(2);
  // Mid-stream set_aside resets playback from part 0 of the replacement chunks.
  const streamReset = {...turn(8), state: 'admitted', outcome: 'incomplete',
    chunks: ['Initial draft sentence with enough words to start speaking right away. ', 'More']};
  const beforeReset = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base, streamReset]);
  await expect.poll(async () => (await said()).slice(beforeReset))
    .toEqual(['local:Initial draft sentence with enough words to start speaking right away.']);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base,
    {...streamReset, set_aside: 2, chunks: [
      'Initial draft sentence with enough words to start speaking right away. ', 'More',
      'Corrected answer sentence with enough words to begin speaking cleanly now. ', 'Tail']}]);
  await expect.poll(async () => (await said()).slice(beforeReset)).toEqual([
    'local:Initial draft sentence with enough words to start speaking right away.',
    'local:Corrected answer sentence with enough words to begin speaking cleanly now.',
  ]);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base,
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
  // Unclosed Markdown image with long (>240 char) alt text is held back until closed.
  const longAlt = 'chart description '.repeat(20);
  const streamMd = {...turn(10), state: 'admitted', outcome: 'incomplete',
    chunks: [`Here is the opening summary with enough words to speak now. Look: ![${longAlt}`]};
  const beforeMd = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base, streamMd]);
  await expect.poll(async () => (await said()).slice(beforeMd))
    .toEqual(['local:Here is the opening summary with enough words to speak now.']);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base,
    {...streamMd, chunks: [
      `Here is the opening summary with enough words to speak now. Look: ![sales < target ${longAlt}](https://example.com/my__chart.png) `,
      'Use `arr[` for the array index right here now. Trailing']}]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeMd)).toEqual([
    'local:Here is the opening summary with enough words to speak now.',
    'local:Look: Use for the array index right here now.',
  ]);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base,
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
  // Short opening sentence, clause break, and pre-tool acknowledgment flush promptly.
  const streamFast = {...turn(12), state: 'admitted', outcome: 'incomplete', chunks: ['You have three meetings today. ']};
  const beforeFast = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base, streamFast]);
  await expect.poll(async () => (await said()).slice(beforeFast)).toEqual(['local:You have three meetings today.']);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base,
    {...streamFast, state: 'completed', outcome: 'completed', chunks: ['You have three meetings today. ', 'First is at 9 AM.']}]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeFast)).toEqual([
    'local:You have three meetings today.', 'local:First is at 9 AM.',
  ]);
  await page.evaluate(() => (window as any).finish());
  const streamClause = {...turn(13), state: 'admitted', outcome: 'incomplete',
    chunks: ['Here is a quick breakdown of the latest updates, starting']};
  const beforeClause = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base, streamClause]);
  await expect.poll(async () => (await said()).slice(beforeClause))
    .toEqual(['local:Here is a quick breakdown of the latest updates,']);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base,
    {...streamClause, state: 'completed', outcome: 'completed',
      chunks: ['Here is a quick breakdown of the latest updates, starting with the deploy.']}]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeClause)).toEqual([
    'local:Here is a quick breakdown of the latest updates,', 'local:starting with the deploy.',
  ]);
  await page.evaluate(() => (window as any).finish());
  const streamAck = {...turn(11), state: 'admitted', outcome: 'incomplete',
    chunks: ['Working on that.'], actions: [{type: 'tool_call', call_id: 'c1', round: 1, name: 'calendar', origin: 'host', text: ''}]};
  const beforeAck = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base, streamAck]);
  await expect.poll(async () => (await said()).slice(beforeAck)).toEqual(['local:Working on that.']);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base,
    {...streamAck, state: 'completed', outcome: 'completed',
      chunks: ['Working on that.', '\n\nYou have two meetings today.'],
      actions: [...streamAck.actions, {type: 'tool_result', call_id: 'c1', round: 1, name: 'calendar', origin: 'host', text: 'ok'}]}]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeAck)).toEqual([
    'local:Working on that.', 'local:You have two meetings today.',
  ]);
  await page.evaluate(() => (window as any).finish());
  // Stopping mid-stream suppresses remaining chunks of that turn; steering un-suppresses and skips pre-steer text.
  const streamB = {...turn(6), state: 'admitted', outcome: 'incomplete',
    chunks: ['Here is the first streaming sentence with enough words to begin speaking now. ', 'Next']};
  const beforeStop = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base, streamB]);
  await expect.poll(async () => (await said()).slice(beforeStop))
    .toEqual(['local:Here is the first streaming sentence with enough words to begin speaking now.']);
  await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base,
    {...streamB, state: 'completed', outcome: 'completed', chunks: [
      'Here is the first streaming sentence with enough words to begin speaking now. ',
      'Next sentence should not speak after stop.']}]);
  expect((await said()).slice(beforeStop)).toEqual([
    'local:Here is the first streaming sentence with enough words to begin speaking now.',
  ]);
  const streamSteer = {...turn(14), state: 'admitted', outcome: 'incomplete',
    chunks: ['Opening the email now.'],
    actions: [{type: 'tool_call', call_id: 'c2', round: 1, name: 'mail', origin: 'host', text: ''}]};
  const beforeSteer = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base, streamSteer]);
  await expect.poll(async () => (await said()).slice(beforeSteer)).toEqual(['local:Opening the email now.']);
  await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base,
    {...streamSteer, chunks: ['Opening the email now.', '\n\nReading the latest thread from your inbox right now. ']}]);
  expect((await said()).slice(beforeSteer)).toEqual(['local:Opening the email now.']);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base,
    {...streamSteer, state: 'completed', outcome: 'completed',
      steering: [{sequence: 0, text: 'Just summarize it'}],
      chunks: ['Opening the email now.', '\n\nReading the latest thread from your inbox right now. ', '\n\nHere is the short summary.'],
      actions: [...streamSteer.actions, {type: 'tool_result', call_id: 'c2', round: 1, name: 'mail', origin: 'host', text: 'ok'}]}]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeSteer)).toEqual([
    'local:Opening the email now.', 'local:Here is the short summary.',
  ]);
  await page.evaluate(() => (window as any).finish());
  // resumeSteeredReply ignores already-observed sequences, completed turns, unsuppressed streams, and auto-read off.
  const streamSeq = {...turn(15), state: 'admitted', outcome: 'incomplete',
    chunks: ['Checking calendar first.'],
    actions: [{type: 'tool_call', call_id: 'c3', round: 1, name: 'calendar', origin: 'host', text: ''}]};
  const beforeSeq = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base, streamSeq]);
  await expect.poll(async () => (await said()).slice(beforeSeq)).toEqual(['local:Checking calendar first.']);
  await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
  const steeredFirst = {...streamSeq, steering: [{sequence: 0, text: 'List free slots'}],
    chunks: ['Checking calendar first.', '\n\nYour morning calendar schedule is completely open today. ']};
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base, steeredFirst]);
  await expect.poll(async () => (await said()).slice(beforeSeq)).toEqual([
    'local:Checking calendar first.', 'local:Your morning calendar schedule is completely open today.',
  ]);
  await page.evaluate(([turns, msg]) => (window as any).PlatformChatView.resumeSteeredReply('one', msg, turns, 0),
    [[...base, steeredFirst], streamSeq.message]);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base,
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
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base, completedSeq]);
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
    [[...base, completedSeq], streamSeq.message]);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base, completedSeq]);
  expect((await said()).slice(afterSeqCompleted)).toEqual([]);
  const streamUnsuppressed = {...turn(16), state: 'admitted', outcome: 'incomplete',
    chunks: ['First unsuppressed sentence with enough words to start. ', 'Second unsuppressed sentence with enough words is queued here. ']};
  const beforeUnsuppressed = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base, streamUnsuppressed]);
  await expect.poll(async () => (await said()).slice(beforeUnsuppressed))
    .toEqual(['local:First unsuppressed sentence with enough words to start.']);
  await page.evaluate(([turns, msg]) => (window as any).PlatformChatView.resumeSteeredReply('one', msg, turns, 0),
    [[...base, streamUnsuppressed], streamUnsuppressed.message]);
  await page.evaluate(() => (window as any).finish());
  await expect.poll(async () => (await said()).slice(beforeUnsuppressed)).toEqual([
    'local:First unsuppressed sentence with enough words to start.',
    'local:Second unsuppressed sentence with enough words is queued here.',
  ]);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base,
    {...streamUnsuppressed, state: 'completed', outcome: 'completed'}]);
  await page.evaluate(() => (window as any).finish());
  await page.evaluate(() => localStorage.setItem('dezk.read-aloud.member-1', JSON.stringify({auto: false})));
  const streamAutoOff = {...turn(17), state: 'admitted', outcome: 'incomplete',
    chunks: ['Should not skip when auto-read is off. ']};
  const beforeAutoOff = (await said()).length;
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base, streamAutoOff]);
  await page.evaluate(([turns, msg]) => (window as any).PlatformChatView.resumeSteeredReply('one', msg, turns, 0),
    [[...base, streamAutoOff], streamAutoOff.message]);
  await page.evaluate(() => localStorage.setItem('dezk.read-aloud.member-1', JSON.stringify({auto: true})));
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [...base,
    {...streamAutoOff, state: 'completed', outcome: 'completed'}]);
  await expect.poll(async () => (await said()).slice(beforeAutoOff))
    .toEqual(['local:Should not skip when auto-read is off.']);
  expect(requests).toEqual([]);
});

test('Company voice fetches stored parts, handles voice previews, and streams with failure suppression', async ({page}) => {
  const {requests, history} = await setupReadAloud(page);
  await page.evaluate(() => {
    const w = window as any;
    w.reads = []; w.played = []; w.spoken = [];
    w.platformSpeechRead = async (values: any) => {
      w.reads.push(values);
      if (w.speechFails) throw new Error(w.speechFails);
      return {audio: new Blob(['ID3'], {type: 'audio/mpeg'}), parts: 2};
    };
    w.Audio = class {
      src = ''; playbackRate = 1; onended: any = null; onerror: any = null;
      play() {
        w.played.push(this.src.startsWith('blob:') ? 'audio' : this.src.startsWith('data:') ? 'silence' : this.src);
        w.player = this; return Promise.resolve();
      }
      pause() { w.played.push('pause'); }
      removeAttribute() { this.src = ''; }
    };
    w.PlatformChatView.setReadAloudCompany('off', 'member-1', true);
    const root = document.createElement('div'); document.body.append(root);
    w.PlatformChatView.mountReadAloudSettings(root);
  });
  const lastMore = page.locator('.chat-more').last();
  const company = page.locator('.chat-listen').last();
  await expect(company).toHaveCount(0);
  await lastMore.click();
  await expect(page.locator('.action-menu-hint')).toHaveCount(0);
  await page.getByRole('menuitem', {name: 'Listen'}).click();
  await expect(company).toHaveText('Stop reading');
  await expect.poll(() => page.evaluate(() => (window as any).reads.map((read: any) => [read.conversation, read.part, 'text' in read])))
    .toEqual([['one', 0, false], ['one', 1, false]]);
  await expect.poll(() => page.evaluate(() => (window as any).played.filter((item: string) => item === 'audio'))).toEqual(['audio']);
  await page.evaluate(() => (window as any).player.onended());
  await expect.poll(() => page.evaluate(() => (window as any).played.filter((item: string) => item === 'audio').length)).toBe(2);
  await page.evaluate(() => (window as any).player.onended());
  await expect(company).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).spoken)).toEqual([]);
  // Stop reading stops the audio at once; a refusal of the edge shows a toast.
  await lastMore.click();
  await page.getByRole('menuitem', {name: 'Listen'}).click();
  await expect(company).toHaveText('Stop reading');
  await company.click();
  await expect(company).toHaveCount(0);
  await page.evaluate(() => { (window as any).speechFails = 'The company voice is busy. Try again in a moment.'; });
  await lastMore.click();
  await page.getByRole('menuitem', {name: 'Listen'}).click();
  await expect(page.locator('#app-toast-stack .app-toast-error')).toContainText('The company voice is busy. Try again in a moment.');
  await expect(page.locator('.chat-listen-problem')).toHaveCount(0);
  await expect(company).toHaveCount(0);
  // Member-selected provider voice style & Test voice button.
  await page.evaluate(() => {
    const w = window as any;
    w.speechFails = ''; w.reads = [];
    w.PlatformChatView.setReadAloudCompany('off', 'member-1', true, 'alloy', ['alloy', 'nova', 'shimmer']);
  });
  await expect(page.locator('#read-aloud-provider-voice')).toHaveValue('');
  await page.locator('#read-aloud-provider-voice').selectOption('shimmer');
  await page.evaluate(() => { (window as any).speechFails = 'TTS upstream returned 400.'; });
  await page.locator('#read-aloud-provider-test').click();
  await expect(page.locator('.voice-test-error')).toHaveText('TTS upstream returned 400.');
  await page.evaluate(() => { (window as any).speechFails = ''; (window as any).reads = []; });
  await page.locator('#read-aloud-provider-test').click();
  await expect.poll(() => page.evaluate(() => (window as any).reads)).toEqual([{preview: true, voice: 'shimmer'}]);
  await page.locator('#read-aloud-provider-test').click();
  await page.evaluate(() => { (window as any).reads = []; });
  await lastMore.click();
  await page.getByRole('menuitem', {name: 'Listen'}).click();
  await expect.poll(() => page.evaluate(() => (window as any).reads.map((read: any) => [read.part, read.voice])))
    .toEqual([[0, 'shimmer'], [1, 'shimmer']]);
  await company.click();
  await expect(company).toHaveCount(0);
  // Streaming company voice with prefetch and mid-stream failure suppression.
  await page.evaluate(() => {
    const w = window as any;
    w.speechFails = ''; w.reads = []; w.played = [];
    localStorage.setItem('dezk.read-aloud.member-1', JSON.stringify({auto: true}));
    w.PlatformChatView.setReadAloudCompany('off', 'member-1', true);
    w.platformSpeechRead = async (values: any) => {
      w.reads.push(values);
      return {audio: new Blob(['ID3'], {type: 'audio/mpeg'}), parts: values.part + 1};
    };
  });
  const providerStream = {...turn(7), state: 'admitted', outcome: 'incomplete',
    chunks: ['Sure, I checked your calendar and found three meetings scheduled for today. ', 'Next']};
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [history, providerStream]);
  await expect.poll(() => page.evaluate(() => (window as any).reads)).toEqual([
    {conversation: 'one', message: providerStream.message, part: 0, stream: true},
  ]);
  await expect.poll(() => page.evaluate(() => (window as any).played.filter((item: string) => item === 'audio'))).toEqual(['audio']);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [history,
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
  await page.evaluate(() => {
    const w = window as any;
    w.reads = [];
    w.platformSpeechRead = async (values: any) => { w.reads.push(values); throw new Error('Allowance reached.'); };
  });
  const providerFail = {...turn(9), state: 'admitted', outcome: 'incomplete',
    chunks: ['Here is a streaming sentence with enough words to trigger speech now. ', 'More']};
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [history, providerFail]);
  await expect.poll(() => page.evaluate(() => (window as any).reads.length)).toBe(1);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [history,
    {...providerFail, chunks: [
      'Here is a streaming sentence with enough words to trigger speech now. ',
      'Second sentence also has enough words to settle while still streaming. ', 'Tail']}]);
  await page.evaluate(turns => (window as any).view.update('one', turns, false), [history,
    {...providerFail, state: 'completed', outcome: 'completed', chunks: [
      'Here is a streaming sentence with enough words to trigger speech now. ',
      'Second sentence also has enough words to settle while still streaming. ', 'Done.']}]);
  expect(await page.evaluate(() => (window as any).reads.length)).toBe(1);
  expect(requests).toEqual([]);
});
