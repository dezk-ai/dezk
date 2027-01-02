import {test, expect, shell, script, harness, turn} from './harness/chat-shell';

test('React routines retain expanded instructions and bind cancellation to their conversation', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.cancelCalls = [];
    w.routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'), {
      add: () => {}, cancel: (conversation: string, id: string) => {
        w.cancelCalls.push({conversation, id}); return new Promise((_resolve, reject) => {w.rejectCancel = reject;});
      },
    });
    w.routineItems = [{id: 'schedule-one', prompt: 'Review the important updates in our project every five minutes and explain what changed. <img src=x onerror=alert(1)>', due: '2026-09-21T20:00:00Z', every_seconds: 300, timezone: 'America/New_York'}];
    w.routines.update('one', w.routineItems);
  });
  const summary = page.locator('#chat-schedule-list summary');
  expect(Array.from((await summary.textContent())!).length).toBeLessThanOrEqual(48);
  await expect(page.getByText('Every 5 min', {exact: true})).toBeVisible();
  await summary.focus(); await page.keyboard.press('Enter');
  await expect(page.locator('#chat-schedule-list details')).toHaveAttribute('open', '');
  await page.evaluate(() => (window as any).routines.update('one', [...(window as any).routineItems]));
  await expect(page.locator('#chat-schedule-list details')).toHaveAttribute('open', '');
  await expect(page.locator('#chat-schedule-list img')).toHaveCount(0);
  expect((await page.locator('#chat-schedule-list').getByRole('button', {name: /^Delete routine:/}).boundingBox())!.width).toBeLessThanOrEqual(32);
  await page.locator('#chat-schedule-list').getByRole('button', {name: /^Delete routine:/}).click();
  await expect(page.getByRole('group', {name: 'Confirm routine deletion'})).toBeVisible();
  expect(await page.evaluate(() => (window as any).cancelCalls)).toEqual([]);
  // The shared confirmation (ConfirmButton) puts focus on its confirming button; Escape keeps the routine.
  await expect(page.getByRole('button', {name: 'Delete routine', exact: true})).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('group', {name: 'Confirm routine deletion'})).toHaveCount(0);
  await expect(page.getByRole('button', {name: /^Delete routine:/})).toBeFocused();
  await page.locator('#chat-schedule-list').getByRole('button', {name: /^Delete routine:/}).click();
  await page.getByRole('button', {name: 'Keep routine'}).click();
  await expect(page.getByRole('group', {name: 'Confirm routine deletion'})).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).cancelCalls)).toEqual([]);
  await page.locator('#chat-schedule-list').getByRole('button', {name: /^Delete routine:/}).click();
  await page.getByRole('button', {name: 'Delete routine', exact: true}).click();
  await expect(page.getByRole('button', {name: 'Delete routine', exact: true})).toBeDisabled();
  expect(await page.evaluate(() => (window as any).cancelCalls)).toEqual([{conversation: 'one', id: 'schedule-one'}]);
  await page.evaluate(() => (window as any).rejectCancel(new Error('uncertain')));
  await expect(page.getByRole('alert')).toContainText('could not be confirmed');
  await page.evaluate(() => (window as any).routines.update('two', null));
  await expect(page.locator('#chat-schedule-list details')).toHaveCount(0);
  await expect(page.getByText('Loading routines…')).toBeVisible();
});

test('a routine says its runs have not started because its computer did not start (#1515)', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const routines = (window as any).PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'),
      {add: () => {}, cancel: async () => {}, limits: async () => {}});
    routines.update('one', [
      {id: 'news', prompt: 'Summarize the news', due: '2027-03-15T14:00:00Z'},
      // A routine whose computer does not start says so and still shows its next, later run.
      {id: 'time', prompt: 'Current UTC time', due: '2027-03-15T15:00:00Z', every_seconds: 300,
       stopped: {reason: 'computer-not-started', at: '2027-03-15T11:43:00Z'}},
      // ADR 0313: a routine whose last run reported problems shows closed category labels.
      {id: 'inbox', prompt: 'Check daily inbox', due: '2027-03-15T16:00:00Z', every_seconds: 3600,
       problem: {count: 2, categories: ['missing_input', 'tool_failure'], at: '2027-03-15T12:00:00Z'}},
      {id: 'unknown', prompt: 'Check unknown', due: '2027-03-15T17:00:00Z', every_seconds: 3600,
       problem: {count: 1, categories: ['raw-untrusted-string'], at: '2027-03-15T12:05:00Z'}},
      // ADR 0313 amendment: the latest run completed and had nothing to report.
      {id: 'quiet', prompt: 'Watch the queue', due: '2027-03-15T18:00:00Z', every_seconds: 3600, nothing_to_report: true}]);
  });
  const notes = page.locator('.routine-stopped');
  await expect(notes).toHaveCount(1);
  await expect(notes).toContainText('because your computer did not start');
  await expect(notes).toContainText('open Manage computer and reset the computer');
  const problems = page.locator('.routine-problem');
  await expect(problems).toHaveCount(2);
  await expect(problems.nth(0)).toContainText('Last run reported 2 problems (missing input, tool failure)');
  await expect(problems.nth(0)).toContainText('Open the conversation for details.');
  await expect(problems.nth(1)).toContainText('Last run reported a problem (reported issue)');
  await expect(problems.nth(1)).not.toContainText('raw-untrusted-string');
  await expect(page.locator('.routine-quiet')).toHaveText(['The last run completed with nothing to report.']);
  // The note takes the full row, as the other notes do, and not the narrow icon column.
  await expect(page.locator('.routine-quiet')).toHaveCSS('grid-column-end', '-1');
  await expect(page.locator('#chat-schedule-list')).toContainText('Next run:');
});

test('the owner pauses and resumes a repeating routine; a one-time one has no pause (ADR 0042)', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.pauseCalls = []; w.runCalls = []; w.failNext = false;
    w.routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'), {
      add: () => {}, cancel: async () => {},
      run: async (conversation: string, id: string) => {
        if (w.failNext) { w.failNext = false; throw new Error('uncertain'); }
        w.runCalls.push({conversation, id});
      },
      pause: async (conversation: string, id: string, paused: boolean) => {
        if (w.failNext) { w.failNext = false; throw new Error('uncertain'); }
        w.pauseCalls.push({conversation, id, paused});
      },
    });
    w.routines.update('one', [
      {id: 'brief', prompt: 'Prepare the client brief', due: '2027-03-15T13:00:00Z', every_seconds: 86400},
      {id: 'news', prompt: 'Summarize the news', due: '2027-03-15T14:00:00Z'}]);
  });
  const list = page.locator('#chat-schedule-list');
  await expect(list.getByRole('button', {name: 'Run routine now: Prepare the client brief'})).toBeEnabled();
  await list.getByRole('button', {name: 'Run routine now: Prepare the client brief'}).click();
  expect(await page.evaluate(() => (window as any).runCalls)).toEqual([{conversation: 'one', id: 'brief'}]);
  await page.evaluate(() => (window as any).routines.update('one', [
    {id: 'brief', prompt: 'Prepare the client brief', due: '2027-03-15T13:00:00Z', every_seconds: 86400,
     run_now: '2027-03-14T15:00:00Z'},
    {id: 'news', prompt: 'Summarize the news', due: '2027-03-15T14:00:00Z'}]));
  await expect(list.locator('.chat-schedule').first()).toContainText('Runs in a moment.');
  await expect(list.getByRole('button', {name: 'Run routine now: Prepare the client brief'})).toBeDisabled();
  await expect(list.getByRole('button', {name: /^Pause routine/})).toHaveCount(1);
  await list.getByRole('button', {name: 'Pause routine: Prepare the client brief'}).click();
  expect(await page.evaluate(() => (window as any).pauseCalls)).toEqual([{conversation: 'one', id: 'brief', paused: true}]);
  await page.evaluate(() => (window as any).routines.update('one', [
    {id: 'brief', prompt: 'Prepare the client brief', due: '2027-03-15T13:00:00Z', every_seconds: 86400,
     paused: '2027-03-14T15:00:00Z'}]));
  await expect(list.getByRole('button', {name: 'Run routine now: Prepare the client brief'})).toBeDisabled();
  await expect(page.locator('.chat-schedule.paused .routine-when')).toContainText('Paused · ');
  await expect(page.locator('.routine-paused')).toContainText('It does not run until you resume it; times it missed are skipped.');
  await page.evaluate(() => { (window as any).failNext = true; });
  await list.getByRole('button', {name: 'Resume routine: Prepare the client brief'}).click();
  await expect(page.getByRole('alert')).toContainText('It was not resumed.');
  await list.getByRole('button', {name: 'Resume routine: Prepare the client brief'}).click();
  expect(await page.evaluate(() => (window as any).pauseCalls)).toEqual([
    {conversation: 'one', id: 'brief', paused: true}, {conversation: 'one', id: 'brief', paused: false}]);
  await expect(list.getByRole('button', {name: 'Delete routine: Prepare the client brief'})).toBeVisible();
});

