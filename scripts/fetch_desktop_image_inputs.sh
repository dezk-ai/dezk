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
debian_security=https://snapshot.debian.org/archive/debian-security/20261211T002819Z/pool/updates/main/c/chromium
fetch chromium_156.0.8078.149-1~deb13u1_amd64.deb "$debian_security/chromium_156.0.8078.149-1~deb13u1_amd64.deb" \
 1d901a16f457fd451e817d84a806f67e74575c13b59a9ada23fe9040fac32399
fetch chromium-common_156.0.8078.149-1~deb13u1_amd64.deb \
 "$debian_security/chromium-common_156.0.8078.149-1~deb13u1_amd64.deb" \
 e2fc6da8ca5ca6687f22335ab1033a345b8ca5e9035c51f35b7ba5c4e97110e3
fetch chromium-sandbox_156.0.8078.149-1~deb13u1_amd64.deb \
 "$debian_security/chromium-sandbox_156.0.8078.149-1~deb13u1_amd64.deb" \
 cdbbd326bdeff49d28fccd29eb6eab6d8356ad514159948ffc4f63b69b37f4bb
fetch libjpeg62-turbo_2.1.5-4_amd64.deb \
 https://snapshot.debian.org/archive/debian/20261127T000000Z/pool/main/libj/libjpeg-turbo/libjpeg62-turbo_2.1.5-4_amd64.deb \
 5504299ad0e3c0a9ca9f962a68a650a040db52f9f416a109e74df48d55601d3f
fetch uv-x86_64-unknown-linux-gnu.tar.gz \
 https://github.com/astral-sh/uv/releases/download/0.12.17/uv-x86_64-unknown-linux-gnu.tar.gz \
 fa82fd8dde8e8eefdecada6aa0889666556cfceb690d06e0c3bca49eb3070a63
