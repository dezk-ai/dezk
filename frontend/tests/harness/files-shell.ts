/* Shared synthetic runtime VM Files fixtures for files.spec.ts and files-preview.spec.ts. */
import {expect, type Locator, type Page, type Route} from '@playwright/test';
import {bootstrap, vmEntry, vmRevision} from './app-shell';

export type VmFolders = Record<string, ReturnType<typeof vmEntry>[]>;

/** A Files edge that accepts only the current runtime CSRF token, as after a new sign-in. */
export async function signInFiles(page: Page, edge: {token: string; state: string}) {
  const statuses: string[] = [];
  await page.route('**/workspace/files/**', route => {
    const operation = new URL(route.request().url()).pathname.split('/').at(-1)!;
    const token = route.request().headers()['x-csrftoken'];
    if (operation === 'status') statuses.push(token);
    if (token !== edge.token) return route.fulfill({status: 403, contentType: 'text/plain', body: '403: Forbidden'});
    if (operation === 'status') return route.fulfill({json: {state: edge.state, generation: edge.state === 'awake' ? 3 : null, upload: false, manage: false}});
    if (operation === 'list') return route.fulfill({json: {generation: 3, revision: vmRevision, entries: [vmEntry('notes.md')], next: null}});
    return route.fulfill({status: 404, json: {}});
  });
  return statuses;
}

/** Capture `Files:` console logs during a Files test (reason classes only, never paths). */
export function filesConsole(page: Page) {
  const logs: string[] = [];
  page.on('console', message => { if (message.text().startsWith('Files:')) logs.push(message.text()); });
  return logs;
}

/** A synthetic upload route that records each upload and adds it to its folder listing. */
export async function vmUploads(page: Page, folders: VmFolders, fail: (path: string) => boolean = () => false) {
  const uploads: {path: string; data: string}[] = [];
  await page.route('**/workspace/files/upload', async route => {
    expect(route.request().headers()['x-csrftoken']).toBe('runtime-files-csrf');
    expect(route.request().headers()['x-workspace-generation']).toBe('3');
    expect(route.request().headers()['content-type']).toBe('application/octet-stream');
    const path = decodeURIComponent(route.request().headers()['x-workspace-path']);
    const data = route.request().postDataBuffer()!.toString();
    uploads.push({path, data});
    if (fail(path)) return route.fulfill({status: path.endsWith('.exe') ? 415 : 404});
    const folder = path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '';
    folders[folder].push(vmEntry(path.split('/').at(-1)!, 'file', data.length));
    await route.fulfill({json: {generation: 3, size: data.length, sha256: 'a'.repeat(64)}});
  });
  return uploads;
}

export async function chooseFiles(page: Page, explorer: Locator, folder: string, ...files: {name: string; mimeType: string; buffer: Buffer}[]) {
  const chooser = page.waitForEvent('filechooser');
  await explorer.getByRole('button', {name: `Upload files to ~/${folder}`, exact: true}).click();
  await (await chooser).setFiles(files);
}

/** Files dragged from the device: a DataTransfer that holds synthetic files. */
export async function dragFiles(page: Page, target: Locator, files: {name: string; text: string}[], drop = true) {
  const transfer = await page.evaluateHandle(items => {
    const value = new DataTransfer();
    for (const item of items) value.items.add(new File([item.text], item.name, {type: 'text/plain'}));
    return value;
  }, files);
  await target.dispatchEvent('dragenter', {dataTransfer: transfer});
  await target.dispatchEvent('dragover', {dataTransfer: transfer});
  if (drop) await target.dispatchEvent('drop', {dataTransfer: transfer});
}

