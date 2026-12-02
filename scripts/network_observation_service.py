"""The ADR 0120 observation report service for one node.

``serve`` runs under the node's account, the one that owns the egress world
and the observation store its generation services write. It answers the
``report`` action for the configured reader uids only (the control plane's
web account) and expires rows past the thirty-day retention at most hourly.
The socket is placed where the reader's group reaches it.
"""
import argparse
from contextlib import ExitStack
import os
import signal
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from workspaces.service_rpc import ServiceStop, serve  # noqa: E402
from workspaces.network_observation import NetworkObservationService  # noqa: E402
from workspaces.network_observation_selection import open_observation_store  # noqa: E402


def run(store_path, socket_path, readers, group=None, profile_fd=None):
    # First, before the stores open. It records the request; a
    # second SIGINT forces the stop.
    with ServiceStop((signal.SIGTERM, signal.SIGINT), force_on_repeat=(signal.SIGINT,)) as stop:
        serve_instance(stop, store_path, socket_path, readers, group, profile_fd)


def serve_instance(stop, store_path, socket_path, readers, group=None, profile_fd=None):
    """The service body; the node domain process runs it on a thread with its own stop."""
    # The store closes also when a failure ends the startup.
    with ExitStack() as closing:
        store = open_observation_store(store_path, profile_fd)
        closing.callback(store.close)
        core = NetworkObservationService(store, reader_uids=frozenset(readers))
        core.maintain()
        stop.run(lambda: serve(socket_path, core, group), poll_interval=.5)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    serving = commands.add_parser('serve')
    serving.add_argument('--store', type=Path, required=True,
                         help='the node store, <egress world root>/network-observations.sqlite3')
    serving.add_argument('--socket', type=Path, required=True)
    serving.add_argument('--reader-uid', type=int, action='append', required=True)
    serving.add_argument('--group', type=int)
    serving.add_argument('--observation-profile-fd', type=int)
    args = parser.parse_args(argv)
    run(args.store, args.socket, args.reader_uid, args.group, args.observation_profile_fd)
    return 0


if __name__ == '__main__':
    os.umask(0o077)
    sys.exit(main())
