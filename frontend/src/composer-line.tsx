/* ADR 0178, trimmed by the owner on 2026-11-02: one line above the composer that names
 * the model where no pill does and says when no model works or file access is blocked. It is empty, and hidden,
 * otherwise. docs/editions.md (amendment of 2026-11-26): an extension may add a part to the line (`composer.line`); the open
 * edition has none. */
import {Fragment, type ReactNode} from 'react';
import {useSlot} from './slots';
import {setTimelineSize, useTimelineSize} from './timeline';
import {Badge, badgeText, currentTier, modelLabel, ModelPill, PickerModelLogo, TierTag, useModelPicker} from './model-pill';
import {useSimpleMode} from './interface-mode';
import {usePhone} from './media-queries';
import {RunInfo} from './run-strip';

/** The part of the line that the hook of a `composer.line` entry gives: its text, and a tone that is added to the
 * line's class (empty, or a space and a class name). */
export type LinePart = {tone: string; line: ReactNode};

export function ComposerLine() {
  const simple = useSimpleMode();
  const timeline = useTimelineSize();
  // The offered entries do not change after the page renders, so each hook runs on each render.
  const entries = useSlot('composer.line');
  const parts = entries.map(entry => entry.hook?.(undefined) as LinePart | undefined);
  const picker = useModelPicker();
  // The owner (2026-11-02): with a choice of models, Full mode names the model once, in its pill over the chat.
  const phone = usePhone();
  // The owner (2026-11-03): the idle header hides in both modes, so the line always names the model.
  const pillShown = false;
  // The owner (2026-11-02): the line under the chat drops the connector pills and Change;
  // it keeps the model where no pill names it, and the parts of an extension.
  return <p className={'composer-line muted small' + parts.map(part => part?.tone ?? '').join('')} aria-label="Model and run details">
    {/* The owner (2026-10-19): the line names the shown bot's model; it opens Edit bot, where the model is picked. */}
    {/* With a choice of models the name opens the picker here, in both modes. */}
    {picker?.current && !phone && picker.choices.length >= 2 ? <span className="composer-line-model composer-line-picker"><ModelPill/>
      <Badge model={picker} place="note"/></span>
    : picker?.current && !pillShown && <span className="composer-line-model"><PickerModelLogo picker={picker}/>{simple ? <span title={[picker.current_label || modelLabel(picker, picker.current), badgeText(picker, 'word')].filter(Boolean).join(' · ')}>{picker.current_label || modelLabel(picker, picker.current)}</span> : <>· <button type="button" className="quiet small-button" title="The model this agent uses. Change it in Edit agent."
      onClick={() => window.dispatchEvent(new Event('platform:bot-edit'))}>{picker.current_label || modelLabel(picker, picker.current)}</button></>}
      <TierTag tier={currentTier(picker)}/>{' '}<Badge model={picker} place="compact"/>
      <Badge model={picker} place="note"/></span>}
    {/* The pill also answers /model where the line shows no picker: it renders nothing with fewer than two
        choices, but it tells /model that the agent has no working model. */}
    {!phone && !(picker?.current && picker.choices.length >= 2) && <ModelPill/>}
    {/* ADR 0200: no built-in model remains; without a company model the line says so in plain words. */}
    {picker && !picker.current && picker.no_model && <span className="composer-line-model composer-line-no-model" role="status">· {picker.no_model}</span>}
    {parts.map((part, index) => <Fragment key={entries[index].id}>{part?.line}</Fragment>)}
    {/* The owner (2026-11-03): Full mode hides the idle header too, so a wide screen keeps Run details here in both modes. */}
    {(simple || !phone) && <RunInfo/>}
    {timeline === 'hidden' && <button type="button" className="quiet small-button composer-line-timeline" onClick={() => setTimelineSize('compact')}>Show timeline</button>}
  </p>;
}
