import {DezkBrand} from './brand';
import {createRoot} from 'react-dom/client';
import {useState, type ReactNode} from 'react';
import {chooseRemember, lastSignIn, rememberChosen, type LastSignIn} from './last-sign-in';
// docs/editions.md (amendment of 2026-11-26): an extension adds ways to sign in (`sign-in.option` entries) and the ends of the
// refusals that name them (`text` entries). The server offers the entries in the page state.
import {offerSlots, Slot, slotText, useSlot, type Offered} from './slots';

type LoginState = {
  mode: 'login';
  csrf: string;
  username: string;
  invalid: boolean;
  // The addresses of the images of the server-rendered form, by class (tenancy/static/tenancy/auth.js).
  images?: Record<string, string>;
  passwordResetUrl?: string;
  // Why the last session ended (inactivity or its maximum length).
  ended?: string;
  // CASA 6.6.1: the session ended (sign-out, inactivity, its maximum length or an administrator), so its stored items go.
  clearStorage?: boolean;
  // A company administrator cannot sign in with a password alone; an extension names the other sign-in.
  adminRequired?: boolean;
  // The address of the sign-in page, used to keep or clear the remembered hint on its path.
  loginUrl?: string;
  // The slot entries that the server offers on this page; absent from an older server.
  extensions?: {offered: Offered};
};

/** The data of a `sign-in.option` entry that can continue the last sign-in of this device: `suggest` gives that sign-in
 * when this page offers it, and `Continue` renders the one button that continues it. */
export type SignInSuggestion = {suggest: (state: LoginState, last: LastSignIn) => {method: string; name: string} | null;
  Continue: (props: {offer: {method: string; name: string}; state: LoginState}) => ReactNode};
/** The data of a `sign-in.option` entry that refuses a password on this page: `refused` says whether the page state
 * refuses it, and `Refusal` renders the refusal at the top of the form. */
export type SignInRefusal = {refused: (state: LoginState) => boolean; Refusal: (props: {state: LoginState}) => ReactNode};
const refusals = () => useSlot('sign-in.option').map(entry => entry.data as Partial<SignInRefusal> | undefined)
  .filter((part): part is SignInRefusal => !!part?.Refusal);

type InvitationState = {
  mode: 'invitation-created';
  invitationUrl: string;
  invitedRole: string;
  homeUrl: string;
};

/* docs/editions.md: an extension's page can mount a notice of its own mode; the `text` entries
 * `auth.notice.MODE.title` and `auth.notice.MODE.text` give its words, and the open words of an unavailable invitation
 * stay where an entry gives none. */
type NoticeState = {
  mode: 'signed-out' | `${string}-unavailable`;
  loginUrl: string;
};

export type AuthShellState = LoginState | InvitationState | NoticeState;

function Brand({eyebrow = 'YOUR WORKSPACE'}: {eyebrow?: string}) {
  return <><DezkBrand className="brand"/><p className="eyebrow">{eyebrow}</p></>;
}

/* The way this device last signed in, as the method this page offers now. An entry of the
 * `sign-in.option` slot may suggest its own sign-in instead. */
function suggestion(state: LoginState, last: ReturnType<typeof lastSignIn>) {
  if (!last) return null;
  for (const entry of useSlot('sign-in.option')) {
    const option = entry.data as Partial<SignInSuggestion> | undefined;
    const found = option?.suggest?.(state, last);
    if (found) return {...found, Continue: option!.Continue!};
  }
  if (last.method === 'password' && !state.adminRequired && !refusals().some(part => part.refused(state)))
    return {method: 'password' as const, name: last.name};
  return null;
}

function RememberChoice({remember, onChange, hint}: {remember: boolean; onChange: (chosen: boolean) => void; hint: string}) {
  return <div className="auth-remember-box">
    <label className="auth-remember"><input type="checkbox" checked={remember}
      onChange={event => onChange(event.target.checked)}/> Remember me on this device</label>
    <p className="muted small">{remember ? 'Do not use this on a shared computer.' : hint}</p>
  </div>;
}

