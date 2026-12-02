"""Application tests for generation-bound closed egress service ownership."""
import os
from pathlib import Path
import threading
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from .firecracker import ProviderDenied
from testing.hostname_state_test_support import SelectedHostnameStores
from .address_egress import AddressEgressAuditStore
from .hostname_egress_runtime import generation_context
from .hostname_egress_world import (
    GenerationEgressServices,
    _read,
    _write,
    remove_stale_health,
    unix_address,
)
from .hostname_egress_runtime import component_receipt


class Process:
    def wait(self, timeout):
        if timeout != 0.5:
            raise AssertionError("Unexpected child reap timeout.")
        return 0


class GenerationEgressServicesTests(SelectedHostnameStores, TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.root.chmod(0o700)
        self.context = generation_context({
            "owner": {name: str(uuid4()) for name in ("tenant", "subject", "workspace")},
            "generation": 3,
        }, "defaults-plus-team")
        parent_pid = os.getpid()
        self.parent = {"pid": parent_pid, "start": "10", "network_namespace": 1}
        self.child = {"pid": parent_pid + 1, "start": "20", "network_namespace": 2}
        self.live = {parent_pid: self.parent}
        self.commands = []

        def identity(pid):
            return self.live.get(pid)

        self.forked_on = []

        def popen(arguments, **kwargs):
            self.commands.append((arguments, kwargs))
            self.forked_on.append(threading.current_thread())
            config = Path(arguments[-1])
            value = _read(config)
            self.live[self.child["pid"]] = self.child
            _write(config.with_suffix(".pid"), {
                "context_digest": value["context"]["context_digest"],
                "process": self.child,
            })
            return Process()

        def terminate(current):
            if current != self.child:
                raise AssertionError("Wrong process terminated.")
            self.live.pop(self.child["pid"])

        def health(context, current, _path):
            nonce = "a" * 32
            return {**component_receipt(context, "services-ready"), "nonce": nonce}, nonce

        self.records_parent = self.selected_factory()
        self.services = GenerationEgressServices(
            self.root,
            records_parent=self.records_parent,
            identity=identity,
            popen=popen,
            terminate=terminate,
            health=health,
        )

    def test_start_ready_stop_and_absence_bind_one_generation(self):
        self.assertEqual(self.services.start(self.context)["state"], "services-started")
        arguments, options = self.commands[0]
        self.assertEqual(arguments[-1], str(self.services._paths(self.context)[0]))
        self.assertNotIn("netns", arguments)
        self.assertTrue(options["start_new_session"])
        # The service's stderr is its private log beside the configuration (2026-10-03).
        import stat as _stat
        self.assertIsInstance(options["stderr"], int)
        log = self.services._paths(self.context)[0].with_suffix(".log")
        self.assertEqual(_stat.S_IMODE(log.stat().st_mode), 0o600)
        original_health=self.services.health
        clock=[0.0]
        self.services.clock=lambda:clock[0]
        # This child started at the real clock above; bind the next launch to
        # this test clock so slow protected-store checks have a real deadline.
        self.services.stop(self.context)
        self.services.start(self.context)
        def cold_health(*args):
            if clock[0] < 3:
                clock[0]=3
                raise OSError('Protected PostgreSQL stores are still opening')
            return original_health(*args)
        self.services.health=cold_health
        with patch('workspaces.hostname_egress_world.time.sleep'):
            self.assertEqual(self.services.ready(self.context)["state"], "services-ready")
        # Once ready, the ordinary two-second health limit still applies.
        def pending(*args):raise OSError('No authenticated health receipt')
        self.services.health=pending
        def advance(_seconds):clock[0]+=1
        with patch('workspaces.hostname_egress_world.time.sleep',side_effect=advance):
            with self.assertRaises(ProviderDenied):self.services.ready(self.context)
        self.assertEqual(clock[0],5)
        # A new cold child cannot wait forever or extend an explicit caller limit.
        for caller_deadline,expected in ((None,20),(6,6)):
            self.services.stop(self.context)
            self.services.start(self.context)
            with patch('workspaces.hostname_egress_world.time.sleep',side_effect=advance):
                with self.assertRaises(ProviderDenied):
                    self.services.ready(self.context,deadline=caller_deadline)
            self.assertGreaterEqual(clock[0],expected)
            if caller_deadline is None:clock[0]=5
        self.services.health=original_health
        # PR_SET_PDEATHSIG follows the forking thread. A start from a thread that ends (a turn's own
        # thread, ADR 0300) still forks on the one lasting spawn thread, which outlives that caller.
        self.services.stop(self.context)
        caller = threading.Thread(target=self.services.start, args=(self.context,))
        caller.start()
        caller.join()
        self.assertEqual(len(set(self.forked_on)), 1)
        self.assertIsNot(self.forked_on[-1], caller)
        self.assertTrue(self.forked_on[-1].is_alive())
        self.assertEqual(self.services.stop(self.context)["state"], "services-stopped")
        self.assertEqual(self.services.absent(self.context)["state"], "services-absent")

    def test_conflicting_context_and_live_duplicate_fail_closed(self):
        self.services.start(self.context)
        with self.assertRaisesRegex(ProviderDenied, "already running"):
            self.services.start(self.context)
        conflict = dict(self.context)
        conflict["mode"] = "allow-all"
        with self.assertRaisesRegex(ProviderDenied, "service context"):
            self.services.start(conflict)

    def test_dns_counts_are_read_from_the_generation_record(self):
        self.assertIsNone(self.services.dns_counts(self.context))
        record = self.services._paths(self.context)[1].with_suffix(".dns")
        counts = {"context_digest": self.context["context_digest"], "pending": False,
                  "dns": {"questions": 2, "answered": 1, "denied": 1}}
        _write(record, counts)
        self.assertEqual(self.services.dns_counts(self.context), counts)
        _write(record, {**counts, "context_digest": "0" * 64})
        with self.assertRaisesRegex(ProviderDenied, "DNS counts"):
            self.services.dns_counts(self.context)

    def test_stop_finalizes_address_attempt_after_process_absence(self):
        state_root = self.root / "address-state"
        state_root.mkdir(mode=0o700)
        audit_path = state_root / "address-connections.sqlite3"
        records = lambda: self.records_parent.generation_records(  # noqa: E731
            self.records_parent.current_enrollment(self.context), self.context, "address-audit")
        audit = AddressEgressAuditStore(audit_path, records=records())
        attempt = audit.reserve(self.context, {
            "schema": 1,
            "policy_digest": "a" * 64,
            "address": "203.0.113.8",
            "address_class": "public",
            "protocol": "tcp",
            "port": 443,
            "rule": None,
            "decision": "allow",
            "reason": "allowed",
        }, now=10)
        audit.close()
        services = GenerationEgressServices(
            self.root,
            records_parent=self.records_parent,
            identity=self.services.identity,
            popen=self.services.popen,
            terminate=self.services.terminate,
            health=self.services.health,
            address_configuration=lambda context: {
                "state_root": str(state_root),
            },
        )
        services.start(self.context)
        services.stop(self.context)
        audit = AddressEgressAuditStore(audit_path, records=records())
        self.addCleanup(audit.close)
        record = next(
            value for value in audit.records() if value["attempt"] == attempt)
        self.assertEqual(record["outcome"], "fenced")
        self.assertIsNone(record["bytes"])
        # A generation that never started, whose enrollment committed without its
        # acknowledgement, has no completed enrollment; its fence must still stop it.
        never = generation_context({"owner": self.context["owner"], "generation": 4}, "defaults-plus-team")
        def incomplete(context):
            raise ProviderDenied("Completed selected hostname enrollment required.")
        with patch.object(self.records_parent, "current_enrollment", incomplete):
            with patch.object(self.records_parent, "pending_enrollment", lambda context: True):
                self.assertEqual(services.stop(never)["state"], "services-stopped")
            # A completed enrollment still needs its address audit.
            with self.assertRaisesRegex(ProviderDenied, "Completed selected hostname enrollment"):
                services.stop(never)


    def test_missing_service_record_does_not_hide_a_live_process(self):
        services = GenerationEgressServices(
            self.root,
            records_parent=self.records_parent,
            identity=self.services.identity,
            process_exists=lambda script, config: True,
        )
        with self.assertRaisesRegex(ProviderDenied, "absence is unconfirmed"):
            services.stop(self.context)
        with self.assertRaisesRegex(ProviderDenied, "absence is unconfirmed"):
            services.absent(self.context)

    def test_missing_configuration_with_a_pid_record_stays_refused(self):
        services = GenerationEgressServices(
            self.root,
            records_parent=self.records_parent,
            identity=self.services.identity,
            process_exists=lambda script, config: False,
        )
        _config, record, _health = services._paths(self.context)
        _write(record, {
            "context_digest": self.context["context_digest"],
            "process": self.child,
        })
        self.live[self.child["pid"]] = self.child
        with self.assertRaisesRegex(ProviderDenied, "lost its configuration"):
            services.stop(self.context)

    def test_private_root_is_required(self):
        public = self.root / "public"
        public.mkdir(mode=0o755)
        with self.assertRaisesRegex(ProviderDenied, "Private hostname"):
            GenerationEgressServices(public, records_parent=self.records_parent)
        # Issue 461: no generation service starts without the selected PostgreSQL hostname state.
        with self.assertRaisesRegex(ProviderDenied, "Selected current hostname capability required"):
            GenerationEgressServices(self.root)
        # ADR 0230: a configured route proxy socket reaches every generation's configuration.
        for bad in ("", "relative.sock", "/" + "x" * 120, 5):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                GenerationEgressServices(self.root, connector_proxy=bad, records_parent=self.records_parent)
        proxied = GenerationEgressServices(self.root, identity=self.services.identity, records_parent=self.records_parent,
                                           connector_proxy="/run/connector/proxy.sock")
        written = proxied._configuration(self.context)[1]
        self.assertEqual(written["connector_proxy"], {"socket": "/run/connector/proxy.sock"})
        # The closed service accepts every key that the writer sends.
        from scripts.hostname_egress_closed_service import CONFIG_OPTIONAL, CONFIG_REQUIRED
        self.assertLessEqual(set(written), CONFIG_REQUIRED | CONFIG_OPTIONAL)
        plain = GenerationEgressServices(self.root, identity=self.services.identity, records_parent=self.records_parent)
        self.assertNotIn("connector_proxy", plain._configuration(self.context)[1])

    def test_only_a_stale_private_socket_is_removed(self):
        import socket
        # A long state root puts the socket past the 107-byte AF_UNIX limit.
        directory = self.root / ("s" * 60) / ("t" * 60)
        directory.mkdir(parents=True, mode=0o700)
        path = directory / f"{'0' * 32}.sock"
        self.assertGreater(len(str(path)), 107)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            with unix_address(path) as address:
                listener.bind(address)
            path.chmod(0o600)
            listener.listen(1)
            with self.assertRaisesRegex(ProviderDenied, "remains active"):
                remove_stale_health(path)
        except PermissionError:
            self.skipTest("Unix sockets are unavailable in this test sandbox.")
        finally:
            listener.close()
        remove_stale_health(path)
        self.assertFalse(path.exists())
        path.write_text("not a socket")
        path.chmod(0o600)
        with self.assertRaisesRegex(ProviderDenied, "health socket required"):
            remove_stale_health(path)


class PrivateWriteTests(TestCase):
    def test_a_failed_write_never_closes_a_reused_descriptor(self):
        """The file object already closed the temporary descriptor; another
        thread's file may hold that number by the time the failure is
        handled."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "record.json"
            neighbour = []

            def failing_replace(source, target):
                # The lowest free number is the one fdopen just closed.
                neighbour.append(os.open(os.devnull, os.O_RDONLY))
                raise OSError("replace failed")

            with patch("os.replace", failing_replace), self.assertRaises(OSError):
                _write(path, {"value": 1})
            try:
                os.fstat(neighbour[0])  # still open: not closed a second time
            finally:
                os.close(neighbour[0])
            self.assertEqual(list(Path(directory).iterdir()), [])