test('the owner edits a routine after a host preview; Cancel sends nothing (issue #201)', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.previews = []; w.saves = []; w.answer = null;
    const routine = (spec: any, zone: string, revision: number) => ({id: 'brief', prompt: spec.prompt,
      due: '2027-03-16T13:00:00Z', every_seconds: spec.every ?? (spec.calendar ? 86400 : undefined),
      calendar: spec.calendar, timezone: zone, revision});
    w.routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'), {
      add: () => {}, cancel: async () => {}, pause: async () => {},
      preview: async (conversation: string, id: string, spec: any, zone: string) => {
        w.previews.push({conversation, id, spec, zone});
        if (w.delayPreview) await new Promise(resolve => setTimeout(resolve, 600));
        if (w.paused && !spec.every && !spec.calendar) return {saved: false,
          refused: 'A paused routine must keep repeating. Resume it first, or cancel it.', field: 'every'};
        if (spec.every === 60) return {saved: false, refused: 'Schedule interval is out of bounds.', field: 'every'};
        return {routine: routine(spec, zone, 3)};
      },
      edit: async (conversation: string, id: string, revision: number, spec: any, zone: string) => {
        w.saves.push({conversation, id, revision, spec, zone});
        return w.answer ? w.answer : {saved: true, routine: routine(spec, zone, revision + 1)};
      },
    });
    w.routines.update('one', [{id: 'brief', prompt: 'Prepare the client brief', due: '2027-03-15T13:00:00Z',
      every_seconds: 86400, timezone: 'America/New_York', revision: 3}]);
  });
  const list = page.locator('#chat-schedule-list');
  const editButton = list.getByRole('button', {name: 'Edit routine: Prepare the client brief'});
  await editButton.click();
  const form = page.getByRole('form', {name: /^Edit routine/});
  await expect(form.getByLabel('Task')).toHaveValue('Prepare the client brief');
  await expect(form.getByLabel('Runs')).toHaveValue('interval');
  await expect(form.getByLabel('Interval', {exact: true})).toHaveValue('1');
  await expect(form.getByLabel('Interval unit')).toHaveValue('86400');
  await expect(form.getByLabel('Time zone')).toHaveValue('America/New_York');
  await expect(form.getByRole('status')).toContainText('Next run:');
  await form.getByRole('button', {name: 'Cancel'}).click();
  await expect(form).toHaveCount(0);
  await expect(editButton).toBeFocused();
  expect(await page.evaluate(() => (window as any).saves)).toEqual([]);

  await editButton.click();
  await form.getByLabel('Task').fill('Prepare the client brief and the agenda');
  await form.getByLabel('Interval unit').selectOption('60');
  // The host refuses the interval; the error sits beside the field and Save waits.
  await expect(form.getByRole('alert')).toContainText('Schedule interval is out of bounds.');
  await expect(form.getByLabel('Interval', {exact: true})).toHaveAttribute('aria-invalid', 'true');
  await expect(form.getByRole('button', {name: 'Save'})).toBeDisabled();
  await form.getByLabel('Interval unit').selectOption('3600');
  await form.getByLabel('Interval', {exact: true}).fill('2');
  await expect(form.getByRole('status')).toContainText('Every 2 h');
  await form.getByRole('button', {name: 'Save'}).click();
  await expect(form).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).saves)).toEqual([{conversation: 'one', id: 'brief', revision: 3,
    spec: {prompt: 'Prepare the client brief and the agenda', name: '', every: 7200, due: '2027-03-15T09:00:00'},
    zone: 'America/New_York'}]);
  // Save works on the first click while a debounced preview is still in flight.
  await page.evaluate(() => { (window as any).delayPreview = true; });
  await editButton.click();
  await form.getByLabel('Task').fill('Save during preview');
  await form.getByRole('button', {name: 'Save'}).click();
  await expect(form).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).saves.length)).toBe(2);
  await page.evaluate(() => { (window as any).delayPreview = false; });
  // A refusal can name a field that the selected schedule kind does not render.
  await page.evaluate(() => {
    const w = window as any; w.paused = true;
    w.routines.update('one', [{id: 'brief', prompt: 'Prepare the client brief', due: '2027-03-15T13:00:00Z',
      every_seconds: 86400, timezone: 'America/New_York', revision: 4, paused: true}]);
  });
  await editButton.click();
  await form.getByLabel('Runs').selectOption('once');
  await expect(form.getByRole('status')).toContainText('A paused routine must keep repeating. Resume it first, or cancel it.');
  await expect(form.getByLabel('Interval', {exact: true})).toHaveCount(0);
  await expect(form.getByRole('button', {name: 'Save'})).toBeDisabled();
  await expect(form.getByLabel('Task')).toHaveValue('Prepare the client brief');
  await form.getByRole('button', {name: 'Cancel'}).click();
  expect(await page.evaluate(() => (window as any).saves.length)).toBe(2);

});

test('a stale routine edit is a conflict that loads the current settings before saving (issue #201)', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.saves = [];
    const newer = {id: 'brief', prompt: 'Edited in another window', due: '2027-03-16T13:00:00Z', every_seconds: 3600,
      timezone: 'UTC', revision: 4};
    w.routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'), {
      add: () => {}, cancel: async () => {},
      preview: async (_c: string, _i: string, spec: any, zone: string) => ({routine: {...newer, prompt: spec.prompt, timezone: zone}}),
      edit: async (_c: string, _i: string, revision: number, spec: any) => {
        w.saves.push({revision, prompt: spec.prompt});
        return revision === 3 ? {saved: false, conflict: true, routine: newer} : {saved: true, routine: {...newer, revision: 5}};
      },
    });
    w.routines.update('one', [{id: 'brief', prompt: 'Original', due: '2027-03-15T13:00:00Z', every_seconds: 3600,
      timezone: 'UTC', revision: 3}]);
  });
  await page.getByRole('button', {name: 'Edit routine: Original'}).click();
  const form = page.getByRole('form', {name: /^Edit routine/});
  await form.getByLabel('Task').fill('My stale change');
  await expect(form.getByRole('button', {name: 'Save'})).toBeEnabled();
  await form.getByRole('button', {name: 'Save'}).click();
  await expect(form.getByRole('alert')).toContainText('This routine changed since you opened it.');
  await expect(form.getByRole('button', {name: 'Save'})).toBeDisabled();
  await form.getByRole('button', {name: 'Load the current settings'}).click();
  await expect(form.getByLabel('Task')).toHaveValue('Edited in another window');
  await expect(form.getByRole('button', {name: 'Save'})).toBeEnabled();
  await form.getByRole('button', {name: 'Save'}).click();
  await expect(form).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).saves)).toEqual([
    {revision: 3, prompt: 'My stale change'}, {revision: 4, prompt: 'Edited in another window'}]);
});

