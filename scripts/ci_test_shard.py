#!/usr/bin/env python3
"""Deterministically partition discovered Django test modules across CI shards.

Usage:
    python3 scripts/ci_test_shard.py SHARD TOTAL

SHARD is 1-based (1..TOTAL). Prints one dotted test module name per line for
the requested shard, using greedy largest-first balancing by test count so
every discovered test module runs in exactly one shard.
"""
import collections
import os
from pathlib import Path
import sys
import unittest


def _collect_module_counts(suite):
    counts = collections.Counter()
    failed = []

    def walk(node):
        if isinstance(node, unittest.TestSuite):
            for child in node:
                walk(child)
            return
        if node.__class__.__name__ == '_FailedTest':
            failed.append(node.id())
            return
        counts[node.__class__.__module__] += 1

    walk(suite)
    if failed:
        raise RuntimeError(f'Test discovery import failure(s): {", ".join(sorted(failed))}')
    return counts


# Modules whose wall-clock cost far exceeds their raw test count (e.g., full
# PostgreSQL migration replay tests). Weighted so LPT bin-packing keeps shard
# durations balanced.
HEAVY_MODULE_WEIGHTS = {
    'control_plane.test_compatible_squash': 700,
}


def partition_modules(counts, total):
    """Assign modules to `total` shards via deterministic LPT bin-packing."""
    if total < 1:
        raise ValueError('total shards must be >= 1')
    shards = [[] for _ in range(total)]
    loads = [0] * total
    weighted = {m: max(c, HEAVY_MODULE_WEIGHTS.get(m, 0)) for m, c in counts.items()}
    # Place heaviest modules first; break ties alphabetically for determinism.
    for module, weight in sorted(weighted.items(), key=lambda item: (-item[1], item[0])):
        idx = min(range(total), key=lambda i: (loads[i], i))
        shards[idx].append(module)
        loads[idx] += weight
    return [sorted(shard) for shard in shards]


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        sys.stderr.write('Usage: ci_test_shard.py SHARD TOTAL\n')
        return 2
    shard = int(args[0])
    total = int(args[1])
    if not 1 <= shard <= total:
        sys.stderr.write(f'SHARD must be in 1..{total}, got {shard}\n')
        return 2
    repo_root = str(Path(__file__).resolve().parent.parent)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'control_plane.settings')
    import django
    django.setup()
    suite = unittest.defaultTestLoader.discover(repo_root, top_level_dir=repo_root)
    counts = _collect_module_counts(suite)
    shards = partition_modules(counts, total)
    for module in shards[shard - 1]:
        print(module)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
