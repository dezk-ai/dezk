"""Browser probes for the shared chat runtime.

Demo startup never imports this module.
"""
import base64
import hashlib
import time
import os
import subprocess
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from host_support import wait_for
from workspaces.firecracker import ProviderDenied
from chat_runtime import serve_interactive, run_guest_command

# The renewal sequences an interactive qualification observes before its handoff; the former
# --interactive-startup-rounds default, which no launcher changed (ADR 0211 slice 6c).
INTERACTIVE_STARTUP_ROUNDS = 8


def qualify_chat(*, backend, database, errors, experiment, host, model, origin, owner, password, principal_names, principal_owners, renewal, report, store, targets, thread):
    driver = None
    try:
        certificate = x509.load_pem_x509_certificate((experiment.state / 'kms/tls.pem').read_bytes())
        spki = base64.b64encode(hashlib.sha256(certificate.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).digest()).decode()
        from desktop_workspace_experiment import BrowserDriver
        driver = BrowserDriver(experiment, origin, model.account.pw_uid, spki)
        driver.call('login', username='synthetic', password=password)
        driver.call('chat_ready')
        if experiment.args.interactive_seconds:
            if renewal is not None:
                desktop = driver.call('connect')
                first = renewal.observe(
                    driver, store, desktop['csrf'],
                    rounds=INTERACTIVE_STARTUP_ROUNDS)
                def prepared():
                    current = store.inspect(owner)
                    if current['state'] != 'stopped' or not backend.retirement_confirmed(current, current['last_fenced_generation']):
                        raise ProviderDenied('Waiting for desktop retirement.')
                    return True
                driver.call('release')
                wait_for(prepared, timeout=75)
                desktop = driver.call('connect')
                reopened = renewal.observe(driver, store, desktop['csrf'], rounds=2)
                driver.call('release')
                wait_for(prepared, timeout=75)
                report['interactive_desktop_verified'] = {'initial': first, 'reopened': reopened,
                    'prepared_for_next_admission': False}
            else:
                report['interactive_desktop_verified'] = False
            if experiment.args.interactive_chat_only:
                driver.call(
                    'chat_send',
                    text='Hello')
                verified = driver.call('chat_wait', status='Completed', count=1)
                if not verified['answers'][-1]:
                    raise ProviderDenied('Interactive chat startup answer is empty.')
                def startup_complete():
                    if len(host.completed) != 1:
                        raise ProviderDenied(
                            'Interactive chat startup worker remains active.')
                    return True
                wait_for(startup_complete, timeout=10)
                startup_ledger = model.root / 'startup-model.db'
                if startup_ledger.exists() or any(
                        (model.root / ('model.db' + suffix)).exists()
                        for suffix in ('-wal', '-shm')):
                    raise ProviderDenied('Interactive chat startup ledger is not closed.')
                os.replace(model.root / 'model.db', startup_ledger)
                report['interactive_chat_verified'] = True
            # The startup verification uses a separate authenticated browser session.
            # Its closed ledger remains as evidence while the user receives a fresh ledger.
            driver.close()
            driver = None
            serve_interactive(experiment, origin, password, report, thread, errors, principal_owners, principal_names,
                              guest_command=lambda: run_guest_command(experiment, backend, store, principal_owners, principal_names))
            return
        driver.call('connect')
        sentinel = 'Synthetic manual handoff <img src="https://chat-sentinel.invalid/image" onerror="window.__chatSentinel=1">'
        submitted = driver.call('chat_send', text=sentinel, lose_reply=renewal is not None)
        if renewal is not None:
            report['ui_lost_submit_response'] = submitted
        first = driver.call('chat_wait', status='Completed', count=1)
        driver.call('chat_plaintext')
        assert first['answers'][-1]
        assert len(host.completed) == 1
        report['ui_manual_send_handoff_qualified'] = True
        report['escaped_text_rendering'] = True
        driver.call('chat_send', text='Synthetic second UI turn. Reply with the two words: history recovered')
        second = driver.call('chat_wait', status='Completed', count=2)
        assert second['answers'][-1]
        def completed_pair():
            if len(host.completed) != 2:
                raise ProviderDenied('Waiting for both model workers to exit.')
            return True
        wait_for(completed_pair, timeout=10)
        experiment.stop('bot-content')
        with (experiment.root / 'content.log').open('ab') as log:
            experiment.processes['bot-content'] = subprocess.Popen([model.python, '-m', 'workspaces.bot_authority_service',
                '--config', str(experiment.root / 'content.json'), '--uid', str(targets['content']['uid']),
                '--gid', str(experiment.custody_uid)], cwd=model.runtime, stdout=log, stderr=log)
        # A launch service that keeps the conversation keys in a service restarts that service too, and gives the
        # report fields of that restart.
        from workspaces.extensions import launch_part
        restart = launch_part('conversation_keys_restart')
        restart_fields = {} if restart is None else restart(experiment, model)
        driver.call('chat_reopen', url=second['url'])
        restored = driver.call('chat_wait', status='Completed', count=2)
        assert restored['answers'] == second['answers']
        if renewal is not None:
            renewal.observe_stopped(store)
            report['renewal_did_not_restart_stopped_workspace'] = True
        desktop_generations = []
        for _ in range(2):
            before = store.inspect(owner)
            assert before['state'] == 'stopped'
            connecting = time.monotonic()
            try:
                desktop = driver.call('connect')
            except Exception:
                report['failed_desktop_connect'] = driver.call('desktop_status')
                report['failed_desktop_connect_seconds'] = round(time.monotonic() - connecting, 3)
                raise
            report.setdefault('desktop_connect_seconds', []).append(round(time.monotonic() - connecting, 3))
            assert driver.call('desktop_status')['status'] == 'You have control'
            current = store.inspect(owner)
            assert current['state'] == 'running' and current['generation'] > before['generation']
            desktop_generations.append(current['generation'])
            if renewal is not None:
                report.setdefault('renewable_reopened_desktops', []).append(
                    renewal.observe(driver, store, desktop['csrf'], rounds=2))
            driver.call('release')
        report['renewable_chat_handoff_qualified'] = renewal is not None
        report['desktop_prepared_after_bot_completion'] = False
        report['desktop_reopened_after_release'] = True
        report['prepared_desktop_generations'] = desktop_generations
        driver.call('screenshot', name='published-chat')
        for artifact in database.parent.glob(database.name + '*'):
            if artifact.is_file():
                assert sentinel.encode() not in artifact.read_bytes()
        assert ' /chat/api/' not in (experiment.root / 'web-server.log').read_text()
        report.update(web_chat=True, model_invoked=True, **restart_fields,
            denial_only_probe_broker=False, real_browser=True, browser_version=driver.version, two_ui_model_answers=True,
            ui_history_recovered_after_service_restart_and_reconnect=True, model_usage=[item['usage'] for item in host.completed],
            host_failures=host.failures, chat_bodies_outside_django=True)
        renewal.qualify_node_loss(driver, store, report)
    finally:
        if driver is not None:
            driver.close()
