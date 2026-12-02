"""Load only the fixed generated instance aliases of this edition and their measured catalog pins.

The fixed names are those of ``schema_instance_fingerprints.INSTANCES``: the instances of the open members of the
topology and of the members of an extension (docs/editions.md).
Canonical policies remain usable without optional alias artifacts.
This module imports no operator code and translates no runtime SQL.
"""
from dataclasses import replace
from importlib import import_module
import re

from .firecracker import ProviderDenied
from .runtime_postgresql_schema import runtime_rights


def fixed_alias_policy(schema, canonical):
    if type(schema) is not str:
        raise ProviderDenied(canonical.refusal)
    try:
        pins=import_module('.schema_instance_fingerprints',__package__)
        if schema not in pins.INSTANCES:
            raise ValueError
        generated=import_module('.'+schema+'_schema_generated',__package__)
        fingerprint=pins.FINGERPRINTS[schema]
        # An instance has the schema version and the generated contract of its canonical schema. Its runtime
        # rights are those of that contract and those that an extension adds to the instance (runtime_rights).
        source=import_module('.'+canonical.schema+'_schema_generated',__package__)
        if (generated.SCHEMA_NAME!=schema
                or generated.SCHEMA_VERSION!=source.SCHEMA_VERSION
                or type(generated.CATALOG_QUERIES) is not dict
                or set(generated.CATALOG_QUERIES)!=set(canonical.queries)
                or generated.COLUMNS!=canonical.columns
                or generated.TABLE_PRIVILEGES!=source.TABLE_PRIVILEGES
                or generated.UPDATES!=source.UPDATES
                or type(fingerprint) is not str or not re.fullmatch('[0-9a-f]{64}',fingerprint)):
            raise ValueError
        table_privileges,updates=runtime_rights(generated)
        return replace(canonical,schema=schema,columns=generated.COLUMNS,
            table_privileges=table_privileges,updates=updates,
            fingerprint=fingerprint,queries=generated.CATALOG_QUERIES,triggers=generated.TRIGGERS)
    except (ImportError,AttributeError,KeyError,TypeError,ValueError):
        raise ProviderDenied(canonical.refusal)from None
