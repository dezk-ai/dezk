import {test, expect} from '@playwright/test';
import {spawnSync} from 'node:child_process';
import {existsSync, readFileSync} from 'node:fs';
import {resolve} from 'node:path';

// ADR 0209 section 4: the review page of a high-risk proposal that the assistant prepared after
// reading workspace content, rendered by the real view helper and template. It needs the
// worktree's Django virtual environment. The browser CI job builds one; in CI a missing
// one fails instead of skipping. The Django suite covers the server check.
const root = resolve(import.meta.dirname, '../..');
const python = resolve(root, '.venv/bin/python');
const harness = resolve(import.meta.dirname, 'harness/admin_typed_proposal_page.py');

function render(mode: 'marked' | 'unmarked') {
  const result = spawnSync(python, [harness, mode], {cwd: root, encoding: 'utf8', timeout: 60_000,
    env: {PATH: process.env.PATH || '', HOME: process.env.HOME || '', DJANGO_SECRET_KEY: 'review-page-fixture'}});
  if (result.status !== 0) throw result.error ?? new Error(result.stderr);
  return result.stdout;
}

async function serve(page: import('@playwright/test').Page, html: string, posts: string[]) {
  await page.route('https://app.test/**', route => {
    const url = new URL(route.request().url());
    if (url.pathname.startsWith('/static/')) {
      const file = resolve(root, 'tenancy/static', url.pathname.slice('/static/'.length));
      if (existsSync(file)) return route.fulfill({body: readFileSync(file), contentType: file.endsWith('.css') ? 'text/css' : undefined});
      return route.fulfill({status: 404, body: ''});
    }
    if (route.request().method() === 'POST') posts.push(route.request().postData() || '');
    return route.fulfill({contentType: 'text/html', body: html});
  });
}

test('a marked high-risk proposal shows the mark and asks for the typed phrase before Confirm', async ({page}) => {
  test.skip(!existsSync(python) && !process.env.CI, 'Needs the Django virtual environment to render the server page.');
  const posts: string[] = [];
  await serve(page, render('marked'), posts);
  await page.setViewportSize({width: 390, height: 900});
  await page.goto('https://app.test/company/assistant/proposals/fixture/');
  await expect(page.getByRole('heading', {level: 1})).toHaveText("Change a member's roles: Bob Example");
  await expect(page.locator('.proposal-outside')).toContainText('Prepared after reading content that others wrote: a skill.');
  await expect(page.getByText('That content can tell the assistant what to propose.')).toBeVisible();
  const field = page.getByLabel('Type change roles to confirm');
  await expect(field).toBeVisible();
  await expect(field).toHaveAttribute('name', 'typed_confirmation');
  await expect(field).toHaveAttribute('required', '');
  // An empty field does not send the form; the server refuses a missing phrase as well.
  await page.getByRole('button', {name: 'Confirm this change'}).click();
  expect(posts).toEqual([]);
  await field.fill('Change Roles');
  await page.getByRole('button', {name: 'Confirm this change'}).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(new URLSearchParams(posts[0]).get('typed_confirmation')).toBe('Change Roles');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test('an unmarked proposal has no mark and no phrase field', async ({page}) => {
  test.skip(!existsSync(python) && !process.env.CI, 'Needs the Django virtual environment to render the server page.');
  const posts: string[] = [];
  await serve(page, render('unmarked'), posts);
  await page.goto('https://app.test/company/assistant/proposals/fixture/');
  await expect(page.locator('.proposal-outside')).toHaveCount(0);
  await expect(page.locator('input[name=typed_confirmation]')).toHaveCount(0);
  await page.getByRole('button', {name: 'Confirm this change'}).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(new URLSearchParams(posts[0]).has('typed_confirmation')).toBe(false);
});
