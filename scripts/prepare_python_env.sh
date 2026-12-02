#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "usage: scripts/prepare_python_env.sh [--local|--demo] [--venv PATH]" >&2
  exit 2
}

mode=--local
venv=.venv
while [[ $# -gt 0 ]]; do
  case "$1" in
    --local|--demo) mode=$1; shift ;;
    --venv) [[ $# -ge 2 && -n "$2" ]] || usage; venv=$2; shift 2 ;;
    *) usage ;;
  esac
done

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"

uv_version=0.12.18
uv_root="$root/.uv-tools/uv-$uv_version"
uv_bin="$uv_root/bin/uv"
if [[ ! -x "$uv_bin" ]]; then
  command -v pip >/dev/null || { echo "pip is required to bootstrap uv $uv_version" >&2; exit 1; }
  pip --disable-pip-version-check install --no-deps --target "$uv_root" "uv==$uv_version"
fi
[[ "$("$uv_bin" --version)" == "uv $uv_version "* ]] || {
  echo "The local uv bootstrap does not match $uv_version" >&2
  exit 1
}

export UV_PYTHON_DOWNLOADS=never
export UV_LINK_MODE=copy
if [[ "$mode" == --demo ]]; then
  "$uv_bin" venv --clear --python python3.14 "$venv"
  rm -rf build
  "$uv_bin" pip install --python "$venv/bin/python" '.[desktop-test]'
else
  if [[ ! -x "$venv/bin/python" ]]; then
    "$uv_bin" venv --python python3.14 "$venv"
  fi
  "$uv_bin" pip install --python "$venv/bin/python" -e .
fi

"$venv/bin/python" -c 'import django; print("Python environment ready; Django", django.get_version())'
