/* The owner (2026-11-03): the account control is a round avatar and a name; it opens a short menu with
 * Help and about, Settings and Sign out, and the email small and muted at its foot.
 * docs/editions.md: an extension's Account pages that ask for a menu item come first (`pages`); the open edition has none. */
import {useEffect, useRef, useState} from 'react';

type Page = string | null;
export function AccountMenu({name, email, logoutUrl, privacyUrl, csrf, pages = [], onOpen}: {name: string; email: string; logoutUrl: string; privacyUrl?: string | null; csrf: string;
    pages?: {id: string; name: string}[]; onOpen: (page: Page) => void}) {
  const [open, setOpen] = useState(false);
  const holder = useRef<HTMLSpanElement>(null), button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const top = document.getElementById('console-top');
    top?.toggleAttribute('data-menu-open', open);
    return () => top?.removeAttribute('data-menu-open');
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent) { if (event.key === 'Escape') { event.preventDefault(); setOpen(false); button.current?.focus(); } return; }
      if (!holder.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('pointerdown', close, true); document.addEventListener('keydown', close);
    return () => { document.removeEventListener('pointerdown', close, true); document.removeEventListener('keydown', close); };
  }, [open]);
  const go = (page: Page) => { setOpen(false); onOpen(page); };
  return <span className="account-menu-holder" ref={holder}>
    <button ref={button} id="account-button" className="rail-link account" type="button" aria-label={`Account · ${name}`} data-rail-tooltip={`Account · ${name}`}
      aria-haspopup="menu" aria-expanded={open} aria-controls="account-menu" onClick={() => setOpen(!open)}>
      <span className="avatar" aria-hidden="true">{name.slice(0, 1).toUpperCase()}</span><span className="account-details"><span className="account-name">{name}</span></span></button>
    {open && <span id="account-menu" className="account-menu" role="menu" aria-label="Account">
      {pages.map(page => <button key={page.id} type="button" role="menuitem" id={`account-menu-${page.id}`} onClick={() => go(page.id)}>{page.name}</button>)}
      <button type="button" role="menuitem" id="account-menu-help" onClick={() => go('help')}>Help and about</button>
      <button type="button" role="menuitem" id="account-menu-settings" onClick={() => go(null)}>Settings</button>
      {privacyUrl && <a role="menuitem" id="account-menu-privacy" href={privacyUrl} target="_blank" rel="noopener">Privacy policy</a>}
      <form method="post" action={logoutUrl} className="account-menu-signout"><input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>
        <button type="submit" role="menuitem">Sign out</button></form>
      <span className="account-menu-email muted small">{email}</span>
    </span>}
  </span>;
}
