/* Agent settings modal (desktop two-pane dialog; phone top-strip sheet): Edit agent, Routines, and Skills. */
import {memo, useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode} from 'react';
import {useAccents} from '../bot-accents';
import {BotIcon} from '../bot-icon';
import {usePhone} from '../media-queries';
import {parseRoute} from '../route';
import {isNonBotView, skillUpdatePhrase, useListedBots, type AgentSection} from './shell';

const SECTION_LABELS: Record<AgentSection, string> = {
  edit: 'Edit agent',
  routines: 'Routines',
  skills: 'Skills',
};

const NAV_PATHS: Record<AgentSection, ReactNode> = {
  edit: <>
    <line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/>
    <line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/>
    <line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/>
    <line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/>
  </>,
  routines: <><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15.5 14"/></>,
  skills: <path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>,
};

const TABS: readonly {key: AgentSection; id: string; controls: string}[] = [
  {key: 'edit', id: 'edit-bot-tab', controls: 'chat-bot-edit'},
  {key: 'routines', id: 'agent-tab-routines', controls: 'chat-schedules'},
  {key: 'skills', id: 'agent-tab-skills', controls: 'chat-bot-skills'},
];

function AgentNavIcon({section}: {section: AgentSection}) {
  return <svg className="agent-nav-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">{NAV_PATHS[section]}</svg>;
}

export type AgentModalProps = {
  open: boolean;
  section: AgentSection;
  onSetSection: (section: AgentSection) => void;
  assistantBot: boolean;
  assistantBotsEnabled: boolean;
  skillUpdates: number;
  onManageComputer?: () => void;
};

