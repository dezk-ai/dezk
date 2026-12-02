/* Test harness, not served (ADR 0084 step 4b): it wires the bundle onto a synthetic
 * fixture page the way the removed template page did. */
/* Render the credential-free snapshot; all writes retain native server forms. */
(() => {
    const container = document.getElementById('connections-view');
    if (!container || !window.PlatformChatView?.mountConnections) return;
    const view = window.PlatformChatView.mountConnections(container,
        JSON.parse(document.getElementById('connections-data').textContent),
        document.querySelector('#csrf-source input').value);
    // Closing the drawer discards partially entered credentials, never stores them.
    const drawer = document.getElementById('connectors');
    const observer = new MutationObserver(() => {if (drawer.hidden) view.reset();});
    observer.observe(drawer, {attributes: true, attributeFilter: ['hidden']});
    window.addEventListener('platform-signed-out', () => {observer.disconnect(); view.clear();});
    window.addEventListener('pagehide', () => view.reset());
})();
