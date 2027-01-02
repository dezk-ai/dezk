/* Turn rendering, run cancellation, attachment uploads, and composer message submission. */
import {upload, type ClientError} from '../client';
import type {RunningTurn} from '../composer';
import {collectVoiceStatus} from '../dictation/status-snapshot';
import {runningOf, type Turn} from '../history';
import {replyText, resumeSteeredReply} from '../read-aloud';
import {closeRecap} from '../recap';
import {RUN_STRIP_EVENT, type RunStripDetail} from '../run-strip';
import {withoutSilentMarker} from '../silent-run';
import {useSlot} from '../slots';
import {showToast} from '../toast';
import {ACTIVITY_EVENT, turnActivity} from '../status-pills';
import {running, turnState, type ChatTurn} from '../turn';
import {setTurnActive} from '../turn-activity';
import {
  currentBotId,
  isAdmittingRequest,
  isBotAvailable,
  isConversationEpochActive,
  isEpochActive,
  isStoppingRun,
} from './machine';
import {botNamesOf, uuid, type ChatContext} from './types';

async function uploadAttachments(
  ctx: ChatContext,
  files: File[],
  initial: string[] | undefined,
  attempt: number,
  initialConversation: string,
): Promise<{ok: true; ids: string[]} | {ok: false}> {
  const {state, status} = ctx;
  const stillActive = () =>
    isConversationEpochActive(state.machine, attempt, state.conversation, initialConversation);
  try {
    const base = [...(initial || [])];
    const uploadedIds = new Array<string>(files.length);
    let refreshing: Promise<void> | null = null;
    const ensureToken = () => {
      if (!refreshing) refreshing = ctx.transport.authorize().finally(() => { refreshing = null; });
      return refreshing;
    };
    const CONCURRENCY = 3;
    let nextIndex = 0;
    let failed = false;
    const worker = async () => {
      while (!failed && stillActive() && nextIndex < files.length) {
        const idx = nextIndex++;
        const file = files[idx];
        status(`Uploading ${file.name}…`);
        // A restart of the host ends the page's chat token; ordinary
        // requests renew it and retry, so an upload does too (2026-10-10).
        const usedToken = state.token;
        let uploaded: {id: string};
        try { uploaded = await upload<{id: string}>('/chat/attachments', usedToken, file); }
        catch (exc) {
          if ((exc as ClientError).signedOut) { failed = true; throw exc; }
          if (!stillActive()) return;
          if (failed || (exc as ClientError).status !== 403) { failed = true; throw exc; }
          if (state.token === usedToken) {
            try { await ensureToken(); }
            catch (tokenExc) { failed = true; throw tokenExc; }
          }
          if (failed || !stillActive()) return;
          try { uploaded = await upload<{id: string}>('/chat/attachments', state.token, file); }
          catch (retryExc) { failed = true; throw retryExc; }
        }
        uploadedIds[idx] = uploaded.id;
      }
    };
    await Promise.all(Array.from({length: Math.min(CONCURRENCY, files.length)}, worker));
    if (!stillActive()) return {ok: false};
    return {ok: true, ids: [...base, ...uploadedIds]};
  } catch (exc) {
    const error = exc as ClientError;
    if (error.signedOut) { ctx.ops.signedOut(); return {ok: false}; }
    if (!stillActive()) return {ok: false};
    if (error.status === 403) { await ctx.transport.authorize(); }
    showToast(error.message, {tone: 'error', dedupeKey: 'chat-submission'});
    return {ok: false};
  }
}

