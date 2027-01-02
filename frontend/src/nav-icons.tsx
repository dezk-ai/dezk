/* The icons of the rail strip and the rail menu, one set on a 20-unit grid with a 1.5 stroke
 * in currentColor. The strip, the menu, the phone tabs and the More page all draw from it. */
export const NAV_ICONS = {
  alerts: 'M5 13.5V9a5 5 0 0 1 10 0v4.5l1.5 2h-13z M8.5 17.5h3',
  files: 'M5 2.5h6.5l3.5 3.5v11.5h-10z M11.5 2.5V6H15',
  computers: 'M2.5 3.5h15v10h-15z M10 13.5v3 M6.5 16.5h7',
  shared: 'M3 3h6v6H3z M11 3h6v6h-6z M3 11h6v6H3z M11 11h6v6h-6z',
  connections: 'M7 2.5v4 M13 2.5v4 M5 6.5h10v3a5 5 0 0 1-10 0z M10 14.5v3',
  routines: 'M10 2.5a7.5 7.5 0 1 0 0 15a7.5 7.5 0 1 0 0-15z M10 6v4l2.5 2.5',
  activity: 'M2.5 10h3.5l2-5 4 10 2-5h3.5',
  people: 'M7.5 9a2.75 2.75 0 1 0 0-5.5a2.75 2.75 0 1 0 0 5.5z M2.5 16.5c0-3 2.25-5 5-5s5 2 5 5 M13 3.75a2.5 2.5 0 0 1 0 5 M14.5 11.5c1.75.5 3 2.25 3 5',
  bots: 'M4 6h12v10H4z M10 6V3 M7.5 10.5h.01 M12.5 10.5h.01',
  rooms: 'M7 3 5 17 M14 3l-2 14 M3.5 7.5h14 M2.5 12.5h14',
  more: 'M3.5 5.5h13 M3.5 10h13 M3.5 14.5h13',
  settings: 'M10 4.5a5.5 5.5 0 1 0 0 11a5.5 5.5 0 1 0 0-11z M10 8a2 2 0 1 0 0 4a2 2 0 1 0 0-4z M10 2v2.5 M10 15.5V18 M2 10h2.5 M15.5 10H18 M4.35 4.35l1.75 1.75 M13.9 13.9l1.75 1.75 M4.35 15.65l1.75-1.75 M13.9 6.1l1.75-1.75',
  /* The rail menu fold: a frame with its lower section and a chevron, unlike the Admin sliders (owner, 2026-11-02). */
  menuHide: 'M3 3.5h14v13H3z M3 10h14 M7.5 12l2.5 2.5 2.5-2.5',
  menuShow: 'M3 3.5h14v13H3z M3 10h14 M7.5 14.5l2.5-2.5 2.5 2.5',
  /* The list fold, a frame with its side column and a chevron. */
  listHide: 'M3 3.5h14v13H3z M7.5 3.5v13 M13.5 7.5 11 10l2.5 2.5',
  listShow: 'M3 3.5h14v13H3z M7.5 3.5v13 M11 7.5l2.5 2.5-2.5 2.5',
  /* The owner (2026-11-10): search and the assistants' gear were text glyphs, too small beside these. */
  search: 'M8.5 3a5.5 5.5 0 1 0 0 11a5.5 5.5 0 1 0 0-11z M12.5 12.5l4.5 4.5',
  star: 'M10 2.75l2.25 4.55 5 .73-3.62 3.53.85 4.99L10 14.2l-4.48 2.35.85-4.99L2.75 8.03l5-.73z',
  admin: 'M3.5 5.5h7 M14.5 5.5h2 M12.5 3.5v4 M3.5 10h2 M9.5 10h7 M7.5 8v4 M3.5 14.5h9 M14.5 12.5v4',
} as const;
export type NavIconName = keyof typeof NAV_ICONS;
export const isNavIconName = (name: string): name is NavIconName => Object.prototype.hasOwnProperty.call(NAV_ICONS, name);
/** An icon that is not in the set: its name for the page and its path on the same grid. An extension gives one for the
 * rail button of its page (app.tsx), and the phone More page reads one from a rail link. */
export type NavIconDrawn = {name: string; path: string};
const drawn = (icon: NavIconName | NavIconDrawn): NavIconDrawn => typeof icon === 'string' ? {name: icon, path: NAV_ICONS[icon]} : icon;

export const NavIcon = ({name}: {name: NavIconName | NavIconDrawn}) => <svg className="nav-icon" width="20" height="20" viewBox="0 0 20 20" fill="none"
  stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"><path d={drawn(name).path}/></svg>;

/* The glyph slot of a rail link; the phone More page shows the same icon, which it reads from this element. */
export const NavGlyph = ({name}: {name: NavIconName | NavIconDrawn}) => <span className="glyph" data-icon={drawn(name).name} aria-hidden="true"><NavIcon name={name}/></span>;
