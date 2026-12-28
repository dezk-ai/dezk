/* ADR 0317: what a turn saved to the agent's memory from the member's own messages, with one Undo. */
import {useState} from 'react';

/** How many entries the agent changed or removed since the save; the Undo leaves those as they are. */
export type Undone = {changed?: number} | null;
export type RememberedActions = {undoRemembered: (conversation: string, message: string) => Promise<Undone>};

export function Remembered({facts = [], undo, disabled}: {facts?: string[]; undo: () => Promise<Undone>; disabled: boolean}) {
  const [state, setState] = useState<'' | 'busy' | 'undone' | 'failed'>(''), [changed, setChanged] = useState(0);
  // The next read of the conversation has no facts, and the member still sees what the Undo did.
  if (state === 'undone') return <p className="muted chat-remembered" role="status">{!changed ? "Removed from this agent's memory."
    : "Removed, except entries that the agent changed or removed itself since then."}</p>;
  if (!facts.length) return null;
  return <section className="chat-remembered" aria-label="Saved to this agent's memory">
    <p className="muted"><span aria-hidden="true">✎ </span>Saved to this agent's memory from your messages</p>
    <ul>{facts.map(fact => <li key={fact}>{fact}</li>)}</ul>
    <button type="button" className="secondary small-button" disabled={disabled || state === 'busy'} onClick={() => {
      setState('busy');
      undo().then(result => {setChanged(result?.changed || 0); setState('undone');}, () => setState('failed'));
    }}>{state === 'busy' ? 'Removing…' : 'Undo'}</button>
    {state === 'failed' && <span className="small" role="alert">The undo could not be confirmed. Try again.</span>}
  </section>;
}
