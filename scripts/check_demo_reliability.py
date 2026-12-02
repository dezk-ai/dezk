#!/usr/bin/env python3
"""Check two desktop/chat handoffs against an already running synthetic demo.

This consumes two model attempts and leaves one saved synthetic conversation.
It does not start, restart, reset, or qualify the demo's isolation boundaries.
Run only while the demo user is idle; the check does not lock out new users or wait for their work.
Credentials come from DEMO_USERNAME/DEMO_PASSWORD or an explicit private JSON file.
Only timing, success flags, and error classes are printed.
Four private screenshots are retained for manual browser-rendering review.
A successful exit verifies transport and chat checks, not browser rendering.
"""
import argparse
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import tempfile
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import serialization

from desktop_workspace_experiment import BrowserDriver

MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024


def capture_desktop(driver, artifacts, name, *, require_attached=True):
    """Retain bounded display evidence without treating pixels as correctness."""
    status = driver.call('desktop_status')
    attached = not status['frame_hidden'] and status['status'] == 'You have control'
    if require_attached and not attached:
        raise RuntimeError('Desktop transport is no longer attached.')
    driver.call('screenshot', name=name)
    source = driver.directory / (name + '.png')
    descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SCREENSHOT_BYTES:
            raise ValueError('Screenshot exceeds the evidence limit.')
        image = stream.read(MAX_SCREENSHOT_BYTES + 1)
    if len(image) > MAX_SCREENSHOT_BYTES or not image.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('Screenshot evidence is invalid.')
    destination = artifacts / source.name
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'wb') as stream:
        stream.write(image)
    metrics = driver.call('metrics')
    frames = metrics['receivedFrames']
    if type(frames) is not int or not 0 <= frames <= 2**53:
        raise ValueError('Desktop frame metric is invalid.')
    return {'screenshot': source.name, 'screenshot_bytes': len(image),
            'screenshot_sha256': hashlib.sha256(image).hexdigest(),
            'received_frames': frames, 'transport_attached': attached,
            'browser_rendering': 'manual-review-required'}


DESKTOP_STATUSES = frozenset({
    'You have control', 'Releasing', 'Release unconfirmed', 'Session expired',
    'Session ended', 'Session ended after inactivity', 'Session time limit reached',
    'Access revoked', 'Access could not be renewed', 'Connection could not be renewed',
    'Connecting display…', 'Unavailable',
})


def failure_evidence(driver, artifacts):
    """Keep safe status metadata and private pixels before attempting cleanup."""
    evidence = {}
    try:
        status = driver.call('desktop_status')
        evidence['desktop_status'] = {
            'frame_hidden': status.get('frame_hidden') if type(status.get('frame_hidden')) is bool else None,
            'connect_enabled': status.get('connect_enabled') if type(status.get('connect_enabled')) is bool else None,
            'status': status.get('status') if isinstance(status.get('status'), str) and status.get('status') in DESKTOP_STATUSES else 'unknown',
        }
        if status.get('frame_hidden') is False:
            evidence['display'] = capture_desktop(
                driver, artifacts, 'desktop-failure', require_attached=False)
    except Exception:
        evidence['capture_failed'] = True
    return evidence


def startup_observation(result):
    """Copy only closed numeric evidence, never the adjacent authorization token."""
    value = result.get('startup_observation')
    fields = {'wall_started', 'authorization_seconds', 'ticket_seconds', 'canvas_seconds', 'control_seconds'}
    if not isinstance(value, dict) or set(value) != fields:
        return {'available': False, 'browser_rendering': 'manual-review-required'}
    for name, number in value.items():
        if name == 'ticket_seconds' and number is None:
            continue
        if (type(number) not in (int, float) or not math.isfinite(number)
                or number < 0 or number > (2**53 if name == 'wall_started' else 3600)):
            return {'available': False, 'browser_rendering': 'manual-review-required'}
    return {'available': True, **{key: None if value[key] is None else round(value[key], 6)
                                 for key in sorted(fields)},
            'browser_rendering': 'manual-review-required'}


def credentials(path):
    if path is None:
        return os.environ['DEMO_USERNAME'], os.environ['DEMO_PASSWORD']
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor) as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_size > 16384):
            raise ValueError('Credentials require a bounded private file owned by the caller.')
        value = json.load(source)
    return value['username'], value['password']


