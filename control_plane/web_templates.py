"""Operator-owned template releases, independent of runtime service lifetime.

This is deployment plumbing, not runtime authority or guest isolation.
"""
import os
import re
from contextvars import ContextVar
from pathlib import Path
import shutil
import stat
from uuid import uuid4

from django.core.exceptions import ImproperlyConfigured
from django.template import Engine, TemplateDoesNotExist
from django.template.loaders.filesystem import Loader as FilesystemLoader

from control_plane.content_security import asset_sharing


class TemplateDeploymentError(ValueError):
    pass


def trusted_directory(path, owner_uid):
    """Require operator ownership and no write access for service/guest users."""
    path = Path(path).absolute()
    for component in (path, *path.parents):
        info = component.lstat()
        sticky_parent = (component != path and info.st_uid == 0
                         and info.st_mode & stat.S_ISVTX)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, owner_uid)
                or (info.st_mode & 0o022 and not sticky_parent)):
            raise TemplateDeploymentError("Template directory is not operator-owned.")
    return path


# The tag libraries a deployed template may load; a template loading any other library is refused. docs/editions.md
# (amendment of 2026-11-26): 'extensions' renders the template blocks of the web registry.
TEMPLATE_LIBRARIES = {'static': 'django.templatetags.static', 'tz': 'django.templatetags.tz',
                      'extensions': 'tenancy.templatetags.extensions'}


def template_libraries():
    """The open libraries and those of the web registry (docs/editions.md, amendment of 2026-11-26): an extension may add
    the libraries of its own deployed templates."""
    from .web_extensions import template_libraries as extension_libraries
    return {**TEMPLATE_LIBRARIES, **extension_libraries()}


def publish_templates(source, destination, *, static_source=None, owner_uid=0, template_folders=(), static_folders=()):
    """Stage matching files and atomically select them; never signal runtime services.

    ``template_folders`` and ``static_folders`` are more source folders, such as those of the web registry
    (``control_plane.web_extensions.folders``); the release holds their files beside those of ``source`` and
    ``static_source``, and a name that two folders hold refuses the release."""
    destination = Path(destination).absolute()
    trusted_directory(destination.parent, owner_uid)
    if not destination.exists():
        destination.mkdir(mode=0o755)
        destination.chmod(0o755)
    trusted_directory(destination, owner_uid)
    if ((destination / 'current' / 'assets').exists() and static_source is None):
        raise TemplateDeploymentError("Use matched web deployment for this runtime.")
    sources = [Path(folder).absolute() for folder in (source, *template_folders)]
    if any(folder.is_symlink() or not folder.is_dir() for folder in sources):
        raise TemplateDeploymentError("Template source must be a directory.")
    release = destination / ('release-' + uuid4().hex)
    release.mkdir(mode=0o755)
    release.chmod(0o755)
    pointer = destination / ('.current-' + uuid4().hex)
    try:
        assets = set()
        if static_source is not None:
            for folder in (static_source, *static_folders):
                copied = copy_assets(folder, release / 'assets', present=assets)
                assets |= copied
        names = []
        engine = Engine(libraries=template_libraries())
        for path, folder in sorted((candidate, source_dir) for source_dir in sources for candidate in source_dir.rglob('*')):
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode) or path.suffix != '.html':
                raise TemplateDeploymentError("Template source must contain only regular HTML files.")
            name = path.relative_to(folder)
            if name.as_posix() in names:
                raise TemplateDeploymentError("Two template sources hold one template.")
            content = path.read_text(encoding='utf-8')
            engine.from_string(content)
            if static_source is not None:
                content = bind_assets(content, assets, release.name)
            encoded = content.encode('utf-8')
            target = release / name
            target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            for directory in target.relative_to(release).parents:
                (release / directory).chmod(0o755)
            target.write_bytes(encoded)
            target.chmod(0o644)
            names.append(name.as_posix())
        if not names:
            raise TemplateDeploymentError("Template source is empty.")
        # Existing views must retain their templates. New templates may be added.
        current = destination / 'current'
        if current.exists():
            previous = {p.relative_to(current).as_posix() for p in current.rglob('*.html')}
            if not previous.issubset(names):
                raise TemplateDeploymentError("Template release removes an installed template.")
        pointer.symlink_to(release.name, target_is_directory=True)
        os.replace(pointer, current)
        return release
    except Exception:
        pointer.unlink(missing_ok=True)
        shutil.rmtree(release)
        raise


