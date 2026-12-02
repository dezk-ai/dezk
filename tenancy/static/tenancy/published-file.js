/* ADR 0280: the loader of a shared file's page; the chat's renderers live in the bundle. */
(() => {
    const root = document.getElementById('published-file');
    const data = JSON.parse(document.getElementById('published-file-data').textContent);
    // The browser's print dialog also offers Save as PDF.
    document.getElementById('published-print').addEventListener('click', () => window.print());
    if (!window.PlatformChatView?.mountSharedFile) {
        root.textContent = 'The file could not open. Reload the page to try again.';
        return;
    }
    window.PlatformChatView.mountSharedFile(root, data);
})();
