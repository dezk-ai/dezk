"""ADR 0238: owner-bound prepared images for the selected model."""

import base64
from copy import deepcopy
import hashlib
import json
from typing import Protocol

from guest.hermes.workspace_images import IMAGE_COUNT, IMAGE_LIMIT, png_dimensions, valid_arguments
from .firecracker import ProviderDenied
from .identifiers import canonical_uuid
from .shown_files import FileShowToolExecutor


class WorkspaceImages(Protocol):
    """Return images only for matching host-observed results in this turn.

    Each tool-call ID maps to media_type/base64-data objects for its result.
    Missing results omit images; conflicting bindings fail closed.
    This interface grants no path, model, provider, or owner selection.
    """

    def images_for(self, grant: dict, records: list) -> dict[str, list[dict]]: ...


VISION_TOOL = 'vision_analyze'
VISION_DECLARATION = {'type': 'function', 'function': {
    'name': VISION_TOOL,
    'description': (
        'Load a local workspace image into your selected model so you can inspect it. '
        'Use it on rendered document pages, charts or images before answering from what you see. '
        'Only local files inside your workspace home, up to 5 MiB; no URLs. '
        'At most four images per turn. The first frame becomes a PNG of at most 1,024 pixels per side. '
        'Preparation is not an analysis result; inspect the supplied pixels in your next reply.'),
    'parameters': {'type': 'object', 'properties': {
        'image_url': {'type': 'string', 'description': 'Local workspace image path, relative to home or absolute inside it.'},
        'question': {'type': 'string', 'description': 'What to inspect, at most 4,096 UTF-8 bytes.'},
        'region': {'type': 'array', 'items': {'type': 'integer'}, 'minItems': 4, 'maxItems': 4,
                   'description': 'Optional [x1, y1, x2, y2] crop in original-image pixels; inspect the full image first.'}},
        'required': ['image_url', 'question'], 'additionalProperties': False},
}}


def _no_publication(*_args, **_kwargs):
    raise ProviderDenied('Workspace image preparation does not publish a file.')


class WorkspaceImageExecutor(FileShowToolExecutor):
    """Reuse checked copy assembly, with owner-bound in-memory image completion."""

    limit = IMAGE_LIMIT
    size_guidance = 'Image not prepared. Prepared PNGs must be at most 256 KiB.'

    def __init__(self):
        super().__init__(_no_publication)
        self._binding = None
        self._calls, self._images = {}, {}

    def _bind(self, grant):
        try:
            owner = grant['owner']
            if (type(owner) is not dict or set(owner) != {'tenant', 'subject', 'workspace'}
                    or type(grant['generation']) is not int or grant['generation'] < 1):
                raise ProviderDenied('Workspace image owner unavailable.')
            binding = tuple(canonical_uuid(owner[name], ProviderDenied, 'Workspace image owner unavailable.')
                            for name in ('tenant', 'subject', 'workspace')) + (
                canonical_uuid(grant['run'], ProviderDenied, 'Workspace image owner unavailable.'), grant['generation'])
        except (KeyError, TypeError):
            raise ProviderDenied('Workspace image owner unavailable.') from None
        if self._binding is not None and self._binding != binding:
            raise ProviderDenied('Workspace image owner conflicts.')
        self._binding = binding

    def step(self, grant, call, stage, payload):
        self._bind(grant)
        if type(call) is not dict or call.get('name') != VISION_TOOL or type(call.get('id')) is not str:
            raise ProviderDenied('Tool is not workspace image inspection.')
        call_id, arguments = call['id'], call.get('arguments')
        if not valid_arguments(arguments):
            return self._refuse(call_id, 'invalid-arguments',
                'Image not prepared. Use image_url with a local workspace raster file, question, and optionally a valid crop.')
        if call_id in self._calls and self._calls[call_id] != arguments:
            raise ProviderDenied('Workspace image arguments conflict.')
        if call_id in self._images:
            raise ProviderDenied('Workspace image already completed.')
        if stage == 'begin' and call_id not in self.transfers and len(self._images) + len(self.transfers) >= IMAGE_COUNT:
            return self._refuse(call_id, 'image-limit', 'Image not prepared. At most four images are allowed per turn.')
        if stage == 'source-error':
            if payload != {'reason': 'source-unavailable'}:
                raise ProviderDenied('Invalid workspace image source result.')
            return self._refuse(call_id, 'source-unavailable',
                'Image not prepared. Check the local raster file and crop. '
                'Install missing native image dependencies in the workspace through its permitted package route.')
        self._calls[call_id] = deepcopy(arguments)
        # The transport is shared; the observed tool name remains vision_analyze.
        transfer = {**call, 'name': 'file.show', 'arguments': {'path': arguments['image_url']}}
        return super().step(grant, transfer, stage, payload)

    def complete_file(self, grant, call, data):
        self._bind(grant)
        try:
            width, height = png_dimensions(data)
        except ValueError:
            return {'outcome': 'refused', 'reason': 'invalid-image', 'guidance': (
                'Image not prepared. Supply a static PNG of at most 256 KiB and 1,024 pixels per side.')}
        arguments = self._calls[call['id']]
        result = {'outcome': 'ready', 'path': arguments['image_url'], 'media_type': 'image/png',
                  'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(), 'width': width, 'height': height,
                  'note': 'Prepared for your next model round. This is not visual analysis; inspect the image before answering.'}
        self._images[call['id']] = {'result': result, 'image': {
            'media_type': 'image/png', 'data': base64.b64encode(data).decode('ascii')}}
        return deepcopy(result)

    def execute(self, grant, request, call):
        self._bind(grant)
        return super().execute(grant, request, call)

    def images_for(self, grant, records):
        self._bind(grant)
        images, seen = {}, set()
        for item in records:
            record = item.get('record', {})
            call_id = record.get('tool_call_id')
            cached = self._images.get(call_id)
            if cached is None or record.get('type') != 'tool_result':
                continue
            if item.get('origin') != 'host-observed' or record.get('name') != VISION_TOOL or call_id in seen:
                raise ProviderDenied('Workspace image result conflicts.')
            try:
                matches = json.loads(record['content']) == cached['result']
            except (KeyError, TypeError, ValueError):
                matches = False
            if not matches:
                raise ProviderDenied('Workspace image result conflicts.')
            seen.add(call_id)
            images[call_id] = [deepcopy(cached['image'])]
        return images


