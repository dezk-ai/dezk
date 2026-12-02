from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from django.test import SimpleTestCase
from testing.edition_test_support import as_open_edition

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from desktop_runtime import GatewayBackend
from workspaces.firecracker import Owner, ProviderDenied


class PreparedDesktopAdmissionTests(SimpleTestCase):
    def setUp(self):
        self.owner = Owner(uuid4(), uuid4(), uuid4())
        self.binding = {"owner": self.owner.fields()}
        self.state = {"state": "stopped", "generation": 4, "owner": self.owner.fields()}
        self.adapter = GatewayBackend.__new__(GatewayBackend)
        self.adapter.store = SimpleNamespace(inspect=Mock(return_value=self.state), boot=Mock())
        self.adapter.backend = SimpleNamespace(
            root=Path("/provider"),
            guard_socket=lambda state: Path(f"/guard-{state['generation']}"),
        )
        self.adapter.audit_socket = "/audit"

    @patch('demo_boot.boot_initial_desktop')
    def test_first_desktop_boot_requires_never_used_workspace(self, boot):
        self.state['generation'] = 0
        self.adapter.first_desktop_boot(self.binding)
        boot.assert_called_once_with(self.adapter.store, self.owner)
        self.state['generation'] = 1
        with self.assertRaises(ProviderDenied):
            self.adapter.first_desktop_boot(self.binding)
        boot.assert_called_once()

    def test_unready_reopen_does_not_reserve_audit_or_boot(self):
        self.adapter.wait_prepared = Mock(side_effect=ProviderDenied('Not ready.'))
        with patch('desktop_runtime.rpc') as rpc:
            with self.assertRaisesMessage(ProviderDenied, 'Not ready'):
                self.adapter.reserve(self.binding)
        self.adapter.wait_prepared.assert_called_once_with(self.owner, self.state, timeout=0)
        self.adapter.store.boot.assert_not_called()
        rpc.assert_not_called()

    @patch("desktop_runtime.rpc")
    @patch("workspaces.desktop_provider.renewal_configuration",
           side_effect=ProviderDenied("Invalid desktop renewal enrollment."))
    def test_an_enrollment_that_does_not_serve_the_owner_denies_before_audit_or_boot(self, config, rpc):
        # No prepared supervisor is awaited; the enrollment check remains.
        with self.assertRaisesMessage(ProviderDenied, "Invalid desktop renewal enrollment"):
            self.adapter.prepare_desktop(self.binding)
        config.assert_called_once_with(Path("/provider"), self.owner.fields())
        self.adapter.store.boot.assert_not_called()
        rpc.assert_not_called()

    def test_running_automated_or_invalid_mode_denies_all_admission_stages(self):
        # No admission queue or bot slot is consulted: the host journal alone
        # must prevent issuing interactive authority for an automated guest.
        for mode in ('automated', None, 'unknown'):
            self.state.update(state='running', boot_mode=mode)
            for operation in (self.adapter.prepare_desktop, self.adapter.reserve, self.adapter.open):
                with self.subTest(mode=mode, operation=operation.__name__):
                    with patch('desktop_runtime.rpc') as rpc:
                        with self.assertRaises(ProviderDenied):
                            operation(self.binding)
                        rpc.assert_not_called()
                    self.adapter.store.boot.assert_not_called()
        # docs/editions.md: the lifecycle part of an extension gives the desktop adapter mixin that binds a wake
        # lifecycle; the open edition gives none, so its adapter binds none.
        class Binds:
            def bind_wake_lifecycle(self, lifecycle):
                self.wake_lifecycle = lifecycle
        with as_open_edition():
            adapter = GatewayBackend.__new__(GatewayBackend)
            self.assertIs(type(adapter), GatewayBackend)
            self.assertFalse(hasattr(adapter, 'bind_wake_lifecycle'))
            with patch('workspaces.firecracker.lifecycle_part', return_value=SimpleNamespace(desktop_adapter=Binds)):
                adapter = GatewayBackend.__new__(GatewayBackend)
        self.assertEqual(type(adapter).__mro__[1:3], (Binds, GatewayBackend))

    def test_running_desktop_still_prepares_reserves_and_opens(self):
        import time
        self.binding.update(epoch=1, policy_revisions={}, deadline=time.time() + 60)
        self.adapter.backend.jail = lambda state: Path('/jail')
        for explicit in (False, True):
            self.state.update(state='running')
            if explicit:
                self.state['boot_mode'] = 'desktop'
            else:
                self.state.pop('boot_mode', None)
            with self.subTest(explicit_mode=explicit):
                self.assertEqual(self.adapter.prepare_desktop(self.binding), 4)
                with patch('desktop_runtime.rpc', side_effect=['admit', 'terminate']):
                    self.assertEqual(self.adapter.reserve(self.binding), {
                        'admission': 'admit', 'termination': 'terminate'})
                with patch('desktop_runtime.rpc', side_effect=[
                        {'opened': False}, {'window': 'window', 'deadline': time.monotonic() + 30}]) as rpc:
                    placement = self.adapter.open(self.binding)
                    self.assertEqual(placement['generation'], 4)
                    self.assertEqual(rpc.call_args.args[1]['mode'], 'user-interactive')
                self.adapter.store.boot.assert_not_called()

    def test_desktop_request_ends_an_idle_bot_session_and_asks_the_page_to_retry(self):
        """ADR 0041: a running automated generation is the bot's held session. The
        attachment's first stage ends it through the chat host and answers the
        readiness-pending denial the page already retries on; the retry finds
        the workspace stopped and takes the ordinary retirement-then-boot path."""
        self.state.update(state='running', boot_mode='automated')
        self.binding.update(slot=str(uuid4()), generation=4, epoch=1, policy_revisions={})
        ended = []
        def end_session(reason, generation=None):
            ended.append((reason, generation))
            self.state.update(state='stopped', last_fenced_generation=4)
            self.state.pop('boot_mode')
        self.adapter.chat_host = SimpleNamespace(end_session=end_session)
        with patch('desktop_runtime.rpc', return_value='event') as rpc:
            with self.assertRaisesMessage(ProviderDenied, 'authority is not ready'):
                self.adapter.reserve(self.binding)
        self.assertEqual(ended, [('desktop-request', 4)])
        rpc.assert_not_called()  # no audit reservation for the refused attempt
        self.adapter.store.boot.assert_not_called()
        # The retry: stopped workspace, ordinary path.
        self.adapter.wait_prepared = Mock()
        self.adapter.store.boot.return_value = {'state': 'running', 'generation': 5, 'owner': self.owner.fields()}
        with patch('desktop_runtime.rpc', return_value='event'):
            self.assertEqual(self.adapter.reserve(self.binding), {'admission': 'event', 'termination': 'event'})
            self.assertEqual(self.adapter.prepare_desktop(self.binding), 5)
        self.assertEqual(ended, [('desktop-request', 4)])
        # Without a chat host, or with a turn in flight, no desktop and no session end.
        self.state.update(state='running', boot_mode='automated')
        del self.adapter.chat_host
        for operation in (self.adapter.reserve, self.adapter.prepare_desktop):
            with self.assertRaisesMessage(ProviderDenied, 'requires a desktop generation'):
                operation(self.binding)
        self.adapter.chat_host = SimpleNamespace(end_session=Mock(side_effect=ProviderDenied('An agent turn is in flight.')))
        with self.assertRaisesMessage(ProviderDenied, 'in flight'):
            self.adapter.reserve(self.binding)
        self.adapter.store.boot.assert_called_once()
