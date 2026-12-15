"""Pure-stdlib AWS Signature Version 4 signing, host/credential checks, and STS AssumeRole."""

from datetime import datetime, timezone
import hashlib
import hmac
import http.client
import json
import re
import ssl
from urllib.parse import parse_qsl, quote, unquote, urlencode
import xml.etree.ElementTree as ET

BEDROCK_REGION_RE = re.compile(r'^[a-z]{2}(?:-[a-z]+)+-[0-9]$')
_ROLE_ARN_RE = re.compile(r'^arn:aws(?:-[a-z]+)*:iam::[0-9]{12}:role/[A-Za-z0-9_+=,.@/-]{1,512}$')
_CREDENTIAL_FIELDS = frozenset({
    'mode', 'access_key_id', 'secret_access_key', 'session_token', 'role_arn', 'external_id',
})
_STS_RESPONSE_LIMIT = 64 * 1024


def parse_bedrock_host(host):
    """Validate an AWS Bedrock Runtime hostname and return (region, control_host)."""
    if not isinstance(host, str) or not host or not host.isascii():
        raise ValueError('Unsupported AWS Bedrock runtime host.')
    if host.startswith('bedrock-runtime-fips.') and host.endswith('.amazonaws.com'):
        region = host[len('bedrock-runtime-fips.'):-len('.amazonaws.com')]
        prefix, suffix = 'bedrock-fips', 'amazonaws.com'
    elif host.startswith('bedrock-runtime.') and host.endswith('.amazonaws.com.cn'):
        region = host[len('bedrock-runtime.'):-len('.amazonaws.com.cn')]
        prefix, suffix = 'bedrock', 'amazonaws.com.cn'
    elif host.startswith('bedrock-runtime.') and host.endswith('.amazonaws.com'):
        region = host[len('bedrock-runtime.'):-len('.amazonaws.com')]
        prefix, suffix = 'bedrock', 'amazonaws.com'
    else:
        raise ValueError('Unsupported AWS Bedrock runtime host.')
    if not BEDROCK_REGION_RE.fullmatch(region):
        raise ValueError('Unsupported AWS Bedrock region.')
    return region, f'{prefix}.{region}.{suffix}'


def sts_host_for_bedrock_host(host):
    """Return the STS endpoint hostname in the same AWS partition (and FIPS mode) as ``host``."""
    region, _ = parse_bedrock_host(host)
    # GovCloud STS endpoints (sts.us-gov-*.amazonaws.com) are already FIPS-validated.
    prefix = 'sts-fips' if (host.startswith('bedrock-runtime-fips.') and not region.startswith('us-gov-')) else 'sts'
    suffix = 'amazonaws.com.cn' if host.endswith('.amazonaws.com.cn') else 'amazonaws.com'
    return f'{prefix}.{region}.{suffix}'


def _printable_token(value, *, min_len, max_len):
    return (isinstance(value, str) and min_len <= len(value) <= max_len
            and all(33 <= ord(c) <= 126 for c in value))


def parse_bedrock_credential(raw_secret):
    """Parse and validate a JSON AWS Bedrock credential without echoing secrets."""
    if (not isinstance(raw_secret, str) or not raw_secret
            or len(raw_secret.encode('utf-8', 'surrogatepass')) > 4096
            or any(ord(c) < 32 or ord(c) > 126 for c in raw_secret)):
        raise ValueError('Invalid Bedrock credential.')
    try:
        data = json.loads(raw_secret)
    except ValueError:
        raise ValueError('Invalid Bedrock credential.') from None
    if not isinstance(data, dict) or set(data) - _CREDENTIAL_FIELDS:
        raise ValueError('Invalid Bedrock credential.')
    if data.get('mode') != 'access_key':
        raise ValueError('Invalid Bedrock credential.')
    access_key_id = data.get('access_key_id')
    secret_access_key = data.get('secret_access_key')
    if not _printable_token(access_key_id, min_len=16, max_len=128):
        raise ValueError('Invalid Bedrock credential.')
    if not _printable_token(secret_access_key, min_len=1, max_len=1024):
        raise ValueError('Invalid Bedrock credential.')
    session_token = data.get('session_token')
    if session_token is not None and not _printable_token(session_token, min_len=1, max_len=4096):
        raise ValueError('Invalid Bedrock credential.')
    role_arn = data.get('role_arn')
    if role_arn is not None and (
            not _printable_token(role_arn, min_len=20, max_len=2048)
            or '..' in role_arn or _ROLE_ARN_RE.fullmatch(role_arn) is None):
        raise ValueError('Invalid Bedrock credential.')
    external_id = data.get('external_id')
    if external_id is not None:
        if (role_arn is None or not isinstance(external_id, str)
                or not 2 <= len(external_id) <= 1224
                or any(ord(c) < 32 or ord(c) > 126 for c in external_id)):
            raise ValueError('Invalid Bedrock credential.')
    return {
        'mode': 'access_key',
        'access_key_id': access_key_id,
        'secret_access_key': secret_access_key,
        'session_token': session_token,
        'role_arn': role_arn,
        'external_id': external_id,
    }


