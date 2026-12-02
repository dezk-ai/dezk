"""ADR 0056: every public operation of a store that shares one SQLite connection
runs under the store's lock, so two threads never interleave statements on it.

A read is not exempt. On 2026-10-14 the unlocked `RoomStore.due` raised
IndexError in a live run while another thread used the same connection."""
import ast
import inspect
import os
import tempfile
import threading
import time
import uuid

from django.test import SimpleTestCase

from . import bot_store, key_service, policy_decision, room_store, schedule_store, skill_store

STORES = (bot_store, key_service, policy_decision, room_store, schedule_store, skill_store)


def _unlocked(module):
    """Public methods of LeafLock classes that touch self.db without @synchronized."""
    tree = ast.parse(inspect.getsource(module))
    found = []
    for cls in (node for node in tree.body if isinstance(node, ast.ClassDef)):
        source = ast.get_source_segment(inspect.getsource(module), cls) or ''
        if 'LeafLock(' not in source:
            continue
        for method in (node for node in cls.body if isinstance(node, ast.FunctionDef)):
            if method.name.startswith('_'):
                continue
            decorators = {getattr(item, 'id', getattr(item, 'attr', None)) for item in method.decorator_list}
            if 'synchronized' in decorators or 'staticmethod' in decorators:
                continue
            body = ast.get_source_segment(inspect.getsource(module), method) or ''
            # A method may take the lock for only part of its body.
            if 'self.db' in body and 'with self.lock' not in body:
                found.append(f'{module.__name__}.{cls.name}.{method.name}')
    return found


class StoreLockTests(SimpleTestCase):
    def test_every_public_store_operation_on_the_connection_is_synchronized(self):
        self.assertEqual([name for module in STORES for name in _unlocked(module)], [])
