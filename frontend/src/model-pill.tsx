/* ADR 0083 amendment 2026-10-11: the member picks which model each of their bots uses,
 * among the models their groups allow. The server rechecks every pick and the published
 * model settings apply it from that bot's next turn, in chats, routines and rooms; a pick
 * the groups no longer allow falls back to the default. */
import {Fragment, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode} from 'react';
import {createPortal} from 'react-dom';
import {pageCsrf as csrf} from './client';
import {hasModelLogo, ModelLogo} from './model-logo';
import {pollVisible} from './polling';
import {accountInterval, onAccountChange} from './feed';
import {formatLifecycleDate} from './model-setup/types';
import {EFFORT_NAMES} from './run-usage';
import {useSlot, extensionText} from './slots';
import {showToast} from './toast';

/** The server may send more entries for a model and for a picker; only an extension reads them, through the
 * `model.badge` entries below. */
export type ModelLifecycle = 'active' | 'legacy' | 'retiring' | 'retired';
export type ModelChoice = {key: string; label: string; name?: string; model?: string; registration_label?: string; rates: {input: number; output: number} | null;
  lifecycle?: ModelLifecycle; retires_on?: string; replacement?: string; replacement_label?: string;
  // Whether a member can choose an effort on this model.
  effort?: boolean;
  // The cost tier, "$" to "$$$$", from the rate the company pays; '' when not metered.
  tier?: string};
export type ModelPicker = {bot: string; choices: ModelChoice[]; current: string; current_label?: string; current_model?: string;
  current_registration_label?: string; current_tier?: string;
  current_lifecycle?: ModelLifecycle; current_retires_on?: string; current_replacement?: string; current_replacement_label?: string;
  default: string; choice: string; choice_dropped: boolean; no_model?: string;
  // The bot's own effort, the levels its current model accepts, and the model's own setting.
  effort?: string; efforts?: string[]; effort_default?: string; effort_dropped?: boolean;
  // ADR 0316: the model of the agent's background jobs; '' is the agent's own model.
  job_choice?: string; job_choice_dropped?: boolean};
/** Effort level names, shared by Admin › Models and each agent's settings. */
export {EFFORT_NAMES};
export {formatLifecycleDate as formatRetiringDate} from './model-setup/types';

export function isNewPickAllowed(choice?: {lifecycle?: ModelLifecycle}): boolean {
  return !choice?.lifecycle || choice.lifecycle === 'active';
}

export function visiblePickerChoices(choices: ModelChoice[], currentKey = '', savedKey = ''): ModelChoice[] {
  return choices.filter(choice =>
    isNewPickAllowed(choice)
    || (Boolean(currentKey) && choice.key === currentKey)
    || (Boolean(savedKey) && choice.key === savedKey));
}

export function modelOptionLabel(choice: {name?: string; label: string; lifecycle?: ModelLifecycle; retires_on?: string}): string {
  const base = choice.name || choice.label;
  if (choice.lifecycle === 'retiring') {
    return choice.retires_on ? `${base} (retiring ${formatLifecycleDate(choice.retires_on)})` : `${base} (retiring)`;
  }
  if (choice.lifecycle === 'legacy') return `${base} (legacy)`;
  if (choice.lifecycle === 'retired') return `${base} (retired)`;
  return base;
}

export function retiringNotice(picker: ModelPicker): string {
  if (picker.current_lifecycle !== 'retiring' && picker.current_lifecycle !== 'retired') return '';
  const name = picker.current_label || label(picker, picker.current);
  const when = picker.current_retires_on ? ` on ${formatLifecycleDate(picker.current_retires_on)}` : '';
  const activeChoices = picker.choices.filter(choice => choice.key !== picker.current && isNewPickAllowed(choice));
  const repChoice = picker.current_replacement
    ? activeChoices.find(choice => choice.key === picker.current_replacement || choice.model === picker.current_replacement)
    : undefined;
  const target = repChoice
    ? (picker.current_replacement_label || repChoice.name || repChoice.label)
    : 'another model';
  if (picker.current_lifecycle === 'retired') {
    return activeChoices.length
      ? `${name} is retired. Switch this agent to ${target}.`
      : `${name} is retired. Ask a company admin to allow another model.`;
  }
  return activeChoices.length
    ? `${name} stops${when}. Switch this agent to ${target}.`
    : `${name} stops${when}. Ask a company admin to allow another model.`;
}

const API = '/account/model/api/';
const REFRESH_MS = 60_000;
// The CSRF cookie is HttpOnly, so the token comes from the page.
export function hasRates(rates: ModelChoice['rates']): rates is NonNullable<ModelChoice['rates']> {
  return Boolean(rates && (rates.input !== null || rates.output !== null));
}

