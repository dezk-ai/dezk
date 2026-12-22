/* Right side panel: resizable splitter, tab indicator, cloud computer screen, room/assistant/agent panes. */
import {useEffect, useLayoutEffect, useRef, useState} from 'react';
import type {Bootstrap} from '../app-types';
import type {PanelView} from '../assistant-about';
import {CloudComputer, LOCKED_DESKTOP} from '../computers';
import {useDesktopInPane} from '../desktop';
import {slotText} from '../slots';
import type {PanelViewKey} from './shell';

const COMPUTER_PULSE_MS = 1050;

function ScreenPulse({pulse, visible}: {pulse: number; visible: boolean}) {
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
}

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

const PANEL_MIN = 260, PANEL_MAX = 760, PANEL_STEP = 32, PANEL_STORAGE_KEY = 'dezk.panelWidth';

export function readSavedPanelWidth(): number | null {
  try {
    const raw = Number(localStorage.getItem(PANEL_STORAGE_KEY));
    return Number.isFinite(raw) && raw >= PANEL_MIN && raw <= PANEL_MAX ? raw : null;
  } catch { return null; }
}

function savePanelWidth(width: number | null) {
  try {
    if (width === null) localStorage.removeItem(PANEL_STORAGE_KEY);
    else localStorage.setItem(PANEL_STORAGE_KEY, String(Math.round(width)));
  } catch { /* storage unavailable */ }
}

function clampPanelWidth(width: number) {
  const max = Math.min(PANEL_MAX, Math.max(PANEL_MIN, window.innerWidth - 420));
  return Math.round(Math.max(PANEL_MIN, Math.min(max, width)));
}

function PanelSplitter({width, onResize}: {width: number | null; onResize: (next: number | null) => void}) {
  const currentWidth = () => {
    const el = document.getElementById('panel');
    return el ? el.getBoundingClientRect().width : (width ?? 300);
  };
  return <div className="panel-splitter-anchor">
    <div className="pane-splitter panel-splitter" role="separator" aria-orientation="vertical" tabIndex={0}
      aria-label="Resize side panel" aria-valuemin={PANEL_MIN} aria-valuemax={PANEL_MAX}
      aria-valuenow={Math.round(width ?? 300)}
      title="Drag to resize panel (double-click to reset)"
      onDoubleClick={() => { onResize(null); savePanelWidth(null); }}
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
            onResize(latest);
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
          onResize(next);
          savePanelWidth(next);
        } else if (event.key === 'Home') {
          event.preventDefault();
          onResize(null);
          savePanelWidth(null);
        }
      }}/>
  </div>;
}

export type SidePanelProps = {
  data: Bootstrap;
  csrf: string;
  simplePanel: PanelViewKey | null;
  shownPanelView: PanelViewKey;
  panelWidth: number | null;
  onResizePanel: (next: number | null) => void;
  expanded: boolean;
  onSetExpanded: (next: boolean) => void;
  computerPulse: number;
  manageOpen: boolean;
  onSetManageOpen: (next: boolean) => void;
  assistantsOn: boolean;
  assistantOpen: boolean;
  assistantView: PanelView;
  onSetAssistantView: (view: PanelView) => void;
  assistantBot: boolean;
  roomOpen: boolean;
  skillUpdates: number;
  onShowPanelView: (view: PanelViewKey) => void;
  onHidePanel: () => void;
};

