"""The edge's app registry (ADR 0138); not an edge qualification."""

import os
import tempfile
from pathlib import Path
from unittest import TestCase
from uuid import uuid4

from .app_contract import app_id_digest, new_app_id
from .app_registry import AppRegistry
from .firecracker import ProviderDenied


def record(**changes):
    value = {'schema': 1, 'app': str(uuid4()), 'revision': 1, 'state': 'active',
             'owner': {'tenant': str(uuid4()), 'subject': str(uuid4()), 'workspace': str(uuid4())},
             'id_digest': app_id_digest(new_app_id()), 'port': 8080, 'command': ['python3', 'app.py'],
             'cwd': '', 'name': 'Notes'}
    value.update(changes)
    return value


class AppRegistryTests(TestCase):
    def test_lookup_needs_the_tenant_and_an_active_record(self):
        registry, value = AppRegistry(), record()
        registry.publish(value)
        tenant = value['owner']['tenant']
        self.assertEqual(registry.lookup(tenant, value['id_digest'])['app'], value['app'])
        self.assertIsNone(registry.lookup(str(uuid4()), value['id_digest']))
        self.assertIsNone(registry.lookup(tenant, app_id_digest(new_app_id())))
        stopped = []
        registry.on_stop(stopped.append)
        registry.publish({**value, 'state': 'stopped', 'revision': 2})
        self.assertEqual(stopped, [value['app']])
        self.assertIsNone(registry.lookup(tenant, value['id_digest']))
        self.assertFalse(registry.current(value['app'], 1))
        # The control plane admits a visit; it lasts at most an hour and ends with its app,
        # its member, or its session.
        from .app_contract import new_visit_code, visit_digest
        now = [1000]
        registry = AppRegistry(clock=lambda: now[0])
        public, company = record(), record(schema=2, visibility='company')
        registry.publish(public)
        registry.publish(company)
        member = str(uuid4())

        def visit(app, **changes):
            return {'schema': 1, 'visit_digest': visit_digest(new_visit_code()), 'app': app, 'member': member,
                    'name': 'Ann', 'email': 'ann@example.com', 'session_digest': 'b' * 64,
                    'expires_at': now[0] + 3600, **changes}
        for bad in (visit(public['app']), visit(str(uuid4())), visit(company['app'], expires_at=now[0]),
                    visit(company['app'], expires_at=now[0] + 7200)):
            with self.subTest(bad=bad['expires_at']), self.assertRaises(ProviderDenied):
                registry.publish_visit(bad)
        # The owner (2026-11-12): a public app admits its owner's visit only.
        owned = visit(public['app'], owner=True)
        registry.publish_visit(owned)
        self.assertTrue(registry.visit(owned['visit_digest'], public['app'])['owner'])
        first, second = visit(company['app']), visit(company['app'], session_digest='c' * 64)
        registry.publish_visit(first)
        registry.publish_visit(second)
        # A renewal keeps its code only for the same member and session.
        registry.publish_visit({**first, 'expires_at': now[0] + 3500})
        for taken in ({**first, 'member': str(uuid4())}, {**first, 'session_digest': 'd' * 64}):
            with self.subTest(taken=taken['session_digest'][:1]), self.assertRaises(ProviderDenied):
                registry.publish_visit(taken)
        self.assertEqual(registry.visit(first['visit_digest'], company['app'])['member'], member)
        self.assertIsNone(registry.visit(first['visit_digest'], public['app']))
        self.assertEqual(registry.end_visits({'by': 'session', 'value': 'c' * 64}), {'ended': 1})
        now[0] += 3600
        self.assertIsNone(registry.visit(first['visit_digest'], company['app']))
        third = visit(company['app'])
        registry.publish_visit(third)
        registry.publish({**company, 'revision': 2, 'visibility': 'public'})
        self.assertIsNone(registry.visit(third['visit_digest'], company['app']))
        # A paused app serves nothing and may become active again; a stopped one may not.
        registry.publish({**company, 'revision': 3, 'state': 'paused'})
        self.assertIsNone(registry.lookup(company['owner']['tenant'], company['id_digest']))
        registry.publish({**company, 'revision': 4})
        self.assertIsNotNone(registry.lookup(company['owner']['tenant'], company['id_digest']))
        registry.publish({**company, 'revision': 5, 'state': 'stopped'})
        with self.assertRaises(ProviderDenied):
            registry.publish({**company, 'revision': 6})

    def test_revisions_identity_and_digests_are_checked(self):
        registry, value = AppRegistry(), record()
        registry.publish(value)
        for bad in ({**value, 'port': 9090, 'revision': 2}, {**value, 'name': 'Other', 'revision': 2},
                    {**value, 'state': 'stopped'}, record(id_digest=value['id_digest'])):
            with self.subTest(bad=bad['app'][:8]), self.assertRaises(ProviderDenied):
                registry.publish(bad)
        registry.publish({**value, 'state': 'stopped', 'revision': 2})
        with self.assertRaises(ProviderDenied):
            registry.publish({**value, 'state': 'active', 'revision': 3})

    def test_state_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            os.chmod(directory, 0o700)
            path = Path(directory) / 'app-registry.json'
            value = record()
            AppRegistry(state_path=path).publish(value)
            reloaded = AppRegistry(state_path=path)
            self.assertEqual(reloaded.lookup(value['owner']['tenant'], value['id_digest'])['app'], value['app'])
            path.chmod(0o644)
            with self.assertRaises(ProviderDenied):
                AppRegistry(state_path=path)
            # A file written before visibility existed loads, and its apps are public.
            import json
            path.write_text(json.dumps({'schema': 1, 'apps': [value]}))
            path.chmod(0o600)
            loaded = AppRegistry(state_path=path).lookup(value['owner']['tenant'], value['id_digest'])
            self.assertEqual(loaded['visibility'], 'public')
