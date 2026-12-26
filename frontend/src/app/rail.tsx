/* Left navigation rail: icon strip, active indicator, agent/room/file lists, menu, and Simple-mode Advanced menu. */
import {memo, useEffect, useLayoutEffect, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import type {Bootstrap} from '../app-types';
import {SharedApps} from '../bots';
import {NavGlyph, NavIcon} from '../nav-icons';
import {isRightSidebarOverlay} from '../right-sidebar/model';
import {toggleRightSidebarOverlay, useRightSidebarOverlay} from '../right-sidebar/store';
import {railToggleTip, resolveSidebarDestinations, resolveSidebarPanelItems, type RailView, type SidebarDestination} from '../sidebar/model';
import {dispatchSidebar, useSidebar} from '../sidebar/store';
import type {Drawer, Tab} from '../route';
import {SetupBadge} from '../setup-todos';
import {RailFiles} from '../workspace-files';
import {type ResolvedDrawer, type ResolvedRail, type ResolvedRailTab} from './shell';

/* The strip and the menu draw from one icon set. */
const StripIcon = ({name}: {name: RailView}) => <NavIcon name={name}/>;

/* ADR 0178 (product owner design E, 2026-10-19): the strip at the far left of the rail switches
 * it between Agents, Rooms, and Files using a single uniform panel model and action. */
function RailStrip({view, rooms, files, activeDestination, mainActive, folds, menuCollapsed, popout, phone, onOpenFiles}: {
  view: RailView; rooms: boolean; files: boolean; activeDestination: boolean; mainActive: 'bots' | 'rooms' | null; folds: boolean; menuCollapsed: boolean; popout: boolean; phone: boolean; onOpenFiles: () => void;
}) {
  const {derived} = useSidebar();
  const panelVisible = !folds || derived.panelVisible;
  const items = resolveSidebarPanelItems({
    rooms,
    files,
    menuFolds: folds,
    activeView: view,
    panelVisible,
    activeDestination,
    mainWorkspaceView: mainActive,
  });
  return <nav className="rail-strip" aria-label="Rail views">
    {items.map(item => <button key={item.id} id={item.buttonId} type="button" className="rail-strip-button"
      aria-label={item.label} data-rail-tooltip={item.label}
      aria-pressed={item.pressed} aria-current={item.current ? 'page' : undefined}
      onClick={() => {
        if (item.id === 'files' && (popout || phone)) { onOpenFiles(); return; }
        dispatchSidebar({type: 'TOGGLE_STRIP_VIEW', view: item.id});
      }}>
      <StripIcon name={item.id}/>
    </button>)}
    <span className="rail-strip-spacer"/>
    {/* The icon menu needs hover for its names, so a touch screen keeps the named menu and has no fold control. */}
    {folds && <button type="button" className="rail-strip-button" aria-controls="rail-menu" aria-expanded={!menuCollapsed}
      aria-label="Rail menu" title={railToggleTip('menu', menuCollapsed)}
      onClick={() => dispatchSidebar({type: 'TOGGLE_SECTION', section: 'menu'})}><NavIcon name={menuCollapsed ? 'menuShow' : 'menuHide'}/></button>}
  </nav>;
}

function RailActiveIndicator({view, suppressSelection}: {view: RailView; suppressSelection: boolean}) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = ref.current, rail = el?.parentElement;
    if (!rail || !el) return;
    let frame = 0, scrollReset1 = 0, scrollReset2 = 0, viewReset1 = 0, viewReset2 = 0, ready = false, positioned = false;
    const hide = () => {
      positioned = false;
      ready = false;
      el.classList.remove('is-ready');
      el.style.height = '0px';
      el.style.opacity = '0';
    };
    const measure = () => {
      if (suppressSelection || (view !== 'bots' && view !== 'rooms') || !rail.offsetHeight) {
        hide();
        return;
      }
      const inRoom = document.body.classList.contains('room-open');
      const activeRoom = rail.querySelector<HTMLElement>('#room-list .bot-item.active');
      const activeAssistant = rail.querySelector<HTMLElement>('.assistant-rail .bot-item.active');
      const row = view === 'rooms'
        ? (inRoom && activeRoom ? (activeRoom.closest<HTMLElement>('.bot-rail-row') ?? activeRoom) : null)
        : (inRoom ? null : ((activeAssistant ? (activeAssistant.closest<HTMLElement>('.bot-rail-row') ?? activeAssistant) : null)
          ?? rail.querySelector<HTMLElement>('#bot-list li.bot-rail-row[data-current="true"]')));
      if (!row || !row.offsetHeight) {
        hide();
        return;
      }
      const railRect = rail.getBoundingClientRect();
      const rowRect = row.getBoundingClientRect();
      const scrollList = row.closest<HTMLElement>('#bot-list, #room-list');
      let visTop = rowRect.top, visBot = rowRect.bottom;
      if (scrollList) {
        const listRect = scrollList.getBoundingClientRect();
        visTop = Math.max(visTop, listRect.top);
        visBot = Math.min(visBot, listRect.bottom);
      }
      const height = Math.max(0, visBot - visTop);
      const left = rowRect.left - railRect.left;
      const top = visTop - railRect.top;
      const accent = row.dataset.accent || '';
      if (positioned && !ready && height > 0) {
        ready = true;
        el.classList.add('is-ready');
      }
      if (accent) el.dataset.accent = accent;
      else delete el.dataset.accent;
      el.style.height = `${height}px`;
      el.style.transform = `translate3d(${left}px, ${top}px, 0)`;
      el.style.opacity = height > 0 ? '1' : '0';
      positioned = height > 0;
    };
    const schedule = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(measure);
    };
    el.style.transition = 'none';
    measure();
    viewReset1 = requestAnimationFrame(() => {
      viewReset2 = requestAnimationFrame(() => { el.style.transition = ''; });
    });
    const ro = new ResizeObserver(schedule);
    const observed = new WeakSet<Element>();
    const syncObserved = () => {
      for (const target of [rail, rail.querySelector('#bot-list'), rail.querySelector('#room-list')]) {
        if (target && !observed.has(target)) {
          observed.add(target);
          ro.observe(target);
        }
      }
    };
    syncObserved();
    const mo = new MutationObserver(records => {
      if (records.every(record => record.target === el)) return;
      if (records.some(record => record.type === 'childList')) syncObserved();
      schedule();
    });
    mo.observe(document.body, {attributes: true, attributeFilter: ['class']});
    mo.observe(rail, {subtree: true, childList: true, attributes: true, attributeFilter: ['data-current', 'class', 'data-accent']});
    const onScroll = () => {
      el.style.transition = 'none';
      schedule();
      cancelAnimationFrame(scrollReset1);
      cancelAnimationFrame(scrollReset2);
      scrollReset1 = requestAnimationFrame(() => {
        scrollReset2 = requestAnimationFrame(() => { el.style.transition = ''; });
      });
    };
    rail.addEventListener('scroll', onScroll, {passive: true, capture: true});
    return () => {
      cancelAnimationFrame(frame);
      cancelAnimationFrame(scrollReset1);
      cancelAnimationFrame(scrollReset2);
      cancelAnimationFrame(viewReset1);
      cancelAnimationFrame(viewReset2);
      ready = false;
      positioned = false;
      el.classList.remove('is-ready');
      el.style.transition = '';
      mo.disconnect();
      ro.disconnect();
      rail.removeEventListener('scroll', onScroll, true);
    };
  }, [view, suppressSelection]);
  return <div ref={ref} className="bot-rail-indicator" aria-hidden="true" style={{height: 0, opacity: 0}}/>;
}

