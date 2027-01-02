import {test, expect, shell, script, installFakeSpeechSynthesis} from './harness/voice-shell';

// ADR 0305 & ADR 0312: Admin -> Voice settings (dictation, read aloud, wake-word policy) and Account voice picker layout.
test('Admin Voice settings configure dictation, read aloud, wake-word policy, and refresh on change', async ({page}) => {
  await installFakeSpeechSynthesis(page);
  await shell(page);
  await page.addStyleTag({content: script('appearance.css')});
  const saves: unknown[] = [];
  const snapshot = {
    browser_voices: 'local_and_online', dictation: false, wake_word: true, key: '', base_url: '', model: '', working: false,
    provider_voice: false, voice_key: '', voice_base_url: '', voice_model: '', voice_name: '', voice_working: false,
    suggested_voice_models: {'openai-api': 'gpt-4o-mini-tts', openai: 'tts-1'}, suggested_voice: 'alloy',
    browser_voice_choices: [
      {value: 'local_and_online', label: 'Local and online', help: 'Any voice of the browser.'},
      {value: 'local_only', label: 'Local only', help: 'Only voices on the device.'},
      {value: 'off', label: 'Off', help: 'No Listen button.'},
    ],
    keys: [
      {id: 'k1', name: 'OPENAI 2', provider: 'openai-api', kind: 'OpenAI API'},
      {id: 'k2', name: 'Team speech server', provider: 'openai', kind: 'OpenAI-compatible'},
    ],
    openai_api_base: 'https://api.openai.com',
    suggested_models: {'openai-api': 'gpt-4o-mini-transcribe', openai: 'whisper-1'},
  };
  await page.route('**/company/voice-settings', async route => {
    const change = route.request().postDataJSON(); saves.push(change);
    await route.fulfill({json: {...snapshot, ...change, dictation: true, working: true, voice_working: Boolean(change.provider_voice)}});
  });
  await page.evaluate(data => {
    const root = document.createElement('div'); root.id = 'voice-settings-view'; document.body.append(root);
    (window as any).PlatformChatView.mountVoiceSettings(root, data, 'csrf');
  }, snapshot);
  const dictationRow = page.locator('#voice-dictation');
  await expect(dictationRow.locator('.connector-status')).toHaveText('Off');
  await dictationRow.locator('> details > summary').click();
  const providerField = page.getByLabel('Speech provider');
  const presetField = page.getByLabel('Model', {exact: true});
  const keyField = page.getByLabel('Key', {exact: true});
  const destination = dictationRow.locator('#voice-destination');
  const model = page.getByLabel('Transcription model');
  // Unconfigured Admin -> Voice starts on On-device TinyASR; switching to OpenAI fills its preset model, destination, and matching keys.
  await expect(providerField).toHaveValue('local');
  await expect(page.locator('#voice-key')).toHaveCount(0);
  await expect(page.locator('#voice-model')).toHaveCount(0);
  await expect(destination).toContainText('transcribed locally');
  await providerField.selectOption('openai');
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
  expect(saves).toEqual([{dictation: true, dictation_engine: 'provider', key: 'k2', base_url: 'https://api.groq.com/openai/v1', model: 'whisper-large-v3-turbo'}]);
  // Switching to OpenAI clears the Groq key selection and saves cleanly with the OpenAI API key.
  await providerField.selectOption('openai');
  await expect(keyField).toHaveValue('');
  await keyField.selectOption('k1');
  await page.getByRole('button', {name: 'Save changes'}).click();
  await expect(dictationRow.locator('.connector-status')).toHaveText('On · OPENAI 2 · gpt-4o-mini-transcribe');
  expect(saves[1]).toEqual({dictation: true, dictation_engine: 'provider', key: 'k1', base_url: '', model: 'gpt-4o-mini-transcribe'});
  // ADR 0305 unified Read aloud card: Off / Browser voices / Company voice in one row.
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
  await expect(providerField.locator('option')).toHaveCount(7);
  await expect(providerField.locator('option[value="local"]')).toHaveText('On-device in browser (TinyASR, English)');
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
  // The member's Auto-read checkbox sits before its words on one row and provider voice labels map cleanly.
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
  // Remove the synthetic #account drawer overlay mounted above so it does not cover #voice-settings-view.
  await page.evaluate(() => document.getElementById('account')?.remove());
  // On-device TinyASR dictation hides key/model fields and saves cleanly without a company key.
  await page.route('**/company/voice-settings', async route => {
    const change = route.request().postDataJSON(); saves.push(change);
    await route.fulfill({json: {...snapshot, keys: [], ...change, working: true}});
  });
  await providerField.selectOption('local');
  await expect(page.locator('#voice-key')).toHaveCount(0);
  await expect(page.locator('#voice-model')).toHaveCount(0);
  await expect(destination).toContainText('transcribed locally');
  await page.getByRole('button', {name: 'Save changes'}).click();
  await expect(dictationRow.locator('.connector-status')).toHaveText('On · On-device (TinyASR)');
  expect(saves[saves.length - 1]).toEqual({dictation: true, dictation_engine: 'local'});
  // Remounting with dictation_engine=local and stale provider fields keeps On-device TinyASR selected.
  await page.route('https://chat.test/api/bootstrap', async route => {
    await route.fulfill({json: {snapshots: {voice: {
      ...snapshot,
      dictation: true,
      dictation_engine: 'local',
      key: 'k2',
      base_url: 'https://managed-ai-dev.local:8444',
      model: 'whisper-1',
      working: true,
      streaming_dictation: false,
    }}}});
  });
  await Promise.all([
    page.waitForResponse('https://chat.test/api/bootstrap'),
    page.evaluate(() => window.dispatchEvent(new Event('platform:voice-changed'))),
  ]);
  await expect(providerField).toBeHidden();
  await expect(dictationRow.locator('.connector-status')).toHaveText('On · On-device (TinyASR)');
  await dictationRow.locator('> details > summary').click();
  await expect(providerField).toHaveValue('local');
  await expect(page.locator('#voice-base-url')).toHaveCount(0);
  await expect(page.locator('#voice-key')).toHaveCount(0);
  await expect(page.locator('#voice-model')).toHaveCount(0);
  await expect(destination).toContainText('transcribed locally');
  await page.unroute('https://chat.test/api/bootstrap');
});
