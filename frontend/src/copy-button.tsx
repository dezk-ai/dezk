import {useCallback, useEffect, useRef, useState} from 'react';
import {ControlIcon} from './control-icons';
import {showToast} from './toast';

export interface CopyButtonProps {
  text: string;
  label?: string;
  copiedLabel?: string;
  failedLabel?: string;
  className?: string;
  icon?: boolean;
  iconOnly?: boolean;
  ariaLabel?: string;
}

export function CopyButton({
  text,
  label = 'Copy',
  copiedLabel = 'Copied',
  failedLabel = 'Copy failed',
  className = 'secondary small-button',
  icon = false,
  iconOnly = false,
  ariaLabel,
}: CopyButtonProps) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle');
  const timer = useRef<number | null>(null);

  useEffect(() => () => {
    if (timer.current !== null) window.clearTimeout(timer.current);
  }, []);

  const onCopy = useCallback(async () => {
    if (!text) return;
    if (timer.current !== null) window.clearTimeout(timer.current);
    try {
      await navigator.clipboard.writeText(text);
      setState('copied');
    } catch {
      setState('failed');
      showToast('Could not copy to clipboard.', {tone: 'error', dedupeKey: 'clipboard'});
    }
    timer.current = window.setTimeout(() => setState('idle'), 1800);
  }, [text]);

  const shown = state === 'copied' ? copiedLabel : state === 'failed' ? failedLabel : label;
  const cls = [className, state === 'copied' ? 'is-copied' : ''].filter(Boolean).join(' ');

  return (
    <button
      type="button"
      className={cls}
      aria-label={ariaLabel}
      title={iconOnly ? (state === 'idle' ? (ariaLabel || label) : shown) : undefined}
      onClick={() => void onCopy()}
    >
      {(icon || iconOnly) && (
        <span className="t-icon-swap" aria-hidden="true">
          <span className={'t-icon-layer' + (state !== 'copied' ? ' is-shown' : '')}>
            {iconOnly ? <ControlIcon name="copy"/> : (
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <rect x="9" y="9" width="12" height="12" rx="2.5"/>
                <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>
              </svg>
            )}
          </span>
          <span className={'t-icon-layer' + (state === 'copied' ? ' is-shown' : '')}>
            {iconOnly ? <ControlIcon name="check"/> : (
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round">
                <path d="M20 6L9 17l-5-5"/>
              </svg>
            )}
          </span>
        </span>
      )}
      {iconOnly ? <span className="visually-hidden" aria-live="polite">{state === 'idle' ? '' : shown}</span> : <span>{shown}</span>}
    </button>
  );
}
