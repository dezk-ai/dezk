/* Slash command handlers and conversation title, search, and past-conversation registrations. */
import {CommandRefused, done, setCommandHandler} from '../chat-commands';
import {sleep, type ClientError} from '../client';
import {addLocalNotice} from '../command-notices';
import {startComputer} from '../computer-state';
import {SearchRefused, setResultOpener, setSearcher, type SearchResult} from '../conversation-search';
import {renameConversation, setConversationTitle, setRenamer, TitleRefused} from '../conversation-title';
import {runningOf} from '../history';
import {openBeside} from '../panes';
import {PAST_EVENT, setPastLister, setPastRenamer, setReopener, type PastConversation} from '../past-conversations';
import {RUN_STOP_EVENT} from '../run-strip';
import {CONTINUE_TEXT} from '../text';
import {failed, paused, type ChatTurn} from '../turn';
import {appendNote, NOTES_OFF, NotesError, notesStartFailure} from '../workspace-notes';
import {currentBotId, isBotAvailable, isEpochActive, isStoppingRun} from './machine';
import {roomOpen, uuid, type ChatContext} from './types';

const nextFrame = () => Promise.race([new Promise<void>(resolve => requestAnimationFrame(() => resolve())), sleep(50)]);

function registerHistoryIntegrations(ctx: ChatContext, usable: () => boolean): void {
  const {page, state, composer} = ctx;

  // ADR 0202 amendment of 2026-10-21: the header's Rename control and /rename call this one action.
  setRenamer(async title => {
    const owner = state.conversation;
    if (!usable() || !owner) throw new TitleRefused('Open a conversation first.');
    let result: {title?: unknown; renamed?: unknown};
    try { result = await ctx.transport.request('rename', {conversation: owner, title}); }
    catch (exc) {
      if ((exc as ClientError).status === 404) {
        throw new TitleRefused('This conversation could not be renamed. Reload the page and try again.');
      }
      throw exc;
    }
    if (!result || typeof result.title !== 'string') throw new Error('The title could not be confirmed.');
    const saved = {conversation: owner, title: result.title, renamed: result.renamed === true};
    if (state.recent) {
      state.recent = state.recent.map(item => item.conversation === owner
        ? {...item, title: saved.title, renamed: saved.renamed} : item);
    }
    if (owner === state.conversation) setConversationTitle(saved);
    ctx.ops.renderRail();
    return saved;
  });

  // An agent's past conversations, and reopening one as its current conversation.
  setPastLister(async (bot, before) => {
    const response = await ctx.transport.request<{conversations?: PastConversation[]; next_before?: unknown} | null>(
      'past_conversations',
      before === null ? {bot} : {bot, before},
    );
    return {
      conversations: Array.isArray(response?.conversations)
        ? response.conversations.filter(item => uuid(item?.conversation)) : [],
      next_before: typeof response?.next_before === 'number' ? response.next_before : null,
    };
  });

  setReopener(async (bot, target) => {
    if (state.machine.stopped) return;
    await ctx.transport.request('reopen_conversation', {conversation: target});
    if (uuid(target)) ctx.cache.setBotConversation(bot, target);
    if (bot === currentBotId(state.machine)) { await ctx.ops.openWithRetry(target, () => !state.machine.stopped); ctx.ops.renderRail(); }
    else await ctx.ops.selectBot(bot);
  });

  setPastRenamer(async (target, title) => {
    let result: {title?: unknown; renamed?: unknown};
    try { result = await ctx.transport.request('rename', {conversation: target, title}); }
    catch (exc) {
      if ((exc as ClientError).status === 404) {
        throw new TitleRefused('This conversation could not be renamed. Reload the page and try again.');
      }
      throw exc;
    }
    if (!result || typeof result.title !== 'string') throw new Error('The title could not be confirmed.');
    return {title: result.title, renamed: result.renamed === true};
  });

  // ADR 0204: the rail's search box and /search call this one action.
  setSearcher(async (query, cursor) => {
    if (state.machine.stopped) throw new SearchRefused('Search is not available here.');
    let found: {results?: unknown; cursor?: unknown};
    try { found = await ctx.transport.request('conversation_search', cursor ? {query, cursor} : {query}); }
    catch (exc) {
      if ((exc as ClientError).status === 404) {
        throw new SearchRefused(cursor
          ? 'Your conversations changed since this search. Search again.'
          : 'The search did not work. Reload the page and try again.');
      }
      throw exc;
    }
    const results = Array.isArray(found?.results)
      ? (found.results as SearchResult[]).filter(item => uuid(item?.conversation)) : [];
    return {results, cursor: typeof found?.cursor === 'string' ? found.cursor : null};
  });

  // ADR 0204: a result opens its conversation as the bot list does, then shows the matching turn.
  let cancelSearchSettle: (() => void) | null = null;
  const settleSearchHit = (message: string, owner: string | null, initial: HTMLElement) => {
    cancelSearchSettle?.();
    let marked: HTMLElement | null = initial;
    let clearTimer = setTimeout(() => initial.classList.remove('search-hit'), 6000);
    // Re-apply highlight and focus if a large ResizeObserver jump briefly unmounts and remounts the turn.
    const mark = () => {
      const el = page.history.querySelector<HTMLElement>(`article.chat-turn[data-message="${message}"]`);
      if (!el || el === marked) return;
      clearTimeout(clearTimer);
      marked = el;
      el.tabIndex = -1;
      el.classList.add('search-hit');
      if (!document.activeElement || document.activeElement === document.body || !document.activeElement.isConnected) {
        el.focus({preventScroll: true});
      }
      clearTimer = setTimeout(() => el.classList.remove('search-hit'), 6000);
    };
    // On iOS/touch WebKit, @tanstack/react-virtual defers ResizeObserver scroll adjustments until
    // scrolling goes idle (~150ms), which can push the hit off-screen after unmeasured rows resize.
    const scroller = page.history.querySelector<HTMLElement>('.history-scroll') ?? page.history;
    const controller = new AbortController();
    let stopped = false;
    const stop = () => { stopped = true; controller.abort(); };
    cancelSearchSettle = stop;
    const opts = {passive: true, signal: controller.signal};
    for (const event of ['wheel', 'touchstart', 'pointerdown', 'keydown']) scroller.addEventListener(event, stop, opts);
    const active = () => !stopped && !state.machine.stopped && owner === state.conversation;
    void (async () => {
      try {
        let lastHeight = scroller.scrollHeight;
        let lastTop = scroller.scrollTop;
        let quiet = 0;
        const deadline = Date.now() + 1200;
        while (active() && Date.now() < deadline) {
          await nextFrame();
          if (!active()) return;
          mark();
          if (scroller.scrollHeight !== lastHeight || scroller.scrollTop !== lastTop) {
            ctx.views.view.reveal(message);
            lastHeight = scroller.scrollHeight;
            lastTop = scroller.scrollTop;
            quiet = 0;
          } else if (++quiet >= 2) {
            await sleep(200);
            if (!active()) return;
            mark();
            if (scroller.scrollHeight === lastHeight && scroller.scrollTop === lastTop) return;
            ctx.views.view.reveal(message);
            lastHeight = scroller.scrollHeight;
            lastTop = scroller.scrollTop;
            quiet = 0;
          }
        }
      } finally {
        controller.abort();
        if (cancelSearchSettle === stop) cancelSearchSettle = null;
      }
    })();
  };

  setResultOpener(async result => {
    cancelSearchSettle?.();
    cancelSearchSettle = null;
    if (state.machine.stopped) return;
    if (result.conversation !== state.conversation || roomOpen()) {
      const button = result.bot ? document.querySelector<HTMLButtonElement>(`#bot-list .bot-item[data-bot="${result.bot}"]`) : null;
      if (button && !button.disabled) button.click();
      else if (result.bot && state.knownBots.some(item => item.id === result.bot)) await ctx.ops.selectBot(result.bot);
      else await ctx.ops.openWithRetry(result.conversation, () => !state.machine.stopped);
      for (let tries = 0; tries < 100 && !state.machine.stopped && (state.conversation !== result.conversation || !state.pages); tries++) {
        await sleep(100);
      }
      if (state.conversation !== result.conversation) {
        throw new SearchRefused('This conversation is no longer available. Search again.');
      }
    }
    if (document.getElementById('navigation-rail')?.closest('dialog[open]')) document.getElementById('close-navigation')?.click();
    if (!result.message) { composer.focus(); return; }
    const owner = state.conversation;
    for (let tries = 0; tries < 80 && !state.machine.stopped && owner === state.conversation; tries++) {
      const turn = page.history.querySelector<HTMLElement>(`article.chat-turn[data-message="${result.message}"]`);
      if (turn) {
        turn.tabIndex = -1;
        turn.classList.add('search-hit');
        ctx.views.view.reveal(result.message);
        turn.focus({preventScroll: true});
        settleSearchHit(result.message, owner, turn);
        return;
      }
      const active = state.pages;
      const oldest = active?.turns[0]?.cursor;
      if (active && active.before !== null && typeof result.turn === 'number' && typeof oldest === 'number' && result.turn < oldest) {
        await active.older();
        if (!state.machine.stopped && owner === state.conversation && active === state.pages) ctx.ops.render(active.turns);
        await nextFrame();
      } else if (ctx.views.view.reveal(result.message)) {
        await nextFrame();
      } else {
        await sleep(100);
      }
    }
    if (owner === state.conversation) throw new SearchRefused('The conversation is open, but the matching message could not be shown.');
  });
}

