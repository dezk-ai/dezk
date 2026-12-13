"""Read local demo metadata and probe HTTPS without acquiring user authority."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import time
from urllib.parse import urlsplit
from uuid import UUID


# Every served member is a trusted principal in the access file; a company
# that grows past a fixed handful must not turn the status into "invalid".
MAX_PRINCIPALS = 512
ACCESS_LIMIT = 256 * 1024
ACCESS_FIELDS = {'origin', 'username', 'password', 'expires_at', 'synthetic_only',
                 'model_attempt_limit', 'desktop_verified', 'chat_verified', 'qualification_performed',
                 'principals'}
OPTIONAL_ACCESS_FIELDS = {'web_load_users'}


def extension_access_checks():
    """The further access file fields and their checks (part ``access_checks``): empty without the part, and an access
    file that holds another field is then refused."""
    from workspaces.extensions import launch_part
    checks = launch_part('access_checks')
    return {} if checks is None else checks()


def private_read(directory, name, limit, *, public_certificate=False):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.geteuid())
                or info.st_nlink != 1 or info.st_mode & (0o022 if public_certificate else 0o077) or info.st_size > limit):
            raise ValueError('Invalid private status input.')
        raw = os.read(fd, limit+1)
        if len(raw) > limit:
            raise ValueError('Oversized status input.')
        return raw
    finally:
        os.close(fd)


def access_metadata(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate status input.')
            result[key] = value
        return result
    value = json.loads(raw, object_pairs_hook=unique)
    checks = extension_access_checks()
    if (type(value) is not dict or not ACCESS_FIELDS <= set(value)
            or set(value) - ACCESS_FIELDS - OPTIONAL_ACCESS_FIELDS - set(checks)):
        raise ValueError('Invalid access metadata.')
    if any(name in value and not check(value[name]) for name, check in checks.items()):
        raise ValueError('Invalid access metadata.')
    if 'web_load_users' in value:
        users = value['web_load_users']
        if (type(users) is not list or len(users) > 1000
                or any(type(user) is not str or not 1 <= len(user) <= 150 for user in users)):
            raise ValueError('Invalid fixture user metadata.')
    expiry = value['expires_at']
    principals = value['principals']
    try:
        principal_shape = (type(principals) is dict and 1 <= len(principals) <= MAX_PRINCIPALS
            and value['username'] in principals
            and all(type(name) is str and 1 <= len(name) <= 150
                and type(owner) is dict and set(owner) == {'tenant', 'subject', 'workspace'}
                and all(str(UUID(identifier)) == identifier for identifier in owner.values())
                for name, owner in principals.items()))
    except (ValueError, TypeError, AttributeError):
        principal_shape = False
    if (type(expiry) not in (int, float) or not math.isfinite(expiry) or not 0 <= expiry <= 253402300799
            or value['synthetic_only'] is not True
            or not principal_shape
            or any(type(value[name]) is not bool for name in ('desktop_verified', 'chat_verified', 'qualification_performed'))
            or type(value['model_attempt_limit']) is not int or not 0 <= value['model_attempt_limit'] <= 10000
            or any(type(value[name]) is not str or not 1 <= len(value[name]) <= 1024 for name in ('username', 'password'))
            or type(value['origin']) is not str or len(value['origin']) > 128):
        raise ValueError('Invalid access metadata.')
    origin = urlsplit(value['origin'])
    if (origin.scheme != 'https' or origin.hostname not in ('127.0.0.1', '::1')
            or origin.username is not None or origin.password is not None
            or origin.path or origin.query or origin.fragment
            or origin.port is None or not 1 <= origin.port <= 65535):
        raise ValueError('Only literal loopback HTTPS origins are status targets.')
    return origin.hostname, origin.port, expiry


def https_probe(host, port, ca, *, timeout=2, monotonic=time.monotonic):
    """Only unauthenticated HEAD /; one deadline and a bounded status line."""
    started = monotonic()
    deadline = started+timeout
    result = {'state': 'unreachable', 'status_code': None, 'seconds': None}
    def remaining():
        value = deadline-monotonic()
        if value <= 0:
            raise TimeoutError()
        return value
    try:
        context = ssl.create_default_context(cadata=ca.decode('ascii'))
        with socket.create_connection((host, port), timeout=remaining()) as connection:
            connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with context.wrap_socket(connection, server_hostname=host, do_handshake_on_connect=False) as tls:
                tls.settimeout(remaining())
                tls.do_handshake()
                tls.settimeout(remaining())
                authority = f'[{host}]:{port}' if ':' in host else f'{host}:{port}'
                tls.sendall(f'HEAD / HTTP/1.1\r\nHost: {authority}\r\nConnection: close\r\n\r\n'.encode('ascii'))
                line = bytearray()
                while b'\r\n' not in line and len(line) < 512:
                    tls.settimeout(remaining())
                    chunk = tls.recv(min(128, 512-len(line)))
                    if not chunk:
                        break
                    line.extend(chunk)
                match = re.fullmatch(rb'HTTP/1\.[01] ([1-5][0-9]{2})(?: [^\r\n]*)?', bytes(line).split(b'\r\n', 1)[0])
                if b'\r\n' not in line or match is None:
                    result['state'] = 'invalid-response'
                else:
                    result.update(state='responsive', status_code=int(match[1]))
    except (TimeoutError, socket.timeout):
        result['state'] = 'timeout'
    except (ssl.SSLError, UnicodeError, ValueError):
        result['state'] = 'tls-error'
    except OSError:
        pass
    result['seconds'] = round(max(0, monotonic()-started), 6)
    return result


def status(root, *, wall=time.time, probe=https_probe):
    result = {'schema': 1,
        'access_file': {'state': 'unreadable', 'expires_at': None, 'expired': None},
        'https': {'state': 'not-checked', 'status_code': None, 'seconds': None},
        'qualification': {'chat': 'not-checked', 'desktop': 'not-checked'}}
    directory = None
    try:
        root = Path(root)
        for parent in (root, *root.parents):
            info = parent.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.geteuid())
                    or info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
                raise ValueError('Unsafe status directory.')
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            raw = private_read(directory, 'interactive.json', ACCESS_LIMIT)
        except FileNotFoundError:
            result['access_file']['state'] = 'missing'
            return result
        host, port, expiry = access_metadata(raw)
        result['access_file'] = {'state': 'present', 'expires_at': expiry, 'expired': wall() >= expiry}
        try:
            ca = private_read(directory, 'ca.pem', 65536, public_certificate=True)
        except (OSError, ValueError):
            result['https']['state'] = 'trust-unavailable'
            return result
        result['https'] = probe(host, port, ca)
    except (ValueError, UnicodeError, TypeError):
        result['access_file']['state'] = 'invalid'
    except OSError:
        pass
    finally:
        if directory is not None:
            os.close(directory)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args(argv)
    print(json.dumps(status(args.root), sort_keys=True))
