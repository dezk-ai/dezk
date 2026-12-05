#!/usr/bin/env bash
# Download and verify a published Dezk Community bundle, then run its installer.
# https://dezk.ai/community/quick-setup/install.sh serves this file from the pinned Community release.
#
# What this script verifies (docs/community-install.md, "Quick setup checks"):
# - Each downloaded release file and the bundle's community.json match SHA256SUMS of the same release page.
#   HTTPS to github.com is the trust root: this check finds a damaged or incomplete download, not a release
#   page that someone changed, because SHA256SUMS comes from that page.
# - The installer then checks every file that community.json and release.json name, before it changes the host.
# It passes no --manifest-sha256: a digest computed from the same download would compare community.json with itself.
set -euo pipefail

if (( $# > 1 )); then
  echo 'Usage: bash dezk-community-setup.sh [RELEASE_TAG]' >&2
  exit 1
fi

fetch() {
  curl -fsSL --proto '=https' --proto-redir '=https' "$@"
}

fail() { printf '%s\n' "$*" >&2; exit 1; }

# Read the key without echo or shell tracing. Pass it only to the catalog
# check and the verified installer, never to the release download commands.
set +x
unset model_secret
model_secret=''
printf '%s\n' 'Where is your model?' \
  '1. Ollama on this host' '2. OpenAI or an OpenAI-compatible server' \
  '3. Anthropic' '4. Another Ollama server' '5. llama-server' \
  '6. I need a model first'
read -rp 'Choose 1–6: ' choice
case "$choice" in
  1) kind=ollama; base=http://127.0.0.1:11434 ;;
  2) kind=openai
     read -rp 'API base URL (for OpenAI, https://api.openai.com): ' base
     base=${base%/}; base=${base%/v1} ;;
  3) kind=anthropic; base=https://api.anthropic.com ;;
  4|5) if [[ $choice == 4 ]]; then kind=ollama; else kind=llama-server; fi
       read -rp 'Server URL including port: ' base ;;
  6) echo 'Choose a local or hosted model at https://dezk.ai/community/quick-setup/#choose-model, then run this script again.'
     exit 0 ;;
  *) fail 'Run setup again and choose one of the listed options.' ;;
esac

model=''
if [[ $kind != ollama ]]; then
  read -rp 'Exact model ID from your provider or server: ' model
  [[ -n $model ]] || fail 'Enter a model ID and run setup again.'
fi
if [[ $kind == anthropic || $kind == openai ]]; then
  printf 'API key (hidden; leave empty only for a server without a key): ' >&2
  IFS= read -rs model_secret
  printf '\n' >&2
  [[ $kind != anthropic || -n $model_secret ]] || fail 'Anthropic requires an API key.'
fi

