/* Test harness, not served (ADR 0084 step 4b): it wires the bundle onto a synthetic
 * fixture page the way the removed template page did. */
(() => {
    const root = document.getElementById('connector-catalog-view');
    if (!root || !window.PlatformChatView?.mountConnectorCatalog) return;
    const csrf = document.querySelector('#csrf-source input').value;
    let view = null;
    const mount = data => { view = window.PlatformChatView.mountConnectorCatalog(root, data, csrf); };
    window.addEventListener('platform-signed-out', () => view?.clear());
    const inline = document.getElementById('connector-catalog-data');
    if (inline) mount(JSON.parse(inline.textContent));
})();
