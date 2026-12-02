"""Named runtime entry-point call shape (ADR 0211).

The installed command retains trusted source-release staging.
This module reads no deployment asset when it is imported.
"""
from argparse import Namespace
from contextlib import contextmanager
from typing import Protocol


class RuntimeProfileRefused(ValueError):
    """The trusted launcher did not select the requested named profile."""


class RuntimeLauncher(Protocol):
    """The existing parser and one prepared-namespace launch call."""

    def parse_args(self, options: list[str], *, demo_mode: str) -> Namespace: ...

    def launch_prepared(self, args: Namespace) -> None: ...


def _require_dev(args: Namespace) -> None:
    if getattr(getattr(args, 'composition', None), 'profile', None) != 'dev':
        raise RuntimeProfileRefused('The named entry point requires the composition of its profile and a separate state root.')


def launch_dev(options: list[str], *, runtime: RuntimeLauncher) -> None:
    """Parse one named dev selection and launch that exact namespace once."""
    args = runtime.parse_args(options, demo_mode='start')
    _require_dev(args)
    return runtime.launch_prepared(args)


def start_compatible(options: list[str], *, runtime: RuntimeLauncher) -> None:
    """Retain the existing chat start fixtures without naming them dev."""
    args = runtime.parse_args(options, demo_mode='start')
    if getattr(args, 'composition', None) is not None:
        _require_dev(args)
    return runtime.launch_prepared(args)


def source_runtime() -> RuntimeLauncher:
    """Load the existing adapter from the trusted release working directory.

    The operator supplies this release tree, as for prepare_runtime.
    This checks required staging inputs, not filesystem trust or authority.
    """
    from importlib import import_module
    from pathlib import Path
    import sys

    release = Path.cwd()
    files = ('manage.py', 'scripts/demo_runtime.py', 'scripts/chat_demo.py')
    directories = ('control_plane', 'tenancy', 'workspaces', 'publication', 'guest',
                   'tenancy/templates', 'tenancy/static')
    if (not all((release / name).is_file() for name in files)
            or not all((release / name).is_dir() for name in directories)):
        raise RuntimeProfileRefused('Run from the trusted source release checkout with its runtime staging files.')
    # The current launcher uses bare script imports and stages from this tree.
    # Keep that existing contract explicit until construction/package extraction.
    sys.path.insert(0, str(release))
    sys.path.insert(0, str(release / 'scripts'))
    runtime = import_module('demo_runtime')
    if Path(runtime.__file__).resolve() != (release / 'scripts/demo_runtime.py').resolve():
        raise RuntimeProfileRefused('The loaded runtime does not match the selected source release checkout.')
    return runtime


@contextmanager
def runtime_signals():
    """Keep the existing first SIGTERM interrupt and handler restoration."""
    import signal

    def terminate(signum, frame):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def main(argv=None):
    """Launch a named profile from an installed trusted entry point.

    Run from the trusted source release checkout with its built artifacts.
    The runtime still stages code, guest files, templates and its private
    environment from that release. This is not a self-contained wheel.
    Existing install and qualification commands keep their current entry points.
    """
    import argparse

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument('profile', choices=('dev',))
    parser.add_argument('options', nargs=argparse.REMAINDER,
                        help='Existing start options; give --help after the profile from the release checkout.')
    args = parser.parse_args(argv)
    try:
        runtime = source_runtime()
        with runtime_signals():
            return launch_dev(args.options, runtime=runtime)
    except RuntimeProfileRefused as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
