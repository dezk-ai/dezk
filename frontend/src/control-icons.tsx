/* The owner (2026-11-12): pane controls are small icons; each button keeps its words as its name and tooltip. */
export type ControlIconName = 'pause' | 'play' | 'stop' | 'reload' | 'share' | 'popout' | 'print' | 'link' | 'download' | 'spinner' | 'preview' | 'hide' | 'beside' | 'more' | 'copy' | 'check' | 'listen' | 'info';

const STROKE = {fill: 'none', stroke: 'currentColor', strokeWidth: 1.5, strokeLinecap: 'round' as const, strokeLinejoin: 'round' as const};

export function ControlIcon({name}: {name: ControlIconName}) {
  return <svg className="control-icon" width="14" height="14" viewBox="0 0 16 16" aria-hidden="true" focusable="false">
    {name === 'pause' && <path d="M4 3h3v10H4zM9 3h3v10H9z" fill="currentColor"/>}
    {name === 'play' && <path d="M5 2.5l8.5 5.5L5 13.5z" fill="currentColor"/>}
    {name === 'stop' && <path d="M3.5 3.5h9v9h-9z" fill="currentColor"/>}
    {name === 'reload' && <path d="M13 8a5 5 0 1 1-1.46-3.54M13 2.5v3h-3" {...STROKE}/>}
    {name === 'share' && <><path d="M5.5 7l5-2.5M5.5 9l5 2.5" {...STROKE}/>
      <circle cx="4" cy="8" r="1.75" fill="currentColor"/><circle cx="12" cy="4" r="1.75" fill="currentColor"/>
      <circle cx="12" cy="12" r="1.75" fill="currentColor"/></>}
    {name === 'print' && <path d="M4.5 6V2.5h7V6M4.5 11.5h-2v-5.5h11v5.5h-2M4.5 9.5h7v4h-7z" {...STROKE}/>}
    {name === 'popout' && <path d="M9.5 2.5h4v4M13.5 2.5L8 8M11.5 9.5v4h-9v-9h4" {...STROKE}/>}
    {name === 'link' && <path d="M7 9a2.5 2.5 0 0 0 3.5 0l2.5-2.5a2.5 2.5 0 0 0-3.5-3.5L8.5 4M9 7a2.5 2.5 0 0 0-3.5 0L3 9.5a2.5 2.5 0 0 0 3.5 3.5l1-1" {...STROKE}/>}
    {name === 'download' && <path d="M8 2.5v8M5 7.5l3 3 3-3M2.5 11.5v2h11v-2" {...STROKE}/>}
    {name === 'spinner' && <circle cx="8" cy="8" r="5" strokeDasharray="22 10" {...STROKE}/>}
    {name === 'preview' && <><path d="M1.75 8s2.25-4 6.25-4 6.25 4 6.25 4-2.25 4-6.25 4-6.25-4-6.25-4z" {...STROKE}/><circle cx="8" cy="8" r="1.75" {...STROKE}/></>}
    {name === 'hide' && <><path d="M2 2l12 12M6.7 6.7a1.75 1.75 0 0 0 2.6 2.6M4.3 4.8C2.7 6 1.75 8 1.75 8s2.25 4 6.25 4c1.3 0 2.5-.4 3.5-1M6.6 4.2A6.5 6.5 0 0 1 8 4c4 0 6.25 4 6.25 4a11 11 0 0 1-1.6 2.1" {...STROKE}/></>}
    {name === 'beside' && <><rect x="2" y="2.5" width="12" height="11" rx="1.5" {...STROKE}/><path d="M9.5 2.5v11" {...STROKE}/></>}
    {name === 'more' && <><circle cx="3.5" cy="8" r="1.25" fill="currentColor"/><circle cx="8" cy="8" r="1.25" fill="currentColor"/><circle cx="12.5" cy="8" r="1.25" fill="currentColor"/></>}
    {name === 'copy' && <><rect x="5.5" y="5.5" width="8" height="8" rx="1.5" {...STROKE}/><path d="M10.5 5.5V4a1.5 1.5 0 0 0-1.5-1.5H4A1.5 1.5 0 0 0 2.5 4v5A1.5 1.5 0 0 0 4 10.5h1.5" {...STROKE}/></>}
    {name === 'check' && <path d="M3 8.5l3.2 3.2L13 4.5" strokeWidth={2} fill="none" stroke="currentColor" strokeLinecap="round" strokeLinejoin="round"/>}
    {name === 'listen' && <><path d="M2.5 6h2.7l3.3-2.8v9.6L5.2 10H2.5z" {...STROKE}/><path d="M11.2 5.6a3.4 3.4 0 0 1 0 4.8M13.2 3.8a6 6 0 0 1 0 8.4" {...STROKE}/></>}
    {name === 'info' && <><circle cx="8" cy="8" r="5.5" {...STROKE}/><path d="M8 7.5v3.5M8 5.2v.1" {...STROKE}/></>}
  </svg>;
}
