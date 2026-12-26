import {test, expect, type Page, bootstrap as shellBootstrap, start as shellStart, openAccount} from './harness/app-shell';

// The About box. Synthetic shell; no Django, model, guest or credentials.
const BUILD = {version: '0.1.0', build: '10280', commit: '2e98a16f8', built_at: '2026-10-20T13:03:46Z'};

function bootstrap(overrides: Record<string, unknown> = {}): any {
  return shellBootstrap({
    account: {email: 'pat@example.com', memberships: [
      {id: 'm1', organization: 'Fixture Company', role: 'Member', selected: true},
      {id: 'm2', organization: 'Other Private Company', role: 'Security administrator', selected: false}],
      logout_url: '/accounts/logout/', vm_recovery_url: null},
    about: {product: 'Dezk', description: 'AI assistants that work with your company’s tools under your company’s own controls.',
      copyright: '© 2026 Equ Digital Inc.', notices_url: '/notices/?client=standalone', build: {...BUILD},
      person: {name: 'Pat Member', email: 'pat@example.com'}, company: 'Fixture Company', roles: ['Member']},
    shell: {chat: false, desktop: {configured: false, renewable: false, locked_down: false, provisioned: false, state: ''},
      settings: false, company_tabs: [], company_tab_labels: {},
      company_tab: 'overview', models_task: 'choose', models_current_label: '', model_selection_available: true},
    ...overrides,
  });
}

async function start(page: Page, data: unknown, {clipboard = true} = {}) {
  await page.addInitScript(enabled => {
    (window as any).copiedText = null;
    if (enabled) Object.defineProperty(navigator, 'clipboard', {configurable: true,
      value: {writeText: async (value: string) => { (window as any).copiedText = value; }}});
    else Object.defineProperty(navigator, 'clipboard', {configurable: true, value: undefined});
  }, clipboard);
  await shellStart(page, {data});
  await expect(page.locator('#account-button')).toBeAttached();
}

async function openFromAccount(page: Page) {
  await openAccount(page);
  // About Dezk is on the Account pane's Help and about page.
  await page.locator('#account-row-help').click();
  await page.locator('#account-about').click();
  const dialog = page.getByRole('dialog', {name: 'About Dezk'});
  await expect(dialog).toBeVisible();
  return dialog;
}

test('a member with no administrator role opens About and sees the server values', async ({page}) => {
  const values: any = bootstrap();
  values.account.privacy_url = '/privacy/';
  await start(page, values);
  // The one policy page, from the account menu and from Account › Privacy.
  await page.locator('#account-button').click();
  await expect(page.locator('#account-menu-privacy')).toHaveAttribute('href', '/privacy/');
  await page.keyboard.press('Escape');
  await openAccount(page);
  await page.locator('#account-row-privacy').click();
  const privacy = page.locator('#account-page-privacy');
  await expect(privacy.getByRole('link', {name: 'Privacy policy'})).toHaveAttribute('href', '/privacy/');
  await expect(privacy).toContainText('Contact your company administrator');
  await start(page, values);
  const dialog = await openFromAccount(page);
  await expect(dialog.locator('#about-version')).toHaveText('0.1.0');
  await expect(dialog.locator('#about-build')).toHaveText('10280');
  await expect(dialog.locator('#about-commit')).toHaveText('2e98a16f8');
  await expect(dialog.locator('#about-built')).toHaveText('2026-10-20 13:03:46Z');
  await expect(dialog.locator('#about-person')).toContainText('Pat Member');
  await expect(dialog.locator('#about-person')).toContainText('pat@example.com');
  await expect(dialog.locator('#about-company')).toHaveText('Fixture Company');
  await expect(dialog.locator('#about-roles')).toHaveText('Member');
  await expect(dialog.locator('#about-copyright')).toHaveText('© 2026 Equ Digital Inc.');
  await expect(dialog.getByRole('link', {name: 'Third-party notices'})).toHaveAttribute('href', '/notices/?client=standalone');
  // The member's other company is in the account switcher, never in the box.
  await expect(dialog).not.toContainText('Other Private Company');
  await dialog.getByRole('button', {name: 'Close', exact: true}).last().click();
  await expect(dialog).toBeHidden();
});

test('missing build data reads Not recorded and is never guessed', async ({page}) => {
  const data = bootstrap();
  (data.about as any).build = {version: 'Not recorded', build: 'Not recorded', commit: 'Not recorded', built_at: 'Not recorded'};
  await start(page, data);
  const dialog = await openFromAccount(page);
  for (const id of ['version', 'build', 'commit', 'built']) await expect(dialog.locator('#about-' + id)).toHaveText('Not recorded');
  // An older server that sends no About data at all.
  const older = bootstrap();
  delete (older as any).about;
  await page.unrouteAll({behavior: 'ignoreErrors'});
  await start(page, older);
  const again = await openFromAccount(page);
  await expect(again.locator('#about-version')).toHaveText('Not recorded');
  await expect(again.locator('#about-commit')).toHaveText('Not recorded');
});