export function createSubmissionController(ctx: ChatContext) {
  const {page, state, storage, composer, status, failure} = ctx;

  // Runs whose failed turn the page is closing: once each, never twice.
  const closing = new Set<string>();
  const lastPreview = new Map<string, string>();

  async function stopRunning() {
    const owner = state.conversation;
    const turn = runningOf(state.lastTurns);
    if (state.machine.stopped || !owner || !turn || turn.state === 'canceling' || isStoppingRun(state.machine, turn.run)) return;
    const run = turn.run;
    state.dispatch({type: 'STOP_RUN_START', run});
    try {
      await ctx.transport.request('cancel', {run});
      const turns = await ctx.ops.readHistory(owner);
      if (!state.machine.stopped && owner === state.conversation) render(turns);
    } finally {
      state.dispatch({type: 'STOP_RUN_END', run});
    }
  }

  function reconcileSentDraft(turns: Turn[]) {
    const owner = state.conversation;
    if (!owner) return;
    const held = storage.draft(owner);
    if (!held?.request) return;
    if (!turns.some(turn => !(turn as ChatTurn).optimistic && turn.request === held.request)) return;
    storage.keepDraft(owner, {text: '', spoken: false});
    if (composer.getDraft() === held.text) composer.showDraft('');
  }

  function render(read: Turn[] | null, fromCache = false) {
    if (!read) return;
    // A stored turn whose admission is still in flight is on its way, so it does not offer Send now.
    const turns = read.map(turn => isAdmittingRequest(state.machine, turn.request) ? {...turn, sending: true} : turn);
    state.lastTurns = turns;
    reconcileSentDraft(turns);
    if (fromCache) {
      page.history.dataset.conversation = state.conversation || '';
      ctx.views.view.update(state.conversation!, turns, typeof state.pages?.before === 'number', botNamesOf(state.knownBots), state.header.name, true, currentBotId(state.machine));
      return;
    }
    // The rail's state dot follows whether this conversation has a turn in flight.
    const runningNow = turns.some(turn => ['queued', 'admitted', 'canceling'].includes(turn.state as string));
    if (runningNow !== state.railRunning) { state.railRunning = runningNow; ctx.ops.renderRail(); }
    setTurnActive(runningNow);
    // The composer's Stop follows the turn that runs now; a queued provider wait uses calm secondary styling.
    const runningTurn = runningOf(turns) as (ReturnType<typeof runningOf> & {waiting?: string}) | null;
    const turnWaiting = Boolean(runningTurn && runningTurn.state === 'queued' && runningTurn.waiting === 'provider');
    composer.setAvailability({
      running: runningTurn ? runningTurn.state as RunningTurn : null,
      runningRun: runningTurn ? runningTurn.run : null,
      waiting: turnWaiting,
    });
    page.history.dataset.conversation = state.conversation || '';
    for (const turn of turns) {
      if (['retired', 'canceled'].includes(turn.state as string) && turn.outcome === 'incomplete'
          && uuid(turn.run) && !closing.has(turn.run)) {
        // A failed turn used to wait for a "Close failed turn" click and
        // said "close this turn before continuing"; early users did not
        // know what that meant (2026-09-18). The page closes it as soon
        // as it sees it, and the message says to send the text again.
        const run = turn.run;
        closing.add(run);
        const owner = state.conversation;
        ctx.transport.request('cancel', {run})
          .then(() => ctx.ops.readHistory(owner))
          .then(refreshed => { if (!state.machine.stopped && state.conversation === owner) render(refreshed); })
          .catch(exc => { closing.delete(run); showToast(exc.message, {tone: 'error', dedupeKey: 'chat-submission'}); });
      }
    }
    ctx.views.view.update(state.conversation!, turns, typeof state.pages?.before === 'number', botNamesOf(state.knownBots), state.header.name, false, currentBotId(state.machine));
    const last = turns[turns.length - 1];
    // The header's run strip and the status pills name the run that Stop ends, or the latest run.
    const latest = (runningTurn ?? last) as ChatTurn | undefined;
    document.dispatchEvent(new CustomEvent<RunStripDetail>(RUN_STRIP_EVENT, {
      detail: latest && uuid(latest.run) ? {
        run: latest.run!,
        state: latest.state === 'canceling' && latest.outcome === 'incomplete' ? 'canceling' : turnState(latest),
        started_at: latest.started_at,
        finished_at: latest.finished_at,
        calls: (latest.actions || []).filter(action => action.type === 'tool_call').length,
      } : null,
    }));
    // The status pills show what the running turn is reaching (browser, computer, connectors).
    document.dispatchEvent(new CustomEvent(ACTIVITY_EVENT, {
      detail: latest && running(latest) ? turnActivity(latest.actions) : [],
    }));
    const activeBot = currentBotId(state.machine);
    if (last && activeBot) {
      // A finished answer without the draft it replaced; a running or failed turn shows the text so far.
      const said = last.silent ? 'Nothing to report' : replyText(last as ChatTurn)
        || withoutSilentMarker(last as ChatTurn, (last.chunks as string[]).join(''));
      const line = (said.trim() || (last.text as string) || '')
        .replace(/\*\*|^#+ |\n#+ /g, ' ').replace(/\s+/g, ' ').trim().slice(0, 90);
      if (line && lastPreview.get(activeBot) !== line) {
        lastPreview.set(activeBot, line);
        storage.remember('preview.' + activeBot, line);
        ctx.ops.renderRail();
      }
    }
  }

  async function submitText(text: string, files: File[] = [], spoken = false): Promise<boolean> {
    if (state.machine.stopped || !state.conversation || !isBotAvailable(state.machine)) return false;
    const initialConversation = state.conversation;
    const initialDraft = storage.draft(initialConversation)?.text;
    const attempt = state.machine.epoch;
    await ctx.ops.templateSkillsReady();
    if (!isConversationEpochActive(state.machine, attempt, state.conversation, initialConversation)
        || !isBotAvailable(state.machine)) return false;
    state.lastSentAt = Date.now();
    page.clearFailure();
    closeRecap();
    // ADR 0141: each file goes to the edge's spool first; the message carries
    // only the records' identifiers. A retry with the same text keeps them.
    let attachments = state.retried;
    state.retried = undefined;
    if (files.length) {
      const sameFiles = state.pendingFiles.length === files.length
        && state.pendingFiles.every((file, index) => file === files[index]);
      if (state.pending && state.pending.text === text && state.pending.conversation === initialConversation && sameFiles) {
        attachments = state.pending.attachments;
      } else {
        state.dispatch({type: 'SUBMISSION_UPLOAD_START'});
        const uploaded = await uploadAttachments(ctx, files, attachments, attempt, initialConversation)
          .finally(() => {
            if (isEpochActive(state.machine, attempt)) state.dispatch({type: 'SUBMISSION_UPLOAD_END'});
          });
        if (!uploaded.ok || !isConversationEpochActive(state.machine, attempt, state.conversation, initialConversation)
            || !isBotAvailable(state.machine)) return false;
        attachments = uploaded.ids;
        state.pending = null;
        state.pendingFiles = [...files];
      }
    } else if (state.pendingFiles.length) {
      state.pendingFiles = [];
    }
    const hasFiles = files.length > 0 || (attachments?.length ?? 0) > 0;
    if (!state.pending || state.pending.text !== text || state.pending.conversation !== state.conversation) {
      const stored = storage.draft(state.conversation);
      const matchesDraft = stored && uuid(stored.request)
        && (stored.text === text
          || (state.conversation === initialConversation && initialDraft !== undefined && stored.text === initialDraft));
      const request = !hasFiles && matchesDraft ? stored.request! : crypto.randomUUID();
      const voiceStatus = collectVoiceStatus();
      state.pending = {
        conversation: state.conversation,
        request,
        text,
        ...(attachments?.length ? {attachments} : {}),
        ...(spoken ? {spoken: true as const} : {}),
        ...(voiceStatus ? {voice_status: voiceStatus} : {}),
      };
    }
    const submission = state.pending;
    const draftText = submission.conversation === initialConversation ? initialDraft : undefined;
    if (draftText !== undefined && storage.draft(submission.conversation)?.text === draftText) {
      if (!hasFiles) {
        storage.keepDraft(submission.conversation, {text: draftText, spoken, request: submission.request});
      } else if (storage.draft(submission.conversation)?.request) {
        storage.keepDraft(submission.conversation, {text: draftText, spoken});
      }
    }
    let optimisticApplied = false;
    const rollbackOptimistic = () => {
      if (!optimisticApplied || !isEpochActive(state.machine, attempt)) return;
      optimisticApplied = false;
      render(state.lastTurns.filter(turn => !(turn.request === submission.request && turn.sending)));
    };
    try {
      // Queue cancellation can precede closure of encrypted history.
      // Close only ended turns through the existing authenticated API.
      // If closure fails, retain the input and do not queue another turn.
      for (const turn of state.lastTurns) {
        if (['retired', 'canceled'].includes(turn.state as string) && turn.outcome === 'incomplete' && uuid(turn.run)) {
          await ctx.transport.request('cancel', {run: turn.run});
          if (!isEpochActive(state.machine, attempt)) return false;
        }
      }
      if (!files.length && !attachments?.length
          && state.lastTurns.some(turn => turn.state === 'admitted' && turn.outcome === 'incomplete')) {
        const steered = await ctx.transport.request<{steered: boolean; message?: string; sequence?: number}>('steer', {
          conversation: submission.conversation,
          request: submission.request,
          text: submission.text,
          ...(spoken ? {spoken: true as const} : {}),
        });
        if (steered.steered) storage.clearSentDraft(submission.conversation, submission.text, draftText);
        if (!isEpochActive(state.machine, attempt)) return false;
        if (steered.steered) {
          state.pending = null;
          state.pendingFiles = [];
          resumeSteeredReply(submission.conversation, steered.message, state.lastTurns as ChatTurn[], steered.sequence);
          const targetId = steered.message;
          let targetIdx = targetId ? state.lastTurns.findIndex(turn => turn.message === targetId) : -1;
          if (!targetId) {
            for (let i = state.lastTurns.length - 1; i >= 0; i--) {
              if (state.lastTurns[i].state === 'admitted' && state.lastTurns[i].outcome === 'incomplete') {
                targetIdx = i;
                break;
              }
            }
          }
          const seq = typeof steered.sequence === 'number' ? steered.sequence : undefined;
          if (targetIdx >= 0) {
            const optimistic = state.lastTurns.map((turn, index) => {
              if (index !== targetIdx) return turn;
              const prev = Array.isArray((turn as ChatTurn).steering) ? (turn as ChatTurn).steering! : [];
              const nextSeq = seq ?? prev.length;
              if (prev.some(item => item.sequence === nextSeq)) return turn;
              const entry = {sequence: nextSeq, text: submission.text, ...(spoken ? {spoken: true} : {})};
              return {...turn, steering: [...prev, entry]};
            });
            if (isEpochActive(state.machine, attempt)) render(optimistic);
          }
          void ctx.ops.readHistory(submission.conversation).then(turns => {
            if (isEpochActive(state.machine, attempt)) render(turns);
          }).catch(() => {});
          return true;
        }
      }
      if (!files.length && !attachments?.length) {
        const currentTurns = state.lastTurns;
        const lastCursor = currentTurns.reduce((max, t) => Math.max(max, Number(t.cursor) || 0), 0);
        const optimisticTurn: ChatTurn = {
          message: submission.request,
          request: submission.request,
          cursor: lastCursor + 1,
          text: submission.text,
          chunks: [],
          actions: [],
          state: 'queued',
          outcome: 'incomplete',
          sending: true,
          optimistic: true,
        };
        optimisticApplied = true;
        render([...currentTurns, optimisticTurn]);
      }
      if (!await ctx.transport.submit(submission, attempt, draftText)) { rollbackOptimistic(); return false; }
      optimisticApplied = false;
      if (!isEpochActive(state.machine, attempt)) return false;
      state.pending = null;
      state.pendingFiles = [];
      // An extension's page reads that had stopped after failures try once more.
      for (const entry of useSlot('page.read')) entry.hook?.({sent: true});
      void ctx.ops.refreshConversations(); // this conversation now leads the list
      // Submission is complete at the durable queue acknowledgement. A slow
      // history read must not keep the shared composer busy after a bot switch.
      // The captured page and epoch still exclude replies for an older chat.
      void ctx.ops.readHistory(submission.conversation).then(turns => {
        if (isEpochActive(state.machine, attempt)) render(turns);
      }).catch(() => {
        if (isEpochActive(state.machine, attempt)) status('Message saved. Reconnecting to history…');
      });
      return isEpochActive(state.machine, attempt);
    } catch (exc) {
      rollbackOptimistic();
      if (isEpochActive(state.machine, attempt) && (exc as ClientError).status === 404) {
        await ctx.ops.showBot();
        if (!isEpochActive(state.machine, attempt) || !isBotAvailable(state.machine)) return false;
      }
      if (isEpochActive(state.machine, attempt)) {
        failure((exc as Error).message + ' Send the same text again to retry this turn safely.');
      }
      return false;
    }
  }

  return {render, stopRunning, submitText};
}
