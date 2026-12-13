#!/usr/bin/env python3
"""Persist the small set of restorable desktop applications on the workspace disk."""

import json
import os
from pathlib import Path
import sys
import time


RESTORABLE = {"files", "terminal"}


def state_path():
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "agent-platform/desktop.json"


def load():
    try:
        raw = state_path().read_bytes()
        if len(raw) > 4096:
            return []
        value = json.loads(raw)
        applications = value.get("applications")
        if (set(value) != {"schema", "applications"} or value["schema"] != 1
                or not isinstance(applications, list)
                or any(item not in RESTORABLE for item in applications)
                or len(set(applications)) != len(applications)):
            return []
        return applications
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def process_applications(proc=Path("/proc"), uid=None):
    uid = os.getuid() if uid is None else uid
    applications = set()
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            status = (entry / "status").read_text(errors="replace")
            real_uid = next(line.split()[1] for line in status.splitlines() if line.startswith("Uid:"))
            if int(real_uid) != uid:
                continue
            command = (entry / "cmdline").read_bytes().split(b"\0")
            executable = Path(os.fsdecode(command[0])).name if command and command[0] else ""
            if executable == "pcmanfm":
                applications.add("files")
            elif executable == "xterm":
                applications.add("terminal")
        except (OSError, ValueError, StopIteration):
            continue
    return sorted(applications)


def save(applications):
    target = state_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".pending")
    with temporary.open("w") as output:
        json.dump({"schema": 1, "applications": applications}, output,
                  sort_keys=True, separators=(",", ":"))
        output.write("\n")
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, target)
    directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def watch():
    previous = load()
    time.sleep(1)
    while True:
        current = process_applications()
        if current != previous:
            save(current)
            previous = current
        time.sleep(0.5)


def main():
    if sys.argv[1:] == ["restore"]:
        print("\n".join(load()))
        return
    if sys.argv[1:] == ["watch"]:
        watch()
        return
    raise SystemExit("usage: session_state.py restore|watch")


if __name__ == "__main__":
    main()
