// The read-only About section of a built-in assistant (ADR 0155 Admin assistant).
// An ordinary bot shows its description in the bot panel; a built-in assistant cannot be edited, so the
// panel shows this instead. Its text comes from constants and from the server's page data, never from
// the model or the client. It has no edit controls.
import {useEffect, useState, type ReactNode} from 'react';
import {createPortal} from 'react-dom';

/** The sentence that names the company model, from the server's display name when it has one. */
export const modelSentence = (model?: string) => model ? `It uses the company model, ${model}.` : 'It uses the company model.';

/** The owner (2026-10-23, 2026-11-04): while an assistant is open, the panel has About, Routines and Skills, as a bot's
 * panel has Routines, Skills and Edit bot. The app shell (app.tsx) owns the views and listens for this event. */
export const PANEL_EVENT = 'platform:assistant-panel';
/** The window event that a view of an extension sends when a click opens it, in the capture phase of that click. It
 * closes the Admin assistant and an open room, as a click on a bot does. The open edition sends none. */
export const VIEW_OPENED = 'platform:view-opened';
export type PanelView = 'about' | 'routines' | 'skills';
/** The kind of a built-in assistant: 'admin' in the open edition. docs/editions.md: an extension names its own kind. */
export type AssistantKind = string;
/** `assistant` with `open` says that an assistant opened or closed; `view` picks a view; `show` opens the panel,
 * and `hide` closes it on a phone, where the panel is a sheet over the conversation. */
export type PanelDetail = {assistant?: AssistantKind; open?: boolean; view?: PanelView; show?: boolean; hide?: boolean};
export function assistantPanel(detail: PanelDetail) {
  window.dispatchEvent(new CustomEvent<PanelDetail>(PANEL_EVENT, {detail}));
}

/** Say to the app shell that this assistant is open, for as long as it is. */
type Listed = {bots: {id: string; kind?: string}[]; current: string | null};
const listedBots = () => (window as Window & {__platformBots?: Listed}).__platformBots || {bots: [], current: null};

/** An internal issue, ADR 0209: this assistant's bot, when the company runs one, for the rail entry that opens it. */
export function useAssistantBot(assistant: AssistantKind) {
  const [listed, setListed] = useState(listedBots);
  useEffect(() => {
    const changed = () => setListed(listedBots());
    window.addEventListener('platform-bots', changed);
    changed();
    return () => window.removeEventListener('platform-bots', changed);
  }, []);
  const id = listed.bots.find(bot => bot.kind === assistant + '_assistant')?.id;
  return {id, current: !!id && listed.current === id};
}

export function chooseAssistantBot(id: string) {
  window.dispatchEvent(new CustomEvent('platform:choose-bot', {detail: id}));
}

/** The page an assistant bot's view links to, for what only that page holds. */
export function useAssistantPageLink(assistant: AssistantKind, open: () => void) {
  useEffect(() => {
    const opened = (event: Event) => { if ((event as CustomEvent<string>).detail === assistant) open(); };
    window.addEventListener('platform:assistant-page', opened);
    return () => window.removeEventListener('platform:assistant-page', opened);
  }, [assistant, open]);
}

export function useAssistantPanel(assistant: AssistantKind, open: boolean) {
  useEffect(() => {
    if (!open) return;
    assistantPanel({assistant, open: true});
    return () => assistantPanel({assistant, open: false});
  }, [assistant, open]);
}

/** Open the bot panel at About and move focus to the section. Works in Simple and Full modes. */
export function showAbout(id: string) {
  assistantPanel({view: 'about', show: true});
  requestAnimationFrame(() => {
    const section = document.getElementById(id);
    section?.scrollIntoView({block: 'nearest'});
    section?.focus({preventScroll: true});
  });
}

/** The one-sentence intro at the top of an empty conversation, with Learn more. */
export function AssistantIntro({text, about}: {text: string; about: string}) {
  return <p className="assistant-intro">{text}{' '}
    <button type="button" className="assistant-learn-more" aria-controls={about} onClick={() => showAbout(about)}>Learn more</button></p>;
}

/** The panel view's host while the assistant is open: the shell's section, or a new one in the panel without it. */
export function usePanelHost(open: boolean, view: PanelView = 'about') {
  const [host, setHost] = useState<HTMLElement | null>(null);
  useEffect(() => {
    if (!open) return;
    const own = document.getElementById(`assistant-panel-${view}`);
    if (own) { setHost(own); return () => setHost(null); }
    const panel = document.getElementById('panel');
    if (!panel) return;
    const element = document.createElement('div');
    element.className = 'assistant-about-panel';
    panel.appendChild(element);
    setHost(element);
    return () => { element.remove(); setHost(null); };
  }, [open, view]);
  return host;
}

/** The About section in the bot panel: what it is, who can use it, what it can look up, and its limits. */
export function AssistantAbout({open, id, name, glyph, lines, lookUp, none, routines = []}: {open: boolean; id: string; name: string; glyph: ReactNode;
    lines: ReactNode[]; lookUp: string[]; none: string; routines?: ReactNode[]}) {
  const host = usePanelHost(open);
  if (!host) return null;
  return createPortal(<section id={id} className="assistant-about" aria-labelledby={`${id}-title`} tabIndex={-1}>
    <div className="bot-details-heading"><span className="avatar assistant-avatar" aria-hidden="true">{glyph}</span>
      <div><h3 id={`${id}-title`}>{name}</h3><span className="muted small">Built-in assistant</span></div></div>
    <span className="muted small">About</span>
    <div className="instructions assistant-about-text">
      {lines.slice(0, 2).map((line, index) => <p key={index}>{line}</p>)}
      {lookUp.length ? <><p>It can look up:</p><ul className="assistant-about-areas">{lookUp.map(item => <li key={item}>{item}</li>)}</ul></>
        : <p>{none}</p>}
      {lines.slice(2).map((line, index) => <p key={index + 2}>{line}</p>)}
    </div>
    {routines.length > 0 && <>
      {/* The owner (2026-10-23): the Routines view keeps one short line; the full explanation is here. */}
      <span className="muted small">Routines</span>
      <div className="instructions assistant-about-text assistant-about-routines">{routines.map((line, index) => <p key={index}>{line}</p>)}</div>
    </>}
    <p className="muted small">{name} is built in. It cannot be edited or renamed.</p>
  </section>, host);
}
