#!/usr/bin/env python3
"""Exercise delayed desktop admission with synthetic HTTP and a browser clock.

This checks browser retry behavior, not host authorization or guest isolation.
"""
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from react_browser_fixture import bundle


HTML = '''<button id="connect-desktop">Open desktop</button>
<button id="release-desktop" hidden>Release</button>
<iframe id="desktop-frame" hidden></iframe><div id="desktop-placeholder"></div>
<div id="desktop-status"></div><div id="desktop-error" hidden></div>
<div id="desktop-note"></div><div id="desktop-shortcuts" hidden></div>
<div id="csrf-source"><input value="csrf"></div>'''

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(
        executable_path='/opt/google/chrome/chrome', headless=True,
        chromium_sandbox=True)
    for ready_after, expected_ready in ((35, True), (100, False)):
        page = browser.new_page()
        page.clock.install()
        attempts = []

        def route(request, *, _attempts=attempts, _ready_after=ready_after):
            path = request.request.url
            if path.endswith('/authorize'):
                request.fulfill(json={'csrf': 'published', 'eligibility_pending': True})
            elif path.endswith('/ticket'):
                _attempts.append(1)
                if len(_attempts) <= _ready_after:
                    request.fulfill(status=503)
                else:
                    request.fulfill(json={'expires_in': 30})
            else:
                request.fulfill(content_type='text/html', body=HTML if path.endswith('/') else '')

        page.route('https://desktop-client.test/**', route)
        page.goto('https://desktop-client.test/')
        page.add_script_tag(content=bundle())
        page.add_script_tag(content=Path('frontend/tests/harness/home.js').read_text())
        page.locator('#connect-desktop').click()
        page.wait_for_timeout(10)
        for elapsed in range(65):
            page.clock.fast_forward(1000)
            page.wait_for_timeout(10)
            if elapsed == 5:
                expect(page.locator('#desktop-status')).to_have_text('Starting desktop… 6s elapsed')
                expect(page.locator('#desktop-note')).to_contain_text('connect automatically')
            if not page.locator('#desktop-frame').is_hidden():
                break
            if page.locator('#desktop-status').inner_text() == 'Unavailable':
                break
        if expected_ready:
            expect(page.locator('#desktop-frame')).to_be_visible()
            assert len(attempts) == ready_after + 1
            expect(page.locator('#desktop-status')).to_have_text('Connecting display…')
            page.clock.fast_forward(1000)
            expect(page.locator('#desktop-status')).to_have_text('Connecting display…')
        else:
            expect(page.locator('#desktop-status')).to_have_text('Unavailable')
            expect(page.locator('#desktop-note')).to_be_empty()
            expect(page.locator('#connect-desktop')).to_be_enabled()
            assert len(attempts) <= 61
        page.close()
    browser.close()
print('Desktop waits through retirement and stops at its retry deadline: PASS')
