import {useEffect, useState, useSyncExternalStore} from 'react';
import {createRoot} from 'react-dom/client';
import {useDesktopClipboard} from './desktop/clipboard';
import type {DesktopControlsState, DesktopPhase} from './desktop/types';
import {paneRoom} from './pane-spec';
import {openBeside} from './pane-state';
import {SystemUpdateNotice, useSystemUpdate} from './vm-recovery';

export type {DesktopControlsState, DesktopPhase};

type DesktopActions = {
  open: () => void;
  cancel: () => void;
  watch: () => void;
  hide: () => void;
  take: () => void;
  use: () => void;
  release: () => void;
  shortcut: (name: string) => void;
};

type DesktopStoreSnapshot = {
  state: DesktopControlsState;
  actions: DesktopActions;
} | null;

let desktopSnapshot: DesktopStoreSnapshot = null;
const desktopListeners = new Set<() => void>();
const subscribeDesktop = (listener: () => void) => {
  desktopListeners.add(listener);
  return () => { desktopListeners.delete(listener); };
};
function emitDesktop(next: DesktopStoreSnapshot) {
  desktopSnapshot = next;
  for (const listener of desktopListeners) listener();
}

let inPaneState = false;
const inPaneListeners = new Set<() => void>();
const subscribeInPane = (listener: () => void) => {
  inPaneListeners.add(listener);
  return () => { inPaneListeners.delete(listener); };
};
export function setDesktopInPane(value: boolean) {
  if (inPaneState === value) return;
  inPaneState = value;
  for (const listener of inPaneListeners) listener();
}
export function useDesktopInPane() {
  return useSyncExternalStore(subscribeInPane, () => inPaneState, () => false);
}

export function subscribeDesktopState(listener: () => void) {
  return subscribeDesktop(listener);
}

export function getDesktopState(): DesktopControlsState | null {
  return desktopSnapshot?.state ?? null;
}

function useWideForPane() {
  const [wide, setWide] = useState(() => typeof window !== 'undefined' && paneRoom(window.innerWidth) > 0);
  useEffect(() => {
    const update = () => setWide(paneRoom(window.innerWidth) > 0);
    window.addEventListener('resize', update);
    return () => window.removeEventListener('resize', update);
  }, []);
  return wide;
}

const shortcuts = [
  ['browser', 'Browser'], ['files', 'Files'], ['terminal', 'Terminal'],
  ['address', 'Address bar'], ['close-window', 'Close window'],
];

function DesktopControls({state, actions, inPane = false, onManage}: {state: DesktopControlsState; actions: DesktopActions; inPane?: boolean; onManage?: () => void}) {
  const openLabel = state.phase === 'busy' ? 'Try again' : state.phase === 'failed' ? 'Try opening again'
    : state.phase === 'ended' ? 'Reconnect desktop' : 'Open desktop';
  const starting = state.phase === 'starting' || state.phase === 'connecting';
  const update = useSystemUpdate();
  const desktopInPane = useDesktopInPane();
  const wideForPane = useWideForPane();
  const clipboard = useDesktopClipboard();
  const id = (name: string) => (inPane ? undefined : name);
  return <div className="desktop-controls" data-phase={state.phase}>
    {update && <SystemUpdateNotice update={update} repairHint="To try again, open your computer settings and choose Repair system."/>}
    <p className="caption"><span id={id('screen-caption')}>{state.caption}</span> · <span className="status" id={id('desktop-status')} role="status">{state.status}</span></p>
    {inPane && clipboard.visible && <div className="desktop-actions pane-desktop-clipboard" role="group" aria-label="Computer clipboard">
      <button className="secondary" type="button" disabled={!clipboard.canCopy} onClick={clipboard.copy}>Copy from computer</button>
      <button className="secondary" type="button" onClick={clipboard.paste}>Paste to computer</button>
      <button className="secondary" type="button" onClick={clipboard.terminal}>Paste to terminal</button>
      {clipboard.status && <span className="desktop-clipboard-status" role="status" aria-live="polite">{clipboard.status}</span>}
    </div>}
    {state.shortcuts && <div id={id('desktop-shortcuts')} className="desktop-actions" role="group" aria-label="Desktop shortcuts">
      {shortcuts.map(([name, label]) => <button key={name} className="secondary" type="button"
        onMouseDown={event => event.preventDefault()} onClick={() => actions.shortcut(name)}>{label}</button>)}
    </div>}
    <div className="desktop-actions">
      {starting && <button id={id('cancel-desktop')} className="secondary" type="button"
        onClick={actions.cancel}>Cancel</button>}
      {!starting && state.phase !== 'ready' && state.phase !== 'watching' && !state.botAvailable && <button id={id('connect-desktop')} className="secondary" type="button" disabled={!state.canOpen}
        onClick={actions.open}>{openLabel}</button>}
      {state.canTake && <button id={id('take-control')} className="secondary" type="button"
        onClick={actions.take}>Take control</button>}
      {state.canUse && <button id={id('use-computer')} className="secondary" type="button"
        onClick={actions.use}>Use computer</button>}
      {state.phase === 'ready' && <button id={id('release-desktop')} className="secondary" type="button"
        title="Hand the computer back to the agent"
        onClick={actions.release}>Release computer</button>}
      {state.canWatch && <button id={id('watch-bot')} className="secondary" type="button"
        onClick={actions.watch}>Watch agent</button>}
      {state.canHide && <button id={id('hide-watch')} className="secondary" type="button"
        onClick={actions.hide}>Hide view</button>}
      {inPane && onManage && <button type="button" className="secondary"
        onClick={onManage}>Manage computer</button>}
      {!inPane && !desktopInPane && wideForPane && state.phase !== 'unavailable' && <button id="open-computer-beside" className="quiet small-button" type="button"
        onClick={() => openBeside({kind: 'desktop'})}>Open beside</button>}
    </div>
    {state.canOpen && ['off', 'busy', 'ended'].includes(state.phase) &&
      <p className="muted small">If another browser controls this computer, opening here transfers control after its session closes.</p>}
    {state.note && <p className="muted small" id={id('desktop-note')}>{state.note}</p>}
  </div>;
}

export function DesktopPaneControls({onManage}: {onManage?: () => void}) {
  const snapshot = useSyncExternalStore(subscribeDesktop, () => desktopSnapshot, () => null);
  if (!snapshot) return null;
  return <div className="pane-desktop-controls"><DesktopControls state={snapshot.state} actions={snapshot.actions} inPane onManage={onManage}/></div>;
}

export function mountDesktopControls(container: HTMLElement, initial: DesktopControlsState, actions: DesktopActions) {
  const root = createRoot(container);
  let state = initial;
  const render = () => {
    emitDesktop({state, actions});
    root.render(<DesktopControls state={state} actions={actions}/>);
  };
  render();
  return {
    update(changes: Partial<DesktopControlsState>) { state = {...state, ...changes}; render(); },
    clear() { emitDesktop(null); root.render(null); },
  };
}
