import {test, expect, type Page} from '@playwright/test';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {createHash} from 'node:crypto';
import {budgetWorkbook, corruptFile, DOCX_TYPE, largeWorkbook, normalDocx, workbook, XLSX_TYPE} from './office-fixtures';
import {root, conversation, bot, shown, bootstrap, start, signed, vmEntry, type VmCall, vmFiles, lists, reads, installAppTestAbort} from './harness/app-shell';
import {elementContrast as contrast} from './harness/a11y-colors';

installAppTestAbort();

async function trackPaneURLs(page: Page) {
  await page.addInitScript(() => {
    const tracker = (window as any).paneURLs = {created: [] as string[], revoked: [] as string[]};
    const create = URL.createObjectURL.bind(URL), revoke = URL.revokeObjectURL.bind(URL);
    URL.createObjectURL = blob => { const url = create(blob); tracker.created.push(url); return url; };
    URL.revokeObjectURL = url => { tracker.revoked.push(url); revoke(url); };
  });
}

async function closePanes(page: Page) {
  const close = page.locator('#panes').getByRole('button', {name: /^Close the pane /});
  for (let left = await close.count(); left > 0; left--) {
    await close.first().click();
    await expect(close).toHaveCount(left - 1);
  }
}

test('a file opened beside the chat follows its newest version, and Pause holds a version', async ({page}) => {
  await trackPaneURLs(page);
  // Keep inline cards collapsed so the URL tracker measures only the pane.
  const first = '00000000-0000-4000-8000-0000000000a1', second = '00000000-0000-4000-8000-0000000000a2';
  const v1 = '40000000-0000-4000-8000-000000000001', v2 = '40000000-0000-4000-8000-000000000002';
  const now = Date.now() / 1000;
  const shown = (id: string, created: number) => ({id, name: 'plan.md', title: 'plan.md', type: 'text/plain', size: 3 * 1024 * 1024,
    path: 'out/plan.md', created});
  const turn = (message: string, cursor: number, files: any[]) => ({message, cursor, run: '10000000-0000-4000-8000-0000000000' + cursor + '0',
    text: 'Write the plan', chunks: ['Done.'], state: 'completed', outcome: 'completed', shown: files,
    actions: [{type: 'tool_call', round: 1, name: 'file.show', origin: 'host-observed', text: '{"path":"out/plan.md"}'}]});
  let released = false;
  const pageOf = () => ({turns: [turn(first, 1, [shown(v1, now - 120)]), turn(second, 2, released ? [shown(v2, now)] : [])], next_before: null});
  const bodies: Record<string, string> = {[v1]: 'line one\nline two\n', [v2]: 'line one\nline two changed\nline three\n'};
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'history_page') return {json: pageOf()};
    if (action === 'shown_versions') {
      expect(body).toEqual({conversation, path: 'out/plan.md'});
      return {json: pageOf().turns.flatMap(item => item.shown.map(file => ({...file, message: item.message})))};
    }
    return undefined;
  }});
  await page.route('https://app.test/chat/api/stream_page', route => route.fulfill({contentType: 'text/event-stream',
    body: `data: ${JSON.stringify(pageOf())}\n\n`}));
  await page.route('https://app.test/chat/files', route => {
    const id = route.request().postDataJSON().file;
    return route.fulfill({contentType: 'application/octet-stream', headers: {'X-File-Type': 'text/markdown', 'X-File-Name': 'plan.md'}, body: bodies[id]});
  });
  await page.getByRole('region', {name: 'File plan.md'}).first().getByRole('button', {name: 'Open beside'}).click();
  const pane = page.getByRole('article', {name: 'Pane: out/plan.md'});
  await expect(pane).toContainText('line two');
  // One version: the pane names its time, not a version number.
  await expect(pane.locator('.pane-state')).toHaveText(/^Updated \d\d:\d\d:\d\d$/);
  await expect(pane.getByRole('combobox', {name: 'Version'})).toHaveCount(0);
  // The owner (2026-11-16): the Document and Source switch shares the version row; it has no row of its own.
  await expect(pane.locator('.pane-tools .file-view-switch')).toContainText('Document');
  await expect(pane.locator('.pane-body .file-view-switch')).toHaveCount(0);
  expect(new URL(page.url()).hash).toContain('pane=file%3Aout%2Fplan.md');
  // The owner (2026-11-07): the header has no Layout button; the pane closes with its own button.
  await expect(page.locator('.pane-layout-toggle')).toHaveCount(0);
  // The bot shows the file again: the pane follows it and marks the new and changed lines.
  released = true;
  await expect(pane.getByRole('combobox', {name: 'Version'}).locator('option:checked')).toContainText('v2 of 2', {timeout: 15_000});
  // A Markdown file shows its source while the marks last.
  await expect(pane.locator('.code-line.files-line-changed')).toHaveText(['line two changed', 'line three']);
  await expect(pane.locator('.code-lang')).toContainText('Markdown');
  await expect(pane.getByRole('button', {name: 'Source'})).toHaveAttribute('aria-pressed', 'true');
  // The member's own choice wins over the marks.
  await pane.getByRole('button', {name: 'Document'}).click();
  await expect(pane.locator('.md-doc')).toContainText('line two changed');
  await expect(pane.locator('.code-line')).toHaveCount(0);
  await expect(pane.locator('.pane-body')).toHaveClass(/pane-updated/);
  // Pause holds the version in the address; an earlier version offers the newest.
  await pane.getByRole('button', {name: 'Pause'}).click();
  await expect(pane.getByRole('button', {name: 'Follow'})).toBeVisible();
  await expect(pane.locator('.pane-state')).toHaveText('Paused');
  // In a narrow pane the row wraps; the status and the version never run under the buttons.
  const wide = page.viewportSize()!;
  await page.setViewportSize({width: 720, height: wide.height});
  const parts = await pane.locator('.pane-facts > *, .pane-tools > button').evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()));
  for (let at = 1; at < parts.length; at++) expect(parts[at].left >= parts[at - 1].right || parts[at].top >= parts[at - 1].bottom).toBe(true);
  await page.setViewportSize(wide);
  expect(decodeURIComponent(new URL(page.url()).hash)).toContain(`pane=file:out/plan.md@${second}:${v2}`);
  await pane.getByRole('combobox', {name: 'Version'}).selectOption(v1);
  await expect(pane.getByRole('combobox', {name: 'Version'}).locator('option:checked')).toContainText('v1 of 2');
  await expect(pane.locator('.pane-newer')).toContainText(/^v2 written at \d\d:\d\d:\d\d\. You are on v1\./);
  await pane.getByRole('button', {name: 'Show v2 and follow'}).click();
  await expect(pane.getByRole('combobox', {name: 'Version'}).locator('option:checked')).toContainText('v2 of 2');
  await expect(pane.getByRole('button', {name: 'Pause'})).toBeVisible();
  await expect(pane.locator('.pane-state')).toHaveText(/^Updated \d\d:\d\d:\d\d$/);
  // The changes view lists added and removed lines against the previous version.
  await pane.getByRole('button', {name: 'Changes'}).click();
  await expect(pane.locator('.pane-compare .added')).toHaveText(['+ line two changed', '+ line three']);
  await expect(pane.locator('.pane-compare .removed')).toHaveText(['− line two']);
  // Re-renders, comparison and version changes must not revoke an active pane's files.
  const urls = await page.evaluate(() => (window as any).paneURLs);
  expect(urls.created.length).toBeGreaterThanOrEqual(2);
  const active = urls.created.filter((url: string) => !urls.revoked.includes(url));
  expect(active.length).toBeGreaterThanOrEqual(2);
  expect(await page.evaluate(async urls => Promise.all(urls.map(
    async (url: string) => (await fetch(url)).ok)), active)).not.toContain(false);
  // The answer's own tool calls open beside the chat from Tool Calls.
  const firstTurn = page.locator('.chat-turn').first();
  await firstTurn.locator('.toolchips-header').click();
  await firstTurn.getByRole('button', {name: 'Open tool calls beside'}).click();
  const stepsPane = page.getByRole('article', {name: /^Pane: Tool Calls/});
  await stepsPane.locator('.toolchips-header').click();
  await expect(stepsPane.locator('.toolchips-chip')).toHaveText(['out/plan.md']);
  await expect(stepsPane).not.toContainText('Step 1');
  await closePanes(page);
  await expect(page.locator('#panes')).toHaveCount(0);
  expect(new URL(page.url()).hash).not.toContain('pane=');
  await expect.poll(() => page.evaluate(() => (window as any).paneURLs.revoked.sort())).toEqual(urls.created.sort());
});

