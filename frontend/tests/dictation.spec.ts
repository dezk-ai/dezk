import {
  test, expect, turn, setupDictationShell, installFakeVadWorker, installFakeWakeWorker, installFakeStreamingStt,
} from './harness/voice-shell';

// Helper to mount Account -> Dictation settings drawer inside a synthetic #account container.
async function mountAccountDictation(page: import('@playwright/test').Page) {
  await page.evaluate(() => {
    const drawer = document.createElement('section'); drawer.id = 'account';
    const root = document.createElement('div'); drawer.append(root); document.body.prepend(drawer);
    (window as any).PlatformChatView.mountDictationSettings(root);
  });
}

// Helper to trigger a simulated speech burst -> silence pause in the fake VAD worker.
async function emitVadUtterance(page: import('@playwright/test').Page, {speechFrames = 6, pauseMs = 600} = {}) {
  await page.evaluate(frames => {
    const w = window as any;
    for (let i = 0; i < frames; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  }, speechFrames);
  await page.clock.runFor(pauseMs);
  await page.evaluate(() => {
    (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}});
  });
}

// Helper to emit 7 sustained barge-in speech frames after the startup grace window.
async function emitBargeIn(page: import('@playwright/test').Page, {waitGraceMs = 400} = {}) {
  if (waitGraceMs > 0) await page.clock.runFor(waitGraceMs);
  await page.evaluate(() => {
    const w = window as any;
    for (let i = 0; i < 7; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.85, rms: 0.15, neural: true}});
  });
}

