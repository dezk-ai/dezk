/* Owner request 2026-10-23 (ADR 0178 top bar): the state of the member's own computer, next to
 * the live indicator. The chip reads the state from the one computer controller (computer-state.ts)
 * and joins the Files session; it adds no server route and no second poller. Off, a click starts
 * the computer through the Files start control, which keeps its own checks and shows a refusal. On or
 * starting, a click opens the Computer panel; after a refused or failed start, it opens Manage computer. The page grants nothing: the edge and the host
 * check every status read and every start. This is an application convenience, not a guard.
 * The chip shows only where the view has a bot that uses this computer: not in a room, not in
 * the Admin assistant or an assistant of an extension, and not on the company pages. */
import {useEffect, useId, useRef, useState} from 'react';
import {retryComputerSession, startComputerFromChip, useComputerSnapshot, type ComputerSnapshot} from './workspace-files';
import {checkComputerSoon, checkComputerFirst, COMPUTER_UPDATED, dismissComputerUpdate, START_LATE, START_WAIT_MS} from './computer-state';
import {usePhone} from './media-queries';

export type ChipKind = 'checking' | 'on' | 'starting' | 'off' | 'unavailable';
/* label is the short word beside the icon (shown in capitals, as LIVE is); text is the full state for the phone popover. */
type Chip = {kind: ChipKind; label: string; text: string; word: string; reason: string; start: boolean; manage?: boolean};
const MAINTENANCE = {restart: ['Restarting', 'Restarting…', 'restarting'], repair: ['Repairing', 'Repairing…', 'repairing'],
  reset: ['Resetting', 'Resetting…', 'resetting']} as const;
const UNREAD = 'The state of your computer cannot be read now.';

export function chipOf(s: ComputerSnapshot, waiting: boolean, now = performance.now()): Chip {
  const state = s.status?.state;
  if (s.maintenance) {
    const [label, text, word] = MAINTENANCE[s.maintenance];
    return {kind: 'starting', label, text, word, reason: '', start: false};
  }
  if (state === 'awake' && !waiting) return {kind: 'on', label: 'On', text: 'Computer on', word: 'on', reason: '', start: false};
  // A start that this window sent, or one that the status reports, shows as Starting until the
  // start time limit; only a refusal, a failed start, or that limit shows as unavailable.
  if (state === 'starting' && !waiting && s.startingSince !== null && now - s.startingSince > START_WAIT_MS)
    return {kind: 'unavailable', label: 'Unavailable', text: 'Computer unavailable', word: 'unavailable', reason: START_LATE, start: false};
  if (s.starting && state !== 'awake' || state === 'starting') return {kind: 'starting', label: 'Starting', text: 'Starting…', word: 'starting', reason: '', start: false};
  if (s.signIn) return {kind: 'unavailable', label: 'Unavailable', text: 'Computer unavailable', word: 'unavailable', reason: 'Your sign-in changed. Reload the page.', start: false};
  // After a refused or failed start, a click opens Manage computer (Restart, Repair, Reset), not one more start.
  if (state === 'asleep' && !waiting) return s.startError
    ? {kind: 'unavailable', label: 'Unavailable', text: 'Computer unavailable', word: 'unavailable', reason: s.startError, start: false, manage: true}
    : {kind: 'off', label: 'Off', text: 'Computer off', word: 'off', reason: '', start: true};
  if (s.error && !s.csrf) return {kind: 'unavailable', label: 'Unavailable', text: 'Computer unavailable', word: 'unavailable', reason: s.error, start: false};
  if (state === 'unavailable' && !waiting) return {kind: 'unavailable', label: 'Unavailable', text: 'Computer unavailable', word: 'unavailable', reason: UNREAD, start: false};
  return {kind: 'checking', label: '…', text: 'Computer…', word: 'checking', reason: '', start: false};
}

const TIP: Record<ChipKind, string> = {
  on: 'Your computer is on. Select to open it.',
  starting: 'Your computer is starting. Select to open it.',
  off: 'Your computer is off. Select to start it.',
  unavailable: '',
  checking: 'Checking your computer.',
};

/* One monitor icon for every state, drawn in currentColor. The state shows as the colour and as
 * the dot on its corner: a dot that pulses like the LIVE mark when on, a dot that fades slowly
 * while starting, a hollow dot when off, a square when unavailable, and a faint hollow dot before
 * the first status. The icon is decoration; the accessible name carries the state. */
function ComputerIcon({pulse = false}: {pulse?: boolean}) {
  return <span className="computer-chip-icon" aria-hidden="true">
    <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" focusable="false">
      <rect x="1.25" y="2.25" width="13.5" height="9" rx="1.5"/><path d="M8 11.25v2.5M5 14h6"/></svg>
    <span className={'computer-chip-dot' + (pulse ? ' pulse' : '')}></span></span>;
}