test('Copy details copies the version, build, commit, company and time', async ({page}) => {
  await start(page, bootstrap());
  const dialog = await openFromAccount(page);
  await dialog.getByRole('button', {name: 'Copy details'}).click();
  await expect(dialog.locator('#about-copy-status')).toHaveText('Copied. Paste it into your support request.');
  const copied: string = await page.evaluate(() => (window as any).copiedText);
  const lines = copied.split('\n');
  expect(lines.slice(0, 6)).toEqual(['Dezk', 'Version: 0.1.0', 'Build: 10280', 'Commit: 2e98a16f8', 'Built: 2026-10-20T13:03:46Z',
    'Company: Fixture Company']);
  expect(lines[6]).toMatch(/^Time: \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/);
  expect(lines).toHaveLength(7);
  expect(copied).not.toContain('pat@example.com');
});

test('without clipboard access the details are shown selected for the member to copy', async ({page}) => {
  await start(page, bootstrap(), {clipboard: false});
  const dialog = await openFromAccount(page);
  await dialog.getByRole('button', {name: 'Copy details'}).click();
  const text = dialog.locator('#about-details-text');
  await expect(text).toBeVisible();
  await expect(text).toBeFocused();
  expect(await text.inputValue()).toContain('Commit: 2e98a16f8');
  expect(await text.evaluate((element: HTMLTextAreaElement) => element.selectionEnd - element.selectionStart))
    .toBe(await text.evaluate((element: HTMLTextAreaElement) => element.value.length));
});

test('Go to opens About', async ({page}) => {
  await start(page, bootstrap());
  await page.locator('#go-to').click();
  await page.getByRole('combobox', {name: 'Go to an agent, room or page'}).fill('about');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('dialog', {name: 'About Dezk'})).toBeVisible();
  await expect(page.locator('#about-version')).toHaveText('0.1.0');
});

/* WCAG relative luminance contrast of two computed rgb() colours. */
function contrast(foreground: string, background: string) {
  const luminance = (value: string) => {
    const [r, g, b] = value.match(/[\d.]+/g)!.slice(0, 3).map(Number).map(channel => {
      const c = channel / 255;
      return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const [light, dark] = [luminance(foreground), luminance(background)].sort((a, b) => b - a);
  return (light + 0.05) / (dark + 0.05);
}

test('About is readable on a phone in each colour scheme', async ({page}) => {
  await page.setViewportSize({width: 390, height: 780});
  for (const theme of ['dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast']) {
    const data = bootstrap();
    data.member.appearance.theme = theme;
    await page.unrouteAll({behavior: 'ignoreErrors'});
    await start(page, data);
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
    await page.getByRole('navigation', {name: 'Sections'}).getByRole('button', {name: 'More'}).click();
    await page.locator('#phone-more-about').click();
    const dialog = page.getByRole('dialog', {name: 'About Dezk'});
    await expect(dialog).toBeVisible();
    await expect(dialog.locator('#about-company')).toHaveText('Fixture Company');
    const measured = await dialog.evaluate(element => {
      const style = (selector: string) => getComputedStyle(element.querySelector(selector)!);
      const box = element.getBoundingClientRect();
      return {background: getComputedStyle(element).backgroundColor, text: style('#about-company').color,
        muted: style('.about-facts dt').color, link: style('#about-notices').color, radius: getComputedStyle(element).borderRadius,
        left: box.left, right: box.right, overflow: element.scrollWidth - element.clientWidth, viewport: innerWidth,
        pageWidth: document.documentElement.scrollWidth};
    });
    expect(measured.left, theme).toBeGreaterThanOrEqual(0);
    expect(measured.right, theme).toBeLessThanOrEqual(measured.viewport);
    expect(measured.overflow, theme).toBeLessThanOrEqual(0);
    expect(measured.pageWidth, theme).toBeLessThanOrEqual(measured.viewport);
    expect(measured.radius, theme).toBe('0px');
    expect(contrast(measured.text, measured.background), theme).toBeGreaterThanOrEqual(4.5);
    expect(contrast(measured.muted, measured.background), theme).toBeGreaterThanOrEqual(4.5);
    expect(contrast(measured.link, measured.background), theme).toBeGreaterThanOrEqual(4.5);
    const copy = dialog.getByRole('button', {name: 'Copy details'});
    expect((await copy.boundingBox())!.height, theme).toBeGreaterThanOrEqual(44);
  }
});
