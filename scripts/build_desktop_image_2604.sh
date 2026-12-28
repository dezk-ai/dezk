#!/usr/bin/env bash
set -euo pipefail
trap 'echo "Desktop image build failed at line $LINENO." >&2' ERR
# Build the Ubuntu 26.04 desktop guest image from the 26.04 guest base (ADR 0231).
# Trusted build network only; the guest keeps its isolated runtime networking.
# One Ubuntu snapshot resolves every package. labwc and wlroots are the 26.04
# packages; wayvnc 0.10.2 and sfwbar come from scripts/build_desktop_stack_2604.sh.
# It does not pin the image or select it for a workspace.
base="${1:?Ubuntu 26.04 guest base artifact directory}"
kernel="${2:?pinned guest kernel file}"
build="${3:?fresh private build directory}"
output="${4:?fresh artifact directory}"
hermes_inputs="${HERMES_INPUT_ROOT:?set HERMES_INPUT_ROOT to a prepared Hermes 0.22.5 input directory}"
stack="${DESKTOP_STACK_ROOT:?set DESKTOP_STACK_ROOT to a completed scripts/build_desktop_stack_2604.sh root}"
package_inputs="${DESKTOP_PACKAGE_INPUT_ROOT:?set DESKTOP_PACKAGE_INPUT_ROOT to the scripts/fetch_desktop_image_inputs.sh directory}"
# docs/editions.md amendment of 2026-11-25: Dezk Community Edition boots the image of this build. Its snapshot and kernel are
# the ones of the commercial image that it follows (package refresh, guest kernel 6.18.65). Its browser is
# Chromium. A guest overlay can install another browser in its place (scripts/package_guest_overlays.py).
snapshot=20261118T000000Z
base_sha256=8ac42362fee815a73b0b26fe267e9aa823d3262c9bedd6508f83a7ef92112dfd
# The kernel file keeps its historical name vmlinux-6.18.44; scripts/build_guest_kernel.py builds 6.18.65.
kernel_sha256=58c32295819cb0e1525762917741c34d345559ab23905e5f26096293fe700ae9
kernel_version=6.18.65
# Dezk Community Edition ships Chromium, which may be redistributed, and not Chrome. Ubuntu 26.04
# has Chromium only as a snap, which a squashfs guest cannot run, so these are the Debian 13 security packages
# (snapshot.debian.org, debian-security 20261220T084516Z) and the libjpeg62-turbo library that they need (debian
# 20261127T000000Z). Each digest is the SHA-256 from Debian's package index. The build checks only these digests, not
# the signature of the index; docs/desktop-image-derivations.md records the one signature check of the pins.
chromium_version=156.0.8078.159
chromium_debs=(
 "chromium_156.0.8078.159-1~deb13u1_amd64.deb b212668f037ca9f5ae8474bfc30c330cd39d81392bcaa5398de36010800eea40"
 "chromium-common_156.0.8078.159-1~deb13u1_amd64.deb 7264f9917907ecb3494f75d4a1b854afe53e5c2727c39dcab7aefa1c8ab6e780"
 "libjpeg62-turbo_2.1.5-4_amd64.deb 5504299ad0e3c0a9ca9f962a68a650a040db52f9f416a109e74df48d55601d3f"
)
uv_archive=uv-x86_64-unknown-linux-gnu.tar.gz
uv_archive_sha256=fa82fd8dde8e8eefdecada6aa0889666556cfceb690d06e0c3bca49eb3070a63
uv_sha256=553a67a24d306a803d5c45678b7c54ed0c8b698d9fe3835d54905811348ccf2a
uv_version=0.12.17
project="$(cd "$(dirname "$0")/.." && pwd)"
test "$(id -u)" = 0
if [[ "${DESKTOP_2604_BUILD_NAMESPACE:-}" != 1 ]]; then
 exec unshare --mount --propagation private env DESKTOP_2604_BUILD_NAMESPACE=1 "$0" "$@"
fi
test ! -e "$build" && test ! -e "$output"
cd "$project"
# docs/editions.md: the guest overlays of the tree's edition (scripts/package_guest_overlays.py) can add packages,
# files, units, an install step and manifest sections. A dezk export has no overlay. A tree that has the files of an
# overlay only in part refuses here.
overlay_packages=$(python3 scripts/package_guest_overlays.py --repository "$project" packages)
# docs/editions.md amendment of 2026-11-25: the Hermes guest files of the tree's edition must be made before the build
# starts. A commercial tree without the Hermes patch of its guest overlay, a tree with it that is not commercial,
# and a guest file change under a hunk each stop here.
python3 scripts/package_hermes_guest.py --repository "$project" > /dev/null
# The browser of the tree's edition: Chromium, or the browser of a guest overlay and its pinned inputs.
browser=$(python3 scripts/package_guest_overlays.py --repository "$project" browser)
if [[ "$browser" = overlay ]]; then
 browser_inputs=()
 while read -r name _url digest; do
  browser_inputs+=("$digest" "$package_inputs/$name")
 done < <(python3 scripts/package_guest_overlays.py --repository "$project" inputs)
 test "${#browser_inputs[@]}" -gt 0