def run(args):
    root = args.root.resolve()
    username, password = credentials(args.access_file)
    certificate = x509.load_pem_x509_certificate((root / 'kms/tls.pem').read_bytes())
    public_key = certificate.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    spki = base64.b64encode(hashlib.sha256(public_key).digest()).decode()
    # Require a new private directory, so evidence never overwrites earlier runs.
    artifacts = args.artifacts_dir.resolve()
    artifacts.mkdir(mode=0o700)
    directory = Path(tempfile.mkdtemp(prefix='demo-reliability-'))
    directory.chmod(0o755)
    (directory / 'runtime').symlink_to(root / 'runtime', target_is_directory=True)
    driver = None
    login_attempted = False
    desktop_attempted = False
    report = {'completed': False, 'logout_confirmed': False, 'steps': [],
              'desktop_observations': [], 'startup_observations': [], 'desktop_wait_seconds': args.desktop_wait_seconds,
              'verification': {'desktop_transport': False, 'chat_two_turns': False,
                               'saved_history': False,
                               'browser_rendering': 'manual-review-required'}}

    def step(name, action, **fields):
        started = time.monotonic()
        result = driver.call(action, **fields)
        report['steps'].append({'name': name, 'seconds': round(time.monotonic() - started, 3)})
        return result

    try:
        driver = BrowserDriver(SimpleNamespace(root=directory), args.url,
                               (root / 'model').stat().st_uid, spki)
        login_attempted = True
        step('login', 'login', username=username, password=password)
        step('chat_ready', 'chat_ready')
        # A fresh browser starts a private conversation without modifying saved ones.
        for count, prompt in enumerate(('Synthetic handoff check. Reply with: ready\n',
                                        'Synthetic second handoff check. Reply with: ready'), 1):
            desktop_attempted = True
            connected = step(f'desktop_{count}', 'connect')
            report['startup_observations'].append(
                {'round': count, **startup_observation(connected)})
            for phase in ('opened', 'after-wait'):
                if phase == 'after-wait':
                    time.sleep(args.desktop_wait_seconds)
                observation = capture_desktop(driver, artifacts, f'desktop-{count}-{phase}')
                observation.update(round=count, phase=phase)
                report['desktop_observations'].append(observation)
            step(f'release_{count}', 'release')
            desktop_attempted = False
            step(f'submit_{count}', 'chat_send', text=prompt)
            started = time.monotonic()
            # Polling the same retained answer never resubmits a provider request.
            for attempt in range(3):
                try:
                    answer = driver.call('chat_wait', status='Completed', count=count)
                    break
                except RuntimeError:
                    if attempt == 2:
                        raise
            if not answer['answers'][-1]:
                raise RuntimeError('Completed answer is empty.')
            report['steps'].append({'name': f'answer_{count}',
                                    'seconds': round(time.monotonic() - started, 3)})
        report['verification']['desktop_transport'] = True
        report['verification']['chat_two_turns'] = True
        step('reopen_history', 'chat_reopen', url=answer['url'])
        restored = step('verify_history', 'chat_wait', status='Completed', count=2)
        if restored['answers'] != answer['answers']:
            raise RuntimeError('Saved history changed.')
        report['verification']['saved_history'] = True
        report['completed'] = True
    except Exception as exc:
        report['error_class'] = type(exc).__name__
        if driver is not None and desktop_attempted:
            report['failure_evidence'] = failure_evidence(driver, artifacts)
    finally:
        if login_attempted:
            try:
                if desktop_attempted:
                    # A successful ticket can exist even if display readiness
                    # timed out. Inspect only this browser's page before release.
                    desktop = driver.call('desktop_status')
                    if not desktop['frame_hidden']:
                        step('cleanup_release', 'release')
                step('logout', 'logout')
                report['logout_confirmed'] = True
            except Exception as exc:
                report['logout_error_class'] = type(exc).__name__
        if driver is not None:
            driver.close()
        shutil.rmtree(directory)
        print(json.dumps(report, sort_keys=True), flush=True)
    return 0 if report['completed'] and report['logout_confirmed'] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--url', required=True, help='Exact HTTPS origin, without a path.')
    parser.add_argument('--access-file', type=Path, help='Private JSON with username and password.')
    parser.add_argument('--artifacts-dir', type=Path, required=True,
                        help='New private directory for four screenshots requiring manual review.')
    parser.add_argument('--desktop-wait-seconds', type=int, default=35,
                        help='Observe each desktop again after 31–60 seconds (default: 35).')
    args = parser.parse_args()
    origin = urlsplit(args.url)
    if (origin.scheme != 'https' or not origin.hostname or origin.username or origin.password
            or origin.path or origin.query or origin.fragment):
        parser.error('--url must be an HTTPS origin without credentials or path.')
    if not 31 <= args.desktop_wait_seconds <= 60:
        parser.error('--desktop-wait-seconds must be between 31 and 60.')
    try:
        return run(args)
    except Exception as exc:
        print(json.dumps({'completed': False, 'error_class': type(exc).__name__}), flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
