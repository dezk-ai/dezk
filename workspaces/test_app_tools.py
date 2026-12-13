"""ADR 0138 bot tools and the registry seam, with fakes; no app is published here."""

import json
from unittest import TestCase
from uuid import uuid4

from .app_tools import AppToolExecutor, app_host_tools
from .connector_endpoint_registry import ConnectorEndpointRegistry
from .firecracker import ProviderDenied


class AppToolTests(TestCase):
    def setUp(self):
        self.calls = []
        self.request = str(uuid4())

        def content(grant, action, **values):
            self.calls.append((action, values))
            if action == 'app.propose':
                return {'id': self.request, 'state': 'pending',
                        'approve_url': f'https://platform.example/apps/approve/{self.request}'}
            if action == 'app.run':
                return {'id': self.request, 'state': 'ready'}
            return [{'id': self.request, 'name': 'Notes', 'port': 8080, 'state': 'pending'},
                    {'id': self.request, 'name': 'Document signing', 'port': 8090, 'state': 'active',
                     'link': 'https://platform.example/7/' + 'A' * 22 + '/'}]
        self.tools = app_host_tools(AppToolExecutor(content))

    def call(self, name, arguments):
        return json.loads(self.tools[name]['execute']({}, {}, {'name': name, 'arguments': arguments}))


    def test_publish_records_a_request_and_returns_only_the_approval_page(self):
        result = self.call('app.publish', {'name': 'Notes', 'port': 8080, 'command': ['python3', 'app.py'],
                                           'cwd': 'apps/notes'})
        self.assertEqual(result['state'], 'pending')
        self.assertTrue(result['approve_url'].endswith('/apps/approve/' + self.request))
        self.assertEqual(self.calls, [('app.propose', {'name': 'Notes', 'port': 8080,
                                                       'command': ['python3', 'app.py'], 'cwd': 'apps/notes'})])
        # ADR 0138 amendment 2026-11-06: running is a separate act, with no approval page.
        running = self.call('app.run', {'name': 'Notes', 'port': 8080, 'command': ['python3', 'app.py'],
                                        'cwd': 'apps/notes'})
        self.assertEqual({key: running[key] for key in ('id', 'state')}, {'id': self.request, 'state': 'ready'})
        self.assertIn('opens beside the chat by itself', running['guidance'])
        self.assertEqual(self.calls[-1][0], 'app.run')
        # A refusal says what it means and what to do; a bare "not-allowed" made GPT-6 Luna try other ways.
        for code, words in (('not-allowed', 'Apps are off'), ('too-many', 'most apps'), ('unavailable', 'not available now'),
                            ('invalid-arguments', 'exactly these arguments')):
            refusing = app_host_tools(AppToolExecutor(lambda grant, action, code=code, **values: {'refused': code}))
            with self.subTest(code=code):
                refused = json.loads(refusing['app.run']['execute']({}, {}, {'name': 'app.run', 'arguments': {
                    'name': 'Notes', 'port': 8080, 'command': ['python3', 'app.py'], 'cwd': 'apps/notes'}}))
                self.assertEqual(refused['refused'], code)
                self.assertIn(words, refused['guidance'])
                if code != 'invalid-arguments':
                    self.assertIn('Do not call app.run', refused['guidance'])

    def test_invalid_arguments_run_nothing(self):
        for arguments in ({'name': 'Notes', 'port': 80, 'command': ['x'], 'cwd': ''},
                          {'name': 'Notes', 'port': 8080, 'command': 'python3 app.py', 'cwd': ''},
                          {'name': 'Notes', 'port': 8080, 'command': ['x'], 'cwd': '/etc'},
                          {'name': 'Notes', 'port': 8080, 'command': ['x']},
                          {'name': 'Notes', 'port': 8080, 'command': ['x'], 'cwd': '', 'link': 'x'}):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.call('app.publish', arguments)['refused'], 'invalid-arguments')
        # Sonnet 5.5 called app.run with no arguments; the refusal names them.
        refused = self.call('app.run', {})
        self.assertEqual(refused['refused'], 'invalid-arguments')
        self.assertIn('exactly these arguments: command, cwd, name, port.', refused['guidance'])
        # In a live run an agent ran `python3 -m http.server` for a page, and its app listed the folder.
        for command in (['python3', '-m', 'http.server', '8080', '--bind', '127.0.0.1'], ['/usr/bin/python3', '-mhttp.server'],
                        ['npx', 'serve', '.'], ['php', '-S', '127.0.0.1:8080'], ['busybox', 'httpd', '-f']):
            for name in ('app.run', 'app.publish'):
                with self.subTest(command=command, name=name):
                    served = self.call(name, {'name': 'Paper', 'port': 8080, 'command': command, 'cwd': 'pages/paper'})
                    self.assertEqual(served['refused'], 'invalid-arguments')
                    self.assertIn('file server', served['guidance'])
        self.assertEqual(self.calls, [])
        # page.publish asks the member to confirm a shown page; it records and publishes nothing.
        for path, expected in (('pages/laptops/laptops.page.json', 'pages/laptops/laptops.page.json'),
                               ('/run/workspace/home/pages/laptops/laptops.page.json', 'pages/laptops/laptops.page.json')):
            with self.subTest(path=path):
                result = self.call('page.publish', {'path': path})
                self.assertEqual((result['state'], result['path']), ('awaiting_user', expected))
                self.assertIn('Publish confirmation', result['guidance'])
        for path in ('pages/laptops/index.html', '../x.page.json', '/etc/x.page.json', 'pages//x.page.json', 7):
            with self.subTest(path=path):
                self.assertEqual(self.call('page.publish', {'path': path})['refused'], 'invalid-arguments')
        self.assertEqual(self.calls, [])

    def test_a_bad_answer_fails_the_call(self):
        tools = app_host_tools(AppToolExecutor(lambda grant, action, **values: {
            'id': str(uuid4()), 'state': 'active', 'approve_url': 'https://x/apps/approve/y', 'link': 'secret'}))
        with self.assertRaises(ProviderDenied):
            tools['app.publish']['execute']({}, {}, {'name': 'app.publish', 'arguments': {
                'name': 'Notes', 'port': 8080, 'command': ['x'], 'cwd': ''}})
        # A listed link is the public link of an active app, nothing else.
        item = {'id': str(uuid4()), 'name': 'Notes', 'port': 8080, 'state': 'active'}
        for bad in ({'link': 'https://platform.example/#pane=app:7'}, {'link': 'http://platform.example/7/' + 'A' * 22 + '/'},
                    {'link': 'https://platform.example/7/' + 'A' * 22 + '/x'}, {'link': 7},
                    {'state': 'stopped', 'link': 'https://platform.example/7/' + 'A' * 22 + '/'}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                app_host_tools(AppToolExecutor(lambda grant, action, *, _bad=bad, **values: [item | _bad]))['app.list']['execute'](
                    {}, {}, {'name': 'app.list', 'arguments': {}})

    def test_list(self):
        listing = self.call('app.list', {})
        self.assertEqual([item['state'] for item in listing], ['pending', 'active'])
        self.assertNotIn('link', listing[0])
        self.assertEqual(listing[1]['link'], 'https://platform.example/7/' + 'A' * 22 + '/')


class AppRegistrySeamTests(TestCase):
    def test_registry_forwards_checked_requests_and_answers(self):
        seen = []
        request_id = str(uuid4())

        def propose(tenant, subject, **values):
            seen.append(values)
            return {'id': request_id, 'state': 'pending', 'approve_url': f'https://p.example/apps/approve/{request_id}'}
        registry = ConnectorEndpointRegistry(lambda tenant, provider: None, allowed_uids=[7], app_propose=propose,
                                             app_list=lambda tenant, subject: [])
        ids = {key: str(uuid4()) for key in ('tenant', 'subject', 'bot', 'run')}
        answer = registry.handle({'action': 'app_propose', **ids, 'name': 'Notes', 'port': 8080,
                                  'command': ['python3', 'app.py'], 'cwd': ''}, 7)
        self.assertEqual(answer['id'], request_id)
        self.assertEqual(seen[0]['command'], ['python3', 'app.py'])
        with self.assertRaises(ProviderDenied):
            registry.handle({'action': 'app_propose', **ids, 'name': 'Notes', 'port': 22,
                             'command': ['python3'], 'cwd': ''}, 7)
        with self.assertRaises(ProviderDenied):
            registry.handle({'action': 'app_list', 'tenant': ids['tenant'], 'subject': ids['subject']}, 8)
        self.assertEqual(registry.handle({'action': 'app_list', 'tenant': ids['tenant'],
                                          'subject': ids['subject']}, 7), [])
        unavailable = ConnectorEndpointRegistry(lambda tenant, provider: None, allowed_uids=[7])
        self.assertEqual(unavailable.handle({'action': 'app_propose', **ids, 'name': 'Notes', 'port': 8080,
                                             'command': ['x'], 'cwd': ''}, 7), {'refused': 'unavailable'})