/** The cost tier, then the estimated dollars per million tokens, input and output; "not metered" without rates. */
export function rateText(rates: ModelChoice['rates'], tier?: string) {
  if (!rates) return 'not metered';
  const usd = (micro: number) => '$' + (micro / 1e6).toFixed(micro % 1e6 ? 2 : 0);
  return `${tier ? tier + ' · ' : ''}${usd(rates.input)} in · ${usd(rates.output)} out per M tokens`;
}

/** A model's line in a list: the admin's name, (default), the cost tier and an extension's badge text. The model id
 * and the rates show under the list for the chosen model, so each line stays short (owner, 2026-11-21).
 * The owner (2026-11-25): the tier comes first. */
export function optionText(choice: ModelChoice, fallback: string) {
  return [modelOptionLabel(choice) + (choice.key === fallback ? ' (default)' : ''), choice.tier, badgeText(choice, 'option')]
    .filter(Boolean).join(' · ');
}

/** The chosen model's id and estimated rates, under a model list. */
export function ModelDetails({choice}: {choice?: ModelChoice}) {
  if (!choice) return null;
  return <p className="muted small model-details">{[choice.model, rateText(choice.rates)].filter(Boolean).join(' · ')}</p>;
}

/* Small shared stores: the bot the chat shows (set by the bot list), and each bot's picker. */
function store<T>(initial: T) {
  let value = initial;
  const listeners = new Set<() => void>();
  return {
    get: () => value,
    set(next: T) { if (next === value) return; value = next; listeners.forEach(listener => listener()); },
    use: () => useSyncExternalStore(listener => { listeners.add(listener); return () => { listeners.delete(listener); }; }, () => value),
  };
}
const PICKER_FRESH_MS = 15_000;
const currentBot = store<string | null>(null);
const pickers = store<Record<string, ModelPicker>>({});
const loadedAt = new Map<string, number>();
let pickersGen = 0;

function clearPickers() {
  pickersGen++;
  loadedAt.clear();
  pickers.set({});
}
if (typeof window !== 'undefined') {
  window.addEventListener('platform-signed-out', clearPickers);
  window.addEventListener('pagehide', event => { if (event.persisted) loadedAt.clear(); else clearPickers(); });
  onAccountChange('model', () => { loadedAt.clear(); });
}
/** The bot list says which bot the chat shows, so the pill names that bot's model. */
export const setCurrentBot = (bot: string | null) => currentBot.set(bot);
/** The bot the chat shows, for header controls that follow it. */
export const useCurrentBot = () => currentBot.use();
function publish(answer: ModelPicker) { pickers.set({...pickers.get(), [answer.bot]: answer}); }
/** The shown bot's picker as last read. */
export function useModelPicker() {
  const bot = currentBot.use(), all = pickers.use();
  return bot ? all[bot] ?? null : null;
}

/** Map recorded endpoint registration labels to current display names from loaded pickers. */
export function useModelDisplayNames(): Record<string, string> {
  const all = pickers.use();
  return useMemo(() => {
    const names: Record<string, string> = {};
    for (const picker of Object.values(all)) {
      if (picker.current_registration_label && picker.current_label) {
        names[picker.current_registration_label] = picker.current_label;
      }
      for (const choice of picker.choices) {
        if (choice.registration_label && (choice.name || choice.label)) {
          names[choice.registration_label] = choice.name || choice.label;
        }
      }
    }
    return names;
  }, [all]);
}

async function load(bot: string, live: () => boolean) {
  if (!live()) return;
  // A confirmed choice publishes a new object. A read from before that choice is obsolete.
  const previous = pickers.get()[bot];
  const gen = pickersGen;
  try {
    const response = await fetch(API + '?bot=' + encodeURIComponent(bot), {credentials: 'same-origin',
      headers: {Accept: 'application/json'}, signal: AbortSignal.timeout(15000)});
    if (!response.ok || response.redirected) return;
    const answer = await response.json();
    if (live() && gen === pickersGen && pickers.get()[bot] === previous && Array.isArray(answer?.choices) && answer.bot === bot) {
      loadedAt.set(bot, Date.now());
      publish(answer);
    }
  } catch { /* The picker waits for the next refresh. */ }
}

// The pill and Edit bot already share picker data; they also share its read lifecycle.
const polls = new Map<string, {users: number; stop: () => void}>();
function watchPicker(bot: string) {
  let poll = polls.get(bot);
  if (!poll) {
    const entry = {users: 0, stop: () => {}};
    polls.set(bot, entry);
    // An empty picker may gain choices. Keep discovery active while the document is visible.
    const last = loadedAt.get(bot);
    const age = last === undefined ? Infinity : Date.now() - last;
    const firstMs = age >= 0 && age < PICKER_FRESH_MS ? Math.max(1000, PICKER_FRESH_MS - age) : undefined;
    entry.stop = pollVisible(() => load(bot, () => polls.get(bot) === entry), {
      selector: null,
      intervalMs: accountInterval(REFRESH_MS),
      ...(firstMs !== undefined ? {firstMs} : {}),
      wakeOn: wake => onAccountChange('model', wake),
    });
    poll = entry;
  }
  poll.users++;
  return () => {
    if (--poll.users === 0) {poll.stop(); polls.delete(bot);}
  };
}