# Inspect catalog metadata only. Do not follow redirects or generate tokens.
available=$(python3 - "$kind" "$base" "$model" 3<<<"$model_secret" <<'PY'
import http.client
import ipaddress
import json
import os
import re
import sys
from urllib.parse import quote, urlsplit

kind, base, model = sys.argv[1:]
key = os.fdopen(3).read().removesuffix('\n')
try:
    url = urlsplit(base)
    host, port = url.hostname, url.port
    if (not host or len(base) > 253 or not base.isascii() or not base.isprintable()
            or url.username is not None or url.password is not None
            or url.path not in ('', '/') or url.query or url.fragment
            or url.scheme not in ('http', 'https')):
        sys.exit('Enter the server URL with only the scheme, host and port.')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
        if not all(re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', label)
                   for label in host.split('.')):
            sys.exit('Enter a valid server host name.')
    loopback = host == 'localhost' or (address and address.is_loopback)
    private = address and any(address in ipaddress.ip_network(n) for n in
                              ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', 'fc00::/7'))
    if address and not loopback and (address.is_link_local or address.is_multicast
                                     or address.is_unspecified or address.is_reserved
                                     or address == ipaddress.ip_address('fd00:ec2::254')):
        sys.exit('Enter the address of your model server.')
    if url.scheme == 'http' and not (loopback or (private and not key)):
        sys.exit('Use HTTPS for remote credentials and public model servers.')
    if kind == 'anthropic' and any(c in model for c in ('/', '%', chr(92))):
        sys.exit('Enter the exact Anthropic model ID.')
    if len(model) > (128 if kind == 'anthropic' else 512):
        sys.exit('The model ID is too long.')
    if model and (not model.isascii() or not model.isprintable() or ' ' in model
                  or model.startswith('-') or any(s in ('.', '..') for s in model.split('/'))):
        sys.exit('Enter a valid model ID from the server.')
    headers = {}
    if kind == 'anthropic':
        headers = {'x-api-key': key, 'anthropic-version': '2023-06-01'}
        path = '/v1/models/' + quote(model, safe='')
    elif kind == 'ollama':
        path = '/api/tags'
    else:
        path = '/v1/models'
        if key:
            headers['Authorization'] = 'Bearer ' + key
    connection = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
    client = connection(host, port, timeout=10)
    client.request('GET', path, headers=headers)
    reply = client.getresponse()
    if reply.status in (401, 403):
        sys.exit('The model server refused access. Check your key and model permissions.')
    if reply.status != 200:
        sys.exit(f'Model lookup returned HTTP {reply.status}. Check the URL and model ID.')
    limit = 2 * 1024 * 1024
    body = reply.read(limit + 1)
    if len(body) > limit:
        sys.exit('The model catalog is too large. Use the full install guide.')
    data = json.loads(body)
    if kind == 'ollama':
        names = [row['name'] for row in data['models'] if isinstance(row.get('name'), str)
                 and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_./:-]{0,127}', row['name'])]
        if not names:
            sys.exit('Ollama lists no installed models. Download a tool-capable model, then run setup again.')
        print('\n'.join(names))
    elif kind == 'anthropic':
        if data.get('id') != model:
            sys.exit('Enter the exact model ID reported by Anthropic.')
    elif not any(row.get('id') == model for row in data['data']):
        sys.exit('The server did not list that model. Check the model ID and run setup again.')
except (ValueError, OSError, http.client.HTTPException, KeyError, TypeError, AttributeError):
    sys.exit('Could not read the model catalog. Check the server address, TLS and API configuration.')
PY
)
if [[ $kind == ollama ]]; then
  mapfile -t models <<<"$available"
  echo 'Installed Ollama models (choose one that supports tools):'
  PS3='Model number: '
  select model in "${models[@]}"; do
    [[ -n $model ]] || { echo 'Choose a listed number.' >&2; continue; }
    break
  done
  [[ -n $model ]] || fail 'No model selected.'
fi
read -rp 'Administrator email: ' admin_email
[[ -n $admin_email ]] || fail 'Enter the email address of your first Dezk administrator.'

tag=${1:-}
if [[ -z "$tag" ]]; then
  tag=$(fetch https://api.github.com/repos/dezk-ai/dezk/releases/latest |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["tag_name"])')
fi
if [[ ! "$tag" =~ ^[[:alnum:]_][[:alnum:]_.-]*$ ]]; then
  echo 'Enter a valid tag from the Community releases page.' >&2
  exit 1
fi

download_dir=$(mktemp -d "$HOME/dezk-community.XXXXXXXX")
cd "$download_dir"
printf 'Downloading Dezk Community %s to %s\n' "$tag" "$PWD"
release_url="https://github.com/dezk-ai/dezk/releases/download/$tag"
fetch -o SHA256SUMS "$release_url/SHA256SUMS"
archive=$(awk '$2 ~ /^\*?dezk-community-[[:alnum:]][[:alnum:]._-]*\.tar\.gz$/ {
  sub(/^\*/, "", $2)
  print $2
}' SHA256SUMS)
if [[ ! "$archive" =~ ^dezk-community-[[:alnum:]][[:alnum:]._-]*\.tar\.gz$ ]]; then
  echo 'The release must list one Community bundle in SHA256SUMS.' >&2
  exit 1
fi

verify_file() {
  local file=$1 checksum_list=$2
  awk -v name="$file" '$2 == name || $2 == "*" name {
    print
    count++
  }
  END { if (count != 1) exit 1 }' "$checksum_list" |
    sha256sum --strict -c -
}

for file in "$archive" desktop.squashfs vmlinux-6.18.44; do
  fetch -o "$file" "$release_url/$file"
  verify_file "$file" SHA256SUMS
done

bundle=${archive%.tar.gz}
tar -xzf "$archive"
mv desktop.squashfs vmlinux-6.18.44 "$bundle/"
cd "$bundle"
verify_file community.json ../SHA256SUMS

public_origin=''
installer_help=$(bash ./dezk_community_install.sh --help || :)
if [[ $installer_help == *--public-origin* ]]; then
  IFS= read -rp 'Browser HTTPS address (leave blank for local access): ' public_origin || public_origin=''
fi

mkdir -p community/smoke
for image in ubuntu-24.04.squashfs vmlinux-6.18.44; do
  file="community/smoke/$image"
  url=$(python3 -c '
import json
import sys

with open("community.json") as manifest:
    print(json.load(manifest)["files"][sys.argv[1]]["source"])
' "$file")
  fetch -o "$file" "$url"
done

args=(. --admin-email "$admin_email"
      --model-kind "$kind" --model-base-url "$base" --model "$model")
if [[ -n $public_origin ]]; then
  args+=(--public-origin "$public_origin")
fi
if [[ -n $model_secret ]]; then
  # sudo authenticates on the terminal. The verified installer consumes this
  # root-only file; clean it up here as well if the installer fails.
  sudo -v
  key_file=$(sudo mktemp /root/dezk-model-key.XXXXXXXX)
  trap 'sudo rm -f -- "$key_file"' EXIT
  printf '%s' "$model_secret" | sudo tee "$key_file" >/dev/null
  unset model_secret
  args+=(--model-key-env COMMUNITY_MODEL_KEY --model-key-file "$key_file")
fi
sudo ./dezk_community_install.sh "${args[@]}"
