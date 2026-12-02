/* The chat header's connection status (#chat-status). The owner (2026-10-22): the healthy
 * state is not shown; the line appears only while the chat is connecting, waiting,
 * reconnecting, unavailable or signed out. The text stays in the role=status region in every
 * state, so a screen reader still hears "Up to date". The chat controller, a room and the
 * admin assistant each write the text; one observer classifies whatever they wrote. */

/** The texts that mean the chat is healthy. Every other text is shown: an unknown text fails visible. */
const HEALTHY = new Set(['', 'Up to date', 'Live']);
// Texts that need the member to act or that end the chat; the rest are transient (connecting, waiting).
const ERROR = /^(Signed out|Unavailable|Chat unavailable)$|not available|no longer|unable|could not|not saved|failed/i;

export type StatusTone = 'normal' | 'busy' | 'error';

export function statusTone(text: string): StatusTone {
  const value = text.trim();
  return HEALTHY.has(value) ? 'normal' : ERROR.test(value) ? 'error' : 'busy';
}

/** Keeps data-normal and data-tone on the status element in step with its text. */
export function watchChatStatus(element: HTMLElement) {
  const mark = () => {
    const tone = statusTone(element.textContent || '');
    if (element.dataset.tone !== tone) element.dataset.tone = tone;
    const normal = String(tone === 'normal');
    if (element.dataset.normal !== normal) element.dataset.normal = normal;
  };
  mark();
  const observer = new MutationObserver(mark);
  observer.observe(element, {childList: true, characterData: true, subtree: true});
  return () => observer.disconnect();
}
