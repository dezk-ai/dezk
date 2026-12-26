/* Unified right sidebar: docked Computer / Room / Assistant panel and slide-over Alerts / Connections drawers.
 * All right-sidebar surfaces read from the centralized right-sidebar store so overlapping states are impossible. */
import {memo, useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type ReactNode} from 'react';
import {AlertCenter} from '../alert-center';
import type {Bootstrap} from '../app-types';
import {PANEL_EVENT, type PanelDetail} from '../assistant-about';
import {CloudComputer, LOCKED_DESKTOP} from '../computers';
import {computerState, subscribeComputer, type ComputerState} from '../computer-state';
import {getDesktopState, subscribeDesktopState, useDesktopInPane, type DesktopControlsState} from '../desktop';
import {
  closeRightSidebarOverlay,
  consumeOverlayOpenedByKeyboard,
  dispatchRightSidebar,
  openRightSidebarOverlay,
  PANEL_MAX,
  PANEL_MIN,
  PANEL_STEP,
  savePanelWidth,
  useRightSidebar,
} from '../right-sidebar/store';
import {slotText} from '../slots';
import {extensionPages} from './shell';

const COMPUTER_PULSE_MS = 1050;

const ScreenPulse = memo(function ScreenPulse({pulse, visible}: {pulse: number; visible: boolean}) {
  const [active, setActive] = useState(false);
  const [runId, setRunId] = useState(0);
  useEffect(() => {
    if (!pulse) return;
    setRunId(pulse);
    setActive(true);
    const timer = window.setTimeout(() => setActive(false), COMPUTER_PULSE_MS);
    return () => clearTimeout(timer);
  }, [pulse]);
  useEffect(() => {
    if (!visible) setActive(false);
  }, [visible]);
  return <div className="screen-pulse" data-pulse-active={active ? 'true' : 'false'} data-pulse-run={runId} aria-hidden="true">
    {active && runId > 0 && <svg key={runId} className="screen-pulse-svg" aria-hidden="true">
      <rect className="screen-pulse-glow" x="0" y="0" width="100%" height="100%" pathLength={100}/>
      <rect className="screen-pulse-beam" x="0" y="0" width="100%" height="100%" pathLength={100}/>
    </svg>}
  </div>;
});

function PanelTabIndicator({active}: {active: string}) {
  const ref = useRef<HTMLSpanElement>(null);
  const [box, setBox] = useState<{left: number; top: number; width: number; ready: boolean}>({left: 0, top: 0, width: 0, ready: false});
  useLayoutEffect(() => {
    const parent = ref.current?.parentElement;
    if (!parent) return;
    const measure = () => {
      const btn = parent.querySelector<HTMLElement>('button[aria-pressed="true"]');
      if (!btn || !btn.offsetWidth) { setBox(b => (b.width ? {...b, width: 0} : b)); return; }
      setBox(prev => ({
        left: btn.offsetLeft,
        top: btn.offsetTop + btn.offsetHeight - 2,
        width: btn.offsetWidth,
        ready: prev.width > 0 || prev.ready,
      }));
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(parent);
    return () => ro.disconnect();
  }, [active]);
  return <span ref={ref} className={'panel-tab-indicator' + (box.ready ? ' is-ready' : '')} aria-hidden="true"
    style={{width: box.width, transform: `translate3d(${box.left}px, ${box.top}px, 0)`, opacity: box.width > 0 ? 1 : 0}}/>;
}

function clampPanelWidth(width: number) {
  const max = Math.min(PANEL_MAX, Math.max(PANEL_MIN, window.innerWidth - 420));
  return Math.round(Math.max(PANEL_MIN, Math.min(max, width)));
}

function PanelSplitter({width}: {width: number | null}) {
  const currentWidth = () => {
    const el = document.getElementById('panel');
    return el ? el.getBoundingClientRect().width : (width ?? 300);
  };
  return <div className="panel-splitter-anchor">
    <div className="pane-splitter panel-splitter" role="separator" aria-orientation="vertical" tabIndex={0}
      aria-label="Resize side panel" aria-valuemin={PANEL_MIN} aria-valuemax={PANEL_MAX}
      aria-valuenow={Math.round(width ?? 300)}
      title="Drag to resize panel (double-click to reset)"
      onDoubleClick={() => { dispatchRightSidebar({type: 'SET_PANEL_WIDTH', width: null}); savePanelWidth(null); }}
      onPointerDown={event => {
        if (event.button !== 0) return;
        event.preventDefault();
        const startX = event.clientX, startW = currentWidth(), target = event.currentTarget;
        const appEl = document.getElementById('app');
        let latest = startW, frame = 0, moved = false;
        target.setPointerCapture(event.pointerId);
        document.body.classList.add('resizing-panel');
        const applyPreview = () => {
          frame = 0;
          if (appEl) appEl.style.setProperty('--panel-w', `${latest}px`);
          target.setAttribute('aria-valuenow', String(Math.round(latest)));
        };
        const drag = (movedEvent: PointerEvent) => {
          moved = true;
          latest = clampPanelWidth(startW + (startX - movedEvent.clientX));
          if (!frame) frame = requestAnimationFrame(applyPreview);
        };
        const stop = () => {
          if (frame) { cancelAnimationFrame(frame); frame = 0; if (moved) applyPreview(); }
          document.body.classList.remove('resizing-panel');
          if (moved) {
            dispatchRightSidebar({type: 'SET_PANEL_WIDTH', width: latest});
            savePanelWidth(latest);
          }
          target.removeEventListener('pointermove', drag);
          target.removeEventListener('pointerup', stop);
          target.removeEventListener('pointercancel', stop);
        };
        target.addEventListener('pointermove', drag);
        target.addEventListener('pointerup', stop);
        target.addEventListener('pointercancel', stop);
      }}
      onKeyDown={event => {
        if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
          event.preventDefault();
          const next = clampPanelWidth(currentWidth() + (event.key === 'ArrowLeft' ? PANEL_STEP : -PANEL_STEP));
          dispatchRightSidebar({type: 'SET_PANEL_WIDTH', width: next});
          savePanelWidth(next);
        } else if (event.key === 'Home') {
          event.preventDefault();
          dispatchRightSidebar({type: 'SET_PANEL_WIDTH', width: null});
          savePanelWidth(null);
        }
      }}/>
  </div>;
}

