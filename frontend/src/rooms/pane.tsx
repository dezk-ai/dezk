/* Room panel pane chrome and icons. */
import type {ReactNode} from 'react';
import type {Accent} from '../bot-accents';
import {NAV_ICONS} from '../nav-icons';

export const PANE_ICONS = {
  instructions: 'M5 2.5h10v15H5z M7.5 6.5h5 M7.5 10h5 M7.5 13.5h3',
  agents: NAV_ICONS.bots, people: NAV_ICONS.people, routines: NAV_ICONS.routines,
  reviews: 'M10 2.5l6 2.5v4.5c0 4-2.75 6.75-6 8c-3.25-1.25-6-4-6-8V5z M7.5 10l2 2 3.5-4',
  folder: 'M2.5 5h5l1.5 2h8.5v9.5h-15z',
  views: 'M3 3h6v6H3z M11 3h6v6h-6z M3 11h6v6H3z M11 11h6v6h-6z',
} as const;

export type PaneIconName = keyof typeof PANE_ICONS;

export const PANE_TONES: Record<PaneIconName, Accent> = {
  instructions: 'olive', agents: 'indigo', people: 'green', folder: 'olive', views: 'indigo',
  routines: 'violet', reviews: 'rose',
};

/** The icon of a pane that an extension adds to the room panel (`room.header`): its path and its tone. */
export type PaneIconDrawn = {path: string; tone: Accent};

export const paneIcon = (icon: PaneIconName | PaneIconDrawn): PaneIconDrawn =>
  typeof icon === 'string' ? {path: PANE_ICONS[icon], tone: PANE_TONES[icon]} : icon;

export function PaneIcon({name}: {name: PaneIconName | PaneIconDrawn}) {
  return <span className="room-pane-icon" aria-hidden="true"><svg width="14" height="14" viewBox="0 0 20 20" fill="none" stroke="currentColor"
    strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" focusable="false"><path d={paneIcon(name).path}/></svg></span>;
}

/* A section of the room panel. The conversation comes first, so a section with nothing in it starts folded;
 * its heading keeps the count. React sets `open` only when the value changes, so a member's own fold stays. */
export function Pane({label, title, icon, meta, open, className = '', children}: {label: string; title: string; icon: PaneIconName | PaneIconDrawn; meta?: ReactNode; open: boolean; className?: string; children: ReactNode}) {
  return <section className={'room-panel-section room-pane ' + className} aria-label={label} data-tone={paneIcon(icon).tone}>
    <details className="room-pane-fold" open={open}>
      <summary><h4 className="room-pane-head"><PaneIcon name={icon}/>{title} {meta && <span className="room-pane-meta muted num">{meta}</span>}</h4></summary>
      {children}</details>
  </section>;
}
