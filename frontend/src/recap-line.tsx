/* The "Where was I" bar (ADR 0106 amendment, Proposed): a quiet floating row over the end of the conversation.
 * The list gets the same room at its end (chat-mount.tsx), so the bar moves nothing and the text under it scrolls clear. */
import {useEffect, useId, useRef, useState, type RefObject} from 'react';
import {closeRecap, type Recap, type RecapItem} from './recap';
import {isRunActive} from './run-strip';

const MAX_VISIBLE = 2;

export function RecapLine({recap, open, onClose, barRef}: {
  recap: Recap;
  open: (to: RecapItem['to'], opener: HTMLElement) => void;
  onClose: () => void;
  barRef?: RefObject<HTMLDivElement | null>;
}) {
  const [moreOpen, setMoreOpen] = useState(false);
  const localRef = useRef<HTMLDivElement | null>(null);
  const moreBtnRef = useRef<HTMLButtonElement | null>(null);
  const openedRef = useRef<Set<string>>(new Set());
  const moreId = useId();
  const visible = recap.items.slice(0, MAX_VISIBLE);
  const hidden = recap.items.slice(MAX_VISIBLE);
  const setRef = (node: HTMLDivElement | null) => {
    localRef.current = node;
    if (barRef) barRef.current = node;
  };

  useEffect(() => {
    if (!moreOpen) return;
    const onPointer = (event: PointerEvent) => {
      if (!localRef.current?.contains(event.target as Node)) setMoreOpen(false);
    };
    document.addEventListener('pointerdown', onPointer);
    return () => document.removeEventListener('pointerdown', onPointer);
  }, [moreOpen]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      const target = event.target as HTMLElement | null;
      if (target?.closest('input, textarea, select, [contenteditable], dialog, [role="dialog"], [role="listbox"], [role="menu"], .room-confirm, details[open]')) return;
      if (document.querySelector('dialog[open], .confirm-backdrop, #account-menu')) return;
      if ([...document.querySelectorAll('[role="dialog"][aria-modal="true"]')]
        .some(el => el.isConnected && !el.hasAttribute('hidden') && el.getClientRects().length > 0)) return;
      const runActive = isRunActive();
      const popoverFocused = moreOpen && !!target && !!localRef.current?.contains(target);
      if (moreOpen && (!runActive || popoverFocused)) {
        event.preventDefault();
        setMoreOpen(false);
        moreBtnRef.current?.focus({preventScroll: true});
        return;
      }
      if (runActive) return;
      event.preventDefault();
      closeRecap();
      onClose();
    };
    // Document bubble runs after app drawer Escape handlers and before run-strip's window Escape handler.
    // While a run is active, only swallow Escape to close the focused "+N more" popover; otherwise let run-strip stop it.
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [moreOpen, onClose]);

  useEffect(() => {
    if (hidden.length === 0 && moreOpen) setMoreOpen(false);
  }, [hidden.length, moreOpen]);

  function openItem(item: RecapItem, opener: HTMLElement) {
    setMoreOpen(false);
    open(item.to, opener);
    if (item.kind === 'waits') {
      openedRef.current.add(item.key);
      if (recap.items.every(entry => entry.kind !== 'waits' || openedRef.current.has(entry.key))) {
        closeRecap();
      }
    }
  }

  return <div ref={setRef} className="chat-recap" role="group" aria-label="Catch-up">
    <div className="chat-recap-body">
      <span className="chat-recap-lead">{recap.lead}</span>
      {recap.items.length > 0 && <div className="chat-recap-items">
        {visible.map(item => <button key={item.key} type="button" className={'chat-recap-item ' + item.kind}
          title={item.detail || item.text} onClick={event => openItem(item, event.currentTarget)}>
          <span className="chat-recap-item-text"><bdi>{item.text}</bdi></span>
        </button>)}
        {hidden.length > 0 && <button ref={moreBtnRef} type="button" className="chat-recap-more"
          aria-expanded={moreOpen} aria-haspopup="true" aria-controls={moreOpen ? moreId : undefined}
          onClick={() => setMoreOpen(prev => !prev)}>
          +{hidden.length} more
        </button>}
      </div>}
    </div>
    <button type="button" className="icon chat-recap-close" aria-label="Dismiss" title="Dismiss"
      onClick={() => { closeRecap(); onClose(); }}>
      <svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden="true" focusable="false">
        <path d="M2.5 2.5l7 7M9.5 2.5l-7 7"/>
      </svg>
    </button>
    {moreOpen && hidden.length > 0 && <div id={moreId} className="chat-recap-popover" role="region" aria-label="More updates">
      {hidden.map(item => <button key={item.key} type="button" className={'chat-recap-popover-item ' + item.kind}
        title={item.detail || item.text} onClick={event => openItem(item, event.currentTarget)}>
        <span className="chat-recap-item-text"><bdi>{item.text}</bdi></span>
      </button>)}
    </div>}
  </div>;
}
