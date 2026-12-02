"""Protected runtime delivery and create-only parent reviewer allocation.

This module does not provision a database or activate a launch pin.
"""
from contextlib import contextmanager
import os
import subprocess

from workspaces.alert_selection import sha
from workspaces.operator_records import canonical
from workspaces.firecracker import ProviderDenied
from workspaces.network_observation_selection import absolute_syntax
from workspaces.reviewer_database import ReviewerConnectionFactory
from workspaces.model_launch_pair import read_model_launch_pair
from workspaces.runtime_postgresql_profile import read_root_record,service_profile_binding,protect_service_profile
from workspaces.runtime_postgresql_schema import verify_service_schema
from workspaces.boot_identity import same_binding

REFUSAL='Reviewer database launch unavailable or conflicting.'


def check_service(factory):
    profile=factory.profile
    # Note: the schema policy of the profile's records class; an earlier version is an extension's.
    policy=factory.records_type().schema_policy
    with factory() as db,db.transaction():
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ,READ ONLY')
        db.execute('SET LOCAL search_path=pg_catalog,reviewer_execution')
        db.execute("SET LOCAL statement_timeout='5s'")
        verify_service_schema(db,profile.user,policy)
        from uuid import UUID
        if db.execute('SELECT database_identity,service_store,epoch,schema_version,runtime_role FROM configuration').fetchall()!=[
                (UUID(profile.database_identity),UUID(profile.store),profile.epoch,profile.schema_version,profile.user)]:raise ValueError


class ReviewerDatabaseLauncher:
    def __init__(self,value,*,runtime,python):
        self.value,self.runtime,self.python=value,runtime,python
        self.records=None

    @contextmanager
    def process(self):
        descriptor=factory=None
        try:
            try:
                if os.geteuid()!=0:raise ValueError
                value=self.value
                descriptor=os.open(value['runtime_profile'],os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
                config=dict(profile_fd=descriptor,profile_sha256=value['profile_sha256'])
                protect_service_profile(config)
                factory=ReviewerConnectionFactory(descriptor)
                if not same_binding(service_profile_binding(factory),value['binding']):raise ValueError
                check_service(factory)
                self.records=factory.records_type()
            except (OSError,ValueError,TypeError,KeyError,ProviderDenied):raise ProviderDenied(REFUSAL) from None
            yield config
        finally:
            if factory is not None:factory.close()
            if descriptor is not None:os.close(descriptor)

    def allocate(self,config,*,directory):
        from scripts.published_reviewer_fixture import reviewer_binding,reviewer_profile,reviewer_budget,REVIEW_CAPACITY
        from workspaces.token_usage import review_observation_enabled
        request=dict(binding=reviewer_binding(config),profile=reviewer_profile(config),budget=reviewer_budget(config),
            capacity=REVIEW_CAPACITY,performance_enabled=review_observation_enabled(config))
        if self.records is None:raise ProviderDenied(REFUSAL)
        from scripts.reviewer_execution_provenance import execution_config
        request=self.records.allocation_request(request,lambda:execution_config(config))
        try:
            result=subprocess.run([self.python,str(self.runtime/'scripts/reviewer_database_allocate.py'),
                '--runtime-profile',self.value['runtime_profile'],'--operator-profile',self.value['operator_profile'],
                '--profile-sha256',self.value['profile_sha256'],'--directory',str(directory)],
                input=canonical(request),env={'PATH':'/usr/bin:/bin','HOME':'/root'},cwd=self.runtime,
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True,timeout=30)
            if result.returncode!=0:raise ValueError
        except (OSError,ValueError,TypeError,subprocess.SubprocessError):raise ProviderDenied(REFUSAL) from None


def configured_reviewer_database_launcher(state,*,runtime,python):
    try:
        if os.geteuid()!=0:raise ValueError
        value=read_model_launch_pair(state,'reviewer-execution',read_record=read_root_record)
        if value is None:return None
        sha(value['profile_sha256'])
        for field in ('runtime_profile','operator_profile'):absolute_syntax(value[field])
        launcher=ReviewerDatabaseLauncher(value,runtime=runtime,python=python)
        with launcher.process():pass
        return launcher
    except (OSError,ValueError,TypeError,KeyError,ProviderDenied):raise ProviderDenied(REFUSAL) from None
