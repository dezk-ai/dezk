#!/usr/bin/env python3
"""docs/editions.md, as a repeatable check: one real agent turn in the open edition.

The check bootstraps a fresh private world with ``DEZK_EDITION=open`` on an operator-selected private
PostgreSQL, signs in as the synthetic member, asks the agent to run ``uname -sr`` in its terminal tool,
and passes only when the turn completes with the guest kernel (not the host kernel) in its answer and
the world runs no audit, custody or backup service. It then stops the world and drops its database.

Root only. Its state root and run root are private. ``--private-uid-exclusion LOW-HIGH`` (repeatable) gives the
fixture start uid ranges that it must not use, for example the service uids of another install on the same host;
the default is none. Do not start it while such an install upgrades.
Bootstrap a world only in the dezk tree. A tree that declares an extension does not run the open edition,
also with ``DEZK_EDITION=open``, and the check refuses to start a world there.
The tree must be a git checkout or a staged release, and its ``.artifacts`` folder must hold the pinned desktop
client (``scripts/install_desktop_client.py``) and, in ``labwc-desktop``, the guest image set that the tree pins.
This is a qualification of one fixture world; it is not a security boundary or a production claim.
"""
import argparse
import base64
import http.cookiejar
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

REPOSITORY = Path(__file__).resolve().parents[1]
PROMPT = 'Use your terminal tool to run the command: uname -sr . Then reply with exactly the output.'
# Process names that a commercial world starts and an open world must not.
COMMERCIAL_SERVICES = re.compile(r'\bbao\b|openbao|custody_audit|key_custody|[a-z]_audit_service\.py|'
                                 r'content_delivery_audit|model_audit|computer_backup|restore')