/** One bot's picker, read on mount and every minute while the page is visible. */
function usePicker(bot: string | null) {
  const all = pickers.use();
  useEffect(() => bot ? watchPicker(bot) : undefined, [bot]);
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const [pending, setPending] = useState<{bot: string; key: string} | null>(null);
  const generation = useRef(0);
  useEffect(() => {
    generation.current++;
    setError(''); setBusy(false); setPending(null);
    return () => { generation.current++; };
  }, [bot]);
  const value = bot ? all[bot] ?? null : null;
  const pick = async (key: string): Promise<boolean> => {
    if (!bot || !value) return false;
    const started = generation.current;
    const current = () => generation.current === started;
    setPending({bot, key}); setBusy(true); setError('');
    try {
      // Picking the default clears the bot's pick, so it follows a later default change.
      const response = await fetch(API, {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf()},
        body: JSON.stringify({bot, model: key === value.default ? '' : key})});
      if (!response.ok) {
        const answer = await response.json().catch(() => null);
        if (current()) setError(typeof answer?.error === 'string' && answer.error ? answer.error : 'The model was not changed.');
        return false;
      }
      const answer = await response.json();
      if (answer?.bot !== bot || !Array.isArray(answer.choices) || typeof answer.current !== 'string'
          || typeof answer.default !== 'string' || typeof answer.choice !== 'string' || typeof answer.choice_dropped !== 'boolean'
          || !answer.choices.every((choice: ModelChoice) => typeof choice?.key === 'string' && typeof choice.label === 'string')) throw new Error();
      // A valid reply still belongs in its original bot's shared picker after navigation.
      publish(answer);
      if (!current()) loadedAt.delete(answer.bot);
      return current();
    } catch {
      if (current()) setError('The model change could not be confirmed. Check your connection and try again.');
      return false;
    } finally { if (current()) {setPending(null); setBusy(false);} }
  };
  return {value, busy, error, pick, pending: pending?.bot === bot ? pending.key : null};
}

/** Shared stateful model picker for the currently open agent (used by the composer bar). */
export function useCurrentModelPicker() {
  return usePicker(currentBot.use());
}

/** The agent's effort among the levels its model accepts, as part of the Edit agent draft.
 * '' keeps the model's setting; undefined in the draft means unchanged. */
function EffortField({value, draft, change, disabled}: {value: ModelPicker; draft: ModelDraft; change: (draft: ModelDraft) => void; disabled: boolean}) {
  const dropped = value.effort_dropped ? <p className="muted small" role="status">This agent's effort is not available on this model, so it uses the model's setting.</p> : null;
  if (draft.model !== undefined && draft.model !== value.current)
    return <p className="small effort-fixed"><span className="muted">Effort</span> Choose it after you save the new model.</p>;
  const levels = value.efforts ?? [];
  // A model with one level or none says so in one line; the models that take an effort are behind a disclosure.
  if (levels.length < 2) {
    const others = value.choices.filter(choice => choice.effort && choice.key !== value.current).map(choice => choice.name || choice.label);
    const fixed = levels[0] || value.effort_default || '';
    const text = fixed === 'none' || !fixed ? 'none on this model' : `${(EFFORT_NAMES[fixed] ?? fixed).toLowerCase()}, fixed on this model`;
    return <>{others.length > 0 ? <details className="small effort-fixed"><summary><span className="muted">Effort</span> {text}</summary>
      <p className="muted small">To choose an effort, pick {others.join(', ')}.</p></details>
      : <p className="small effort-fixed"><span className="muted">Effort</span> {text}</p>}{dropped}</>;
  }
  // The owner (2026-11-10): the list names the level the model runs at by default, as the Model list
  // marks its default; choosing it clears the agent's own level.
  const fallback = value.effort_default && levels.includes(value.effort_default) ? value.effort_default : '';
  const name = (level: string) => EFFORT_NAMES[level] ?? level;
  const shown = draft.effort !== undefined ? draft.effort || fallback : value.effort || fallback;
  return <>
    <label>Effort<select aria-label="Effort for this agent" value={shown} disabled={disabled}
      title="How much the model thinks before it answers. A higher level can give better answers and costs more."
      onChange={event => change({...draft, effort: event.target.value === fallback ? '' : event.target.value})}>
      {!fallback && <option value="">Default</option>}
      {levels.map(level => <option key={level} value={level}>{name(level)}{level === fallback ? ' (default)' : ''}</option>)}
    </select></label>
    {dropped}
  </>;
}