test('a routine is called by its name everywhere it is identified, as text (issue #235)', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'), {
      add: () => {}, cancel: async () => {}, pause: async () => {},
      preview: async () => ({}), edit: async () => ({saved: true}),
    });
    w.routines.update('one', [
      {id: 'named', name: '<img src=x onerror="window.hacked=1"> Brief', prompt: 'Prepare the client brief. Then mail it.',
       due: '2027-03-15T13:00:00Z', every_seconds: 86400, revision: 1},
      {id: 'plain', prompt: 'Check the queue. Then report.', due: '2027-03-15T14:00:00Z', every_seconds: 3600, revision: 0}]);
  });
  const list = page.locator('#chat-schedule-list');
  const named = '<img src=x onerror="window.hacked=1"> Brief';
  // The name is the label; a routine without one keeps its first sentence.
  await expect(list.locator('summary')).toHaveText([named, 'Check the queue']);
  await expect(list.getByRole('button', {name: `Edit routine: ${named}`})).toBeVisible();
  await expect(list.getByRole('button', {name: `Pause routine: ${named}`})).toBeVisible();
  await expect(list.getByRole('button', {name: `Delete routine: ${named}`})).toBeVisible();
  await expect(list.getByRole('button', {name: 'Edit routine: Check the queue'})).toBeVisible();
  await expect(list.locator('img')).toHaveCount(0);
  // The task stays readable under its name.
  await list.locator('summary').first().click();
  await expect(list.locator('.routine-instructions').first()).toHaveText('Prepare the client brief. Then mail it.');
  await list.getByRole('button', {name: `Delete routine: ${named}`}).click();
  await expect(page.getByRole('group', {name: 'Confirm routine deletion'})).toContainText(`Delete “${named}”?`);
  expect(await page.evaluate(() => (window as any).hacked)).toBeUndefined();

  // A scheduled turn says which routine woke it.
  await page.evaluate(() => {
    const w = window as any;
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {
      actions: {retry: () => {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}}, loadOlder: async () => {},
    });
    const base = {chunks: ['Done.'], outcome: 'completed', origin: 'schedule'};
    w.view.update('one', [
      {...base, message: '00000000-0000-4000-8000-000000000001', text: 'Prepare the client brief', routine: '<b>Brief</b>'},
      {...base, message: '00000000-0000-4000-8000-000000000002', text: 'Check the queue'}], false);
  });
  await expect(page.locator('#chat-history .chat-origin')).toHaveText(['From a routine · <b>Brief</b> · ', 'From a routine · ']);
  await expect(page.locator('#chat-history .chat-origin b')).toHaveCount(0);

  // ADR 0313 amendment: a run that had nothing to report says so in one line; its marker never shows, also not while
  // it streams in. The same text in the member's own turn is shown as written.
  await page.evaluate(() => {
    const run = {text: 'Check the queue', origin: 'schedule'};
    (window as any).view.update('quiet', [
      {...run, message: '00000000-0000-4000-8000-000000000006', outcome: 'completed', chunks: ['I will check.', '[SILENT]'], working: 1, silent: true},
      {message: '00000000-0000-4000-8000-000000000007', text: 'What ends a run quietly?', outcome: 'completed', chunks: ['[SILENT]']},
      {...run, message: '00000000-0000-4000-8000-000000000008', state: 'admitted', outcome: 'incomplete', chunks: ['Checked it. ', '[SIL']},
      {...run, message: '00000000-0000-4000-8000-000000000009', outcome: 'failed', chunks: ['[SILENT]'],
        failure: {code: 'action-not-completed', message: 'The requested action was not completed.'}},
      {...run, message: '00000000-0000-4000-8000-000000000010', outcome: 'unverified', chunks: ['The page explains [SILENT] here.']}], false);
  });
  const quiet = page.locator('article.chat-turn');
  await expect(quiet).toHaveCount(5);
  await expect(quiet.nth(4)).toContainText('The page explains [SILENT] here.');
  await expect(quiet.nth(3)).toContainText('The requested action was not completed.');
  await expect(quiet.nth(3)).not.toContainText('SILENT');
  await expect(quiet.nth(0).locator('.chat-silent-run')).toHaveText('Nothing to report.');
  await expect(quiet.nth(0)).not.toContainText('SILENT');
  await expect(quiet.nth(0).locator('.chat-listen')).toHaveCount(0);
  await expect(quiet.nth(1)).toContainText('[SILENT]');
  await expect(quiet.nth(2)).toContainText('Checked it.');
  await expect(quiet.nth(2)).not.toContainText('[SIL');
  await page.evaluate(() => {
    const run = {text: 'Check the queue', origin: 'schedule'};
    (window as any).view.update('quiet failed', [
      {...run, message: '00000000-0000-4000-8000-000000000011', outcome: 'failed', chunks: ['NO_REPLY'],
        failure: {code: 'action-not-completed', message: 'The requested action was not completed.'}},
      {...run, message: '00000000-0000-4000-8000-000000000012', outcome: 'failed', chunks: ['Read the list ['],
        failure: {code: 'action-not-completed', message: 'The requested action was not completed.'}}], false);
  });
  await expect(quiet).toHaveCount(2);
  await expect(quiet.nth(0)).not.toContainText('NO_REPLY');
  await expect(quiet.nth(1)).toContainText('Read the list [');

  // ADR 0260 section 3: text from another agent names that agent, and never reads as the member's.
  await page.evaluate(() => {
    const delivered = {chunks: ['Done.'], outcome: 'completed'};
    (window as any).view.update('two', [
      {...delivered, message: '00000000-0000-4000-8000-000000000003', text: 'What is 7 times 6?', origin: 'agent-message', agent: '<b>Mail</b>'},
      {...delivered, message: '00000000-0000-4000-8000-000000000004', text: '42.', origin: 'agent-reply', agent: 'Web'},
      {...delivered, message: '00000000-0000-4000-8000-000000000005', text: 'Thanks.'},
      // ADR 0316 section 4: so does the report of a background job, which the host wrote.
      {...delivered, message: '00000000-0000-4000-8000-000000000006', text: 'Background job 1 finished.', origin: 'job-report',
        reports: [['00000000-0000-4000-8000-000000000007', 'finished']]}], false);
  });
  await expect(page.locator('#chat-history .chat-origin')).toHaveText(['Message from <b>Mail</b> · ', 'Reply from Web · ', 'Background job report · ']);
  await expect(page.locator('#chat-history .log-row.you .log-who')).toHaveText(['<b>Mail</b>', 'Web', 'You', 'Background job']);
  await expect(page.locator('#chat-history .chat-origin b')).toHaveCount(0);
  await expect(page.locator('#chat-history .from-agent')).toHaveCount(3);
});

