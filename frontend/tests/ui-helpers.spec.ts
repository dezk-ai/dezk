import {test, expect} from '@playwright/test';
import {ACCENTS, assignAccents, homeAccent} from '../src/bot-accents';
import {clockLabel} from '../src/run-usage';
import {statusTone} from '../src/chat-status';

const ACCENT_BOTS = [
  {id: '6b0f2c1e-8d4a-4f6e-9c3b-2a7d5e1f0a93', name: 'Assistant', default: true},
  {id: 'c47e9a12-5b3d-4c8f-a1e6-0d2f7b9c4e58', name: 'Chief of Staff', icon: 'briefcase'},
  {id: '1f8d3b6a-9e2c-4a7d-b5f0-6c4e8a2d1b37', name: 'Research Analyst', icon: 'chart'},
  {id: 'e2a5c8f1-3d6b-4e9a-8c2f-5b1d7a4e9c06', name: 'Finance Watch', icon: 'bank'},
];

test('#224: the accent follows the bot id only, and up to five bots of one list never share one', () => {
  const ids = ACCENT_BOTS.map(bot => bot.id);
  expect(assignAccents(ids)).toEqual(assignAccents([...ids]));
  expect(new Set(assignAccents(ids).values()).size).toBe(ids.length);
  // The same ids give the same accents, whatever the names; a name is never an input.
  const five = [...ids, '0d6e4b2a-7c1f-4e8d-a3b5-9f2c6e1d8a40'];
  expect(new Set(assignAccents(five).values()).size).toBe(ACCENTS.length);
  // The first bot always keeps its home accent; a later bot keeps its accent when an even later bot joins.
  expect(assignAccents(ids).get(ids[0])).toBe(ACCENTS[homeAccent(ids[0])]);
  for (const id of ids) expect(assignAccents(five).get(id)).toBe(assignAccents(ids).get(id));
});

test('the run line\'s clock reads minutes and seconds, and hours past an hour', () => {
  expect([0, 42, 102, 725, 3600, 3753].map(clockLabel)).toEqual(['0:00', '0:42', '1:42', '12:05', '1:00:00', '1:02:33']);
});

test('the chat status hides only its healthy texts', () => {
  const tones = (texts: string[]) => texts.map(statusTone);
  expect(tones(['Up to date', 'Live', ''])).toEqual(['normal', 'normal', 'normal']);
  const busy = ['Connecting to your conversations…', 'Still waiting for chat access…', 'Waiting for chat access…', 'Opening your saved conversation…',
    'Waiting for a free connection…', 'Connection interrupted. Reconnecting…', 'Message saved. Reconnecting to history…', 'Uploading notes.txt…', 'Opening…'];
  expect(tones(busy)).toEqual(busy.map(() => 'busy'));
  const error = ['Signed out', 'Unavailable', 'Chat unavailable', 'Chat access is not available for this sign-in.', 'You are no longer in this room.',
    'This room is not available to you.', 'Unable to open the room.'];
  expect(tones(error)).toEqual(error.map(() => 'error'));
  // A text nobody classified is shown, never hidden.
  expect(statusTone('Something new')).toBe('busy');
});
