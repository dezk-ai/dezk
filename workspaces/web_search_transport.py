"""Host-relayed web search transports (ADR 0080).

Each transport sends one request to its provider's fixed origin over verified
TLS, with no redirect. The origin's name is resolved once, a private,
loopback, link-local or reserved answer is refused, and the connection goes
to a checked address (`pinned_connection`). The reply is read to a bound and
reduced to raw entries; the contract's `bound_result` cleans and bounds them
later.

Failures are closed labels (`SearchFailed`), and a request that was sent
but got no reply is `SearchOutcomeUnknown`. The key, the provider's text,
its headers and its body never leave this module. These checks are an
application guard, not an operating-system boundary.

Brave keeps its GET shape. Tavily reuses the pinned Hermes 0.21.5 search
payload and result-field mapping (`plugins/web/tavily/provider.py` at
`f97608f178d1ffeca59860195ab7da295f7c8e5f`, file SHA-256
`605c39ba5671421233b1bd1319c12dfd5b01b0c410e6e2ea7cedcf8fb7ec601f`).
That file is MIT, copyright 2025 Nous Research.
Exa follows the pinned Hermes 0.21.5 `plugins/web/exa/provider.py` (file SHA-256
`4e6a46e06b31678895e273236d8ee811455cc1ce0fa5f32f80161d230c21d92f`, MIT, copyright 2025
Nous Research): search with highlights, joined as the description, and page text for
extract. That file calls the exa-py SDK; this module sends the same requests over HTTP to
Exa's documented `/search` and `/contents` endpoints.
Perplexity follows the pinned Hermes 0.21.5 `plugins/web/perplexity/provider.py` (file
SHA-256 `d8245df9dc3b9e18b1cc1d78e05e15239a2843da38d5b63e9a5279e78a535ce2`, MIT, copyright
2025 Nous Research) search request and `snippet` mapping, at the fixed origin only: the
`PERPLEXITY_BASE_URL` override is not copied, and neither is its query-snippet extract.
Parallel follows the pinned Hermes 0.21.5 `plugins/web/parallel/provider.py` (file SHA-256
`438ba1b62141fda9d18acb749ced65aeec5a8a70364ae591724d3be329a207df`, MIT, copyright 2025
Nous Research) mapping: excerpts as the description, full content for extract. That file
calls the beta SDK; this module calls the documented v1 `/v1/search` and `/v1/extract`
endpoints, whose modes and `max_results` placement differ from the beta.
SearXNG reuses the pinned Hermes 0.21.5 request and field mapping
(`plugins/web/searxng/provider.py` at the same commit, file SHA-256
`cd1906f7bc2406ebbc5bbc0b621e2fa2145eb6318d1332882f73c4e70c1186e0`, MIT,
copyright 2025 Nous Research); its origin and addresses are the install's
operator entry (ADR 0080 amendment 2026-11-12).
This module does not import them.
Local changes: the checked-address client replaces httpx; the key is an
argument, never an environment variable; keyless mode, query logs and provider
error text are absent. `docs/web-search-provider-matrix.md`
records the update procedure.
"""
import http.client
import json
import ssl
from urllib.parse import urlencode, urlsplit

from .connector_service import TransportFailed
from .pinned_connection import connection, destinations
from .web_search_contract import EXTRACT_CHARS, MAX_LIMIT, PROVIDERS, QUERY_BYTES, SearchFailed, SearchOutcomeUnknown

CONFIGURATION_FIELDS = frozenset({'origin', 'ca', 'pinned', 'timeout'})
DEZK_TOKEN_PREFIX = 'dezk_gw_'
RESPONSE_LIMIT = 1024 * 1024
KEY_LIMIT = 512
# 402 is a used-up plan or credit (Exa): the company must fix its key's plan.
STATUS_LABELS = {401: 'credential-expired', 402: 'credential-expired', 403: 'credential-expired', 429: 'throttled',
                 400: 'denied', 422: 'denied'}
USER_AGENT = 'agent-platform-web-search/1'