/** ADR 0316: the model of the agent's background jobs, as part of the Edit agent draft. */
function JobModelField({value, draft, change, disabled}: {value: ModelPicker; draft: ModelDraft; change: (draft: ModelDraft) => void; disabled: boolean}) {
  const jobChoices = visiblePickerChoices(value.choices, draft.job_model ?? value.job_choice ?? '');
  return <>
    <label>Background jobs<select aria-label="Model for background jobs" value={draft.job_model ?? value.job_choice ?? ''} disabled={disabled}
      title="The model that this agent's background jobs use. It applies from the next job; a long job that runs now can end early."
      onChange={event => change({...draft, job_model: event.target.value})}>
      <option value="">Same model as this agent</option>
      {jobChoices.map(choice => <option key={choice.key} value={choice.key}>{optionText(choice, '')}</option>)}
    </select></label>
    {value.job_choice_dropped && <p className="muted small" role="status">The model you chose for background jobs is no longer allowed, so they use this agent's model.</p>}
  </>;
}

/** Clears a deleted bot's model pick and effort, so the pick holds no place (owner, 2026-11-10). */
export async function forgetBotModel(bot: string) {
  await fetch(API, {method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf()}, body: JSON.stringify({bot, forget: true})}).catch(() => undefined);
}

/** Sets a bot's model outside the pill, as a new bot's creation does; the default clears the pick. */
export async function setBotModel(bot: string, key: string, fallback: string) {
  const response = await fetch(API, {method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf()},
    body: JSON.stringify({bot, model: key === fallback ? '' : key})});
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(answer.error || 'The model was not changed.');
  publish(answer);
}

const DROPPED = 'The model you chose for this agent is no longer allowed, so it uses the default.';
export const modelLabel = (value: ModelPicker, key: string) => value.choices.find(choice => choice.key === key)?.label || key;
const label = modelLabel;
/** Display metadata only; never infer a family from an editable label. */
export function PickerModelLogo({picker, modelKey = picker.current}: {picker: ModelPicker; modelKey?: string}) {
  const model = picker.choices.find(choice => choice.key === modelKey)?.model
    || (modelKey === picker.current ? picker.current_model : undefined);
  return <ModelLogo model={model}/>;
}
/** The model picker of one agent, read while the caller shows; undefined until its first read. */
export function useBotPicker(bot: string): ModelPicker | undefined {
  const value = pickers.use()[bot];
  useEffect(() => watchPicker(bot), [bot]);
  return value;
}
/** docs/editions.md: an extension may show a badge of a model. A `model.badge` entry gives one render and one text, and
 * each takes the model as the server sent it (a model of a list, a model of a page, or the picker of an agent for its
 * current model) and the place of the page. The open pages read no entry of the model, and the open edition has no
 * badge entry, so each place shows nothing.
 * Places with an element: `compact` and `icon` beside a model name, `pill` in the model pill, `meta` in the secondary
 * metadata line of an option row, `detail` before the rates of the chosen model, `line` under a model of Admin, and
 * `note` at the end of the composer line.
 * Places with text: `option` in a native list, `word` in a title or an accessible name, and `label` in an Admin line. */
export type BadgePlace = 'compact' | 'icon' | 'pill' | 'detail' | 'meta' | 'line' | 'note' | 'option' | 'word' | 'label';
export type ModelBadge = {render?: (model: unknown, place: BadgePlace) => ReactNode;
  text?: (model: unknown, place: BadgePlace) => string | undefined};
const badges = () => useSlot('model.badge').map(entry => (entry.data ?? {}) as ModelBadge);
/** The first badge text of a model at a place, or ''. */
export const badgeText = (model: unknown, place: BadgePlace) =>
  badges().map(badge => badge.text?.(model, place)).find(Boolean) ?? '';
/** The badges of a model at a place, in the order of their entries. */
export function Badge({model, place}: {model: unknown; place: BadgePlace}) {
  return <>{badges().map((badge, index) => <Fragment key={index}>{badge.render?.(model, place)}</Fragment>)}</>;
}
/** Fixed 4-slot cost indicator ("$" to "$$$$"): active slots colored by tier, remaining slots dimmed via CSS ::after
 * so DOM text stays "$".."$$$$" while visual width stays aligned across every row and pill. */
export function CostTier({tier, rates, className = ''}: {tier?: string; rates?: ModelChoice['rates']; className?: string}) {
  if (!tier || !/^\${1,4}$/.test(tier)) return tier ? <span className={className || undefined}>{tier}</span> : null;
  const level = tier.length;
  const dim = '$'.repeat(4 - level);
  const title = `Cost among your company's models: ${level} of 4` + (rates && hasRates(rates) ? ` · ${rateText(rates)}` : '');
  return <span className={`cost-slots cost-tier-${level}${className ? ' ' + className : ''}`}
    title={title}
    aria-label={`Cost ${level} of 4`}
    data-dim={dim || undefined}>{tier}</span>;
}

