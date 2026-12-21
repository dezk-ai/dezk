/* Desktop guest clipboard bridge and toolbar controls. */
import {useSyncExternalStore} from 'react';
import type {DesktopClipboardHandle, DesktopPage} from './types';

export type DesktopClipboardSnapshot = {
  visible: boolean;
  canCopy: boolean;
  status: string;
  copy: () => void;
  paste: () => void;
  terminal: () => void;
};

const noop = () => {};
let clipboardSnapshot: DesktopClipboardSnapshot = {
  visible: false,
  canCopy: false,
  status: '',
  copy: noop,
  paste: noop,
  terminal: noop,
};
const clipboardListeners = new Set<() => void>();
const subscribeClipboard = (listener: () => void) => {
  clipboardListeners.add(listener);
  return () => { clipboardListeners.delete(listener); };
};
function updateClipboardSnapshot(patch: Partial<DesktopClipboardSnapshot>) {
  clipboardSnapshot = {...clipboardSnapshot, ...patch};
  for (const listener of clipboardListeners) listener();
}
export function useDesktopClipboard() {
  return useSyncExternalStore(subscribeClipboard, () => clipboardSnapshot, () => clipboardSnapshot);
}

export type ClipboardSessionAccess = {
  getChannel: () => MessagePort | null;
  getEpoch: () => number;
  isWatching: () => boolean;
  isClosing: () => boolean;
  note: (message: string) => void;
};

export function createDesktopClipboard(
  page: DesktopPage,
  access: ClipboardSessionAccess,
): DesktopClipboardHandle {
  const clipboardControls = page.clipboard?.controls || null;
  const copyButton = page.clipboard?.copy || null;
  const pasteButton = page.clipboard?.paste || null;
  const terminalPasteButton = page.clipboard?.terminal || null;
  const clipboardStatus = page.clipboard?.status || null;
  let clipboardNoticeTimer: ReturnType<typeof setTimeout> | undefined;
  let guestClipboard: string | null = null;

  function notice(message: string) {
    access.note(message);
    clearTimeout(clipboardNoticeTimer);
    if (clipboardStatus) {
      clipboardStatus.textContent = message;
      clipboardStatus.hidden = false;
    }
    updateClipboardSnapshot({status: message});
    clipboardNoticeTimer = setTimeout(() => {
      if (clipboardStatus) {
        clipboardStatus.hidden = true;
        clipboardStatus.textContent = '';
      }
      updateClipboardSnapshot({status: ''});
    }, 7000);
  }

  function pasteText(value: string, mode: 'application' | 'terminal' = 'application') {
    const channel = access.getChannel();
    if (!channel || access.isWatching() || access.isClosing()) return;
    // The computer takes the text as UTF-8, so the limit is 64 KiB of UTF-8 bytes, for any letters.
    if (value.length > 65536 || new TextEncoder().encode(value).length > 65536) {
      notice('Paste supports up to 64 KiB of text.');
      return;
    }
    channel.postMessage({type: 'paste', text: value, mode});
    notice(mode === 'terminal' ? 'Pasted text into the terminal.' : 'Pasted text into the computer.');
  }

  async function copyClipboard() {
    if (!access.getChannel() || access.isWatching() || guestClipboard === null || !navigator.clipboard?.writeText) return;
    try {
      await navigator.clipboard.writeText(guestClipboard);
      notice('Copied text from the computer.');
    } catch (_) {
      notice('Browser clipboard access was denied. Allow clipboard access and try again.');
    }
  }

  copyButton?.addEventListener('click', () => void copyClipboard());

  async function pasteClipboard(mode: 'application' | 'terminal') {
    if (!access.getChannel() || access.isWatching()) return;
    if (!navigator.clipboard?.readText) {
      notice('Device clipboard access is unavailable. Use a browser that supports clipboard access. Paste keys use the computer clipboard in applications and the native selection in the terminal.');
      return;
    }
    const port = access.getChannel(), attempt = access.getEpoch();
    try {
      const value = await navigator.clipboard.readText();
      if (access.getChannel() !== port || access.getEpoch() !== attempt || access.isWatching() || access.isClosing()) return;
      pasteText(value, mode);
    } catch (_) {
      notice('Browser clipboard access was denied. Allow clipboard access and try the paste button again. Paste keys use the computer clipboard in applications and the native selection in the terminal.');
    }
  }

  pasteButton?.addEventListener('click', () => void pasteClipboard('application'));
  terminalPasteButton?.addEventListener('click', () => void pasteClipboard('terminal'));
  updateClipboardSnapshot({
    visible: false,
    canCopy: false,
    status: '',
    copy: () => void copyClipboard(),
    paste: () => void pasteClipboard('application'),
    terminal: () => void pasteClipboard('terminal'),
  });

  return {
    notice,
    onGuestClipboard(text: string) {
      guestClipboard = text;
      if (copyButton) copyButton.disabled = false;
      updateClipboardSnapshot({canCopy: true});
    },
    show() {
      if (clipboardControls) clipboardControls.hidden = false;
      updateClipboardSnapshot({visible: true});
    },
    reset() {
      guestClipboard = null;
      clearTimeout(clipboardNoticeTimer);
      if (clipboardStatus) { clipboardStatus.hidden = true; clipboardStatus.textContent = ''; }
      if (copyButton) copyButton.disabled = true;
      if (clipboardControls) clipboardControls.hidden = true;
      updateClipboardSnapshot({visible: false, canCopy: false, status: ''});
    },
  };
}