// docs/editions.md (amendment of 2026-11-26): the open sign-in page offers a password only; an extension adds other ways.
function Login({state}: {state: LoginState}) {
  const [last, setLast] = useState(lastSignIn), [other, setOther] = useState(false);
  // The owner (2026-12-18): nothing is kept unless the person chooses it; the choice covers each way to sign in on this page.
  const [remember, setRemember] = useState(rememberChosen);
  const choose = (chosen: boolean) => {
    chooseRemember(chosen, state.loginUrl ? {loginUrl: state.loginUrl} : undefined);
    setRemember(chosen);
    if (!chosen) setLast(null);
  };
  const offer = other ? null : suggestion(state, last);
  const hasError = Boolean(state.invalid || state.adminRequired || refusals().some(part => part.refused(state)));
  const federatedOffer = Boolean(offer && 'Continue' in offer && !hasError);
  const remembered = offer?.method === 'password' && !state.invalid;
  return <main className="login-card auth-card"><DezkBrand className="brand"/>
    <h1>Welcome back.</h1>
    {state.ended && <p className="notice" role="status">{state.ended} Sign in again to continue.</p>}
    {federatedOffer && offer && 'Continue' in offer ? <section className="auth-last auth-last-primary" aria-label="Last sign-in on this device">
      <offer.Continue offer={offer} state={state}/>
      <p className="auth-last-links small">
        <button type="button" className="auth-link" onClick={() => {
          // Another person makes their own choice; the kept hint stays until a sign-in with the choice replaces it.
          setOther(true); chooseRemember(false, {forget: false}); setRemember(false);
        }}>Not you? Use another account</button>
        <button type="button" className="auth-link" onClick={() => choose(false)}>Forget this device</button>
      </p>
    </section> : <>
      {/* The owner (2026-12-19): the box is above every way to sign in, not in the password form, so a person who signs
        * in another way (an extension's sign-in) sees it too. */}
      <RememberChoice remember={remember} onChange={choose}
        hint={slotText('sign-in.remember-hint', 'Remembers how you sign in here for next time.')}/>
      {offer && <section className="auth-last" aria-label="Last sign-in on this device">
        {offer.method === 'password' && <p>You last signed in here as <strong>{offer.name}</strong>. Enter your password below.</p>}
        {'Continue' in offer && <offer.Continue offer={offer} state={state}/>}
        <p className="auth-last-links small">
          <button type="button" className="auth-link" onClick={() => {
            // Another person makes their own choice; the kept hint stays until a sign-in with the choice replaces it.
            setOther(true); chooseRemember(false, {forget: false}); setRemember(false);
          }}>Not you? Use another account</button>
          <button type="button" className="auth-link" onClick={() => choose(false)}>Forget this device</button>
        </p>
      </section>}
      <form method="post">
        <input type="hidden" name="csrfmiddlewaretoken" value={state.csrf}/>
        {state.invalid && <p className="error submit-refused" role="alert">Your email or username and password were not recognized.</p>}
        {refusals().map((part, index) => <part.Refusal key={index} state={state}/>)}
        {state.adminRequired && <p className="error submit-refused" role="alert">{slotText('sign-in.admin-refusal', 'Company administrators cannot sign in with a password alone.')}</p>}
        <label htmlFor="id_username">Email or username</label>
        <input key={remembered ? 'last' : 'typed'} id="id_username" name="username" autoComplete="username"
          defaultValue={state.username || (remembered ? offer.name : '')} required autoFocus={!offer || state.invalid}/>
        <div className="auth-label-row">
          <label htmlFor="id_password">Password</label>
          {state.passwordResetUrl && <a className="auth-forgot" href={state.passwordResetUrl}>Forgot your password?</a>}
        </div>
        <input id="id_password" name="password" type="password" autoComplete="current-password" required autoFocus={remembered}/>
        <button type="submit">Sign in →</button>
      </form>
      <Slot name="sign-in.option" props={{state}}/>
    </>}
  </main>;
}

function InvitationCreated({state}: {state: InvitationState}) {
  const [copyStatus, setCopyStatus] = useState('');
  async function copy() {
    try {
      await navigator.clipboard.writeText(state.invitationUrl);
      setCopyStatus('Invitation link copied.');
    } catch (_) {
      setCopyStatus('Copy was unavailable. Select the link below instead.');
    }
  }
  return <main className="login-card auth-card"><Brand eyebrow="INVITATION"/><h1>Invitation created.</h1>
    <p className="muted">Copy this private link now because it is shown once.
      {state.invitedRole && <> The person lands as {state.invitedRole}.</>}</p>
    <div className="invitation-link"><a href={state.invitationUrl}>{state.invitationUrl}</a></div>
    <button type="button" onClick={copy}>Copy invitation link</button>
    <p className="muted small" role="status" aria-live="polite">{copyStatus}</p>
    <p className="auth-return"><a href={state.homeUrl}>Return to your workspace</a></p>
  </main>;
}

