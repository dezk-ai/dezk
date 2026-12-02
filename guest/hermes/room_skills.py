"""ADR 0292: run one pinned helper of a room skill in a room turn's computer.

The model calls the host tool `room.skill.run`. The bridge relays it as a streamed call: it pulls
a bundle of the helper and the room folder files with the skill's prefix, `run_bundle` runs
`python3 -I <helper> <args>` in an empty folder in its own user and network namespaces, and the
bridge streams back the files that the run added or changed. The host stages those files with the
folder version it sent; they reach the room only when the answer posts.

The room computer is fresh for each turn and holds no owner file. The no-network run and the limits
are application guards inside that computer; the microVM is the boundary.
"""
import hashlib
from pathlib import Path
import re
import resource
import shutil
import subprocess
import tempfile

MAX_ARGS, MAX_ARG_CHARS, MAX_STDIN_CHARS = 32, 2048, 48 * 1024
RUN_SECONDS = 20
MEMORY_BYTES = 256 * 1024 * 1024
FILE_BYTES = 256 * 1024           # One room file that an agent writes (room_store.BOT_WRITE_LIMIT).
RETURN_BYTES = 1536 * 1024        # The files one run returns, inside the host's 2 MiB output bound.
OUTPUT_CHARS, ERROR_CHARS = 48 * 1024, 4 * 1024
FILE_NAME = re.compile(r'[^\x00-\x1f\x7f/\\]{1,120}')
HELPER_NAME = re.compile(r'[a-z0-9][a-z0-9_-]{0,47}\.py')

def _checked(arguments):
    if not isinstance(arguments, dict) or not {'skill', 'helper'} <= set(arguments) <= {'skill', 'helper', 'args', 'stdin'}:
        return None
    skill, helper = arguments['skill'], arguments['helper']
    args, stdin = arguments.get('args', []), arguments.get('stdin', '')
    if (type(skill) is not str or type(helper) is not str or type(args) is not list or type(stdin) is not str
            or len(args) > MAX_ARGS or any(type(item) is not str or len(item) > MAX_ARG_CHARS or '\x00' in item
                                           for item in args)
            or len(stdin) > MAX_STDIN_CHARS):
        return None
    return skill, helper, args, stdin


def _limits():
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_BYTES * 4, FILE_BYTES * 4))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def run_helper(script, work, args, stdin):
    """Run the helper with no network, in `work`. Returns (exit code, stdout, stderr)."""
    # The worker runs as an ordinary user (start.sh), so the run takes its own user and network namespaces:
    # it has no network interface, and it is root only inside its namespace.
    command = ['unshare', '--map-root-user', '--net', '--', 'python3', '-I', str(script), *args]
    try:
        done = subprocess.run(command, cwd=work, input=stdin, capture_output=True, text=True, timeout=RUN_SECONDS,
                              env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'HOME': str(work)},
                              preexec_fn=_limits)
    except subprocess.TimeoutExpired:
        return None, '', f'The helper ran longer than {RUN_SECONDS} seconds and was stopped.'
    return done.returncode, done.stdout, done.stderr


def run_bundle(bundle, *, runner=run_helper):
    """Run the helper of a host bundle {code, sha256, helper, prefix, files, args, stdin}. Returns the output
    {exit_code, stdout, stderr, files: {name: text}, not_saved} for the host to stage."""
    code, prefix, files, helper = bundle.get('code'), bundle.get('prefix'), bundle.get('files'), bundle.get('helper')
    checked = _checked({'skill': 'bundle', 'helper': helper, 'args': bundle.get('args', []),
                        'stdin': bundle.get('stdin', '')})
    if (checked is None or type(code) is not str or type(prefix) is not str or not isinstance(files, dict)
            or not HELPER_NAME.fullmatch(helper or '')
            or hashlib.sha256(code.encode('utf-8')).hexdigest() != bundle.get('sha256')):
        return {'exit_code': None, 'stdout': '', 'stderr': 'The helper does not match its pin.', 'files': {},
                'not_saved': []}
    _, _, args, stdin = checked
    base = Path(tempfile.mkdtemp(prefix='room-skill-'))
    try:
        work, script = base / 'work', base / 'helper' / helper
        work.mkdir()
        script.parent.mkdir()
        script.write_text(code, encoding='utf-8')
        before = {}
        for name, text in files.items():
            if type(name) is str and FILE_NAME.fullmatch(name) and name.startswith(prefix) and type(text) is str:
                (work / name).write_text(text, encoding='utf-8')
                before[name] = text
        status, stdout, stderr = runner(script, work, args, stdin)
        changed, not_saved, size = {}, [], 0
        for item in sorted(work.iterdir()):
            name = item.name
            if not item.is_file() or item.is_symlink():
                not_saved.append({'name': name[:120], 'reason': 'not a plain file'})
                continue
            if not name.startswith(prefix) or not FILE_NAME.fullmatch(name):
                not_saved.append({'name': name[:120], 'reason': f'the name does not start with {prefix}'})
                continue
            data = item.read_bytes()
            if len(data) > FILE_BYTES:
                not_saved.append({'name': name, 'reason': 'over 256 KB'})
                continue
            try:
                text = data.decode('utf-8')
            except UnicodeDecodeError:
                not_saved.append({'name': name, 'reason': 'not UTF-8 text'})
                continue
            if before.get(name) == text:
                continue
            if size + len(data) > RETURN_BYTES:
                not_saved.append({'name': name, 'reason': 'this run changed too much at once'})
                continue
            changed[name], size = text, size + len(data)
        return {'exit_code': status, 'stdout': stdout[:OUTPUT_CHARS], 'stderr': stderr[-ERROR_CHARS:],
                'files': changed, 'not_saved': not_saved[:32]}
    finally:
        shutil.rmtree(base, ignore_errors=True)
