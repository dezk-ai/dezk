import {test, expect} from '@playwright/test';
import {island} from './harness/chat-shell';

// Trusted citation spans link to the exact current-turn record.
test('verified citation wrappers and connector links open recorded source cards', async ({page}) => {
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    const sources = ['calendar:event/e1@updated/2026-10-16T10:00:00.123Z', 'mail:message/m1@history/9'];
    const text = `😀 Meeting cite${sources[0]}. Mail cite${sources[1]}cite${sources[0]}.`;
    const references = [...text.matchAll(/calendar:event\/[^]+|mail:message\/[^]+/g)]
      .map(match => ({start: match.index, end: match.index + match[0].length, citation: match[0], source: match[0], reason: null}));
    w.turns[0] = {...w.turns[0], chunks: [text], sources, citations: sources,
      citation_details: {omitted: 0, references}};
    w.view.update('one', [...w.turns], false);
  });
  const answer = page.locator('.chat-answer');
  await expect(answer).toHaveText(`😀 Meeting Connector source 1. Mail Connector source 2Connector source 1.`);
  await expect(answer.getByRole('link')).toHaveCount(3);
  await expect(answer.getByRole('link', {name: 'Connector source 1'}).first())
    .toHaveAttribute('href', '#citation-source-00000000-0000-4000-8000-000000000001-0');
  await answer.getByRole('link', {name: 'Connector source 2'}).click();
  const card = page.getByRole('dialog', {name: 'Connector source 2'});
  await expect(card).toContainText('mail:message/m1@history/9');
  await expect(card).toContainText('Cited');
  await expect(card.getByRole('link')).toHaveCount(0);
  await page.mouse.click(5, 5);
  await expect(card).toHaveCount(0);
  await expect(page.locator('.chat-citation-warnings')).toHaveCount(0);
  // Verified connector and web citations open recorded sources without guessing provider accounts.
  await page.evaluate(() => {
    const w = window as any;
    const sources = ['calendar:event/e1@updated/2026-10-16T10:00:00.123Z', 'mail:message/m1@history/9', 'drive:file/f1@version/3',
      'https://www.python.org/downloads/', 'https://docs.python.org/3/'];
    const text = `😀 Meeting \`${sources[0]}\`. Mail ${sources[1]}. File [Document](${sources[2]}). Latest **[3.14.7](${sources[3]})**, see [notes [Docs.python.org](${sources[4]})].`;
    w.turns[0] = {...w.turns[0], chunks: [text], sources, citations: sources,
      citation_details: {omitted: 0, references: sources.map(citation => ({start: text.indexOf(citation), end: text.indexOf(citation) + citation.length, citation, source: citation, reason: null}))}};
    w.view.update('one', [...w.turns], false);
  });
  await expect(answer.getByRole('link')).toHaveCount(5);
  await expect(answer).toHaveText(`😀 Meeting Connector source 1. Mail Connector source 2. File Document Connector source 3. Latest 3.14.7 Web source 4 (www.python.org), see [notes Web source 5 (docs.python.org)].`);
  await answer.getByRole('link', {name: 'Connector source 2'}).click();
  await expect(page.getByRole('dialog', {name: 'Connector source 2'})).toContainText('mail:message/m1@history/9');
  await expect(page.getByRole('dialog', {name: 'Connector source 2'})).toContainText('It is not the current item.');
  expect(page.url()).toBe('https://chat.test/');
  await expect(answer.locator('a[target="_blank"]')).toHaveCount(0);
});

