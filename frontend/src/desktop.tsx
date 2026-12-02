import {createRoot} from 'react-dom/client';
import {SystemUpdateNotice, useSystemUpdate} from './vm-recovery';

export type DesktopPhase = 'off' | 'starting' | 'connecting' | 'ready' | 'watching' | 'releasing' | 'ended' | 'busy' | 'failed' | 'unavailable';

export type DesktopControlsState = {
  caption: string;
  status: string;
  note: string;
  error: string;
  phase: DesktopPhase;
  canOpen: boolean;
  canWatch: boolean;
  canHide: boolean;
  botAvailable: boolean;
  canTake: boolean;
  canUse: boolean;
  shortcuts: boolean;
};

type DesktopActions = {
  open: () => void;
  watch: () => void;
  hide: () => void;
  take: () => void;
  use: () => void;
  release: () => void;
  shortcut: (name: string) => void;
};

const shortcuts = [
  ['browser', 'Browser'], ['files', 'Files'], ['terminal', 'Terminal'],
  ['address', 'Address bar'], ['close-window', 'Close window'],
];

function DesktopControls({state, actions}: {state: DesktopControlsState; actions: DesktopActions}) {
  const openLabel = state.phase === 'busy' ? 'Try again' : state.phase === 'failed' ? 'Try opening again'
    : state.phase === 'ended' ? 'Reconnect desktop' : 'Open desktop';
  const update = useSystemUpdate();
  return <div className="desktop-controls" data-phase={state.phase}>
    {update && <SystemUpdateNotice update={update} repairHint="To try again, open your computer settings and choose Repair system."/>}
    <p className="caption"><span id="screen-caption">{state.caption}</span> · <span className="status" id="desktop-status" role="status">{state.status}</span></p>
    {state.shortcuts && <div id="desktop-shortcuts" className="desktop-actions" role="group" aria-label="Desktop shortcuts">
      {shortcuts.map(([name, label]) => <button key={name} className="secondary" type="button"
        onMouseDown={event => event.preventDefault()} onClick={() => actions.shortcut(name)}>{label}</button>)}
    </div>}
    <div className="desktop-actions">
      {state.phase !== 'ready' && state.phase !== 'watching' && !state.botAvailable && <button id="connect-desktop" className="secondary" type="button" disabled={!state.canOpen}
        onClick={actions.open}>{openLabel}</button>}
      {state.canTake && <button id="take-control" className="secondary" type="button"
        onClick={actions.take}>Take control</button>}
      {state.canUse && <button id="use-computer" className="secondary" type="button"
        onClick={actions.use}>Use computer</button>}
      {state.phase === 'ready' && <button id="release-desktop" className="secondary" type="button"
        title="Hand the computer back to the agent"
        onClick={actions.release}>Release computer</button>}
      {state.canWatch && <button id="watch-bot" className="secondary" type="button"
        onClick={actions.watch}>Watch agent</button>}
      {state.canHide && <button id="hide-watch" className="secondary" type="button"
        onClick={actions.hide}>Hide view</button>}
    </div>
    {state.canOpen && ['off', 'busy', 'ended'].includes(state.phase) &&
      <p className="muted small">If another browser controls this computer, opening here transfers control after its session closes.</p>}
    {state.note && <p className="muted small" id="desktop-note">{state.note}</p>}
    {state.error && <p className="error" id="desktop-error" role="alert">{state.error}</p>}
  </div>;
}

export function mountDesktopControls(container: HTMLElement, initial: DesktopControlsState, actions: DesktopActions) {
  const root = createRoot(container);
  let state = initial;
  const render = () => root.render(<DesktopControls state={state} actions={actions}/>);
  render();
  return {
    update(changes: Partial<DesktopControlsState>) { state = {...state, ...changes}; render(); },
    clear() { root.render(null); },
  };
}
