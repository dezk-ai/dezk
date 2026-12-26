import {test, expect, shell, harness} from './harness/chat-shell';

test('React bot editor preserves drafts and scopes management to owned bots', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    document.querySelector('#chat-bots')!.removeAttribute('hidden');
    w.botMutations = [];
    w.botState = {current: 'owned', disabled: false, previews: {}, bots: [
      {id: 'default', name: 'Assistant', default: true},
      {id: 'owned', name: '<img src=x onerror=alert(1)>', instructions: 'Owned instructions', shares: ['colleague']},
      {id: 'shared', name: 'Shared agent', shared: true, owner: 'Other owner'},
    ]};
    w.botResets = [];
    w.botsView = w.PlatformChatView.mountBots({choose: () => {}, reset: async (bot: string) => {w.botResets.push(bot);}, mutate: (action: string, payload: any) => {
      w.botMutations.push({action, payload}); return new Promise((resolve, reject) => {w.resolveBot = resolve; w.rejectBot = reject;});
    }});
    w.botsView.update(w.botState);
  });
  await expect(page.locator('#chat-bot-edit').getByRole('textbox', {name: 'Agent name', exact: true})).toHaveValue('<img src=x onerror=alert(1)>');
  await expect(page.locator('#chat-bot-edit img')).toHaveCount(0);
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: 'shared'}})));
  await page.evaluate(() => document.querySelector('#chat-bots')!.setAttribute('hidden', ''));
  const pane = page.locator('#chat-bot-edit');
  // The pane has no Reset context button; the agent's menu (Reset context…) opens its confirmation here.
  await expect(pane.getByRole('button', {name: 'Reset context', exact: true})).toHaveCount(0);
  await expect(pane.getByRole('button', {name: /Delete/})).toHaveCount(0);
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: 'shared', action: 'reset'}})));
  await expect(pane.getByText("This conversation moves to the agent's Past conversations, where you can reopen it.", {exact: false})).toBeVisible();
  await pane.getByRole('button', {name: 'Start new conversation'}).click();
  await expect.poll(() => page.evaluate(() => (window as any).botResets)).toEqual(['shared']);
  await page.evaluate(() => document.querySelector('#chat-bots')!.removeAttribute('hidden'));
  await page.getByRole('button', {name: 'Meeting Prep Who, what and what to bring'}).click();
  await expect(page.getByRole('textbox', {name: 'Agent name', exact: true})).toHaveValue('Meeting Prep');
  await expect(page.getByRole('textbox', {name: 'Agent name', exact: true})).toBeFocused();
  await page.getByRole('button', {name: 'Add agent', exact: true}).click();
  await expect(page.getByRole('button', {name: 'Add agent', exact: true})).toBeDisabled();
  await page.evaluate(() => (window as any).rejectBot(new Error('uncertain')));
  await expect(page.getByRole('alert')).toContainText('could not be confirmed');
  await expect(page.getByRole('textbox', {name: 'Agent name', exact: true})).toHaveValue('Meeting Prep');
  await page.evaluate(() => (window as any).botsView.update({... (window as any).botState, previews: {owned: 'Changed preview'}}));
  await expect(page.getByRole('textbox', {name: 'Agent name', exact: true})).toHaveValue('Meeting Prep');
  await page.evaluate(() => {document.querySelector('#chat-bots')!.setAttribute('hidden', ''); window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: 'owned'}}));});
  await pane.getByRole('button', {name: 'Stop sharing'}).click();
  expect(await page.evaluate(() => (window as any).botMutations.at(-1))).toEqual({action: 'bot_unshare', payload: {bot: 'owned', subject: 'colleague'}});
  await page.evaluate(() => (window as any).resolveBot());
  await page.evaluate(() => (window as any).botsView.update({... (window as any).botState, bots: [], disabled: true}));
  await page.evaluate(() => document.querySelector('#chat-bots')!.removeAttribute('hidden'));
  await expect(page.getByRole('button', {name: 'Add agent', exact: true})).toBeDisabled();
  await expect(page.getByRole('textbox', {name: 'Agent name', exact: true})).toHaveValue('');
});

