"""Closed schema-version rules for the retained service profiles.

This module does not read credentials or select a database.
"""
from dataclasses import replace


def _current(value):
    return type(value.get('schema_version')) is int and value['schema_version'] == 2


def current_profile_policy(base):
    return replace(base, fields=base.fields | {'schema_version'},
        extra_check=lambda value, uid: _current(value) and
            (base.extra_check is None or base.extra_check(value, uid)))
