"""ADR 0224: run the page compiler on one page under Landlock and limits.

The model worker starts this file with `python -I` and an empty environment.
It confines itself, then replaces itself with `tsc`:

- Landlock lets it read and run the compiler folder, read the declarations,
  and read and write only the page's temporary folder; every other file
  access, and with ABI 4 or later every TCP bind and connect, is refused.
- No new privileges, no core file, a bounded data size, a bounded file
  size and a bounded CPU time.

It imports only the standard library, so the worker's packages never load here.
Landlock is an operating-system boundary for this process; the limits are
resource guards. Without Landlock it exits with status 3 and runs nothing.
"""
import ctypes
import os
import resource
import sys

_CREATE, _ADD_RULE, _RESTRICT = 444, 445, 446    # x86-64 and arm64 share these numbers.
_RULE_PATH_BENEATH = 1
_VERSION = 1 << 0
(_EXECUTE, _WRITE_FILE, _READ_FILE, _READ_DIR, _REMOVE_DIR, _REMOVE_FILE, _MAKE_CHAR, _MAKE_DIR,
 _MAKE_REG, _MAKE_SOCK, _MAKE_FIFO, _MAKE_BLOCK, _MAKE_SYM) = (1 << bit for bit in range(13))
_REFER, _TRUNCATE, _IOCTL_DEV = 1 << 13, 1 << 14, 1 << 15
UNAVAILABLE = 3
DATA_SIZE = 512 * 1024 * 1024
FILE_SIZE = 4 * 1024 * 1024
CPU_SECONDS = 10


class _Ruleset(ctypes.Structure):
    _fields_ = [('fs', ctypes.c_uint64), ('net', ctypes.c_uint64), ('scoped', ctypes.c_uint64)]


class _PathBeneath(ctypes.Structure):
    _pack_ = 1
    _layout_ = 'ms'
    _fields_ = [('allowed', ctypes.c_uint64), ('fd', ctypes.c_int32)]


def _confine(libc, compiler, types, work):
    abi = libc.syscall(_CREATE, None, 0, _VERSION)
    if abi < 1:
        raise OSError('Landlock is unavailable.')
    handled = ((1 << 13) - 1) | (_REFER if abi >= 2 else 0) | (_TRUNCATE if abi >= 3 else 0) | (
        _IOCTL_DEV if abi >= 5 else 0)
    ruleset = _Ruleset(handled, 0b11 if abi >= 4 else 0, 0b11 if abi >= 6 else 0)
    size = ctypes.sizeof(_Ruleset) if abi >= 6 else 16 if abi >= 4 else 8
    descriptor = libc.syscall(_CREATE, ctypes.byref(ruleset), size, 0)
    if descriptor < 0:
        raise OSError('Landlock ruleset was refused.')
    for path, allowed in ((compiler, _EXECUTE | _READ_FILE | _READ_DIR), (types, _READ_FILE | _READ_DIR),
                          (work, _READ_FILE | _READ_DIR | _WRITE_FILE | _REMOVE_DIR | _REMOVE_FILE | _MAKE_DIR
                           | _MAKE_REG | (_TRUNCATE if abi >= 3 else 0))):
        handle = os.open(path, os.O_PATH | os.O_CLOEXEC | os.O_DIRECTORY)
        try:
            rule = _PathBeneath(allowed & handled, handle)
            if libc.syscall(_ADD_RULE, descriptor, _RULE_PATH_BENEATH, ctypes.byref(rule), 0) != 0:
                raise OSError('Landlock rule was refused.')
        finally:
            os.close(handle)
    if libc.prctl(38, 1, 0, 0, 0) != 0 or libc.syscall(_RESTRICT, descriptor, 0) != 0:
        raise OSError('Landlock was not applied.')
    os.close(descriptor)


def main(argv):
    compiler, types, work = argv
    libc = ctypes.CDLL(None, use_errno=True)
    for limit, value in ((resource.RLIMIT_CORE, 0), (resource.RLIMIT_DATA, DATA_SIZE),
                         (resource.RLIMIT_FSIZE, FILE_SIZE), (resource.RLIMIT_CPU, CPU_SECONDS)):
        resource.setrlimit(limit, (value, value))
    try:
        _confine(libc, compiler, types, work)
    except OSError:
        return UNAVAILABLE
    os.chdir(work)
    binary = os.path.join(compiler, 'tsc')
    os.execve(binary, [binary, '-p', 'tsconfig.json', '--pretty', 'false'], {})


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
