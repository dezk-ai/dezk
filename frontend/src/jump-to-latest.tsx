import type {CSSProperties} from 'react';

/* Circular Jump-to-latest arrow button shared by agent chat and rooms. */
export function JumpToLatestButton({onClick, style}: {onClick: () => void; style?: CSSProperties}) {
  return <button className="history-latest" type="button" style={style}
    aria-label="Jump to latest" title="Jump to latest" onClick={onClick}>
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <path d="M12 5v14M5 12l7 7 7-7"/>
    </svg>
  </button>;
}
