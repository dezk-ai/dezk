import {test, expect, type Request as BrowserRequest} from '@playwright/test';

import {catalogShell, openRow, script} from './harness/chat-shell';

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
  await card.locator('.connector-status').scrollIntoViewIfNeeded();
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

test('Catalog tool selection buttons handle Select all, Clear, Read-only, and filtered Select shown', async ({page}) => {
  await catalogShell(page);
  const card = page.locator('#connector-endpoint-docs');
  await card.locator('summary').filter({hasText: 'Tools ·'}).click();
  await expect(card.locator('.tool-details').first()).not.toHaveAttribute('open', '');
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
  // Select Read tools only ticks Read tools and clears Write ones; changing a tool to Read includes it.
  await card.getByRole('button', {name: 'Select Read tools only'}).click();
  await expect(card.locator('input[value="search"]')).toBeChecked();
  await expect(card.locator('input[value="changed"]')).not.toBeChecked();
  await expect(card.locator('input[value="unsafe"]')).not.toBeChecked();
  await card.locator('li', {has: page.locator('input[value="changed"]')}).locator('.tool-effect').selectOption('read');
  await card.getByRole('button', {name: 'Select Read tools only'}).click();
  await expect(card.locator('input[value="changed"]')).toBeChecked();
  // Filter narrows the list and Select shown ticks only visible tools.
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
  await openRow(page, 'docs');
  await page.getByLabel('Find connectors').fill('docs');
  await expect(page.locator('#connector-rows > section[id^="connector-endpoint-"]')).toHaveCount(1);
  await page.getByRole('button', {name: 'Edit docs'}).click();
  expect(await page.locator('#settings').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  await page.getByRole('button', {name: 'Cancel editing'}).click();
  await page.locator('#connector-endpoint-docs summary').filter({hasText: 'Tools ·'}).click();
});

// The ADR 0120 review step: the preview answers one finding and a token; the
