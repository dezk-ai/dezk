#!/usr/bin/env python3
"""A local test harness for agent browser control.

It runs the guest relay (guest/browser/relay.py) against a local Chromium and passes each
call through the host's own checks: the tool command (_tool_command), the reply check
(BrowserConsole._reply_checked) and the result the model sees (_tool_result). A change to
the relay or to the host browser tools can be tried in seconds, with no image, CI or install.

It does not cover the guest image, the host's egress policy, review, audit or provenance,
the shared visible browser, or the microVM. It is a development tool, not qualification.

Fixture pages (served on 127.0.0.1; name them as fixture:NAME):
  feed-panel   a feed that scrolls in a <main> panel, loads more as it scrolls, with a
               messaging panel over the middle of the view (the LinkedIn shape)
  feed-window  the same feed in a page whose window scrolls
  article      a long static article

Scripted calls:
  python3 scripts/browser_harness.py script --scenario feed
  python3 scripts/browser_harness.py script --calls calls.json
  calls.json: [["browser_navigate", {"url": "fixture:feed-panel"}],
               ["browser_scroll", {"direction": "down", "screens": 6}]]

A real site, signed in once in a kept profile:
  python3 scripts/browser_harness.py login --profile ~/.cache/bh-linkedin https://www.linkedin.com/
  python3 scripts/browser_harness.py script --profile ~/.cache/bh-linkedin --calls linkedin.json
"""
import argparse
import contextlib
import functools
import http.server
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY))

from guest.browser import relay  # noqa: E402
from workspaces import browser_console as host  # noqa: E402

class _Checker:
    """The console's reply check without a console: it uses no console state."""
    def _reply_checked(self, command, result):
        return host.BrowserConsole._reply_checked(self, command, result)


CHECKER = _Checker()
FEATURES = host.checked_browser_features({host.BROWSER_CONSOLE_V2, host.BROWSER_CONSOLE_V3, host.BROWSER_HERMES})
POST = re.compile(r'\bPost (\d+)\b')
SCENARIOS = {
    'feed': [['browser_navigate', {'url': 'fixture:feed-panel'}],
             ['browser_scroll', {'direction': 'down', 'screens': 6}],
             ['browser_scroll', {'direction': 'down', 'screens': 6}],
             ['browser_read', {'part': 1}]],
    'one-screen': [['browser_navigate', {'url': 'fixture:feed-panel'}]]
                  + [['browser_scroll', {'direction': 'down'}]] * 6,
    'window': [['browser_navigate', {'url': 'fixture:feed-window'}],
               ['browser_scroll', {'direction': 'down', 'screens': 6}]],
    'article': [['browser_navigate', {'url': 'fixture:article'}],
                ['browser_scroll', {'direction': 'down', 'screens': 4}],
                ['browser_scroll', {'direction': 'bottom'}],
                ['browser_read', {'part': 1}]],
}

FEED_SCRIPT = """<script>
let n = 0;
const feed = document.getElementById('feed');
function more() {
  for (let i = 0; i < 5 && n < %(limit)d; i++) {
    const p = document.createElement('article');
    p.style.height = '260px'; p.style.borderBottom = '1px solid #ccc';
    p.textContent = 'Post ' + (n++) + ': an update from a company in the network.';
    feed.append(p);
  }
}
more(); more();
const scroller = %(scroller)s;
scroller.addEventListener('scroll', () => {
  const box = scroller === window ? document.scrollingElement : scroller;
  const view = scroller === window ? innerHeight : box.clientHeight;
  if (box.scrollTop + view > box.scrollHeight - 500) setTimeout(more, 150);
});
</script>"""


def fixture_pages():
    chat = ''.join('<p>Chat message %d</p>' % i for i in range(40))
    panel = ('<!doctype html><html><body style="margin:0;height:100vh;overflow:hidden">'
             '<header style="height:60px">Home Network Jobs Messaging</header>'
             '<main id="workspace" style="height:calc(100vh - 60px);overflow-y:auto"><div id="feed"></div></main>'
             '<aside style="position:fixed;left:350px;top:280px;width:320px;height:220px;overflow-y:auto;'
             'background:#eef">' + chat + '</aside>'
             + FEED_SCRIPT % {'limit': 80, 'scroller': "document.getElementById('workspace')"} + '</body></html>')
    window = ('<!doctype html><html><body><header>Home Network Jobs</header><div id="feed"></div>'
              + FEED_SCRIPT % {'limit': 80, 'scroller': 'window'} + '</body></html>')
    article = ('<!doctype html><html><body><h1>A long article</h1>'
               + ''.join('<p>Paragraph %d. %s</p>' % (i, 'Text of the article. ' * 30) for i in range(60))
               + '<p>The end of the article.</p></body></html>')
    return {'feed-panel.html': panel, 'feed-window.html': window, 'article.html': article}


