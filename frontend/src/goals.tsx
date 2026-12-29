/* ADR 0316 section 8: an agent's goal, in the chat where the agent proposed it and above the agent's background jobs.
 * The member starts, resumes or clears it here. The content service gives the goal of the member's own agent and checks
 * each decision; this page decides nothing. Every text of a goal is shown only as text. */
import {useEffect, useRef, useState} from 'react';
import {ConfirmButton} from './confirm';
import {hasRates, useModelPicker} from './model-pill';
import {plural} from './text';
import {answerWait, providerWait, savedStamp} from './time';

const GOAL_POLL_MS = 15_000;
const listeners = new Map<string, Set<(goal: Goal | null) => void>>();
const versions = new Map<string, number>();

/** Notify any rendered card for ``conversation`` after an authoritative read or decision. */
export function publishGoal(conversation: string, goal: Goal | null) {
  versions.set(conversation, (versions.get(conversation) || 0) + 1);
  for (const listener of listeners.get(conversation) || []) listener(goal);
}

function subscribeGoal(conversation: string, listener: (goal: Goal | null) => void) {
  let set = listeners.get(conversation);
  if (!set) listeners.set(conversation, set = new Set());
  set.add(listener);
  return () => {
    const current = listeners.get(conversation);
    if (!current) return;
    current.delete(listener);
    if (!current.size) listeners.delete(conversation);
  };
}

export type Goal = {
  id: string;
  state: 'proposed' | 'active' | 'paused' | 'blocked' | 'limited' | 'complete';
  reason: string | null;
  /** Null when the conversation where the member set the goal has expired. */
  objective: string | null;
  check: string | null;
  runs: number;
  limits: {runs: number; budget_micros: number; wait_seconds: number};
  spent_micros: number;
  /** A run has not ended, or its end is not counted yet. */
  running: boolean;
  /** Seconds since 1970. */
  next_run: number | null;
  /** The goal, or its run, waits until then: for the model provider, or with `asks` for the member's answer. */
  waits_until?: number | null;
  asks?: boolean;
  ended: number | null;
  /** The answer of the last run. */
  last: string | null;
};
export type GoalDecision = {decision: 'start' | 'decline' | 'clear'} | {decision: 'resume'; runs: number; budget_micros: number};
type Decide = (id: string, decision: GoalDecision) => Promise<unknown>;

// The host's highest limits, and what one Resume adds to a limit that is used up.
const MOST = {runs: 100, budget_micros: 50_000_000}, MORE = {runs: 10, budget_micros: 5_000_000};
const money = (micros: number) => `$${(micros / 1_000_000).toFixed(2)}`;

export const isGoal = (value: unknown): value is Goal =>
  !!value && typeof value === 'object' && typeof (value as Goal).id === 'string' && !!(value as Goal).limits;

/** The totals that a resume asks for. A used-up budget grows by its own size, so a small budget stays small, and by at
 * most `MORE`. Null when a used-up limit is already at the host's highest value. */
export function resumeTotals({runs, spent_micros, limits, reason}: Goal) {
  const totals = {
    runs: runs < limits.runs ? limits.runs : Math.min(MOST.runs, limits.runs + MORE.runs),
    budget_micros: spent_micros < limits.budget_micros && reason !== 'budget' ? limits.budget_micros
      : Math.min(MOST.budget_micros, Math.max(limits.budget_micros, spent_micros) + Math.min(limits.budget_micros, MORE.budget_micros))};
  return runs < totals.runs && spent_micros < totals.budget_micros
    && (reason !== 'budget' || limits.budget_micros < totals.budget_micros) ? totals : null;
}

const BLOCKED: Record<string, string> = {'no-progress': 'Blocked: three runs made no progress',
  'provider-unavailable': 'Blocked: the AI provider refused its runs for a day', 'provider-refused': 'Blocked: the AI provider refused its request'};

function stateText(goal: Goal) {
  if (goal.state === 'proposed') return 'Waiting for you to start it';
  if (goal.state === 'complete') return `Complete${goal.ended ? ` ${savedStamp(goal.ended * 1000)}` : ''}`;
  if (goal.state === 'limited') return goal.reason === 'budget' ? 'Stopped: its budget is used' : 'Stopped: all its runs are used';
  if (goal.state === 'blocked') return BLOCKED[goal.reason || ''] || 'Blocked: it needs you';
  if (goal.state === 'paused') return goal.reason === 'canceled-by-member' ? 'Paused: you stopped its run' : 'Paused';
  if (goal.waits_until && goal.waits_until * 1000 > Date.now()) return (goal.asks ? answerWait : providerWait)(goal.waits_until);
  if (goal.running) return `Working on run ${goal.runs}`;
  return goal.next_run && goal.next_run * 1000 > Date.now() ? `Next run ${savedStamp(goal.next_run * 1000)}` : 'Starting the next run';
}

/** The runs and the estimated cost. A model with no price has no cost to show. */
function usedText({runs, running, limits, spent_micros}: Goal) {
  const cost = spent_micros ? `${money(spent_micros)} of ${money(limits.budget_micros)}`
    : runs > (running ? 1 : 0) ? 'cost not metered' : `up to ${money(limits.budget_micros)}`;
  return `${runs ? `${runs} of ` : 'Up to '}${plural(limits.runs, 'run')} · ${cost}`;
}

const labelOf = (goal: Goal) => {
  const first = (goal.objective || 'Goal').trim().split('\n')[0];
  return first.length > 80 ? first.slice(0, 79) + '…' : first;
};

/** Whether the open agent's background jobs, and so its goal's runs, use a model with no price; with ``chat``, whether
 * its chat does. False while the page does not know the model. */