else
 browser_inputs=()
 for item in "${chromium_debs[@]}"; do
  browser_inputs+=("${item#* }" "$package_inputs/${item%% *}")
 done
fi
printf '%s  %s\n' "$base_sha256" "$base/ubuntu-26.04-base.squashfs" "$kernel_sha256" "$kernel" \
 "${browser_inputs[@]}" "$uv_archive_sha256" "$package_inputs/$uv_archive" | sha256sum --check --quiet --strict
mkdir -m 700 "$build"
mkdir -m 755 "$output"
root="$build/root"
unsquashfs -processors 2 -d "$root" "$base/ubuntu-26.04-base.squashfs" > "$build/extract.log"
mount --bind /dev "$root/dev"
mount -t proc proc "$root/proc"
trap 'umount "$root/proc"; umount "$root/dev"' EXIT
cp /etc/resolv.conf "$root/etc/resolv.conf"
printf '#!/bin/sh\nexit 101\n' > "$root/usr/sbin/policy-rc.d"
chmod 755 "$root/usr/sbin/policy-rc.d"
chroot "$root" apt-get --snapshot "$snapshot" update > "$build/apt.log" 2>&1
# DEZK_APT_MIRROR, as scripts/release_bundle.py reads it, names an Ubuntu mirror. Each package file that apt would
# get is first got from the same pool path of that mirror into the root's package cache, when it has the digest that
# apt prints for it. apt then checks each cached file against all digests of the signed snapshot index, and gets a
# file that the mirror does not have, or that differs, from the snapshot. So a mirror changes only where the bytes
# come from.
mirror="${DEZK_APT_MIRROR:-}"
# A package that adds a user writes the day of SOURCE_DATE_EPOCH, not the build day, into /etc/shadow (reproducible root).
source_date_epoch=$(date -u -d "${snapshot:0:8}" +%s)
prefetch() {
 test -n "$mirror" || return 0
 chroot "$root" env DEBIAN_FRONTEND=noninteractive apt-get --snapshot "$snapshot" --print-uris -qq "$@" \
  > "$build/prefetch.txt"
 local uri name size hash path check cache="$root/var/cache/apt/archives"
 mkdir -p "$cache/partial"
 while read -r uri name size hash; do
  uri="${uri//\'/}"
  path="${uri#*/$snapshot/}"
  case "$hash" in SHA256:*) check=sha256sum ;; SHA512:*) check=sha512sum ;; MD5Sum:*) check=md5sum ;; *) continue ;; esac
  if [[ "$path" = "$uri" || "$path" != pool/* ]]; then continue; fi
  if curl --fail --silent --show-error --location --proto '=http,https' --retry 3 \
     --output "$cache/partial/$name" "$mirror/$path" \
     && printf '%s  %s\n' "${hash#*:}" "$cache/partial/$name" | "$check" --check --quiet --status; then
   mv "$cache/partial/$name" "$cache/$name"
  else
   rm -f "$cache/partial/$name"
  fi
 done < "$build/prefetch.txt"
}
# The base packages move to the same snapshot, as the refresh moves them; no package is removed.
prefetch -y --no-install-recommends --with-new-pkgs upgrade
chroot "$root" env DEBIAN_FRONTEND=noninteractive SOURCE_DATE_EPOCH="$source_date_epoch" \
 apt-get --snapshot "$snapshot" -o Dpkg::Options::=--force-confold -y --no-install-recommends --with-new-pkgs upgrade >> "$build/apt.log" 2>&1
# Desktop (ADR 0025 with the owner's 2026-10-30 choices), the browser's libraries, Python
# environments, Git, the packages of the guest overlays, and the DOCX, Impress and Calc runtimes.
# The built-in xlsx skill imports openpyxl.
desktop_packages="labwc fuzzel wlrctl wlr-randr xwayland pcmanfm xterm dbus-daemon fonts-dejavu-core sudo
 libnss3 libatk-bridge2.0-0t64 libatk1.0-0t64 libx11-xcb1 libxcomposite1 libxdamage1 libxrandr2 libgbm1
 libasound2t64 libcups2t64 libxkbcommon0 libcairo2 libpango-1.0-0 libxfixes3 fonts-liberation
 libjansson4 libgtk-3-0t64 libgtk-layer-shell0 libjson-c5 libdrm2
 python3-venv git openssh-client $overlay_packages
 nodejs pandoc libreoffice-writer libreoffice-impress libreoffice-calc poppler-utils zip unzip python3-defusedxml python3-lxml python3-openpyxl"
# shellcheck disable=SC2086 # one word for each package
prefetch install -y --no-install-recommends $desktop_packages
# shellcheck disable=SC2086
chroot "$root" env DEBIAN_FRONTEND=noninteractive SOURCE_DATE_EPOCH="$source_date_epoch" \
 apt-get --snapshot "$snapshot" -o Dpkg::Options::=--force-confold install -y --no-install-recommends $desktop_packages >> "$build/apt.log" 2>&1
chroot "$root" apt-get clean
# The OpenSSH client enables a user ssh-agent socket; the guest uses no agent.
rm -f "$root/etc/systemd/user/sockets.target.wants/ssh-agent.socket"
for program in /usr/sbin/sshd /usr/lib/systemd/system/ssh.service /usr/bin/wayvnc /usr/bin/sway; do
 if [[ -e "$root$program" ]]; then
  echo "Unexpected guest program: $program" >&2
  exit 1
 fi
done
install -d -m 0755 "$root/etc/sudoers.d"
printf 'ubuntu ALL=(ALL:ALL) NOPASSWD:ALL\n' > "$root/etc/sudoers.d/ubuntu"
chown root:root "$root/etc/sudoers.d/ubuntu"
chmod 0440 "$root/etc/sudoers.d/ubuntu"
chroot "$root" visudo -cf /etc/sudoers >> "$build/apt.log" 2>&1
if ! grep -qxF '127.0.1.1 ubuntu-fc-uvm' "$root/etc/hosts"; then
 printf '127.0.1.1 ubuntu-fc-uvm\n' >> "$root/etc/hosts"
fi
# The provider's diagnostic console: root on the serial line, as on the 24.04 image.
# The host waits for this login line before it uses the console (workspaces/firecracker.py).
# The 26.04 login program needs -f in the login options to skip the password.
install -d -m 0755 "$root/etc/systemd/system/serial-getty@ttyS0.service.d"
cat > "$root/etc/systemd/system/serial-getty@ttyS0.service.d/override.conf" <<'GETTY'
[Service]
# systemd requires this empty ExecStart line to override
ExecStart=
ExecStart=-/sbin/agetty --autologin root -o '-p -f -- \\u' --keep-baud 115200,38400,9600 %I dumb
GETTY
# An ordinary guest user can bootstrap and reinstall pip without a network fetch.
python_check=$(chroot "$root" runuser -u ubuntu -- mktemp -d /tmp/desktop-python-check.XXXXXX)
chroot "$root" runuser -u ubuntu -- python3 -m venv "$python_check"
chroot "$root" runuser -u ubuntu -- "$python_check/bin/python" -m pip install --no-index \
 --find-links=/usr/share/python-wheels --force-reinstall pip >> "$build/apt.log" 2>&1
rm -rf "$root$python_check"
if [[ "$browser" = overlay ]]; then
 python3 scripts/package_guest_overlays.py --repository "$project" install-browser "$root" \
  --inputs "$package_inputs" --record "$build/browser-record.json"
else
 # Chromium in /usr/lib/chromium. dpkg installs the checked packages, so the package database, the
 # package list of the image and its source offer name them, and /usr/share/doc keeps their copyright files. apt
 # takes their library dependencies from the Ubuntu snapshot. Community Chromium uses the Linux user-namespace
 # sandbox (with seccomp-BPF and NoNewPrivs), not the legacy setuid chromium-sandbox binary.
 install -d -m 0700 "$root/run/chromium-packages"
 chromium_packages=()
 for item in "${chromium_debs[@]}"; do
  install -m 0644 "$package_inputs/${item%% *}" "$root/run/chromium-packages/${item%% *}"
  chromium_packages+=("/run/chromium-packages/${item%% *}")
 done
 # The copies that apt installs are checked again, so a change after the first check cannot reach the image.
 for item in "${chromium_debs[@]}"; do
  printf '%s  %s\n' "${item#* }" "$root/run/chromium-packages/${item%% *}"
 done | sha256sum --check --quiet
 prefetch install -y --no-install-recommends "${chromium_packages[@]}"
 chroot "$root" env DEBIAN_FRONTEND=noninteractive SOURCE_DATE_EPOCH="$source_date_epoch" \
  apt-get --snapshot "$snapshot" -o Dpkg::Options::=--force-confold install -y --no-install-recommends \
  "${chromium_packages[@]}" >> "$build/apt.log" 2>&1
 chroot "$root" apt-get clean
 rm -rf "$root/run/chromium-packages"
 test ! -e "$root/usr/lib/chromium/chrome-sandbox"
 if chroot "$root" ldd /usr/lib/chromium/chromium | grep -q 'not found'; then
  echo 'Chromium has a missing library.' >&2
  exit 1
 fi
 # Chromium reads its managed policy from /etc/chromium/policies; package_desktop_browser.py installs the policy
 # in the policy folder of Chrome, so the image has one policy file for either browser.
 test ! -e "$root/etc/chromium/policies"
 ln -s ../opt/chrome/policies "$root/etc/chromium/policies"
 chroot "$root" /usr/lib/chromium/chromium --version | sed 's/[[:space:]]*$//' > "$build/browser-version.txt"
 # Debian's build can add where it was built after the version.
 browser_version=$(cat "$build/browser-version.txt")
 [[ "$browser_version" = "Chromium $chromium_version" || "$browser_version" = "Chromium $chromium_version "* ]]
fi
# The worker's virtual environment and the uv resolver (ADR 0090).
chroot "$root" /usr/bin/python3 -m venv --system-site-packages /opt/hermes-venv
chroot "$root" /opt/hermes-venv/bin/python -m pip --version > "$build/hermes-venv-pip.txt"
mkdir -m 700 "$build/uv"
tar -xzf "$package_inputs/$uv_archive" -C "$build/uv" --no-same-owner uv-x86_64-unknown-linux-gnu/uv
printf '%s  %s\n' "$uv_sha256" "$build/uv/uv-x86_64-unknown-linux-gnu/uv" | sha256sum --check --quiet
install -o root -g root -m 0755 "$build/uv/uv-x86_64-unknown-linux-gnu/uv" "$root/opt/hermes-venv/bin/uv"
rm -rf "$build/uv"
cat > "$root/usr/local/bin/uv" <<'UV'
#!/bin/sh
# ADR 0090: the workspace resolver, and the upload-date window it resolves within.
: "${UV_EXCLUDE_NEWER:=14 days}"
export UV_EXCLUDE_NEWER
exec /opt/hermes-venv/bin/uv "$@"
UV
chmod 0755 "$root/usr/local/bin/uv"
cat > "$root/etc/profile.d/50-hermes-packages.sh" <<'PROFILE'
# ADR 0090: the workspace resolver, and the upload-date window it resolves within.
PATH="/opt/hermes-venv/bin:$PATH"
export PATH
UV_EXCLUDE_NEWER="${UV_EXCLUDE_NEWER:-14 days}"
export UV_EXCLUDE_NEWER
PROFILE
chmod 0644 "$root/etc/profile.d/50-hermes-packages.sh"
chroot "$root" /opt/hermes-venv/bin/uv --version > "$build/uv-version.txt"
test "$(cat "$build/uv-version.txt")" = "uv $uv_version (x86_64-unknown-linux-gnu)"
# Hermes 0.22.5, the ubuntu-26.04 pin of scripts/hermes_runtime.py.
cp -a "$hermes_inputs" "$root/run/hermes-build"
cp -a guest/hermes/runtime-0.22.5 "$root/run/hermes-metadata"
cp scripts/hermes_runtime.py "$root/run/hermes_runtime.py"
chroot "$root" python3 /run/hermes_runtime.py --metadata-root /run/hermes-metadata install /run/hermes-build /
rm -rf "$root/run/hermes-build" "$root/run/hermes-metadata" "$root/run/hermes_runtime.py"
# Guest files, as the removed 24.04 build installed them.
mkdir -p "$root/opt/agent-platform/guest/hermes"
install -m 0644 guest/__init__.py "$root/opt/agent-platform/guest/__init__.py"
# docs/editions.md amendment of 2026-11-25: the Hermes guest files of the tree's edition (scripts/package_hermes_guest.py).
python3 scripts/package_hermes_guest.py --repository "$project" --output "$root/opt/agent-platform/guest/hermes"
python3 scripts/package_guest_overlays.py --repository "$project" files "$root"
chmod 755 "$root/opt/agent-platform/guest/hermes/start.sh"
install -m 0644 guest/workspace_files.py "$root/opt/agent-platform/guest/workspace_files.py"
wants="$root/etc/systemd/system/multi-user.target.wants"
mkdir -p "$wants"
units="guest/workspace-files.service guest/hermes/hermes-worker.service"
units="$units $(python3 scripts/package_guest_overlays.py --repository "$project" units)"
for unit in $units; do
 install -m 0644 "$unit" "$root/etc/systemd/system/$(basename "$unit")"
 ln -sf "../$(basename "$unit")" "$wants/$(basename "$unit")"
done
mkdir -p "$root/opt/desktop/empty-xdg"
cp guest/desktop/*.sh guest/desktop/*.py guest/desktop/fuzzel.ini guest/desktop/sfwbar.config "$root/opt/desktop/"
cp -a guest/desktop/labwc guest/desktop/xdg "$root/opt/desktop/"
chmod 755 "$root/opt/desktop/"*.sh "$root/opt/desktop/labwc/autostart" "$root/opt/desktop/overlay_init.py" \
 "$root/opt/desktop/browser_ready.py"
if [[ "$browser" = chromium ]]; then
 # The Chromium packages add xdg-utils and make /usr/bin/chromium the x-www-browser. A link that a desktop
 # program opens goes to the shared browser through open-link.sh, as in the terminal, and does not start a second
 # Chromium on the member's home. open-link.sh accepts only one http or https URL.
 chroot "$root" dpkg-divert --local --rename --divert /usr/bin/xdg-open.xdg-utils --add /usr/bin/xdg-open \
  >> "$build/apt.log" 2>&1
 ln -s /opt/desktop/open-link.sh "$root/usr/bin/xdg-open"
 for name in x-www-browser gnome-www-browser; do
  chroot "$root" update-alternatives --install "/usr/bin/$name" "$name" /opt/desktop/open-link.sh 1000 >> "$build/apt.log" 2>&1
  chroot "$root" update-alternatives --set "$name" /opt/desktop/open-link.sh >> "$build/apt.log" 2>&1
 done
fi
install -d -m 0755 "$root/.oldroot" "$root/mnt/agent-platform/lower" \
 "$root/mnt/agent-platform/workspace" "$root/mnt/agent-platform/newroot"
test -x "$root/usr/sbin/pivot_root"
python3 scripts/package_desktop_browser.py "$root"
cat > "$root/etc/systemd/system/desktop.service" <<'SERVICE'
[Unit]
Description=Synthetic labwc desktop
After=local-fs.target
[Service]
ExecStart=/opt/desktop/start.sh
StandardOutput=journal+console
StandardError=journal+console
[Install]
WantedBy=multi-user.target
SERVICE
ln -sf ../desktop.service "$wants/desktop.service"
# The display stack: the source-built wayvnc and sfwbar in /opt/desktop-cursor. The
# guest files name /opt/desktop-cursor/bin/labwc and /usr/bin/wayvnc on both bases, so
# those paths name the 26.04 labwc package and the pinned wayvnc build.
python3 - "$stack" "$root" <<'PY'
import json, os, shutil, subprocess, sys
from pathlib import Path
stack, root = map(Path, sys.argv[1:])
sources = json.loads(Path('scripts/desktop_stack_2604_sources.json').read_text())
source, prefix = stack / 'opt/desktop-cursor', root / 'opt/desktop-cursor'
for name in sources:
    # sfwbar 1.0 beta 13 declares no Meson project version, so a completed install is the check.
    if not (stack / 'build-cursor' / name / 'build/meson-info/intro-installed.json').is_file():
        raise SystemExit('A completed pinned source build is required: ' + name)
(prefix / 'bin').mkdir(parents=True)
for name in ('wayvnc', 'wayvncctl', 'sfwbar'):
    shutil.copy2(source / 'bin' / name, prefix / 'bin' / name)
(prefix / 'lib').mkdir()
for path in sorted((source / 'lib').iterdir()):
    if '.so' not in path.name:
        continue
    if path.is_symlink():
        if '/' in os.readlink(path):
            raise SystemExit('A runtime library link must name its local target.')
        (prefix / 'lib' / path.name).symlink_to(os.readlink(path))
    elif path.is_file():
        shutil.copy2(path, prefix / 'lib' / path.name)
if (source / 'lib/sfwbar').is_dir():
    shutil.copytree(source / 'lib/sfwbar', prefix / 'lib/sfwbar')
shutil.copytree(source / 'share/sfwbar', prefix / 'share/sfwbar')
(prefix / 'bin/labwc').symlink_to('/usr/bin/labwc')
(root / 'usr/bin/wayvnc').symlink_to('/opt/desktop-cursor/bin/wayvnc')
(root / 'usr/local/bin/sfwbar').symlink_to('/opt/desktop-cursor/bin/sfwbar')
for name in ('wayvnc', 'sfwbar'):
    result = subprocess.run(['chroot', str(root), 'ldd', '/opt/desktop-cursor/bin/' + name],
                            capture_output=True, text=True, check=True)
    if 'not found' in result.stdout + result.stderr:
        raise SystemExit('Guest runtime dependency is missing: ' + name)
licenses = prefix / 'share/licenses'
for name in sources:
    for path in sorted((stack / 'build-cursor' / name).iterdir()):
        if path.is_file() and path.name.upper().startswith(('COPYING', 'LICENSE')):
            target = licenses / name / path.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
for path in [prefix, *prefix.rglob('*')]:
    os.lchown(path, 0, 0)
runtime = {str(p.relative_to(root)): __import__('hashlib').sha256(p.read_bytes()).hexdigest()
           for p in sorted(prefix.rglob('*')) if p.is_file() and not p.is_symlink()}
(prefix / 'manifest.json').write_text(json.dumps({'sources': sources, 'runtime_files': runtime,
    'labwc': '/usr/bin/labwc',
    'build_dependencies': (stack / 'build-cursor/packages.txt').read_text().splitlines()}, indent=2) + '\n')
PY
# The DOCX skill runtime: the locked npm docx package, with lifecycle scripts disabled.
mkdir "$build/npm"
cp guest/desktop/docx-runtime/package.json guest/desktop/docx-runtime/package-lock.json "$build/npm/"
npm --prefix "$build/npm" ci --omit=dev --ignore-scripts --no-audit --no-fund > "$build/npm.log" 2>&1
install -d -m 0755 "$root/opt/agent-platform/docx-runtime"
cp -a "$build/npm/node_modules" "$root/opt/agent-platform/docx-runtime/"
chown -R root:root "$root/opt/agent-platform/docx-runtime"
install -m 0644 guest/desktop/docx-runtime/check.cjs "$root/tmp/docx-check.cjs"
install -d -m 0700 -o 1000 -g 1000 "$root/tmp/docx-runtime-home"
chroot "$root" runuser -u ubuntu -- env HOME=/tmp/docx-runtime-home \
 NODE_PATH=/opt/agent-platform/docx-runtime/node_modules node /tmp/docx-check.cjs /tmp/docx-runtime-check.docx
chroot "$root" runuser -u ubuntu -- pandoc -t plain /tmp/docx-runtime-check.docx > "$build/docx-pandoc.txt"
grep -q 'Skill runtime qualification.' "$build/docx-pandoc.txt"
chroot "$root" runuser -u ubuntu -- env HOME=/tmp/docx-runtime-home \
 soffice -env:UserInstallation=file:///tmp/docx-runtime-lo-profile --headless --convert-to pdf \
 --outdir /tmp /tmp/docx-runtime-check.docx > "$build/docx-soffice.log" 2>&1
chroot "$root" runuser -u ubuntu -- pdftoppm -f 1 -singlefile -jpeg /tmp/docx-runtime-check.pdf /tmp/docx-runtime-page
test -s "$root/tmp/docx-runtime-page.jpg"
rm -rf "$root/tmp/docx-runtime-lo-profile" "$root/tmp/docx-runtime-home" "$root/tmp/docx-check.cjs" \
 "$root/tmp/docx-runtime-check.docx" "$root/tmp/docx-runtime-check.pdf" "$root/tmp/docx-runtime-page.jpg"
rm -f "$root/var/cache/fontconfig/"*.cache-*
# The install steps of the guest overlays.
python3 scripts/package_guest_overlays.py --repository "$project" install "$root"
# Checked-hash bytecode for the pinned sources, as the hermes_checked_bytecode step wrote it.
python3 - "$root" "$build" <<'PY'
import json, subprocess, sys
from pathlib import Path
sys.path.insert(0, '.')
from scripts.build_desktop_bytecode_image import COMPILE
root, build = map(Path, sys.argv[1:])
result = subprocess.run(['unshare', '--net', 'chroot', str(root), '/usr/bin/env', '-i', 'PATH=/usr/bin:/bin',
                         '/opt/hermes-venv/bin/python', '-I', '-'], input=COMPILE, text=True,
                        capture_output=True, check=True)
report = json.loads(result.stdout)
(build / 'compile-report.json').write_text(json.dumps(report, indent=2) + '\n')
if not report['compiled'] or report['errors']:
    raise SystemExit('Pinned compilation did not complete; inspect the private compile report.')
for name in report['compiled']:
    path = root / name.lstrip('/')
    if path.read_bytes()[4:8] != b'\x03\0\0\0':
        raise SystemExit('Checked-hash bytecode is required.')
    path.chmod(0o644)
    path.parent.chmod(0o755)
PY
rm -f "$root/usr/sbin/policy-rc.d"
rm -f "$root/var/lib/apt/lists/snapshot.ubuntu.com_"*
python3 -c 'import sys; sys.path.insert(0, "."); from pathlib import Path
from scripts.derive_desktop_image import prune; prune(Path(sys.argv[1]))' "$root"
chroot "$root" dpkg-query -W > "$build/packages.txt"
# Reproducible root (docs/editions.md amendment of 2026-11-25): no file keeps the time of the build. The package logs and the
# ldconfig cache record times, and the bytecode that the pip check wrote records the install time of pip's files.
rm -rf "$root/var/log/dpkg.log" "$root/var/log/alternatives.log" "$root/var/log/apt/"* "$root/var/cache/ldconfig/aux-cache"
find "$root/opt/hermes-venv/lib" -path '*/site-packages/pip/*' -name __pycache__ -type d -prune -exec rm -rf {} +
umount "$root/proc"; umount "$root/dev"
trap - EXIT
mksquashfs "$root" "$output/desktop.squashfs" -noappend -processors 2 -comp zstd -Xcompression-level 15 \
 -all-time 0 -mkfs-time 0 -wildcards -e 'proc/*' 'sys/*' > "$build/compress.log"
cp "$kernel" "$output/vmlinux-6.18.44"
python3 - "$build" "$output" "$snapshot" "$base_sha256" "$uv_archive_sha256" "$uv_sha256" \
 "$kernel_version" "$browser" "$chromium_version" "${chromium_debs[*]}" <<'PY'
import hashlib, json, os, sys
from pathlib import Path
sys.path.insert(0, '.')
from scripts.build_guest_kernel import BASE_REQUIRED_SYMBOLS, embedded_config, values
from scripts.package_desktop_browser import installed_manifest
from scripts import package_guest_overlays as overlays
build, output = map(Path, sys.argv[1:3])
snapshot, base_sha256, uv_archive_sha256, uv_sha256 = sys.argv[3:7]
root = build / 'root'
def sha(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()
names = ('labwc', 'libwlroots-0.19', 'fuzzel', 'wlrctl', 'wlr-randr', 'xwayland', 'pcmanfm', 'xterm', 'sudo',
         'python3-venv', 'python3.14', 'git', 'openssh-client', 'nodejs', 'pandoc',
         'libreoffice-writer', 'libreoffice-impress', 'libreoffice-calc', 'poppler-utils', 'zip', 'unzip', 'python3-defusedxml',
         'python3-lxml', 'python3-openpyxl', 'systemd', 'libc6', *overlays.packages('.'))
installed = dict(line.split('\t', 1) for line in (build / 'packages.txt').read_text().splitlines())
packages = {name: version for full, version in installed.items() for name in [full.split(':', 1)[0]] if name in names}
if not {'labwc', 'python3.14', 'libreoffice-impress', 'libreoffice-calc', 'nodejs', 'openssh-client',
        'python3-openpyxl'} <= set(packages):
    raise SystemExit('Desktop package manifest is incomplete.')
browser, chromium_version, chromium_debs = sys.argv[8:11]
if browser == 'overlay':
    # An image with the browser of a guest overlay has one browser, so the guest files cannot choose
    # Chromium in it. The overlay wrote its manifest section.
    if os.path.lexists(root / 'usr/lib/chromium'):
        raise SystemExit('An image with the browser of a guest overlay must not have Chromium.')
    browser_record = json.loads((build / 'browser-record.json').read_text())
else:
    browser_version = (build / 'browser-version.txt').read_text().strip()
    # The Community image has Chromium and no Chrome; dpkg has each checked package at its version. A link
    # opens in the shared browser, and Chromium reads the policy folder of the image.
    if os.path.lexists(root / 'opt/chrome'):
        raise SystemExit('The Community image must not have Chrome.')
    if os.path.lexists(root / 'usr/lib/chromium/chrome-sandbox'):
        raise SystemExit('The Community image must not carry the unused setuid chrome-sandbox.')
    if 'chromium-sandbox' in installed or 'chromium-sandbox:amd64' in installed:
        raise SystemExit('The Community image must not install chromium-sandbox.')
    kernel_values = values(embedded_config((output / 'vmlinux-6.18.44').read_bytes()))
    missing_kernel = [sym for sym in BASE_REQUIRED_SYMBOLS if kernel_values.get(sym) != 'y']
    if missing_kernel:
        raise SystemExit('The Community guest kernel is missing sandbox symbols: ' + ', '.join(missing_kernel))
    links = {'usr/bin/xdg-open': '/opt/desktop/open-link.sh', 'etc/alternatives/x-www-browser': '/opt/desktop/open-link.sh',
             'etc/alternatives/gnome-www-browser': '/opt/desktop/open-link.sh',
             'etc/chromium/policies': '../opt/chrome/policies'}
    for path, target in links.items():
        if not (root / path).is_symlink() or os.readlink(root / path) != target:
            raise SystemExit('The Community image has a wrong link: ' + path)
    debs = chromium_debs.split()
    chromium = {}
    for deb, digest in zip(debs[::2], debs[1::2]):
        # A package file name leaves out the epoch of the version, such as 1: of libjpeg62-turbo.
        name, version = deb.split('_')[:2]
        listed = installed.get(name, installed.get(name + ':amd64', ''))
        if listed.split(':', 1)[-1] != version:
            raise SystemExit('A Chromium package is not installed at its pinned version: ' + name)
        chromium[name] = {'version': listed, 'package_sha256': digest}
    browser_record = {'chromium': {'version': chromium_version, 'browser': browser_version,
                                   'sandbox': 'user-namespace', 'packages': chromium}}
if not set(overlays.packages('.')) <= set(packages):
    raise SystemExit('A package of a guest overlay is not installed.')
if overlays.refused_packages('.', {full.split(':', 1)[0] for full in installed}):
    raise SystemExit('The image has a package that only a guest overlay installs.')
hermes = json.loads((root / 'opt/hermes-runtime/manifest.json').read_text())
from scripts.hermes_runtime import PINS
pin = PINS['ubuntu-26.04']
if hermes['upstream']['commit'] != pin['commit'] or len(hermes['wheels']) != pin['target']['wheel_count']:
    raise SystemExit('Hermes runtime manifest does not match the ubuntu-26.04 pin.')
if sha(root / 'opt/hermes-venv/bin/uv') != uv_sha256:
    raise SystemExit('Installed uv does not match the pinned binary.')
manifest = {
    'root_sha256': sha(output / 'desktop.squashfs'), 'kernel_sha256': sha(output / 'vmlinux-6.18.44'),
    'kernel_version': sys.argv[7],
    'base_series': 'ubuntu-26.04', 'guest_base_sha256': base_sha256, 'apt_snapshot': snapshot,
    'packages_sha256': sha(build / 'packages.txt'), 'packages': packages,
    'sudoers_sha256': sha(root / 'etc/sudoers.d/ubuntu'), 'hosts_sha256': sha(root / 'etc/hosts'),
    'ubuntu_sources_sha256': sha(root / 'etc/apt/sources.list.d/ubuntu.sources'),
    'guest_network_programs': {name: (root / path).exists() for name, path in
                               (('curl', 'usr/bin/curl'), ('ssh', 'usr/bin/ssh'), ('sshd', 'usr/sbin/sshd'))},
    'guest_files': {str(p.relative_to(root / 'opt/desktop')): sha(p)
                    for p in sorted((root / 'opt/desktop').rglob('*')) if p.is_file()},
    'guest_package_sha256': sha(root / 'opt/agent-platform/guest/__init__.py'),
    'hermes_guest_files': {str(p.relative_to(root / 'opt/agent-platform/guest/hermes')): sha(p)
                           for p in sorted((root / 'opt/agent-platform/guest/hermes').rglob('*'))
                           if p.is_file() and '__pycache__' not in p.parts},
    'workspace_file_files': {'workspace_files.py': sha(root / 'opt/agent-platform/guest/workspace_files.py'),
                             'workspace-files.service': sha(root / 'etc/systemd/system/workspace-files.service')},
    # The manifest sections of the guest overlays.
    **overlays.manifest(root, '.'),
    'browser_guest_files': installed_manifest(root),
    'desktop_cursor_stack': json.loads((root / 'opt/desktop-cursor/manifest.json').read_text()),
    'hermes': hermes,
    '__browser__': None,
    'hermes_venv': {'pip': (build / 'hermes-venv-pip.txt').read_text().strip()},
    'uv': {'version': (build / 'uv-version.txt').read_text().strip(), 'archive_sha256': uv_archive_sha256,
           'sha256': uv_sha256},
    'docx_runtime': {'npm_lock_sha256': sha(Path('guest/desktop/docx-runtime/package-lock.json'))},
    'checked_bytecode_files': len(json.loads((build / 'compile-report.json').read_text())['compiled']),
    'builder_sha256': sha(Path('scripts/build_desktop_image_2604.sh')),
}
# The browser section takes the place of __browser__, and it must not replace a section of the build.
if set(browser_record) & set(manifest):
    raise SystemExit('The browser manifest section names a section of the build.')
manifest = {name: value for key, item in manifest.items()
            for name, value in (browser_record.items() if key == '__browser__' else [(key, item)])}
(output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
print('ROOT_SHA=' + manifest['root_sha256'])
PY
