/* Member VM restart, repair and reset (ADR 0113). The standalone application renders
 * it under Manage computer in the panel's Computer tab; the template page mounts the same controls into
 * its server-rendered section. The command identity is retry state only; the
 * server authorizes the member and the workspace.
 *
 * Feedback (owner, 2026-10-21: "Restart computer gives zero feedback"): choosing an
 * action shows its confirmation under the buttons and moves focus there; a running
 * request shows a progress block with the elapsed time; the result is a visible
 * success, retry or failure message. A running request is sent as the browser event
 * `platform-computer-maintenance`, so other views of the same computer can say so and
 * hold their own start controls. That is presentation only, not a lock. */
import {createRoot} from 'react-dom/client';
import {useEffect, useId, useRef, useState, type ReactNode} from 'react';
import {useClock, useOnScreen} from './clock-store';
import {slotText} from './slots';

export type RecoveryMode = 'repair' | 'reset' | 'restart';
export const MAINTENANCE_EVENT = 'platform-computer-maintenance';
type Outcome = {kind: 'success' | 'retry' | 'failure'; text: string};

const ACTION: Record<RecoveryMode, string> = {restart: 'Restart computer', repair: 'Repair system', reset: 'Reset computer'};
export const RUNNING: Record<RecoveryMode, string> = {restart: 'Restarting your computer…', repair: 'Repairing your computer…',
  reset: 'Resetting your computer…'};
const EXPECT: Record<RecoveryMode, string> = {
  restart: 'This usually takes about a minute. You can keep this page open.',
  repair: 'This can take several minutes. You can keep this page open.',
  reset: 'This can take several minutes. You can keep this page open.'};
const UNCONFIRMED = 'The outcome could not be confirmed. Retry this same request.';

/* The mode of the request that runs in this page, for a view that mounts while it runs. */
let running: RecoveryMode | null = null;
export function runningRecovery() { return running; }
function announce(mode: RecoveryMode | null) {
  running = mode;
  window.dispatchEvent(new CustomEvent(MAINTENANCE_EVENT, {detail: {mode}}));
}

const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;

// A `computer.action` entry adds its choice to the same row (extra), closes an open confirmation when its choice opens
// (dismiss changes), and hears when a control is chosen (onChoose), so one confirmation shows at a time. With a choice
// in the row, the text entry `computer.maintenance-wait` replaces the whole wait sentence.
const WAIT = 'Wait for any open desktop or agent turn to finish before restarting, repairing, or resetting.';
type RecoveryProps = {url: string; csrf: string; memberId: string;
  extra?: ReactNode; dismiss?: number; onChoose?: () => void};
