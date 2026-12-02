"""Fragmentation-safe RFB 3.8 filter for the fixed synthetic desktop.

Only true-colour raw pixels, bounded cursor shapes, ordinary input, and plain-text
clipboard messages cross this surface in an interactive desktop attachment.
Clipboard messages are discarded in view-only attachments.
File transfer, compressed encodings, resize and protocol extensions are rejected
or excluded from negotiation. This is not a semantic input filter.
"""
import struct


class RFBRejected(ValueError):
    pass


class RFBFilter:
    MAX_BUFFER = 4 * 1024 * 1024
    MAX_SELECTION = 64 * 1024
    WIDTH, HEIGHT = 1024, 768
    CURSOR = -239
    MAX_CURSOR = 256
    VERSION = b'RFB 003.008\n'

    def __init__(self, *, view_only=False, cursor_shapes=None):
        self.buffers = {'client': bytearray(), 'server': bytearray()}
        self.phase = 'server-version'
        self.width, self.height = self.WIDTH, self.HEIGHT
        self.updating = None
        self.input_events = 0
        self.cursor_enabled = False
        self.last_pointer = None
        self.cursor_shapes = not view_only if cursor_shapes is None else bool(cursor_shapes)
        # A viewer watching a bot's own screen sends nothing into it: key and
        # pointer events are consumed here and never reach the guest.
        self.view_only = bool(view_only)
        # Keys and pointer buttons the guest has seen pressed, so an input lock can release them.
        self.pressed_keys = set()
        self.buttons = 0

    def release_input(self):
        """Key-up and button-up events for what the guest last saw pressed (ADR 0110, 2026-11-14).

        An agent step that takes the input lock would otherwise leave a held key or button down
        in the guest, because the release arrives while input is dropped.
        """
        events = b''.join(struct.pack('!BBxxI', 4, 0, key) for key in sorted(self.pressed_keys))
        if self.buttons and self.last_pointer is not None:
            events += struct.pack('!BBHH', 5, 0, *self.last_pointer)
        self.pressed_keys.clear()
        self.buttons = 0
        return events

    def feed(self, direction, data):
        if direction not in self.buffers or not isinstance(data, bytes):
            raise RFBRejected('Invalid RFB stream.')
        buffer = self.buffers[direction]
        if len(buffer) + len(data) > self.MAX_BUFFER:
            raise RFBRejected('RFB buffer exceeded.')
        buffer.extend(data)
        output = bytearray()
        while buffer:
            consumed, result = self._next(direction, buffer)
            if not consumed:
                break
            del buffer[:consumed]
            output.extend(result)
        return bytes(output)

    def _handshake(self, direction, buffer):
        expected = 'client' if self.phase.startswith('client-') else 'server'
        if direction != expected:
            raise RFBRejected('Out-of-order RFB handshake.')
        if self.phase.endswith('-version'):
            if len(buffer) < 12:
                return 0, b''
            if buffer[:12] != self.VERSION:
                raise RFBRejected('Only RFB 3.8 is supported.')
            self.phase = 'client-version' if direction == 'server' else 'server-security'
            return 12, self.VERSION
        if self.phase == 'server-security':
            if len(buffer) < 1 + buffer[0]:
                return 0, b''
            if buffer[0] == 0 or 1 not in buffer[1:1 + buffer[0]]:
                raise RFBRejected('Guest-local RFB security mismatch.')
            amount = 1 + buffer[0]
            self.phase = 'client-security'
            return amount, b'\x01\x01'
        if self.phase == 'client-security':
            if buffer[0] != 1:
                raise RFBRejected('Unsupported RFB security selection.')
            self.phase = 'server-security-result'
            return 1, b'\x01'
        if self.phase == 'server-security-result':
            if len(buffer) < 4:
                return 0, b''
            if buffer[:4] != b'\0' * 4:
                raise RFBRejected('RFB security failed.')
            self.phase = 'client-init'
            return 4, b'\0' * 4
        if self.phase == 'client-init':
            if buffer[0] not in (0, 1):
                raise RFBRejected('Invalid RFB initialization.')
            self.phase = 'server-init'
            # A watcher joins as a shared client: an exclusive ClientInit would
            # have the compositor drop every other viewer of the bot's screen,
            # including the owner's other tab. The interactive desktop keeps the
            # client's choice; its exclusivity is the gateway's, not the flag's.
            return 1, b'\x01' if self.view_only else bytes(buffer[:1])
        if self.phase == 'server-init':
            if len(buffer) < 24:
                return 0, b''
            width, height = struct.unpack('!HH', buffer[:4])
            name_length = struct.unpack('!I', buffer[20:24])[0]
            if not (0 < width <= self.WIDTH and 0 < height <= self.HEIGHT) or name_length > 4096:
                raise RFBRejected('Unsupported desktop dimensions or name.')
            self._pixel_format(buffer[4:20])
            if len(buffer) < 24 + name_length:
                return 0, b''
            self.width, self.height, self.phase = width, height, 'ready'
            name = b'Workspace desktop'
            return 24 + name_length, bytes(buffer[:20]) + struct.pack('!I', len(name)) + name
        raise RFBRejected('Invalid RFB state.')

    @staticmethod
    def _pixel_format(value):
        bpp, depth, endian, true_colour, red, green, blue, rs, gs, bs = struct.unpack('!BBBBHHHBBB3x', value)
        if (bpp, depth, endian, true_colour, red, green, blue) != (32, 24, 0, 1, 255, 255, 255) or (rs, gs, bs) not in ((16, 8, 0), (0, 8, 16)):
            raise RFBRejected('Unsupported pixel format.')

    def _next(self, direction, buffer):
        if self.phase != 'ready':
            return self._handshake(direction, buffer)
        if direction == 'client':
            kind = buffer[0]
            if kind == 0:
                if len(buffer) < 20:
                    return 0, b''
                self._pixel_format(buffer[4:20])
                return 20, bytes(buffer[:20])
            if kind == 2:
                if len(buffer) < 4:
                    return 0, b''
                count = struct.unpack('!H', buffer[2:4])[0]
                if count > 128:
                    raise RFBRejected('Too many encoding preferences.')
                if len(buffer) < 4 + count * 4:
                    return 0, b''
                offered = struct.unpack('!' + 'i' * count, buffer[4:4 + count * 4])
                self.cursor_enabled = self.cursor_shapes and self.CURSOR in offered
                encodings = (0, self.CURSOR) if self.cursor_enabled else (0,)
                return 4 + count * 4, (b'\x02\0' + struct.pack('!H', len(encodings))
                    + struct.pack('!' + 'i' * len(encodings), *encodings))
            if kind == 3:
                if len(buffer) < 10:
                    return 0, b''
                incremental, x, y, width, height = struct.unpack('!BHHHH', buffer[1:10])
                if incremental not in (0, 1) or x + width > self.width or y + height > self.height:
                    raise RFBRejected('Invalid framebuffer request.')
                return 10, bytes(buffer[:10])
            if kind == 4:
                if len(buffer) < 8:
                    return 0, b''
                if buffer[1] not in (0, 1):
                    raise RFBRejected('Invalid key event.')
                self.input_events += 1
                if self.view_only:
                    return 8, b''
                key = struct.unpack('!I', buffer[4:8])[0]
                (self.pressed_keys.add if buffer[1] else self.pressed_keys.discard)(key)
                return 8, bytes(buffer[:8])
            if kind == 5:
                if len(buffer) < 6:
                    return 0, b''
                x, y = struct.unpack('!HH', buffer[2:6])
                if x >= self.width or y >= self.height:
                    raise RFBRejected('Pointer outside display.')
                self.input_events += 1
                if not self.view_only:
                    self.last_pointer = (x, y)
                    self.buttons = buffer[1]
                return 6, b'' if self.view_only else bytes(buffer[:6])
            if kind == 6:
                if len(buffer) < 8:
                    return 0, b''
                length = struct.unpack('!i', buffer[4:8])[0]
                if buffer[1:4] != b'\0' * 3 or not 0 <= length <= self.MAX_SELECTION:
                    raise RFBRejected('Unsupported clipboard input.')
                if len(buffer) < 8 + length:
                    return 0, b''
                self.input_events += 1
                return 8 + length, b'' if self.view_only else bytes(buffer[:8 + length])
            raise RFBRejected('Client RFB extension disabled.')
        if self.updating is not None:
            if len(buffer) < 12:
                return 0, b''
            x, y, width, height, encoding = struct.unpack('!HHHHi', buffer[:12])
            if encoding == self.CURSOR and self.cursor_enabled:
                if width == height == 0:
                    if x or y:
                        raise RFBRejected('Invalid hidden cursor hotspot.')
                elif (not 0 < width <= self.MAX_CURSOR or not 0 < height <= self.MAX_CURSOR
                      or x >= width or y >= height):
                    raise RFBRejected('Invalid cursor dimensions or hotspot.')
                amount = 12 + width * height * 4 + ((width + 7) // 8) * height
            elif encoding == 0 and width and height and x + width <= self.width and y + height <= self.height:
                amount = 12 + width * height * 4
            else:
                raise RFBRejected('Unsupported framebuffer rectangle.')
            if self.updating[1] + amount > self.MAX_BUFFER:
                raise RFBRejected('Framebuffer update too large.')
            if len(buffer) < amount:
                return 0, b''
            self.updating[0] -= 1
            self.updating[1] += amount
            if self.updating[0] == 0:
                self.updating = None
            return amount, bytes(buffer[:amount])
        if buffer[0] == 0:
            if len(buffer) < 4:
                return 0, b''
            count = struct.unpack('!H', buffer[2:4])[0]
            if count > 4096:
                raise RFBRejected('Too many rectangles.')
            self.updating = [count, 4] if count else None
            return 4, bytes(buffer[:4])
        if buffer[0] == 2:
            return 1, b'\x02'
        if buffer[0] == 3:
            # Forward only ordinary bounded text to the interactive owner's
            # renderer. The gateway never decodes or logs clipboard content.
            if len(buffer) < 8:
                return 0, b''
            length = struct.unpack('!i', buffer[4:8])[0]
            if buffer[1:4] != b'\0' * 3 or not 0 <= length <= self.MAX_SELECTION:
                raise RFBRejected('Unsupported clipboard notification.')
            if len(buffer) < 8 + length:
                return 0, b''
            return 8 + length, b'' if self.view_only else bytes(buffer[:8 + length])
        raise RFBRejected('Server RFB extension disabled.')
