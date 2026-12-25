/* Reuse the desktop rail on phones; the chat controller retains all state.
 * The standalone application and the test harness share
 * this wiring: it moves the rendered rail into the dialog and back. */
import {FINE_HOVER_QUERY, PHONE_QUERY} from './media-queries';
function wireRailTooltips(rail: HTMLElement, dialog: HTMLDialogElement, compact: () => boolean) {
  const tooltip = document.createElement('div');
  tooltip.className = 'rail-tooltip';
  tooltip.setAttribute('role', 'tooltip');
  tooltip.hidden = true;
  document.body.append(tooltip);
  let active: HTMLElement | null = null;
  function hide() { active = null; tooltip.hidden = true; }
  function show(target: HTMLElement) {
    const hasPopup = target.getAttribute('aria-haspopup');
    if (target.getAttribute('aria-expanded') === 'true' && hasPopup && hasPopup !== 'false') { hide(); return; }
    // A menu link whose label is not rendered (the icon menu) shows its name here; so does a bot
    // title or a menu label cut short by its ellipsis.
    const title = target.querySelector<HTMLElement>('.bot-title, .rail-label, .account-details, .go-to-label, .console-product-name');
    // A bot or room in the folded strip hides its title too, so it names itself the same way.
    const iconOnly = !!title && title.getClientRects().length === 0;
    const truncated = !!title && !iconOnly && title.scrollWidth > title.clientWidth;
    // The Menu toggle shows only a chevron, so it always names what it does; strip buttons always show their icon-only label.
    const toggle = target.matches('.rail-menu-toggle');
    const stripButton = target.matches('.rail-strip-button');
    const named = truncated || iconOnly || toggle || stripButton;
    const inDialog = rail.parentElement === dialog;
    const inTopBar = !rail.contains(target) && Boolean(target.closest('#console-top'));
    if (!(compact() || named) || (inDialog && !named) || !target.dataset.railTooltip) { hide(); return; }
    const host = inDialog ? dialog : document.body;
    const bounds = target.getBoundingClientRect();
    // The owner (2026-11-02): an icon in the icon menu has neighbours around it, so its name shows outside the rail.
    // An icon in the strip names itself just right of the strip; one in the wide rail, right of the rail.
    const right = iconOnly && !inDialog && !inTopBar && bounds.left > 56 ? rail.getBoundingClientRect().right : bounds.right;
    if (tooltip.parentElement !== host) host.append(tooltip);
    active = target;
    tooltip.textContent = target.dataset.railTooltip;
    tooltip.hidden = false;
    const tip = tooltip.getBoundingClientRect();
    tooltip.style.left = Math.max(8, Math.min(right + 8, innerWidth - tip.width - 8)) + 'px';
    tooltip.style.top = Math.max(8, Math.min(bounds.top + bounds.height / 2 - tip.height / 2,
      innerHeight - tip.height - 8)) + 'px';
  }
  const trigger = (event: Event, topBarOnly = false) => {
    const target = (event.target as Element).closest<HTMLElement>('[data-rail-tooltip]');
    if (!target) return null;
    if (topBarOnly && (rail.contains(target) || !target.closest('#console-top'))) return null;
    return target;
  };
  for (const [host, topBarOnly] of [[rail, false], [document.body, true]] as const) {
    host.addEventListener('pointerover', event => {
      if (event.pointerType === 'touch') return;
      const target = trigger(event, topBarOnly);
      if (target && !target.contains(event.relatedTarget as Node | null)) show(target);
    });
    host.addEventListener('pointerout', event => {
      if (active && !active.contains(event.relatedTarget as Node | null)) hide();
    });
    host.addEventListener('focusin', event => {
      const target = trigger(event, topBarOnly);
      if (target && !target.hasAttribute('data-quiet-tooltip')) show(target);
    });
    host.addEventListener('focusout', event => {
      if (active && !active.contains(event.relatedTarget as Node | null)) hide();
    });
    host.addEventListener('click', event => {
      if (trigger(event, topBarOnly)) hide();
    }, true);
  }
  window.addEventListener('scroll', hide, true);
  window.addEventListener('resize', hide);
  dialog.addEventListener('close', hide);
  return hide;
}

export function wireMobileNavigation() {
  const found = {rail: document.getElementById('navigation-rail'),
    dialog: document.getElementById('mobile-navigation') as HTMLDialogElement | null,
    open: document.getElementById('open-navigation'), dismiss: document.getElementById('close-navigation')};
  if (!found.rail || !found.dialog || !found.open || !found.dismiss) return;
  const rail = found.rail, dialog = found.dialog, open = found.open, dismiss = found.dismiss;
  const mobile = matchMedia(PHONE_QUERY);
  // Split panes hide the rail on a touch screen, so it opens as a sheet there too (not in a popped-out window).
  // ADR 0178 (2026-10-19): the rail's Files view stays beside the panes.
  // The owner (2026-11-07): where a fine pointer can hover for names, the icon strip stays beside the panes.
  const strip = matchMedia(FINE_HOVER_QUERY);
  const compact = () => mobile.matches || !strip.matches && !document.querySelector('#app.files-view') && !!document.querySelector('#app.split:not(.popout)');
  const hideTooltip = wireRailTooltips(rail, dialog, compact);
  const home = document.createComment('navigation rail');
  rail.before(home);
  function restore() {
    if (rail.parentElement === dialog) home.after(rail);
    open.setAttribute('aria-expanded', 'false');
  }
  function close(focus = true) {
    if (!dialog.open) return;
    dialog.close(); restore();
    if (focus && compact()) open.focus();
  }
  open.addEventListener('click', () => {
    if (!compact() || dialog.open) return;
    hideTooltip();
    dialog.append(rail);
    dialog.showModal();
    open.setAttribute('aria-expanded', 'true');
    dismiss.focus(); // Do not open the phone keyboard just to show navigation.
  });
  dismiss.addEventListener('click', () => close());
  dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
  dialog.addEventListener('keydown', event => {
    // The bot menu owns its keys, including Escape within the navigation sheet.
    if ((event.target as Element).closest('.bot-row-menu')) return;
    // A search input consumes Escape to clear its text before the dialog
    // receives a native cancel event. Close consistently and retain search.
    if (event.key === 'Escape') { event.preventDefault(); close(); return; }
    if (event.key !== 'Tab') return;
    const controls = [...rail.querySelectorAll<HTMLElement>('button:not(:disabled),input:not(:disabled),a[href],select:not(:disabled),textarea:not(:disabled),[tabindex="0"]')]
      .filter(element => element.getClientRects().length);
    const first = controls[0], last = controls.at(-1);
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
  });
  dialog.addEventListener('close', () => { if (!dialog.open) restore(); });
  dialog.addEventListener('click', event => {
    const bounds = dialog.getBoundingClientRect();
    if (event.target === dialog && (event.clientX < bounds.left || event.clientX > bounds.right
      || event.clientY < bounds.top || event.clientY > bounds.bottom)) close();
  });
  // Close before the existing bot/drawer handler runs, without replacing it.
  rail.addEventListener('click', event => {
    if ((event.target as Element).closest('.bot-item:not(:disabled), .recent-item:not(:disabled), .rail-link, #new-bot, #new-room, .room-rail-empty button, .rail-rooms-head button[aria-label="New room"]')) close(false);
  }, true);
  mobile.addEventListener('change', () => { if (!mobile.matches) close(false); });
}
