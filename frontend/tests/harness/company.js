/* Test harness, not served (ADR 0084 step 4b): it wires the bundle onto a synthetic
 * fixture page the way the removed template page did. */
/* The server owns membership authorization; React owns display and native forms. */
(() => {
    const overview = document.getElementById('company-overview-view');
    if (!overview || !window.PlatformChatView?.mountCompany) return;
    const view = window.PlatformChatView.mountCompany(overview,
        document.getElementById('company-people-view'),
        JSON.parse(document.getElementById('company-data').textContent),
        document.querySelector('#csrf-source input').value);
    window.addEventListener('platform-signed-out', () => view.clear());
})();
/* The Security tab mounts the Security page's settings without its page chrome. */
(() => {
    const target = document.getElementById('company-security-view');
    if (!target || !window.PlatformChatView?.mountSecurity) return;
    const view = window.PlatformChatView.mountSecurity(target,
        JSON.parse(document.getElementById('security-data').textContent),
        document.querySelector('#csrf-source input').value);
    window.addEventListener('platform-signed-out', () => view.clear());
})();