export function useNoPrice(chat = false) {
  const picker = useModelPicker(), key = (!chat && picker?.job_choice) || picker?.current;
  const model = picker?.choices.find(choice => choice.key === key);
  return !!model && !hasRates(model.rates);
}

function GoalActions({goal, decide}: {goal: Goal; decide: Decide}) {
  const [busy, setBusy] = useState(false), [note, setNote] = useState('');
  const act = async (decision: GoalDecision) => {
    setBusy(true); setNote('');
    try {
      const result = await decide(goal.id, decision) as {changed?: boolean} | undefined;
      if (result?.changed === false) setNote('This goal changed. Check it and try again.');
    } catch { setNote('That was not saved. Try again.'); }
    finally { setBusy(false); }
  };
  const label = labelOf(goal), totals = resumeTotals(goal), noPrice = useNoPrice();
  if (goal.state === 'complete') return null;
  // The runs that a start or a resume allows, or 0 when the member can do neither.
  const allowed = goal.state === 'proposed' ? goal.limits.runs : goal.state === 'active' ? 0 : totals?.runs ?? 0;
  return <>
    {noPrice && allowed > 0 && <p className="routine-line">The model that runs this goal has no price, so the budget will not stop it.
      It stops after {plural(allowed, 'run')}.</p>}
    {goal.state === 'proposed' ? <div className="desktop-actions">
      <button type="button" disabled={busy} onClick={() => void act({decision: 'start'})}>Start goal</button>
      <button type="button" className="secondary" disabled={busy} onClick={() => void act({decision: 'decline'})}>Decline</button>
    </div> : <div className="routine-buttons">
      {goal.state !== 'active' && totals && <ConfirmButton label="Resume" className="quiet" ariaLabel={`Resume goal: ${label}`} wait
        disabled={busy} groupLabel="Confirm goal resume" confirm="Resume goal" cancel="Not now"
        question={`Resume “${label}”? It can use up to ${plural(totals.runs, 'run')} and ${money(totals.budget_micros)} in total.`}
        onConfirm={() => act({decision: 'resume', ...totals})}/>}
      <ConfirmButton label="Clear" className="quiet" ariaLabel={`Clear goal: ${label}`} danger wait disabled={busy}
        groupLabel="Confirm goal clear" confirm="Clear goal" cancel="Keep goal"
        question={`Clear “${label}”? No more runs start, and a run that is active stops. Its files stay.`}
        onConfirm={() => act({decision: 'clear'})}/>
    </div>}
    {goal.state !== 'proposed' && goal.state !== 'active' && !totals
      && <p className="routine-line">It has used the most that one goal can use. Clear it to set a new goal.</p>}
    {note && <p className="routine-line" role="status">{note}</p>}
  </>;
}

function GoalText({goal}: {goal: Goal}) {
  return <>
    <details className="prompt"><summary>{labelOf(goal)}</summary>
      <p className="routine-instructions">{goal.objective || 'The conversation where you set this goal has expired.'}</p></details>
    {goal.check && <span className="routine-line">Done when: {goal.check}</span>}
  </>;
}

/** The goal in the agent panel. */
export function GoalSection({goal, decide}: {goal: Goal; decide: Decide}) {
  return <section className="agent-goal" aria-label="Goal">
    <div className="section-row"><h3>Goal</h3></div>
    <ul id="chat-goal" className="routine-list"><li className="chat-schedule routine-item job-item" data-goal={goal.id}>
      <GoalText goal={goal}/>
      <span className="muted routine-when">{stateText(goal)}</span>
      <span className="routine-line">{usedText(goal)}</span>
      {goal.last && <details className="routine-line"><summary>Last result</summary><p className="routine-instructions">{goal.last}</p></details>}
      <GoalActions key={goal.id} goal={goal} decide={decide}/>
    </li></ul>
  </section>;
}

/** The card on the turn whose agent proposed the goal. It shows only while that goal is the agent's newest one. */
export function GoalCard({conversation, id, request}: {conversation: string; id: string;
    request: (action: 'goal' | 'goal_decide', values: Record<string, unknown>) => Promise<unknown>}) {
  const [goal, setGoal] = useState<Goal | null>(null);
  const doneRef = useRef(false);
  doneRef.current = goal?.state === 'complete';
  const load = async (cancelled?: () => boolean) => {
    const version = versions.get(conversation) || 0;
    try {
      const value = await request('goal', {conversation});
      if (cancelled?.() || (versions.get(conversation) || 0) !== version) return;
      publishGoal(conversation, isGoal(value) ? value : null);
    } catch { /* The card of the last read stays. */ }
  };
  useEffect(() => {
    let stale = false;
    const stop = subscribeGoal(conversation, next => {
      if (!stale) setGoal(next && next.id === id ? next : null);
    });
    const refresh = () => { if (!stale && !document.hidden) void load(() => stale); };
    const onFocus = () => { if (!stale) void load(() => stale); };
    void load(() => stale);
    const timer = window.setInterval(() => { if (!doneRef.current) refresh(); }, GOAL_POLL_MS);
    document.addEventListener('visibilitychange', refresh);
    window.addEventListener('focus', onFocus);
    return () => {
      stale = true;
      stop();
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
      window.removeEventListener('focus', onFocus);
    };
  }, [conversation, id]);
  if (!goal) return null;
  const waiting = goal.state === 'proposed';
  return <section className="app-approval-card goal-card" aria-label="Goal">
    <p><strong>Goal</strong> <span className="muted">· {waiting ? usedText(goal) : stateText(goal)}</span></p>
    <GoalText goal={goal}/>
    {waiting ? <GoalActions goal={goal} decide={async (goalId, decision) => {
      const result = await request('goal_decide', {conversation, goal: goalId, ...decision});
      await load();
      return result;
    }}/> : <p className="muted small">Its progress and its controls are in the agent panel.</p>}
  </section>;
}
