/* Media queries that several modules share; a leaf module, so importing it makes no cycle. */
import {useEffect, useState} from 'react';

/* The phone layout (ADR 0178: 700 px wide or less). */
export const PHONE_QUERY = '(max-width:700px)';
/* The narrow layout where the right side panel collapses unless explicitly opened. */
export const NARROW_PANEL_QUERY = '(max-width: 1100px)';
/* A fine pointer that can hover: only there can an icon menu show its names on hover. It is the
 * inverse of the stylesheet's touch rule, (hover: none), (pointer: coarse). */
export const FINE_HOVER_QUERY = '(hover: hover) and (pointer: fine)';

export function useMediaQuery(query: string) {
  const read = () => typeof matchMedia === 'function' && matchMedia(query).matches;
  const [matches, setMatches] = useState(read);
  useEffect(() => {
    if (typeof matchMedia !== 'function') return;
    const list = matchMedia(query), change = () => setMatches(list.matches);
    change();
    list.addEventListener('change', change);
    return () => list.removeEventListener('change', change);
  }, [query]);
  return matches;
}

/* True while the page has the phone layout. */
export const usePhone = () => useMediaQuery(PHONE_QUERY);

/* The rail menu folds to icons only where a fine pointer can hover to read their names, and not on a phone. */
export function useMenuFolds(phone: boolean) {
  const fineHover = useMediaQuery(FINE_HOVER_QUERY);
  return fineHover && !phone;
}
