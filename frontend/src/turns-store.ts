/* The conversation the chat shows, as its last render had it; the panes beside the chat and the
 * context pill follow the same turns. A module of its own, so a pill does not load the panes. */
import {useEffect, useState} from 'react';
import type {Turn} from './history';

let latest: {conversation: string; turns: Turn[]} = {conversation: '', turns: []};
const listeners = new Set<() => void>();
export function publishTurns(conversation: string, turns: Turn[]) {
  latest = {conversation, turns};
  listeners.forEach(listener => listener());
}
const EMPTY_TURNS: Turn[] = [];

export function useTurns() {
  const [value, setValue] = useState(latest);
  useEffect(() => {
    const listener = () => setValue(latest);
    listeners.add(listener); listener();
    return () => { listeners.delete(listener); };
  }, []);
  return value;
}
export function useTurnsWhen(enabled: boolean): Turn[] {
  const [value, setValue] = useState<Turn[]>(() => (enabled ? latest.turns : EMPTY_TURNS));
  useEffect(() => {
    if (!enabled) { setValue(EMPTY_TURNS); return; }
    const listener = () => setValue(latest.turns);
    listeners.add(listener);
    listener();
    return () => { listeners.delete(listener); };
  }, [enabled]);
  return enabled ? value : EMPTY_TURNS;
}
export function useConversationId() {
  const [conversation, setConversation] = useState(latest.conversation);
  useEffect(() => {
    const listener = () => setConversation(latest.conversation);
    listeners.add(listener); listener();
    return () => { listeners.delete(listener); };
  }, []);
  return conversation;
}