/** The owner (2026-11-21): the current model's cost tier, "$" to "$$$$", beside its class below the message box. */
export const currentTier = (value: ModelPicker) => value.current_tier ?? value.choices.find(choice => choice.key === value.current)?.tier ?? '';
export function TierTag({tier}: {tier: string}) {
  return tier ? <span className="model-tier">{' · '}<CostTier tier={tier}/></span> : null;
}

/** ADR 0202: the window event /model sends; a shown picker sets `detail.opened`. */
export const OPEN_MODEL_PICKER = 'platform:open-model-picker';

/** A pill in the status row naming the shown bot's model, only when the member has a choice. */
export function ModelPill() {
  const bot = currentBot.use();
  const {value, busy, error, pick, pending} = usePicker(bot);
  useEffect(() => { if (error) showToast(error, {tone: 'error', dedupeKey: 'model-picker'}); }, [error]);
  const [open, setOpen] = useState(false);
  const holder = useRef<HTMLSpanElement>(null);
  useEffect(() => setOpen(false), [bot]);
  useEffect(() => {
    if (!open) return;
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent) { if (event.key === 'Escape') { event.preventDefault(); setOpen(false); } return; }
      if (!holder.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', close);
    document.addEventListener('keydown', close);
    return () => { document.removeEventListener('mousedown', close); document.removeEventListener('keydown', close); };
  }, [open]);
  // ADR 0202: /model opens this picker; the detail says whether a picker answered.
  useEffect(() => {
    const opened = (event: Event) => {
      // /model names a missing model instead of saying there is no other model.
      if (value && !value.current && value.choices.length < 2) (event as CustomEvent<{missing?: boolean}>).detail.missing = true;
      if (!value || value.choices.length < 2) return;
      (event as CustomEvent<{opened: boolean}>).detail.opened = true;
      setOpen(true);
      requestAnimationFrame(() => document.querySelector<HTMLInputElement>('#model-picker input[name="bot-model"]:checked, #model-picker input[name="bot-model"]')?.focus());
    };
    window.addEventListener(OPEN_MODEL_PICKER, opened);
    return () => window.removeEventListener(OPEN_MODEL_PICKER, opened);
  }, [value]);
  if (!value || value.choices.length < 2) return null;
  const shownChoices = visiblePickerChoices(value.choices, value.current);
  if (shownChoices.length < 2) return null;
  const currentNotice = retiringNotice(value);
  const pillBase = value.current_label || label(value, value.current);
  const pillText = modelOptionLabel({name: pillBase, label: pillBase, lifecycle: value.current_lifecycle, retires_on: value.current_retires_on});
  // The owner (2026-10-22): the pill shows the model's display name, as the composer line does;
  // the model id is only in the tooltip.
  const id = value.current_model || value.choices.find(choice => choice.key === value.current)?.model;
  return <span className="pill-holder" ref={holder}>
    <button type="button" className="status-pill model" aria-expanded={open} aria-controls="model-picker"
      title={open ? undefined : 'The model this agent uses' + (id ? ` (${id})` : '') + '. Click to choose another.'} onClick={() => setOpen(!open)}>
      <PickerModelLogo picker={value}/><span aria-hidden="true">◆</span> {pillText}{value.choice_dropped ? ' · default' : ''}<span className="model-pill-class"><TierTag tier={currentTier(value)}/><Badge model={value} place="pill"/></span>
    </button>
    {open && <div id="model-picker" className="pill-details model-picker" role="dialog" aria-label="Choose a model">
      <p><strong>Model for this agent</strong></p>
      <p className="muted">Your groups allow these models. The change applies from this agent's next turn, in chats, routines and rooms. Each of your agents has its own.</p>
      {currentNotice && <p role="status">{currentNotice}</p>}
      {value.choice_dropped && <p role="status">{DROPPED}</p>}
      <div role="radiogroup" aria-label="Models">{rankModelChoices(shownChoices, '').map(({item: choice}) => {
        const displayName = modelOptionLabel(choice);
        const labelWithDefault = displayName + (choice.key === value.default ? ' (default)' : '');
        return <label key={choice.key} className="check">
          <input type="radio" name="bot-model" value={choice.key} checked={(pending ?? value.current) === choice.key} disabled={busy}
            aria-label={labelWithDefault + (badgeText(choice, 'word') ? ', ' + badgeText(choice, 'word') : '')}
            onChange={() => void pick(choice.key)}/>
          {' '}<ModelLogo model={choice.model}/>{labelWithDefault} <Badge model={choice} place="compact"/>
          {choice.tier && <span className="muted"> · <CostTier tier={choice.tier} rates={choice.rates}/></span>}
        </label>;
      })}</div>
      {pending && <p role="status">Saving model choice…</p>}
      {/* docs/editions.md (amendment of 2026-11-26): an extension may add a note under the choices; the open edition has none. */}
      {extensionText('model.picker-note') && <p className="muted">{extensionText('model.picker-note')}</p>}
    </div>}
  </span>;
}