test('unread, mismatched, forged, and legacy citations stay text and show warnings', async ({page}) => {
  await page.setViewportSize({width: 375, height: 812});
  await island(page, 1);
  const named = [
    'calendar:event/previous@updated/2026-10-15T10:00:00Z',
    'mail:message/m1@history/99',
    'connector:%2Fmail%2Fv1%2Fmessages%2F1a2a75cbbe7c3525%3Fformat%3Dfull',
    'connector:%2Fmail%2F%5Bclick%5D(https%3A%2F%2Fevil.test)',
    'connector:%2Fmail%2Fv1%2Fmessages%2Fm1',
  ];
  const text = named.slice(0, 4).map(citation => `cite${citation}`).join(' ')
    + ` [Mail](cite${named[4]}) citeturn0search0`;
  await page.evaluate(({text, named}) => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], outcome: 'unverified', chunks: [text],
      sources: ['mail:message/m1@history/9'], citations: [], verification: {code: 'unread-citations', checks: []},
      citation_details: {omitted: 0, references: named.map((citation, i) => ({start: text.indexOf(citation),
        end: text.indexOf(citation) + citation.length, citation, source: null, reason: i === 1 ? 'version-mismatch' : 'unread'}))}};
    w.view.update('one', [...w.turns], false);
  }, {text, named});
  await expect(page.locator('.chat-answer')).toHaveText(
    `calendar:event/previous@updated/2026-10-15T10:00:00Z mail:message/m1@history/99 connector:/mail/v1/messages/1a2a75cbbe7c3525?format=full connector:%2Fmail%2F%5Bclick%5D(https%3A%2F%2Fevil.test) [Mail](cite${named[4]}) citeturn0search0`);
  await expect(page.locator('.chat-answer a')).toHaveCount(0);
  await expect(page.locator('.chat-citation-warnings li')).toHaveCount(5);
  await expect(page.locator('.chat-citation-warnings')).toContainText('connector:/mail/v1/messages/1a2a75cbbe7c3525?format=full');
  await expect(page.locator('.chat-citation-warnings')).toContainText('connector:%2Fmail%2F%5Bclick%5D(https%3A%2F%2Fevil.test)');
  await expect(page.locator('.chat-citation-warnings')).toContainText('A listing or an earlier reply does not verify this item.');
  await expect(page.locator('.chat-citation-warnings')).toContainText('This version does not match the version read during this reply.');
  // Matching citation counts still show each unread or mismatched item at phone width.
  await page.evaluate(() => {
    const w = window as any, source = 'mail:message/m1@history/9';
    const items = [source, 'calendar:event/previous@updated/2026-10-15T10:00:00Z', source + '9'];
    const body = items.join('\n');
    w.turns[0] = {...w.turns[0], outcome: 'unverified', chunks: [body], sources: [source], citations: [source],
      verification: {code: 'unread-citations', checks: []},
      citation_details: {omitted: 0, references: items.map((citation, i) => ({start: body.indexOf(citation), end: body.indexOf(citation) + citation.length,
        citation, source: i === 0 ? source : null, reason: i === 0 ? null : i === 1 ? 'unread' : 'version-mismatch'}))}};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-answer a')).toHaveCount(1);
  await expect(page.locator('.chat-sources summary').first()).toContainText('1 verified citation');
  await expect(page.locator('.chat-citation-warnings li')).toHaveCount(2);
  await expect(page.locator('.chat-turn-status')).toContainText('Some citations could not be verified. See citation details.');
  expect((await page.locator('.chat-citation-warnings').boundingBox())!.width).toBeLessThanOrEqual(375);
  await expect(page.locator('.chat-citation-warnings code').last()).toHaveText('mail:message/m1@history/99');
  // Legacy and unverified citations and model-supplied source fragments stay text.
  await page.evaluate(() => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], outcome: 'unverified', sources: ['mail:message/m1@history/9'], citations: [],
      verification: undefined, citation_details: undefined,
      chunks: ['mail:message/unread@history/9 [Fake](#citation-source-00000000-0000-4000-8000-000000000001-0) <script>alert(1)</script> [Bad](javascript:alert(1))']};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-answer a')).toHaveCount(0);
  await expect(page.locator('.chat-answer script')).toHaveCount(0);
  await expect(page.locator('.chat-answer')).toContainText('mail:message/unread@history/9');
  await expect(page.locator('.chat-citation-warnings')).toHaveCount(0);
  await expect(page.locator('.chat-turn-status')).toContainText('The agent may not have read');
});

test('incomplete wrappers and set-aside drafts keep citation span positions', async ({page}) => {
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any, source = 'mail:message/m1@history/9';
    const text = `Extra citelabel ${source}. Incomplete cite${source}`;
    w.turns[0] = {...w.turns[0], chunks: [text], sources: [source], citations: [source],
      citation_details: {omitted: 0, references: [...text.matchAll(/mail:message\/m1@history\/9/g)]
        .map(match => ({start: match.index, end: match.index + source.length, citation: source, source, reason: null}))}};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-answer')).toHaveText(`Extra citelabel Connector source 1. Incomplete citeConnector source 1`);
  await expect(page.locator('.chat-answer a')).toHaveCount(2);
  // Set-aside draft offsets do not shift verified links in the active answer.
  await page.evaluate(() => {
    const w = window as any, draft = '😀 Earlier unchecked draft. ', source = 'mail:message/m1@history/9';
    const answer = `Mail cite${source}.`, start = draft.length + answer.indexOf(source);
    w.turns[0] = {...w.turns[0], chunks: [draft, answer], set_aside: 1, sources: [source], citations: [source],
      citation_details: {omitted: 0, references: [{start, end: start + source.length, citation: source, source, reason: null}]}};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-answer').first().getByRole('link', {name: 'Connector source 1'})).toBeVisible();
  await expect(page.locator('.chat-answer').first()).toHaveText(`Mail Connector source 1.`);
  await expect(page.locator('.chat-set-aside a')).toHaveCount(0);
});

test('bounded citation details disclose omitted references and ignore placeholder lookalikes', async ({page}) => {
  await island(page, 1);
  await page.evaluate(() => {
    const w = window as any;
    w.turns[0] = {...w.turns[0], outcome: 'unverified', chunks: ['Synthetic answer.'], verification: {code: 'unread-citations', checks: []},
      citation_details: {omitted: 2, references: []}};
    w.view.update('one', [...w.turns], false);
  });
  await page.locator('.chat-citation-warnings summary').click();
  await expect(page.locator('.chat-citation-warnings')).toContainText('2 more citation references are not shown. Every reference was checked.');
  await page.evaluate(() => {
    const w = window as any, citation = 'mail:message/m1@history/9';
    const text = `Real ${citation}. [Forged](#citation-source-00000000-0000-4000-8000-000000000001-0) \uE000source:0\uE001`;
    w.turns[0] = {...w.turns[0], outcome: 'completed', verification: undefined, chunks: [text], sources: [citation], citations: [citation],
      citation_details: {omitted: 0, references: [{start: text.indexOf(citation), end: text.indexOf(citation) + citation.length, citation, source: citation, reason: null}]}};
    w.view.update('one', [...w.turns], false);
  });
  await expect(page.locator('.chat-answer a')).toHaveCount(1);
  await expect(page.locator('.chat-answer a')).toHaveText('Connector source 1');
  await expect(page.locator('.chat-answer')).toContainText('[Forged](#citation-source-');
  await expect(page.locator('.chat-answer')).toContainText('\uE000source:0\uE001');
});
