/* Test harness, not served (ADR 0084 step 4b): it wires the bundle onto a synthetic
 * fixture page the way the removed template page did. */
/* Native POST handlers remain authoritative for model and key changes. */
(() => {
    const container = document.getElementById('model-setup-view');
    if (!container || !window.PlatformChatView?.mountModelsPage) return;
    const csrf = document.querySelector('#csrf-source input').value;
    const view = window.PlatformChatView.mountModelsPage(container, {
        models: JSON.parse(document.getElementById('models-data').textContent),
        setup: JSON.parse(document.getElementById('model-setup-data').textContent),
        saved: 'Saved company model', savedStatus: {text: 'Deployment default', tone: 'ok'}}, csrf);
    let cleared = false;
    window.addEventListener('platform-signed-out', () => {
        if (cleared) return;
        cleared = true;
        view.clear();
    });
})();