test('a bot is shared by choosing a colleague, never by typing a subject id', async ({page}) => {
  await shell(page);
  await page.route('https://chat.test/account/colleagues/api/', route => route.fulfill({json: {colleagues: [
    {subject: 'sub-ada', name: 'Ada Lovelace', handle: 'ada@example.com'},
    {subject: 'sub-bea', name: 'Bea', handle: 'bea@example.com'},
  ]}}));
  await page.evaluate(() => {
    const w = window as any;
    w.botMutations = [];
    w.botState = {current: 'owned', disabled: false, previews: {}, bots: [
      {id: 'default', name: 'Assistant', default: true},
      {id: 'owned', name: 'Research', instructions: 'Cite sources.', shares: ['sub-bea']},
      {id: 'shared', name: 'Shared agent', shared: true, owner: 'sub-ada'},
    ]};
    w.botsView = w.PlatformChatView.mountBots({choose: () => {}, reset: async () => {}, mutate: async (action: string, payload: any) => { w.botMutations.push({action, payload}); }});
    w.botsView.update(w.botState);
    window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: 'owned'}}));
  });
  const pane = page.locator('#chat-bot-edit');
  await expect(pane.getByText('Shared with Bea')).toBeVisible();
  await expect(pane.getByText(/sub-/)).toHaveCount(0);
  const input = pane.getByRole('combobox', {name: 'Share with a colleague'});
  await expect(input).toBeEnabled();
  await expect(pane.locator('datalist option')).toHaveCount(1);
  await expect(pane.locator('datalist option')).toHaveAttribute('value', 'Ada Lovelace (ada@example.com)');
  await input.fill('nobody@example.com');
  await pane.getByRole('button', {name: 'Share', exact: true}).click();
  await expect(pane.getByRole('alert')).toHaveText('Choose a colleague from the list.');
  await expect(input).toHaveAttribute('aria-invalid', 'true');
  await input.fill('bea@example.com');
  await input.press('Enter');
  await expect(pane.getByRole('alert')).toHaveText('This agent is already shared with that colleague.');
  await input.fill('ADA@example.com');
  await input.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).botMutations)).toEqual([{action: 'bot_share', payload: {bot: 'owned', subject: 'sub-ada'}}]);
  await expect(input).toHaveValue('');
  await pane.getByRole('button', {name: 'Stop sharing Research with Bea'}).click();
  expect(await page.evaluate(() => (window as any).botMutations.at(-1))).toEqual({action: 'bot_unshare', payload: {bot: 'owned', subject: 'sub-bea'}});
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: 'shared'}})));
  await expect(pane.getByText('Shared by Ada Lovelace')).toBeVisible();
});

test('a colleague who joins later can be picked without reloading the page', async ({page}) => {
  // The colleague list was read once for the page's life.
  await shell(page);
  let colleagues = [{subject: 'sub-ada', name: 'Ada Lovelace', handle: 'ada@example.com'}];
  await page.route('https://chat.test/account/colleagues/api/', route => route.fulfill({json: {colleagues}}));
  await page.evaluate(() => {
    const w = window as any;
    w.botMutations = [];
    w.botsView = w.PlatformChatView.mountBots({choose: () => {}, reset: async () => {}, mutate: async (action: string, payload: any) => { w.botMutations.push({action, payload}); }});
    w.botsView.update({current: 'owned', disabled: false, previews: {}, bots: [
      {id: 'default', name: 'Assistant', default: true}, {id: 'owned', name: 'Research', instructions: '', shares: []}]});
    window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: 'owned'}}));
  });
  const pane = page.locator('#chat-bot-edit');
  const input = pane.getByRole('combobox', {name: 'Share with a colleague'});
  await expect(input).toBeEnabled();
  await expect(pane.locator('datalist option')).toHaveCount(1);
  colleagues = [...colleagues, {subject: 'sub-cy', name: 'Cy', handle: 'cy@example.com'}];
  await input.focus();
  await expect(pane.locator('datalist option')).toHaveCount(2);
  await input.fill('cy@example.com');
  await input.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).botMutations)).toEqual([{action: 'bot_share', payload: {bot: 'owned', subject: 'sub-cy'}}]);
});

