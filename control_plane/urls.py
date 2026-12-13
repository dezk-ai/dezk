"""Root URL configuration for control_plane.

Tenancy domain routes live in ``tenancy.urls``; extension routes are appended
from ``control_plane.web_extensions`` after the core routes.
"""
from django.urls import include, path

from control_plane import web_extensions
from control_plane.web_templates import release_asset

urlpatterns = [
    path('web-assets/<str:release>/<path:name>', release_asset, name='web-release-asset'),
    path('', include('tenancy.urls')),
]
# docs/editions.md (amendment of 2026-11-26): the URL patterns of the web registry, after the open ones; none in the open edition.
urlpatterns += web_extensions.urlpatterns()

# Handles database availability failures from views and authentication middleware.
handler500 = 'control_plane.availability.server_error'
