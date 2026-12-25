/* Desktop watch polling, auto-watch triggers, and take-control coordination. */
import {agentOf, type AgentOf} from '../agent-directory';
import {post as clientPost, sleep} from '../client';
import {ACTIVITY_EVENT} from '../status-pills';
import {subscribeTurnActive, turnRecentlyActive} from '../turn-activity';
import type {DesktopSessionContext} from './context';
import {currentEpoch, currentSharedRun, isClosing, isOpening, isTaking, isWatching} from './machine';
import {desktopPost, IDLE_DELAYS} from './types';

export type WatchController = {
  startWatch: () => void;
  hideWatch: () => Promise<void> | undefined;
  useComputer: () => Promise<void>;
  takeShared: () => Promise<void>;
  takeControl: () => Promise<void>;
  pollWatch: () => Promise<void>;
};

export function createWatchController(ctx: DesktopSessionContext): WatchController {
  const {frame, placeholder, available} = ctx.page;
  const watch = ctx.page.watch || null;
  let runAgent: AgentOf | null = null;
  const working = () => runAgent ? runAgent.name : 'The agent';

  // The idle check backs off to 1, 2 and 4 minutes while the tab sits
  // untouched, like the chat's active-conversation check. Using the
  // tab asks again at once when the check had backed off.
  let idleStep = 0, lastInput = Date.now();
  const touched = () => {
    lastInput = Date.now();
    if (idleStep === 0) return;
    idleStep = 0;
    if (ctx.watchTimer !== null && !document.hidden && !ctx.pageHiding) {
      clearTimeout(ctx.watchTimer);
      ctx.watchTimer = null;
      void pollWatch();
    }
  };
  window.addEventListener('keydown', touched, {passive: true});
  window.addEventListener('pointerdown', touched, {passive: true});
  window.addEventListener('focus', touched);

  // A turn starting asks for the bot's screen at once instead of after a slow idle wait.
  subscribeTurnActive(running => {
    if (running) ctx.dispatch({type: 'WATCH_SET_BROWSER_USED', value: false});
    if (running && ctx.watchTimer !== null && !document.hidden && !ctx.pageHiding) {
      clearTimeout(ctx.watchTimer);
      ctx.watchTimer = null;
      void pollWatch();
    }
  });
  document.addEventListener(ACTIVITY_EVENT, event => {
    const detail = (event as CustomEvent).detail;
    if (ctx.machine.watch.browserUsed || !Array.isArray(detail) || !detail.includes('browser')) return;
    ctx.dispatch({type: 'WATCH_SET_BROWSER_USED', value: true});
    if (ctx.machine.watch.autoWatch && !isWatching(ctx.machine) && ctx.watchTimer !== null && !document.hidden && !ctx.pageHiding) {
      clearTimeout(ctx.watchTimer);
      ctx.watchTimer = null;
      void pollWatch();
    }
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && ctx.watchParked && !ctx.pageHiding && ctx.watchTimer === null) {
      ctx.watchParked = false;
      void pollWatch();
    }
  });

  function schedule() {
    if (ctx.pageHiding) return;
    // Every 3 s while the screen matters (a turn runs, the screen is shown or starting) (GUI sweep),
    // else every 15 s, backing off while the tab is untouched.
    const quick = isWatching(ctx.machine) || !!ctx.machine.watch.activeRun || isTaking(ctx.machine) || isOpening(ctx.machine)
      || ctx.machine.watch.watchState === 'starting' || turnRecentlyActive();
    if (quick) { idleStep = 0; ctx.watchTimer = setTimeout(() => void pollWatch(), 3000); return; }
    ctx.watchTimer = setTimeout(() => void pollWatch(), IDLE_DELAYS[idleStep]);
    if (Date.now() - lastInput > 60_000) idleStep = Math.min(idleStep + 1, IDLE_DELAYS.length - 1);
  }

  function startWatch() {
    if (isClosing(ctx.machine) || ctx.socket || isWatching(ctx.machine) || !ctx.machine.watch.watchCsrf) return;
    ctx.dispatch({type: 'WATCH_START'});
    const attempt = currentEpoch(ctx.machine);
    if (watch) watch.hidden = true;
    frame.src = '/desktop/frame/';
    frame.hidden = false; placeholder.hidden = true;
    if (currentEpoch(ctx.machine) !== attempt) return;
  }

  function hideWatch() {
    if (!isWatching(ctx.machine)) return;
    ctx.dispatch({type: 'WATCH_SET_AUTO', value: false});
    return ctx.stop(false, 'Watch ended');
  }

  async function pollWatch() {
    ctx.watchTimer = null;
    if (document.hidden) {
      // A hidden tab asks nothing; it asks again as soon as it is shown.
      ctx.watchParked = true; return;
    }
    if (isClosing(ctx.machine) || isOpening(ctx.machine) || ctx.socket && !isWatching(ctx.machine) || !available) {
      if (watch) watch.hidden = true; return schedule();
    }
    try {
      let token = ctx.machine.watch.watchCsrf;
      if (!token) {
        token = (await ctx.authorize()).csrf;
        ctx.dispatch({type: 'WATCH_SET_CSRF', csrf: token});
      }
      const current = await desktopPost('/desktop/api/watch', token);
      const watchState = typeof current.state === 'string' ? current.state : '';
      const activeRun = typeof current.run === 'string' ? current.run : null;
      const turnConversation = activeRun && typeof current.conversation === 'string' ? current.conversation : null;
      const key = turnConversation ? `${activeRun} ${turnConversation}` : activeRun;
      if (key !== ctx.machine.watch.runAgentFor) {
        runAgent = null;
        ctx.dispatch({type: 'WATCH_SET_AGENT', key, name: null, current: true});
        if (turnConversation) void agentOf(turnConversation).then(agent => {
          if (ctx.machine.watch.runAgentFor !== key) return;
          runAgent = agent;
          ctx.dispatch({type: 'WATCH_SET_AGENT', key, name: agent?.name ?? null, current: agent ? agent.current() : true});
          // The name shows now, not one poll later.
          if (agent && ctx.watchTimer !== null && !document.hidden && !ctx.pageHiding) {
            clearTimeout(ctx.watchTimer);
            ctx.watchTimer = null;
            void pollWatch();
          }
        });
      }
      const watchedMode = current.mode === 'interactive' || current.mode === 'automated' ? current.mode : null;
      const nextGen = current.generation !== null && current.generation !== ctx.machine.watch.watchedGeneration;
      const autoWatch = nextGen ? true : ctx.machine.watch.autoWatch;
      if (watchState === 'available' && autoWatch && (ctx.machine.watch.browserUsed || watchedMode === 'interactive') && !isWatching(ctx.machine)) {
        ctx.dispatch({type: 'WATCH_POLLED', watchState, activeRun, mode: watchedMode, generation: current.generation});
        startWatch(); return schedule();
      }
      if (watch) watch.hidden = watchState !== 'available';
      let status: string | undefined;
      let note: string | undefined;
      let phase: 'off' | 'watching' | undefined;
      if (isWatching(ctx.machine) && !isTaking(ctx.machine) && watchState !== 'idle') {
        status = watchedMode === 'interactive' ? 'Your other browser controls the computer' :
          activeRun ? 'Agent is working; the screen may stay still' :
          'Agent has finished; you can use the computer';
        phase = 'watching';
        // The note under the status follows it, so the two never disagree (GUI sweep).
        if (watchedMode !== 'interactive') {
          note = activeRun
            ? `Watching only. ${working()} is working on this computer. Take control stops its turn; you can hide the view without stopping its work.`
            : 'Watching only. The agent has finished; choose Use computer to take over, or hide the view.';
        }
      } else if (watchState === 'available' && watchedMode !== 'interactive' && !isWatching(ctx.machine) && !ctx.socket && !isClosing(ctx.machine) && !isTaking(ctx.machine) && !isOpening(ctx.machine)) {
        // The status agrees with the note: a running computer never reads "Computer off" (screenshot review, 2026-10-13).
        status = 'Computer on';
        note = activeRun && runAgent && !runAgent.current()
          ? `${runAgent.name} is working on this computer. Take control stops its turn.`
          : 'The computer is on. Its screen opens here when the agent uses its browser.';
      } else if (watchState === 'idle' && !ctx.socket && !isClosing(ctx.machine)) {
        status = 'No desktop connected here';
        phase = 'off';
        note = '';
      }
      ctx.dispatch({
        type: 'WATCH_POLLED',
        watchState,
        activeRun,
        mode: watchedMode,
        generation: current.generation,
        status,
        note,
        phase,
      });
    } catch (_) {
      if (watch) watch.hidden = true;
      ctx.dispatch({type: 'WATCH_POLL_FAILED'});
    }
    schedule();
  }

  async function useComputer() {
    if (ctx.machine.watch.activeRun) return takeControl();
    ctx.dispatch({type: 'WATCH_SET_AUTO', value: false});
    if (isWatching(ctx.machine)) await ctx.stop(false, 'Watch ended');
    if (!isClosing(ctx.machine)) await ctx.openDesktop(true);
  }

  async function takeShared() {
    // The gateway names the run; Take control cancels it and the server returns this view's input.
    const run = currentSharedRun(ctx.machine);
    if (!run || isTaking(ctx.machine) || isClosing(ctx.machine)) return;
    ctx.dispatch({type: 'TAKE_START', run, status: 'Taking control…'});
    try {
      let token = ctx.machine.watch.watchCsrf;
      if (!token) {
        token = (await ctx.authorize()).csrf;
        ctx.dispatch({type: 'WATCH_SET_CSRF', csrf: token});
      }
      const result = await clientPost<{state: string}>('/desktop/api/take-control', token, {body: {run}});
      if (result.state === 'absent') ctx.note('That agent turn changed. Check the current computer status and try again.');
    } catch (_) {
      ctx.note('Take control could not be confirmed. The agent may still have control; try again.');
    } finally {
      ctx.dispatch({type: 'TAKE_END', run});
    }
  }

  function confirmed(run: string) {
    // Take control under one agent silently stopped another agent's turn. That needs a second choice.
    if (!runAgent || runAgent.current() || !ctx.machine.watch.runAgentFor?.startsWith(run)) return true;
    const take = ctx.machine.takeControl;
    if (take.kind === 'armed' && take.run === run && Date.now() < take.until) return true;
    ctx.dispatch({
      type: 'TAKE_ARM',
      run,
      until: Date.now() + 15_000,
      note: `Take control stops the turn of ${runAgent.name}, a different agent. Choose Take control again within 15 seconds to stop it.`,
    });
    return false;
  }

  async function takeControl() {
    const run = ctx.machine.watch.activeRun, token = ctx.machine.watch.watchCsrf;
    if (!run || isTaking(ctx.machine) || isClosing(ctx.machine) || !token) return;
    if (!confirmed(run)) return;
    ctx.dispatch({
      type: 'TAKE_START',
      run,
      status: 'Taking control…',
      note: 'Waiting for the agent and its computer access to stop safely.',
    });
    try {
      while (!ctx.pageHiding) {
        const result = await clientPost<{state: string}>('/desktop/api/take-control', token, {body: {run}});
        if (result.state === 'absent') {
          ctx.note('That agent turn changed. Check the current computer status and try again.');
          return;
        }
        if (result.state === 'ready') {
          ctx.dispatch({type: 'WATCH_SET_AUTO', value: false});
          if (isWatching(ctx.machine)) await ctx.stop(false, 'Watch ended');
          while (isClosing(ctx.machine) && !ctx.pageHiding) await sleep(50);
          if (!isClosing(ctx.machine) && !ctx.pageHiding) await ctx.openDesktop(true);
          return;
        }
        if (result.state !== 'pending') throw new Error('Invalid Take control status');
        await sleep(500);
      }
    } catch (_) {
      ctx.note('Take control could not be confirmed. The agent may still have control; try again.');
    } finally {
      ctx.dispatch({type: 'TAKE_END', run});
    }
  }

  watch?.addEventListener('click', startWatch);
  return {startWatch, hideWatch, useComputer, takeShared, takeControl, pollWatch};
}