def configure(config, provider):
    """The closed origin, pin, timeout and trust store for one provider.
    A provider without a fixed origin (SearXNG) needs an origin and pinned addresses."""
    config = {} if config is None else config
    if type(config) is not dict or set(config) - CONFIGURATION_FIELDS:
        raise ValueError('Invalid web search transport configuration.')
    origin = config.get('origin', PROVIDERS[provider].origin)
    pinned = config.get('pinned', [])
    if (type(pinned) is not list or any(type(item) is not str or not item for item in pinned)
            or len(pinned) > 16):
        raise ValueError('Invalid web search transport addresses.')
    if origin != PROVIDERS[provider].origin and not pinned:
        raise ValueError('A web search origin other than the provider\'s needs pinned addresses.')
    parts = urlsplit(origin) if type(origin) is str else None
    if (parts is None or parts.scheme != 'https' or not parts.hostname or parts.path not in ('', '/')
            or parts.query or parts.fragment or parts.username or parts.password):
        raise ValueError('Invalid web search origin.')
    timeout = config.get('timeout', 10)
    if type(timeout) not in (int, float) or not 1 <= timeout <= 30:
        raise ValueError('Invalid web search timeout.')
    ca = config.get('ca')
    if ca is not None and (type(ca) is not str or not ca):
        raise ValueError('Invalid web search trust store.')
    context = ssl.create_default_context(cafile=ca)
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return parts.hostname, parts.port or 443, frozenset(pinned), float(timeout), context


def checked_key(key):
    if (type(key) is not bytes or not 1 <= len(key) <= KEY_LIMIT
            or not all(0x21 <= byte <= 0x7e for byte in key)):
        raise SearchFailed('credential-expired')
    return key.decode('ascii')


def checked_call(query, limit):
    if (type(query) is not str or not query or len(query.encode('utf-8')) > QUERY_BYTES
            or type(limit) is not int or not 1 <= limit <= MAX_LIMIT):
        raise SearchFailed('denied')


def exchange(transport, method, target, headers, body=None):
    """One request. A failure before the send is `provider-failed`. A failure
    after the send is `unknown`. Redirects are not followed."""
    try:
        resolved = destinations(transport.host, transport.pinned, allow_private=False)
    except TransportFailed:
        raise SearchFailed('provider-failed') from None
    link = connection(transport, resolved=resolved)
    try:
        try:
            link.connect()
        except (OSError, ssl.SSLError, http.client.HTTPException):
            raise SearchFailed('provider-failed') from None
        try:
            link.request(method, target, body=body, headers=headers)
            response = link.getresponse()
            status = response.status
            payload = response.read(RESPONSE_LIMIT + 1)
        except (OSError, ssl.SSLError, http.client.HTTPException):
            raise SearchOutcomeUnknown() from None
    finally:
        link.close()
    if status != 200:
        raise SearchFailed(STATUS_LABELS.get(status, 'provider-failed'))
    if len(payload) > RESPONSE_LIMIT:
        raise SearchFailed('provider-failed')
    return payload


def _entries(items, description):
    return [{'url': item.get('url'), 'title': item.get('title'), 'description': item.get(description)}
            for item in items[:MAX_LIMIT * 2] if type(item) is dict]


class BraveTransport:
    """`search(query, limit, key)` against the Brave Search API.

    `origin`, `ca` and `pinned` exist for a local fake server: an origin other
    than the provider's own is accepted only with pinned addresses.
    """
    provider = 'brave'
    tls = True
    allow_private = False

    def __init__(self, config=None):
        self.host, self.port, self.pinned, self.timeout, self.context = configure(config, self.provider)

    def search(self, query, limit, key):
        checked_call(query, limit)
        token = checked_key(key)
        path = '/res/v1/web/search?' + urlencode({'q': query, 'count': limit})
        body = exchange(self, 'GET', path, {
            'Accept': 'application/json', 'X-Subscription-Token': token, 'User-Agent': USER_AGENT})
        try:
            value = json.loads(body.decode('utf-8'))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise SearchFailed('provider-failed') from None
        if type(value) is not dict:
            raise SearchFailed('provider-failed')
        web = value.get('web')
        if web is None:
            return []
        results = web.get('results') if type(web) is dict else None
        if type(results) is not list:
            raise SearchFailed('provider-failed')
        return _entries(results, 'description')