/* True while the main view has a bot of this member: no room and no assistant is open, and the member has a bot. */
function useBotView() {
  const read = () => {
    const classes = document.body.classList;
    const bots = (window as Window & {__platformBots?: {bots: unknown[]}}).__platformBots?.bots;
    return Boolean(bots?.length) && !['room-open', 'assistant-open', 'extension-assistant-open'].some(name => classes.contains(name));
  };
  const [shown, setShown] = useState(read);
  useEffect(() => {
    const update = () => setShown(read());
    const observer = new MutationObserver(update);
    observer.observe(document.body, {attributes: true, attributeFilter: ['class']});
    window.addEventListener('platform-bots', update);
    update();
    return () => { observer.disconnect(); window.removeEventListener('platform-bots', update); };
  }, []);
  return shown;
}

export function ComputerChip({csrf, hidden = false, onOpen}: {csrf: string; hidden?: boolean; onOpen: () => void}) {
  const snapshot = useComputerSnapshot(csrf);
  const botView = useBotView();
  const shown = botView && !hidden;
  const phone = usePhone();
  const [details, setDetails] = useState(false);
  const popover = useId();
  const root = useRef<HTMLSpanElement>(null);
  // While the chip is hidden the poll does not ask, so the last status is old: read it again when the chip shows.
  // The Files store makes a new snapshot on each change, so the next one carries a new read.
  const [waitFor, setWaitFor] = useState<ComputerSnapshot | null>(null);
  useEffect(() => {
    if (!shown) { setDetails(false); return; }
    if (checkComputerSoon()) setWaitFor(snapshot);
  }, [shown]);
  // 2026-11-03: the chip can ride in the agent float, which shows only once the agent's name is known.
  // The poll skips a read while no chip is on screen, so read as soon as this chip shows.
  useEffect(() => {
    const place = root.current;
    if (!place || typeof ResizeObserver === 'undefined') return;
    let seen = place.getClientRects().length > 0;
    const observer = new ResizeObserver(() => {
      const now = place.getClientRects().length > 0;
      // Only a chip that shows before any read reads now; a later show keeps the poll's own pace.
      if (now && !seen && checkComputerFirst()) setWaitFor(snapshotNow.current);
      seen = now;
    });
    observer.observe(place);
    return () => observer.disconnect();
  }, []);
  const snapshotNow = useRef(snapshot); snapshotNow.current = snapshot;
  const waiting = waitFor === snapshot;
  useEffect(() => { if (waitFor && waitFor !== snapshot) setWaitFor(null); }, [snapshot]);
  useEffect(() => {
    if (!details) return;
    const away = (event: Event) => { if (!root.current?.contains(event.target as Node)) setDetails(false); };
    const key = (event: KeyboardEvent) => { if (event.key === 'Escape') { event.preventDefault(); setDetails(false); } };
    document.addEventListener('pointerdown', away);
    document.addEventListener('keydown', key);
    return () => { document.removeEventListener('pointerdown', away); document.removeEventListener('keydown', key); };
  }, [details]);
  const chip = chipOf(snapshot, waiting);
  const action = chip.start ? 'Start computer' : chip.manage ? 'Manage computer' : 'Open computer';
  const act = () => {
    setDetails(false);
    if (chip.start) { startComputerFromChip(); return; }
    if (chip.manage) { window.dispatchEvent(new CustomEvent('platform:manage-computer')); return; }
    if (chip.kind === 'unavailable' && !snapshot.csrf) retryComputerSession();
    onOpen();
  };
  const reason = chip.reason ? ` ${chip.reason}` : '';
  const label = phone ? `Computer: ${chip.word}.${reason} Show details` : `Computer: ${chip.word}.${reason} ${action}`;
  // The status line says each change once, politely; the first check says nothing.
  const said = chip.kind === 'checking' ? '' : `Computer ${chip.word}.`;
  return <span ref={root} className="computer-chip-place" hidden={!shown}>
    <button type="button" id="computer-chip" className={'computer-chip ' + chip.kind} data-state={chip.kind} aria-label={label}
      title={phone ? undefined : chip.reason || TIP[chip.kind]}
      aria-expanded={phone ? details : undefined} aria-controls={phone && details ? popover : undefined}
      onClick={() => phone ? setDetails(!details) : act()}>
      <ComputerIcon pulse={chip.kind === 'on'}/>
      <span className="computer-chip-text" aria-hidden="true">{chip.label}</span></button>
    <span className="visually-hidden" role="status" aria-live="polite">{shown ? said : ''}</span>
    {phone && details && shown && <span id={popover} className={'computer-chip-popover ' + chip.kind}>
      <span className="computer-chip-popover-state"><ComputerIcon/>{chip.text}</span>
      {chip.reason && <span className="computer-chip-popover-reason">{chip.reason}</span>}
      <button type="button" className="secondary small-button" onClick={act}>{action}</button>
      {chip.start && <button type="button" className="quiet small-button"
        onClick={() => { setDetails(false); window.dispatchEvent(new CustomEvent('platform:manage-computer')); }}>Manage computer</button>}</span>}
    {/* Once after the computer starts on a new system image, until the member closes it. */}
    {snapshot.updated && chip.kind === 'on' && shown && !details && <span className="computer-chip-popover on computer-updated" role="note">
      <span className="computer-chip-popover-state"><ComputerIcon/>Computer updated</span>
      <span className="computer-chip-popover-reason">{COMPUTER_UPDATED}</span>
      <button type="button" className="secondary small-button" onClick={dismissComputerUpdate}>OK</button></span>}
  </span>;
}
