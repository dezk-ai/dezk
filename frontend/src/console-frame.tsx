/* The console frame of ADR 0178: the top bar, the Go to list and the phone tabs.
 * The frame only moves the member between screens; every screen keeps its own
 * server authorization. Go to lists the rail controls and permitted company tabs,
 * including tabs whose parent page is not currently open. */
import {NavIcon, type NavIconDrawn} from './nav-icons';
import {memo, useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject} from 'react';
import {DezkMark} from './brand';
import {useClock} from './clock-store';
import {poll} from './polling';
import {feedAt, onMemberChange, pushing, STALE_MS, useFeedStarted} from './feed';
import {timeOfDay} from './time';
import {openAbout} from './about';
import {pageReader} from './page-reader';
import {useMenuFolds, usePhone} from './media-queries';
import {closeRailList} from './rail-sections';

/* Shape, colour and word together: a filled dot for live, a hollow square for lost or
 * stale. With a conversation stream open it turns stale when no update came for STALE_MS
 * and then says "Reconnecting…" (owner, 2026-10-23). It does not count seconds (product
 * owner, 2026-10-19). Its tooltip says what Live means. The owner (2026-11-05): the live
 * state shows the dot alone; a screen reader still reads the word. */
export const LIVE_TIP = {live: 'Connected — this page is updating live', stale: 'No update came for a while — reconnecting',
  lost: 'The server connection is lost — trying to reconnect'};
export function LiveIndicator({lost}: {lost: boolean}) {
  const started = useFeedStarted();
  // It renders only when the state turns, and needs no tick before a stream starts or while offline.
  const stale = useClock(at => !lost && started && at - feedAt() >= STALE_MS && !document.hidden, started && !lost);
  const state = lost ? 'lost' : stale ? 'stale' : 'live';
  return <span className="live-state" id="live-state" title={LIVE_TIP[state]}>
    <span id="live-indicator" className={'live-indicator ' + state} role="status">
      <span className="live-mark" aria-hidden="true"></span>{lost ? 'Offline' : stale ? 'Reconnecting…' : <span className="visually-hidden">Live</span>}</span>
    {stale && <span id="live-detail" className="live-detail stale visually-hidden">No update came for {STALE_MS / 1000} seconds.</span>}
  </span>;
}

export type CompanyDestination = {label: string; open: () => void};
type Target = {label: string; group: string; open: () => void};

/* The controls Go to offers, read from the page when it opens. */
function targets(companyPages: CompanyDestination[]): Target[] {
  const found: Target[] = [];
  const name = (element: HTMLElement) => (element.getAttribute('aria-label') || element.textContent || '').trim();
  const add = (group: string, selector: string, clean: (text: string) => string = text => text, idempotent = false, closeAgentModal = false) => {
    for (const element of document.querySelectorAll<HTMLElement>(selector)) {
      if ((element as HTMLButtonElement).disabled) continue;
      const label = clean(name(element));
      if (label && !found.some(target => target.label === label && target.group === group)) found.push({label, group, open: () => {
        if (!element.isConnected || (element as HTMLButtonElement).disabled) return;
        if (closeAgentModal && !document.getElementById('agent-settings')?.hidden) {
          window.dispatchEvent(new CustomEvent('platform:close-drawer'));
        }
        // Rail destination buttons toggle closed when already active; Go to stays idempotent.
        if (idempotent && element.getAttribute('aria-current') === 'page' && element.getAttribute('aria-haspopup') !== 'menu') return;
        element.click();
      }});
    }
  };
  add('Agents', '#bot-list .bot-item, #assistant-rail .bot-item', text => text.replace(/ · .*$/, ''), false, true);
  add('Rooms', '#room-list .bot-item[data-room]', text => text.replace(/^Room /, '').replace(/ · .*$/, ''), false, true);
  add('My Work', '#files-button, #rail-menu [data-rail-group="work"] .rail-link', text => text.replace(/ · .*$/, ''), true, true);
  add('Company', '#rail-menu [data-rail-group="company"] .rail-link', text => text, true);
  for (const page of companyPages) {
    // Replace a parent result such as People with its exact tab destination.
    const existing = found.find(target => target.group === 'Company' && target.label === page.label);
    if (existing) existing.open = page.open;
    else if (page.label) found.push({...page, group: 'Company'});
  }
  const account = document.getElementById('account-button');
  if (account && !(account as HTMLButtonElement).disabled) {
    found.push({label: 'Account', group: 'Account', open: () => {
      if (!account.isConnected || (account as HTMLButtonElement).disabled) return;
      if (document.querySelector('#settings:not([hidden]), #account:not([hidden]), #agent-settings:not([hidden]), #chat-bots:not([hidden]), #apps:not([hidden]), #activity:not([hidden]), .page-modal:not([hidden])')) {
        window.dispatchEvent(new Event('platform:close-drawer'));
        requestAnimationFrame(() => account.click());
      } else {
        account.click();
      }
    }});
  }
  // The About box, on every page.
  found.push({label: 'About Dezk', group: 'Help', open: openAbout});
  return found;
}

