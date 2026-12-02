"""Closed operator instance tests; offline compilation is not PostgreSQL evidence."""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

from django.test import SimpleTestCase

from schema_authority.instances import bind_sql, resolve_instance, validate_profile_instance
from schema_authority.registry import CURRENT, ServiceSchema
from schema_authority.topology_bindings import open_member
from schema_authority.topology_protocol import SchemaInstanceBinding

ROOT = Path(__file__).resolve().parents[1]
INSTANCES = {'connector-web-search': ('connector-call-log', 'connector_calls_web_search')}
# docs/editions.md: the members of an extension and their services. The open topology refuses each one, also where its
# service is open; the suite of the extension checks their fixed instances.
EXTENSION_MEMBERS = dict.fromkeys(('network-enrollment-secret-custody', 'network-client-profile-custody',
                                   'conversation-key-custody', 'model-provider-key-custody', 'delegated-token-custody',
                                   'search-provider-key-custody'), 'key-custody') | {
    'connector-google': 'connector-call-log', 'connector-effect-journal': 'owner-effect-journal',
    'connector-audit': 'custody-audit', 'publication-audit': 'custody-audit'}
# docs/editions.md: key custody and custody audit are dezk.schema_profiles members; the open edition has neither.
# KEYS is a key custody shaped double for the SQL binding checks: bind_sql reads only its schema name, and the
# current key custody schema is checked in test_key_custody_runtime.py of the extension package.
KEYS = ServiceSchema('key-custody', 'key_custody', 'key_custody', 1)


def open_topology():
    """A patch under which the ordinary topology has only the open members and no topology part of an extension, as
    in the open edition (docs/editions.md). The topology reads its members when the module loads, so an edition patch
    does not change them."""
    from unittest.mock import patch
    from schema_authority import topology_bindings
    return patch.multiple(topology_bindings, _PART=None, _MEMBERS=topology_bindings._OPEN_MEMBERS)


def instance_checks(test, member, service, target):
    """The fixed instance of ``member``: the current canonical source of ``service`` with the schema ``target``, and
    no other service."""
    selected = resolve_instance(CURRENT[service], member)
    test.assertIs(selected.source, CURRENT[service])
    test.assertEqual(selected.target_schema, target)
    with test.assertRaises(ValueError):
        resolve_instance(CURRENT['content-service'], member)


def exported(service, instance=None):
    program = ('import json; from schema_authority.export import artifacts; '
               'print(json.dumps(artifacts(' + repr(service) + ',instance=' + repr(instance) + ')))')
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('SCHEMA_', 'PG')) and key != 'DJANGO_SETTINGS_MODULE'}
    result = subprocess.run([sys.executable, '-c', program], cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout)


class OperatorInstanceTests(SimpleTestCase):
    def test_fixed_binding_requires_exact_current_canonical_source(self):
        for member, service in EXTENSION_MEMBERS.items():
            with self.subTest(member=member), open_topology(), self.assertRaises(ValueError):
                resolve_instance(CURRENT.get(service, KEYS), member)
        for member, (service, target) in INSTANCES.items():
            self.assertTrue(open_member(member))
            instance_checks(self, member, service, target)
        from schema_authority.registry import service_schema
        for member in ('', 'arbitrary_schema', 'control-plane', 1, [], False):
            with self.subTest(member=member), self.assertRaises((TypeError, ValueError)):
                resolve_instance(CURRENT['connector-call-log'], member)
        with self.assertRaises(ValueError):
            resolve_instance(service_schema('model-ledger', 1), 'model-ledger')

    def test_lexical_binding_preserves_literals_comments_and_function_identity(self):
        selected = SchemaInstanceBinding(KEYS, 'key_custody_conversation')
        original = '''-- key_custody.configuration
/* key_custody.configuration /* nested */ key_custody */
CREATE FUNCTION key_custody.preserve_key() RETURNS trigger LANGUAGE plpgsql AS $body$
BEGIN
 IF NEW.binding='key_custody.configuration' THEN
  PERFORM 1 FROM key_custody.configuration;
  RAISE EXCEPTION 'protected ''key_custody'' data';
 END IF;
 RETURN NEW;
END; $body$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA key_custody FROM PUBLIC;
SELECT "key_custody"."configuration";'''
        actual = bind_sql(original, selected)
        self.assertIn('-- key_custody.configuration', actual)
        self.assertIn('/* key_custody.configuration /* nested */ key_custody */', actual)
        self.assertIn("NEW.binding='key_custody.configuration'", actual)
        self.assertIn("'protected ''key_custody'' data'", actual)
        self.assertIn('FUNCTION key_custody_conversation.preserve_key()', actual)
        self.assertIn('FROM key_custody_conversation.configuration;', actual)
        self.assertIn('IN SCHEMA key_custody_conversation FROM PUBLIC', actual)
        self.assertIn('"key_custody_conversation"."configuration"', actual)
        self.assertEqual(bind_sql(original, resolve_instance(KEYS, None)), original)
        self.assertEqual(bind_sql('SELECT KEY_CUSTODY.configuration;', selected),
                         'SELECT key_custody_conversation.configuration;')
        escaped = r"SELECT E'protected \' key_custody.configuration';"
        self.assertEqual(bind_sql(escaped, selected), escaped)
        for sql in ('SELECT key_custody;', 'SELECT $$key_custody$$', '/* no end', 'CREATE SCHEMA key_custody;', "SELECT 'no end"):
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                bind_sql(sql, selected)

    def test_business_binding_uses_real_existing_fields(self):
        # The key custody instances of an extension are checked in the suite of that extension.
        with open_topology(), self.assertRaises(ValueError):
            validate_profile_instance(KEYS, 'conversation-key-custody', SimpleNamespace(key_class='conversation-key'))
        # Note: the effect journal members belong to an extension; the open topology refuses them, and
        # the suite of the extension checks their owner service.
        journal = CURRENT['owner-effect-journal']
        with open_topology(), self.assertRaises(ValueError):
            validate_profile_instance(journal, 'connector-effect-journal', SimpleNamespace(owner_service='connector'))
        # Connector profiles deliberately have no invented provider field.
        connectors = CURRENT['connector-call-log']
        validate_profile_instance(connectors, 'connector-web-search', SimpleNamespace())
        # docs/editions.md: the provider call log of an extension is not an open member, so the open edition refuses it.
        with open_topology(), self.assertRaises(ValueError):
            validate_profile_instance(connectors, 'connector-google', SimpleNamespace())