test('a file pane keeps the member\'s chosen view across new versions', async ({page}) => {
  const message = (n: number) => '00000000-0000-4000-8000-0000000000b' + n, id = (n: number) => '40000000-0000-4000-8000-00000000000' + n;
  const now = Date.now() / 1000;
  const shown = (n: number) => ({id: id(n), name: 'notes.md', title: 'notes.md', type: 'text/markdown', size: 3 * 1024, path: 'out/notes.md', created: now + 100 + n});
  const turn = (n: number) => ({message: message(n), cursor: n, run: '10000000-0000-4000-8000-0000000000' + n + '0', text: 'Write notes', chunks: ['Done.'],
    state: 'completed', outcome: 'completed', shown: [shown(n)], actions: [{type: 'tool_call', round: 1, name: 'file.show', origin: 'host-observed', text: '{"path":"out/notes.md"}'}]});
  let versions = 1;
  const pageTurn = {message: message(4), cursor: 4, run: '10000000-0000-4000-8000-000000000040', text: 'Build page', chunks: ['Shown.'],
    state: 'completed', outcome: 'completed', shown: [{id: id(4), name: 'summary.page.json', title: 'summary.page.json',
      type: 'application/vnd.agent-platform.page+json', size: 512, path: 'out/summary.page.json', created: now + 104}], actions: []};
  let extraPage = false;
  const pageOf = () => ({turns: [...Array.from({length: versions}, (_, i) => turn(i + 1)), ...(extraPage ? [pageTurn] : [])], next_before: null});
  const pagePkg = JSON.stringify({page: 1, source: 'import {usePageData} from "page-kit";\nexport default function Summary(){return null;}',
    module: 'export default function Summary(){return null;}', data: {title: 'Summary'}});
  const bodies: Record<string, string> = {[id(1)]: '# Notes\n\nfirst\n', [id(2)]: '# Notes\n\nfirst\nsecond\n', [id(3)]: '# Notes\n\nfirst\nsecond\nthird\n', [id(4)]: pagePkg};
  await start(page, {hash: '#conversation=' + conversation, chat: (action, body) => {
    if (action === 'history_page') return {json: pageOf()};
    if (action === 'shown_versions') {
      if ((body as {path?: string})?.path === 'out/summary.page.json') return {json: [{...pageTurn.shown[0], message: pageTurn.message}]};
      return {json: Array.from({length: versions}, (_, i) => ({...shown(i + 1), message: message(i + 1)}))};
    }
    return undefined;
  }});
  await page.route('https://app.test/pages/frame/', route => route.fulfill({contentType: 'text/html',
    body: '<!doctype html><body><div id="page"><h1>Summary</h1></div><script>window.addEventListener("message",e=>{if(e.data?.type==="page-print-request")parent.postMessage({type:"page-print-snapshot",id:e.data.id,html:"<article class=\\"pk-page\\"><h1>Summary</h1></article>",title:"Summary"},"*")})</script></body>'}));
  await page.route('https://app.test/chat/api/stream_page', route => route.fulfill({contentType: 'text/event-stream', body: `data: ${JSON.stringify(pageOf())}\n\n`}));
  await page.route('https://app.test/chat/files', route => {
    const fileId = route.request().postDataJSON().file;
    const isPage = fileId === id(4);
    return route.fulfill({contentType: 'application/octet-stream',
      headers: {'X-File-Type': isPage ? 'application/vnd.agent-platform.page+json' : 'text/markdown',
        'X-File-Name': isPage ? 'summary.page.json' : 'notes.md'},
      body: bodies[fileId]});
  });
  const pane = page.getByRole('article', {name: 'Pane: out/notes.md'});
  await expect(pane.locator('.md-doc h1')).toHaveText('Notes');
  const cards = page.getByRole('region', {name: 'File notes.md'});
  await expect(cards.first()).toHaveClass(/file-card-artifact/);
  await expect(cards.locator('.file-preview')).toHaveCount(0);
  // Conversation Artifacts switcher lists shown artifacts and opens them beside.
  const artifactsChip = page.getByRole('button', {name: /1 artifact in this conversation/});
  await expect(artifactsChip).toBeVisible();
  // A new version on the default view moves to Source to show the marks, and stays there.
  versions = 2;
  await expect(pane.getByRole('combobox', {name: 'Version'}).locator('option:checked')).toContainText('v2 of 2', {timeout: 15_000});
  await expect(cards.nth(1)).toContainText('v2 · updated');
  await expect(page.getByRole('article', {name: /^Pane:/})).toHaveCount(1);
  await expect(pane.locator('.code-line.files-line-changed')).toHaveText(['second']);
  await expect(pane.getByRole('button', {name: 'Source'})).toHaveAttribute('aria-pressed', 'true');
  // The member chooses Document; the next version keeps it.
  await pane.getByRole('button', {name: 'Document'}).click();
  await expect(pane.locator('.md-doc')).toContainText('second');
  versions = 3;
  await expect(pane.getByRole('combobox', {name: 'Version'}).locator('option:checked')).toContainText('v3 of 3', {timeout: 15_000});
  await expect(pane.locator('.md-doc')).toContainText('third');
  await expect(pane.getByRole('button', {name: 'Document'})).toHaveAttribute('aria-pressed', 'true');
  await expect(pane.locator('.code-line')).toHaveCount(0);
  // Open beside from the Artifacts menu reopens a closed pane cleanly.
  await page.getByRole('button', {name: 'Close the pane out/notes.md', exact: true}).click();
  await artifactsChip.click();
  const artifactsMenu = page.getByRole('menu', {name: 'Artifacts in this conversation'});
  await expect(artifactsMenu).toContainText('Markdown');
  await expect(artifactsMenu).toContainText('v3');
  await artifactsMenu.getByRole('menuitem', {name: /notes\.md/}).click();
  await expect(pane).toBeVisible();
  // ADR 0280: where the company lets members share, a shown artifact's card shares a frozen copy of its bytes.
  await expect(cards.nth(2).getByRole('button', {name: 'Share', exact: true})).toHaveCount(0);
  await page.evaluate(() => (window as any).PlatformChatView.setPagesAllowed(false, false, false, true));
  const sent: {body: string; headers: Record<string, string>}[] = [];
  await page.route('https://app.test/pages/published/api/publish-file', route => {
    sent.push({body: route.request().postData() || '', headers: route.request().headers()});
    return route.fulfill({json: {id: 'f1', visibility: 'company', link: 'https://app.test/#pane=page:30000000-0000-4000-8000-000000000002'}});
  });
  await cards.nth(2).getByRole('button', {name: 'More actions'}).click();
  await page.getByRole('menu', {name: 'More actions for notes.md'}).getByRole('menuitem', {name: 'Share', exact: true}).click();
  await expect(cards.nth(2).getByRole('group', {name: 'Share this file'})).toContainText('Whoever can open this file can read it and download it.');
  await cards.nth(2).getByRole('group', {name: 'Share this file'}).getByRole('button', {name: 'Share file', exact: true}).click();
  await expect(cards.nth(2).getByRole('group', {name: 'This file is shared'})).toContainText('#pane=page:');
  // The button that shared the file is gone; the focus stays in the form, so Escape still closes it.
  await expect(cards.nth(2).getByRole('group', {name: 'This file is shared'}).getByRole('button', {name: 'Copy link'})).toBeFocused();
  await expect(cards.nth(2).getByRole('status').filter({hasText: 'Shared. Members of your company'})).toBeVisible();
  expect(sent.map(item => [item.body, item.headers['x-file-name'], item.headers['x-visibility'], item.headers['x-conversation'], item.headers['x-path']]))
    .toEqual([[bodies[id(3)], 'notes.md', 'company', conversation, 'out%2Fnotes.md']]);
  // Copy link says that the copy worked.
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  await cards.nth(2).getByRole('button', {name: 'Copy link'}).click();
  await expect(cards.nth(2).getByRole('button', {name: 'Copied'})).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('https://app.test/#pane=page:30000000-0000-4000-8000-000000000002');
  // ADR 0280 (owner, 2026-11-09): the link follows the file; every card of that file says so.
  await expect(cards.nth(2).getByRole('group', {name: 'Share this file'})).toHaveCount(0);
  await expect(cards.nth(2)).toContainText('The link shows each new version at once.');
  await expect(cards.getByText('Shared: the link follows this file. A link for anyone shows a new version after you publish it in Shared.')).toHaveCount(3);
  // Pause updates in Shared takes the note off the cards without a reload.
  const share = {id: '30000000-0000-4000-8000-000000000002', title: 'notes.md', kind: 'file', state: 'active',
    link: 'https://app.test/#pane=page:30000000-0000-4000-8000-000000000002', created_at: new Date().toISOString(), stopped_reason: '',
    visibility: 'company', path: 'out/notes.md', conversation, updated_at: ''};
  let follows = true;
  await page.route('https://app.test/pages/published/api/', route => route.fulfill({json: {allowed: true,
    pages: [{...share, follows}], company: []}}));
  await page.route(`https://app.test/pages/published/api/${share.id}/pause`, route => {
    follows = false;
    return route.fulfill({json: {pages: [{...share, follows}]}});
  });
  await page.locator('#apps-button').click();
  const shared = page.locator('#apps').getByRole('listitem', {name: 'notes.md', exact: true});
  await shared.locator('summary').click();
  await shared.getByRole('checkbox', {name: /Keep up to date/}).click();
  await expect(cards.getByText(/^Shared: the link follows this file/)).toHaveCount(0);
  // Share on a shared file shows that share, its link and its controls; a second click never closes it.
  await page.keyboard.press('Escape');
  await expect(page.locator('#apps')).toBeHidden();
  await page.evaluate(() => (window as any).PlatformChatView.setPagesAllowed(false, false, true, true));
  let visibility = 'company';
  await page.route(`https://app.test/pages/published/api/${share.id}/public`, route => {
    visibility = 'public'; return route.fulfill({json: {pages: [{...share, follows, visibility}]}}); });
  await page.route(`https://app.test/pages/published/api/${share.id}/stop`, route => route.fulfill({json: {pages: []}}));
  const moreButton = cards.nth(2).getByRole('button', {name: 'More actions'});
  const openShare = async () => {
    await moreButton.click();
    await page.getByRole('menu', {name: 'More actions for notes.md'}).getByRole('menuitem', {name: 'Share', exact: true}).click();
  };
  for (const click of [1, 2]) {
    await openShare();
    const view = cards.nth(2).getByRole('group', {name: 'This file is shared'});
    await expect(view, `click ${click}`).toContainText('Shared. Members of your company');
    await expect(view).toContainText(share.link);
  }
  const current = cards.nth(2).getByRole('group', {name: 'This file is shared'});
  await current.getByRole('button', {name: 'Change to Anyone with the link'}).click();
  await expect(current.getByRole('status')).toHaveText('Shared. Anyone with the link can open it, on the internet.');
  await current.getByRole('button', {name: 'Stop sharing'}).click();
  await cards.nth(2).getByRole('button', {name: 'Stop sharing'}).last().click();
  await expect(cards.nth(2).getByRole('group', {name: 'Share this file'})).toContainText('Who can open it');
  expect(visibility).toBe('public');
  // The form is one column: no frame around the choices, one choice on each line, a gap between the buttons.
  const form = cards.nth(2).getByRole('group', {name: 'Share this file'});
  await openShare();
  await expect(form.getByRole('radio', {name: /^Company members/})).toBeFocused();
  await form.getByRole('radio', {name: /^Anyone with the link/}).check();
  await expect(form).toContainText('People outside your company can open it. New versions wait in Shared until you publish them.');
  const [choices, buttons] = await Promise.all([form.locator('.share-reach label'), form.locator('.share-actions button')]
    .map(items => items.evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()))));
  expect(choices[1].top).toBeGreaterThanOrEqual(choices[0].bottom);
  expect(buttons[1].left - buttons[0].right).toBeGreaterThanOrEqual(8);
  expect(buttons[0].height).toBe(buttons[1].height);
  await expect(form.locator('fieldset')).toHaveCSS('border-top-width', '0px');
  await page.keyboard.press('Escape');
  await expect(form).toHaveCount(0);
  await expect(moreButton).toBeFocused();
  // An interactive page opened in a file pane places Page | Source inside the pane tools row.
  extraPage = true;
  await page.evaluate(() => (window as any).PlatformChatView.setPagesAllowed(true, true, true, true));
  const summaryPane = page.getByRole('article', {name: 'Pane: out/summary.page.json'});
  await expect(summaryPane).toBeVisible({timeout: 15_000});
  await expect(summaryPane.locator('.pane-tools .file-view-switch')).toContainText('Page');
  await expect(summaryPane.locator('.pane-tools .file-view-switch')).toContainText('Source');
  await expect(summaryPane.locator('.pane-body .file-view-switch')).toHaveCount(0);
  // Export PDF sits in .pane-tools, snapshots the iframe into #dezk-page-print-root with light tokens, and cleans up after print.
  const exportBtn = summaryPane.locator('.pane-tools').getByRole('button', {name: 'Export PDF'});
  await expect(exportBtn).toBeVisible();
  await page.emulateMedia({media: 'print'});
  await page.evaluate(() => {
    document.documentElement.dataset.theme = 'graphite';
    window.print = () => {
      const root = document.getElementById('dezk-page-print-root');
      const shadowPage = root?.shadowRoot?.getElementById('page') || null;
      const styleEl = document.getElementById('dezk-page-print-style') as HTMLStyleElement | null;
      Object.assign(window, {__panePdfPrint: {
        printing: document.documentElement.classList.contains('printing-page'),
        rootText: shadowPage?.textContent?.slice(0, 80) || '',
        styleMedia: styleEl?.media || '',
        pkBg: shadowPage ? getComputedStyle(shadowPage).getPropertyValue('--pk-bg').trim() : '',
        rootDisplay: root ? getComputedStyle(root).display : '',
        title: document.title,
      }});
      window.dispatchEvent(new Event('afterprint'));
    };
  });
  await exportBtn.click();
  await expect.poll(() => page.evaluate(() => (window as any).__panePdfPrint)).toMatchObject({
    printing: true, styleMedia: 'print', pkBg: '#ffffff', rootDisplay: 'block', title: 'Summary',
  });
  await page.emulateMedia({media: 'screen'});
  expect(await page.evaluate(() => (window as any).__panePdfPrint.rootText)).toContain('Summary');
  await expect(page.locator('#dezk-page-print-root, #dezk-page-print-style, html.printing-page')).toHaveCount(0);
  await summaryPane.locator('.pane-tools .file-view-switch').getByRole('button', {name: 'Source'}).click();
  await expect(summaryPane.locator('.pane-body pre.code-body')).toContainText('usePageData');
});

