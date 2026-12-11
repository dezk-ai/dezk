"""The file types that a member can attach to a chat message or share (CASA 5.2.1, owner 2026-12-11).

The list is fixed in code. No company setting or admin action widens it.
The server checks three things together for each file:

- The extension of the file name is on the list.
- The declared media type, when the browser sends one, is a type of that extension.
  An empty type or ``application/octet-stream`` declares nothing, because browsers send it for many files.
- The bytes agree with the extension: a binary type starts with its signature, and a text type has no NUL byte
  in its first 8 KiB.
  An SVG must also contain an ``<svg`` element.

Any other file is refused, also a file without an extension and an icon (``.ico``) file.
These are application guards at the upload and share intake, not a security boundary.
The page's ``accept`` list (``frontend/src/client.ts`` ``ATTACHMENT_ACCEPT``) is a hint for the file picker only.
A shared or shown file is always served as an opaque download under a sandbox policy, so an SVG or HTML file
is never shown as a page of this origin.

This module does not scan file content for malware and does not check the inner files of an archive.
"""

TEXT_SAMPLE = 8192

_ZIP = (b'PK\x03\x04', b'PK\x05\x06')
_SIGNATURES = {
    'pdf': (b'%PDF-',),
    'rtf': (b'{\\rtf',),
    'png': (b'\x89PNG\r\n\x1a\n',),
    'jpeg': (b'\xff\xd8\xff',),
    'gif': (b'GIF87a', b'GIF89a'),
    'bmp': (b'BM',),
    # The compound file header of the former Word, Excel and PowerPoint formats.
    'ole2': (b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1',),
    'gzip': (b'\x1f\x8b',),
    'zip': _ZIP,
}
_DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
_XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
_PPTX = 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
_GZIP = ('application/gzip', 'application/x-gzip')

# extension: (content check, declared media types that it accepts)
# A content check is a signature name above, 'webp', 'avif', 'tar', 'svg' or 'text'.
TYPES = {
    # Documents.
    'pdf': ('pdf', ('application/pdf', 'application/x-pdf')),
    'docx': ('zip', (_DOCX,)),
    'xlsx': ('zip', (_XLSX,)),
    'pptx': ('zip', (_PPTX,)),
    'doc': ('ole2', ('application/msword',)),
    'xls': ('ole2', ('application/vnd.ms-excel',)),
    'ppt': ('ole2', ('application/vnd.ms-powerpoint',)),
    'odt': ('zip', ('application/vnd.oasis.opendocument.text',)),
    'ods': ('zip', ('application/vnd.oasis.opendocument.spreadsheet',)),
    'odp': ('zip', ('application/vnd.oasis.opendocument.presentation',)),
    'rtf': ('rtf', ('application/rtf', 'text/rtf')),
    # Text and code.
    'txt': ('text', ()),
    'md': ('text', ('text/markdown', 'text/x-markdown')),
    'csv': ('text', ('text/csv', 'application/csv', 'text/x-csv', 'application/vnd.ms-excel')),
    'tsv': ('text', ('text/tab-separated-values',)),
    'json': ('text', ('application/json', 'text/json')),
    'yaml': ('text', ('application/yaml', 'application/x-yaml', 'text/yaml', 'text/x-yaml')),
    'yml': ('text', ('application/yaml', 'application/x-yaml', 'text/yaml', 'text/x-yaml')),
    'xml': ('text', ('application/xml', 'text/xml')),
    'html': ('text', ('text/html',)),
    'css': ('text', ('text/css',)),
    'py': ('text', ('text/x-python', 'text/x-python-script', 'application/x-python', 'application/x-python-code')),
    'js': ('text', ('text/javascript', 'application/javascript', 'application/x-javascript')),
    # Browsers often declare a .ts file as an MPEG transport stream; the text check still applies.
    'ts': ('text', ('text/typescript', 'application/typescript', 'application/x-typescript', 'video/mp2t')),
    'tsx': ('text', ('text/typescript', 'text/tsx', 'application/typescript')),
    'jsx': ('text', ('text/javascript', 'text/jsx', 'application/javascript')),
    'sh': ('text', ('application/x-sh', 'text/x-sh', 'application/x-shellscript', 'text/x-shellscript')),
    'sql': ('text', ('application/sql', 'application/x-sql', 'text/x-sql')),
    'ipynb': ('text', ('application/x-ipynb+json', 'application/json')),
    'log': ('text', ('text/x-log',)),
    # Images. An SVG is served only as a download.
    'png': ('png', ('image/png',)),
    'jpg': ('jpeg', ('image/jpeg', 'image/pjpeg')),
    'jpeg': ('jpeg', ('image/jpeg', 'image/pjpeg')),
    'gif': ('gif', ('image/gif',)),
    'webp': ('webp', ('image/webp',)),
    'avif': ('avif', ('image/avif',)),
    'bmp': ('bmp', ('image/bmp', 'image/x-bmp', 'image/x-ms-bmp')),
    'svg': ('svg', ('image/svg+xml',)),
    # Archives.
    'zip': ('zip', ('application/zip', 'application/x-zip-compressed', 'application/x-zip', 'multipart/x-zip')),
    'tar': ('tar', ('application/x-tar',)),
    'gz': ('gzip', _GZIP),
    'tgz': ('gzip', (*_GZIP, 'application/x-compressed-tar', 'application/x-tgz')),
}
EXTENSIONS = tuple(sorted(TYPES))
# A declared type that says nothing about the file.
_UNDECLARED = ('', 'application/octet-stream')
REFUSAL = ('This type of file is not accepted. Use a document, text, code, image or archive file, '
           'such as PDF, Word, Excel, PNG, CSV or ZIP.')


def extension(name):
    """The lower-case extension of a file name, or '' when it has none."""
    stem, dot, suffix = (name or '').rpartition('.')
    return suffix.lower() if dot and stem else ''


def _text(data):
    return b'\x00' not in data[:TEXT_SAMPLE]


def _content_agrees(check, data):
    if check == 'text':
        return _text(data)
    if check == 'svg':
        return _text(data) and b'<svg' in data[:TEXT_SAMPLE].lower()
    if check == 'webp':
        return len(data) >= 12 and data.startswith(b'RIFF') and data[8:12] == b'WEBP'
    if check == 'avif':
        return len(data) >= 12 and data[4:8] == b'ftyp' and data[8:12] in (b'avif', b'avis')
    if check == 'tar':
        return len(data) >= 262 and data[257:262] == b'ustar'
    return data.startswith(_SIGNATURES[check])


def allowed(name, data, declared=''):
    """Whether a file with this name, these bytes and this declared media type is on the list."""
    entry = TYPES.get(extension(name))
    if entry is None or type(data) is not bytes or not data:
        return False
    check, media_types = entry
    declared = (declared or '').split(';', 1)[0].strip().lower()
    textual = check in ('text', 'svg')
    if declared not in _UNDECLARED and declared not in media_types and not (textual and declared == 'text/plain'):
        return False
    return _content_agrees(check, data)
