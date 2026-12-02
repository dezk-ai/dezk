/* One member appearance choice. Presentation only; it grants no authority.
 * The root attribute is set before paint and shared by the independently mounted
 * chat islands. Changing it never replaces a conversation or pane controller. */
import {useSyncExternalStore} from 'react';
export type InterfaceMode = 'full' | 'simple';
const listeners = new Set<() => void>();
export const interfaceMode = (value: unknown): InterfaceMode => value === 'simple' ? 'simple' : 'full';
const current = () => interfaceMode(document.documentElement.dataset.interfaceMode);
export function applyInterfaceMode(value: unknown) {
  const next = interfaceMode(value);
  if (document.documentElement.dataset.interfaceMode === next) return;
  document.documentElement.dataset.interfaceMode = next;
  listeners.forEach(listener => listener());
}
export function useSimpleMode() {
  return useSyncExternalStore(listener => { listeners.add(listener); return () => { listeners.delete(listener); }; },
    () => current() === 'simple', () => false);
}
