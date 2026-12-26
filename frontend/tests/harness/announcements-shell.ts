/* Shared ADR 0208 announcement banner fixtures for announcements.spec.ts and admin-shell.spec.ts. */
import type {Page} from '@playwright/test';
import {bootstrap} from './app-shell';

export const announcementNow = '2030-01-01T12:00:00Z';

export function announcementItem(values: Record<string, unknown> = {}) {
  return {
    id: 'a0000000-0000-4000-8000-000000000001',
    revision: 1,
    title: 'Maintenance window',
    message: 'Save your work before maintenance.',
    scope: 'company',
    issuer: 'Operations',
    importance: 'Important',
    starts_at: '2030-01-01T11:00:00Z',
    ends_at: '2030-01-01T13:00:00Z',
    popup_due: false,
    ...values,
  };
}

export function announcementBootstrap() {
  const data = bootstrap() as any;
  data.announcements = {feed_url: '/api/announcements', dismiss_url: '/api/announcements/dismiss', context: 'server-owned-context'};
  data.member.timezone = 'America/New_York';
  data.account.announcements_url = '/company/announcements/';
  return data;
}

export const LEVELS = [
  ['Critical', 'critical', '--alert-critical'],
  ['Important', 'important', '--alert-warning'],
  ['Information', 'information', '--alert-info'],
] as const;

export function routeNotices(page: Page, notices: () => ReturnType<typeof announcementItem>[]) {
  return page.route('https://app.test/api/announcements', route => route.fulfill({
    json: {server_now: announcementNow, poll_after_seconds: 15, announcements: notices()},
  }));
}

export const noticeId = (index: number) => `a0000000-0000-4000-8000-${String(index).padStart(12, '0')}`;