/** The model, the effort and the model of its jobs that a member chose in Edit agent and has not saved; undefined is unchanged. */
export type ModelDraft = {model?: string; effort?: string; job_model?: string};
/** Whether a draft changes the agent's saved model, its effort or the model of its jobs. */
export function modelDraftChanged(bot: string, draft: ModelDraft) {
  const value = pickers.get()[bot];
  if (!value) return false;
  return (draft.model !== undefined && draft.model !== value.current) || (draft.effort !== undefined && draft.effort !== (value.effort || ''))
    || (draft.job_model !== undefined && draft.job_model !== (value.job_choice || ''));
}
async function postPicker(bot: string, body: Record<string, string>, refused: string) {
  const unconfirmed = new Error(`The ${'model' in body ? 'model' : 'effort' in body ? 'effort' : 'background job model'} change could not be confirmed. Check your connection and try again.`);
  const response = await fetch(API, {method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf()}, body: JSON.stringify({bot, ...body})}).catch(() => { throw unconfirmed; });
  const answer = await response.json().catch(() => null);
  if (!response.ok) throw new Error(typeof answer?.error === 'string' && answer.error ? answer.error : refused);
  if (answer?.bot !== bot || !Array.isArray(answer?.choices) || typeof answer.current !== 'string') throw unconfirmed;
  publish(answer);
}
/** Saves a draft's model, or its effort, and then the model of its jobs; the default model clears the agent's pick.
 * Throws the refusal text. */
export async function saveModelDraft(bot: string, draft: ModelDraft) {
  const value = pickers.get()[bot];
  if (!value) return;
  if (draft.model !== undefined && draft.model !== value.current)
    await postPicker(bot, {model: draft.model === value.default ? '' : draft.model}, 'The model was not changed.');
  else if (draft.effort !== undefined && draft.effort !== (value.effort || ''))
    await postPicker(bot, {effort: draft.effort}, 'The effort was not changed.');
  if (draft.job_model !== undefined && draft.job_model !== (value.job_choice || ''))
    await postPicker(bot, {job_model: draft.job_model}, 'The model for background jobs was not changed.');
}

/** What Edit agent and /model say when the agent's model does not resolve. */
export const NO_WORKING_MODEL = 'This agent has no working model. A company admin can change the company model in Admin › Models, or allow more models in People › Groups.';

const MODEL_COLLATOR = new Intl.Collator(undefined, {sensitivity: 'base', numeric: true});

function compareModelChoices(a: ModelChoice, b: ModelChoice) {
  return MODEL_COLLATOR.compare(a.name || a.label, b.name || b.label)
    || MODEL_COLLATOR.compare(a.label, b.label)
    || (a.key < b.key ? -1 : a.key > b.key ? 1 : 0);
}

/** Score and sort model choices alphabetically, or by search query (best matches first; non-matches dimmed below, zero height shift). */
export function rankModelChoices(choices: ModelChoice[], query: string): {item: ModelChoice; matched: boolean}[] {
  const sorted = [...choices].sort(compareModelChoices);
  const q = query.trim().toLowerCase();
  if (!q) return sorted.map(item => ({item, matched: true}));
  const score = (item: ModelChoice) => {
    const name = (item.name || item.label || '').toLowerCase();
    const id = `${item.model || ''} ${item.key}`.toLowerCase();
    if (name.startsWith(q)) return 4;
    if (name.includes(' ' + q) || name.includes('-' + q) || name.includes('.' + q)) return 3;
    if (name.includes(q)) return 2;
    if (id.includes(q)) return 1;
    return 0;
  };
  return sorted
    .map((item, index) => ({item, index, s: score(item)}))
    .sort((a, b) => b.s - a.s || a.index - b.index)
    .map(({item, s}) => ({item, matched: s > 0}));
}