test('the owner names a routine in the edit form, sees a duplicate warning, and a refused name is marked (issue #235)', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.previews = []; w.saves = [];
    const routine = (spec: any, revision: number) => ({id: 'brief', prompt: spec.prompt, ...(spec.name ? {name: spec.name} : {}),
      due: '2027-03-16T13:00:00Z', every_seconds: spec.every, timezone: 'UTC', revision});
    w.routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'), {
      add: () => {}, cancel: async () => {}, pause: async () => {},
      preview: async (_c: string, _i: string, spec: any) => {
        w.previews.push(spec);
        if (spec.name.length > 60 || spec.name.includes('!')) return {saved: false, refused: 'Use one line of plain text for the name.', field: 'name'};
        return {routine: routine(spec, 2)};
      },
      edit: async (_c: string, _i: string, revision: number, spec: any) => {
        w.saves.push({revision, spec});
        return {saved: true, routine: routine(spec, revision + 1)};
      },
    });
    w.routines.update('one', [
      {id: 'brief', prompt: 'Prepare the client brief', due: '2027-03-15T13:00:00Z', every_seconds: 86400, timezone: 'UTC', revision: 2},
      {id: 'other', name: 'Morning inbox', prompt: 'Summarise the inbox', due: '2027-03-15T08:00:00Z', every_seconds: 86400, revision: 0}]);
  });
  const list = page.locator('#chat-schedule-list');
  await list.getByRole('button', {name: 'Edit routine: Prepare the client brief'}).click();
  const form = page.getByRole('form', {name: /^Edit routine/});
  const name = form.getByLabel(/^Name/);
  await expect(name).toHaveValue('');
  await expect(name).toBeFocused();
  await expect(name).toHaveAttribute('maxlength', '60');
  await name.fill('morning INBOX');
  await expect(form.locator('.routine-name-duplicate')).toHaveText('Another routine of this agent has this name.');
  await name.fill('Bad!');
  await expect(form.getByRole('alert')).toHaveText('Use one line of plain text for the name.');
  await expect(name).toHaveAttribute('aria-invalid', 'true');
  await expect(form.getByRole('button', {name: 'Save'})).toBeDisabled();
  await name.fill('  Client brief  ');
  await expect(form.locator('.routine-name-duplicate')).toHaveCount(0);
  await expect(form.getByRole('status')).toContainText('Client brief');
  await form.getByRole('button', {name: 'Save'}).click();
  await expect(form).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).saves)).toEqual([{revision: 2,
    spec: {prompt: 'Prepare the client brief', name: 'Client brief', every: 86400, due: '2027-03-15T13:00:00'}}]);
});

test('a weekday routine edits as days and a time in its zone, and fits a phone at large text (issue #201)', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  await shell(page);
  await page.evaluate(() => {
    document.documentElement.style.fontSize = '140%';
    const w = window as any;
    w.saves = [];
    w.routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'), {
      add: () => {}, cancel: async () => {},
      preview: async (_c: string, _i: string, spec: any, zone: string) => ({routine: {id: 'm', prompt: spec.prompt,
        due: '2027-03-15T13:00:00Z', every_seconds: spec.every ?? 86400, calendar: spec.calendar, timezone: zone, revision: 0}}),
      edit: async (_c: string, _i: string, revision: number, spec: any, zone: string) => {
        w.saves.push({revision, spec, zone}); return {saved: true};
      },
    });
    w.routines.update('one', [{id: 'm', prompt: 'Morning note', due: '2027-03-15T13:00:00Z', every_seconds: 86400,
      timezone: 'America/New_York', revision: 0,
      calendar: {weekdays: [0, 1, 2, 3, 4], start_local: '09:00', end_local: '09:00', timezone: 'America/New_York'}}]);
  });
  await page.getByRole('button', {name: 'Edit routine: Morning note'}).click();
  const form = page.getByRole('form', {name: /^Edit routine/});
  await expect(form.getByLabel('Runs')).toHaveValue('days');
  await expect(form.getByLabel('Fri')).toBeChecked();
  await expect(form.getByLabel('Sat')).not.toBeChecked();
  await form.getByLabel('Sat').check();
  await form.getByLabel('At', {exact: true}).fill('08:30');
  await form.getByLabel('Time zone').selectOption('Europe/London');
  await expect(form.getByRole('status')).toContainText('(Europe/London)');
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
  await form.getByRole('button', {name: 'Save'}).click();
  expect(await page.evaluate(() => (window as any).saves)).toEqual([{revision: 0, zone: 'Europe/London',
    spec: {prompt: 'Morning note', name: '', calendar: {weekdays: [0, 1, 2, 3, 4, 5], start_local: '08:30', end_local: '08:30',
      timezone: 'Europe/London'}}}]);
});

test('a routine says that a stopped run waits for Continue and offers no continuation limits (ADR 0131, #305)', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const routines = (window as any).PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'),
      {add: () => {}, cancel: async () => {}});
    routines.update('one', [{id: 'brief', prompt: 'Prepare the client brief', due: '2027-03-15T13:00:00Z'}]);
  });
  await page.locator('#chat-schedule-list summary').click();
  await expect(page.locator('#chat-schedule-list .routine-paused-note')).toHaveText(
    'If a run stops at its time or step limit, you get an alert. Open the conversation and press Continue to finish it.');
  await expect(page.getByLabel('Automatic continuations')).toHaveCount(0);
  await expect(page.getByLabel('Continuation time cap')).toHaveCount(0);
});


test('a weekday routine shows local recurrence for a business-hours window and a single time', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    const routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'),
      {add: () => {}, cancel: async () => {}});
    routines.update('one', [
      {id: 'business-hours', prompt: 'Regenerate the report',
        due: '2027-03-15T13:00:00Z', every_seconds: 3600, timezone: 'America/New_York',
        calendar: {weekdays: [0, 1, 2, 3, 4], start_local: '09:00', end_local: '17:00',
          timezone: 'America/New_York'}},
      // GUI sweep 2026-10-11: "Every weekday at 9:00" read "Mon–Fri, 9:00 AM–9:05 AM, every hour".
      {id: 'morning', prompt: 'Say good morning',
        due: '2027-03-15T13:00:00Z', every_seconds: 3600, timezone: 'America/New_York',
        calendar: {weekdays: [0, 1, 2, 3, 4], start_local: '09:00', end_local: '09:05',
          timezone: 'America/New_York'}},
    ]);
  });
  const items = page.locator('#chat-schedule-list .muted');
  await expect(items.nth(0)).toContainText(/Mon–Fri.*every hour.*America\/New_York/);
  await expect(items.nth(1)).toContainText(/Mon–Fri at 9:00\sAM \(America\/New_York\)/);
  await expect(items.nth(1)).not.toContainText('every hour');
});

