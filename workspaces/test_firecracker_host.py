"""Application failure injection only; no microVM or OS qualification."""

import os
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from .firecracker import GUEST_LOGIN_MARKERS, JailerBackend, ProviderDenied
from .firecracker_host import DENIAL, cgroup_launch_profile, moved_vcpus_fail


class HostControllerReadinessTests(SimpleTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.controllers = self.root / "cgroup.controllers"
        self.enabled = self.root / "cgroup.subtree_control"
        self.controllers.write_text("cpuset cpu io memory pids\n")
        self.enabled.write_text("cpu memory pids\n")
        device = self.root.stat().st_dev
        self.device = f"{os.major(device)}:{os.minor(device)}"
        self.mount = (f"17 1 {self.device} / {self.root} rw,relatime - "
                      "cgroup2 cgroup rw\n")

    def measure(self, raw=None):
        return cgroup_launch_profile(self.root, mountinfo=self.mount if raw is None else raw)


    def test_every_launch_rechecks_controller_changes(self):
        backend = JailerBackend.__new__(JailerBackend)
        backend.host_cgroup_profile = self.measure
        backend.jail = Mock(return_value=self.root / "future-jail")
        backend.cgroup = Mock(return_value=self.root / "future-group")
        backend.retired_jail_generation = Mock(return_value=0)
        with patch.object(Path, "mkdir", side_effect=RuntimeError("launch path reached")):
            with self.assertRaisesRegex(RuntimeError, "launch path reached"):
                backend.start({"generation": 1})
        self.enabled.write_text("memory pids\n")
        with patch.object(Path, "mkdir") as prepare:
            with self.assertRaises(ProviderDenied):
                backend.start({"generation": 1})
        prepare.assert_not_called()
        # A failed start keeps its console for an operator after the jail goes: root-only, the newest
        # five, and the journal names only the kept file, never the guest's output.
        backend.root = self.root
        backend.jail = Mock(return_value=self.root / "jail" / "root")
        (self.root / "jail").mkdir()
        (self.root / "jail/console.log").write_bytes(b"booting\n")
        backend.processes = {}
        state = {"owner": {"workspace": "w1"}, "generation": 7}
        for _ in range(6):
            with self.assertLogs("workspaces.firecracker") as logs, \
                    self.assertRaisesRegex(ProviderDenied, "readiness timed out") as timed_out:
                backend.wait_console(state, "login:", timeout=0)
            self.assertEqual(timed_out.exception.diagnostic, {"code": "computer-start-timeout", "stage": "host"})
        backend.processes[backend.jail_id(state)] = Mock(poll=Mock(return_value=1))
        with self.assertLogs("workspaces.firecracker"), \
                self.assertRaisesRegex(ProviderDenied, "Diagnostic guest exited") as exited:
            backend.wait_console(state, "login:", timeout=1)
        self.assertEqual(exited.exception.diagnostic, {"code": "computer-not-started", "stage": "host"})
        backend.processes.clear()
        kept = sorted((self.root / "failed-consoles").glob("w1-7-*.log"))
        self.assertEqual(len(kept), 5)
        self.assertEqual(kept[-1].read_bytes(), b"booting\n")
        self.assertEqual(kept[-1].stat().st_mode & 0o777, 0o600)
        self.assertNotIn("booting", logs.output[0])
        # A console that lost the login line still shows the autologin's prompt (2026-11-14).
        (self.root / "jail/console.log").write_text("Ubuntu 26.04.1 LWelcome to Ubuntu\nroot@ubuntu-fc-uvm:~# ")
        # The guest writes the console, so the host reads it in bounded parts and never whole.
        with patch("workspaces.firecracker.CONSOLE_PART", 16, create=True), \
                patch.object(Path, "read_text", side_effect=AssertionError("whole console read")), \
                patch.object(Path, "read_bytes", side_effect=AssertionError("whole console read")):
            backend.wait_console(state, GUEST_LOGIN_MARKERS, timeout=1)
            with self.assertLogs("workspaces.firecracker"), self.assertRaisesRegex(ProviderDenied, "readiness timed out"):
                backend.wait_console(state, "never", timeout=0)
        self.assertEqual(max((self.root / "failed-consoles").glob("w1-7-*.log"), key=lambda path: path.stat().st_mtime)
                         .read_bytes(), b"Ubuntu 26.04.1 LWelcome to Ubuntu\nroot@ubuntu-fc-uvm:~# ")
        # A slow start whose console keeps growing gets past the plain bound; a stalled
        # console still fails `timeout` after its last output, and a growing one at the ceiling.
        console = self.root / "jail/console.log"
        for lines, marker_at, outcome, ended in ((30, 25, None, (60, 130)), (30, 2, "readiness", (60, 70)),
                                                (400, 399, "readiness", (175, 180))):
            clock = [0.0]
            console.write_text("")

            def tick(_seconds, lines=lines, marker_at=marker_at, _clock=clock):
                _clock[0] += 5.0
                step = int(_clock[0] // 5)
                if step <= (lines if marker_at > 2 else 1):
                    console.write_text(console.read_text() + f"line {step}\n"
                                       + ("login:\n" if step == marker_at else ""))
            with self.subTest(lines=lines, marker_at=marker_at), \
                    patch("workspaces.firecracker.time.monotonic", side_effect=lambda *, _clock=clock: _clock[0]), \
                    patch("workspaces.firecracker.time.sleep", side_effect=tick), \
                    self.assertLogs("workspaces.firecracker", level="WARNING") if outcome else nullcontext():
                if outcome is None:
                    backend.wait_console(state, "login:", timeout=60, ceiling=180)
                else:
                    with self.assertRaisesRegex(ProviderDenied, outcome):
                        backend.wait_console(state, "login:", timeout=60, ceiling=180)
                self.assertTrue(ended[0] < clock[0] <= ended[1], clock[0])
        # The login terminal can reset the console inside a marker (load test, 2026-12-31): the service is asked.
        console.write_text("start.sh[1272]: DESKTOP_RELAY_REA\x1b[!p\x1b]104\x1b[0m\nroot@ubuntu-fc-uvm:~# ")
        clock, answers = [0.0], [False, True]

        def ask():
            answers.append(clock[0])
            return answers.pop(0)
        with patch("workspaces.firecracker.time.monotonic", side_effect=lambda: clock[0]), \
                patch("workspaces.firecracker.time.sleep", side_effect=lambda _seconds: clock.__setitem__(0, clock[0] + 0.5)), \
                self.assertLogs("workspaces.firecracker", level="WARNING") as logs:
            backend.wait_console(state, "DESKTOP_RELAY_READY", timeout=35, probe=ask)
        self.assertEqual((answers, clock[0]), ([5.0, 6.0], 6.0))
        self.assertIn("lost a ready marker", logs.output[0])

    def test_wrong_read_only_partial_or_conflicting_mount_is_denied(self):
        for raw in (
                self.mount.replace("cgroup2 cgroup", "tmpfs tmpfs"),
                self.mount.replace("rw,relatime", "ro,relatime"),
                self.mount.replace("cgroup rw", "cgroup ro"),
                self.mount.replace(f"{self.device} /", "99:99 /"),
                self.mount.replace(" / ", " /delegated "),
                self.mount + self.mount.replace("17 1", "18 1"),
                "not mount info"):
            with self.subTest(raw=raw), self.assertRaisesRegex(ProviderDenied, DENIAL):
                self.measure(raw)

    def test_missing_malformed_duplicate_or_excess_controllers_are_denied(self):
        for contents in ("memory pids", "cpu cpu memory pids", "cpu memory pids +io",
                         "cpu memory pids \u2603", "cpu memory pids " + "x" * 4096):
            self.controllers.write_text(contents)
            with self.subTest(contents=contents[:60]), self.assertRaises(ProviderDenied):
                self.measure()
        self.controllers.unlink()
        with self.assertRaises(ProviderDenied):
            self.measure()

    def test_control_file_symlink_and_root_symlink_are_denied(self):
        self.enabled.unlink()
        self.enabled.symlink_to(self.controllers)
        with self.assertRaises(ProviderDenied):
            self.measure()
        with TemporaryDirectory() as outer:
            link = Path(outer) / "link"
            link.symlink_to(self.root, target_is_directory=True)
            with self.assertRaises(ProviderDenied):
                cgroup_launch_profile(link, mountinfo=self.mount)

    def test_existing_parent_requires_available_controllers_and_real_controls(self):
        parent = self.root / "agent-platform-m1"
        parent.mkdir()
        (parent / "cgroup.controllers").write_text("cpu memory pids")
        (parent / "cgroup.subtree_control").write_text("")
        self.measure()
        (parent / "cgroup.controllers").write_text("memory pids")
        with self.assertRaises(ProviderDenied):
            self.measure()
        (parent / "cgroup.controllers").write_text("cpu memory pids")
        (parent / "cgroup.subtree_control").unlink()
        with self.assertRaises(ProviderDenied):
            self.measure()
        # A virtual Amazon EC2 server: a virtual processor that moves can end its computer, so each new one
        # gets the processor with the fewest, also counting the computers that run already.
        proc, cpuinfo, vendor = self.root / "proc", self.root / "cpuinfo", self.root / "sys_vendor"
        held = {}
        for group, threads in (("old", {11: "fc_vcpu 0", 12: "fc_vcpu 1", 13: "firecracker"}),
                               ("new", {21: "firecracker", 22: "fc_vcpu 0", 23: "fc_vcpu 1", 24: "fc_vcpu 2"})):
            (parent / group).mkdir()
            (parent / group / "cgroup.threads").write_text("".join(f"{thread}\n" for thread in threads))
            for thread, name in threads.items():
                (proc / str(thread)).mkdir(parents=True)
                (proc / str(thread) / "comm").write_text(name + "\n")
                held[thread] = {0, 1, 2}
        held.update({11: {0}, 12: {1}})
        backend, process = JailerBackend.__new__(JailerBackend), Mock(poll=Mock(return_value=None))
        from .firecracker_host import keep_vcpus_in_place
        with patch("os.sched_getaffinity", side_effect=lambda thread: held.get(thread, {0, 1, 2})), \
                patch("os.sched_setaffinity", side_effect=held.__setitem__), \
                patch("workspaces.firecracker_host.keep_vcpus_in_place",
                      side_effect=lambda *args, **options: keep_vcpus_in_place(*args, proc=proc, **options)):
            for name, flags, expected in (("Dell Inc.", "vmx hypervisor", False), ("Amazon EC2", "vmx", False),
                                          ("Amazon EC2", "vmx hypervisor", True)):
                vendor.write_text(name + "\n")
                cpuinfo.write_text(f"processor : 0\nflags : fpu {flags}\n")
                self.assertIs(moved_vcpus_fail(vendor, cpuinfo), expected)
                with patch("workspaces.firecracker_host.moved_vcpus_fail", return_value=expected):
                    backend.place_vcpus(parent / "new", 3, process)
                self.assertEqual(held[22] != {0, 1, 2}, expected)
            self.assertEqual([held[thread] for thread in (11, 12, 13, 21, 22, 23, 24)],
                             [{0}, {1}, {0, 1, 2}, {0, 1, 2}, {2}, {0}, {1}])
            # A computer that ended, or a refused placement, does not stop the start.
            process.poll.return_value = 1
            with patch("workspaces.firecracker_host.moved_vcpus_fail", return_value=True):
                backend.place_vcpus(parent / "gone", 3, process)
                process.poll.return_value = None
                with patch("os.sched_setaffinity", side_effect=PermissionError), \
                        self.assertLogs("workspaces.firecracker_host", level="WARNING") as logs:
                    backend.place_vcpus(parent / "new", 3, process)
        self.assertIn("not kept in place: PermissionError", logs.output[0])