class Loader(FilesystemLoader):
    """Read the current trusted release without Django's compiled-template cache."""

    def get_dirs(self):
        from django.conf import settings
        root = Path(settings.WEB_TEMPLATE_ROOT)
        try:
            trusted_directory(root, Path(__file__).stat().st_uid)
            selected = root / 'current'
            # Only this directory's operator-published release is eligible.
            pinned = _request_release.get()
            target = pinned[1] if pinned and pinned[0] == str(root) else os.readlink(selected)
            if '/' in target or not target.startswith('release-'):
                raise TemplateDeploymentError("Invalid template release selection.")
            trusted_directory(root / target, Path(__file__).stat().st_uid)
        except (OSError, TemplateDeploymentError) as exc:
            raise ImproperlyConfigured("Web template deployment is unavailable.") from exc
        return [str(root / target)]

    def get_template(self, template_name, skip=None):
        try:
            return super().get_template(template_name, skip=skip)
        except TemplateDoesNotExist:
            # Do not silently resurrect the copied tenancy templates.
            if template_name.startswith('tenancy/'):
                raise ImproperlyConfigured("Deployed web template is unavailable.") from None
            raise

    def get_contents(self, origin):
        path = Path(origin.name)
        owner = Path(__file__).stat().st_uid
        try:
            trusted_directory(path.parent, owner)
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, encoding=self.engine.file_charset) as source:
                info = os.fstat(source.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, owner)
                        or info.st_mode & 0o022):
                    raise TemplateDeploymentError("Template is not operator-owned.")
                return source.read()
        except FileNotFoundError:
            raise TemplateDoesNotExist(origin) from None
        except (OSError, TemplateDeploymentError) as exc:
            raise ImproperlyConfigured("Web template deployment is unavailable.") from exc


RELEASE_PATTERN = re.compile(r"release-[0-9a-f]{32}\Z")
_RELEASE = RELEASE_PATTERN
_ASSET = re.compile(r"[A-Za-z0-9_./-]+\Z")
_STATIC = re.compile(r"{%\s*static\s+(['\"])([^'\"]+)\1\s*%}")
_request_release = ContextVar('web_release', default=None)


def asset_name(value):
    if (not _ASSET.fullmatch(value) or value.startswith('/')
            or any(part in ('', '.', '..') for part in value.split('/'))):
        raise TemplateDeploymentError("Invalid public asset name.")
    return value


# Public code, image and bundled font assets; never arbitrary text files.
PUBLIC_TYPES = {'.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png',
                '.ttf': 'font/ttf'}
FONT_LICENSES = frozenset({'tenancy/operator-fonts/plex-OFL.txt', 'tenancy/operator-fonts/jetbrains-OFL.txt',
                           'tenancy/operator-fonts/noto-OFL.txt'})
# Exact lazy-loaded voice barge-in VAD and wake-word assets (ADR 0305, ADR 0312): named explicitly so
# general static assets keep the 2 MiB and PUBLIC_TYPES bounds.
VAD_ASSETS = {
    'tenancy/chat-assets/vad/ort-wasm-simd-threaded.mjs': ('text/javascript', 256 * 1024, None),
    'tenancy/chat-assets/vad/ort-wasm-simd-threaded.wasm': ('application/wasm', 20 * 1024 * 1024, b'\x00asm'),
    'tenancy/chat-assets/vad/silero_vad_v5.onnx': ('application/octet-stream', 4 * 1024 * 1024, None),
    'tenancy/chat-assets/vad/moonshine-tiny-encoder-int8.onnx': ('application/octet-stream', 10 * 1024 * 1024, None),
    'tenancy/chat-assets/vad/moonshine-tiny-decoder-int8.onnx': ('application/octet-stream', 24 * 1024 * 1024, None),
    'tenancy/chat-assets/vad/moonshine-vocab.json': ('application/json', 1024 * 1024, None),
    'tenancy/chat-assets/vad/melspectrogram.onnx': ('application/octet-stream', 2 * 1024 * 1024, None),
    'tenancy/chat-assets/vad/embedding_model.onnx': ('application/octet-stream', 3 * 1024 * 1024, None),
    'tenancy/chat-assets/vad/hey_dezk.onnx': ('application/octet-stream', 1024 * 1024, None),
    'tenancy/chat-assets/vad/tinyasr.wasm': ('application/wasm', 2 * 1024 * 1024, b'\x00asm'),
    'tenancy/chat-assets/vad/tinyasr-relaxed.wasm': ('application/wasm', 2 * 1024 * 1024, b'\x00asm'),
    'tenancy/chat-assets/vad/tinyasr-en.tzf.gz': ('application/octet-stream', 40 * 1024 * 1024, b'\x1f\x8b'),
}
# Compiled main chat bundle (Vite IIFE): bounded separately at 4 MiB so general static assets
# keep the 2 MiB limit.
CHAT_BUNDLE_ASSET = re.compile(r'tenancy/chat-assets/chat-[A-Za-z0-9_-]+\.js\Z')
CHAT_BUNDLE_LIMIT = 4 * 1024 * 1024


def public_asset_type(name):
    if name in FONT_LICENSES:
        return 'text/plain'
    if name in VAD_ASSETS:
        return VAD_ASSETS[name][0]
    return PUBLIC_TYPES.get(Path(name).suffix)


