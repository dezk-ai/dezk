"""Pure-stdlib incremental decoder for AWS EventStream binary frames."""

import struct
from uuid import UUID
import zlib

FRAME_LIMIT = 4 * 1024 * 1024


class EventStreamError(ValueError):
    """Raised when an AWS EventStream frame is malformed, truncated, or fails CRC."""


def _parse_headers(data):
    headers = {}
    offset = 0
    total = len(data)
    while offset < total:
        name_len = data[offset]
        offset += 1
        if name_len == 0 or offset + name_len + 1 > total:
            raise EventStreamError('Invalid event stream header name.')
        try:
            name = data[offset:offset + name_len].decode('utf-8')
        except UnicodeDecodeError:
            raise EventStreamError('Invalid event stream header name encoding.') from None
        offset += name_len
        value_type = data[offset]
        offset += 1
        if value_type == 0:
            value = True
        elif value_type == 1:
            value = False
        elif value_type == 2:
            if offset + 1 > total:
                raise EventStreamError('Truncated event stream int8 header.')
            value = struct.unpack_from('!b', data, offset)[0]
            offset += 1
        elif value_type == 3:
            if offset + 2 > total:
                raise EventStreamError('Truncated event stream int16 header.')
            value = struct.unpack_from('!h', data, offset)[0]
            offset += 2
        elif value_type == 4:
            if offset + 4 > total:
                raise EventStreamError('Truncated event stream int32 header.')
            value = struct.unpack_from('!i', data, offset)[0]
            offset += 4
        elif value_type in (5, 8):
            if offset + 8 > total:
                raise EventStreamError('Truncated event stream int64 header.')
            value = struct.unpack_from('!q', data, offset)[0]
            offset += 8
        elif value_type in (6, 7):
            if offset + 2 > total:
                raise EventStreamError('Truncated event stream length-prefixed header.')
            length = struct.unpack_from('!H', data, offset)[0]
            offset += 2
            if offset + length > total:
                raise EventStreamError('Truncated event stream variable header.')
            raw = data[offset:offset + length]
            offset += length
            if value_type == 7:
                try:
                    value = raw.decode('utf-8')
                except UnicodeDecodeError:
                    raise EventStreamError('Invalid event stream string header.') from None
            else:
                value = raw
        elif value_type == 9:
            if offset + 16 > total:
                raise EventStreamError('Truncated event stream uuid header.')
            value = str(UUID(bytes=data[offset:offset + 16]))
            offset += 16
        else:
            raise EventStreamError('Unsupported event stream header type.')
        headers[name] = value
    return headers


class EventStreamDecoder:
    """Incremental decoder yielding ``(headers, payload_bytes)`` frames."""

    def __init__(self):
        self._buffer = bytearray()

    def feed(self, chunk):
        if not isinstance(chunk, (bytes, bytearray)):
            raise EventStreamError('Event stream chunk must be bytes.')
        self._buffer.extend(chunk)
        frames = []
        while len(self._buffer) >= 12:
            total_length, headers_length, prelude_crc = struct.unpack_from('!III', self._buffer, 0)
            if prelude_crc != (zlib.crc32(self._buffer[:8]) & 0xFFFFFFFF):
                raise EventStreamError('Event stream prelude CRC32 mismatch.')
            if total_length < 16 or total_length > FRAME_LIMIT:
                raise EventStreamError('Event stream frame length out of bounds.')
            if headers_length > total_length - 16:
                raise EventStreamError('Event stream headers length out of bounds.')
            if len(self._buffer) < total_length:
                break
            frame = bytes(self._buffer[:total_length])
            del self._buffer[:total_length]
            message_crc = struct.unpack_from('!I', frame, total_length - 4)[0]
            if message_crc != (zlib.crc32(frame[:-4]) & 0xFFFFFFFF):
                raise EventStreamError('Event stream message CRC32 mismatch.')
            headers = _parse_headers(frame[12:12 + headers_length])
            payload = frame[12 + headers_length:total_length - 4]
            frames.append((headers, payload))
        return frames

    def finish(self):
        if self._buffer:
            raise EventStreamError('Trailing unparsed event stream bytes at EOF.')