test('bot deletion is only in the edit pane and requires an in-app confirmation', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    document.querySelector('.rail')!.innerHTML = '<ul id="bot-list"></ul>';
    w.botDeletes = [];
    w.bots = [{id: 'default', name: 'Assistant', default: true},
      {id: 'owned', name: 'Research', instructions: 'Cite sources.'},
      {id: 'shared', name: 'Shared', shared: true, owner: 'Another owner'}];
    w.botsView = w.PlatformChatView.mountBots({choose: () => {}, reset: async () => {},
      mutate: (action: string, payload: any) => {
        w.botDeletes.push({action, payload}); return new Promise(resolve => {w.resolveDelete = resolve;});
      }});
    w.botsView.update({current: 'owned', disabled: false, previews: {}, bots: w.bots});
  });
  await expect(page.locator('#bot-list').getByRole('button', {name: /Delete/})).toHaveCount(0);
  const pane = page.locator('#chat-bot-edit');
  const zone = pane.locator('.bot-danger-zone');
  const openDelete = zone.getByRole('button', {name: 'Delete agent', exact: true});
  // Delete agent is folded at the bottom of the pane.
  await zone.locator('summary').click();
  await openDelete.click();
  // The in-app confirmation opens as a centered modal dialog.
  const confirmation = page.getByRole('dialog', {name: 'Delete Research?'});
  await expect(confirmation).toContainText('Delete Research?');
  await expect(confirmation).toContainText('stops its routines');
  await expect(confirmation).toContainText('Past conversations remain in history');
  await expect(confirmation.getByRole('button', {name: 'Delete agent', exact: true})).toBeFocused();
  expect(await page.evaluate(() => (window as any).botDeletes)).toEqual([]);
  await page.keyboard.press('Escape');
  await expect(confirmation).toHaveCount(0);
  await expect(openDelete).toBeFocused();
  await openDelete.click();
  await confirmation.getByRole('button', {name: 'Keep agent'}).click();
  expect(await page.evaluate(() => (window as any).botDeletes)).toEqual([]);
  await openDelete.click();
  await confirmation.getByRole('button', {name: 'Delete agent', exact: true}).click();
  await expect(zone.getByRole('button', {name: 'Deleting…'})).toBeDisabled();
  expect(await page.evaluate(() => (window as any).botDeletes)).toEqual([{action: 'bot_delete', payload: {bot: 'owned'}}]);
  await page.evaluate(() => (window as any).resolveDelete());
  for (const current of ['default', 'shared']) {
    await page.evaluate(current => (window as any).botsView.update({current, disabled: false, previews: {}, bots: (window as any).bots}), current);
    await expect(pane.getByRole('button', {name: 'Delete agent', exact: true})).toHaveCount(0);
  }
});

test('bot deletion confirmation closes on a bot switch and an uncertain delete cannot be repeated', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.calls = [];
    w.bots = [{id: 'one', name: 'One'}, {id: 'two', name: 'Two'}];
    w.botsView = w.PlatformChatView.mountBots({choose: () => {}, reset: async () => {}, mutate: async (action: string, payload: any) => {
      w.calls.push({action, payload}); throw new Error('Unknown outcome');
    }});
    w.botsView.update({current: 'one', disabled: false, previews: {}, bots: w.bots});
  });
  const pane = page.locator('#chat-bot-edit');
  const zone = pane.locator('.bot-danger-zone');
  await zone.locator('summary').click();
  await zone.getByRole('button', {name: 'Delete agent', exact: true}).click();
  await expect(page.getByRole('dialog', {name: 'Delete One?'})).toContainText('Delete One?');
  await page.evaluate(() => (window as any).botsView.update({current: 'two', disabled: false, previews: {}, bots: (window as any).bots}));
  await expect(page.getByRole('dialog', {name: 'Delete One?'})).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).calls)).toEqual([]);
  if (!await zone.evaluate(element => (element as HTMLDetailsElement).open)) await zone.locator('summary').click();
  await zone.getByRole('button', {name: 'Delete agent', exact: true}).click();
  await page.getByRole('dialog', {name: 'Delete Two?'}).getByRole('button', {name: 'Delete agent', exact: true}).click();
  await expect(zone.getByRole('alert')).toContainText('Refresh before trying again');
  await expect(zone.getByRole('button', {name: 'Delete agent', exact: true})).toBeDisabled();
  expect(await page.evaluate(() => (window as any).calls)).toEqual([{action: 'bot_delete', payload: {bot: 'two'}}]);
});

