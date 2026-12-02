"""Private synthetic disk layout for the browser HOME startup contract.

This fake contains no certificate, credential, or live guest data.
It does not model a filesystem isolation boundary.
"""
from pathlib import Path


class BrowserHomeLayout:
    """Create observable old/new HOME state without a guest or browser."""

    def __init__(self, root):
        self.root = Path(root)
        self.home = self.root / 'home'
        self.profile = self.root / 'profile'
        self.profile.mkdir()
        (self.profile / 'preserved-profile').write_bytes(b'synthetic profile state')

    def store(self, relative, *, old=True, content=b'synthetic NSS bytes'):
        path = (self.root if old else self.home) / relative
        path.mkdir(parents=True)
        (path / 'cert9.db').write_bytes(content)
        (path / 'key4.db').write_bytes(b'synthetic key database bytes')
        return path
