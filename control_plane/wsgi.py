"""
WSGI config for control_plane project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/5.2/howto/deployment/wsgi/
"""

import os

from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.wsgi import get_wsgi_application
from control_plane import dezk_env

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'control_plane.settings')
dezk_env.setdefault('DEZK_SERVING', '1')


def _require_serving_settings():
    """Refuse settings that declare that they do not serve requests (``SERVES_REQUESTS = False``), also when they
    were loaded before this import. An application guard before any database use."""
    from django.conf import settings
    from django.core.exceptions import ImproperlyConfigured
    if not getattr(settings, 'SERVES_REQUESTS', True):
        raise ImproperlyConfigured('These settings cannot serve requests.')


_require_serving_settings()

application = get_wsgi_application()

# Audit 18 (N18-TA-1): the web process of a tree with extensions that lacks a view module that a guard reads
# (control_plane.web_extensions.GUARD_VIEWS) does not start, so no guard takes the open answer. Only the web entry
# points run it, so another process of the tree (content, authority, migrate) never loads the view modules.
from control_plane.web_extensions import check_views  # noqa: E402

check_views()

# The service entry: `/static/` answers through the same handler as `runserver --insecure`.
static_application = StaticFilesHandler(application)
