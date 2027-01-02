import {expect, test} from '@playwright/test';
import {bot, conversation, installAppTestAbort, start} from './harness/app-shell';

installAppTestAbort();

test('Routine Inbox groups runs per routine, filters unread, compares earlier runs, and archives without deleting history', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const msgLatest = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1';
  const msgOlder = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2';
  const msgBrief = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1';
  const schTriage = '11111111-1111-4111-8111-111111111111';
  const schBrief = '22222222-2222-4222-8222-222222222222';
  const now = new Date().toISOString();

  const routines = [
    {
      id: schTriage,
      label: 'Inbox Triage',
      conversation,
      prompt: 'Summarize urgent messages.',
      state: 'pending',
      due: now,
      every_seconds: 86400,
      fired_count: 2,
      fired_at: now,
      bot,
      bot_name: 'Assistant',
      runs: [
        {
          message: msgLatest,
          conversation,
          cursor: 2,
          outcome: 'completed',
          silent: false,
          status: 'completed',
          summary: 'Two urgent customer emails need replies today.',
          finished_at: '2027-01-02T09:00:00Z',
        },
        {
          message: msgOlder,
          conversation,
          cursor: 1,
          outcome: 'completed',
          silent: false,
          status: 'completed',
          summary: 'No urgent emails yesterday.',
          finished_at: '2027-01-01T09:00:00Z',
        },
      ],
    },
    {
      id: schBrief,
      label: 'Daily Briefing',
      conversation,
      prompt: 'Prepare morning notes.',
      state: 'pending',
      due: now,
      every_seconds: 86400,
      fired_count: 1,
      fired_at: now,
      bot,
      bot_name: 'Assistant',
      runs: [
        {
          message: msgBrief,
          conversation,
          cursor: 1,
          outcome: 'completed',
          silent: false,
          status: 'completed',
          summary: 'Calendar has three meetings before noon.',
          finished_at: '2027-01-02T08:00:00Z',
        },
      ],
    },
  ];

  const states: Record<string, {schedule_id: string; read: boolean; archived: boolean; read_at: string | null; archived_at: string | null}> = {
    [msgBrief]: {schedule_id: schBrief, read: true, archived: false, read_at: now, archived_at: null},
  };
  const mutations: {action: string; entries: {schedule_id: string; message_id: string}[]}[] = [];

  await page.route('https://app.test/account/routine-inbox', async route => {
    if (route.request().method() === 'GET') {
      await route.fulfill({json: {states}});
      return;
    }
    const body = JSON.parse(route.request().postData() || '{}');
    mutations.push(body);
    const updated: typeof states = {};
    for (const entry of body.entries || []) {
      const prev = states[entry.message_id] || {
        schedule_id: entry.schedule_id,
        read: false,
        archived: false,
        read_at: null,
        archived_at: null,
      };
      if (body.action === 'mark_read') { prev.read = true; prev.read_at = now; }
      else if (body.action === 'mark_unread') { prev.read = false; prev.read_at = null; }
      else if (body.action === 'archive') { prev.archived = true; prev.archived_at = now; prev.read = true; prev.read_at = prev.read_at || now; }
      else if (body.action === 'unarchive') { prev.archived = false; prev.archived_at = null; }
      states[entry.message_id] = prev;
      updated[entry.message_id] = prev;
    }
    await route.fulfill({json: {states: updated}});
  });

  await start(page, {
    chat: action => action === 'routine_inbox' ? {json: {routines}} : undefined,
  });

  await page.locator('#routines-button').click();
  const inbox = page.locator('#routines');
  await expect(inbox).toBeVisible();

  // Each routine appears once with its latest summary preview.
  await expect(inbox.locator('.routine-inbox-item')).toHaveCount(2);
  await expect(inbox.getByText('Two urgent customer emails need replies today.')).toBeVisible();
  await expect(inbox.getByText('Calendar has three meetings before noon.')).toBeVisible();
  await expect(inbox.getByText('2 unread')).toBeVisible();

  // Unread tab persists in URL hash and hides already-read Daily Briefing.
  await inbox.getByRole('tab', {name: 'Unread'}).click();
  await expect(page).toHaveURL(/drawer=routines.*section=unread/);
  await expect(inbox.locator('.routine-inbox-item')).toHaveCount(1);
  await expect(inbox.getByText('Inbox Triage')).toBeVisible();

  // Expand earlier runs to compare results inline.
  await inbox.getByRole('button', {name: 'Earlier runs (2)'}).click();
  await expect(inbox.getByText('No urgent emails yesterday.')).toBeVisible();

  // Archive Inbox Triage: moves to Archived without deleting history.
  await inbox.getByRole('button', {name: 'Archive Inbox Triage'}).click();
  await expect(inbox.getByText('No unread routine runs.')).toBeVisible();

  await inbox.getByRole('tab', {name: 'Archived'}).click();
  await expect(page).toHaveURL(/drawer=routines.*section=archived/);
  await expect(inbox.locator('.routine-inbox-item')).toHaveCount(1);
  await expect(inbox.getByText('Inbox Triage')).toBeVisible();

  // Restore brings Inbox Triage back to Inbox.
  await inbox.getByRole('button', {name: 'Restore Inbox Triage'}).click();
  await expect(inbox.getByText(/No archived routine runs/i)).toBeVisible();
  await inbox.getByRole('tab', {name: 'Inbox'}).click();
  await expect(inbox.locator('.routine-inbox-item')).toHaveCount(2);

  expect(mutations.map(m => m.action)).toEqual(['archive', 'unarchive']);
});
