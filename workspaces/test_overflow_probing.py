"""Unit tests for overflow probing with pending images and actual allow_tools."""
from django.test import SimpleTestCase

from workspaces import model_broker
from workspaces.denials import DiagnosticDenied
from workspaces.errors import ProviderDenied
from workspaces.model_broker_parts.turns_and_compaction import TurnsAndCompactionMixin
from workspaces.model_broker_round import _RespondV2Round


class _DummyBroker(TurnsAndCompactionMixin):
    def __init__(self, profile, *, turn_images=None, workspace_images=None, workspace_error=None):
        self.profile = profile
        self.hidden_context = {}
        self._forced_compaction = None
        self._overflow_compaction = None
        self._kept_runtime = (None, [])
        self._turn_images_payload = turn_images
        self._workspace_images_payload = workspace_images
        self._workspace_error = workspace_error
        self.overflow_calls = []

    def _bound_options(self, grant, round_number):
        return {}

    def _turn_key(self, grant):
        return ('turn', grant['message'])

    def _may_compact(self):
        return True

    def _with_turn_images(self, grant, context, assembled):
        if not self._turn_images_payload:
            return assembled
        msgs = list(assembled['messages'])
        msgs[-1] = {**msgs[-1], 'images': self._turn_images_payload}
        return {**assembled, 'messages': msgs}

    def _with_workspace_images(self, grant, records, assembled):
        if self._workspace_error is not None:
            raise self._workspace_error
        if not self._workspace_images_payload:
            return assembled
        msgs = list(assembled['messages'])
        msgs[-1] = {**msgs[-1], 'images': [*msgs[-1].get('images', ()), *self._workspace_images_payload]}
        return {**assembled, 'messages': msgs}


class OverflowProbingTests(SimpleTestCase):
    def test_overflow_probe_includes_images_and_actual_allow_tools_without_mutating_raw_context(self):
        seen = []

        class ImageAwareProfile:
            endpoint = {'context_tokens': 100}

            def request(self, context, *, allow_tools=True, **options):
                seen.append((allow_tools, any(m.get('images') for m in context['messages'])))
                total_images = sum(len(m.get('images', ())) for m in context['messages'])
                if total_images > 0 or not allow_tools:
                    raise DiagnosticDenied('model-context-limit')
                return {}, 10, 10

        broker = _DummyBroker(
            ImageAwareProfile(),
            turn_images=[{'media_type': 'image/png', 'data': 'a' * 200}],
            workspace_images=[{'media_type': 'image/png', 'data': 'b' * 200}],
        )
        rnd = _RespondV2Round(broker, 'ch', {})
        rnd.grant = {'message': 'm1'}
        rnd.context = {'compaction': {'turns': [], 'summary': False}}
        rnd.round_number = 8
        rnd.last_round = 8
        rnd.raw_context = {'instructions': 'sys', 'messages': [{'role': 'user', 'content': 'hi'}], 'tools': []}
        rnd.unkept = rnd.raw_context['messages']
        rnd.built = 1

        result = rnd.check_overflow_and_fit_context()
        self.assertIs(result, model_broker._REBUILD)
        self.assertEqual(seen, [(False, True)])
        self.assertNotIn('images', rnd.raw_context['messages'][0])

    def test_overflow_probe_defers_workspace_image_provider_denied(self):
        seen = []

        class NonVisionProfile:
            endpoint = {'context_tokens': 100}

            def request(self, context, *, allow_tools=True, **options):
                seen.append(allow_tools)
                return {}, 10, 10

        broker = _DummyBroker(NonVisionProfile(), workspace_error=ProviderDenied('no workspace images'))
        rnd = _RespondV2Round(broker, 'ch', {})
        rnd.grant = {'message': 'm1'}
        rnd.context = {'compaction': {'turns': [], 'summary': False}}
        rnd.round_number = 1
        rnd.last_round = 8
        rnd.raw_context = {'instructions': 'sys', 'messages': [{'role': 'user', 'content': 'hi'}], 'tools': []}
        rnd.unkept = rnd.raw_context['messages']
        rnd.built = 1

        self.assertIsNone(rnd.check_overflow_and_fit_context())
        self.assertEqual(seen, [True])

    def test_overflows_forwards_allow_tools_without_clobbering_options(self):
        recorded_calls = []

        class Profile:
            def request(self, context, *, allow_tools=True, **options):
                recorded_calls.append((allow_tools, options))
                return {}, 10, 10

        broker = _DummyBroker(Profile())
        self.assertFalse(broker._overflows({'messages': []}, {'bound_scale': 1.1}, allow_tools=False))
        self.assertFalse(broker._overflows({'messages': []}, {'allow_tools': False}, allow_tools=True))
        self.assertEqual(recorded_calls, [(False, {'bound_scale': 1.1}), (False, {})])
