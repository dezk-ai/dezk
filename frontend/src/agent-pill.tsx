/* The owner (2026-11-02): the floating pill names the current agent over the chat, and toggles the
 * agent settings modal (Edit agent, Routines, Skills). It mirrors the chat header's agent name and icon,
 * which the bot list keeps current. */
import {useEffect, useRef, useState, type ReactNode} from 'react';
import {skillUpdatePhrase, useListedBots} from './app/shell';

export function AgentPill({open, skillUpdates = 0, onOpen, computer, children}: {open: boolean; skillUpdates?: number; onOpen: (opener?: Element | null) => void; computer?: ReactNode; children?: ReactNode}) {
  const [lineState, setLineState] = useState<{hidden: boolean; text: string}>({hidden: true, text: ''});
  const listed = useListedBots();
  const listedBot = listed.bots.find(bot => bot.id === listed.current);
  const icon = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const line = document.getElementById('chat-bot-line'), avatar = document.getElementById('chat-bot-avatar');
    if (!line) return;
    const sync = () => {
      setLineState({hidden: Boolean(line.hidden), text: (line.textContent || '').trim()});
      const target = icon.current;
      if (!target || !avatar) return;
      target.replaceChildren(...[...avatar.childNodes].map(node => node.cloneNode(true)));
      for (const name of ['style', 'data-accent']) {
        const value = avatar.getAttribute(name);
        if (value === null) target.removeAttribute(name); else target.setAttribute(name, value);
      }
    };
    const observer = new MutationObserver(sync);
    observer.observe(line, {childList: true, characterData: true, subtree: true, attributes: true});
    if (avatar) observer.observe(avatar, {childList: true, characterData: true, subtree: true, attributes: true});
    sync();
    return () => observer.disconnect();
  }, []);
  const name = lineState.hidden ? '' : (lineState.text || listedBot?.name || '');
  const suffix = skillUpdatePhrase(skillUpdates);
  // The owner (2026-11-02): the computer's on/off icon rides in the same float, without its word.
  return <span className="agent-float" hidden={!name}>
    <button id="agent-pill" className="agent-pill" type="button" title={open ? 'Close agent settings' : 'Agent settings: edit, routines and skills'}
      aria-label={`${name}: ${open ? 'close agent settings' : 'agent settings'}${suffix}`} aria-expanded={open} aria-controls="agent-settings" onClick={event => onOpen(event.currentTarget)}>
      <span ref={icon} className="avatar small" aria-hidden="true"></span><span className="agent-pill-name">{name}</span>{!!skillUpdates && <span className="setup-badge num" aria-hidden="true">{skillUpdates}</span>}</button>
    {children}{computer}</span>;
}
