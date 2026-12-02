"""ADR 0096 guest side: the turn's plugin entries, their frames, and the round's re-emitted declarations."""
import json
from unittest import TestCase

from guest.hermes.bridge import TurnBridge, _split_tools
from guest.hermes.protocol import (HostProtocolError, LOCAL_TOOL_DECLARATIONS, plugin_files_digest,
                                   validate_plugin_frame, validate_turn)
from workspaces.model_protocol import build_plugin_frame, build_turn_event

FILES = {'plugin.yaml': 'name: lint-report\n', '__init__.py': 'def register(ctx):\n    pass\n'}
PARAMETERS = {'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path'],
              'additionalProperties': False}
DECLARATION = {'type': 'function', 'function': {'name': 'lint_report', 'description': 'Summarise lint results.',
                                                'parameters': PARAMETERS}}


def entry(**changes):
    return {'name': 'lint-report', 'revision': 1, 'digest': plugin_files_digest(FILES), 'tools': [DECLARATION],
            'hooks': ['transform_tool_result'], **changes}


class Connection:
    def __init__(self, frames):
        self.data = b''.join(json.dumps(frame).encode() + b'\n' for frame in frames)

    def recv(self, size):
        chunk, self.data = self.data[:size], self.data[size:]
        return chunk

    def sendall(self, data):
        pass


class GuestPluginProtocolTests(TestCase):

    def test_reserved_names_collisions_and_bad_entries_are_refused(self):
        refused = [
            entry(tools=[{**DECLARATION, 'function': {**DECLARATION['function'], 'name': 'write_file'}}]),
            entry(tools=[{**DECLARATION, 'function': {**DECLARATION['function'], 'name': 'tool_call'}}]),
            entry(tools=[{**DECLARATION, 'function': {**DECLARATION['function'], 'name': 'connector.gitlab'}}]),
            entry(hooks=['pre_llm_call']),
            entry(tools=[], hooks=[]),
            entry(digest='x' * 64),
            entry(name='Bad Name'),
        ]
        for value in refused:
            with self.subTest(value=value), self.assertRaises(HostProtocolError):
                validate_turn({'operation': 'turn', 'schema': 1, 'text': 'go', 'cache_label': 'l', 'plugins': [value]})
        with self.assertRaises(HostProtocolError):
            validate_turn({'operation': 'turn', 'schema': 1, 'text': 'go', 'cache_label': 'l',
                           'plugins': [entry(), entry()]})
        frame = build_plugin_frame(entry(), FILES)
        for changed in ({**frame, 'files': {**FILES, 'x.py': 'y'}}, {**frame, 'revision': 2}, {**frame, 'extra': 1}):
            with self.subTest(changed=changed), self.assertRaises(HostProtocolError):
                validate_plugin_frame(changed, entry())
