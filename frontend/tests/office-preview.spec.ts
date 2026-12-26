/* Word and Excel previews in chat file cards, and the package bounds. The Files
 * viewer and phone layout tests are in app.spec.ts beside the other Files preview tests. */
import {test, expect, type Page} from '@playwright/test';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
import JSZip from 'jszip';
import {checkPackage, columnName, PART_COUNT_LIMIT} from '../src/office-limits';
import {budgetWorkbook, budgetXls, corruptFile, DOCX_TYPE, normalDocx, packedLargeDocx, REMOTE_IMAGE, remoteImageDocx, XLS_TYPE, XLSX_TYPE} from './office-fixtures';

const root = resolve(import.meta.dirname, '../..');
const assets = resolve(root, 'tenancy/static/tenancy/chat-assets');
const bundle = readFileSync(resolve(root, 'tenancy/templates/tenancy/chat_assets.html'), 'utf8').match(/chat-assets\/([^']+)/)![1];
const zip = async (files: Record<string, string | Buffer>, compression: 'STORE' | 'DEFLATE' = 'STORE') => {
  const archive = new JSZip();
  for (const [name, data] of Object.entries(files)) archive.file(name, data);
  return new Uint8Array(await archive.generateAsync({type: 'nodebuffer', compression}));
};

test.describe('package bounds', () => {
  test('a small package with its content types passes', async () => {
    expect(checkPackage(await zip({'[Content_Types].xml': '<Types/>', 'word/document.xml': '<w:document/>'}))).toBe('ok');
    expect(checkPackage(new Uint8Array(await normalDocx()))).toBe('ok');
  });
  test('bytes that are not a package, or a package without content types, cannot be previewed', async () => {
    expect(checkPackage(new Uint8Array(0))).toBe('malformed');
    expect(checkPackage(new Uint8Array(corruptFile()))).toBe('malformed');
    expect(checkPackage(new TextEncoder().encode('%PDF-1.7 not a package at all, padded to more than 22 bytes'))).toBe('malformed');
    expect(checkPackage(await zip({'word/document.xml': '<w:document/>'}))).toBe('malformed');
    // A cut package has no end record.
    const whole = await zip({'[Content_Types].xml': '<Types/>'});
    expect(checkPackage(whole.slice(0, whole.length - 10))).toBe('malformed');
  });
  test('a part or a package that unpacks beyond its bound is too large', async () => {
    expect(checkPackage(new Uint8Array(await packedLargeDocx()))).toBe('large');
    const files: Record<string, string> = {'[Content_Types].xml': '<Types/>'};
    for (let i = 0; i < PART_COUNT_LIMIT + 1; i++) files[`p/${i}`] = '';
    expect(checkPackage(await zip(files))).toBe('large');
    // A declared size beyond the bound is enough; the parser never sees the part.
    const packed = await zip({'[Content_Types].xml': '<Types/>', 'big.xml': 'x'});
    const view = new DataView(packed.buffer);
    let central = packed.length - 22;
    central = view.getUint32(central + 16, true);
    for (let at = central; at < packed.length - 22; at += 46 + view.getUint16(at + 28, true) + view.getUint16(at + 30, true) + view.getUint16(at + 32, true)) {
      if (new TextDecoder().decode(packed.subarray(at + 46, at + 46 + view.getUint16(at + 28, true))) === 'big.xml') view.setUint32(at + 24, 0xffffffff, true);
    }
    expect(checkPackage(packed)).toBe('large');
    expect(checkPackage(new Uint8Array(21 * 1024 * 1024))).toBe('large');
  });
  test('column letters', () => {
    expect([0, 1, 25, 26, 27, 51, 52, 199, 701, 702].map(columnName)).toEqual(['A', 'B', 'Z', 'AA', 'AB', 'AZ', 'BA', 'GR', 'ZZ', 'AAA']);
  });
});

/* A chat with one shown file. The chat bundle loads the parser worker from the static chat assets. */
const turn = {message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: '10000000-0000-4000-8000-000000000001',
  text: 'Show me the file', chunks: ['Here it is.'], state: 'completed', outcome: 'completed', actions: []};

async function chatFile(page: Page, file: {name: string; type: string; data: Buffer}, {width = 1280} = {}) {
  await page.setViewportSize({width, height: 900});
  const outside: string[] = [], chunks: string[] = [];
  page.context().on('request', request => { if (!request.url().startsWith('https://chat.test/') && !/^(data|blob):/.test(request.url())) outside.push(request.url()); });
  await page.context().route(/^https:\/\/(?!chat\.test\/)/, route => { outside.push(route.request().url()); return route.abort(); });
  await page.route('https://chat.test/**', route => route.fulfill({contentType: 'text/html', body: `<!doctype html><html><head>
    <meta name="viewport" content="width=device-width, initial-scale=1"></head><body><div id="app" class="app"><main class="chat">
    <section id="bots" class="thread"><div id="chat-history"></div></section></main></div></body></html>`}));
  await page.route('https://chat.test/static/tenancy/chat-assets/**', route => {
    const path = decodeURIComponent(new URL(route.request().url()).pathname).slice('/static/tenancy/chat-assets/'.length);
    const local = resolve(assets, path);
    if (!local.startsWith(assets + '/')) return route.fulfill({status: 404});
    chunks.push(path);
    try { return route.fulfill({contentType: 'text/javascript', body: readFileSync(local)}); }
    catch (_) { return route.fulfill({status: 404}); }
  });
  await page.goto('https://chat.test/');
  await page.addStyleTag({content: readFileSync(resolve(root, 'tenancy/static/tenancy/home.css'), 'utf8')});
  await page.addScriptTag({content: readFileSync(resolve(assets, bundle), 'utf8')});
  await page.evaluate(([t, name, type, encoded]) => {
    const w = window as any, bytes = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
    w.reads = 0;
    w.platformFileRead = async () => { w.reads++; return {data: bytes.buffer.slice(0), type, name}; };
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {actions: {retry() {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}}, loadOlder: async () => {}});
    w.view.update('one', [{...t, shown: [{id: '40000000-0000-4000-8000-000000000001', name, title: name, type, size: bytes.length}]}], false);
  }, [turn, file.name, file.type, file.data.toString('base64')] as const);
  return {card: page.getByRole('region', {name: `File ${file.name}`}), outside, chunks};
}

test('a Word file in the chat shows its headings, lists, table, styles and embedded image, and no markup from it runs', async ({page}) => {
  const {card, outside, chunks} = await chatFile(page, {name: 'report.docx', type: DOCX_TYPE, data: await normalDocx()});
  await expect(card).toContainText('Word document');
  await card.getByRole('button', {name: 'More actions'}).click();
  await expect(page.getByRole('menu', {name: 'More actions for report.docx'}).getByRole('menuitem', {name: 'Download', exact: true})).toBeVisible();
  await page.keyboard.press('Escape');
  const doc = card.locator('.office-doc');
  await expect(doc.locator('h1').first()).toHaveText('Quarterly report');
  await expect(doc.locator('h1', {hasText: 'Overview'})).toBeVisible();
  await expect(doc.locator('h2')).toHaveText('Figures');
  await expect(doc.locator('strong')).toHaveText('Bold words');
  await expect(doc.locator('em')).toHaveText('and italic words');
  await expect(doc.locator('u')).toHaveText('and underlined words.');
  await expect(doc.locator('ul > li')).toHaveText(['First point', 'Second point']);
  await expect(doc.locator('ol > li')).toHaveText(['Step one', 'Step two']);
  await expect(doc.locator('table.md-table tr')).toHaveCount(3);
  await expect(doc.locator('table td').nth(1)).toHaveText('Total');
  const image = doc.locator('img.office-image');
  await expect(image).toHaveAttribute('alt', 'Blue square');
  expect(await image.getAttribute('src')).toMatch(/^data:image\/png;base64,/);
  // Markup in the text stays text; no script ran and no element came from it.
  await expect(doc).toContainText('<script>window.injected = true</script>');
  await expect(doc.locator('script, [onerror], [onclick], [style], [id], [class]:not(.office-image):not(.md-table):not(.md-wrap):not(.md-image)')).toHaveCount(0);
  // A web link opens only on a click, in a new tab without an opener; a script link is text.
  const site = doc.getByRole('link', {name: 'Project site'});
  await expect(site).toHaveAttribute('href', 'https://www.example.test/project');
  await expect(site).toHaveAttribute('rel', 'noopener noreferrer');
  await expect(site).toHaveAttribute('target', '_blank');
  await expect(doc.getByRole('link', {name: 'Script link'})).toHaveCount(0);
  await expect(doc).toContainText('Script link');
  expect(await page.evaluate(() => (window as any).injected)).toBeUndefined();
  expect(chunks.some(path => /^office\/worker-[\w-]+\.js$/.test(path))).toBe(true);
  expect(outside).toEqual([]);
});

test('a Word file with remote image links loads nothing from the network', async ({page}) => {
  const {card, outside} = await chatFile(page, {name: 'linked.docx', type: DOCX_TYPE, data: await remoteImageDocx()});
  const doc = card.locator('.office-doc');
  await expect(doc.locator('h1')).toHaveText('Linked images');
  await expect(doc).toContainText('The end.');
  await expect(doc.locator('img')).toHaveCount(0);
  await expect(doc).toContainText('[image');
  await page.waitForTimeout(300);
  expect(outside.filter(url => url.startsWith(REMOTE_IMAGE))).toEqual([]);
  expect(outside).toEqual([]);
});

test('an Excel file in the chat shows stored values, formats, merged cells and sheet tabs, and calculates nothing', async ({page}) => {
  const {card, outside} = await chatFile(page, {name: 'budget.xlsx', type: XLSX_TYPE, data: await budgetWorkbook()});
  await expect(card).toContainText('Excel workbook');
  const tabs = card.getByRole('tab');
  await expect(tabs).toHaveText(['Budget', 'Summary', 'Archive (hidden)']);
  await expect(tabs.first()).toHaveAttribute('aria-selected', 'true');
  const grid = card.getByRole('region', {name: 'Sheet Budget'});
  await expect(grid.locator('thead th')).toHaveText(['', 'A', 'B', 'C', 'D']);
  const row = (n: number) => grid.locator('tbody tr').nth(n - 1).locator('td');
  await expect(row(2)).toHaveText(['Rent', '1,234.50', '1/15/26', '25.00%']);
  // The stored total is 999; a calculation would give 1,334.50.
  await expect(row(4)).toHaveText(['Total', '999.00', '', '']);
  await expect(row(5)).toHaveText(['Lookup', 'stored answer', '#DIV/0!', '']);
  const merged = row(6).first();
  await expect(merged).toHaveAttribute('colspan', '3');
  await expect(merged).toHaveText('Merged note across three columns');
  await expect(row(7).first()).toHaveText('<b onclick="window.injected=true">not markup</b>');
  await expect(grid.locator('b, [onclick]')).toHaveCount(0);
  await tabs.nth(1).click();
  await expect(card.getByRole('region', {name: 'Sheet Summary'}).locator('tbody td')).toHaveText(['Summary sheet', '42']);
  await tabs.nth(1).press('ArrowRight');
  await expect(tabs.nth(2)).toBeFocused();
  await expect(card.getByRole('region', {name: 'Sheet Archive'})).toContainText('Old rows');
  expect(outside).toEqual([]);
  expect(await page.evaluate(() => (window as any).injected)).toBeUndefined();
});

test('a corrupt or oversized Office file says why it has no preview and keeps its download', async ({page}) => {
  const {card} = await chatFile(page, {name: 'broken.docx', type: DOCX_TYPE, data: corruptFile()});
  await expect(card.getByRole('status')).toHaveText('This file cannot be previewed.');
  await card.getByRole('button', {name: 'More actions'}).click();
  await expect(page.getByRole('menu', {name: 'More actions for broken.docx'}).getByRole('menuitem', {name: 'Download', exact: true})).toBeEnabled();
  await page.keyboard.press('Escape');
  const bomb = await chatFile(page, {name: 'padded.docx', type: DOCX_TYPE, data: await packedLargeDocx()});
  await expect(bomb.card.getByRole('status')).toHaveText('Too large to preview. Download it to open.');
  // A well-formed package that is not a workbook.
  const other = await chatFile(page, {name: 'other.xlsx', type: XLSX_TYPE, data: Buffer.from(await zip({'[Content_Types].xml': '<Types/>', 'a.txt': 'x'}))});
  await expect(other.card.getByRole('status')).toHaveText('This file cannot be previewed.');
  // A legacy workbook must be an OLE package.
  const legacy = await chatFile(page, {name: 'broken.xls', type: XLS_TYPE, data: Buffer.from('not a workbook')});
  await expect(legacy.card.getByRole('status')).toHaveText('This file cannot be previewed.');
});

test('Word and Excel chat previews fit a phone', async ({page}) => {
  const {card} = await chatFile(page, {name: 'budget.xlsx', type: XLSX_TYPE, data: await budgetWorkbook()}, {width: 390});
  await expect(card.getByRole('region', {name: 'Sheet Budget'})).toContainText('999.00');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  const box = await card.getByRole('region', {name: 'Sheet Budget'}).boundingBox();
  expect(box!.x + box!.width).toBeLessThanOrEqual(390);
  const word = await chatFile(page, {name: 'report.docx', type: DOCX_TYPE, data: await normalDocx()}, {width: 390});
  await expect(word.card.locator('.office-doc h1').first()).toHaveText('Quarterly report');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  // A legacy Excel 97-2003 workbook shows in the same sheet view.
  const legacy = await chatFile(page, {name: 'budget.xls', type: XLS_TYPE, data: await budgetXls()}, {width: 390});
  await expect(legacy.card).toContainText('Excel workbook');
  await expect(legacy.card.getByRole('region', {name: 'Sheet Budget'})).toContainText('Rent');
});
