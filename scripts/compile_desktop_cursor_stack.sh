#!/bin/bash
set -euo pipefail
cd /build-cursor
# The build root is private. Only its runtime prefix enters the derived image.
prefix=/opt/desktop-cursor
export PKG_CONFIG_PATH=$prefix/lib/x86_64-linux-gnu/pkgconfig:$prefix/lib/pkgconfig:$prefix/share/pkgconfig
export LD_LIBRARY_PATH=$prefix/lib/x86_64-linux-gnu:$prefix/lib
export PATH=$prefix/bin:$PATH
build() {
 local name=$1; shift
 local reconfigure=; [[ ! -f "$name/build/meson-private/coredata.dat" ]] || reconfigure=--reconfigure
 meson setup $reconfigure "$name/build" "$name" --prefix="$prefix" --libdir=lib --buildtype=release --wrap-mode=nodownload -Dc_link_args="-Wl,-rpath,$prefix/lib/x86_64-linux-gnu -Wl,-rpath,$prefix/lib" "$@"
 ninja -C "$name/build" -j2
 ninja -C "$name/build" install
}
build wayland-1.23.1 -Dtests=false -Ddocumentation=false -Ddtd_validation=false
build wayland-protocols-1.41 -Dtests=false
build libdrm-2.4.124 -Dauto_features=disabled -Dtests=false
build pixman-0.44.2 -Dtests=disabled -Dgtk=disabled
build libinput-1.26.2 -Dlibwacom=false -Ddebug-gui=false -Dtests=false -Ddocumentation=false -Dinstall-tests=false
build wlroots-0.19.2 -Dbackends=drm,libinput -Drenderers= -Dallocators=gbm -Dicon_directory=/usr/share/icons -Dxwayland=enabled -Dsession=enabled -Dlibliftoff=disabled -Dexamples=false -Dcolor-management=disabled -Dxcb-errors=disabled
build labwc-0.9.1 -Dicon=disabled -Dsvg=disabled -Dman-pages=disabled -Dnls=disabled -Dxwayland=enabled
build aml-1.0.0 -Dexamples=false
build neatvnc-1.0.3 -Dauto_features=disabled -Dexamples=false
build wayvnc-0.10.2 -Dauto_features=disabled -Dtests=false
