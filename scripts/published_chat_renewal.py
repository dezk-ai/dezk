"""Opt-in synthetic node renewal composition; no new bot compute authority.

An internal change retired the old-mode desktop publisher probes of this fixture.
This fixture does not qualify production deployment.
"""
import json
import threading
import time
from uuid import uuid4

from host_support import wait_for
from fixture_helpers import paused_process
from workspaces.firecracker import ProviderDenied, durable_json


# Owner admissions run on several threads; each changes the whole renewal file.
_RENEWAL_FILE_LOCK = threading.Lock()


class NodeChatRenewal:
    """Browser renewal observations of the node desktop; no desktop publisher or consumer database."""
    def __init__(self, experiment, owner, backend, model, publication, owners=None, *, store):
        self.experiment, self.owner, self.backend, self.model = experiment, owner, backend, model
        self.store = store
        self.owners = list(owners) if owners else [owner]
        self.node_sessions = model.node_sessions

    def gateway_options(self):
        from workspaces.desktop_node_gateway import NodeDesktopGateway
        return {'gateway_class': NodeDesktopGateway}

    def start(self, timeout=None):
        pass

    def close_preparation(self, store):
        pass

    def admit_owner(self, owner):
        # ADR 0107: an owner of any company this node serves; the node itself
        # answers which companies those are.
        from workspaces.node_authority import NodeAuthorityBinding
        from workspaces.node_authority_runtime import current_company_binding
        current_company_binding(self.node_sessions['socket'],
                                launch=NodeAuthorityBinding(**self.node_sessions['binding']),
                                server_uid=self.node_sessions['server_uid'], tenant=str(owner.tenant),
                                refusal='Node desktop owner requires the assigned tenant.')
        path = self.backend.root / 'renewal-config.json'
        # The provider lock covers the write: a check of the whole provider root holds that lock and refuses a
        # ``.pending`` file, so an unlocked write here could stop a start that was otherwise good.
        with self.store.workspace_locked(owner), _RENEWAL_FILE_LOCK:
            placement = json.loads(path.read_text())
            placement['supervisor_ids'].setdefault(str(owner.workspace), str(uuid4()))
            durable_json(path, placement)
        self.owners.append(owner)

    def observe(self, driver, store, csrf, *, rounds, queued_host=None):
        initial = store.inspect(self.owner)
        deadline = time.monotonic() + 80
        while True:
            response = driver.call('fetch', path='/desktop/api/status', method='POST',
                headers={'X-CSRFToken': csrf, 'Content-Type': 'application/json'}, body='{}')
            assert response['status'] == 200
            status = json.loads(response['text'])
            if status.get('state') != 'attached' or status.get('renewable') is not True:
                raise ProviderDenied('Renewable desktop status: ' + str(status) +
                    ' UI: ' + str(driver.call('desktop_status')))
            current = store.inspect(self.owner)
            assert current['state'] == 'running' and current['generation'] == initial['generation']
            if queued_host is not None:
                assert not queued_host.completed and not getattr(queued_host, 'turns', None)
            if status['renewal_sequence'] >= rounds:
                return {'generation': current['generation'], 'renewal_sequence': status['renewal_sequence']}
            if time.monotonic() >= deadline:
                raise ProviderDenied('Renewable chat observation timed out.')
            time.sleep(.5)

    def observe_stopped(self, store):
        initial = store.inspect(self.owner)
        assert initial['state'] == 'stopped'
        # Exceed every previous 30-second grant before requesting admission.
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            current = store.inspect(self.owner)
            assert current['state'] == 'stopped' and current['generation'] == initial['generation']
            assert not self.backend.running(initial)
            time.sleep(.5)

    def qualify_node_loss(self, driver, store, report):
        desktop = driver.call('connect')
        before = self.observe(driver, store, desktop['csrf'], rounds=2)
        publisher = self.experiment.processes['publisher']
        if publisher.poll() is not None:
            raise ProviderDenied('Node publisher is not running.')
        with paused_process(publisher.pid):
            started = time.monotonic()
            def fenced():
                current = store.inspect(self.owner)
                if (current['state'] != 'stopped'
                        or not self.backend.retirement_confirmed(current, before['generation'])):
                    raise ProviderDenied('Waiting for independent node expiry fencing.')
                return current
            wait_for(fenced, timeout=40)
            elapsed = time.monotonic() - started
            report['node_desktop_source_loss'] = {
                'generation': before['generation'], 'retirement_seconds': round(elapsed, 3),
                'independent_resources_retired': True,
                'desktop_publisher_present': 'desktop-publisher' in self.experiment.processes}
        desktop = driver.call('connect')
        recovered = self.observe(driver, store, desktop['csrf'], rounds=2)
        if recovered['generation'] <= before['generation']:
            raise ProviderDenied('Node desktop recovery reused a fenced generation.')
        report['node_desktop_source_loss']['reconnected'] = recovered
        started = time.monotonic()
        driver.call('logout')
        def revoked():
            from workspaces.service_rpc import rpc
            current = store.inspect(self.owner)
            if current['state'] == 'stopped' and self.backend.retirement_confirmed(current, recovered['generation']):
                return False
            if current['state'] == 'running' and current['generation'] == recovered['generation']:
                peer = rpc(self.backend.guard_socket(current), {'action': 'ping'})
                if peer['opened'] is False:
                    return True
            raise ProviderDenied('Waiting for node logout channel closure.')
        still_running = wait_for(revoked, timeout=40)
        report['node_desktop_logout'] = {'retirement_seconds': round(time.monotonic() - started, 3),
            'generation': recovered['generation'], 'viewer_closed': True,
            'independently_authorized_generation_running': still_running}
