#!/usr/bin/env bash
set -euo pipefail
# The Ubuntu 26.04 guest base root of ADR 0231, built from the Ubuntu
# snapshot archive. It replaces the Firecracker CI `ubuntu-24.04.squashfs` that
# the 24.04 desktop chain started from. Trusted build network only.
# Requires root, mmdebstrap and the host's Ubuntu archive keyring.
build_root="${1:?fresh root-owned build directory}"
artifact_root="${2:?artifact directory}"
snapshot=20261030T000000Z
suite=resolute
keyring=/usr/share/keyrings/ubuntu-archive-keyring.gpg
keyring_sha256=80a36b0a6de2f69f49d2df75ef473ccde121e9e190b9ea01d20a4f63778d5c31
# As in the Firecracker CI base, /tmp and /var/lib/systemd are tmpfs mounts;
# Ubuntu 26.04's systemd mounts /tmp as tmpfs by itself.
# The Firecracker CI base installed systemd, udev, iproute2, kmod and Python;
# the desktop build adds every desktop package. No SSH server and no test tools.
# Ubuntu 26.04 moved pivot_root to /usr/bin in util-linux-extra; guest/desktop/overlay_init.py
# calls /usr/sbin/pivot_root, so the base links that name.
packages=systemd-sysv,udev,dbus,iproute2,kmod,python3,ca-certificates,iputils-ping,procps,less,tzdata,e2fsprogs,util-linux,util-linux-extra
test "$(id -u)" = 0
if [[ -e "$build_root" ]]; then
 echo 'Fresh build directory required.' >&2
 exit 1
fi
printf '%s  %s\n' "$keyring_sha256" "$keyring" | sha256sum --check
mkdir -m 700 -p "$build_root"
mkdir -p "$artifact_root"
mirror="https://snapshot.ubuntu.com/ubuntu/$snapshot"
# SOURCE_DATE_EPOCH makes the file times and the package database repeatable.
SOURCE_DATE_EPOCH=$(date -u -d "${snapshot:0:8}" +%s) mmdebstrap --variant=minbase --mode=root \
 --keyring="$keyring" --components='main universe' --include="$packages" \
 --aptopt='Acquire::Check-Valid-Until "false"' \
 --customize-hook='chroot "$1" useradd --uid 1000 --user-group --create-home --shell /bin/bash --comment Ubuntu ubuntu' \
 --customize-hook='echo ubuntu-fc-uvm > "$1/etc/hostname"' \
 --customize-hook='printf "127.0.0.1\tlocalhost\n::1\tlocalhost ip6-localhost ip6-loopback\nff02::1\tip6-allnodes\nff02::2\tip6-allrouters\n" > "$1/etc/hosts"' \
 --customize-hook='printf "# UNCONFIGURED FSTAB FOR BASE SYSTEM\n" > "$1/etc/fstab"' \
 --customize-hook='printf "[Unit]\nDefaultDependencies=no\nConflicts=umount.target\nBefore=local-fs.target umount.target\nAfter=swap.target\n[Mount]\nWhat=tmpfs\nWhere=/var/lib/systemd\nType=tmpfs\nOptions=mode=1777,strictatime,nosuid,nodev,size=50%%%%,nr_inodes=10k\n[Install]\nWantedBy=local-fs.target\n" > "$1/etc/systemd/system/var-lib-systemd.mount"' \
 --customize-hook='chroot "$1" systemctl enable var-lib-systemd.mount' \
 --customize-hook='rm -f "$1/etc/apt/sources.list" "$1"/etc/apt/sources.list.d/*' \
 --customize-hook='printf "Types: deb\nURIs: https://archive.ubuntu.com/ubuntu\nSuites: resolute resolute-updates\nComponents: main universe restricted multiverse\nSigned-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n\nTypes: deb\nURIs: https://security.ubuntu.com/ubuntu\nSuites: resolute-security\nComponents: main universe restricted multiverse\nSigned-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n" > "$1/etc/apt/sources.list.d/ubuntu.sources"' \
 --customize-hook='chroot "$1" dpkg-query -W > "$1/../packages.txt"' \
 --customize-hook='rm -rf "$1"/var/lib/apt/lists/* "$1"/var/cache/apt/*.bin "$1"/var/log/*.log "$1"/var/log/apt/*' \
 --customize-hook=': > "$1/etc/machine-id"' \
 --customize-hook='ln -s ../bin/pivot_root "$1/usr/sbin/pivot_root"' \
 "$suite" "$build_root/root" \
 "deb $mirror $suite main universe" "deb $mirror $suite-updates main universe" "deb $mirror $suite-security main universe" \
 > "$build_root/mmdebstrap.log" 2>&1
test -x "$build_root/root/usr/sbin/pivot_root"
test -x "$build_root/root/sbin/init"
python_version=$(chroot "$build_root/root" python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
test "$python_version" = 3.14
rm -f "$artifact_root/ubuntu-26.04-base.squashfs"
mksquashfs "$build_root/root" "$artifact_root/ubuntu-26.04-base.squashfs" -noappend -processors 2 \
 -comp zstd -Xcompression-level 3 -all-time 0 -mkfs-time 0 > "$build_root/compress.log"
python3 - "$build_root" "$artifact_root" "$snapshot" "$keyring_sha256" "$python_version" "$(mmdebstrap --version)" <<'PY'
import hashlib,json,pathlib,sys
build,artifacts=map(pathlib.Path,sys.argv[1:3])
snapshot,keyring_sha256,python_version,tool=sys.argv[3:7]
def sha(path):
 with path.open('rb') as source: return hashlib.file_digest(source,'sha256').hexdigest()
packages={name.split(':',1)[0]:version for name,version in
          (line.split('\t',1) for line in (build/'packages.txt').read_text().splitlines())}
manifest={'root_sha256':sha(artifacts/'ubuntu-26.04-base.squashfs'),'base_series':'ubuntu-26.04',
 'suite':'resolute','snapshot':snapshot,'ubuntu_archive_keyring_sha256':keyring_sha256,'builder':tool,
 'builder_script_sha256':sha(pathlib.Path('scripts/build_guest_base_2604.sh')),
 'python':python_version,'packages_sha256':sha(build/'packages.txt'),
 'packages':{name:packages[name] for name in ('systemd','udev','python3','python3.14','libc6','dbus','util-linux') if name in packages}}
(artifacts/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
print(json.dumps(manifest,indent=2))
PY
