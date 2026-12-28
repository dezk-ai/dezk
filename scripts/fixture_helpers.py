"""Small helpers shared by the live qualification fixtures.

The fixtures import this module by its bare name with the scripts directory on
``sys.path``, or as ``scripts.fixture_helpers`` with the repository root on it.
It imports nothing from the repository at module load, so a fixture that never
calls a helper gains no import dependency.
These helpers are test tooling. None of them is an application guard or a
security boundary, and none qualifies a microVM.
"""

from contextlib import contextmanager
import base64
import json
import os
from pathlib import Path
import re
import signal
import time
from uuid import uuid4


# The host model gate: the one store that serialises model turns on a host.
# Its owner is the model worker account the fixtures run model turns as.
HOST_MODEL_ROOT = Path('/var/lib/agent-platform-local-model')
HOST_MODEL_GATE = HOST_MODEL_ROOT / 'host.db'
# The service account that the install creates for the gate.
HOST_MODEL_ACCOUNT, HOST_MODEL_ACCOUNT_UID = 'agent-platform-model', 601
NO_LOGIN_SHELLS = frozenset({'/usr/sbin/nologin', '/sbin/nologin', '/usr/bin/false', '/bin/false'})


def login_account(entry, login_defs=Path('/etc/login.defs')):
    """Whether a pwd entry is a person's login account, not a system service account.

    A uid at or above UID_MIN of login.defs (default 1000), or a login shell, is a login account.
    This is a classification, not an application guard by itself.
    """
    minimum = 1000
    try:
        for line in login_defs.read_text().splitlines():
            fields = line.split()
            if len(fields) == 2 and fields[0] == 'UID_MIN' and fields[1].isdigit():
                minimum = int(fields[1])
    except OSError:
        pass
    return entry.pw_uid >= minimum or entry.pw_shell not in NO_LOGIN_SHELLS


def host_model_account(uid=None):
    """The service account that owns the host model gate.

    An application guard: a gate owned by a login account fails closed, so the model
    work never runs as a person. ``uid`` is the gate owner when the caller has read it.
    """
    import pwd
    from workspaces.errors import ProviderDenied
    entry = pwd.getpwuid(HOST_MODEL_GATE.lstat().st_uid if uid is None else uid)
    if login_account(entry):
        raise ProviderDenied(f'The host model gate is owned by login account {entry.pw_name} ({entry.pw_uid}); '
                             f'give it to the system account {HOST_MODEL_ACCOUNT}.')
    return entry


def wait_display_cleared(driver, *, timeout=5, message='Desktop display did not clear.', require_connect=False):
    """Observe a cleared fixture display; return its elapsed observation time."""
    from host_support import wait_for
    from workspaces.errors import ProviderDenied
    started = time.monotonic()
    last = {}

    def cleared():
        nonlocal last
        last = driver.call('desktop_status')
        if last.get('frame_hidden') is not True or (require_connect and last.get('connect_enabled') is not True):
            raise ProviderDenied(message)
        return True

    try:
        wait_for(cleared, timeout=timeout)
    except RuntimeError as exc:
        observed = {key: last.get(key) for key in ('frame_hidden', 'connect_enabled')}
        raise ProviderDenied(f'{message} Last desktop_status: {observed}.') from exc
    return time.monotonic() - started

CONSOLE_READ_LIMIT = 256 * 1024
_MARKER = re.compile(r'[A-Za-z0-9_.:-]{2,128}')


def require_denial(call, message='Expected host denial.'):
    """Call ``call`` and return the text of the ``ProviderDenied`` it raises.

    Any other outcome, including a normal return, raises ``AssertionError``
    with ``message``.
    """
    from workspaces.errors import ProviderDenied
    try:
        call()
    except ProviderDenied as exc:
        return str(exc)
    raise AssertionError(message)


def shell_check(backend, state, command, marker, timeout=20):
    """Run ``command`` on the guest console and wait for ``marker`` after it succeeds.

    The marker is printed in two quoted halves so the terminal echo of the
    command line cannot satisfy the wait.
    A marker that could not be split that way, or could leave its quotes, is
    refused before anything is written to the guest.
    """
    if not isinstance(marker, str) or not _MARKER.fullmatch(marker):
        raise ValueError('Console marker must be 2 to 128 shell-safe characters.')
    process = backend.processes[backend.jail_id(state)]
    mid = len(marker) // 2
    line = f"{command} && printf '\\n%s%s\\n' '{marker[:mid]}' '{marker[mid:]}'\n"
    process.stdin.write(line.encode())
    process.stdin.flush()
    backend.wait_console(state, marker, timeout=timeout)


def guest_python(source):
    """A guest shell command that runs ``source`` with the guest's ``python3``."""
    encoded = base64.b64encode(source.encode()).decode()
    return "python3 -c \"import base64;exec(base64.b64decode('" + encoded + "'))\""