class Harness:
    """One local Chromium under the relay, a fixture server, and the host's checks."""

    def __init__(self, *, chrome=None, profile=None, log=None):
        self.root = Path(tempfile.mkdtemp(prefix='browser-harness-'))
        self.log = open(log or self.root / 'relay.log', 'a')
        relay.PROFILE = str(Path(profile).expanduser()) if profile else str(self.root / 'profile')
        relay.HOME = str(self.root / 'home')
        relay.DOWNLOADS = relay.HOME + '/Downloads'
        relay.LOG = str(self.root / 'browser.log')
        os.makedirs(relay.PROFILE, exist_ok=True)
        os.makedirs(relay.DOWNLOADS, exist_ok=True)
        # The guest checks its Downloads volume with a root helper; here there is none.
        relay.verify_download_storage = lambda: None
        wrapper = self.root / 'chrome'
        # Ubuntu's AppArmor refuses Chromium's own sandbox for an unpacked build.
        wrapper.write_text('#!/bin/sh\nexec %s --no-sandbox "$@"\n' % (chrome or find_chrome()))
        wrapper.chmod(0o755)
        relay.CHROME = str(wrapper)
        site = self.root / 'site'
        site.mkdir()
        for name, body in fixture_pages().items():
            (site / name).write_text(body)
        handler = functools.partial(Quiet, directory=str(site))
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.browser = relay.Browser()
        self.positions, self.posts = [], set()

    def url(self, value):
        if isinstance(value, str) and value.startswith('fixture:'):
            return 'http://127.0.0.1:%d/%s.html' % (self.server.server_port, value[len('fixture:'):])
        return value

    def call(self, name, arguments):
        """One model tool call, as the host runs it: the command, the relay, the check, the result."""
        arguments = dict(arguments or {})
        if 'url' in arguments:
            arguments['url'] = self.url(arguments['url'])
        try:
            operation, arguments = host._hermes_call(name, arguments)
            command = host._tool_command(operation, arguments, FEATURES)
        except host.ProviderDenied as exc:
            return {'refused': host._refusal_text(exc, FEATURES)}
        started = time.monotonic()
        try:
            with contextlib.redirect_stdout(self.log):
                reply = self.browser.command(command)
            CHECKER._reply_checked(command, reply)
            result = host._tool_result(operation, reply)
        except Exception as exc:  # the relay's or the host's refusal, shown as the model would see a failure
            result = {'error': '%s: %s' % (type(exc).__name__, exc)}
        result = json.loads(result) if isinstance(result, str) else result
        self.note(operation, result, time.monotonic() - started)
        return result

    def note(self, operation, result, seconds):
        text = json.dumps(result)
        self.posts.update(int(number) for number in POST.findall(text))
        if operation == 'browser.scroll' and isinstance(result, dict) and 'position' in result:
            self.positions.append(result['position'])
        result.setdefault('_harness_seconds', round(seconds, 2)) if isinstance(result, dict) else None

    def summary(self):
        return {'scroll_positions': self.positions, 'posts_seen': len(self.posts),
                'highest_post': max(self.posts) if self.posts else None}

    def close(self):
        with contextlib.suppress(Exception), contextlib.redirect_stdout(self.log):
            self.browser.command({'action': 'close'})
        self.server.shutdown()
        self.log.close()


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def find_chrome():
    for candidate in sorted(Path.home().glob('.cache/ms-playwright/chromium-*/chrome-linux*/chrome'), reverse=True):
        return str(candidate)
    for candidate in ('/usr/bin/chromium', '/usr/bin/google-chrome'):
        if os.access(candidate, os.X_OK):
            return candidate
    raise SystemExit('No Chromium found: install Playwright Chromium or pass --chrome.')


def shown(value, limit):
    text = json.dumps(value, ensure_ascii=False)
    return text if limit <= 0 or len(text) <= limit else text[:limit] + '... (%d characters)' % len(text)


def run_script(harness, calls, limit):
    for name, arguments in calls:
        print('>>', name, json.dumps(arguments))
        print('<<', shown(harness.call(name, arguments), limit))


def login(profile, url, chrome):
    """Open a normal Chromium window on a kept profile, for a person to sign in once."""
    Path(profile).expanduser().mkdir(parents=True, exist_ok=True)
    subprocess.run([chrome or find_chrome(), '--no-sandbox', '--user-data-dir=' + str(Path(profile).expanduser()),
                    '--no-first-run', url])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='mode', required=True)
    part = sub.add_parser('script')
    part.add_argument('--profile', help='a kept browser profile, for a signed-in real site')
    part.add_argument('--chrome', help='the Chromium binary')
    part.add_argument('--show', type=int, default=1500, help='characters of each result to print; 0 for all')
    part.add_argument('--scenario', choices=sorted(SCENARIOS))
    part.add_argument('--calls', help='a JSON file of [name, arguments] pairs')
    part = sub.add_parser('login')
    part.add_argument('--profile', required=True)
    part.add_argument('--chrome')
    part.add_argument('url')
    args = parser.parse_args(argv)
    if args.mode == 'login':
        return login(args.profile, args.url, args.chrome)
    harness = Harness(chrome=args.chrome, profile=args.profile)
    try:
        if bool(args.scenario) == bool(args.calls):
            parser.error('give one of --scenario or --calls')
        calls = SCENARIOS[args.scenario] if args.scenario else json.loads(Path(args.calls).read_text())
        run_script(harness, calls, args.show)
        print('== summary:', json.dumps(harness.summary()))
        print('== relay log:', harness.log.name)
    finally:
        harness.close()


if __name__ == '__main__':
    main()
