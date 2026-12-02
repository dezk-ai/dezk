"""Context failures keep their closed reason without exposing request content."""
from unittest import TestCase

from .anthropic_model import AnthropicProfileV2
from .denials import diagnostic, from_exception, provider_refusal, public, relabeled
from .firecracker import ProviderDenied
from .test_profiles import TextProfileV1, ollama_profile
from .model_protocol import encode_context
from .remote_llama import RemoteLlamaProfileV2


class ContextLimitDiagnosticsTests(TestCase):
    def test_each_profile_rejects_oversize_context_with_the_actionable_reason(self):
        context = {'instructions': 'PRIVATE statement',
                   'messages': [{'role': 'user', 'content': 'PRIVATE question'}]}
        for profile in (TextProfileV1(), ollama_profile(), RemoteLlamaProfileV2(),
                        AnthropicProfileV2()):
            with self.subTest(profile=type(profile).__name__):
                profile.context_tokens = 1
                request = context if type(profile) is TextProfileV1 else {**context, 'tools': []}
                with self.assertRaises(ProviderDenied) as caught:
                    profile.request(request)
                error = relabeled('Host wrapper.', caught.exception)
                self.assertEqual(from_exception(error), diagnostic('model-context-limit'))
                message = public(from_exception(error))['message']
                self.assertIn('Admin → Models → Edit', message)
                self.assertIn('Context window (tokens)', message)
                self.assertIn('Maximum response (tokens)', message)
                self.assertIn('Earlier steps may have completed', message)
                self.assertNotIn('PRIVATE', message)
                if type(profile) is RemoteLlamaProfileV2:
                    # The parts of the refused request, as counts and sizes, for the run report; never content.
                    facts = caught.exception.context_bound
                    self.assertEqual((facts['context_tokens'], facts['messages'], facts['tools']), (1, 2, 0))
                    self.assertGreater(facts['bytes']['user'], 0)
                    self.assertNotIn('PRIVATE', repr(facts))


    def test_confirmed_provider_context_refusal_has_the_same_recovery_path(self):
        self.assertEqual(provider_refusal('context-limit'), diagnostic('model-context-limit'))
        self.assertEqual(provider_refusal('PRIVATE'), diagnostic('provider-request-refused'))
