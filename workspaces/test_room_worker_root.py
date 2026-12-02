"""ADR 0133: a room turn's worker runs in a root of its own beside the owner's."""
import os
import pwd
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4

from .firecracker import Owner

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from published_bot_model_fixture import LiveModelFixture  # noqa: E402


class RoomWorkerRootTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.fixture = LiveModelFixture.__new__(LiveModelFixture)
        self.fixture.root = Path(self.directory.name)
        self.fixture.account = pwd.getpwuid(os.getuid())
        self.tenant, self.subject = uuid4(), uuid4()
        self.computer = Owner(self.tenant, self.subject, uuid4())
        self.fixture.owners = [self.computer]
        self.fixture.roots = {str(self.subject): self.fixture.root}
        self.fixture.workspace_roots = {}
        self.fixture.primary_workspace = {str(self.subject): str(self.computer.workspace)}
        self.fixture.experiment = SimpleNamespace(processes={'reviewer-' + str(self.computer.workspace)[:8]: object()})
        # Record whether the reviewer was still a required service when it closed.
        self.fixture.reviewers = SimpleNamespace(drop=lambda key: self.dropped.append(
            ('reviewer', key, 'reviewer-' + key[:8] in self.fixture.experiment.processes)) or True)
        self.dropped = []

    def test_a_room_workspace_gets_its_own_root_and_the_computer_keeps_the_owners(self):
        room = Owner(self.tenant, self.subject, uuid4())
        self.fixture.admit_owner(room)
        computer_key = self.fixture.root_key(self.computer.fields())
        room_key = self.fixture.root_key(room.fields())
        self.assertEqual(computer_key, str(self.subject))
        self.assertEqual(room_key, str(room.workspace))
        self.assertEqual(self.fixture.root_of(computer_key), self.fixture.root)
        room_root = self.fixture.root_of(room_key)
        self.assertNotEqual(room_root, self.fixture.root)
        self.assertTrue(room_root.is_dir())
        self.assertEqual(oct(room_root.stat().st_mode & 0o777), oct(0o700))
        # Admitting again, or the computer itself, changes nothing.
        self.fixture.admit_owner(room)
        self.fixture.admit_owner(self.computer)
        self.assertEqual(list(self.fixture.workspace_roots), [str(room.workspace)])
        self.fixture.experiment.processes['reviewer-' + str(room.workspace)[:8]] = object()
        self.fixture.release_workspace(room.workspace)
        self.assertEqual(self.dropped, [('reviewer', str(room.workspace), False)])
        self.assertEqual(list(self.fixture.experiment.processes), ['reviewer-' + str(self.computer.workspace)[:8]])
        # A new member's first login and a room turn admitted at once keep apart roots.
        import threading
        from unittest.mock import patch
        subject = uuid4()
        first, other = Owner(self.tenant, subject, uuid4()), Owner(self.tenant, subject, uuid4())
        chown, raced = os.chown, []
        def admitting_other(path, uid, gid):
            if not raced:
                raced.append(threading.Thread(target=self.fixture.admit_owner, args=(other,), daemon=True))
                raced[0].start()
                raced[0].join(0.2)
            chown(path, uid, gid)
        with patch('published_bot_model_fixture.os.chown', side_effect=admitting_other):
            self.fixture.admit_owner(first)
            raced[0].join(5)
        self.assertEqual(self.fixture.primary_workspace[str(subject)], str(first.workspace))
        self.assertIn(str(other.workspace), self.fixture.workspace_roots)
