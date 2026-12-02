"""Closed operator-time namespace binding for an existing canonical Django app."""
import re

from .topology_bindings import OrdinaryTopologySelector
from .topology_protocol import SchemaInstanceBinding


def resolve_instance(spec, member):
    if member is None:
        return SchemaInstanceBinding(spec, spec.schema)
    selected = OrdinaryTopologySelector().bind(member).schema_instance
    if selected is None or selected.source != spec:
        raise ValueError('The fixed instance must match the current canonical service.')
    return selected


def validate_profile_instance(spec, member, profile):
    """Check real business fields; connector member identity is operator input."""
    binding = resolve_instance(spec, member)
    if member is not None:
        # docs/editions.md: the key class and the owner service that each member of an extension binds come from the
        # topology part of that extension (schema_authority.topology_bindings); the open edition has no such member.
        from .topology_bindings import _PART
        classes = {} if _PART is None else dict(_PART.KEY_CLASSES)
        owners = {} if _PART is None else dict(_PART.OWNERS)
        if ((member in classes and profile.key_class != classes[member])
                or (member in owners and profile.owner_service != owners[member])):
            raise ValueError('The protected profile business binding conflicts with its instance.')
    return binding


# A small lexical binder, not a SQL translator or another migration engine.
# It changes only audited namespace identifiers in committed migration operations.
_TOKEN = re.compile(r"--[^\n]*(?:\n|$)|/\*|\*/|[eE]'(?:''|\\.|[^'\\])*'|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$|[A-Za-z_][A-Za-z_0-9$]*|\s+|.", re.DOTALL)
_IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z_0-9$]*\Z')
_DOLLAR = re.compile(r'\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$\Z')


def bind_sql(text, binding):
    """Bind qualified identifiers and IN SCHEMA, preserving SQL literal bytes."""
    if binding.target_schema == binding.source.schema:
        return text
    source, target = binding.source.schema, binding.target_schema
    tokens = _TOKEN.findall(text)
    result, significant = [], []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == '/*':
            start, depth = i, 1
            i += 1
            while i < len(tokens) and depth:
                if tokens[i] == '/*': depth += 1
                if tokens[i] == '*/': depth -= 1
                i += 1
            if depth:
                raise ValueError('Unterminated migration SQL comment.')
            result.extend(tokens[start:i])
            continue
        if token.startswith('--') or token.isspace():
            result.append(token)
            i += 1
            continue
        if _DOLLAR.fullmatch(token):
            delimiter, end = token, i + 1
            while end < len(tokens) and tokens[end] != delimiter:
                end += 1
            if end == len(tokens):
                raise ValueError('Unterminated migration SQL body.')
            # Only the committed PL/pgSQL function-body context is supported.
            if not significant or significant[-1].upper() != 'AS':
                raise ValueError('Unsupported dollar-quoted migration context.')
            result.extend((delimiter, bind_sql(''.join(tokens[i + 1:end]), binding), delimiter))
            significant.append(delimiter)
            i = end + 1
            continue
        if token in ("'", '"'):
            raise ValueError('Unterminated migration SQL quoted value.')
        name = token[1:-1].replace('""', '"') if token.startswith('"') else token.lower()
        if name == source and (token.startswith('"') or _IDENTIFIER.fullmatch(token)):
            following = next((value for value in tokens[i + 1:]
                if not value.isspace() and not value.startswith('--')), None)
            if following != '.' and [value.upper() for value in significant[-2:]] != ['IN', 'SCHEMA']:
                raise ValueError('Unsupported canonical namespace identifier context.')
            token = '"' + target + '"' if token.startswith('"') else target
        result.append(token)
        significant.append(token)
        i += 1
    return ''.join(result)


def migration_sql(text):
    """Use the operator's already validated selection, never a runtime input."""
    from django.conf import settings
    if not hasattr(settings, 'SCHEMA_SPEC'):
        return text
    binding = resolve_instance(settings.SCHEMA_SPEC, settings.SCHEMA_INSTANCE)
    return bind_sql(text, binding)
