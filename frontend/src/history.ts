export type Turn = {message: string; cursor: number; [key: string]: unknown};
export type Page = {turns: Turn[]; next_before: number | null};
type Reader = (before: number | null) => Promise<Page>;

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
    const byId = new Map(this.turns.map(turn => [turn.message, turn]));
    for (const turn of turns) {
      const previous = byId.get(turn.message);
      // Keep unchanged rows mounted across snapshots. Replacing their DOM
      // collapses tool details and loses focus even when nothing changed.
      if (!previous || (overwrite && JSON.stringify(previous) !== JSON.stringify(turn)))
        byId.set(turn.message, turn);
    }
    this.turns = [...byId.values()].sort((a, b) => a.cursor - b.cursor);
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
