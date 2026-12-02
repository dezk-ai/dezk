/* Which agent a conversation belongs to, for the computer pane.
 *
 * All agents of a member share one computer, and Take control stops the turn
 * that holds it. The chat controller knows the member's agents; it registers
 * this lookup so the desktop controller can name the agent whose turn stops. */
/** ``current`` asks at each use: the member can switch agents after the lookup (2026-11-21). */
export type AgentOf = {name: string; current: () => boolean};

let lookup: ((conversation: string) => Promise<AgentOf | null>) | null = null;

export function setAgentLookup(value: typeof lookup) {
  lookup = value;
}

/** The agent of a conversation, or null when it is unknown; a failed read is unknown. */
export async function agentOf(conversation: string): Promise<AgentOf | null> {
  if (!lookup) return null;
  try {
    return await lookup(conversation);
  } catch {
    return null;
  }
}
