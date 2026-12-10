import base64
from unittest import TestCase
from uuid import uuid4

from unittest.mock import patch

from .firecracker import FreshnessUnavailable, ProviderDenied
from .key_service import KeyServiceCore
from .model_provider_key_runtime import ModelProviderKeyAuthority
from .secret_store import PlainValues
from testing.audit_sink_test_support import open_key_store


class ModelProviderKeyAuthorityTests(TestCase):
    def setUp(self):
        self.tenant = str(uuid4())
        self.run = str(uuid4())
        self.request = str(uuid4())
        self.binding = {
            "class": "model-provider-key",
            "owner": {"tenant": self.tenant},
            "provider": "anthropic",
            "provider_workspace": "workspace-a",
            "key_id": "key-a",
            "key_version": 1,
        }
        self.grant = {
            "run": self.run,
            "generation": 4,
            "sequence": 7,
            "owner": {"tenant": self.tenant, "subject": str(uuid4()),
                      "workspace": str(uuid4())},
        }
        self.answer = {"handle": str(uuid4()), "binding": self.binding}
        self.core = self.authority(lambda run: self.grant)

    def authority(self, dispatch, **changes):
        return ModelProviderKeyAuthority(dispatch, allowed_uid=100, registry=lambda tenant: self.answer,
                                         tenant=self.tenant, **changes)

    def resolve(self, **changes):
        request = {
            "operation": "resolve",
            "binding": self.binding,
            "dispatch": self.run,
            "generation": 4,
            "request": self.request,
            "round": 2,
            "reason": "model.respond",
            **changes,
        }
        return self.core.handle(request, 100)

    def test_exact_current_dispatch_admits_repeated_custody_checks(self):
        expected = {
            "tenant": self.tenant,
            "dispatch": self.run,
            "generation": 4,
            "sequence": 7,
            "profile": "registered",
        }
        self.assertEqual(self.resolve(), expected)
        self.assertEqual(self.resolve(), expected)
        self.assertEqual(self.resolve(), expected)

    def test_a_dispatch_freshness_lapse_is_held_not_denied(self):
        """The dispatch check answers a hold while the next node document is
        installed; the resolve waits for it instead of ending the round."""
        answers = [FreshnessUnavailable("held"), FreshnessUnavailable("held"), self.grant]
        calls = []

        def dispatch(run):
            calls.append(run)
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        self.core = self.authority(dispatch)
        with patch("workspaces.node_authority_runtime._sleep", lambda seconds: None):
            self.assertEqual(self.resolve()["sequence"], 7)
        self.assertEqual(calls, [self.run] * 3)

    def test_a_lasting_dispatch_lapse_is_raised_as_a_lapse_after_the_bound(self):
        clock = [0.]

        def dispatch(run):
            clock[0] += 1
            raise FreshnessUnavailable("held")

        self.core = self.authority(dispatch)
        with patch("workspaces.node_authority_runtime._sleep", lambda seconds: None), \
                patch("workspaces.node_authority_runtime._monotonic", lambda: clock[0]):
            with self.assertRaises(FreshnessUnavailable):
                self.resolve()
        self.assertLessEqual(clock[0], 8)

    def test_a_final_dispatch_denial_is_not_held(self):
        calls = []

        def dispatch(run):
            calls.append(run)
            raise ProviderDenied("Node dispatch operation denied.")

        self.core = self.authority(dispatch)
        with self.assertRaisesRegex(ProviderDenied, "operation denied"):
            self.resolve()
        self.assertEqual(len(calls), 1)

    def test_create_and_retire_are_limited_to_this_tenant(self):
        for operation in ("create", "retire"):
            self.assertEqual(
                self.core.handle({
                    "operation": operation,
                    "binding": self.binding,
                }, 100),
                {"tenant": self.tenant, "profile": "registered"},
            )
        foreign = {**self.binding, "owner": {"tenant": str(uuid4())}}
        with self.assertRaises(ProviderDenied):
            self.core.handle({"operation": "create", "binding": foreign}, 100)

    def test_the_authority_needs_a_registry_and_a_tenant(self):
        """ADR 0200 amendment 2026-10-21: no frozen manifest key exists, so an
        authority without the registry cannot be built."""
        for changes in ({"registry": None}, {"registry": "registry"}, {"tenant": None},
                        {"served": True}, {"current_for": 1}):
            arguments = {"allowed_uid": 100, "registry": lambda tenant: self.answer, "tenant": self.tenant,
                         **changes}
            with self.subTest(changes=changes), self.assertRaises((ProviderDenied, TypeError)):
                ModelProviderKeyAuthority(lambda run: self.grant, **arguments)
        with self.assertRaises(TypeError):
            ModelProviderKeyAuthority(self.binding, lambda run: self.grant, allowed_uid=100)

    def test_wrong_peer_dispatch_generation_tenant_and_shape_fail_closed(self):
        with self.assertRaises(ProviderDenied):
            self.core.handle({"operation": "create", "binding": self.binding}, 101)
        for changes in (
            {"dispatch": str(uuid4())},
            {"generation": 5},
            {"round": 101},
            {"reason": "connector.read"},
            {"extra": True},
        ):
            with self.subTest(changes=changes), self.assertRaises(ProviderDenied):
                self.resolve(**changes)
        self.grant["owner"]["tenant"] = str(uuid4())
        with self.assertRaises(ProviderDenied):
            self.resolve()

    def test_missing_or_failed_dispatch_denies(self):
        self.core = self.authority(lambda run: (_ for _ in ()).throw(ProviderDenied("ended")))
        with self.assertRaises(ProviderDenied):
            self.resolve()

    def test_real_custody_core_unwraps_only_through_current_dispatch_authority(self):
        custody = open_key_store(self, "model-provider-key", lambda request: self.core.handle(request, 100),
                                 resolver_uid=100)
        handle = str(uuid4())
        secret = base64.b64encode(b"sk-ant-private").decode()
        custody.handle({
            "action": "create", "handle": handle,
            "binding": self.binding, "secret": secret,
        }, 100)
        request = {
            "action": "resolve", "handle": handle,
            "binding": self.binding, "dispatch": self.run,
            "generation": 4, "request": self.request,
            "round": 2, "reason": "model.respond",
        }
        self.assertEqual(custody.handle(request, 100), secret)
        self.grant["generation"] = 5
        with self.assertRaises(ProviderDenied):
            custody.handle(request, 100)


