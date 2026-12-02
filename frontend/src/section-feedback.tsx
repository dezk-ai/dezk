import {createContext} from 'react';

/** What an open Security section offers the cards that save on their own
 * endpoints (Retention, Model access): their save feedback shows in the
 * section's sticky header, and a form drawn from fetched values reports that
 * drawn state as its baseline for the unsaved-changes check. Outside a
 * section it is null and a card shows its own messages. */
export type SectionFeedback = {
  notify: (kind: 'ok' | 'error', text: string) => void;
  clear: () => void;
  baseline: (form: HTMLFormElement) => void;
};

export const SectionFeedbackContext = createContext<SectionFeedback | null>(null);
