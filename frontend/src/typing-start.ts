/* Owner request 2026-10-23 (ADR 0185 and ADR 0202 notes): the first keystroke in the message
 * field of a conversation with a bot starts the member's own computer when it is off, so the
 * notes commands work and the bot answers sooner. It reads and starts through the one computer
 * controller (computer-state.ts), as Files, the chip and the /remember Start computer control do.
 * This is a client convenience only: the edge and the host check every start as before, and the
 * page grants nothing. */
import {computerState, readComputer, startComputer, waitUntilAwake} from './computer-state';

export const STARTING = 'Starting your computer…';
export type StartNote = {text: string; refused: boolean} | null;
export type TypingResult = 'awake' | 'started' | 'refused' | 'unavailable' | 'skipped';
// A command waits this long for the computer to be on; the controller reads the status every two seconds meanwhile.
export const START_WAIT_MS = 90_000;
// After the computer was on, a keystroke reads the status again at most once a minute.
const RECHECK_MS = 60_000;

export function typingStart(show: (note: StartNote) => void) {
  let view = 0, phase: 'idle' | 'checking' | 'starting' | 'refused' = 'idle', checked = -Infinity;
  let waiting: Promise<boolean> | null = null, checking: Promise<unknown> | null = null, leave = new AbortController();
  const settle = () => { phase = 'idle'; checked = performance.now(); show(null); };
  // One start through the controller. `quiet` leaves a refusal to the command that asked.
  async function run(owner: number, quiet: boolean): Promise<boolean> {
    phase = 'starting'; show({text: STARTING, refused: false});
    try {
      const value = await startComputer();
      if (owner !== view) return false;
      if (value.state === 'awake') { settle(); return true; }
    } catch {
      if (owner !== view) return false;
      phase = 'refused';
      show(quiet ? null : {text: computerState().startError || 'Your computer did not start.', refused: true});
      return false;
    }
    const awake = await waitUntilAwake(START_WAIT_MS, leave.signal);
    if (owner !== view) return false;
    settle();
    return awake;
  }
  function begin(owner: number, quiet: boolean) {
    const started = run(owner, quiet).finally(() => { if (owner === view && waiting === started) waiting = null; });
    waiting = started;
    return started;
  }
  return {
    /** The first real text change of this conversation view. Never on focus, click, or load. */
    async typed(): Promise<TypingResult> {
      if (phase !== 'idle' || performance.now() - checked < RECHECK_MS) return 'skipped';
      const owner = view;
      phase = 'checking'; checked = performance.now();
      const read = readComputer();
      checking = read;
      const status = await read;
      if (checking === read) checking = null;
      if (owner !== view) return 'skipped';
      if (status.state !== 'asleep') { phase = 'idle'; return status.state === 'awake' ? 'awake' : 'unavailable'; }
      void begin(owner, false);
      return 'started';
    },
    /** For /remember and /memory: true when the computer is on, or when Files cannot tell. */
    async awake(): Promise<boolean> {
      const owner = view;
      // A keystroke's status read or start is still running: wait for it, never start twice.
      if (checking) await checking.catch(() => null);
      if (owner !== view) return false;
      if (waiting) return waiting;
      const status = await readComputer();
      if (owner !== view) return false;
      if (status.state !== 'asleep') return true;
      // A start that this view saw refused is not asked again; the command offers Start computer.
      if (phase === 'refused') return false;
      if (waiting) return waiting;
      return begin(owner, true);
    },
    /** A new conversation view: the next keystroke may start the computer again. A running start
     * continues in the controller, and the chip shows it until it ends. */
    reset() { leave.abort(); leave = new AbortController(); view += 1; phase = 'idle'; checked = -Infinity; waiting = null; checking = null; show(null); },
  };
}
