"""Fast-path secret redactor for guest tool outputs.

Scrubs common API keys, PEM private keys, Bearer/JWT tokens, sensitive URL query
parameters, and explicit secret assignments before tool output is spilled to
disk or returned to the model. Clean text returns the original string object
without running the full pattern list.
"""
import re

REDACTED = '[REDACTED]'

_FAST_TRIGGER = re.compile(
    r'(?:PRIVATE KEY|sk-|sk_live_|rk_live_|xai-|AKIA|ASIA|gh[pousr]_|github_pat_|glpat-|'
    r'xox[baprs]-|AIza|eyJ)|'
    r'(?i:Bearer\s|'
    r'access_token=|api_key=|apikey=|client_secret=|x-amz-signature=|x-amz-security-token=|'
    r'token=|secret=|password=|sig=|signature=|'
    r'API_KEY\s*[:=]|SECRET_KEY\s*[:=]|SECRET_ACCESS_KEY\s*[:=]|'
    r'AUTH_TOKEN\s*[:=]|ACCESS_TOKEN\s*[:=]|PRIVATE_KEY\s*[:=]|CLIENT_SECRET\s*[:=]|'
    r'PASSWORD\s*[:=]|TOKEN\s*[:=])'
)

_PEM_PRIVATE_KEY = re.compile(
    r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z0-9 ]*PRIVATE KEY-----'
)

_VENDOR_TOKENS = (
    re.compile(r'\bsk-(?:ant-[A-Za-z0-9_-]{20,}|proj-[A-Za-z0-9_-]{20,}|[A-Za-z0-9]{20,})\b'),
    re.compile(r'\b[sr]k_live_[A-Za-z0-9]{16,}\b'),
    re.compile(r'\bxai-[A-Za-z0-9_-]{20,}\b'),
    re.compile(r'\b(?:AKIA|ASIA)[0-9A-Z]{16}\b'),
    re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{22,})\b'),
    re.compile(r'\bglpat-[A-Za-z0-9_-]{20,}\b'),
    re.compile(r'\bxox[baprs]-[A-Za-z0-9-]{10,}\b'),
    re.compile(r'\bAIza[0-9A-Za-z_-]{35}\b'),
)

_BEARER_TOKEN = re.compile(r'(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]{20,}')
_BARE_JWT = re.compile(r'\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b')
_QUERY_SECRET = re.compile(
    r'(?i)([?&](?:access_token|api_key|apikey|token|secret|password|client_secret|'
    r'x-amz-signature|x-amz-security-token|sig|signature)=)([^&\s"\'<>]+)'
)
_SECRET_ASSIGNMENT = re.compile(
    r'(?i)(?<![?&])\b((?:[A-Z][A-Z0-9_]*_)?(?:API_KEY|SECRET_KEY|SECRET_ACCESS_KEY|AUTH_TOKEN|'
    r'ACCESS_TOKEN|PRIVATE_KEY|CLIENT_SECRET|PASSWORD|TOKEN)\s*[:=]\s*)'
    r'(?:(["\'])([^"\'\r\n]{8,})\2|([^\s"\'`;,.)&]{8,})(?=$|[\s;,)]))'
)


def _replace_query_secret(match: re.Match) -> str:
    value = match.group(2)
    if value == REDACTED:
        return match.group(0)
    return f'{match.group(1)}{REDACTED}'


def _replace_assignment(match: re.Match) -> str:
    prefix = match.group(1)
    quote = match.group(2)
    if quote is not None:
        value = match.group(3)
        if value == REDACTED:
            return match.group(0)
        return f'{prefix}{quote}{REDACTED}{quote}'
    value = match.group(4)
    if value == REDACTED or ('.' in value and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+', value)):
        return match.group(0)
    return f'{prefix}{REDACTED}'


def redact_secrets(text: str) -> str:
    """Return `text` with recognized secrets replaced by `[REDACTED]`.

    Uses a fast combined trigger check so clean strings return immediately as
    the original object.
    """
    if not isinstance(text, str) or not text or _FAST_TRIGGER.search(text) is None:
        return text
    cleaned = _PEM_PRIVATE_KEY.sub(REDACTED, text)
    for pattern in _VENDOR_TOKENS:
        cleaned = pattern.sub(REDACTED, cleaned)
    cleaned = _BEARER_TOKEN.sub(r'\1' + REDACTED, cleaned)
    cleaned = _BARE_JWT.sub(REDACTED, cleaned)
    cleaned = _QUERY_SECRET.sub(_replace_query_secret, cleaned)
    cleaned = _SECRET_ASSIGNMENT.sub(_replace_assignment, cleaned)
    return cleaned


def redact_json_strings(value):
    """Recursively scrub all string values in nested dicts and lists."""
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, list):
        return [redact_json_strings(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_json_strings(item) for key, item in value.items()}
    return value
