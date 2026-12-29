/* When the member was last in each conversation, and when the "Where was I" line starts (ADR 0106 amendment, Proposed).
 * The time is kept in this browser only, under the membership's opaque scope, and sign-out removes it. It selects what
 * the line says and grants nothing. */
import {CommandRefused} from '../chat-commands';
import {ABSENCE_SECONDS, recapVisit, setRecapVisit} from '../recap';
import {roomOpen, uuid, type ChatContext} from './types';

// The time between two notes of the member's use: input comes many times a second.
const NOTE_MS = 10_000;

export function createRecapController(ctx: ChatContext) {
  const {state, storage} = ctx;
  let handled = 0;
  const seenAt = (owner: string) => Number(storage.recall('seen.' + owner)) || 0;

  /** The member came to ``owner``. After a real absence, the line says what happened since. */
  function arrive(owner: string) {
    if (roomOpen()) { setRecapVisit(null); return false; }
    const visit = recapVisit();
    if (visit && visit.conversation !== owner) setRecapVisit(null);
    if (document.hidden) return false;
    const now = Date.now(), seen = seenAt(owner);
    if (seen && now - seen < ABSENCE_SECONDS * 1000) return false;
    // A dismissed line stays away for this return, also when the browser keeps no time.
    if (visit?.conversation === owner && visit.closed && now / 1000 - visit.until < ABSENCE_SECONDS) return false;
    // Keep an open visit for the same owner so input (pointerdown/keydown) does not replace `until` and remount RecapLine.
    if (visit?.conversation === owner && !visit.closed) return true;
    setRecapVisit({conversation: owner, seen: seen / 1000, until: now / 1000, asked: false, closed: false});
    return true;
  }

  /** The member came back to the page while its conversation stayed open. */
  function comeBack() {
    const owner = state.conversation, shown = recapVisit()?.until || 0;
    if (state.machine.stopped || !owner || roomOpen() || !arrive(owner)) return;
    // The chat reads the turns again by itself, but not the jobs. An open just now read both.
    if (seenAt(owner) && Date.now() / 1000 - shown > 60) void ctx.ops.refreshSchedules(state.machine.epoch);
  }

  // Input is the only proof that the member is here. An open page that nobody uses is an absence too.
  function used() {
    const now = Date.now(), owner = state.conversation;
    if (now - handled < 1000 || state.machine.stopped || !uuid(owner) || roomOpen()) return;
    handled = now;
    const seen = seenAt(owner);
    if (now - seen < NOTE_MS) return;
    if (seen) comeBack();
    storage.remember('seen.' + owner, String(now));
  }

  /** /recap: the same line on demand, from the time that this visit's line started at, or from the last message. */
  function show() {
    const owner = state.conversation;
    if (!owner || !state.lastTurns.length) throw new CommandRefused('This conversation has no messages yet.');
    const visit = recapVisit();
    setRecapVisit({conversation: owner, seen: visit?.conversation === owner ? visit.seen : 0, until: Date.now() / 1000,
      asked: true, closed: false});
  }

  function bindEvents() {
    for (const name of ['keydown', 'pointerdown', 'wheel']) window.addEventListener(name, used, {passive: true});
  }
  return {arrive, comeBack, show, bindEvents};
}
