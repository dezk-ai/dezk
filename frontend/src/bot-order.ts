/* The member's own order of their bot list, set by drag and drop or Move up and Move down.
 * A member preference saved on the server, so it follows the member across devices.
 * It changes only the order the page shows. It grants and removes no authority. */
import {useSyncExternalStore} from 'react';

type BotOrder = {order: readonly string[]; url: string; csrf: string; failed: boolean};
let state: BotOrder = {order: [], url: '', csrf: '', failed: false};
const listeners = new Set<() => void>();
const emit = (next: Partial<BotOrder>) => {state = {...state, ...next}; listeners.forEach(listener => listener());};

/* A reply without the field (an older server) keeps the order the server lists. */
export function initBotOrder(order: unknown, url: unknown, csrf: string) {
  emit({order: Array.isArray(order) ? order.filter((id): id is string => typeof id === 'string') : [],
    url: typeof url === 'string' && url.startsWith('/') ? url : '', csrf, failed: false});
}
export function useBotOrder() {
  return useSyncExternalStore(listener => {listeners.add(listener); return () => {listeners.delete(listener);};}, () => state, () => state);
}
/* Bots that the member has not placed come first, in the server's order: before the first move that is
 * every bot, and after it only bots added since. The placed bots follow in the member's order. */
export function orderBots<T extends {id: string}>(bots: T[], order: readonly string[]) {
  const place = new Map(order.map((id, index) => [id, index]));
  return [...bots.filter(bot => !place.has(bot.id)), ...bots.filter(bot => place.has(bot.id)).sort((a, b) => place.get(a.id)! - place.get(b.id)!)];
}
/* The page shows the new order at once and goes back to the saved one if the server does not confirm it.
 * The saved order names every bot shown, so a bot added later is the only one left unplaced. */
export async function moveBot(shown: readonly string[], id: string, to: number) {
  const from = shown.indexOf(id);
  if (from < 0 || to < 0 || to >= shown.length || to === from) return false;
  const next = shown.filter(item => item !== id);
  next.splice(to, 0, id);
  const before = state.order;
  if (!state.url) {emit({failed: true}); return false;}
  emit({order: next, failed: false});
  try {
    const response = await fetch(state.url, {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': state.csrf}, body: JSON.stringify({bot_order: next})});
    const value = response.ok && !response.redirected ? await response.json() : null;
    if (JSON.stringify(value?.bot_order) !== JSON.stringify(next)) throw new Error('not saved');
    return true;
  } catch (_) {
    emit({order: before, failed: true});
    return false;
  }
}
