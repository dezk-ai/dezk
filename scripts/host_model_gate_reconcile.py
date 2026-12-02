#!/usr/bin/env python3
"""Clear a quarantined host model gate on an explicit operator request (ADR 0198 amendment).

The host model gate's busy value 1 records a model call that was attempted and has no terminal.
No start clears it by itself: ADR 0198 says that a partial gate attempt requires operator
reconciliation. A fresh store writes 2 instead, which the first holder of the exclusive gate lock
clears (`workspaces/local_model.py`).

The operator first finds out what the interrupted call did, then writes a request as root:

  python3 -I -B scripts/host_model_gate_reconcile.py request STATE_ROOT --operator NAME --reason TEXT

The request is a root-only file in the state root. The next start of the install service applies it
once, before the chat edge recovers its dispatch claims. The start takes the gate file's exclusive
lock, reserves an event with the audit sink, clears the value and gives it the outcome. Then it appends
the request and its outcome to a root-only applied record and removes the request. A start that
finds a quarantined gate and no request writes one line that names this command.

This is an application guard that the root operator runs, not a boundary.
"""
import json
import os
from pathlib import Path
import re
import stat
import sys
import time

REQUEST = 'host-model-gate-reconcile.json'
APPLIED = 'host-model-gate-reconcile.applied.jsonl'
OPERATOR = re.compile(r'[A-Za-z0-9._@-]{1,150}')
REQUEST_FIELDS = frozenset({'schema', 'operator', 'reason', 'at'})


class ReconcileRefused(RuntimeError):
    """The request is missing its fields or is not a private root file."""


def _checked(value):
    if (type(value) is not dict or set(value) != REQUEST_FIELDS or value['schema'] != 1
            or type(value['operator']) is not str or not OPERATOR.fullmatch(value['operator'])
            or type(value['reason']) is not str or not 1 <= len(value['reason']) <= 500
            or any(ord(char) < 32 for char in value['reason']) or type(value['at']) is not int or value['at'] <= 0):
        raise ReconcileRefused('The host gate reconcile request has the wrong shape.')
    return value


def write_request(state, operator, reason, *, clock=time.time):
    """Write the one pending request; an earlier request that no start applied refuses a second."""
    value = _checked({'schema': 1, 'operator': operator, 'reason': reason, 'at': int(clock())})
    path = Path(state) / REQUEST
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(descriptor, 'w') as stream:
        json.dump(value, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    return path


def read_request(state):
    path = Path(state) / REQUEST
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_nlink != 1:
        raise ReconcileRefused('The host gate reconcile request is not a private file of this account.')
    try:
        return _checked(json.loads(path.read_text()))
    except ValueError:
        raise ReconcileRefused('The host gate reconcile request has the wrong shape.') from None


def outcome_record(fields):
    """The audit record of the outcome ``fields`` of a reconcile (its operator and the busy value it clears). The
    tree decides, not the environment: an open tree's sink (NullAudit) takes the fields and records
    nothing; a commercial tree composes its record from them with its named part, and refuses when it is missing."""
    from workspaces.edition import COMMERCIAL, open_tree
    from workspaces.extensions import provided
    if open_tree():
        return dict(fields)
    return provided('reconcile_records', {'DEZK_EDITION': COMMERCIAL}).gate_reconcile_record(fields)


def apply_request(state, launcher, gate_path, audit, *, log=print):
    """Apply the operator's request once. Returns the outcome word, or None when there is nothing to do.

    `audit` has `reserve(record)` and `outcome(record, request, outcome)` (AuditSinkClient).
    A model call that holds the gate keeps the request for the next start."""
    if launcher is None:
        return None
    request = read_request(state)
    if request is None:
        try:
            with launcher.exclusive(gate_path) as records:
                if records is not None and records.read_busy() == 1:
                    log('Host model gate quarantined (busy 1): a model call has no terminal. After review, request '
                        'the reconcile with scripts/host_model_gate_reconcile.py.')
        except Exception:  # noqa: BLE001 - the warning never stops a start
            pass
        return None
    with launcher.exclusive(gate_path) as records:
        if records is None:
            log('Host model gate reconcile: a model call holds the gate; the request stays for the next start.')
            return 'held'
        busy = records.read_busy()
        outcome = 'idle'
        if busy != 0:
            record = outcome_record({'operator': request['operator'], 'busy': busy})
            event = audit.reserve(record)  # No reservation, no change.
            result = 'unknown'
            try:
                records.write_busy(0)
                result = 'succeeded'
            except BaseException:
                result = 'failed'
                raise
            finally:
                audit.outcome(record, event, result)
            outcome = 'cleared'
    applied = Path(state) / APPLIED
    descriptor = os.open(applied, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(descriptor, 'a') as stream:
        stream.write(json.dumps({**request, 'busy': busy, 'outcome': outcome}, sort_keys=True) + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    (Path(state) / REQUEST).unlink()
    log(f'Host model gate reconcile by {request["operator"]}: busy {busy}, {outcome}.')
    return outcome


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    request = commands.add_parser('request', help='Write the request that the next start applies once.')
    request.add_argument('state_root')
    request.add_argument('--operator', required=True)
    request.add_argument('--reason', required=True)
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        print('Root required.', file=sys.stderr)
        return 2
    try:
        path = write_request(args.state_root, args.operator, args.reason)
    except FileExistsError:
        print('A request is already pending; the next start applies it.', file=sys.stderr)
        return 1
    except ReconcileRefused as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f'Wrote {path}. Restart the service of the install to apply it.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
