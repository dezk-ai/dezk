"""The runtime's scheduler for the company assistant routines.

The worker is ``manage.py run_assistant_routines --watch``. It runs as the
web process's uid with the web environment, because the administrative round
service and the alert notifier admit only that
uid. It starts only where the Admin assistant is on.
ADR 0068 amendment 2026-11-01: it runs on its own thread of
the web worker process (``scripts/web_workers.py``), and the launcher restarts
that process with bounded backoff.
docs/editions.md decision 1: in the open edition the process runs the routine
scheduler alone (``start_routine_worker``).
"""


def routine_ready_file(experiment, publisher_uid, environment):
    """The routine worker's private readiness marker, or None where the Admin assistant is off."""
    if environment.get('ADMIN_ASSISTANT_ENABLED') != '1':
        return None
    from chat_runtime import prepare_private_directory
    return prepare_private_directory(experiment.root / 'assistant-routines', publisher_uid) / 'ready'


def start_routine_worker(experiment, model, publisher_uid, environment):
    """docs/editions.md decision 1: the open edition's routine scheduler, alone in the web worker process.
    This process runs no other worker and has no usage socket. Its round
    service and audit socket answer through NullAudit (decision 5). Returns its report."""
    ready = routine_ready_file(experiment, publisher_uid, environment)
    if ready is None:
        return {'enabled': False}
    import subprocess
    from host_support import service_log, wait_for
    from control_plane.database_profile import inherited_descriptors
    descriptors = inherited_descriptors(environment)
    command = [model.python, 'scripts/web_workers.py', '--routines-ready-file', str(ready)]
    def spawn():
        with service_log(experiment.root / 'web-workers.log') as log:
            return subprocess.Popen(command, env=dict(environment), user=publisher_uid, group=publisher_uid,
                extra_groups=(experiment.custody_uid,), cwd=model.runtime, stdout=log, stderr=log,
                stdin=subprocess.DEVNULL, start_new_session=True, pass_fds=descriptors)
    worker = experiment.processes['web-workers'] = spawn()
    def worker_ready():
        if worker.poll() is not None: raise RuntimeError('Web worker process exited during startup.')
        if not ready.is_file(): raise OSError('Web workers are not ready.')
        return True
    wait_for(worker_ready, timeout=20)
    experiment.routine_services = {'web-workers': {'spawn': spawn, 'retry_at': 0, 'delay': 5}}
    return {'enabled': True}


def tick(experiment):
    """Restart a stopped open routine worker with bounded backoff."""
    import time
    now = time.monotonic()
    for name, state in experiment.routine_services.items():
        process = experiment.processes.get(name)
        if process is not None and process.poll() is None:
            state['retry_at'] = 0
        elif state['retry_at'] == 0:
            state['retry_at'] = now + state['delay']
        elif now >= state['retry_at']:
            if process is not None:
                process.wait()
            state['retry_at'] = now + state['delay']
            state['delay'] = min(60, state['delay'] * 2)
            try:
                experiment.processes[name] = state['spawn']()
            except (OSError, RuntimeError):
                pass
