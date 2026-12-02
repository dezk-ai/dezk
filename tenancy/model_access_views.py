import json
from django.http import Http404, JsonResponse
from django.core.exceptions import ValidationError
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from .capability_contract import Capability as C
from .model_access import current, save


@never_cache
@require_http_methods(['GET','POST'])
def model_access(request):
    from .views import selected
    actor=selected(request) if request.user.is_authenticated else None
    # One current authority read per request; `save` rechecks under its lock.
    from .capabilities import capabilities
    permissions=capabilities(actor) if actor is not None else frozenset()
    if actor is None or not (C.SECURITY in permissions or C.MODELS in permissions):
        raise Http404
    if request.method=='POST':
        if C.SECURITY not in permissions:
            raise Http404
        try:
            data=json.loads(request.body)
            if type(data) is not dict or set(data)!={'expected_revision','allowed_models','allowed_origins'}:
                raise ValidationError('Invalid model security request.')
            save(actor,**data)
        except (ValidationError,ValueError,TypeError) as exc:
            return JsonResponse({'error':' '.join(exc.messages) if isinstance(exc,ValidationError) else 'Invalid model security request.'},status=409)
    from .group_model_policy import model_choices
    policy=current(actor.organization)
    return JsonResponse({'revision':None if policy is None else policy.revision,
        'allowed_models':None if policy is None else policy.allowed_models,
        'allowed_origins':None if policy is None else policy.allowed_origins,
        'can_manage':C.SECURITY in permissions,
        'choices':model_choices(actor.organization,ignore_security=True)})