function Notice({state}: {state: NoticeState}) {
  const signedOut = state.mode === 'signed-out';
  const other = signedOut ? '' : state.mode;
  const said = (part: 'title' | 'text', open: string) => other ? slotText(`auth.notice.${other}.${part}`, open) : open;
  return <main className="login-card auth-card"><Brand/>
    <h1>{signedOut ? 'You are signed out.' : said('title', 'Invitation unavailable.')}</h1>
    <p className="muted">{signedOut
      ? 'Your desktop may stay open for a few more minutes, then closes on its own.'
      : said('text', 'Already joined? Sign in. Invitations work only once; ask your administrator for a new link if you have not joined yet.')}</p>
    <a className="auth-action" href={state.loginUrl}>{signedOut ? 'Return to sign in' : 'Go to sign in'} →</a>
  </main>;
}

function AuthShell({state}: {state: AuthShellState}) {
  if (state.mode === 'login') return <Login state={state}/>;
  if (state.mode === 'invitation-created') return <InvitationCreated state={state}/>;
  return <Notice state={state}/>;
}

// A chat preview holds message text, so it does not stay after the session ends. When the session ended (CASA 6.6.1),
// every stored item of this site goes. The server's sign-out and session-end answers also send
// `Clear-Site-Data: "cache", "storage"` and expire each cookie of this site by name; this covers a browser that ignores
// the header. The sign-in hint that the person chose to keep is a cookie of the sign-in page, and it stays.
function clearStoredItems(ended: boolean) {
  try {
    for (const key of Object.keys(localStorage))
      if (ended || /^ap\.(?:[0-9a-f]{24}\.)?preview\./.test(key)) localStorage.removeItem(key);
    if (ended) sessionStorage.clear();
  } catch (_) { /* Storage may be off. */ }
}

export function mountAuthShell(container: HTMLElement, state: AuthShellState) {
  // The server says that the session ended (sign-out, or an ended session sent back to sign in).
  clearStoredItems(state.mode === 'login' && state.clearStorage === true);
  if (state.mode === 'login') {
    offerSlots(state.extensions?.offered);
    // A refused attempt answers a post of this tab, so it keeps the choice of that attempt. Any other sign-in page
    // starts an attempt: a kept hint means that the person chose it, and without one an earlier attempt's choice goes.
    const refused = Boolean(state.invalid || state.adminRequired || refusals().some(part => part.refused(state)));
    if (!refused) chooseRemember(!!lastSignIn(), {forget: false});
  }
  const root = createRoot(container);
  root.render(<AuthShell state={state}/>);
  return {clear() { root.render(null); }};
}

function StandaloneRememberChoice({loginUrl}: {loginUrl: string}) {
  const [remember, setRemember] = useState(rememberChosen);
  const choose = (chosen: boolean) => {
    chooseRemember(chosen, {loginUrl});
    setRemember(chosen);
  };
  return <RememberChoice remember={remember} onChange={choose} hint="Remembers this sign-in on this device for next time."/>;
}

export function mountRememberChoice(container: HTMLElement, loginUrl: string) {
  const root = createRoot(container);
  root.render(<StandaloneRememberChoice loginUrl={loginUrl}/>);
  return {clear() { root.render(null); }};
}

export function mountSessionRecovery(container: HTMLElement, loginUrl: string) {
  const root = createRoot(container);
  let ended = false;
  // Why it ended, when the page knows (inactivity or the maximum session length).
  let reason = '';
  const why: Record<string, string> = {idle: 'You were signed out because you were inactive.',
    maximum: 'Your session reached its maximum length.'};
  const render = () => root.render(ended ? <section className="session-ended" role="alertdialog" aria-modal="true"
    aria-labelledby="session-ended-title"><div className="login-card auth-card">
      <Brand/><h1 id="session-ended-title">Your sign-in has ended.</h1>
      {why[reason] && <p>{why[reason]}</p>}
      <p className="muted">Sign in again to continue. Your saved conversations remain available.</p>
      <a className="auth-action" href={loginUrl}>Sign in again →</a>
    </div></section> : null);
  const end = (event?: Event) => {
    if (ended) return;
    ended = true;
    // The page found that the session ended (expiry, or a sign-out in another tab): clear stored items now.
    clearStoredItems(true);
    reason = String((event as CustomEvent | undefined)?.detail?.reason || '');
    render();
  };
  window.addEventListener('platform-signed-out', end);
  render();
  return {end, clear() { window.removeEventListener('platform-signed-out', end); root.render(null); }};
}
