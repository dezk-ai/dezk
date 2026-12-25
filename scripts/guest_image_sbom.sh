#!/usr/bin/env bash
set -euo pipefail
# Write the CycloneDX package list of a built desktop guest image.
# It reads only the image's package database, release files and manifest, never runs image code, and runs only the
# browser record of the tree's guest overlay. It needs root (unsquashfs of a root-owned artifact) and Docker
# for the pinned Trivy.
# Commit both outputs with the image's new ROOT_SHA; CI scans the committed list each night.
image="${1:?desktop.squashfs of the image that ROOT_SHA pins}"
output="${2:?output directory, normally guest/image-sbom}"
trivy=aquasec/trivy:0.76.1@sha256:790fd66d1697395d8693d1acaa1ea702406a20f109b6fc7bac8db623eca6c06c
test "$(id -u)" = 0
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
unsquashfs -q -n -d "$work/root" "$image" var/lib/dpkg/status etc/lsb-release usr/lib/os-release > /dev/null
test -s "$work/root/var/lib/dpkg/status" && test -s "$work/root/etc/lsb-release"
mkdir -p "$output"
docker run --rm --network host -v "$work/root:/image:ro" -v "$work:/out" "$trivy" -q rootfs \
 --format cyclonedx --output /out/desktop.cdx.json /image
python3 -I - "$work/desktop.cdx.json" "$output/desktop.cdx.json" <<'PY'
import json, sys
sbom = json.load(open(sys.argv[1]))
system = [item for item in sbom.get('components', []) if item.get('type') == 'operating-system']
if [(item.get('name'), item.get('version')) for item in system] != [('ubuntu', '26.04')]:
    raise SystemExit(f'Unexpected image system: {system}')
# Drop the run's serial number and time, and name its random references, so a list of the
# same image is the same file.
sbom.pop('serialNumber', None)
sbom.get('metadata', {}).pop('timestamp', None)
named = {}
for item in [sbom['metadata']['component'], *sbom.get('components', [])]:
    reference = item.get('bom-ref', '')
    if not reference.startswith('pkg:'):
        named[reference] = f"{item.get('type')}:{item.get('name')}"
text = json.dumps(sbom, indent=1, sort_keys=True)
for old, new in named.items():
    text = text.replace(json.dumps(old), json.dumps(new))
open(sys.argv[2], 'w').write(text + '\n')
PY
# The image's own manifest names its Ubuntu snapshot and its browser. The package list holds the Chromium of the open
# build, which dpkg installs. For an image without it, the browser guest overlay of the tree names its
# browser, which the package list does not hold.
manifest="$(dirname "$image")/manifest.json"
project="$(cd "$(dirname "$0")/.." && pwd)"
browser_record='{}'
if ! python3 -I -c 'import json, sys; sys.exit("chromium" not in json.load(open(sys.argv[1])))' "$manifest"; then
 browser_record=$(cd "$project" && python3 -I scripts/package_guest_overlays.py --repository "$project" sbom-record "$manifest")
fi
python3 -I -B - "$image" "$manifest" "$output/desktop.json" "$browser_record" "$project" <<'PY'
import hashlib, json, sys
sys.path.insert(0, sys.argv[5])
from scripts.derive_desktop_image import guest_files
with open(sys.argv[1], 'rb') as stream:
    root = hashlib.file_digest(stream, 'sha256').hexdigest()
manifest = json.load(open(sys.argv[2]))
if manifest['root_sha256'] != root:
    raise SystemExit('The manifest beside the image names another root.')
record = {'root_sha256': root, 'apt_snapshot': manifest['apt_snapshot']}
overlay = json.loads(sys.argv[4])
if 'chromium' not in manifest and not overlay:
    raise SystemExit('The image has neither the Chromium of the open build nor the browser of a guest overlay.')
record.update({'chromium_version': manifest['chromium']['version']} if 'chromium' in manifest else overlay)
# #1138: the kernel file keeps its historical name vmlinux-6.18.44; the manifest names a newer version.
if 'kernel_version' in manifest:
    record.update(kernel_version=manifest['kernel_version'], kernel_sha256=manifest['kernel_sha256'])
# scripts/check_guest_image_pins.py compares these files of the image with the tree.
record['guest_files'] = guest_files(manifest=manifest)
open(sys.argv[3], 'w').write(json.dumps(record, indent=1, sort_keys=True) + '\n')
PY
