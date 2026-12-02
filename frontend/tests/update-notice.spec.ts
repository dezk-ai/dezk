import {test, expect} from '@playwright/test';
import {loadedBundle, releaseChanged} from '../src/update-notice';

// docs/editions.md: the notice of a new web release is open. An extension gives the notice of an installed app.
test('a page notices only a different web release than the one it loaded', () => {
  const loaded = loadedBundle(['https://site/web-assets/r/other.js', 'https://site/chat-assets/chat-AbC123.js']);
  expect(loaded).toBe('chat-AbC123.js');
  expect(releaseChanged(loaded, 'chat-AbC123.js')).toBe(false);
  expect(releaseChanged(loaded, 'chat-Zy9876.js')).toBe(true);
  expect(releaseChanged(loaded, '')).toBe(false);
  expect(releaseChanged(loaded, '<script>')).toBe(false);
  expect(releaseChanged('', 'chat-Zy9876.js')).toBe(false);
});
