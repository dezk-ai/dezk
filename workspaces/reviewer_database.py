"""Private credentials for the existing root review execution service.

This module does not provision databases or select a live backend.
The profile is separate from worker, audit, gate and operator credentials.
"""
from dataclasses import dataclass
import re
from uuid import UUID,uuid5


from .runtime_postgresql_version import current_profile_policy
from .errors import ProviderDenied
# Note: the store classes and the earlier profiles, imported with this module so that a domain that
# preloads it needs no late import when a store opens.
from .service_schema_current import (
    CurrentReviewerRecords,
    UnifiedReviewerRecords,
    former_backend,
    former_profile_policies,
)
from .reviewer_execution import profile_checked
from .reviewer_transport import _binding,_digest
from .runtime_postgresql_profile import (
    ServiceDatabaseProfile,ServiceProfilePolicy,read_service_profile,BoundedServiceConnectionFactory,
)
from .runtime_postgresql_schema import detect_unified_service_schema

REFUSAL='Reviewer credentials or connection unavailable.'
FIELDS=frozenset({'schema','service','database','user','password','host','port','sslrootcert',
    'database_identity','store','epoch','budget_directory'})


@dataclass(frozen=True)
class ReviewerDatabaseProfile(ServiceDatabaseProfile):
    schema_version: int


# The base fields; the open edition reads only CURRENT_PROFILE_POLICY.
PROFILE_POLICY=ServiceProfilePolicy('reviewer-execution',FIELDS,ReviewerDatabaseProfile,REFUSAL,None)

CURRENT_PROFILE_POLICY = current_profile_policy(PROFILE_POLICY)

def read_reviewer_profile(descriptor):
    return read_service_profile(descriptor,CURRENT_PROFILE_POLICY,expected_uid=0,
        alternatives=lambda: former_profile_policies('reviewer-execution'))


class ReviewerConnectionFactory(BoundedServiceConnectionFactory):
    def __init__(self,descriptor):
        super().__init__(read_reviewer_profile(descriptor),expected_uid=0,
            application_name='agent-platform-reviewer-execution',refusal=REFUSAL)
        self._unified=None

    def is_unified(self):
        if self._unified is None:
            self._unified=detect_unified_service_schema(
                self,
                target_schema='node',
                target_table='reviewer_execution_configuration',
                legacy_schema='reviewer_execution',
                legacy_table='configuration',
                refusal=REFUSAL,
            )
        return self._unified

    def records_type(self):
        """The records class of this profile's schema version. Note: an earlier schema version is an
        extension's store."""
        version=self.profile.schema_version
        if version==2:
            return UnifiedReviewerRecords if self.is_unified() else CurrentReviewerRecords
        return former_backend('reviewer-execution', version, REFUSAL)

    def open_backend(self,*,binding,model_profile,budget,capacity,performance_enabled):
        profile=self.profile
        identity=_digest(dict(binding=_binding(binding),profile=profile_checked(model_profile)))
        backend=self.records_type()
        return backend(self,database_identity=profile.database_identity,service_store=profile.store,
            store=reviewer_namespace(profile.store,identity),runtime_role=profile.user,identity=identity,epoch=profile.epoch,
            budget=budget,capacity=capacity,performance_enabled=performance_enabled)


def reviewer_namespace(service_store,identity):
    if type(identity) is not str or not re.fullmatch('[0-9a-f]{64}',identity):raise ProviderDenied(REFUSAL)
    try:
        anchor=UUID(service_store)
        if str(anchor)!=service_store:raise ValueError
        return str(uuid5(anchor,'reviewer:'+identity))
    except (ValueError,TypeError,AttributeError):raise ProviderDenied(REFUSAL) from None
