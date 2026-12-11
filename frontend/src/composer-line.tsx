/* ADR 0178, trimmed by the owner on 2026-11-02: one line above the composer that names
 * the model where no pill does and says when no model works or file access is blocked. It is empty, and hidden,
 * otherwise. docs/editions.md (amendment of 2026-11-26): an extension may add a part to the line (`composer.line`); the open
 * edition has none. */
import {Fragment, type ReactNode} from 'react';
import {useSlot} from './slots';
import {setTimelineSize, useTimelineSize} from './timeline';
import {Badge, useModelPicker} from './model-pill';

/** The part of the line that the hook of a `composer.line` entry gives: its text, and a tone that is added to the
 * line's class (empty, or a space and a class name). */
export type LinePart = {tone: string; line: ReactNode};

export function ComposerLine() {
  const timeline = useTimelineSize();
  // The offered entries do not change after the page renders, so each hook runs on each render.
  const entries = useSlot('composer.line');
  const parts = entries.map(entry => entry.hook?.(undefined) as LinePart | undefined);
  const picker = useModelPicker();
  return <p className={'composer-line muted small' + parts.map(part => part?.tone ?? '').join('')} aria-label="Model and run details">
    {/* ADR 0200: no built-in model remains; without a company model the line says so in plain words. */}
    {picker && !picker.current && picker.no_model && <span className="composer-line-model composer-line-no-model" role="status">· {picker.no_model}</span>}
    {parts.map((part, index) => <Fragment key={entries[index].id}>{part?.line}</Fragment>)}
    {picker?.current && <Badge model={picker} place="note"/>}
    {timeline === 'hidden' && <button type="button" className="quiet small-button composer-line-timeline" onClick={() => setTimelineSize('compact')}>Show timeline</button>}
  </p>;
}