def console_json(backend, state, command, tag, limit=CONSOLE_READ_LIMIT, timeout=20):
    """Run ``command`` on the guest console and return the JSON printed after ``tag``.

    Only console output written after the command was issued is read, up to
    ``limit`` bytes, and the first line that starts with ``tag`` and a space
    is decoded.
    """
    console = backend.jail(state).parent / 'console.log'
    offset = console.stat().st_size
    shell_check(backend, state, command, str(uuid4()), timeout=timeout)
    with console.open('rb') as source:
        source.seek(offset)
        output = source.read(limit).decode('utf8', 'replace')
    prefix = tag + ' '
    for line in output.splitlines():
        if line.startswith(prefix):
            return json.loads(line.removeprefix(prefix))
    raise AssertionError('Guest observation did not reach the console.')


@contextmanager
def paused_process(pid):
    """Hold a process stopped with SIGSTOP for the block and continue it after.

    The process is addressed by a pidfd, so a recycled pid is never signalled.
    It is continued only if it was stopped, and the pidfd is always closed.
    """
    descriptor = os.pidfd_open(pid)
    paused = False
    try:
        signal.pidfd_send_signal(descriptor, signal.SIGSTOP)
        paused = True
        yield
    finally:
        if paused:
            signal.pidfd_send_signal(descriptor, signal.SIGCONT)
        os.close(descriptor)


_FAILURE_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}')
_FAILURE_STAGE = re.compile(r'[a-z][a-z0-9-]{0,47}')
_FRAME_FILE = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}\.py')
_OPERATION = re.compile(r'[a-z][a-z0-9_.-]{0,63}')


# A host socket or action name, such as content.sock or agent.round.
_RPC_NAME = re.compile(r'[A-Za-z0-9_.-]{1,64}')
_STREAM_ERROR = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}(?:<[A-Za-z_][A-Za-z0-9_]{0,63}){0,2}')


def _stream_break_text(value):
    """Why a provider stream broke, from the transport's closed fields only."""
    if not isinstance(value, dict) or not isinstance(value.get('error'), str) or not _STREAM_ERROR.fullmatch(value['error']):
        return ''
    def number(key):
        item = value.get(key)
        return item if type(item) in (int, float) and 0 <= item < 10**9 else '-'
    model = value.get('model')
    return ' stream=%s reused=%s idle_s=%s bytes=%s stream_s=%s model=%s round=%s' % (
        value['error'], {True: 1, False: 0}.get(value.get('reused'), '-'), number('idle_seconds'),
        number('bytes'), number('stream_seconds'),
        model if isinstance(model, str) and _RPC_NAME.fullmatch(model) else '-', number('round'))


def _provider_failure_text(broker):
    """Append closed provider refusal metadata without leaking provider strings."""
    parts = []
    status = broker.get('provider_http_status')
    if type(status) is int and 100 <= status <= 599:
        parts.append(f' http={status}')
    category = broker.get('provider_error_category')
    if isinstance(category, str) and _FAILURE_STAGE.fullmatch(category):
        parts.append(f' category={category}')
    param = broker.get('provider_error_param')
    if isinstance(param, str):
        from workspaces.remote_llama import REQUEST_FIELDS
        if param in REQUEST_FIELDS:
            parts.append(f' param={param}')
    reason = broker.get('provider_stream_reason')
    if isinstance(reason, str) and _FAILURE_STAGE.fullmatch(reason):
        parts.append(f' reason={reason}')
    return ''.join(parts)


