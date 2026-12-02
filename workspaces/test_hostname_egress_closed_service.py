"""Tests for the closed generation service's deny-only DNS behavior."""
import json
from pathlib import Path
import socket
import struct
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.hostname_egress_closed_service import (
    answer_tcp,
    install_mapping_rule,
    CountsRecord,
    question,
    refused_dns,
)


class ClosedHostnameEgressServiceTests(TestCase):

    def test_idle_streams_of_one_page_give_up_their_slots_and_the_bound_holds(self):
        """An ad-heavy page held all 64 slots with idle streams to about sixty
        hosts, and every other connection was closed until the tab closed."""
        import io
        from contextlib import redirect_stderr
        from scripts.hostname_egress_closed_service import StreamSlots
        now = [0.0]
        captured = io.StringIO()
        with redirect_stderr(captured):
            slots = StreamSlots(clock=lambda: now[0])
            ads = []
            for index in range(64):
                now[0] = index * 0.01
                ads.append(slots.acquire(f"198.18.0.{10 + index % 60}"))
                ads[-1].reclaimable = True  # in its relay, as relay_stream marks it
            ads[1].reclaimable = False  # still before its relay: never reclaimed
            # The global bound holds while the streams are recently active.
            now[0] = 1.0
            self.assertIsNone(slots.acquire("198.18.0.200"))
            # Five seconds idle: the stream idle longest gives its slot to the new connection.
            now[0] = 6.0
            ads[2].active()
            other = slots.acquire("198.18.0.200")
            self.assertIsNotNone(other)
            self.assertEqual([index for index, lease in enumerate(ads) if lease.reclaimed], [0])
            # While reclaimed streams end, at most 8 more streams relay.
            admitted = [slots.acquire("198.18.0.201") for _ in range(8)]
            self.assertEqual(sum(lease is not None for lease in admitted), 7)
            self.assertEqual(len(slots.leases), 72)
            self.assertEqual([index for index, lease in enumerate(ads) if lease.reclaimed],
                             [0, 3, 4, 5, 6, 7, 8, 9])
            # Reclaimed streams that end free their place.
            for lease in ads[:10]:
                if lease.reclaimed:
                    slots.release(lease)
            self.assertIsNotNone(slots.acquire("198.18.0.201"))
            now[0] = 61.0
            slots.flush()
        lines = captured.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], r"^\d\d:\d\d:\d\d stream bound 64 reached; 1 connections closed, "
                                   r"0 idle streams reclaimed; last to 198\.18\.0\.200; held: 198\.18\.0\.10 x2, ")
        self.assertRegex(lines[1], r"stream bound 64 reached; 1 connections closed, 9 idle streams reclaimed; "
                                   r"last to 198\.18\.0\.201; held: 198\.18\.0\.201 x8, ")

    def test_valid_request_receives_no_answers_and_refused_status(self):
        request = struct.pack("!HHHHHH", 37, 0x0100, 1, 0, 0, 0) + b"question"
        response = refused_dns(request)
        self.assertEqual(len(response), 12)
        self.assertEqual(struct.unpack("!H", response[:2])[0], 37)
        flags, questions, answers, authority, additional = struct.unpack(
            "!5H", response[2:])
        self.assertEqual(flags & 0xF, 5)
        self.assertTrue(flags & 0x8000)
        self.assertTrue(flags & 0x0100)
        self.assertEqual((questions, answers, authority, additional), (0, 0, 0, 0))

    def test_malformed_or_oversized_request_gets_no_response(self):
        self.assertIsNone(refused_dns(b"short"))
        self.assertIsNone(refused_dns(b"x" * 4097))

    def test_tcp_questions_are_read_exactly_and_answered_refused(self):
        request = struct.pack("!HHHHHH", 41, 0x0100, 1, 0, 0, 0) + b"question"
        server, client = socket.socketpair()
        with client:
            # The length prefix and the body arrive in separate segments.
            client.sendall(struct.pack("!H", len(request)))
            client.sendall(request[:5])
            client.sendall(request[5:])
            answer_tcp(server, None, None, wait=0.5)
            framed = client.recv(64)
        self.assertEqual(struct.unpack("!H", framed[:2])[0], 12)
        self.assertEqual(framed[2:4], request[:2])
        self.assertEqual(struct.unpack("!H", framed[4:6])[0] & 0xF, 5)
        self.assertEqual(server.fileno(), -1)

    def test_a_resetting_slow_or_oversized_tcp_client_is_its_own_failure(self):
        # Reset before the prefix: the client is gone and the service goes on.
        server, client = socket.socketpair()
        client.close()
        answer_tcp(server, None, None, wait=0.5)
        self.assertEqual(server.fileno(), -1)
        # Reset mid-frame: a length promised and never sent.
        server, client = socket.socketpair()
        client.sendall(struct.pack("!H", 40) + b"part")
        client.close()
        answer_tcp(server, None, None, wait=0.5)
        self.assertEqual(server.fileno(), -1)
        # Slow: the client holds the connection open past the wait.
        server, client = socket.socketpair()
        with client:
            client.sendall(b"\x00")
            answer_tcp(server, None, None, wait=0.05)
            self.assertEqual(server.fileno(), -1)
        # Oversized: the frame length is refused before any body is read.
        server, client = socket.socketpair()
        with client:
            client.sendall(struct.pack("!H", 4097) + b"x" * 64)
            answer_tcp(server, None, None, wait=0.05)
            self.assertEqual(server.fileno(), -1)
            client.settimeout(0.5)
            try:
                self.assertEqual(client.recv(64), b"")  # closed without an answer
            except ConnectionResetError:
                pass  # the unread body made the close a reset

    def test_a_broken_pipe_on_the_answer_stays_in_the_call(self):
        request = struct.pack("!HHHHHH", 42, 0x0100, 1, 0, 0, 0) + b"question"
        server, client = socket.socketpair()
        client.sendall(struct.pack("!H", len(request)) + request)
        client.close()
        answer_tcp(server, None, None, wait=0.5)
        self.assertEqual(server.fileno(), -1)

    def test_durable_mapping_installs_only_its_bounded_https_route(self):
        context = {"owner": {"workspace": "unused"}, "generation": 3}
        mapping = {"synthetic_ipv4": "198.18.0.7", "expires_at": 106}
        with patch(
                "scripts.hostname_egress_closed_service.browser_network.nft"
        ) as nft:
            install_mapping_rule(context, mapping, now=100)
        self.assertEqual(nft.call_args.args[0], context)
        self.assertEqual(
            nft.call_args.args[1],
            "add element inet browser sites { 198.18.0.7 . 443 timeout 6000ms }\n",
        )
        self.assertEqual(nft.call_args.kwargs, {"timeout": 1})

    def test_expired_mapping_installs_no_packet_authority(self):
        with patch(
                "scripts.hostname_egress_closed_service.browser_network.nft"
        ) as nft, self.assertRaisesRegex(ValueError, "already expired"):
            install_mapping_rule(
                {"owner": {"workspace": "unused"}, "generation": 3},
                {"synthetic_ipv4": "198.18.0.7", "expires_at": 100},
                now=100,
            )
        nft.assert_not_called()

    def test_question_records_counts_before_and_after_the_answer(self):
        class Authority:
            counts = {"questions": 1, "answered": 0}

        context = {"context_digest": "d" * 64}
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "generation.dns"
            seen = []

            def handle():
                seen.append(json.loads(path.read_text()))
                Authority.counts = {"questions": 1, "answered": 1}
                return b"answer"

            record = CountsRecord(path, context)
            self.assertEqual(question(record, Authority, handle), b"answer")
            record.flush(Authority)  # the service's next idle tick
            after = json.loads(path.read_text())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(seen, [{"context_digest": "d" * 64, "pending": True,
                                 "dns": {"questions": 1, "answered": 0}}])
        self.assertEqual(after, {"context_digest": "d" * 64, "pending": False,
                                 "dns": {"questions": 1, "answered": 1}})
        # An open tree registers no byte meters.
        from uuid import uuid4
        from scripts.hostname_egress_closed_service import meters
        from testing.edition_test_support import as_open_edition
        owner = {name: str(uuid4()) for name in ("tenant", "subject", "workspace")}
        with as_open_edition():
            self.assertEqual(meters(Path("/run/egress/generation.pid"),
                                    {"context_digest": "d" * 64, "owner": owner, "generation": 2}),
                             (None, None))

    def test_a_burst_of_questions_is_recorded_at_an_interval_and_on_flush(self):
        class Authority:
            counts = {"questions": 0}

        now = [0.0]
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "generation.dns"
            record = CountsRecord(path, {"context_digest": "d" * 64}, interval=1.0, clock=lambda: now[0])
            from scripts import hostname_egress_closed_service as service
            with patch.object(service, "write_counts", wraps=service.write_counts) as writes:
                for index in range(100):
                    now[0] = index * 0.001
                    Authority.counts = {"questions": index + 1}
                    question(record, Authority, lambda: b"answer")
                # One pending write for the burst, not two writes per question.
                self.assertEqual(writes.call_count, 1)
                self.assertTrue(json.loads(path.read_text())["pending"])
                now[0] = 1.5
                question(record, Authority, lambda: b"answer")
                self.assertEqual(writes.call_count, 2)  # the interval elapsed
                record.flush(Authority)
                self.assertEqual(writes.call_count, 2)  # nothing new to record
            self.assertEqual(json.loads(path.read_text()),
                             {"context_digest": "d" * 64, "pending": False, "dns": {"questions": 100}})

    def test_question_answers_even_when_the_record_cannot_be_written(self):
        class Authority:
            counts = {"questions": 1}

        missing = Path("/nonexistent/generation.dns")
        self.assertEqual(question(CountsRecord(missing, {"context_digest": "d"}), Authority,
                                  lambda: b"answer"), b"answer")
