"""World assignment (ADR 0107): assigning each organization to its deployment world.

Every organization is assigned to one world. The open assignment is the launch company's, so it is ready at once; the launcher records it and publishes the company's platform default
(scripts/world_launch.py). An extension part (``world_admission``) may provide defaults for a new world. These are
application guards in the control plane and grant nothing by themselves.
"""
from django.conf import settings
from django.db import transaction

from .models import World, WorldAssignment


def admission_part():
    """The ``world_admission`` part of an extension, or None in the open edition."""
    from workspaces.extensions import provided
    return provided('world_admission')


def deployment_world():
    """The world this deployment assigns to, created once. An extension may supply defaults for a new world."""
    part = admission_part()
    world, _ = World.objects.get_or_create(pk=settings.WORLD_ID, defaults={} if part is None else part.world_defaults())
    return world


def assign(organization, world=None):
    """Assign an organization to a world once, ready; an existing assignment stands."""
    with transaction.atomic():
        existing = WorldAssignment.objects.select_for_update().filter(organization=organization).first()
        if existing is not None:
            return existing
        return WorldAssignment.objects.create(organization=organization, world=world or deployment_world(),
                                              reason='', state=WorldAssignment.State.READY)
