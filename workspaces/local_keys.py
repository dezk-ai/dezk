"""The open key source of docs/editions.md: conversation and disk keys in a host directory.

The open edition has no separate key service (docs/editions.md decision 4). ``LocalKeys`` gives the
``create``, ``resolve`` and ``retire`` calls of a key client from a directory that
only the service user can read, so the content service and the encrypted disks keep their code.
A key file sits on the same host as the data that it encrypts, so it gives no protection at rest:
the open edition makes no such claim and its documentation recommends an encrypted volume.
Retirement deletes the key file, and with it the means to read the data it encrypted.
It takes the ``access`` and ``repair`` fields of a call and ignores them: it keeps no key service that would read
them. Each other further call and request field refuses here (``key_protocol.FurtherKeyCalls``).

The directory mode and owner are the operating-system control; the binding checks are
application guards.
"""

import hashlib
import json
import os
from pathlib import Path
import stat

from .firecracker import ProviderDenied
from .key_protocol import FurtherKeyCalls


KEY_BYTES = {'workspace-key': 64, 'conversation-key': 32}


class LocalKeys(FurtherKeyCalls):
    def __init__(self, root, *, owner_uid=None):
        """``owner_uid`` lets the root launcher provision keys for the service user that reads them."""
        self.root = Path(root)
        if owner_uid is not None and (os.geteuid() != 0 or type(owner_uid) is not int or owner_uid < 0):
            raise ProviderDenied('Only the root launcher provisions keys for another service user.')
        self.owner_uid = os.geteuid() if owner_uid is None else owner_uid
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if owner_uid is not None:
            os.chown(self.root, owner_uid, owner_uid)
        info = self.root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != self.owner_uid or info.st_mode & 0o077:
            raise ProviderDenied('The local key directory must be a private directory of this service.')

    def _path(self, handle, binding):
        if not isinstance(handle, str) or not handle or not isinstance(binding, dict):
            raise ProviderDenied('Invalid local key request.')
        if binding.get('class') not in KEY_BYTES:
            raise ProviderDenied('Local keys hold only conversation and workspace keys.')
        name = hashlib.sha256(json.dumps([handle, binding], sort_keys=True).encode()).hexdigest()
        return self.root / name, KEY_BYTES[binding['class']]

    def create(self, handle, binding, *, repair=None, access=None, **further):
        self._further_fields('create', further)
        path, size = self._path(handle, binding)
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            # A repeated create of the same handle and binding (a retried repair) keeps the key.
            if path.stat().st_size != size:
                raise ProviderDenied('Invalid local key file.') from None
            return {'handle': handle, 'binding': binding}
        if self.owner_uid != os.geteuid():
            os.fchown(descriptor, self.owner_uid, self.owner_uid)
        with os.fdopen(descriptor, 'wb') as out:
            out.write(os.urandom(size))
            out.flush()
            os.fsync(out.fileno())
        return {'handle': handle, 'binding': binding}

    def resolve(self, envelope, binding, *, access=None, repair=None, **further):
        self._further_fields('resolve', further)
        if not isinstance(envelope, dict) or envelope != {'handle': envelope.get('handle'), 'binding': binding}:
            raise ProviderDenied('Key handle binding mismatch.')
        path, size = self._path(envelope['handle'], binding)
        try:
            key = path.read_bytes()
        except FileNotFoundError:
            raise ProviderDenied('Local key unavailable.') from None
        if len(key) != size:
            raise ProviderDenied('Invalid local key file.')
        return key

    def retire(self, envelope, binding, *, repair=None, **further):
        self._further_fields('retire', further)
        if not isinstance(envelope, dict) or envelope != {'handle': envelope.get('handle'), 'binding': binding}:
            raise ProviderDenied('Key handle binding mismatch.')
        path, _ = self._path(envelope['handle'], binding)
        path.unlink(missing_ok=True)
        return {'retired': True}
