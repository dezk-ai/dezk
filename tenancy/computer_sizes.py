"""Administrator-assigned computer sizes (ADR 0139).

A company has a default size, and an administrator may give any member their
own size. Both views and both writers require the computer_sizes.manage
capability (C.SIZES, "Set computer sizes") on the current active membership.
tenancy/capabilities.py maps roles to capabilities and is the only record of
which roles carry it (ADR 0149). On the current role model, which a new company
starts on, the Security administrator role alone does not carry it.

A member without their own size follows the default, so a default change moves
them too. A change applies at the member computer's next cold start: the host
asks the control plane through the endpoint registry when a computer boots.
Every change is an immutable record.

The catalog is closed; no administrator, member, bot, or guest supplies memory
or CPU numbers. These are control-plane application guards; Firecracker's
configured guest size and the host cgroup are the operating-system controls.
"""
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .models import ComputerSize, ComputerSizeChange, Membership
from .capabilities import require
from .capability_contract import Capability as C

# What each size gives the member computer, as the host's member size catalog runs it.
# The workspace disk grows on an upgrade and never shrinks (ADR 0139 amendment 2026-10-15).
CATALOG = {
    ComputerSize.SMALL: {'memory_gib': 4, 'vcpus': 4, 'disk_gib': 20},
    ComputerSize.MEDIUM: {'memory_gib': 8, 'vcpus': 4, 'disk_gib': 40},
    ComputerSize.LARGE: {'memory_gib': 16, 'vcpus': 8, 'disk_gib': 80},
}
APPLIES = ('A change applies the next time the computer starts from cold. '
           'Open windows and unsaved work in that computer are lost then; its files are kept.')


def describe(size):
    """'Small · 4 GB memory, 4 processors'; catalog_choices adds the disk."""
    spec = CATALOG[ComputerSize(size)]
    return f"{ComputerSize(size).label} · {spec['memory_gib']} GB memory, {spec['vcpus']} processors"


def effective_size(member):
    """The member's own size, or the company default."""
    return member.computer_size or member.organization.default_computer_size


def catalog_choices():
    """Each size with what it gives the computer. ``disk_gib`` appears once the
    catalog carries the disk of each size."""
    result = []
    for size, spec in CATALOG.items():
        disk = spec.get('disk_gib')
        result.append({'value': size.value, 'label': describe(size) + (f', {disk} GB disk' if disk else ''),
                       'memory_gib': spec['memory_gib'], 'vcpus': spec['vcpus'],
                       **({'disk_gib': disk} if disk else {})})
    return result


def set_default_size(actor, size):
    """Change the company default; members without their own size follow it."""
    require(actor, C.SIZES)
    if size not in ComputerSize.values:
        raise ValidationError('Choose one of the listed sizes.')
    organization = actor.organization
    if organization.default_computer_size == size:
        return False
    previous = organization.default_computer_size
    organization.default_computer_size = size
    organization.save(update_fields=['default_computer_size'])
    ComputerSizeChange.objects.create(organization=organization, membership=None, actor=actor,
                                      previous=previous, current=size)
    return True


def set_member_size(actor, target, size):
    """Give one member their own size, or '' to follow the company default."""
    require(actor, C.SIZES)
    if size != '' and size not in ComputerSize.values:
        raise ValidationError('Choose one of the listed sizes.')
    if target.organization_id != actor.organization_id:
        raise Http404
    if target.computer_size == size:
        return False
    previous = target.computer_size
    target.computer_size = size
    target.save(update_fields=['computer_size'])
    ComputerSizeChange.objects.create(organization=actor.organization, membership=target, actor=actor,
                                      previous=previous, current=size)
    return True


def answer(member):
    """The registry's answer to the host for an active member: the size to boot."""
    return {'size': effective_size(member)}


def _done(request, text):
    from .views import _people_done
    return _people_done(request, text)


@never_cache
@login_required
@require_POST
def people_computer_size(request):
    """A holder of C.SIZES sets one member's size (ADR 0139). Any member of
    the company, including the administrator, may be given a size."""
    from .views import _display, _people_editor, _people_locked_actor
    actor = _people_editor(request, C.SIZES)
    size = request.POST.get('size', '')
    try:
        with transaction.atomic():
            actor = _people_locked_actor(actor, C.SIZES)
            try:
                target = Membership.objects.select_for_update().get(
                    pk=UUID(str(request.POST.get('membership', ''))), organization=actor.organization)
            except (ValueError, Membership.DoesNotExist) as exc:
                raise Http404 from exc
            changed = set_member_size(actor, target, size)
    except ValidationError as exc:
        return _done(request, '; '.join(exc.messages))
    name = _display(target.user)
    if not changed:
        return _done(request, f'{name} already has that computer size.')
    shown = describe(effective_size(target)) + ('' if size else ' (company default)')
    return _done(request, f"{name}'s computer is now {shown}. {APPLIES}")


@never_cache
@login_required
@require_POST
def company_computer_size(request):
    """A holder of C.SIZES sets the company default size (ADR 0139)."""
    from .views import _people_editor, _people_locked_actor
    actor = _people_editor(request, C.SIZES)
    size = request.POST.get('size', '')
    try:
        with transaction.atomic():
            actor = _people_locked_actor(actor, C.SIZES)
            changed = set_default_size(actor, size)
    except ValidationError as exc:
        return _done(request, '; '.join(exc.messages))
    if not changed:
        return _done(request, 'The company default already has that computer size.')
    return _done(request, f'The company default is now {describe(size)}. Members without their own size '
                          f'follow it. {APPLIES}')