class RegistryModeTests(TestCase):
    """ADR 0070: the authority follows the control plane's registration."""

    def setUp(self):
        self.tenant = str(uuid4())
        self.run = str(uuid4())
        self.first = {"class": "model-provider-key", "owner": {"tenant": self.tenant},
                      "provider": "anthropic", "provider_workspace": "workspace-a",
                      "key_id": "key-a", "key_version": 1}
        self.registered = {**self.first, "provider_workspace": "Team WS", "key_id": "k2", "key_version": 2}
        self.answer = None
        self.grant = {"run": self.run, "generation": 4, "sequence": 7,
                      "owner": {"tenant": self.tenant, "subject": str(uuid4()), "workspace": str(uuid4())}}
        self.core = ModelProviderKeyAuthority(lambda run: self.grant, allowed_uid=100,
                                              registry=lambda tenant: self.answer, tenant=self.tenant)

    def resolve(self, binding):
        return self.core.handle({"operation": "resolve", "binding": binding, "dispatch": self.run,
                                 "generation": 4, "request": str(uuid4()), "round": 1,
                                 "reason": "model.respond"}, 100)

    def test_without_a_registration_no_key_serves(self):
        for binding in (self.first, self.registered):
            with self.subTest(binding=binding), self.assertRaises(ProviderDenied):
                self.resolve(binding)

    def test_a_rotation_replaces_the_key_on_the_next_round(self):
        self.answer = {"handle": str(uuid4()), "binding": self.first}
        self.assertEqual(self.resolve(self.first)["profile"], "registered")
        self.answer = {"handle": str(uuid4()), "binding": self.registered}
        self.assertEqual(self.resolve(self.registered)["profile"], "registered")
        with self.assertRaises(ProviderDenied):
            self.resolve(self.first)

    def test_create_and_retire_admit_any_version_of_this_tenants_key_only(self):
        for operation in ("create", "retire"):
            self.assertEqual(self.core.handle({"operation": operation, "binding": self.registered}, 100),
                             {"tenant": self.tenant, "profile": "registered"})
        foreign = {**self.registered, "owner": {"tenant": str(uuid4())}}
        with self.assertRaises(ProviderDenied):
            self.core.handle({"operation": "create", "binding": foreign}, 100)

    def test_a_registry_answer_for_another_tenant_or_a_failed_registry_denies(self):
        self.answer = {"handle": str(uuid4()), "binding": {**self.registered, "owner": {"tenant": str(uuid4())}}}
        with self.assertRaises(ProviderDenied):
            self.resolve(self.registered)
        self.core = ModelProviderKeyAuthority(
            lambda run: self.grant, allowed_uid=100, tenant=self.tenant,
            registry=lambda tenant: (_ for _ in ()).throw(ProviderDenied("registry down")))
        with self.assertRaises(ProviderDenied):
            self.resolve(self.registered)


