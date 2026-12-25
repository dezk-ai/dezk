/* Account modal (desktop two-pane settings dialog; phone drill-down sheet): identity, navigation, appearance, and preferences. */
import {Fragment, memo, useEffect, useRef, useState, type ReactNode} from 'react';
import {openAbout} from '../about';
import {ActivityNoticeSection} from '../activity-settings';
import {AlertSettings} from '../alert-settings';
import {AnnouncementManager} from '../announcement-manager';
import type {AccountIdentityProps, AccountPage, AccountPageEntry, Bootstrap, FontStyle, TextSize, Theme} from '../app-types';
import {DictationSettings, dictationSupported} from '../dictation';
import {saveAskBeforeTrash, useFilesPreferences} from '../files-preferences';
import {InfoTip} from '../info-tip';
import {interfaceMode, type InterfaceMode} from '../interface-mode';
import {usePhone} from '../media-queries';
import {NavIcon, type NavIconDrawn, type NavIconName} from '../nav-icons';
import {ReadAloudSettings, readAloudSupported} from '../read-aloud';
import {useSlot} from '../slots';
import {applyAppearance, FONT_STYLES, fontStyle, TEXT_DEFAULTS, TEXT_SIZE_WORDS, TEXT_SIZES, textSize, THEMES} from './appearance';
import {accountPages, extensionPages, HELP_AFTER_ABOUT} from './shell';

type SavedAppearance = {theme: Theme; text_size: TextSize};
type AppearanceChoice = SavedAppearance & {font: FontStyle; interface_mode: InterfaceMode};

const PAGE_KEYWORDS: Record<string, string> = {
  appearance: 'theme colors dark light graphite daylight paper sage dusk contrast font text size layout simple full trash files timezone',
  notifications: 'alerts unread badge desktop sound',
  'read-aloud': 'voice dictation microphone wake word speech audio read aloud speed',
  privacy: 'data deletion policy activity viewers sharing retention',
  announcements: 'banners notices broadcast schedule maintenance company',
  help: 'about version build updates whats new support',
};
const ACCOUNT_KEYS = new Set(['privacy', 'announcements', 'help']);
const NAV_PATHS: Record<string, ReactNode> = {
  appearance: <><circle cx="12" cy="12" r="9"/><path d="M12 3a9 9 0 0 0 0 18c1.1 0 2-.9 2-2 0-.5-.2-1-.5-1.3-.3-.3-.5-.8-.5-1.2 0-1.1.9-2 2-2h2c2.2 0 4-1.8 4-4 0-4.4-4-7.5-9-7.5z"/><circle cx="7.5" cy="11.5" r="1"/><circle cx="10.5" cy="7.5" r="1"/><circle cx="15" cy="8.5" r="1"/></>,
  notifications: <><path d="M6 16v-5a6 6 0 1 1 12 0v5l2 2H4l2-2z"/><path d="M10 18a2 2 0 0 0 4 0"/></>,
  'read-aloud': <><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3M9 21h6"/></>,
  privacy: <><path d="M12 3l7 3v6c0 4.5-3 7.8-7 9-4-1.2-7-4.5-7-9V6l7-3z"/><path d="M9 12l2 2 4-4"/></>,
  help: <><circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 0 1 4.8.9c0 1.6-2.3 2.1-2.3 3.6"/><circle cx="12" cy="17" r=".6" fill="currentColor" stroke="none"/></>,
  announcements: <><path d="M4 11v2a2 2 0 0 0 2 2h2l5 4V5L8 9H6a2 2 0 0 0-2 2z"/><path d="M17 9a4 4 0 0 1 0 6"/></>,
};
const DEFAULT_ICON = <><rect x="4" y="4" width="6" height="6" rx="1.2"/><rect x="14" y="4" width="6" height="6" rx="1.2"/><rect x="4" y="14" width="6" height="6" rx="1.2"/><rect x="14" y="14" width="6" height="6" rx="1.2"/></>;

function AccountNavIcon({name, icon}: {name: string; icon?: NavIconName | NavIconDrawn}) {
  if (icon) return <NavIcon name={icon}/>;
  return <svg className="account-nav-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">{NAV_PATHS[name] ?? DEFAULT_ICON}</svg>;
}