test('bot owner edits in the right pane and can view another bot without switching chat', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.botChanges = []; w.chosen = [];
    w.botsView = w.PlatformChatView.mountBots({choose: (id: string) => w.chosen.push(id), reset: async () => {},
      mutate: async (action: string, payload: any) => {w.botChanges.push({action, payload});}});
    w.botsView.update({current: 'owned', disabled: false, previews: {}, bots: [
      {id: 'owned', name: 'Research', instructions: 'Cite the sources.\nKeep the answer short.', icon: 'brain'},
      {id: 'other', name: 'Other', instructions: 'Different instructions.', suspended: true},
    ]});
  });
  const pane = page.locator('#chat-bot-edit');
  await expect(pane.getByRole('textbox', {name: 'Agent instructions'})).toHaveValue('Cite the sources.\nKeep the answer short.');
  await pane.getByRole('textbox', {name: 'Agent instructions'}).fill('Discard this edit.');
  await pane.getByRole('button', {name: 'Discard'}).click();
  await expect(pane.getByRole('textbox', {name: 'Agent instructions'})).toHaveValue('Cite the sources.\nKeep the answer short.');
  expect(await page.evaluate(() => (window as any).botChanges)).toEqual([]);
  await pane.getByRole('textbox', {name: 'Agent instructions'}).fill('Cite each source.');
  await pane.getByRole('button', {name: 'Save agent'}).click();
  await expect.poll(() => page.evaluate(() => (window as any).botChanges)).toEqual([
    {action: 'bot_update', payload: {bot: 'owned', name: 'Research', instructions: 'Cite each source.', icon: 'brain'}},
  ]);
  // GUI sweep: a save says so, and the note clears on the next edit.
  await expect(pane.getByRole('status')).toHaveText('Saved');
  await pane.getByRole('textbox', {name: 'Agent instructions'}).fill('Cite every source.');
  await expect(pane.getByRole('status')).toHaveCount(0);
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: 'other'}})));
  await expect(pane.getByRole('textbox', {name: 'Agent name'})).toHaveValue('Other');
  expect(await page.evaluate(() => (window as any).chosen)).toEqual([]);
});

test('harness bot settings uses the same right edit pane', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const panel = document.querySelector('.panel')!;
    panel.insertAdjacentHTML('afterbegin', '<button id="open-settings">Agent settings</button><div id="panel-view-switch"><button aria-controls="chat-bot-skills">Skills</button><button aria-controls="chat-schedules">Routines</button><button id="edit-bot-tab" aria-controls="chat-bot-edit">Edit agent</button></div><section id="chat-bot-skills">Skills content</section>');
    document.querySelector('#chat-bot-edit')!.setAttribute('hidden', '');
    (window as any).PlatformChatView.startDesktop = () => {};
    const view = (window as any).PlatformChatView.mountBots({choose: () => {}, reset: async () => {}, mutate: async () => {}});
    view.update({current: 'owned', disabled: false, previews: {}, bots: [{id: 'owned', name: 'Research'}]});
  });
  await page.addScriptTag({content: harness('home.js')});
  await page.getByRole('button', {name: 'Agent settings', exact: true}).click();
  await expect(page.locator('#chat-bot-edit')).toBeVisible();
  await expect(page.locator('#chat-bot-edit').getByRole('textbox', {name: 'Agent name'})).toHaveValue('Research');
  await expect(page.locator('#chat-bots')).toBeHidden();
  await page.locator('#panel-view-switch button').filter({hasText: 'Skills'}).click();
  await expect(page.locator('#chat-bot-edit')).toBeHidden();
  await expect(page.locator('#chat-bot-skills')).toBeVisible();
});