def workspace_image_host_tools(executor):
    if not isinstance(executor, WorkspaceImageExecutor):
        raise ProviderDenied('Workspace image executor unavailable.')
    return {VISION_TOOL: {'declaration': VISION_DECLARATION, 'execute': executor.execute,
                         'action_class': 'connector', 'execution': 'guest-called', 'programmatic_read': False}}


class BrowserVisionImages:
    """ADR 0296: one turn's browser_vision screenshots, for its own model only.

    The browser tool caller takes each screenshot through the console; this holder
    keeps its PNG in memory for the provider input of the turn's later rounds.
    The tool result keeps the size and digest; no record keeps the pixels.
    A fifth call in the turn is refused before anything is sent to the browser."""

    def __init__(self, entry):
        from .browser_console import VISION_TOOL
        executor = getattr(entry.get('execute'), '__self__', None) if isinstance(entry, dict) else None
        if not callable(getattr(executor, 'take_image', None)):
            raise ProviderDenied('Browser screenshot executor unavailable.')
        self.entry, self.executor, self.name = entry, executor, VISION_TOOL
        self._images, self._calls, self._run = {}, 0, None

    def execute(self, grant, request, call):
        from .browser_console import browser_refusal
        run = grant.get('run') if isinstance(grant, dict) else None
        if self._run is not None and run != self._run:
            raise ProviderDenied('Browser screenshot owner conflicts.')
        self._run = run
        if self._calls >= IMAGE_COUNT:
            return browser_refusal('This turn has taken its four screenshots. Answer from the screenshots '
                                   'and page text already obtained. Nothing ran.')
        self._calls += 1
        content = self.entry['execute'](grant, request, call)
        data = self.executor.take_image(call['id'])
        if data is None:
            return content
        try:
            result = json.loads(content)
            matches = (result.get('outcome') == 'ready' and result.get('bytes') == len(data)
                       and result.get('sha256') == hashlib.sha256(data).hexdigest())
        except (TypeError, ValueError, AttributeError):
            matches = False
        if not matches:
            raise ProviderDenied('Browser screenshot result conflicts.')
        self._images[call['id']] = {'content': content, 'image': {
            'media_type': 'image/png', 'data': base64.b64encode(data).decode('ascii')}}
        return content

    def images_for(self, grant, records):
        if self._run is not None and grant.get('run') != self._run:
            raise ProviderDenied('Browser screenshot owner conflicts.')
        images, seen = {}, set()
        for item in records:
            record = item.get('record', {})
            cached = self._images.get(record.get('tool_call_id'))
            if cached is None or record.get('type') != 'tool_result':
                continue
            if (item.get('origin') != 'host-observed' or record.get('name') != self.name
                    or record['tool_call_id'] in seen or record.get('content') != cached['content']):
                raise ProviderDenied('Browser screenshot result conflicts.')
            seen.add(record['tool_call_id'])
            images[record['tool_call_id']] = [deepcopy(cached['image'])]
        return images


def browser_vision_tools(host_tools, profile):
    """ADR 0296 section 2: browser_vision for a model that reads images in tool results, or nothing.

    The browser tools must be declared under Hermes's names. A run whose routing policy allows only
    Ordinary tools never offers it."""
    from .browser_console import browser_vision_host_tools
    if getattr(profile, 'accepts_tool_images', False) is not True:
        return {}
    tools = browser_vision_host_tools(host_tools)
    if not tools:
        return {}
    (name, entry), = tools.items()
    holder = BrowserVisionImages({**entry})
    return {name: {**entry, 'execute': holder.execute}}
