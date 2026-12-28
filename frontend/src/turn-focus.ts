/** Marks the turn that a search result or the catch-up line brought the member to, and puts the focus on it. */
export function focusTurn(turn: HTMLElement) {
  turn.tabIndex = -1;
  turn.classList.add('search-hit');
  turn.focus({preventScroll: true});
  setTimeout(() => turn.classList.remove('search-hit'), 6000);
}
