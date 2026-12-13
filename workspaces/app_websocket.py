"""The guest side of an inbound app WebSocket (ADR 0138).

The edge is the WebSocket client to the app in the guest: it sends its own key,
checks the app's accept value, masks every frame it sends, and reads unmasked
frames with a bounded payload. Fragmented messages are assembled up to the same
bound. Nothing here is a security boundary; the edge applies every limit.
"""

import asyncio
import base64
import hashlib
import os
import struct

GUID = b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
CONTINUATION, TEXT, BINARY, CLOSE, PING, PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
MESSAGE_LIMIT = 1024 * 1024


class FrameError(ValueError):
    """A frame the edge does not carry."""


def new_key():
    return base64.b64encode(os.urandom(16)).decode('ascii')


def accept_for(key):
    return base64.b64encode(hashlib.sha1(key.encode('ascii') + GUID, usedforsecurity=False).digest()).decode('ascii')


def encode(opcode, payload=b'', *, mask=True):
    """One final frame; the edge as a client always masks (RFC 6455 section 5.3)."""
    header = bytearray([0x80 | opcode])
    length = len(payload)
    bit = 0x80 if mask else 0
    if length < 126:
        header.append(bit | length)
    elif length < 1 << 16:
        header.append(bit | 126)
        header += struct.pack('!H', length)
    else:
        header.append(bit | 127)
        header += struct.pack('!Q', length)
    if not mask:
        return bytes(header) + payload
    key = os.urandom(4)
    return bytes(header) + key + _masked(payload, key)


def _masked(payload, key):
    """The payload XOR the repeated key as one integer operation, not a loop per byte on the shared event loop
    (the loop took 38 ms per MiB)."""
    size = len(payload)
    pattern = (key * (size // 4 + 1))[:size]
    return (int.from_bytes(payload, 'big') ^ int.from_bytes(pattern, 'big')).to_bytes(size, 'big')


async def read_frame(reader, limit=MESSAGE_LIMIT):
    first, second = await reader.readexactly(2)
    fin, opcode, masked = bool(first & 0x80), first & 0x0F, bool(second & 0x80)
    if first & 0x70:
        raise FrameError('Reserved bits are not negotiated.')
    length = second & 0x7F
    if length == 126:
        (length,) = struct.unpack('!H', await reader.readexactly(2))
    elif length == 127:
        (length,) = struct.unpack('!Q', await reader.readexactly(8))
    if length > limit or (opcode >= CLOSE and (length > 125 or not fin)):
        raise FrameError('Frame too large.')
    key = await reader.readexactly(4) if masked else None
    payload = await reader.readexactly(length)
    if key is not None:
        payload = _masked(payload, key)
    return fin, opcode, payload


async def read_message(reader, limit=MESSAGE_LIMIT, on_control=None):
    """The next whole message as (opcode, payload); control frames go to `on_control`
    between fragments, except CLOSE, which is returned."""
    opcode, parts, size = None, [], 0
    while True:
        fin, frame_opcode, payload = await read_frame(reader, limit)
        if frame_opcode in (PING, PONG):
            if on_control is not None:
                await on_control(frame_opcode, payload)
            continue
        if frame_opcode == CLOSE:
            return CLOSE, payload
        if frame_opcode == CONTINUATION:
            if opcode is None:
                raise FrameError('Continuation without a message.')
        elif frame_opcode in (TEXT, BINARY):
            if opcode is not None:
                raise FrameError('New message inside a fragmented one.')
            opcode = frame_opcode
        else:
            raise FrameError('Unknown opcode.')
        size += len(payload)
        if size > limit:
            raise FrameError('Message too large.')
        parts.append(payload)
        if fin:
            return opcode, b''.join(parts)


def handshake_ok(status, headers, key):
    lowered = {}
    for name, value in headers:
        lowered.setdefault(name.lower(), value)
    return (status == 101 and lowered.get('upgrade', '').lower() == 'websocket'
            and 'upgrade' in lowered.get('connection', '').lower()
            and lowered.get('sec-websocket-accept') == accept_for(key)
            and 'sec-websocket-extensions' not in lowered)


async def pump(ws, reader, writer, counts, *, limit=MESSAGE_LIMIT):
    """Carry messages both ways until either side closes, counting payload bytes in
    ``counts['up']`` and ``counts['down']`` as they pass."""
    from aiohttp import WSMsgType

    async def browser_to_guest():
        async for message in ws:
            if message.type == WSMsgType.TEXT:
                data = message.data.encode('utf-8')
                if len(data) > limit:
                    break
                writer.write(encode(TEXT, data))
            elif message.type == WSMsgType.BINARY:
                if len(message.data) > limit:
                    break
                writer.write(encode(BINARY, message.data))
            else:
                break
            counts['up'] += len(message.data)
            await writer.drain()
        writer.write(encode(CLOSE, struct.pack('!H', 1000)))
        await writer.drain()

    async def guest_to_browser():
        async def control(opcode, payload):
            if opcode == PING:
                writer.write(encode(PONG, payload))
                await writer.drain()
        while True:
            opcode, payload = await read_message(reader, limit, control)
            if opcode == CLOSE:
                return
            counts['down'] += len(payload)
            if opcode == TEXT:
                await ws.send_str(payload.decode('utf-8'))
            else:
                await ws.send_bytes(payload)

    tasks = [asyncio.ensure_future(browser_to_guest()), asyncio.ensure_future(guest_to_browser())]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if task.cancelled():
                continue
            error = task.exception()
            if error is not None and not isinstance(
                    error, (asyncio.IncompleteReadError, ConnectionError, FrameError, UnicodeDecodeError)):
                raise error
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await ws.close()
