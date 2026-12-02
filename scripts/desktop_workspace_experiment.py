#!/usr/bin/env python3
"""The synthetic browser driver of the desktop and chat harnesses (ADR 0019), and its worker.

``BrowserDriver`` starts this file with ``--browser-worker`` as an unprivileged process. That worker drives a real
browser through the page of a disposable fixture world. It holds only synthetic login details in private pipes.
This module starts no world and no guest; the harness that imports it does that.
"""

# Standalone native command; do not collect it as an advisory unit-test module.
__test__ = False

import json
import os
from pathlib import Path
import signal
import select
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # The reader dezk_env, source first
from control_plane import dezk_env  # noqa: E402


def connect_observed(page, origin, *, monotonic=time.monotonic, wall=time.time):
    """Measure UI milestones; transport readiness says nothing about Chrome paint."""
    started = monotonic()
    timings = {'wall_started': wall(), 'ticket_seconds': None}
    def response_seen(response):
        if (response.url == origin + '/desktop/api/ticket' and response.status == 200
                and timings['ticket_seconds'] is None):
            timings['ticket_seconds'] = monotonic() - started
    page.on('response', response_seen)
    try:
        if page.locator('#shrink-screen').is_visible():
            page.locator('#shrink-screen').click()
        with page.expect_response(lambda response: response.url == origin + '/desktop/authorize') as authorization:
            if page.locator('#use-computer').is_visible():
                page.locator('#use-computer').click()
            else:
                page.locator('#connect-desktop').click()
        timings['authorization_seconds'] = monotonic() - started
        result = {'csrf': authorization.value.json()['csrf']}
        page.frame_locator('#desktop-frame').locator('canvas').wait_for(state='visible', timeout=60000)
        timings['canvas_seconds'] = monotonic() - started
        page.locator('#desktop-status').filter(has_text='You have control').wait_for(timeout=20000)
        timings['control_seconds'] = monotonic() - started
        result['startup_observation'] = timings
        return result
    finally:
        page.remove_listener('response', response_seen)


def lost_submit_result(page):
    """Await the injected lost-reply retry within the page's action timeout."""
    # Streaming may clear the textarea before the 503 retry timer fires.
    # Do not restore fetch or inspect its final probe until the retry occurs.
    page.wait_for_function("() => window.__submitProbe?.attempts >= 2")
    observed = page.evaluate("() => ({attempts: __submitProbe.attempts, lost: __submitProbe.lost, same: __submitProbe.same})")
    assert observed['lost'] and observed['attempts'] >= 2 and observed['same']
    return {'same_request_replayed': True, 'http_attempts': observed['attempts']}


def artifact_path(config, name):
    """The path of one synthetic screenshot in the worker's artifact folder."""
    if not name.replace('-', '').isalnum():
        raise ValueError('Invalid synthetic artifact name.')
    return str(Path(config['artifacts']) / (name + '.png'))


def chat_stream_url(origin, url):
    return url in (origin+'/chat/api/stream', origin+'/chat/api/stream_page')


def own_browser_descendants():
    """Keep daemonized fixture browser children under this registered worker."""
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # Linux PR_SET_CHILD_SUBREAPER.
        raise OSError(ctypes.get_errno(), 'Fixture browser process adoption unavailable.')


