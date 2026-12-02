import {test, expect, Page} from '@playwright/test';
import {execFileSync} from 'node:child_process';
import {resolve} from 'node:path';

// Execute the shipped guest function on Chromium's DOM. No relay, account,
// host authority, egress, or guest isolation is qualified by these tests.
const relay = resolve(import.meta.dirname, '../../guest/browser/relay.py');
const source = JSON.parse(execFileSync('python3', ['-c',
  'import json,runpy,sys; print(json.dumps(runpy.run_path(sys.argv[1])["FIND_FUNCTION"]))', relay],
  {encoding: 'utf8'}));
type Match = {label: string; role: string; x: number; y: number};
const find = (page: Page, needle: string): Promise<Match[]> => page.evaluate(({source, needle}) => {
  const search = new Function(`return (${source});`)();
  return search(needle);
}, {source, needle});

test.use({viewport: {width: 1024, height: 768}});

test('guest find returns closed roles from real visible elements without duplicates', async ({page}) => {
  await page.setContent(`
    <style>body > * {display:block; margin:0; min-height:20px}</style>
    <a href="#">Find link</a>
    <button>Find button</button>
    <input aria-label="Find textbox">
    <input type="checkbox" aria-label="Find checkbox">
    <input type="radio" aria-label="Find radio">
    <select aria-label="Find select"><option>Choice</option></select>
    <textarea placeholder="Find textarea"></textarea>
    <span role="menuitem">Find menuitem</span>
    <span role="tab">Find tab</span>
    <p>Find text</p>
    <button role="iframe">Find fallback</button>
    <button title="Find title"></button>
    <button style="display:none">Find hidden</button>
    <button>Unrelated</button>`);
  const matches = await find(page, 'fInD');
  expect(Object.fromEntries(matches.map(({label, role}) => [label, role]))).toEqual({
    'Find link': 'link', 'Find button': 'button', 'Find textbox': 'textbox',
    'Find checkbox': 'checkbox', 'Find radio': 'radio', 'Find select': 'select',
    'Find textarea': 'textbox', 'Find menuitem': 'menuitem', 'Find tab': 'tab',
    'Find text': 'text', 'Find fallback': 'button', 'Find title': 'button',
  });
  expect(matches).toHaveLength(12);
  for (const match of matches) {
    expect(Object.keys(match).sort()).toEqual(['label', 'role', 'x', 'y']);
    expect(Number.isInteger(match.x) && Number.isInteger(match.y)).toBe(true);
    expect(match.x).toBeGreaterThanOrEqual(0);
    expect(match.x).toBeLessThan(1024);
    expect(match.y).toBeGreaterThanOrEqual(0);
    expect(match.y).toBeLessThan(768);
  }
});

test('guest find limits results and normalizes and bounds labels', async ({page}) => {
  await page.setContent('<style>body{margin:0}button{display:block;width:220px;height:28px}</style>' +
    Array.from({length: 25}, (_, index) => `<button>Match ${index}</button>`).join(''));
  await page.locator('button').nth(0).evaluate(element => {element.textContent = 'Match \n   first';});
  const long = 'Match ' + 'x'.repeat(150);
  await page.locator('button').nth(1).evaluate((element, label) => element.setAttribute('aria-label', label), long);
  const matches = await find(page, 'MATCH');
  expect(matches).toHaveLength(16);
  expect(matches[0]).toEqual({label: 'Match first', role: 'button', x: 110, y: 14});
  expect(matches[1].label).toBe(long.slice(0, 128));
  expect(matches.slice(2).map(match => match.label)).toEqual(
    Array.from({length: 14}, (_, index) => `Match ${index + 2}`));
  expect(await find(page, 'does not exist')).toEqual([]);
});
