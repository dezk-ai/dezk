import {useSlot} from './slots';
import {pageReader} from './page-reader';

/* The page reads of the Admin assistant (ADR 0155), shared by the page views and the assistant relay.
 * docs/editions.md (amendment of 2026-11-26): the reads are an extension's `assistant.read` entries. An entry with `kinds`
 * answers those kinds; an entry without `kinds` answers every other kind. The open edition has no entry, so each read
 * is unavailable.
 * The current chat edge supplies authorization; these adapters only project its reply.
 * Each call looks up the page's current reader. No cache or lifecycle state lives here. */
export type AdminRead = {call: string; kind: string; filters: {start?: string; end?: string; subject?: string}; target?: string | null};
type Reader = (action: string, values: object) => Promise<unknown>;
type Reads = {kinds?: readonly string[]; rows: (item: AdminRead, reader: () => Reader) => Promise<unknown[] | null>};

function currentReader(): Reader {
  const read = pageReader();
  if (!read) throw new Error();
  return read;
}

export async function readAdminRows(item: AdminRead): Promise<unknown[]> {
  const reads = useSlot('assistant.read').flatMap(entry => (entry.data as Partial<Reads> | undefined)?.rows ? [entry.data as Reads] : []);
  const answer = reads.find(entry => entry.kinds?.includes(item.kind)) ?? reads.find(entry => !entry.kinds);
  const rows = answer ? await answer.rows(item, currentReader) : null;
  if (rows === null) throw new Error();
  return rows;
}
