"""ADR 0012 trusted-bundle rule resolution tests."""
from dataclasses import replace
from unittest import TestCase
from uuid import uuid4

from .firecracker import ProviderDenied
from .managed_policy_compiler import Dimension
from .managed_policy_rules import (
    Membership, PolicyException, PolicyRule, RuleBundle, resolve,
)


class ManagedPolicyRuleTests(TestCase):
    def setUp(self):
        self.tenant, self.epoch, self.subject = (str(uuid4()) for _ in range(3))
        self.team_a, self.team_b = str(uuid4()), str(uuid4())
        self.actor = str(uuid4())
        self.defaults = (Dimension('browser', 'boolean', False),
                         Dimension('operations', 'allowed-set', ['read']),
                         Dimension('runs', 'ceiling', 5))
        self.envelope = (Dimension('browser', 'boolean', True),
                         Dimension('operations', 'allowed-set', ['admin', 'read', 'write']),
                         Dimension('runs', 'ceiling', 20))
        self.ceiling = (Dimension('browser', 'boolean', True),
                        Dimension('operations', 'allowed-set', ['read', 'write']),
                        Dimension('runs', 'ceiling', 10))

    def rule(self, dimension, operation, tier, owner, *, locked=False,
             authority='team-admin', actor=None, revision=2, expires=10_000):
        return PolicyRule(str(uuid4()), self.tenant, dimension, operation, tier, owner,
                          actor or self.actor, authority,
                          (owner,) if authority == 'team-admin' else (),
                          revision, 0, expires,
                          locked, 'test rule')

    def bundle(self, *, memberships=(), rules=(), exceptions=(), now=1_000):
        return RuleBundle(self.tenant, self.epoch, self.subject, 1, now,
                          self.envelope, self.defaults, self.ceiling,
                          memberships, rules, exceptions)

    def values(self, result):
        return {item.name: item.value for item in result.policy.dimensions}


    def exception(self, rule, value, *, authority='team-admin', teams=None, expires=9_000):
        return PolicyException(str(uuid4()), self.tenant, self.subject, value,
                               (rule.rule_id,), self.actor, authority,
                               tuple(sorted(teams or (self.team_a,))), 8, 0, expires,
                               'temporary exception')


    def test_cross_tenant_rule_and_exception_deny_bundle(self):
        membership = (Membership(self.team_a, 3, None),)
        rule = self.rule(Dimension('browser', 'boolean', False), 'restrict', 'team', self.team_a)
        with self.assertRaises(ProviderDenied):
            resolve(self.bundle(memberships=membership,
                                rules=(replace(rule, tenant=str(uuid4())),)))
        exception = self.exception(rule, Dimension('browser', 'boolean', True))
        with self.assertRaises(ProviderDenied):
            resolve(self.bundle(memberships=membership, rules=(rule,),
                                exceptions=(replace(exception, tenant=str(uuid4())),)))


    def test_duplicate_identifiers_deny_even_when_records_are_expired(self):
        membership = Membership(self.team_a, 3, 500)
        with self.assertRaises(ProviderDenied):
            resolve(self.bundle(memberships=(membership, membership)))
        rule = self.rule(Dimension('browser', 'boolean', False),
                         'restrict', 'team', self.team_a, expires=500)
        with self.assertRaises(ProviderDenied):
            resolve(self.bundle(rules=(rule, rule)))
        exception = self.exception(rule, Dimension('browser', 'boolean', True),
                                   expires=500)
        with self.assertRaises(ProviderDenied):
            resolve(self.bundle(exceptions=(exception, exception)))

    def test_team_rule_requires_recorded_actor_scope(self):
        with self.assertRaises(ProviderDenied):
            PolicyRule(str(uuid4()), self.tenant, Dimension('browser', 'boolean', True),
                       'grant', 'team', self.team_a, self.actor, 'team-admin',
                       (self.team_b,), 2, 0, 10_000, False, 'out of scope')

    def test_company_default_and_ceiling_must_fit_platform_envelope(self):
        defaults = (Dimension('browser', 'boolean', True),
                    *self.defaults[1:])
        envelope = (Dimension('browser', 'boolean', False),
                    *self.envelope[1:])
        with self.assertRaises(ProviderDenied):
            resolve(replace(self.bundle(), company_defaults=defaults,
                            platform_envelope=envelope))


    def test_company_lock_survives_company_security_exception(self):
        self_restriction = self.rule(
            Dimension('runs', 'ceiling', 2), 'restrict', 'user', self.subject,
            authority='subject', actor=self.subject)
        lock = self.rule(Dimension('runs', 'ceiling', 5), 'restrict',
                         'company-lock', self.tenant, locked=True,
                         authority='company-security')
        exception = self.exception(self_restriction, Dimension('runs', 'ceiling', 15),
                                   authority='company-security', teams=())
        ceiling = tuple(Dimension(item.name, item.kind, 5)
                        if item.name == 'runs' else item for item in self.ceiling)
        result = resolve(replace(
            self.bundle(rules=(self_restriction, lock), exceptions=(exception,)),
            team_delegation_ceiling=ceiling))
        self.assertEqual(self.values(result)['runs'], 5)

    def test_conflicting_retention_constraints_deny_bundle(self):
        defaults = (Dimension('records', 'retention',
                              {'minimum_ms': 0, 'maximum_ms': 1_000}),)
        envelope = (Dimension('records', 'retention',
                              {'minimum_ms': 0, 'maximum_ms': 2_000}),)
        ceiling = (Dimension('records', 'retention',
                             {'minimum_ms': 0, 'maximum_ms': 1_500}),)
        first = self.rule(Dimension('records', 'retention',
                                    {'minimum_ms': 200, 'maximum_ms': 500}),
                          'restrict', 'team', self.team_a)
        second = self.rule(Dimension('records', 'retention',
                                     {'minimum_ms': 600, 'maximum_ms': 900}),
                           'restrict', 'team', self.team_a)
        bundle = replace(
            self.bundle(memberships=(Membership(self.team_a, 3, None),),
                        rules=(first, second)),
            platform_envelope=envelope, company_defaults=defaults,
            team_delegation_ceiling=ceiling)
        with self.assertRaises(ProviderDenied):
            resolve(bundle)

    def test_conflicting_capture_constraints_deny_bundle(self):
        dimensions = (Dimension('capture', 'content-capture', 'disabled'),)
        forbidden = self.rule(Dimension('capture', 'content-capture', 'forbidden'),
                              'restrict', 'team', self.team_a)
        required = self.rule(Dimension('capture', 'content-capture', 'required'),
                             'restrict', 'team', self.team_a)
        bundle = replace(
            self.bundle(memberships=(Membership(self.team_a, 3, None),),
                        rules=(forbidden, required)),
            platform_envelope=dimensions, company_defaults=dimensions,
            team_delegation_ceiling=dimensions)
        with self.assertRaises(ProviderDenied):
            resolve(bundle)

    def test_exception_with_one_unauthorized_displacement_grants_nothing(self):
        memberships = (Membership(self.team_a, 3, None), Membership(self.team_b, 4, None))
        own = self.rule(Dimension('browser', 'boolean', False), 'restrict', 'team', self.team_a)
        other = self.rule(Dimension('browser', 'boolean', False), 'restrict', 'team', self.team_b)
        exception = PolicyException(str(uuid4()), self.tenant, self.subject,
                                    Dimension('browser', 'boolean', True),
                                    tuple(sorted((own.rule_id, other.rule_id))), self.actor,
                                    'team-admin', (self.team_a,), 9, 0, 9_000,
                                    'invalid partial displacement')
        result = resolve(self.bundle(memberships=memberships, rules=(own, other),
                                     exceptions=(exception,)))
        self.assertFalse(self.values(result)['browser'])
        self.assertEqual(result.ignored_exception_ids, (exception.exception_id,))