def browser_worker():
    """Fresh unprivileged process; private pipes carry synthetic login details. A harness can name a module of further
    actions (``actions`` of the configuration); its ``ACTIONS`` map an action name to ``function(page, request)``, and
    an action of that module comes before the worker's own action of the same name."""
    from playwright.sync_api import sync_playwright, expect
    config = json.loads(sys.stdin.readline())
    further = {}
    if config.get('actions') is not None:
        import importlib
        further = importlib.import_module(config['actions']).ACTIONS
    own_browser_descendants()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path='/opt/google/chrome/chrome', headless=True, chromium_sandbox=True, args=[
            '--ignore-certificate-errors-spki-list=' + config['spki']])
        context = browser.new_context(viewport={'width': 1280, 'height': 1024})
        page = context.new_page()
        metrics = {'displayBytes': 0, 'receivedFrames': 0, 'chatStreams': 0, 'webSockets': 0, 'closedWebSockets': 0, 'chatStreamsEnded': 0}
        def received(data):
            if not isinstance(data, bytes):
                return
            metrics['receivedFrames'] += 1
            metrics['displayBytes'] += len(data)
        def websocket_seen(connection):
            metrics['webSockets'] += 1
            connection.on('framereceived', received)
            connection.on('close', lambda *_: metrics.__setitem__('closedWebSockets', metrics['closedWebSockets']+1))
        page.on('websocket', websocket_seen)
        chat_responses = []
        def response_received(response):
            if response.url in (config['origin'] + '/chat/api/create', config['origin'] + '/chat/api/history'):
                chat_responses.append(response.status)
                del chat_responses[:-24]
            if chat_stream_url(config['origin'], response.url) and response.status == 200:
                metrics['chatStreams'] += 1
        page.on('response', response_received)
        def stream_ended(request):
            if chat_stream_url(config['origin'], request.url):
                metrics['chatStreamsEnded'] += 1
        page.on('requestfinished', stream_ended)
        page.on('requestfailed', stream_ended)
        page.set_default_timeout(12000)
        print(json.dumps({'ready': True, 'browser_version': browser.version}), flush=True)
        for raw in sys.stdin:
            try:
                request = json.loads(raw)
                action = request['action']
                result = {}
                if action in further:
                    result = further[action](page, request, artifacts=config['artifacts'],
                                             origin=config['origin']) or {}
                elif action == 'login':
                    page.goto(config['origin'] + '/accounts/login/')
                    page.locator('input[name=username]').fill(request['username'])
                    page.locator('input[name=password]').fill(request['password'])
                    page.locator('button[type=submit], input[type=submit]').click()
                    page.wait_for_url(config['origin'] + '/')
                elif action == 'connect':
                    result = connect_observed(page, config['origin'])
                elif action == 'logout':
                    # The open worker signs out by pointer only; a harness module gives any other activation.
                    if request.get('activation', 'pointer') != 'pointer':
                        raise ValueError('Unsupported desktop logout activation.')
                    if page.locator('#shrink-screen').is_visible():
                        page.locator('#shrink-screen').click()
                    signout = page.get_by_role('button', name='Sign out', exact=True)
                    if not signout.is_visible():
                        page.locator('#account-button').click()
                    signout.click()
                    page.wait_for_function("location.pathname === '/accounts/login/' || document.querySelector('h1')?.textContent === 'You are signed out.'")
                    result = {'shutdown_pending': page.url != config['origin'] + '/accounts/login/'}
                    if result['shutdown_pending']:
                        # The supported pending-shutdown page still revokes the
                        # login. Verify that the protected home redirects away.
                        page.goto(config['origin'] + '/')
                    page.wait_for_url(lambda url: url.split('?')[0] == config['origin'] + '/accounts/login/')
                elif action == 'shortcut':
                    if request['name'] != 'terminal':
                        raise ValueError('Unsupported desktop shortcut.')
                    if request.get('activation', 'pointer') != 'pointer':
                        raise ValueError('Unsupported desktop shortcut activation.')
                    if page.locator('#shrink-screen').is_visible():
                        page.locator('#shrink-screen').click()
                    page.locator('#desktop-shortcuts').get_by_role('button', name='Terminal', exact=True).click()
                    try:
                        expect(page.frame_locator('#desktop-frame').locator('canvas')).to_be_focused(timeout=2000)
                    except AssertionError:
                        page.screenshot(path=str(Path(config['artifacts']) / ('shortcut-' + request['name'] + '-failed.png')))
                        raise
                elif action == 'screenshot':
                    page.screenshot(path=artifact_path(config, request['name']))
                elif action == 'cookies':
                    result = {cookie['name']: cookie['value'] for cookie in context.cookies()}
                elif action == 'fetch':
                    if not request['path'].startswith('/'):
                        raise ValueError('Same-origin path required.')
                    result = page.evaluate('''async r => {
                        const response = await fetch(r.path, {method:r.method || 'GET',
                            headers:r.headers || {}, body:r.body});
                        return {status:response.status, text:(await response.text()).slice(0,16384)};
                    }''', request)
                elif action == 'desktop_status':
                    result = {'frame_hidden': page.locator('#desktop-frame').is_hidden(),
                              'connect_enabled': (page.locator('#connect-desktop').count() > 0
                                                  and page.locator('#connect-desktop').is_enabled()),
                              'status': page.locator('#desktop-status').inner_text()}
                elif action == 'chat_ready':
                    expect(page.locator('#chat-text')).to_be_enabled(timeout=20000)
                    result = {'url': page.url}
                elif action == 'chat_send':
                    # Opening the desktop expands it over the chat. Use the
                    # actual panel control before interacting with chat buttons.
                    if page.locator('#shrink-screen').is_visible():
                        page.locator('#shrink-screen').click()
                    if request.get('lose_reply'):
                        page.evaluate("""() => {
                            const original = window.fetch;
                            const probe = window.__submitProbe = {original, attempts: 0, lost: false, same: true};
                            window.fetch = async (url, options) => {
                                if (url !== '/chat/api/submit') return original(url, options);
                                probe.attempts++;
                                if (probe.attempts === 1) probe.body = options.body;
                                else probe.same = probe.same && options.body === probe.body;
                                const response = await original(url, options);
                                if (response.ok && !probe.lost) {
                                    probe.lost = true;
                                    await response.body?.cancel();
                                    return new Response('', {status: 503});
                                }
                                return response;
                            };
                        }""")
                    try:
                        page.locator('#chat-text').fill(request['text'])
                        page.locator('#send-chat').click()
                        expect(page.locator('#chat-text')).to_have_value('')
                        if request.get('lose_reply'):
                            result = lost_submit_result(page)
                    finally:
                        if request.get('lose_reply'):
                            page.evaluate("() => { window.fetch = __submitProbe.original; delete window.__submitProbe; }")
                elif action == 'chat_wait':
                    expect(page.locator('.chat-turn-status').filter(has_text=request['status'])).to_have_count(request['count'], timeout=45000)
                    result = {'answers': page.locator('.chat-answer').all_text_contents(), 'url': page.url}
                elif action == 'chat_reconnected':
                    deadline = time.monotonic() + 20
                    while metrics['chatStreams'] <= request['after']:
                        if time.monotonic() >= deadline:
                            raise TimeoutError('Chat did not reconnect to a new stream.')
                        page.wait_for_timeout(100)
                    result = {'streams': metrics['chatStreams'], 'ended_streams': metrics['chatStreamsEnded'], 'answers': page.locator('.chat-answer').all_text_contents(), 'url': page.url}
                elif action == 'release':
                    if page.locator('#shrink-screen').is_visible():
                        page.locator('#shrink-screen').click()
                    cookie = next(item['value'] for item in context.cookies()
                                  if item['name'] == 'csrftoken')
                    released = page.evaluate("""async cookie => {
                        const authorization = await fetch('/desktop/authorize', {
                            method: 'POST', credentials: 'same-origin',
                            headers: {'X-CSRFToken': cookie, 'Content-Type': 'application/json'},
                            body: '{}'});
                        if (!authorization.ok) return {status: authorization.status};
                        const {csrf} = await authorization.json();
                        const response = await fetch('/desktop/api/release', {
                            method: 'POST', credentials: 'same-origin',
                            headers: {'X-CSRFToken': csrf, 'Content-Type': 'application/json'},
                            body: '{}'});
                        return {status: response.status, body: await response.json()};
                    }""", cookie)
                    assert released == {'status': 200, 'body': {'released': True}}
                    expect(page.locator('#desktop-frame')).to_be_hidden(timeout=20000)
                    # Bot-watch polling may already replace "Session ended" with
                    # "Bot computer off". The confirmed cleanup and hidden frame
                    # are stable observations of the effect.
                elif action == 'chat_reopen':
                    page.goto(request['url'])
                    expect(page.locator('#chat-text')).to_be_enabled(timeout=20000)
                elif action == 'chat_plaintext':
                    expect(page.locator('.chat-user').first).to_contain_text('<img')
                    expect(page.locator('#chat-history img')).to_have_count(0)
                    assert page.evaluate('window.__chatSentinel === undefined')
                elif action == 'chat_location':
                    result = {'url': page.url}
                elif action == 'metrics':
                    # Sync Playwright dispatches queued WebSocket events while
                    # servicing an API call, not while this worker reads stdin.
                    page.evaluate('0')
                    result = dict(metrics)
                elif action == 'quit':
                    break
                else:
                    raise ValueError('Unsupported browser fixture action.')
                print(json.dumps({'ok': True, 'result': result}), flush=True)
            except Exception as exc:
                # Do not print page HTML, cookies, or login fields on failures.
                print(json.dumps({'ok': False, 'error_class': type(exc).__name__,
                                  'desktop_status': page.locator('#desktop-status').inner_text()[:200] if action in ('release', 'connect') else None,
                                  'chat_http_statuses': chat_responses if action == 'chat_ready' else []}), flush=True)
        browser.close()


