export type Turn = {message: string; cursor: number; [key: string]: unknown};
export type Page = {turns: Turn[]; next_before: number | null};
export const uuid = (value: unknown): value is string =>
  typeof value === 'string' && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(value);

/* The turn that every Stop ends: the one that runs now. While none runs, it is the one that starts next.
 * A message that waits behind it is not stopped; it has its own Cancel. */
export function runningOf(turns: Turn[]): (Turn & {run: string}) | undefined {
  const open = turns.filter((turn): turn is Turn & {run: string} =>
    ['queued', 'admitted', 'canceling'].includes(turn.state as string)
    && turn.outcome === 'incomplete' && uuid(turn.run));
  return open.filter(turn => turn.state !== 'queued').at(-1) ?? open[0];
}

type Reader = (before: number | null) => Promise<Page>;

function turnsEqual(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (typeof a !== typeof b || a === null || b === null || typeof a !== 'object') return false;
  if (Array.isArray(a)) {
    if (!Array.isArray(b) || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) if (!turnsEqual(a[i], b[i])) return false;
    return true;
  }
  if (Array.isArray(b)) return false;
  const oa = a as Record<string, unknown>;
  const ob = b as Record<string, unknown>;
  const keys = Object.keys(oa);
  if (keys.length !== Object.keys(ob).length) return false;
  for (const key of keys) {
    if (!Object.prototype.hasOwnProperty.call(ob, key) || !turnsEqual(oa[key], ob[key])) return false;
  }
  return true;
}

// An instance belongs to exactly one open conversation. A replaced instance's
// asynchronous results must never be rendered by the controller.
export class PageHistory {
  turns: Turn[] = [];
  before: number | null = null;
  private initialized = false;
  private olderPending: Promise<void> | null = null;
  private tail: Promise<unknown> = Promise.resolve();
  constructor(private read: Reader) {}

  private merge(turns: Turn[], overwrite = true) {
    if (!turns.length) return;
    const byId = new Map(this.turns.map(turn => [turn.message, turn]));
    let changed = false;
    let needsSort = false;
    let prevCursor = this.turns.length ? this.turns[this.turns.length - 1].cursor : -Infinity;
    for (const turn of turns) {
      const previous = byId.get(turn.message);
      // Keep unchanged rows mounted across snapshots. Replacing their DOM
      // collapses tool details and loses focus even when nothing changed.
      if (!previous) {
        byId.set(turn.message, turn);
        changed = true;
        if (turn.cursor < prevCursor) needsSort = true;
        else prevCursor = turn.cursor;
      } else if (overwrite && !turnsEqual(previous, turn)) {
        byId.set(turn.message, turn);
        changed = true;
        if (previous.cursor !== turn.cursor) needsSort = true;
      }
    }
    if (!changed) return;
    const next = [...byId.values()];
    this.turns = needsSort ? next.sort((a, b) => a.cursor - b.cursor) : next;
  }

  // Serialize snapshots and pagination so a late older read cannot replace a
  // newer snapshot of a turn. Only reads enter this queue, never submissions.
  private enqueue(operation: () => Promise<void>) {
    const result = this.tail.then(operation);
    this.tail = result.catch(() => {});
    return result;
  }

  snapshot(page: Page) {
    return this.enqueue(async () => {
      const known = new Set(this.turns.map(turn => turn.message));
      const pages = [page];
      const normalize = (value: number | null | undefined) => (typeof value === 'number' ? value : null);
      let cursor = normalize(page.next_before);
      // A reconnect can jump farther than one page. Retain old history and fill
      // the gap before publishing a contiguous list to the viewport.
      while (this.initialized && known.size && cursor !== null &&
             !pages.at(-1)!.turns.some(turn => known.has(turn.message))) {
        const older = await this.read(cursor);
        const olderCursor = normalize(older.next_before);
        if (olderCursor !== null && olderCursor >= cursor) throw new Error('History cursor did not advance.');
        pages.push(older); cursor = olderCursor;
      }
      if (!this.initialized || !known.size) this.before = normalize(page.next_before);
      else if (pages.length > 1 && cursor === null) this.before = null;
      for (const item of pages.reverse()) this.merge(item.turns);
      this.initialized = true;
    });
  }

  older() {
    if (this.olderPending) return this.olderPending;
    this.olderPending = this.enqueue(async () => {
      if (this.before === null) return;
      const page = await this.read(this.before);
      const nextBefore = typeof page.next_before === 'number' ? page.next_before : null;
      if (nextBefore !== null && nextBefore >= this.before) throw new Error('History cursor did not advance.');
      this.merge(page.turns, false); this.before = nextBefore;
    }).finally(() => { this.olderPending = null; });
    return this.olderPending;
  }
}
