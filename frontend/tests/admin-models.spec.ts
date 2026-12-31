import {test, expect, type Page as BrowserPage} from '@playwright/test';

import {shell, modelsFlowShell, island, turn} from './harness/chat-shell';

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
  // External platform:models-changed reloads ModelsPage from /api/bootstrap without a page reload;
  // self-dispatched events from model-setup do not trigger a redundant bootstrap fetch.
  let bootstrapCalls = 0;
  await page.route('https://chat.test/api/bootstrap', async route => {
    bootstrapCalls++;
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
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:models-changed', {detail: {source: 'model-setup'}})));
  await page.waitForTimeout(100);
  expect(bootstrapCalls).toBe(0);
  await page.evaluate(() => window.dispatchEvent(new Event('platform:models-changed')));
  await expect(page.locator('#model-box-default .connector-status')).toHaveText('Team server — Gemma');
  expect(bootstrapCalls).toBe(1);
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
  // A provider comes first with no hardcoded model list; connection details open immediately.
  await expect(page.getByLabel('Provider')).toHaveValue('anthropic');
  await expect(page.locator('#model-endpoint-template')).toHaveCount(0);
  await expect(page.getByLabel('API address',{exact:true})).toBeVisible();
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('https://api.anthropic.com');
  await expect(page.getByLabel('Model ID',{exact:true})).toBeVisible();
  await expect(page.getByLabel('Name shown to members')).toHaveValue('');
  await page.getByLabel('Provider').selectOption('openai');
  await expect(page.locator('#model-endpoint-template')).toHaveCount(0);
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('https://api.openai.com');
  await page.getByLabel('Provider').selectOption('anthropic');
  await expect(page.getByLabel('Context window (tokens)')).toBeVisible();
  await expect(page.getByLabel('Maximum response (tokens)')).toBeVisible();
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
  // A test posts in place; its card stays open with its result and notifies other views without a self-reload.
  await page.evaluate(()=>{
    (window as any).modelsChangedSources=[];
    window.addEventListener('platform:models-changed',event=>{(window as any).modelsChangedSources.push((event as CustomEvent)?.detail?.source ?? null);});
  });
  await box('model-box-endpoint-endpoint-1').getByRole('button',{name:'Test connection'}).click();
  await expect.poll(()=>page.evaluate(()=>(window as any).submitted?.action)).toBe('/models/test');
  await expect.poll(()=>page.evaluate(()=>(window as any).modelsChangedSources)).toEqual(['model-setup']);
  await expect(box('model-box-endpoint-endpoint-1').locator('> details')).toHaveAttribute('open','');
  // The test result shows in the card from the fresh page data, with no reload.
  await page.evaluate(()=>{
    const setup=JSON.parse(document.getElementById('model-setup-data')!.textContent!);
    setup.endpoints[0]={...setup.endpoints[0],test_ok:false,test_text:'Unreachable: connection refused.'};
    (window as any).bootstrapReply={notices:{settings:'Test of Team vLLM: Connectivity failed.'},snapshots:{model_setup:setup}};
  });
  await box('model-box-endpoint-endpoint-1').getByRole('button',{name:'Test connection'}).click();
  await expect(box('model-box-endpoint-endpoint-1').getByRole('alert').filter({hasText:'Connectivity failed'})).toBeVisible();
  await expect.poll(()=>page.evaluate(()=>(window as any).modelsChangedSources)).toEqual(['model-setup','model-setup']);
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
  await expect(page.locator('#model-endpoint-template')).toHaveCount(0);
  await expect(page.getByLabel('Model ID')).toHaveValue('');
  await page.getByLabel('Model ID').fill('us.anthropic.claude-opus-4-6-v1');
  await page.getByLabel('Name shown to members').fill('Bedrock Opus');
  await page.getByLabel('Context window (tokens)').fill('200000');
  await page.getByLabel('Maximum response (tokens)').fill('4096');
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
  await expect(page.locator('#model-endpoint-form')).toContainText('bedrock-mantle.<region>.api.aws/v1 address lists fewer models and may lack newer partner models.');
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('https://bedrock-runtime.us-east-2.amazonaws.com/openai/v1');
  await expect(page.locator('#model-endpoint-template')).toHaveCount(0);
  await expect(page.getByLabel('Name shown to members')).toHaveValue('');
  await expect(page.getByLabel('Model ID')).toHaveValue('');
  await expect(page.getByLabel('Context window (tokens)')).toHaveValue('');
  await expect(page.getByLabel('Maximum response (tokens)')).toHaveValue('');
  await page.getByLabel('Provider').selectOption('gemini');
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('https://generativelanguage.googleapis.com/v1beta/openai');
  await expect(page.getByLabel('Name shown to members')).toHaveValue('');
  await expect(page.getByLabel('Context window (tokens)')).toHaveValue('');
  await expect(page.getByLabel('Maximum response (tokens)')).toHaveValue('');
  await page.getByLabel('Provider').selectOption('dezk-managed-ai');
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('https://models.dezk.ai/v1');
  // Static 85-model Managed AI preset list is removed; catalog comes from the live server.
  await expect(page.locator('#model-endpoint-template')).toHaveCount(0);
  await page.getByLabel('Provider').selectOption('openrouter');
  await expect(page.getByLabel('API address',{exact:true})).toHaveValue('https://openrouter.ai/api/v1');
  // Loading models from the provider lists searchable options, hides legacy/retiring, surfaces new ones in Model, and fills Model ID, name, and bounds.
  await page.evaluate(()=>{
    (window as any).postReply={outcome:'ok',message:'',models:[
      {id:'anthropic/claude-sonnet-4.5',label:'Anthropic: Claude Sonnet 4.5',context_tokens:1000000,max_output_tokens:64000,lifecycle:'legacy'},
      {id:'moonshotai/kimi-k3',label:'Kimi K3',context_tokens:256000,max_output_tokens:32768,lifecycle:'retiring',retires_on:'2027-01-30',replacement:'moonshotai/kimi-k3.1'},
      {id:'deepseek/deepseek-v4-pro',label:'DeepSeek V4 Pro',context_tokens:1048576,max_output_tokens:32768},
      {id:'qwen/qwen3.8-max',label:'Qwen 3.8 Max',context_tokens:1000000,max_output_tokens:65536}]};
  });
  await page.getByRole('button',{name:'Load models from server'}).click();
  await expect(page.getByText('Loaded 2 models from the server (2 legacy or retiring hidden).')).toBeVisible();
  await expect(page.locator('#model-endpoint-template')).toHaveCount(0);
  await page.getByLabel('Loaded models (2)').selectOption('qwen/qwen3.8-max');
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
      catalog:[
        {id:'anthropic/claude-sonnet-5.5',label:'Claude Sonnet 5.5',context_tokens:200000,max_output_tokens:64000,lifecycle:'active'},
        {id:'moonshotai/kimi-k3',label:'Kimi K3',context_tokens:256000,max_output_tokens:32768,lifecycle:'retiring',retires_on:'2027-01-30',replacement:'moonshotai/kimi-k3.1',replacement_label:'Kimi K3.1'},
        {id:'moonshotai/kimi-k3.1',label:'Kimi K3.1',context_tokens:256000,max_output_tokens:32768,lifecycle:'active'}],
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
        lifecycle:'legacy',
        digest:'',test_text:'',tested:'',key:{id:'key-managed-retired',version:1,state:'Retired',named_key:'key-managed-retired',name:'Dezk Managed AI'},
        registered:'yesterday by Admin',actions:{select:'/models/select',test:'/models/test',enable:'/models/mr/enable',remove:'/models/mr/remove'}},
      {id:'endpoint-retiring',label:'Kimi K3',kind:'openai',
        kind_label:'OpenAI API or compatible server (vLLM)',base_url:'https://managed-ai.example.test/v1',model:'moonshotai/kimi-k3',
        context_tokens:256000,max_output_tokens:32768,use_key:true,enabled:true,revision:1,selectable:true,reason:'',selected:false,
        lifecycle:'retiring',retires_on:'2027-01-30',replacement:'moonshotai/kimi-k3.1',replacement_label:'Kimi K3.1',
        usage:{company_default:false,group_defaults:['Research'],agent_picks:2,routine_count:1},
        digest:'',test_text:'',tested:'',key:{id:'key-managed',version:1,state:'Active',named_key:'key-managed',name:'Dezk Managed AI'},
        registered:'today by Admin',actions:{select:'/models/select',test:'/models/test',enable:'/models/rk/enable',remove:'/models/rk/remove'}},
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
  await expect(page.locator('#model-endpoint-template option[value="moonshotai/kimi-k3"]')).toHaveCount(0);
  await expect(page.locator('#model-endpoint-form')).not.toContainText('console.dezk.ai/managed-ai/portal');
  await expect(page.locator('#model-endpoint-form')).toContainText('Uses your company’s Dezk Managed AI credit balance automatically.');
  await expect(page.locator('#model-endpoint-template option[value="anthropic/claude-sonnet-5.5"]')).toContainText('$3.45 in / $17.25 out per M');
  await expect(page.locator('#model-endpoint-form .model-add-pricing')).toContainText('Pricing: $3.45 in · $17.25 out per M tokens · $0.345 cache read · Dezk Managed AI');
  await page.getByLabel('Provider').selectOption('anthropic');
  await expect(page.locator('#model-endpoint-template')).toHaveCount(0);
  await page.getByLabel('Model ID',{exact:true}).fill('claude-sonnet-5-5');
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
});