function VmRecoveryControls({url, csrf, memberId, extra, dismiss = 0, onChoose}: RecoveryProps) {
  const key = 'vm-recovery.' + memberId;
  const ids = useId();
  const [saved] = useState<{mode: RecoveryMode; command: string} | null>(() => {
    try {
      const value = JSON.parse(localStorage.getItem(key) || 'null');
      return value && ['repair', 'reset', 'restart'].includes(value.mode) && typeof value.command === 'string' ? value : null;
    } catch (_) { return null; }
  });
  const [mode, setMode] = useState<RecoveryMode | null>(saved?.mode || null);
  const [confirmation, setConfirmation] = useState(saved?.mode === 'restart' ? 'RESTART' : '');
  const [command, setCommand] = useState<string | null>(saved?.command || null);
  const [busy, setBusy] = useState<RecoveryMode | null>(null);
  const [started, setStarted] = useState(0);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const panel = useRef<HTMLDivElement>(null);
  const action = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const result = useRef<HTMLDivElement>(null);
  const [display, shown] = useOnScreen<HTMLParagraphElement>();
  const elapsed = useClock(at => busy ? Math.max(0, Math.round((at - started) / 1000)) : 0, !!busy && shown);
  const [focusPanel, setFocusPanel] = useState(0);
  const [focusResult, setFocusResult] = useState(0);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    if (dismiss && !busy && !command) { setMode(null); setConfirmation(''); setOutcome(null); }
  }, [dismiss]);

  // Choosing an action brings its confirmation into view and moves focus to its next step.
  useEffect(() => {
    if (!focusPanel || !panel.current) return;
    panel.current.scrollIntoView?.({block: 'nearest'});
    (input.current || action.current)?.focus({preventScroll: true});
  }, [focusPanel]);
  // A finished request shows its result, and takes focus when the pressed button lost it.
  useEffect(() => {
    if (!focusResult || !result.current) return;
    result.current.scrollIntoView?.({block: 'nearest'});
    const active = document.activeElement;
    if (!active || active === document.body || !active.isConnected) result.current.focus({preventScroll: true});
  }, [focusResult]);
  useEffect(() => {
    if (!busy) return;
    // The progress block shows below the confirmation; on a short screen it is brought into view.
    result.current?.scrollIntoView?.({block: 'nearest'});
  }, [busy]);

  async function submit() {
    if (!mode || confirmation !== mode.toUpperCase() || busy) return;
    const id = command || crypto.randomUUID();
    try { localStorage.setItem(key, JSON.stringify({mode, command: id})); } catch (_) { /* Storage is optional. */ }
    setCommand(id); setBusy(mode); setStarted(Date.now()); setOutcome(null);
    announce(mode);
    let next: Outcome = {kind: 'retry', text: UNCONFIRMED}, finished = false;
    try {
      const response = await fetch(url, {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
        body: JSON.stringify({mode, command: id, confirmation})});
      const value = await response.json();
      if (value.status && (value.mode !== mode || value.command !== id)) {
        next = {kind: 'retry', text: UNCONFIRMED};
      } else if (response.ok && value.status === 'completed') {
        finished = true;
        next = {kind: 'success', text: mode === 'restart'
          ? 'Computer restarted. Open the desktop above to continue. Files and browser sign-ins were preserved.'
          : mode === 'reset' ? 'Computer reset. Its files and browser sign-ins are gone.'
          : 'System repair completed. Verified home files were preserved.'};
      } else if (value.status === 'failed') {
        finished = true;
        next = {kind: 'failure', text: 'Recovery failed. Your computer remains unavailable until its state is checked.'};
      } else if (value.status === 'in_progress' || value.status === 'unresolved') {
        next = {kind: 'retry', text: 'We’re still checking whether it finished. Choose Retry; it won’t repeat the work.'};
      } else if (value.status === 'busy') {
        next = {kind: 'retry', text: 'Your computer is in use. Release any open desktop, including this tab, and wait for active agent turns to finish. Then retry.'};
      } else if (value.error) {
        next = {kind: 'retry', text: String(value.error)};
      }
    } catch (_) { /* The outcome stays unconfirmed; the same command can be retried. */ }
    if (finished) {
      try { localStorage.removeItem(key); } catch (_) { /* Storage is optional. */ }
    }
    announce(null);
    if (!mounted.current) return;
    setBusy(null); setOutcome(next);
    if (finished) setCommand(null);
    if (next.kind === 'success') { setMode(null); setConfirmation(''); }
    setFocusResult(value => value + 1);
  }
  function choose(next: RecoveryMode) {
    if (busy || command) return;
    setMode(next); setConfirmation(next === 'restart' ? 'RESTART' : ''); setCommand(null); setOutcome(null);
    onChoose?.();
    setFocusPanel(value => value + 1);
  }
  const heading = ids + '-heading', panelId = ids + '-panel';
  const phase = busy ? 'busy' : outcome?.kind || 'idle';
  return <>
    <p className="eyebrow" id="vm-recovery-title">MAINTENANCE</p>
    <p className="muted small">{extra ? slotText('computer.maintenance-wait', WAIT) : WAIT}</p>
    <div className="desktop-actions vm-recovery-modes" role="group" aria-label="Choose a computer control">
      {(['restart', 'repair', 'reset'] as const).map(item => <button key={item} className="secondary" type="button"
        aria-pressed={mode === item} aria-controls={mode === item ? panelId : undefined}
        disabled={!!busy || !!command && mode !== item} onClick={() => choose(item)}>{ACTION[item]}</button>)}
      {extra}
    </div>
    {mode && <div className="vm-recovery-confirm" id={panelId} ref={panel} role="group" aria-labelledby={heading}>
      <h4 id={heading}>{command ? `${ACTION[mode]}: retry the same request` : `${ACTION[mode]}?`}</h4>
      <p className="small">{mode === 'restart'
        ? 'Restart closes open apps and starts your computer with current network settings. Files, installed software, and browser sign-ins stay. Save your work first; unsaved changes can be lost.'
        : mode === 'reset'
        ? 'Reset erases the computer’s files, installed software, browser profiles, and browser sign-ins. Platform chats, connector grants, and scheduled routines remain.'
        : 'Repair reinstalls the computer’s system and keeps your verified home files. It can fail if those files cannot be verified.'}</p>
      {mode !== 'restart' && <><label htmlFor="vm-recovery-confirm">Type {mode === 'reset' ? 'RESET' : 'REPAIR'} to confirm</label>
      <input id="vm-recovery-confirm" ref={input} value={confirmation} autoComplete="off" onChange={event => setConfirmation(event.target.value)} disabled={!!busy}/></>}
      <div className="desktop-actions">
        <button type="button" ref={action} className={mode === 'reset' ? 'danger' : undefined} disabled={!!busy || confirmation !== mode.toUpperCase()}
          onClick={() => void submit()}>{command ? 'Retry same request' : mode === 'restart' ? 'Restart now' : mode === 'reset' ? 'Erase and reinstall computer' : 'Repair system'}</button>
        {!command && <button type="button" className="quiet" disabled={!!busy}
          onClick={() => {setMode(null); setConfirmation(''); setOutcome(null);}}>Cancel</button>}
      </div>
    </div>}
    <div className={'vm-recovery-outcome ' + phase} ref={result} tabIndex={-1} aria-busy={busy ? true : undefined}>
      {busy && <span className="vm-recovery-pulse" aria-hidden="true"/>}
      {outcome && !busy && <span className="vm-recovery-mark" aria-hidden="true">
        {outcome.kind === 'success' ? '✓' : outcome.kind === 'failure' ? '✕' : '!'}</span>}
      <div className="vm-recovery-outcome-body">
        <p role="status" className="vm-recovery-headline">{busy ? RUNNING[busy] : outcome && outcome.kind !== 'failure' ? outcome.text : ''}</p>
        {!busy && outcome?.kind === 'failure' && <p role="alert" className="vm-recovery-headline">{outcome.text}</p>}
        {busy && <>
          <p className="small">{EXPECT[busy]}</p>
          <p ref={display} className="small num vm-recovery-elapsed">Elapsed <span>{clock(elapsed)}</span></p></>}
        {!busy && outcome?.kind === 'retry' && command && <p className="small">Retry sends the same request again; it does not start a second one.</p>}
        {!busy && outcome?.kind === 'failure' && <p className="small">If it stays unavailable, ask your company administrator.</p>}
      </div>
    </div>
  </>;
}