test('PTT dictation transcribes into the composer without auto-sending and handles errors and races', async ({page}) => {
  const {posts, answers, mic, input, status, toast} = await setupDictationShell(page, {enableDictation: false, readAloud: true});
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
  // Transcript joins typed text for review; nothing is sent until the member presses Send.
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
  // Space in the message box types a space; held elsewhere records. A refusal keeps the text.
  await input.press('End'); await input.press('Space');
  await expect(input).toHaveValue('Note: book the room for Friday ');
  expect(posts).toHaveLength(1);
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  answers.push({status: 424, body: {error: 'The speech service refused the company key. Ask your company administrator to check the dictation key.'}});
  await page.keyboard.down('Space');
  await expect(mic).toHaveAttribute('aria-pressed', 'true');
  await page.waitForTimeout(450);
  await page.keyboard.up('Space');
  await expect(toast).toContainText(/refused the company key/);
  await expect(status).toBeHidden();
  await expect(input).toHaveValue('Note: book the room for Friday ');
  // A clip too short to hold speech, and a blocked microphone, send nothing and say what to do.
  await mic.click();
  await expect(mic).toHaveAttribute('aria-pressed', 'true');
  await mic.click();
  await expect(status).toHaveText('Recording was too short. Click the microphone, speak, and click again to stop.');
  await status.locator('.composer-dictation-dismiss').click();
  await expect(status).toBeHidden();
  await page.evaluate(() => { (window as any).micDenied = true; });
  await mic.click();
  await expect(toast).toContainText(/The microphone is blocked/);
  await expect(status).toBeHidden();
  expect(posts).toHaveLength(2);
  expect(await page.evaluate(() => (window as any).sent)).toEqual([]);
  await page.evaluate(() => { (window as any).micDenied = false; });
  // A reply completing during recording is deferred until stop; switching drafts drops the late transcript.
  await page.evaluate(running => {
    const w = window as any;
    localStorage.setItem('dezk.read-aloud.member-1', JSON.stringify({auto: true}));
    w.PlatformChatView.setReadAloudCompany('local_and_online', 'member-1');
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
  await expect(status).toHaveText('Turning speech into text…');
  await page.evaluate(() => (window as any).composer.showDraft('Another draft'));
  release();
  await expect.poll(() => posts.length).toBe(3);
  await page.waitForTimeout(100);
  await expect(input).toHaveValue('Another draft');
  await expect(status).toBeHidden();
  // Stopping while permission is pending then starting again closes the first stream and leaves no mic open.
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
  // Saving on-device TinyASR in Admin -> Voice live-syncs the open tab without a page reload.
  await installFakeVadWorker(page);
  await installFakeWakeWorker(page);
  const voiceSnapshot = {
    browser_voices: 'local_and_online', dictation: true, dictation_engine: 'provider', wake_word: true,
    streaming_dictation: true, key: 'k1', base_url: 'https://api.openai.com', model: 'gpt-4o-mini-transcribe',
    working: true, provider_voice: false, voice_key: '', voice_base_url: '', voice_model: '', voice_name: '',
    voice_working: false, suggested_voice_models: {'openai-api': 'gpt-4o-mini-tts', openai: 'tts-1'},
    suggested_voice: 'alloy',
    browser_voice_choices: [
      {value: 'local_and_online', label: 'Local and online', help: 'Any voice of the browser.'},
      {value: 'local_only', label: 'Local only', help: 'Only voices on the device.'},
      {value: 'off', label: 'Off', help: 'No Listen button.'},
    ],
    keys: [{id: 'k1', name: 'OPENAI', provider: 'openai-api', kind: 'OpenAI API'}],
    openai_api_base: 'https://api.openai.com',
    suggested_models: {'openai-api': 'gpt-4o-mini-transcribe', openai: 'whisper-1'},
  };
  await page.route('**/company/voice-settings', async route => {
    const change = route.request().postDataJSON();
    await route.fulfill({json: {
      ...voiceSnapshot, ...change, dictation: true, dictation_engine: 'local',
      working: true, wake_word: true, streaming_dictation: false,
    }});
  });
  await page.evaluate(data => {
    const w = window as any;
    w.deferMic = false;
    w.localSttNextText = 'Check GitLab issue 1999';
    const origDecode = w.AudioContext?.prototype?.decodeAudioData;
    if (w.AudioContext) {
      w.AudioContext.prototype.decodeAudioData = async () => ({
        length: 16000,
        numberOfChannels: 1,
        sampleRate: 16000,
        getChannelData: () => new Float32Array(16000),
      });
    }
    w.__origDecodeAudioData = origDecode;
    w.PlatformChatView.setDictation(true, 'provider');
    w.PlatformChatView.setStreamingDictation(true);
    const root = document.createElement('div');
    root.id = 'voice-settings-view';
    document.body.append(root);
    w.__voiceSettingsHandle = w.PlatformChatView.mountVoiceSettings(root, data, 'csrf');
  }, voiceSnapshot);
  await page.locator('#voice-dictation > details > summary').click();
  await page.getByLabel('Speech provider').selectOption('local');
  await page.getByRole('button', {name: 'Save changes'}).click();
  await expect(page.locator('#voice-dictation .connector-status')).toHaveText('On · On-device (TinyASR)');
  await page.evaluate(() => {
    const w = window as any;
    w.__voiceSettingsHandle?.clear();
    delete w.__voiceSettingsHandle;
    document.getElementById('voice-settings-view')?.remove();
  });
  await page.unroute('**/company/voice-settings');
  await input.fill('');
  await recordClip();
  await expect(input).toHaveValue('Check GitLab issue 1999');
  expect(posts).toHaveLength(3);
  expect(await page.evaluate(() => (window as any).localSttCalls?.length || 0)).toBe(1);
  // Warmup starts as soon as recording begins so the first local dictation does not wait after stop.
  const msgOrder = await page.evaluate(() => (window as any).vadMessages as string[]);
  const warmIdx = msgOrder.indexOf('local-stt-warmup');
  const sttIdx = msgOrder.indexOf('local-stt-transcribe');
  expect(warmIdx).toBeGreaterThanOrEqual(0);
  expect(sttIdx).toBeGreaterThan(warmIdx);
  await page.evaluate(() => {
    const w = window as any;
    if (w.AudioContext && w.__origDecodeAudioData) {
      w.AudioContext.prototype.decodeAudioData = w.__origDecodeAudioData;
    }
    delete w.__origDecodeAudioData;
  });
});

test('Hands-free /voice mode listens, handles ambient noise, yields to Listen, and cleans up on errors', async ({page}) => {
  const {posts, answers, mic, input, status, toast} = await setupDictationShell(page, {readAloud: true, installClock: true});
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
  expect(posts).toHaveLength(1);
  expect(await page.evaluate(() => (window as any).sent)).toEqual([]);
  // Reply completes and is read; at its end the microphone listens again.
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
  // 30 s with no speech ends voice mode and closes the microphone.
  await page.clock.runFor(30_500);
  await expect(status).toHaveText('Voice mode is off: no speech for 30 seconds.');
  expect(posts).toHaveLength(1);
  expect(await page.evaluate(() => [(window as any).opened, (window as any).tracksStopped, (window as any).contexts]))
    .toEqual(await page.evaluate(() => [(window as any).opened, (window as any).opened, 0]));
  // /voice again mid-speech turns it off and drops the recording.
  await input.fill('/voice'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(500);
  await input.fill('/voice'); await input.press('Enter');
  await expect(page.locator('#voice-mode-off')).toHaveCount(0);
  await page.clock.runFor(3000);
  expect(posts).toHaveLength(1);
  // Immediate 0.05 RMS speech opens capture, while sub-speech 0.03 ambient and brief spikes stay quiet.
  await page.evaluate(() => { (window as any).level = 0; });
  await input.fill('/voice'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  const warmupsBeforeImmediate = await page.evaluate(() => (window as any).warmups);
  await page.clock.runFor(150);
  await page.evaluate(() => { (window as any).level = 0.05; });
  await page.clock.runFor(2500);
  expect(await page.evaluate(() => (window as any).warmups)).toBe(warmupsBeforeImmediate + 1);
  expect(posts).toHaveLength(1);
  await input.fill('/voice'); await input.press('Enter');
  await page.evaluate(() => { (window as any).level = 0.03; });
  await input.fill('/voice'); await input.press('Enter');
  const warmupsBeforeChatter = await page.evaluate(() => (window as any).warmups);
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0.075; });
  await page.clock.runFor(500);
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(100);
  await page.evaluate(() => { (window as any).level = 0.03; });
  await page.clock.runFor(400);
  expect(await page.evaluate(() => (window as any).warmups)).toBe(warmupsBeforeChatter);
  // Stop reading and Listen yield cleanly and re-arm hands-free listening.
  answers.push({status: 200, body: {text: 'read me the news'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(300);
  await page.evaluate(() => { (window as any).level = 0.03; });
  await page.clock.runFor(1600);
  await expect(input).toHaveValue(/read me the news$/);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.evaluate(([running, done]) => {
    const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false);
  }, [{...turn(4), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(4), state: 'completed', outcome: 'completed', chunks: ['Reply 4.']}]);
  await expect.poll(() => page.evaluate(() => (window as any).spoken.at(-1))).toBe('Reply 4.');
  let before = await page.evaluate(() => (window as any).opened);
  await page.getByRole('button', {name: 'Stop reading'}).click();
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(before + 1);
  await page.getByRole('button', {name: 'More actions'}).click();
  await page.getByRole('menuitem', {name: 'Listen'}).click();
  await expect(page.getByRole('button', {name: 'Stop reading'})).toBeVisible();
  before = await page.evaluate(() => (window as any).opened);
  await page.getByRole('button', {name: 'Stop reading'}).click();
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(before + 1);
  await page.getByRole('button', {name: 'More actions'}).click();
  await page.getByRole('menuitem', {name: 'Listen'}).click();
  before = await page.evaluate(() => (window as any).opened);
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(before + 1);
  // Hidden tab ends voice mode and drops its recording; a reply completing there opens no microphone.
  const postsBeforeHidden = posts.length;
  await page.evaluate(() => { (window as any).level = 0.2; (window as any).hiddenPage = true; document.dispatchEvent(new Event('visibilitychange')); });
  await expect(status).toBeHidden();
  before = await page.evaluate(() => (window as any).opened);
  await page.evaluate(([running, done]) => { const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false); },
    [{...turn(5), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(5), state: 'completed', outcome: 'completed', chunks: ['Reply 5.']}]);
  await page.clock.runFor(3000);
  expect(await page.evaluate(() => [(window as any).opened, (window as any).tracksStopped, (window as any).contexts]))
    .toEqual([before, before, 0]);
  expect(posts).toHaveLength(postsBeforeHidden);
  await page.evaluate(() => { Object.assign(window as any, {hiddenPage: false, level: 0, meterFails: true}); });
  await input.fill('/voice'); await input.press('Enter');
  await expect(status).toHaveText('Voice mode is off: this browser could not measure the microphone. Hold Talk to dictate.');
  expect(await page.evaluate(() => [(window as any).opened, (window as any).tracksStopped])).toEqual([before + 1, before + 1]);
  await page.clock.runFor(130_000);
  expect(posts).toHaveLength(postsBeforeHidden);
  await page.evaluate(() => { Object.assign(window as any, {meterFails: false, recorderFails: true}); });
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
  expect(posts).toHaveLength(postsBeforeHidden);
  // Continuous 0.05 RMS speech completes cleanly, ambient 0.05 teaches the floor, and gradual 0.03 -> 0.05 onset works.
  const postsBeforeElevated = posts.length;
  answers.push({status: 200, body: {text: 'quiet sentence'}});
  await page.evaluate(() => { (window as any).recorderFails = false; (window as any).level = 0.05; });
  await input.fill('/voice'); await input.press('Enter');
  await page.clock.runFor(2500);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(1600);
  await expect(input).toHaveValue('quiet sentence');
  expect(posts).toHaveLength(postsBeforeElevated + 1);
  await input.fill('/voice'); await input.press('Enter');
  answers.push({status: 200, body: {text: ''}});
  await page.evaluate(() => { (window as any).level = 0.05; });
  await input.fill('/voice'); await input.press('Enter');
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(900);
  expect(posts).toHaveLength(postsBeforeElevated + 2);
  await page.evaluate(() => { (window as any).level = 0.05; });
  await page.clock.runFor(30_500);
  await expect(status).toHaveText('Voice mode is off: no speech for 30 seconds.');
  await input.fill('');
  answers.push({status: 200, body: {text: 'gradual quiet onset'}});
  await page.evaluate(() => { (window as any).level = 0.03; });
  await input.fill('/voice'); await input.press('Enter');
  await page.clock.runFor(100);
  await page.evaluate(() => { (window as any).level = 0.05; });
  await page.clock.runFor(500);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(1600);
  await expect(input).toHaveValue('gradual quiet onset');
});

test('Auto-send dictation countdown cancels on edit, typing, toggles, attachments, and tracks spoken provenance', async ({page}) => {
  const {answers, mic, input, status} = await setupDictationShell(page, {readAloud: true, installClock: true});
  await mountAccountDictation(page);
  await page.getByRole('checkbox', {name: /Auto-send dictation/}).check();
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('dezk.read-aloud.member-1')!).send)).toBe(true);
  await page.locator('.voice-advanced > summary').click();
  await page.locator('#dictation-send-delay').selectOption('1');
  await page.locator('.voice-advanced > summary').click();
  const dictate = async (said: string) => {
    answers.push({status: 200, body: {text: said}});
    await expect(mic).toBeEnabled();
    await mic.focus(); await page.keyboard.press('Enter');
    await expect(mic).toHaveAttribute('aria-pressed', 'true');
    await page.clock.runFor(1000); await page.keyboard.press('Enter');
  };
  const sent = () => page.evaluate(() => (window as any).sent as string[]);
  await dictate('book the meeting room');
  await expect(status).toContainText('Sending in 1 s');
  await expect(input).not.toBeFocused();
  await page.clock.runFor(1100);
  await expect.poll(sent).toEqual(['book the meeting room']);
  await expect(input).toHaveValue('');
  expect(await page.evaluate(() => (window as any).cueTones)).toEqual([]);
  // Edit button stops the send; subsequent dictation appends and waits.
  await dictate('call the bank');
  await expect(status).toContainText('Sending in');
  await page.locator('#dictation-edit').click();
  await dictate('and');
  await expect(input).toHaveValue('call the bank and');
  await page.clock.runFor(3000);
  expect((await sent()).length).toBe(1);
  // Typing, disabling auto-send, disabling dictation, removing an attachment, or starting a new recording all cancel send.
  const stopsTheSend = async (said: string, act: () => Promise<unknown>) => {
    await input.fill(''); await dictate(said);
    await expect(status).toContainText('Sending in');
    await act();
    await page.clock.runFor(3000);
    expect((await sent()).length).toBe(1);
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
  await stopsTheSend('fifth words', async () => {
    answers.push({status: 200, body: {text: 'and more'}});
    await mic.focus(); await page.keyboard.press('Enter');
    await expect(mic).toHaveAttribute('aria-pressed', 'true');
  });
  await mic.focus(); await page.keyboard.press('Enter');
  await expect(input).toHaveValue('fifth words and more');
  await page.clock.runFor(3000);
  expect((await sent()).length).toBe(1);
  // Words that read as a slash command never auto-send.
  await input.fill(''); await dictate('/compact');
  await expect(input).toHaveValue('/compact');
  await page.clock.runFor(3000);
  await expect(status).not.toContainText('Sending in');
  expect((await sent()).length).toBe(1);
  // /voice auto-send unlocks AudioContext on Enter and plays synthesized cue tones on automatic send.
  await page.evaluate(() => { (window as any).gestureAudio = true; });
  await input.fill('/voice'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  answers.push({status: 200, body: {text: 'what is the weather'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(1600);
  await expect(status).toContainText('Sending in');
  await page.clock.runFor(2100);
  await expect.poll(async () => (await sent()).slice(1)).toEqual(['what is the weather']);
  await page.clock.runFor(200);
  expect(await page.evaluate(() => { const w = window as any; return [w.cueTones, w.contexts, w.audioOpen]; }))
    .toEqual([[987.77, 1975.53], 0, 1]);
  await input.fill('/voice'); await input.press('Enter');
  expect(await page.evaluate(() => { const w = window as any; w.gestureAudio = false; return w.audioOpen; })).toBe(0);
  // Spoken provenance stays with edits/restored drafts; full replacement clears it.
  await input.fill('typed words'); await input.press('Enter');
  await expect.poll(async () => (await sent())).toEqual(['book the meeting room', 'what is the weather', 'typed words']);
  expect(await page.evaluate(() => (window as any).spoken.slice(-3))).toEqual([true, true, false]);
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
});

test('/voice slash commands control read-back, speed, timers, noise, and local voice commands', async ({page}) => {
  const {answers, mic, input, status, cmdNotice} = await setupDictationShell(page, {readAloud: true, installClock: true});
  await page.evaluate(done => (window as any).view.update('one', [done], false),
    {...turn(1), state: 'completed', outcome: 'completed', chunks: ['Earlier reply.']});
  await mountAccountDictation(page);
  await page.evaluate(() => { const account = document.querySelector<HTMLElement>('#account'); if (account) account.hidden = true; });
  const dictate = async (said: string) => {
    answers.push({status: 200, body: {text: said}});
    await expect(mic).toBeEnabled();
    await mic.focus(); await page.keyboard.press('Enter');
    await expect(mic).toHaveAttribute('aria-pressed', 'true');
    await page.clock.runFor(1000); await page.keyboard.press('Enter');
  };
  const sent = () => page.evaluate(() => (window as any).sent as string[]);
  await input.fill('/voice read on'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Read-back is on');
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
  await stopReply.click();
  await expect(stopReply).toHaveCount(0);
  await input.fill('/voice stop'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Stopped reading aloud');
  await input.fill('/voice read off'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Read-back is off');
  // Timers in Account -> Voice and via /voice delay, pause, timeout.
  await page.evaluate(() => { const account = document.querySelector<HTMLElement>('#account'); if (account) account.hidden = false; });
  await page.locator('.voice-advanced > summary').click();
  await page.locator('#dictation-send-delay').selectOption('3');
  await page.locator('#voice-pause').selectOption('2');
  await page.locator('#voice-timeout').selectOption('15');
  await page.evaluate(() => { document.querySelector('#account')?.remove(); });
  expect(await page.evaluate(() => {
    const p = JSON.parse(localStorage.getItem('dezk.read-aloud.member-1')!);
    return [p.sendDelay, p.pause, p.noSpeech];
  })).toEqual([3, 2, 15]);
  await input.fill('/voice delay 0'); await input.press('Enter');
  await expect(cmdNotice).toContainText('0 seconds (sends immediately)');
  await input.fill('/voice send on'); await input.press('Enter');
  await dictate('send right now');
  await expect(status).not.toContainText('Sending in');
  await expect.poll(async () => (await sent()).at(-1)).toBe('send right now');
  await input.fill('/voice delay 3'); await input.press('Enter');
  await input.fill('/voice pause 3'); await input.press('Enter');
  await input.fill('/voice timeout 30'); await input.press('Enter');
  await input.fill('/voice timeout 15 minutes'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Choose an idle timeout');
  await input.fill('/voice pause 2'); await input.press('Enter');
  await input.fill('/voice timeout 15'); await input.press('Enter');
  await input.fill(''); await dictate('wait three seconds');
  await expect(status).toContainText('Sending in 3 s');
  await page.clock.runFor(1500);
  expect((await sent()).at(-1)).not.toBe('wait three seconds');
  await page.clock.runFor(1700);
  await expect.poll(async () => (await sent()).at(-1)).toBe('wait three seconds');
  await input.fill('/voice send off'); await input.press('Enter');
  // In voice mode, read-back off silences playback, ambient hallucinations drop, and NO_RESPONSE renders muted.
  await input.fill('/voice on'); await input.press('Enter');
  await expect(page.locator('#voice-read-toggle')).toHaveText('Read-back: On');
  await expect(cmdNotice).toHaveCount(0);
  await page.locator('#voice-read-toggle').click();
  await expect(page.locator('#voice-read-toggle')).toHaveText('Read-back: Off');
  answers.push({status: 200, body: {text: 'quiet reply check'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(status).toContainText('Voice mode · read-back is off');
  const openedBeforeQuiet = await page.evaluate(() => (window as any).opened);
  await page.evaluate(([running, done]) => {
    const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false);
  }, [{...turn(6), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(6), state: 'completed', outcome: 'completed', chunks: ['Silent reply 6.']}]);
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(openedBeforeQuiet + 1);
  await input.fill('');
  answers.push({status: 200, body: {text: 'Thanks for watching.'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(input).toHaveValue('');
  await input.fill('/voice read on'); await input.press('Enter');
  const spokenBeforeIgnore = await page.evaluate(() => (window as any).spoken.length);
  const openedBeforeIgnore = await page.evaluate(() => (window as any).opened);
  answers.push({status: 200, body: {text: 'background chatter nearby'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await page.evaluate(([running, done]) => {
    const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false);
  }, [{...turn(16), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(16), state: 'completed', outcome: 'completed', chunks: ['NO_RESPONSE']}]);
  await expect(page.locator('.chat-ignored-chatter')).toHaveText('Ignored background speech.');
  await expect(page.locator('article.chat-turn')).not.toContainText('NO_RESPONSE');
  expect(await page.evaluate(() => (window as any).spoken.length)).toBe(spokenBeforeIgnore);
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(openedBeforeIgnore + 1);
  // Listen now and local spoken "Read-back off./on." commands re-arm automatically.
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
  await expect(input).toHaveAttribute('placeholder', 'listening...');
  await input.fill('');
  answers.push({status: 200, body: {text: 'Read-back off.'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(page.locator('#voice-read-toggle')).toHaveText('Read-back: Off');
  answers.push({status: 200, body: {text: 'Read-back on.'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(page.locator('#voice-read-toggle')).toHaveText('Read-back: On');
  // Status stays in-flow below command notice, idle timeout fires at 15 s, unknown option reports error.
  await input.fill('/voice status'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Idle timeout: 15 seconds');
  const noticeBox = await cmdNotice.boundingBox();
  const statusBox = await status.boundingBox();
  expect(statusBox!.y).toBeGreaterThanOrEqual(noticeBox!.y + noticeBox!.height - 1);
  await page.clock.runFor(15_500);
  await expect(status).toHaveText('Voice mode is off: no speech for 15 seconds.');
  await input.fill('/voice bogus'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Unknown /voice option');
});

test('Talk-back interruption (barge-in) handles grace window, backchannels, cancel, steering, and hung worker', async ({page}) => {
  const {posts, answers, mic, input, status, cmdNotice} = await setupDictationShell(page, {readAloud: true, installClock: true});
  await mountAccountDictation(page);
  const interruptCheck = page.locator('#voice-interrupt');
  await expect(interruptCheck).not.toBeChecked();
  await interruptCheck.check();
  await input.fill('/voice interrupt off'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Talk-back interruption is off');
  await expect(interruptCheck).not.toBeChecked();
  await input.fill('/voice interrupt on'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Talk-back interruption is on');
  await expect(interruptCheck).toBeChecked();
  await input.fill('/voice status'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Interrupt: on');
  await page.evaluate(() => document.querySelector('#account')?.remove());
  await installFakeVadWorker(page);
  await input.fill('/voice read on'); await input.press('Enter');
  await input.fill('/voice on'); await input.press('Enter');
  await expect(status).toContainText('Listening');
  answers.push({status: 200, body: {text: 'start reading'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  // Grace window ignores early speech; 7 frames after grace mute read-aloud and listen without canceling turn.
  await page.evaluate(running => {
    (window as any).composer.setAvailability({running: 'admitted'});
    (window as any).view.update('one', [running], false);
  }, {...turn(7), state: 'admitted', outcome: 'incomplete', chunks: ['Long reply to interrupt while the turn is still running. More words are still arriving']});
  await expect(status).toContainText('Reading · speak to interrupt');
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('reset'))).toBe(true);
  const cancelsBeforeBarge = await page.evaluate(() => (window as any).cancels);
  const stopsBeforeBarge = await page.evaluate(() => (window as any).stopCalls);
  await emitBargeIn(page, {waitGraceMs: 0});
  expect(await page.evaluate(() => [(window as any).cancels, (window as any).stopCalls])).toEqual([cancelsBeforeBarge, stopsBeforeBarge]);
  await emitBargeIn(page);
  expect(await page.evaluate(() => (window as any).cancels)).toBeGreaterThan(cancelsBeforeBarge);
  expect(await page.evaluate(() => (window as any).stopCalls)).toBe(stopsBeforeBarge);
  await expect(status).toContainText('Listening…');
  // Backchannel is ignored; explicit "Stop." cancels the running turn.
  await input.fill('');
  answers.push({status: 200, body: {text: 'uh-huh.'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('Working · speak to steer, or say "stop"');
  await expect(input).toHaveValue('');
  expect(posts.at(-1)?.type).toBe('audio/wav');
  expect(posts.at(-1)?.body).toEqual([0x52, 0x49, 0x46, 0x46]);
  await emitBargeIn(page);
  answers.push({status: 200, body: {text: 'Stop.'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('Stopped the running turn.');
  expect(await page.evaluate(() => (window as any).stopCalls)).toBe(stopsBeforeBarge + 1);
  const openedAfterCancel = await page.evaluate(() => (window as any).opened);
  await page.evaluate(canceled => {
    (window as any).composer.setAvailability({running: null});
    (window as any).view.update('one', [canceled], false);
  }, {...turn(7), state: 'canceled', outcome: 'incomplete', chunks: ['Long reply to interrupt while the turn is still running.']});
  await page.clock.runFor(300);
  expect(await page.evaluate(() => (window as any).opened)).toBe(openedAfterCancel);
  // Silent running turn barge-in queues a follow-up; "Never mind." cancels.
  const stopsBeforeSilent = await page.evaluate(() => (window as any).stopCalls);
  await page.evaluate(running => {
    (window as any).vadMessages = [];
    (window as any).composer.setAvailability({running: 'admitted'});
    (window as any).view.update('one', [running], false);
  }, {...turn(11), state: 'admitted', outcome: 'incomplete', chunks: ['…']});
  await expect(status).toContainText('Working · speak to steer, or say "stop"');
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('reset'))).toBe(true);
  await emitBargeIn(page, {waitGraceMs: 0});
  answers.push({status: 200, body: {text: 'check staging instead'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('check staging instead');
  expect(await page.evaluate(() => (window as any).stopCalls)).toBe(stopsBeforeSilent);
  await input.fill('');
  await emitBargeIn(page, {waitGraceMs: 0});
  answers.push({status: 200, body: {text: 'Never mind.'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('Stopped the running turn.');
  expect(await page.evaluate(() => (window as any).stopCalls)).toBe(stopsBeforeSilent + 1);
  await page.evaluate(done => {
    (window as any).composer.setAvailability({running: null});
    (window as any).view.update('one', [done], false);
  }, {...turn(11), state: 'canceled', outcome: 'incomplete', chunks: ['…']});
  // Steered completion speaks only post-steer text and re-arms voice mode.
  await page.evaluate(() => {
    const w = window as any; w.utterances.splice(0); w.spokenStart = w.spoken.length; w.vadMessages = [];
  });
  const steerRun = {...turn(17), state: 'admitted', outcome: 'incomplete', chunks: ['Checking the logs now.'],
    actions: [{type: 'tool_call', call_id: 'c-steer', round: 1, name: 'logs', origin: 'host', text: ''}]};
  await page.evaluate(running => {
    (window as any).composer.setAvailability({running: 'admitted'});
    (window as any).view.update('one', [running], false);
  }, steerRun);
  await expect.poll(() => page.evaluate(() => (window as any).spoken.slice((window as any).spokenStart))).toEqual(['Checking the logs now.']);
  await emitBargeIn(page);
  answers.push({status: 200, body: {text: 'focus on production'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('focus on production');
  await page.evaluate(done => {
    (window as any).composer.setAvailability({running: null});
    (window as any).view.update('one', [done], false);
  }, {
    ...steerRun, state: 'completed', outcome: 'completed',
    steering: [{sequence: 0, text: 'focus on production'}],
    chunks: ['Checking the logs now.', '\n\nProduction is healthy.'],
    actions: [...steerRun.actions, {type: 'tool_result', call_id: 'c-steer', round: 1, name: 'logs', origin: 'host', text: 'ok'}],
  });
  await expect.poll(() => page.evaluate(() => (window as any).spoken.slice((window as any).spokenStart)))
    .toEqual(['Checking the logs now.', 'Production is healthy.']);
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await expect(status).toContainText('Listening');
  // Spoken commands: "Yes." and questions pass through; "stop the voice mode" / idle "Stop." / "Dezk, stop listening" exit locally.
  for (const [id, reply, said, expected] of [
    [12, 'Should I deploy that now?', 'Yes.', 'Yes.'],
    [14, 'Reply 14.', 'How do I turn off voice mode?', 'How do I turn off voice mode?'],
    [15, 'Reply 15.', 'Can you explain how to turn off voice mode?', 'Can you explain how to turn off voice mode?'],
  ] as const) {
    await input.fill('');
    await page.evaluate(([running, done]) => {
      const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false);
    }, [{...turn(id), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(id), state: 'completed', outcome: 'completed', chunks: [reply]}]);
    await expect(status).toContainText('Reading · speak to interrupt');
    await emitBargeIn(page);
    answers.push({status: 200, body: {text: said}});
    await page.clock.runFor(2200);
    await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
    await expect(input).toHaveValue(expected);
    await expect(page.locator('#voice-mode-off')).toHaveCount(1);
  }
  await input.fill('');
  await page.evaluate(([running, done]) => {
    const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false);
  }, [{...turn(13), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(13), state: 'completed', outcome: 'completed', chunks: ['Reply 13.']}]);
  await emitBargeIn(page);
  answers.push({status: 200, body: {text: 'Okay, I want you to stop the voice mode now.'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(page.locator('#voice-mode-off')).toHaveCount(0);
  await expect(status).toContainText('Voice mode is off.');
  for (const exitPhrase of ['Stop.', 'Dezk, stop listening to me.']) {
    await input.fill('/voice on'); await input.press('Enter');
    await expect(status).toContainText('Listening');
    answers.push({status: 200, body: {text: exitPhrase}});
    await page.evaluate(() => { (window as any).level = 0.2; });
    await page.clock.runFor(600);
    await page.evaluate(() => { (window as any).level = 0; });
    await page.clock.runFor(2200);
    await expect(page.locator('#voice-mode-off')).toHaveCount(0);
    await expect(status).toHaveText('Voice mode is off. Type /voice to start it again.');
  }
  // Turning voice mode off mid-capture releases holdReading; idle "Stop." during read-aloud stops playback,
  // /voice on resumes paused listening, a suppressed turn re-arms the mic, and a worker hanging on init times out at 15 s.
  await input.fill('/voice on'); await input.press('Enter');
  answers.push({status: 200, body: {text: 'read something aloud'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await expect(input).toHaveValue('read something aloud');
  await input.fill('');
  await page.evaluate(([running, done]) => {
    const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false);
  }, [{...turn(18), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(18), state: 'completed', outcome: 'completed', chunks: ['Reply 18 to stop reading by voice.']}]);
  await expect(status).toContainText('Reading · speak to interrupt');
  await emitBargeIn(page);
  await expect(status).toContainText('Listening…');
  const cancelsBeforeStopRead = await page.evaluate(() => (window as any).cancels);
  answers.push({status: 200, body: {text: 'Stop.'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('');
  await expect.poll(() => page.evaluate(() => (window as any).cancels)).toBeGreaterThan(cancelsBeforeStopRead);
  await expect(status).toContainText('Listening');
  await expect(page.locator('#voice-mode-off')).toHaveCount(1);
  // /voice on while paused on a draft resumes listening immediately.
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
  // A suppressed non-canceled turn (muted by barge-in backchannel) still re-arms voice mode on completion.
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
  await emitBargeIn(page);
  answers.push({status: 200, body: {text: 'uh-huh.'}});
  await page.clock.runFor(2200);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(status).toContainText('Working · speak to steer, or say "stop"');
  const openedBeforeSuppressedDone = await page.evaluate(() => (window as any).opened);
  await page.evaluate(done => {
    (window as any).composer.setAvailability({running: null});
    (window as any).view.update('one', [done], false);
  }, {
    ...suppressedRun, state: 'completed', outcome: 'completed',
    chunks: ['Streaming part before backchannel barge-in. Finished silently.'],
    actions: [...suppressedRun.actions, {type: 'tool_result', call_id: 'c-suppressed', round: 1, name: 'logs', origin: 'host', text: 'ok'}],
  });
  await expect.poll(() => page.evaluate(() => (window as any).opened)).toBe(openedBeforeSuppressedDone + 1);
  await expect(status).toContainText('Listening');
  // Turning voice mode off mid-capture drops the clip and releases holdReading for subsequent replies.
  const postsBeforeCancel = posts.length;
  await page.evaluate(([running, done]) => {
    const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false);
  }, [{...turn(8), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(8), state: 'completed', outcome: 'completed', chunks: ['Reply 8.']}]);
  await emitBargeIn(page);
  await page.evaluate(() => { (window as any).spoken = []; });
  await page.evaluate(([running, done]) => {
    const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false);
  }, [{...turn(88), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(88), state: 'completed', outcome: 'completed', chunks: ['Queued during barge-in.']}]);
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
  await page.evaluate(([running, done]) => {
    const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false);
  }, [{...turn(9), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(9), state: 'completed', outcome: 'completed', chunks: ['After cancel reply 9.']}]);
  await expect.poll(() => page.evaluate(() => (window as any).spoken.at(-1))).toBe('After cancel reply 9.');
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await page.evaluate(() => {
    const w = window as any; w.vadMessages = []; w.hangWorkerInit = true;
    const PrevWorker = w.Worker;
    w.Worker = class extends PrevWorker {
      postMessage(msg: any) {
        if (msg.type === 'init' && w.hangWorkerInit) { w.vadMessages.push('init-hung'); return; }
        super.postMessage(msg);
      }
    };
  });
  await input.fill('/voice on'); await input.press('Enter');
  answers.push({status: 200, body: {text: 'test hung worker'}});
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(2200);
  await page.evaluate(([running, done]) => {
    const view = (window as any).view; view.update('one', [running], false); view.update('one', [done], false);
  }, [{...turn(10), state: 'admitted', outcome: 'incomplete', chunks: ['…']}, {...turn(10), state: 'completed', outcome: 'completed', chunks: ['Reply 10.']}]);
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('init-hung'))).toBe(true);
  await page.clock.runFor(15_500);
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('terminate'))).toBe(true);
  expect(await page.evaluate(() => (window as any).opened - (window as any).tracksStopped)).toBe(0);
});

test('Tier-1 wake standby handles progress, fallback, non-wake phrases, custom phrases, and live preview', async ({page}) => {
  const {posts, answers, input, status, cmdNotice} = await setupDictationShell(page, {readAloud: true, installClock: true});
  await installFakeVadWorker(page);
  await installFakeWakeWorker(page, {deferWorkerReady: true});
  // 'alive' ack keeps WASM/Silero download from timing out at 15 s.
  await input.fill('/voice wake on'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Wake-word standby is on');
  await expect(cmdNotice).toContainText('Auto-send dictation was turned on.');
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
  expect(await page.evaluate(() => (window as any).initMeta.at(-1)?.preload)).toEqual({needOww: true, needHeyDezk: true, needAsr: false});
  expect(await page.evaluate(() => (window as any).wakeInitCalls.at(-1))).toEqual({needOww: true, needHeyDezk: true, needAsr: false});
  // Falling back from OWW failure to TinyASR extends the deadline past 125 s.
  await input.fill('/voice wake off'); await input.press('Enter');
  await page.evaluate(() => { const w = window as any; w.vadMessages = []; w.wakeFailOnce = true; w.deferWakeInit = true; });
  await input.fill('/voice wake on'); await input.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).wakeInitCalls.at(-1))).toEqual({needOww: false, needHeyDezk: false, needAsr: true});
  await page.clock.runFor(95_000);
  await page.evaluate(() => (window as any).emitWorkerProgress(40, 100));
  await expect(status).toContainText('Loading wake word… 40%');
  await page.clock.runFor(40_000);
  expect(await page.evaluate(() => (window as any).vadMessages.includes('terminate'))).toBe(false);
  await page.evaluate(() => (window as any).flushWakeInit());
  await expect(status).toContainText('Listening for "Hey Dezk"');
  expect(await page.evaluate(() => {
    const w = window as any;
    const files = ['silero_vad_v5.onnx', 'ort-wasm-simd-threaded.wasm', 'ort-wasm-simd-threaded.mjs', 'tinyasr-en.tzf.gz'];
    return [w.initMeta.at(-1), w.wakeInitMeta.at(-1)].every(m =>
      typeof m?.baseUrl === 'string' && new URL(m.baseUrl).pathname === '/static/tenancy/chat-assets/vad/'
      && files.every(name => /^[0-9a-f]{16}$/.test(m?.fileHashes?.[name] || '')));
  })).toBe(true);
  // Non-wake phrases stay in standby without false-waking or sending requests.
  for (const nonWake of [
    'just talking about my desk later', 'Okay, does the meeting start at 3?', 'Okay, test the build',
    'A test of the build', 'A dev build failed', 'A disk is full', 'A desk lamp fell over',
    'Hi Dev, how are you?', 'He put a desk in the corner', 'They desk is messy', 'I said hey test',
    'Hey, does it work?',
  ]) {
    await page.evaluate(text => { (window as any).wakeNextText = text; }, nonWake);
    await emitVadUtterance(page);
    await expect(status).toContainText('Listening for "Hey Dezk"');
  }
  await page.clock.runFor(35_000);
  expect(posts).toHaveLength(0);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  const liveMeter = status.locator('.voice-live-meter');
  await expect(liveMeter).toHaveAttribute('data-audio', 'quiet');
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.1, rms: 0.015, neural: true}}); });
  await expect(liveMeter).toHaveAttribute('data-audio', 'noise');
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.08, neural: true}}); });
  await expect(liveMeter).toHaveAttribute('data-audio', 'speech');
  await input.fill('/voice status'); await input.press('Enter');
  await expect(cmdNotice).toContainText('VAD 0.90');
  await expect(cmdNotice).toContainText('last heard "Hey, does it work?"');
  expect(posts).toHaveLength(0);
  // Bare wake prompts and opens voice-mode listening; wake + command enters follow-up voice mode and returns on idle.
  await input.fill('/voice read on'); await input.press('Enter');
  await page.evaluate(() => { (window as any).wakeNextText = 'Hey desk.'; (window as any).cueTones = []; });
  await emitVadUtterance(page);
  await expect(status).toContainText('Listening…');
  expect(await page.evaluate(() => (window as any).cueTones)).toEqual([587.33, 880]);
  await page.clock.runFor(1600);
  await expect.poll(() => page.evaluate(() => (window as any).spoken.at(-1))).toBe('How can I help you today?');
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await page.clock.runFor(31_000);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await input.fill('/voice read off'); await input.press('Enter');
  for (const wakeOnly of ['Hey. Desk.', 'A desk.', 'Um, hey desk.', 'So, hey desk.', 'Wait, hey desk.']) {
    await page.evaluate(text => { (window as any).wakeNextText = text; (window as any).cueTones = []; }, wakeOnly);
    await emitVadUtterance(page);
    await expect(status).toContainText('Listening…');
    expect(await page.evaluate(() => (window as any).cueTones)).toEqual([587.33, 880]);
    await page.clock.runFor(5200);
    await expect(status).toContainText('Listening for "Hey Dezk"');
  }
  await input.fill('/voice read on'); await input.press('Enter');
  await input.fill('/voice delay 3'); await input.press('Enter');
  await input.fill('/voice send on'); await input.press('Enter');
  answers.push({status: 200, body: {text: 'Hey, Dezk, check my calendar'}});
  await page.evaluate(() => { (window as any).vadMessages = []; (window as any).wakeNextText = 'Hey, desk, check my calendar'; });
  await emitVadUtterance(page);
  await expect(input).toHaveValue('check my calendar');
  await page.clock.runFor(3500);
  expect(await page.evaluate(() => {
    const msgs: string[] = (window as any).vadMessages;
    return msgs.indexOf('capture-start:wake') >= 0 && msgs.indexOf('capture-start:wake') < msgs.indexOf('wake-mode:false');
  })).toBe(true);
  expect(posts).toHaveLength(1);
  // Closing phrases return follow-up voice mode to wake standby; "No thanks" stays a normal reply.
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
  // Return to wake-word standby before testing custom wake phrases.
  await input.fill('/voice off'); await input.press('Enter');
  await input.fill('/voice wake on'); await input.press('Enter');
  await input.fill('/voice send off'); await input.press('Enter');
  await input.fill('/voice wake phrase Hey café-1'); await input.press('Enter');
  await expect(status).toContainText('Listening for "Hey café-1"');
  await page.evaluate(() => { (window as any).wakeNextText = 'A café-1 crashed today'; });
  await emitVadUtterance(page);
  await expect(status).toContainText('Listening for "Hey café-1"');
  for (const customWake of ['Hey, café-1, open my notes', 'A café-1, open my notes', 'Sorry, hey café-1, open my notes']) {
    await input.fill('');
    answers.push({status: 200, body: {text: customWake}});
    await page.evaluate(text => { (window as any).wakeNextText = text; }, customWake);
    await emitVadUtterance(page);
    await expect(input).toHaveValue('open my notes');
    await expect(status).toContainText('Listening for "Hey café-1"');
  }
  await input.fill('/voice wake phrase Yo Baby'); await input.press('Enter');
  for (const nonYo of ['Your baby is sleeping', "You're baby is sleeping"]) {
    await page.evaluate(text => { (window as any).wakeNextText = text; }, nonYo);
    await emitVadUtterance(page);
    await expect(status).toContainText('Listening for "Yo Baby"');
  }
  for (const yoWake of ["You're baby, open my notes", 'Your baby, open my notes']) {
    await input.fill('');
    answers.push({status: 200, body: {text: yoWake}});
    await page.evaluate(text => { (window as any).wakeNextText = text; }, yoWake);
    await emitVadUtterance(page);
    await expect(input).toHaveValue('open my notes');
  }
  await input.fill('/voice wake phrase OK Computer'); await input.press('Enter');
  await page.evaluate(() => { (window as any).wakeNextText = "That's okay, computer crashed again"; });
  await emitVadUtterance(page);
  await expect(status).toContainText('Listening for "OK Computer"');
  await input.fill('/voice wake phrase reset'); await input.press('Enter');
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // Speech-onset warm-up, live preview, semantic endpointing, stale preview guard, and error retry.
  await input.fill('');
  const warmupsBefore = await page.evaluate(() => (window as any).warmups);
  const postsBeforePreview = posts.length;
  await page.evaluate(() => { (window as any).wakeNextText = 'Hey desk.'; (window as any).previewNextText = 'Can you check my calendar and'; });
  await emitVadUtterance(page);
  await expect(status).toContainText('Listening…');
  expect(await page.evaluate(() => (window as any).warmups)).toBeGreaterThan(warmupsBefore);
  await emitVadUtterance(page, {pauseMs: 650});
  await expect(status).toContainText('Listening · “Can you check my calendar and”');
  expect(posts).toHaveLength(postsBeforePreview);
  // An unpunctuated multi-word fragment also stays open past 550 ms.
  await page.evaluate(() => { (window as any).previewNextText = 'Set a timer for five'; });
  await emitVadUtterance(page, {pauseMs: 650});
  await expect(status).toContainText('Listening · “Set a timer for five”');
  expect(posts).toHaveLength(postsBeforePreview);
  // Stale pause preview after speaker resumed does not cut off capture.
  await page.evaluate(() => { (window as any).vadMessages = []; (window as any).deferPreview = true; (window as any).previewNextText = 'Check my calendar today.'; });
  await emitVadUtterance(page, {pauseMs: 650});
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('capture-preview:pause');
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}}); });
  await page.clock.runFor(650);
  await page.evaluate(() => { (window as any).flushPreview?.(); });
  await expect(status).toContainText('Listening · “Check my calendar today.”');
  expect(posts).toHaveLength(postsBeforePreview);
  // Worker-flagged resumed pause preview (msg.resumed === true) also stays open.
  await page.evaluate(() => { (window as any).vadMessages = []; (window as any).previewNextResumed = true; (window as any).previewNextText = 'Check my calendar now.'; });
  await emitVadUtterance(page, {pauseMs: 650});
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('capture-preview:pause');
  await expect(status).toContainText('Listening · “Check my calendar now.”');
  expect(posts).toHaveLength(postsBeforePreview);
  await page.evaluate(() => { (window as any).previewNextResumed = false; });
  // Punctuated preview finishes early without waiting 2000 ms.
  answers.push({status: 200, body: {text: 'Can you check my calendar and email today?'}});
  await page.evaluate(() => { (window as any).previewNextText = 'Can you check my calendar and email today?'; });
  await emitVadUtterance(page, {pauseMs: 650});
  await expect(input).toHaveValue('Can you check my calendar and email today?');
  expect(posts).toHaveLength(postsBeforePreview + 1);
  // Speech error offers Try again; plain /voice mode lazy-loads TinyASR live preview while speaking.
  answers.push({status: 503, body: {error: 'The speech service had a problem. Try again, or type your message.'}});
  await page.evaluate(() => { (window as any).wakeNextText = 'Hey, desk, check my inbox'; (window as any).previewNextText = ''; });
  await emitVadUtterance(page);
  await expect(status).toContainText('The speech service had a problem. Try again, or type your message.');
  await expect(status).toHaveClass(/refused/);
  await expect(status).not.toHaveClass(/is-live/);
  await expect(status.locator('.composer-dictation-dot')).toHaveCount(0);
  await expect(input).toHaveAttribute('placeholder', 'Message your agent');
  await page.locator('#voice-wake-retry').click();
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await expect(input).toHaveAttribute('placeholder', 'listening...');
  await input.fill('/voice wake off'); await input.press('Enter');
  await input.fill('');
  await input.fill('/voice on'); await input.press('Enter');
  await page.evaluate(() => { (window as any).previewNextText = 'set a timer for five'; (window as any).level = 0.2; });
  await page.clock.runFor(600);
  await expect(status).toContainText('Listening · “set a timer for five”');
  answers.push({status: 200, body: {text: 'Set a timer for five minutes.'}});
  await page.evaluate(() => { (window as any).previewNextText = 'Set a timer for five minutes.'; });
  await page.clock.runFor(250);
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(700);
  await expect(input).toHaveValue('Set a timer for five minutes.');
});

test('Streaming STT over /chat/speech/stream sends PCM16 frames, deltas, and falls back on buffer overflow', async ({page}) => {
  const {posts, answers, input, status} = await setupDictationShell(page, {readAloud: true, installClock: true});
  await installFakeVadWorker(page);
  await installFakeWakeWorker(page);
  await installFakeStreamingStt(page);
  await input.fill('/voice on'); await input.press('Enter');
  await expect(status).toContainText('Listening…');
  await page.evaluate(() => { (window as any).streamCommitSegments = ['Check my inbox', 'today.']; (window as any).level = 0.2; });
  await page.clock.runFor(250);
  await expect.poll(() => page.evaluate(() => (window as any).streamSockets.length)).toBe(1);
  expect(await page.evaluate(() => (window as any).streamSockets[0].url)).toBe('wss://chat.test/chat/speech/stream');
  await page.evaluate(() => {
    const w = window as any;
    w.workletPort?.onmessage?.({data: new Float32Array(512).fill(0.1)});
    w.streamSockets[0].onmessage({data: JSON.stringify({type: 'committed', item_id: 's1'})});
    w.streamSockets[0].onmessage({data: JSON.stringify({type: 'delta', item_id: 's1', text: 'Check my', replace: true})});
    w.streamSockets[0].onmessage({data: JSON.stringify({type: 'delta', item_id: 's1', text: 'Check my inbox', replace: true})});
  });
  expect(await page.evaluate(() => (window as any).streamSentBinary)).toBe(768 * 2);
  await expect(status).toContainText('Listening (live) · “Check my inbox”');
  await page.evaluate(() => {
    const w = window as any;
    w.workletPort?.onmessage?.({data: new Float32Array(512).fill(0.1)});
    w.level = 0;
  });
  await page.clock.runFor(700);
  await expect(input).toHaveValue('Check my inbox today.');
  expect(posts).toHaveLength(0);
  expect(await page.evaluate(() => (window as any).streamSentText.some((m: string) => m.includes('"commit"')))).toBe(true);
  await page.locator('#voice-mode-off').click();
  // Pre-handshake buffer overflow (>160 frames before ready) falls back to /api/speech/transcribe.
  await input.fill('');
  answers.push({status: 200, body: {text: 'Fallback full clip.'}});
  await page.evaluate(() => { (window as any).streamHoldReady = true; });
  await input.fill('/voice on'); await input.press('Enter');
  await page.evaluate(() => { (window as any).level = 0.2; });
  await page.clock.runFor(250);
  await expect.poll(() => page.evaluate(() => (window as any).streamSockets.length)).toBe(2);
  await page.evaluate(() => {
    const frame = new Float32Array(512).fill(0.1);
    for (let i = 0; i < 165; i++) (window as any).workletPort?.onmessage?.({data: frame});
    (window as any).level = 0;
  });
  await page.clock.runFor(1600);
  await expect(input).toHaveValue('Fallback full clip.');
  expect(posts).toHaveLength(1);
});

test('Tier-2 openWakeWord, frame replay, custom enrollment, and lifecycle teardown work cleanly', async ({page}) => {
  const {posts, answers, input, status, cmdNotice} = await setupDictationShell(page, {readAloud: true, installClock: true});
  await installFakeVadWorker(page);
  await installFakeWakeWorker(page);
  await installFakeStreamingStt(page);
  // Tier-1 quick retry preserves post-check frames (`wake-clear:<seq>`) and post-wake speech replays to streaming STT.
  await input.fill('/voice wake on'); await input.press('Enter');
  await input.fill('/voice send off'); await input.press('Enter');
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await page.evaluate(() => {
    const w = window as any;
    w.vadMessages = []; w.deferWake = true; w.wakeNextText = 'random background noise'; w.wakeNextEndSeq = 10;
    for (let i = 0; i < 4; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(300);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await page.evaluate(() => {
    const w = window as any; w.wakeNextText = 'Hey desk.'; w.wakeNextEndSeq = 20;
    for (let i = 0; i < 4; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
    w.flushWake?.();
  });
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('wake-clear:10');
  await page.evaluate(() => { (window as any).deferWake = true; });
  await page.clock.runFor(300);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await page.evaluate(() => {
    const w = window as any;
    w.streamSentBinary = 0; w.streamCommitSegments = ['Summarize my inbox', 'now.'];
    for (let i = 0; i < 25; i++) w.workletPort?.onmessage?.({data: new Float32Array(512).fill(0.1)});
    for (let i = 0; i < 3; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
    w.flushWake?.();
  });
  await expect(status).toContainText('Listening…');
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('capture-start:fresh:after20');
  await expect.poll(() => page.evaluate(() => (window as any).streamSentBinary)).toBe(5 * 768 * 2);
  await page.clock.runFor(2100);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('Summarize my inbox now.');
  expect(posts).toHaveLength(0);
  // Post-pause ASR follow-up keeps a mid-sentence wake phrase intact (startSeq).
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
  // Single-breath continuous wake (650 ms mid-utterance check) streams and strips wake prefix.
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
    (window as any).streamSockets.at(-1).onmessage({data: JSON.stringify({type: 'delta', item_id: 's1', text: 'Hey desk, check my'})});
  });
  await expect(status).toContainText('Listening (live) · “check my”');
  await page.clock.runFor(2100);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true}}); });
  await expect(input).toHaveValue('check my calendar today.');
  // Frames with seq <= checkedEndSeq drained during checking do not count as command speech.
  await page.evaluate(() => {
    const w = window as any;
    w.deferWake = true; w.wakeNextText = 'Hey desk.'; w.wakeNextStartSeq = 1; w.wakeNextEndSeq = 15;
    for (let i = 0; i < 4; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true, seq: i + 1}});
  });
  await page.clock.runFor(300);
  await page.evaluate(() => { (window as any).vadWorker.onmessage({data: {type: 'prob', p: 0.05, rms: 0.001, neural: true, seq: 10}}); });
  await page.evaluate(() => {
    const w = window as any;
    for (let seq = 12; seq <= 14; seq++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true, seq}});
    w.flushWake?.();
  });
  await expect(status).toContainText('Listening…');
  await page.clock.runFor(1600);
  await expect.poll(() => page.evaluate(() => (window as any).spoken.at(-1))).toBe('How can I help you today?');
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await page.evaluate(() => { const w = window as any; w.wakeNextStartSeq = undefined; w.wakeNextEndSeq = undefined; w.deferWake = false; });
  await input.fill('/voice off'); await input.press('Enter');
  expect(posts).toHaveLength(0);
  // Tier-2 openWakeWord neural spotting, leading-only strip, and 3-sample custom phrase enrollment.
  await input.fill('/voice wake off'); await input.press('Enter');
  await page.evaluate(() => { const w = window as any; w.fakeOwwReady = true; w.vadMessages = []; w.deferWake = false; w.wakeNextEndSeq = undefined; });
  await input.fill('/voice wake on'); await input.press('Enter');
  await input.fill('/voice send off'); await input.press('Enter');
  await expect(status).toContainText('Listening for "Hey Dezk"');
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('wake-config:hey_dezk:0');
  await input.fill('/voice status'); await input.press('Enter');
  await expect(cmdNotice).toContainText('neural');
  await input.fill('');
  // When neural openWakeWord is active, speech bursts do NOT run TinyASR wake-check, and wake-spot triggers fresh capture.
  await page.evaluate(() => {
    const w = window as any;
    w.vadMessages = []; w.streamSentBinary = 0; w.streamCommitSegments = ['write hey desk', 'on the sign'];
    for (let i = 0; i < 25; i++) w.workletPort?.onmessage?.({data: new Float32Array(512).fill(0.1)});
    for (let i = 0; i < 6; i++) w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true, seq: i + 1}});
  });
  await page.clock.runFor(700);
  expect(await page.evaluate(() => (window as any).vadMessages.includes('wake-check'))).toBe(false);
  await page.evaluate(() => {
    (window as any).vadWorker.onmessage({data: {type: 'wake-spot', seq: 25, score: 0.99, source: 'hey_dezk'}});
  });
  await expect(status).toContainText('Listening…');
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('capture-start:fresh:after20');
  await emitVadUtterance(page, {speechFrames: 3, pauseMs: 2100});
  await expect(input).toHaveValue('write hey desk on the sign');
  // Bare "Hey Dezk." transcript strips to empty and enters Voice mode.
  await input.fill('');
  const spokenBeforeBareText = await page.evaluate(() => (window as any).spoken.length);
  answers.push({status: 200, body: {text: 'Hey Dezk.'}});
  await page.evaluate(() => {
    const w = window as any;
    w.streamCommitSegments = ['Hey Dezk.', ''];
    w.vadWorker.onmessage({data: {type: 'wake-spot', seq: 35, score: 0.99, source: 'hey_dezk'}});
  });
  await page.clock.runFor(300);
  await emitVadUtterance(page, {speechFrames: 3, pauseMs: 2100});
  await expect.poll(() => page.evaluate(before => {
    const w = window as any; return w.spoken.length > before ? w.spoken.at(-1) : null;
  }, spokenBeforeBareText)).toBe('How can I help you today?');
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await input.fill('/voice off'); await input.press('Enter');
  await input.fill('/voice wake on'); await input.press('Enter');
  await input.fill('/voice send off'); await input.press('Enter');
  // Training refused for built-in "Hey Dezk"; custom phrase enrolls 3 samples locally and handles storage quota error.
  await input.fill('/voice wake train'); await input.press('Enter');
  await expect(cmdNotice).toContainText('built-in neural wake model');
  await input.fill('/voice wake phrase Yo Baby'); await input.press('Enter');
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('wake-config:asr:0');
  await input.fill('/voice wake train'); await input.press('Enter');
  await expect(status).toContainText('Say "Yo Baby" (1 of 3)');
  expect(await page.evaluate(() => (window as any).wakeInitCalls.at(-1))).toEqual({
    needOww: true, needHeyDezk: false, needAsr: false,
  });
  for (let sample = 1; sample <= 3; sample++) {
    await emitVadUtterance(page, {speechFrames: 8, pauseMs: 500});
    if (sample < 3) await expect(status).toContainText(`Got ${sample} of 3`);
  }
  await expect(status).toContainText('Listening for "Yo Baby"');
  expect(await page.evaluate(() => (window as any).vadMessages)).toContain('wake-config:custom:3');
  await input.fill('/voice status'); await input.press('Enter');
  await expect(cmdNotice).toContainText('trained (3 samples)');
  await input.fill('/voice wake train clear'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Cleared local wake-phrase training for "Yo Baby"');
  await page.evaluate(() => {
    const proto = Object.getPrototypeOf(localStorage);
    (window as any).__origSetItem = proto.setItem;
    proto.setItem = function(key: string, value: string) {
      if (String(key).includes('wake-templates')) throw new DOMException('Quota exceeded', 'QuotaExceededError');
      return (window as any).__origSetItem.call(this, key, value);
    };
  });
  await input.fill('/voice wake train'); await input.press('Enter');
  for (let sample = 1; sample <= 3; sample++) await emitVadUtterance(page, {speechFrames: 8, pauseMs: 500});
  await expect(status).toContainText('Could not save wake-phrase samples in this browser.');
  await page.evaluate(() => {
    const proto = Object.getPrototypeOf(localStorage);
    if ((window as any).__origSetItem) proto.setItem = (window as any).__origSetItem;
  });
  await input.fill('/voice wake phrase reset'); await input.press('Enter');
  await input.fill('/voice wake on'); await input.press('Enter');
  await input.fill('/voice send off'); await input.press('Enter');
  await input.fill('/voice read on'); await input.press('Enter');
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // Bare neural wake with trailing frames below MIN_COMMAND_SPEECH_FRAMES enters Voice mode without uploads.
  const postsBeforeBareFrames = posts.length;
  const spokenBeforeBareFrames = await page.evaluate(() => (window as any).spoken.length);
  await page.evaluate(() => {
    const w = window as any;
    w.vadWorker.onmessage({data: {type: 'wake-spot', seq: 40, score: 0.99, source: 'hey_dezk'}});
    w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
    w.vadWorker.onmessage({data: {type: 'prob', p: 0.9, rms: 0.2, neural: true}});
  });
  await page.clock.runFor(1600);
  await expect.poll(() => page.evaluate(before => {
    const w = window as any; return w.spoken.length > before ? w.spoken.at(-1) : null;
  }, spokenBeforeBareFrames)).toBe('How can I help you today?');
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  expect(posts).toHaveLength(postsBeforeBareFrames);
  await input.fill('/voice off'); await input.press('Enter');
  await input.fill('/voice wake on'); await input.press('Enter');
  await input.fill('/voice send off'); await input.press('Enter');
  // Bare neural wake with empty STT fallback enters Voice mode instead of stalling standby.
  answers.push({status: 200, body: {text: ''}});
  const spokenBeforeEmpty = await page.evaluate(() => (window as any).spoken.length);
  await page.evaluate(() => {
    const w = window as any;
    w.streamCommitSegments = ['', ''];
    w.vadWorker.onmessage({data: {type: 'wake-spot', seq: 50, score: 0.99, source: 'hey_dezk'}});
  });
  await page.clock.runFor(300);
  await emitVadUtterance(page, {speechFrames: 3, pauseMs: 2100});
  await expect.poll(() => page.evaluate(before => {
    const w = window as any; return w.spoken.length > before ? w.spoken.at(-1) : null;
  }, spokenBeforeEmpty)).toBe('How can I help you today?');
  await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
  await input.fill('/voice off'); await input.press('Enter');
  // Account checkbox auto-enables auto-send; track.onended, visibilitychange, #wake-toggle, and company policy tear down cleanly.
  await mountAccountDictation(page);
  await page.locator('#dictation-send').uncheck();
  await expect(page.locator('#voice-wake-word')).not.toBeChecked();
  await expect(page.locator('#voice-wake-phrase')).toHaveCount(0);
  await page.locator('#voice-wake-word').check();
  await expect(page.locator('#voice-wake-phrase')).toBeVisible();
  await expect(page.locator('#dictation-send')).toBeChecked();
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('dezk.read-aloud.member-1')!).send)).toBe(true);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await page.evaluate(() => document.querySelector('#account')?.remove());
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
  await page.evaluate(() => { (window as any).hiddenPage = false; document.dispatchEvent(new Event('visibilitychange')); });
  await expect(status).toContainText('Listening for "Hey Dezk"');
  const wakeBtn = page.locator('#wake-toggle');
  await expect(wakeBtn).toBeVisible();
  await expect(wakeBtn).toHaveAttribute('aria-pressed', 'true');
  await wakeBtn.click();
  await expect(wakeBtn).toHaveAttribute('aria-pressed', 'false');
  await expect(status).toBeHidden();
  await wakeBtn.click();
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await expect(wakeBtn).toHaveAttribute('aria-pressed', 'true');
  // Noise gate setting updates /voice status, mic EQ meter, and Account selector.
  await input.fill('/voice on'); await input.press('Enter');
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
  await mountAccountDictation(page);
  await page.locator('.voice-advanced > summary').click();
  const noiseSelect = page.locator('#voice-noise-filter');
  await expect(noiseSelect).toHaveValue('noisy');
  for (const mode of ['quiet', 'normal'] as const) {
    await noiseSelect.selectOption(mode);
    expect(await page.evaluate(() => JSON.parse(localStorage.getItem('dezk.read-aloud.member-1')!).noiseFilter)).toBe(mode);
  }
  await page.evaluate(() => document.querySelector('#account')?.remove());
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(31_000);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  // Wake-invoked voice mode returns to wake standby after idle timeout, conversation switch, or hidden tab.
  const triggerBareWake = async (seq: number) => {
    const before = await page.evaluate(() => (window as any).spoken.length);
    await page.evaluate(s => { (window as any).vadWorker.onmessage({data: {type: 'wake-spot', seq: s, score: 0.99, source: 'hey_dezk'}}); }, seq);
    await page.clock.runFor(1600);
    await expect.poll(() => page.evaluate(b => { const w = window as any; return w.spoken.length > b ? w.spoken.at(-1) : null; }, before)).toBe('How can I help you today?');
    await page.evaluate(() => { for (const utterance of (window as any).utterances.splice(0)) utterance.onend?.(); });
    await expect(status).toContainText('Listening…');
  };
  await triggerBareWake(60);
  await page.evaluate(() => { (window as any).vadWorker.onmessage?.({data: {type: 'wake-ready', sessionId: 0, ok: false, owwReady: false, heyDezkReady: false, asrReady: false}}); });
  await page.evaluate(() => { (window as any).level = 0; });
  await page.clock.runFor(31_000);
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await expect(wakeBtn).toHaveAttribute('aria-pressed', 'true');
  await triggerBareWake(65);
  await page.evaluate(() => { (window as any).composer.showDraft(''); });
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await expect(wakeBtn).toHaveAttribute('aria-pressed', 'true');
  await triggerBareWake(70);
  await page.evaluate(() => { (window as any).vadMessages = []; (window as any).hiddenPage = true; document.dispatchEvent(new Event('visibilitychange')); });
  await expect(status).toBeHidden();
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('terminate'))).toBe(true);
  expect(await page.evaluate(() => (window as any).opened - (window as any).tracksStopped)).toBe(0);
  await page.evaluate(() => { (window as any).hiddenPage = false; document.dispatchEvent(new Event('visibilitychange')); });
  await expect(status).toContainText('Listening for "Hey Dezk"');
  await expect(wakeBtn).toHaveAttribute('aria-pressed', 'true');
  // Company policy off stops active standby immediately and refuses re-activation.
  await page.evaluate(() => { (window as any).vadMessages = []; (window as any).PlatformChatView.setWakeWordPolicy(false); });
  await expect(status).toContainText('Wake-word standby is off: disabled by your company.');
  await expect.poll(() => page.evaluate(() => (window as any).vadMessages.includes('terminate'))).toBe(true);
  await input.fill('/voice wake on'); await input.press('Enter');
  await expect(cmdNotice).toContainText('Wake-word standby is off for your company');
});
