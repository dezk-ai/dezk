"""Session-aware reachability only; no page data or authority grant."""
from django.http import HttpResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .sign_in import api_login_required


@never_cache
@require_GET
@api_login_required
def probe(request):
    return HttpResponse(status=204)
