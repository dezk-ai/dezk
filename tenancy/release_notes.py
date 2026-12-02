"""Signed-in product updates; installer-specific notes remain in the client catalog."""

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .views import selected


@never_cache
@login_required
@require_GET
def updates(request):
    member = selected(request)
    if member is None:
        raise Http404
    return render(request, 'tenancy/updates.html', {'selected': member})