for (const [before, after] of [['A\nB', 'B\nA'], ['A\nB\nA', 'A\nA\nB']]) {
  test(`the Changes view preserves both versions when lines move: ${before}`, async ({page}) => {
    const message = '00000000-0000-4000-8000-0000000000a1';
    const ids = ['40000000-0000-4000-8000-000000000001', '40000000-0000-4000-8000-000000000002'];
    const shown = ids.map((id, i) => ({id, message, name: 'plan.md', title: 'plan.md', type: 'text/plain',
      size: 3 * 1024 * 1024, path: 'out/plan.md', created: i + 1}));
    await start(page, {hash: `#conversation=${conversation}`, chat: action => {
      if (action === 'history_page') return {json: {turns: [{message, cursor: 1, text: 'Write the plan',
        chunks: ['Done.'], state: 'completed', outcome: 'completed', shown}], next_before: null}};
      if (action === 'shown_versions') return {json: shown};
      return undefined;
    }});
    await page.route('https://app.test/chat/files', route => route.fulfill({contentType: 'application/octet-stream',
      headers: {'X-File-Type': 'text/plain', 'X-File-Name': 'plan.md'},
      body: route.request().postDataJSON().file === ids[0] ? before : after}));
    await page.getByRole('region', {name: 'File plan.md'}).first().getByRole('button', {name: 'Open beside'}).click();
    const pane = page.getByRole('article', {name: 'Pane: out/plan.md'});
    await pane.getByRole('button', {name: 'Changes', exact: true}).click();
    await expect(pane.locator('.pane-compare')).toBeVisible();
    const rows = await pane.locator('.pane-compare .pane-line').evaluateAll(lines => lines.map(line => ({
      kind: line.classList.contains('added') ? 'added' : line.classList.contains('removed') ? 'removed' : 'same',
      text: line.textContent!.slice(2, -1)})));
    expect(rows.filter(row => row.kind !== 'added').map(row => row.text).join('\n')).toBe(before);
    expect(rows.filter(row => row.kind !== 'removed').map(row => row.text).join('\n')).toBe(after);
    expect(rows.some(row => row.kind === 'added')).toBe(true);
    expect(rows.some(row => row.kind === 'removed')).toBe(true);
  });
}

