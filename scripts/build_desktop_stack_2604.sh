#!/bin/bash
# Build the Ubuntu 26.04 display stack that Ubuntu does not ship (ADR 0231):
# wayvnc 0.10.2 with Neat VNC and aml, and the sfwbar task bar of ADR 0025.
# labwc and wlroots come from the 26.04 packages. Build dependencies stay in
# this private root; only the runtime prefix enters the image.
set -euo pipefail
root=${1:?fresh root unpacked from the Ubuntu 26.04 guest base}
inputs=${2:?checksum-pinned source directory}
snapshot=20261030T000000Z
scripts=$(cd "$(dirname "$0")" && pwd)
[[ $(id -u) == 0 && $root == /* && $inputs == /* ]]
if [[ ${STACK_2604_BUILD_NS:-} != 1 ]]; then
 exec unshare --mount --propagation private env STACK_2604_BUILD_NS=1 bash "$0" "$@"
fi
test ! -e "$root/build-cursor"
mount --bind /dev "$root/dev"
mount -t proc proc "$root/proc"
trap 'umount "$root/proc"; umount "$root/dev"' EXIT
cp /etc/resolv.conf "$root/etc/resolv.conf"
chroot "$root" apt-get --snapshot "$snapshot" update > "$root/build-apt.log" 2>&1
chroot "$root" env DEBIAN_FRONTEND=noninteractive apt-get --snapshot "$snapshot" -o Dpkg::Options::=--force-confold \
 install -y --no-install-recommends gcc meson ninja-build pkg-config libwayland-dev wayland-protocols \
 libxkbcommon-dev libpixman-1-dev libjansson-dev zlib1g-dev libgtk-3-dev libgtk-layer-shell-dev \
 libjson-c-dev libglib2.0-dev libdrm-dev libgbm-dev >> "$root/build-apt.log" 2>&1
python3 - "$root" "$inputs" "$scripts" <<'PY'
import hashlib,json,sys,tarfile
from pathlib import Path
root,inputs,scripts=map(Path,sys.argv[1:])
sources=json.loads((scripts/'desktop_stack_2604_sources.json').read_text())
dst=root/'build-cursor';dst.mkdir()
for name,item in sources.items():
    archive=inputs/item['file']
    if hashlib.sha256(archive.read_bytes()).hexdigest()!=item['sha256']:
        raise ValueError('Source checksum mismatch: '+name)
    with tarfile.open(archive) as source:source.extractall(dst,filter='data')
PY
cat > "$root/build-cursor/compile.sh" <<'COMPILE'
#!/bin/bash
set -euo pipefail
cd /build-cursor
prefix=/opt/desktop-cursor
export PKG_CONFIG_PATH=$prefix/lib/pkgconfig
build() {
 local name=$1; shift
 meson setup "$name/build" "$name" --prefix="$prefix" --libdir=lib --buildtype=release --wrap-mode=nodownload \
  -Dc_link_args="-Wl,-rpath,$prefix/lib" "$@"
 ninja -C "$name/build" -j2
 ninja -C "$name/build" install
}
build aml-1.0.0 -Dexamples=false
build neatvnc-1.0.3 -Dauto_features=disabled -Dexamples=false
build wayvnc-0.10.2 -Dauto_features=disabled -Dtests=false
# sfwbar 1.0 beta 13 on Ubuntu 26.04: its layer shell protocol needs the xdg-shell
# interface, which GTK 3 no longer exports, so the build also generates xdg-shell, as
# sfwbar 1.0 beta 14 and later do; GCC 15 defaults to C23, which beta 13 predates.
python3 - <<'PATCH'
from pathlib import Path
path = Path('sfwbar-1.0_beta13/meson.build')
text = path.read_text()
old = "  'protocols/wlr-layer-shell-unstable-v1'\n]"
if text.count(old) != 1:
    raise SystemExit('The pinned sfwbar protocol list changed.')
path.write_text(text.replace(old, "  'protocols/wlr-layer-shell-unstable-v1',\n  wayland_protodir / 'stable/xdg-shell/xdg-shell'\n]"))
PATCH
# The task list and clock need none of the optional sfwbar modules; its Wayland code
# always includes the idle inhibit protocol, so that option stays on.
build sfwbar-1.0_beta13 -Dc_std=gnu17 -Dalsa=disabled -Dbluez=disabled -Dnetwork=disabled \
 -Dpulse=disabled -Dmpd=disabled -Dxkb=disabled
COMPILE
if ! chroot "$root" /bin/bash /build-cursor/compile.sh > "$root/build-cursor/compile.log" 2>&1; then
 tail -20 "$root/build-cursor/compile.log" >&2
 exit 1
fi
chroot "$root" dpkg-query -W -f='${Package}=${Version}\n' > "$root/build-cursor/packages.txt"
