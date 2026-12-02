#!/usr/bin/env bash
set -euo pipefail

# Derive the DOCX skill's guest-only tools from the currently pinned desktop image.
# The package snapshot and npm lock keep the build inputs stable.
base="${1:?pinned desktop artifact directory}"
build="${2:?fresh private build directory}"
output="${3:?fresh artifact directory}"
project="$(cd "$(dirname "$0")/.." && pwd)"
base_sha=7f5823c65bea08f307845d0253729c6ca1126d8e2387cfc042c868f6e2b51694
snapshot=20260922T235100Z
node_version=18.19.1+dfsg-6ubuntu5
pandoc_version=3.1.3+ds-2
writer_version=4:24.2.7-0ubuntu0.24.04.6
poppler_version=24.02.0-1ubuntu9.9
zip_version=3.0-13ubuntu0.2
unzip_version=6.0-28ubuntu4.1
defusedxml_version=0.7.1-2
lxml_version=5.2.1-1

test "$(id -u)" = 0
if [[ "${DOCX_BUILD_NAMESPACE:-}" != 1 ]]; then
 exec unshare --mount --propagation private env DOCX_BUILD_NAMESPACE=1 "$0" "$@"
fi
test ! -e "$build" && test ! -e "$output"
mkdir -m 0700 "$build"
mkdir -m 0755 "$output"
root="$build/root"
python3 - "$base" "$base_sha" "$project" "$build" <<'PY'
import hashlib, json, pathlib, sys
base, expected = pathlib.Path(sys.argv[1]), sys.argv[2]
project, build = map(pathlib.Path, sys.argv[3:5])
inputs = {}
for name in ('scripts/build_desktop_docx_runtime_image.sh', 'scripts/desktop_snapshot_apt.py'):
    with (project / name).open('rb') as source:
        inputs[name] = hashlib.file_digest(source, 'sha256').hexdigest()
(build / 'source-hashes.json').write_text(json.dumps(inputs, indent=2) + '\n')
manifest = json.loads((base / 'manifest.json').read_text())
with (base / 'desktop.squashfs').open('rb') as source:
    actual = hashlib.file_digest(source, 'sha256').hexdigest()
if manifest['root_sha256'] != expected or actual != expected:
    raise SystemExit('Pinned base desktop image is required.')
PY
unsquashfs -processors 2 -d "$root" "$base/desktop.squashfs" > "$build/extract.log"
mount -t proc proc "$root/proc"
trap 'umount "$root/proc"' EXIT
python3 - "$root" "$build" "$snapshot" "$project" \
 "nodejs=$node_version" "pandoc=$pandoc_version" "libreoffice-writer=$writer_version" \
 "poppler-utils=$poppler_version" "zip=$zip_version" "unzip=$unzip_version" \
 "python3-defusedxml=$defusedxml_version" "python3-lxml=$lxml_version" <<'PYAPT'
import hashlib, json, pathlib, sys
project, build = pathlib.Path(sys.argv[4]), pathlib.Path(sys.argv[2])
for name, expected in json.loads((build / 'source-hashes.json').read_text()).items():
    with (project / name).open('rb') as source:
        if hashlib.file_digest(source, 'sha256').hexdigest() != expected:
            raise SystemExit('Build input changed before APT: ' + name)
sys.path.insert(0, str(project))
from scripts.desktop_snapshot_apt import install_packages
install_packages(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[5:])
PYAPT
chroot "$root" /opt/hermes-venv/bin/python -c 'import defusedxml.minidom, lxml.etree'

mkdir "$build/npm"
cp "$project/guest/desktop/docx-runtime/package.json" \
 "$project/guest/desktop/docx-runtime/package-lock.json" "$build/npm/"
npm --prefix "$build/npm" ci --omit=dev --ignore-scripts --no-audit --no-fund \
 > "$build/npm.log" 2>&1
install -d -m 0755 "$root/opt/agent-platform/docx-runtime"
cp -a "$build/npm/node_modules" "$root/opt/agent-platform/docx-runtime/"
chown -R root:root "$root/opt/agent-platform/docx-runtime"
# The start.sh of the tree's edition (scripts/package_hermes_guest.py); a commercial overlay can patch it.
python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from scripts.package_hermes_guest import hermes_bytes
sys.stdout.buffer.write(hermes_bytes(sys.argv[1], "guest/hermes/start.sh"))' "$project" > "$build/hermes-start.sh"
install -m 0755 "$build/hermes-start.sh" "$root/opt/agent-platform/guest/hermes/start.sh"
install -m 0644 "$project/guest/desktop/docx-runtime/check.cjs" "$root/tmp/docx-check.cjs"
install -d -m 0700 -o 1000 -g 1000 "$root/tmp/docx-runtime-home"
chroot "$root" runuser -u ubuntu -- env \
 HOME=/tmp/docx-runtime-home NODE_PATH=/opt/agent-platform/docx-runtime/node_modules \
 node /tmp/docx-check.cjs /tmp/docx-runtime-check.docx
