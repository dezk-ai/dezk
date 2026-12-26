import {test, expect, connectionsShell, harness, openRow, script} from './harness/chat-shell';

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
