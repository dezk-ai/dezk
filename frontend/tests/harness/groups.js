/* Test harness, not served (ADR 0084 step 4b): it wires the bundle onto a synthetic
 * fixture page the way the removed template page did. */
(() => {
    const container = document.getElementById('company-groups-view');
    const data = document.getElementById('groups-data');
    if (!container || !data || !window.PlatformChatView?.mountGroups) return;
    const snapshot = JSON.parse(data.textContent);
    if (!snapshot) return;
    const csrf = document.querySelector('#csrf-source input').value;
    // The app records the bootstrap's feature groups before it mounts a page (docs/editions.md).
    if (window.groupsFeatures) window.PlatformChatView.setFeatures(window.groupsFeatures);
    // A test that leaves a feature group out leaves out its offered slot entries too (docs/editions.md).
    if (window.groupsOffered) window.PlatformChatView.offerSlots(window.groupsOffered);
    const view = window.PlatformChatView.mountGroups(container, snapshot, csrf);
    let cleared = false;
    window.addEventListener('platform-signed-out', () => {
        if (cleared) return;
        cleared = true;
        view.clear();
    });
})();
