/* ADR 0316 section 3: the background jobs of the open conversation's agent, above its routines. The section shows only
 * when the agent has jobs. The content service gives the jobs of the member's own agent and refuses a stop of any
 * other job; this page decides nothing. A task and a step are shown only as text. */
import {createRoot} from 'react-dom/client';
import {ConfirmButton} from './confirm';
import {GoalSection, type Goal, type GoalDecision} from './goals';
import {costLabel, durationLabel} from './run-usage';
import {providerWait, savedStamp} from './time';
import {liveStep} from './turn-steps';

export type Job = {
  id: string;
  state: 'pending' | 'queued' | 'running' | 'resume_pending' | 'finished' | 'failed' | 'stopped' | 'expired';
  /** A stop is asked for and the job has not ended yet. */
  stopping: boolean;
  /** The closed code of its end, and the reason in words when it failed. */
  outcome: string | null;
  detail: string | null;
  /** Seconds since 1970. */
  created: number;
  ended: number | null;
  run_seconds: number;
  /** The job waits for its model provider until then. */
  waits_until?: number;
  /** Null when the conversation that started the job has expired. */
  task: string | null;
  step: {name: string; text: string} | null;
  /** Null before the first model call, or when the usage cannot be read. */
  usage: {models: string[]; estimated_micro_usd: number | null; unpriced: boolean} | null;
};

export const unended = (job: Job) => job.ended === null;

const STATES: Record<Job['state'], string> = {pending: 'Waiting to start', queued: 'Waiting to start', running: 'Running',
  resume_pending: 'Continuing soon', finished: 'Finished', failed: 'Failed', stopped: 'Stopped', expired: 'Out of time'};
const STOPPED: Record<string, string> = {'canceled-by-member': 'Stopped by you', 'stopped-by-agent': 'Stopped by the agent',
  'stopped-by-administrator': 'Stopped by an administrator'};

function stateText(job: Job, now: number) {
  const seconds = Math.max(0, Math.round((job.ended ?? now) - job.created));
  if (job.ended === null)
    return `${job.stopping ? 'Stopping…' : job.waits_until && job.waits_until > now ? providerWait(job.waits_until) : STATES[job.state]} · ${durationLabel(seconds)} of ${Math.round(job.run_seconds / 60)} min`;
  const end = job.state === 'stopped' ? STOPPED[job.outcome || ''] || STATES.stopped : STATES[job.state];
  return `${end} ${savedStamp(job.ended * 1000)} · ${durationLabel(seconds)}`;
}

/** The model and the estimated cost. A model with no price has no cost to show. */
function usageText(usage: Job['usage']) {
  if (!usage) return '';
  const cost = usage.estimated_micro_usd ? costLabel({estimated_micro_usd: usage.estimated_micro_usd, unpriced: usage.unpriced}) : 'cost not metered';
  return [...usage.models, cost].join(' · ');
}

function JobItem({job, now, stop}: {job: Job; now: number; stop: () => Promise<unknown>}) {
  const task = job.task || 'Background job';
  const first = task.trim().split('\n')[0];
  const label = first.length > 80 ? first.slice(0, 79) + '…' : first;
  const usage = usageText(job.usage);
  return <li className="chat-schedule routine-item job-item" data-job={job.id}>
    <details className="prompt"><summary>{label}</summary><p className="routine-instructions">{task}</p></details>
    <span className="muted routine-when">{stateText(job, now)}</span>
    {usage && <span className="routine-line">{usage}</span>}
    {job.step && <span className="routine-line">Last step: {liveStep(job.step)}</span>}
    {job.detail && <p className="routine-problem">{job.detail}</p>}
    {unended(job) && !job.stopping && <div className="routine-buttons">
      <ConfirmButton label="Stop" className="quiet job-stop" ariaLabel={`Stop background job: ${label}`} danger wait
        groupLabel="Confirm job stop" question={`Stop “${label}”? Steps it already took are not undone.`}
        confirm="Stop job" cancel="Keep running" onConfirm={stop}/></div>}
  </li>;
}

export function mountJobs(container: HTMLElement, actions: {stop: (conversation: string, id: string) => Promise<void>;
    decide: (conversation: string, id: string, decision: GoalDecision) => Promise<unknown>}) {
  const root = createRoot(container);
  return {update(conversation: string, jobs: Job[], goal: Goal | null = null) {
    const now = Date.now() / 1000;
    root.render(<>{goal && <GoalSection key={'goal-' + conversation} goal={goal}
      decide={(id, decision) => actions.decide(conversation, id, decision)}/>}{jobs.length ? <section key={conversation} className="background-jobs" aria-label="Background jobs">
      <div className="section-row"><h3>Background jobs</h3></div>
      <ul id="chat-job-list" className="routine-list">
        {jobs.map(job => <JobItem key={job.id} job={job} now={now} stop={() => actions.stop(conversation, job.id)}/>)}</ul>
    </section> : null}</>);
  }};
}
