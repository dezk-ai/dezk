#!/bin/bash
# Build dependencies stay in this private root; never use a live guest root.
set -euo pipefail
root=${1:?fresh root unpacked from the pinned desktop image}
inputs=${2:?checksum-pinned source directory}
scripts=$(cd "$(dirname "$0")" && pwd)
[[ $(id -u) == 0 && $root == /* && $inputs == /* ]]
if [[ ${POINTER_BUILD_NS:-} != 1 ]]; then
 exec unshare --mount --propagation private env POINTER_BUILD_NS=1 bash "$0" "$@"
fi
test -f "$root/usr/bin/wayvnc"
test ! -e "$root/build-cursor"
# /tmp is nodev on the build host. Use real device files only in this namespace.
mount --bind /dev "$root/dev"
mount -t proc proc "$root/proc"
trap 'umount "$root/proc"; umount "$root/dev"' EXIT
cp /etc/resolv.conf "$root/etc/resolv.conf"
chroot "$root" apt-get --snapshot 20261016T000000Z update
chroot "$root" env DEBIAN_FRONTEND=noninteractive apt-get --snapshot 20261016T000000Z -o Dpkg::Options::=--force-confold install -y --no-install-recommends gcc g++ meson ninja-build pkg-config python3 libffi-dev libexpat1-dev libxml2-dev libdrm-dev libpixman-1-dev libxkbcommon-dev libinput-dev libudev-dev libxcb1-dev libxcb-composite0-dev libxcb-icccm4-dev libxcb-render0-dev libxcb-res0-dev libxcb-xfixes0-dev libxcb-ewmh-dev libxcb-present-dev libxcb-render-util0-dev libxcb-xinput-dev libxcb-image0-dev libxcb-shm0-dev libxcb-sync-dev libxcb-dri3-dev libcairo2-dev libpango1.0-dev libglib2.0-dev libpng-dev libjansson-dev zlib1g-dev libseat-dev libgbm-dev hwdata libdisplay-info-dev
python3 - "$root" "$inputs" "$scripts" <<'PY'
import hashlib,json,sys,tarfile
from pathlib import Path
root,inputs,scripts=map(Path,sys.argv[1:])
sources=json.loads((scripts/'desktop_cursor_sources.json').read_text())
dst=root/'build-cursor';dst.mkdir()
for name,item in sources.items():
    archive=inputs/item['file']
    if hashlib.sha256(archive.read_bytes()).hexdigest()!=item['sha256']:
        raise ValueError('Source checksum mismatch: '+name)
    with tarfile.open(archive) as source:source.extractall(dst,filter='data')
PY
cp "$scripts/compile_desktop_cursor_stack.sh" "$root/build-cursor/compile.sh"
chroot "$root" /bin/bash /build-cursor/compile.sh
chroot "$root" dpkg-query -W -f='${Package}=${Version}\n' > "$root/build-cursor/packages.txt"
