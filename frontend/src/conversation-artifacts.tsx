/* ADR 0280: conversation-level switcher listing shown artifacts beside the chat header. */
import {useEffect, useLayoutEffect, useMemo, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import {fileTypeLabel, type ShownFile} from './file-preview';
import {isArtifact} from './pane-spec';
import {openBeside} from './pane-state';
import {useTurns} from './turns-store';
import type {Turn} from './history';

export type ConversationArtifact = {
  key: string;
  title: string;
  name: string;
  type: string;
  kindLabel: string;
  versions: number;
  path?: string;
  message: string;
  fileId: string;
};

type ShownTurn = Turn & {shown?: ShownFile[]};

export function collectArtifacts(turns: readonly Turn[]): ConversationArtifact[] {
  const byKey = new Map<string, ConversationArtifact>();
  const order: string[] = [];
  for (const turn of turns) {
    for (const file of (turn as ShownTurn).shown || []) {
      if (!isArtifact(file.type)) continue;
      const key = file.path || file.id;
      const existing = byKey.get(key);
      if (!existing) order.push(key);
      byKey.set(key, {
        key,
        title: file.title || file.name,
        name: file.name,
        type: file.type,
        kindLabel: fileTypeLabel(file.type) || 'Artifact',
        versions: (existing?.versions ?? 0) + 1,
        path: file.path,
        message: turn.message,
        fileId: file.id,
      });
    }
  }
  return order.reverse().map(key => byKey.get(key)!);
}

export function openArtifact(item: ConversationArtifact) {
  openBeside(item.path ? {kind: 'file', path: item.path} : {kind: 'version', message: item.message, file: item.fileId});
}

export function ConversationArtifacts() {
  const {turns} = useTurns();
  const items = useMemo(() => collectArtifacts(turns), [turns]);
  const [at, setAt] = useState<{left: number; top: number} | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const close = (focus = false) => { setAt(null); if (focus) button.current?.focus(); };

  useLayoutEffect(() => {
    if (!at || !box.current) return;
    box.current.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
    const bounds = box.current.getBoundingClientRect();
    const left = Math.max(8, Math.min(at.left, innerWidth - bounds.width - 8));
    const top = Math.max(8, Math.min(at.top, innerHeight - bounds.height - 8));
    if (left !== at.left || top !== at.top) setAt({left, top});
    const outside = (event: PointerEvent) => {
      if (!box.current?.contains(event.target as Node) && !button.current?.contains(event.target as Node)) close();
    };
    const hide = (event: Event) => {
      if (event.type !== 'scroll' || !box.current?.contains(event.target as Node)) close();
    };
    document.addEventListener('pointerdown', outside, true);
    window.addEventListener('resize', hide);
    window.addEventListener('scroll', hide, true);
    return () => {
      document.removeEventListener('pointerdown', outside, true);
      window.removeEventListener('resize', hide);
      window.removeEventListener('scroll', hide, true);
    };
  }, [at]);

  useEffect(() => { if (!items.length && at) setAt(null); }, [items.length, at]);
  if (!items.length) return null;

  const label = `${items.length} artifact${items.length === 1 ? '' : 's'} in this conversation`;
  return <>
    <button ref={button} type="button" className="agent-artifacts-chip" aria-label={label} title={label}
      aria-haspopup="menu" aria-expanded={!!at} aria-controls="agent-artifacts-menu"
      onClick={() => {
        if (at) { close(); return; }
        const bounds = button.current!.getBoundingClientRect();
        setAt({left: bounds.left, top: bounds.bottom + 4});
      }}><svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" aria-hidden="true" focusable="false"><path d="M8 2L14 5.5 8 9 2 5.5Z"/><path d="M2 8.5L8 12l6-3.5"/><path d="M2 11.5L8 15l6-3.5"/></svg> {items.length} artifact{items.length === 1 ? '' : 's'}</button>
    {at && createPortal(<div ref={box} id="agent-artifacts-menu" className="bot-row-menu bot-apps-menu agent-artifacts-menu"
      role="menu" aria-label="Artifacts in this conversation" style={at}
      onClick={event => event.stopPropagation()}
      onKeyDown={event => {
        const rows = [...box.current!.querySelectorAll<HTMLElement>('[role="menuitem"]')], idx = rows.indexOf(document.activeElement as HTMLElement);
        if (event.key === 'ArrowDown') rows[(idx + 1) % rows.length].focus();
        else if (event.key === 'ArrowUp') rows[(idx - 1 + rows.length) % rows.length].focus();
        else if (event.key === 'Escape' || event.key === 'Tab') { event.preventDefault(); event.stopPropagation(); close(true); return; }
        else return;
        event.preventDefault();
      }}>
      <div className="bot-apps-menu-head" aria-hidden="true">Artifacts</div>
      {items.map(item => <div key={item.key} className="bot-apps-menu-row">
        <button type="button" role="menuitem" tabIndex={-1} onClick={() => { close(); openArtifact(item); }}>
          <span className="artifact-menu-item">
            <span className="artifact-menu-title">{item.title}</span>
            <span className="artifact-menu-meta muted small"><span>{item.kindLabel}</span>{item.versions > 1 && <span> v{item.versions}</span>}</span>
          </span>
        </button>
      </div>)}
    </div>, document.body)}
  </>;
}