function RightSidebarDrawer({id, title, open, onClose, label, children}: {
  id: 'connectors' | 'alerts';
  title: ReactNode;
  open: boolean;
  onClose: () => void;
  label?: string;
  children: ReactNode;
}) {
  return <section className="drawer" id={id} aria-label={label} hidden={!open}>
    <div className="drawer-head">
      <h2>{title}</h2>
      <button className="icon close" type="button" data-close aria-label="Close" onClick={onClose}>×</button>
    </div>
    {children}
  </section>;
}

export type RightSidebarProps = {
  data: Bootstrap;
  csrf: string;
  assistantsOn: boolean;
  roomOpen: boolean;
  extensionAssistantOpen?: boolean;
  approvalRoutes: {list: string; decide: string; forget: string} | null | undefined;
  onUnreadChange: (count: number) => void;
};

type ScreenVisualState = 'live' | 'connecting' | 'starting' | 'releasing' | 'idle' | 'error' | 'unavailable';
type ScreenView = {state: ScreenVisualState; title: string; detail: string; busy: boolean};

const MAINTENANCE_TITLES: Record<string, string> = {
  restart: 'Restarting computer…',
  repair: 'Repairing system…',
  reset: 'Resetting computer…',
};

function resolveScreenView(
  desktop: Bootstrap['shell']['desktop'],
  desktopState: DesktopControlsState | null,
  computer: ComputerState,
): ScreenView {
  // Always prioritize locked_down and unconfigured tenants over any stale starting state.
  if (desktop.locked_down) {
    return {
      state: 'unavailable',
      title: '',
      detail: slotText('desktop.locked-placeholder', LOCKED_DESKTOP),
      busy: false,
    };
  }
  if (!desktop.configured) {
    return {
      state: 'unavailable',
      title: '',
      detail: "The desktop isn't set up for your company yet. Ask whoever runs Dezk for your company.",
      busy: false,
    };
  }
  const phase = desktopState?.phase;
  if (phase === 'ready' || phase === 'watching') {
    return {state: 'live', title: '', detail: '', busy: false};
  }
  if (phase === 'connecting') {
    return {state: 'connecting', title: 'Connecting…', detail: '', busy: true};
  }
  if (phase === 'starting') {
    const match = desktopState?.status?.match(/(\d+s\s+elapsed)/i);
    return {
      state: 'starting',
      title: 'Starting desktop…',
      detail: match ? match[1] : '',
      busy: true,
    };
  }
  if (phase === 'releasing') {
    return {state: 'releasing', title: 'Releasing…', detail: '', busy: true};
  }
  if (phase === 'busy' || phase === 'failed' || phase === 'unavailable') {
    return {
      state: 'error',
      title: desktopState?.status || 'Computer unavailable',
      detail: desktopState?.error || computer.startError || '',
      busy: false,
    };
  }
  if (computer.maintenance) {
    return {
      state: 'starting',
      title: MAINTENANCE_TITLES[computer.maintenance] || 'Starting computer…',
      detail: '',
      busy: true,
    };
  }
  if (computer.starting || computer.status?.state === 'starting') {
    return {state: 'starting', title: 'Starting computer…', detail: '', busy: true};
  }
  if (computer.startError) {
    return {
      state: 'error',
      title: 'Computer unavailable',
      detail: computer.startError,
      busy: false,
    };
  }
  return {
    state: 'idle',
    title: '',
    detail: 'No desktop is connected in this browser.',
    busy: false,
  };
}