def worker_failure_line(code, result):
    """Log where a failed model worker stopped, from closed report fields only.

    The member sees one generic message per diagnostic code, and the worker's report stays
    private to the run. This line names the exception type, the stage and the deepest code
    location (file, function, line), each checked against a closed shape; it never names the
    failure message, an argument or provider output."""
    failure = result.get('failure')
    stage = result.get('failure_stage')
    frames = result.get('failure_frames')
    # The deepest three locations, deepest first, so a shared check such as validate_text names its caller.
    sites = []
    for frame in reversed(frames[-3:] if isinstance(frames, list) else []):
        file, function, line = (frame.get('file'), frame.get('function'), frame.get('line')) if isinstance(frame, dict) else (None,) * 3
        if (isinstance(file, str) and _FRAME_FILE.fullmatch(file) and isinstance(function, str)
                and _FAILURE_NAME.fullmatch(function) and type(line) is int and 0 < line < 10**6):
            sites.append(f'{file}:{function}:{line}')
    location = ' < '.join(sites) or None
    # The completion rule that stopped the answer and the host operations it still
    # wanted, so an operator can tell a missing read from a misread request. Closed names only.
    broker = result.get('broker_failure') if isinstance(result.get('broker_failure'), dict) else {}
    kind = broker.get('kind')
    wanted = broker.get('missing') if isinstance(broker.get('missing'), list) else []
    wanted = [item for item in wanted[:8] if isinstance(item, str) and _OPERATION.fullmatch(item)]
    # The exception the broker caught first, when a later check raised the reported one: a round that
    # ended unknown is refused afterwards, and only its first error says why. Type and deepest locations only.
    cause = broker.get('type')
    cause_sites = []
    for frame in reversed(broker.get('frames')[-3:] if isinstance(broker.get('frames'), list) else []):
        function, line = (frame.get('function'), frame.get('line')) if isinstance(frame, dict) else (None, None)
        if isinstance(function, str) and _FAILURE_NAME.fullmatch(function) and type(line) is int and 0 < line < 10**6:
            cause_sites.append(f'{function}:{line}')
    cause_text = (f' cause={cause} cause_at={" < ".join(cause_sites) or "-"}'
                  if isinstance(cause, str) and _FAILURE_NAME.fullmatch(cause) else '')
    service, action = broker.get('rpc_service'), broker.get('rpc_action')
    if cause_text and isinstance(service, str) and _RPC_NAME.fullmatch(service):
        cause_text += f' refused_by={service}:{action if isinstance(action, str) and _RPC_NAME.fullmatch(action) else "-"}'
    if cause_text:
        cause_text += _stream_break_text(broker.get('stream_break'))
        cause_text += _provider_failure_text(broker)
    return 'Model worker failed: code=%s stage=%s failure=%s at=%s rule=%s wanted=%s%s' % (code,
        stage if isinstance(stage, str) and _FAILURE_STAGE.fullmatch(stage) else '-',
        failure if isinstance(failure, str) and _FAILURE_NAME.fullmatch(failure) else '-',
        location or '-', kind if isinstance(kind, str) and _FAILURE_NAME.fullmatch(kind) else '-',
        ','.join(wanted) or '-', cause_text)


def audit_settled(report):
    """A worker's audit is settled: it had no audit target (``audit_stopped``), or the round record part of an
    extension says that its target keeps the worker's records (docs/editions.md decision 5)."""
    if report.get('audit_stopped') is True:
        return True
    from workspaces.extensions import provided
    part = provided('round_record_target')
    return part is not None and part.settled(report) is True


def remote_worker_settled(report):
    """A remote worker confirms provider and audit settlement without using the local gate."""
    return (isinstance(report, dict) and report.get('host_gate_required') is False
            and report.get('stream_settled') is True and audit_settled(report))


def reported_provider_wait(result, code):
    """ADR 0316 amendment of 2026-12-28: ``{'until': time or None}`` of a worker whose turn waits for its model
    provider or its member's answer, or None. The host's queue decides whether and until when the turn waits."""
    from workspaces.denials import WAIT_CODES
    wait = result.get('provider_wait')
    if code not in WAIT_CODES or not isinstance(wait, dict) or set(wait) != {'until'}:
        return None
    until = wait['until']
    return {'until': until} if until is None or type(until) in (int, float) and 0 < until < 2**40 else None


def model_worker_result(stdout, returncode):
    """Read only closed failure metadata from a private worker report."""
    from workspaces.denials import DiagnosticDenied, RecoverableProviderTimeout, checked, further_fields
    try:
        result = json.loads(stdout)
        if not isinstance(result, dict):
            raise ValueError
    except (ValueError, UnicodeError):
        raise DiagnosticDenied('worker-failed') from None
    if returncode:
        detail = checked(result.get('diagnostic'))
        code = detail['code']
        wait = reported_provider_wait(result, code)
        timeout_proof = (isinstance(result.get('broker_failure'), dict)
                         and (result.get('outcome'), result['broker_failure'].get('type')) in (
                             ('failed', 'ProviderTransportTimeout'),
                             ('unknown', 'ProviderTransportTimeout'),
                             ('denied', 'ModelNotAttempted')))
        if (code == 'provider-unreachable' and timeout_proof
                and result.get('failure_stage') == 'model-rounds'
                and result.get('host_gate_idle') is True
                and result.get('stream_settled') is True
                and audit_settled(result)):
            error = RecoverableProviderTimeout()
            if wait is not None:
                error.provider_wait = wait
            raise error
        error = DiagnosticDenied(code, **further_fields(detail))
        # The dispatch loop logs this line, unless the member's Stop ended the worker.
        error.worker_failure = worker_failure_line(code, result)
        if wait is not None:
            error.provider_wait = wait
        raise error
    # Remote endpoints do not use the host's local-model gate (ADR 0076).
    # Keep its actual busy observation intact. Only the trusted worker's
    # explicit non-use plus provider/audit settlement can replace that check.
    remote_settled = remote_worker_settled(result)
    if result.get('completed') is not True or not (result.get('host_gate_idle') is True or remote_settled):
        raise DiagnosticDenied('outcome-unconfirmed')
    return result
