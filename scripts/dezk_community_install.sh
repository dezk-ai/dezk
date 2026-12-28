#!/usr/bin/env bash
# Install Dezk Community Edition on one clean Ubuntu 24.04 or 26.04 host with KVM (docs/editions.md decision 6).
#
#   sudo ./dezk_community_install.sh BUNDLE [options]
#   sudo ./dezk_community_install.sh BUNDLE --upgrade [--manifest-sha256 HEX]
#
# BUNDLE is a local Community Edition bundle directory that scripts/dezk_community_bundle.py wrote: the
# release bundle files, community.json and community/ (Firecracker, the diagnostic guest image and the
# PostgreSQL 18 packages used on 24.04). The script:
#   1. copies each file that community.json and release.json name into a root-only folder and verifies the
#      copy before any other change, and then uses only the copy; it checks the options and what the host
#      holds; then it installs the Ubuntu base packages from the host's configured APT sources and PostgreSQL 18
#      from the bundle on 24.04 or the configured APT sources on 26.04. It adds no apt repository.
#   2. stages the release with the release's own stager;
#   3. installs the pinned Firecracker and the pinned diagnostic guest image from the bundle;
#   4. creates a loopback TLS PostgreSQL cluster and a root-only operator profile;
#   5. creates the open world with scripts/dezk_open.py install, and stops it when it is ready;
#   6. holds the release's platform skill seeds with scripts/dezk_open.py release-skills, then
#      installs and starts dezk-community.service, which runs scripts/dezk_open.py start at each boot, and
#      installs the operator command wrapper /usr/local/sbin/dezk-manage, and the daily expiry timer
#      dezk-community-expiry.timer, which runs scripts/dezk_open.py expire while the world runs;
#   7. prints the first administrator's one-time set-up link once.
#
# With --upgrade it upgrades an install: it verifies the bundle, stages its release beside the
# serving one, and runs scripts/dezk_open_upgrade.py of the new release. That stops the service, captures
# the databases, migrates, starts the new release, and rolls back to the previous release on a failure.
# Run an upgrade in tmux or with systemd-run, so that a closed terminal does not stop it (docs/community-install.md).
#
# Options:
#   --upgrade                 Upgrade an install to this bundle's release.
#   --admin-email EMAIL       The first company administrator (required for a new install). The script makes
#                             their account with no password and prints a set-up link that works once, for 24 hours.
#   --company-name NAME       The name of the company (default "My company").
#   --synthetic-member        A check world: the synthetic member with a generated password, no administrator.
#   --reissue-admin-link      On an installed host: print a new set-up link while the administrator has no password.
#   --reset-admin-authenticator
#                             On an installed host: remove the authenticator app of the first administrator, who lost it.
#   --manifest-sha256 HEX     Refuse a bundle whose community.json has another SHA-256 digest.
#   --port N                  The loopback HTTPS port of the web interface (default 18443). An install keeps it.
#   --public-origin URL       An existing HTTPS address that forwards to the loopback web port.
#   --memory-reserve-gib N    Host memory that guests never take (default 4). An install keeps it.
#   --loopback-model          Register the loopback Ollama endpoint (127.0.0.1:11434) during the install.
#   --model-base-url URL --model NAME [--model-kind KIND] [--model-key-env NAME]
#                             Register this model endpoint during the install. The edition ships no model.
#   --model-key-file PATH     A root-only file that holds the endpoint key, in a folder that only root can write.
#                             The script reads it without following a link, gives the key to the install in the
#                             variable that --model-key-env names, and deletes the file when the install succeeds.
#
# It runs as root. A run on a host that serves the same release continues the install with the installed port and
# memory reserve; a host that serves another release needs --upgrade; an incomplete install stops the script, and so
# does an earlier upgrade that did not finish. One host lock covers each run, from before its first change to its end.
# The runtime uses the bundle's portable CPython; the distribution Python only runs the stager.
# These steps are host configuration. They are not a security boundary, and the open edition makes
# no audit or encryption-at-rest claim (docs/community-install.md).
set -euo pipefail

DEZK=/var/lib/dezk
RUNTIME_ROOT=$DEZK/runtime
RUN_PARENT=$DEZK/run
SMOKE=$RUNTIME_ROOT/artifacts/firecracker-smoke
STATE_ROOT=/var/lib/agent-platform/state/community
PRIVATE=/root/dezk-community-private
ETC=/etc/dezk
PG_VERSION=18
PG_CLUSTER=dezk
PG_PORT=55432
PG_UNIT=postgresql@$PG_VERSION-$PG_CLUSTER.service
PG_CA=$ETC/pg-ca.crt
PG_TLS_DIR=$ETC/pg-tls
PG_OPERATOR=dezk_operator
PG_DATABASE=dezk_community
OPERATOR_PROFILE=$PRIVATE/operator-postgresql.json
UNIT=dezk-community.service
START=/usr/local/libexec/dezk-community-start
STOP_POST=/usr/local/libexec/dezk-community-stop-post
MANAGE=/usr/local/sbin/dezk-manage
# The daily expiry of the records past their retention period (workspaces/open_expiry.py).
EXPIRE=/usr/local/libexec/dezk-community-expire
EXPIRY_UNIT=dezk-community-expiry.service
EXPIRY_TIMER=dezk-community-expiry.timer
# Automatic renewal for the 730-day loopback PostgreSQL TLS server certificate.
PG_CERT_RENEW=/usr/local/libexec/dezk-community-pg-cert-renew
PG_CERT_RENEW_UNIT=dezk-community-pg-cert-renew.service
PG_CERT_RENEW_TIMER=dezk-community-pg-cert-renew.timer
CONFIG=$ETC/community.env
# The wrapper, start scripts and unit that an upgrade replaces. Each upgrade keeps the previous copies, and the
# Firecracker and diagnostic guest image files that it replaces, in a folder of its own (keep_host_file).
HOST_FILES=("$START" "$STOP_POST" "$MANAGE" "/etc/systemd/system/$UNIT"
            "$EXPIRE" "/etc/systemd/system/$EXPIRY_UNIT" "/etc/systemd/system/$EXPIRY_TIMER"
            "$PG_CERT_RENEW" "/etc/systemd/system/$PG_CERT_RENEW_UNIT" "/etc/systemd/system/$PG_CERT_RENEW_TIMER")
LOG=/var/log/dezk-community-install.log
# The host lock of each install and upgrade run (take_lock), and the journals of the upgrades.
LOCK=/run/dezk-community/upgrade.lock
UPGRADES=$DEZK/upgrades
# The start script writes the run root of each start here.
RUN_ROOT_FILE=/run/dezk-community/run-root
# The names that --model-key-env may not take: the variables of this script and of the commands it runs.
SCRIPT_NAMES='PATH HOME SHELL IFS PWD OLDPWD USER LOGNAME TERM TMPDIR LANG LANGUAGE ENV CDPATH DEBIAN_FRONTEND
  DEZK RUNTIME_ROOT RUN_PARENT SMOKE STATE_ROOT PRIVATE ETC PG_VERSION PG_CLUSTER PG_PORT PG_UNIT PG_CA PG_TLS_DIR PG_OPERATOR
  PG_DATABASE OPERATOR_PROFILE UNIT START STOP_POST MANAGE EXPIRE EXPIRY_UNIT EXPIRY_TIMER PG_CERT_RENEW PG_CERT_RENEW_UNIT PG_CERT_RENEW_TIMER CONFIG HOST_FILES
  LOG LOCK UPGRADES RUN_ROOT_FILE BUNDLE_NAMES BUNDLES SCRIPT_NAMES'
SCRIPT_NAMES=$(printf ' %s ' $SCRIPT_NAMES)
# The root-only folder of the verified bundle copies; each run uses its own copy.
BUNDLES=$DEZK/bundles
BUNDLE_NAMES=' release.json source.tar.gz python.tar.gz wheels.tar.gz desktop.squashfs vmlinux-6.18.44 operations.json python-ft.tar.gz wheels-ft.tar.gz '

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
fail() { echo "dezk-community-install: $*" >&2; exit 1; }

usage() { sed -n '2,50p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }

bundle='' manifest_expected='' port=18443 reserve=4 model=() key_file='' key_env='' upgrade=''
admin_email='' company='My company' synthetic=0 reissue=0 reset=0 port_given='' reserve_given='' public_origin=''
model_url='' model_name='' model_kind='' loopback='' key='' key_id='' world_exists='' copy='' backup='' operation='' upgrade_started='' upgrade_result=''
while [ $# -gt 0 ]; do
  case $1 in
    --upgrade) upgrade=1; shift ;;
    --manifest-sha256) manifest_expected=${2:?}; shift 2 ;;
    --port) port=${2:?}; port_given=1; shift 2 ;;
    --public-origin) public_origin=${2:?}; shift 2 ;;
    --memory-reserve-gib) reserve=${2:?}; reserve_given=1; shift 2 ;;
    --loopback-model) loopback=1; model+=(--loopback-model); shift ;;
    --model-key-env) key_env=${2:?}; model+=("$1" "$2"); shift 2 ;;
    --model-key-file) key_file=${2:?}; shift 2 ;;
    --admin-email) admin_email=${2:?}; shift 2 ;;
    --company-name) company=${2:?}; shift 2 ;;
    --synthetic-member) synthetic=1; shift ;;
    --reissue-admin-link) reissue=1; shift ;;
    --reset-admin-authenticator) reset=1; shift ;;
    --model-base-url) model_url=${2:?}; model+=("$1" "$2"); shift 2 ;;
    --model) model_name=${2:?}; model+=("$1" "$2"); shift 2 ;;
    --model-kind) model_kind=${2:?}; model+=("$1" "$2"); shift 2 ;;
    -h|--help) usage ;;
    -*) echo "Unknown option $1" >&2; usage ;;
    *) [ -z "$bundle" ] || usage; bundle=$1; shift ;;
  esac
