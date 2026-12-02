#!/usr/bin/env python3
"""Start a chat world.

Start checks service readiness without sending sample chats or driving a browser.
Start requires root, a fresh --root directory, and built artifacts.
The launcher sets up no built-in model (ADR 0200): a turn runs on the model
endpoint its company registered under Admin, Models, or ends with a notice.
A synthetic world registers its own model with --fixture-model-* flags, such
as --fixture-model-loopback-ollama, through the ordinary registration path.
status reads access metadata and probes HTTPS without checking chat or desktop behavior.
Start defaults to the small resource profile (ADR 0139).
Use --desktop-resource-profile to choose an explicit trusted profile.
Start runs every tested product feature of the edition by default (--profile full):
alerts, guest and browser tools, node authority, and allow-all hostname egress through
1.1.1.1. Turn one off with its --no- flag, such as --no-guest-tools, or start bare with
--profile minimal. A feature of the full profile can need its own settings in the
environment.
This is a synthetic-data world, not a persistent or production deployment.

Start takes only the start composition and shared fixture options (ADR 0211).
It cannot parse a failure or qualification probe option.
qualify-start starts the same bounded world as start and also takes the
start-mode probe options: --private-uid-exclusion, --cross-company-principal,
--local-tools, the --fixture-model-* group and the start options of the launch services.
A launch service can add launcher modes of its own fixtures.
Every world runs node authority; the old non-node mode, its --web-* failure
probes and the three-principal topology are retired.

Examples:
    sudo .venv/bin/python scripts/chat_demo.py start --root /var/chat-world-1
    sudo .venv/bin/python scripts/chat_demo.py qualify-start --root /var/chat-check-2 \
        --guest-tools --fixture-model-loopback-ollama
Stop start mode with SIGTERM, Ctrl+C, or a stop-interactive file in its root.
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))  # The reader dezk_env, source first
from control_plane import dezk_env  # noqa: E402
import argparse
import os
from pathlib import Path
import stat
import sys

EDGE_VENV = 'DEZK_EDGE_VENV'


def _refuse(error):
    raise error


def select_edge_interpreter(argv):
    """ADR 0279 edge amendment: a launcher setting runs the edge in a second, root-owned environment.

    The edge uses the psycopg of that environment: the C build of 3.3.8 keeps the GIL off (ADR 0279
    amendment of 2026-11-11). Each service that the edge starts keeps the release interpreter.
    """
    venv = dezk_env.get(EDGE_VENV)
    if not venv:
        return
    release_python = Path(__file__).resolve().parents[1] / '.venv/bin/python'
    if Path(sys.prefix) != Path(venv):
        # Decision 11: a root process runs only an interpreter that other accounts cannot change.
        # The check assumes that the root group holds only root, so a root-group write bit is root's own.
        # This is a supply-chain check, not a security boundary.
        try:
            python = Path(venv, 'bin/python')
            interpreter = python.resolve(strict=True)
            if not Path(venv).is_absolute() or Path(venv).resolve() != Path(venv) \
                    or not Path(venv, 'pyvenv.cfg').is_file():
                raise OSError
            paths = [Path(venv), *Path(venv).parents, interpreter, *interpreter.parents]
            for top, directories, files in os.walk(venv, onerror=_refuse):
                paths += [Path(top, name) for name in directories + files]
            for path in paths:
                info = os.lstat(path)
                writable = info.st_mode & (0o002 if info.st_gid == 0 else 0o022)
                if info.st_uid != 0 or (not stat.S_ISLNK(info.st_mode) and writable):
                    raise OSError
        except OSError:
            raise SystemExit('The edge environment is unavailable.') from None
        os.execve(str(python), [str(python), '-u', str(Path(__file__).resolve()), *argv], dict(os.environ))
    sys.executable = str(release_python)
    # A spawned or forkserver child takes the parent's sys.path; give it the release interpreter's own
    # library paths, or it finds the free-threaded standard library (2026-11-09).
    import json
    import multiprocessing.spawn as spawn
    import subprocess
    own = json.loads(subprocess.run([sys.executable, '-I', '-c', 'import json, sys; print(json.dumps(sys.path))'],
                                    check=True, capture_output=True, text=True, timeout=60).stdout)
    edge, prepare = (sys.prefix, sys.base_prefix), spawn.get_preparation_data

    def release_preparation(name):
        kept = [path for path in sys.path if not path.startswith(edge) and path not in own]
        return {**prepare(name), 'sys_path': kept + own}
    spawn.set_executable(sys.executable)
    spawn.get_preparation_data = release_preparation


def run(options, *, demo_mode):
    # Read-only status must not import the lifecycle or control-plane fixture.
    if demo_mode == 'bootstrap-current':
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from scripts.current_database_bootstrap import bootstrap_current
        return bootstrap_current(options)
    if demo_mode == 'start':
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from agent_platform_runtime import source_runtime, start_compatible
        return start_compatible(options, runtime=source_runtime())
    from demo_runtime import main as execute
    return execute(options, demo_mode=demo_mode)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', metavar='command',
                        help='start, bootstrap-current, qualify-start, status, or a fixture mode of a launch service')
    parser.add_argument('options', nargs=argparse.REMAINDER,
                        help='Pass --help after the command for runtime options.')
    args = parser.parse_args(argv)
    if args.command not in ('start', 'bootstrap-current', 'qualify-start', 'status'):
        # docs/editions.md: the fixture modes of a launch service (demo_runtime.fixture_modes); an open
        # tree has none.
        from demo_runtime import fixture_modes
        if args.command not in fixture_modes():
            parser.error(f'unknown command {args.command!r}')
    if args.command == 'status':
        from demo_status import main as inspect_status
        return inspect_status(args.options)

    if args.command == 'start':
        select_edge_interpreter(argv if argv is not None else sys.argv[1:])
        print(f"edge interpreter {sys.version.split()[0]} gil={getattr(sys, '_is_gil_enabled', lambda: True)()}",
              file=sys.stderr, flush=True)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from agent_platform_runtime import runtime_signals
    with runtime_signals():
        run(args.options, demo_mode=args.command)


if __name__ == '__main__':
    dezk_env.migrate()
    main(sys.argv[1:])