export function GoTo({companyPages = []}: {companyPages?: CompanyDestination[]}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState('');
  const [items, setItems] = useState<Target[]>([]);
  const [active, setActive] = useState(0);
  function show() {
    const element = dialog.current;
    if (!element || element.open) return;
    setItems(targets(companyPages)); setQuery(''); setActive(0);
    element.showModal();
    input.current?.focus();
  }
  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'k') {
        event.preventDefault(); show();
      }
    };
    document.addEventListener('keydown', key);
    return () => document.removeEventListener('keydown', key);
  }, [companyPages]);
  const wanted = query.trim().toLowerCase();
  const shown = items.filter(item => !wanted || item.label.toLowerCase().includes(wanted) || item.group.toLowerCase().includes(wanted));
  function choose(item: Target | undefined) {
    if (!item) return;
    dialog.current?.close();
    item.open();
  }
  let group = '';
  const rows: ReactNode[] = [];
  shown.forEach((item, index) => {
    if (item.group !== group) { group = item.group; rows.push(<li key={'g' + group} className="go-to-group" role="presentation">{group}</li>); }
    rows.push(<li key={group + item.label} role="option" id={`go-to-option-${index}`} aria-selected={index === active}
      className={'go-to-item' + (index === active ? ' active' : '')} onMouseMove={() => setActive(index)} onClick={() => choose(item)}>{item.label}</li>);
  });
  return <>
    {/* A wide Full layout shows only the ⌕ in the icon strip, so the button names itself. */}
    <button id="go-to" className="go-to" type="button" aria-label="Go to" data-rail-tooltip="Go to (Ctrl K)" aria-haspopup="dialog" aria-keyshortcuts="Control+K" onClick={show}>
      <NavIcon name="search"/><span className="go-to-label">Go to</span><kbd className="num">Ctrl K</kbd></button>
    <dialog ref={dialog} id="go-to-dialog" className="go-to-dialog" aria-label="Go to" onClick={event => {
      if (event.target !== event.currentTarget) return;
      const box = event.currentTarget.getBoundingClientRect();
      if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) dialog.current?.close();
    }}>
      <input ref={input} type="search" role="combobox" aria-expanded="true" aria-controls="go-to-list" aria-label="Go to an agent, room or page"
        aria-activedescendant={shown.length ? `go-to-option-${Math.min(active, shown.length - 1)}` : undefined}
        placeholder="Agent, room or page" value={query} autoComplete="off"
        onChange={event => { setQuery(event.target.value); setActive(0); }}
        onKeyDown={event => {
          if (event.key === 'ArrowDown') { event.preventDefault(); setActive(index => Math.min(index + 1, shown.length - 1)); }
          else if (event.key === 'ArrowUp') { event.preventDefault(); setActive(index => Math.max(index - 1, 0)); }
          else if (event.key === 'Enter') { event.preventDefault(); choose(shown[Math.min(active, shown.length - 1)]); }
          else if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); dialog.current?.close(); }
        }}/>
      <ul id="go-to-list" role="listbox" aria-label="Places">{rows}</ul>
      {!shown.length && <p className="muted small go-to-empty">Nothing matches “{query}”.</p>}
      <button type="button" className="secondary go-to-close" onClick={() => dialog.current?.close()}>Close</button>
    </dialog>
  </>;
}

type Review = {room: string; room_name: string; turn: string; bot_name: string; created: number};
const REVIEWS_MS = 60000;
// ADR 0225: the content service sends the owner's notice when an answer starts or stops
// waiting for review; the timer is then a 10-minute safety net.
const REVIEWS_PUSHED_MS = 600_000;

