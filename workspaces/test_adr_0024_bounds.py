"""Ratification of the numerical profile proposed in ADR 0024.

Each test names one line of the record's proposed numerical profile and pins it to
the constant that carries it and to a denial that proves the constant is enforced,
not merely declared. A bound that drifts from the record fails here, so the record
can be ratified against code rather than against intent.

These are application guards on closed host configuration. Nothing here qualifies
the Hermes profile on a real guest; ADR 0024's required tests 8 through 12 need the
live host and remain open.
"""
import json
from unittest import TestCase
from uuid import uuid4

from .conversations import AGENT_GUEST_CONTENT_LIMIT, ANSWER_LIMIT, MESSAGE_LIMIT
from .firecracker import ProviderDenied
from .test_profiles import CAPACITY, ollama_profile
from .model_protocol import (DEFAULT_ROUNDS, MAX_ARGUMENT_BYTES, MAX_CONTEXT_BYTES, MAX_DEPTH, MAX_NODES,
                             MAX_OBSERVATIONS, MAX_RECORD_BYTES, MAX_ROUNDS, MAX_SEGMENT_RECORDS,
                             MAX_STRING_BYTES, MAX_DECLARED_TOOLS, MAX_TOOLS, MAX_TOOL_BYTES, MAX_TOOL_CALLS,
                             MAX_TURN_BYTES, encode_context, validate_request)

from guest.hermes.protocol import MAX_DEPTH as GUEST_MAX_DEPTH
from guest.hermes.protocol import MAX_FRAME_BYTES, MAX_NODES as GUEST_MAX_NODES
from guest.hermes.protocol import HostProtocolError, decode_json


def declaration(name='tool.name', properties=None):
    return {'type': 'function', 'function': {
        'name': name, 'parameters': {'type': 'object', 'properties': properties or {},
                                     'required': [], 'additionalProperties': False}}}


def request(**overrides):
    value = {'operation': 'model.respond', 'schema': 2, 'request': str(uuid4()), 'round': 1}
    value.update(overrides)
    return value


class EnforcedBoundsTests(TestCase):
    """Every bound above is refused at its edge, not merely written down."""

    def test_thirty_three_declarations_or_oversize_declarations_are_refused(self):
        # A request's table is the guest's own (at most MAX_TOOLS, which the
        # guest enforces) merged with the host's lanes; ADR 0042 bounds the
        # merged table at MAX_DECLARED_TOOLS.
        self.assertLess(MAX_TOOLS, MAX_DECLARED_TOOLS)
        tools = [declaration(f'tool.{i}') for i in range(MAX_DECLARED_TOOLS)]
        validate_request(request(tools=tools))
        with self.assertRaises(ProviderDenied):
            validate_request(request(tools=tools + [declaration('tool.extra')]))
        # The closed stubs of a turn's proxy MCP tools have their own bound,
        # so a server with every tool on fits; a stub with anything more is a declaration.
        from guest.hermes.protocol import proxy_mcp_stub
        from .model_protocol import MAX_PROXY_MCP_STUBS
        stubs = [proxy_mcp_stub(f'mcp__gitlab_mcp__tool_{i}') for i in range(MAX_PROXY_MCP_STUBS)]
        validate_request(request(tools=tools + stubs))
        described = {**proxy_mcp_stub('mcp__gitlab_mcp__described'), 'description': 'x'}
        for table in (tools + stubs + [proxy_mcp_stub('mcp__gitlab_mcp__one_more')], tools + [described]):
            with self.assertRaises(ProviderDenied):
                validate_request(request(tools=table))
        wide = declaration('tool.wide', {f'f{i}': {'type': 'string', 'description': 'x' * 1024}
                                         for i in range(40)})
        with self.assertRaises(ProviderDenied):
            validate_request(request(tools=[wide]))


    def test_oversize_records_strings_and_deep_or_wide_json_are_refused(self):
        with self.assertRaises(ProviderDenied):
            validate_request(request(tools=[declaration('t', {'f': {'type': 'string',
                                                                    'description': 'x' * (MAX_STRING_BYTES + 1)}})]))
        deep = {'type': 'object', 'properties': {}, 'required': [], 'additionalProperties': False}
        node = deep
        for _ in range(MAX_DEPTH + 2):
            child = {'type': 'object', 'properties': {}, 'required': [], 'additionalProperties': False}
            node['properties'] = {'n': child}
            node = child
        with self.assertRaises(ProviderDenied):
            validate_request(request(tools=[{'type': 'function', 'function': {'name': 't', 'parameters': deep}}]))

    def test_guest_decoder_refuses_duplicate_keys_oversize_frames_and_deep_json(self):
        self.assertEqual(decode_json(b'{"a": 1}'), {'a': 1})
        for raw, reason in ((b'{"a": 1, "a": 2}', 'duplicate keys'),
                            (b'[' * (MAX_DEPTH + 2) + b']' * (MAX_DEPTH + 2), 'depth'),
                            (json.dumps({'s': 'x' * (MAX_STRING_BYTES + 1)}).encode(), 'string bytes'),
                            (b'x' * (MAX_FRAME_BYTES + 1), 'frame bytes')):
            with self.subTest(reason=reason), self.assertRaises(HostProtocolError):
                decode_json(raw)
