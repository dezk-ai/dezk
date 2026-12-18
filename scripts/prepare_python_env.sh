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

uv_version=0.13.6
arch=$(uname -m)
case "$arch" in
  x86_64|amd64)
    uv_target=uv-x86_64-unknown-linux-gnu
    uv_sha256=f29c3e94ffabd7e6f3ba521dba169a9b7ec12100bf3257087f0f24f6123f3645
    ;;
  *)
    echo "Unsupported architecture for pinned uv $uv_version bootstrap: $arch" >&2
    exit 1
    ;;
esac

uv_root="$root/.uv-tools/uv-$uv_version"
uv_bin="$uv_root/bin/uv"
if [[ ! -x "$uv_bin" ]]; then
  command -v curl >/dev/null || { echo "curl is required to bootstrap uv $uv_version" >&2; exit 1; }
  command -v sha256sum >/dev/null || { echo "sha256sum is required to verify uv $uv_version" >&2; exit 1; }
  tmp_dir=$(mktemp -d)
  trap 'rm -rf "$tmp_dir"' EXIT
  uv_archive="$tmp_dir/$uv_target.tar.gz"
  curl -fsSL -o "$uv_archive" "https://github.com/astral-sh/uv/releases/download/$uv_version/$uv_target.tar.gz"
  echo "$uv_sha256  $uv_archive" | sha256sum -c - >/dev/null
  mkdir -p "$uv_root/bin"
  tar -xzf "$uv_archive" -C "$uv_root/bin" --strip-components=1 "$uv_target/uv"
  chmod 0755 "$uv_bin"
fi
[[ "$("$uv_bin" --version)" == "uv $uv_version "* ]] || {
  echo "The local uv bootstrap does not match $uv_version" >&2
  exit 1
}

export UV_PYTHON_DOWNLOADS=never
export UV_LINK_MODE=copy
export UV_PROJECT_ENVIRONMENT="$venv"
if [[ "$mode" == --demo ]]; then
  rm -rf "$venv" build
  "$uv_bin" sync --frozen --python python3.14 --extra desktop-test --all-groups --no-editable
else
  "$uv_bin" sync --frozen --python python3.14 --all-groups
fi

"$venv/bin/python" -c 'import django; print("Python environment ready; Django", django.get_version())'