const ScreenStage = memo(function ScreenStage({view}: {view: ScreenView}) {
  if (view.busy) {
    return <div className="screen-stage" data-state={view.state}>
      <svg className="screen-spinner" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">
        <circle className="screen-spinner-track" cx="12" cy="12" r="9"/>
        <circle className="screen-spinner-arc" cx="12" cy="12" r="9"/>
      </svg>
      <span className="screen-status-label">{view.title}</span>
      {view.detail && <span className="screen-status-detail">{view.detail}</span>}
    </div>;
  }
  return <div className="screen-stage" data-state={view.state}>
    {view.title && <span className="screen-status-label">{view.title}</span>}
    {view.detail && <p className="screen-status-detail">{view.detail}</p>}
  </div>;
});

function subscribeScreenView(listener: () => void) {
  const unsubDesktop = subscribeDesktopState(listener);
  const unsubComputer = subscribeComputer(listener);
  return () => { unsubDesktop(); unsubComputer(); };
}

function useScreenView(desktop: Bootstrap['shell']['desktop']): ScreenView {
  const key = useSyncExternalStore(
    subscribeScreenView,
    () => {
      const v = resolveScreenView(desktop, getDesktopState(), computerState());
      return `${v.state}\0${v.title}\0${v.detail}\0${v.busy ? '1' : '0'}`;
    },
    () => {
      const v = resolveScreenView(desktop, null, {status: null, starting: false, startError: '', maintenance: null, startingSince: null, updated: false});
      return `${v.state}\0${v.title}\0${v.detail}\0${v.busy ? '1' : '0'}`;
    },
  );
  const [state, title, detail, busy] = key.split('\0');
  return {state: state as ScreenVisualState, title, detail, busy: busy === '1'};
}

const ScreenViewport = memo(function ScreenViewport({desktop, screenExpanded, computerPulse, assistantOpen, desktopInPane}: {
  desktop: Bootstrap['shell']['desktop'];
  screenExpanded: boolean;
  computerPulse: number;
  assistantOpen: boolean;
  desktopInPane: boolean;
}) {
  const screenView = useScreenView(desktop);

  return <div className={'screen' + (screenExpanded ? ' expanded' : '')} id="screen" data-screen-state={screenView.state} onClick={event => {
    if ((event.target as Element).closest('button')) return;
    if (!(document.getElementById('desktop-frame') as HTMLIFrameElement).hidden) {
      dispatchRightSidebar({type: 'SET_SCREEN_EXPANDED', expanded: !screenExpanded});
    }
  }}>
    <button id="shrink-screen" className="icon shrink" type="button" title="Back to the panel" aria-label="Back to the panel"
      hidden={!screenExpanded} onClick={() => dispatchRightSidebar({type: 'SET_SCREEN_EXPANDED', expanded: false})}>×</button>
    {/* The panel's Release computer control sits under the expanded screen; this one
        forwards to it and shows only while it exists (ADR 0110 amendment 2026-10-02). */}
    <button id="release-desktop-expanded" className="secondary release-expanded" type="button" hidden={!screenExpanded}
      onClick={() => {
        (document.getElementById('release-desktop') as HTMLButtonElement | null)?.click();
        dispatchRightSidebar({type: 'SET_SCREEN_EXPANDED', expanded: false});
      }}>Release computer</button>
    {/* ADR 0110 (2026-11-14): while an agent browser step holds the input, the strip says so and
        forwards to the panel's Take control, which shows only during the step. */}
    <button id="take-control-expanded" className="secondary take-expanded" type="button" hidden={!screenExpanded}
      onClick={() => (document.getElementById('take-control') as HTMLButtonElement | null)?.click()}>The agent is using the browser · Take control</button>
    <div className="desktop-placeholder" id="desktop-placeholder"><ScreenStage view={screenView}/></div>
    <iframe
      id="desktop-frame"
      title="Your virtual computer desktop"
      sandbox="allow-scripts"
      hidden
    ></iframe>
    {screenView.state === 'connecting' && <div className="screen-connecting-overlay" aria-hidden="true"><ScreenStage view={screenView}/></div>}
    <ScreenPulse pulse={computerPulse} visible={!assistantOpen || desktopInPane}/>
  </div>;
});