/** Custom model selector matching the PromptBar picker (logo, gliding hover highlight, rates, portal positioning). */
export function ModelSelect({
  picker,
  value,
  disabled = false,
  ariaLabel,
  title,
  placeholder = 'Choose a model',
  onChange,
}: {
  picker: ModelPicker;
  value: string;
  disabled?: boolean;
  ariaLabel: string;
  title?: string;
  placeholder?: string;
  onChange: (key: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [hovered, setHovered] = useState<number | null>(null);
  const [box, setBox] = useState<{top: number; height: number} | null>(null);
  const [pos, setPos] = useState<{left: number; width: number; top?: number; bottom?: number; maxHeight?: number}>({left: 0, width: 356, top: 0});
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const rowRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const choices = visiblePickerChoices(picker.choices, value, picker.current);
  const anyLogo = choices.some(c => hasModelLogo({model: c.model}));
  const q = query.trim().toLowerCase();
  const ranked = rankModelChoices(choices, query);
  const selected = choices.find(item => item.key === value) ?? null;
  const selectedRankedIndex = ranked.findIndex(entry => entry.item.key === value);
  const activeIndex = hovered !== null && hovered < ranked.length
    ? hovered
    : (q ? 0 : (selectedRankedIndex >= 0 ? selectedRankedIndex : 0));

  useLayoutEffect(() => {
    if (!open || !ranked.length) { setBox(null); return; }
    const target = rowRefs.current[activeIndex];
    if (target) setBox({top: target.offsetTop, height: target.offsetHeight});
    else setBox(null);
  }, [open, activeIndex, ranked.length, q]);

  useLayoutEffect(() => {
    if (open && listRef.current) listRef.current.scrollTop = 0;
  }, [open, q]);

  useLayoutEffect(() => {
    if (!open || !triggerRef.current) return;
    const place = () => {
      const rect = triggerRef.current?.getBoundingClientRect();
      if (!rect) return;
      const width = Math.min(Math.max(rect.width, 356), window.innerWidth - 16);
      const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
      const availBelow = window.innerHeight - rect.bottom - 18;
      const availAbove = rect.top - 18;
      const estimatedH = Math.min(320, choices.length * 52 + 56);
      const fitsBelow = availBelow >= estimatedH || availBelow >= availAbove;
      const maxHeight = Math.max(160, Math.min(320, Math.floor(fitsBelow ? availBelow : availAbove)));
      setPos({
        left,
        width,
        maxHeight,
        ...(fitsBelow ? {top: rect.bottom + 6} : {bottom: window.innerHeight - rect.top + 6}),
      });
    };
    place();
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  }, [open, choices.length]);

  const navRef = useRef({ranked, activeIndex, selectedRankedIndex, onChange});
  navRef.current = {ranked, activeIndex, selectedRankedIndex, onChange};

  useEffect(() => {
    if (!open) { setHovered(null); setQuery(''); return; }
    const frame = requestAnimationFrame(() => searchRef.current?.focus());
    return () => cancelAnimationFrame(frame);
  }, [open]);

  useEffect(() => {
    setOpen(false);
  }, [picker.bot]);

  useEffect(() => {
    if (!open) return;
    const onPointer = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      const {ranked: list, activeIndex: currentIdx, selectedRankedIndex: selIdx, onChange: commit} = navRef.current;
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setOpen(false); triggerRef.current?.focus(); }
      else if (event.key === 'Tab') { event.preventDefault(); event.stopPropagation(); setOpen(false); triggerRef.current?.focus(); }
      else if (event.key === 'ArrowDown' && list.length) { event.preventDefault(); setHovered(prev => ((prev ?? (selIdx >= 0 ? selIdx : -1)) + 1) % list.length); }
      else if (event.key === 'ArrowUp' && list.length) { event.preventDefault(); setHovered(prev => ((prev ?? (selIdx >= 0 ? selIdx : 0)) - 1 + list.length) % list.length); }
      else if (event.key === 'Enter' && list[currentIdx]) { event.preventDefault(); commit(list[currentIdx].item.key); setOpen(false); triggerRef.current?.focus(); }
    };
    const onClosed = () => {
      if (triggerRef.current?.closest('#agent-settings')) setOpen(false);
    };
    document.addEventListener('pointerdown', onPointer);
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('platform:agent-settings-closed', onClosed);
    return () => {
      document.removeEventListener('pointerdown', onPointer);
      document.removeEventListener('keydown', onKey, true);
      window.removeEventListener('platform:agent-settings-closed', onClosed);
    };
  }, [open]);

  return <div className="model-select">
    <button ref={triggerRef} type="button" className={'model-select-trigger' + (open ? ' is-open' : '')}
      disabled={disabled} aria-label={ariaLabel} title={title} aria-haspopup="listbox" aria-expanded={open}
      onClick={() => setOpen(v => !v)}>
      {selected ? <>
        <PickerModelLogo picker={picker} modelKey={selected.key}/>
        <span className="model-select-label">
          <span className="model-select-name">{selected.name || selected.label}</span>
          {selected.key === picker.default && <span className="model-select-default">default</span>}
          <Badge model={selected} place="compact"/>
        </span>
        {selected.tier && <CostTier tier={selected.tier} rates={selected.rates} className="model-select-tier num"/>}
      </> : <span className="model-select-placeholder">{placeholder}</span>}
      <svg className={'model-select-chev' + (open ? ' is-open' : '')} width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="m6 9 6 6 6-6"/>
      </svg>
    </button>
    {open && typeof document !== 'undefined' && createPortal(
      <div ref={menuRef} className="model-select-menu" role="listbox" aria-label={ariaLabel}
        style={{left: pos.left, width: pos.width, top: pos.top, bottom: pos.bottom, maxHeight: pos.maxHeight}}>
        {choices.length > 5 && <div className="model-picker-search">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>
          </svg>
          <input ref={searchRef} type="search" value={query} aria-label="Search models" placeholder="Search models…"
            onChange={e => { setQuery(e.target.value); setHovered(e.target.value.trim() ? 0 : null); }}/>
        </div>}
        <div ref={listRef} className="model-select-list" onMouseLeave={() => setHovered(null)}>
          {box && <div className="model-select-highlight" aria-hidden="true" style={{transform: `translateY(${box.top}px)`, height: box.height}}/>}
          {ranked.map(({item, matched}, idx) => {
            const isCurrent = item.key === value;
            return <button key={item.key} ref={el => { rowRefs.current[idx] = el; }} type="button" role="option"
              aria-selected={isCurrent} className={'model-select-option' + (isCurrent ? ' is-selected' : '') + (!matched ? ' is-dimmed' : '')}
              onMouseEnter={() => setHovered(idx)}
              onClick={() => { onChange(item.key); setOpen(false); triggerRef.current?.focus(); }}>
              {anyLogo && <span className="model-option-logo"><PickerModelLogo picker={picker} modelKey={item.key}/></span>}
              <span className="model-select-option-body">
                <span className="model-select-option-top">
                  <span className="model-select-option-name" title={modelOptionLabel(item)}>{modelOptionLabel(item)}</span>
                  {item.key === picker.default && <span className="model-select-default">default</span>}
                </span>
                <span className="model-select-option-meta">{item.tier && <CostTier tier={item.tier} rates={item.rates}/>}<Badge model={item} place="meta"/></span>
              </span>
              <span className={'model-select-check' + (isCurrent ? ' on' : '')} aria-hidden="true">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6 9 17l-5-5"/></svg>
              </span>
            </button>;
          })}
        </div>
      </div>,
      document.body,
    )}
  </div>;
}