/** ADR 0188: a synthetic guest for new folders, moves, and the trash. Every change is recorded. */
export async function vmManage(
  page: Page,
  folders: VmFolders,
  fail: (route: string, body: any) => Parameters<Route['fulfill']>[0] | undefined | Promise<Parameters<Route['fulfill']>[0] | undefined> = () => undefined,
) {
  const changes: {route: string; body: any}[] = [];
  const trash: {id: string; path: string; kind: string; items: number; size: number; trashed_ns: number; entry: ReturnType<typeof vmEntry>; tree: VmFolders}[] = [];
  const parent = (path: string) => (path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '');
  const leaf = (path: string) => path.split('/').at(-1)!;
  const find = (path: string) => folders[parent(path)]?.find(entry => entry.name === leaf(path));
  const subtree = (path: string) => Object.fromEntries(Object.entries(folders).filter(([key]) => key === path || key.startsWith(path + '/')));
  const take = (path: string) => {
    const tree = subtree(path);
    for (const key of Object.keys(tree)) delete folders[key];
    folders[parent(path)] = folders[parent(path)].filter(entry => entry.name !== leaf(path));
    return tree;
  };
  const put = (path: string, entry: ReturnType<typeof vmEntry>, tree: VmFolders, from: string) => {
    folders[parent(path)].push({...entry, name: leaf(path)});
    for (const [key, entries] of Object.entries(tree)) folders[path + key.slice(from.length)] = entries;
  };
  let serial = 0;
  await page.route(/\/workspace\/files\/(mkdir|move|trash|trash-list|restore|purge|empty)$/, async route => {
    const name = new URL(route.request().url()).pathname.split('/').at(-1)!;
    const body = route.request().postDataJSON();
    expect(route.request().headers()['x-csrftoken']).toBe('runtime-files-csrf');
    expect(body.generation).toBe(3);
    changes.push({route: name, body});
    const failed = await fail(name, body);
    if (failed) return route.fulfill(failed).catch(() => {});
    const refuse = (error: string) => route.fulfill({status: 422, json: {error}});
    if (name === 'mkdir') {
      if (!folders[parent(body.path)]) return refuse('not-found');
      if (find(body.path)) return refuse('exists');
      folders[parent(body.path)].push(vmEntry(leaf(body.path), 'directory'));
      folders[body.path] = [];
      return route.fulfill({json: {generation: 3}});
    }
    if (name === 'move') {
      const entry = find(body.path);
      if (!entry || !folders[parent(body.destination)]) return refuse('not-found');
      if (find(body.destination)) return refuse('exists');
      put(body.destination, entry, take(body.path), body.path);
      return route.fulfill({json: {generation: 3}});
    }
    if (name === 'trash') {
      const entry = find(body.path);
      if (!entry) return refuse('not-found');
      const tree = take(body.path);
      const id = String(++serial).padStart(32, '0');
      const items = Object.entries(tree).reduce((sum, [, entries]) => sum + entries.length, 0);
      trash.unshift({id, path: body.path, kind: entry.kind, items, size: entry.size, trashed_ns: 1700000000000000000 + serial, entry, tree});
      return route.fulfill({json: {generation: 3, id, items}});
    }
    if (name === 'trash-list') return route.fulfill({json: {generation: 3, more: false,
      entries: trash.map(({id, path, kind, items, size, trashed_ns}) => ({id, path, kind, items, size, trashed_ns}))}});
    if (name === 'restore') {
      const index = trash.findIndex(item => item.id === body.id);
      if (index < 0) return refuse('not-found');
      const item = trash[index];
      if (find(item.path)) return refuse('exists');
      put(item.path, item.entry, item.tree, item.path);
      trash.splice(index, 1);
      return route.fulfill({json: {generation: 3, path: item.path}});
    }
    if (name === 'purge') {
      const index = trash.findIndex(item => item.id === body.id);
      if (index < 0) return refuse('not-found');
      trash.splice(index, 1);
      return route.fulfill({json: {generation: 3, removed: 1, remaining: 0}});
    }
    const removed = trash.splice(0).length;
    return route.fulfill({json: {generation: 3, removed, remaining: 0}});
  });
  return {changes, trash};
}

export const manageFolders = (): VmFolders => ({
  '': [vmEntry('Docs', 'directory'), vmEntry('Reports', 'directory'), vmEntry('a.txt'), vmEntry('notes.md')],
  Docs: [vmEntry('one.txt'), vmEntry('Inner', 'directory')],
  'Docs/Inner': [],
  Reports: [],
});

/** ADR 0188 amendment: Move to Trash asks first unless the member chose "Don't ask again". */
export async function askingFiles(page: Page, {ask = true} = {}) {
  const data = bootstrap();
  data.member.appearance.confirm_trash = ask;
  const saved: boolean[] = [];
  await page.route('**/account/files-preferences', async route => {
    expect(route.request().method()).toBe('POST');
    expect(route.request().headers()['x-csrftoken']).toBe('page-csrf');
    const body = route.request().postDataJSON();
    expect(Object.keys(body)).toEqual(['confirm_trash']);
    saved.push(body.confirm_trash);
    data.member.appearance.confirm_trash = body.confirm_trash;
    return route.fulfill({json: {confirm_trash: body.confirm_trash}});
  });
  return {data, saved};
}

export function timelineFixture() {
  const first = '00000000-0000-4000-8000-0000000000b1';
  const second = '00000000-0000-4000-8000-0000000000b2';
  const v1 = '40000000-0000-4000-8000-0000000000b1';
  const base = Math.floor(Date.now() / 1000) - 600;
  const turns = [
    {message: first, cursor: 1, run: '10000000-0000-4000-8000-0000000000b1', text: 'Question one', chunks: ['Answer one'],
      state: 'completed', outcome: 'completed', started_at: base, finished_at: base + 20, actions: []},
    {message: second, cursor: 2, run: '10000000-0000-4000-8000-0000000000b2', text: 'Write the plan', chunks: ['The plan is ready.'],
      state: 'completed', outcome: 'completed', started_at: base + 60, finished_at: base + 120,
      actions: [{type: 'tool_call', round: 1, name: 'file.show', origin: 'host-observed', text: '{"path":"out/plan.md"}'}],
      shown: [{id: v1, name: 'plan.md', title: 'plan.md', type: 'text/plain', size: 20, path: 'out/plan.md', created: base + 100}]},
  ];
  const chat = (action: string) => {
    if (action === 'history_page') return {json: {turns, next_before: null}};
    if (action === 'shown_versions') return {json: [{...turns[1].shown![0], message: second}]};
    if (action === 'submit') return {json: {}};
    return undefined;
  };
  const files = (page: Page) => page.route('https://app.test/chat/files', route => route.fulfill({contentType: 'application/octet-stream',
    headers: {'X-File-Type': 'text/plain', 'X-File-Name': 'plan.md'}, body: 'step one\nstep two\n'}));
  return {base, chat, files};
}
