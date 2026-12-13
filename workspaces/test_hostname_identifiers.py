"""The hostname modules' validators share workspaces.identifiers."""
from django.test import SimpleTestCase
from uuid import uuid4

from . import (hostname_egress_generation_policy, hostname_egress_namespace,
               hostname_egress_runtime, hostname_egress_world, hostname_gateway,
               hostname_mapping, hostname_passthrough, hostname_policy, hostname_policy_binding)
from .firecracker import ProviderDenied
from .test_identifiers import _ComparesEqual, _deep


UUID_COPIES = (
    (hostname_gateway._connection_uuid, hostname_gateway.HostnameConnectionError),
    (hostname_gateway._uuid, hostname_gateway.HostnameGatewayError),
    (hostname_gateway._audit_uuid, hostname_gateway.HostnameGatewayAuditError),
    (hostname_policy_binding._uuid, hostname_policy_binding.HostnamePolicyBindingError),
    (hostname_passthrough._dial_uuid, hostname_passthrough.HostnameTLSDialerError),
)
CANONICAL_COPIES = (
    (hostname_gateway._connection_canonical, hostname_gateway.HostnameConnectionError),
    (hostname_gateway._canonical, hostname_gateway.HostnameGatewayError),
    (hostname_gateway._audit_canonical, hostname_gateway.HostnameGatewayAuditError),
    (hostname_policy_binding._canonical, hostname_policy_binding.HostnamePolicyBindingError),
    (hostname_passthrough._dial_canonical, hostname_passthrough.HostnameTLSDialerError),
    (hostname_mapping._canonical, hostname_mapping.HostnameMappingError),
    (hostname_policy._canonical, hostname_policy.HostnamePolicyError),
    (hostname_egress_runtime._canonical, ProviderDenied),
    (hostname_egress_generation_policy._canonical, ProviderDenied),
)


class HostnameIdentifierTests(SimpleTestCase):
    def test_uuid_copies_keep_their_message_and_refuse_a_str_subclass(self):
        value = str(uuid4())
        for check, error in UUID_COPIES:
            with self.subTest(module=check.__module__):
                self.assertEqual(check(value, 'owner tenant'), value)
                with self.assertRaisesRegex(error, r'^Invalid owner tenant\.$'):
                    check(value.upper(), 'owner tenant')
                # Strengthened: isinstance(str) let a disguised value through.
                with self.assertRaises(error):
                    check(_ComparesEqual(value.upper()), 'owner tenant')

    def test_canonical_copies_refuse_deep_nesting_with_their_own_error(self):
        # Strengthened: RecursionError escaped every copy.
        for encode, error in CANONICAL_COPIES:
            with self.subTest(module=encode.__module__), self.assertRaises(error):
                encode(_deep())

    def test_canonical_copies_keep_bound_and_messages(self):
        with self.assertRaisesRegex(hostname_gateway.HostnameGatewayError, 'exceeds its size limit'):
            hostname_gateway._canonical('x' * (hostname_gateway.MAX_GATEWAY_BYTES + 1))
        with self.assertRaisesRegex(hostname_gateway.HostnameGatewayError, 'Invalid hostname gateway encoding'):
            hostname_gateway._canonical({'x': float('nan')})
        self.assertEqual(hostname_egress_generation_policy._canonical({'b': 1, 'a': 2}), '{"a":2,"b":1}')

    def test_integer_copies_refuse_bool_and_bounds(self):
        for check in (hostname_gateway._integer, hostname_mapping._integer):
            with self.subTest(module=check.__module__):
                self.assertEqual(check(5, 'value'), 5)
                for bad in (True, -1, 1.0):
                    with self.assertRaisesRegex(Exception, r'^Invalid value\.$'):
                        check(bad, 'value')

    def test_context_copies_share_one_rederivation(self):
        owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        context = hostname_egress_runtime.generation_context({'owner': owner, 'generation': 1}, 'none')
        self.assertEqual(hostname_egress_world._context(context), context)
        self.assertEqual(hostname_egress_generation_policy._context(context), context)
        self.assertEqual(hostname_egress_namespace._state(context), {'owner': owner, 'generation': 1})
        for altered, _message in (({**context, 'generation': 2}, 'service'), ({**context, 'mode': 'x'}, 'service'),
                                  ({'mode': 'none'}, 'service'), ([], 'service')):
            with self.subTest(altered=altered):
                with self.assertRaisesRegex(ProviderDenied, 'Invalid hostname egress service context.'):
                    hostname_egress_world._context(altered)
        with self.assertRaisesRegex(ProviderDenied, 'Invalid hostname egress namespace context.'):
            hostname_egress_namespace._state({**context, 'context_digest': '0' * 64})