/** The Model section of Edit agent: the list, one line of facts, and the effort. Changes go into the draft. */
export function BotModelField({bot, draft, change, disabled}: {bot: string; draft: ModelDraft; change: (draft: ModelDraft) => void; disabled: boolean}) {
  const value = useBotPicker(bot) ?? null;
  if (!value) return null;
  // An unavailable model is when the field matters most; it names the state and who can fix it.
  if (!value.current && !value.choices.length) return <div className="bot-model-field">
    <p className="small">No working model</p>
    <p className="muted small" role="status">{NO_WORKING_MODEL}</p>
  </div>;
  const chosen = draft.model ?? value.current;
  const choice = value.choices.find(item => item.key === chosen);
  const currentNotice = retiringNotice(value);
  const visibleChoices = visiblePickerChoices(value.choices, value.current);
  const currentDisplay = modelOptionLabel({
    name: value.current_label || label(value, value.current),
    label: value.current_label || label(value, value.current),
    lifecycle: value.current_lifecycle,
    retires_on: value.current_retires_on,
  });
  // The owner (2026-11-21): the chosen model's id and rates show under the list, after an extension's badge.
  const facts = choice && <p className="muted small model-details">{choice.model ? choice.model + ' · ' : ''}
    <Badge model={choice} place="detail"/>{rateText(choice.rates)}</p>;
  // The owner (2026-10-19): without a choice, Edit agent still names the model and who can change it.
  if (value.current && visibleChoices.length < 2) return <div className="bot-model-field">
    <p className="small model-picker-line"><PickerModelLogo picker={value}/>{currentDisplay}</p>
    {facts}
    {currentNotice
      ? <p className="muted small" role="status">{currentNotice}</p>
      : <p className="muted small">Your groups allow only this model. A company admin can allow more in People › Groups.</p>}
    <EffortField value={value} draft={draft} change={change} disabled={disabled}/>
  </div>;
  return <div className="bot-model-field">
    <ModelSelect picker={value} value={chosen} disabled={disabled}
      ariaLabel="Model for this agent"
      title="Among the models your groups allow. It applies from this agent's next turn, in chats, routines and rooms."
      placeholder="No working model: choose one"
      onChange={key => change({model: key, ...(draft.job_model === undefined ? {} : {job_model: draft.job_model})})}/>
    {facts}
    {currentNotice && <p className="muted small" role="status">{currentNotice}</p>}
    {!value.current && !draft.model && <p className="muted small" role="status">This agent has no working model. Choose one here.</p>}
    {value.choice_dropped && <p className="muted small" role="status">{DROPPED}</p>}
    {value.current && <EffortField value={value} draft={draft} change={change} disabled={disabled}/>}
    {value.current && <JobModelField value={value} draft={draft} change={change} disabled={disabled}/>}
  </div>;
}