export const RightSidebar = memo(function RightSidebar({
  data, csrf, assistantsOn, roomOpen, extensionAssistantOpen = false, approvalRoutes, onUnreadChange,
}: RightSidebarProps) {
  const {shell, member, notices} = data;
  const desktop = shell.desktop;
  const desktopInPane = useDesktopInPane();
  const {state, derived} = useRightSidebar();
  const {assistantOpen, activeOverlay, alertsOpen, connectorsOpen, anyOverlayOpen} = derived;
  const {assistantView, computerPulse, manageComputerOpen, panelWidth, screenExpanded} = state;

  // An extension's page may be a tab of Connections; the Account row stays.
  const [connectorsTab, setConnectorsTab] = useState<string>('connections');
  const tabPage = extensionPages().find(page => page.tab && member && page.shown(shell));

  const handleCloseOverlay = useCallback(() => closeRightSidebarOverlay(true), []);
  const handleHideDock = useCallback(() => dispatchRightSidebar({type: 'HIDE_DOCK'}), []);
  const handleOpenConnections = useCallback(() => openRightSidebarOverlay('connectors'), []);

  useEffect(() => {
    const listen = (event: Event) => {
      const detail = (event as CustomEvent<PanelDetail>).detail || {};
      dispatchRightSidebar({type: 'ASSISTANT_PANEL_EVENT', detail});
    };
    window.addEventListener(PANEL_EVENT, listen);
    return () => window.removeEventListener(PANEL_EVENT, listen);
  }, []);

  useEffect(() => {
    if (!activeOverlay) return;
    window.dispatchEvent(new CustomEvent('platform:drawer-opened', {detail: {drawer: activeOverlay}}));
    const drawerElement = document.getElementById(activeOverlay);
    if (!drawerElement) return;
    if (drawerElement.contains(document.activeElement)) { consumeOverlayOpenedByKeyboard(); return; }
    const byKeyboard = consumeOverlayOpenedByKeyboard();
    const quietFocus = (el: HTMLElement) => {
      if (byKeyboard) return;
      el.dataset.quietFocus = '';
      const clearQuiet = () => {
        delete el.dataset.quietFocus;
        el.removeEventListener('blur', clearQuiet);
        drawerElement.removeEventListener('keydown', clearQuiet, true);
      };
      el.addEventListener('blur', clearQuiet, {once: true});
      drawerElement.addEventListener('keydown', clearQuiet, {capture: true, once: true});
    };
    let focused = false;
    for (const el of drawerElement.querySelectorAll<HTMLElement>('[data-autofocus]')) {
      if (el.closest('[hidden]')) continue;
      el.focus({preventScroll: true});
      if (document.activeElement === el) { quietFocus(el); focused = true; break; }
    }
    if (!focused) {
      const visible = (el: HTMLElement) => !el.closest('[hidden]') && el.getClientRects().length > 0;
      const focusable = [...drawerElement.querySelectorAll<HTMLElement>('input:not(:disabled):not([type="hidden"]),button.secondary:not(:disabled),select:not(:disabled),textarea:not(:disabled)')].find(visible)
        || [...drawerElement.querySelectorAll<HTMLElement>('button:not(:disabled)')].find(visible);
      if (focusable) { focusable.focus({preventScroll: true}); quietFocus(focusable); }
    }
  }, [activeOverlay]);

  const hidePanel = <button id="collapse-panel" className="panel-hide" type="button" title="Hide panel" aria-label="Hide panel" onClick={handleHideDock}>Hide <span aria-hidden="true"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" focusable="false"><path d="M18 6L6 18M6 6l12 12"/></svg></span></button>;
  const panelLabel = roomOpen ? 'Room' : (assistantOpen || extensionAssistantOpen) ? 'Assistant' : 'Cloud computer';

  return <>
    <aside className="panel" id="panel" aria-label={panelLabel} aria-hidden={(anyOverlayOpen && !desktopInPane) || undefined}>
      <PanelSplitter width={panelWidth}/>
      {!assistantOpen && <div className="panel-top">
        <span className="cap panel-cap-computer">Computer</span>
        <span className="cap panel-cap-room">Room</span>
        <button id="expand-screen" className="icon" type="button" title="Expand the screen" aria-label="Expand the screen"
          onClick={() => dispatchRightSidebar({type: 'SET_SCREEN_EXPANDED', expanded: true})}>⤢</button>
        {hidePanel}
      </div>}
      {assistantOpen && <div id="panel-view-switch" className="panel-view-switch assistant-views" role="group" aria-label="Assistant panel views">
        <button type="button" aria-pressed={assistantView === 'about'} aria-controls="assistant-panel-about"
          onClick={() => dispatchRightSidebar({type: 'SET_ASSISTANT_VIEW', view: 'about'})}>About</button>
        <button type="button" aria-pressed={assistantView === 'routines'} aria-controls="assistant-panel-routines"
          onClick={() => dispatchRightSidebar({type: 'SET_ASSISTANT_VIEW', view: 'routines'})}>Routines</button>
        <button type="button" aria-pressed={assistantView === 'skills'} aria-controls="assistant-panel-skills"
          onClick={() => dispatchRightSidebar({type: 'SET_ASSISTANT_VIEW', view: 'skills'})}>Skills</button>
        {hidePanel}
        <PanelTabIndicator active={assistantView}/>
      </div>}
      <section id="computer" className="screen-card"><h2 className="visually-hidden">Your own cloud desktop.</h2>
        <ScreenViewport desktop={desktop} screenExpanded={screenExpanded} computerPulse={computerPulse} assistantOpen={assistantOpen} desktopInPane={desktopInPane}/>
        <div id="desktop-clipboard" className="desktop-actions" role="group" aria-label="Computer clipboard" hidden>
          <button id="copy-from-desktop" className="secondary" type="button" disabled>Copy from computer</button>
          <button id="paste-to-desktop" className="secondary" type="button">Paste to computer</button>
          <button id="paste-to-terminal" className="secondary" type="button">Paste to terminal</button>
          <span id="desktop-clipboard-status" className="desktop-clipboard-status" role="status" aria-live="polite" hidden></span></div>
        <div id="desktop-controls-view"></div>
        {member && <details id="manage-computer" className="manage-computer computers-panel" open={manageComputerOpen}
          onToggle={event => dispatchRightSidebar({type: 'SET_MANAGE_COMPUTER', open: (event.currentTarget as HTMLDetailsElement).open})}>
          <summary>Manage computer</summary>
          <CloudComputer csrf={csrf} open={manageComputerOpen} desktop={data.shell.desktop}
            recovery={data.account.vm_recovery_url && data.shell.desktop.configured ? {url: data.account.vm_recovery_url,
              memberId: data.account.memberships.find(item => item.selected)?.id || ''} : null}/>
        </details>}
      </section>
      {shell.rooms && <section id="room-panel" className="room-panel-column" aria-label="Room" hidden></section>}
      {assistantsOn && <>
        <section id="assistant-panel-about" className="assistant-about-panel" aria-label="About"
          hidden={!assistantOpen || assistantView !== 'about'}></section>
        <section id="assistant-panel-routines" className="routines assistant-panel-routines" aria-label="Routines"
          hidden={!assistantOpen || assistantView !== 'routines'}></section>
        <section id="assistant-panel-skills" className="bot-skills-panel assistant-panel-skills" aria-label="Skills"
          hidden={!assistantOpen || assistantView !== 'skills'}></section>
      </>}
    </aside>
    <RightSidebarDrawer id="connectors" title="Connections" open={connectorsOpen} onClose={handleCloseOverlay}>
      {tabPage?.tab?.({tab: connectorsTab, setTab: setConnectorsTab})}
      {/* The connections view stays mounted: its controller finds it by id and keeps open forms. */}
      <div id="connectors-connections" hidden={tabPage !== undefined && connectorsTab === tabPage.id}>
        {notices.connector && <p className="notice" id="connector-notice" role="status">{notices.connector}</p>}
        {(approvalRoutes || shell.mcp_write_approvals) && <div id="saved-write-approvals-container"/>}
        <div id="connections-view"></div>
      </div>
      {tabPage && connectorsTab === tabPage.id && connectorsOpen
        && <section id={`connectors-${tabPage.id}`} aria-label={tabPage.name}>{tabPage.render?.({csrf})}</section>}
    </RightSidebarDrawer>
    {shell.alerts && member && <RightSidebarDrawer id="alerts" title="Alerts" open={alertsOpen} onClose={handleCloseOverlay}>
      <AlertCenter csrf={csrf} open={alertsOpen} onUnreadChange={onUnreadChange} onOpenConnections={handleOpenConnections}/>
    </RightSidebarDrawer>}
  </>;
});
