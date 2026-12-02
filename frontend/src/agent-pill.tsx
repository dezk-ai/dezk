/* The owner (2026-11-02): Simple mode names the current agent in a pill over the chat, and the pill
 * opens the agent's panel on its Computer tab. It mirrors the chat header's agent name and icon, which the
 * bot list keeps current; the stylesheet shows it only while Simple mode hides that header. */
import {useEffect, useRef, useState, type ReactNode} from 'react';

export function AgentPill({open, onOpen, computer, children}: {open: boolean; onOpen: () => void; computer?: ReactNode; children?: ReactNode}) {
  const [name, setName] = useState('');
  const icon = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const line = document.getElementById('chat-bot-line'), avatar = document.getElementById('chat-bot-avatar');
    if (!line) return;
    const sync = () => {
      setName(line.hidden ? '' : (line.textContent || '').trim());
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
  // The owner (2026-11-02): the computer's on/off icon rides in the same float, without its word.
  return <span className="agent-float" hidden={!name}>
    <button id="agent-pill" className="agent-pill" type="button" title={open ? 'Hide this agent\'s panel' : 'Open this agent: computer, routines, skills and settings'}
      aria-label={`${name}: open this agent`} aria-expanded={open} aria-controls="panel" onClick={onOpen}>
      <span ref={icon} className="avatar small" aria-hidden="true"></span><span className="agent-pill-name">{name}</span></button>
    {children}{computer}</span>;
}
