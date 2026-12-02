import json
import threading
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from unittest import TestCase
from uuid import uuid4

from .firecracker import FreshnessUnavailable, ProviderDenied
from .node_authority import (
    AtomicNodeAuthority,
    NodeAuthorityBinding,
    NodeAuthorityDocument,
    SessionEligibility,
    SubjectAuthority,
    checked_hostname_policy,
)
from .hostname_policy import ADDRESS_DOCUMENT_FIELDS, compile_policy
from .test_hostname_policy import legacy_document, source as hostname_source, SUFFIXES



def supported_destinations(*supported, open_tree=False):
    """docs/editions.md: the node policy checks of a tree that supports the destinations ``supported`` (the
    providers part of the destinations), or of an open tree, which supports none."""
    from contextlib import ExitStack
    from unittest.mock import patch
    from . import extensions
    from .edition import own_edition
    real, edition = extensions.provided, own_edition()
    stack = ExitStack()
    # The other lookups keep the edition of this tree; only the destination check sees the patched tree.
    stack.enter_context(patch('workspaces.edition.own_edition', return_value=edition))
    stack.enter_context(patch('workspaces.edition.open_tree', return_value=open_tree))
    stack.enter_context(patch('workspaces.extensions.provided', side_effect=lambda name, environment=None: (
        frozenset(supported) if name == 'node_destinations' else real(name, environment))))
    return stack


class Enforcer:
    def __init__(self, result=True):
        self.result = result
        self.documents = []

    def apply(self, document):
        self.documents.append(document)
        return self.result


class NodeAuthorityFixture(TestCase):
    def setUp(self):
        self.now = 1_800_000_000_000
        self.binding = NodeAuthorityBinding(str(uuid4()), str(uuid4()), str(uuid4()))
        self.subject = str(uuid4())
        self.workspace = str(uuid4())
        self.digest = sha256(b'session').hexdigest()
        self.policy = SubjectAuthority(
            self.subject,
            ('browser.read', 'connector.example.read'),
            ('example.com', 'www.google.com'),
            ('audit',),
            (('model_tokens', 20_000),),
        )
        self.session = SessionEligibility(
            self.digest, self.subject, self.workspace, 2, 7, self.now + 30_000)

    def document(self, revision=8, restriction=6):
        return NodeAuthorityDocument(
            self.binding, revision, restriction, self.now - 1_000,
            self.now + 60_000, (self.policy,), (self.session,))


