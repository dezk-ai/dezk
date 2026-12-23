/* ADR 0316 section 8: an agent's goal, in the chat where the agent proposed it and above the agent's background jobs.
 * The member starts, resumes or clears it here. The content service gives the goal of the member's own agent and checks
 * each decision; this page decides nothing. Every text of a goal is shown only as text. */
import {useEffect, useState} from 'react';
import {ConfirmButton} from './confirm';
import {plural} from './text';
import {savedStamp} from './time';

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

/** The totals that a resume asks for, or null when a used-up limit is already at the host's highest value. */
export function resumeTotals({runs, spent_micros, limits}: Goal) {
  const totals = {
    runs: runs < limits.runs ? limits.runs : Math.min(MOST.runs, limits.runs + MORE.runs),
    budget_micros: spent_micros < limits.budget_micros ? limits.budget_micros
      : Math.min(MOST.budget_micros, Math.max(limits.budget_micros, spent_micros) + MORE.budget_micros)};
  return runs < totals.runs && spent_micros < totals.budget_micros ? totals : null;
}

function stateText(goal: Goal) {
  if (goal.state === 'proposed') return 'Waiting for you to start it';
  if (goal.state === 'complete') return `Complete${goal.ended ? ` ${savedStamp(goal.ended * 1000)}` : ''}`;
  if (goal.state === 'limited') return goal.reason === 'budget' ? 'Stopped: its budget is used' : 'Stopped: all its runs are used';
  if (goal.state === 'blocked') return goal.reason === 'no-progress' ? 'Blocked: three runs made no progress' : 'Blocked: it needs you';
  if (goal.state === 'paused') return goal.reason === 'canceled-by-member' ? 'Paused: you stopped its run' : 'Paused';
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
  const label = labelOf(goal), totals = resumeTotals(goal);
  if (goal.state === 'complete') return null;
  return <>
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
      && <p className="muted small">It has used the most that one goal can use. Clear it to set a new goal.</p>}
    {note && <p className="muted small" role="status">{note}</p>}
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
      {goal.last && <details className="prompt"><summary>Last result</summary><p className="routine-instructions">{goal.last}</p></details>}
      <GoalActions key={goal.id} goal={goal} decide={decide}/>
    </li></ul>
  </section>;
}

/** The card on the turn whose agent proposed the goal. It shows only while that goal is the agent's newest one. */
export function GoalCard({conversation, id, request}: {conversation: string; id: string;
    request: (action: 'goal' | 'goal_decide', values: Record<string, unknown>) => Promise<unknown>}) {
  const [goal, setGoal] = useState<Goal | null>(null);
  const load = async () => {
    try {
      const value = await request('goal', {conversation});
      setGoal(isGoal(value) && value.id === id ? value : null);
    } catch { /* The card of the last read stays. */ }
  };
  useEffect(() => { void load(); }, [conversation, id]);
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
