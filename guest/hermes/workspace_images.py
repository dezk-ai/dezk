"""ADR 0238: bounded local raster preparation, without an auxiliary model."""

import asyncio
import base64
from pathlib import PurePosixPath
import struct
import zlib

SOURCE_LIMIT = 5 * 1024 * 1024
IMAGE_LIMIT = 256 * 1024
IMAGE_COUNT = 4
MAX_DIMENSION = 1024
WORKSPACE_HOME = '/run/workspace/home'
PNG = b'\x89PNG\r\n\x1a\n'


def valid_arguments(arguments):
    """A closed native-shaped call; this path check is an application guard."""
    if (type(arguments) is not dict or set(arguments) - {'image_url', 'question', 'region'}
            or not {'image_url', 'question'} <= set(arguments)):
        return False
    path, question = arguments['image_url'], arguments['question']
    try:
        if (type(path) is not str or not path or len(path.encode('utf-8')) > 1024
                or '\\' in path or '://' in path or path.lower().startswith('data:')
                or any(ord(c) < 32 or ord(c) == 127 for c in path)
                or type(question) is not str or not question.strip()
                or len(question.encode('utf-8')) > 4096
                or any((ord(c) < 32 and c not in '\n\t') or ord(c) == 127 for c in question)):
            return False
    except UnicodeError:
        return False
    selected, home = PurePosixPath(path), PurePosixPath(WORKSPACE_HOME)
    if ('..' in selected.parts or selected == PurePosixPath('.')
            or selected.parts[0] == '~'
            or selected.is_absolute() and (not selected.is_relative_to(home) or selected == home)):
        return False
    region = arguments.get('region')
    return ('region' not in arguments or type(region) is list and len(region) == 4
            and all(type(n) is int and 0 <= n <= 2**31 - 1 for n in region)
            and region[0] < region[2] and region[1] < region[3])


def png_dimensions(data):
    """Check bounded static PNG chunks and dimensions without inflating pixels."""
    if type(data) is not bytes or not 45 <= len(data) <= IMAGE_LIMIT or not data.startswith(PNG):
        raise ValueError('Prepared image is not a bounded PNG.')
    position, dimensions, pixels, ended = 8, None, False, False
    while position < len(data):
        if ended or len(data) - position < 12:
            raise ValueError('Invalid PNG chunk.')
        size, kind = struct.unpack('>I4s', data[position:position + 8])
        end = position + 12 + size
        if end > len(data):
            raise ValueError('Invalid PNG chunk size.')
        body = data[position + 8:end - 4]
        crc = struct.unpack('>I', data[end - 4:end])[0]
        if zlib.crc32(kind + body) != crc or kind in (b'acTL', b'fcTL', b'fdAT'):
            raise ValueError('Invalid or animated PNG.')
        if dimensions is None:
            if kind != b'IHDR' or size != 13:
                raise ValueError('PNG header unavailable.')
            width, height, depth, colour, compression, filtering, interlace = struct.unpack('>IIBBBBB', body)
            allowed = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
            if (not 1 <= width <= MAX_DIMENSION or not 1 <= height <= MAX_DIMENSION
                    or depth not in allowed.get(colour, ()) or compression or filtering or interlace not in (0, 1)):
                raise ValueError('PNG dimensions or format exceed the limit.')
            dimensions = (width, height)
        elif kind == b'IHDR':
            raise ValueError('Duplicate PNG header.')
        if kind == b'IDAT':
            pixels = pixels or bool(body)
        if kind == b'IEND':
            if size or not pixels:
                raise ValueError('PNG pixels unavailable.')
            ended = True
        position = end
    if not ended:
        raise ValueError('PNG end unavailable.')
    return dimensions


def native_preparation():
    """Import only the pinned preparation seams, never the vision dispatcher."""
    from tools.vision_tools import _prepare_image, _resize_image_for_vision, _unlink_quietly
    return _prepare_image, _resize_image_for_vision, _unlink_quietly


def prepare_image(source, arguments):
    """Prepare the already opened workspace file; never reopen its model path."""
    if not valid_arguments(arguments):
        raise OSError('Invalid workspace image arguments.')
    data = source.read(SOURCE_LIMIT + 1)
    if not data or len(data) > SOURCE_LIMIT:
        raise OSError('Workspace image source exceeds its limit.')
    if data.startswith(PNG):
        media = 'image/png'
    elif data.startswith(b'\xff\xd8\xff'):
        media = 'image/jpeg'
    elif data[:6] in (b'GIF87a', b'GIF89a'):
        media = 'image/gif'
    elif data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        media = 'image/webp'
    else:
        raise OSError('Workspace image source must be a raster image.')

    async def prepare():
        native_prepare, native_resize, unlink = native_preparation()
        prepared, converted = None, None
        try:
            # This URL is made from bounded opened bytes, not a model URL.
            internal = 'data:' + media + ';base64,' + base64.b64encode(data).decode('ascii')
            prepared = await native_prepare(internal, None, arguments.get('region'), validate_decode=True)
            from PIL import Image
            path = prepared.path
            with Image.open(path) as image:
                if image.format != 'PNG' or getattr(image, 'n_frames', 1) != 1:
                    converted = path.with_suffix('.static.png')
                    image.seek(0)
                    image.convert('RGBA').save(converted, format='PNG')
                    path = converted
            url = native_resize(path, mime_type='image/png', max_base64_bytes=IMAGE_LIMIT,
                                max_dimension=MAX_DIMENSION, force_jpeg=False)
            prefix = 'data:image/png;base64,'
            if not isinstance(url, str) or not url.startswith(prefix):
                raise ValueError('Native preparation did not produce PNG.')
            result = base64.b64decode(url[len(prefix):], validate=True)
            png_dimensions(result)
            return result
        finally:
            if converted is not None:
                unlink(converted)
            if prepared is not None:
                unlink(prepared.path)

    try:
        return asyncio.run(prepare())
    except Exception:
        # A native failure cannot turn into an auxiliary-model or URL fallback.
        raise OSError('Workspace image preparation is unavailable.') from None