class BrowserDriver:
    def __init__(self, experiment, origin, uid, spki, *, slot=None, actions=None):
        if slot not in (None, 0, 1):
            raise ValueError('Closed browser fixture slot required.')
        name = 'browser-client' if slot is None else f'browser-client-{slot}'
        self.directory = experiment.root / name
        self.directory.mkdir(mode=0o700, exist_ok=True)
        os.chown(self.directory, uid, uid)
        with (experiment.root / (name+'.log')).open('ab') as log:
            runtime = experiment.root / 'runtime'
            self.process = subprocess.Popen([str(runtime / '.venv/bin/python'), str(runtime / 'scripts/desktop_workspace_experiment.py'), '--browser-worker'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True,
                user=uid, group=uid, extra_groups=(), start_new_session=True, cwd=runtime,
                env={'PATH': '/usr/bin:/bin', 'HOME': str(self.directory), 'PYTHONDONTWRITEBYTECODE': '1',
                     })
        configuration = {'origin': origin, 'spki': spki, 'artifacts': str(self.directory)}
        if actions is not None:
            configuration['actions'] = actions
        self.process.stdin.write(json.dumps(configuration) + '\n')
        self.process.stdin.flush()
        ready = json.loads(self.read())
        if ready.get('ready') is not True:
            raise RuntimeError('Synthetic browser did not start.')
        self.version = ready['browser_version']

    def read(self, timeout=25):
        if not select.select([self.process.stdout], [], [], timeout)[0]:
            raise RuntimeError('Synthetic browser control deadline expired.')
        return self.process.stdout.readline(32769)

    def call(self, action, **fields):
        self.process.stdin.write(json.dumps({'action': action, **fields}) + '\n')
        self.process.stdin.flush()
        raw = self.read(95 if action == 'connect' else 55 if action == 'chat_wait' else 25)
        if not raw:
            raise RuntimeError('Synthetic browser exited; inspect its private log.')
        reply = json.loads(raw)
        if reply.get('ok') is not True:
            raise RuntimeError('Synthetic browser action failed: ' + reply.get('error_class', 'unknown') +
                               ' chat HTTP statuses=' + str(reply.get('chat_http_statuses', [])) +
                       ' desktop status=' + str(reply.get('desktop_status')))
        return reply['result']

    def close(self):
        if self.process.poll() is None:
            try:
                self.process.stdin.write('{"action":"quit"}\n')
                self.process.stdin.flush()
            except OSError:
                pass
        try:
            self.process.wait(5)
        except subprocess.TimeoutExpired:
            os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait(5)


def main():
    if '--browser-worker' in sys.argv:
        browser_worker()
        return
    # Only the synthetic browser worker runs from this file.
    from workspaces.extensions import NOT_OFFERED
    raise SystemExit(NOT_OFFERED)


if __name__ == '__main__':
    dezk_env.migrate()
    main()
