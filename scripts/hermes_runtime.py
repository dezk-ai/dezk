#!/usr/bin/env python3
"""Prepare and install the pinned Hermes runtime without network access at install time."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile


# One pinned Hermes runtime for the guest base series (ADR 0231). The base series of a
# metadata directory is its `offline-inputs.json` target; the pin then fixes the
# commit, tree, source archive, metadata digests and private patches. Ubuntu
# 26.04 runs Hermes 0.22.5 on CPython 3.14. The Ubuntu 24.04 pin
# (Hermes 0.21.5) was removed in an internal issue; a 24.04 computer goes to 26.04 through
# Repair system, which needs no 24.04 runtime.
PINS = {
    "ubuntu-26.04": {
        "commit": "bf0203a794a07aac3ff764972ab9087baa4e4f4e",
        "tree": "79cfdac56f6c46036c319172fd39678fb8f0c472",
        "version": "0.22.5",
        "source_archive": "hermes-agent-bf0203a7.tar.gz",
        "source_sha256": "67f6846ce1cbfbdb8982c0ddf6ea51980712dc645a178e2a1e917aa78abec332",
        "metadata_sha256": {
            "offline-inputs.json": "0bc3530c4f68c4d1b972bde4a820ef2f170203b71f1b5a826a96bf94bafa11b5",
            "requirements.txt": "1a7d11dbc4ff107ce440f500a4563fd92e46d044dc6ee9781ff6923679dc2f7b",
            "wheel-manifest.json": "d109adfaafdb78eb9772de5bf4506841f31c838dccf241d225d8bbea1e830174",
            "licenses.json": "98cc06005694621a0fb71d16b9c1dd68ec0c27e5c7b4dc9b9c8017c984ef1f10",
        },
        # 0.22.5 carries the git filter hardening itself, so no patch remains.
        "patches": (),
        "target": {"architecture": "x86_64", "os": "ubuntu-26.04", "python": "CPython 3.14",
                   "wheel_bytes": 57873224, "wheel_count": 92},
        "python_tag": "cp314",
    },
}
RUNTIME_ROOT = Path(__file__).resolve().parents[1] / "guest/hermes"
METADATA_ROOTS = {"ubuntu-26.04": RUNTIME_ROOT / "runtime-0.22.5"}


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def pin_for(metadata_root):
    """The pin a metadata directory names by its target base series, before any digest check."""
    try:
        series = json.loads((Path(metadata_root) / "offline-inputs.json").read_text())["target"]["os"]
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("Pinned Hermes input metadata is invalid.") from None
    if series not in PINS:
        raise ValueError("Pinned Hermes target is invalid.")
    return PINS[series]


def load_metadata(metadata_root):
    metadata_root = Path(metadata_root)
    pin = pin_for(metadata_root)
    for name, expected in pin["metadata_sha256"].items():
        path = metadata_root / name
        if not path.is_file() or sha256(path) != expected:
            raise ValueError(f"Pinned Hermes metadata failed verification: {name}")
    inputs = json.loads((metadata_root / "offline-inputs.json").read_text())
    wheel_manifest = json.loads((metadata_root / "wheel-manifest.json").read_text())
    licenses = json.loads((metadata_root / "licenses.json").read_text())
    if inputs.get("schema") != 1 or inputs.get("upstream", {}).get("commit") != pin["commit"]:
        raise ValueError("Pinned Hermes input metadata is invalid.")
    if inputs["upstream"].get("tree") != pin["tree"] or inputs["upstream"].get("license") != "MIT":
        raise ValueError("Pinned Hermes upstream identity is invalid.")
    if inputs.get("target") != pin["target"]:
        raise ValueError("Pinned Hermes target is invalid.")
    wheels = inputs.get("wheels")
    if not isinstance(wheels, list) or len(wheels) != pin["target"]["wheel_count"]:
        raise ValueError("Pinned Hermes wheel closure is invalid.")
    compact = [{key: wheel[key] for key in ("file", "sha256", "bytes")} for wheel in wheels]
    if wheel_manifest != {"python": pin["python_tag"], "platform": "linux-x86_64", "wheels": compact}:
        raise ValueError("Hermes wheel manifests disagree.")
    license_wheels = {item.get("wheel") for item in licenses.get("packages", [])}
    if licenses.get("schema") != 1 or license_wheels != {item["file"] for item in wheels}:
        raise ValueError("Hermes license inventory is incomplete.")
    if inputs["inputs"]["requirements"]["sha256"] != pin["metadata_sha256"]["requirements.txt"]:
        raise ValueError("Hermes requirements digest is inconsistent.")
    return inputs


def verify_wheels(wheelhouse, inputs):
    wheelhouse = Path(wheelhouse)
    expected = {item["file"]: item for item in inputs["wheels"]}
    found = {path.name for path in wheelhouse.iterdir() if path.is_file()}
    if found != set(expected):
        missing = sorted(set(expected) - found)
        extra = sorted(found - set(expected))
        raise ValueError(f"Hermes wheel closure mismatch; missing={missing}, extra={extra}")
    for name, item in expected.items():
        path = wheelhouse / name
        if path.stat().st_size != item["bytes"] or sha256(path) != item["sha256"]:
            raise ValueError(f"Hermes wheel failed verification: {name}")


def require_empty(path):
    path = Path(path)
    if path.exists() and any(path.iterdir()):
        raise ValueError("Hermes staging directory must be empty.")
    path.mkdir(parents=True, exist_ok=True)


def prepare(source, wheelhouse, output, metadata_root):
    source, output, metadata_root = map(Path, (source, output, metadata_root))
    inputs = load_metadata(metadata_root)
    pin = pin_for(metadata_root)
    head = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD"], text=True).strip()
    tree = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD^{tree}"], text=True).strip()
    dirty = subprocess.check_output(
        ["git", "-C", source, "status", "--porcelain", "--untracked-files=no"], text=True
    )
    if head != pin["commit"] or tree != pin["tree"] or dirty:
        raise ValueError("Hermes source checkout is not the pinned clean revision.")
    # Every private internal the guest adapter uses must still exist at this
    # revision (guest/hermes/seams.py); a rename fails here, before any image.
    try:
        from check_hermes_seams import check_source
    except ImportError:
        from scripts.check_hermes_seams import check_source
    problems = check_source(source)
    if problems:
        raise ValueError("Hermes seams changed at the pinned revision: " + "; ".join(problems))
    verify_wheels(wheelhouse, inputs)
    require_empty(output)
    archive = output / pin["source_archive"]
    with tempfile.TemporaryFile() as tar_output:
        subprocess.run(
            ["git", "-C", source, "archive", "--format=tar", "--prefix=hermes-agent/", pin["commit"]],
            stdout=tar_output, check=True,
        )
        tar_output.seek(0)
        with archive.open("wb") as compressed:
            subprocess.run(["gzip", "-9n"], stdin=tar_output, stdout=compressed, check=True)
    if sha256(archive) != pin["source_sha256"]:
        raise ValueError("Reproduced Hermes source archive has the wrong digest.")
    shutil.copytree(wheelhouse, output / "wheelhouse")
    for name in pin["metadata_sha256"]:
        shutil.copyfile(metadata_root / name, output / name)


def safe_wheel_members(archive):
    for member in archive.infolist():
        path = PurePosixPath(member.filename)
        mode = member.external_attr >> 16
        file_type = stat.S_IFMT(mode)
        if path.is_absolute() or ".." in path.parts or "\\" in member.filename:
            raise ValueError("Wheel contains an unsafe path.")
        if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise ValueError("Wheel contains a non-regular entry.")
        yield member


def install(input_root, target_root, metadata_root):
    input_root, target_root, metadata_root = map(Path, (input_root, target_root, metadata_root))
    inputs = load_metadata(metadata_root)
    pin = pin_for(metadata_root)
    archive = input_root / pin["source_archive"]
    if not archive.is_file() or sha256(archive) != pin["source_sha256"]:
        raise ValueError("Pinned Hermes source archive failed verification.")
    verify_wheels(input_root / "wheelhouse", inputs)
    source_target = target_root / "opt/hermes-agent"
    runtime_target = target_root / "opt/hermes-runtime"
    for target in (source_target, runtime_target):
        if target.exists():
            shutil.rmtree(target)
    source_target.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as source_tar:
        roots = {PurePosixPath(member.name).parts[0] for member in source_tar.getmembers()}
        if roots != {"hermes-agent"}:
            raise ValueError("Hermes source archive has an unexpected root.")
        source_tar.extractall(source_target.parent, filter="data")
    if sha256(source_target / "uv.lock") != inputs["inputs"]["uv_lock"]["sha256"]:
        raise ValueError("Installed Hermes lock file failed verification.")
    if sha256(source_target / "LICENSE") != inputs["inputs"]["upstream_license"]["sha256"]:
        raise ValueError("Installed Hermes license failed verification.")
    for name in pin["patches"]:
        # load_metadata verified each patch digest; a patch that does not apply fails the install.
        result = subprocess.run(["git", "apply", "-p1", str(metadata_root / name)], cwd=source_target,
                                capture_output=True, text=True)
        if result.returncode != 0:
            raise ValueError(f"Hermes patch did not apply: {name}")
    # The guest never runs the upstream tests or builds the documentation site.
    for unused in ("tests", "website"):
        shutil.rmtree(source_target / unused, ignore_errors=True)
    site_packages = runtime_target / "site-packages"
    site_packages.mkdir(parents=True)
    for item in inputs["wheels"]:
        with zipfile.ZipFile(input_root / "wheelhouse" / item["file"]) as wheel:
            wheel.extractall(site_packages, members=safe_wheel_members(wheel))
    shutil.copyfile(metadata_root / "licenses.json", runtime_target / "licenses.json")
    installed = {
        "schema": 1,
        "upstream": inputs["upstream"],
        "target": inputs["target"],
        "source_archive_sha256": pin["source_sha256"],
        "patches": list(pin["patches"]),
        "metadata_sha256": pin["metadata_sha256"],
        "wheels": [{key: item[key] for key in ("file", "sha256", "bytes")} for item in inputs["wheels"]],
    }
    (runtime_target / "manifest.json").write_text(json.dumps(installed, sort_keys=True, indent=2) + "\n")
    for root, directories, files in os.walk(source_target):
        os.chmod(root, 0o755)
        for name in directories:
            os.chmod(Path(root) / name, 0o755)
        for name in files:
            os.chmod(Path(root) / name, 0o644)


def parser():
    result = argparse.ArgumentParser()
    result.add_argument(
        "--metadata-root", type=Path,
        default=METADATA_ROOTS["ubuntu-26.04"],
    )
    commands = result.add_subparsers(dest="command", required=True)
    prepare_parser = commands.add_parser("prepare")
    prepare_parser.add_argument("source", type=Path)
    prepare_parser.add_argument("wheelhouse", type=Path)
    prepare_parser.add_argument("output", type=Path)
    install_parser = commands.add_parser("install")
    install_parser.add_argument("input_root", type=Path)
    install_parser.add_argument("target_root", type=Path, nargs="?", default=Path("/"))
    return result


def main():
    args = parser().parse_args()
    if args.command == "prepare":
        prepare(args.source, args.wheelhouse, args.output, args.metadata_root)
    else:
        install(args.input_root, args.target_root, args.metadata_root)


if __name__ == "__main__":
    main()