export function SidePanel({
  data, csrf, simplePanel, shownPanelView, panelWidth, onResizePanel, expanded, onSetExpanded, computerPulse,
  manageOpen, onSetManageOpen, assistantsOn, assistantOpen, assistantView, onSetAssistantView,
  assistantBot, roomOpen, skillUpdates, onShowPanelView, onHidePanel,
}: SidePanelProps) {
  const {shell, member} = data;
  const desktop = shell.desktop;
  const desktopInPane = useDesktopInPane();
  const hidePanel = <button id="collapse-panel" className="panel-hide" type="button" title="Hide panel" aria-label="Hide panel" onClick={onHidePanel}>Hide <span aria-hidden="true"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" focusable="false"><path d="M18 6L6 18M6 6l12 12"/></svg></span></button>;

  return <aside className="panel" id="panel" data-simple-panel={simplePanel} data-panel-view={assistantOpen ? undefined : shownPanelView} aria-label="Cloud computer, routines, skills, and settings">
    <PanelSplitter width={panelWidth} onResize={onResizePanel}/>
    {/* Console v2: the panel top is the Computer pane's caption row. */}
    <div className="panel-top"><span className="cap panel-cap-computer">Computer</span><span className="cap panel-cap-room">Room</span><button id="expand-screen" className="icon" type="button" title="Expand the screen" aria-label="Expand the screen" onClick={() => onSetExpanded(true)}>⤢</button>
      <button id="open-settings" className="icon" type="button" title="Agent settings" aria-label="Agent settings" onClick={() => {
        window.dispatchEvent(new CustomEvent('platform:bot-edit'));
        // Already open, the panel still answers: it scrolls into view and takes focus (GUI sweep).
        requestAnimationFrame(() => {
          const pane = document.getElementById('chat-bot-edit');
          pane?.scrollIntoView({block: 'start'});
          pane?.querySelector<HTMLElement>('input:not([type=hidden]), select, textarea, button')?.focus();
        });
      }}>⚙</button>
      {/* The owner (2026-10-28): a plain, labelled Hide button that stays in view while the panel scrolls.
        * A room has no agent tab row, so its panel top holds Hide too (owner, 2026-11-07). */}
      {(!shell.chat && !assistantOpen || roomOpen) && hidePanel}</div>
    {(shell.chat || assistantOpen) && (assistantOpen
      ? <div id="panel-view-switch" className="panel-view-switch assistant-views" role="group" aria-label="Assistant panel views">
        <button type="button" aria-pressed={assistantView === 'about'} aria-controls="assistant-panel-about"
          onClick={() => onSetAssistantView('about')}>About</button>
        <button type="button" aria-pressed={assistantView === 'routines'} aria-controls="assistant-panel-routines"
          onClick={() => onSetAssistantView('routines')}>Routines</button>
        <button type="button" aria-pressed={assistantView === 'skills'} aria-controls="assistant-panel-skills"
          onClick={() => onSetAssistantView('skills')}>Skills</button>
        {hidePanel}
        <PanelTabIndicator active={assistantView}/>
      </div>
      : <div id="panel-view-switch" className="panel-view-switch agent-views" role="group" aria-label="Agent panel views">
        <button type="button" aria-pressed={shownPanelView === 'computer'} aria-controls="computer"
          onClick={() => onShowPanelView('computer')}>Computer</button>
        <button type="button" aria-pressed={shownPanelView === 'routines'} aria-controls="chat-schedules"
          onClick={() => onShowPanelView('routines')}>Routines</button>
        <button type="button" aria-pressed={shownPanelView === 'skills'} aria-controls="chat-bot-skills"
          aria-label={skillUpdates ? `Skills, ${skillUpdates === 1 ? '1 skill has' : `${skillUpdates} skills have`} an update` : undefined}
          onClick={() => onShowPanelView('skills')}>Skills{!!skillUpdates && <span className="setup-badge num" aria-hidden="true">{skillUpdates}</span>}</button>
        <button id="edit-bot-tab" type="button" aria-pressed={shownPanelView === 'edit'} aria-controls="chat-bot-edit"
          onClick={() => window.dispatchEvent(new CustomEvent('platform:bot-edit'))}>Edit agent</button>
        {/* The owner (2026-11-02): Hide is the tab row's last item, so no tab name can run under it. */}
        {hidePanel}
        <PanelTabIndicator active={shownPanelView}/>
      </div>)}
    <section id="computer" className="screen-card"><h2 className="visually-hidden">Your own cloud desktop.</h2>
      <div className={'screen' + (expanded ? ' expanded' : '')} id="screen" onClick={event => {
        if ((event.target as Element).closest('button')) return;
        if (!(document.getElementById('desktop-frame') as HTMLIFrameElement).hidden) onSetExpanded(!expanded);
      }}>
        <button id="shrink-screen" className="icon shrink" type="button" title="Back to the panel" aria-label="Back to the panel" hidden={!expanded} onClick={() => onSetExpanded(false)}>×</button>
        {/* The panel's Release computer control sits under the expanded screen; this one
            forwards to it and shows only while it exists (ADR 0110 amendment 2026-10-02). */}
        <button id="release-desktop-expanded" className="secondary release-expanded" type="button" hidden={!expanded}
          onClick={() => { (document.getElementById('release-desktop') as HTMLButtonElement | null)?.click(); onSetExpanded(false); }}>Release computer</button>
        {/* ADR 0110 (2026-11-14): while an agent browser step holds the input, the strip says so and
            forwards to the panel's Take control, which shows only during the step. */}
        <button id="take-control-expanded" className="secondary take-expanded" type="button" hidden={!expanded}
          onClick={() => (document.getElementById('take-control') as HTMLButtonElement | null)?.click()}>The agent is using the browser · Take control</button>
        <div className="desktop-placeholder" id="desktop-placeholder"><span className="monitor" aria-hidden="true">▤</span>
          <p>{desktop.locked_down ? slotText('desktop.locked-placeholder', LOCKED_DESKTOP) : !desktop.configured ? 'The desktop isn\'t set up for your company yet. Ask whoever runs Dezk for your company.' : 'No desktop is connected in this browser.'}</p></div>
        <iframe id="desktop-frame" title="Your virtual computer desktop" sandbox="allow-scripts" hidden></iframe>
        <ScreenPulse pulse={computerPulse} visible={(!assistantOpen && shownPanelView === 'computer') || desktopInPane}/></div>
      <div id="desktop-clipboard" className="desktop-actions" role="group" aria-label="Computer clipboard" hidden>
        <button id="copy-from-desktop" className="secondary" type="button" disabled>Copy from computer</button>
        <button id="paste-to-desktop" className="secondary" type="button">Paste to computer</button>
        <button id="paste-to-terminal" className="secondary" type="button">Paste to terminal</button>
        <span id="desktop-clipboard-status" className="desktop-clipboard-status" role="status" aria-live="polite" hidden></span></div>
      <div id="desktop-controls-view"></div>
      {member && <details id="manage-computer" className="manage-computer computers-panel" open={manageOpen}
        onToggle={event => onSetManageOpen((event.currentTarget as HTMLDetailsElement).open)}>
        <summary>Manage computer</summary>
        <CloudComputer csrf={csrf} open={manageOpen} desktop={data.shell.desktop}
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
    {shell.chat && <>
      <section id="chat-bot-edit" className="bot-edit-panel" aria-label="Edit agent" hidden={shownPanelView !== 'edit'}></section>
      <section id="chat-bot-skills" className="bot-skills-panel" aria-label="Agent skills" hidden={shownPanelView !== 'skills'}><div id="chat-skills-root"></div></section>
      <section id="chat-schedules" className="routines" aria-label="Routines" hidden={shownPanelView !== 'routines'}>
        <div id="chat-job-root" hidden={assistantBot}></div>
        <div id="chat-schedule-root" hidden={assistantBot}></div>
        {shell.assistant_bots && <div id="assistant-bot-routines" hidden={!assistantBot}></div>}</section>
    </>}
  </aside>;
}
