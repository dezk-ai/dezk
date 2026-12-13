#!/usr/bin/env python3
"""Diagnostic: what the page receives when a saved conversation is reopened on
a world that has just restarted. Starts a world, makes one turn, stops it,
starts it again on the same state root and opens the saved
link, logging every chat-edge response (status, action, time since the
restart) for two minutes, plus the world's service denials.
With --preserve-login it retains the browser cookie and verifies a new turn
without signing in again. A harness part can add its own options."""
import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from qualify_crash_matrix import Demo, Driver, harness  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--state-root', type=Path, required=True)
    parser.add_argument('--src', type=Path, required=True)
    parser.add_argument('--env-file', action='append', default=[])
    parser.add_argument('--port', type=int, default=8444)
    parser.add_argument('--public-origin', required=True, help='the HTTPS origin of the host')
    part = harness()
    if part is not None:
        part.arguments(parser, reopen=True)
    parser.add_argument('--desktop-artifacts', default='.artifacts/labwc-desktop-connector-v20')
    parser.add_argument('--cycles', type=int, default=3)
    parser.add_argument('--preserve-login', action='store_true')
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--start-arg', action='append', default=[], dest='extra_start_args',
                        help='an extra chat_demo.py qualify-start flag for every world of the run (say --node-authority)')
    # ADR 0200 amendment 2026-10-21: the world registers this fixture model.
    from fixture_model import add_arguments as add_fixture_model_arguments
    add_fixture_model_arguments(parser)
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit('root required')
    if part is not None:
        part.parsed(args)
    report = {'cycles': [], 'preserve_login': args.preserve_login}
    def cookie(driver):
        return next((item['value'] for item in driver.page.context.cookies()
                     if item['name'] == 'sessionid'), None)
    world = Demo(args, 'reopen')
    driver = None
    try:
        access = world.start()
        driver = Driver(access)
        conversation = driver.open()
        driver.send('Reply with the single word: hello')
        initial = driver.wait_status(lambda s: s.startswith(('Completed', 'Incomplete')), timeout=300)
        original_cookie = cookie(driver)
        if args.preserve_login and (not original_cookie or not initial[1].startswith('Completed')):
            raise RuntimeError('Initial synthetic turn did not complete.')
        if not args.preserve_login:
            driver.close()
            driver = None
        for cycle in range(args.cycles):
            # Alternate an orderly stop and a kill: the runs that lost the link
            # were on recovered and cold-booted worlds.
            if cycle % 2:
                world.kill()
            else:
                world.stop()
            world = Demo(args, f'reopen-{cycle}')
            t_start = time.time()
            access = world.start()
            started_in = round(time.time() - t_start, 1)
            log = []
            if not args.preserve_login:
                driver = Driver(access)
            page = driver.page
            page.on('response', lambda r, *, _log=log, _t_start=t_start: _log.append((round(time.time() - _t_start, 2), r.url.split('/')[-1][:40], r.status))
                    if '/chat/' in r.url or '/accounts/' in r.url else None)
            page.add_init_script('''
                window.__apErrors = [];
                document.addEventListener('DOMContentLoaded', () => {
                    const el = document.getElementById('chat-error');
                    if (!el) return;
                    new MutationObserver(() => window.__apErrors.push([performance.now() / 1000, el.hidden, el.textContent.slice(0, 60)]))
                        .observe(el, {attributes: true, childList: true, characterData: true, subtree: true});
                });''')
            page.goto(f"{access['origin']}/#conversation={conversation}")
            deadline = time.monotonic() + 150
            first_turns = None
            while time.monotonic() < deadline:
                turns = page.locator('.chat-turn').count()
                if turns and first_turns is None:
                    first_turns = round(time.time() - t_start, 2)
                    break
                page.wait_for_timeout(1000)
            error = page.locator('#chat-error').inner_text() if page.locator('#chat-error').count() else ''
            visible = page.locator('#chat-error').is_visible() if page.locator('#chat-error').count() else False
            status = page.locator('#chat-status').inner_text() if page.locator('#chat-status').count() else ''
            landed = page.evaluate('location.hash')
            banner = page.evaluate('window.__apErrors || []')
            stderr = world.stderr_path.read_text(errors='replace') if world.stderr_path.exists() else ''
            denials = sorted({l.strip()[:120] for l in stderr.splitlines() if 'denied' in l or 'refused' in l})
            report['cycles'].append({'cycle': cycle, 'restart': 'kill' if cycle % 2 else 'stop', 'world_started_seconds': started_in, 'history_shown_at': first_turns,
                                     'chat_error': error.strip()[:160], 'chat_error_visible': visible, 'chat_status': status.strip()[:80], 'hash': landed,
                                     'responses': log[:80], 'banner_changes': banner[:30], 'world_denials': denials[:20]})
            if args.preserve_login:
                checks = {'session_cookie_unchanged': cookie(driver) == original_cookie,
                          'saved_history_visible': first_turns is not None,
                          'login_form_absent': page.locator('input[name=password]').count() == 0}
                report['cycles'][-1]['checks'] = checks
                if not all(checks.values()):
                    raise RuntimeError('Retained browser login or history was lost.')
                driver.open(conversation)
                driver.send('Reply with the single word: restarted')
                outcome = driver.wait_status(lambda s: s.startswith(('Completed', 'Incomplete')), timeout=300)
                checks['fresh_turn_completed'] = outcome[1].startswith('Completed')
                if not checks['fresh_turn_completed']:
                    raise RuntimeError('Fresh turn after retained login did not complete.')
            else:
                driver.close()
                driver = None
            print(json.dumps(report['cycles'][-1], indent=1), flush=True)
    finally:
        try:
            if driver is not None:
                driver.close()
        finally:
            try:
                world.stop()
            finally:
                args.report.write_text(json.dumps(report, indent=1))


if __name__ == '__main__':
    main()