export type NavigationRailProps = {
  shell: Bootstrap['shell'];
  member: Bootstrap['member'];
  csrf: string;
  simple: boolean;
  phone: boolean;
  popout?: boolean;
  menuFolds: boolean;
  railView: RailView;
  filesAvailable: boolean;
  filesRail: boolean;
  roomOpen: boolean;
  assistantOpen: boolean;
  drawer: Drawer | null;
  activeRailTab: Tab | null;
  companyTabs: Tab[];
  companyTab: Tab;
  peopleTabs: Tab[];
  peoplePage: boolean;
  railTabs: ResolvedRailTab[];
  drawers: ResolvedDrawer[];
  rails: ResolvedRail[];
  alertUnread: number;
  onOpen: (name: Drawer) => void;
  onToggleDrawer: (name: Drawer, active?: boolean) => void;
  onClose: (restoreFocus?: boolean) => void;
  onSetTab: (tab: Tab) => void;
  onOpenFiles: () => void;
};

export const NavigationRail = memo(function NavigationRail({
  shell, member, csrf, simple, phone, popout = false, menuFolds, railView, filesAvailable, filesRail,
  roomOpen, assistantOpen, drawer, activeRailTab, companyTabs, companyTab, peopleTabs, peoplePage,
  railTabs, drawers, rails, alertUnread, onOpen, onClose, onSetTab, onOpenFiles,
}: NavigationRailProps) {
  const {state: sidebarState, derived: sidebar} = useSidebar();
  const rightOverlay = useRightSidebarOverlay();
  const menuCollapsed = sidebarState.menuSectionCollapsed;
  // The Company group shows only the entries this member's capabilities open (ADR 0178).
  const company = Boolean(member) || drawers.length > 0 || shell.settings || Boolean(shell.activity);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [advancedPos, setAdvancedPos] = useState<{left: number; bottom: number}>({left: 54, bottom: 52});
  const advancedBtnRef = useRef<HTMLButtonElement>(null);
  const advancedMenuRef = useRef<HTMLDivElement>(null);
  useEffect(() => { if (!simple) setAdvancedOpen(false); }, [simple]);
  useLayoutEffect(() => {
    if (!advancedOpen || !advancedBtnRef.current) return;
    const rect = advancedBtnRef.current.getBoundingClientRect();
    setAdvancedPos({
      left: Math.min(rect.right + 6, window.innerWidth - 200),
      bottom: Math.max(8, window.innerHeight - rect.bottom),
    });
  }, [advancedOpen]);
  useEffect(() => {
    if (!advancedOpen) return;
    const onPointer = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (target && (advancedBtnRef.current?.contains(target) || advancedMenuRef.current?.contains(target))) return;
      setAdvancedOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        setAdvancedOpen(false);
        advancedBtnRef.current?.focus();
      }
    };
    document.addEventListener('pointerdown', onPointer);
    document.addEventListener('keydown', onKey, true);
    return () => {
      document.removeEventListener('pointerdown', onPointer);
      document.removeEventListener('keydown', onKey, true);
    };
  }, [advancedOpen]);
  const destinations = resolveSidebarDestinations({
    shell, member, simple, drawer, rightOverlay, peopleTabs, peoplePage, activeRailTab,
    companyTabs, companyTab, railTabs, drawers, alertUnread,
  });
  const workDestinations = destinations.filter(item => item.group === 'work');
  const companyDestinations = destinations.filter(item => item.group === 'company');
  const advancedItems = destinations.filter(item => item.inAdvancedMenu);
  const activateDestination = (item: SidebarDestination) => {
    if (item.presentation === 'overlay-drawer' && isRightSidebarOverlay(item.drawer)) {
      toggleRightSidebarOverlay(item.drawer);
      return;
    }
    if (item.active) { onClose(true); return; }
    if (item.targetTab) onSetTab(item.targetTab);
    onOpen(item.drawer);
  };
  const renderDestinationButton = (item: SidebarDestination) => <button key={item.id} id={item.buttonId} className="rail-link" type="button"
    aria-current={item.active ? 'page' : undefined} aria-label={item.ariaLabel} data-rail-tooltip={item.tooltip}
    onClick={() => activateDestination(item)}>
    <NavGlyph name={item.glyph}/>
    <span className="rail-label">{item.label}</span>
    {item.unreadCount !== undefined && <span className="alert-nav-count" aria-hidden="true">{item.unreadCount > 99 ? '99+' : item.unreadCount}</span>}
    {item.setupBadge && <SetupBadge/>}
  </button>;

  return <aside className="rail" id="navigation-rail" aria-label="Agents"
    data-view={railView}
    data-panel-mode={sidebar.panelMode}
    data-destination-active={sidebar.suppressListSelection ? 'true' : undefined}
    data-embedded-page={sidebarState.context.embeddedPage ? 'true' : undefined}>
    <RailStrip view={railView} rooms={Boolean(shell.rooms)} files={filesAvailable}
      activeDestination={sidebar.suppressListSelection}
      mainActive={sidebar.suppressListSelection ? null : roomOpen ? 'rooms' : (shell.chat || assistantOpen) ? 'bots' : null}
      folds={menuFolds} menuCollapsed={menuCollapsed} popout={popout} phone={phone} onOpenFiles={onOpenFiles}/>
    {/* Console v2: the bots come first under Bots; My Work and Company follow.
      * The My Work label moved to the menu heading, so the bots keep their own Bots heading. */}
    <div className="rail-top"><button id="close-navigation" className="icon mobile-navigation-control" type="button" aria-label="Close navigation">×</button></div>
    <div className="rail-bots-head"><h2 className="rail-bots-name">Agents</h2>
      <span id="bot-search-action" className="rail-search-action"/>
      <button id="new-bot" className="icon" type="button" title="Add an agent" aria-label="Add an agent" onClick={() => onOpen('chat-bots')}>+</button></div>
    {shell.rooms && <div className="rail-rooms-head"><h2 className="rail-bots-name">Rooms</h2>
      <span id="room-search-action" className="rail-search-action"/>
      <button type="button" className="icon" title="New room" aria-label="New room" onClick={() => { onClose(); document.getElementById('new-room')?.click(); }}>+</button></div>}
    <label className="search" hidden><NavIcon name="search"/><input id="bot-search" type="search" aria-label="Search agents" autoComplete="off"/></label>
    {/* ADR 0204: the results of a search of the member's own conversations. */}
    {shell.chat && <div id="conversation-search" className="conversation-search-host"></div>}
    {shell.admin_assistant && <div id="assistant-rail" className="assistant-rail" onClick={event => { if ((event.target as Element).closest('button')) onClose(); }}></div>}
    {rails.map(item => <div key={item.id} id={`${item.id}-rail`} className="assistant-rail" onClick={event => { if ((event.target as Element).closest('button')) onClose(); }}></div>)}
    <ul id="bot-list" className="bot-list" aria-label="Your agents" onClick={event => { if ((event.target as Element).closest('.bot-item')) onClose(); }}></ul>
    <RailActiveIndicator view={railView} suppressSelection={sidebar.suppressListSelection}/>
    {shell.rooms && <div id="room-rail" className="room-rail" onClick={event => { if ((event.target as Element).closest('.bot-item, #new-room, .room-rail-empty button')) onClose(); }}></div>}
    {member && <SharedApps/>}
    {filesRail && <RailFiles csrf={csrf}/>}
    {/* Data-icon-menu is the folded menu, only where a pointer can hover for the names; data-phone keeps
      * the strip's icon column, which the stylesheet places, to the wide rail. */}
    <div id="rail-menu" className="rail-bottom" data-phone={phone ? '' : undefined} data-icon-menu={menuFolds && menuCollapsed ? '' : undefined}>
      {/* My Work names the first group; the toggle beside it folds the whole menu, so it keeps the name Menu. */}
      <div className="rail-menu-head"><span className="eyebrow rail-group-name" id="rail-work-name">My Work</span>
        {menuFolds && <button className="rail-section-toggle rail-menu-toggle" type="button" data-rail-toggle="menu" aria-controls="rail-menu"
          aria-expanded={!menuCollapsed} aria-label="Menu" data-rail-tooltip={railToggleTip('menu', menuCollapsed)}>
          <span className="rail-section-chevron" aria-hidden="true">▾</span></button>}</div>
      <div className="rail-group" data-rail-group="work" role="group" aria-labelledby="rail-work-name">
      {filesAvailable && !menuFolds && <button id="files-button" className="rail-link" type="button" aria-label="Files" data-rail-tooltip="Files"
        aria-current={!sidebar.suppressListSelection && filesRail ? 'page' : undefined} onClick={onOpenFiles}><NavGlyph name="files"/><span className="rail-label">Files</span></button>}
      {workDestinations.map(renderDestinationButton)}
      </div>
      {company && <div className="rail-group" data-rail-group="company" role="group" aria-labelledby="rail-company-name">
      <span className="eyebrow rail-group-name" id="rail-company-name">COMPANY</span>
      {companyDestinations.map(renderDestinationButton)}
      {advancedItems.length > 0 && <button ref={advancedBtnRef} id="advanced-button" className="rail-link" type="button"
        aria-label="Advanced" data-rail-tooltip="Advanced" aria-haspopup="menu" aria-expanded={advancedOpen}
        aria-current={advancedItems.some(item => item.active) ? 'page' : undefined}
        onClick={() => setAdvancedOpen(v => !v)}>
        <span className="glyph" aria-hidden="true">
          <svg className="nav-icon" width="20" height="20" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true" focusable="false">
            <circle cx="4.5" cy="10" r="1.5"/><circle cx="10" cy="10" r="1.5"/><circle cx="15.5" cy="10" r="1.5"/>
          </svg>
        </span>
        <span className="rail-label">Advanced</span>
      </button>}
      </div>}
      {advancedOpen && advancedItems.length > 0 && createPortal(
        <div ref={advancedMenuRef} id="advanced-menu" className="bot-row-menu rail-advanced-menu" role="menu" aria-label="Advanced"
          style={{left: advancedPos.left, bottom: advancedPos.bottom}}>
          {advancedItems.map(item => <button key={item.id} type="button" role="menuitem"
            aria-current={item.active ? 'page' : undefined}
            onClick={() => { setAdvancedOpen(false); activateDestination(item); }}>
            <NavGlyph name={item.glyph}/><span>{item.label}</span>
          </button>)}
        </div>, document.body)}
    </div>
  </aside>;
});
