"""Remove credentials from application request log messages.

A recovery link holds its credential in the path.
An invitation or an OAuth callback holds its credential in the query string, so the filter removes each query string.
This does not configure external proxy or mail-provider logging.
"""
import logging
import re

_LINK = re.compile(r'(/accounts/password/recovery/)[^/\s?]+/[^/\s?]+/')
_QUERY = re.compile(r'(/[^\s?"]*)\?[^\s"]*')


class RequestLogFilter(logging.Filter):
    def filter(self, record):
        message = record.getMessage()
        cleaned = _QUERY.sub(r'\1', _LINK.sub(r'\1[redacted]/', message))
        if cleaned != message:
            record.msg, record.args = cleaned, ()
        return True


def install():
    for name in ('django.server', 'django.request', 'tenancy.audit_sink'):
        logger = logging.getLogger(name)
        if not any(isinstance(item, RequestLogFilter) for item in logger.filters):
            logger.addFilter(RequestLogFilter())