async function setupRoutinesAndJobs(page: import('@playwright/test').Page) {
  await shell(page);
  const a = '20000000-0000-4000-8000-000000000001', b = '20000000-0000-4000-8000-000000000002';
  const bot = '30000000-0000-4000-8000-000000000001';
  let current = a;
  let releaseOld: (() => void) | undefined;
  // ADR 0316 section 3: the agent's background jobs are above its routines, and only when it has some.
  const job = {id: 'job-b', state: 'running', stopping: false, outcome: null, detail: null, created: Date.now() / 1000 - 125,
    ended: null as number | null, run_seconds: 1800, task: 'Sort the archive <img src=x>\nby year', step: {name: 'read_file', text: '{"path":"/w/a.log"}'},
    usage: {models: ['Ours'], estimated_micro_usd: 42000 as number | null, unpriced: false}};
  let jobs: unknown[] = [{...job, id: 'job-c', task: null, usage: null, step: null, state: 'failed', ended: job.created + 5, detail: 'It reached its limit.'}];
  const stops: unknown[] = [];
  const cancels: unknown[] = [];
  let jobReads = 0, refuseJobs = false, failStop = false;
  // ADR 0316 section 8: the goal that the agent proposed on this turn, and what the member decides.
  const goalId = '40000000-0000-4000-8000-000000000001';
  let goal: Record<string, unknown> | null = null;
  const decisions: Record<string, unknown>[] = [];
  let jobModel = 'free';
  let turnState: Record<string, unknown> = {};
  const page_ = (id: string) => ({turns: [id === a ? turn(1) : {...turn(2), ...turnState, actions: [{type: 'tool_result', name: 'goal', sequence: 1,
    text: JSON.stringify({status: 'proposed', goal: goalId, note: 'n'})}]}], next_before: null});
  // ADR 0316 amendment of 2026-12-28: the pages that the stream sends, and the member's answers to background work.
  let changes = 0, takesAnswer = true;
  let onAnswer: (() => void) | null = null;
  const answers: unknown[] = [];
  await page.route('https://chat.test/account/model/api/**', route => route.fulfill({json: {bot, current: 'paid', default: 'paid', choice: '',
    choice_dropped: false, job_choice: jobModel, choices: [{key: 'paid', label: 'Ours', rates: {input: 2_000_000, output: 10_000_000}},
      {key: 'free', label: 'Theirs', rates: null}]}}));
  await page.route('https://chat.test/chat/**', async route => {
    const action = route.request().url().split('/').at(-1), body = route.request().postDataJSON();
    let result: unknown = [];
    if (action === 'authorize') result = {csrf: 'csrf'};
    if (action === 'conversations') result = [{conversation: current, bot, turns: 1, updated: null, title: ''}];
    if (action === 'active') result = [{conversation: current, bot}];
    if (action === 'conversation_bot') result = {bot, name: 'Assistant'};
    // The resume token lets a conversation that opens again show its cached turns and routines.
    if (action === 'history_page') return route.fulfill({headers: {'X-Chat-Resume': 'resume-' + body.conversation}, json: page_(body.conversation)});
    if (action === 'stream_page' && changes) {
      changes -= 1;
      return route.fulfill({contentType: 'text/event-stream', body: 'data: ' + JSON.stringify(page_(body.conversation)) + '\n\n'});
    }
    if (action === 'stream_page') return route.fulfill({status: 503});
    if (action === 'question_answer') { answers.push(body); onAnswer?.(); onAnswer = null; result = {answered: takesAnswer}; }
    if (action === 'schedules') {
      if (body.conversation === a) await new Promise<void>(resolve => {releaseOld = resolve;});
      result = [{id: body.conversation, prompt: body.conversation === a ? 'Old routine' : 'Current routine', due: '2026-09-21T20:00:00Z', every_seconds: 300}];
    }
    if (action === 'jobs') jobReads += 1;
    if (action === 'jobs' && refuseJobs) return route.fulfill({status: 503});
    if (action === 'jobs') result = body.conversation === a ? [{...job, id: 'job-a', task: 'Old job'}] : jobs;
    if (action === 'job_stop' && failStop) return route.fulfill({status: 503});
    if (action === 'job_stop') { stops.push(body); jobs = [{...job, stopping: true}]; result = {stopping: true}; }
    if (action === 'cancel') { cancels.push(body); turnState = {state: 'canceled', outcome: 'canceled'}; result = true; }
    if (action === 'goal') result = body.conversation === a ? null : goal;
    if (action === 'goal_decide') {
      decisions.push(body);
      result = {changed: body.decision !== 'decline' || goal?.state === 'proposed'};
      if (body.decision !== 'decline') goal = body.decision === 'clear' ? null : {...goal, state: 'active', runs: 1, running: true};
    }
    await route.fulfill({json: result});
  });
  await page.clock.install();
  await page.addScriptTag({content: harness('chat.js')});
  await expect.poll(() => !!releaseOld).toBe(true);
  return {a, b, list: page.locator('#chat-job-list'),
    setCurrent: (id: string) => { current = id; },
    setJobs: (next: unknown[]) => { jobs = next; },
    setTurn: (next: Record<string, unknown>) => { turnState = next; },
    setRefuseJobs: (value: boolean) => { refuseJobs = value; },
    setFailStop: (value: boolean) => { failStop = value; },
    getJobReads: () => jobReads,
    getStops: () => stops,
    getCancels: () => cancels,
    job,
    goalId,
    setGoal: (next: Record<string, unknown> | null) => { goal = next; },
    getGoal: () => goal,
    getJobModel: () => jobModel,
    setJobModel: (value: string) => { jobModel = value; },
    decisions,
    answers,
    change: () => { changes += 1; },
    setOnAnswer: (fn: () => void) => { onAnswer = fn; },
    setTakesAnswer: (value: boolean) => { takesAnswer = value; },
    releaseOld: () => releaseOld!()};
}

test('late routine reads cannot replace the newly opened conversation list', async ({page}) => {
  const ctx = await setupRoutinesAndJobs(page);
  await expect(page.locator('#chat-job-list summary')).toHaveText('Old job');
  ctx.setCurrent(ctx.b);
  await page.evaluate(id => {location.hash = 'conversation=' + id;}, ctx.b);
  await expect(page.locator('#chat-schedule-list summary')).toHaveText('Current routine');
  const oldResponse = page.waitForResponse(response => response.url().endsWith('/schedules') && response.request().postDataJSON().conversation === ctx.a);
  ctx.releaseOld(); await oldResponse;
  await expect(page.locator('#chat-schedule-list summary')).toHaveText('Current routine');
  await expect(page.getByText('Old routine', {exact: true})).toHaveCount(0);
});