for (const pending of ['current', 'previous']) {
  test(`a closed file pane releases a late ${pending} version load`, async ({page}) => {
    await trackPaneURLs(page);
    const first = '40000000-0000-4000-8000-000000000001', second = '40000000-0000-4000-8000-000000000002';
    const message = '00000000-0000-4000-8000-0000000000a1';
    const files = [first, second].map(id => ({id, message, name: 'plan.md', title: 'plan.md',
      type: 'text/plain', size: 3 * 1024 * 1024, path: 'out/plan.md', created: 1}));
    const turns = [{message, cursor: 1, text: 'Write the plan', chunks: ['Done.'],
      state: 'completed', outcome: 'completed', shown: files}];
    let release!: () => void, started!: () => void;
    const blocked = new Promise<void>(resolve => { release = resolve; });
    const requested = new Promise<void>(resolve => { started = resolve; });
    await start(page, {hash: `#conversation=${conversation}`, chat: action => {
      if (action === 'history_page') return {json: {turns, next_before: null}};
      if (action === 'shown_versions') return {json: files};
      return undefined;
    }});
    await page.route('https://app.test/chat/files', async route => {
      const id = route.request().postDataJSON().file;
      if (id === (pending === 'current' ? second : first)) { started(); await blocked; }
      await route.fulfill({contentType: 'application/octet-stream', headers: {'X-File-Type': 'text/plain', 'X-File-Name': 'plan.md'}, body: 'hello'});
    });
    // The pane can request both the current version and the comparison version.
    await page.getByRole('region', {name: 'File plan.md'}).first().getByRole('button', {name: 'Open beside'}).click();
    await requested;
    await closePanes(page);
    await expect(page.locator('#panes')).toHaveCount(0);
    release();
    await expect.poll(() => page.evaluate(() => (window as any).paneURLs.created.length)).toBe(2);
    await expect.poll(() => page.evaluate(() => {
      const {created, revoked} = (window as any).paneURLs;
      return created.length === revoked.length && created.every((url: string) => revoked.includes(url));
    })).toBe(true);
  });
}

test('a link with panes reopens them, and a phone opens a pane over the chat with a way back', async ({page}) => {
  await page.setViewportSize({width: 390, height: 800});
  await start(page, {hash: `#conversation=${conversation}&pane=steps`});
  const pane = page.getByRole('article', {name: 'Pane: Tool Calls'});
  await expect(pane).toBeVisible();
  await expect(page.getByRole('tablist', {name: 'Layout'})).toHaveCount(0);
  const box = await pane.boundingBox();
  expect(box!.width).toBeGreaterThan(380);
  await pane.getByRole('button', {name: '← Back to the chat'}).click();
  await expect(page.locator('#panes')).toHaveCount(0);
});

for (const popout of [false, true]) test(`HTML and PDF fill ${popout ? 'a pop-out window' : 'a split pane'} at different text sizes`, async ({page}) => {
  await page.setViewportSize({width: 1600, height: 1050});
  await page.addInitScript(() => Object.defineProperty(navigator, 'pdfViewerEnabled', {get: () => true}));
  const calls = await vmFiles(page, {'': [vmEntry('page.html'), vmEntry('report.pdf'), vmEntry('deck.pptx')]}, {read: async body => ({body: body.path.endsWith('.html')
    ? '<h1>Preview sizing</h1><p>Synthetic document.</p>' : body.path.endsWith('.pptx') ? 'PK synthetic deck' : '%PDF-1.4\n%%EOF',
    headers: {'X-File-Type': body.path.endsWith('.html') ? 'text/html' : body.path.endsWith('.pptx')
      ? 'application/vnd.openxmlformats-officedocument.presentationml.presentation' : 'application/pdf', 'X-File-Name': body.path}})});
  await start(page, {files: true, hash: '#pane=files' + (popout ? '&popout=1' : '')});
  const files = page.locator(popout ? '#panes' : '#rail-files');
  for (const name of ['page.html', 'report.pdf', 'deck.pptx']) {
    await files.getByRole('treeitem', {name, exact: true}).click();
    const frame = page.locator('.files-preview iframe');
    await expect(frame).toBeVisible();
    // A deck shows the PDF that its computer renders, once for its bytes.
    if (name.endsWith('.pptx')) {
      await expect(page.locator('.files-foot')).toContainText('slides rendered as a PDF in your computer');
      expect(calls.filter(call => call.operation === 'render').map(call => call.body)).toEqual([{path: 'deck.pptx', generation: 3}]);
    }
    if (name.endsWith('.html')) await expect(frame).toHaveAttribute('sandbox', '');
    for (const [size, height] of [[90, 1050], [140, 760]]) {
      await page.evaluate(size => document.documentElement.dataset.textSize = String(size), size);
      await page.setViewportSize({width: 1600, height});
      const room = await page.locator('.files-preview').boundingBox();
      const preview = await frame.boundingBox();
      const note = await page.locator('.files-preview .file-preview-note,.files-preview .file-preview-pdf-actions').boundingBox();
      expect(preview!.height).toBeGreaterThan(room!.height - 110);
      expect(preview!.y + preview!.height).toBeLessThanOrEqual(room!.y + room!.height);
      expect(note!.y).toBeGreaterThanOrEqual(preview!.y + preview!.height - 1);
      expect(note!.y + note!.height).toBeLessThanOrEqual(room!.y + room!.height);
    }
    if (popout) {
      await page.getByRole('button', {name: /‹ Files/}).click();
    }
  }
});

const markdownFixture = `---
client: Alder & Co.
term: 12 months
signers:
  - Alder & Co.
  - Fixture Company
---
Consulting agreement
====================

> [!WARNING] Before you sign
> Check the **fee** first.

- [x] Draft the terms
- [ ] Send for signature
- [~] Review the fee
- [-] Fax a copy

**Client:** Alder & Co. <script>window.__diagramInjected = true</script>

# 1. Services

## 1.1 Scope

### 1.2 Order of Precedence

### 1.3 Payment

#### Level four
##### Level five
###### Level six

Second title
------------

---

1. First numbered item
2. Second numbered item
   - Nested bullet
     1. Deep numbered item
3. Third numbered item

- Bullet one
- Bullet *two* with \`inline code\`

> A quoted line
> with **bold** inside.

\`\`\`python
print("<b>not bold</b>")
\`\`\`

| Term | Value | Hours | Status |
| :--- | ---: | --- | --- |
| Fee | 100 | 12 | won |
| Days | 30 | 4 | - |

[Safe link](https://example.com/terms) and [unsafe link](javascript:alert(1)) and <img src="https://example.com/x.png">.

![Logo](https://example.com/logo.png)

***
`;

