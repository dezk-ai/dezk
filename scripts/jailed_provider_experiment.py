#!/usr/bin/env python3
"""Run the root-only, synthetic-data Firecracker provider experiment."""

import argparse
from functools import partial
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fixture_helpers import require_denial as _require_denial, shell_check  # noqa: F401
from workspaces.firecracker import JailerBackend, LocalWorkspaceStore, Owner, ProviderDenied


# Kept by name for the many fixtures that import them from here; a denial
# that does not arrive keeps this script's original message.
require_denial = partial(_require_denial, message="Foreign or stale request was accepted")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--artifacts", type=Path, default=Path(".artifacts/firecracker-smoke"))
    args = parser.parse_args()
    backend = JailerBackend(args.root, args.artifacts)
    store = LocalWorkspaceStore(args.root, backend)
    tenant = uuid4()
    owners = [Owner(tenant, uuid4(), uuid4()), Owner(tenant, uuid4(), uuid4()), Owner(uuid4(), uuid4(), uuid4())]
    evidence = []
    cleanup_errors = []
    try:
        for index, owner in enumerate(owners):
            state = store.provision(owner, uuid4())
            state = store.boot(owner, uuid4(), state["generation"])
            marker = f"disk-write-{uuid4()}"
            token = str(uuid4())
            shell_check(backend, state,
                        f"mkdir -p /run/data && mount /dev/vdb /run/data && "
                        f"test ! -e /run/data/owner && printf '%s' '{token}' > /run/data/owner && sync",
                        marker)
            pid = backend.processes[backend.jail_id(state)].pid
            status = Path(f"/proc/{pid}/status").read_text()
            assert f"Uid:\t{state['uid']}\t{state['uid']}" in status
            assert "Seccomp:\t2" in status
            assert os.readlink(f"/proc/{pid}/ns/net") != os.readlink("/proc/self/ns/net")
            assert (backend.cgroup(state) / "memory.max").read_text().strip() == "536870912"
            require_denial(lambda *, _index=index, _owner=owner, _state=state: store.boot(Owner(
                owners[(_index + 1) % 3].tenant, owners[(_index + 1) % 3].subject, _owner.workspace), uuid4(), _state["generation"]))
            # A new controller has no saved Popen/PID state. It must fence by generation.
            replacement_backend = JailerBackend(args.root, args.artifacts)
            replacement = LocalWorkspaceStore(args.root, replacement_backend)
            stopped = replacement.stop(owner, state["generation"])
            assert not backend.running(state)
            backend.processes[backend.jail_id(state)].wait(timeout=5)
            backend.processes[backend.jail_id(state)].stdin.close()
            second = store.boot(owner, uuid4(), stopped["generation"])
            require_denial(lambda *, _owner=owner, _state=state: store.stop(_owner, _state["generation"]))
            assert backend.running(second)
            marker = f"disk-read-{uuid4()}"
            shell_check(backend, second,
                        f"mkdir -p /run/data && mount /dev/vdb /run/data && "
                        f"test \"$(cat /run/data/owner)\" = '{token}' && umount /run/data", marker)
            store.stop(owner, second["generation"])
            evidence.append({"owner": owner.fields(), "uid": state["uid"],
                             "disk_persisted": True, "controller_restart_fenced": True,
                             "stale_stop_denied": True, "seccomp": True,
                             "private_host_network_namespace": True})
        # Tampering must deny before launch, even with a valid workspace locator.
        owner = owners[0]
        path = store._path(owner)
        original = path.read_bytes()
        try:
            record = json.loads(original)
            record["state"]["owner"]["subject"] = str(uuid4())
            path.write_text(json.dumps(record))
            require_denial(lambda: store.boot(owner, uuid4(), 4))
        finally:
            path.write_bytes(original)
        report = {"jailed_provider_smoke": True, "network_device": False,
                  "diagnostic_plaintext_storage": True, "dispatch_ready": False,
                  "workspace_qualification": False, "manifest_tamper_denied": True,
                  "workspaces": evidence, "host_evidence_root": str(args.root)}
        (args.root / "report.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report, indent=2))
    finally:
        for owner in owners:
            try:
                state = store.inspect(owner)
                if state["state"] in ("starting", "running", "stopping"):
                    store.stop(owner, state["generation"])
            except ProviderDenied:
                # Unprovisioned fixtures have no process to clean up.
                if store._path(owner).exists():
                    cleanup_errors.append(str(owner.workspace))
            except Exception as exc:
                cleanup_errors.append(f"{owner.workspace}: {exc}")
        if cleanup_errors:
            raise RuntimeError(f"Host cleanup needs attention: {cleanup_errors}")


if __name__ == "__main__":
    main()
