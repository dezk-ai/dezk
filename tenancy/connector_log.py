"""Trusted launcher socket/UID configuration for connector log reads."""
from django.conf import settings


def configured_peer(provider):
    path = settings.CONNECTOR_CALL_LOG_SOCKETS.get(provider)
    uid = settings.CONNECTOR_CALL_LOG_UIDS.get(provider)
    if not path or type(path) is not str or type(uid) is not int or not 0 <= uid < 2**32-1:
        return None
    return path, uid