function registerNotesAndLearningCommands(ctx: ChatContext, usable: () => boolean): void {
  const {state, composer, computerStart} = ctx;

  const notesOff = () => new CommandRefused(NOTES_OFF, {
    label: 'Start computer',
    run: async () => {
      try { await startComputer(); }
      catch (exc) { throw new CommandRefused((await notesStartFailure(exc)).message); }
      return 'Starting your computer. Send the note again when it is on.';
    },
  });

  // ADR 0202 amendment of 2026-10-22: /remember adds one dated line to the notes
  // through the Files edge, with no model turn; /memory opens the notes beside the chat.
  // The /memory command and the Open notes control of a saved note's row.
  const openNotes = async () => {
    const bot = currentBotId(state.machine);
    if (state.machine.stopped || !bot || roomOpen()) throw new CommandRefused('Open a conversation with your agent first.');
    if (!await computerStart.awake()) throw notesOff();
    openBeside({kind: 'notes', bot});
    return 'The notes of this agent are open.';
  };

  setCommandHandler('remember', async text => {
    const bot = currentBotId(state.machine);
    const owner = state.conversation;
    if (state.machine.stopped || !bot || !owner || roomOpen()) throw new CommandRefused('Open a conversation with your agent first.');
    const shared = /^shared(?:\s|$)/.test(text);
    const note = shared ? text.slice(6).trim() : text;
    if (!note) throw new CommandRefused('Type /remember shared and what all your agents should remember.');
    // Owner request 2026-10-23: a computer that is starting, or off, is started and awaited first.
    if (!await computerStart.awake()) throw notesOff();
    try { await appendNote(shared ? 'shared' : 'bot', bot, note); }
    catch (error) {
      if (error instanceof NotesError && error.reason === 'off') throw notesOff();
      throw new CommandRefused(error instanceof NotesError ? error.message
        : 'The note was not confirmed. Type /memory to check the notes before you try again.');
    }
    // Owner request 2026-10-23: the saved note also shows in the conversation, where it was typed.
    // The row is this tab's own; it is not a message and the bot does not read it.
    const turns = owner === state.conversation ? state.lastTurns : [];
    addLocalNotice({
      conversation: owner,
      after: turns.length ? turns[turns.length - 1].message : null,
      tone: 'success',
      title: shared ? 'Saved to the shared notes' : "Saved to this agent's notes",
      quote: note,
      action: {label: 'Open notes', run: openNotes},
    });
    return done(shared ? 'Saved to the shared notes of your agents.' : "Saved to this agent's notes.");
  });

  setCommandHandler('memory', openNotes);

  // ADR 0202 /learn: one ordinary turn of the member's with host-composed text. The bot
  // can only draft; the card under its reply is where the member saves or cancels.
  setCommandHandler('learn', async topic => {
    if (!usable()) throw new CommandRefused('Open a conversation with your agent first.');
    if (topic.length > 200) throw new CommandRefused('Keep the /learn topic to 200 characters or fewer.');
    if (/[\u0000-\u001f\u007f]/.test(topic)) throw new CommandRefused('Write the /learn topic on one line.');
    const owner = state.conversation!;
    try { await ctx.transport.request('learn', {conversation: owner, request: crypto.randomUUID(), topic}); }
    catch { throw new CommandRefused('The agent could not be asked for a draft. Try again in a moment.'); }
    return done('Asked the agent to draft a skill. The draft shows under its reply, and nothing is saved until you choose Save.');
  });

  setCommandHandler('routine', () => {
    if (!ctx.views.routinesView || !usable()) throw new CommandRefused('Routines are not available here.');
    // The "Add a routine" control: it starts the request in the composer.
    composer.setDraft('Every weekday at 9:00, wake up and ');
    composer.focus();
    return 'Finish the routine request and send it.';
  });
}

