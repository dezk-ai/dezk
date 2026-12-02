/* One name for each reach, and one longer line under it, for apps, pages and files.
 * Every share form, share result, pane head, Shared list and status pill uses these words. */
import {useSlot} from './slots';

export type ReachKey = 'private' | 'company' | 'public';
export const REACH_NAME: Record<ReachKey, string> = {private: 'Only you', company: 'Company members', public: 'Anyone with the link'};
export const REACH_DETAIL: Record<ReachKey, string> = {
  private: 'Only you can open it, inside Dezk.',
  company: 'Members of your company can open it, inside Dezk.',
  public: 'Anyone with the link can open it, on the internet.',
};
const WHERE: Record<ReachKey, string> = {private: 'inside Dezk', company: 'inside Dezk', public: 'on the internet'};
/** The name with where it opens, for a choice: "Company members, inside Dezk". */
export const reachLine = (reach: ReachKey) => `${REACH_NAME[reach]}, ${WHERE[reach]}`;

/** docs/editions.md decision 2f: the data of a `share.reach` entry takes reaches away from a share's choices, from the
 * snapshot of the page that offers them. The open edition offers each reach. This is display only; the server refuses
 * a reach that the company does not allow. */
export type ReachChoices = (reaches: ReachKey[], snapshot: unknown) => ReachKey[];
/** The reaches of `reaches` that a share of the page with `snapshot` offers, in their order. */
export const offeredReaches = (reaches: ReachKey[], snapshot: unknown): ReachKey[] =>
  useSlot('share.reach').reduce((list, entry) => (entry.data as ReachChoices)(list, snapshot), reaches);