test('background jobs show running progress, stop confirmation, and pause polling when hidden', async ({page}) => {
  const ctx = await setupRoutinesAndJobs(page);
  const {a, b, list, job} = ctx;
  ctx.releaseOld();
  // ADR 0316 amendment of 2026-12-28: a routine's turn, a job and a goal that wait for their model provider say until when.
  const until = Date.now() / 1000 + 300, at = await page.evaluate(value => new Intl.DateTimeFormat(undefined,
    {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'}).format(value), until * 1000);
  const waits = `Waiting for the AI provider, tries again at ${at}`;
  ctx.setTurn({state: 'queued', outcome: 'incomplete', answer: '', waiting: 'provider', waits_until: until});
  ctx.setCurrent(b);
  await page.evaluate(id => {location.hash = 'conversation=' + id;}, b);
  await expect(page.locator('.chat-turn-status').last()).toHaveText(waits + '.');
  await expect(page.locator('#stop-chat')).toHaveClass(/is-waiting/);
  await expect(page.locator('#stop-chat')).not.toHaveCSS('background-color', 'rgb(220, 38, 38)');
  await expect(list.locator('summary')).toHaveText('Background job');
  await expect(list).toContainText('Failed');
  await expect(list).toContainText('It reached its limit.');
  await expect(list.getByRole('button')).toHaveCount(0);
  // An ended job is not read again; a job that runs is, until it ends. A routine read brings the new job.
  ctx.setJobs([job]);
  ctx.setCurrent(a);
  await page.evaluate(id => {location.hash = 'conversation=' + id;}, a);
  await expect(list.locator('summary')).toHaveText('Old job');
  ctx.setCurrent(b);
  await page.evaluate(id => {location.hash = 'conversation=' + id;}, b);
  await expect(list.locator('summary')).toHaveText('Sort the archive <img src=x>');
  await expect(list.locator('.routine-when')).toHaveText(/^Running · 2 min \d+ s of 30 min$/);
  await expect(list.locator('.routine-line')).toHaveText(['Ours · $0.04', 'Last step: Reading a file · /w/a.log']);
  ctx.setJobs([{...job, usage: {models: ['Ours'], estimated_micro_usd: null, unpriced: true}}]);
  await page.clock.fastForward(5000);
  await expect(list.locator('.routine-line').first()).toHaveText('Ours · cost not metered');
  ctx.setJobs([{...job, state: 'resume_pending', waits_until: until}]);
  await page.clock.fastForward(5000);
  await expect(list.locator('.routine-when')).toHaveText(new RegExp(`^${waits} · 2 min \\d+ s of 30 min$`));
  await list.getByRole('button', {name: 'Stop background job: Sort the archive <img src=x>'}).click();
  await page.getByRole('button', {name: 'Keep running'}).click();
  expect(ctx.getStops()).toEqual([]);
  await list.getByRole('button', {name: /^Stop background job:/}).click();
  await page.getByRole('button', {name: 'Stop job', exact: true}).click();
  await expect(list.locator('.routine-when')).toHaveText(/^Stopping… · /);
  expect(ctx.getStops()).toEqual([{conversation: b, job: 'job-b'}]);
  await expect(list.getByRole('button')).toHaveCount(0);
  ctx.setJobs([{...job, state: 'stopped', outcome: 'canceled-by-member', ended: job.created + 130}]);
  await page.clock.fastForward(5000);
  await expect(list.locator('.routine-when')).toHaveText(/^Stopped by you .* · 2 min 10 s$/);
  ctx.setJobs([]);
  ctx.setCurrent(a);
  await page.evaluate(id => {location.hash = 'conversation=' + id;}, a);
  await expect(list.locator('summary')).toHaveText('Old job');
  ctx.setCurrent(b);
  await page.evaluate(id => {location.hash = 'conversation=' + id;}, b);
  await expect(page.getByRole('heading', {name: 'Background jobs'})).toHaveCount(0);
  // Another conversation of the agent starts a job: the open panel finds it, also after a read that failed, and a
  // panel that was closed finds it when it opens. A closed panel reads nothing.
  ctx.setJobs([job]); ctx.setRefuseJobs(true);
  const before = ctx.getJobReads();
  await expect(async () => {
    await page.clock.fastForward(15000);
    await expect.poll(() => ctx.getJobReads(), {timeout: 250}).toBeGreaterThan(before);
  }).toPass({timeout: 5000});
  ctx.setRefuseJobs(false);
  await expect(async () => {
    await page.clock.fastForward(15000);
    await expect(list.locator('summary')).toHaveText('Sort the archive <img src=x>', {timeout: 250});
  }).toPass({timeout: 5000});
  const show = (shown: boolean) => page.evaluate(value => {
    document.getElementById('chat-job-root')!.style.display = value ? '' : 'none';
    return new Promise<void>(done => new IntersectionObserver((_, own) => { own.disconnect(); done(); }).observe(document.body));
  }, shown);
  await show(false);
  await expect(list).toBeHidden();
  const reads = ctx.getJobReads();
  ctx.setJobs([{...job, id: 'job-d', task: 'New job'}]);
  await page.clock.fastForward(30000);
  expect(ctx.getJobReads()).toBe(reads);
  await show(true);
  await expect(list.locator('summary')).toHaveText('New job');
  // Background work asks the member (amendment of 2026-12-28). With the panel closed, a change of the conversation reads
  // the jobs, and a job that has just asked is read again until it waits. Then the chat shows its question.
  await show(false);
  const question = {number: 1, turn: '50000000-0000-4000-8000-000000000001',
    questions: [{question: 'Which <b>list</b>?', choices: ['December', 'October'], multi_select: false, default: 'December'}]};
  const asking = {...job, id: 'job-d', task: 'New job', asks: true};
  const waiting = {...asking, asks: undefined, state: 'resume_pending', paused: 86400, waits_until: until, question};
  const unread = ctx.getJobReads();
  ctx.setJobs([asking]); ctx.change();
  await expect(async () => {
    await page.clock.fastForward(30000);  // The stream of this fixture failed before and waits before it opens again.
    expect(ctx.getJobReads()).toBeGreaterThan(unread);
  }).toPass({timeout: 5000});
  ctx.setJobs([waiting]);
  const row = page.locator('.job-question');
  await expect(async () => {
    await page.clock.fastForward(5000);
    await expect(row).toContainText(`Background job · New job · Waiting for your answer until ${at}`, {timeout: 250});
  }).toPass({timeout: 5000});
  await expect(row).toContainText('Which <b>list</b>?');
  await expect(row).toContainText('If you do not answer: December');
  await show(true);
  await expect(list.locator('.routine-when')).toHaveText(`Waiting for your answer until ${at}`);
  await expect(list.locator('.clarify-card')).toHaveCount(0);
  await expect(list.locator('.job-question-cue')).toContainText('Question waiting in chat');
  await list.getByRole('button', {name: 'Show', exact: true}).click();
  await expect(row).toBeFocused();
  await expect(list.getByRole('button', {name: /^Stop background job:/})).toBeVisible();
  // An answer that comes too late says so. Drafts survive unmounting and clear on submit.
  await show(false);
  ctx.setTakesAnswer(false);
  await row.getByText('October').click();
  await row.getByRole('button', {name: 'Send answer'}).click();
  await expect(row.getByRole('alert')).toHaveText('This work no longer waits for your answer.');
  ctx.setCurrent(a);
  await page.evaluate(id => { location.hash = 'conversation=' + id; }, a);
  await expect(row).toHaveCount(0);
  ctx.setCurrent(b);
  await page.evaluate(id => { location.hash = 'conversation=' + id; }, b);
  await expect(row.getByRole('radio', {name: 'October'})).toBeChecked();
  ctx.setTakesAnswer(true); ctx.setJobs([{...job, id: 'job-d', task: 'New job', created: job.created - 7200, paused: 7200}]);
  await row.getByRole('button', {name: 'Send answer'}).click();
  await expect(page.locator('.clarify-card')).toHaveCount(0);
  await expect(list.locator('.routine-when')).toHaveText(/^Running · \d+ min \d+ s of 30 min$/);
  const sent = {conversation: b, turn: question.turn, question: 1, text: 'October'};
  expect(ctx.answers.splice(0)).toEqual([sent, sent]);
  // Re-showing the same question key after submit starts with no saved draft.
  ctx.setJobs([waiting]); ctx.change();
  await expect(async () => {
    await page.clock.fastForward(30000);
    await expect(row.getByRole('radio', {name: 'October'})).toBeVisible({timeout: 250});
  }).toPass({timeout: 5000});
  await expect(row.getByRole('radio', {name: 'October'})).not.toBeChecked();
  // Stop job from the chat question card confirms in place, surfaces failures, and clears draft on success.
  const stopsBefore = ctx.getStops().length;
  await row.getByText('October').click();
  await row.getByRole('button', {name: 'Stop background job: New job'}).click();
  const stopGroup = row.getByRole('group', {name: 'Confirm job stop'});
  await expect(stopGroup).toContainText('Stop “New job”? Steps it already took are not undone.');
  await stopGroup.getByRole('button', {name: 'Keep waiting'}).click();
  await expect(stopGroup).toHaveCount(0);
  expect(ctx.getStops().slice(stopsBefore)).toEqual([]);
  ctx.setFailStop(true);
  await row.getByRole('button', {name: 'Stop background job: New job'}).click();
  await stopGroup.getByRole('button', {name: 'Stop job'}).click();
  await expect(row.getByRole('alert')).toHaveText('Could not stop this work. Try again.');
  await expect(row.getByRole('radio', {name: 'October'})).toBeChecked();
  ctx.setFailStop(false);
  await stopGroup.getByRole('button', {name: 'Stop job'}).click();
  await expect(row).toHaveCount(0);
  expect(ctx.getStops().slice(stopsBefore)).toEqual([{conversation: b, job: 'job-d'}]);
  // A routine's turn asks in its own answer. Without a default for each question the work ends.
  ctx.setJobs([]);
  const runId = '60000000-0000-4000-8000-000000000001';
  ctx.setTurn({state: 'queued', outcome: 'incomplete', run: runId, answer: '', waiting: 'answer', waits_until: until,
    question: {...question, number: 0, questions: [{question: 'Which client?', choices: [], multi_select: false}]}});
  ctx.change();
  const reply = page.locator('.said-reply').last();
  await expect(async () => {
    await page.clock.fastForward(30000);
    await expect(reply.locator('.chat-turn-status')).toHaveText(`Waiting for your answer until ${at}.`, {timeout: 250});
  }).toPass({timeout: 5000});
  await expect(reply).toContainText('If you do not answer, this work ends.');
  await reply.getByRole('textbox', {name: 'Which client?'}).fill('The bank');
  ctx.setCurrent(a);
  await page.evaluate(id => { location.hash = 'conversation=' + id; }, a);
  await expect(page.locator('.clarify-card')).toHaveCount(0);
  ctx.setCurrent(b);
  await page.evaluate(id => { location.hash = 'conversation=' + id; }, b);
  await expect(reply.getByRole('textbox', {name: 'Which client?'})).toHaveValue('The bank');
  ctx.setOnAnswer(() => ctx.setTurn({state: 'queued', outcome: 'incomplete', answer: '', waiting: 'computer'}));
  await reply.getByRole('button', {name: 'Send answer'}).click();
  await expect(reply.locator('.chat-turn-status')).toHaveText('Waiting for the computer.');
  await expect(page.locator('.clarify-card')).toHaveCount(0);
  expect(ctx.answers).toEqual([{...sent, question: 0, text: 'The bank'}]);
  // Stop run on a waiting routine turn confirms in place and calls cancel with its run id.
  ctx.setTurn({state: 'queued', outcome: 'incomplete', run: runId, answer: '', waiting: 'answer', waits_until: until,
    question: {...question, number: 2, questions: [{question: 'Continue?', choices: [], multi_select: false}]}});
  ctx.change();
  await expect(async () => {
    await page.clock.fastForward(30000);
    await expect(reply.getByRole('button', {name: 'Stop waiting routine run'})).toBeVisible({timeout: 250});
  }).toPass({timeout: 5000});
  await reply.getByRole('button', {name: 'Stop waiting routine run'}).click();
  const stopRunGroup = reply.getByRole('group', {name: 'Confirm run stop'});
  await expect(stopRunGroup).toContainText('Stop this waiting run? Steps it already took are not undone.');
  await stopRunGroup.getByRole('button', {name: 'Stop run'}).click();
  await expect(page.locator('.clarify-card')).toHaveCount(0);
  expect(ctx.getCancels()).toEqual([{run: runId}]);
  // Sign-out clears any in-memory question state and drafts.
  await page.evaluate(() => window.dispatchEvent(new Event('platform-signed-out')));
  await expect(page.locator('.clarify-card')).toHaveCount(0);
});

test('proposed goals require approval, check budget warnings, and resume or clear', async ({page}) => {
  const ctx = await setupRoutinesAndJobs(page);
  const {a, b, list, goalId, decisions} = ctx;
  ctx.releaseOld();
  ctx.setCurrent(b);
  await page.evaluate(id => {location.hash = 'conversation=' + id;}, b);
  // ADR 0316 section 8: a proposed goal shows on its turn and in the panel, and runs only after the member starts it.
  const card = page.locator('.goal-card'), panel = page.locator('#chat-goal');
  await page.addStyleTag({content: script('home.css')});
  await expect(card.or(panel)).toHaveCount(0);
  let goal: Record<string, unknown> = {id: goalId, state: 'proposed', reason: null, objective: 'Move <b>each</b> page', check: 'No page uses old.css.', runs: 0,
    limits: {runs: 10, budget_micros: 5_000_000, wait_seconds: 60}, spent_micros: 0, running: false, next_run: null, ended: null, last: null};
  ctx.setGoal(goal);
  ctx.setJobs([]);
  const again = async () => {
    for (const id of [a, b]) {
      ctx.setCurrent(id);
      await page.evaluate(value => {location.hash = 'conversation=' + value;}, id);
      await expect(page).toHaveURL(new RegExp(id));
      if (id === a) await expect(list.locator('summary')).toHaveText('Old job');
    }
  };
  await again();
  await expect(card).toContainText('Up to 10 runs · up to $5.00');
  await expect(card).toContainText('Done when: No page uses old.css.');
  await expect(card.locator('summary')).toHaveText('Move <b>each</b> page');
  await expect(panel).toContainText('Waiting for you to start it');
  const warning = 'so the budget will not stop it. It stops after 10 runs.';
  await expect(card).toContainText(warning);
  await expect(panel).toContainText(warning);
  ctx.setJobModel('paid');
  await page.clock.fastForward(61_000);
  await expect(card).not.toContainText('has no price');
  await expect(panel).not.toContainText('has no price');
  ctx.setJobModel('free');
  await page.clock.fastForward(61_000);
  await expect(card).toContainText(warning);
  const [said, start] = await Promise.all([panel.locator('.routine-line').last(), panel.getByRole('button', {name: 'Start goal'})]
    .map(part => part.boundingBox()));
  expect(start!.x).toBeGreaterThanOrEqual(said!.x - 1);
  expect(decisions).toEqual([]);
  // Another tab started the goal: Decline on this older card asks only to decline, and the card then shows the goal.
  const proposed = goal;
  goal = {...proposed, state: 'active', runs: 1, running: true};
  ctx.setGoal(goal);
  await card.getByRole('button', {name: 'Decline'}).click();
  await expect(card).toContainText('Working on run 1');
  expect(decisions.splice(0)).toEqual([{conversation: b, goal: goalId, decision: 'decline'}]);
  // A jobs read that fails does not hide what the goal's read found, and external goal changes refresh the card.
  goal = proposed; ctx.setGoal(goal); ctx.setRefuseJobs(true);
  await page.clock.fastForward(15000);
  await expect(panel).toContainText('Waiting for you to start it');
  await expect(card).toContainText('Up to 10 runs · up to $5.00');
  await expect(card.getByRole('button', {name: 'Start goal'})).toHaveCount(1);
  ctx.setRefuseJobs(false);
  await again();
  await card.getByRole('button', {name: 'Start goal'}).click();
  await expect(card).toContainText('Working on run 1');
  await expect(card.getByRole('button')).toHaveCount(0);
  await expect(panel).toContainText('1 of 10 runs · up to $5.00');
  await expect(panel).not.toContainText('has no price');
  await expect(panel.getByRole('button', {name: /^Resume/})).toHaveCount(0);
  // The run itself waits for the model provider, then the goal waits between its runs, and after a day it is blocked.
  const waits_until = Date.now() / 1000 + 600;
  for (const [change, text] of [[{waits_until}, /Waiting for the AI provider, tries again at \d\d:\d\d/],
    [{waits_until, asks: true}, /Waiting for your answer until \d\d:\d\d/],
    [{waits_until, running: false, runs: 0, next_run: waits_until}, /Waiting for the AI provider, tries again at \d\d:\d\d/],
    [{state: 'blocked', reason: 'provider-unavailable', running: false}, 'Blocked: the AI provider refused its runs for a day'],
    [{state: 'blocked', reason: 'provider-refused', running: false}, 'Blocked: the AI provider refused its request']] as const) {
    ctx.setGoal({...goal, state: 'active', runs: 1, running: true, ...change});
    await again();
    await expect(panel).toContainText(text);
    await expect(card).toContainText(text);
    await expect(panel.getByRole('button', {name: /^Clear goal:/})).toBeVisible();
  }
  ctx.setGoal({...goal, state: 'active', runs: 1, running: true});
  goal = {...ctx.getGoal()!, state: 'limited', reason: 'run-limit', runs: 10, running: false, spent_micros: 1_250_000, last: 'Moved 9.'};
  ctx.setGoal(goal);
  await again();
  await expect(panel).toContainText('Stopped: all its runs are used');
  await expect(panel).toContainText('10 of 10 runs · $1.25 of $5.00');
  await expect(panel).toContainText('so the budget will not stop it. It stops after 20 runs.');
  await expect(panel).toContainText('Moved 9.');
  const [text, last] = await Promise.all(['.prompt', 'details.routine-line'].map(name => panel.locator(name).boundingBox()));
  expect(last!.y).toBeGreaterThanOrEqual(text!.y + text!.height);
  await panel.getByRole('button', {name: /^Resume goal:/}).click();
  await expect(panel).toContainText('It can use up to 20 runs and $5.00 in total.');
  await panel.getByRole('button', {name: 'Resume goal', exact: true}).click();
  await expect(panel).toContainText('Working on run 1');
  await expect(card).toContainText('Working on run 1');
  await expect(card.getByRole('button')).toHaveCount(0);
  goal = {...ctx.getGoal()!, state: 'limited', reason: 'budget', runs: 7, limits: {runs: 20, budget_micros: 10_000_000, wait_seconds: 60}, spent_micros: 9_200_000, running: false};
  ctx.setGoal(goal);
  await again();
  await expect(panel).toContainText('Stopped: its budget is used');
  await panel.getByRole('button', {name: /^Resume goal:/}).click();
  await expect(panel).toContainText('It can use up to 20 runs and $15.00 in total.');
  goal = {...ctx.getGoal()!, id: goalId + '-small', limits: {runs: 20, budget_micros: 10_000, wait_seconds: 60}, spent_micros: 9_885};
  ctx.setGoal(goal);
  await again();
  await panel.getByRole('button', {name: /^Resume goal:/}).click();
  await expect(panel).toContainText('It can use up to 20 runs and $0.02 in total.');
  goal = {...ctx.getGoal()!, id: goalId, limits: {runs: 20, budget_micros: 50_000_000, wait_seconds: 60}, spent_micros: 49_000_000};
  ctx.setGoal(goal);
  await again();
  await expect(panel).toContainText('It has used the most that one goal can use.');
  goal = {...ctx.getGoal()!, state: 'limited', reason: 'run-limit', runs: 100, limits: {runs: 100, budget_micros: 5_000_000, wait_seconds: 60}, running: false};
  ctx.setGoal(goal);
  await again();
  await expect(panel).toContainText('It has used the most that one goal can use.');
  await expect(panel.getByRole('button')).toHaveCount(1);
  await panel.getByRole('button', {name: /^Clear goal:/}).click();
  await panel.getByRole('button', {name: 'Clear goal', exact: true}).click();
  await expect(panel).toHaveCount(0);
  await expect(card).toHaveCount(0);
  expect(decisions).toEqual([{conversation: b, goal: goalId, decision: 'start'},
    {conversation: b, goal: goalId, decision: 'resume', runs: 20, budget_micros: 5_000_000},
    {conversation: b, goal: goalId, decision: 'clear'}]);
});

test('the routine + says a routine is made by asking the bot', async ({page}) => {
  await shell(page);
  await page.evaluate(() => {
    const w = window as any;
    w.added = 0; w.quickCalls = []; w.askEdits = []; w.allowQuick = false; w.holdQuick = false;
    const routines = w.PlatformChatView.mountRoutines(document.querySelector('#chat-schedules'),
      {add: () => { w.added += 1; }, cancel: async () => {},
       quickAdd: (conversation: string, sentence: string) => {
         w.quickCalls.push({conversation, sentence});
         if (w.holdQuick) return new Promise(resolve => { w.finishQuick = resolve; });
         return w.allowQuick;
       },
       askEdit: (conversation: string, _item: any, label: string, when: string) => {
         w.askEdits.push({conversation, label, when});
       }});
    routines.update('one', [{id: 'r1', name: 'Morning brief', prompt: 'Summarize inbox.', due: '2027-03-15T13:00:00Z', every_seconds: 86400}]);
    w.routines = routines;
  });
  await expect(page.locator('.routine-hint')).toHaveCount(0);
  await page.locator('#add-routine').click();
  expect(await page.evaluate(() => (window as any).added)).toBe(1);
  await expect(page.locator('.routine-hint')).toHaveText('Routines are made by asking the agent. Finish the request in the message box and send it.');
  // One-sentence input keeps typed text on refusal, blocks double-Enter while pending, and clears on send.
  const input = page.getByLabel('Type what should happen and when');
  await input.fill('  Check inbox every weekday at 9am  ');
  await input.press('Enter');
  await expect(page.getByRole('alert')).toContainText('Your text was kept.');
  await expect(input).toHaveValue('  Check inbox every weekday at 9am  ');
  expect(await page.evaluate(() => (window as any).quickCalls)).toEqual([
    {conversation: 'one', sentence: 'Check inbox every weekday at 9am'},
  ]);
  await page.evaluate(() => { (window as any).holdQuick = true; (window as any).allowQuick = true; });
  await input.press('Enter');
  await input.press('Enter');
  expect(await page.evaluate(() => (window as any).quickCalls.length)).toBe(2);
  await page.evaluate(() => (window as any).finishQuick(true));
  await expect(input).toHaveValue('');
  await expect(page.locator('.routine-quick-error')).toHaveCount(0);
  // "Ask agent to edit" passes plain-text label and schedule without sending.
  await page.getByRole('button', {name: 'Ask agent to edit: Morning brief'}).click();
  const askEdits = await page.evaluate(() => (window as any).askEdits);
  expect(askEdits.length).toBe(1);
  expect(askEdits[0].conversation).toBe('one');
  expect(askEdits[0].label).toBe('Morning brief');
  expect(askEdits[0].when).toContain('Daily');
  // Another conversation does not inherit the hint.
  await page.evaluate(() => (window as any).routines.update('two', []));
  await expect(page.locator('.routine-hint')).toHaveCount(0);
});
