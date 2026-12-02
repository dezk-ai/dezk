/* Owner, 2026-11-11: the agent of each conversation that this page opened, so a share from a
 * conversation can name the agent that made it. The chat records it when it reads the conversation's
 * agent. The name is a label for the Shared page only; it grants nothing. */
const agents = new Map<string, string>();

export function rememberConversationAgent(conversation: string, bot: string) { agents.set(conversation, bot); }

export function conversationAgent(conversation?: string | null): string {
  return (conversation && agents.get(conversation)) || '';
}
