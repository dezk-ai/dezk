"""Length-prefixed frames on a stream socket: a 4-byte big-endian length, then the payload.

This module only checks the frame bound and reads whole frames.
Each caller decodes and checks the payload, and maps the two frame errors to its own refusal.
The boundary is the caller's peer check and payload check, not this helper.
"""
import socket
import struct

HEAD = struct.Struct('>I')
_CHUNK = 65536


class FrameError(Exception):
    """The peer sent a frame that this channel cannot accept."""


class FrameEnded(FrameError, ConnectionError):
    """The peer ended the stream inside a frame (a transport failure)."""


class FrameSize(FrameError, ValueError):
    """The frame length is zero or above the bound of the channel."""


def frame(payload, limit):
    """The payload with its length prefix; refuse an empty or oversized payload."""
    if not 0 < len(payload) <= limit:
        raise FrameSize('Frame size is outside the bound.')
    return HEAD.pack(len(payload)) + payload


def read_frame(stream, limit, *, wait=None, end=False):
    """The payload of one whole frame.

    With end=True, a peer that ends the stream before a frame starts gives None.
    wait, when given, runs before each read: it sets the socket timeout or raises at the deadline.
    A read timeout then goes back to wait, so the deadline error comes only from wait.
    """
    head = _exactly(stream, HEAD.size, wait, end)
    if head is None:
        return None
    (length,) = HEAD.unpack(head)
    if not 0 < length <= limit:
        raise FrameSize('Frame size is outside the bound.')
    return _exactly(stream, length, wait, False)


def _exactly(stream, count, wait, end):
    data = bytearray()
    while len(data) < count:
        if wait is not None:
            wait()
        try:
            chunk = stream.recv(min(_CHUNK, count - len(data)))
        except socket.timeout:
            if wait is None:
                raise
            continue
        if not chunk:
            if end and not data:
                return None
            raise FrameEnded('The peer ended the stream inside a frame.')
        data.extend(chunk)
    return bytes(data)
