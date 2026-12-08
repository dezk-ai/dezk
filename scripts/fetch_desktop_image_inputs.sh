#!/usr/bin/env bash
set -euo pipefail
# Fetch the pinned third-party inputs that scripts/build_desktop_image_2604.sh installs.
# Each file is checked against its pinned digest; a mismatch deletes it and fails.
# The Hermes runtime inputs come from scripts/hermes_runtime.py prepare, not from here.
output="${1:?input directory to create or complete}"
mkdir -p "$output"
fetch() {
 local name="$1" url="$2" digest="$3"
 if [[ ! -f "$output/$name" ]]; then
  curl --fail --location --silent --show-error --proto '=https' --output "$output/$name.part" "$url"
  mv "$output/$name.part" "$output/$name"
 fi
 if ! printf '%s  %s\n' "$digest" "$output/$name" | sha256sum --check --quiet; then
  rm -f "$output/$name"
  echo "Pinned input failed verification: $name" >&2
  exit 1
 fi
}
# The pinned inputs of the browser of a guest overlay, which the build installs in place of Chromium.
# A tree without one fetches none.
project="$(cd "$(dirname "$0")/.." && pwd)"
overlay_inputs=$(cd "$project" && python3 scripts/package_guest_overlays.py --repository "$project" inputs)
while read -r name url digest; do
 [[ -n "$name" ]] || continue
 fetch "$name" "$url" "$digest"
done <<< "$overlay_inputs"
# The Chromium of Dezk Community Edition, from the Debian snapshot archive.
debian_security=https://snapshot.debian.org/archive/debian-security/20261204T015000Z/pool/updates/main/c/chromium
fetch chromium_156.0.8078.129-1~deb13u1_amd64.deb "$debian_security/chromium_156.0.8078.129-1~deb13u1_amd64.deb" \
 768bbed221cd6ae24879eb1cae3a131be216e14f66413db97bb15bf77e73adc5
fetch chromium-common_156.0.8078.129-1~deb13u1_amd64.deb \
 "$debian_security/chromium-common_156.0.8078.129-1~deb13u1_amd64.deb" \
 e6f04d70c96c6ed5c7addf57322cb336b4051ca917137658d3f0c27257cabc3c
fetch chromium-sandbox_156.0.8078.129-1~deb13u1_amd64.deb \
 "$debian_security/chromium-sandbox_156.0.8078.129-1~deb13u1_amd64.deb" \
 3ff2564e8ed17ae7650dad7ac6cb5305280bf12969c5f5ded061654584010961
fetch libjpeg62-turbo_2.1.5-4_amd64.deb \
 https://snapshot.debian.org/archive/debian/20261127T000000Z/pool/main/libj/libjpeg-turbo/libjpeg62-turbo_2.1.5-4_amd64.deb \
 5504299ad0e3c0a9ca9f962a68a650a040db52f9f416a109e74df48d55601d3f
fetch uv-x86_64-unknown-linux-gnu.tar.gz \
 https://github.com/astral-sh/uv/releases/download/0.12.17/uv-x86_64-unknown-linux-gnu.tar.gz \
 fa82fd8dde8e8eefdecada6aa0889666556cfceb690d06e0c3bca49eb3070a63
