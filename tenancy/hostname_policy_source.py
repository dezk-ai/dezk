"""Trusted control-plane source for generation-scoped hostname policy."""
import time

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import DatabaseError

from workspaces.errors import ProviderDenied
from workspaces.hostname_egress_runtime import generation_context, launch_mode
from workspaces.hostname_policy import HostnamePolicyError
from workspaces.network_platform_ranges import platform_address_rules, platform_hostname_rules, platform_ranges
from workspaces.models import Workspace

from .hostname_policy import current_hostname_policy, generation_policy_source
from .models import Membership


POLICY_FRESHNESS_SECONDS = 600
PLATFORM_POLICY_REVISION = 1


class CurrentHostnamePolicySource:
    """Read current tenant policy only while admitting a trusted generation."""

    def __init__(self, *, mode, clock=None,
                 freshness_seconds=POLICY_FRESHNESS_SECONDS,
                 platform_revision=PLATFORM_POLICY_REVISION,
                 platform_denials=None, mandatory_mediation=None,
                 platform_address_denials=None, mandatory_address_mediation=None):
        self.mode = launch_mode(mode)
        if (type(freshness_seconds) is not int or freshness_seconds < 1
                or freshness_seconds > POLICY_FRESHNESS_SECONDS
                or type(platform_revision) is not int or platform_revision < 1
                or not isinstance(platform_denials, (list, tuple, type(None)))
                or not isinstance(mandatory_mediation, (list, tuple, type(None)))
                or not isinstance(platform_address_denials, (list, tuple, type(None)))
                or not isinstance(mandatory_address_mediation, (list, tuple, type(None)))):
            raise ProviderDenied("Hostname egress policy source configuration is invalid.")
        try:
            if platform_denials is None:
                platform_denials = platform_hostname_rules(settings.PLATFORM_DENIALS)
            if mandatory_mediation is None:
                mandatory_mediation = platform_hostname_rules(settings.MANDATORY_MEDIATION)
            if platform_address_denials is None:
                # The deployment's platform ranges plus the intrinsic ones (ADR 0089, ADR 0120).
                platform_address_denials = platform_address_rules(
                    platform_ranges(settings.NETWORK_PLATFORM_RANGES))
            if mandatory_address_mediation is None:
                mandatory_address_mediation = platform_address_rules(
                    settings.MANDATORY_ADDRESS_MEDIATION)
        except HostnamePolicyError as exc:
            raise ProviderDenied(
                "Hostname egress policy source configuration is invalid.") from exc
        self.clock = time.time if clock is None else clock
        if not callable(self.clock):
            raise ProviderDenied("Hostname egress policy source configuration is invalid.")
        self.freshness_seconds = freshness_seconds
        self.platform_revision = platform_revision
        self.platform_denials = tuple(platform_denials)
        self.mandatory_mediation = tuple(mandatory_mediation)
        self.platform_address_denials = tuple(platform_address_denials)
        self.mandatory_address_mediation = tuple(mandatory_address_mediation)

    def __call__(self, context):
        try:
            expected = generation_context(context, self.mode)
            if context != expected:
                raise ProviderDenied("Hostname egress policy source unavailable.")
            evaluated_at = int(self.clock())
            if evaluated_at < 0:
                raise ValueError("negative clock")
            owner = expected["owner"]
            subject = Membership.objects.select_related("organization").get(
                pk=owner["subject"],
                organization_id=owner["tenant"],
                status=Membership.Status.ACTIVE,
            )
            Workspace.objects.only("pk").get(
                pk=owner["workspace"], subject_id=subject.pk)
            document = current_hostname_policy(subject.organization)
            if document is None or document.mode != self.mode:
                raise ProviderDenied("Hostname egress policy source unavailable.")
            return generation_policy_source(
                document,
                subject,
                evaluated_at=evaluated_at,
                expires_at=evaluated_at + self.freshness_seconds,
                platform_revision=self.platform_revision,
                platform_denials=self.platform_denials,
                mandatory_mediation=self.mandatory_mediation,
                platform_address_denials=self.platform_address_denials,
                mandatory_address_mediation=self.mandatory_address_mediation,
            )
        except ProviderDenied:
            raise
        except (DatabaseError, ObjectDoesNotExist, ValidationError, LookupError,
                TypeError, ValueError,
                OverflowError) as exc:
            raise ProviderDenied("Hostname egress policy source unavailable.") from exc
