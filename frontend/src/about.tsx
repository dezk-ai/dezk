/* The About box of an internal issue (ADR 0178 amendment 2026-10-20).
 * The server supplies every value: the build facts from the deploy step, and the
 * person, company, and roles from this session. The page computes none of them;
 * a value the server did not record reads "Not recorded". The box opens from the
 * Account drawer, the phone More page, and Go to, through one window event. */
import {memo, useEffect, useRef, useState} from 'react';
import {Slot, useSlot} from './slots';

export const NOT_RECORDED = 'Not recorded';
export const OPEN_ABOUT = 'platform:open-about';

export type About = {
  product: string; description: string; copyright: string; notices_url: string;
  /* docs/editions.md: an extension reads its own fields of the build facts with its own type (`about.facts`). */
  build: {version: string; build: string; commit: string; built_at: string};
  person: {name: string; email: string};
  company: string | null;
  roles: string[];
};

export function openAbout() { window.dispatchEvent(new CustomEvent(OPEN_ABOUT)); }

/* A server value as text; an absent one (an older server) reads "Not recorded". */
export const text = (value: string | null | undefined) => typeof value === 'string' && value ? value : NOT_RECORDED;
/* A recorded UTC time as "2026-10-20 13:03:46Z"; the server sends it in UTC with the Z suffix. */
export const utc = (value: string | null | undefined) => text(value).replace(/^(\d{4}-\d{2}-\d{2})T/, '$1 ');

/** docs/editions.md: what an offered `about.facts` entry gives the About box: its rows of the facts list after the build
 * facts (`render`, with the About props) and its lines of the support text after the Built line (`data.details`). The
 * open edition has no entry. */
export type AboutFacts = {details: (about: About | null | undefined) => string[]};
export type AboutProps = {about: About | null | undefined};

/* The support text: version, build, commit, an extension's facts, company, and the time it was copied. */
export function aboutDetails(about: About | null | undefined, at: Date, facts: AboutFacts[] = []) {
  const build = about?.build;
  return [
    about?.product || 'Dezk',
    `Version: ${text(build?.version)}`,
    `Build: ${text(build?.build)}`,
    `Commit: ${text(build?.commit)}`,
    `Built: ${text(build?.built_at)}`,
    ...facts.flatMap(part => part.details(about)),
    `Company: ${text(about?.company)}`,
    `Time: ${at.toISOString().replace(/\.\d{3}Z$/, 'Z')}`,
  ].join('\n');
}

export const AboutDialog = memo(function AboutDialog({about}: AboutProps) {
  const facts = useSlot('about.facts').flatMap(entry => entry.data ? [entry.data as AboutFacts] : []);
  const dialog = useRef<HTMLDialogElement>(null);
  const fallback = useRef<HTMLTextAreaElement>(null);
  const opener = useRef<Element | null>(null);
  const [copied, setCopied] = useState<'' | 'copied' | 'select'>('');
  const [details, setDetails] = useState('');
  useEffect(() => {
    const show = () => {
      const element = dialog.current;
      if (!element || element.open) return;
      opener.current = document.activeElement;
      setCopied(''); setDetails('');
      element.showModal();
      element.querySelector<HTMLElement>('h2')?.focus();
    };
    window.addEventListener(OPEN_ABOUT, show);
    return () => window.removeEventListener(OPEN_ABOUT, show);
  }, []);
  useEffect(() => {
    if (copied === 'select') { fallback.current?.focus(); fallback.current?.select(); }
  }, [copied, details]);
  async function copy() {
    const value = aboutDetails(about, new Date(), facts);
    setDetails(value);
    try {
      if (!navigator.clipboard?.writeText) throw new Error('no clipboard');
      await navigator.clipboard.writeText(value);
      setCopied('copied');
    } catch (_) {
      // Without clipboard access the text is shown selected, for the member to copy.
      setCopied('select');
    }
  }
  function close() {
    dialog.current?.close();
  }
  const build = about?.build;
  const roles = about?.roles?.length ? about.roles.join(', ') : NOT_RECORDED;
  return <dialog ref={dialog} id="about-dialog" className="about-dialog" aria-labelledby="about-title"
    onClose={() => { const target = opener.current; if (target instanceof HTMLElement && target.isConnected) target.focus(); }}>
    <header className="about-head">
      <h2 id="about-title" tabIndex={-1}>About {about?.product || 'Dezk'}</h2>
      <button type="button" className="icon about-close" aria-label="Close" onClick={close}>×</button>
    </header>
    <p className="muted about-description">{text(about?.description)}</p>
    <dl className="about-facts">
      <dt>Version</dt><dd><span className="num" id="about-version">{text(build?.version)}</span>
        <span className="muted"> · build </span><span className="num" id="about-build">{text(build?.build)}</span></dd>
      <dt>Build</dt><dd><span className="muted">commit </span><span className="num" id="about-commit">{text(build?.commit)}</span>
        <span className="muted"> · built </span><span className="num" id="about-built">{utc(build?.built_at)}</span></dd>
      <Slot<AboutProps> name="about.facts" props={{about}}/>
      <dt>Signed in as</dt><dd id="about-person"><strong>{text(about?.person?.name)}</strong><br/><span className="about-email">{text(about?.person?.email)}</span></dd>
      <dt>Company</dt><dd id="about-company">{about?.company || 'No active company'}</dd>
      <dt>Your roles</dt><dd id="about-roles">{roles}</dd>
    </dl>
    <p className="about-copyright" id="about-copyright">{text(about?.copyright)}</p>
    <p className="about-links"><a href={about?.notices_url || '/notices/?client=standalone'} id="about-notices">Third-party notices</a></p>
    {copied === 'select' && <label className="about-fallback">Copy this text with Ctrl C or your device's copy action.
      <textarea ref={fallback} readOnly rows={8} value={details} id="about-details-text"/></label>}
    <div className="about-actions">
      <button type="button" id="about-copy" onClick={() => void copy()}>Copy details</button>
      <button type="button" className="secondary" onClick={close}>Close</button>
      <span role="status" className="muted small" id="about-copy-status">{copied === 'copied' ? 'Copied. Paste it into your support request.' : ''}</span>
    </div>
  </dialog>;
});