def _hmac_sha256(key, message):
    return hmac.new(key, message.encode('utf-8'), hashlib.sha256).digest()


def _canonical_uri(path):
    if not path or path == '/':
        return '/'
    return '/'.join(quote(quote(unquote(seg), safe=''), safe='') if seg else '' for seg in path.split('/'))


def _canonical_query(query):
    if not query:
        return ''
    if isinstance(query, str):
        pairs = parse_qsl(query.lstrip('?'), keep_blank_values=True)
    elif isinstance(query, dict):
        pairs = list(query.items())
    else:
        pairs = list(query)
    encoded = sorted((quote(str(k), safe=''), quote(str(v), safe='')) for k, v in pairs)
    return '&'.join(f'{k}={v}' for k, v in encoded)


def sign_request(method, host, path, query, headers, body_bytes, *,
                 region, service, access_key_id, secret_access_key,
                 session_token=None, now=None):
    """Sign an AWS HTTP request with SigV4 (double-URI-encoded canonical URI)."""
    if now is None:
        utc_now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        utc_now = now.replace(tzinfo=timezone.utc)
    else:
        utc_now = now.astimezone(timezone.utc)
    amz_date = utc_now.strftime('%Y%m%dT%H%M%SZ')
    date_stamp = utc_now.strftime('%Y%m%d')
    payload_hash = hashlib.sha256(body_bytes).hexdigest()

    result_headers = {str(k): str(v) for k, v in (headers or {}).items()}
    canon_map = {k.lower(): ' '.join(v.strip().split()) for k, v in result_headers.items()}
    canon_map['host'] = host.lower()
    canon_map['x-amz-date'] = amz_date
    canon_map['x-amz-content-sha256'] = payload_hash
    if session_token:
        canon_map['x-amz-security-token'] = session_token

    signed_names = sorted(canon_map)
    canonical_headers = ''.join(f'{name}:{canon_map[name]}\n' for name in signed_names)
    signed_headers = ';'.join(signed_names)

    canonical_request = '\n'.join((
        method.upper(),
        _canonical_uri(path),
        _canonical_query(query),
        canonical_headers,
        signed_headers,
        payload_hash,
    ))
    credential_scope = f'{date_stamp}/{region}/{service}/aws4_request'
    string_to_sign = '\n'.join((
        'AWS4-HMAC-SHA256',
        amz_date,
        credential_scope,
        hashlib.sha256(canonical_request.encode('utf-8')).hexdigest(),
    ))

    k_date = _hmac_sha256(('AWS4' + secret_access_key).encode('utf-8'), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    k_signing = _hmac_sha256(k_service, 'aws4_request')
    signature = hmac.new(k_signing, string_to_sign.encode('utf-8'), hashlib.sha256).hexdigest()

    result_headers['x-amz-date'] = amz_date
    result_headers['x-amz-content-sha256'] = payload_hash
    if session_token:
        result_headers['x-amz-security-token'] = session_token
    result_headers['Authorization'] = (
        f'AWS4-HMAC-SHA256 Credential={access_key_id}/{credential_scope}, '
        f'SignedHeaders={signed_headers}, Signature={signature}'
    )
    return result_headers


def _sts_request_parts(access_key_id, secret_access_key, *, region, role_arn,
                       external_id=None, session_token=None, sts_host=None,
                       session_name='dezk-bedrock', now=None):
    target_host = sts_host or f"sts.{region}.{'amazonaws.com.cn' if region.startswith('cn-') else 'amazonaws.com'}"
    params = [
        ('Action', 'AssumeRole'),
        ('Version', '2011-06-15'),
        ('RoleArn', role_arn),
        ('RoleSessionName', session_name),
    ]
    if external_id is not None:
        params.append(('ExternalId', external_id))
    body_bytes = urlencode(params).encode('utf-8')
    headers = sign_request(
        'POST', target_host, '/', '',
        {'content-type': 'application/x-www-form-urlencoded; charset=utf-8'},
        body_bytes, region=region, service='sts',
        access_key_id=access_key_id, secret_access_key=secret_access_key,
        session_token=session_token, now=now,
    )
    return target_host, body_bytes, headers


def _parse_assume_role_xml(data):
    if not isinstance(data, bytes) or not data or len(data) > _STS_RESPONSE_LIMIT:
        raise ValueError('STS AssumeRole failed.')
    lowered = data.lower()
    if b'<!doctype' in lowered or b'<!entity' in lowered:
        raise ValueError('STS AssumeRole failed.')
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise ValueError('STS AssumeRole failed.') from None

    def tag_name(elem):
        return elem.tag.split('}', 1)[-1]

    creds = None
    for elem in root.iter():
        if tag_name(elem) == 'Credentials':
            creds = elem
            break
    if creds is None:
        raise ValueError('STS AssumeRole failed.')
    values = {tag_name(child): (child.text or '').strip() for child in creds}
    access_key = values.get('AccessKeyId', '')
    secret_key = values.get('SecretAccessKey', '')
    token = values.get('SessionToken', '')
    expiration_raw = values.get('Expiration', '')
    if not access_key or not secret_key or not token or not expiration_raw:
        raise ValueError('STS AssumeRole failed.')
    try:
        iso = expiration_raw[:-1] + '+00:00' if expiration_raw.endswith('Z') else expiration_raw
        expires_at = datetime.fromisoformat(iso)
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        expiration = expires_at.timestamp()
    except ValueError:
        raise ValueError('STS AssumeRole failed.') from None
    return {
        'access_key_id': access_key,
        'secret_access_key': secret_key,
        'session_token': token,
        'expiration': expiration,
    }


def assume_role_sync(access_key_id, secret_access_key, *, region, role_arn,
                     external_id=None, session_token=None, sts_host=None,
                     session_name='dezk-bedrock', timeout=10, now=None):
    """Synchronously exchange base AWS credentials for STS AssumeRole credentials."""
    target_host, body_bytes, headers = _sts_request_parts(
        access_key_id, secret_access_key, region=region, role_arn=role_arn,
        external_id=external_id, session_token=session_token, sts_host=sts_host,
        session_name=session_name, now=now,
    )
    connection = http.client.HTTPSConnection(
        target_host, 443, context=ssl.create_default_context(), timeout=timeout,
    )
    try:
        connection.request('POST', '/', body=body_bytes, headers=headers)
        response = connection.getresponse()
        data = response.read(_STS_RESPONSE_LIMIT + 1)
    finally:
        connection.close()
    if response.status != 200 or len(data) > _STS_RESPONSE_LIMIT:
        raise ValueError('STS AssumeRole failed.')
    return _parse_assume_role_xml(data)


async def assume_role_async(access_key_id, secret_access_key, *, region, role_arn,
                            external_id=None, session_token=None, sts_host=None,
                            session_name='dezk-bedrock', timeout=10, now=None):
    """Asynchronously exchange base AWS credentials for STS AssumeRole credentials."""
    import aiohttp

    target_host, body_bytes, headers = _sts_request_parts(
        access_key_id, secret_access_key, region=region, role_arn=role_arn,
        external_id=external_id, session_token=session_token, sts_host=sts_host,
        session_name=session_name, now=now,
    )
    client_timeout = aiohttp.ClientTimeout(total=timeout, connect=min(5, timeout))
    async with aiohttp.ClientSession(
            timeout=client_timeout, trust_env=False, cookie_jar=aiohttp.DummyCookieJar()) as session:
        async with session.post(f'https://{target_host}/', data=body_bytes, headers=headers,
                                ssl=ssl.create_default_context(), allow_redirects=False) as response:
            if response.status != 200:
                raise ValueError('STS AssumeRole failed.')
            chunks, total = [], 0
            async for chunk in response.content.iter_chunked(8192):
                total += len(chunk)
                if total > _STS_RESPONSE_LIMIT:
                    raise ValueError('STS AssumeRole failed.')
                chunks.append(chunk)
            data = b''.join(chunks)
    return _parse_assume_role_xml(data)
