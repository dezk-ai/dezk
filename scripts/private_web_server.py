"""Fixed web server commands; application guards, no public control API."""
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from workspaces.firecracker import ProviderDenied

GUNICORN_VERSION = '26.2.0'
# The service keeps one process, because the web tier holds process-local state.
# A thread holds one database connection at most, so the count is the bound on web connections.
SERVICE_THREADS = 24
# Longer than the 15 s idle limit of the edge client, so that the edge closes an idle connection first.
SERVICE_KEEP_ALIVE = 20


def pinned_version():
    """Refuse a web server package that is missing or that is not the pinned version."""
    try:
        installed=version('gunicorn')
    except PackageNotFoundError as exc:
        raise ProviderDenied('Pinned private web server unavailable.') from exc
    if installed != GUNICORN_VERSION:
        raise ProviderDenied('Pinned private web server unavailable.')


def profile(server):
    """The limits of the service web server (``server`` is ``'service'``); another server refuses."""
    if type(server) is not str or server != 'service':
        raise ProviderDenied('Unknown private web server.')
    pinned_version()
    return dict(server=server, version=GUNICORN_VERSION, production_candidate=True, bounded_workers=True,
        workers_per_replica=1, threads_per_worker=SERVICE_THREADS)


def checked_locator(interpreter, port):
    """Refuse an interpreter that is not an absolute path, or a port outside 1024 to 65535."""
    if (type(interpreter) is not str or not Path(interpreter).is_absolute()
            or any(c in interpreter for c in ('\x00','\n','\r'))
            or type(port) is not int or not 1024 <= port <= 65535):
        raise ProviderDenied('Trusted private interpreter and loopback port required.')


def command(interpreter, port, *, server='service'):
    """The command of the service web server on the loopback ``port``."""
    checked_locator(interpreter, port)
    profile(server)
    bind=f'127.0.0.1:{port}'
    return [interpreter,'-m','gunicorn','control_plane.wsgi:static_application',
        '--bind',bind,'--worker-class','gthread','--workers','1','--threads',str(SERVICE_THREADS),
        '--worker-connections',str(2*SERVICE_THREADS),'--backlog','64','--keep-alive',str(SERVICE_KEEP_ALIVE),
        '--no-control-socket','--timeout','60','--graceful-timeout','5','--max-requests','0',
        '--limit-request-line','8190','--worker-tmp-dir','/dev/shm','--forwarded-allow-ips','127.0.0.1',
        '--error-logfile','-','--log-level','warning']