done
[ "$reissue" = 0 ] || [ "$reset" = 0 ] || fail 'Give --reissue-admin-link or --reset-admin-authenticator, not both.'
[ "$reissue$reset" = 00 ] || [ -n "$bundle" ] || bundle=/dev/null
[ -n "$bundle" ] || usage
# Every option is checked here, before the script reads the bundle or changes the host.
[ -z "$manifest_expected" ] || [[ $manifest_expected =~ ^[0-9a-f]{64}$ ]] || fail '--manifest-sha256 needs a SHA-256 digest of 64 lowercase hex digits.'
[ -z "$admin_email" ] || [ "$synthetic" = 0 ] || fail 'Give --admin-email or --synthetic-member, not both.'
[ -z "$admin_email" ] || [[ $admin_email =~ ^[^@[:space:]]+@[^@[:space:]]+$ ]] || fail '--admin-email needs an email address.'
[[ $port =~ ^[0-9]+$ && $reserve =~ ^[0-9]+$ ]] || fail 'The port and the memory reserve are numbers.'
[ "$port" -ge 1 ] && [ "$port" -le 65535 ] || fail '--port needs a port number from 1 to 65535.'
if [ -n "$public_origin" ]; then
  [ -z "$upgrade" ] && [ "$reissue$reset" = 00 ] || fail 'This command keeps the installed browser address.'
  public_origin=${public_origin%/}
  origin_host=${public_origin#https://}
  origin_host=${origin_host%%:*}
  host_label='[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?'
  last_label='[a-z]([a-z0-9-]{0,61}[a-z0-9])?'
  [[ $public_origin =~ ^https://($host_label[.])+$last_label(:[1-9][0-9]{0,4})?$ && ${#origin_host} -le 253 ]] \
    || fail '--public-origin needs an HTTPS address with a lowercase hostname and no path.'
  if [[ $public_origin == https://*:* ]]; then
    [ "${public_origin##*:}" -le 65535 ] || fail '--public-origin needs a port number from 1 to 65535.'
    public_origin=${public_origin%:443}
  fi
fi
{ [ -n "$model_url" ] && [ -n "$model_name" ]; } || { [ -z "$model_url" ] && [ -z "$model_name" ]; } \
  || fail 'Give --model-base-url and --model together.'
[ -z "$model_url" ] || [[ $model_url =~ ^https?://[^[:space:]]+$ ]] || fail '--model-base-url needs an http:// or https:// address.'
[ -z "$loopback" ] || [ -z "$model_url" ] || fail 'Give --loopback-model or --model-base-url, not both.'
[ -z "$model_kind" ] || [ -n "$model_url" ] || fail '--model-kind needs --model-base-url.'
[[ -z $model_kind || $model_kind =~ ^(ollama|llama-server|openai|anthropic)$ ]] || fail '--model-kind is ollama, llama-server, openai or anthropic.'
[ -z "$key_env" ] || [ -n "$model_url" ] || fail '--model-key-env needs --model-base-url.'
[ -z "$key_env" ] || [[ $key_env =~ ^[A-Z_][A-Z0-9_]*$ ]] || fail '--model-key-env needs a variable name of capitals, digits and _.'
[ -z "$key_file" ] || [ -n "$key_env" ] || fail '--model-key-file needs --model-key-env NAME.'
# The script removes the key variable from its environment, so the name must not be one that the script or a command uses.
[[ -z $key_env || ! ( " $SCRIPT_NAMES " == *" $key_env "* || $key_env =~ ^(BASH_|LD_|PYTHON|LC_|DEZK_|AGENT_PLATFORM_) ) ]] \
  || fail "--model-key-env $key_env is a name that the script or a command uses; give another variable name."
[ -z "$upgrade" ] || { [ "${#model[@]}" = 0 ] && [ -z "$key_file" ]; } || fail 'An upgrade keeps the model endpoints; give no model option.'
[ -z "$upgrade" ] || [ -z "$port_given$reserve_given" ] || fail 'An upgrade keeps the port and the memory reserve; give neither option.'
if [ -n "$key_env" ]; then
  # The key goes only to the world install, never to apt or another command of this script.
  key=${!key_env:-}
  unset "$key_env"
fi

check_host() {
  [ "$(id -u)" = 0 ] || fail 'Run as root.'
  . /etc/os-release
  case "${ID:-}:${VERSION_ID:-}" in
    ubuntu:24.04) bundled_postgresql=1 ;;
    ubuntu:26.04) bundled_postgresql=0 ;;
    *) fail "This installer supports Ubuntu 24.04 and 26.04, not ${PRETTY_NAME:-unknown}." ;;
  esac
  [ "$(uname -m)" = x86_64 ] || fail 'The pinned Firecracker and guest images are x86_64 only.'
  [ -c /dev/kvm ] || fail 'No /dev/kvm: the host must support KVM (or nested virtualization).'
  [ "$(stat -fc %T /sys/fs/cgroup)" = cgroup2fs ] || fail 'The host must use the unified cgroup v2 hierarchy.'
  bundle=$(cd "$bundle" && pwd -P) || fail "No bundle directory $bundle."
  [ -s "$bundle/community.json" ] || fail "$bundle has no community.json; build it with scripts/dezk_community_bundle.py."
}

verify_bundle() {
  # The script copies each file that community.json and release.json name into
  # a new root-only folder, and verifies the copy before it extracts or runs a file of the bundle or changes the host.
  # The file set is closed: release.json names only release bundle files, and community.json only community/ files.
  # Each file is a regular file, reached with no link at any step, with the recorded size and SHA-256. The install
  # then uses only the copy, so a writer of the given folder cannot change a file after its check.
  # The copy goes when the script exits.
  [ ! -L "$DEZK" ] && [ ! -L "$BUNDLES" ] || fail "$DEZK or $BUNDLES is a link."
  install -d -m 755 "$DEZK"
  install -d -m 700 -o root -g root "$BUNDLES"
  copy=$(mktemp -d "$BUNDLES/run-XXXXXXXX")
  trap on_exit EXIT
  trap 'exit 1' INT TERM HUP
  local out digest
  out=$(python3 -I - "$bundle" "$copy" "$manifest_expected" "$BUNDLE_NAMES" <<'EOF'
import hashlib, json, os, re, stat, sys
bundle, copy, expected, release_names = sys.argv[1], sys.argv[2], sys.argv[3], set(sys.argv[4].split())
HEX64 = re.compile(r'[0-9a-f]{64}')
MANIFEST_LIMIT = 1 << 20

def fail(text):
    sys.exit(f'dezk-community-install: {text}')

def parts_of(name):
    """The parts of a relative bundle name; an empty part, '.' or '..' refuses."""
    parts = name.split('/')
    if any(part in ('', '.', '..') for part in parts):
        fail(f'A manifest names an unsafe file: {name}')
    return parts

def walk(root, parents, create=False):
    """The folder at `parents` below `root`, with no link followed at any step; `create` makes missing folders."""
    folder = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parents:
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=folder)
                except FileExistsError:
                    pass
            inner = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
            os.close(folder)
            folder = inner
    except BaseException:
        os.close(folder)
        raise
    return folder

def open_regular(name):
    """The bundle file `name`, opened with no link followed at any step; only a regular file passes."""
    *parents, leaf = parts_of(name)
    try:
        folder = walk(bundle, parents)
        try:
            descriptor = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        finally:
            os.close(folder)
    except OSError:
        fail(f'The bundle has no regular file {name}, or a link on its path.')
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        fail(f'The bundle file {name} is not a regular file.')
    return descriptor

def open_target(name):
    """A new file `name` in the copy, made below the copy folder with no link followed."""
    *parents, leaf = parts_of(name)
    try:
        folder = walk(copy, parents, create=True)
        try:
            return os.open(leaf, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
        finally:
            os.close(folder)
    except OSError:
        fail(f'A manifest names {name} twice, or it cannot be copied.')

def copied(name, limit):
    """Copy one bundle file into the root-only copy, at most `limit` bytes: its size, SHA-256 and, for a manifest,
    its bytes. A file that is larger than `limit` stops the copy at limit + 1 bytes, with no digest."""
    digest, size, kept = hashlib.sha256(), 0, []
    with os.fdopen(open_regular(name), 'rb') as reader, open(open_target(name), 'wb') as writer:
        while size <= limit:
            block = reader.read(min(1 << 20, limit + 1 - size))
            if not block:
                break
            size += len(block)
            digest.update(block)
            if size > limit:
                return size, '', b''
            writer.write(block)
            if limit == MANIFEST_LIMIT:
                kept.append(block)
    return size, digest.hexdigest(), b''.join(kept)

def checked(name, record, source):
    size, digest, _ = copied(name, record['bytes'])
    if size != record['bytes'] or digest != record['sha256']:
        fail(f'{name} differs from {source}.')

def records(files, source):
    for name, record in files.items():
        if (type(record) is not dict or type(record.get('bytes')) is not int or record['bytes'] < 0
                or type(record.get('sha256')) is not str or not HEX64.fullmatch(record['sha256'])):
            fail(f'{source} has no size and SHA-256 for {name}.')
    return sum(record['bytes'] for record in files.values())

def manifest_copy(name):
    size, digest, data = copied(name, MANIFEST_LIMIT)
    if size > MANIFEST_LIMIT:
        fail(f'The bundle file {name} is too large.')
    return digest, data

community_digest, community = manifest_copy('community.json')
if expected and community_digest != expected:
    fail('The community.json digest differs from --manifest-sha256.')
try:
    document = json.loads(community)
    assert document['schema'] == 1 and type(document['files']) is dict
    assert HEX64.fullmatch(document['release_manifest_sha256'])
except (ValueError, KeyError, TypeError, AssertionError):
    fail('community.json is not a Community bundle manifest.')
manifest, release = manifest_copy('release.json')
if manifest != document['release_manifest_sha256']:
    fail('release.json differs from community.json.')
try:
    release = json.loads(release)
    commit, files = release['release_commit'], release['files']
    assert type(commit) is str and re.fullmatch(r'[0-9a-f]{40}', commit) and type(files) is dict
except (ValueError, KeyError, TypeError, AssertionError):
    fail('release.json is not a release manifest.')
for name in files:
    if name not in release_names or name == 'release.json':
        fail(f'The release manifest names an unknown file: {name}')
for name in document['files']:
    if not re.fullmatch(r'community/(firecracker|smoke|debs)/[A-Za-z0-9_+~-][A-Za-z0-9._+~-]*', name):
        fail(f'community.json names an unknown file: {name}')
# The copy needs the space of every listed file; a full disk stops the script before the copy, not in it.
needed = records(files, 'release.json') + records(document['files'], 'community.json')
space = os.statvfs(copy)
if needed > space.f_bavail * space.f_frsize:
    fail(f'The bundle copy needs {needed // (1 << 20)} MiB, and {os.path.dirname(copy)} has '
         f'{space.f_bavail * space.f_frsize // (1 << 20)} MiB free.')
for name, record in sorted(files.items()):
    checked(name, record, 'release.json')
for name, record in sorted(document['files'].items()):
    checked(name, record, 'community.json')
print(community_digest, commit, manifest)
EOF
  ) || fail 'The bundle differs from its manifests; the script stopped before any package or host change.'
  read -r digest commit manifest <<< "$out"
  bundle=$copy
  log "bundle verified (community.json $digest) and copied to $bundle"
}

on_exit() {
  # The one exit trap: the host files of an upgrade (finish_host_files), then the bundle copy. A signal waits until
  # the running command ends, so an upgrade program finishes its rollback first.
  local status=$?
  if [ -n "${upgrade_result:-}" ]; then status=$upgrade_result; fi
  set +e
  trap - EXIT
  trap '' INT TERM HUP
  [ -z "${backup:-}" ] || finish_host_files "$status"
  [ -z "${copy:-}" ] || rm -rf -- "$copy"
  exit "$status"
}

take_lock() {
  # B4: one host lock from before the first change of this run to its end, the rollback of an upgrade included. The
  # upgrade program gets the open lock (--lock-fd 9), so a second install or upgrade refuses in the meantime.
  install -d -m 755 "$(dirname "$LOCK")"
  [ ! -L "$LOCK" ] || fail "$LOCK is a link."
  exec 9> "$LOCK"
  flock -n 9 || fail 'Another install or upgrade runs on this host; the script stopped with no change.'
}

unfinished_upgrade() {
  # A pending host or database operation. Older releases recorded their start and end only in the journal.
  local unfinished
  unfinished=$(python3 -I - "$UPGRADES" <<'EOF'
import json, sys
from pathlib import Path
upgrades = Path(sys.argv[1])
for folder in sorted(upgrades.iterdir()) if upgrades.is_dir() else ():
    journal = folder / 'journal.jsonl'
    if not folder.is_dir() or folder.is_symlink() or (folder / 'resolved').exists():
        continue
    if (folder / 'pending').exists():
        print(folder)
        break
    if not journal.is_file():
        continue
    started = ended = False
    for line in journal.read_text(errors='replace').splitlines():
        try:
            row = json.loads(line)
            step, outcome = row['step'], row['outcome']
        except (ValueError, TypeError, KeyError):
            ended = False
            break
        started = started or (step, outcome) == ('preflight', 'succeeded') and row.get('previous') != row.get('release')
        if step in ('activate', 'rollback'):
            ended = outcome == 'succeeded'
    if started and not ended:
        print(folder)
        break
EOF
  ) || fail "The upgrade journals in $UPGRADES cannot be read."
  if [ "${1:-}" = refuse ]; then
    [ -z "$unfinished" ] || fail "An earlier upgrade did not finish: $unfinished. Its rollback failed, or it was stopped before its end. Read the operation in $unfinished and repair the install as docs/community-install.md \"When an upgrade fails\" says. Then mark that upgrade as resolved with: sudo touch $unfinished/resolved"
  elif [ -n "$unfinished" ]; then
    printf '%s\n' "$unfinished"
  fi
}

apt_sources() {
  # The names and bytes of each apt source file that exists. A host can have
  # only deb822 sources and no sources.list, or an empty sources.list.d.
  local file files=()
  for file in /etc/apt/sources.list /etc/apt/sources.list.d/*; do
    [ ! -f "$file" ] || files+=("$file")
  done
  [ "${#files[@]}" -gt 0 ] || fail 'The host has no apt source in /etc/apt/sources.list or /etc/apt/sources.list.d.'
  for file in "${files[@]}"; do
    printf '%s\n' "$file"
    sha256sum < "$file"
  done | sha256sum | cut -c1-64
}

installed_option() {
  # The value of one start option in community.env: installed_option OPTIONS --port.
  sed -n "s/.*$2 \([^ ][^ ]*\).*/\1/p" <<< "$1"
}

check_layout() {
  # What the host holds decides what this run may do, before any package or host
  # change. A host that serves another release needs --upgrade; a run on the same release keeps the installed port
  # and memory reserve; an incomplete install stops the script.
  local release='' options='' served
  unfinished_upgrade refuse
  if [ ! -e "$CONFIG" ] && [ ! -e "$STATE_ROOT" ]; then
    [ -z "$upgrade" ] || fail 'No install to upgrade; install first.'
    [ -n "$admin_email" ] || [ "$synthetic" = 1 ] || fail 'A new install needs --admin-email (or --synthetic-member for a check world).'
    return 0
  fi
  if [ ! -s "$CONFIG" ] || [ ! -s "$STATE_ROOT/profiles/control-plane.json" ]; then
    fail "This host holds an incomplete install: $CONFIG or $STATE_ROOT/profiles/control-plane.json is missing. The script does not repair it. If the host holds no data to keep, remove $STATE_ROOT and $CONFIG, drop the database $PG_DATABASE and its stack_owner role, and run again."
  fi
  release=$( (. "$CONFIG" && printf '%s' "${DEZK_RELEASE:-}") ) || fail "$CONFIG cannot be read."
  options=$( (. "$CONFIG" && printf '%s' "${DEZK_OPTIONS:-}") ) || fail "$CONFIG cannot be read."
  [[ $release =~ ^$RUNTIME_ROOT/releases/([0-9a-f]{40})/source$ ]] \
    || fail "$CONFIG names no staged release; the install is not complete. The script does not repair it."
  served=${BASH_REMATCH[1]}
  world_exists=1
  # The upgrade compares the releases itself, and it keeps the installed options.
  [ -z "$upgrade" ] || return 0
  if [ "$served" != "$commit" ]; then
    fail "This host serves release $served. To change it to release $commit, run the script again with --upgrade."
  fi
  # The serving release must be the release of this bundle, staged from the same manifest; the script never tells
  # the operator to remove the release that serves.
  local ready=$RUNTIME_ROOT/releases/$served/.ready
  [ -f "$ready" ] && [ "$(cat "$ready")" = "$manifest" ] \
    || fail "This host serves release $served from another release manifest than the one of this bundle, or its stage is not complete. The script does not change the release that serves."
  local installed_port installed_reserve installed_origin
  installed_port=$(installed_option "$options" --port)
  installed_reserve=$(installed_option "$options" --host-memory-reserve-gib)
  installed_origin=$(installed_option "$options" --public-origin)
  [ -n "$installed_port" ] && [ -n "$installed_reserve" ] || fail "$CONFIG names no port or memory reserve; the script does not repair it."
  [ -z "$port_given" ] || [ "$port" = "$installed_port" ] \
    || fail "This install uses --port $installed_port. The script does not change it; give the same value or leave the option out."
  [ -z "$reserve_given" ] || [ "$reserve" = "$installed_reserve" ] \
    || fail "This install uses --memory-reserve-gib $installed_reserve. The script does not change it; give the same value or leave the option out."
  [ -z "${public_origin:-}" ] || [ "$public_origin" = "$installed_origin" ] \
    || fail 'The browser address differs from the installed address. The script keeps the installed address.'
  port=$installed_port reserve=$installed_reserve public_origin=$installed_origin
  [ -z "$admin_email$key_file${model[*]}" ] && [ "$synthetic" = 0 ] \
    || log 'the world exists, so the script does not use the administrator, company and model options, and keeps the key file'
  log "this host serves release $served; the script continues its install with port $port and memory reserve $reserve GiB"
}

read_model_key() {
  # A key file is a root-owned 0600 regular file, and each folder above it is a root-owned folder that only root can
  # write. The script reads it once, without following a link, and keeps its device and inode. It deletes the file
  # only when the world install succeeds, and only while the name still gives that file.
  [ -n "$key_env" ] && [ -z "$world_exists" ] || return 0
  if [ -n "$key_file" ]; then
    local out
    out=$(python3 -I - "$key_file" <<'EOF'
import os, stat, sys
def fail(text):
    sys.exit(f'dezk-community-install: {text}')
path = os.path.abspath(sys.argv[1])
folder = os.path.dirname(path)
while True:
    try:
        status = os.lstat(folder)
    except OSError:
        fail(f'The folder {folder} of --model-key-file does not exist.')
    if not stat.S_ISDIR(status.st_mode) or status.st_uid != 0 or status.st_mode & 0o022:
        fail(f'Each folder above --model-key-file must be a folder that only root can write; {folder} is not.')
    if folder == '/':
        break
    folder = os.path.dirname(folder)
try:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
except OSError:
    fail('--model-key-file names no regular file, or a link.')
with os.fdopen(descriptor, 'rb') as stream:
    status = os.fstat(stream.fileno())
    if not stat.S_ISREG(status.st_mode) or status.st_uid != 0 or stat.S_IMODE(status.st_mode) != 0o600:
        fail('--model-key-file must be a root-owned file with mode 0600.')
    value = stream.read(65537)
if not value.strip() or len(value) > 65536 or b'\0' in value:
    fail('--model-key-file must hold one key of at most 64 KiB.')
sys.stdout.buffer.write(b'%d %d\n' % (status.st_dev, status.st_ino) + value)
EOF
    ) || exit 1
    key_id=${out%%$'\n'*}
    key=${out#*$'\n'}
  fi
  [ -n "$key" ] || fail "--model-key-env $key_env needs the key in the variable $key_env or in --model-key-file."
}

remove_key_file() {
  # The key file goes only while its name gives the file that the script read (same device and inode).
  [ -n "$key_file" ] && [ -n "$key_id" ] || return 0
  if [ "$(stat -c '%d %i' -- "$key_file" 2> /dev/null)" = "$key_id" ]; then
    rm -f -- "$key_file"
  else
    log "$key_file is not the file that the script read, so the script did not delete it"
  fi
}

install_packages() {
  # The install's PostgreSQL account has a fixed uid outside the fixture uid allocation, as on an install host.
  getent group postgres > /dev/null || groupadd -g 600 postgres
  getent passwd postgres > /dev/null || useradd -u 600 -g 600 -d /var/lib/postgresql -s /bin/bash -r postgres
  install -d -m 755 /etc/postgresql-common
  grep -q '^create_main_cluster = false' /etc/postgresql-common/createcluster.conf 2> /dev/null \
    || echo 'create_main_cluster = false' >> /etc/postgresql-common/createcluster.conf
  export DEBIAN_FRONTEND=noninteractive
  # APT uses the sources configured on the host. The script adds no repository and stops if an APT step
  # changes the source files. The bundled PostgreSQL packages are for 24.04 only.
  local sources
  sources=$(apt_sources)
  apt-get update -q
  apt-get install -y -q --no-install-recommends \
    nftables iproute2 cryptsetup squashfs-tools e2fsprogs ca-certificates openssl acl sudo procps python3
  if [ "$bundled_postgresql" = 1 ]; then
    apt-get install -y -q --no-install-recommends "$bundle"/community/debs/*.deb
  else
    apt-get install -y -q --no-install-recommends "postgresql-$PG_VERSION" "postgresql-client-$PG_VERSION"
  fi
  [ "$(apt_sources)" = "$sources" ] || fail 'An apt step changed the apt sources; the installer adds no apt repository.'
  systemctl disable --now postgresql.service 2> /dev/null || true
  log "packages installed: PostgreSQL $(dpkg-query -W -f='${Version}' postgresql-$PG_VERSION)"
}

host_settings() {
  # The host model gate (scripts/fixture_helpers.py): one lock file, owned by the model worker system account.
  getent passwd agent-platform-model > /dev/null \
    || useradd -r -u 601 -U -d /var/lib/agent-platform-local-model -s /usr/sbin/nologin agent-platform-model
  install -d -m 700 -o agent-platform-model -g agent-platform-model /var/lib/agent-platform-local-model
  [ -f /var/lib/agent-platform-local-model/host.db ] \
    || install -m 600 -o agent-platform-model -g agent-platform-model /dev/null /var/lib/agent-platform-local-model/host.db
  printf 'net.ipv4.ip_forward = 1\n' > /etc/sysctl.d/90-dezk-community.conf
  sysctl -q --system
  # On a virtual machine each guest page fault of a computer is a nested fault. With 4 KiB pages a computer
  # booted in 30 to 50 s on the clean test machine (2026-11-22) and its run grant lapsed; huge pages gave 9 s.
  if systemd-detect-virt --vm -q; then
    echo 'w /sys/kernel/mm/transparent_hugepage/enabled - - - - always' > /etc/tmpfiles.d/dezk-community-thp.conf
    echo always > /sys/kernel/mm/transparent_hugepage/enabled
    log 'transparent huge pages set to always (virtual machine host)'
  fi
  # A library upgrade never restarts the database cluster or the service; the operator restarts them.
  install -d -m 755 /etc/needrestart/conf.d
  cat > /etc/needrestart/conf.d/dezk-community.conf <<'EOF'
$nrconf{override_rc}{qr(^postgresql)} = 0;
$nrconf{override_rc}{qr(^dezk-community)} = 0;
EOF
  install -d -m 755 "$DEZK" "$RUNTIME_ROOT" "$RUNTIME_ROOT/releases" "$RUNTIME_ROOT/artifacts" "$SMOKE" \
    /var/lib/agent-platform /var/lib/agent-platform/state "$ETC"
  install -d -m 711 "$RUN_PARENT"
  install -d -m 700 "$PRIVATE"
  log 'host settings applied'
}

# A run marks the staging that it begins (releases/.staging-<commit>) and removes the mark when the stage ends.
# A later run removes an unready release folder that has the mark, so a refused or interrupted staging does not block
# the next upgrade; it refuses an unready folder that no run of this script began.
begin_staging() {
  local release=$1 marker
  marker=$(dirname "$release")/.staging-$(basename "$release")
  if [ -e "$release" ]; then
    [ -f "$marker" ] || fail "$release exists but is not ready, and no earlier run of this script began it; remove it and run again."
    log "removing the unfinished staging of an earlier run at $release"
    rm -rf --one-file-system "$release"
  fi
  : > "$marker"
}

stage_release() {
  commit=$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["release_commit"])' "$bundle/release.json")
  [[ $commit =~ ^[0-9a-f]{40}$ ]] || fail 'The release manifest names no release commit.'
  release=$RUNTIME_ROOT/releases/$commit
  source=$release/source
  if [ -f "$release/.ready" ] && [ "$(cat "$release/.ready")" = "$manifest" ]; then
    log "release $commit is already staged"
  else
    begin_staging "$release"
    local tool
    tool=$(mktemp -d /var/tmp/dezk-release-tool-XXXXXXXX)
    # The release tool of the verified bundle copy (docs/editions.md) verifies the bundle again and stages it.
    tar -xzf "$bundle/source.tar.gz" -C "$tool" --strip-components=1 source/scripts/release_bundle.py
    python3 -I -B "$tool/scripts/release_bundle.py" verify --bundle "$bundle" --manifest-sha256 "$manifest" > /dev/null
    python3 -I -B "$tool/scripts/release_bundle.py" stage --bundle "$bundle" --manifest-sha256 "$manifest" --root "$RUNTIME_ROOT" > /dev/null
    rm -rf "$tool"
    rm -f "$RUNTIME_ROOT/releases/.staging-$commit"
    log "release $commit staged at $release (manifest $manifest)"
  fi
  # S7: a release that was staged before is checked again too, so a damaged tree stops the script here.
  "$source/.venv/bin/python" -I -B "$source/scripts/release_bundle.py" check-staged --release "$release" --manifest-sha256 "$manifest" > /dev/null \
    || fail "The staged release $release differs from its release manifest; remove it and run again."
}

install_guest_tools() {
  # Firecracker 1.17.0 and the diagnostic guest root and kernel from the verified bundle; the release's own
  # pins (workspaces/firecracker.py) decide what is accepted, as the runtime checks them again.
  local name want pins=$source/workspaces/firecracker.py fc=/usr/local/lib/firecracker/v1.17.0
  sha_of() { grep -oE "$1 = \"[0-9a-f]{64}\"" "$pins" | grep -oE '[0-9a-f]{64}'; }
  install -d -m 755 "$fc" /usr/local/bin
  for name in firecracker jailer; do
    want=$(sha_of FC_SHA); [ "$name" = firecracker ] || want=$(sha_of JAILER_SHA)
    [ "$(sha256sum "$bundle/community/firecracker/$name" | cut -c1-64)" = "$want" ] || fail "The bundle's $name differs from the release pin."
    # B5: an upgrade keeps each file that it replaces, so a rollback puts the previous one back (keep_host_file).
    if [ ! -x "$fc/$name" ] || [ "$(sha256sum "$fc/$name" | cut -c1-64)" != "$want" ]; then
      keep_host_file "$fc/$name" || return 1
      install -m 755 "$bundle/community/firecracker/$name" "$fc/$name" || return 1
    fi
    if [ "$(readlink "/usr/local/bin/$name" 2> /dev/null)" != "$fc/$name" ]; then
      keep_host_file "/usr/local/bin/$name" || return 1
      ln -sfn "$fc/$name" "/usr/local/bin/$name" || return 1
    fi
  done
  for name in ubuntu-24.04.squashfs vmlinux-6.18.44; do
    want=$(sha_of ROOT_SHA); [ "$name" = ubuntu-24.04.squashfs ] || want=$(sha_of KERNEL_SHA)
    [ "$(sha256sum "$bundle/community/smoke/$name" | cut -c1-64)" = "$want" ] || fail "The bundle's $name differs from the release pin."
    if [ ! -s "$SMOKE/$name" ] || [ "$(sha256sum "$SMOKE/$name" | cut -c1-64)" != "$want" ]; then
      keep_host_file "$SMOKE/$name" || return 1
      install -m 644 "$bundle/community/smoke/$name" "$SMOKE/$name" || return 1
    fi
  done
  log "$(/usr/local/bin/firecracker --version | head -1) and the pinned diagnostic guest image installed from the bundle"
}

create_postgresql() {
  local conf=/etc/postgresql/$PG_VERSION/$PG_CLUSTER
  if [ ! -d "$conf" ]; then
    pg_createcluster "$PG_VERSION" "$PG_CLUSTER" -p "$PG_PORT" --start-conf auto \
      -- --auth-local=peer --auth-host=scram-sha-256 --data-checksums > /dev/null
    log "cluster $PG_VERSION/$PG_CLUSTER created"
  fi
  if [ ! -s "$PRIVATE/pg-ca.key" ]; then
    (umask 077
     openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 \
       -subj '/CN=Dezk community PostgreSQL CA' -keyout "$PRIVATE/pg-ca.key" -out "$PRIVATE/pg-ca.crt" 2> /dev/null
     openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -subj '/CN=127.0.0.1' \
       -keyout "$PRIVATE/pg-server.key" -out "$PRIVATE/pg-server.csr" 2> /dev/null
     printf 'subjectAltName=IP:127.0.0.1\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n' > "$PRIVATE/pg-server.ext"
     openssl x509 -req -in "$PRIVATE/pg-server.csr" -CA "$PRIVATE/pg-ca.crt" -CAkey "$PRIVATE/pg-ca.key" -CAcreateserial \
       -days 730 -extfile "$PRIVATE/pg-server.ext" -out "$PRIVATE/pg-server.crt" 2> /dev/null)
  fi
  # Every service uid reads the CA; only postgres reads the server key.
  install -o root -g root -m 644 "$PRIVATE/pg-ca.crt" "$PG_CA"
  [ ! -L "$PG_TLS_DIR" ] || fail "$PG_TLS_DIR is a link."
  install -d -m 755 -o root -g root "$PG_TLS_DIR" "$PG_TLS_DIR/initial"
  install -o postgres -g postgres -m 600 "$PRIVATE/pg-server.key" "$PG_TLS_DIR/initial/server.key"
  install -o root -g root -m 644 "$PRIVATE/pg-server.crt" "$PG_TLS_DIR/initial/server.crt"
  rm -f -- "$PG_TLS_DIR/current.new"
  ln -sT "initial" "$PG_TLS_DIR/current.new" && mv -Tf "$PG_TLS_DIR/current.new" "$PG_TLS_DIR/current"
  install -d -m 755 -o postgres -g postgres "$conf/conf.d"
  cat > "$conf/conf.d/dezk.conf" <<EOF
listen_addresses = '127.0.0.1'
port = $PG_PORT
ssl = on
ssl_cert_file = '$PG_TLS_DIR/current/server.crt'
ssl_key_file = '$PG_TLS_DIR/current/server.key'
max_connections = 200
shared_buffers = 128MB
work_mem = 4MB
EOF
  chown -R postgres:postgres "$conf/conf.d"
  grep -qE "^include_dir = 'conf.d'" "$conf/postgresql.conf" || pg_conftool "$PG_VERSION" "$PG_CLUSTER" set include_dir conf.d
  cat > "$conf/pg_hba.conf" <<'EOF'
# The postgres account by peer identity over the socket; every other login over loopback TLS with SCRAM only.
local   all             postgres                                peer
hostssl all             all             127.0.0.1/32            scram-sha-256
EOF
  chown postgres:postgres "$conf/pg_hba.conf"
  chmod 640 "$conf/pg_hba.conf"
  systemctl enable -q "$PG_UNIT"
  systemctl restart "$PG_UNIT"
  pg_isready -q -h 127.0.0.1 -p "$PG_PORT" -t 30 || fail 'PostgreSQL did not start.'
  local psql=(sudo -u postgres psql -v ON_ERROR_STOP=1 -qAt -p "$PG_PORT")
  if [ ! -s "$OPERATOR_PROFILE" ]; then
    (umask 077; python3 -I - "$OPERATOR_PROFILE" "$PG_OPERATOR" "$PG_PORT" "$PG_CA" <<'EOF'
import json, secrets, string, sys, uuid
path, user, port, ca = sys.argv[1:]
password = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(40))
json.dump({'schema': 1, 'database': 'postgres', 'user': user, 'password': password, 'host': '127.0.0.1',
           'port': int(port), 'sslrootcert': ca, 'database_identity': str(uuid.uuid4())}, open(path, 'w'))
EOF
    )
    log "operator profile written at $OPERATOR_PROFILE"
  fi
  chmod 600 "$OPERATOR_PROFILE"
  # The password reaches the server on psql's standard input from the root-only profile, never as an argument.
  python3 -I -c 'import json,sys; p=json.load(open(sys.argv[1])); q=chr(39); verb = sys.argv[2]
print("%s ROLE %s LOGIN CREATEDB CREATEROLE NOSUPERUSER NOREPLICATION PASSWORD %s;" % (verb, p["user"], q + p["password"] + q))' \
    "$OPERATOR_PROFILE" "$( [ "$("${psql[@]}" -c "SELECT 1 FROM pg_roles WHERE rolname = '$PG_OPERATOR'")" = 1 ] && echo ALTER || echo CREATE)" \
    | "${psql[@]}" > /dev/null
  # PostgreSQL 16+: a CREATEROLE login owns what it creates only with self-grant.
  "${psql[@]}" -c "ALTER ROLE $PG_OPERATOR SET createrole_self_grant = 'set, inherit';" > /dev/null
  log "PostgreSQL $("${psql[@]}" -c 'show server_version') with TLS on 127.0.0.1:$PG_PORT"
}

pg_cert_renew_text() {
  cat <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
force=0
case "${1:-}" in
  '') ;;
  --force) force=1 ;;
  *) echo "usage: $0 [--force]" >&2; exit 2 ;;
esac
PRIVATE_DIR=${PRIVATE_DIR:-/root/dezk-community-private}
PG_CONF_DIR=${PG_CONF_DIR:-/etc/postgresql/18/dezk}
PG_TLS_DIR=${PG_TLS_DIR:-/etc/dezk/pg-tls}
PG_SOCKET=${PG_SOCKET:-/var/run/postgresql}
PG_PORT=${PG_PORT:-55432}
RENEW_WINDOW_SECONDS=${RENEW_WINDOW_SECONDS:-5184000}
PG_OWNER=${PG_OWNER-postgres:postgres}
PG_RELOAD_CMD=${PG_RELOAD_CMD:-}

ca_crt=$PRIVATE_DIR/pg-ca.crt
ca_key=$PRIVATE_DIR/pg-ca.key
pending=$PRIVATE_DIR/pg-cert-reload.pending

  as_pg_user() {
    if [ -n "$PG_OWNER" ] && [ "$(id -u)" = 0 ]; then
      runuser -u "${PG_OWNER%%:*}" -- "$@"
    else
      "$@"
    fi
  }

  run_pg_or_root() {
    if [ "$use_legacy" = 1 ]; then
      as_pg_user "$@"
    else
      "$@"
    fi
  }

  ensure_safe_tls_dir() {
    [ ! -L "$PG_TLS_DIR" ] || { echo "Unsafe symlink at $PG_TLS_DIR" >&2; return 1; }
    if [ ! -e "$PG_TLS_DIR" ]; then
      install -d -m 755 "$PG_TLS_DIR"
    fi
    [ -d "$PG_TLS_DIR" ] && [ ! -L "$PG_TLS_DIR" ] || { echo "Missing directory $PG_TLS_DIR" >&2; return 1; }
    local owner mode
    owner=$(stat -c %u "$PG_TLS_DIR")
    mode=$(stat -c %a "$PG_TLS_DIR")
    [ "$owner" = "$(id -u)" ] || { echo "Unexpected owner $owner on $PG_TLS_DIR" >&2; return 1; }
    [ "$((8#$mode & 022))" -eq 0 ] || { echo "Group/world-writable $PG_TLS_DIR ($mode)" >&2; return 1; }
  }

  keys_match() {
    run_pg_or_root test -s "$cert" && run_pg_or_root test -s "$key" || return 1
    local c_pub k_pub
    c_pub=$(run_pg_or_root openssl x509 -pubkey -noout -in "$cert" 2>/dev/null) || return 1
    k_pub=$(run_pg_or_root openssl pkey -pubout -in "$key" 2>/dev/null) || return 1
    [ -n "$c_pub" ] && [ "$c_pub" = "$k_pub" ]
  }

  cert_valid() {
    run_pg_or_root openssl x509 -checkend "$RENEW_WINDOW_SECONDS" -noout -in "$cert" >/dev/null 2>&1
  }

  cert_enddate() {
    run_pg_or_root openssl x509 -enddate -noout -in "$cert" | cut -d= -f2
  }

  reload_pg() {
    local out pg_user
    if [ -n "$PG_RELOAD_CMD" ]; then
      out=$(eval "$PG_RELOAD_CMD") || { echo "PostgreSQL reload command failed" >&2; return 1; }
    else
      pg_user=${PG_OWNER%%:*}
      pg_user=${pg_user:-postgres}
      out=$(runuser -u "$pg_user" -- psql -h "$PG_SOCKET" -p "$PG_PORT" -d postgres -v ON_ERROR_STOP=1 -qAtX -c 'SELECT pg_reload_conf();') \
        || { echo "PostgreSQL reload command failed" >&2; return 1; }
    fi
    [ "$out" = t ] || { echo "PostgreSQL pg_reload_conf() returned '$out' instead of 't'" >&2; return 1; }
  }

  prune_stale_tls_dirs() {
    local active='' d owner
    [ -e "$PG_TLS_DIR" ] || [ -L "$PG_TLS_DIR" ] || return 0
    ensure_safe_tls_dir
    [ -L "$PG_TLS_DIR/current" ] && active=$(basename "$(readlink "$PG_TLS_DIR/current")")
    for d in "$PG_TLS_DIR"/*; do
      [ ! -L "$d" ] && [ -d "$d" ] || continue
      [ "$(basename "$d")" = "$active" ] && continue
      owner=$(stat -c %u "$d")
      [ "$owner" = "$(id -u)" ] || continue
      rm -rf -- "$d"
    done
  }

  link_replace() {
    local target=$1 dest=$2 tmp_link=$2.new
    rm -f -- "$tmp_link"
    ln -sT -- "$target" "$tmp_link"
    mv -Tf -- "$tmp_link" "$dest"
  }

  link_replace_pg() {
    local target=$1 dest=$2 tmp_link=$2.new
    as_pg_user bash -c 'rm -f -- "$2" && ln -sT -- "$1" "$2" && mv -Tf -- "$2" "$3"' _ "$target" "$tmp_link" "$dest"
  }

  install_gen_link() {
    link_replace "$1" "$PG_TLS_DIR/current"
  }

if [ -e "$PG_TLS_DIR" ] || [ -L "$PG_TLS_DIR" ]; then
  ensure_safe_tls_dir
fi

tls_current=$PG_TLS_DIR/current
legacy_cert=$PG_CONF_DIR/server.crt
legacy_key=$PG_CONF_DIR/server.key
use_legacy=0
if [ -e "$tls_current/server.crt" ] && [ -e "$tls_current/server.key" ]; then
  cert=$tls_current/server.crt
  key=$tls_current/server.key
elif as_pg_user test -e "$legacy_cert" && as_pg_user test -e "$legacy_key"; then
  cert=$legacy_cert
  key=$legacy_key
  use_legacy=1
else
  echo "Missing PostgreSQL TLS files under $PG_TLS_DIR and $PG_CONF_DIR" >&2
  exit 1
fi

matched=0
if keys_match; then
  matched=1
fi
if [ "$force" = 0 ] && [ "$matched" = 1 ] && cert_valid; then
  if [ -f "$pending" ]; then
    reload_pg
    rm -f "$pending"
    prune_stale_tls_dirs
    echo "PostgreSQL TLS server certificate reload completed; expires $(cert_enddate)"
  fi
  exit 0
fi

[ -s "$ca_crt" ] && [ -s "$ca_key" ] || { echo "Missing PostgreSQL CA material under $PRIVATE_DIR" >&2; exit 1; }
ensure_safe_tls_dir

# Migrate legacy regular server.{key,crt} files to symlinks into root-owned PG_TLS_DIR without mismatching the live pair.
if [ "$use_legacy" = 1 ] && [ "$matched" = 1 ]; then
  legacy_dir=$(mktemp -d "$PG_TLS_DIR/legacy-XXXXXXXXXX")
  chmod 755 "$legacy_dir"
  (umask 077; as_pg_user cat -- "$legacy_key" > "$legacy_dir/server.key" && chmod 600 "$legacy_dir/server.key")
  as_pg_user cat -- "$legacy_cert" > "$legacy_dir/server.crt"
  chmod 644 "$legacy_dir/server.crt"
  if [ -n "$PG_OWNER" ]; then
    chown -h "$PG_OWNER" "$legacy_dir/server.key"
  fi
  install_gen_link "$(basename "$legacy_dir")"
  link_replace_pg "$PG_TLS_DIR/current/server.key" "$legacy_key"
  link_replace_pg "$PG_TLS_DIR/current/server.crt" "$legacy_cert"
fi

tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
(
  umask 077
  openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -subj '/CN=127.0.0.1' \
    -keyout "$tmp/server.key" -out "$tmp/server.csr" 2>/dev/null
  printf 'subjectAltName=IP:127.0.0.1\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n' > "$tmp/server.ext"
  openssl x509 -req -in "$tmp/server.csr" -CA "$ca_crt" -CAkey "$ca_key" -CAcreateserial \
    -CAserial "$tmp/pg-ca.srl" -days 730 -extfile "$tmp/server.ext" -out "$tmp/server.crt" 2>/dev/null
)
openssl verify -CAfile "$ca_crt" "$tmp/server.crt" >/dev/null
[ "$(openssl x509 -pubkey -noout -in "$tmp/server.crt")" = "$(openssl pkey -pubout -in "$tmp/server.key")" ]

gen_dir=$(mktemp -d "$PG_TLS_DIR/gen-XXXXXXXXXX")
chmod 755 "$gen_dir"
(umask 077; install -m 600 "$tmp/server.key" "$gen_dir/server.key")
install -m 644 "$tmp/server.crt" "$gen_dir/server.crt"
if [ -n "$PG_OWNER" ]; then
  chown -h "$PG_OWNER" "$gen_dir/server.key"
fi

# Persist pending reload before flipping current so any reload failure retries on the next run.
(umask 077; openssl x509 -fingerprint -sha256 -noout -in "$tmp/server.crt" > "$pending.new" && mv -f "$pending.new" "$pending")
install_gen_link "$(basename "$gen_dir")"
if [ "$use_legacy" = 1 ] && [ "$matched" = 0 ]; then
  link_replace_pg "$PG_TLS_DIR/current/server.key" "$legacy_key"
  link_replace_pg "$PG_TLS_DIR/current/server.crt" "$legacy_cert"
fi
cert=$tls_current/server.crt
use_legacy=0
rm -f -- "$PRIVATE_DIR/pg-server.key.new" "$PRIVATE_DIR/pg-server.crt.new"
(umask 077; install -m 600 "$tmp/server.key" "$PRIVATE_DIR/pg-server.key.new")
mv -f "$PRIVATE_DIR/pg-server.key.new" "$PRIVATE_DIR/pg-server.key"
install -m 644 "$tmp/server.crt" "$PRIVATE_DIR/pg-server.crt.new"
mv -f "$PRIVATE_DIR/pg-server.crt.new" "$PRIVATE_DIR/pg-server.crt"

reload_pg
rm -f "$pending"
prune_stale_tls_dirs
echo "PostgreSQL TLS server certificate renewed; expires $(cert_enddate)"
EOF
}

install_pg_cert_renew() {
  install -d -m 755 "$(dirname "$PG_CERT_RENEW")"
  pg_cert_renew_text > "$PG_CERT_RENEW.new"
  chmod 755 "$PG_CERT_RENEW.new"
  bash -n "$PG_CERT_RENEW.new"
  mv -f "$PG_CERT_RENEW.new" "$PG_CERT_RENEW"
  cat > "/etc/systemd/system/$PG_CERT_RENEW_UNIT" <<EOF
[Unit]
Description=Dezk Community Edition: renew loopback PostgreSQL TLS server certificate
After=local-fs.target $PG_UNIT

[Service]
Type=oneshot
ExecStart=$PG_CERT_RENEW
Environment=PRIVATE_DIR=$PRIVATE
Environment=PG_CONF_DIR=/etc/postgresql/$PG_VERSION/$PG_CLUSTER
Environment=PG_TLS_DIR=$PG_TLS_DIR
Environment=PG_PORT=$PG_PORT
EOF
  cat > "/etc/systemd/system/$PG_CERT_RENEW_TIMER" <<'EOF'
[Unit]
Description=Daily check for Dezk Community Edition PostgreSQL TLS certificate renewal

[Timer]
OnCalendar=daily
RandomizedDelaySec=1h
Persistent=true

[Install]
WantedBy=timers.target
EOF
  systemctl daemon-reload
  if [ -z "${backup:-}" ]; then
    systemctl enable -q --now "$PG_CERT_RENEW_TIMER"
    log 'PostgreSQL TLS certificate renewal timer installed'
  fi
}

world_options() {
  printf '%s\n' --state-root "$STATE_ROOT" --port "$port" --artifacts "$SMOKE" --desktop-artifacts "$release/artifacts" \
    --host-memory-reserve-gib "$reserve" --duration 86400
  if [ -n "$public_origin" ]; then
    printf '%s\n' --public-origin "$public_origin"
  fi
}

create_world() {
  if [ -s "$STATE_ROOT/profiles/control-plane.json" ]; then
    log "the open world at $STATE_ROOT exists"
    return
  fi
  [ ! -e "$STATE_ROOT" ] || fail "$STATE_ROOT holds an incomplete install; remove it, drop the database $PG_DATABASE and its stack_owner role, and run again."
  local run options
  run=$RUN_PARENT/install-$(date -u +%Y%m%d%H%M%S)
  mapfile -t options < <(world_options)
  local first=(--synthetic-member)
  [ "$synthetic" = 1 ] || first=(--admin-email "$admin_email" --company-name "$company")
  log "creating the open world (log: $LOG); this takes some minutes"
  # The key (read_model_key) reaches only this command's environment, never an argument or a file; the install
  # stores it in the open secret store.
  (cd "$source" && if [ -n "$key" ]; then export "$key_env=$key"; fi && PYTHONDONTWRITEBYTECODE=1 "$source/.venv/bin/python" -I -B scripts/dezk_open.py install \
     "${options[@]}" --root "$run" --operator-profile "$OPERATOR_PROFILE" --database "$PG_DATABASE" \
     --operator operator:dezk-community --stop-when-ready "${model[@]}" "${first[@]}") > "$LOG" 2>&1 \
    || { tail -20 "$LOG" >&2; fail "the open world install failed; see $LOG."; }
  # The key is in the secret store now, so its file goes.
  remove_key_file
  log "open world created at $STATE_ROOT"
}

write_config() {
  local options
  mapfile -t options < <(world_options)
  cat > "$CONFIG" <<EOF
# Written by dezk_community_install.sh. The service starts this release with these options.
DEZK_RELEASE=$source
DEZK_RUN_PARENT=$RUN_PARENT
DEZK_OPTIONS="${options[*]}"
EOF
  chmod 644 "$CONFIG"
}

expire_text() {
  # A manual return to an older release keeps the timer, and that release can have no expire command.
  # Then the run expires nothing and exits 0 with one line. A release that cannot list its commands fails the run.
  cat <<EOF
#!/usr/bin/env bash
# Delete the records that are older than their retention period, once (dezk_community_install.sh).
set -euo pipefail
. /etc/dezk/community.env
cd "\$DEZK_RELEASE"
export PYTHONDONTWRITEBYTECODE=1
commands=\$(NO_COLOR=1 "\$DEZK_RELEASE/.venv/bin/python" -I -B scripts/dezk_open.py --help)
if ! grep -Eq '[{,]expire[,}]' <<< "\$commands"; then
  echo "The release \$DEZK_RELEASE has no expire command, so no record expired. Disable dezk-community-expiry.timer."
  exit 0
fi
exec "\$DEZK_RELEASE/.venv/bin/python" -I -B -u scripts/dezk_open.py expire --state-root $STATE_ROOT
EOF
}

write_unit() {
  # The unit and its scripts name no release: community.env names it, and an upgrade changes only that file.
  install -d -m 755 /usr/local/libexec
  cat > "$START.new" <<'EOF'
#!/usr/bin/env bash
# Start the Dezk Community Edition world from its state root with a new run root (dezk_community_install.sh).
set -euo pipefail
. /etc/dezk/community.env
# Remove the run roots of earlier starts; a root with a mount point under it stays for the operator.
for old in "$DEZK_RUN_PARENT"/run-* "$DEZK_RUN_PARENT"/install-*; do
  [ -d "$old" ] || continue
  findmnt -rn -o TARGET | grep -q "^$old/" || rm -rf --one-file-system "$old"
done
run=$DEZK_RUN_PARENT/run-$(cat /proc/sys/kernel/random/uuid)
install -d -m 755 /run/dezk-community
printf '%s\n' "$run" > /run/dezk-community/run-root
cd "$DEZK_RELEASE"
export PYTHONDONTWRITEBYTECODE=1
"$DEZK_RELEASE/.venv/bin/python" -I -B -m workspaces.firecracker_host
# shellcheck disable=SC2086
exec "$DEZK_RELEASE/.venv/bin/python" -I -B -u scripts/dezk_open.py start $DEZK_OPTIONS --root "$run"
EOF
  cat > "$STOP_POST.new" <<'EOF'
#!/usr/bin/env bash
# The runtime moves its services into their own control group, outside the unit's; end them after each stop.
set -u
state=/var/lib/agent-platform/state/community
run=$(cat /run/dezk-community/run-root 2> /dev/null || true)
[ -n "$run" ] && [ -s "$state/pins/run.json" ] || exit 0
group=$(python3 -I -c 'import json, sys; v = json.load(open(sys.argv[1])); print(v["cgroup"] if v.get("run") == sys.argv[2] else "")' "$state/pins/run.json" "$run" 2> /dev/null || true)
[ -n "$group" ] && [ -f "$group/cgroup.kill" ] || exit 0
echo 1 > "$group/cgroup.kill"
for _ in 1 2 3 4 5; do [ -s "$group/cgroup.procs" ] || break; sleep 1; done
rmdir "$group" 2> /dev/null || true
EOF
  expire_text > "$EXPIRE.new"
  chmod 700 "$START.new" "$STOP_POST.new" "$EXPIRE.new"
  bash -n "$START.new"; bash -n "$STOP_POST.new"; bash -n "$EXPIRE.new"
  mv -f "$START.new" "$START"; mv -f "$STOP_POST.new" "$STOP_POST"; mv -f "$EXPIRE.new" "$EXPIRE"
  # The operator command wrapper of this release; an upgrade replaces it with the new release's file.
  install -d -m 755 "$(dirname "$MANAGE")"
  bash -n "$source/scripts/dezk-manage"
  install -o root -g root -m 755 "$source/scripts/dezk-manage" "$MANAGE.new"
  mv -f "$MANAGE.new" "$MANAGE"
  cat > "/etc/systemd/system/$UNIT" <<EOF
[Unit]
Description=Dezk Community Edition (ADR 0303)
After=network-online.target $PG_UNIT
Wants=network-online.target
Requires=$PG_UNIT
StartLimitIntervalSec=900
StartLimitBurst=3

[Service]
Type=simple
ExecStart=$START
ExecStopPost=$STOP_POST
# The runtime moves itself out of the unit's control group, so its journal lines carry this identifier, not the unit.
SyslogIdentifier=dezk-community
WorkingDirectory=$DEZK
Restart=always
# dezk_open.py start exits 78 when the host configuration refuses the start; a restart cannot change that.
RestartPreventExitStatus=78
RestartSec=15
TimeoutStopSec=300
KillMode=mixed
MemoryAccounting=yes
TasksAccounting=yes
Delegate=yes

[Install]
WantedBy=multi-user.target
EOF
  # The expiry runs only while the world runs, and it stops with the world (an upgrade stops the world first).
  cat > "/etc/systemd/system/$EXPIRY_UNIT" <<EOF
[Unit]
Description=Dezk Community Edition record expiry (ADR 0303)
Requisite=$UNIT
After=$UNIT
PartOf=$UNIT

[Service]
Type=oneshot
ExecStart=$EXPIRE
SyslogIdentifier=dezk-community-expiry
# 75: another expiry run holds the lock, so this run did nothing.
SuccessExitStatus=75
TimeoutStartSec=3600
EOF
  cat > "/etc/systemd/system/$EXPIRY_TIMER" <<EOF
[Unit]
Description=Daily Dezk Community Edition record expiry

[Timer]
OnCalendar=*-*-* 03:15:00
RandomizedDelaySec=1800

[Install]
WantedBy=timers.target
EOF
  systemctl daemon-reload
  systemctl enable -q "$UNIT"
  # An upgrade preserves the running schedule. Its committed release starts the timer only when it is new.
  if [ -z "$backup" ]; then systemctl enable -q --now "$EXPIRY_TIMER"; fi
  install_pg_cert_renew
}

release_skills() {
  # ADR 0247 amendment of 2026-11-10: the install holds every platform skill seed of its release with no
  # click; the release's seed scan decides which seeds it publishes.
  local skills=$PRIVATE/skills-$commit.log
  (cd "$source" && PYTHONDONTWRITEBYTECODE=1 "$source/.venv/bin/python" -I -B scripts/dezk_open.py release-skills \
     --state-root "$STATE_ROOT" --reason "Install ${commit:0:12}") > "$skills" 2>&1 \
    || { tail -5 "$skills" >&2; fail "the release skills could not be published; see $skills."; }
  log "release skills: $(tail -1 "$skills")"
}

# The start marker is 'Dezk is ready. Run root: RUN'. The readers below accept the former 'Dezk is ready.' of an
# earlier release when its run root holds the access file that the world writes first.
ready_line() {
  # S4: whether the start with run root $1 printed its ready line since $2. Only a line of a root process counts.
  local run=$1 since=$2 lines current="Dezk is ready. Run root: $1"
  # Read journalctl to the end so pipefail can report a journal error. Only the bare line is historical.
  lines=$(journalctl -q -t dezk-community _UID=0 --since "$since" -o cat |
    grep -Fx -e "$current" -e 'Dezk is ready.') || return 1
  grep -Fxq -- "$current" <<< "$lines" || [ -f "$run/interactive.json" ]
}

wait_ready() {
  # Wait until the start after a restart is ready: a new run root ($1 is the one before the restart), its ready line,
  # and then an active unit. It sets ready_run.
  local before=$1 since=$2 run
  for _ in $(seq 1 180); do
    run=$(cat "$RUN_ROOT_FILE" 2> /dev/null || true)
    if [ -n "$run" ] && [ "$run" != "$before" ] && ready_line "$run" "$since"; then
      systemctl is-active -q "$UNIT" || break
      ready_run=$run
      return 0
    fi
    systemctl is-active -q "$UNIT" || break
    sleep 5
  done
  journalctl -t dezk-community --since "$since" -n 30 -o cat >&2
  systemctl is-active -q "$UNIT" || fail "$UNIT stopped; see journalctl -t dezk-community."
  fail "$UNIT was not ready in 15 minutes; see journalctl -t dezk-community."
}

start_unit() {
  local since before
  since=$(date '+%Y-%m-%d %H:%M:%S')
  before=$(cat "$RUN_ROOT_FILE" 2> /dev/null || true)
  systemctl restart "$UNIT"
  log "$UNIT started; waiting until it is ready"
  wait_ready "$before" "$since"
  log "Dezk Community Edition is ready at https://127.0.0.1:$port/ (run root $ready_run)"
}

start_host_files() {
  # B4, B5: a folder of this upgrade for the host files that it replaces, made before the first one changes.
  # It holds the enablement of the unit and the timers, the wrapper, start scripts and units, and later each Firecracker
  # and diagnostic guest image file that install_guest_tools replaces. dezk_open_upgrade.py puts them back before it
  # starts the previous release in a rollback; the exit trap puts them back when the upgrade did not switch.
  local state file timer properties load enabled active key value
  state=$(systemctl is-enabled "$UNIT" 2> /dev/null || true)
  install -d -m 700 "$PRIVATE"
  backup=$(mktemp -d "$PRIVATE/upgrade-host-files-XXXXXXXX")
  : > "$backup/manifest"
  printf 'unit\t%s\t%s\n' "$UNIT" "${state:-absent}" >> "$backup/manifest"
  for timer in "$EXPIRY_TIMER" "$PG_CERT_RENEW_TIMER"; do
    load='' enabled='' active=''
    properties=$(systemctl show -p LoadState -p UnitFileState -p ActiveState "$timer") || {
      [[ $properties == *LoadState=not-found* ]] || return 1
    }
    while IFS='=' read -r key value; do
      case $key in LoadState) load=$value ;; UnitFileState) enabled=$value ;; ActiveState) active=$value ;; esac
    done <<< "$properties"
    case "$load:$enabled:$active" in
      not-found::inactive|not-found:not-found:inactive) enabled=absent ;;
      loaded:enabled:active|loaded:enabled:inactive|loaded:disabled:active|loaded:disabled:inactive) ;;
      *) fail "The timer $timer state could not be saved. The upgrade stopped before changing the install." ;;
    esac
    printf 'unit\t%s\t%s\t%s\n' "$timer" "$enabled" "$active" >> "$backup/manifest"
  done
  for file in "${HOST_FILES[@]}"; do
    keep_host_file "$file"
  done
  install -d -m 700 "$UPGRADES"
  operation=$(mktemp -d "$UPGRADES/$(date -u +%Y%m%d%H%M%S)-${commit:0:12}-XXXXXXXX")
  printf '%s\n' "$backup" > "$operation/pending"
  sync "$backup/manifest" "$backup" "$PRIVATE" "$operation/pending" "$operation" "$UPGRADES"
}

keep_host_file() {
  # Keep one host file, or that it was absent, before the first change of this upgrade; nothing outside an upgrade.
  local file=$1 count
  [ -n "$backup" ] || return 0
  count=$(awk -F '\t' -v path="$file" '($1 == "file" || $1 == "absent") && $2 == path { found = 1 }
    END { print found ? "kept" : NR }' "$backup/manifest") || return 1
  [ "$count" != kept ] || return 0
  if [ -e "$file" ] || [ -L "$file" ]; then
    cp -a -- "$file" "$backup/$count" || return 1
    if [ ! -L "$backup/$count" ]; then sync "$backup/$count" || return 1; fi
    printf 'file\t%s\t%s\n' "$file" "$count" >> "$backup/manifest" || return 1
  else
    printf 'absent\t%s\n' "$file" >> "$backup/manifest" || return 1
  fi
  sync "$backup/manifest" "$backup"
}

restore_host_files() {
  # Restore saved enablement and timer activity, as restore_host_files of dezk_open_upgrade.py does.
  # Disable and stop while the staged files exist, then reload the previous files before enabling or starting.
  local kind path rest active
  while IFS=$'\t' read -r kind path rest active; do
    [ "$kind" = unit ] || continue
    if [ "$rest" = absent ] && [ "$(systemctl show -p LoadState --value "$path")" = not-found ]; then continue; fi
    if [ "$rest" != enabled ]; then systemctl disable -q "$path" || return 1; fi
    if { [ "$path" = "$EXPIRY_TIMER" ] || [ "$path" = "$PG_CERT_RENEW_TIMER" ]; } \
      && { [ "$active" = inactive ] || { [ -z "$active" ] && [ "$rest" != enabled ]; }; }; then
      systemctl stop "$path" || return 1
    fi
  done < "$backup/manifest"
  while IFS=$'\t' read -r kind path rest; do
    case $kind in
      file) { cp -a -- "$backup/$rest" "$path.restore" && mv -f -- "$path.restore" "$path"; } || return 1 ;;
      absent) if [ -L "$path" ] || [ -f "$path" ]; then rm -f -- "$path" || return 1; fi ;;
    esac
  done < "$backup/manifest"
  systemctl daemon-reload || return 1
  while IFS=$'\t' read -r kind path rest active; do
    [ "$kind" = unit ] || continue
    if [ "$rest" = enabled ]; then systemctl enable -q "$path" || return 1; fi
    if [ "$active" = active ]; then systemctl start "$path" || return 1; fi
  done < "$backup/manifest"
}

finish_host_files() {
  # The exit trap of an upgrade. A switch to the new release keeps the new files. Otherwise the previous release gets
  # its own files back. The copy stays after a failed rollback (exit 2), an upgrade with no end in its journal, or a
  # failed put-back, and the script says where it is.
  local result=${upgrade_result:-$1} served keep='' earlier restore=1
  if [ -n "${upgrade_started:-}" ]; then
    case $result in
      0|3|4) restore='' ;; # The child committed the candidate or confirmed it already serves.
      1|2)
        served=$( (. "$CONFIG" && realpath -e "$DEZK_RELEASE") 2> /dev/null || true)
        if [ -z "$served" ]; then restore=''; keep=1
        elif [ "$served" = "$(realpath -e "${source:-}" 2> /dev/null)" ]; then restore=''; fi ;;
      *) restore=''; keep=1 ;; # An interrupted child has no verified rollback result.
    esac
  fi
  if [ -n "$restore" ]; then
    if restore_host_files; then
      log "the previous release's unit, start scripts, dezk-manage and guest tools are back" 2> /dev/null
    else
      keep=1
    fi
  fi
  # Before Python starts, only the host files can have changed. A completed put-back ends this operation.
  if [ -z "$keep" ] && [ -z "${upgrade_started:-}" ] && [ -n "${operation:-}" ]; then
    rm -f -- "$operation/pending" && sync "$operation" || keep=1
  fi
  earlier=$(unfinished_upgrade) || keep=1
  { [ "$result" != 2 ] && [ "$result" != 4 ] && [ -z "$earlier" ]; } || keep=1
  if [ -n "$keep" ]; then
    echo "dezk-community-install: the previous host files stay in $backup (see $backup/manifest)." >&2 2> /dev/null
  else
    rm -rf -- "$backup"
  fi
}

upgrade_install() {
  # The install exists. This bundle's release is staged beside the serving one, and the new
  # release's upgrade switches to it or rolls back. The upgrade adds no apt package and keeps PostgreSQL.
  # The host lock (take_lock) is held; the exit trap (on_exit) puts the kept host files back when it did not switch.
  start_host_files
  host_settings
  stage_release
  install_guest_tools
  write_unit
  log "upgrading to $commit (journal under $UPGRADES)"
  # A signal sent only to this shell must also reach the upgrade. Wait for its rollback before the exit trap runs.
  local child='' signal_seen='' signal_count=0 before_wait result=0
  forward_upgrade_signal() {
    signal_seen=$1
    signal_count=$((signal_count + 1))
    [ -z "$child" ] || kill -s "$1" "$child" 2> /dev/null || true
  }
  trap 'forward_upgrade_signal INT' INT
  trap 'forward_upgrade_signal TERM' TERM
  trap 'forward_upgrade_signal HUP' HUP
  upgrade_started=1
  PYTHONDONTWRITEBYTECODE=1 "$source/.venv/bin/python" -I -B "$source/scripts/dezk_open_upgrade.py" upgrade \
    --lock-fd 9 --host-files "$backup" --operation "$operation" --manifest-sha256 "$manifest" &
  child=$!
  [ -z "$signal_seen" ] || forward_upgrade_signal "$signal_seen"
  while :; do
    before_wait=$signal_count
    wait "$child" && result=0 || result=$?
    # A trap can interrupt wait just before the child exits. Bash keeps its real status for the next wait.
    [ "$result" -gt 128 ] && [ "$before_wait" != "$signal_count" ] || break
  done
  # The child finished. A late signal must leave its result and the exit trap's cleanup intact.
  trap '' INT TERM HUP
  upgrade_result=$result
  return "$result"
}

print_admin_link() {
  # The world writes the link path once to a root-only file; it goes to this terminal only, never to a log.
  local file=$STATE_ROOT/operator/first-administrator-link path
  if [ ! -s "$file" ]; then
    [ -s "$STATE_ROOT/pins/first-administrator" ] && log 'No new set-up link: the first administrator has one, or has set a password.'
    return 0
  fi
  path=$(cat "$file"); rm -f "$file"
  printf '\nFirst administrator setup link (one use, valid for 24 hours):\n  %s%s\n' \
    "${public_origin:-https://127.0.0.1:$port}" "$path"
  if [ -z "$public_origin" ]; then
    printf 'For access from another computer, see https://dezk.ai/community/quick-setup/#remote-access\n'
  fi
}

admin_request() {
  # Leave one request file for the first administrator; the next start of the world does it.
  [ "$(id -u)" = 0 ] || fail 'Run as root.'
  take_lock
  unfinished_upgrade refuse
  [ -s "$STATE_ROOT/pins/first-administrator" ] || fail 'This host has no Community Edition install with a first administrator.'
  [ -s "$CONFIG" ] && . "$CONFIG"
  port=$(installed_option "${DEZK_OPTIONS:-}" --port); port=${port:-18443}
  public_origin=$(installed_option "${DEZK_OPTIONS:-}" --public-origin)
  install -d -m 700 "$STATE_ROOT/operator"
  install -m 600 /dev/null "$STATE_ROOT/operator/$1"
  local since before
  since=$(date '+%Y-%m-%d %H:%M:%S')
  before=$(cat "$RUN_ROOT_FILE" 2> /dev/null || true)
  systemctl restart "$UNIT"
  wait_ready "$before" "$since"
}

reissue_link() {
  # A new link while the first administrator has no password.
  admin_request reissue-first-administrator
  print_admin_link
}

reset_authenticator() {
  # The administrator then signs in with the password and sets up an authenticator app again.
  admin_request reset-first-administrator-authenticator
  local request=$STATE_ROOT/operator/reset-first-administrator-authenticator
  if [ -e "$request" ]; then
    # A release without this command leaves the request, and a later start would then do it by surprise.
    rm -f "$request"
    fail 'The installed release cannot reset an authenticator. Upgrade it first.'
  fi
  log 'The first administrator signs in with the password and sets up an authenticator app again.'
}

if [ "$reset" = 1 ]; then
  reset_authenticator
  exit 0
fi
if [ "$reissue" = 1 ]; then
  reissue_link
  exit 0
fi
# Each check, and the bundle copy, comes before the first package or host change.
check_host
take_lock
verify_bundle
check_layout
if [ -n "$upgrade" ]; then
  upgrade_install
  exit
fi
apt_sources > /dev/null
read_model_key
install_packages
host_settings
stage_release
install_guest_tools
create_postgresql
create_world
write_config
write_unit
release_skills
start_unit
print_admin_link
