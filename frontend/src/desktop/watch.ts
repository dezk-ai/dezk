/* Desktop watch polling, auto-watch triggers, and take-control coordination. */
import {agentOf} from '../agent-directory';
import {post as clientPost, sleep} from '../client';
import {ACTIVITY_EVENT} from '../status-pills';
import {subscribeTurnActive, turnRecentlyActive} from '../turn-activity';
import {desktopPost, IDLE_DELAYS, type DesktopSessionContext} from './types';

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
  const working = () => ctx.runAgent ? ctx.runAgent.name : 'The agent';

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
    if (running) ctx.browserUsed = false;
    if (running && ctx.watchTimer !== null && !document.hidden && !ctx.pageHiding) {
      clearTimeout(ctx.watchTimer);
      ctx.watchTimer = null;
      void pollWatch();
    }
  });
  document.addEventListener(ACTIVITY_EVENT, event => {
    const detail = (event as CustomEvent).detail;
    if (ctx.browserUsed || !Array.isArray(detail) || !detail.includes('browser')) return;
    ctx.browserUsed = true;
    if (ctx.autoWatch && !ctx.watching && ctx.watchTimer !== null && !document.hidden && !ctx.pageHiding) {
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
    const quick = ctx.watching || !!ctx.activeRun || ctx.taking || ctx.desktopOpening
      || ctx.watchState === 'starting' || turnRecentlyActive();
    if (quick) { idleStep = 0; ctx.watchTimer = setTimeout(() => void pollWatch(), 3000); return; }
    ctx.watchTimer = setTimeout(() => void pollWatch(), IDLE_DELAYS[idleStep]);
    if (Date.now() - lastInput > 60_000) idleStep = Math.min(idleStep + 1, IDLE_DELAYS.length - 1);
  }

  function startWatch() {
    if (ctx.closing || ctx.socket || ctx.watching || !ctx.watchCsrf) return;
    const attempt = ++ctx.epoch;
    ctx.watching = true; ctx.boundCsrf = ctx.watchCsrf; ctx.clearFailure();
    if (watch) watch.hidden = true;
    ctx.updateControls({canWatch: false, canOpen: false});
    ctx.announce('Connecting to your computer screen…', 'connecting');
    // GUI sweep: the screen keeps whatever earlier turns left open; say so.
    ctx.note('Watching only. This is the agent’s computer as it is now, including windows earlier turns left open. Nothing you press reaches it until you take control.');
    frame.src = '/desktop/frame/';
    frame.hidden = false; placeholder.hidden = true;
    if (ctx.epoch !== attempt) return;
  }

  function hideWatch() {
    if (!ctx.watching) return;
    ctx.autoWatch = false;
    return ctx.stop(false, 'Watch ended');
  }

  async function pollWatch() {
    ctx.watchTimer = null;
    if (document.hidden) {
      // A hidden tab asks nothing; it asks again as soon as it is shown.
      ctx.watchParked = true; return;
    }
    if (ctx.closing || ctx.desktopOpening || ctx.socket && !ctx.watching || !available) {
      if (watch) watch.hidden = true; return schedule();
    }
    try {
      if (!ctx.watchCsrf) ctx.watchCsrf = (await ctx.authorize()).csrf;
      const current = await desktopPost('/desktop/api/watch', ctx.watchCsrf!);
      ctx.watchState = typeof current.state === 'string' ? current.state : '';
      ctx.activeRun = typeof current.run === 'string' ? current.run : null;
      const turnConversation = ctx.activeRun && typeof current.conversation === 'string' ? current.conversation : null;
      const key = turnConversation ? `${ctx.activeRun} ${turnConversation}` : ctx.activeRun;
      if (key !== ctx.runAgentFor) {
        ctx.runAgentFor = key; ctx.runAgent = null;
        if (turnConversation) void agentOf(turnConversation).then(agent => {
          if (ctx.runAgentFor !== key) return;
          ctx.runAgent = agent;
          // The name shows now, not one poll later.
          if (agent && ctx.watchTimer !== null && !document.hidden && !ctx.pageHiding) {
            clearTimeout(ctx.watchTimer);
            ctx.watchTimer = null;
            void pollWatch();
          }
        });
      }
      ctx.watchedMode = current.mode === 'interactive' || current.mode === 'automated' ? current.mode : null;
      if (current.generation !== null && current.generation !== ctx.watchedGeneration) {
        ctx.watchedGeneration = current.generation; ctx.autoWatch = true; // a new bot computer: show it
      }
      if (current.state === 'available' && ctx.autoWatch && (ctx.browserUsed || ctx.watchedMode === 'interactive') && !ctx.watching) {
        startWatch(); return schedule();
      }
      if (watch) watch.hidden = current.state !== 'available';
      const botAvailable = current.state !== 'idle';
      ctx.updateControls({
        botAvailable,
        canWatch: current.state === 'available' && !ctx.watching,
        canTake: botAvailable && !!ctx.activeRun && !ctx.taking,
        canUse: botAvailable && !ctx.activeRun && current.state !== 'starting' && !ctx.taking,
      });
      if (ctx.watching && !ctx.taking && current.state !== 'idle') {
        ctx.announce(ctx.watchedMode === 'interactive' ? 'Your other browser controls the computer' :
          ctx.activeRun ? 'Agent is working; the screen may stay still' :
          'Agent has finished; you can use the computer', 'watching');
        // The note under the status follows it, so the two never disagree (GUI sweep).
        if (ctx.watchedMode !== 'interactive')
          ctx.note(ctx.activeRun ? `Watching only. ${working()} is working on this computer. Take control stops its turn; you can hide the view without stopping its work.`
            : 'Watching only. The agent has finished; choose Use computer to take over, or hide the view.');
      }
      if (current.state === 'available' && ctx.watchedMode !== 'interactive' && !ctx.watching && !ctx.socket && !ctx.closing && !ctx.taking && !ctx.desktopOpening) {
        // The status agrees with the note: a running computer never reads "Computer off" (screenshot review, 2026-10-13).
        ctx.announce('Computer on');
        ctx.note(ctx.activeRun && ctx.runAgent && !ctx.runAgent.current()
          ? `${ctx.runAgent.name} is working on this computer. Take control stops its turn.`
          : 'The computer is on. Its screen opens here when the agent uses its browser.');
      }
      if (current.state === 'idle' && !ctx.socket && !ctx.closing) {
        ctx.announce('No desktop connected here', 'off');
        ctx.note('');
      }
    } catch (_) {
      ctx.watchCsrf = null; if (watch) watch.hidden = true;
      ctx.updateControls({canWatch: false, canTake: false, canUse: false});
    }
    schedule();
  }

  async function useComputer() {
    if (ctx.activeRun) return takeControl();
    ctx.autoWatch = false;
    if (ctx.watching) await ctx.stop(false, 'Watch ended');
    if (!ctx.closing) await ctx.openDesktop(true);
  }

  async function takeShared() {
    // The gateway names the run; Take control cancels it and the server returns this view's input.
    if (!ctx.sharedRun || ctx.taking || ctx.closing) return;
    const run = ctx.sharedRun;
    ctx.taking = true;
    ctx.updateControls({canTake: false});
    ctx.announce('Taking control…');
    try {
      const token = ctx.watchCsrf || (ctx.watchCsrf = (await ctx.authorize()).csrf);
      const result = await clientPost<{state: string}>('/desktop/api/take-control', token, {body: {run}});
      if (result.state === 'absent') ctx.note('That agent turn changed. Check the current computer status and try again.');
    } catch (_) {
      ctx.note('Take control could not be confirmed. The agent may still have control; try again.');
    } finally {
      ctx.taking = false;
      if (ctx.sharedRun === run) ctx.updateControls({canTake: true});
    }
  }

  function confirmed(run: string) {
    // Take control under one agent silently stopped another agent's turn. That needs a second choice.
    if (!ctx.runAgent || ctx.runAgent.current() || !ctx.runAgentFor?.startsWith(run)) return true;
    if (ctx.armedRun === run && Date.now() < ctx.armedUntil) { ctx.armedRun = null; return true; }
    ctx.armedRun = run; ctx.armedUntil = Date.now() + 15_000;
    ctx.note(`Take control stops the turn of ${ctx.runAgent.name}, a different agent. Choose Take control again within 15 seconds to stop it.`);
    return false;
  }

  async function takeControl() {
    if (!ctx.activeRun || ctx.taking || ctx.closing || !ctx.watchCsrf) return;
    if (!confirmed(ctx.activeRun)) return;
    const run = ctx.activeRun, token = ctx.watchCsrf;
    ctx.taking = true;
    ctx.updateControls({canTake: false, canUse: false});
    ctx.announce('Taking control…');
    ctx.note('Waiting for the agent and its computer access to stop safely.');
    try {
      while (!ctx.pageHiding) {
        const result = await clientPost<{state: string}>('/desktop/api/take-control', token, {body: {run}});
        if (result.state === 'absent') {
          ctx.note('That agent turn changed. Check the current computer status and try again.');
          return;
        }
        if (result.state === 'ready') {
          ctx.autoWatch = false;
          if (ctx.watching) await ctx.stop(false, 'Watch ended');
          while (ctx.closing && !ctx.pageHiding) await sleep(50);
          if (!ctx.closing && !ctx.pageHiding) await ctx.openDesktop(true);
          return;
        }
        if (result.state !== 'pending') throw new Error('Invalid Take control status');
        await sleep(500);
      }
    } catch (_) {
      ctx.note('Take control could not be confirmed. The agent may still have control; try again.');
    } finally {
      ctx.taking = false;
      if (ctx.activeRun === run && !ctx.desktopOpening)
        ctx.updateControls({canTake: ctx.desktopState.botAvailable});
    }
  }

  watch?.addEventListener('click', startWatch);
  return {startWatch, hideWatch, useComputer, takeShared, takeControl, pollWatch};
}
