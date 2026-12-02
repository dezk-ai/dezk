"""The guest-side WebSocket frame codec (ADR 0138); not an edge qualification."""

import asyncio
from unittest import TestCase

from .app_websocket import (BINARY, CLOSE, CONTINUATION, PING, TEXT, FrameError, accept_for, encode,
                            handshake_ok, read_message)


def read(data, *args, **kwargs):
    async def go():
        reader = asyncio.StreamReader()
        reader.feed_data(data)
        reader.feed_eof()
        return await read_message(reader, *args, **kwargs)
    return asyncio.run(go())


def frame(opcode, payload, fin=True):
    return bytes([(0x80 if fin else 0) | opcode]) + encode(opcode, payload, mask=False)[1:]


class AppWebSocketTests(TestCase):
    def test_masked_frames_round_trip_and_large_lengths(self):
        for size in (5, 300, 70000):
            data = bytes(range(256)) * (size // 256) + b'x' * (size % 256)
            opcode, payload = read(encode(BINARY, data))
            self.assertEqual((opcode, payload), (BINARY, data))

    def test_fragments_are_assembled_and_pings_answered_between_them(self):
        pings = []

        async def control(opcode, payload):
            pings.append((opcode, payload))
        data = frame(TEXT, b'he', fin=False) + frame(PING, b'p') + frame(CONTINUATION, b'llo')
        self.assertEqual(read(data, on_control=control), (TEXT, b'hello'))
        self.assertEqual(pings, [(PING, b'p')])
        self.assertEqual(read(frame(CLOSE, b'\x03\xe8'))[0], CLOSE)

    def test_oversized_reserved_and_orphan_frames_are_refused(self):
        for data, limit in ((frame(BINARY, b'x' * 11), 10), (bytes([0xC1, 0x00]), 100),
                            (frame(CONTINUATION, b'x'), 100),
                            (frame(TEXT, b'a', fin=False) + frame(TEXT, b'b'), 100)):
            with self.subTest(data=data[:4]), self.assertRaises(FrameError):
                read(data, limit)