export function registerChatCommands(ctx: ChatContext): void {
  const {page, state, composer} = ctx;

  // ADR 0202: the commands whose controls this controller owns. Each calls the
  // function its control calls; the chat edge checks every request as before.
  const usable = () => !state.machine.stopped && !!state.conversation && isBotAvailable(state.machine) && !roomOpen();

  setCommandHandler('stop', () => {
    const turn = runningOf(state.lastTurns);
    if (!usable() || !turn) {
      throw new CommandRefused('Nothing is running in this conversation.');
    }
    if (turn.state === 'canceling' || isStoppingRun(state.machine, turn.run)) {
      throw new CommandRefused('The reply is already stopping.');
    }
    document.dispatchEvent(new CustomEvent(RUN_STOP_EVENT));
    return 'Stopping the reply.';
  });

  setCommandHandler('retry', async () => {
    const last = state.lastTurns[state.lastTurns.length - 1] as ChatTurn | undefined;
    if (!usable() || !last) throw new CommandRefused('There is no message to retry.');
    // The same text the turn's Continue or Retry control sends, through the same unparsed path.
    const text = paused(last) ? CONTINUE_TEXT : failed(last) && last.text ? last.text : '';
    if (!text) throw new CommandRefused('Retry works after a reply fails or stops.');
    const attachments = paused(last) ? undefined : (last.attachments || []).flatMap(item => item.id || []);
    if (attachments?.length) state.retried = attachments;
    const sent = await composer.submit(text, attachments?.length ? {hasServerAttachments: true} : undefined);
    if (!sent) {
      state.retried = undefined;
      throw new CommandRefused('The message was not sent again. Try again in a moment.');
    }
    return paused(last) ? 'Continuing the reply.' : 'The last message was sent again.';
  });

  setCommandHandler('skills', async argument => {
    if (state.machine.stopped || !page.openSkills) throw new CommandRefused('Skills are not available here.');
    const [word = '', ...rest] = argument.trim().split(/\s+/);
    const text = rest.join(' ');
    if (!word) {
      page.openSkills();
      return 'Skills are open.';
    }
    if (word === 'search') {
      const found = await ctx.ops.catalogSkills(text);
      if (!found.length) {
        return text ? `No Platform or Company skill matches ${text}.` : 'Skills Hub has no Platform or Company skills.';
      }
      return `${found.length === 20 ? 'First 20 matches' : found.length + (found.length === 1 ? ' match' : ' matches')}: `
        + found.map(skill => `${skill.name} (${skill.scope})`).join(', ') + '. Add one with /skills add and its name.';
    }
    if (word !== 'add' && word !== 'remove') {
      throw new CommandRefused('Use /skills, /skills search text, /skills add name, or /skills remove name.');
    }
    if (!text) throw new CommandRefused(`Name the skill: /skills ${word} name.`);
    const bot = currentBotId(state.machine);
    const attempt = state.machine.epoch;
    if (!bot || !state.knownBots.some(item => item.id === bot && !item.shared)) {
      throw new CommandRefused('You can change the skills of your own agents only.');
    }
    if (word === 'remove') {
      await ctx.transport.request('bot_skill_catalog_remove', {bot, name: text});
      if (isEpochActive(state.machine, attempt)) void ctx.ops.refreshSkills(attempt);
      return done(`Removed ${text} from this agent.`);
    }
    const {skill, refused} = await ctx.ops.selectCatalogSkill(bot, text);
    if (!skill) throw new CommandRefused(`No Platform or Company skill is called ${text}. Find one with /skills search.`);
    if (refused) throw new CommandRefused(refused);
    if (isEpochActive(state.machine, attempt)) void ctx.ops.refreshSkills(attempt);
    return done(`Added ${skill.name} to this agent.`);
  });

  setCommandHandler('agent', async name => {
    const wanted = name.toLocaleLowerCase();
    const found = state.knownBots.filter(bot => (bot.name || '').trim().toLocaleLowerCase() === wanted);
    if (state.machine.stopped || found.length === 0) {
      throw new CommandRefused(`You have no agent called ${name}. Type /agent and the name of one of your agents.`);
    }
    if (found.length > 1) {
      throw new CommandRefused(`More than one of your agents is called ${name}. Choose it in the list of agents.`);
    }
    const bot = found[0];
    if (bot.suspended) throw new CommandRefused(`${bot.name} is suspended.`);
    // The rail's own button, so an open room or drawer closes as it does for a click.
    const button = document.querySelector<HTMLButtonElement>(`#bot-list .bot-item[data-bot="${bot.id}"]`);
    if (button && !button.disabled) button.click(); else await ctx.ops.selectBot(bot.id);
    return `Switched to ${bot.name}.`;
  });

  setCommandHandler('link', async () => {
    if (!usable()) throw new CommandRefused('Open a conversation first.');
    // The same address the page keeps in its conversation link (app.tsx conversationLink).
    const link = location.origin + '/#conversation=' + state.conversation;
    try { await navigator.clipboard.writeText(link); }
    catch { throw new CommandRefused('The link could not be copied. Your browser did not allow it.'); }
    return done('The link to this conversation is copied.');
  });

  // /resume opens the list that the agent's ⋯ menu opens.
  setCommandHandler('resume', () => {
    const bot = state.knownBots.find(item => item.id === currentBotId(state.machine));
    if (state.machine.stopped || !bot || roomOpen()) throw new CommandRefused('Open a conversation with your agent first.');
    if (bot.kind || bot.suspended) throw new CommandRefused(`${bot.name} has no past conversations to reopen.`);
    window.dispatchEvent(new CustomEvent(PAST_EVENT, {detail: {bot: bot.id, name: bot.name}}));
    return done('');
  });

  // ADR 0202 amendment of 2026-12-28 (Proposed): the line that shows by itself after an absence.
  setCommandHandler('recap', () => {
    if (!usable()) throw new CommandRefused('Open a conversation with your agent first.');
    ctx.ops.showRecap();
    return done('');
  });

  setCommandHandler('rename', async title => {
    if (!usable()) throw new CommandRefused('Open a conversation first.');
    try {
      const result = await renameConversation(title);
      return done(`Conversation renamed to ${result.title}.`);
    } catch (exc) {
      throw new CommandRefused(exc instanceof TitleRefused ? exc.message : 'The title could not be saved. Try again in a moment.');
    }
  });

  registerHistoryIntegrations(ctx, usable);
  registerNotesAndLearningCommands(ctx, usable);
}
