import {test, expect} from '@playwright/test';
import {artifactState, changedLines, comparisonLines, formatPane, isArtifact, paneRoom, parsePane} from '../src/pane-spec';
import {formatRoute, parseRoute} from '../src/route';
import {around, timelineOf, turnsAt} from '../src/moment';

const message = '10000000-0000-4000-8000-000000000001';
const file = '40000000-0000-4000-8000-000000000001';

test('pane specs are a closed shape that round-trips through the page address', () => {
  for (const value of ['empty', 'steps', `steps:${message}`, `version:${message}:${file}`, 'file:out/plan.md',
                       `file:out/plan.md@${message}:${file}`, 'file:notes@home.md', 'skill:platform:competitor-watch', 'skill:personal']) {
    expect(formatPane(parsePane(value)!)).toBe(value);
  }
  expect(parsePane('file:notes@home.md')).toEqual({kind: 'file', path: 'notes@home.md'});
  for (const value of ['file:/etc/passwd', 'file:', 'steps:x', `version:${message}`, 'screen', 'file:a\u0000b', 'skill:hub:x', 'skill:company:../x'])
    expect(parsePane(value)).toBeNull();
  const route = parseRoute(`#conversation=${message}&pane=file%3Aout%2Fplan.md&pane=steps&pane=nonsense`);
  expect(route.panes).toEqual(['file:out/plan.md', 'steps']);
  expect(formatRoute(route)).toBe(`conversation=${message}&pane=file%3Aout%2Fplan.md&pane=steps`);
  expect(parseRoute('#' + Array(6).fill('pane=empty').join('&')).panes).toHaveLength(4);
});

test('beside the chat: two panes, three at 2560 px, one on a tablet, none on a phone; a live first artifact opens one', () => {
  expect([paneRoom(2560), paneRoom(1440), paneRoom(1000), paneRoom(390)]).toEqual([3, 2, 1, 0]);
  // ADR 0280: audio and video stay inline; the pane opens for the first loaded version of a path shown after the page loaded.
  expect(['application/pdf', 'text/markdown', 'image/png', 'video/mp4', 'audio/mpeg'].map(isArtifact)).toEqual([true, true, true, false, false]);
  const doc = (created: number) => ({path: 'out/plan.md', created, type: 'text/markdown'});
  expect(artifactState(doc(110), [110], 100, 1440)).toEqual({version: 1, open: true});
  expect(artifactState(doc(120), [110, 120], 100, 1440)).toEqual({version: 2, open: false});
  expect(artifactState(doc(90), [90], 100, 1440)).toEqual({version: 1, open: false});
  expect(artifactState(doc(110), [110], 100, 390)).toEqual({version: 1, open: false});
  expect(artifactState({...doc(110), type: 'video/mp4'}, [110], 100, 1440).open).toBe(false);
  expect(artifactState({created: 110, type: 'text/markdown'}, [], 100, 1440)).toEqual({version: 0, open: false});
});

test('new and changed lines are marked against the previous version', () => {
  expect([...changedLines('a\nb\nc', 'a\nB\nc\nd')]).toEqual([1, 3]);
  expect([...changedLines('same', 'same')]).toEqual([]);
  expect([...changedLines('', 'x\ny')]).toEqual([0, 1]);
});

test('room and activity panes are closed specs too', () => {
  const room = '50000000-0000-4000-8000-000000000001';
  expect(formatPane(parsePane('room:' + room)!)).toBe('room:' + room);
  expect(formatPane(parsePane('activity')!)).toBe('activity');
  expect(parsePane('room:not-a-room')).toBeNull();
  const app = '60000000-0000-4000-8000-000000000001';
  expect(parsePane('app:' + app)).toEqual({kind: 'app', app});
  expect(parsePane('app:https://example.com/')).toBeNull();
  expect(parseRoute(`#pane=app%3A${app}`).panes).toEqual(['app:' + app]);
  expect(parseRoute(`#pane=room%3A${room}&pane=activity`).panes).toEqual(['room:' + room, 'activity']);
});

