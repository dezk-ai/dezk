#!/usr/bin/env python3
"""Create one new reviewer account before the inherited begin command.

This helper never reopens an account or performs a provider operation.
"""
import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from workspaces.model_ledger_launch import root_directory
from workspaces.network_observation_selection import absolute_syntax
from workspaces.reviewer_database import ReviewerConnectionFactory,read_reviewer_profile,reviewer_namespace
from workspaces.reviewer_execution import profile_checked,review_token_budget
from workspaces.reviewer_transport import _binding,_digest
from workspaces.runtime_postgresql_profile import protect_service_profile
from scripts.model_ledger_allocate import connect
from scripts.reviewer_database_launcher import check_service
from workspaces.service_schema_current import CurrentReviewerRecords, UnifiedReviewerRecords


# allocation_values, account_target, insert_account and open_account are the steps that an allocation shares with
# the records class of an earlier schema version: the ``allocate_account`` of that class, which
# an extension gives, calls them, so a change of their names, arguments or order of checks is a change of that
# interface.
def allocation_values(request):
    """The checked binding, model profile, budget, capacity and performance switch of an allocation request."""
    binding=_binding(request['binding']);profile=profile_checked(request['profile'])
    budget=review_token_budget(request['budget']);capacity=request['capacity'];performance=request['performance_enabled']
    if type(capacity) is not int or not 0<=capacity<2**63 or type(performance) is not bool:raise ValueError
    return binding,profile,budget,capacity,performance


def account_target(factory,binding,profile,*,directory):
    """The account identity and namespace of a new run account, after the private directory and service checks."""
    directory=absolute_syntax(str(directory))
    if directory.resolve(strict=True)!=directory or directory.lstat().st_uid!=0 or directory.lstat().st_mode&0o777!=0o711:raise ValueError
    private=root_directory(directory/'private')
    if os.path.lexists(private/binding['run']):raise ValueError
    identity=_digest(dict(binding=binding,profile=profile));runtime=factory.profile
    namespace=reviewer_namespace(runtime.store,identity)
    check_service(factory)
    return identity,namespace


def insert_account(operator,runtime,statement,values,*,unified=False):
    """Insert one account with the operator role, in the store that the runtime profile names."""
    from uuid import UUID
    with operator.transaction():
        operator.execute(f"SET LOCAL search_path=pg_catalog,{'node' if unified else 'reviewer_execution'}")
        operator.execute("SET LOCAL lock_timeout='1s'")
        operator.execute("SET LOCAL statement_timeout='5s'")
        operator.execute("SET LOCAL synchronous_commit='on'")
        if operator.execute('SELECT current_database(),current_user').fetchone()[0]!=runtime.database:raise ValueError
        if operator.execute('SELECT current_user').fetchone()[0]==runtime.user:raise ValueError
        if unified:
            rows=operator.execute(
                'SELECT database_identity,service_store,epoch,schema_version,runtime_role '
                'FROM node.reviewer_execution_configuration WHERE service_store=%s',
                (UUID(runtime.store),)).fetchall()
        else:
            rows=operator.execute('SELECT database_identity,service_store,epoch,schema_version,runtime_role FROM configuration').fetchall()
        if rows!=[(UUID(runtime.database_identity),UUID(runtime.store),runtime.epoch,runtime.schema_version,runtime.user)]:raise ValueError
        operator.execute(statement,values)


def open_account(factory,binding,profile,budget,capacity,performance):
    records=factory.open_backend(binding=binding,model_profile=profile,budget=budget,capacity=capacity,performance_enabled=performance)
    records.close()


def allocate_account(operator,factory,request,*,directory):
    if os.geteuid()!=0 or type(request) is not dict:raise ValueError
    records=factory.records_type()
    if records not in (CurrentReviewerRecords,UnifiedReviewerRecords):
        # Note: a store of an earlier schema version allocates through its own records class.
        records.allocate_account(operator,factory,request,directory=directory)
        return
    unified=records is UnifiedReviewerRecords
    from workspaces.reviewer_store_contract import CURRENT_ALLOCATION_FIELDS
    if set(request)!=CURRENT_ALLOCATION_FIELDS or type(request['schema']) is not int or request['schema']!=2:raise ValueError
    binding,profile,budget,capacity,performance=allocation_values(request)
    from scripts.reviewer_execution_provenance import checked_execution_config,execution_provenance
    from scripts.published_reviewer_fixture import reviewer_profile,reviewer_budget
    from workspaces.token_usage import review_usage_sink
    config=checked_execution_config(request['execution_config'])
    if config['binding']!=binding or reviewer_profile(config)!=profile or reviewer_budget(config)!=budget:
        raise ValueError
    sink=review_usage_sink(config,binding,profile)
    if performance!=getattr(sink,'performance_enabled',False):raise ValueError
    provenance=execution_provenance(config)
    identity,namespace=account_target(factory,binding,profile,directory=directory)
    from workspaces.namespace_retirement import encoded
    if unified:
        insert_account(operator,factory.profile,
            'INSERT INTO node.reviewer_execution_account(service_store,store,identity,initial_budget,available,capacity,performance_enabled,lifecycle_binding,execution_provenance) '
            'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)',
            (factory.profile.store,namespace,identity,budget,budget,capacity,performance,encoded(binding),encoded(provenance)),
            unified=True)
    else:
        insert_account(operator,factory.profile,
            'INSERT INTO account(store,identity,initial_budget,available,capacity,performance_enabled,lifecycle_binding,execution_provenance) '
            'VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',(namespace,identity,budget,budget,capacity,performance,encoded(binding),encoded(provenance)))
    open_account(factory,binding,profile,budget,capacity,performance)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('runtime-profile','operator-profile','directory'):parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--profile-sha256',required=True)
    args=parser.parse_args(argv);fd=factory=None
    try:
        if os.geteuid()!=0 or any(k.startswith('PG') for k in os.environ):raise ValueError
        raw=sys.stdin.buffer.read((1<<20)+1)
        if len(raw)>1<<20:raise ValueError
        request=json.loads(raw)
        fd=os.open(args.runtime_profile,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
        protect_service_profile(dict(profile_fd=fd,profile_sha256=args.profile_sha256))
        factory=ReviewerConnectionFactory(fd)
        operator_fd=os.open(args.operator_profile,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
        try:operator=read_reviewer_profile(operator_fd)
        finally:os.close(operator_fd)
        runtime=factory.profile
        same=('database','host','port','sslrootcert','database_identity','store','epoch','budget_directory','schema_version')
        if operator.user==runtime.user or any(getattr(operator,k)!=getattr(runtime,k) for k in same):raise ValueError
        with connect(operator) as db:allocate_account(db,factory,request,directory=args.directory)
        return 0
    except Exception:
        print('Reviewer allocation refused; do not retry an unknown account.',file=sys.stderr);return 1
    finally:
        if factory is not None:factory.close()
        if fd is not None:os.close(fd)


if __name__=='__main__':raise SystemExit(main())