class TavilyTransport:
    """`search(query, limit, key)` against the Tavily Search API.

    The JSON body is the pinned Hermes search payload: `query`, `max_results`,
    `include_raw_content` false and `include_images` false. `results[].content`
    becomes the raw description. The key travels only in `Authorization`.
    """
    provider = 'tavily'
    tls = True
    allow_private = False

    def __init__(self, config=None):
        self.host, self.port, self.pinned, self.timeout, self.context = configure(config, self.provider)

    def search(self, query, limit, key):
        checked_call(query, limit)
        token = checked_key(key)
        payload = json.dumps({'query': query, 'max_results': limit, 'include_raw_content': False,
                              'include_images': False}, separators=(',', ':')).encode('utf-8')
        body = exchange(self, 'POST', '/search', {
            'Accept': 'application/json', 'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + token, 'User-Agent': USER_AGENT}, payload)
        try:
            value = json.loads(body.decode('utf-8'))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise SearchFailed('provider-failed') from None
        if type(value) is not dict:
            raise SearchFailed('provider-failed')
        results = value.get('results')
        if results is None:
            return []
        if type(results) is not list:
            raise SearchFailed('provider-failed')
        return _entries(results, 'content')

    def extract(self, urls, key):
        """ADR 0259: the pinned Hermes extract payload. Tavily fetches each page, so the host
        makes no request to a URL. `results[].raw_content` becomes the page text."""
        token = checked_key(key)
        payload = json.dumps({'urls': urls, 'include_images': False}, separators=(',', ':')).encode('utf-8')
        body = exchange(self, 'POST', '/extract', {
            'Accept': 'application/json', 'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + token, 'User-Agent': USER_AGENT}, payload)
        try:
            value = json.loads(body.decode('utf-8'))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise SearchFailed('provider-failed') from None
        results = value.get('results') if type(value) is dict else None
        if type(results) is not list:
            raise SearchFailed('provider-failed')
        return [{'url': item.get('url'), 'title': item.get('title'), 'content': item.get('raw_content')}
                for item in results if type(item) is dict]


def _json_object(body):
    try:
        value = json.loads(body.decode('utf-8'))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise SearchFailed('provider-failed') from None
    if type(value) is not dict:
        raise SearchFailed('provider-failed')
    return value


def _joined(item, field, separator=' '):
    """A provider's list of text parts (Exa highlights, Parallel excerpts) as one string;
    None when the field is malformed."""
    parts = item.get(field) or []
    if type(parts) is not list:
        return None
    return separator.join(part for part in parts if type(part) is str)


class _ApiKeyJSON:
    """A JSON POST to the provider's fixed origin, with the company key only in `x-api-key`."""
    tls = True
    allow_private = False

    def __init__(self, config=None):
        self.host, self.port, self.pinned, self.timeout, self.context = configure(config, self.provider)

    def _post(self, path, payload, key):
        token = checked_key(key)
        return _json_object(exchange(self, 'POST', path, {
            'Accept': 'application/json', 'Content-Type': 'application/json', 'x-api-key': token,
            'User-Agent': USER_AGENT}, json.dumps(payload, separators=(',', ':')).encode('utf-8')))


def _results(value):
    results = value.get('results', [])
    if type(results) is not list:
        raise SearchFailed('provider-failed')
    return [item for item in results if type(item) is dict]


class ExaTransport(_ApiKeyJSON):
    """`search(query, limit, key)` and `extract(urls, key)` against the Exa API.

    Search asks for `highlights`, and they become the raw description, as in Hermes.
    Extract asks for page `text`, at most EXTRACT_CHARS characters a page; Exa fetches
    each page, so the host makes no request to a URL. The key travels only in `x-api-key`.
    """
    provider = 'exa'

    def search(self, query, limit, key):
        checked_call(query, limit)
        value = self._post('/search', {'query': query, 'numResults': limit, 'type': 'auto',
                                       'contents': {'highlights': True}}, key)
        return [{'url': item.get('url'), 'title': item.get('title'), 'description': _joined(item, 'highlights')}
                for item in _results(value)[:MAX_LIMIT * 2]]

    def extract(self, urls, key):
        value = self._post('/contents', {'urls': urls, 'text': {'maxCharacters': EXTRACT_CHARS}}, key)
        if type(value.get('results')) is not list:
            raise SearchFailed('provider-failed')
        return [{'url': item.get('url'), 'title': item.get('title'), 'content': item.get('text')}
                for item in _results(value)]


class ParallelTransport(_ApiKeyJSON):
    """`search(query, limit, key)` and `extract(urls, key)` against the Parallel v1 API.

    Search sends the query as the objective and as the one search query, in `advanced` mode
    (the API default), with `max_results`; the excerpts become the raw description, as in
    Hermes. Extract asks for full content, at most EXTRACT_CHARS characters a page, and falls
    back to the excerpts. Parallel fetches each page, so the host makes no request to a URL.
    """
    provider = 'parallel'

    def search(self, query, limit, key):
        checked_call(query, limit)
        value = self._post('/v1/search', {'objective': query, 'search_queries': [query], 'mode': 'advanced',
                                          'advanced_settings': {'max_results': limit}}, key)
        return [{'url': item.get('url'), 'title': item.get('title'), 'description': _joined(item, 'excerpts')}
                for item in _results(value)[:MAX_LIMIT * 2]]

    def extract(self, urls, key):
        value = self._post('/v1/extract', {'urls': urls, 'advanced_settings': {
            'full_content': {'max_chars_per_result': EXTRACT_CHARS}}}, key)
        if type(value.get('results')) is not list:
            raise SearchFailed('provider-failed')
        return [{'url': item.get('url'), 'title': item.get('title'),
                 'content': item.get('full_content') or _joined(item, 'excerpts', '\n\n')}
                for item in _results(value)]


class PerplexityTransport:
    """`search(query, limit, key)` against the Perplexity Search API (`POST /search`).

    The body is the pinned Hermes one: `query`, `max_results` and `search_context_size` low,
    which keeps each `snippet` at description length. `results[].snippet` becomes the raw
    description. The key travels only in `Authorization`. There is no extract: Perplexity's
    page route returns query passages, not the page.
    """
    provider = 'perplexity'
    tls = True
    allow_private = False

    def __init__(self, config=None):
        self.host, self.port, self.pinned, self.timeout, self.context = configure(config, self.provider)

    def search(self, query, limit, key):
        checked_call(query, limit)
        token = checked_key(key)
        payload = json.dumps({'query': query, 'max_results': limit, 'search_context_size': 'low'},
                             separators=(',', ':')).encode('utf-8')
        value = _json_object(exchange(self, 'POST', '/search', {
            'Accept': 'application/json', 'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + token, 'User-Agent': USER_AGENT}, payload))
        results = value.get('results', [])
        if type(results) is not list:
            raise SearchFailed('provider-failed')
        return _entries(results, 'snippet')


def _score(item):
    score = item.get('score')
    return float(score) if type(score) in (int, float) and score == score else 0.0


class SearXNGTransport:
    """`search(query, limit, key)` against the install's SearXNG instance; `key` is None.

    The request is the pinned Hermes one: GET `/search` with `q`, `format=json` and
    `pageno=1`. `results[]` is sorted by `score`, highest first, and cut to `limit`;
    `content` becomes the raw description. The connection goes only to the operator's
    pinned addresses, which may be private; every other private address is refused.
    """
    provider = 'searxng'
    tls = True
    allow_private = False

    def __init__(self, config):
        self.host, self.port, self.pinned, self.timeout, self.context = configure(config, self.provider)

    def search(self, query, limit, key):
        checked_call(query, limit)
        if key is not None:
            raise SearchFailed('denied')
        path = '/search?' + urlencode({'q': query, 'format': 'json', 'pageno': 1})
        body = exchange(self, 'GET', path, {'Accept': 'application/json', 'User-Agent': USER_AGENT})
        try:
            value = json.loads(body.decode('utf-8'))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise SearchFailed('provider-failed') from None
        # As in Hermes, a JSON reply without `results` is no result.
        results = value.get('results', []) if type(value) is dict else None
        if type(results) is not list:
            raise SearchFailed('provider-failed')
        ranked = sorted((item for item in results if type(item) is dict), key=_score, reverse=True)
        return _entries(ranked[:limit], 'content')


class DezkSearchTransport:
    """`search(query, limit, key)` against Dezk Managed AI `POST /v1/search`."""
    provider = 'dezk'
    tls = True
    allow_private = False
    takes_headers = True

    def __init__(self, config=None):
        self.host, self.port, self.pinned, self.timeout, self.context = configure(config, self.provider)

    def search(self, query, limit, key, headers=None):
        checked_call(query, limit)
        token = checked_key(key)
        if not token.startswith(DEZK_TOKEN_PREFIX):
            raise SearchFailed('credential-expired')
        payload = json.dumps({'query': query, 'limit': limit}, separators=(',', ':')).encode('utf-8')
        value = _json_object(exchange(self, 'POST', '/v1/search', {
            **(headers or {}), 'Accept': 'application/json', 'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + token, 'User-Agent': USER_AGENT}, payload))
        data = value.get('data')
        web_items = data.get('web') if type(data) is dict else None
        if type(web_items) is not list:
            raise SearchFailed('provider-failed')
        return _entries(web_items, 'description')