test('the timeline moment is a closed key of the page address', () => {
  expect(parseRoute(`#conversation=${message}&at=1800000000.25`).at).toBe(1800000000.25);
  for (const value of ['now', '-1', '18000', '1800000000.1234', '0x6b49d200', '1e9', ''])
    expect(parseRoute(`#at=${value}`).at ?? null).toBeNull();
  expect(formatRoute({conversation: message, at: 1800000000.25})).toBe(`conversation=${message}&at=1800000000.25`);
  expect(formatRoute({conversation: message, at: null})).toBe(`conversation=${message}`);
});

test('the conversation at a moment holds the turns asked by then and the files shown by then', () => {
  const v1 = '40000000-0000-4000-8000-000000000002';
  const turns = [
    {message: 'a', cursor: 1, text: 'One', started_at: 100, finished_at: 120, state: 'completed', actions: []},
    {message: 'b', cursor: 2, text: 'Two', started_at: 200, finished_at: 260, state: 'completed',
      actions: [{round: 1, name: 'file.show'}, {round: 2, name: 'shell.run'}],
      shown: [{id: v1, name: 'plan.md', path: 'out/plan.md', created: 230}]},
    {message: 'c', cursor: 3, text: 'Three', state: 'queued'},
  ];
  const line = timelineOf(turns, 300);
  expect(line.start).toBe(100);
  expect(line.bars.map(bar => [bar.start, bar.end, bar.open])).toEqual([[100, 120, false], [200, 260, false], [300, 300, true]]);
  expect(line.files).toEqual([{strip: 'out/plan.md', marks: [expect.objectContaining({at: 230, kind: 'version'})]}]);
  expect(line.steps.map(step => step.at)).toEqual([220, 240]);
  expect(turnsAt(turns, 150, 300).turns.map(turn => turn.message)).toEqual(['a']);
  const during = turnsAt(turns, 210, 300);
  expect(during.turns.map(turn => turn.message)).toEqual(['a', 'b']);
  expect([...during.open]).toEqual(['b']);
  expect((during.turns[1] as any).shown).toEqual([]);
  expect((turnsAt(turns, 240, 300).turns[1] as any).shown).toHaveLength(1);
  expect(turnsAt(turns, null).turns).toBe(turns);
  expect(around(line.marks, 225).current?.label).toBe('Step 1 · file.show');
  expect(around(line.marks, null).next).toBeNull();
});


test('one comparison alignment preserves both files with moved and repeated lines', () => {
  const values = ['', 'A', 'B', 'A\nB', 'B\nA', 'A\nA\nB', 'A\nB\nA', 'A\n\nB\n'];
  for (const before of values) for (const after of values) {
    const rows = comparisonLines(before, after);
    expect(rows.filter(row => row.kind !== 'added').map(row => row.text).join('\n')).toBe(before);
    expect(rows.filter(row => row.kind !== 'removed').map(row => row.text).join('\n')).toBe(after);
  }
  expect(comparisonLines('A\nB', 'B\nA')).toEqual([
    {kind: 'removed', text: 'A'}, {kind: 'same', text: 'B'}, {kind: 'added', text: 'A'}]);
  expect([...changedLines('A\nB', 'B\nA')]).toEqual([1]);
});

test('the large comparison fallback preserves both files without a quadratic table', () => {
  const before = Array.from({length: 2001}, (_, i) => `line ${i}`).join('\n');
  const after = before.split('\n').reverse().join('\n') + '\nextra';
  const rows = comparisonLines(before, after);
  expect(rows.filter(row => row.kind !== 'added').map(row => row.text).join('\n')).toBe(before);
  expect(rows.filter(row => row.kind !== 'removed').map(row => row.text).join('\n')).toBe(after);
  expect(rows).toHaveLength(4002);
});

test('attachment pane routes require exact message and file identifiers', () => {
  const spec = `attachment:${message}:${file}`;
  expect(formatPane(parsePane(spec)!)).toBe(spec);
  expect(parseRoute('#pane=' + encodeURIComponent(spec)).panes).toEqual([spec]);
  for (const value of [spec + ':extra', 'attachment:missing:' + file, 'attachment:' + message]) expect(parsePane(value)).toBeNull();
});
