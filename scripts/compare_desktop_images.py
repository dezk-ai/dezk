#!/usr/bin/env python3
"""Compare two unpacked or mounted desktop guest root filesystems by content.

The comparison reads both trees and never writes to them.
It records each path's type, permission bits, owner, group, symlink target,
device number and, for regular files, its SHA-256 digest.
It ignores timestamps, inode numbers, hard-link counts and squashfs layout,
because a rebuilt image cannot reproduce them.
Each differing path is classified by the first matching rule in EXPECTED_RULES;
a path no rule matches is reported as still different.
A Python bytecode file whose digest differs is expected only when its code is
proven equal: its body after the 16-byte header matches, or both bodies load
with marshal into equal code objects.
Run it as root so that every file is readable.
"""
import argparse
import fnmatch
import hashlib
import json
import marshal
import os
from pathlib import Path
import stat
import sys


# (glob, reason). A glob matches the relative path; "**" spans directories.
# Every rule names why the difference cannot or need not be reproduced.
EXPECTED_RULES = (
    ('var/log/**', 'build-time logs record dates, durations and command lines'),
    ('var/lib/apt/lists/**', 'apt index caches hold the archive state on the day they were fetched'),
    ('var/cache/ldconfig/aux-cache', 'ldconfig cache keyed by file timestamps'),
    ('var/cache/debconf/*-old', 'debconf backup written on every package transaction'),
    ('var/lib/dpkg/*-old', 'dpkg backup written on every package transaction'),
    ('etc/resolv.conf', 'the build host resolver, copied in for package fetches'),
)


def _match(path, pattern):
    if pattern.startswith('**/'):
        return fnmatch.fnmatchcase(path, pattern[3:]) or fnmatch.fnmatchcase(path, pattern)
    if pattern.endswith('/**'):
        prefix = pattern[:-3]
        return path == prefix or path.startswith(prefix + '/')
    return fnmatch.fnmatchcase(path, pattern)


def classify(path, rules=EXPECTED_RULES):
    """Return the reason a difference at path is expected, or None."""
    for pattern, reason in rules:
        if _match(path, pattern):
            return reason
    return None


PYC_HEADER = 16


def bytecode_equivalence(reference, candidate):
    """Return why two bytecode files are equivalent, or None when that is not proven."""
    before, after = Path(reference).read_bytes(), Path(candidate).read_bytes()
    if before[:8] != after[:8]:
        return None
    if before[PYC_HEADER:] == after[PYC_HEADER:]:
        return 'bytecode differs only in the source timestamp in its header'
    # Both images are operator build artifacts; marshal is not safe for untrusted input.
    try:
        same = marshal.loads(before[PYC_HEADER:]) == marshal.loads(after[PYC_HEADER:])
    except (EOFError, TypeError, ValueError):
        return None
    if same:
        return 'bytecode differs only in marshal reference flags; the code objects are equal'
    return None


def _digest(path):
    with open(path, 'rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def describe(path):
    """Return the comparable attributes of one path, without following symlinks."""
    info = os.lstat(path)
    mode = info.st_mode
    record = {'mode': stat.S_IMODE(mode), 'uid': info.st_uid, 'gid': info.st_gid}
    if stat.S_ISREG(mode):
        record.update(type='file', size=info.st_size, sha256=_digest(path))
    elif stat.S_ISDIR(mode):
        record['type'] = 'dir'
    elif stat.S_ISLNK(mode):
        record.update(type='symlink', target=os.readlink(path))
    elif stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
        record.update(type='char' if stat.S_ISCHR(mode) else 'block',
                      rdev=[os.major(info.st_rdev), os.minor(info.st_rdev)])
    elif stat.S_ISFIFO(mode):
        record['type'] = 'fifo'
    else:
        record['type'] = 'socket'
    return record


def inventory(root, exclude=('proc', 'sys')):
    """Map each relative path under root to its attributes."""
    root = Path(root)
    result = {}
    for directory, names, files in os.walk(root):
        relative = Path(directory).relative_to(root)
        if relative == Path('.'):
            names[:] = [name for name in names if name not in exclude]
        names.sort()
        for name in names + sorted(files):
            path = Path(directory) / name
            result[str(relative / name) if relative != Path('.') else name] = describe(path)
    return result


def compare(reference, candidate, rules=EXPECTED_RULES, roots=None):
    """Compare two inventories and classify every difference.

    roots is the (reference, candidate) pair of directories; without it no
    bytecode file is read and every bytecode difference stays unexplained.
    """
    report = {'identical': 0, 'expected': {}, 'different': {}}
    for path in sorted(set(reference) | set(candidate)):
        before, after = reference.get(path), candidate.get(path)
        if before == after:
            report['identical'] += 1
            continue
        if before is None:
            change = {'only_in': 'candidate', 'candidate': after}
        elif after is None:
            change = {'only_in': 'reference', 'reference': before}
        else:
            change = {'fields': sorted(key for key in set(before) | set(after)
                                       if before.get(key) != after.get(key)),
                      'reference': before, 'candidate': after}
        reason = classify(path, rules)
        if (reason is None and roots and path.endswith('.pyc')
                and 'fields' in change and set(change['fields']) <= {'sha256', 'size'}):
            reason = bytecode_equivalence(Path(roots[0]) / path, Path(roots[1]) / path)
        if reason is None:
            report['different'][path] = change
        else:
            change['reason'] = reason
            report['expected'][path] = change
    return report


def summary(report, limit):
    lines = [f"identical: {report['identical']}",
             f"expected: {len(report['expected'])}",
             f"different: {len(report['different'])}"]
    reasons = {}
    for change in report['expected'].values():
        reasons[change['reason']] = reasons.get(change['reason'], 0) + 1
    for reason, count in sorted(reasons.items()):
        lines.append(f'  expected {count}: {reason}')
    for path, change in list(report['different'].items())[:limit]:
        detail = change.get('only_in') and 'only in ' + change['only_in'] or ','.join(change['fields'])
        lines.append(f'  different {path}: {detail}')
    if len(report['different']) > limit:
        lines.append(f"  ... {len(report['different']) - limit} more")
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference', type=Path, help='root of the pinned image')
    parser.add_argument('candidate', type=Path, help='root of the rebuilt image')
    parser.add_argument('--json', type=Path, help='write the full report here')
    parser.add_argument('--limit', type=int, default=200, help='different paths to print')
    args = parser.parse_args(argv)
    for root in (args.reference, args.candidate):
        if not root.is_dir():
            parser.error(f'Not a directory: {root}')
    report = compare(inventory(args.reference), inventory(args.candidate),
                     roots=(args.reference, args.candidate))
    if args.json:
        args.json.write_text(json.dumps(report, indent=1, sort_keys=True) + '\n')
    print(summary(report, args.limit))
    return 1 if report['different'] else 0


if __name__ == '__main__':
    sys.exit(main())