/* ADR 0178: the owner's room answers awaiting review, as one queue with a count. It
 * reads only names and times; each answer is reviewed in its room. */
export function ReviewQueue() {
  const [items, setItems] = useState<Review[]>([]);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const poller = poll(async signal => {
      const read = pageReader();
      if (!read) return;
      try { const value = await read('room_reviews', {}); if (!signal.aborted && Array.isArray(value)) setItems(value); } catch (_) { /* shown on the next read */ }
    }, {intervalMs: () => pushing() ? REVIEWS_PUSHED_MS : REVIEWS_MS, firstMs: 1500, wakeOnShow: false});
    const off = onMemberChange(() => poller.wake(), REVIEWS_MS);
    return () => { poller.stop(); off(); };
  }, []);
  if (!items.length) return null;
  const go = (room: string) => {
    setOpen(false);
    window.dispatchEvent(new CustomEvent('platform:open-room', {detail: {room}}));
  };
  return <span className="review-queue">
    <button type="button" id="review-queue" className="review-queue-button" data-opens-room={items.length === 1 ? '' : undefined} aria-expanded={items.length > 1 ? open : undefined}
      aria-controls={items.length > 1 ? 'review-queue-list' : undefined}
      aria-label={`${items.length} ${items.length === 1 ? 'answer awaits' : 'answers await'} your review`}
      onClick={() => { if (items.length === 1) go(items[0].room); else setOpen(!open); }}>Your reviews <span className="num">{items.length}</span></button>
    {open && items.length > 1 && <ul id="review-queue-list" className="review-queue-list" aria-label="Answers awaiting your review">{items.map(item =>
      <li key={item.turn}><button type="button" onClick={() => go(item.room)}><strong>{item.bot_name}</strong> in {item.room_name}
        <span className="muted small num"> · {timeOfDay(item.created * 1000)}</span></button></li>)}</ul>}
  </span>;
}

/* The owner (2026-10-24): announcements, update notices and the lost-connection notice sit in
 * normal flow above the top bar. Fixed pages (drawers, panels, popovers) start at --chrome-top,
 * so the top bar's own position gives the height above it as --banner-h, kept current as
 * the notices come, grow, wrap or go. Presentation only. */
function useBannerHeight(header: RefObject<HTMLElement | null>) {
  useLayoutEffect(() => {
    const top = header.current, parent = top?.parentElement;
    if (!top || !parent) return;
    const root = document.documentElement, viewport = window.visualViewport;
    let last = '';
    // The notices' bottom edge, not the top bar's own top: Simple mode moves the top bar into the rail's foot.
    const measure = () => {
      const before = top.previousElementSibling;
      const value = `${Math.max(0, before ? before.getBoundingClientRect().bottom : 0)}px`;
      if (value !== last) root.style.setProperty('--banner-h', last = value);
    };
    // Each notice before the top bar, and the top bar itself, can change size.
    const sizes = new ResizeObserver(measure);
    const watch = () => {
      sizes.disconnect();
      for (const item of parent.children) { sizes.observe(item); if (item === top) break; }
      measure();
    };
    const children = new MutationObserver(watch);
    children.observe(parent, {childList: true});
    const onScroll = (event: Event) => {
      if (event.target !== document && event.target !== document.documentElement && event.target !== window) return;
      measure();
    };
    // A scroll of the page or of the visual viewport (a phone keyboard) moves the top bar without a resize.
    window.addEventListener('scroll', onScroll, {passive: true});
    viewport?.addEventListener('resize', measure);
    viewport?.addEventListener('scroll', measure);
    watch();
    return () => {
      sizes.disconnect(); children.disconnect();
      window.removeEventListener('scroll', onScroll);
      viewport?.removeEventListener('resize', measure); viewport?.removeEventListener('scroll', measure);
      root.style.removeProperty('--banner-h');
    };
  }, [header]);
}

/* The owner (2026-11-02): Simple mode's rail footer is as wide as the rail, whose width changes with
 * the window and the view, so the rail's own width is kept as --rail-w. Presentation only. */