class NodeAuthorityTests(NodeAuthorityFixture):
    def test_complete_document_round_trips_without_login_key(self):
        document = self.document()
        raw = document.encode()
        self.assertEqual(NodeAuthorityDocument.decode(raw), document)
        self.assertEqual(json.loads(raw)['sha256'], document.digest)
        self.assertNotIn(b'session_key', raw)

    def test_encoded_document_replacement_has_its_own_digest_and_bytes(self):
        document = self.document()
        original = document.encode()
        replacement = replace(document, revision=document.revision + 1,
            policies=(replace(self.policy, operations=('browser.read',)),))
        self.assertNotEqual(replacement.digest, document.digest)
        self.assertNotEqual(replacement.encode(), original)
        self.assertEqual(NodeAuthorityDocument.decode(replacement.encode()), replacement)
        body = json.loads(original)
        body['document']['policies'][0]['operations'].append('forged')
        forged = json.dumps(body, sort_keys=True, separators=(',', ':')).encode()
        with self.assertRaisesRegex(ProviderDenied, 'Corrupt node authority document'):
            NodeAuthorityDocument.decode(forged)
        self.assertEqual(document.encode(), original)
        self.assertEqual(NodeAuthorityDocument.decode(original), document)

    def test_remembered_approvals_ride_only_when_turned_off(self):
        """ADR 0157 item 6: the key is published only as False, and any other value is refused."""
        policy = replace(self.policy, remembered_approvals=False)
        document = replace(self.document(), policies=(policy,))
        raw = document.encode()
        self.assertIs(json.loads(raw)['document']['policies'][0]['remembered_approvals'], False)
        self.assertFalse(NodeAuthorityDocument.decode(raw).policies[0].remembered_approvals)
        self.assertNotIn(b'remembered_approvals', self.document().encode())
        value = policy.value()
        value['remembered_approvals'] = True
        with self.assertRaises(ProviderDenied):
            SubjectAuthority.from_value(value)

    def test_hub_skill_install_rides_only_when_turned_on(self):
        """Published only as True, any other value refused, and off by default."""
        plain = NodeAuthorityDocument.decode(self.document().encode()).policies[0]
        self.assertFalse(plain.hub_skill_install)
        self.assertNotIn(b'hub_skill_install', self.document().encode())
        policy = replace(self.policy, hub_skill_install=True)
        document = replace(self.document(), policies=(policy,))
        raw = document.encode()
        self.assertIs(json.loads(raw)['document']['policies'][0]['hub_skill_install'], True)
        self.assertEqual(NodeAuthorityDocument.decode(raw), document)
        for wrong in (False, None, 1, 'true'):
            with self.subTest(wrong=wrong), self.assertRaises(ProviderDenied):
                SubjectAuthority.from_value({**policy.value(), 'hub_skill_install': wrong})
        # The further fields of a policy ride only through the part of an extension: a field
        # that no part reads refuses, in the policy and in a stored item (the deferred-turn agents are commercial).
        self.assertEqual(self.policy.further, ())
        for further in ((('unknown_field', (str(uuid4()),)),), [], None):
            with self.subTest(further=further), self.assertRaises(ProviderDenied):
                replace(self.policy, further=further)
        with self.assertRaises(ProviderDenied):
            SubjectAuthority.from_value({**self.policy.value(), 'unknown_field': [str(uuid4())]})
        # An open tree reads no further field: a stored deferred-turn or former host loop list refuses there.
        with supported_destinations(open_tree=True):
            for name in ('deferred_turn_bots', 'host_turn_bots'):
                with self.subTest(name=name), self.assertRaises(ProviderDenied):
                    SubjectAuthority._from_value({**self.policy.value(), name: [str(uuid4())]})

    def test_hub_skills_and_package_installs_ride_only_when_turned_off(self):
        """ADR 0157 items 3 and 4: each key is published only as False, any other
        value is refused, and a document without them decodes with both on."""
        plain = NodeAuthorityDocument.decode(self.document().encode()).policies[0]
        self.assertTrue(plain.hub_skills)
        self.assertTrue(plain.package_installs)
        for name in ('hub_skills', 'package_installs'):
            with self.subTest(name=name):
                policy = replace(self.policy, **{name: False})
                document = replace(self.document(), policies=(policy,))
                raw = document.encode()
                value = json.loads(raw)['document']['policies'][0]
                self.assertIs(value[name], False)
                self.assertEqual({'hub_skills', 'package_installs', 'remembered_approvals'} & set(value), {name})
                self.assertEqual(NodeAuthorityDocument.decode(raw), document)
                self.assertNotIn(name.encode(), self.document().encode())
                for wrong in (True, None, 0, 'false'):
                    with self.assertRaises(ProviderDenied):
                        SubjectAuthority.from_value({**policy.value(), name: wrong})
                with self.assertRaises(ProviderDenied):
                    replace(self.policy, **{name: 0})
        both = replace(self.policy, remembered_approvals=False, hub_skills=False, package_installs=False)
        self.assertEqual(SubjectAuthority.from_value(both.value()), both)
        # A repeated policy is checked once. An input equal to it under == but not in JSON
        # (0 for False) is still checked and refused, and a changed policy gets its own result.
        value = both.value()
        self.assertIs(SubjectAuthority.from_value(json.loads(json.dumps(value))), SubjectAuthority.from_value(value))
        for name in ('hub_skills', 'package_installs', 'remembered_approvals'):
            with self.subTest(equal=name), self.assertRaises(ProviderDenied):
                SubjectAuthority.from_value({**value, name: 0})
        self.assertEqual(SubjectAuthority.from_value(self.policy.value()), self.policy)

    def test_an_observed_policy_rides_under_schema_4_and_changes_renewal(self):
        """ADR 0120 observe mode: schema 4 carries a compiled candidate per
        subject beside the enforced policy; it is admitted only under schema
        4, and a candidate change is not a renewal."""
        from .hostname_egress_generation_policy import compile_hostname_policy
        from .test_hostname_egress_generation_policy import source
        enforced = json.dumps(compile_hostname_policy(source()), sort_keys=True, separators=(',', ':')).encode()
        candidate = json.dumps(compile_hostname_policy(source(revision=2)), sort_keys=True,
                               separators=(',', ':')).encode()
        policy = replace(self.policy, hostname_policy=enforced, observed_policy=candidate)
        document = replace(self.document(), policies=(policy,))
        self.assertEqual(document.schema, 4)
        raw = document.encode()
        body = json.loads(raw)['document']
        self.assertEqual(body['schema'], 4)
        self.assertNotIn('model_settings', body)
        self.assertEqual(body['policies'][0]['observed_policy'], json.loads(candidate))
        decoded = NodeAuthorityDocument.decode(raw)
        self.assertEqual(decoded, document)
        self.assertEqual(decoded.policies[0].observed_policy, candidate)
        self.assertEqual(decoded.policies[0].hostname_policy, enforced)
        # Without an observed policy the document stays at schema 2, and an
        # observed policy under schema 2 or 3 is refused.
        plain = replace(self.document(), policies=(replace(self.policy, hostname_policy=enforced),))
        self.assertEqual(json.loads(plain.encode())['document']['schema'], 2)
        self.assertNotIn(b'observed_policy', plain.encode())
        for schema in (2, 3):
            with self.subTest(schema=schema):
                forged = json.loads(raw)
                forged['document']['schema'] = schema
                if schema == 3:
                    forged['document']['model_settings'] = {}
                encoded = json.dumps(forged['document'], sort_keys=True, separators=(',', ':')).encode()
                forged['sha256'] = sha256(encoded).hexdigest()
                with self.assertRaises(ProviderDenied):
                    NodeAuthorityDocument.decode(json.dumps(forged, sort_keys=True, separators=(',', ':')).encode())
        with self.assertRaises(ProviderDenied):
            SubjectAuthority.from_value({**policy.value(), 'observed_policy': None})
        with self.assertRaises(ProviderDenied):
            replace(self.policy, observed_policy=b'{}')
        # A changed candidate, or one removed, is not a renewal; the same one is.
        later = lambda **changes: replace(replace(self.document(revision=9), policies=(policy,)),  # noqa: E731
                                          issued_at_ms=self.now, expires_at_ms=self.now + 61_000, **changes)
        self.assertTrue(later().renews(document))
        other = json.dumps(compile_hostname_policy(source(revision=3)), sort_keys=True, separators=(',', ':')).encode()
        self.assertFalse(later(policies=(replace(policy, observed_policy=other),)).renews(document))
        self.assertFalse(later(policies=(replace(policy, observed_policy=None),)).renews(document))

    def test_revocation_receipt_requires_restriction_and_absent_session(self):
        node = AtomicNodeAuthority(self.binding, wall_ms=lambda: self.now)
        node.install(self.document().encode(), Enforcer())
        with self.assertRaises(ProviderDenied):
            node.revocation(self.digest, 6)
        with self.assertRaises(FreshnessUnavailable):
            node.revocation(self.digest, 7)
        revoked = replace(self.document(revision=9, restriction=7), sessions=())
        node.install(revoked.encode(), Enforcer())
        self.assertEqual(node.revocation(self.digest, 7), node.applied())
        with self.assertRaises(ProviderDenied):
            node.revocation('invalid', 7)

    def test_serialized_hostname_values_do_not_share_mutable_state(self):
        compiled = compile_policy(hostname_source(), public_suffixes=SUFFIXES)
        raw = json.dumps(compiled, sort_keys=True, separators=(',', ':')).encode('ascii')
        policy = replace(self.policy, hostname_policy=raw, observed_policy=raw)
        expected = deepcopy(policy.value())
        exposed = policy.value()
        for name in ('hostname_policy', 'observed_policy'):
            exposed[name]['address_allows'].append({'cidr': 'invalid'})
            exposed[name]['expires_at'] = 0
        self.assertEqual(policy.value(), expected)
        self.assertEqual(policy.hostname_policy, raw)
        self.assertEqual(policy.observed_policy, raw)
        self.assertEqual(SubjectAuthority.from_value(policy.value()), policy)

    def test_replacement_hostname_input_is_checked_after_value_reuse(self):
        compiled = compile_policy(hostname_source(), public_suffixes=SUFFIXES)
        raw = json.dumps(compiled, sort_keys=True, separators=(',', ':')).encode('ascii')
        policy = replace(self.policy, hostname_policy=raw, observed_policy=raw)
        policy.value()
        for name in ('hostname_policy', 'observed_policy'):
            for invalid in (b'{}', raw + b' ', b'{"mode":1,"mode":2}'):
                with self.subTest(name=name, invalid=invalid[:20]), self.assertRaises(ProviderDenied):
                    replace(policy, **{name: invalid})
            value = policy.value()
            value[name]['address_allows'] = [{'cidr': 'invalid'}]
            with self.subTest(name=name, factory=True), self.assertRaises(ProviderDenied):
                SubjectAuthority.from_value(value)
        # Recompile through the public compiler rather than forge a policy digest.
        source = hostname_source()
        source['policy_revision'] += 1
        changed = compile_policy(source, public_suffixes=SUFFIXES)
        changed_raw = json.dumps(changed, sort_keys=True, separators=(',', ':')).encode('ascii')
        replacement = replace(policy, hostname_policy=changed_raw)
        self.assertEqual(replacement.value()['hostname_policy'], changed)
        self.assertEqual(policy.value()['hostname_policy'], compiled)

    def test_legacy_hostname_policy_is_normalized_at_the_node_boundary(self):
        legacy = legacy_document(compile_policy(hostname_source(), public_suffixes=SUFFIXES))
        raw = json.dumps(legacy, sort_keys=True, separators=(',', ':')).encode('ascii')
        normalized = checked_hostname_policy(raw)
        self.assertEqual(set(normalized) - set(legacy), ADDRESS_DOCUMENT_FIELDS)
        self.assertTrue(all(normalized[field] == [] for field in ADDRESS_DOCUMENT_FIELDS))
        self.assertNotEqual(normalized['digest'], legacy['digest'])
        self.assertEqual(checked_hostname_policy(json.dumps(
            normalized, sort_keys=True, separators=(',', ':')).encode('ascii')), normalized)
        policy = replace(self.policy, hostname_policy=raw, observed_policy=raw)
        self.assertEqual(policy.value()['hostname_policy'], normalized)
        self.assertEqual(policy.value()['observed_policy'], normalized)
        self.assertEqual(policy.hostname_policy, raw)
        self.assertEqual(policy.observed_policy, raw)

    def test_factory_checks_each_hostname_input_once_and_keeps_its_wire(self):
        from unittest.mock import patch
        compiled = compile_policy(hostname_source(), public_suffixes=SUFFIXES)
        raw = json.dumps(compiled, sort_keys=True, separators=(',', ':')).encode('ascii')
        policy = replace(self.policy, hostname_policy=raw, observed_policy=raw)
        value = policy.value()
        with patch('workspaces.node_authority.checked_hostname_policy', wraps=checked_hostname_policy) as check:
            restored = SubjectAuthority.from_value(value)
        self.assertEqual(check.call_count, 2)
        self.assertEqual(restored, policy)
        self.assertEqual(restored.value(), value)
        self.assertEqual(replace(self.document(), policies=(restored,)).encode(),
                         replace(self.document(), policies=(policy,)).encode())

    def test_factory_keeps_legacy_normalized_fields_without_mutable_input_state(self):
        legacy = legacy_document(compile_policy(hostname_source(), public_suffixes=SUFFIXES))
        raw = json.dumps(legacy, sort_keys=True, separators=(',', ':')).encode('ascii')
        expected = checked_hostname_policy(raw)
        normalized = json.dumps(expected, sort_keys=True, separators=(',', ':')).encode('ascii')
        value = {**self.policy.value(), 'hostname_policy': deepcopy(legacy), 'observed_policy': deepcopy(legacy)}
        restored = SubjectAuthority.from_value(value)
        self.assertEqual(restored.hostname_policy, normalized)
        self.assertEqual(restored.observed_policy, normalized)
        value['hostname_policy']['digest'] = '0' * 64
        value['observed_policy']['allows'].clear()
        self.assertEqual(restored.value()['hostname_policy'], expected)
        self.assertEqual(restored.value()['observed_policy'], expected)
        with self.assertRaises(ProviderDenied):
            SubjectAuthority.from_value(value)

    def test_durable_candidate_with_legacy_hostname_policy_decodes(self):
        compiled = compile_policy(hostname_source(), public_suffixes=SUFFIXES)
        current_raw = json.dumps(compiled, sort_keys=True, separators=(',', ':')).encode('ascii')
        document = replace(self.document(), policies=(
            replace(self.policy, hostname_policy=current_raw),
        ))
        envelope = json.loads(document.encode())
        envelope['document']['policies'][0]['hostname_policy'] = legacy_document(compiled)
        document_raw = json.dumps(envelope['document'], sort_keys=True,
                                  separators=(',', ':')).encode('ascii')
        envelope['sha256'] = sha256(document_raw).hexdigest()
        legacy_raw = json.dumps(envelope, sort_keys=True, separators=(',', ':')).encode('ascii')

        reopened = NodeAuthorityDocument.decode(legacy_raw)

        normalized = reopened.policies[0].value()['hostname_policy']
        self.assertEqual(json.loads(reopened.policies[0].hostname_policy), normalized)
        self.assertEqual(set(normalized), set(compiled))
        self.assertTrue(all(normalized[field] == [] for field in ADDRESS_DOCUMENT_FIELDS))
        self.assertNotEqual(normalized['digest'], envelope['document']['policies'][0]
                            ['hostname_policy']['digest'])

    def test_legacy_policy_does_not_hide_an_invalid_current_policy(self):
        compiled = compile_policy(hostname_source(), public_suffixes=SUFFIXES)
        raw = json.dumps(compiled, sort_keys=True, separators=(',', ':')).encode('ascii')
        policies = sorted((replace(self.policy, hostname_policy=raw),
                           replace(self.policy, subject=str(uuid4()), hostname_policy=raw)),
                          key=lambda policy: policy.subject)
        envelope = json.loads(replace(self.document(), policies=tuple(policies)).encode())
        envelope['document']['policies'][0]['hostname_policy'] = legacy_document(compiled)
        def encode(value):
            body = json.dumps(value['document'], sort_keys=True, separators=(',', ':')).encode('ascii')
            return json.dumps({**value, 'sha256': sha256(body).hexdigest()},
                              sort_keys=True, separators=(',', ':')).encode('ascii')
        reopened = NodeAuthorityDocument.decode(encode(envelope))
        self.assertEqual(reopened.policies[1].value()['hostname_policy'], compiled)
        self.assertEqual(set(reopened.policies[0].value()['hostname_policy']), set(compiled))
        for change in ({'digest': '0' * 64}, {'expires_at': 'later'}, {'unknown': True},
                       {'address_allows': [{'cidr': 'not-a-network', 'protocol': 'tcp', 'ports': [443]}]}):
            value = deepcopy(envelope)
            policy = value['document']['policies'][1]['hostname_policy']
            policy.update(change)
            if 'digest' not in change:
                body = json.dumps({k: v for k, v in policy.items() if k != 'digest'},
                                  sort_keys=True, separators=(',', ':')).encode('ascii')
                policy['digest'] = sha256(body).hexdigest()
            with self.subTest(change=change), self.assertRaises(ProviderDenied):
                NodeAuthorityDocument.decode(encode(value))
        value = json.loads(encode(envelope))
        value['sha256'] = '0' * 64
        with self.assertRaises(ProviderDenied):
            NodeAuthorityDocument.decode(json.dumps(value, sort_keys=True, separators=(',', ':')).encode('ascii'))

    def test_unknown_partial_corrupt_and_cross_node_documents_deny(self):
        raw = self.document().encode()
        decoded = json.loads(raw)
        cases = []
        unknown = {**decoded, 'extra': True}
        cases.append(json.dumps(unknown, sort_keys=True, separators=(',', ':')).encode())
        partial = dict(decoded)
        del partial['document']['sessions']
        cases.append(json.dumps(partial, sort_keys=True, separators=(',', ':')).encode())
        corrupt = dict(json.loads(raw))
        corrupt['sha256'] = '0' * 64
        cases.append(json.dumps(corrupt, sort_keys=True, separators=(',', ':')).encode())
        for candidate in cases:
            with self.subTest(candidate=candidate[:40]), self.assertRaises(ProviderDenied):
                NodeAuthorityDocument.decode(candidate)
        other = AtomicNodeAuthority(
            NodeAuthorityBinding(str(uuid4()), self.binding.tenant, self.binding.tenant_epoch),
            wall_ms=lambda: self.now)
        with self.assertRaisesRegex(ProviderDenied, 'scope mismatch'):
            other.install(raw, Enforcer())

    def test_install_acknowledges_only_after_enforcement_and_queries_share_barrier(self):
        started = threading.Event()
        release = threading.Event()

        class BlockingEnforcer:
            def apply(inner, document):
                started.set()
                release.wait(1)
                return True

        store = AtomicNodeAuthority(self.binding, wall_ms=lambda: self.now)
        result = []
        worker = threading.Thread(
            target=lambda: result.append(store.install(self.document().encode(), BlockingEnforcer())))
        worker.start()
        self.assertTrue(started.wait(1))
        with self.assertRaisesRegex(ProviderDenied, 'unavailable'):
            store.session(self.digest)
        self.assertEqual(result, [])
        release.set()
        worker.join(1)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result[0].revision, 8)
        self.assertEqual(store.session(self.digest), self.session)
        self.assertEqual(store.policy(self.subject), self.policy)

    def test_required_restriction_blocks_old_and_racing_install(self):
        store = AtomicNodeAuthority(self.binding, wall_ms=lambda: self.now)
        store.install(self.document().encode(), Enforcer())
        store.require_revision(9)
        with self.assertRaises(ProviderDenied):
            store.session(self.digest)
        with self.assertRaisesRegex(ProviderDenied, 'required restriction'):
            store.install(self.document(revision=9, restriction=8).encode(), Enforcer())
        replacement = NodeAuthorityDocument(
            self.binding, 9, 9, self.now - 1_000, self.now + 60_000,
            (self.policy,), (self.session,))
        store.install(replacement.encode(), Enforcer())
        self.assertEqual(store.applied().restriction_high_water, 9)

    def test_restriction_arriving_during_enforcement_prevents_acknowledgment(self):
        store = AtomicNodeAuthority(self.binding, wall_ms=lambda: self.now)

        class RestrictingEnforcer:
            def apply(inner, document):
                store.require_revision(9)
                return True

        with self.assertRaisesRegex(ProviderDenied, 'changed during enforcement'):
            store.install(self.document().encode(), RestrictingEnforcer())
        with self.assertRaisesRegex(ProviderDenied, 'authority is unavailable'):
            store.applied()

    def test_a_renewal_keeps_the_current_document_readable_while_it_is_enforced(self):
        """The publisher reissues the document every few seconds with only
        the times moved; every such install refused every reader for as long
        as enforcement took (a shared install, 2026-09-20). A renewal keeps
        the current document readable; a failed renewal leaves it as it was;
        a change of policy, session, restriction mark or model settings, or
        an expired current document, closes reads as before."""
        store = AtomicNodeAuthority(self.binding, wall_ms=lambda: self.now)
        store.install(self.document().encode(), Enforcer())
        started, release = threading.Event(), threading.Event()

        class SlowEnforcer:
            def __init__(inner, outcome=True):
                inner.outcome = outcome
            def apply(inner, document):
                started.set()
                release.wait(5)
                if isinstance(inner.outcome, Exception):
                    raise inner.outcome
                return inner.outcome

        def renewal(revision, **changes):
            base = self.document(revision=revision)
            return replace(base, issued_at_ms=self.now, expires_at_ms=self.now + 61_000, **changes)

        worker = threading.Thread(target=store.install, args=(renewal(9).encode(), SlowEnforcer()))
        worker.start()
        try:
            self.assertTrue(started.wait(5))
            self.assertEqual(store.resolve(self.digest).applied.revision, 8)  # the current document serves
        finally:
            release.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(store.applied().revision, 9)
        # Failure is synchronous: keep the barrier released instead of waiting for its timeout.
        with self.assertRaisesRegex(ProviderDenied, 'enforcement failed'):
            store.install(renewal(10).encode(), SlowEnforcer(ProviderDenied('enforcement failed')))
        self.assertEqual(store.applied().revision, 9)
        # Session expiries advancing is still a renewal; a changed session is not.
        moved = replace(renewal(11), sessions=(replace(self.session, expires_at_ms=self.session.expires_at_ms + 5_000),))
        self.assertTrue(moved.renews(store._document))
        changed = replace(renewal(11), sessions=(replace(self.session, permission_revision=self.session.permission_revision + 1),))
        self.assertFalse(changed.renews(store._document))
        self.assertFalse(replace(renewal(11), restriction_high_water=7).renews(store._document))
        self.assertFalse(replace(renewal(11), policies=(replace(self.policy, operations=()),)).renews(store._document))
        self.assertFalse(renewal(9).renews(store._document))  # not advanced

    def test_a_document_being_enforced_behind_or_late_is_a_freshness_lapse(self):
        """Every reader was refused finally while each new node document was
        enforced, so every turn on a shared install died within its first
        rounds (iteration 51, 2026-09-19). The conditions under which no
        document is current are lapses of published freshness: the callers
        wait a bounded time and ask again."""
        store = AtomicNodeAuthority(self.binding, wall_ms=lambda: self.now)
        with self.assertRaises(FreshnessUnavailable):
            store.applied()  # nothing published yet
        store.install(self.document().encode(), Enforcer())
        started, release = threading.Event(), threading.Event()

        class SlowEnforcer:
            def apply(inner, document):
                started.set()
                release.wait(5)
                return True

        # A change (here a raised restriction mark) closes reads while it is
        # enforced; a pure renewal does not (see the renewal test).
        worker = threading.Thread(target=store.install,
                                  args=(self.document(revision=9, restriction=7).encode(), SlowEnforcer()))
        worker.start()
        self.assertTrue(started.wait(5))
        with self.assertRaises(FreshnessUnavailable):
            store.resolve(self.digest)  # enforcement in progress
        release.set()
        worker.join(5)
        self.assertEqual(store.applied().revision, 9)
        store.require_revision(10)
        with self.assertRaises(FreshnessUnavailable):
            store.session(self.digest)  # a restriction ahead of the applied document
        replacement = NodeAuthorityDocument(
            self.binding, 10, 10, self.now - 1_000, self.now + 60_000, (self.policy,), (self.session,))
        store.install(replacement.encode(), Enforcer())
        self.assertEqual(store.applied().revision, 10)
        with self.assertRaises(ProviderDenied) as missing:
            store.resolve(sha256(b'other').hexdigest())  # a login the document does not carry
        self.assertNotIsInstance(missing.exception, FreshnessUnavailable)
        self.now += 60_000
        with self.assertRaises(FreshnessUnavailable):
            store.applied()  # the publisher's cycle is late

    def test_expired_document_and_session_deny_without_fallback(self):
        store = AtomicNodeAuthority(self.binding, wall_ms=lambda: self.now)
        store.install(self.document().encode(), Enforcer())
        self.now += 31_000
        # A lapsed lease in a current document is named apart in the service log, still final.
        with self.assertRaisesRegex(ProviderDenied, '^Current node session lease has lapsed\\.$') as lapsed:
            store.session(self.digest)
        self.assertNotIsInstance(lapsed.exception, FreshnessUnavailable)
        self.now += 30_000
        with self.assertRaisesRegex(ProviderDenied, 'authority is unavailable'):
            store.policy(self.subject)
        restarted = AtomicNodeAuthority(self.binding, wall_ms=lambda: self.now)
        with self.assertRaisesRegex(ProviderDenied, 'authority is unavailable'):
            restarted.applied()

    def test_enforcement_failure_keeps_no_candidate_authority(self):
        store = AtomicNodeAuthority(self.binding, wall_ms=lambda: self.now)
        with self.assertRaisesRegex(ProviderDenied, 'not acknowledged'):
            store.install(self.document().encode(), Enforcer(False))
        with self.assertRaises(ProviderDenied):
            store.session(self.digest)