chroot "$root" runuser -u ubuntu -- unzip -t /tmp/docx-runtime-check.docx > "$build/docx-unzip.log"
chroot "$root" runuser -u ubuntu -- pandoc -t plain /tmp/docx-runtime-check.docx \
 > "$build/docx-pandoc.txt"
grep -q 'Skill runtime qualification.' "$build/docx-pandoc.txt"
chroot "$root" runuser -u ubuntu -- env HOME=/tmp/docx-runtime-home \
 soffice -env:UserInstallation=file:///tmp/docx-runtime-lo-profile \
 --headless --convert-to pdf --outdir /tmp /tmp/docx-runtime-check.docx \
 > "$build/docx-soffice.log" 2>&1
test -s "$root/tmp/docx-runtime-check.pdf"
chroot "$root" runuser -u ubuntu -- pdftoppm -f 1 -singlefile -jpeg \
 /tmp/docx-runtime-check.pdf /tmp/docx-runtime-page
test -s "$root/tmp/docx-runtime-page.jpg"
rm -rf "$root/tmp/docx-runtime-lo-profile" "$root/tmp/docx-runtime-home"
rm -f "$root/tmp/docx-check.cjs" "$root/tmp/docx-runtime-check.docx" \
 "$root/tmp/docx-runtime-check.pdf" "$root/tmp/docx-runtime-page.jpg"
rm -f "$root/var/cache/fontconfig/"*.cache-*
umount "$root/proc"
trap - EXIT

mksquashfs "$root" "$output/desktop.squashfs" -noappend -processors 2 \
 -comp zstd -Xcompression-level 15 -all-time 0 -mkfs-time 0 \
 -wildcards -e 'proc/*' 'sys/*' > "$build/compress.log"
cp "$base/vmlinux-6.18.44" "$output/vmlinux-6.18.44"
python3 - "$base" "$build" "$output" "$project" "$snapshot" <<'PY'
import hashlib, json, pathlib, sys
base, build, output, project = map(pathlib.Path, sys.argv[1:5])
snapshot = sys.argv[5]
def sha(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()
inputs = json.loads((build / 'source-hashes.json').read_text())
for name, expected in inputs.items():
    if sha(project / name) != expected:
        raise SystemExit('Build input changed before manifest: ' + name)
manifest = json.loads((base / 'manifest.json').read_text())
packages = {name.split(':', 1)[0]: version for name, version in
            (line.split('\t', 1) for line in (build / 'packages.txt').read_text().splitlines())}
names = ('nodejs', 'pandoc', 'libreoffice-writer', 'poppler-utils', 'zip', 'unzip',
         'python3-defusedxml', 'python3-lxml')
manifest['root_sha256'] = sha(output / 'desktop.squashfs')
manifest['packages_sha256'] = sha(build / 'packages.txt')
manifest['packages'].update({name: packages[name] for name in names})
manifest['hermes_guest_files']['start.sh'] = sha(build / 'hermes-start.sh')
manifest['docx_runtime_derivation'] = {
    'base_root_sha256': json.loads((base / 'manifest.json').read_text())['root_sha256'],
    **json.loads((build / 'apt-receipt.json').read_text()),
    'apt_helper_sha256': inputs['scripts/desktop_snapshot_apt.py'],
    'packages': {name: packages[name] for name in names},
    'npm_lock_sha256': sha(project / 'guest/desktop/docx-runtime/package-lock.json'),
    'npm_package_sha256': sha(project / 'guest/desktop/docx-runtime/package.json'),
    'builder_sha256': inputs['scripts/build_desktop_docx_runtime_image.sh'],
    'package_inventory_format': 'sorted binary-package-tab-version lines',
    'guest_check_sha256': sha(project / 'guest/desktop/docx-runtime/check.cjs'),
}
(output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
print('ROOT_SHA=' + manifest['root_sha256'])
PY