test('Managed AI connection panel handles 1-click connect, model setup, and failed Web search save',async({page})=>{
  await modelsFlowShell(page,true,'add');
  await page.evaluate(()=>{
    const raw=JSON.parse(document.getElementById('model-setup-data')!.textContent!);
    raw.provider_urls={'dezk-managed-ai':'https://managed-ai.example.test/v1'};
    raw.managed_ai={action:'/company/managed-ai/connect',origin:'https://managed-ai.example.test',portal_url:'/managed-ai/portal/',
      portal_tab:'overview',portal_tab_label:'Manage in Overview',key_managed:true,has_key:true,
      catalog:[
        {id:'anthropic/claude-sonnet-5.5',label:'Claude Sonnet 5.5',context_tokens:200000,max_output_tokens:64000,lifecycle:'active'},
        {id:'moonshotai/kimi-k3',label:'Kimi K3',context_tokens:256000,max_output_tokens:32768,lifecycle:'retiring',retires_on:'2027-01-30',replacement:'moonshotai/kimi-k3.1',replacement_label:'Kimi K3.1'},
        {id:'moonshotai/kimi-k3.1',label:'Kimi K3.1',context_tokens:256000,max_output_tokens:32768,lifecycle:'active'}],
      rates:{'anthropic/claude-sonnet-5.5':{input:3450000,output:17250000,cache_read:345000}},
      models:{enabled:true,model:'anthropic/claude-sonnet-5.5'},voice:{mode:'off',dictation:false,read_aloud:false},
      web_search:{available:true,mode:'off',has_key:false,provider_label:''}};
    raw.model_keys=[...raw.model_keys,
      {id:'key-managed-retired',name:'Dezk Managed AI',provider:'openai',provider_label:'OpenAI-compatible',
        default:false,managed:true,state:'retired',version:1,key_id:'dezk_gw_old',workspace:'managed',registered:'yesterday by Admin',models:[],stale_models:[]},
      {id:'key-managed',name:'Dezk Managed AI',provider:'openai',provider_label:'OpenAI-compatible',
        default:false,managed:true,state:'active',version:1,key_id:'dezk_gw_test1',workspace:'managed',registered:'today by Admin',models:[],stale_models:[]}];
    raw.endpoints=[...raw.endpoints,
      {id:'endpoint-managed-retired',label:'Legacy Managed Model',kind:'openai',
        kind_label:'OpenAI API or compatible server (vLLM)',base_url:'https://managed-ai.example.test/v1',model:'anthropic/claude-sonnet-5',
        context_tokens:131072,max_output_tokens:2048,use_key:true,enabled:true,revision:1,selectable:true,reason:'',selected:false,
        lifecycle:'legacy',
        digest:'',test_text:'',tested:'',key:{id:'key-managed-retired',version:1,state:'Retired',named_key:'key-managed-retired',name:'Dezk Managed AI'},
        registered:'yesterday by Admin',actions:{select:'/models/select',test:'/models/test',enable:'/models/mr/enable',remove:'/models/mr/remove'}},
      {id:'endpoint-retiring',label:'Kimi K3',kind:'openai',
        kind_label:'OpenAI API or compatible server (vLLM)',base_url:'https://managed-ai.example.test/v1',model:'moonshotai/kimi-k3',
        context_tokens:256000,max_output_tokens:32768,use_key:true,enabled:true,revision:1,selectable:true,reason:'',selected:false,
        lifecycle:'retiring',retires_on:'2027-01-30',replacement:'moonshotai/kimi-k3.1',replacement_label:'Kimi K3.1',
        usage:{company_default:false,group_defaults:['Research'],agent_picks:2,routine_count:1},
        digest:'',test_text:'',tested:'',key:{id:'key-managed',version:1,state:'Active',named_key:'key-managed',name:'Dezk Managed AI'},
        registered:'today by Admin',actions:{select:'/models/select',test:'/models/test',enable:'/models/rk/enable',remove:'/models/rk/remove'}},
      {id:'endpoint-openrouter',label:'Company OpenRouter',kind:'openai',
        kind_label:'OpenAI API or compatible server (vLLM)',base_url:'https://openrouter.ai/api',model:'openai/gpt-5',
        context_tokens:131072,max_output_tokens:2048,use_key:true,enabled:true,revision:1,selectable:true,reason:'',selected:false,
        digest:'',test_text:'',tested:'',key:{id:'key-lab',version:1,state:'Active',named_key:'key-lab',name:'lab vLLM'},
        registered:'today by Admin',actions:{select:'/models/select',test:'/models/test',enable:'/models/or/enable',remove:'/models/or/remove'}}];
    (window as any).bootstrapReply={snapshots:{model_setup:raw},notices:{settings:''}};
    delete (window as any).postReply;
  });
  await page.locator('#model-box-endpoint-endpoint-1 > details > summary').click();
  await page.locator('#model-box-endpoint-endpoint-1').getByRole('button',{name:'Disable'}).click();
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
  await expect(page.locator('#model-lifecycle-summary')).toContainText('Kimi K3');
  await expect(page.locator('#model-lifecycle-summary')).toContainText('Jan 30, 2027');
  await expect(page.locator('#model-lifecycle-summary')).toContainText('Kimi K3.1');
  await expect(page.locator('#model-lifecycle-summary')).toContainText('Group default: Research');
  await expect(page.locator('#model-lifecycle-summary')).toContainText('2 agent picks');
  await expect(page.locator('#model-box-endpoint-endpoint-managed-retired .connector-status')).toContainText('Legacy');
  await expect(page.locator('#model-box-endpoint-endpoint-retiring .connector-status')).toContainText('Retiring Jan 30, 2027');
  await page.locator('#model-box-endpoint-endpoint-retiring > details > summary').click();
  await expect(page.locator('#model-endpoint-endpoint-retiring')).toContainText('Dezk will not switch models automatically.');
  await expect(page.locator('#model-endpoint-endpoint-retiring').getByRole('button',{name:'Add Kimi K3.1'})).toBeVisible();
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