const initialsOf = (name: string) => {
  const parts = name.trim().split(/[\s._-]+/).filter(Boolean);
  return !parts.length ? '?' : parts.length === 1 ? parts[0].slice(0, 2).toUpperCase() : (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
};
const sameAppearance = (a: AppearanceChoice, b: AppearanceChoice) =>
  a.theme === b.theme && a.text_size === b.text_size && a.font === b.font && a.interface_mode === b.interface_mode;

export const Account = memo(function Account({data, csrf, open = true, page, setPage}: {data: Bootstrap; csrf: string; open?: boolean; page: AccountPage | null; setPage: (page: AccountPage | null) => void}) {
  const {account, member} = data;
  const phone = usePhone();
  const [query, setQuery] = useState('');
  const [opened, setOpened] = useState<string[]>(page ? [page] : []);
  const [look, setLook] = useState<SavedAppearance | null>(member ? {theme: member.appearance.theme, text_size: textSize(member.appearance.text_size)} : null);
  const name = member?.display_name || account.email;
  const sameName = name.trim().toLocaleLowerCase() === account.email.trim().toLocaleLowerCase();
  const version = data.about?.build?.version;
  const pages = extensionPages(), pageNames = accountPages();
  const reads = Boolean(member && data.shell.voice && (data.shell.voice.provider_voice || (readAloudSupported() && data.shell.voice.browser_voices !== 'off')));
  const dictates = Boolean(member && data.shell.voice?.dictation && dictationSupported());
  const shown: Record<string, boolean> = {
    appearance: Boolean(member), notifications: Boolean(data.shell.alerts && member), 'read-aloud': Boolean(reads || dictates),
    ...Object.fromEntries(pages.map(p => [p.id, Boolean(member && p.shown(data.shell) && p.name)])),
    privacy: Boolean(member), announcements: Boolean(member && account.announcements_url), help: true,
  };
  const values: Record<string, ReactNode> = {
    appearance: look && `${THEMES.find(([k]) => k === look.theme)?.[1] || 'Dark'} · ${TEXT_SIZE_WORDS[look.text_size]}`,
    help: version && `Version ${version}`,
  };
  const extValueKeys = new Set<string>();
  const accountSlot = useSlot('account.page');
  for (const entry of accountSlot) {
    const row = entry.data as AccountPageEntry;
    if ('value' in row && shown[row.value]) {
      values[row.value] = entry.render?.({csrf});
      extValueKeys.add(row.value);
    }
  }
  const help = useSlot('account.help');
  const identityParts = accountSlot.filter(entry => (entry.data as {place?: string}).place === 'identity');
  const visiblePages = pageNames.filter(([k]) => shown[k]);
  const current = page && shown[page] ? page : null;
  const activePage: AccountPage | null = phone ? current : (current ?? visiblePages[0]?.[0] ?? null);
  const previous = useRef<AccountPage | null>(current);

  useEffect(() => { if (!open && query) setQuery(''); }, [open]);
  useEffect(() => { if (activePage && !opened.includes(activePage)) setOpened(prev => prev.includes(activePage) ? prev : [...prev, activePage]); }, [activePage]);
  useEffect(() => {
    const was = previous.current; previous.current = current;
    if (!phone || was === current || document.getElementById('account')?.hidden) return;
    document.getElementById(current ? `account-page-${current}-title` : `account-row-${was}`)?.focus();
  }, [current, phone]);

  const q = query.trim().toLocaleLowerCase();
  const matches = (k: string, label: string) => !q || phone || `${label} ${PAGE_KEYWORDS[k] ?? ''}`.toLocaleLowerCase().includes(q);
  const preferenceItems = visiblePages.filter(([k, l]) => !ACCOUNT_KEYS.has(k) && matches(k, l));
  const accountItems = visiblePages.filter(([k, l]) => ACCOUNT_KEYS.has(k) && matches(k, l));
  const back = () => setPage(null);

  const pageFrame = (key: AccountPage, render: () => ReactNode, keepMounted = false) => {
    if (!shown[key]) return null;
    const isShown = phone ? current === key : activePage === key;
    if (!isShown && !keepMounted) return null;
    return <section className="account-page" id={`account-page-${key}`} hidden={!isShown} aria-labelledby={`account-page-${key}-title`}>
      <div className="account-page-head">
        <button type="button" className="account-back" aria-label="Back to Account" onClick={back}><span aria-hidden="true">‹</span> Account</button>
        <h3 id={`account-page-${key}-title`} tabIndex={-1} data-autofocus={phone && current === key ? '' : undefined}>{pageNames.find(([item]) => item === key)![1]}</h3>
      </div>
      {render()}
    </section>;
  };

  const renderNavGroup = (id: string, heading: string, items: [AccountPage, string][], firstOffset: boolean) =>
    items.length > 0 && <div className="account-nav-group">
      <span className="account-nav-heading" id={`account-group-${id}`}>{heading}</span>
      <ul className="account-rows" aria-labelledby={`account-group-${id}`}>
        {items.map(([key, label], idx) => {
          const isActive = !phone && activePage === key;
          return <li key={key}>
            <button type="button" className={'account-row' + (isActive ? ' active' : '')} id={`account-row-${key}`}
              aria-current={isActive ? 'page' : undefined}
              data-autofocus={phone ? (current === null && firstOffset && idx === 0 ? '' : undefined) : (isActive ? '' : undefined)}
              onClick={() => setPage(key)}>
              <AccountNavIcon name={key} icon={pages.find(item => item.id === key)?.icon}/>
              <span className="account-row-label">{label}</span>
              {values[key] && <span className={'account-row-value' + (extValueKeys.has(key) ? ' is-ext-value' : '')}>{values[key]}</span>}
              <span className="account-row-go" aria-hidden="true">›</span>
            </button>
          </li>;
        })}
      </ul>
    </div>;

  return <div className="account-pane" data-view={phone ? (current ? 'page' : 'list') : 'modal'} onKeyDown={event => {
    if (!phone || event.key !== 'Escape' || !current || (event.target as Element).closest?.('details[open]')) return;
    event.preventDefault(); back();
  }}>
    <div className="account-list" hidden={phone && current !== null}>
      <div className="account-mobile-head"><h2>Account</h2></div>
      <label className="account-search">
        <NavIcon name="search"/>
        <input type="search" value={query} onChange={event => setQuery(event.target.value)}
          onKeyDown={event => {
            if (event.key === 'Escape' && query) {
              event.preventDefault();
              event.stopPropagation();
              setQuery('');
            }
          }}
          placeholder="Search settings" aria-label="Search settings" autoComplete="off"/>
      </label>
      <div className="account-nav-scroll" role="navigation" aria-label="Account settings">
        {renderNavGroup('preferences', 'Preferences', preferenceItems, true)}
        {renderNavGroup('account', 'Account', accountItems, preferenceItems.length === 0)}
        {!preferenceItems.length && !accountItems.length && <p className="account-nav-empty muted small">No matching settings.</p>}
      </div>
      <div className="account-identity">
        <div className="account-who">
          <span className="account-avatar" aria-hidden="true">{initialsOf(name)}</span>
          <div className="account-who-text">
            <span className="account-who-name-row">
              <strong id="account-name">{name}</strong>
              {member && <InfoTip text={`${member.organization}: ${member.role}`}/>}
            </span>
            {!sameName && <span className="account-who-email">{account.email}</span>}
            {!member && <span className="account-who-email">No active company</span>}
          </div>
          <form method="post" action={account.logout_url} className="signout">
            <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>
            <button className="secondary" type="submit">Sign out</button>
          </form>
        </div>
        {identityParts.map(entry => <Fragment key={entry.id}>{entry.render?.({csrf, account, member} satisfies AccountIdentityProps)}</Fragment>)}
      </div>
    </div>
    <div className="account-main" hidden={phone && current === null}>
      {pageFrame('appearance', () => <>
        <div className="account-timezone-row" id="account-timezone">
          <span className="muted small">Time zone</span>
          <strong className="small">{member?.timezone || 'Not reported'}</strong>
          <InfoTip text="Taken from this browser when chat connects. The agent's clock and your reminders use it."/>
        </div>
        {member && <Appearance appearance={member.appearance} csrf={csrf} onSaved={saved => setLook({theme: saved.theme, text_size: saved.text_size})}/>}
      </>)}
      {pageFrame('notifications', () => data.shell.alerts && member && <AlertSettings csrf={csrf}/>)}
      {pageFrame('read-aloud', () => member && <div className="voice-page">
        {reads && <div className="voice-section-group"><h4 id="read-aloud-settings-title" className="voice-group-title">Read aloud</h4><ReadAloudSettings/></div>}
        {dictates && <DictationSettings/>}
      </div>)}
      {pages.map(p => <Fragment key={p.id}>{pageFrame(p.id, () => p.render?.({csrf, open: activePage === p.id}),
        p.keep === 'always' || (p.keep === 'opened' && opened.includes(p.id)))}</Fragment>)}
      {pageFrame('privacy', () => member && <div className="settings-page-stack">
        <section className="account-section settings-group" aria-label="Your data">
          <div className="voice-row-label-line">
            <h4 className="voice-group-title">Your data</h4>
            <InfoTip text="Your company decides which services and model providers Dezk uses, and sets how long conversations are kept. Contact your company administrator to ask for your data to be deleted."/>
          </div>
          <div className="voice-card">
            <div className="voice-row">
              <span className="voice-row-title">Data retention</span>
              <span className="voice-inline-status">Managed by your company</span>
            </div>
            {account.privacy_url && <a className="voice-row voice-row-link" href={account.privacy_url} target="_blank" rel="noopener">
              <span className="voice-row-title">Privacy policy</span>
              <span className="voice-row-go" aria-hidden="true">↗</span>
            </a>}
          </div>
        </section>
        {data.shell.activity_notice && <ActivityNoticeSection notice={data.shell.activity_notice}/>}
      </div>)}
      {pageFrame('announcements', () => member && account.announcements_url &&
        <AnnouncementManager apiUrl={`${account.announcements_url.replace(/\/?$/, '/')}api/`} csrf={csrf} open={open && activePage === 'announcements'}/>)}
      {pageFrame('help', () => <div className="settings-page-stack">
        {member && help.filter(e => (e.order ?? 0) < HELP_AFTER_ABOUT).map(entry => <Fragment key={entry.id}>{entry.render?.({})}</Fragment>)}
        <div className="voice-card">
          <div className="voice-row">
            <span className="voice-row-title">App version</span>
            <span className="voice-inline-status help-version-value">{version || 'Not recorded'}</span>
          </div>
          {member && <a className="voice-row voice-row-link" href="/updates/?client=standalone">
            <span className="voice-row-title">What's new</span>
            <span className="voice-row-go" aria-hidden="true">›</span>
          </a>}
          <button type="button" className="voice-row voice-row-link" id="account-about" onClick={openAbout}>
            <span className="voice-row-title">About Dezk</span>
            <span className="voice-row-go" aria-hidden="true">›</span>
          </button>
        </div>
        {member && help.filter(e => (e.order ?? 0) >= HELP_AFTER_ABOUT).map(entry => <Fragment key={entry.id}>{entry.render?.({})}</Fragment>)}
      </div>)}
    </div>
  </div>;
});

function Appearance({appearance, csrf, onSaved}: {appearance: NonNullable<Bootstrap['member']>['appearance']; csrf: string;
    onSaved?: (saved: SavedAppearance) => void}) {
  const initial: AppearanceChoice = {theme: appearance.theme, text_size: textSize(appearance.text_size), font: fontStyle(appearance.font),
    interface_mode: interfaceMode(appearance.interface_mode)};
  const [current, setCurrent] = useState<AppearanceChoice>(initial);
  const [message, setMessage] = useState('');
  const savedRef = useRef(initial);
  const currentRef = useRef(initial);
  const pendingRef = useRef<AppearanceChoice | null>(null);
  const inFlightRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => { mountedRef.current = true; return () => { mountedRef.current = false; }; }, []);
  const step = TEXT_SIZES.indexOf(current.text_size);
  const textIsDefault = current.text_size === TEXT_DEFAULTS.text_size && current.font === TEXT_DEFAULTS.font;

  async function flush() {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    try {
      while (pendingRef.current) {
        const target = pendingRef.current;
        pendingRef.current = null;
        if (sameAppearance(target, savedRef.current)) {
          if (mountedRef.current && !pendingRef.current) setMessage('Appearance saved.');
          continue;
        }
        try {
          const response = await fetch(appearance.url, {method: 'POST', credentials: 'same-origin',
            headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
            // Owner, 2026-11-03: one wide layout; the server still expects the layout key, so the page sends it.
            body: JSON.stringify({...target, layout: 'workspace'})});
          if (!response.ok) throw new Error('save failed');
          savedRef.current = target;
          if (mountedRef.current && !pendingRef.current) { onSaved?.(target); setMessage('Appearance saved.'); }
        } catch (_) {
          if (!pendingRef.current) {
            const fallback = savedRef.current;
            currentRef.current = fallback;
            Object.assign(appearance, fallback);
            applyAppearance(fallback.theme, fallback.text_size, fallback.font, fallback.interface_mode);
            if (mountedRef.current) { setCurrent(fallback); onSaved?.(fallback); setMessage('Appearance could not be saved. Try again.'); }
          }
        }
      }
    } finally { inFlightRef.current = false; }
  }

  function update(patch: Partial<AppearanceChoice>) {
    const next = {...currentRef.current, ...patch};
    if (sameAppearance(next, currentRef.current)) return;
    currentRef.current = next;
    Object.assign(appearance, next);
    setCurrent(next);
    setMessage('');
    applyAppearance(next.theme, next.text_size, next.font, next.interface_mode);
    onSaved?.(next);
    pendingRef.current = next;
    void flush();
  }

  return <section className="appearance-settings" aria-labelledby="account-page-appearance-title">
    <fieldset><legend className="appearance-legend-tip">Interface <InfoTip text="Permissions stay the same in both modes."/></legend>
      <div className="appearance-mode-grid">
        {([['simple', 'Simple', 'Conversations and common actions.'], ['full', 'Full', 'All workspace controls and panels.']] as const).map(([mode, label, desc]) =>
          <button key={mode} type="button" className="secondary appearance-mode-card" aria-label={label}
            aria-describedby={`interface-mode-desc-${mode}`} aria-pressed={current.interface_mode === mode}
            onClick={() => update({interface_mode: mode})}>
            <svg className="appearance-mode-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
              <rect x="3" y="4" width="18" height="16" rx="3"/>{mode === 'simple' ? <path d="M8 10h8M8 14h5"/> : <path d="M9 4v16M15 4v16"/>}
            </svg>
            <span className="appearance-mode-title">{label}</span>
            <span className="appearance-mode-desc" id={`interface-mode-desc-${mode}`}>{desc}</span>
          </button>)}
      </div>
    </fieldset>
    <fieldset><legend>Colors</legend><div className="appearance-options">
      {THEMES.map(([theme, label]) => <button key={theme} type="button" className="secondary" aria-pressed={current.theme === theme} onClick={() => update({theme})}>{label}</button>)}
    </div></fieldset>
    <div className={`appearance-preview ${current.theme}`} aria-label="Appearance preview">
      <span className="preview-rail"><i/><i/><i/></span><span className="preview-chat"><i/><i/><i/></span><span className="preview-panel"><i/></span>
    </div>
    <fieldset className="appearance-card-group">
      <legend id="text-size-label">Typography</legend>
      <div className="voice-card">
        <div className="voice-row">
          <span className="voice-row-title">Text size</span>
          <div className="text-size-control" role="group" aria-labelledby="text-size-label">
            <button type="button" className="secondary" aria-label="Smaller text" disabled={step <= 0} onClick={() => update({text_size: TEXT_SIZES[step - 1]})}>A−</button>
            <output id="text-size-value" aria-live="polite">{current.text_size}%</output>
            <button type="button" className="secondary" aria-label="Larger text" disabled={step >= TEXT_SIZES.length - 1} onClick={() => update({text_size: TEXT_SIZES[step + 1]})}>A+</button>
          </div>
        </div>
        <div className="voice-row">
          <span className="voice-row-title">Font style</span>
          <div className="appearance-options">
            {FONT_STYLES.map(([font, label]) => <button key={font} type="button" className="secondary" data-font-choice={font} aria-pressed={current.font === font} onClick={() => update({font})}>{label}</button>)}
          </div>
        </div>
      </div>
    </fieldset>
    <div className="text-preview" aria-label="Text preview" data-font-choice={current.font} style={{fontSize: '0.875rem'}}>
      <p><strong>Assistant</strong> · The report is ready. I read three files and cited each one.</p>
      <p className="muted">Code keeps its font: <code>workspace/plan.md</code></p>
    </div>
    <div className="appearance-footer-actions">
      <button className="secondary" type="button" disabled={textIsDefault} onClick={() => update(TEXT_DEFAULTS)}>Reset text to defaults</button>
      <p className="muted small" role="status">{message}</p>
    </div>
    <FilesPreference/>
  </section>;
}

/* ADR 0188 amendment (owner, 2026-10-21): turns the Move to Trash question back on, or off. */
function FilesPreference() {
  const prefs = useFilesPreferences();
  const [message, setMessage] = useState('');
  if (!prefs.url) return null;
  return <fieldset className="files-preference"><legend>Files</legend>
    <div className="voice-card">
      <div className="files-preference-row voice-row">
        <label className="files-preference-choice">
          <input type="checkbox" checked={prefs.ask} onChange={event => {
            const ask = event.target.checked;
            setMessage('');
            void saveAskBeforeTrash(ask).then(saved => setMessage(saved ? (ask ? 'Files will ask before moving items to Trash.' : 'Files will move items to Trash without asking.')
              : 'Your choice could not be saved. Try again.'));
          }}/>
          <span>Ask before moving files to Trash</span>
        </label>
        <InfoTip text="Trash keeps items until you delete them for ever, and Undo is available. Delete for ever always asks."/>
      </div>
    </div>
    <output className="muted small files-preference-message">{message}</output>
  </fieldset>;
}
