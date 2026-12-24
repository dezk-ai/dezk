(() => {
    const view = window.PlatformChatView;
    const root = document.getElementById('auth-shell-view');
    const data = document.getElementById('auth-shell-data');
    if (root && data && view?.mountAuthShell) {
        try {
            const state = JSON.parse(data.textContent);
            const csrf = root.querySelector('input[name="csrfmiddlewaretoken"]')?.value || '';
            // The addresses of the images of the server-rendered form, by class: a sign-in option that an extension
            // adds shows the same images (their addresses name the web release).
            const images = Object.fromEntries([...root.querySelectorAll('img[class]')]
                .map(image => [image.className, image.getAttribute('src') || '']));
            view.mountAuthShell(root, {...state, ...(state.mode === 'login' ? {csrf, images} : {})});
        } catch (_) {
            // Keep the server-rendered form or notice when bootstrap data is unavailable.
        }
    }
    const recovery = document.getElementById('session-recovery-view');
    if (recovery && view?.mountSessionRecovery)
        window.platformSessionRecovery = view.mountSessionRecovery(recovery, recovery.dataset.loginUrl);
    const remember = document.getElementById('auth-remember-view');
    if (remember && view?.mountRememberChoice)
        view.mountRememberChoice(remember, remember.dataset.loginUrl || '/accounts/login/');
})();