test('a Markdown file previews as a document in every scheme', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const requested: string[] = [];
  page.on('request', request => {if (request.url().startsWith('https://example.com')) requested.push(request.url());});
  await vmFiles(page, {'': [vmEntry('consulting.md', 'file', 900)]}, {read: async body => ({body: markdownFixture,
    headers: {'X-File-Type': 'text/markdown', 'X-File-Name': body.path}})});
  const data = bootstrap();
  await start(page, {files: true, hash: `#conversation=${conversation}`,
    data: {...data, member: {...data.member, appearance: {...data.member.appearance, theme: 'graphite'}}}});
  await page.locator('#files-button').click();
  await page.locator('#rail-files').getByRole('treeitem', {name: /consulting\.md/}).click();
  const doc = page.getByRole('region', {name: 'Preview: consulting.md'}).locator('.md-doc');
  await expect(doc).toBeVisible();
  // Setext and ATX headings at six levels.
  for (const [level, name] of [[1, 'Consulting agreement'], [1, '1. Services'], [2, '1.1 Scope'], [3, '1.2 Order of Precedence'],
    [4, 'Level four'], [5, 'Level five'], [6, 'Level six'], [2, 'Second title']] as const)
    await expect(doc.getByRole('heading', {level, name, exact: true})).toBeVisible();
  for (const theme of ['dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast']) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
    // Headings look like headings: larger or bolder than body text, and in a colour unlike the ground.
    const looks = await doc.evaluate(element => {
      const style = (selector: string) => getComputedStyle(element.querySelector(selector)!);
      const p = style(':scope > p:not([class])'), ground = getComputedStyle(element.closest('.pane')!).backgroundColor;
      return {p: parseFloat(p.fontSize), ground, headings: ['h1', 'h2', 'h3', 'h4', 'h5', 'h6'].map(tag => {
        const h = style(tag);
        return {size: parseFloat(h.fontSize), weight: Number(h.fontWeight), color: h.color};
      })};
    });
    expect(looks.p, theme).toBeGreaterThanOrEqual(15);
    for (const [i, heading] of looks.headings.entries()) {
      expect(heading.weight, `${theme} h${i + 1}`).toBeGreaterThanOrEqual(600);
      if (i < 3) expect(heading.size, `${theme} h${i + 1}`).toBeGreaterThan(looks.p);
      expect(heading.color, `${theme} h${i + 1}`).not.toBe(looks.ground);
    }
  }
  // Thematic breaks, lists with nesting, quotes, code and tables.
  await expect(doc.locator('hr')).toHaveCount(2);
  await expect(doc).not.toContainText('---');
  const numbered = doc.locator(':scope > ol');
  await expect(numbered.locator(':scope > li')).toHaveCount(3);
  await expect(numbered.locator(':scope > li').nth(1).locator(':scope > ul > li')).toContainText('Nested bullet');
  await expect(numbered.locator('ul ol > li')).toHaveText('Deep numbered item');
  await expect(doc.locator(':scope > ul:not(.md-tasks) > li')).toHaveText(['Bullet one', 'Bullet two with inline code']);
  await expect(doc.locator(':scope > ul:not(.md-tasks) em')).toHaveText('two');
  await expect(doc.locator(':scope > ul:not(.md-tasks) code')).toHaveText('inline code');
  await expect(doc.locator('blockquote')).toHaveText('A quoted line with bold inside.');
  await expect(doc.locator('blockquote strong')).toHaveText('bold');
  await expect(doc.locator('pre code')).toHaveText('print("<b>not bold</b>")');
  await expect(doc.locator('pre code b')).toHaveCount(0);
  await expect(doc.locator('table th')).toHaveText(['Term', 'Value', 'Hours', 'Status']);
  await expect(doc.locator('table td')).toHaveText(['Fee', '100', '12', 'won', 'Days', '30', '4', '-']);
  expect(await doc.locator('table td').nth(1).evaluate(cell => getComputedStyle(cell).textAlign)).toBe('right');
  // Four section headings bring a contents list; an entry focuses its heading.
  const toc = doc.getByRole('navigation', {name: 'Contents'});
  await expect(toc.locator('.md-toc-head')).toHaveText(/^Contents · \d+ min read$/);
  await expect(toc.getByRole('button')).toHaveText(['1.1 Scope', '1.2 Order of Precedence', '1.3 Payment', 'Second title']);
  await toc.getByRole('button', {name: 'Second title'}).click();
  await expect(doc.getByRole('heading', {level: 2, name: 'Second title'})).toBeFocused();
  await expect(doc.locator('[id]')).toHaveCount(0);
  // Front matter is a property card, a GitHub alert a callout, and task items checkboxes.
  await expect(doc.locator('.md-props dt')).toHaveText(['client', 'term', 'signers']);
  await expect(doc.locator('.md-props dd')).toHaveText(['Alder & Co.', '12 months', 'Alder & Co., Fixture Company']);
  const warning = doc.locator('.md-callout[data-kind="warning"]');
  await expect(warning).toHaveAttribute('role', 'note');
  await expect(warning.locator('.md-callout-title')).toHaveText('Before you sign');
  await expect(warning.locator('strong')).toHaveText('fee');
  // agent-todo's [~] is in progress and [-] canceled, which the count leaves out.
  await expect(doc.locator('.md-task-count')).toHaveText('1 of 3 done');
  await expect(doc.locator('.md-task input')).toHaveCount(4);
  expect(await doc.locator('.md-task input').evaluateAll(boxes => boxes.map(box => [(box as HTMLInputElement).checked,
    (box as HTMLInputElement).indeterminate, (box as HTMLInputElement).disabled])))
    .toEqual([[true, false, true], [false, false, true], [false, true, true], [false, false, true]]);
  await expect(doc.locator('.md-task.md-canceled')).toHaveText('Fax a copy');
  // A number column aligns right without a rule-row colon; a Status value is a chip; a header sorts.
  expect(await doc.locator('table td').nth(2).evaluate(cell => getComputedStyle(cell).textAlign)).toBe('right');
  await expect(doc.locator('table .md-chip[data-tone="green"]')).toHaveText('won');
  await expect(doc.locator('table td.md-empty')).toHaveText('-');
  await doc.getByRole('button', {name: 'Hours'}).click();
  await expect(doc.locator('table th').nth(2)).toHaveAttribute('aria-sort', 'ascending');
  await expect(doc.locator('table tbody tr td:first-child')).toHaveText(['Days', 'Fee']);
  await expect(doc.locator(':scope > p strong').first()).toHaveText('Client:');
  // Raw HTML stays text; only the http(s) link is a link; images are not loaded.
  await expect(doc).toContainText('<script>window.__diagramInjected = true</script>');
  expect(await page.evaluate(() => (window as any).injected)).toBeUndefined();
  await expect(doc.locator('script, img, iframe')).toHaveCount(0);
  await expect(doc.getByRole('link')).toHaveCount(1);
  const link = doc.getByRole('link', {name: 'Safe link'});
  await expect(link).toHaveAttribute('href', 'https://example.com/terms');
  await expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  await expect(doc).toContainText('unsafe link');
  await expect(doc).toContainText('[image: Logo]');
  expect(requested).toEqual([]);
});

const chatAssets = resolve(root, 'tenancy/static/tenancy/chat-assets');

async function serveChunks(page: Page) {
  const chunks: string[] = [];
  await page.route('https://app.test/static/tenancy/chat-assets/**', route => {
    const path = decodeURIComponent(new URL(route.request().url()).pathname).slice('/static/tenancy/chat-assets/'.length);
    const file = resolve(chatAssets, path);
    if (!file.startsWith(chatAssets + '/')) return route.fulfill({status: 404});
    chunks.push(path);
    try {return route.fulfill({contentType: 'text/javascript', body: readFileSync(file)});}
    catch (_) {return route.fulfill({status: 404});}
  });
  return chunks;
}

