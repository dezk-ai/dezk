"""A company's logo.

A security administrator uploads a PNG or JPEG. The server checks its
signature, size, and dimensions itself and refuses anything else, SVG
included, since an SVG can carry script. The logo is kept per company and is
served only for the signed-in member's own company, with its checked type,
no content sniffing, and a content security policy that allows nothing.
These are application guards.
"""
import hashlib
import struct

from django.db import transaction
from django.http import Http404, HttpResponse
from django.views.decorators.http import require_GET

from .models import CompanyLogo

MAX_BYTES = 256 * 1024
MAX_SIDE = 1024
MIN_SIDE = 16
PNG = b'\x89PNG\r\n\x1a\n'


class LogoDenied(Exception):
    pass


def _png(data):
    if len(data) < 33 or data[12:16] != b'IHDR':
        raise LogoDenied
    return 'image/png', *struct.unpack('>II', data[16:24])


def _jpeg(data):
    offset = 2
    while offset + 4 <= len(data):
        if data[offset] != 0xFF:
            raise LogoDenied
        marker = data[offset + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            offset += 2
            continue
        length = struct.unpack('>H', data[offset + 2:offset + 4])[0]
        # Start-of-frame markers carry the dimensions; DHT, JPG, and DAC do not.
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if offset + 9 > len(data):
                raise LogoDenied
            height, width = struct.unpack('>HH', data[offset + 5:offset + 9])
            return 'image/jpeg', width, height
        offset += 2 + length
    raise LogoDenied


def checked(data):
    """Return (content type, width, height) for an acceptable logo."""
    if type(data) is not bytes or not data or len(data) > MAX_BYTES:
        raise LogoDenied('Upload a PNG or JPEG of at most 256 KB.')
    try:
        if data.startswith(PNG):
            kind, width, height = _png(data)
        elif data.startswith(b'\xff\xd8\xff'):
            kind, width, height = _jpeg(data)
        else:
            raise LogoDenied
    except (LogoDenied, struct.error):
        raise LogoDenied('Upload a PNG or JPEG image. Other formats, SVG included, are not accepted.') from None
    if not (MIN_SIDE <= width <= MAX_SIDE and MIN_SIDE <= height <= MAX_SIDE):
        raise LogoDenied(f'The logo must be between {MIN_SIDE} and {MAX_SIDE} pixels on each side.')
    return kind, width, height


def save(member, upload):
    if upload is None:
        raise LogoDenied('Choose a PNG or JPEG file.')
    if upload.size > MAX_BYTES:
        raise LogoDenied('Upload a PNG or JPEG of at most 256 KB.')
    data = upload.read(MAX_BYTES + 1)
    kind, width, height = checked(data)
    with transaction.atomic():
        CompanyLogo.objects.update_or_create(organization=member.organization, defaults={
            'content': data, 'content_type': kind, 'width': width, 'height': height,
            'sha256': hashlib.sha256(data).hexdigest(), 'uploaded_by': member})


def remove(member):
    return CompanyLogo.objects.filter(organization=member.organization).delete()[0] > 0


def current(organization):
    if organization is None:
        return None
    return CompanyLogo.objects.filter(organization=organization).only('sha256', 'organization').first()


@require_GET
def logo(request):
    """The signed-in member's own company logo; no identifier is accepted."""
    if not request.user.is_authenticated:
        raise Http404
    from .views import selected
    member = selected(request)
    if member is None:
        # An extension may have a membership that reaches the Security page and resolves no workspace (the named
        # part ``security_page``).
        from .security_setup import security_part
        page = security_part()
        member = None if page is None else page.setup_membership(request)
    row = CompanyLogo.objects.filter(organization=member.organization).first() if member else None
    if row is None:
        raise Http404
    response = HttpResponse(bytes(row.content), content_type=row.content_type)
    response['X-Content-Type-Options'] = 'nosniff'
    response['Content-Security-Policy'] = "default-src 'none'; sandbox"
    response['Content-Disposition'] = 'inline'
    response['Cache-Control'] = 'private, max-age=300'
    return response
