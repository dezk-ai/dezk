/* Test harness, not served (ADR 0084 step 4b): it wires the bundle onto a synthetic
 * fixture page the way the removed template page did. */
/* The template page's chat wiring. The controller lives in the bundle
 * (frontend/src/chat-controller.ts, ADR 0084 standalone entry); this file
 * only hands it this page's elements. */
(() => {
    if (document.getElementById('bots')?.dataset.chatEnabled !== 'true') return;
    if (!window.PlatformChatView?.startChat) {
        document.getElementById('chat-status').textContent = 'Chat could not load. Reload the page to try again.';
        return;
    }
    const status = document.getElementById('chat-status'), error = document.getElementById('chat-error');
    const botLine = document.getElementById('chat-bot-line');
    const starters = document.getElementById('chat-starters');
    const chat = window.PlatformChatView.startChat({
        history: document.getElementById('chat-history'),
        composer: document.getElementById('chat-composer') || document.getElementById('chat-form'),
        schedules: document.getElementById('chat-schedules'),
        jobs: document.getElementById('chat-job-root'),
        events: document.getElementById('chat-event-root'),
        skills: document.getElementById('chat-skills-root'),
        botSkills: document.getElementById('chat-bot-skills'),
        openSkills: () => document.dispatchEvent(new Event('platform-open-skills')),
        botsSection: document.getElementById('chat-bots'),
        csrf: document.querySelector('#csrf-source input').value,
        status: text => { status.textContent = text; },
        failure: message => { error.textContent = message; error.hidden = false; },
        clearFailure: () => { error.hidden = true; },
        botLine: name => {
            if (!botLine) return;
            if (name === null) { botLine.hidden = true; return; }
            botLine.textContent = name; botLine.hidden = false;
        },
        caption: text => {
            const caption = document.getElementById('screen-caption');
            if (caption) caption.textContent = text;
        },
        conversationLink: id => {
            const link = document.getElementById('conversation-link');
            if (link) { link.href = '/#conversation=' + id; link.hidden = false; }
        },
    });
    starters?.addEventListener('click', event => {
        const button = event.target.closest('button[data-prompt]');
        if (!button || !starters.contains(button)) return;
        chat.draft(button.dataset.prompt);
    });
})();
