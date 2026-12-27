"""The ADR 0138 seams with fakes; not an edge, relay, or wake qualification."""

import json
from unittest import IsolatedAsyncioTestCase, TestCase
from uuid import uuid4

from .app_contract import (APP_ID, AppUnavailable, app_id_digest, checked_record,
                           checked_halt, checked_relay_reply, checked_relay_stop_reply, checked_visit, checked_visit_end, forwarded_request_headers,
                           new_app_id, new_visit_code, refuses_framing, relay_request, relay_stop_request,
                           RedirectRefused, report_facts, app_policy, sandboxed_response_headers,
                           visit_digest)
from testing.app_fake import FakeAppGuest, FakeAppWake
from .firecracker import ProviderDenied


def owner():
    return {'tenant': str(uuid4()), 'subject': str(uuid4()), 'workspace': str(uuid4())}


def record(**changes):
    value = {'schema': 1, 'app': str(uuid4()), 'revision': 1, 'state': 'active', 'owner': owner(),
             'id_digest': app_id_digest(new_app_id()), 'port': 8080, 'command': ['python3', 'app.py'],
             'cwd': 'apps/notes', 'name': 'Notes'}
    value.update(changes)
    return value


class AppContractTests(TestCase):
    def test_app_ids_carry_128_bits_and_only_their_digest_is_published(self):
        ids = {new_app_id() for _ in range(64)}
        self.assertEqual(len(ids), 64)
        for value in ids:
            self.assertRegex(value, APP_ID)
            self.assertEqual(len(app_id_digest(value)), 64)
        for bad in ('short', 'x' * 23, 'a' * 21 + '/', None):
            with self.assertRaises(ProviderDenied):
                app_id_digest(bad)

    def test_record_is_closed_and_bounded(self):
        self.assertEqual(checked_record(record())['port'], 8080)
        for changes in ({'port': 80}, {'port': 65536}, {'port': True}, {'state': 'sleeping'}, {'revision': 0},
                        {'command': []}, {'command': ['']}, {'command': 'python3 app.py'},
                        {'cwd': '/etc'}, {'cwd': '../other'}, {'cwd': 'a//b'}, {'cwd': 'a/./b'},
                        {'name': ''}, {'name': 'x' * 65}, {'id_digest': 'abc'}, {'extra': 1}):
            with self.subTest(changes=changes), self.assertRaises(ProviderDenied):
                checked_record(record(**changes))
        value = record()
        value['owner']['tenant'] = 'not-a-uuid'
        with self.assertRaises(ProviderDenied):
            checked_record(value)
        # A schema 1 record is public; schema 2 names its visibility.
        # Schema 3 names its access; a schema 1 or 2 record keeps full access.
        self.assertEqual({key: checked_record(record())[key] for key in ('schema', 'visibility', 'access')},
                         {'schema': 4, 'visibility': 'public', 'access': 'edit'})
        self.assertEqual({key: checked_record(record(schema=2, visibility='company'))[key] for key in ('visibility', 'access')},
                         {'visibility': 'company', 'access': 'edit'})
        self.assertEqual(checked_record(record(schema=3, visibility='company', access='view'))['access'], 'view')
        # Schema 4 carries an active public app's standing wake, or none.
        public = record(schema=4, visibility='public', access='edit', wake='c' * 64)
        self.assertEqual((checked_record(public)['wake'], checked_record(record())['wake']), ('c' * 64, ''))
        for bad in ({**public, 'wake': 'x'}, {**public, 'wake': None}, {**public, 'visibility': 'company'},
                    {**public, 'state': 'stopped'}, {key: item for key, item in public.items() if key != 'wake'}):
            with self.subTest(wake=(bad.get('wake'), bad.get('visibility'), bad.get('state'))), \
                    self.assertRaises(ProviderDenied):
                checked_record(bad)
        for bad in (record(schema=2), record(schema=2, visibility='everyone'), record(visibility='company'),
                    record(schema=3, visibility='company'), record(schema=3, visibility='company', access='read'),
                    record(schema=2, visibility='company', access='view')):
            with self.subTest(bad=(bad.get('visibility'), bad.get('access'))), self.assertRaises(ProviderDenied):
                checked_record(bad)
        # A visit is closed; the edge holds only its code's digest.
        code = new_visit_code()
        visit = {'schema': 1, 'visit_digest': visit_digest(code), 'app': str(uuid4()), 'member': str(uuid4()),
                 'name': 'Zoë Example', 'email': 'zoe@example.com', 'owner': False, 'session_digest': 'a' * 64,
                 'expires_at': 100, 'wake': '', 'access': ''}
        self.assertEqual(checked_visit(visit), visit)
        # A visit without a standing wake has an empty one; a wake is a digest.
        self.assertEqual(checked_visit({key: value for key, value in visit.items() if key != 'wake'})['wake'], '')
        self.assertEqual(checked_visit({**visit, 'wake': 'b' * 64})['wake'], 'b' * 64)
        # A visit's own access decides for a colleague; the owner edits; an empty one keeps the record's.
        from .app_contract import request_access
        for record_access, visit_access, owner, expected in (('view', 'edit', False, 'edit'), ('edit', 'view', False, 'view'),
                                                             ('view', '', False, 'view'), ('view', 'view', True, 'edit')):
            with self.subTest(record=record_access, visit=visit_access, owner=owner):
                self.assertEqual(request_access({'access': record_access}, {**visit, 'access': visit_access, 'owner': owner}),
                                 expected)
        self.assertIs(checked_visit({key: value for key, value in visit.items() if key != 'owner'})['owner'], False)
        self.assertNotIn(code, repr(checked_visit(visit)))
        self.assertEqual(checked_visit({**visit, 'email': ''})['email'], '')
        for changes in ({'email': 'no-at'}, {'name': ''}, {'name': 'a\nb'}, {'expires_at': 0}, {'member': 'x'},
                        {'extra': 1}, {'visit_digest': code}, {'owner': 1}, {'wake': 'x'}, {'wake': None},
                        {'access': 'admin'}):
            with self.subTest(changes=changes), self.assertRaises(ProviderDenied):
                checked_visit({**visit, **changes})
        self.assertEqual(checked_visit_end({'by': 'member', 'value': visit['member']})['by'], 'member')
        for bad in ({'by': 'member', 'value': 'x'}, {'by': 'tenant', 'value': visit['app']}, {'by': 'session'}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                checked_visit_end(bad)


    def test_relay_line_and_reply(self):
        line = relay_request(8080, ['python3', 'app.py'], '')
        self.assertTrue(line.endswith(b'\n'))
        self.assertEqual(json.loads(line)['port'], 8080)
        self.assertEqual(checked_relay_reply(b'{"schema":1,"state":"connected"}\n')['state'], 'connected')
        self.assertEqual(checked_relay_reply(b'{"schema":1,"state":"refused","reason":"start"}\n')['reason'],
                         'start')
        enriched = checked_relay_reply(
            b'{"schema":1,"state":"refused","reason":"start","exit_code":2,"detail":"boom\\tline"}\n')
        self.assertEqual(enriched['exit_code'], 2)
        self.assertEqual(enriched['detail'], 'boom\tline')
        for bad in (b'{"schema":1,"state":"connected"}', b'{"schema":1,"state":"open"}\n',
                    b'{"schema":1,"state":"connected","port":1}\n', b'{"schema":1,"state":"refused"}\n',
                    b'{"schema":1,"state":"refused","reason":"other"}\n',
                    b'{"schema":1,"state":"refused","reason":"start","extra":1}\n',
                    b'{"schema":1,"state":"refused","reason":"start","exit_code":true}\n',
                    b'{"schema":1,"state":"refused","reason":"start","exit_code":300}\n',
                    b'{"schema":1,"state":"refused","reason":"start","detail":"bad\\u0000"}\n',
                    json.dumps({'schema': 1, 'state': 'refused', 'reason': 'start',
                                'detail': 'a' * 1100}).encode() + b'\n',
                    b'not json\n', b'x' * 5000 + b'\n'):
            with self.subTest(bad=bad[:40]), self.assertRaises(AppUnavailable):
                checked_relay_reply(bad)
        # A halt names only a stopped app; the relay's stop line names only its port.
        app = str(uuid4())
        self.assertEqual(checked_halt({'schema': 1, 'app': app}), {'schema': 1, 'app': app})
        for bad in ({'schema': 1, 'app': 'x'}, {'schema': 2, 'app': app}, {'schema': 1, 'app': app, 'port': 8080}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                checked_halt(bad)
        self.assertEqual(relay_stop_request(8080), b'{"schema":1,"stop":8080}\n')
        with self.assertRaises(ProviderDenied):
            relay_stop_request(22)
        self.assertEqual(checked_relay_stop_reply(b'{"schema":1,"state":"stopped"}\n'), 'stopped')
        self.assertEqual(checked_relay_stop_reply(b'{"schema":1,"state":"idle"}\n'), 'idle')
        for bad in (b'', b'{"schema":1,"state":"connected"}\n', b'{"schema":1,"state":"stopped","pid":1}\n', b'x\n'):
            self.assertEqual(checked_relay_stop_reply(bad), 'unavailable')
        # The edge sends the line over the jail socket; an older relay closes the stream unanswered.
        import asyncio
        import tempfile
        from pathlib import Path
        from .app_edge import VsockAppGuest

        async def halt(answer, state='running'):
            with tempfile.TemporaryDirectory() as folder:
                path, lines = Path(folder) / 'browser.vsock', []

                async def jail(reader, writer):
                    lines.append(await reader.readline())
                    writer.write(b'OK 1\n')
                    lines.append(await reader.readline())
                    writer.write(answer)
                    await writer.drain()
                    writer.close()
                server = await asyncio.start_unix_server(jail, path)
                async with server:
                    guest = VsockAppGuest(lambda owner: {'state': state, 'generation': 1}, lambda value: path)
                    return await guest.halt(owner(), 8080), lines
        self.assertEqual(asyncio.run(halt(b'{"schema":1,"state":"stopped"}\n')),
                         ('stopped', [b'CONNECT 5300\n', b'{"schema":1,"stop":8080}\n']))
        self.assertEqual(asyncio.run(halt(b''))[0], 'unavailable')
        self.assertEqual(asyncio.run(halt(b'', state='stopped')), ('asleep', []))

    def test_request_headers_drop_credentials_and_forged_forwarding(self):
        headers = forwarded_request_headers(
            [('Cookie', 'sessionid=secret'), ('X-Forwarded-For', '6.6.6.6'), ('Forwarded', 'for=6.6.6.6'),
             ('CF-Connecting-IP', '6.6.6.6'), ('X-CSRFToken', 't'), ('Host', 'evil.example'),
             ('Authorization', 'Bearer app-token'), ('Accept', 'text/html'), ('X-Bad', 'a\r\nInjected: 1')],
            client='203.0.113.9', prefix='/t/a', host='app.dezk.ai')
        names = [name.lower() for name, _ in headers]
        for removed in ('cookie', 'forwarded', 'cf-connecting-ip', 'x-csrftoken', 'x-bad'):
            self.assertNotIn(removed, names)
        self.assertEqual(dict(headers)['X-Forwarded-For'], '203.0.113.9')
        self.assertEqual(dict(headers)['Host'], 'app.dezk.ai')
        self.assertEqual(dict(headers)['Authorization'], 'Bearer app-token')
        self.assertEqual(names.count('x-forwarded-for'), 1)
        self.assertEqual(names.count('host'), 1)
        # A client never supplies a visitor identity; the edge writes it for a members-only app.
        # Nor its access; the edge writes `X-Dezk-App-Access` on every request.
        forged = [('X-Dezk-Member-Email', 'boss@example.com'), ('x-dezk-member-name', 'Boss'), ('X-Dezk-App-Owner', '1'),
                  ('X-Dezk-App-Access', 'edit')]
        self.assertEqual([(name, value) for name, value in forwarded_request_headers(
            forged, client='c', prefix='/t/a', host='h', access='view') if name.lower().startswith('x-dezk-')],
            [('X-Dezk-App-Access', 'view')])
        visit = {'name': 'Zoë Example', 'email': 'zoe+x@example.com'}
        written = forwarded_request_headers(forged, client='c', prefix='/t/a', host='h', visit=visit)
        self.assertEqual([value for name, value in written if name.lower().startswith('x-dezk-')],
                         ['edit', 'Zo%C3%AB Example', 'zoe+x@example.com'])
        written = forwarded_request_headers(forged, client='c', prefix='/t/a', host='h', visit={**visit, 'owner': True})
        self.assertEqual(dict(written)['X-Dezk-App-Owner'], '1')

    def test_response_headers_force_the_sandbox(self):
        headers = sandboxed_response_headers(
            [('Set-Cookie', 'sessionid=x; Domain=example.com'), ('Content-Security-Policy', "default-src *"),
             ('Cache-Control', 'public, max-age=86400'), ('Service-Worker-Allowed', '/'),
             ('Clear-Site-Data', '"*"'), ('Access-Control-Allow-Origin', '*'),
             ('Access-Control-Allow-Credentials', 'true'), ('Location', '/login'), ('Content-Type', 'text/html')],
            prefix='/t/a', null_origin=False)
        values = {}
        for name, value in headers:
            values.setdefault(name.lower(), []).append(value)
        self.assertNotIn('set-cookie', values)
        self.assertNotIn('service-worker-allowed', values)
        self.assertNotIn('clear-site-data', values)
        self.assertNotIn('access-control-allow-origin', values)
        self.assertNotIn('access-control-allow-credentials', values)
        self.assertEqual(values['content-security-policy'],
                         ["sandbox allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads; "
                          "frame-ancestors 'self'"])
        self.assertEqual(values['cache-control'], ['no-store'])
        # The opaque-origin page loads its own stylesheets, scripts and images.
        self.assertEqual(values['cross-origin-resource-policy'], ['cross-origin'])
        self.assertEqual(values['location'], ['/t/a/login'])
        null = dict(sandboxed_response_headers([], prefix='/t/a', null_origin=True))
        self.assertEqual(null['Access-Control-Allow-Origin'], 'null')
        # ADR 0288: with the host the policy names the app's own path, never 'self', and is enforced.
        self.assertNotIn('content-security-policy-report-only', values)
        policy = app_policy('app.example.test', '/t/a', '/t/a/~v')
        enforced = dict(sandboxed_response_headers([('Content-Security-Policy-Report-Only', "default-src *")], prefix='/t/a/~v',
                                                   null_origin=False, host='app.example.test', base='/t/a', here='https://app.example.test/t/a/~v/'))
        self.assertEqual(enforced['Content-Security-Policy'], f"{values['content-security-policy'][0]}; {policy}")
        self.assertNotIn('Content-Security-Policy-Report-Only', enforced)
        self.assertNotIn("'self'", policy)
        self.assertIn("connect-src https://app.example.test/t/a/ wss://app.example.test/t/a/;", policy)
        self.assertTrue(policy.endswith('; report-uri /t/a/~v/.dezk/csp-report'))
        self.assertEqual(app_policy('evil\r\nX: y', '/t/a', '/t/a'), "default-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'")
        report = lambda blocked, directive='script-src-elem': json.dumps(
            {'csp-report': {'effective-directive': directive, 'blocked-uri': blocked,
                            'document-uri': 'https://app.example.test/t/a/?secret=1'}}).encode()
        self.assertEqual(report_facts(report('https://cdn.example.com:8443/lib.js?q=secret')),
                         ('script-src-elem', 'https://cdn.example.com:8443'))
        self.assertEqual(report_facts(report('inline')), ('script-src-elem', 'inline'))
        self.assertEqual(report_facts(report('javascript:alert(1)')), ('script-src-elem', 'other'))
        self.assertIsNone(report_facts(report('https://x.example/', 'Bad Directive')))
        self.assertIsNone(report_facts(b'[1]'))

    def test_an_app_that_refuses_framing_keeps_that_refusal(self):
        for refusing in ([('X-Frame-Options', 'SAMEORIGIN')], [('X-Frame-Options', 'DENY')],
                         [('Content-Security-Policy', "default-src 'self'; frame-ancestors 'self'")],
                         [('Content-Security-Policy', "default-src *, frame-ancestors 'none'")]):
            self.assertTrue(refuses_framing(refusing))
            headers = sandboxed_response_headers(refusing, prefix='/t/a', null_origin=False)
            self.assertEqual([value for name, value in headers if name.lower() == 'content-security-policy'],
                             ["sandbox allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads; "
                              "frame-ancestors 'none'"])
            self.assertNotIn('x-frame-options', [name.lower() for name, _ in headers])
        for allowing in ([], [('Content-Security-Policy', 'frame-ancestors *')],
                         [('Content-Security-Policy-Report-Only', "frame-ancestors 'none'")]):
            self.assertFalse(refuses_framing(allowing))

    def test_only_root_relative_redirects_move_under_the_app(self):
        for value, expected in (('/x', '/t/a/x'), ('//evil.example/x', '//evil.example/x'),
                                ('/\\evil.example', '/\\evil.example'), ('https://example.com/', 'https://example.com/'),
                                ('next', 'next'), ('https://app.example.test/t/a/x', 'https://app.example.test/t/a/x'), ('../a/x', '../a/x')):
            located = lambda *, _value=value, **platform: dict(sandboxed_response_headers([('Location', _value)], prefix='/t/a', null_origin=False,
                                                                        **platform))['Location']
            self.assertEqual(located(), expected)
            self.assertEqual(located(host='app.example.test', base='/t/a', here='https://app.example.test/t/a/sub/page'), expected)
        # ADR 0288: a browser checks only the host of a redirect, so the edge refuses one to another platform path.
        for value in ('https://app.example.test/account/', '//APP.example.test./t/b/', 'https://app.example.test/t/a', '/../../account/',
                      '../../../t/b/', '/%2e%2e/b/', '/x%2F..%2F..%2Fb', '/x\\..\\..\\b', 'https://u@app.example.test:8443/t/ab/'):
            with self.subTest(value=value), self.assertRaises(RedirectRefused):
                sandboxed_response_headers([('Location', value)], prefix='/t/a', null_origin=False, host='app.example.test:8443',
                                           base='/t/a', here='https://app.example.test/t/a/sub/page')


class AppFakeTests(IsolatedAsyncioTestCase):
    async def test_fake_guest_carries_one_stream_for_the_current_generation(self):
        guest = FakeAppGuest()

        async def app(reader, writer):
            await reader.readuntil(b'\r\n\r\n')
            writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok')
            await writer.drain()
            writer.close()
        guest.serve(8080, app)
        reader, writer = await guest.open(owner(), 1, 8080, ['python3', 'app.py'], '')
        writer.write(b'GET / HTTP/1.1\r\nHost: x\r\n\r\n')
        self.assertTrue((await reader.read()).endswith(b'ok'))
        writer.close()
        with self.assertRaises(AppUnavailable):
            await guest.open(owner(), 2, 8080, ['python3', 'app.py'], '')
        with self.assertRaises(AppUnavailable):
            await guest.open(owner(), 1, 9090, ['python3', 'app.py'], '')
        await guest.close()

    async def test_fake_wake_records_the_owner_and_returns_a_new_generation(self):
        wake = FakeAppWake()
        wake.asleep = True
        member = owner()
        self.assertEqual(await wake.ensure_running(member, 'app-1'), 2)
        self.assertEqual(wake.wakes, [(member['workspace'], 'app-1')])
        wake.refuse = 'busy'
        with self.assertRaises(AppUnavailable) as caught:
            await wake.ensure_running(member, 'app-1')
        self.assertEqual(caught.exception.reason, 'busy')
