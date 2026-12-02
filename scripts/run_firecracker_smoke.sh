#!/usr/bin/env bash

set -euo pipefail

FIRECRACKER_CI_BUILD="20260902-a6146c8bb213-0"
FIRECRACKER_CI_BASE="https://s3.amazonaws.com/spec.ccfc.min/firecracker-ci/${FIRECRACKER_CI_BUILD}/x86_64"
KERNEL_NAME="vmlinux-6.18.44"
KERNEL_SHA256="d0fa6b694b32c9d12c5b1575180c888d9c83ff8955d21fe74debb4fe4832db22"
ROOTFS_NAME="ubuntu-24.04.squashfs"
ROOTFS_SHA256="b7f9ecb1298bfc6897d7af13f0689be1d623dee9644f86a1df4332744b4dd281"
SMOKE_ARTIFACT_DIR="${1:-.artifacts/firecracker-smoke}"

mkdir -p "${SMOKE_ARTIFACT_DIR}"
kernel_path="${SMOKE_ARTIFACT_DIR}/${KERNEL_NAME}"
rootfs_path="${SMOKE_ARTIFACT_DIR}/${ROOTFS_NAME}"
config_path="${SMOKE_ARTIFACT_DIR}/config.json"
console_path="${SMOKE_ARTIFACT_DIR}/console.log"

download_if_missing() {
    local name="$1"
    local path="$2"
    if [[ ! -f "${path}" ]]; then
        curl -fL "${FIRECRACKER_CI_BASE}/${name}" -o "${path}"
    fi
}

verify_sha256() {
    local expected="$1"
    local path="$2"
    local actual
    actual="$(sha256sum "${path}" | cut -d ' ' -f 1)"
    if [[ "${actual}" != "${expected}" ]]; then
        printf 'checksum mismatch for %s\n' "${path}" >&2
        return 1
    fi
}

download_if_missing "${KERNEL_NAME}" "${kernel_path}"
download_if_missing "${ROOTFS_NAME}" "${rootfs_path}"
verify_sha256 "${KERNEL_SHA256}" "${kernel_path}"
verify_sha256 "${ROOTFS_SHA256}" "${rootfs_path}"

cat >"${config_path}" <<EOF
{
  "boot-source": {
    "kernel_image_path": "${kernel_path}",
    "boot_args": "console=ttyS0 reboot=k panic=1 pci=off root=/dev/vda ro rootfstype=squashfs"
  },
  "drives": [
    {
      "drive_id": "rootfs",
      "path_on_host": "${rootfs_path}",
      "is_root_device": true,
      "is_read_only": true
    }
  ],
  "machine-config": {
    "vcpu_count": 1,
    "mem_size_mib": 256,
    "smt": false
  }
}
EOF

set +e
timeout --signal=TERM 15s firecracker --no-api --config-file "${config_path}" \
    >"${console_path}" 2>&1
firecracker_status=$?
set -e

if [[ "${firecracker_status}" -ne 124 ]]; then
    cat "${console_path}" >&2
    printf 'unexpected Firecracker exit status: %s\n' "${firecracker_status}" >&2
    exit 1
fi

grep -Fq "Successfully started microvm" "${console_path}"
grep -Fq "Welcome to Ubuntu 24.04.4 LTS" "${console_path}"
grep -Fq "ubuntu-fc-uvm login: root (automatic login)" "${console_path}"

printf 'firecracker_smoke=true\n'
printf 'firecracker_version=1.17.0\n'
printf 'guest_kernel=6.18.44\n'
printf 'guest_image=ubuntu-24.04.squashfs\n'
printf 'network_device=false\n'
printf 'jailer=false\n'
printf 'console_log=%s\n' "${console_path}"
