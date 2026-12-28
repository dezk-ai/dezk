/* History view, routines panel wiring, and paginated history reading. */
import type {Proposal} from '../bot-proposals';
import {mount} from '../chat-mount';
import type {Page} from '../history';
import {publishJobQuestions} from '../background-question';
import {mountEventTriggers, type EventTrigger} from '../event-triggers';
import {isGoal, publishGoal, type Goal} from '../goals';
import {jobLabel, mountJobs, unended, type Job} from '../jobs';
import {setRecapFacts} from '../recap';
import type {RoutineEditResult} from '../routine-edit';
import type {Routine} from '../routine-types';
import {mountRoutines} from '../routines';
import type {Undone} from '../remembered';
import type {SkillDraft} from '../skill-draft';
import type {ChatTurn} from '../turn';
import {currentBotId, isEpochActive} from './machine';
import type {ChatContext} from './types';

// The time between two reads of the visible jobs, and the time when none of them runs: another conversation of the
// agent or a routine can start one.
const JOBS_READ_MS = 5000;
const JOBS_IDLE_READ_MS = 15000;

export function mountChatPanels(ctx: ChatContext) {
  const {page, state, composer} = ctx;

  const answerQuestion = async (values: {conversation: string; turn: string; question: number; text: string}) => {
    const owner = state.conversation, attempt = state.machine.epoch;
    if (state.machine.stopped || owner !== values.conversation) throw new Error('Conversation changed.');
    const result = await ctx.transport.request('question_answer', values);
    void answered(owner, attempt);
    return result;
  };

  const view = mount(page.history, {
    actions: {
      openModelKeys: page.openModelKeys,
      // A retry sends the files the failed turn carried, by their stored identifiers.
      retry: (text: string, attachments?: string[]) => {
        state.retried = attachments;
        return composer.submit(text, attachments?.length ? {hasServerAttachments: true} : undefined).then(sent => {
          if (!sent) state.retried = undefined;
          return sent;
        });
      },
      // ADR 0133, 2026-10-10: share a finished answer to a room, after a preview.
      // ADR 0133, 2026-10-11: and approve the room a private routine posts to.
      room: async (
        action: 'rooms' | 'room_share_preview' | 'room_share' | 'schedules' | 'schedule_room' | 'goal' | 'goal_decide',
        values: Record<string, unknown>,
      ) => {
        const result = await ctx.transport.request(action, values);
        if ((action === 'schedule_room' || action === 'goal_decide') && !state.machine.stopped) void refreshSchedules(state.machine.epoch);
        return result;
      },
      answerQuestion,
      // ADR 0052 amendment 2026-10-08: a bot's proposed instructions, read and decided by its owner.
      proposal: (id: string) => ctx.transport.request<Proposal>('bot_proposal', {proposal: id}),
      decideProposal: async (id: string, decision: 'approve' | 'decline') => {
        const result = await ctx.transport.request<Proposal>('bot_proposal_decide', {proposal: id, decision});
        void ctx.ops.refreshBots();
        return result;
      },
      // ADR 0202 /learn: the member's own inactive drafts; Save writes through the Files edge.
      skillDraft: (owner: string, id: string) =>
        ctx.transport.request<SkillDraft>('learn_draft', {conversation: owner, draft: id}),
      closeSkillDraft: (owner: string, id: string) =>
        ctx.transport.request('learn_draft_close', {conversation: owner, draft: id}),
      // ADR 0317: remove what one turn saved from the member's messages.
      undoRemembered: (owner: string, message: string) =>
        ctx.transport.request<Undone>('memory_undo', {conversation: owner, message}),
      // ADR 0202 note 2026-10-21: a saved draft is also selected for the conversation's bot,
      // only when the member owns it; the content service checks the owner again.
      addSkillToBot: async (owner: string, name: string, description: string) => {
        const bot = currentBotId(state.machine);
        const shown = bot ? state.knownBots.find(item => item.id === bot && !item.shared) : undefined;
        if (state.machine.stopped || owner !== state.conversation || !bot || !shown) return null;
        const attempt = state.machine.epoch;
        const result = await ctx.transport.request<{refused?: string} | null>('bot_personal_select', {
          bot,
          name,
          description: description.slice(0, 1024),
        });
        if (isEpochActive(state.machine, attempt)) void ctx.ops.refreshSkills(attempt);
        return {
          bot: shown.name || 'this agent',
          refused: typeof result?.refused === 'string' ? result.refused : undefined,
        };
      },
      openSkills: () => page.openSkills?.(),
      openComputers: page.openComputers ? () => page.openComputers?.() : undefined,
      queue: async (owner: string, turn: ChatTurn) => {
        if (state.machine.stopped || owner !== state.conversation) throw new Error('Conversation changed.');
        await ctx.transport.request('submit', {conversation: owner, request: turn.request, text: turn.text});
        const turns = await readHistory(owner);
        if (!state.machine.stopped && owner === state.conversation) ctx.ops.render(turns);
      },
      cancel: async (owner: string, turn: ChatTurn) => {
        if (state.machine.stopped || owner !== state.conversation) throw new Error('Conversation changed.');
        await ctx.transport.request('cancel', {run: turn.run});
        const turns = await readHistory(owner);
        if (!state.machine.stopped && owner === state.conversation) ctx.ops.render(turns);
      },
    },
    loadOlder: async () => {
      const owner = state.conversation;
      const active = state.pages;
      const attempt = state.machine.epoch;
      if (!active) return;
      await active.older();
      if (isEpochActive(state.machine, attempt) && owner === state.conversation && active === state.pages) {
        if (owner) ctx.cache.patchConversation(owner, {pages: active, turns: active.turns, updatedAt: Date.now()});
        ctx.ops.render(active.turns);
      }
    },
  });

  const schedules = page.schedules || null;
  const routinesView = schedules && mountRoutines(schedules, {
    add: () => {
      composer.setDraft('Every weekday at 9:00, wake up and ');
      window.dispatchEvent(new CustomEvent('platform:close-drawer'));
      requestAnimationFrame(() => {
        composer.showNotice('Routines are made by asking the agent. Finish the request in the message box and send it.');
        composer.focus();
      });
    },
    cancel: async (owner, id) => {
      if (state.machine.stopped || owner !== state.conversation) throw new Error('Conversation changed.');
      const attempt = state.machine.epoch;
      await ctx.transport.request('schedule_cancel', {conversation: owner, schedule: id});
      if (isEpochActive(state.machine, attempt)) await refreshSchedules(attempt);
    },
    // ADR 0042, 2026-10-12: the owner pauses or resumes a repeating routine.
    pause: async (owner, id, paused) => {
      if (state.machine.stopped || owner !== state.conversation) throw new Error('Conversation changed.');
      const attempt = state.machine.epoch;
      await ctx.transport.request('schedule_pause', {conversation: owner, schedule: id, paused});
      if (isEpochActive(state.machine, attempt)) await refreshSchedules(attempt);
    },
    // The owner previews an edit, then saves it from the revision the form shows.
    preview: async (owner, id, spec, timezone) => {
      if (state.machine.stopped || owner !== state.conversation) throw new Error('Conversation changed.');
      return ctx.transport.request<RoutineEditResult>('schedule_preview', {conversation: owner, schedule: id, spec, timezone});
    },
    edit: async (owner, id, revision, spec, timezone) => {
      if (state.machine.stopped || owner !== state.conversation) throw new Error('Conversation changed.');
      const attempt = state.machine.epoch;
      const result = await ctx.transport.request<RoutineEditResult>('schedule_edit', {
        conversation: owner,
        schedule: id,
        revision,
        spec,
        timezone,
      });
      if ((result?.saved || result?.conflict) && isEpochActive(state.machine, attempt)) {
        await refreshSchedules(attempt);
      }
      return result;
    },
    // ADR 0133, 2026-10-11: the owner approves the room a routine posts to.
    room: async (owner, id, digest) => {
      if (state.machine.stopped || owner !== state.conversation) throw new Error('Conversation changed.');
      const attempt = state.machine.epoch;
      const result = await ctx.transport.request<{approved?: boolean}>('schedule_room', {
        conversation: owner,
        schedule: id,
        decision: 'approve',
        digest,
      });
      if (isEpochActive(state.machine, attempt)) await refreshSchedules(attempt);
      return result;
    },
  });

  let scheduleRead = 0;

  // ADR 0316 section 3: the agent's background jobs. They are read with the routines and when the section comes into
  // view, and then every few seconds while the member can see it.
  const jobsRoot = page.jobs || null;
  const jobsView = jobsRoot && mountJobs(jobsRoot, {
    stop: async (owner, id) => {
      if (state.machine.stopped || owner !== state.conversation) throw new Error('Conversation changed.');
      const attempt = state.machine.epoch;
      await ctx.transport.request('job_stop', {conversation: owner, job: id});
      if (isEpochActive(state.machine, attempt)) await refreshJobs(attempt);
    },
    // ADR 0316 section 8: the member starts, resumes or clears the agent's goal.
    decide: async (owner, id, decision) => {
      if (state.machine.stopped || owner !== state.conversation) throw new Error('Conversation changed.');
      const attempt = state.machine.epoch;
      const result = await ctx.transport.request('goal_decide', {conversation: owner, goal: id, ...decision});
      if (isEpochActive(state.machine, attempt)) await refreshJobs(attempt);
      return result;
    },
    // ADR 0316 amendment of 2026-12-28: the member answers the question that a job waits for.
    answer: answerQuestion,
  });
  /** An answer, also one that came too late, changes the job or the routine's turn that asked. */
  async function answered(owner: string | null, attempt: number) {
    void refreshJobs(attempt);
    const turns = await readHistory(owner).catch(() => null);
    if (turns && isEpochActive(state.machine, attempt) && owner === state.conversation) ctx.ops.render(turns);
  }
  // ADR 0316 section 5: the agent's event triggers, read with its jobs. The section shows after the first read, so a
  // deployment without routines shows none.
  const eventsView = page.events && mountEventTriggers(page.events, {
    act: async (owner, action, values) => {
      if (state.machine.stopped || owner !== state.conversation) throw new Error('Conversation changed.');
      const attempt = state.machine.epoch;
      const result = await ctx.transport.request<Record<string, unknown>>(action, {conversation: owner, ...values});
      if (isEpochActive(state.machine, attempt)) await refreshJobs(attempt);
      return result;
    },
  });
  let eventsShown: EventTrigger[] | null = null;
  const isAssistant = () => {
    const bot = currentBotId(state.machine);
    return !!bot && state.knownBots.some(item => item.id === bot && !!item.kind);
  };
  let jobRead = 0;
  let jobsVisible = false;
  let jobTimer: number | undefined;
  let lastJobsReadAt = 0;
  let jobsShown: {owner: string | null; items: Job[]; goal: Goal | null} = {owner: null, items: [], goal: null};

  async function refreshJobs(attempt: number) {
    if (!jobsView || state.machine.stopped) return;
    const owner = state.conversation;
    const serial = ++jobRead;
    window.clearTimeout(jobTimer);
    jobTimer = undefined;
    if (jobsShown.owner !== owner) {
      jobsShown = {owner, items: [], goal: null};
      lastJobsReadAt = 0;
      jobsView.update(owner || '', []);
      publishJobQuestions(owner || '', []);
      eventsShown = null;
      eventsView?.update(owner || '', null);
    }
    if (!owner) return;
    const assistant = isAssistant();
    if (assistant) {
      eventsShown = null;
      eventsView?.update(owner, null);
    }
    // A read that failed keeps what the last read of that part showed, and is tried again below.
    const [items, goal, triggers] = await Promise.all([
      ctx.transport.request('jobs', {conversation: owner}).catch(() => jobsShown.items),
      ctx.transport.request('goal', {conversation: owner}).catch(() => jobsShown.goal),
      eventsView && !assistant ? ctx.transport.request('event_triggers', {conversation: owner}).catch(() => null) : null]);
    if (!isEpochActive(state.machine, attempt) || serial !== jobRead) return;
    lastJobsReadAt = Date.now();
    jobsShown = {owner, items: Array.isArray(items) ? items as Job[] : jobsShown.items, goal: isGoal(goal) ? goal : null};
    jobsView.update(owner, jobsShown.items, jobsShown.goal);
    publishGoal(owner, jobsShown.goal);
    setRecapFacts(owner, {jobs: jobsShown.items, goal: jobsShown.goal});
    publishJobQuestions(owner, jobsShown.items.flatMap(job => unended(job) && !job.stopping && job.question && job.waits_until
      ? [{question: job.question, until: job.waits_until, task: jobLabel(job)}] : []));
    // The chat shows the question also when the section is hidden, so a job that has just asked is read again until it waits.
    const asks = jobsShown.items.some(job => job.asks);
    if (assistant || isAssistant()) eventsShown = null;
    else if (Array.isArray(triggers)) eventsShown = triggers as EventTrigger[];
    eventsView?.update(owner, eventsShown);
    const jobsShownEl = () => Boolean(jobsRoot && !jobsRoot.hidden && jobsRoot.style.display !== 'none');
    const wait = jobsShown.items.some(unended) || eventsShown?.some(t => t.state === 'active' && !t.ready)
      ? JOBS_READ_MS : JOBS_IDLE_READ_MS;
    const again = () => {
      // A hidden section is read again when it comes into view.
      jobTimer = undefined;
      if (!isEpochActive(state.machine, attempt) || serial !== jobRead || !asks && (!jobsVisible || !jobsShownEl())) return;
      if (document.hidden) jobTimer = window.setTimeout(again, wait);
      else void refreshJobs(attempt);
    };
    jobTimer = window.setTimeout(again, wait);
  }
  /** ADR 0316 amendment of 2026-12-28: this conversation changed and no turn runs in it. A job of its agent may ask a
   * question, so its jobs are read again, but only while a job or a goal goes on. */
  function followJobs(attempt: number) {
    if (jobsShown.owner === state.conversation && (jobsShown.items.some(unended) || jobsShown.goal?.state === 'active')) void refreshJobs(attempt);
  }
  if (jobsRoot) {
    const parent = jobsRoot.parentElement;
    let parentVisible = false, rootVisible = false;
    const observer = new IntersectionObserver(entries => {
      if (state.machine.stopped) return observer.disconnect();
      for (const entry of entries) {
        if (entry.target === jobsRoot) rootVisible = entry.isIntersecting;
        else if (entry.target === parent) parentVisible = entry.isIntersecting;
      }
      const shown = (parentVisible || rootVisible) && !jobsRoot.hidden && jobsRoot.style.display !== 'none';
      if (shown && !jobsVisible) {
        const fresh = jobsShown.owner === state.conversation && !jobsShown.items.some(unended) && Date.now() - lastJobsReadAt < 5000;
        if (!fresh) {
          void refreshJobs(state.machine.epoch);
        } else if (jobTimer === undefined) {
          const wait = Math.max(0, JOBS_IDLE_READ_MS - (Date.now() - lastJobsReadAt));
          const epoch = state.machine.epoch;
          jobTimer = window.setTimeout(() => {
            jobTimer = undefined;
            if (isEpochActive(state.machine, epoch) && jobsVisible && !jobsRoot.hidden && jobsRoot.style.display !== 'none' && !document.hidden) void refreshJobs(epoch);
          }, wait);
        }
      }
      jobsVisible = shown;
    });
    observer.observe(jobsRoot);
    if (parent && parent !== jobsRoot) observer.observe(parent);
  }

  async function refreshSchedules(attempt: number) {
    void refreshJobs(attempt);
    const owner = state.conversation;
    const serial = ++scheduleRead;
    try {
      const items = await ctx.transport.request('schedules', {conversation: owner});
      if (!isEpochActive(state.machine, attempt) || serial !== scheduleRead || !Array.isArray(items)) return;
      const list = items as Routine[];
      if (owner) { ctx.cache.patchConversation(owner, {schedules: list}); setRecapFacts(owner, {routines: list}); }
      routinesView?.update(owner!, list);
    } catch {
      if (isEpochActive(state.machine, attempt) && serial === scheduleRead) {
        routinesView?.update(owner!, null, 'Routines are temporarily unavailable. Reconnecting…');
      }
    }
  }

  async function acceptPage(data: Page, active = state.pages, attempt = state.machine.epoch) {
    if (!active || !isEpochActive(state.machine, attempt) || active !== state.pages) return null;
    const owner = state.conversation;
    await active.snapshot(data);
    if (!isEpochActive(state.machine, attempt) || active !== state.pages) return null;
    state.lastHistoryAt = Date.now();
    if (owner && owner === state.conversation) {
      const existing = ctx.cache.getConversation(owner);
      if (existing) {
        ctx.cache.patchConversation(owner, {pages: active, turns: active.turns, resumeToken: state.resumeToken, updatedAt: Date.now()});
      } else {
        ctx.cache.setConversation(owner, {
          pages: active,
          turns: active.turns,
          resumeToken: state.resumeToken,
          botMeta: null,
          schedules: null,
          attachedSkills: null,
          updatedAt: Date.now(),
        });
      }
    }
    return active.turns;
  }

  async function readHistory(owner: string | null) {
    if (owner !== state.conversation || state.machine.stopped) return null;
    const active = state.pages;
    const attempt = state.machine.epoch;
    const prefetched = owner ? ctx.cache.getPrefetch(owner) : undefined;
    if (prefetched && owner) ctx.cache.deletePrefetch(owner);
    let capturedResume = '';
    let data: Page;
    try {
      data = await (prefetched ?? ctx.transport.request<Page>(
        'history_page',
        {conversation: owner, before: null, limit: 50},
        true,
        undefined,
        response => {
          const header = response.headers.get('X-Chat-Resume')?.trim();
          if (header) capturedResume = header;
        },
      ));
    } finally {
      if (owner && prefetched) {
        capturedResume = ctx.cache.getResumePrefetch(owner);
        ctx.cache.deleteResumePrefetch(owner);
      }
    }
    if (capturedResume && isEpochActive(state.machine, attempt) && owner === state.conversation) {
      state.resumeToken = capturedResume;
    }
    return acceptPage(data, active, attempt);
  }

  const eventsHandle = eventsView ? {
    changed() {
      if (isAssistant()) {
        eventsShown = null;
        eventsView.update(state.conversation || '', null);
      }
    },
  } : null;
  return {view, routinesView, jobsView, eventsView: eventsHandle, refreshSchedules, refreshJobs, followJobs, acceptPage, readHistory};
}
