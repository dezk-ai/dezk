/* Test harness, not served (ADR 0084 step 4b): it wires the bundle onto a synthetic
 * fixture page the way the removed template page did. */
(() => {
    /* The desktop session controller lives in the bundle
     * (frontend/src/desktop-controller.ts, ADR 0084 standalone entry); this
     * file hands it this page's elements and wires the page's drawers. The
     * phone navigation dialog and VM recovery controls also come from the
     * bundle, shared with the standalone application. */
    window.PlatformChatView?.wireMobileNavigation?.();
    const recovery = document.getElementById('vm-recovery');
    if (recovery && window.PlatformChatView?.mountVmRecovery)
        window.PlatformChatView.mountVmRecovery(recovery, document.querySelector('#csrf-source input').value);
    const frame = document.getElementById('desktop-frame');
    const legacy = {
        connect: document.getElementById('connect-desktop'),
        status: document.getElementById('desktop-status'), error: document.getElementById('desktop-error'),
        note: document.getElementById('desktop-note'), shortcuts: document.getElementById('desktop-shortcuts'),
    };
    const available = !legacy.connect?.disabled;
    const controlsRoot = document.getElementById('desktop-controls-view');
    if (!window.PlatformChatView?.startDesktop) {
        if (legacy.status) legacy.status.textContent = 'Unavailable';
        if (legacy.connect) legacy.connect.disabled = true;
    } else window.PlatformChatView.startDesktop({
        frame, placeholder: document.getElementById('desktop-placeholder'),
        controlsRoot: window.PlatformChatView.mountDesktopControls ? controlsRoot : null,
        legacy,
        clipboard: {controls: document.getElementById('desktop-clipboard'),
            copy: document.getElementById('copy-from-desktop'), paste: document.getElementById('paste-to-desktop'),
            terminal: document.getElementById('paste-to-terminal'), status: document.getElementById('desktop-clipboard-status')},
        watch: document.getElementById('watch-bot'),
        csrf: document.querySelector('#csrf-source input').value,
        available,
        initialStatus: legacy.status?.textContent === 'Not set up yet' ? 'Not set up yet' : available ? 'Computer off' : 'Unavailable',
        initialCaption: document.getElementById('screen-caption')?.textContent || 'Your computer\'s screen',
        initialNote: legacy.note?.textContent || '',
        expandScreen: on => expandScreen(on),
        caption: text => { const caption = document.getElementById('screen-caption'); if (caption) caption.textContent = text; },
    });
    // The redesigned page's drawers (connections, account, bots), the right
    // panel's collapse and the screen thumbnail's zoom. A fixture page
    // without these elements has nothing to wire.
    const app = document.getElementById('app'), scrim = document.getElementById('scrim');
    const drawers = [...document.querySelectorAll('.drawer')];
    let drawerOpener = null;
    function closeDrawers(restoreFocus = false) {
        const wasOpen = drawers.some(drawer => !drawer.hidden);
        for (const drawer of drawers) drawer.hidden = true;
        if (scrim) scrim.hidden = true;
        if (restoreFocus && wasOpen) {
            const target = drawerOpener?.getClientRects().length ? drawerOpener : document.getElementById('open-navigation');
            target?.focus();
        }
    }
    function openDrawer(id) {
        const drawer = document.getElementById(id);
        if (!drawer) return;
        drawerOpener = document.activeElement;
        closeDrawers(); drawer.hidden = false; if (scrim) scrim.hidden = false;
        drawer.querySelector('input,button.secondary,select,textarea')?.focus?.();
    }
    for (const [button, drawer] of [['alerts-button', 'alerts'], ['plugins-button', 'connectors'], ['account-button', 'account'], ['new-bot', 'chat-bots'],
                                    ['settings-button', 'settings']])
        document.getElementById(button)?.addEventListener('click', () => openDrawer(drawer));
    document.addEventListener('platform-open-skills', () => openDrawer('chat-skills'));
    // docs/editions.md: the drawer opener, for the drawers that an extension's specs add to this page.
    window.harnessOpenDrawer = openDrawer;
    function panelView(id) {
        for (const button of document.querySelectorAll('#panel-view-switch button')) {
            const active = button.getAttribute('aria-controls') === id;
            button.setAttribute('aria-pressed', String(active));
            const section = document.getElementById(button.getAttribute('aria-controls'));
            if (section) section.hidden = !active;
        }
    }
    window.addEventListener('platform:bot-edit', () => {
        closeDrawers(); panelView('chat-bot-edit');
        app?.classList.remove('panel-hidden'); app?.classList.add('panel-shown');
    });
    document.getElementById('open-settings')?.addEventListener('click', () => window.dispatchEvent(new CustomEvent('platform:bot-edit')));
    for (const button of document.querySelectorAll('#panel-view-switch button')) button.addEventListener('click', () => {
        const id = button.getAttribute('aria-controls');
        if (id === 'chat-bot-edit') window.dispatchEvent(new CustomEvent('platform:bot-edit'));
        else panelView(id);
    });
    for (const drawer of drawers) drawer.querySelector('[data-close]')?.addEventListener('click', () => closeDrawers(true));
    scrim?.addEventListener('click', () => closeDrawers(true));
    // The rail stays above the scrim: choosing a bot while a drawer is open
    // switches to it and closes the drawer in one click (it once took two).
    document.getElementById('bot-list')?.addEventListener('click', event => { if (event.target.closest('button')) closeDrawers(); });
    document.addEventListener('keydown', event => { if (event.key === 'Escape') { closeDrawers(true); screen?.classList.remove('expanded'); } });
    const screen = document.getElementById('screen');
    function expandScreen(on) { screen?.classList.toggle('expanded', on); }
    screen?.addEventListener('click', event => {
        if (event.target.closest('button')) return;
        if (!frame.hidden) expandScreen(!screen.classList.contains('expanded'));
    });
})();