def public_asset_limit(name):
    if name in VAD_ASSETS:
        return VAD_ASSETS[name][1]
    if CHAT_BUNDLE_ASSET.fullmatch(name):
        return CHAT_BUNDLE_LIMIT
    return 2 * 1024 * 1024


def current_asset(name):
    """The request's pinned release and asset name, or None without a release."""
    selected = _request_release.get(None)
    if selected is None:
        return None
    asset_name(name)
    return selected[1], Path(selected[0]) / selected[1] / 'assets' / name


def copy_assets(source, destination, present=frozenset()):
    """Copy the public assets of ``source``; a name in ``present`` (copied from another folder) refuses."""
    source = Path(source)
    if source.is_symlink() or not source.is_dir():
        raise TemplateDeploymentError("Static source must be a directory.")
    names = set()
    for path in sorted(source.rglob('*')):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        name = asset_name(path.relative_to(source).as_posix())
        if name in present:
            raise TemplateDeploymentError("Two static sources hold one asset.")
        if (not stat.S_ISREG(info.st_mode) or public_asset_type(name) is None
                or info.st_size > public_asset_limit(name)):
            raise TemplateDeploymentError("Static source must contain bounded regular public assets.")
        payload = path.read_bytes()
        if path.suffix == '.ttf' and payload[:4] != b'\x00\x01\x00\x00':
            raise TemplateDeploymentError("Invalid bundled TrueType font.")
        if name in VAD_ASSETS and VAD_ASSETS[name][2] is not None and not payload.startswith(VAD_ASSETS[name][2]):
            raise TemplateDeploymentError("Invalid bundled WebAssembly asset.")
        if name in FONT_LICENSES and (len(payload) > 16384 or b'SIL OPEN FONT LICENSE' not in payload):
            raise TemplateDeploymentError("Invalid bundled font license.")
        target = destination / name
        target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        for directory in (target.parent, *target.parent.parents):
            if directory == destination.parent:
                break
            directory.chmod(0o755)
        target.write_bytes(payload)
        target.chmod(0o644)
        names.add(name)
    if not names:
        raise TemplateDeploymentError("Static source is empty.")
    return names


def bind_assets(content, names, release):
    def replace(match):
        name = asset_name(match.group(2))
        if name not in names:
            raise TemplateDeploymentError(f"Referenced asset is missing: {name}")
        return f'/web-assets/{release}/{name}'
    bound = _STATIC.sub(replace, content)
    if re.search(r'{%\s*static\b', bound):
        raise TemplateDeploymentError("Web releases require literal static references.")
    return bound


def selected_release(root, owner_uid):
    root = trusted_directory(root, owner_uid)
    name = os.readlink(root / 'current')
    if not _RELEASE.fullmatch(name):
        raise TemplateDeploymentError("Invalid template release selection.")
    trusted_directory(root / name, owner_uid)
    return name


class ReleaseMiddleware:
    """Pin one compatible shell release across inheritance and includes."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.conf import settings
        root = settings.WEB_TEMPLATE_ROOT
        token = None
        if root:
            try:
                name = selected_release(root, Path(__file__).stat().st_uid)
            except (OSError, TemplateDeploymentError) as exc:
                raise ImproperlyConfigured("Web release is unavailable.") from exc
            token = _request_release.set((str(Path(root)), name))
        try:
            return self.get_response(request)
        finally:
            if token is not None:
                _request_release.reset(token)


def release_asset(request, release, name):
    """Public code assets only; no application content or guest state."""
    from django.conf import settings
    from django.http import FileResponse, Http404, HttpResponseNotAllowed
    if request.method not in ('GET', 'HEAD'):
        return HttpResponseNotAllowed(['GET', 'HEAD'])
    if not settings.WEB_TEMPLATE_ROOT or not _RELEASE.fullmatch(release):
        raise Http404
    try:
        asset_name(name)
        path = Path(settings.WEB_TEMPLATE_ROOT) / release / 'assets' / name
        content_type = public_asset_type(name)
        if content_type is None:
            raise TemplateDeploymentError("Unsupported public asset.")
        trusted_directory(path.parent, Path(__file__).stat().st_uid)
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, Path(__file__).stat().st_uid)
                    or info.st_mode & 0o022 or info.st_size > public_asset_limit(name)):
                raise TemplateDeploymentError("Untrusted public asset.")
            # Transfer a duplicate to FileResponse; the request release context
            # is no longer needed when Django streams this already-open file.
            response = FileResponse(os.fdopen(os.dup(source.fileno()), 'rb'),
                content_type=content_type)
    except (OSError, TemplateDeploymentError):
        raise Http404 from None
    response['Cache-Control'] = 'public, max-age=31536000, immutable'
    for header, value in asset_sharing(200, content_type, name).items():
        response[header] = value
    response['X-Content-Type-Options'] = 'nosniff'
    return response