def free_port():
    import socket
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def wait_for_line(log, pattern, process, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        text = log.read_text(errors='replace') if log.exists() else ''
        if re.search(pattern, text):
            return text
        if process.poll() is not None:
            raise RuntimeError(f'The world stopped before it was ready; see {log}.')
        time.sleep(3)
    raise RuntimeError(f'The world was not ready in {timeout} s; see {log}.')


class Client:
    """The member's browser calls, over the private world's loopback HTTPS origin."""

    def __init__(self, root):
        info = json.loads((root / 'interactive.json').read_text())
        if not info.get('password'):
            # An install with a first administrator has no synthetic member to sign in as.
            raise RuntimeError('This world has no synthetic member; install a check world with --synthetic-member.')
        self.origin = info['origin']
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # A private 127.0.0.1 fixture with a per-world certificate.
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context),
                                                  urllib.request.HTTPCookieProcessor(self.jar))
        page = self.call('/accounts/login/')
        token = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page).group(1).decode()
        self.call('/accounts/login/', {'csrfmiddlewaretoken': token, 'username': info['username'],
                                       'password': info['password']}, form=True)
        self.second_factor(root)
        authorized = json.loads(self.call('/chat/authorize', {}, {'X-CSRFToken': self.cookie('csrftoken')}))
        self.csrf = authorized['csrf']

    def second_factor(self, root):
        """Finish the sign-in with an authenticator code, as the member's authenticator app does (ADR 0245).

        The synthetic member is a company administrator, and an open administrator needs a code after the
        password. The first sign-in enrolls with the set-up key that the page shows. The page shows a key
        once in a session, and the redirect after the password already read it, so the check then asks for
        a new key, as the page's "Scan a new setup code" button does. The check keeps that key in the root-private run root, so a later sign-in to the same world can give a code again.
        When no code is required, the page sends the session home and this does nothing."""
        if str(REPOSITORY) not in sys.path:
            sys.path.insert(0, str(REPOSITORY))
        from workspaces.sign_in_seed_contract import CODE_PERIOD_SECONDS, totp
        saved = root / 'qualifier-authenticator-key'
        for _ in range(2):
            page = self.call('/accounts/second-factor/')
            form = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page)
            if form is None or b'name="code"' not in page:
                return
            if b'name="action" value="rescan"' in page:
                page = self.call('/accounts/second-factor/', {'csrfmiddlewaretoken': form.group(1).decode(),
                                                              'action': 'rescan'}, form=True)
            shown = re.search(rb'enter this key in the app: <code>([A-Z2-7]+)</code>', page)
            if shown is not None:
                key = shown.group(1).decode()
                saved.touch(mode=0o600)
                saved.write_text(key)
            elif saved.exists():
                key = saved.read_text().strip()
            else:
                raise RuntimeError('The member has an authenticator that this check did not enroll.')
            code, remaining = totp(base64.b32decode(key + '=' * (-len(key) % 8)), time.time())
            answer = self.call('/accounts/second-factor/', {'csrfmiddlewaretoken': form.group(1).decode(),
                                                            'code': code}, form=True)
            if b'That code was not accepted.' not in answer:
                return
            # A code works once: a sign-in in the time step of the last one waits for the next code.
            time.sleep(min(remaining, CODE_PERIOD_SECONDS) + 1)
        raise RuntimeError('The sign-in refused the authenticator code.')

    def cookie(self, name):
        return next((item.value for item in self.jar if item.name == name), None)

    def call(self, path, data=None, headers=None, form=False):
        body, sent = None, {'Referer': self.origin + '/accounts/login/', 'Origin': self.origin, **(headers or {})}
        if data is not None:
            body = urllib.parse.urlencode(data).encode() if form else json.dumps(data).encode()
            sent['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
        with self.opener.open(urllib.request.Request(self.origin + path, data=body, headers=sent),
                              timeout=60) as response:
            return response.read()

    def api(self, action, values, attempts=30):
        # The chat authority publishes the session's CSRF a moment after /chat/authorize answers.
        for attempt in range(attempts):
            try:
                return json.loads(self.call(f'/chat/api/{action}', values, {'X-CSRFToken': self.csrf}) or b'null')
            except urllib.error.HTTPError as error:
                if error.code != 403 or attempt == attempts - 1:
                    raise
                time.sleep(1)


def run_turn(root, settle, timeout):
    client = Client(root)
    created = client.api('create', {})
    conversation = created['conversation'] if isinstance(created, dict) else created
    # A turn submitted while the conversation's warmup boot settles is refused until a fence.
    time.sleep(settle)
    client.api('submit', {'conversation': conversation, 'request': str(uuid.uuid4()), 'text': PROMPT})
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rows = client.api('history', {'conversation': conversation}) or []
        finished = [row for row in rows if row.get('outcome') in ('completed', 'failed', 'cancelled')
                    or row.get('failure')]
        if finished:
            return finished[-1]
        time.sleep(3)
    raise RuntimeError('The turn did not finish in time.')


def world_processes(root_pid):
    """The PIDs of the world's process tree below this process."""
    children = subprocess.run(['pgrep', '-P', str(root_pid)], capture_output=True, text=True).stdout
    result = []
    for pid in children.split():
        result.append(pid)
        result.extend(world_processes(pid))
    return result


def arguments(pid):
    """The argument vector of one process, or None when it has ended."""
    try:
        return [part.decode(errors='replace') for part in Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')]
    except OSError:
        return None


def root_processes(root):
    """The PIDs of the processes started with ``--root ROOT`` for this run root, and of their process trees."""
    wanted = os.path.realpath(root)
    starts = []
    for entry in Path('/proc').iterdir():
        argv = arguments(entry.name) if entry.name.isdigit() else None
        if argv and any(value == '--root' and os.path.realpath(following) == wanted
                        for value, following in zip(argv, argv[1:], strict=False)):
            starts.append(entry.name)
    if not starts:
        raise RuntimeError('No process runs the world of this run root.')
    return sorted({*starts, *(pid for start in starts for pid in world_processes(start))}, key=int)


def commercial_services(pids):
    """The PID and the service name of each commercial service among these processes.

    The result never holds a command line, so a report that an operator shares shows no path, argument or secret.
    """
    found = []
    for pid in pids:
        match = COMMERCIAL_SERVICES.search(' '.join(arguments(pid) or []))
        if match:
            found.append({'pid': int(pid), 'service': match.group(0)})
    return found


def main(argv=None):
    sys.path.insert(0, str(REPOSITORY))
    from scripts.fixture_model import KINDS
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--operator-profile', type=Path,
                        help='Root-private profile of a TLS PostgreSQL superuser for the private world.')
    parser.add_argument('--name', default='oc-' + time.strftime('%m%d%H%M%S'))
    parser.add_argument('--settle', type=int, default=30, help='Seconds between the conversation open and the turn.')
    parser.add_argument('--turn-timeout', type=int, default=600)
    parser.add_argument('--keep', action='store_true', help='Keep the run and state roots for inspection.')
    parser.add_argument('--keyed', action='store_true',
                        help='Use a keyed endpoint, and check the open secret store.')
    # The first-turn model. Without these options the world uses the loopback Ollama endpoint (or the --keyed one).
    # A key is named by an environment variable and passed by that name only (scripts/fixture_model.py).
    parser.add_argument('--model-kind', choices=KINDS, help='The kind of the first-turn model endpoint.')
    parser.add_argument('--model-base-url', help='The first-turn model endpoint base URL.')
    parser.add_argument('--model', dest='model_name', help='The first-turn model id.')
    parser.add_argument('--model-key-env', metavar='NAME',
                        help='Environment variable that holds the endpoint key; the open secret store is checked.')
    parser.add_argument('--first-turn-only', action='store_true',
                        help='Pass only on the first turn.')
    parser.add_argument('--existing-root', type=Path,
                        help='Check a running open world by its run root (a community install); start none.')
    parser.add_argument('--private-uid-exclusion', action='append', default=[], metavar='LOW-HIGH',
                        help='A uid range that the fixture start must not use, such as the service uids of another '
                             'install on this host; give it again for each range. The default is none.')
    args = parser.parse_args(argv)
    for value in args.private_uid_exclusion:
        low, _, high = value.partition('-')
        if not re.fullmatch(r'[0-9]+-[0-9]+', value) or int(low) > int(high):
            parser.error(f'--private-uid-exclusion takes LOW-HIGH, not {value!r}.')
    if os.geteuid() != 0:
        parser.error('The check runs as root.')
    # The hostname egress health socket fits at any state root length. The run root /var/<name> holds
    # sockets below run/, and Linux allows 107 bytes for a socket path.
    if len(args.name) > 40:
        parser.error('The name is too long for the world\'s socket paths; use at most 40 characters.')
    if args.existing_root is not None:
        if args.keyed or args.model_kind or args.model_base_url or args.model_name or args.model_key_env:
            parser.error('--keyed and the --model options bootstrap their own world; use none with --existing-root.')
        return check_existing(args)
    model = checked_model(args, parser)
    if args.operator_profile is None:
        parser.error('--operator-profile is required to bootstrap a world.')
    # Only a tree that is open by its own declaration runs the open edition. Elsewhere the world stops at
    # the first check that follows the tree and not the environment, with a message that does not name the cause.
    sys.path.insert(0, str(REPOSITORY))
    from workspaces.edition import open_tree
    if not open_tree():
        parser.error('This tree declares an extension, so it does not run the open edition. '
                     'Run the check in the dezk tree.')
    database = re.sub('[^a-z0-9_]', '_', args.name.lower())[:60]
    root, state = Path('/var') / args.name, Path('/var/lib/agent-platform/state') / args.name
    log = Path('/var/log') / f'{args.name}.log'
    port = free_port()
    command = [str(REPOSITORY / '.venv/bin/python'), 'scripts/chat_demo.py', 'bootstrap-current',
               '--launch', 'qualify-start', '--operator-profile', str(args.operator_profile),
               '--database', database, '--operator', 'operator:open-edition-check', '--',
               '--root', str(root), '--state-root', str(state), '--port', str(port),
               *model,
               '--hostname-egress-mode', 'allow-all',
               '--hostname-egress-resolver', '1.1.1.1', '--duration', '3600',
               *(item for value in args.private_uid_exclusion for item in ('--private-uid-exclusion', value))]
    result = {'name': args.name, 'passed': False}
    with open(log, 'w') as output:
        world = subprocess.Popen(command, cwd=REPOSITORY, stdout=output, stderr=subprocess.STDOUT,
                                 env={**os.environ, 'DEZK_EDITION': 'open',
                                      # --keyed: a key that only the open secret store holds (Ollama ignores it).
                                      **({'DEZK_OPEN_CHECK_KEY': 'open-check-' + uuid.uuid4().hex} if args.keyed else {})})
    try:
        wait_for_line(log, r'Dezk is ready', world, timeout=1800)
        commercial = commercial_services(world_processes(world.pid))
        row = run_turn(root, args.settle, args.turn_timeout)
        result['first_turn'] = row.get('outcome')
        if row.get('outcome') != 'completed' and not args.first_turn_only:
            # The first turn of a fresh world can fail in both editions; the second turn is the check.
            row = run_turn(root, 5, args.turn_timeout)
        answer = ''.join(row.get('chunks') or [])
        host_kernel = f'{platform.system()} {platform.release()}'
        result.update(outcome=row.get('outcome'), answer=answer[:200], host_kernel=host_kernel,
                      commercial_processes=commercial)
        result['passed'] = (row.get('outcome') == 'completed' and answer.strip().startswith('Linux ')
                            and host_kernel not in answer and not commercial)
        if args.keyed or args.model_key_env:
            # The key lives only in the open secret store (docs/editions.md 4a).
            stored = list((state / 'secrets' / 'model-provider-key' / 'keys').glob('*'))
            result.update(secret_store_keys=len(stored))
            result['passed'] = result['passed'] and len(stored) >= 1
    except Exception as error:
        result['error'] = f'{type(error).__name__}: {error}'
    finally:
        (root / 'stop-interactive').touch(mode=0o600) if root.exists() else None
        try:
            world.wait(timeout=180)
        except subprocess.TimeoutExpired:
            world.send_signal(signal.SIGTERM)
            world.wait(timeout=60)
        if not args.keep:
            drop_database(args.operator_profile, database)
            shutil.rmtree(root, ignore_errors=True)
            shutil.rmtree(state, ignore_errors=True)
    print(json.dumps(result, sort_keys=True))
    return 0 if result['passed'] else 1


def checked_model(args, parser):
    """The --fixture-model options for the world; the defaults are unchanged without the --model options."""
    named = (args.model_kind, args.model_base_url, args.model_name)
    if not any(named) and args.model_key_env is None:
        return (['--fixture-model-kind', 'openai', '--fixture-model-base-url', 'http://127.0.0.1:11434/v1',
                 '--fixture-model', 'qwen3.8:27b-mtp-q4_K_M', '--fixture-model-key-env', 'DEZK_OPEN_CHECK_KEY']
                if args.keyed else ['--fixture-model-loopback-ollama'])
    if args.keyed:
        parser.error('--keyed selects its own endpoint and key. With the --model options, name the key with '
                     '--model-key-env instead.')
    if not all(named):
        parser.error('The first-turn model needs --model-kind, --model-base-url and --model.')
    if args.model_key_env is not None:
        if args.model_kind not in ('anthropic', 'openai'):
            parser.error('Only an Anthropic or OpenAI-compatible model sends a key; omit --model-key-env.')
        if not os.environ.get(args.model_key_env):
            parser.error(f'{args.model_key_env} is not set in the environment of the check.')
    elif args.model_kind == 'anthropic':
        parser.error('An Anthropic model needs --model-key-env.')
    return ['--fixture-model-kind', args.model_kind, '--fixture-model-base-url', args.model_base_url,
            '--fixture-model', args.model_name,
            *(['--fixture-model-key-env', args.model_key_env] if args.model_key_env else [])]


def check_existing(args):
    """One turn in a running world; the processes of this run root's world count for the commercial check."""
    result = {'root': str(args.existing_root), 'passed': False}
    try:
        commercial = commercial_services(root_processes(args.existing_root))
        row = run_turn(args.existing_root, args.settle, args.turn_timeout)
        result['first_turn'] = row.get('outcome')
        if row.get('outcome') != 'completed' and not args.first_turn_only:
            row = run_turn(args.existing_root, 5, args.turn_timeout)
        answer = ''.join(row.get('chunks') or [])
        host_kernel = f'{platform.system()} {platform.release()}'
        result.update(outcome=row.get('outcome'), failure=row.get('failure'), answer=answer[:200],
                      host_kernel=host_kernel, commercial_processes=commercial)
        result['passed'] = (row.get('outcome') == 'completed' and answer.strip().startswith('Linux ')
                            and host_kernel not in answer and not commercial)
    except Exception as error:
        result['error'] = f'{type(error).__name__}: {error}'
    print(json.dumps(result, sort_keys=True))
    return 0 if result['passed'] else 1


def drop_database(profile_path, database):
    """Drop the world's database and its owner role; a failure leaves them for the operator."""
    sys.path.insert(0, str(REPOSITORY))
    import psycopg
    from control_plane.database_profile import PrivateDatabaseProfileSource
    profile = PrivateDatabaseProfileSource().read(profile_path)
    try:
        with psycopg.connect(dbname='postgres', user=profile.user, password=profile.password, host=profile.host,
                             port=profile.port, sslmode='verify-full', sslrootcert=profile.sslrootcert,
                             autocommit=True, connect_timeout=5) as connection:
            owner = connection.execute('SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=%s',
                                       (database,)).fetchone()
            connection.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
            if owner is not None and owner[0].startswith('stack_owner_'):
                connection.execute(f'DROP ROLE IF EXISTS "{owner[0]}"')
    except Exception as error:
        print(f'Database cleanup failed: {type(error).__name__}', file=sys.stderr)


if __name__ == '__main__':
    sys.exit(main())
