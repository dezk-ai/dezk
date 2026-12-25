/* docs/editions.md (amendment of 2026-11-26): the slots of the user interface.
 * A slot is a named place in the UI. An extension may add entries. The open UI renders the offered entries in order.
 *
 * An extension registers its entries once, when its module loads (`register`). Each entry bundle imports its own build
 * alias `@extensions/NAME` (the build plugin and tsconfig.json), which loads the modules of the slots that the bundle
 * reads; the open build resolves each one to no-extensions.ts, which registers nothing.
 * An entry has a slot, an identifier, an optional order, and one of: a render function, an elements function, a hook,
 * data, or text.
 * The entries of a slot are in the order of `order` (0 when absent) and then of the identifier.
 * The registry is read-only after the first read, and a registration after that is an error.
 *
 * Offering. The page records the server's offered identifiers once (`offerSlots`), before it renders.
 * An entry of a slot other than `text` shows only when the server offers its identifier for that slot.
 * A page that recorded no offer shows no entry. A `text` entry is not offered: it only replaces the open text.
 *
 * Failure. The open edition has no entries, so a slot renders nothing and `slotText` gives the open text.
 * Two entries with one slot and identifier are an error.
 * Claim class: this is display packaging, not a security boundary. The server guards each route and action. */
import {Fragment, type ReactElement, type ReactNode} from 'react';

export type SlotName = 'shell.start' | 'shell.rail' | 'shell.drawer' | 'settings.tab' | 'account.page' | 'account.help' |
  'people.panel' | 'groups.section' | 'security.card' | 'security.section' | 'security.overview' |
  'retention.card' | 'connections.provider' | 'connections.section' | 'catalog.section' | 'approval.card' |
  'turn.card' | 'turn.source' | 'turn.notice' | 'composer.line' | 'model.badge' | 'model.provider' | 'status.pill' |
  'assistant.starter' | 'assistant.read' | 'page.read' | 'routine.note' | 'alert.kind' | 'role.help' |
  'computer.action' | 'sign-in.option' | 'update.check' | 'text' |
  // S1.9: the company Overview page and the computer pages. The owner (2026-11-28): a small
  // element in the room header and the parts of an extension in a room.
  'company.card' | 'computer.card' | 'room.header' |
  // The skills that an extension adds to the agent templates (bot-presets.ts), and a state that it marks on an
  // agent in the rail (bots.tsx).
  'bot.template' | 'bot.state' |
  // docs/editions.md decision 2f: the reaches that a share offers (reach.ts), and optional extension options/status on shares.
  'share.reach' | 'share.options' | 'share.item' |
  // The facts that an extension adds to the About box after the build facts (about.tsx).
  'about.facts' |
  // Note: the words that an extension shows in place of the switch of a catalog skill row that it marks
  // (skills.tsx).
  'skill.control';

/* Method syntax keeps slot callbacks bivariant under strictFunctionTypes so extension modules can register
 * concrete prop types (`render: (props: ConcreteProps) => ...`) against `SlotEntry<unknown>` without `any`. */
export type SlotEntry<P = unknown> = {slot: SlotName; id: string; order?: number;
  render?(props: P): ReactNode; elements?(props: P): ReactElement[];
  hook?(props: P): unknown; data?: unknown; text?: string};

/** The identifiers that the server offers, by slot (the bootstrap's `shell.extensions.offered`). */
export type Offered = Partial<Record<SlotName, string[]>>;

const registered: SlotEntry[] = [];
let sorted: Map<SlotName, SlotEntry[]> | null = null;
let offered: Offered | null = null;
const cachedSlots = new Map<SlotName, SlotEntry[]>();
const EMPTY_SLOTS: SlotEntry[] = [];

/** Add the entries of an extension. Call it once, when the extension module loads, before the first read. */
export function register(entries: SlotEntry[]): void {
  if (sorted) throw new Error('Slot entries are registered after the first read.');
  for (const entry of entries) {
    if (!entry.id || registered.some(other => other.slot === entry.slot && other.id === entry.id))
      throw new Error(`The slot ${entry.slot} has a malformed or repeated entry.`);
    registered.push(entry);
  }
  cachedSlots.clear();
}

function bySlot(): Map<SlotName, SlotEntry[]> {
  if (!sorted) {
    sorted = new Map();
    const ordered = [...registered].sort((a, b) => (a.order ?? 0) - (b.order ?? 0) || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
    for (const entry of ordered) sorted.set(entry.slot, [...sorted.get(entry.slot) ?? [], entry]);
  }
  return sorted;
}

/** Record the identifiers that the server offers. The page calls it once, before it renders. */
export function offerSlots(value: Offered | null | undefined): void {
  offered = value ?? {};
  cachedSlots.clear();
}

/** The offered entries of a slot, in order. The list does not change after the page renders. */
export function useSlot(name: SlotName): SlotEntry[] {
  const cached = cachedSlots.get(name);
  if (cached) return cached;
  const ids = offered?.[name];
  if (!ids) return EMPTY_SLOTS;
  const result = (bySlot().get(name) ?? []).filter(entry => ids.includes(entry.id));
  cachedSlots.set(name, result);
  return result;
}

/** The registered entries of a slot, offered or not. It is only for data that grants nothing: a route name (route.ts),
 * or the words and tool note of a connection route (connector-catalog.tsx), which show for an unoffered route too, as
 * a text entry does. A render, field or action of an entry still shows only when the server offers it. */
export function registeredEntries(name: SlotName): SlotEntry[] {
  return registered.filter(entry => entry.slot === name);
}

/** Render the offered entries of a slot, in order. With no offered entry it renders nothing. */
export function Slot<P>({name, props}: {name: SlotName; props: P}): ReactNode {
  const entries = useSlot(name);
  if (!entries.length) return null;
  return <>{entries.map(entry => <Fragment key={entry.id}>{entry.render?.(props)}{entry.elements?.(props)}</Fragment>)}</>;
}

/** The text of the `text` entry `key`, or `fallback`, the open text. The fallback is the whole open text of its place, a
 * complete sentence or label, and an entry replaces all of it: no open sentence ends in an extension's words (owner,
 * 2026-11-28). */
export function slotText(key: string, fallback: string): string {
  return extensionText(key) ?? fallback;
}

/** The text of the `text` entry `key`, or undefined. It is for a whole element that only an extension shows, such as a
 * note, a label, or a refusal for a reason code: the open edition shows no element there. */
export function extensionText(key: string): string | undefined {
  return bySlot().get('text')?.find(entry => entry.id === key)?.text;
}
