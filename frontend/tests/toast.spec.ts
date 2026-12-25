import {expect, test} from '@playwright/test';
import {clearToasts, dismissToast, getToasts, showToast} from '../src/toast';

test('toast store handles tones, dedupeKey, identical text, max-3 cap, and dismiss', () => {
  clearToasts();
  expect(getToasts()).toHaveLength(0);
  expect(showToast('   ')).toBe(0);

  const id1 = showToast('TTS failed', {tone: 'error', durationMs: 0, dedupeKey: 'tts'});
  expect(getToasts()).toHaveLength(1);
  expect(getToasts()[0]).toMatchObject({id: id1, text: 'TTS failed', tone: 'error', dedupeKey: 'tts', announce: true});

  // Same dedupeKey replaces in-place instead of duplicating.
  const id2 = showToast('TTS returned 503', {tone: 'error', durationMs: 0, dedupeKey: 'tts', announce: false});
  expect(getToasts()).toHaveLength(1);
  expect(getToasts()[0]).toMatchObject({id: id2, text: 'TTS returned 503', tone: 'error', announce: false});

  // Identical tone + text deduplicates without a dedupeKey.
  showToast('Network blip', {tone: 'warn', durationMs: 0});
  showToast('Network blip', {tone: 'warn', durationMs: 0});
  expect(getToasts()).toHaveLength(2);

  // Max-3 cap evicts oldest toast.
  showToast('Conversation reset', {tone: 'info', durationMs: 0});
  const idLast = showToast('Clipboard denied', {tone: 'error', durationMs: 0});
  expect(getToasts()).toHaveLength(3);
  expect(getToasts().map(t => t.text)).toEqual(['Network blip', 'Conversation reset', 'Clipboard denied']);

  dismissToast(idLast);
  expect(getToasts()).toHaveLength(2);

  clearToasts();
  expect(getToasts()).toHaveLength(0);
});