async function openDiagrams(page: Page, body: () => string, {theme = 'graphite', width = 1440, name = 'consulting.md', answer = 'Answer 1'} = {}) {
  await page.setViewportSize({width, height: 900});
  // Time flows; a refresh moves it past the 5-second check (diagramRefresh).
  await page.clock.install();
  const requested: string[] = [];
  page.on('request', request => {if (!request.url().startsWith('https://app.test/') && !request.url().startsWith('data:')) requested.push(request.url());});
  const calls = await vmFiles(page, {'': [vmEntry(name, 'file', 900)]}, {
    read: async () => ({body: body(), headers: {'Content-Type': 'application/octet-stream', 'X-File-Type': 'text/markdown', 'X-File-Name': name}}),
    observe: async () => ({json: {generation: 3, size: Buffer.byteLength(body()), sha256: createHash('sha256').update(body()).digest('hex')}})});
  const data = bootstrap();
  const phone = width <= 700;
  // An answer can draw a diagram as soon as the chat loads, so the chunks are served first.
  const chunks = await serveChunks(page);
  await start(page, {files: true, hash: `#conversation=${conversation}` + (phone ? '&pane=files' : ''),
    data: {...data, member: {...data.member, appearance: {...data.member.appearance, theme}}},
    chat: action => action === 'history_page' ? {json: {next_before: null, turns: [{message: '00000000-0000-4000-8000-000000000001',
      cursor: 1, run: '10000000-0000-4000-8000-000000000001', text: 'Question 1', chunks: [answer], state: 'completed',
      outcome: 'completed', actions: []}]}} : undefined});
  await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
  if (!phone) await page.locator('#files-button').click();
  await page.locator(phone ? '#panes' : '#rail-files').getByRole('treeitem', {name: new RegExp(name.replace('.', '\\.'))}).click();
  const doc = page.getByRole('region', {name: `Preview: ${name}`}).locator('.md-doc');
  await expect(doc).toBeVisible();
  return {doc, chunks, requested, calls};
}

async function drawing(image: ReturnType<Page['locator']>) {
  return image.evaluate((node: HTMLImageElement) => {
    const svg = decodeURIComponent(node.src.slice(node.src.indexOf(',') + 1));
    const parsed = new DOMParser().parseFromString(svg, 'image/svg+xml');
    const elements = [...parsed.querySelectorAll('*')];
    return {svg, root: parsed.documentElement.localName, role: parsed.documentElement.getAttribute('aria-roledescription'),
      labels: [...parsed.querySelectorAll('text')].map(text => (text.textContent || '').replace(/\s+/g, ' ').trim()).filter(Boolean),
      names: [...new Set(elements.map(element => element.localName))],
      attributes: elements.flatMap(element => [...element.attributes].map(attribute => `${attribute.name}=${attribute.value}`)),
      styles: [...parsed.querySelectorAll('style')].map(style => style.textContent).join('\n'),
      natural: node.naturalWidth, shown: node.getBoundingClientRect().width};
  });
}

async function diagramRefresh(page: Page, calls: VmCall[]) {
  const before = reads(calls).length;
  await page.clock.runFor(5100);
  await expect.poll(() => reads(calls).length).toBe(before + 1);
}

const flowchart = 'flowchart TD\n  Intake[Client intake] --> Scope{Scope agreed?}\n  Scope -->|Yes| Proposal[Write proposal]\n  Scope -->|No| Intake';

test('a Markdown preview draws a flowchart and a sequence diagram as images, and leaves other code alone', async ({page}) => {
  const body = `# Workflow\n\n\`\`\`mermaid\n${flowchart}\n\`\`\`\n\n\`\`\`mermaid\nsequenceDiagram\n  Alice->>Bob: Send the draft\n  Bob-->>Alice: Approved\n\`\`\`\n\n\`\`\`js\nconst kept = "code";\n\`\`\`\n`;
  const answer = `Here is the intake flow.\n\n\`\`\`mermaid\n${flowchart}\n\`\`\`\n\nAsk me to change a step.`;
  const {doc, chunks, requested} = await openDiagrams(page, () => body, {answer});
  // A complete chat answer draws its Mermaid block the same way, as an image beside its text.
  const said = page.locator('.chat-answer .md-diagram');
  await expect(said).toHaveAttribute('data-state', 'drawn');
  expect((await drawing(said.locator('img'))).labels).toContain('Scope agreed?');
  await expect(said.locator('pre')).toBeHidden();
  await expect(page.locator('.chat-answer')).toContainText('Ask me to change a step.');
  await expect(page.locator('.chat-answer svg')).toHaveCount(0);
  const boxes = doc.locator('.md-diagram');
  await expect(boxes).toHaveCount(2);
  await expect(boxes.nth(0)).toHaveAttribute('data-state', 'drawn');
  await expect(boxes.nth(1)).toHaveAttribute('data-state', 'drawn');
  const first = await drawing(boxes.nth(0).locator('img'));
  expect(first.root).toBe('svg');
  expect(first.role).toContain('flowchart');
  for (const label of ['Client intake', 'Scope agreed?', 'Write proposal', 'Yes', 'No']) expect(first.labels).toContain(label);
  await expect(boxes.nth(0).locator('img')).toHaveAttribute('alt', /^Diagram: .*Client intake/);
  const second = await drawing(boxes.nth(1).locator('img'));
  expect(second.role).toContain('sequence');
  for (const label of ['Alice', 'Bob', 'Send the draft', 'Approved']) expect(second.labels).toContain(label);
  // The code of a drawn diagram is hidden, the SVG is not in the page, and other code is unchanged.
  await expect(boxes.nth(0).locator('pre')).toBeHidden();
  await expect(doc.locator('svg')).toHaveCount(0);
  await expect(doc.locator(':scope > .md-code > pre code[data-language="js"]')).toHaveText('const kept = "code";');
  expect(chunks.some(path => /^mermaid\/entry-[\w-]+\.js$/.test(path))).toBe(true);
  expect(requested).toEqual([]);
  // Drawn diagrams offer Zoom/Fit, Copy source, SVG download, and Open beside (with dark/light canvas toggle in pane).
  await boxes.nth(0).getByRole('button', {name: 'Zoom'}).click();
  await expect(boxes.nth(0)).toHaveAttribute('data-zoom', 'in');
  await boxes.nth(0).getByRole('button', {name: 'Fit'}).click();
  await expect(boxes.nth(0)).not.toHaveAttribute('data-zoom', 'in');
  await boxes.nth(0).getByRole('button', {name: 'Open diagram beside'}).click();
  const diagramPane = page.getByRole('article', {name: 'Pane: Diagram'});
  await expect(diagramPane).toBeVisible();
  await diagramPane.getByRole('button', {name: 'Dark', exact: true}).click();
  await expect(diagramPane.locator('.md-diagram-pane-canvas')).toHaveAttribute('data-canvas', 'dark');
  await page.getByRole('button', {name: 'Close the pane Diagram', exact: true}).click();
  await page.evaluate(() => { location.hash = location.hash + '&pane=diagram:d999'; });
  await expect(page.getByRole('article', {name: 'Pane: Diagram'})).toContainText('This diagram is no longer available in this session.');
  await page.getByRole('button', {name: 'Close the pane Diagram', exact: true}).click();

});

test('a diagram that cannot be drawn shows its code and a short note', async ({page}) => {
  const broken = 'flowchart TD\n  A[Start] --> ((( broken';
  const {doc} = await openDiagrams(page, () => `\`\`\`mermaid\n${broken}\n\`\`\`\n\n\`\`\`mermaid\nnot a diagram at all\n\`\`\`\n`);
  const boxes = doc.locator('.md-diagram');
  for (const index of [0, 1]) {
    await expect(boxes.nth(index)).toHaveAttribute('data-state', 'failed');
    await expect(boxes.nth(index).locator('.md-diagram-note')).toHaveText('This diagram could not be drawn.');
    await expect(boxes.nth(index).locator('img')).toHaveCount(0);
  }
  await expect(boxes.nth(0).locator('pre code')).toHaveText(broken);
  await expect(boxes.nth(0).locator('pre')).toBeVisible();
  // Mermaid's own error drawing never joins the page.
  await expect(page.locator('body > [id^="dmd-mermaid"], body > svg')).toHaveCount(0);
});

