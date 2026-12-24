import {useId} from 'react';

/* Minimal accessible tooltip for secondary explanations kept off the page surface. */
export function InfoTip({text, id}: {text: string; id?: string}) {
  const generatedId = useId();
  const tipId = id ?? generatedId;
  return <span className="info-tip" role="button" tabIndex={0} aria-label="More information" aria-describedby={tipId}
    onClick={event => { event.preventDefault(); event.stopPropagation(); }}>
    <svg className="info-tip-icon" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9"/><path d="M12 16v-4"/><circle cx="12" cy="8" r="0.6" fill="currentColor" stroke="none"/>
    </svg>
    <span className="info-tip-bubble" id={tipId} role="tooltip">{text}</span>
  </span>;
}
