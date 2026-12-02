/* The owner (2026-11-03): on a wide screen the chat header stays hidden, so a connection
 * notice shows as a slim line above the composer. It mirrors #chat-status, which the chat
 * controller keeps current, and shows only while the chat is not healthy. */
import {useEffect, useState} from 'react';

export function ConnectionNotice() {
  const [notice, setNotice] = useState<{text: string; tone: string} | null>(null);
  useEffect(() => {
    const status = document.getElementById('chat-status');
    if (!status) return;
    const sync = () => {
      const unhealthy = status.dataset.normal === 'false';
      const next = unhealthy ? {text: (status.textContent || '').trim(), tone: status.dataset.tone || 'busy'} : null;
      // The controller writes the same status again on each retry; only a change renders.
      setNotice(last => last?.text === next?.text && last?.tone === next?.tone ? last : next);
    };
    const observer = new MutationObserver(sync);
    observer.observe(status, {childList: true, characterData: true, subtree: true, attributes: true});
    sync();
    return () => observer.disconnect();
  }, []);
  if (!notice) return null;
  return <span className="chat-notice" data-tone={notice.tone} role="status">{notice.text}</span>;
}
