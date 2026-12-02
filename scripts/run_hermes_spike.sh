#!/usr/bin/env bash
# Synthetic source compatibility probe; no platform runtime or credentials mounted.
set -euo pipefail
hermes_source=$(realpath "${1:?Pass the pinned Hermes checkout}")
scenario=${2:-text}
case "$scenario" in text|tool|denied|empty-stream) ;; *) exit 2 ;; esac
# The pin is the runtime's own; the old literal was a superseded commit.
expected=$(sed -n 's/^COMMIT = "\([0-9a-f]\{40\}\)"$/\1/p' "$(dirname "$0")/hermes_runtime.py")
test -n "$expected"
test "$(git -C "$hermes_source" rev-parse HEAD)" = "$expected"
git -C "$hermes_source" diff --quiet HEAD
test -x "$hermes_source/.venv/bin/python"
probe=$(realpath "$(dirname "$0")/spike_hermes_provider.py")
exec timeout --kill-after=5s 40s bwrap \
  --unshare-all --die-with-parent --new-session --clearenv \
  --ro-bind /usr /usr --ro-bind /lib /lib --ro-bind /lib64 /lib64 \
  --proc /proc --dev /dev --tmpfs /tmp --dir /home/probe \
  --ro-bind "$hermes_source" /hermes --ro-bind "$probe" /probe.py \
  --setenv HOME /home/probe --setenv HERMES_HOME /home/probe/hermes \
  --setenv PATH /hermes/.venv/bin:/usr/bin --setenv PYTHONPATH /hermes \
  --setenv TERMINAL_ENV local --setenv PLATFORM_HERMES_SANDBOX synthetic-only \
  --chdir /tmp /hermes/.venv/bin/python /probe.py --scenario "$scenario"
