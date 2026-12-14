/* ADR 0178: pane numbering state and the open-beside event. Kept in a leaf module so
 * chat cards, source cards, skills, and apps can open panes or read file pane numbers
 * without importing the pane host (panes.tsx). */
import {useEffect, useState} from 'react';
import type {PaneSpec} from './pane-spec';

/* Console v2: file panes are numbered 1, 2, 3 in page order, and a file card in the
 * chat shows the number of the pane that has its file. */
export type Numbered = {number: number; path?: string; message?: string; file?: string};
let numbered: Numbered[] = [];
const numberListeners = new Set<() => void>();
export function publishNumbers(next: Numbered[]) {
  if (JSON.stringify(next) === JSON.stringify(numbered)) return;
  numbered = next;
  numberListeners.forEach(listener => listener());
}
export function filePaneNumbers(panes: PaneSpec[]) {
  let number = 0;
  return panes.map(pane => ['file', 'version', 'attachment'].includes(pane.kind) ? ++number : 0);
}
/** The numbered file panes of this page. */
export function usePaneNumbers() {
  const [value, setValue] = useState(numbered);
  useEffect(() => {
    const listener = () => setValue(numbered);
    numberListeners.add(listener); listener();
    return () => { numberListeners.delete(listener); };
  }, []);
  return value;
}
/** The number of the file pane that shows this file, or 0. */
export function usePaneNumber(path: string | undefined, message: string, file: string) {
  const value = usePaneNumbers();
  return value.find(item => path ? item.path === path : item.message === message && item.file === file)?.number
    ?? value.find(item => item.message === message && item.file === file)?.number ?? 0;
}

/** Open a file or a turn's steps in a pane beside the chat (ADR 0178 "Open beside"). With `replacing`, it
 * takes the place of an open pane that the test names: a room's next view replaces its last one. */
export function openBeside(pane: PaneSpec, replacing?: (open: PaneSpec) => boolean) {
  // The detail stays the pane, which other listeners read; the test rides on the event.
  window.dispatchEvent(Object.assign(new CustomEvent('platform-open-beside', {detail: pane}), {replacing}));
}
