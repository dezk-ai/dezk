"""The kernel credentials of a Unix socket peer (SO_PEERCRED).

This only reads what the kernel reports. Each caller decides which peer it accepts;
that check is the operating-system boundary, not this helper.
"""
import socket
import struct

_CREDENTIALS = struct.Struct('3i')


def peer_credentials(sock):
    """The peer's (pid, uid, gid) as the kernel recorded them at connect."""
    return _CREDENTIALS.unpack(sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _CREDENTIALS.size))


def peer_uid(sock):
    return peer_credentials(sock)[1]


def connect_jail_socket(path, *, timeout):
    """A connected socket to the Unix socket a jailed process made at ``path``.

    The jailed process can write in its jail directory, so it could put a symlink to a
    host socket in place of its own. The directory is opened without following a link,
    the name must be a socket and not a link, and after the connect the peer must run
    as the uid that owns that socket file: a name swapped between the check and the
    connect reaches a peer of another uid and is refused. This is an application guard
    on the root edges, not a boundary; it adds nothing the jail does not already give.
    """
    import os
    import stat
    from pathlib import Path
    from .firecracker import ProviderDenied
    path = Path(path)
    if not path.is_absolute() or path.name in ('', '.', '..'):
        raise ProviderDenied('Guest socket path is invalid.')
    directory = os.open(path.parent, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
        if not stat.S_ISSOCK(info.st_mode):
            raise ProviderDenied('Guest socket is not a socket.')
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.settimeout(timeout)
            connection.connect(f'/proc/self/fd/{directory}/{path.name}')
            if peer_uid(connection) != info.st_uid:
                raise ProviderDenied('Guest socket peer changed.')
        except BaseException:
            connection.close()
            raise
        return connection
    finally:
        os.close(directory)
