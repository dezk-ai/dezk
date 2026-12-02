"""Bounded, untrusted diagnostics for the guest package transaction state."""

import fcntl
import os
from pathlib import Path
import stat


SCHEMA = 1
STATES = frozenset({"idle", "active", "needs-repair", "unknown"})
LOCK_STATES = frozenset({"clear", "held", "unknown"})
DEFAULT_LOCKS = (
    Path("/var/lib/dpkg/lock-frontend"),
    Path("/var/lib/dpkg/lock"),
    Path("/var/lib/apt/lists/lock"),
    Path("/var/cache/apt/archives/lock"),
)
MAX_UPDATE_ENTRIES = 128


def _lock_state(paths):
    unknown = False
    held = False
    for path in paths:
        descriptor = None
        try:
            descriptor = os.open(
                path, os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
            )
            details = os.fstat(descriptor)
            if not stat.S_ISREG(details.st_mode):
                unknown = True
                continue
            try:
                fcntl.lockf(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                held = True
            except OSError:
                unknown = True
        except FileNotFoundError:
            continue
        except OSError:
            unknown = True
        finally:
            if descriptor is not None:
                try:
                    fcntl.lockf(descriptor, fcntl.LOCK_UN)
                except OSError:
                    pass
                os.close(descriptor)
    if unknown:
        return "unknown"
    return "held" if held else "clear"


def _needs_repair(path):
    descriptor = None
    try:
        descriptor = os.open(
            path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
        )
        details = os.fstat(descriptor)
        if not stat.S_ISDIR(details.st_mode):
            return None
        count = 0
        with os.scandir(descriptor) as entries:
            for _entry in entries:
                count += 1
                if count > MAX_UPDATE_ENTRIES:
                    return None
        return count > 0
    except FileNotFoundError:
        return None
    except OSError:
        return None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _status(lock_paths=DEFAULT_LOCKS, updates_path=Path("/var/lib/dpkg/updates")):
    locks = _lock_state(tuple(Path(path) for path in lock_paths))
    repair = _needs_repair(Path(updates_path))
    if locks == "unknown" or repair is None:
        state = "unknown"
    elif locks == "held":
        state = "active"
    elif repair:
        state = "needs-repair"
    else:
        state = "idle"
    return {
        "schema": SCHEMA,
        "state": state,
        "locks": locks,
        "quiescent": state == "idle",
    }


def status(*, lock_paths=DEFAULT_LOCKS, updates_path=Path("/var/lib/dpkg/updates")):
    """Return only fixed-schema diagnostics; uncertainty always denies quiescence."""
    result = _status(lock_paths, updates_path)
    if (set(result) != {"schema", "state", "locks", "quiescent"}
            or result["state"] not in STATES or result["locks"] not in LOCK_STATES
            or type(result["quiescent"]) is not bool):
        return {"schema": SCHEMA, "state": "unknown", "locks": "unknown", "quiescent": False}
    return result


if __name__ == "__main__":
    import json
    print(json.dumps(status(), sort_keys=True))
