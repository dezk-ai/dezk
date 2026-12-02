#!/usr/bin/env bash

set -euo pipefail

FIRECRACKER_VERSION="1.17.0"
FIRECRACKER_ARCH="x86_64"
FIRECRACKER_ARCHIVE_SHA256="06094a1108ae9e82aa4c23a775aa92758f53f1175d422270d9d6162cb9ade558"
FIRECRACKER_RELEASE_URL="https://github.com/firecracker-microvm/firecracker/releases/download/v${FIRECRACKER_VERSION}"
FIRECRACKER_STAGE_DIR="$(mktemp -d)"

cleanup() {
    rm -rf "${FIRECRACKER_STAGE_DIR}"
}
trap cleanup EXIT

archive="${FIRECRACKER_STAGE_DIR}/firecracker.tgz"
release_dir="${FIRECRACKER_STAGE_DIR}/release"
archive_name="firecracker-v${FIRECRACKER_VERSION}-${FIRECRACKER_ARCH}.tgz"

curl -fL "${FIRECRACKER_RELEASE_URL}/${archive_name}" -o "${archive}"
printf '%s  %s\n' "${FIRECRACKER_ARCHIVE_SHA256}" "${archive}" | sha256sum -c -
mkdir -p "${release_dir}"
tar -xzf "${archive}" -C "${release_dir}" --strip-components=1
(
    cd "${release_dir}"
    sha256sum -c SHA256SUMS
)

sudo install -d -m 0755 \
    "/usr/local/lib/firecracker/v${FIRECRACKER_VERSION}" \
    "/usr/local/share/firecracker/v${FIRECRACKER_VERSION}"
sudo install -m 0755 \
    "${release_dir}/firecracker-v${FIRECRACKER_VERSION}-${FIRECRACKER_ARCH}" \
    "/usr/local/lib/firecracker/v${FIRECRACKER_VERSION}/firecracker"
sudo install -m 0755 \
    "${release_dir}/jailer-v${FIRECRACKER_VERSION}-${FIRECRACKER_ARCH}" \
    "/usr/local/lib/firecracker/v${FIRECRACKER_VERSION}/jailer"
sudo install -m 0644 \
    "${release_dir}/SHA256SUMS" \
    "/usr/local/share/firecracker/v${FIRECRACKER_VERSION}/SHA256SUMS"
sudo ln -sfn "/usr/local/lib/firecracker/v${FIRECRACKER_VERSION}/firecracker" \
    /usr/local/bin/firecracker
sudo ln -sfn "/usr/local/lib/firecracker/v${FIRECRACKER_VERSION}/jailer" \
    /usr/local/bin/jailer

firecracker --version
jailer --version
