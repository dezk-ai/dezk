/* The standalone shell's loader (ADR 0084): the application lives in the bundle. */
(() => {
    const root = document.getElementById('app-root');
    if (!window.PlatformChatView?.startApp) {
        root.textContent = 'The application could not load. Reload the page to try again.';
        return;
    }
    window.PlatformChatView.startApp(root, {
        bootstrap: root.dataset.bootstrap, loginUrl: root.dataset.loginUrl,
        csrf: document.querySelector('#csrf-source input').value,
    });
})();
