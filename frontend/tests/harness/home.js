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
    const alertRoot = document.getElementById('alert-history-root');
    if (alertRoot && window.PlatformChatView?.mountAlertCenter) {
        window.PlatformChatView.mountAlertCenter(alertRoot, document.querySelector('#csrf-source input').value, count => {
            const button = document.getElementById('alerts-button'), badge = document.getElementById('alert-nav-count');
            if (button) {
                button.setAttribute('aria-label', count ? `Alerts · ${count} unread` : 'Alerts');
            }
            if (badge) { badge.hidden = !count; badge.textContent = count > 99 ? '99+' : String(count); }
        });
    }
    const alertSettings = document.getElementById('alert-settings-root');
    if (alertSettings && window.PlatformChatView?.mountAlertSettings)
        window.PlatformChatView.mountAlertSettings(alertSettings, document.querySelector('#csrf-source input').value);
    if (typeof URLSearchParams !== 'undefined' && typeof location !== 'undefined' &&
            new URLSearchParams(location.search).has('alert') && window.PlatformChatView?.resolveAlert) {
        void window.PlatformChatView.resolveAlert(location.search).then(route => {
            const url = new URL(location.href);
            url.searchParams.delete('alert');
            history.replaceState(null, '', url.pathname + url.search + url.hash);
            if (route === 'drawer=alerts') openDrawer('alerts');
            else if (route === 'drawer=connectors') openDrawer('connectors');
            else if (route?.startsWith('conversation=')) location.hash = route;
        });
    }
    for (const drawer of drawers) drawer.querySelector('[data-close]')?.addEventListener('click', () => closeDrawers(true));
    scrim?.addEventListener('click', () => closeDrawers(true));
    // The rail stays above the scrim: choosing a bot while a drawer is open
    // switches to it and closes the drawer in one click (it once took two).
    document.getElementById('bot-list')?.addEventListener('click', event => { if (event.target.closest('button')) closeDrawers(); });
    document.addEventListener('keydown', event => { if (event.key === 'Escape') { closeDrawers(true); screen?.classList.remove('expanded'); } });
    if (document.getElementById('connector-notice')) openDrawer('connectors');  // a consent or revocation just landed
    // A company save just landed; a connector action's result is shown on its card.
    // Only a one-time notice opens Admin on load; its sections' own status
    // lines (a loading placeholder, a count) are always there.
    if (document.querySelector('#settings .settings-notice') || document.getElementById('connector-result')) openDrawer('settings');
    // The Company drawer's tabs (Overview, Models, Connectors, Network, People; ADR 0076), each rendered only for a role that may act on it.
    for (const tab of document.querySelectorAll('#settings .tab')) tab.addEventListener('click', () => {
        for (const other of document.querySelectorAll('#settings .tab')) other.classList.toggle('active', other === tab);
        for (const panel of document.querySelectorAll('#settings .tab-panel')) panel.hidden = panel.id !== tab.dataset.tab;
    });
    document.getElementById('collapse-panel')?.addEventListener('click', () => {
        app?.classList.add('panel-hidden'); app?.classList.remove('panel-shown');
    });
    // The collapse control lives in the panel it hides; the header's button
    // brings the panel back (and shows it on a narrow window).
    document.getElementById('show-panel')?.addEventListener('click', () => {
        app?.classList.remove('panel-hidden'); app?.classList.add('panel-shown');
    });
    const screen = document.getElementById('screen');
    function expandScreen(on) { screen?.classList.toggle('expanded', on); }
    screen?.addEventListener('click', event => {
        if (event.target.closest('button')) return;
        if (!frame.hidden) expandScreen(!screen.classList.contains('expanded'));
    });
    document.getElementById('expand-screen')?.addEventListener('click', () => expandScreen(true));
    document.getElementById('shrink-screen')?.addEventListener('click', () => expandScreen(false));
    // The panel's Release computer control sits under the expanded screen
    // (ADR 0110 amendment 2026-10-02); this button forwards to it.
    document.getElementById('release-desktop-expanded')?.addEventListener('click', () => {
        document.getElementById('release-desktop')?.click();
        expandScreen(false);
    });
})();