export function VmRecovery(props: RecoveryProps) {
  return <section id="vm-recovery" aria-labelledby="vm-recovery-title"><VmRecoveryControls {...props}/></section>;
}

/* Replace the template section's static placeholder with the live controls. */
export function mountVmRecovery(section: HTMLElement, csrf: string) {
  const {url, member} = section.dataset;
  if (!url || !member) return null;
  const root = createRoot(section);
  root.render(<VmRecoveryControls url={url} csrf={csrf} memberId={member}/>);
  return {clear() { root.unmount(); }};
}

/* ADR 0231: the host moves the computer onto a new system base. Before the move the
 * member is told what the next start changes; after it, one notice says it finished
 * or failed. A finished or failed notice is shown once per move: hiding it is kept
 * in this browser by the move's command. */
export type SystemUpdate = {status: 'pending' | 'completed' | 'failed'; command: string | null} | null;
const KEPT = 'Your files, browser sign-ins, chats and connections stay.';
const REMOVED = 'Programs installed with the system package manager are removed, and Python packages must be installed again.';
const SEEN = 'system-update-seen';

export function systemUpdateOf(value: unknown): SystemUpdate {
  const item = value as {status?: unknown; command?: unknown} | null;
  return item && ['pending', 'completed', 'failed'].includes(item.status as string)
    && (item.command === null || typeof item.command === 'string') ? item as SystemUpdate : null;
}

export function SystemUpdateNotice({update, repairHint}: {update: SystemUpdate; repairHint: string}) {
  const [hidden, setHidden] = useState(() => {
    try { return !!update?.command && localStorage.getItem(SEEN) === update.command; } catch (_) { return false; }
  });
  useEffect(() => {
    try { setHidden(!!update?.command && localStorage.getItem(SEEN) === update.command); } catch (_) { setHidden(false); }
  }, [update?.command]);
  if (!update || hidden) return null;
  const hide = () => {
    try { if (update.command) localStorage.setItem(SEEN, update.command); } catch (_) { /* Storage is optional. */ }
    setHidden(true);
  };
  if (update.status === 'pending') return <div className="notice system-update" role="status">
    <p><strong>Your computer’s system will be updated the next time it starts.</strong></p>
    <p className="small">{REMOVED} {KEPT} After the update, install the packages you need again.</p></div>;
  if (update.status === 'completed') return <div className="notice system-update" role="status">
    <p><strong>Your computer’s system was updated.</strong></p>
    <p className="small">{REMOVED} {KEPT} Install the packages you need again.</p>
    <button type="button" className="quiet" onClick={hide}>Hide this message</button></div>;
  return <div className="notice system-update error" role="alert">
    <p><strong>Your computer’s system update did not finish.</strong></p>
    <p className="small">Your computer was not changed. {repairHint}</p>
    <button type="button" className="quiet" onClick={hide}>Hide this message</button></div>;
}

/* The start screen reads the notice once; the computer view passes the value it already reads. */
export function useSystemUpdate(): SystemUpdate {
  const [update, setUpdate] = useState<SystemUpdate>(null);
  useEffect(() => {
    const once = new AbortController();
    fetch('/desktop/api/computer', {method: 'POST', credentials: 'same-origin', signal: once.signal})
      .then(response => response.ok ? response.json() : null)
      // Only a notice changes the screen; an idle start screen renders nothing more (idle budget).
      .then(value => { const next = systemUpdateOf(value?.system_update); if (!once.signal.aborted && next) setUpdate(next); })
      .catch(() => undefined);
    return () => once.abort();
  }, []);
  return update;
}
