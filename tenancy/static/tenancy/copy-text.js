(() => {
    // ADR 0155: copy the text of the element that a button names, such as an invitation link on the proposal page.
    for (const button of document.querySelectorAll('button[data-copy]')) {
        button.addEventListener('click', async () => {
            const source = document.getElementById(button.dataset.copy);
            if (!source) return;
            const label = button.textContent;
            try {
                await navigator.clipboard.writeText(source.textContent.trim());
                button.textContent = 'Copied';
            } catch {
                const range = document.createRange();
                range.selectNodeContents(source);
                getSelection().removeAllRanges();
                getSelection().addRange(range);
                button.textContent = 'Selected; press Ctrl+C';
            }
            setTimeout(() => { button.textContent = label; }, 2000);
        });
    }
})();