test('a diagram source cannot run script, link, load or change the safety settings', async ({page}) => {
  const hostile = [
    '%%{init: {"securityLevel": "loose", "htmlLabels": true, "flowchart": {"htmlLabels": true}, "themeCSS": "svg { background: url(https://example.com/css.png) }", "fontFamily": "x; background:url(https://example.com/f.png)"}}%%',
    'flowchart TD',
    '  A["<script>window.__diagramInjected = 1</script>Script label"] --> B["<img src=https://example.com/x.png onerror=window.__diagramInjected=2>Image label"]',
    '  B --> C["<b onmouseover=window.__diagramInjected=3>HTML label</b>"]',
    '  C --> D["<a href=\'javascript:window.__diagramInjected=4\'>Link label</a>"]',
    '  click A callback "Tooltip"',
    '  click B "javascript:window.__diagramInjected=5" "Run"',
    '  click C "https://example.com/click" _blank',
    '  click D call alert()',
  ].join('\n');
  const {doc, requested} = await openDiagrams(page, () => `\`\`\`mermaid\n${hostile}\n\`\`\`\n`);
  const box = doc.locator('.md-diagram');
  await expect(box).toHaveAttribute('data-state', 'drawn');
  // Only an image is in the page: no SVG, script, frame, link or HTML label.
  await expect(doc.locator('svg, script, iframe, object, embed, a, foreignObject')).toHaveCount(0);
  const image = box.locator('img');
  await image.click();
  const svg = await drawing(image);
  for (const name of ['script', 'foreignObject', 'a', 'image', 'img', 'iframe', 'animate', 'set']) expect(svg.names).not.toContain(name);
  expect(svg.attributes.filter(value => /^on/i.test(value))).toEqual([]);
  expect(svg.attributes.filter(value => /^(xlink:)?href=/.test(value) && !/^(xlink:)?href=#/.test(value))).toEqual([]);
  expect(svg.svg).not.toMatch(/javascript:|https:\/\/example\.com|onerror=|onmouseover=/);
  expect(svg.styles).not.toMatch(/@import|url\((?!#)/);
  // The directive changed nothing: text labels in the scheme's font, not the source's.
  expect(svg.styles).not.toContain('background:url');
  expect(svg.styles).toContain('ui-sans-serif');
  // The labels show as text, not as markup.
  for (const label of ['Script label', 'Image label', 'HTML label', 'Link label']) expect(svg.labels.join(' ')).toContain(label);
  for (const index of [0, 1, 2, 3]) await image.click({position: {x: 10 + index * 5, y: 20 + index * 60}});
  expect(await page.evaluate(() => (window as any).__diagramInjected)).toBeUndefined();
  expect(page.url()).toMatch(/^https:\/\/app\.test\//);
  expect(page.context().pages()).toHaveLength(1);
  expect(requested).toEqual([]);
});

test('a page without a diagram does not load the diagram chunk, and the limits keep code blocks', async ({page}) => {
  let body = '# Notes\n\n```js\nconst a = 1;\n```\n\n```mermaid-like\nflowchart TD\n```\n';
  const {doc, chunks, calls} = await openDiagrams(page, () => body);
  await expect(doc.locator('pre code[data-language="js"]')).toHaveText('const a = 1;');
  await expect(doc.locator('.md-diagram')).toHaveCount(0);
  // The preview checks every 5 seconds; nothing asks for the diagram chunk meanwhile. A js block
  // loads the code highlighter worker, which is not the diagram chunk.
  await page.waitForTimeout(300);
  expect(chunks.filter(path => !/^code\/worker-[\w-]+\.js$/.test(path))).toEqual([]);
  // 21 diagrams and one over 50,000 characters: the first 20 are diagrams; the rest stay code.
  const tiny = Array.from({length: 21}, (_, i) => `\`\`\`mermaid\nflowchart LR\n  N${i}[Node ${i}]\n\`\`\``).join('\n\n');
  const long = 'flowchart LR\n' + '  %% filler\n'.repeat(4600);
  expect(long.length).toBeGreaterThan(50000);
  body = `\`\`\`mermaid\n${long}\n\`\`\`\n\n${tiny}\n`;
  await diagramRefresh(page, calls);
  await expect(doc.locator('.md-diagram')).toHaveCount(20);
  await expect(doc.locator(':scope > .md-code > pre code[data-language="mermaid"]')).toHaveCount(2);
  await expect(doc.locator('.md-diagram').last().locator('pre code')).toContainText('Node 19');
  await expect(doc.locator(':scope > .md-code > pre code[data-language="mermaid"]').last()).toContainText('Node 20');
  await expect(doc.locator('.md-diagram[data-state="drawn"]')).toHaveCount(20, {timeout: 15000});
  expect(chunks.some(path => path.startsWith('mermaid/entry-'))).toBe(true);
});

test('a live refresh keeps the drawn image, and a changed diagram keeps it until the new one is ready', async ({page}) => {
  let body = `Intro.\n\n\`\`\`mermaid\n${flowchart}\n\`\`\`\n`;
  const {doc, calls} = await openDiagrams(page, () => body, {name: 'live.md'});
  const box = () => doc.locator('.md-diagram');
  await expect(box()).toHaveAttribute('data-state', 'drawn');
  // Mark the image, and record whenever the code shows in place of an image after this point.
  await box().locator('img').evaluate(image => {(image as any).marked = true;});
  await page.evaluate(() => {
    (window as any).codeShown = 0;
    new MutationObserver(() => {
      if (document.querySelector('.md-diagram:not([data-state="drawn"])')) (window as any).codeShown++;
    }).observe(document.body, {subtree: true, childList: true, attributes: true});
  });
  const refresh = () => diagramRefresh(page, calls);
  // The text changes, the diagram does not: the same image element stays and nothing is drawn again.
  body = `Intro, edited.\n\n\`\`\`mermaid\n${flowchart}\n\`\`\`\n`;
  await refresh();
  await expect(doc).toContainText('Intro, edited.');
  expect(await box().locator('img').evaluate(image => (image as any).marked)).toBe(true);
  // The diagram changes: the old image stays until the new one replaces it.
  body = `Intro, edited.\n\n\`\`\`mermaid\n${flowchart}\n  Proposal --> Signed[Contract signed]\n\`\`\`\n`;
  await refresh();
  await expect(box().locator('img')).toHaveAttribute('alt', /Contract signed/);
  expect(await box().locator('img').evaluate(image => (image as any).marked)).toBeUndefined();
  expect(await page.evaluate(() => (window as any).codeShown)).toBe(0);
  await expect(box().locator('img')).toHaveCount(1);
});

test('a diagram takes each scheme\'s colours', async ({page}) => {
  const {doc} = await openDiagrams(page, () => `\`\`\`mermaid\n${flowchart}\n\`\`\`\n`, {theme: 'graphite'});
  const image = doc.locator('.md-diagram img');
  await expect(doc.locator('.md-diagram')).toHaveAttribute('data-state', 'drawn');
  const readTokens = () => page.evaluate(() => {
    const hex = (token: string) => {
      const probe = document.createElement('span'); probe.style.color = `var(${token})`; document.body.appendChild(probe);
      const rgb = getComputedStyle(probe).color.match(/\d+/g)!.slice(0, 3).map(Number); probe.remove();
      return '#' + rgb.map(value => value.toString(16).padStart(2, '0')).join('');
    };
    return {surface: hex('--surface'), text: hex('--text'), accent: hex('--accent')};
  });
  for (const theme of ['graphite', 'daylight', 'dark', 'light', 'paper', 'sage', 'dusk', 'contrast']) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const tokens = await readTokens();
    await expect.poll(async () => (await drawing(image)).styles.toLowerCase(), {message: theme}).toContain(tokens.surface);
    const svg = await drawing(image);
    for (const colour of [tokens.surface, tokens.text, tokens.accent]) expect(svg.styles.toLowerCase(), theme).toContain(colour);
    expect(svg.styles, theme).toMatch(/rx:\s*8px/);
  }
});

test('a wide diagram scrolls inside its box on a phone and the page does not', async ({page}) => {
  const wide = 'flowchart LR\n' + Array.from({length: 14}, (_, i) => `  S${i}[Step ${i} of the engagement] --> S${i + 1}`).join('\n');
  const {doc} = await openDiagrams(page, () => `\`\`\`mermaid\n${wide}\n\`\`\`\n\n\`\`\`mermaid\n${flowchart}\n\`\`\`\n`, {width: 390});
  const boxes = doc.locator('.md-diagram');
  await expect(boxes.nth(0)).toHaveAttribute('data-state', 'drawn');
  await expect(boxes.nth(1)).toHaveAttribute('data-state', 'drawn');
  const view = await boxes.nth(0).locator('.md-diagram-view').evaluate(node => ({scroll: node.scrollWidth, client: node.clientWidth}));
  expect(view.scroll).toBeGreaterThan(view.client);
  const first = await drawing(boxes.nth(0).locator('img'));
  // Labels stay readable: the image is never shown below three quarters of its size.
  expect(first.shown).toBeGreaterThanOrEqual(first.natural * 0.75 - 1);
  // A small diagram fits the pane without scrolling.
  const small = await boxes.nth(1).locator('.md-diagram-view').evaluate(node => node.scrollWidth - node.clientWidth);
  expect(small).toBeLessThanOrEqual(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

async function openOffice(page: Page, name: string, body: () => Buffer, {theme = 'graphite', width = 1440} = {}) {
  await page.setViewportSize({width, height: 900});
  await page.clock.install();
  const outside: string[] = [];
  page.context().on('request', request => {if (!request.url().startsWith('https://app.test/') && !/^(data|blob):/.test(request.url())) outside.push(request.url());});
  const type = name.endsWith('.docx') ? DOCX_TYPE : XLSX_TYPE;
  const calls = await vmFiles(page, {'': [vmEntry(name, 'file', body().length)]}, {
    read: async () => ({body: body(), headers: {'Content-Type': 'application/octet-stream', 'X-File-Type': type, 'X-File-Name': name}}),
    observe: async () => ({json: {generation: 3, size: body().length, sha256: createHash('sha256').update(body()).digest('hex')}})});
  const data = bootstrap();
  const phone = width <= 700;
  await start(page, {files: true, hash: `#conversation=${conversation}` + (phone ? '&pane=files' : ''),
    data: {...data, member: {...data.member, appearance: {...data.member.appearance, theme}}}});
  const chunks = await serveChunks(page);
  await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
  if (!phone) await page.locator('#files-button').click();
  await page.locator(phone ? '#panes' : '#rail-files').getByRole('treeitem', {name: new RegExp(name.replace('.', '\\.'))}).click();
  const preview = page.getByRole('region', {name: `Preview: ${name}`});
  await expect(preview).toBeVisible();
  return {preview, chunks, calls, outside};
}

test('a workbook previews in the Files viewer in every scheme', async ({page}) => {
  const book = await budgetWorkbook();
  const {preview, chunks, outside} = await openOffice(page, 'budget.xlsx', () => book, {theme: 'dark'});
  const grid = preview.getByRole('region', {name: 'Sheet Budget'});
  await expect(grid.locator('tbody tr').nth(3).locator('td')).toHaveText(['Total', '999.00', '', '']);
  await expect(preview.getByRole('tab')).toHaveCount(3);
  for (const theme of ['dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast']) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const looks = await grid.evaluate(node => {
      const head = node.querySelector('thead th:nth-child(2)')!, cell = node.querySelector('tbody td')!;
      return {head: getComputedStyle(head).color, headGround: getComputedStyle(head).backgroundColor,
        cell: getComputedStyle(cell).color, sticky: getComputedStyle(head).position};
    });
    expect(looks.head, theme).not.toBe(looks.headGround);
    expect(looks.cell, theme).not.toBe(looks.headGround);
    expect(looks.sticky, theme).toBe('sticky');
  }
  expect(chunks.some(path => /^office\/worker-[\w-]+\.js$/.test(path))).toBe(true);
  expect(outside).toEqual([]);
});

test('a Word document previews in the Files viewer in graphite and daylight schemes', async ({page}) => {
  const file = await normalDocx();
  const {preview, outside} = await openOffice(page, 'report.docx', () => file, {theme: 'graphite'});
  const doc = preview.locator('.office-doc');
  for (const theme of ['graphite', 'daylight']) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    await expect(doc.locator('h1').first()).toHaveText('Quarterly report');
    await expect(doc.locator('ul > li')).toHaveCount(2);
    await expect(doc.locator('table td')).toHaveCount(6);
    await expect(doc.locator('img.office-image')).toHaveAttribute('alt', 'Blue square');
  }
  expect(outside).toEqual([]);
});

test('a large workbook shows its first rows and sheets with notes, and more rows on request', async ({page}) => {
  const book = await largeWorkbook();
  const {preview} = await openOffice(page, 'big.xlsx', () => book);
  const grid = preview.getByRole('region', {name: 'Sheet Big'});
  await expect(grid.locator('tbody tr')).toHaveCount(500);
  await expect(preview).toContainText('Showing the first 500 of 12,000 rows.');
  await expect(preview).toContainText('Showing the first 50 of 60 sheets.');
  await expect(preview.getByRole('tab')).toHaveCount(50);
  await preview.getByRole('button', {name: 'Show more rows'}).click();
  await expect(grid.locator('tbody tr')).toHaveCount(2500);
  await expect(grid.locator('tbody tr').last().locator('td')).toHaveText(['2500', 'Row 2500']);
  for (let i = 0; i < 4; i++) await preview.getByRole('button', {name: 'Show more rows'}).click();
  // The parser stops at 10,000 rows; the note still names the sheet's size.
  await expect(grid.locator('tbody tr')).toHaveCount(10000);
  await expect(preview.getByRole('button', {name: 'Show more rows'})).toHaveCount(0);
  await expect(preview).toContainText('Showing the first 10,000 of 12,000 rows.');
});

test('a corrupt Word file in the Files viewer says it cannot be previewed, and Download stays', async ({page}) => {
  const {preview} = await openOffice(page, 'broken.docx', () => corruptFile());
  await expect(preview.getByRole('status')).toHaveText('This file cannot be previewed.');
  await expect(page.getByRole('button', {name: 'Download broken.docx'})).toBeEnabled();
});

test('a live file pane keeps a workbook preview until the changed file is parsed', async ({page}) => {
  let book = await budgetWorkbook();
  const {preview, calls} = await openOffice(page, 'live.xlsx', () => book);
  await expect(preview.getByRole('region', {name: 'Sheet Budget'})).toContainText('999.00');
  book = await workbook([{name: 'Budget', rows: '<row r="1"><c r="A1" t="inlineStr"><is><t>Edited by the agent</t></is></c></row>'}]);
  const before = reads(calls).length;
  await page.clock.runFor(5100);
  await expect.poll(() => reads(calls).length).toBe(before + 1);
  await expect(preview.getByRole('region', {name: 'Sheet Budget'}).locator('tbody td')).toHaveText(['Edited by the agent']);
  await expect(preview.getByRole('status')).toHaveCount(0);
});

test('Word and Excel previews fit a phone, and only the grid scrolls sideways', async ({page}) => {
  const book = await largeWorkbook(40, 6);
  const {preview} = await openOffice(page, 'phone.xlsx', () => book, {width: 390});
  const grid = preview.getByRole('region', {name: 'Sheet Big'});
  await expect(grid.locator('tbody tr')).toHaveCount(40);
  const tabs = await preview.getByRole('tablist').evaluate(node => ({scroll: node.scrollWidth, client: node.clientWidth}));
  expect(tabs.scroll).toBeGreaterThan(tabs.client);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  const box = await grid.boundingBox();
  expect(box!.x).toBeGreaterThanOrEqual(0);
  expect(box!.x + box!.width).toBeLessThanOrEqual(390);
  const docx = await normalDocx();
  const {preview: wordPreview} = await openOffice(page, 'phone.docx', () => docx, {width: 390});
  await expect(wordPreview.locator('.office-doc h1').first()).toHaveText('Quarterly report');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
