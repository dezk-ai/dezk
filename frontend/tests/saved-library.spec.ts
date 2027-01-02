import {expect, test} from '@playwright/test';
import {bot, conversation, installAppTestAbort, start} from './harness/app-shell';

installAppTestAbort();

test('Saved Library manages collections, filters, unavailable notes, and stale pruning', async ({page}) => {
  await page.setViewportSize({width: 1440, height: 900});
  const now = new Date().toISOString();
  const collections: {id: string; name: string; created_at: string; updated_at: string}[] = [
    {id: '11111111-1111-4111-8111-111111111111', name: 'Q1', created_at: now, updated_at: now},
  ];
  let items: {
    id: string;
    kind: 'chat' | 'message' | 'file' | 'dashboard';
    ref_key: string;
    title: string;
    metadata: Record<string, unknown>;
    collection_id: string | null;
    available: boolean;
    unavailable_reason?: string;
    created_at: string;
    updated_at: string;
  }[] = [
    {
      id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
      kind: 'chat',
      ref_key: `chat:${conversation}`,
      title: 'Weekly plan',
      metadata: {conversation, bot, bot_name: 'Assistant'},
      collection_id: collections[0].id,
      available: true,
      created_at: now,
      updated_at: now,
    },
    {
      id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',
      kind: 'file',
      ref_key: 'file:notes/roadmap.md',
      title: 'roadmap.md',
      metadata: {path: 'notes/roadmap.md'},
      collection_id: null,
      available: true,
      created_at: now,
      updated_at: now,
    },
    {
      id: 'cccccccc-cccc-4ccc-8ccc-cccccccccccc',
      kind: 'dashboard',
      ref_key: 'dashboard:app:dddddddd-dddd-4ddd-8ddd-dddddddddddd',
      title: 'Stopped Metrics',
      metadata: {app_id: 'dddddddd-dddd-4ddd-8ddd-dddddddddddd', dashboard_kind: 'app'},
      collection_id: null,
      available: false,
      unavailable_reason: 'This dashboard is no longer available.',
      created_at: now,
      updated_at: now,
    },
  ];
  let searches = [
    {id: 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee', name: 'Budget notes', query: 'budget', created_at: now, updated_at: now},
  ];
  const pruned: Record<string, unknown>[] = [];
  let savedMessageMeta: Record<string, unknown> | undefined;

  await page.route('https://app.test/account/library', async route => {
    await route.fulfill({json: {collections, items, searches}});
  });
  await page.route('https://app.test/account/library/collections', async route => {
    const body = JSON.parse(route.request().postData() || '{}');
    const created = {id: '22222222-2222-4222-8222-222222222222', name: body.name, created_at: now, updated_at: now};
    collections.push(created);
    await route.fulfill({status: 201, json: {collection: created}});
  });
  await page.route('https://app.test/account/library/collections/*', async route => {
    const id = route.request().url().split('/').pop()!;
    const body = JSON.parse(route.request().postData() || '{}');
    if (body.action === 'delete') {
      const idx = collections.findIndex(c => c.id === id);
      if (idx >= 0) collections.splice(idx, 1);
      items = items.map(item => item.collection_id === id ? {...item, collection_id: null} : item);
      await route.fulfill({json: {deleted: true}});
      return;
    }
    const col = collections.find(c => c.id === id)!;
    col.name = body.name;
    await route.fulfill({json: {collection: col}});
  });
  await page.route('https://app.test/account/library/items', async route => {
    const body = JSON.parse(route.request().postData() || '{}');
    if (body.kind === 'message') savedMessageMeta = body.metadata;
    const created = {
      id: 'ffffffff-ffff-4fff-8fff-ffffffffffff',
      kind: body.kind,
      ref_key: `${body.kind}:${body.metadata?.conversation || ''}${body.metadata?.message ? ':' + body.metadata.message : ''}`,
      title: body.title,
      metadata: body.metadata || {},
      collection_id: body.collection_id ?? null,
      available: true,
      created_at: now,
      updated_at: now,
    };
    items = [created, ...items.filter(item => item.ref_key !== created.ref_key)];
    await route.fulfill({status: 201, json: {item: created}});
  });
  await page.route('https://app.test/account/library/items/*', async route => {
    const id = route.request().url().split('/').pop()!;
    const body = JSON.parse(route.request().postData() || '{}');
    if (body.action === 'delete') {
      items = items.filter(item => item.id !== id);
      await route.fulfill({json: {deleted: true}});
      return;
    }
    items = items.map(item => item.id === id ? {...item, collection_id: body.collection_id ?? null} : item);
    await route.fulfill({json: {item: items.find(item => item.id === id)}});
  });
  await page.route('https://app.test/account/library/searches/*', async route => {
    const id = route.request().url().split('/').pop()!;
    searches = searches.filter(s => s.id !== id);
    await route.fulfill({json: {deleted: true}});
  });
  await page.route('https://app.test/account/library/prune', async route => {
    pruned.push(JSON.parse(route.request().postData() || '{}'));
    await route.fulfill({json: {removed: 1}});
  });

  await start(page);
  // Star and unstar a message from the conversation footer.
  const starMessage = page.locator('#chat-history .star-button').first();
  await expect(starMessage).toBeVisible();
  await expect(starMessage).toHaveAttribute('aria-pressed', 'false');
  await starMessage.click();
  await expect(starMessage).toHaveAttribute('aria-pressed', 'true');
  expect(savedMessageMeta?.bot).toBe(bot);
  await starMessage.click();
  await expect(starMessage).toHaveAttribute('aria-pressed', 'false');

  await page.locator('#library-button').click();
  const library = page.locator('#library');
  await expect(library).toBeVisible();
  await expect(library.getByText('Weekly plan')).toBeVisible();
  await expect(library.getByText('roadmap.md', {exact: true})).toBeVisible();
  await expect(library.getByText('This dashboard is no longer available.')).toBeVisible();
  await expect(library.getByText('Budget notes')).toBeVisible();

  // Tab filter persists in URL hash.
  await library.getByRole('tab', {name: 'Files'}).click();
  await expect(page).toHaveURL(/drawer=library.*section=files/);
  await expect(library.getByText('roadmap.md', {exact: true})).toBeVisible();
  await expect(library.getByText('Weekly plan')).toBeHidden();

  // Back to All, create a collection, then delete Q1 without deleting Weekly plan.
  await library.getByRole('tab', {name: 'All'}).click();
  await library.getByRole('button', {name: 'New collection'}).click();
  await library.getByPlaceholder('Collection name').fill('Archive');
  await library.getByRole('button', {name: 'Create collection'}).click();
  await expect(library.getByRole('button', {name: 'Archive'})).toBeVisible();

  await library.getByRole('button', {name: 'Q1', exact: true}).click();
  await library.getByRole('button', {name: 'Delete collection'}).click();
  await expect(library.getByText(/original files or chats are not deleted/i)).toBeVisible();
  await library.locator('.saved-confirm-delete').getByRole('button', {name: 'Delete collection'}).click();
  await expect(library.getByText('Weekly plan')).toBeVisible();

  // Removing an unavailable dashboard removes only its saved reference.
  await library.getByRole('button', {name: 'Remove Stopped Metrics from Saved'}).click();
  await expect(library.getByText('Stopped Metrics')).toBeHidden();
  expect(pruned).toEqual([]);
});