class TestResolveAndRegistrarTests(TestCase):
    """ADR 0076: the Models tab's Test reads the current key (reason `model.test`)
    through the registrar or dedicated tester, without model-round access."""

    def setUp(self):
        self.tenant = str(uuid4())
        self.run = str(uuid4())
        self.registered = {"class": "model-provider-key", "owner": {"tenant": self.tenant},
                           "provider": "anthropic", "provider_workspace": "Team WS",
                           "key_id": "k2", "key_version": 2}
        self.answer = None
        self.grant = {"run": self.run, "generation": 4, "sequence": 7,
                      "owner": {"tenant": self.tenant, "subject": str(uuid4()), "workspace": str(uuid4())}}
        self.core = ModelProviderKeyAuthority(lambda run: self.grant, allowed_uid=100,
                                              registry=lambda tenant: self.answer, tenant=self.tenant)

    def test_a_test_resolve_admits_only_the_current_binding_and_needs_no_dispatch(self):
        request = {"operation": "resolve", "binding": self.registered, "reason": "model.test"}
        with self.assertRaises(ProviderDenied):  # no key registered yet
            self.core.handle(request, 100)
        self.answer = {"handle": str(uuid4()), "binding": self.registered}
        self.assertEqual(self.core.handle(request, 100), {"tenant": self.tenant, "profile": "registered"})
        # ADR 0305: dictation and the provider voice (slice 2) read the same current key under their own reasons.
        for reason in ("speech.transcribe", "speech.speak"):
            self.assertEqual(self.core.handle({**request, "reason": reason}, 100),
                             {"tenant": self.tenant, "profile": "registered"})
        older = {**self.registered, "key_version": 1}
        for bad in ({**request, "binding": older},
                    {**request, "dispatch": self.run},
                    {**request, "reason": "model.probe"},
                    {**request, "binding": {**self.registered, "owner": {"tenant": str(uuid4())}}}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                self.core.handle(bad, 100)
        with self.assertRaises(ProviderDenied):
            self.core.handle(request, 101)

    def test_custody_admits_the_registrar_to_create_retire_and_test_but_never_to_resolve_a_round(self):
        custody = open_key_store(self, "model-provider-key", lambda request: self.core.handle(request, 100),
                                 resolver_uid=100, registrar_uid=510001, tester_uid=510002)
        handle = str(uuid4())
        secret = base64.b64encode(b"sk-ant-registered-from-the-page").decode()
        # The control plane (registrar) creates; the row it then saves is what the registry answers.
        self.assertEqual(custody.handle({"action": "create", "handle": handle, "binding": self.registered,
                                         "secret": secret}, 510001),
                         {"handle": handle, "binding": self.registered})
        self.answer = {"handle": handle, "binding": self.registered}
        test = {"action": "resolve", "handle": handle, "binding": self.registered, "reason": "model.test"}
        speech = {**test, "reason": "speech.transcribe"}
        spoken = {**test, "reason": "speech.speak"}
        self.assertEqual(custody.handle(test, 510002), secret)
        self.assertEqual(custody.handle(speech, 510002), secret)
        self.assertEqual(custody.handle(spoken, 510002), secret)
        # With a separate tester, the registrar (the web identity) reads no key, for a test, dictation or speech output.
        for request in (test, speech, spoken):
            with self.subTest(reason=request["reason"]), self.assertRaises(ProviderDenied):
                custody.handle(request, 510001)
        for denied in (dict(action='create', handle=handle, binding=self.registered, secret=secret),
                       dict(action='retire', handle=handle, binding=self.registered)):
            with self.subTest(registry_action=denied['action']), self.assertRaises(ProviderDenied):
                custody.handle(denied, 510002)
        # A round's resolve is the model account's alone, under its dispatch.
        round_request = {"action": "resolve", "handle": handle, "binding": self.registered, "dispatch": self.run,
                         "generation": 4, "request": str(uuid4()), "round": 1, "reason": "model.respond"}
        self.assertEqual(custody.handle(round_request, 100), secret)
        for bad, uid in ((round_request, 510001),
                         (round_request, 510002),
                         ({**test, "reason": "model.respond"}, 510001),
                         ({**test, "dispatch": self.run}, 510001),
                         (test, 510003)):
            with self.subTest(bad=bad, uid=uid), self.assertRaises(ProviderDenied):
                custody.handle(bad, uid)
        # A retired key answers no test: custody refuses the handle.
        self.assertIsNone(custody.handle({"action": "retire", "handle": handle, "binding": self.registered}, 510001))
        with self.assertRaises(ProviderDenied):
            custody.handle(test, 510002)
        # The audit requests name the reason and the caller, never the secret.
        rows = [row['metadata'] for row in custody.audit.records.event_page(0, 5000)]
        self.assertTrue(any("model.test" in row for row in rows))
        self.assertTrue(any("speech.transcribe" in row for row in rows))
        self.assertTrue(any("speech.speak" in row for row in rows))
        self.assertFalse(any("registered-from-the-page" in row or secret in row for row in rows))
        # A registrar is a model-provider-key identity distinct from the resolver.
        for key_class, registrar in (("workspace-key", 510001), ("model-provider-key", 100), ("model-provider-key", "x")):
            with self.subTest(key_class=key_class, registrar=registrar), self.assertRaises(ProviderDenied):
                KeyServiceCore(None, lambda r: None, lambda r: None, PlainValues(),
                               allowed_uid=100, key_class=key_class, registrar_uid=registrar, records=object())
        for options in ({'tester_uid': 100}, {'tester_uid': 510001}, {'tester_uid': True},
                        {'tester_uid': 0}, {'tester_uid': 2**32-1},
                        {'tester_uid': 510002, 'reviewer_uid': 510002},
                        {'tester_uid': 510002, 'key_class': 'delegated-token'}):
            with self.subTest(options=options), self.assertRaises(ProviderDenied):
                # The refusal comes before the service reaches any store.
                KeyServiceCore(None, lambda r: None, lambda r: None,
                    PlainValues(), allowed_uid=100, records=object(),
                    **({'key_class': 'model-provider-key', 'registrar_uid': 510001} | options))


class AdministrativeRoundTests(TestCase):
    """ADR 0015 administrative round section: `admin.respond` resolves the
    tenant's current key with no dispatch, for the administrative round
    service's own identity only, which may present no other reason."""

    def setUp(self):
        self.tenant = str(uuid4())
        self.run = str(uuid4())
        self.registered = {"class": "model-provider-key", "owner": {"tenant": self.tenant},
                           "provider": "anthropic", "provider_workspace": "Team WS",
                           "key_id": "k2", "key_version": 2}
        self.answer = None
        self.grant = {"run": self.run, "generation": 4, "sequence": 7,
                      "owner": {"tenant": self.tenant, "subject": str(uuid4()), "workspace": str(uuid4())}}
        self.core = ModelProviderKeyAuthority(lambda run: self.grant, allowed_uid=100,
                                              registry=lambda tenant: self.answer, tenant=self.tenant)
        self.task = "t" * 32

    def admin(self, **changes):
        return {"operation": "resolve", "binding": self.registered, "task": self.task, "round": 1,
                "reason": "admin.respond", **changes}

    def test_the_authority_admits_only_the_current_binding_and_the_closed_shape(self):
        with self.assertRaises(ProviderDenied):  # no key registered yet
            self.core.handle(self.admin(), 100)
        self.answer = {"handle": str(uuid4()), "binding": self.registered}
        self.assertEqual(self.core.handle(self.admin(), 100),
                         {"tenant": self.tenant, "profile": "registered", "task": self.task, "round": 1,
                          "reason": "admin.respond"})
        for bad in (self.admin(binding={**self.registered, "key_version": 1}),
                    self.admin(binding={**self.registered, "owner": {"tenant": str(uuid4())}}),
                    self.admin(task="short"), self.admin(round=0), self.admin(round=True),
                    {**self.admin(), "dispatch": self.run}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                self.core.handle(bad, 100)

    def test_custody_admits_admin_respond_from_the_administrative_identity_only(self):
        self.answer = {"handle": str(uuid4()), "binding": self.registered}
        custody = open_key_store(self, "model-provider-key", lambda request: self.core.handle(request, 100),
                                 resolver_uid=100, registrar_uid=510001,
                                 # The broker domain runs the admin round and the model-selection registry
                                 # as one account.
                                 reviewer_uid=0, admin_uid=510003, tester_uid=510003)
        handle = str(uuid4())
        secret = base64.b64encode(b"sk-ant-administrative-round").decode()
        custody.handle({"action": "create", "handle": handle, "binding": self.registered,
                        "secret": secret}, 510001)
        self.answer = {"handle": handle, "binding": self.registered}
        admin = {"action": "resolve", "handle": handle, "binding": self.registered, "task": self.task,
                 "round": 1, "reason": "admin.respond"}
        self.assertEqual(custody.handle(admin, 510003), secret)
        round_request = {"action": "resolve", "handle": handle, "binding": self.registered,
                         "dispatch": self.run, "generation": 4, "request": str(uuid4()), "round": 1,
                         "reason": "model.respond"}
        test = {"action": "resolve", "handle": handle, "binding": self.registered, "reason": "model.test"}
        self.assertEqual(custody.handle(test, 510003), secret)
        for bad, uid in ((admin, 100), (admin, 510001), (admin, 0), (admin, 510004),
                         (round_request, 510003), ({**test, "reason": "review.respond"}, 510003),
                         ({"action": "retire", "handle": handle, "binding": self.registered}, 510003),
                         ({**admin, "dispatch": self.run}, 510003),
                         ({**admin, "task": "x"}, 510003)):
            with self.subTest(bad=bad, uid=uid), self.assertRaises(ProviderDenied):
                custody.handle(bad, uid)
        rows = [row['metadata'] for row in custody.audit.records.event_page(0, 5000)]
        self.assertTrue(any("admin.respond" in row and self.task in row for row in rows))
        self.assertFalse(any(secret in row for row in rows))
        for admin_uid in (100, 510001, 0, -1, "x"):
            with self.subTest(admin_uid=admin_uid), self.assertRaises(ProviderDenied):
                KeyServiceCore(None, lambda r: None, lambda r: None, PlainValues(), allowed_uid=100,
                               key_class="model-provider-key", registrar_uid=510001, reviewer_uid=0,
                               admin_uid=admin_uid, records=object())
        with self.assertRaises(ProviderDenied):
            KeyServiceCore(None, lambda r: None, lambda r: None, PlainValues(), allowed_uid=100,
                           key_class="workspace-key", admin_uid=510003, records=object())


class WorldModeTests(TestCase):
    """ADR 0070 amendment 2026-10-12: one authority admits every company the
    world serves, each against its own registered binding and dispatch."""

    def setUp(self):
        self.launch, self.other, self.unserved = (str(uuid4()) for _ in range(3))
        self.bindings = {tenant: {"class": "model-provider-key", "owner": {"tenant": tenant},
                                  "provider": "anthropic", "provider_workspace": "WS", "key_id": "k",
                                  "key_version": 1}
                         for tenant in (self.launch, self.other, self.unserved)}
        self.answers = {}
        self.runs = {self.launch: str(uuid4()), self.other: str(uuid4())}
        self.grants = {run: {"run": run, "generation": 4, "sequence": 7,
                             "owner": {"tenant": tenant, "subject": str(uuid4()), "workspace": str(uuid4())}}
                       for tenant, run in self.runs.items()}
        self.core = ModelProviderKeyAuthority(
            self.dispatch, allowed_uid=100, registry=self.registry, tenant=self.launch, served=self.served)

    def dispatch(self, run):
        if run not in self.grants:
            raise ProviderDenied("ended")
        return self.grants[run]

    def registry(self, tenant, provider="anthropic"):
        return self.answers.get(tenant)

    def served(self, tenant):
        # The node's answer: True for a company it holds a journal for, else a refusal.
        if tenant not in (self.launch, self.other):
            raise ProviderDenied("Model-key company is not served by this world.")
        return True

    def register(self, tenant):
        self.answers[tenant] = {"handle": str(uuid4()), "binding": self.bindings[tenant]}

    def round(self, binding, run, **changes):
        return {"operation": "resolve", "binding": binding, "dispatch": run, "generation": 4,
                "request": str(uuid4()), "round": 1, "reason": "model.respond", **changes}

    def review(self, binding, run):
        return self.round(binding, run, tool_call=None, review="a" * 64, reason="review.respond")

    def test_each_served_company_is_admitted_against_its_own_binding_and_dispatch(self):
        for tenant in (self.launch, self.other):
            for operation in ("create", "retire"):
                self.assertEqual(self.core.handle({"operation": operation, "binding": self.bindings[tenant]}, 100),
                                 {"tenant": tenant, "profile": "registered"})
            self.register(tenant)
            answer = self.core.handle(self.round(self.bindings[tenant], self.runs[tenant]), 100)
            self.assertEqual((answer["tenant"], answer["dispatch"]), (tenant, self.runs[tenant]))
            self.assertEqual(self.core.handle({"operation": "resolve", "binding": self.bindings[tenant],
                                               "reason": "model.test"}, 100),
                             {"tenant": tenant, "profile": "registered"})
            review = self.core.handle(self.review(self.bindings[tenant], self.runs[tenant]), 100)
            self.assertEqual((review["tenant"], review["reason"]), (tenant, "review.respond"))

    def test_one_companys_round_cannot_resolve_another_companys_key(self):
        self.register(self.launch)
        self.register(self.other)
        for binding, run in ((self.bindings[self.other], self.runs[self.launch]),
                             (self.bindings[self.launch], self.runs[self.other])):
            for request in (self.round(binding, run), self.review(binding, run)):
                with self.subTest(request=request), \
                        self.assertRaisesRegex(ProviderDenied, "dispatch authority ended"):
                    self.core.handle(request, 100)
        # Another version of the other company's key is not its current binding.
        older = {**self.bindings[self.other], "key_version": 2}
        with self.assertRaisesRegex(ProviderDenied, "binding is unavailable"):
            self.core.handle(self.round(older, self.runs[self.other]), 100)

    def test_a_company_without_a_registration_or_not_served_is_refused(self):
        # A served company with no registered key has no frozen fallback.
        for request in (self.round(self.bindings[self.other], self.runs[self.other]),
                        {"operation": "resolve", "binding": self.bindings[self.other], "reason": "model.test"}):
            with self.subTest(request=request), self.assertRaisesRegex(ProviderDenied, "binding is unavailable"):
                self.core.handle(request, 100)
        # A company the node does not serve is refused for every operation,
        # even when the registry and the dispatch would answer for it.
        run = str(uuid4())
        self.answers[self.unserved] = {"handle": str(uuid4()), "binding": self.bindings[self.unserved]}
        self.grants[run] = {"run": run, "generation": 4, "sequence": 1,
                            "owner": {"tenant": self.unserved, "subject": str(uuid4()), "workspace": str(uuid4())}}
        binding = self.bindings[self.unserved]
        for request in ({"operation": "create", "binding": binding}, {"operation": "retire", "binding": binding},
                        {"operation": "resolve", "binding": binding, "reason": "model.test"},
                        self.round(binding, run), self.review(binding, run)):
            # The same refusal as an unregistered key: the company appears not to exist.
            with self.subTest(request=request), self.assertRaisesRegex(ProviderDenied, "binding is unavailable"):
                self.core.handle(request, 100)
        # Only an exact True from the node admits a company.
        for answer in (None, 1, "yes"):
            core = ModelProviderKeyAuthority(self.dispatch, allowed_uid=100, registry=self.registry,
                                             tenant=self.launch, served=lambda tenant, answer=answer: answer)
            with self.subTest(answer=answer), self.assertRaises(ProviderDenied):
                core.handle({"operation": "create", "binding": self.bindings[self.other]}, 100)

    def test_custody_keeps_two_companies_keys_apart(self):
        custody = open_key_store(self, "model-provider-key", lambda request: self.core.handle(request, 100),
                                 resolver_uid=100, registrar_uid=510001)
        handles, secrets = {}, {}
        for tenant in (self.launch, self.other):
            handles[tenant] = str(uuid4())
            secrets[tenant] = base64.b64encode(f"sk-{tenant}".encode()).decode()
            self.assertEqual(custody.handle({"action": "create", "handle": handles[tenant],
                                             "binding": self.bindings[tenant], "secret": secrets[tenant]},
                                            510001),
                             {"handle": handles[tenant], "binding": self.bindings[tenant]})
            self.answers[tenant] = {"handle": handles[tenant], "binding": self.bindings[tenant]}

        def resolve(tenant, run, binding=None):
            return custody.handle({"action": "resolve", "handle": handles[tenant],
                                   "binding": binding or self.bindings[tenant], "dispatch": run,
                                   "generation": 4, "request": str(uuid4()), "round": 1,
                                   "reason": "model.respond"}, 100)

        for tenant in (self.launch, self.other):
            self.assertEqual(resolve(tenant, self.runs[tenant]), secrets[tenant])
        # The launch company's round cannot resolve the other company's
        # handle, under either company's binding.
        with self.assertRaises(ProviderDenied):
            resolve(self.other, self.runs[self.launch])
        with self.assertRaises(ProviderDenied):
            resolve(self.other, self.runs[self.launch], self.bindings[self.launch])
        # A retire naming one company cannot retire the other company's handle.
        with self.assertRaisesRegex(ProviderDenied, "Wrong binding"):
            custody.handle({"action": "retire", "handle": handles[self.other],
                            "binding": self.bindings[self.launch]}, 510001)
        self.assertEqual(resolve(self.other, self.runs[self.other]), secrets[self.other])
        # A company the node does not serve cannot create a key at all.
        with self.assertRaises(ProviderDenied):
            custody.handle({"action": "create", "handle": str(uuid4()),
                            "binding": self.bindings[self.unserved],
                            "secret": base64.b64encode(b"sk-unserved").decode()}, 510001)
        # The audit requests name each company and never a secret.
        rows = [row['metadata'] for row in custody.audit.records.event_page(0, 5000)]
        for tenant in (self.launch, self.other):
            self.assertTrue(any(tenant in row for row in rows))
        self.assertFalse(any(secret in row for row in rows for secret in secrets.values()))

    def test_without_world_mode_only_the_launch_company_is_admitted_as_before(self):
        grant = self.grants[self.runs[self.launch]]
        self.register(self.other)
        core = ModelProviderKeyAuthority(lambda run: grant, allowed_uid=100, registry=self.registry,
                                         tenant=self.launch)
        for request in ({"operation": "create", "binding": self.bindings[self.other]},
                        {"operation": "resolve", "binding": self.bindings[self.other], "reason": "model.test"}):
            with self.subTest(request=request), self.assertRaisesRegex(ProviderDenied, "binding is unavailable"):
                core.handle(request, 100)
        # In world mode the launch company has no fallback either: it needs its own registration.
        world = ModelProviderKeyAuthority(self.dispatch, allowed_uid=100, tenant=self.launch,
                                          registry=lambda tenant, provider="anthropic": None, served=self.served)
        with self.assertRaisesRegex(ProviderDenied, "binding is unavailable"):
            world.handle(self.round(self.bindings[self.launch], self.runs[self.launch]), 100)
        # A served check must be callable.
        with self.assertRaises(ProviderDenied):
            ModelProviderKeyAuthority(lambda run: grant, allowed_uid=100, registry=self.registry,
                                      tenant=self.launch, served=True)

    def test_world_configuration_is_closed_to_a_node_registry(self):
        from .model_provider_key_runtime import configured_world
        for registry, world in (({"socket": "/run/registry.sock", "uid": 5}, True), (None, True), (None, False),
                                ({"node": {}}, "yes"), ({"node": {}}, 1)):
            with self.subTest(registry=registry, world=world), self.assertRaises(ProviderDenied):
                configured_world(registry, world)
