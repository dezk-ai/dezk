#!/usr/bin/env python3
"""One web-uid process for the supervised control-plane workers.

ADR 0068 amendment 2026-11-01, Before, another worker and the assistant
routine scheduler (``run_assistant_routines --watch``) were two ``manage.py`` processes with the same uid,
groups, environment and database capability. This process sets Django up once and runs
each command on its own thread with its own readiness marker. Each output line starts with
the worker name.

A worker that ends stops the whole process with exit status 1, and the launcher restarts
the process with bounded backoff. This is a shared availability failure: both workers are
idempotent passes that a restart repeats. No other service stops.
docs/editions.md decision 1: the open edition starts this process with the routine scheduler and the member sweep.
docs/editions.md: a launch service gives each other worker (the ``web_workers`` part): its readiness file option,
its name and its command. The open edition has no such worker, so it refuses the option of one by name.
This process also runs the hourly ADR 0150 member and share sweep on its own thread, whatever workers it
runs. It is the only process of a launch that starts that sweep.
"""
import argparse
import os
from pathlib import Path
import sys
import threading
import traceback
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _worker(name, command, arguments, ended, done):
    def run():
        from django.core.management import call_command
        try:
            call_command(command, *arguments)
        except BaseException:
            traceback.print_exc(file=sys.stderr)
        finally:
            ended.append(name)
            done.set()
    return threading.Thread(target=run, name=name + ':worker', daemon=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    from workspaces.extensions import launch_part
    services = launch_part('web_workers')
    services = () if services is None else services()
    for service in services:
        parser.add_argument(service['option'], dest=service['dest'])
    parser.add_argument('--routines-ready-file')
    args = parser.parse_args(argv)
    selected = [service for service in services if getattr(args, service['dest'])]
    if not (selected or args.routines_ready_file):
        parser.error('a worker readiness file is required')
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'control_plane.settings')
    from workspaces.service_domain import prefix_instance_lines
    prefix_instance_lines('web-workers')
    import django
    django.setup()
    ended, done = [], threading.Event()
    workers = []
    for service in selected:
        workers.append(_worker(service['name'], service['command'],
                               service['arguments'](getattr(args, service['dest'])), ended, done))
    if args.routines_ready_file:
        workers.append(_worker('routines', 'run_assistant_routines',
                               ('--watch', '--ready-file', args.routines_ready_file), ended, done))
    for worker in workers:
        worker.start()
    from tenancy.member_deletion import start_hourly_sweep
    start_hourly_sweep()
    done.wait()
    print(f'web workers stopped: {ended[0]} ended', file=sys.stderr, flush=True)
    sys.exit(1)


if __name__ == '__main__':
    main()
