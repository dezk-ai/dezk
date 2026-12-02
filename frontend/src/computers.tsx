/* The cloud computer of the panel's Computer tab. docs/editions.md (amendment of 2026-11-26): an extension adds cards to it
 * (`computer.card`) and the choices of the Maintenance row (`computer.action`); the open edition adds none. */
import {Fragment, useEffect, useState, type ReactNode} from 'react';
import {MAINTENANCE_EVENT, RUNNING, runningRecovery, SystemUpdateNotice, systemUpdateOf, VmRecovery, type RecoveryMode} from './vm-recovery';
import {Slot, slotText, useSlot} from './slots';
import {poll} from './polling';

/* docs/editions.md: the company security settings turn the desktop off. */
export const LOCKED_DESKTOP = 'Desktop access is turned off in the company security settings.';

type Resources = {profile: string; memory_mib: number; vcpus: number; disk_mib: number};
type DesktopInfo = {configured: boolean; provisioned: boolean; locked_down: boolean; state: string; resources?: Resources | null};
/** The props of a `computer.card` entry: the page (`cloud`, the Computer tab), the CSRF token, and whether the page is open. */
export type ComputerCard = {place: 'cloud'; csrf: string; open: boolean};
/** What a `computer.action` entry's hook gives the Maintenance row. The hook takes {csrf, memberId, maintenance}. Its
 * button joins the row, a change of `dismiss` closes an open confirmation, and `close` closes its panel. */
export type ComputerAction = {button: ReactNode; panel: ReactNode; dismiss: number; close: () => void};
function useComputerActions(props: {csrf: string; memberId: string; maintenance: boolean}) {
  const actions = useSlot('computer.action').filter(entry => entry.hook).map(entry => ({id: entry.id, ...entry.hook!(props) as ComputerAction}));
  return {button: actions.length ? actions.map(action => <Fragment key={action.id}>{action.button}</Fragment>) : null,
    panel: actions.map(action => <Fragment key={action.id}>{action.panel}</Fragment>),
    dismiss: actions.reduce((total, action) => total + action.dismiss, 0), close: () => actions.forEach(action => action.close())};
}
const size = (mib: number) => mib >= 1024 ? `${+(mib / 1024).toFixed(1)} GiB` : `${mib} MiB`;

/** The cloud computer's status, an extension's cards and maintenance, under Manage computer in the panel's Computer tab. */
export function CloudComputer({csrf, open, desktop, recovery}: {csrf: string; open: boolean; desktop: DesktopInfo;
    recovery: {url: string; memberId: string} | null}) {
  const resources = desktop.resources;
  const [live, setLive] = useState<{state: string; mode: string | null; system_update?: unknown} | null>(null);
  // A restart, repair, or reset that this page sent and that has not answered yet (ADR 0113).
  const [maintenance, setMaintenance] = useState<RecoveryMode | null>(runningRecovery);
  const [checked, setChecked] = useState(0);
  const actions = useComputerActions({csrf, memberId: recovery?.memberId || '', maintenance: !!maintenance});
  useEffect(() => {
    const changed = (event: Event) => {
      setMaintenance((event as CustomEvent<{mode: RecoveryMode | null}>).detail?.mode ?? null);
      setChecked(value => value + 1);
    };
    window.addEventListener(MAINTENANCE_EVENT, changed);
    return () => window.removeEventListener(MAINTENANCE_EVENT, changed);
  }, []);
  // The read-only computer state; it is read again every 5 s while a request runs and once when it ends.
  useEffect(() => {
    if (!open || !desktop.provisioned) return;
    const read = (signal: AbortSignal) => fetch('/desktop/api/computer', {method: 'POST', credentials: 'same-origin', signal})
      .then(response => response.ok ? response.json() : Promise.reject(response.status))
      .then(value => { if (!signal.aborted && value && typeof value.state === 'string') setLive(value); })
      .catch(() => { if (!signal.aborted) setLive(null); });
    if (maintenance) return poll(read, {intervalMs: 5000, wakeOnFocus: false}).stop;
    const once = new AbortController();
    void read(once.signal);
    return () => once.abort();
  }, [open, desktop.provisioned, maintenance, checked]);
  const label = maintenance ? RUNNING[maintenance].replace(' your computer', '') + (live ? live.state === 'asleep' ? ' · asleep' : ' · awake' : '') : !desktop.provisioned ? 'Not set up' : !live ? 'Status unavailable'
    : live.state === 'asleep' ? 'Asleep' : live.mode === 'automated' ? 'Awake · agent working' : 'Awake · desktop open';
  // Cards in the order a member needs them: state, an extension's `computer.card` entries, then the rare and destructive
  // maintenance actions; shared apps, pages and files are on the Shared page. An empty card is hidden by CSS.
  return <div className="bot-computer-pane">
    <p className="muted">The cloud computer your agents work in. All your agents share it; it sleeps when idle and wakes for a turn or when you open it.</p>
    <section className="computer-card" aria-label="Cloud computer">
      <p className="eyebrow">STATUS</p>
      <div className="row-main"><span className={'pill ' + (maintenance ? 'maintenance' : live?.state === 'awake' ? 'ok' : '')} role="status">
        {maintenance && <span className="vm-recovery-pulse small" aria-hidden="true"/>}{label}</span>
        {resources && <span className="muted small computer-size">{resources.vcpus} vCPU · {size(resources.memory_mib)} memory · {size(resources.disk_mib)} disk</span>}</div>
      {!resources && <p className="muted small">Size details aren't available for your company.</p>}
      {desktop.locked_down && <p className="muted small">{slotText('computer.locked-note', LOCKED_DESKTOP)}</p>}
      <SystemUpdateNotice update={systemUpdateOf(live?.system_update)} repairHint="To try again, choose Repair system below."/>
    </section>
    <div className="computer-card computer-network"><Slot name="computer.card" props={{place: 'cloud', csrf, open}}/></div>
    {recovery && <section className="computer-card" aria-label="Maintenance">
      <VmRecovery url={recovery.url} csrf={csrf} memberId={recovery.memberId} extra={actions.button} dismiss={actions.dismiss} onChoose={actions.close}/>
      {actions.panel}
    </section>}
  </div>;
}
