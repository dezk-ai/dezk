import {test, expect} from '@playwright/test';

import {PageHistory} from '../src/history';

import {formatRoute, parseRoute} from '../src/route';

import {register} from '../src/slots';

import {turn} from './harness/chat-shell';

test('reconnect fills a gap and retries do not duplicate turns', async () => {
  const requests: number[] = [];
  const history = new PageHistory(async before => {
    requests.push(before!);
    return {turns: [turn(before! - 2), turn(before! - 1)], next_before: before! - 2};
  });
  await history.snapshot({turns: [turn(1), turn(2)], next_before: null});
  await history.snapshot({turns: [turn(7), turn(8)], next_before: 7});
  expect(history.turns.map(t => t.cursor)).toEqual([1, 2, 3, 4, 5, 6, 7, 8]);
  expect(requests).toEqual([7, 5, 3]);
  await history.snapshot({turns: [turn(7), {...turn(8), chunks: ['Updated']}], next_before: 7});
  expect(history.turns).toHaveLength(8);
  expect(history.turns.at(-1)!.chunks).toEqual(['Updated']);
});

test('older reads are single flight and malformed continuation fails without changing history', async () => {
  let calls = 0;
  const history = new PageHistory(async () => { calls++; return {turns: [turn(1)], next_before: 3}; });
  await history.snapshot({turns: [turn(3)], next_before: 3});
  const first = history.older(), second = history.older();
  expect(first).toBe(second);
  await expect(first).rejects.toThrow('cursor did not advance');
  expect(calls).toBe(1); expect(history.turns).toHaveLength(1);
});


test('initially empty history retains an older-page cursor after a long disconnect', async () => {
  const history = new PageHistory(async () => ({turns: [turn(1)], next_before: null}));
  await history.snapshot({turns: [], next_before: null});
  await history.snapshot({turns: [turn(50)], next_before: 50});
  expect(history.before).toBe(50);
  await history.older();
  expect(history.turns.map(t => t.cursor)).toEqual([1, 50]);
});


test('hash routes keep conversation links and open only known drawers and tabs', () => {
  const id = '00000000-0000-4000-8000-000000000001';
  expect(parseRoute('#conversation=' + id)).toEqual({conversation: id, drawer: null, tab: null, room: null, section: null, panes: [], popout: false});
  expect(parseRoute('#conversation=' + id + '&drawer=settings&tab=groups')).toEqual({conversation: id, drawer: 'settings', tab: 'groups', room: null, section: null, panes: [], popout: false});
  expect(parseRoute('#conversation=not-a-uuid&drawer=admin&tab=secrets&room=x')).toEqual({conversation: null, drawer: null, tab: null, room: null, section: null, panes: [], popout: false});
  expect(parseRoute('')).toEqual({conversation: null, drawer: null, tab: null, room: null, section: null, panes: [], popout: false});
  const edit='#drawer=settings&tab=connectors&edit_connector=gitlab_mcp';
  expect(formatRoute(parseRoute(edit))).toBe(edit.slice(1));
  expect(parseRoute('#drawer=settings&tab=connectors&edit_connector=../foreign').editConnector).toBeUndefined();
  expect(parseRoute('#drawer=settings&tab=network&edit_connector=docs').editConnector).toBeUndefined();
  expect(parseRoute('#conversation=' + id + '&room=' + id).room).toBe(id);
  expect(formatRoute({conversation: id, room: id})).toBe('conversation=' + id + '&room=' + id);
  expect(formatRoute({conversation: id, drawer: 'activity'})).toBe('conversation=' + id + '&drawer=activity');
  // docs/editions.md: a Company page, an Admin tab or an old drawer name of an extension is a known name only when the
  // extension registers its entry. The open edition registers none, so such a name opens nothing.
  expect(formatRoute({conversation: id, drawer: 'reports'})).toBe('conversation=' + id);
  expect(parseRoute('#drawer=settings&tab=metrics')).toMatchObject({drawer: 'settings', tab: null});
  expect(parseRoute('#drawer=gadgets').drawer).toBe(null);
  register([{slot: 'shell.drawer', id: 'reports'}, {slot: 'settings.tab', id: 'metrics'},
    {slot: 'account.page', id: 'tools', data: {drawers: ['gadgets']}}]);
  expect(formatRoute({conversation: id, drawer: 'reports'})).toBe('conversation=' + id + '&drawer=reports');
  expect(parseRoute('#drawer=settings&tab=metrics').tab).toBe('metrics');
  expect(parseRoute('#drawer=gadgets').drawer).toBe('gadgets');
  expect(formatRoute({drawer: 'admin' as any, tab: 'people'})).toBe('tab=people');
  expect(parseRoute('#drawer=settings&tab=security&section=sign-in').section).toBe('sign-in');
  expect(parseRoute('#section=Sign%20in').section).toBe(null);
  expect(formatRoute({drawer: 'settings', tab: 'security', section: 'retention'})).toBe('drawer=settings&tab=security&section=retention');
});
