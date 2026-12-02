"""Pinned discovery declarations and identity-free version handshake."""
import re


def declaration(name, description, properties, required):
    return {'type': 'function', 'function': {'name': name, 'description': description,
        'parameters': {'type': 'object', 'additionalProperties': False,
                       'properties': properties, 'required': required}}}


BRIDGE_DECLARATIONS = (
    declaration('tool_search', 'Find eligible host tools by exact name or service and action. Describe before calling.', {
        'queries': {'type': 'array', 'minItems': 1, 'maxItems': 4,
                    'items': {'type': 'string', 'description': 'Nonempty query, at most 256 UTF-8 bytes.'}},
        'limit': {'type': 'integer', 'description': 'One to ten hits per query; default five.'}}, ['queries']),
    declaration('tool_describe', 'Load complete schemas for up to five eligible host tools. Request fewer on response-budget.', {
        'names': {'type': 'array', 'minItems': 1, 'maxItems': 5,
                  'items': {'type': 'string', 'description': 'Exact tool name, at most 64 characters.'}}}, ['names']),
    declaration('tool_call', 'Execute one host tool with its exact described arguments.', {
        'calls': {'type': 'array', 'minItems': 1, 'maxItems': 1, 'items': {
            'type': 'object', 'additionalProperties': False,
            'properties': {'name': {'type': 'string'},
                           'arguments': {'type': 'object', 'additionalProperties': True,
                                         'properties': {}, 'required': []}},
            'required': ['name', 'arguments']}}}, ['calls']),
)
BRIDGE_BY_NAME = {item['function']['name']: item for item in BRIDGE_DECLARATIONS}


def valid_descriptor(value):
    return (type(value) is dict and set(value) == {'schema', 'revision'}
            and type(value['schema']) is int and value['schema'] == 1
            and type(value['revision']) is str
            and re.fullmatch('[0-9a-f]{64}', value['revision']) is not None)


def acknowledgement(descriptor):
    return {'operation': 'catalog.ready', **descriptor}
