#!/usr/bin/env python3
"""Root-only allocation for one host-admitted model run.

This command does not transfer SQLite, change a demo launch pin or call a model.
It runs after exec so operator credentials stay outside the worker launcher.
"""
import argparse
import os
from pathlib import Path
import sys

import psycopg
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from workspaces.firecracker import ProviderDenied
from workspaces.model_ledger_database import (model_ledger_descriptor_for_service,
    read_model_ledger_profile,ModelLedgerConnectionFactory,service_ca_identity)
from workspaces.model_ledger_launch import prepare_run_namespace
from workspaces.model_ledger_source import ModelLedgerSourceGuard,private
from workspaces.admission_owner import owner_checked
from workspaces.operator_records import identifier


def profile(path,uid,gid=None,groups=()):
    fd=model_ledger_descriptor_for_service(path,expected_uid=uid,expected_gid=gid,supplementary_groups=groups)
    try:
        return read_model_ledger_profile(fd,expected_uid=uid)
    finally:os.close(fd)


def connect(profile):
    return psycopg.connect(dbname=profile.database,user=profile.user,password=profile.password,host=profile.host,hostaddr=profile.host,
        port=profile.port,sslmode='verify-full',sslrootcert=profile.sslrootcert,gssencmode='disable',sslcertmode='disable',
        require_auth='scram-sha-256',connect_timeout=5,autocommit=True,options='',application_name='agent-platform-model-allocation')


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('runtime-profile','operator-profile','allocation-root','worker-root'):p.add_argument('--'+name,type=Path,required=True)
    for name in ('tenant','subject','workspace','run','source-release','operator'):p.add_argument('--'+name,required=True)
    p.add_argument('--service-uid',type=int,required=True);p.add_argument('--reconcile',action='store_true')
    p.add_argument('--service-gid',type=int)
    p.add_argument('--service-group',type=int,action='append',default=[])
    args=p.parse_args(argv);fd=None;factory=None
    try:
        if os.geteuid()!=0 or any(k.startswith('PG') for k in os.environ):raise ValueError
        owner={k:getattr(args,k) for k in ('tenant','subject','workspace')};owner_checked(owner);identifier(args.run)
        uid,gid,groups=service_ca_identity(args.service_uid,args.service_gid,tuple(args.service_group))
        root=args.worker_root
        private(root,uid,directory=True)
        if root.resolve(strict=True)!=root or root.lstat().st_uid!=uid:raise ValueError
        for directory in (root/'runs',root/'runs'/args.run):
            if not os.path.lexists(directory):directory.mkdir(mode=0o700);os.chown(directory,uid,-1)
            private(directory,uid,directory=True)
            if directory.lstat().st_uid!=uid:raise ValueError
        source=root/'runs'/args.run/'model.db'
        runtime=profile(args.runtime_profile,uid,gid,groups);operator=profile(args.operator_profile,uid,gid,groups)
        same=('database','host','port','sslrootcert','database_identity','store','epoch','budget_directory','schema_version')
        if runtime.user==operator.user or any(getattr(runtime,k)!=getattr(operator,k) for k in same):raise ValueError
        fd=model_ledger_descriptor_for_service(args.runtime_profile,expected_uid=uid,expected_gid=gid,
                                              supplementary_groups=groups)
        factory=ModelLedgerConnectionFactory(fd,expected_uid=uid)
        with connect(operator) as db:
            selected=prepare_run_namespace(source,db,factory,args.allocation_root,owner=owner,run=args.run,
                source_release=args.source_release,operator_identity=args.operator,reconcile=args.reconcile)
        print(selected);return 0
    except Exception:
        print('Model namespace allocation refused; retain its private evidence.',file=sys.stderr);return 1
    finally:
        if factory is not None:factory.close()
        if fd is not None:os.close(fd)


if __name__=='__main__':raise SystemExit(main())
