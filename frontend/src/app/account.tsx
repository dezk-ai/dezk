/* Account drawer: identity, sub-pages, appearance settings, and file trash preference. */
import {Fragment, useEffect, useRef, useState, type ReactNode} from 'react';
import {openAbout} from '../about';
import {ActivityNoticeSection} from '../activity-settings';
import {AlertSettings} from '../alert-settings';
import type {AccountIdentityProps, AccountPage, AccountPageEntry, Bootstrap, TextSize, Theme} from '../app-types';
import {DictationSettings, dictationSupported} from '../dictation';
import {saveAskBeforeTrash, useFilesPreferences} from '../files-preferences';
import {interfaceMode} from '../interface-mode';
import {ReadAloudSettings, readAloudSupported} from '../read-aloud';
import {useSlot} from '../slots';
import {applyAppearance, FONT_STYLES, fontStyle, TEXT_DEFAULTS, TEXT_SIZE_WORDS, TEXT_SIZES, textSize, THEMES} from './appearance';
import {accountPages, extensionPages, HELP_AFTER_ABOUT} from './shell';

type SavedAppearance = {theme: Theme; text_size: TextSize};

export function Account({data, csrf, page, setPage}: {data: Bootstrap; csrf: string; page: AccountPage | null; setPage: (page: AccountPage | null) => void}) {
  const {account, member} = data;
  // The extension's pages that this page view opened: a page with `keep` opened holds its content from then on.
  const [opened, setOpened] = useState<string[]>(page ? [page] : []);
  const [look, setLook] = useState<SavedAppearance | null>(member
    ? {theme: member.appearance.theme, text_size: textSize(member.appearance.text_size)} : null);
  const name = member?.display_name || account.email;
  const sameName = name.trim().toLocaleLowerCase() === account.email.trim().toLocaleLowerCase();
  const version = data.about?.build?.version;
  const pages = extensionPages(), pageNames = accountPages();
  // ADR 0305 slice 2: the company voice reads replies on any browser; otherwise the browser voices need speech synthesis.
  const reads = Boolean(member && data.shell.voice && (data.shell.voice.provider_voice
    || (readAloudSupported() && data.shell.voice.browser_voices !== 'off')));
  const dictates = Boolean(member && data.shell.voice?.dictation && dictationSupported());
  const shown: Record<string, boolean> = {appearance: Boolean(member), notifications: Boolean(data.shell.alerts && member),
    'read-aloud': Boolean(reads || dictates),
    ...Object.fromEntries(pages.map(page => [page.id, Boolean(member && page.shown(data.shell) && page.name)])),
    privacy: Boolean(member), help: true};
  const values: Record<string, ReactNode> = {
    appearance: look && `${THEMES.find(([key]) => key === look.theme)?.[1] || 'Graphite'} · ${TEXT_SIZE_WORDS[look.text_size]}`,
    notifications: null, 'read-aloud': null, privacy: null, help: version && `Version ${version}`};
  // An extension's row value of a page (slot account.page).
  for (const entry of useSlot('account.page')) {
    const row = (entry.data as AccountPageEntry);
    if ('value' in row && shown[row.value]) values[row.value] = entry.render?.({csrf});
  }
  const help = useSlot('account.help');
  const identityParts = useSlot('account.page').filter(entry => (entry.data as {place?: string}).place === 'identity');
  const current = page && shown[page] ? page : null;
  const previous = useRef<AccountPage | null>(current);
  useEffect(() => { if (current && !opened.includes(current)) setOpened([...opened, current]); }, [current]);
  // The page title takes focus when a page opens; back puts focus on the row that opened it.
  useEffect(() => {
    const was = previous.current; previous.current = current;
    if (was === current || document.getElementById('account')?.hidden) return;
    document.getElementById(current ? `account-page-${current}-title` : `account-row-${was}`)?.focus();
  }, [current]);
  const back = () => setPage(null);
  const pageFrame = (key: AccountPage, children: ReactNode) => {
    const title = pageNames.find(([item]) => item === key)![1];
    return shown[key] && <section className="account-page" id={`account-page-${key}`} hidden={current !== key} aria-labelledby={`account-page-${key}-title`}>
      <div className="account-page-head"><button type="button" className="account-back" aria-label="Back to Account" onClick={back}><span aria-hidden="true">‹</span> Account</button>
        <h3 id={`account-page-${key}-title`} tabIndex={-1} data-autofocus={current === key ? '' : undefined}>{title}</h3></div>
      {children}
    </section>;
  };
  return <div className="account-pane" onKeyDown={event => {
    // Escape on a page returns to the list; an open menu inside the page closes first.
    if (event.key !== 'Escape' || !current || (event.target as Element).closest?.('details[open]')) return;
    event.preventDefault(); back();
  }}>
    <div className="account-list" hidden={current !== null}>
      {account.announcements_url && <a className="account-row" href={account.announcements_url}>Manage company announcements</a>}
      <div className="account-identity">
        <div className="account-who"><div className="account-who-text"><strong id="account-name">{name}</strong>
          {!sameName && <span className="account-who-email">{account.email}</span>}
          <span className="muted small">{member ? `${member.organization} · ${member.role}` : 'No active company'}</span></div>
          <form method="post" action={account.logout_url} className="signout"><input type="hidden" name="csrfmiddlewaretoken" value={csrf}/><button className="secondary" type="submit">Sign out</button></form></div>
        {identityParts.map(entry => <Fragment key={entry.id}>{entry.render?.({csrf, account, member} satisfies AccountIdentityProps)}</Fragment>)}
      </div>
      <ul className="account-rows" aria-label="Account settings">
        {pageNames.filter(([key]) => shown[key]).map(([key, label], index) =>
          <li key={key}><button type="button" className="account-row" id={`account-row-${key}`} data-autofocus={current === null && index === 0 ? '' : undefined}
            onClick={() => setPage(key)}><span className="account-row-label">{label}</span>
            {values[key] && <span className="account-row-value">{values[key]}</span>}<span className="account-row-go" aria-hidden="true">›</span></button></li>)}
      </ul>
    </div>
    {pageFrame('appearance', (current === 'appearance' || opened.includes('appearance')) && <>
      <p className="muted small" id="account-timezone">Time zone: <strong>{member?.timezone || 'not yet reported'}</strong> · taken from this browser when chat connects; the agent's clock and your reminders use it.</p>
      {member && <Appearance appearance={member.appearance} csrf={csrf} onSaved={saved => setLook({theme: saved.theme, text_size: saved.text_size})}/>}
    </>)}
    {pageFrame('notifications', (current === 'notifications' || opened.includes('notifications')) && data.shell.alerts && member && <AlertSettings csrf={csrf}/>)}
    {pageFrame('read-aloud', (current === 'read-aloud' || opened.includes('read-aloud')) && member && <>{dictates && <DictationSettings/>}
      {reads && <>{dictates && <h4 id="read-aloud-settings-title">Read aloud</h4>}<ReadAloudSettings/></>}</>)}
    {pages.map(page => <Fragment key={page.id}>{pageFrame(page.id, page.keep === 'opened' ? opened.includes(page.id) && page.render?.({csrf, open: current === page.id})
      : member && (page.keep === 'always' || current === page.id) && page.render?.({csrf, open: current === page.id}))}</Fragment>)}
    {pageFrame('privacy', member && <>
      <section className="account-section" aria-label="Your data">
        <p>Your company decides which services and model providers Dezk uses, and it controls the data it holds in Dezk.</p>
        <p>Your company sets how long conversations are kept. To ask for your data to be deleted, contact your company administrator.</p>
        {account.privacy_url && <p><a href={account.privacy_url} target="_blank" rel="noopener">Read the privacy policy</a></p>}
      </section>
      {data.shell.activity_notice && <ActivityNoticeSection notice={data.shell.activity_notice}/>}
    </>)}
    {pageFrame('help', (current === 'help' || opened.includes('help')) && <>
      {member && help.filter(entry => (entry.order ?? 0) < HELP_AFTER_ABOUT).map(entry => <Fragment key={entry.id}>{entry.render?.({})}</Fragment>)}
      {member && <a className="account-action" href="/updates/?client=standalone"><span><strong>What's new</strong><small>Recent changes to agents, computers, and administration.</small></span><span aria-hidden="true">→</span></a>}
      <button type="button" className="account-action" id="account-about" onClick={openAbout}><span><strong>About Dezk</strong><small>Version, build, your company, and details to copy for support.</small></span><span aria-hidden="true">→</span></button>
      {member && help.filter(entry => (entry.order ?? 0) >= HELP_AFTER_ABOUT).map(entry => <Fragment key={entry.id}>{entry.render?.({})}</Fragment>)}
    </>)}
  </div>;
}

function Appearance({appearance, csrf, onSaved}: {appearance: NonNullable<Bootstrap['member']>['appearance']; csrf: string;
    onSaved?: (saved: {theme: Theme; text_size: TextSize}) => void}) {
  const initial = {theme: appearance.theme, text_size: textSize(appearance.text_size), font: fontStyle(appearance.font),
    interface_mode: interfaceMode(appearance.interface_mode)};
  const [saved, setSaved] = useState(initial);
  const [draft, setDraft] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const changed = (Object.keys(draft) as (keyof typeof draft)[]).some(key => draft[key] !== saved[key]);
  const step = TEXT_SIZES.indexOf(draft.text_size);
  const textIsDefault = draft.text_size === TEXT_DEFAULTS.text_size && draft.font === TEXT_DEFAULTS.font;
  async function save() {
    if (busy || !changed) return;
    setBusy(true); setMessage('');
    try {
      const response = await fetch(appearance.url, {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
        // Owner, 2026-11-03: one wide layout; the server still expects the layout key, so the page sends it.
        body: JSON.stringify({...draft, layout: 'workspace'})});
      if (!response.ok) throw new Error('save failed');
      applyAppearance(draft.theme, draft.text_size, draft.font, draft.interface_mode);
      setSaved(draft);
      onSaved?.(draft);
      setMessage('Appearance saved.');
    } catch (_) { setMessage('Appearance could not be saved. Try again.'); }
    finally { setBusy(false); }
  }
  function resetText() {
    setDraft({...draft, ...TEXT_DEFAULTS});
    setMessage('Text size and font style are back to the defaults in the preview. Save to keep them.');
  }
  return <section className="appearance-settings" aria-labelledby="account-page-appearance-title">
    <div className="appearance-save-row">
      <button className="appearance-save" type="button" disabled={busy || !changed} onClick={() => void save()}>Save appearance</button>
    </div>
    <p className="muted small">Preview a choice, then save it for this company account across devices.</p>
    <fieldset disabled={busy}><legend>Interface</legend><div className="appearance-options">
      {(['simple', 'full'] as const).map(mode => <button key={mode} type="button" className="secondary" aria-pressed={draft.interface_mode === mode}
        onClick={() => setDraft({...draft, interface_mode: mode})}>{mode === 'simple' ? 'Simple' : 'Full'}</button>)}
    </div><p className="muted small">Simple keeps conversations and common actions in view. Full shows advanced controls. Permissions stay the same.</p></fieldset>
    <fieldset disabled={busy}><legend>Colors</legend><div className="appearance-options">
      {THEMES.map(([theme, label]) => <button key={theme} type="button" className="secondary" aria-pressed={draft.theme === theme}
        onClick={() => setDraft({...draft, theme})}>{label}</button>)}
    </div></fieldset>
    <div className={`appearance-preview ${draft.theme}`} aria-label="Appearance preview">
      <span className="preview-rail"><i/><i/><i/></span><span className="preview-chat"><i/><i/><i/></span><span className="preview-panel"><i/></span>
    </div>
    {/* Text size and font style; the preview shows the choice before it is saved. */}
    <fieldset disabled={busy}><legend id="text-size-label">Text size</legend><div className="text-size-control" role="group" aria-labelledby="text-size-label">
      <button type="button" className="secondary" aria-label="Smaller text" disabled={step <= 0}
        onClick={() => setDraft({...draft, text_size: TEXT_SIZES[step - 1]})}>A−</button>
      <output id="text-size-value" aria-live="polite">{draft.text_size}%</output>
      <button type="button" className="secondary" aria-label="Larger text" disabled={step >= TEXT_SIZES.length - 1}
        onClick={() => setDraft({...draft, text_size: TEXT_SIZES[step + 1]})}>A+</button>
    </div></fieldset>
    <fieldset disabled={busy}><legend>Font style</legend><div className="appearance-options">
      {FONT_STYLES.map(([font, label]) => <button key={font} type="button" className="secondary" data-font-choice={font} aria-pressed={draft.font === font}
        onClick={() => setDraft({...draft, font})}>{label}</button>)}
    </div></fieldset>
    <div className="text-preview" aria-label="Text preview" data-font-choice={draft.font}
      style={{fontSize: `${(0.875 * draft.text_size / saved.text_size).toFixed(4)}rem`}}>
      <p><strong>Assistant</strong> · The report is ready. I read three files and cited each one.</p>
      <p className="muted">Code keeps its font: <code>workspace/plan.md</code></p>
    </div>
    <button className="secondary" type="button" disabled={busy || textIsDefault} onClick={resetText}>Reset text to defaults</button>
    <p className="muted small" role="status">{message}</p>
    <FilesPreference/>
  </section>;
}

/* ADR 0188 amendment (owner, 2026-10-21): turns the Move to Trash question back on, or off.
 * It saves at once; Delete for ever and Empty trash always ask. */
function FilesPreference() {
  const prefs = useFilesPreferences();
  const [message, setMessage] = useState('');
  if (!prefs.url) return null;
  return <fieldset className="files-preference"><legend>Files</legend>
    <label className="files-preference-choice"><input type="checkbox" checked={prefs.ask} onChange={event => {
      const ask = event.target.checked;
      setMessage('');
      void saveAskBeforeTrash(ask).then(saved => setMessage(saved ? (ask ? 'Files will ask before moving items to Trash.' : 'Files will move items to Trash without asking.')
        : 'Your choice could not be saved. Try again.'));
    }}/><span>Ask before moving files to Trash</span></label>
    <p className="muted small">Trash keeps items until you delete them for ever, and Undo is available. Delete for ever always asks.</p>
    {/* An output, so the page's own "Appearance saved." line stays the one status paragraph. */}
    <output className="muted small files-preference-message">{message}</output>
  </fieldset>;
}