export const AgentModal = memo(function AgentModal({
  open, section, onSetSection, assistantBot, assistantBotsEnabled, skillUpdates, onManageComputer,
}: AgentModalProps) {
  const listed = useListedBots();
  const accent = useAccents();
  const phone = usePhone();
  const [editedBotId, setEditedBotId] = useState<string | null>(null);
  const editedBotSeenRef = useRef<string | null>(null);
  const botsRef = useRef(listed.bots);
  botsRef.current = listed.bots;
  const navScrollRef = useRef<HTMLDivElement>(null);
  const mainRef = useRef<HTMLDivElement>(null);
  const prevCurrentRef = useRef<string | null>(listed.current);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const mainScrolledRef = useRef(false);
  const wasOpenRef = useRef(false);
  const prevSectionRef = useRef<AgentSection>(section);

  useEffect(() => {
    const onEdit = (event: Event) => {
      if (isNonBotView()) return;
      const detail = (event as CustomEvent)?.detail;
      if (detail?.section === 'routines' || detail?.section === 'skills') {
        editedBotSeenRef.current = null;
        setEditedBotId(null);
        return;
      }
      const id = detail?.bot;
      const next = typeof id === 'string' ? id : null;
      const exists = next !== null && botsRef.current.some(bot => bot.id === next);
      setEditedBotId(prev => {
        if (next !== prev) editedBotSeenRef.current = exists ? next : null;
        else if (exists) editedBotSeenRef.current = next;
        return next;
      });
    };
    const clearOther = () => {
      editedBotSeenRef.current = null;
      setEditedBotId(null);
    };
    const onHash = () => {
      const route = parseRoute(location.hash);
      if (route.drawer === 'agent-settings' && (route.section === 'routines' || route.section === 'skills')) {
        clearOther();
      }
    };
    window.addEventListener('platform:bot-edit', onEdit);
    window.addEventListener('platform:bot-skills', clearOther);
    window.addEventListener('hashchange', onHash);
    return () => {
      window.removeEventListener('platform:bot-edit', onEdit);
      window.removeEventListener('platform:bot-skills', clearOther);
      window.removeEventListener('hashchange', onHash);
    };
  }, []);

  useEffect(() => {
    if (!open) {
      editedBotSeenRef.current = null;
      setEditedBotId(null);
    }
  }, [open]);

  useEffect(() => {
    const prev = prevCurrentRef.current;
    prevCurrentRef.current = listed.current;
    if (prev !== null && prev !== listed.current) {
      editedBotSeenRef.current = null;
      setEditedBotId(null);
    }
  }, [listed.current]);

  // If a non-current agent being edited is deleted while the modal is open, close cleanly.
  useEffect(() => {
    if (!open || editedBotId === null) return;
    const exists = listed.bots.some(bot => bot.id === editedBotId);
    if (exists) {
      editedBotSeenRef.current = editedBotId;
    } else if (editedBotSeenRef.current === editedBotId) {
      editedBotSeenRef.current = null;
      setEditedBotId(null);
      window.dispatchEvent(new CustomEvent('platform:close-drawer', {detail: {restoreFocus: true}}));
    }
  }, [open, editedBotId, listed.bots]);

  const isOtherBot = editedBotId !== null && editedBotId !== listed.current;
  const effectiveSection: AgentSection = isOtherBot ? 'edit' : section;
  const shownBot = listed.bots.find(bot => bot.id === (editedBotId ?? listed.current)) ?? null;
  const shownUpdates = isOtherBot ? 0 : skillUpdates;

  useEffect(() => {
    const main = mainRef.current;
    if (!main) return;
    const onScroll = () => {
      const scrolled = main.scrollTop !== 0;
      if (scrolled !== mainScrolledRef.current) {
        mainScrolledRef.current = scrolled;
        main.toggleAttribute('data-scrolled', scrolled);
      }
    };
    main.addEventListener('scroll', onScroll, {passive: true});
    return () => main.removeEventListener('scroll', onScroll);
  }, []);

  useEffect(() => {
    const strip = navScrollRef.current;
    if (!strip) return;
    const updateFades = () => {
      if (!phone) {
        strip.removeAttribute('data-fade-left');
        strip.removeAttribute('data-fade-right');
        return;
      }
      strip.toggleAttribute('data-fade-left', strip.scrollLeft > 2);
      strip.toggleAttribute('data-fade-right', strip.scrollLeft + strip.clientWidth < strip.scrollWidth - 2);
    };
    const ro = new ResizeObserver(updateFades);
    ro.observe(strip);
    if (phone) strip.addEventListener('scroll', updateFades, {passive: true});
    return () => {
      ro.disconnect();
      if (phone) strip.removeEventListener('scroll', updateFades);
    };
  }, [phone]);

  useLayoutEffect(() => {
    if (!open) {
      wasOpenRef.current = false;
      prevSectionRef.current = effectiveSection;
      return;
    }
    if (mainScrolledRef.current && mainRef.current) {
      mainRef.current.scrollTop = 0;
      mainScrolledRef.current = false;
      mainRef.current.removeAttribute('data-scrolled');
    }
    const activeEl = document.activeElement;
    if (activeEl && activeEl !== document.body && activeEl instanceof HTMLElement && activeEl.closest('#agent-settings [hidden]')) {
      titleRef.current?.focus({preventScroll: true});
    } else if (wasOpenRef.current && prevSectionRef.current !== effectiveSection && (!activeEl || activeEl === document.body)) {
      titleRef.current?.focus({preventScroll: true});
    }
    wasOpenRef.current = true;
    prevSectionRef.current = effectiveSection;
    if (!phone) return;
    const frame = requestAnimationFrame(() => {
      const strip = navScrollRef.current, active = strip?.querySelector<HTMLElement>('.agent-row.active');
      if (!strip || !active) return;
      const stripBox = strip.getBoundingClientRect(), activeBox = active.getBoundingClientRect();
      if (activeBox.left < stripBox.left + 28) strip.scrollLeft -= (stripBox.left + 28) - activeBox.left;
      else if (activeBox.right > stripBox.right - 28) strip.scrollLeft += activeBox.right - (stripBox.right - 28);
    });
    return () => cancelAnimationFrame(frame);
  }, [open, effectiveSection, phone]);

  const enabledTabs = isOtherBot ? TABS.filter(tab => tab.key === 'edit') : TABS;

  const onTabKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const idx = enabledTabs.findIndex(tab => tab.key === effectiveSection);
    if (idx < 0 || enabledTabs.length < 2) return;
    const prevKey = phone ? 'ArrowLeft' : 'ArrowUp';
    const nextKey = phone ? 'ArrowRight' : 'ArrowDown';
    let targetIdx = -1;
    if (event.key === nextKey || (!phone && event.key === 'ArrowRight') || (phone && event.key === 'ArrowDown')) {
      targetIdx = (idx + 1) % enabledTabs.length;
    } else if (event.key === prevKey || (!phone && event.key === 'ArrowLeft') || (phone && event.key === 'ArrowUp')) {
      targetIdx = (idx - 1 + enabledTabs.length) % enabledTabs.length;
    } else if (event.key === 'Home') {
      targetIdx = 0;
    } else if (event.key === 'End') {
      targetIdx = enabledTabs.length - 1;
    } else {
      return;
    }
    event.preventDefault();
    const target = enabledTabs[targetIdx];
    onSetSection(target.key);
    requestAnimationFrame(() => document.getElementById(target.id)?.focus());
  };

  return <div className="agent-pane" data-view={phone ? 'phone' : 'modal'}>
    <div className="agent-sidebar">
      <div className="agent-mobile-head"><span className="agent-mobile-title">{shownBot?.name || 'Agent settings'}</span></div>
      <div className="agent-who">
        <span className="avatar" data-accent={shownBot ? accent(shownBot.id) : undefined} aria-hidden="true">
          {shownBot ? <BotIcon icon={shownBot.icon ?? undefined} name={shownBot.name}/> : '◇'}
        </span>
        <div className="agent-who-text">
          <strong id="agent-modal-title">{shownBot?.name || 'Agent'}</strong>
          <span className="agent-who-role">{shownBot?.kind ? 'Built-in assistant' : 'Agent'}</span>
        </div>
      </div>
      <div className="agent-nav-scroll" ref={navScrollRef}>
        <div className="agent-nav-group">
          <span className="agent-nav-heading" id="agent-group-settings">Agent settings</span>
          <div className="agent-rows" role="tablist" aria-labelledby="agent-group-settings" aria-orientation={phone ? 'horizontal' : 'vertical'} onKeyDown={onTabKeyDown}>
            {TABS.map(tab => {
              const isActive = effectiveSection === tab.key;
              const isSkills = tab.key === 'skills';
              const disabled = isOtherBot && tab.key !== 'edit';
              const label = SECTION_LABELS[tab.key];
              const ariaLabel = isSkills && shownUpdates
                ? `Skills${skillUpdatePhrase(shownUpdates)}`
                : undefined;
              return <button key={tab.key} id={tab.id} type="button" role="tab" className={'agent-row' + (isActive ? ' active' : '')}
                aria-selected={isActive} aria-controls={tab.controls} aria-label={ariaLabel}
                tabIndex={isActive ? 0 : -1} disabled={disabled} aria-disabled={disabled || undefined}
                data-autofocus={isActive ? '' : undefined}
                onClick={() => { if (!disabled) onSetSection(tab.key); }}>
                <AgentNavIcon section={tab.key}/>
                <span className="agent-row-label">{label}</span>
                {isSkills && !!shownUpdates && <span className="setup-badge num" aria-hidden="true">{shownUpdates}</span>}
              </button>;
            })}
          </div>
          {isOtherBot && <p className="muted small agent-other-note">Open this agent to manage its routines and skills.</p>}
        </div>
      </div>
      {onManageComputer && <div className="agent-sidebar-foot">
        <button type="button" className="agent-foot-action" onClick={onManageComputer}>
          <svg className="agent-nav-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
            <rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>
          </svg>
          <span className="agent-row-label">Manage computer</span>
        </button>
      </div>}
    </div>
    <div className="agent-main" ref={mainRef}>
      <div className="agent-page-head">
        <h2 id="agent-page-title" ref={titleRef} tabIndex={-1}>{SECTION_LABELS[effectiveSection]}</h2>
      </div>
      {/* Keep all three mount hosts unconditionally mounted so imperative controllers keep their DOM references. */}
      <section id="chat-bot-edit" className="bot-edit-panel" role="tabpanel" aria-labelledby="edit-bot-tab" hidden={!open || effectiveSection !== 'edit'} aria-hidden={!open || effectiveSection !== 'edit' || undefined}></section>
      <section id="chat-schedules" className="routines" role="tabpanel" aria-labelledby="agent-tab-routines" hidden={!open || effectiveSection !== 'routines'} aria-hidden={!open || effectiveSection !== 'routines' || undefined}>
        <div id="chat-job-root" hidden={assistantBot}></div>
        <div id="chat-schedule-root" hidden={assistantBot}></div>
        <div id="chat-event-root" hidden={assistantBot}></div>
        {assistantBotsEnabled && <div id="assistant-bot-routines" hidden={!assistantBot}></div>}
      </section>
      <section id="chat-bot-skills" className="bot-skills-panel" role="tabpanel" aria-labelledby="agent-tab-skills" hidden={!open || effectiveSection !== 'skills'} aria-hidden={!open || effectiveSection !== 'skills' || undefined}>
        <div id="chat-skills-root" hidden={assistantBot}></div>
        {assistantBotsEnabled && <div id="assistant-bot-skills" hidden={!assistantBot}></div>}
      </section>
    </div>
  </div>;
});
