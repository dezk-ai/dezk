import {test, expect} from '@playwright/test';
import {spawnSync} from 'node:child_process';
import {existsSync, readFileSync} from 'node:fs';
import {resolve} from 'node:path';

// ADR 0155 amendment 2026-10-23: the review page of an assistant announcement
// proposal, rendered by the real view helper and template from the preview the
// command service builds. It needs the worktree's Django virtual environment.
// The browser CI job builds one; in CI a missing one fails instead of skipping.
const root = resolve(import.meta.dirname, '../..');
const python = resolve(root, '.venv/bin/python');
const harness = resolve(import.meta.dirname, 'harness/admin_proposal_page.py');

function render(arguments_: Record<string, unknown>) {
  const result = spawnSync(python, [harness, JSON.stringify(arguments_)], {cwd: root, encoding: 'utf8', timeout: 60_000,
    env: {PATH: process.env.PATH || '', HOME: process.env.HOME || '', DJANGO_SECRET_KEY: 'review-page-fixture'}});
  if (result.status !== 0) throw result.error ?? new Error(result.stderr);
  return result.stdout;
}

test('the announcement review page shows the notice as members see it, escaped, with UTC and local times', async ({page}) => {
  test.skip(!existsSync(python) && !process.env.CI, 'Needs the Django virtual environment to render the server page.');
  const html = render({title: '<b>Office</b> closed', message: 'The office is closed on Friday.\nWork from home.',
    importance: 'critical', starts_at: '2026-11-06T09:00', ends_at: '2026-11-06T17:30', time_zone: 'Europe/Berlin',
    popup: true, repeat: 'every_24_hours', schedule: true, reason: 'Public holiday'});
  await page.route('https://app.test/**', route => {
    const url = new URL(route.request().url());
    if (url.pathname.startsWith('/static/')) {
      const file = resolve(root, 'tenancy/static', url.pathname.slice('/static/'.length));
      if (existsSync(file)) return route.fulfill({body: readFileSync(file), contentType: file.endsWith('.css') ? 'text/css' : undefined});
      return route.fulfill({status: 404, body: ''});
    }
    return route.fulfill({contentType: 'text/html', body: html});
  });
  await page.setViewportSize({width: 390, height: 900});
  await page.goto('https://app.test/company/assistant/proposals/fixture/');
  await expect(page.getByRole('heading', {level: 1})).toHaveText('Create an announcement: <b>Office</b> closed');
  const notice = page.getByRole('region', {name: 'Announcement preview'});
  await expect(notice).toBeVisible();
  await expect(notice.locator('.proposal-notice-title')).toHaveText('<b>Office</b> closed');
  await expect(notice.locator('b')).toHaveCount(0);
  await expect(notice).toContainText('Issuer: Ada Admin · Critical · Audience: Everyone in Page Co');
  expect(await notice.locator('.proposal-notice-message').innerText()).toBe('The office is closed on Friday.\nWork from home.');
  const start = page.locator('.proposal-change', {has: page.getByRole('heading', {name: 'Start'})});
  await expect(start).toContainText('2026-11-06 08:00 UTC (2026-11-06 09:00 Europe/Berlin)');
  await expect(page.locator('.proposal-change', {has: page.getByRole('heading', {name: 'Popup repeats'})})).toContainText('Every 24 hours');
  await expect(page.getByText('Reason: Public holiday')).toBeVisible();
  await expect(page.getByRole('button', {name: 'Confirm this change'})).toBeVisible();
  // The page fits a phone width without a horizontal scroll.
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});
