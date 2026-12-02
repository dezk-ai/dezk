#!/usr/bin/env bash
# Run workspaces/benchmark_host_loop.py in parallel processes against one PostgreSQL.
# It uses a scripted model and no model service. Select a private cluster first, with the
# DEZK_DB_* variables that local tests use. Never point this at a shared database.
# Usage: scripts/benchmark_host_loop.sh PROCESSES TURNS_PER_PROCESS [CONCURRENCY] [MODEL_SECONDS]
set -euo pipefail
processes=${1:?processes} turns=${2:?turns} concurrency=${3:-1} seconds=${4:-0}
python=${PYTHON:-.venv/bin/python}
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
export BENCH_START=$(( $(date +%s) + 12 + processes / 4 ))
export BENCH_TURNS=$turns BENCH_CONCURRENCY=$concurrency BENCH_MODEL_SECONDS=$seconds
for index in $(seq 1 "$processes"); do
  DEZK_DB_NAME=bench$index "$python" manage.py test workspaces.benchmark_host_loop --noinput \
    > "$out/$index.out" 2>&1 &
done
wait
"$python" - "$out" <<'P'
import glob, json, sys
rows = [json.loads(line) for name in glob.glob(sys.argv[1] + '/*.out') for line in open(name, errors='replace')
        if line.startswith('{"turns"')]
wall = max(row['wall_seconds'] for row in rows)
total = sum(row['turns'] for row in rows)
print(json.dumps({'finished': len(rows), 'turns': total, 'wall_seconds': wall,
                  'turns_per_second': round(total / wall, 1),
                  'p50_ms': max(row['p50_ms'] for row in rows), 'p95_ms': max(row['p95_ms'] for row in rows)}))
P