function useRailWidth() {
  useLayoutEffect(() => {
    const root = document.documentElement;
    let rail: Element | null = null, last = '';
    const measure = () => {
      // React can replace the rail element; a removed rail measures 0 px, so watch its successor instead.
      if (rail && !rail.isConnected) { sizes.unobserve(rail); rail = null; frame = requestAnimationFrame(find); return; }
      const width = rail ? `${Math.round(rail.getBoundingClientRect().width)}px` : '';
      if (width && width !== last) root.style.setProperty('--rail-w', last = width);
    };
    const sizes = new ResizeObserver(measure);
    // The rail renders in the same commit as the top bar; a later frame covers a slower mount.
    let frame = 0;
    const find = () => {
      rail = document.getElementById('navigation-rail');
      if (rail) { sizes.observe(rail); measure(); } else frame = requestAnimationFrame(find);
    };
    find();
    return () => { cancelAnimationFrame(frame); sizes.disconnect(); root.style.removeProperty('--rail-w'); };
  }, []);
}

export const TopBar = memo(function TopBar({organization, logoUrl, lost, account, rooms = false, companyPages, computer, overModal = false, onAbout}: {organization?: string; logoUrl?: string;
    lost: boolean; account: ReactNode; rooms?: boolean; companyPages?: CompanyDestination[]; computer?: ReactNode; overModal?: boolean; onAbout?: () => void}) {
  const header = useRef<HTMLElement>(null);
  const menuFolds = useMenuFolds(usePhone());
  useBannerHeight(header);
  useRailWidth();
  return <header ref={header} id="console-top" className="console-top" data-over-modal={overModal ? '' : undefined}>
    {/* The owner (2026-11-02): the mark opens About. */}
    <button type="button" className="console-product" aria-label="About Dezk" data-rail-tooltip="About Dezk" onClick={onAbout} disabled={!onAbout}>
      {logoUrl ? <img className="brand company-logo" src={logoUrl} alt="" height={20}/> : <DezkMark className="brand"/>}<span className="console-product-name">Dezk</span></button>
    {organization && <span className="console-company" id="console-company" title={organization}>{organization}</span>}
    {menuFolds && <button type="button" id="rail-close-button" className="icon rail-close-button" aria-label="Minimize sidebar" title="Minimize sidebar" onClick={closeRailList}>
      <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M3.5 3.5v9 M13 8H6 M9 5L6 8l3 3"/></svg></button>}
    <GoTo companyPages={companyPages}/>
    <span className="console-spacer"></span>
    {rooms && <ReviewQueue/>}
    {computer}
    <LiveIndicator lost={lost}/>
    {account}
  </header>;
});

type MoreItem = {label: string; group: string; element: HTMLElement; note?: string; icon?: NavIconDrawn};

/* The rail's My Work and Company entries, read when More opens, so More offers exactly
 * what the rail offers this member and no entry its capabilities do not open. An entry
 * that is also a bottom tab (Alerts, Activity) stays on its tab. */
function moreItems(): MoreItem[] {
  const items: MoreItem[] = [];
  const rooms = document.querySelector<HTMLElement>('#navigation-rail #room-rail');
  if (rooms) items.push({label: 'Rooms', group: 'My Work', element: rooms});
  for (const [group, selector] of [['My Work', '[data-rail-group="work"] .rail-link'], ['Company', '[data-rail-group="company"] .rail-link']] as const)
    for (const element of document.querySelectorAll<HTMLElement>('#navigation-rail ' + selector)) {
      if (element.id === 'alerts-button' || element.id === 'activity-button') continue;
      const label = (element.getAttribute('aria-label') || element.textContent || '').trim();
      // The icon of the rail link, from its glyph (nav-icons.tsx), so an extension's page shows its own icon here too.
      const glyph = element.querySelector<HTMLElement>('.glyph[data-icon]'), path = glyph?.querySelector('path')?.getAttribute('d');
      if (label && !(element as HTMLButtonElement).disabled) items.push({label, group, element, icon: glyph?.dataset.icon && path ? {name: glyph.dataset.icon, path} : undefined});
    }
  return items;
}

export type MoreAccount = {name: string; detail: string; logoutUrl: string; csrf: string};

/* On a phone the rail becomes bottom tabs (ADR 0178): Bots opens the bot rail, Alerts
 * and Activity their pages, and More a page with My Work, the Company group and the account.
 * More stays above the tabs, so another tab closes it. */
export const PhoneTabs = memo(function PhoneTabs({alerts, unread, onAlerts, activity = false, onActivity, account}: {alerts: boolean; unread: number; onAlerts: () => void;
    activity?: boolean; onActivity?: () => void; account: MoreAccount}) {
  const page = useRef<HTMLDialogElement>(null);
  const [items, setItems] = useState<MoreItem[]>([]);
  const [shown, setShown] = useState(false);
  const close = () => page.current?.open && page.current.close();
  const rail = () => { close(); document.getElementById('open-navigation')?.click(); };
  function more() {
    const element = page.current;
    if (!element) return;
    if (element.open) { element.close(); return; }
    setItems(moreItems());
    element.show();
    element.querySelector<HTMLElement>('h1')?.focus();
  }
  function choose(item: MoreItem) {
    close();
    if (!item.element.isConnected) return;
    if (item.element.id === 'room-rail') {
      // Rooms are in the rail under the bots; open the rail there.
      document.getElementById('open-navigation')?.click();
      item.element.scrollIntoView({block: 'start'});
      item.element.querySelector<HTMLElement>('button')?.focus();
      return;
    }
    // The rail's own handler opens it, with the same checks as a click in the rail.
    item.element.click();
  }
  function accountMenu() { close(); document.getElementById('account-button')?.click(); }
  const groups: [string, MoreItem[]][] = [];
  for (const item of items) {
    const last = groups.at(-1);
    if (last?.[0] === item.group) last[1].push(item); else groups.push([item.group, [item]]);
  }
  return <>
    <nav id="phone-tabs" className="phone-tabs" aria-label="Sections">
      <button type="button" onClick={rail}><NavIcon name="bots"/>Agents</button>
      {alerts && <button type="button" onClick={() => { close(); onAlerts(); }} aria-label={`Alerts${unread ? ` · ${unread} unread` : ''}`}>
        <NavIcon name="alerts"/>Alerts{unread > 0 && <span className="phone-tab-count num" aria-hidden="true">{unread > 99 ? '99+' : unread}</span>}</button>}
      {activity && <button type="button" onClick={() => { close(); onActivity?.(); }}><NavIcon name="activity"/>Activity</button>}
      <button type="button" aria-haspopup="dialog" aria-controls="phone-more" aria-expanded={shown} className={shown ? 'active' : undefined} onClick={more}>
        <NavIcon name="more"/>More</button>
    </nav>
    <dialog ref={page} id="phone-more" className="phone-more" aria-labelledby="phone-more-title"
      onToggle={event => setShown((event.target as HTMLDialogElement).open)}
      onKeyDown={event => { if (event.key === 'Escape') { event.preventDefault(); close(); } }}>
      <h1 id="phone-more-title" tabIndex={-1}>More</h1>
      <button type="button" className="phone-more-card phone-more-who" aria-label={`Account · ${account.name} · ${account.detail}`} onClick={accountMenu}>
        <span><strong>{account.name}</strong><small className="muted">{account.detail}</small></span><span aria-hidden="true">›</span></button>
      {groups.map(([group, list]) => <section key={group} aria-labelledby={'phone-more-' + group.replace(' ', '-')}>
        <h2 className="phone-more-group" id={'phone-more-' + group.replace(' ', '-')}>{group}</h2>
        <ul className="phone-more-card">{list.map(item => <li key={item.label}>
          <button type="button" className="phone-more-item" onClick={() => choose(item)}>{item.icon && <span className="phone-more-icon" aria-hidden="true"><NavIcon name={item.icon}/></span>}<span className="phone-more-label">{item.label}</span><span aria-hidden="true">›</span></button></li>)}</ul>
      </section>)}
      <ul className="phone-more-card" aria-label="Account">
        <li><button type="button" className="phone-more-item" onClick={accountMenu}>Account and appearance<span aria-hidden="true">›</span></button></li>
        <li><button type="button" className="phone-more-item" id="phone-more-about" onClick={() => { close(); openAbout(); }}>About Dezk<span aria-hidden="true">›</span></button></li>
        <li><form method="post" action={account.logoutUrl}><input type="hidden" name="csrfmiddlewaretoken" value={account.csrf}/>
          <button type="submit" className="phone-more-item">Sign out</button></form></li>
      </ul>
      <p className="muted small">This page holds the left rail of the wide screen. The Company group shows only what you have permission for.</p>
    </dialog>
  </>;
});
