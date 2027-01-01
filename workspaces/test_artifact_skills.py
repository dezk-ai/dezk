"""Artifact behavior checks; these do not qualify a guest or workstation grant."""
import base64
import csv
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1] / 'scripts/platform_skill_seeds'


def helper(skill, filename):
    spec = importlib.util.spec_from_file_location(filename.replace('.', '_'), ROOT / skill / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ArtifactSkillsTests(unittest.TestCase):
    def test_notes_survive_restart_and_inputs_are_text(self):
        app = helper('build-and-share-app', 'app.py')
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / 'notes.db'
            def start():
                instance = app.server(0, database)
                thread = threading.Thread(target=instance.serve_forever)
                thread.start()
                return instance, thread, f'http://127.0.0.1:{instance.server_port}'
            instance, thread, origin = start()
            try:
                page = urlopen(origin).read().decode()
                self.assertIn("fetch('./api/'", page)
                self.assertIn('text.textContent', page)
                self.assertNotIn('localStorage', page)
                note = '<script>alert(1)</script>'
                request = Request(origin + '/api/items', data=json.dumps({'text': note}).encode(), headers={'Content-Type': 'application/json'})
                with urlopen(request) as response:
                    self.assertEqual(response.status, 201)
                with self.assertRaises(HTTPError) as error:
                    urlopen(Request(origin + '/api/items', data=b'{}'))
                self.assertEqual(error.exception.code, 400)
            finally:
                instance.shutdown(); thread.join(); instance.server_close()
            instance, thread, origin = start()
            try:
                rows = json.load(urlopen(origin + '/api/items'))
                self.assertEqual(rows[0]['text'], note)
                json.load(urlopen(Request(origin + '/api/items/' + str(rows[0]['id']), method='DELETE')))
                self.assertEqual(json.load(urlopen(origin + '/api/items')), [])
            finally:
                instance.shutdown(); thread.join(); instance.server_close()
        self.notes_past_the_cap_checks()

    def notes_past_the_cap_checks(self):
        """Any visitor may write, so the store is capped."""
        app = helper('build-and-share-app', 'app.py')
        with tempfile.TemporaryDirectory() as folder:
            instance = app.server(0, Path(folder) / 'notes.db', limit=2)
            thread = threading.Thread(target=instance.serve_forever)
            thread.start()
            origin = f'http://127.0.0.1:{instance.server_port}'
            add = lambda: urlopen(Request(origin + '/api/items', data=b'{"text": "x"}',
                                          headers={'Content-Type': 'application/json'}))
            try:
                first = json.load(add())
                add()
                with self.assertRaises(HTTPError) as error:
                    add()
                self.assertEqual((error.exception.code, json.load(error.exception)), (507, {'error': 'storage-full'}))
                urlopen(Request(origin + '/api/items/' + str(first['id']), method='DELETE'))
                self.assertEqual(add().status, 201)
                self.assertEqual(len(json.load(urlopen(origin + '/api/items'))), 2)
            finally:
                instance.shutdown(); thread.join(); instance.server_close()

    def test_csv_hashes_exact_decimal_totals_and_refuses_ambiguous_or_incomplete_tables(self):
        inspect = helper('analyze-local-files', 'inspect_csv.py').inspect
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'sample.csv'
            data = b'category,amount,note\nA,0.1,=NOT_A_FORMULA\nB,0.2,text\nC,,text\n'
            path.write_bytes(data)
            row = inspect([path])['files'][0]
            self.assertEqual(row['sha256'], hashlib.sha256(data).hexdigest())
            self.assertEqual(row['numeric_totals'], {'amount': '0.3'})
            self.assertEqual(row['missing']['amount'], 1)
            self.assertEqual(row['rows'], 3)
        # Ambiguous or incomplete tables are refused.
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'sample.csv'
            for data in ('a,a\n1,2\n', 'a,b\n1\n', 'a,b\n"unterminated'):
                path.write_text(data)
                with self.assertRaises((ValueError, csv.Error)):
                    inspect([path])
            path.write_text('a\n1\n')
            with self.assertRaises(ValueError):
                inspect([path, path])
            link = Path(folder) / 'link.csv'
            link.symlink_to(path)
            with self.assertRaises(ValueError):
                inspect([link])
        # Bad input is one refusal, a final blank line is no row, 1_000 is text.
        module = helper('analyze-local-files', 'inspect_csv.py')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'sample.csv'
            for data in (b'a\n\xff\n', b'a\n"x' + b'y' * 140000 + b'"\n', b'a\n1\n\n2\n'):
                path.write_bytes(data)
                with self.assertRaises(ValueError):
                    module.inspect([path])
            path.write_bytes(b'a,b\n1,1_000\n2,3\n\n')
            row = module.inspect([path])['files'][0]
            self.assertEqual((row['rows'], row['numeric_totals']), (2, {'a': '3'}))
            path.write_bytes(b'a\n\xff\n')
            completed = subprocess.run([sys.executable, str(ROOT / 'analyze-local-files' / 'inspect_csv.py'), str(path)],
                                       capture_output=True, text=True)
            self.assertEqual((completed.returncode, completed.stderr), (2, ''))
            self.assertEqual(json.loads(completed.stdout), {'refused': 'sample.csv is not a valid UTF-8 CSV file'})

        # ADR 0267: a dashboard takes exact facts from the to-do helper, and a suggestion is not work.
        # The helper writes beside itself (app.log, new folders), so it runs from a copy: the sync tests read the
        # real seed folder at the same time (a parallel shard saw agent-todo change between two syncs).
        seed_copy = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, seed_copy, True)
        shutil.copytree(ROOT / 'agent-todo', seed_copy / 'agent-todo')
        spec = importlib.util.spec_from_file_location('todo_py', seed_copy / 'agent-todo' / 'todo.py')
        todo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(todo)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / 'launch').mkdir()
            (folder / 'todo.md').write_text('# Home\n\nA stray line\n- [ ] Call Dana (due 2026-11-01) (added 2026-10-30) !high #legal @dana\n'
                                            '  - 2026-11-02 Sent the draft.\n  - next 2026-11-05 Call Dana.\n'
                                            '- [~] Later (due 2026-12-01) !low\n  - next 2026-11-20 Not due yet.\n'
                                            '- [x] Sent (added 2026-11-01) (done 2026-11-05)\n  - next 2026-11-01 Closed work is not due.\n'
                                            '- [-] Dropped\n- [?] Suggested: reply (due 2026-11-01)\n- [ ] Bad date (due 2026-13-45)\n')
            (folder / 'launch' / 'design.md').write_text('- [x] Logo (done 2026-11-06)\n')
            facts = todo.summary(folder, today='2026-11-06')
            self.assertEqual(facts['totals'], {'open': 2, 'in_progress': 1, 'done': 2, 'canceled': 1, 'suggested': 1})
            self.assertEqual(facts['percent_done'], 40)
            self.assertEqual([item['text'] for item in facts['overdue']], ['Call Dana'])
            self.assertEqual([item['text'] for item in facts['suggested']], ['Suggested: reply'])
            self.assertEqual(facts['next'][0]['text'], 'Call Dana')
            self.assertEqual(facts['done_by_week'], {'2026-W45': 2})
            self.assertEqual(facts['average_days_to_done'], 4.0)
            self.assertEqual(facts['active_by_tag'], {'legal': 1})
            self.assertEqual([item['text'] for item in facts['follow_ups_due']], ['Call Dana'])
            self.assertEqual(facts['follow_ups_due'][0]['follow_ups'], [{'date': '2026-11-02', 'text': 'Sent the draft.'}])
            self.assertEqual(facts['active_with_no_next_follow_up'], 1)
            self.assertEqual(facts['active_by_person'], {'dana': 1})
            self.assertEqual([(entry['name'], entry['title'], entry['skipped_lines']) for entry in facts['lists']],
                             [('launch/design', 'launch/design', 0), ('todo', 'Home', 2)])
            # The skill prepares its helpers with code and never writes a list, so its preload offers that tool.
            preload = json.loads((ROOT / 'agent-todo' / 'tool-preload.json').read_text())['tools']
            self.assertIn('execute_code', preload)
            self.assertNotIn('write_file', preload)
            # todo.py is the only writer: one form for each line, and a loose date is refused.
            self.assertEqual({(line['list'], line['text']) for line in todo.check(folder)['unreadable']},
                             {('todo', 'A stray line'), ('todo', '- [ ] Bad date (due 2026-13-45)')})
            work = folder / 'work'
            work.mkdir()
            result = todo.add(work, 'Chase Dana', due='2026-11-12', priority='high', tags=['legal'], people=['dana'],
                              next_date='2026-11-10', next_text='Call Dana.', today='2026-11-06')
            self.assertEqual(result['added'], '- [ ] Chase Dana added:2026-11-06 due:2026-11-12 !high #legal @dana')
            # Sonnet 5.5 saved a list and did not start the dashboard, so each add names that step.
            self.assertIn('run the app command and call app.run', result['next'])
            # Haiku 5.5 promised the app as its last sentence and never started it, so the step comes first.
            self.assertIn('before you write your answer', result['next'])
            # This seed builds no page link. With no extension beside todo.py, a reference stays as
            # written, and an option of an extension refuses; another seed supplies the extension.
            self.assertIsNone(todo.EXTENSION)
            reference = 'example:%2Fv1%2Fitems%2F1a1b1860428e0513'
            self.assertEqual(todo.add(work, f'Reply to Dana. Source: {reference}', name='mail',
                                      today='2026-11-06')['added'], f'- [ ] Reply to Dana. Source: {reference} added:2026-11-06')
            with self.assertRaisesRegex(ValueError, 'needs the helper of another skill'):
                todo.add(work, 'Refused', name='mail', account='dana@example.com', today='2026-11-06')
            (work / 'mail.md').unlink()
            for bad in ({'due': 'Friday'}, {'due': '2026-13-45'}, {'next_date': '2026-11-10'}, {'tags': ['Not A Tag']}):
                with self.assertRaises(ValueError):
                    todo.add(work, 'Refused', **bad)
            # A wrong folder is refused in words that say what to do, and it makes nothing.
            with self.assertRaisesRegex(ValueError, 'full path of the To-do folder'):
                todo.add(folder / 'todo', 'Refused')
            self.assertFalse((folder / 'todo').exists())
            # The folder that holds every agent's lists is no agent's folder, and `new` makes one beside the helper.
            shared = Path(tempfile.mkdtemp())
            self.addCleanup(shutil.rmtree, shared)
            (shared / 'todo.py').write_text('')
            for use in (lambda: todo.add(shared, 'Refused'), lambda: todo.summary(shared)):
                with self.assertRaisesRegex(ValueError, 'lists of every agent'):
                    use()
            self.assertFalse((shared / 'todo.md').exists())
            created = todo.new_folder()
            made = Path(created['folder'])
            # `app` starts one folder's dashboard on its own port, checks it and names the exact app.run values.
            started = todo.start_app(folder)
            self.addCleanup(os.kill, started['pid'], signal.SIGTERM)
            self.assertEqual(started['arguments']['command'][-1], str(folder.resolve()))
            self.assertEqual(todo.local_status(started['arguments']['port']), 403)
            self.assertIn(f'To-do folder: {made}.', created['note'])
            self.addCleanup(made.rmdir)
            self.assertEqual((made.parent, len(made.name)), (Path(todo.__file__).resolve().parent, 8))
            # `new` with the fixed folder that the host names makes that folder, and again changes nothing.
            fixed = made.parent / 'contract-desk'  # The host names the folder after the agent
            self.addCleanup(lambda: fixed.rmdir() if fixed.is_dir() else None)
            self.assertEqual([todo.new_folder(str(fixed))['folder'] for _ in range(2)], [str(fixed)] * 2)
            self.assertTrue(fixed.is_dir())
            for bad in (made.parent / 'Not-Ours', folder / '1a2b3c4d', made.parent / 'todo.py'):
                with self.assertRaisesRegex(ValueError, 'exact To-do folder path'):
                    todo.new_folder(str(bad))
            # The computer runs in UTC; --tz keeps the member's zone in the folder, and the
            # helper and the board date items there. One of these two zones is on another date than UTC now.
            import datetime
            from zoneinfo import ZoneInfo
            utc = datetime.datetime.now(datetime.timezone.utc).date()
            zone = next(name for name in ('Pacific/Kiritimati', 'Etc/GMT+12')
                        if datetime.datetime.now(ZoneInfo(name)).date() != utc)
            local = datetime.datetime.now(ZoneInfo(zone)).date().isoformat()
            zoned = todo.run(todo.parser().parse_args(['--tz', zone, 'add', str(work), '--text', 'Zoned', '--list', 'zone']))
            self.assertIn(f'added:{local}', zoned['added'])
            self.assertEqual((todo.local_today(work), todo.summary(work)['today']), (local, local))
            with self.assertRaisesRegex(ValueError, 'not a time zone'):
                todo.run(todo.parser().parse_args(['--tz', 'Mars/Olympus', 'summary', str(work)]))
            self.assertEqual(todo.local_today(work), local)
            (work / 'zone.md').unlink()
            todo.add(work, 'Chase the auditors', suggested=True, today='2026-11-06')
            todo.add(work, 'Send it by next Tuesday', due='2026-11-10', today='2026-11-06')
            self.assertEqual(todo.check(work)['unreadable'], [])
            with self.assertRaisesRegex(ValueError, '2 items match'):
                todo.find(work, 'chase')
            item = todo.find(work, 'chase dana')
            self.assertEqual((item['due'], item['priority'], item['next_follow_up']['date']), ('2026-11-12', 'high', '2026-11-10'))
            todo.edit(work, 'todo', item['line'], item['digest'], note='Left a voicemail.', today='2026-11-07')
            item = todo.find(work, 'chase dana')
            todo.edit(work, 'todo', item['line'], item['digest'], status='done', due='2026-11-20', today='2026-11-08')
            self.assertEqual((work / 'todo.md').read_text().split('\n')[2:6], [
                '- [x] Chase Dana added:2026-11-06 !high #legal @dana done:2026-11-08 due:2026-11-20',
                '  - 2026-11-07 Left a voicemail.', '  - next 2026-11-10 Call Dana.',
                '- [?] Chase the auditors added:2026-11-06'])
            with self.assertRaises(LookupError):
                todo.edit(work, 'todo', item['line'], item['digest'], status='open')
            item = todo.find(work, 'chase dana')
            todo.edit(work, 'todo', item['line'], item['digest'], next_date='2026-12-01', next_text='Close out.')
            self.assertEqual(todo.find(work, 'chase dana')['next_follow_up'], {'date': '2026-12-01', 'text': 'Close out.'})
            shutil.rmtree(work)
            # A dashboard with check marks: exact lines, owner only, and a stale page changes nothing.
            sys.path.insert(0, str(ROOT / 'agent-todo'))
            self.addCleanup(sys.path.remove, str(ROOT / 'agent-todo'))
            app = helper('agent-todo', 'todo_app.py')
            (folder / '.zone').write_text(zone + '\n')
            self.assertEqual((app.state(folder)['today'], app.state(folder)['links']), (local, ''))
            (folder / '.zone').unlink()
            first = next(item for entry in app.state(folder, '2026-11-06')['lists'] for item in entry['items']
                         if item['text'] == 'Call Dana')
            self.assertEqual((first['overdue'], first['next_due']), (True, True))
            move = {'list': 'todo', 'line': first['line'], 'digest': first['digest']}
            app.change(folder, {**move, 'follow_up': 'Left a message.'}, '2026-11-06')
            with self.assertRaises(LookupError):
                app.change(folder, {'list': 'todo', 'line': first['line'] + 9, 'digest': first['digest'], 'status': 'done'})
            app.change(folder, {**move, 'status': 'done'}, '2026-11-06')
            saved = (folder / 'todo.md').read_text().split('\n')
            self.assertIn('- [x] Call Dana', saved[first['line'] - 1])
            self.assertIn('done:2026-11-06', saved[first['line'] - 1])
            self.assertEqual(saved[first['line'] + 1:first['line'] + 3], ['  - 2026-11-06 Left a message.', '  - next 2026-11-05 Call Dana.'])
            with self.assertRaises(LookupError):
                app.change(folder, {**move, 'status': 'open'}, '2026-11-06')
            app.add(folder, {'text': 'From the page', 'due': '2026-11-09'}, '2026-11-06')
            self.assertIn('- [ ] From the page added:2026-11-06 due:2026-11-09', (folder / 'todo.md').read_text())
            # The board adds a task straight into its column, in one write; done is no column to add to.
            app.add(folder, {'text': 'In its column', 'status': 'in_progress', 'list': 'todo'}, '2026-11-06')
            self.assertIn('- [~] In its column added:2026-11-06', (folder / 'todo.md').read_text())
            with self.assertRaisesRegex(ValueError, 'open, in progress or suggested'):
                app.add(folder, {'text': 'Refused', 'status': 'done'})
            # Delete removes the item and its follow-up lines, only for the line that the page read.
            done = next(item for entry in app.state(folder)['lists'] for item in entry['items'] if item['text'] == 'Call Dana')
            gone = {'list': 'todo', 'line': done['line'], 'digest': done['digest'], 'delete': True}
            for bad in ({**gone, 'delete': 'yes'}, {**gone, 'status': 'open'}):
                with self.assertRaises(ValueError):
                    app.change(folder, bad)
            with self.assertRaises(LookupError):
                app.change(folder, {**gone, 'digest': first['digest']})
            self.assertEqual(app.change(folder, gone)['follow_ups'], 3)
            self.assertNotIn('Call Dana', (folder / 'todo.md').read_text())
            self.assertIn('- [ ] From the page', (folder / 'todo.md').read_text())
            for bad in ({'list': '../secret', 'line': 1, 'digest': 'x', 'status': 'done'},
                        {'list': 'todo', 'line': 1, 'digest': 'x'}, {'list': 'todo', 'extra': 1}):
                with self.assertRaises((ValueError, LookupError)):
                    app.change(folder, bad)
            with self.assertRaisesRegex(ValueError, 'list name'):
                app.change(folder, {'list': '../secret', 'line': 1, 'digest': 'x', 'status': 'done'})
            service = app.server(0, folder)
            threading.Thread(target=service.serve_forever, daemon=True).start()
            self.addCleanup(service.server_close)
            self.addCleanup(service.shutdown)
            read = lambda headers: urlopen(Request(
                f'http://127.0.0.1:{service.server_address[1]}/api/state', headers=headers), timeout=5)
            shown = json.load(read({'X-Dezk-App-Owner': '1'}))
            self.assertEqual(len(shown['lists']), 2)
            # The page asks every few seconds; an unchanged folder answers from file stats alone.
            since = lambda: json.load(urlopen(Request(f'http://127.0.0.1:{service.server_address[1]}/api/state?since='
                                                      + shown['version'], headers={'X-Dezk-App-Owner': '1'}), timeout=5))
            self.assertEqual(since(), {'unchanged': True, 'version': shown['version']})
            todo.add(folder, 'Written by the agent', today='2026-11-06')
            self.assertEqual(len(since()['lists']), 2)
            for headers in ({}, {'X-Dezk-Member-Email': 'owner@example.test'}, {'X-Dezk-App-Owner': '0'},
                            {'X-Dezk-App-Access': 'admin'}):
                with self.assertRaises(HTTPError) as refused:
                    read(headers)
                self.assertEqual(refused.exception.code, 403)
            # A visitor shared to view reads the lists and changes nothing; the page learns it.
            self.assertIs(json.load(read({'X-Dezk-App-Access': 'view'}))['edit'], False)
            self.assertIs(json.load(read({'X-Dezk-App-Access': 'edit'}))['edit'], True)
            with self.assertRaises(HTTPError) as viewer:
                urlopen(Request(f'http://127.0.0.1:{service.server_address[1]}/api/change', method='POST',
                                headers={'X-Dezk-App-Access': 'view', 'Content-Type': 'application/json'}, data=b'{}'), timeout=5)
            self.assertEqual(viewer.exception.code, 403)
            # An app saved by an older skill keeps its command; the removed --owner still starts it.
            with socket.socket() as probe:
                probe.bind(('127.0.0.1', 0)); port = probe.getsockname()[1]
            saved = subprocess.Popen([sys.executable, str(ROOT / 'agent-todo' / 'todo_app.py'), '--port', str(port),
                                      '--folder', str(folder), '--owner', 'owner@example.test'], stderr=subprocess.PIPE)
            self.addCleanup(saved.wait); self.addCleanup(saved.kill)
            for _ in range(50):
                try:
                    reply = urlopen(Request(f'http://127.0.0.1:{port}/api/state', headers={'X-Dezk-App-Owner': '1'}), timeout=1)
                    break
                except OSError:
                    self.assertIsNone(saved.poll(), saved.stderr.read() if saved.poll() is not None else '')
                    time.sleep(0.1)
            self.assertEqual(len(json.load(reply)['lists']), 2)
            # A link that leads out of the folder is no list, and a character that some editors
            # treat as a line end does not shift the lines of later items.
            outside = Path(tempfile.mkdtemp())
            self.addCleanup(shutil.rmtree, outside)
            (outside / 'x.md').write_text('- [ ] Private\n')
            (folder / 'link').symlink_to(outside)
            self.assertNotIn('link/x', [entry['name'] for entry in app.state(folder)['lists']])
            with self.assertRaisesRegex(ValueError, 'no longer exists'):
                app.change(folder, {'list': 'link/x', 'line': 1, 'digest': todo.digest('- [ ] Private'), 'status': 'done'})
            (folder / 'wide.md').write_text('- [ ] One\u2028two\r\n- [ ] Three\r\n')
            third = next(entry for entry in app.state(folder)['lists'] if entry['name'] == 'wide')['items'][1]
            app.change(folder, {'list': 'wide', 'line': third['line'], 'digest': third['digest'], 'status': 'done'}, '2026-11-06')
            self.assertEqual((folder / 'wide.md').read_bytes().decode().split('\n')[1], '- [x] Three done:2026-11-06\r')
            many = [threading.Thread(target=todo.add, args=(folder, f'Note {number}', 'wide')) for number in range(20)]
            for thread in many:
                thread.start()
            for thread in many:
                thread.join()
            self.assertEqual((folder / 'wide.md').read_text().count('Note '), 20)
            (folder / 'big.md').write_bytes(b'x' * (todo.FILE_LIMIT + 1))
            with self.assertRaisesRegex(ValueError, 'over'):
                todo.summary(folder)
            with self.assertRaisesRegex(ValueError, 'does not exist'):
                todo.summary(folder / 'gone')
        # ADR 0272: the project-plan helper and app follow the same pattern, so this test checks them too.
        for name in ('check_working_days_slack_and_critical_path', 'check_changes_are_checked_and_a_refusal_changes_nothing', 'check_summary_gives_progress_and_work_for_each_person', 'check_app_is_owner_only_and_saves_through_the_helper'):
            checks = ProjectPlanChecks(name)
            self.addCleanup(checks.doCleanups)
            checks.setUp()
            getattr(checks, name)()
        # ADR 0292: crm-room's crm.py is the only writer of a room's crm- files, keeps the index, the
        # account files and the log in step for a batch, refuses near duplicates and bad values per change, and
        # does the counting.
        crm = ROOT / 'crm-room' / 'crm.py'
        with tempfile.TemporaryDirectory() as folder:
            def run(*args, stdin=''):
                done = subprocess.run([sys.executable, '-I', str(crm), *args], cwd=folder, input=stdin,
                                      capture_output=True, text=True, timeout=20)
                return json.loads(done.stdout)
            batch = [{'op': 'add', 'account': name, 'by': 'Dana'} for name in ('Acme Corp', 'Globex Ltd', 'Initech')]
            self.assertEqual(len(run('apply', '--date', '2026-11-16', stdin=json.dumps(batch))['results']), 3)
            results = run('apply', '--date', '2026-11-17', stdin=json.dumps([
                {'op': 'add', 'account': 'ACME Inc.', 'by': 'Lee'},
                {'account': 'Acme', 'by': 'Lee', 'stage': 'proposal', 'value': '40,000', 'next': 'Pricing', 'due': '2026-11-17'},
                {'account': 'Globex', 'by': 'Lee', 'stage': 'bogus'},
                {'op': 'fix', 'account': 'Initech', 'by': 'Lee', 'value': '25000', 'stage': 'won'},
                {'op': 'add', 'account': 'Initech Labs', 'by': 'Lee', 'new': True}]))['results']
            self.assertEqual([('refused' in item) for item in results], [True, False, True, False, False])
            self.assertEqual(results[0]['matches'], ['Acme Corp'])
            index = Path(folder, 'crm-index.md').read_text()
            self.assertEqual(len([line for line in index.splitlines() if line.startswith('| ')
                                  and not line.startswith(('| Account', '| ---'))]), 4)
            self.assertIn('| Acme Corp | Dana | proposal | 40000 | Pricing | 2026-11-17 | 2026-11-17 |', index)
            self.assertEqual(len(list(Path(folder).glob('crm-acct-*.md'))), 4)
            log = Path(folder, 'crm-log-2026-11.md').read_text().splitlines()
            self.assertEqual((len(log), log[-2].split(' | ')[3]), (6, 'fix: Stage lead -> won; Value - -> 25000'))
            stats = run('stats', '--date', '2026-11-17')
            self.assertEqual((stats['accounts'], stats['open_value'], stats['won_value']), (4, 40000, 25000))
            digest = run('digest', '--date', '2026-11-18')
            self.assertEqual(digest['due_or_late'], ['Acme Corp: Pricing (2026-11-17)'])
            self.assertIn('Initech', digest['changed_yesterday'])
            board = Path(folder, 'crm-board.html').read_text()
            self.assertIn('class="card late"', board)
            # Live check 2026-11-17: a card shows no "-" line for an empty value or next step.
            self.assertNotIn('<span>-</span>', board)
            self.assertNotIn('<small>- </small>', board)
            self.assertIn('refused', run('show', '--date', '2026-11-17', '--account', 'Nobody'))
            # Each contact is one record with lists of emails, phones and profiles, each value checked and
            # kept once; the older "Name, role, email" text of an account change makes the same record.
            results = run('apply', '--date', '2026-11-18', stdin=json.dumps([
                {'account': 'Globex', 'by': 'Lee', 'contact': 'Pat Kim, buyer, pat@globex.test'},
                {'op': 'contact', 'name': 'pat kim', 'by': 'Lee', 'account': 'Globex', 'email': ['PAT@globex.test', 'pk@mail.test'],
                 'phone': '+1 555 010 0100', 'social': ['https://www.linkedin.com/in/pat-kim/', 'X: @patkim']},
                {'op': 'contact', 'name': 'Pat Kim', 'by': 'Lee', 'account': 'Initech', 'new': True},
                {'op': 'contact', 'name': 'Pat Kim', 'by': 'Lee', 'role': 'CFO'},
                {'op': 'contact', 'name': 'Sam Roe', 'by': 'Lee', 'email': 'not-an-email'},
                {'op': 'contact', 'name': 'Pat Kim', 'by': 'Lee', 'account': 'Globex', 'remove': ['pk@mail.test']}]))['results']
            self.assertEqual([('refused' in item) for item in results], [False, False, False, True, True, False])
            self.assertEqual(results[0]['contact']['op'], 'add')
            self.assertIn('several contacts', results[3]['refused'])
            pat = run('show', '--date', '2026-11-18', '--contact', 'Pat Kim', '--account', 'Globex Ltd')['contact']
            self.assertEqual((pat['role'], pat['emails'], pat['phones'], pat['social']),
                             ('buyer', ['pat@globex.test'], ['+1 555 010 0100'], ['linkedin.com/in/pat-kim', 'X: @patkim']))
            self.assertEqual([row['account'] for row in run('contacts', '--date', '2026-11-18', '--search', 'pat kim')['rows']],
                             ['Globex Ltd', 'Initech'])
            self.assertEqual(len(run('show', '--date', '2026-11-18', '--account', 'Globex')['contacts']), 1)
            self.assertNotIn('Sam Roe', Path(folder, 'crm-contacts.md').read_text())
            # Every change writes the views that SKILL.md lists under room_views; static pages with every
            # value escaped, and the due view lists a late step first.
            run('apply', '--date', '2026-11-19', stdin=json.dumps([
                {'op': 'add', 'account': '<script>x</script> Co', 'by': 'Lee', 'stage': 'lead', 'next': 'Call', 'due': '2026-11-21'},
                {'op': 'contact', 'name': 'Ann Lo', 'by': 'Lee', 'account': '<script>x</script> Co'}]))
            from workspaces.skill_frontmatter import frontmatter, room_helpers_of
            skill = (ROOT / 'crm-room' / 'SKILL.md').read_text()
            views = frontmatter(skill)['metadata']['dezk']['room_views']
            self.assertEqual(list(views), ['crm-board.html', 'crm-view-due.html', 'crm-view-accounts.html', 'crm-view-owners.html',
                                           'crm-view-contacts.html'])
            self.assertEqual(room_helpers_of(skill)[0]['crm.py'], hashlib.sha256(crm.read_bytes()).hexdigest())
            for name in views:
                page = Path(folder, name).read_text()
                self.assertTrue(page.startswith('<!doctype html>') and "Made 2026-11-19 from the room's records." in page, name)
                self.assertEqual([marker for marker in ('<script', '<form', 'http', '<a ', '<link') if marker in page], [], name)
                self.assertIn('&lt;script&gt;x&lt;/script&gt; Co', page if name != 'crm-view-due.html' else
                              Path(folder, 'crm-view-accounts.html').read_text())
            due = Path(folder, 'crm-view-due.html').read_text()
            self.assertLess(due.index('Acme Corp'), due.index('&lt;script&gt;x'))
            self.assertIn('<tr class="late"><td>Acme Corp</td>', due)
            # Non-Latin account and contact names stay distinct and get non-colliding files.
            non_latin = run('apply', '--date', '2026-11-20', stdin=json.dumps([
                {'op': 'add', 'account': '株式会社トヨタ', 'by': 'Lee', 'stage': 'lead', 'value': '1000'},
                {'op': 'add', 'account': 'ソニー株式会社', 'by': 'Lee', 'stage': 'proposal', 'value': '2000'},
                {'op': 'add', 'account': 'Азия Тех', 'by': 'Lee', 'stage': 'lead', 'value': '3000'},
                {'account': 'ソニー株式会社', 'by': 'Lee', 'stage': 'negotiation', 'value': '2500'},
                {'account': '存在しない会社', 'by': 'Lee', 'stage': 'won'},
                {'op': 'contact', 'name': '山田太郎', 'by': 'Lee', 'account': '株式会社トヨタ', 'role': 'VP'},
                {'op': 'contact', 'name': '佐藤花子', 'by': 'Lee', 'account': 'ソニー株式会社', 'role': 'CTO'},
            ]))['results']
            self.assertEqual(['refused' in item for item in non_latin], [False, False, False, False, True, False, False])
            self.assertEqual(len({non_latin[0]['file'], non_latin[1]['file'], non_latin[2]['file']}), 3)
            self.assertIn('no single account matches', non_latin[4]['refused'])
            toyota = run('show', '--date', '2026-11-20', '--account', '株式会社トヨタ')['text']
            sony = run('show', '--date', '2026-11-20', '--account', 'ソニー株式会社')['text']
            self.assertIn('- Stage: lead', toyota)
            self.assertIn('- Value: 1000', toyota)
            self.assertIn('- Stage: negotiation', sony)
            self.assertIn('- Value: 2500', sony)
            self.assertEqual(run('show', '--date', '2026-11-20', '--contact', '山田太郎')['contact']['role'], 'VP')
            self.assertEqual(run('show', '--date', '2026-11-20', '--contact', '佐藤花子')['contact']['role'], 'CTO')
            # Punctuation-only names are refused on creation rather than writing unreachable records.
            before_files = set(Path(folder).glob('crm-acct-*.md'))
            punctuation = run('apply', '--date', '2026-11-20', stdin=json.dumps([
                {'op': 'add', 'account': '---', 'by': 'Lee'},
                {'op': 'contact', 'name': '---', 'by': 'Lee'},
            ]))['results']
            self.assertIn('letter or digit', punctuation[0]['refused'])
            self.assertIn('letter or digit', punctuation[1]['refused'])
            self.assertEqual(set(Path(folder).glob('crm-acct-*.md')), before_files)
            # Invalid inline contact on add refuses before writing the account or index.
            partial = run('apply', '--date', '2026-11-20', stdin=json.dumps([
                {'op': 'add', 'account': 'NoPartialCo', 'by': 'Lee', 'contact': '---, pat@example.com'},
            ]))['results']
            self.assertIn('letter or digit', partial[0]['refused'])
            self.assertFalse(Path(folder, 'crm-acct-nopartialco.md').exists())
            self.assertNotIn('NoPartialCo', Path(folder, 'crm-index.md').read_text())
            # Existing numbered fallback filenames are skipped cleanly by the suffix loop.
            taken = [Path(folder, 'crm-acct-account-4.md'), Path(folder, 'crm-acct-account-5.md')]
            for idx, placeholder in enumerate(taken, 4):
                placeholder.write_text(f'# Placeholder {idx}\n')
            extra = run('apply', '--date', '2026-11-20', stdin=json.dumps([
                {'op': 'add', 'account': '現代自動車', 'by': 'Lee', 'stage': 'lead'},
            ]))['results']
            self.assertNotIn('refused', extra[0])
            self.assertEqual(extra[0]['file'], 'crm-acct-account-6.md')
            for idx, placeholder in enumerate(taken, 4):
                self.assertEqual(placeholder.read_text(), f'# Placeholder {idx}\n')
            # Indic combining marks (e.g., Devanagari vowel sign ा) stay distinct; lone marks are refused.
            indic = run('apply', '--date', '2026-11-20', stdin=json.dumps([
                {'op': 'add', 'account': 'कम', 'by': 'Lee', 'stage': 'lead', 'value': '100'},
                {'op': 'add', 'account': 'काम', 'by': 'Lee', 'stage': 'proposal', 'value': '200'},
                {'account': 'काम', 'by': 'Lee', 'stage': 'won', 'value': '300'},
                {'op': 'add', 'account': '\u0301', 'by': 'Lee'},
            ]))['results']
            self.assertEqual(['refused' in item for item in indic], [False, False, False, True])
            self.assertIn('letter or digit', indic[3]['refused'])
            kam = run('show', '--date', '2026-11-20', '--account', 'कम')['text']
            kaam = run('show', '--date', '2026-11-20', '--account', 'काम')['text']
            self.assertIn('- Stage: lead', kam)
            self.assertIn('- Value: 100', kam)
            self.assertIn('- Stage: won', kaam)
            self.assertIn('- Value: 300', kaam)


    def test_dashboard_page_keeps_source_details_out_and_its_starter_compiles(self):
        """ADR 0224: dashboard's page.py writes the package the host checks, without `sources`;
        a snapshot needs its date, and both starters compile."""
        from workspaces.page_packages import PAGE_TYPE, kept, prepare
        from workspaces.shown_files import sniff
        state = {'title': 'Visas', 'purpose': 'Where each application stands.', 'updated': '2026-10-29T08:00:00Z',
                 'columns': [{'key': 'stage', 'label': 'Stage', 'source': 'Case site'}],
                 'rows': [{'id': 'Anna', 'stage': 'Biometrics booked'}],
                 'freshness': {'stage': {'asOf': '2026-10-29T08:00:00Z', 'stale': True, 'error': 'Sign-in expired'}},
                 'attention': [{'row': 'Anna', 'reason': 'Stale'}], 'changes': [],
                 'sources': {'Case site': {'how': 'case number 12345 from the private note'}}}
        script = ROOT / 'dashboard' / 'page.py'
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / 'visas'
            folder.mkdir()
            (folder / 'page.tsx').write_text((ROOT / 'dashboard' / 'dashboard.tsx').read_text())
            # Run from inside the folder with ".", which once wrote ".page.json".
            run = lambda command: subprocess.run([sys.executable, '-I', str(script), command, '.'],
                                                 capture_output=True, text=True, cwd=folder)
            for broken in ({**state, 'sources': {}}, {**state, 'freshness': {}}, {**state, 'columns': [{'key': 'id'}]}):
                (folder / 'dashboard.json').write_text(json.dumps(broken))
                self.assertEqual(run('check').returncode, 1)
            (folder / 'dashboard.json').write_text(json.dumps(state))
            self.assertEqual(run('build').returncode, 0)
            package = (folder / 'visas.page.json').read_bytes()
        self.assertNotIn(b'12345', package)
        self.assertEqual(json.loads(package)['data']['rows'], state['rows'])
        data, refusal = prepare(package)
        self.assertIsNone(refusal)
        self.assertEqual((sniff('visas.page.json', data), kept(data)['title']), (PAGE_TYPE, 'Visas'))
        # dashboard: the general page skill packages data.json and its starter compiles too.
        script = ROOT / 'dashboard' / 'page.py'
        page_data = {'title': 'Vendors', 'purpose': 'Three vendors side by side.', 'asOf': '2026-11-06T09:00:00-05:00', 'unit': 'USD',
                     'items': [{'id': 'a', 'name': 'Acme', 'group': 'Cloud', 'value': 120, 'note': 'Annual'}]}
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / 'vendors'
            folder.mkdir()
            (folder / 'page.tsx').write_text((ROOT / 'dashboard' / 'page.tsx').read_text())
            run = lambda command: subprocess.run([sys.executable, '-I', str(script), command, str(folder)],
                                                 capture_output=True, text=True)
            for broken in ({'purpose': 'no title'}, {'title': 'No date'}, {'title': 'Date only', 'asOf': '2026-11-06'}):
                (folder / 'data.json').write_text(json.dumps(broken))
                self.assertEqual(run('check').returncode, 1)
            # Live run, 2026-11-13: the kept-current starter with a snapshot's data.json built a page that broke on data.attention.
            (folder / 'data.json').write_text(json.dumps(page_data))
            (folder / 'page.tsx').write_text((ROOT / 'dashboard' / 'dashboard.tsx').read_text())
            self.assertIn('only dashboard.json has', run('build').stderr)
            self.assertFalse((folder / 'vendors.page.json').exists())
            (folder / 'page.tsx').write_text((ROOT / 'dashboard' / 'page.tsx').read_text())
            # The snapshot starter with one number and no "items" built a page that broke on .map.
            (folder / 'data.json').write_text(json.dumps({'title': 'Copy check', 'asOf': page_data['asOf'], 'converted': 13}))
            self.assertIn('page.tsx reads data.items, data.purpose, data.unit', run('build').stderr)
            self.assertFalse((folder / 'vendors.page.json').exists())
            (folder / 'data.json').write_text(json.dumps(page_data))
            self.assertEqual(run('build').returncode, 0)
            package = (folder / 'vendors.page.json').read_bytes()
        self.assertEqual(json.loads(package)['data'], page_data)
        data, refusal = prepare(package)
        self.assertIsNone(refusal)
        self.assertEqual(kept(data)['title'], 'Vendors')
        # Track 3 additive page-kit v1 components compile cleanly under the staged runtime=1 declarations.
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / 'explainer'
            folder.mkdir()
            (folder / 'page.tsx').write_text(
                "import {useState} from 'react';\n"
                "import {AreaChart, Badge, Button, Callout, Card, DonutChart, FlowDiagram, Freshness, Grid, "
                "JumpNav, Link, Page, Progress, Section, SegmentedControl, Slider, Sparkline, Table, usePageData} from 'page-kit';\n"
                "export default function Explainer() {\n"
                "  const data = usePageData<{title: string; asOf: string; items: {name: string; amount: number; web_url?: string}[]}>();\n"
                "  const [sel, setSel] = useState('a');\n"
                "  const [pct, setPct] = useState(40);\n"
                "  const [tab, setTab] = useState<'lr' | 'tb'>('lr');\n"
                "  return <Page title={data.title}>\n"
                "    <JumpNav items={[{id: 'flow', label: 'Flow'}]}/>\n"
                "    <Freshness asOf={data.asOf}/>\n"
                "    <Callout tone='good' title='Ready'><Badge tone='good'>v1</Badge> <Link href='https://example.test/mr/1' copy={false}>MR !1</Link></Callout>\n"
                "    <Grid columns={2}>\n"
                "      <Card title={sel} action={<Button size='sm' onClick={() => setPct(80)}>Boost</Button>}>\n"
                "        <Progress value={pct} showValue/><Sparkline values={[1, 3, 2, 5]} tone='good'/>\n"
                "      </Card>\n"
                "      <Card title='Tune'>\n"
                "        <SegmentedControl label='Dir' value={tab} options={['lr', 'tb']} onChange={setTab}/>\n"
                "        <Slider label='Pct' value={pct} min={0} max={100} onChange={setPct}/>\n"
                "      </Card>\n"
                "    </Grid>\n"
                "    <Section id='flow' title='Flow'>\n"
                "      <FlowDiagram direction={tab === 'lr' ? 'LR' : 'TB'} selectedId={sel} onSelectNode={setSel}\n"
                "        groups={[{id: 'g', label: 'Core', tone: 'blue'}]}\n"
                "        nodes={[{id: 'a', label: 'One', tone: 'ink', group: 'g'}, {id: 'b', label: 'Two', tone: 'teal'}]}\n"
                "        edges={[{from: 'a', to: 'b', label: 'next'}]}/>\n"
                "    </Section>\n"
                "    <Table rows={data.items} columns={[{key: 'name', label: 'Name', href: 'web_url'}, {key: 'amount', label: 'Amount', align: 'end', href: row => row.web_url}]} wrap rowTone={r => r.name === 'Total' ? 'total' : undefined}/>\n"
                "    <AreaChart labels={['Q1', 'Q2']} series={[{label: 'A', values: [1, 2]}]} stacked/>\n"
                "    <DonutChart centerLabel='All' items={[{label: 'A', value: 2}, {label: 'B', value: 3}]}/>\n"
                "  </Page>;\n"
                "}\n"
            )
            (folder / 'data.json').write_text(json.dumps({'title': 'Explainer', 'asOf': page_data['asOf'], 'items': [{'name': 'Total', 'amount': 10}]}))
            built = subprocess.run([sys.executable, '-I', str(script), 'build', str(folder)], capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, built.stderr)
            pkg = (folder / 'explainer.page.json').read_bytes()
        data_v1, refusal_v1 = prepare(pkg)
        self.assertIsNone(refusal_v1)
        self.assertEqual(kept(data_v1)['title'], 'Explainer')
        for component in ('FlowDiagram', 'DonutChart', 'AreaChart', 'Sparkline', 'SegmentedControl', 'JumpNav', 'rowTone'):
            self.assertIn(component, (ROOT / 'dashboard' / 'building.md').read_text())
        self.assertIn('FlowDiagram', (ROOT / 'interactive-charts' / 'SKILL.md').read_text())
        # Live run, 2026-11-21: models built planned pages from typed values with empty or pending source files.
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / 'clouds'
            folder.mkdir()
            (folder / 'page.tsx').write_text((ROOT / 'dashboard' / 'page.tsx').read_text())
            (folder / 'data.json').write_text(json.dumps(page_data))
            run = lambda *command: subprocess.run([sys.executable, '-I', str(script), command[0], str(folder), *command[1:]],
                                                  capture_output=True, text=True)
            self.assertEqual(run('plan', 'aws', 'oracle').returncode, 0)
            self.assertIn('pending sources: aws, oracle', run('build').stderr)
            progress = (folder / 'data' / 'progress.csv').read_text().replace('aws,pending', 'aws,done').replace('oracle,pending', 'oracle,done')
            (folder / 'data' / 'progress.csv').write_text(progress)
            (folder / 'data' / 'providers.csv').write_text('')
            self.assertIn('no CSV file in data/ has a row', run('build').stderr)
            (folder / 'data' / 'providers.csv').write_text('id,revenue,source,as_of\naws,46,release,2026-11-21T09:00:00Z\n')
            self.assertEqual((run('build').returncode, run('shown').returncode), (0, 0))
            self.assertEqual((folder / 'data' / 'progress.csv').read_text().split(),
                             ['unit,status,note', 'aws,done,', 'oracle,done,', 'build,done,', 'show,done,'])
        # competitor-watch's watch.py keeps the run files: no event before the window, no digest while a company waits.
        watch = ROOT / 'competitor-watch' / 'watch.py'
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / 'law-firms'
            folder.mkdir()
            (folder / 'watchlist.csv').write_text('company,website,newsroom,aliases,products,region\nAcme,,,,,\nBeta,,,,,\n')
            (folder / 'settings.csv').write_text('key,value\nperiod_days,7\noverlap_hours,24\n')
            (folder / 'runs.csv').write_text('run_at,window_start,window_end,new_events,gaps\n'
                                             '2026-11-19T20:18:00Z,2026-11-12T20:18:00Z,2026-11-19T20:18:00Z,3,\n')
            step = lambda *command, stdin=None: subprocess.run([sys.executable, '-I', str(watch), command[0], str(folder), *command[1:]],
                                                               capture_output=True, text=True, input=stdin)
            # Live run, 2026-11-21: hourly routine runs read an earlier run as "done", or stopped over the overlap.
            started = step('plan').stdout
            self.assertIn('New run', started)
            self.assertIn('Window 2026-11-18T20:18:00+00:00', started)
            self.assertIn('overlaps the last run on purpose', started)
            self.assertIn('Resuming run', step('plan').stdout)
            self.assertIn('still pending: Acme, Beta', step('finish').stderr)
            earlier = (folder / 'runs.csv').read_bytes()
            event = {'category': 'deal', 'confidence': 'confirmed', 'source_url': 'https://acme.example/a', 'publisher': 'Acme'}
            found = {'events': [{**event, 'event': 'Old partner move', 'event_date': '2026-11-02'},
                                {**event, 'event': 'Advised on a merger', 'event_date': '2026-11-20'},
                                {**event, 'event': 'Advised on a merger again', 'event_date': '2026-11-20'}],
                     'sources': [{'source': 'https://acme.example/a', 'status': 'ok'}]}
            acme = step('company', 'Acme', '-', stdin=json.dumps(found)).stdout
            self.assertIn('Acme: done, 1 new, 1 before the window, 1 already recorded', acme)
            self.assertNotIn('0 new is a normal result', acme)
            # Live run, 2026-11-22: routine runs read "0 new, N before the window" as a helper fault and stopped.
            beta = step('company', 'Beta', '-', stdin=json.dumps({'events': [{**event, 'event': 'Old', 'event_date': '2026-11-02'}],
                                                                 'sources': [{'source': 'x', 'status': 'failed'}]})).stdout
            self.assertIn('Beta: gap, 0 new, 1 before the window', beta)
            self.assertIn('0 new is a normal result', beta)
            self.assertIn('Next: run finish.', beta)
            self.assertIn('Next: run finish.', step('plan').stdout)
            digest = step('finish').stdout
            self.assertIn('1 new events, 2 companies checked', digest)
            self.assertIn('Gaps: Beta.', digest)
            self.assertIn('There is no digest file', digest)
            # Live run, 2026-11-21: a finished run called plan again and started a second run in the same turn.
            again = step('plan').stdout
            self.assertIn('no new run starts', again)
            self.assertIn('1 new events, 2 companies checked', again)
            self.assertEqual(step('digest').stdout, digest)
            self.assertEqual(len((folder / 'runs.csv').read_text().splitlines()), 3)
            # Rows are added after the earlier ones, which stay byte for byte.
            self.assertTrue((folder / 'runs.csv').read_bytes().startswith(earlier))
            self.assertNotIn('pending', (folder / 'progress.csv').read_text())
        # Interactive-charts makes chart data from a CSV, keeps missing and undefined values empty,
        # refuses a duplicate grid point, and its starter compiles against the page-kit charts.
        script = ROOT / 'interactive-charts' / 'charts.py'
        with tempfile.TemporaryDirectory() as root:
            csv_path, folder = Path(root) / 'rig.csv', Path(root) / 'rig'
            grid = [(x, y) for y in range(3) for x in range(3)]
            csv_path.write_text('x,y,z,k,o\n' + ''.join(f'{x},{y},{1 + x + 2 * y},7,{"" if x == 0 else x + y}\n' for x, y in grid))
            run = lambda *arguments: subprocess.run([sys.executable, '-I', str(script), *arguments], capture_output=True, text=True)
            made = run('data', str(csv_path), str(folder), '--title', 'Rig', '--scatter', 'x,z', '--heatmap', 'x,y,z,k,o',
                       '--points3d', 'x,y,z', '--surface', 'x,y,o')
            self.assertEqual(made.returncode, 0, made.stderr)
            chart = json.loads((folder / 'data.json').read_text())
            self.assertEqual(chart['heatmap']['values'][1][2], round(2 / 5 ** 0.5, 6))
            self.assertEqual((chart['heatmap']['values'][3], chart['heatmap']['counts'][4][0]), ([None] * 5, 6))
            self.assertEqual(chart['surface']['z'][0], [None, 1.0, 2.0])
            self.assertIn('Surface: 3 grid cells have no value and show as gaps.', chart['notes'])
            csv_path.write_text('x,y,z\n1,1,2\n1,1,3\n')
            self.assertIn('aggregate the duplicates', run('data', str(csv_path), str(folder), '--title', 'R', '--surface', 'x,y,z').stderr)
            (folder / 'page.tsx').write_text((ROOT / 'interactive-charts' / 'page.tsx').read_text())
            # In a live run, a bar chart request got a hand-written data.json and a page with no chart.
            (folder / 'data.json').write_text(json.dumps({'title': 'Bars', 'bar': {'A': 1}, 'source': 'inline', 'rows': 1, 'notes': []}))
            self.assertIn('use the dashboard skill', run('build', str(folder)).stderr)
            (folder / 'data.json').write_text(json.dumps(chart))
            built = subprocess.run([sys.executable, '-I', str(script), 'build', '.'], capture_output=True, text=True, cwd=folder)
            self.assertEqual(built.returncode, 0, built.stderr)
            package = (folder / 'rig.page.json').read_bytes()
        data, refusal = prepare(package)
        self.assertIsNone(refusal)
        self.assertEqual(kept(data)['data']['scatter']['series'][0]['x'], [float(x) for x, _ in grid])

    def test_document_shapes_reject_invalid_types_and_unknown_fields(self):
        checked = helper('create-and-deliver-documents', 'documents.py').checked
        # The diagram spec refuses what it cannot draw, and an org chart must be one tree.
        diagram = helper('diagrams', 'diagrams.py').checked
        for bad in ({'kind': 'mindmap', 'nodes': []}, {'kind': 'flowchart', 'nodes': [{'id': 'a', 'label': 'A'}],
                                                       'edges': [{'from': 'a', 'to': 'b'}]},
                    {'kind': 'org', 'nodes': [{'id': 'a', 'label': 'A'}, {'id': 'b', 'label': 'B'}], 'edges': []},
                    {'kind': 'swimlane', 'lanes': [{'id': 'x', 'label': 'X'}, {'id': 'y', 'label': 'Y'}],
                     'nodes': [{'id': 'a', 'label': 'A', 'lane': 'z'}]},
                    {'kind': 'timeline', 'events': [{'date': '1 May', 'label': 'Only one'}]},
                    {'kind': 'architecture', 'zones': [{'id': 'z', 'label': 'App'}],
                     'nodes': [{'id': 'a', 'label': 'API', 'zone': 'missing'}], 'edges': []},
                    {'kind': 'cycle', 'steps': [{'label': 'One'}, {'label': 'Two'}]},
                    {'kind': 'matrix', 'x_axis': {'left': 'Low', 'right': 'High'},
                     'y_axis': {'bottom': 'Slow', 'top': 'Fast'},
                     'quadrants': [{'position': 'tl', 'label': 'A'}]},
                    {'kind': 'flowchart', 'theme': 'editorial', 'background': 'sepia',
                     'nodes': [{'id': 'a', 'label': 'A'}]}):
            with self.subTest(diagram=bad), self.assertRaises(ValueError):
                diagram(bad)
        # Setup pins each installed package, so pip's target folder gets no newer copy of one.
        pinned = helper('create-and-deliver-documents', 'documents.py').pinned
        self.assertEqual(pinned('pillow==13.0.0\n-e git+https://x/y#egg=z\nfoo @ file:///tmp/foo\nnumpy==2.5.4\n'),
                         ['pillow==13.0.0', 'numpy==2.5.4'])
        for value in ({'title': 'A'}, {'title': 'A', 'paragraphs': [], 'rows': [[float('nan')]]},
                      {'title': 'A', 'paragraphs': [], 'rows': [['a'], ['b', 'c']]},
                      {'title': 'A', 'paragraphs': [], 'script': 'run'},
                      {'title': 'A', 'paragraphs': [], 'slides': [{'title': 'B', 'bullets': ['']}]},
                      {'title': 'A', 'paragraphs': [], 'slides': [{'title': 'B', 'chart': 'x'}]}):
            with self.assertRaises(ValueError):
                checked(value)

    def test_documents_reopen_content_and_preserve_existing_files(self):
        import importlib
        try:
            for extra in ('docx', 'openpyxl', 'pptx', 'pypdf', 'reportlab'):
                importlib.import_module(extra)
        except ImportError:
            self.skipTest('document qualification extras not installed')
        generate = helper('create-and-deliver-documents', 'documents.py').generate
        checked = helper('create-and-deliver-documents', 'documents.py').checked
        value = {'title': 'Synthetic report', 'paragraphs': ['Revenue is 0.30.', 'No source was changed.'],
                 'rows': [['Item', 'Value'], ['=1+1', 0.3]]}
        import shutil
        # A PDF is the Word file printed by LibreOffice, which CI does not have.
        office = shutil.which('soffice') is not None
        with tempfile.TemporaryDirectory() as folder:
            for kind in ('pdf', 'docx', 'xlsx', 'pptx')[0 if office else 1:]:
                path = Path(folder) / ('report.' + kind)
                result = generate(value, kind, path)
                self.assertTrue(result['validated'])
                self.assertEqual(result['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
                self.assertEqual(path.stat().st_mode & 0o777, 0o644)  # An internal issue.
                before = path.read_bytes()
                with self.assertRaises(FileExistsError):
                    generate(value, kind, path)
                self.assertEqual(path.read_bytes(), before)
            from openpyxl import load_workbook
            book = load_workbook(Path(folder) / 'report.xlsx')
            self.assertEqual(book['Data']['A2'].value, '=1+1')
            self.assertEqual(book['Data']['A2'].data_type, 's')
            book.close()
            # A deck has a title slide, one slide per entry, and table slides of 12 data rows.
            deck = dict(value, slides=[{'title': 'Revenue grew', 'bullets': ['Up 14%'], 'notes': 'Source: model'}],
                        rows=[['Item', 'Value']] + [[f'row {n}', n] for n in range(13)])
            self.assertEqual(generate(deck, 'pptx', Path(folder) / 'deck.pptx')['slides'], 4)
            with self.assertRaisesRegex(ValueError, 'slides need the pptx format'):
                generate(deck, 'docx', Path(folder) / 'deck.docx')
            # A themed document of blocks, and a deck of KPI, chart and quote slides.
            themed = {'title': 'Q3 review', 'subtitle': 'Results', 'author': 'Ops', 'date': '9 November 2026',
                      'theme': 'warm', 'blocks': [
                          {'type': 'heading', 'text': 'Summary'}, {'type': 'paragraph', 'text': 'Volume grew 14%.'},
                          {'type': 'kpis', 'items': [{'label': 'Shipments', 'value': '48,210', 'note': '+14%'}]},
                          {'type': 'callout', 'title': 'Decision', 'text': 'Approve the lease.', 'tone': 'warning'},
                          {'type': 'bullets', 'items': ['Turnover rose.']}, {'type': 'numbered', 'items': ['Decide.']},
                          {'type': 'quote', 'text': 'It paid for itself.', 'source': 'Lead'},
                          {'type': 'table', 'rows': [['Region', 'Q3', 'Year'], ['North', 14600, 2026]], 'caption': 'Ledger'},
                          {'type': 'pagebreak'}]}
            # Live run: a one-page document has no cover and keeps its subtitle; "navy" names the clean theme.
            memo = generate({**themed, 'cover': False, 'theme': 'navy'}, 'docx', Path(folder) / 'memo.docx')
            import docx as word
            lines = [paragraph.text for paragraph in word.Document(Path(folder) / 'memo.docx').paragraphs]
            self.assertEqual(lines[:3], ['Q3 review', 'Results', 'Ops · 9 November 2026'])
            self.assertTrue(memo['validated'])
            built = generate(themed, 'docx', Path(folder) / 'themed.docx')
            self.assertEqual((built['tables'], built['pictures']), (5, 0))  # cover bar, KPIs, callout, quote, table
            import docx
            cells = [cell.text for table in docx.Document(Path(folder) / 'themed.docx').tables for row in table.rows
                     for cell in row.cells]
            self.assertIn('14,600', cells)
            self.assertIn('2026', cells)  # A year keeps no separator.
            slides = {**{key: themed[key] for key in ('title', 'theme')}, 'paragraphs': [], 'slides': [
                {'title': 'Volume grew', 'kpis': [{'label': 'Shipments', 'value': '48,210'}]},
                {'title': 'North led', 'chart': {'kind': 'bar', 'labels': ['N', 'S'], 'series': [{'name': 'Q3', 'values': [14.6, 10.9]}]}},
                {'title': 'Decide', 'quote': 'Approve the lease.'}]}
            self.assertEqual(generate(slides, 'pptx', Path(folder) / 'themed.pptx')['slides'], 4)
            for bad in ({**themed, 'theme': 'neon'}, {**themed, 'blocks': [{'type': 'heading', 'text': 'A', 'level': 4}]},
                        {**slides, 'slides': [{'title': 'Two', 'quote': 'a', 'bullets': ['b']}]},
                        {**themed, 'blocks': [{'type': 'image', 'path': '/etc/hostname'}]}):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    checked(bad)
            try:
                import pypdfium2  # noqa: F401
            except ImportError:
                pypdfium2 = None
            # A flowchart with a decision and a loop lays out with no overlap or line through a box.
            try:
                import PIL  # noqa: F401
            except ImportError:
                PIL = None
            if PIL:
                build = helper('diagrams', 'diagrams.py').build
                flow = {'kind': 'flowchart', 'title': 'Intake', 'nodes': [
                    {'id': 's', 'label': 'Request', 'shape': 'pill'}, {'id': 'f', 'label': 'In scope?', 'shape': 'diamond'},
                    {'id': 'q', 'label': 'Write proposal'}, {'id': 'd', 'label': 'Decline', 'shape': 'round'},
                    {'id': 'k', 'label': 'Signed?', 'shape': 'diamond'}, {'id': 'e', 'label': 'Kick-off', 'shape': 'pill'}],
                    'edges': [{'from': 's', 'to': 'f'}, {'from': 'f', 'to': 'q', 'label': 'Yes'}, {'from': 'f', 'to': 'd', 'label': 'No'},
                              {'from': 'q', 'to': 'k'}, {'from': 'k', 'to': 'e'}, {'from': 'k', 'to': 'q', 'label': 'Revise'}]}
                drawn = build(flow, Path(folder) / 'intake', slide=True)
                self.assertEqual(drawn['problems'], [])
                # Live run, Haiku: two steps after one decision in one lane overlapped, and a line back to the
                # start ran through a box. Both now lay out clean, in lanes and as a flowchart.
                lanes = {'kind': 'swimlane', 'lanes': [{'id': 's', 'label': 'Supplier'}, {'id': 'ap', 'label': 'Payables'},
                                                       {'id': 'm', 'label': 'Manager'}], 'nodes': [
                    {'id': 'send', 'label': 'Send invoice', 'lane': 's'}, {'id': 'match', 'label': 'Match to order', 'lane': 'ap'},
                    {'id': 'ok', 'label': 'Match OK?', 'lane': 'ap', 'shape': 'diamond'},
                    {'id': 'req', 'label': 'Ask for a corrected invoice', 'lane': 'ap'},
                    {'id': 'amt', 'label': 'Over $5,000?', 'lane': 'ap', 'shape': 'diamond'},
                    {'id': 'yes', 'label': 'Approve', 'lane': 'm'}, {'id': 'pay', 'label': 'Schedule payment', 'lane': 'ap'}],
                    'edges': [{'from': 'send', 'to': 'match'}, {'from': 'match', 'to': 'ok'}, {'from': 'ok', 'to': 'req'},
                              {'from': 'ok', 'to': 'amt'}, {'from': 'req', 'to': 'send', 'label': 'Corrected invoice'},
                              {'from': 'amt', 'to': 'yes'}, {'from': 'amt', 'to': 'pay'}, {'from': 'yes', 'to': 'pay'}]}
                self.assertEqual(build(lanes, Path(folder) / 'invoice')['problems'], [])
                plain = {**lanes, 'kind': 'flowchart', 'nodes': [{k: v for k, v in n.items() if k != 'lane'} for n in lanes['nodes']]}
                plain.pop('lanes')
                self.assertEqual(build(plain, Path(folder) / 'invoice-flow')['problems'], [])
                arch = {'kind': 'architecture', 'title': 'Service layout', 'theme': 'editorial',
                        'zones': [{'id': 'edge', 'label': 'Ingress', 'tone': 'blue'},
                                  {'id': 'core', 'label': 'Services', 'tone': 'teal'},
                                  {'id': 'store', 'label': 'Storage', 'tone': 'neutral'}],
                        'nodes': [{'id': 'ext', 'label': 'Partner API', 'zone': 'edge', 'shape': 'external', 'tone': 'amber'},
                                  {'id': 'gw', 'label': 'API Gateway', 'zone': 'edge', 'shape': 'round', 'tone': 'blue'},
                                  {'id': 'svc', 'label': 'Worker Core', 'zone': 'core', 'tone': 'teal', 'note': 'async'},
                                  {'id': 'db', 'label': 'Ledger DB', 'zone': 'store', 'shape': 'database', 'tone': 'green'}],
                        'edges': [{'from': 'ext', 'to': 'gw', 'label': 'TLS', 'style': 'dashed'},
                                  {'from': 'gw', 'to': 'svc', 'label': 'gRPC'},
                                  {'from': 'svc', 'to': 'db', 'label': 'SQL'}]}
                arch_out = build(arch, Path(folder) / 'arch', slide=True)
                self.assertEqual(arch_out['problems'], [])
                self.assertIn('stroke-dasharray', Path(arch_out['svg']).read_text())
                cycle = {'kind': 'cycle', 'title': 'Loop', 'theme': 'slate-dark', 'steps': [
                    {'label': 'Observe', 'tone': 'blue'}, {'label': 'Plan', 'tone': 'teal'},
                    {'label': 'Act', 'tone': 'green'}, {'label': 'Review', 'tone': 'violet'}]}
                self.assertEqual(build(cycle, Path(folder) / 'cycle', slide=True)['problems'], [])
                matrix = {'kind': 'matrix', 'title': 'Priorities', 'theme': 'editorial',
                          'x_axis': {'left': 'Low effort', 'right': 'High effort', 'label': 'Effort'},
                          'y_axis': {'bottom': 'Low impact', 'top': 'High impact', 'label': 'Impact'},
                          'quadrants': [
                              {'position': 'tl', 'label': 'Quick wins', 'items': ['Cache hot reads'], 'tone': 'green'},
                              {'position': 'tr', 'label': 'Major bets', 'items': ['Multi-region failover'], 'tone': 'blue'},
                              {'position': 'bl', 'label': 'Fill-ins', 'items': ['Clean old logs'], 'tone': 'neutral'},
                              {'position': 'br', 'label': 'Defer', 'items': ['Custom fork'], 'tone': 'amber'}]}
                self.assertEqual(build(matrix, Path(folder) / 'matrix', slide=True)['problems'], [])
                from pptx import Presentation
                remapped_dark = build({**lanes, 'theme': 'clean', 'background': 'dark'}, Path(folder) / 'remap-dark')
                self.assertIn('fill="#141413"', Path(remapped_dark['svg']).read_text())
                remapped_light = build({**cycle, 'theme': 'slate-dark', 'background': 'light'}, Path(folder) / 'remap-light')
                self.assertIn('fill="#FAF9F5"', Path(remapped_light['svg']).read_text())
                cycle3 = {'kind': 'cycle', 'theme': 'slate-dark', 'steps': [
                    {'label': 'Plan'}, {'label': 'Build'}, {'label': 'Ship'}]}
                cycle3_out = build(cycle3, Path(folder) / 'cycle3', slide=True)
                self.assertEqual(cycle3_out['problems'], [])
                cycle3_xml = Presentation(cycle3_out['pptx']).slides[0]._element.xml
                self.assertIn('tailEnd', cycle3_xml)
                self.assertGreater(cycle3_xml.count('<a:lnTo>'), 6)
                from PIL import Image
                trans = build({**cycle, 'background': 'transparent'}, Path(folder) / 'cycle-trans')
                self.assertEqual(trans['problems'], [])
                with Image.open(trans['png']) as trans_im:
                    self.assertEqual(trans_im.mode, 'RGBA')
                # Labels on a picture sit beside it in the order of their targets, so no leader crosses another.
                Image.new('RGB', (400, 300), (230, 230, 240)).save(Path(folder) / 'picture.png')
                labelled = {'kind': 'labelled', 'image': str(Path(folder) / 'picture.png'), 'labels': [
                    {'text': 'Top left', 'x': 0.1, 'y': 0.1}, {'text': 'Bottom left', 'x': 0.2, 'y': 0.9},
                    {'text': 'Middle', 'x': 0.45, 'y': 0.5}, {'text': 'Right', 'x': 0.9, 'y': 0.3}]}
                made = build(labelled, Path(folder) / 'part', slide=True)
                self.assertEqual(made['problems'], [])
                self.assertIn('Bottom left', Path(made['svg']).read_text())
                made_dark = build({**labelled, 'theme': 'slate-dark'}, Path(folder) / 'part-dark', slide=True)
                self.assertIn('fill="#141413"', Path(made_dark['svg']).read_text())
                with Image.open(made_dark['png']) as dark_im:
                    self.assertEqual(dark_im.getpixel((0, 0)), (20, 20, 19))
                self.assertIn('F3F1EA', Presentation(made_dark['pptx']).slides[0]._element.xml)
                made_trans = build({**labelled, 'background': 'transparent'}, Path(folder) / 'part-trans')
                self.assertNotIn('<rect width="100%"', Path(made_trans['svg']).read_text())
                with Image.open(made_trans['png']) as trans_lbl_im:
                    self.assertEqual((trans_lbl_im.mode, trans_lbl_im.getpixel((0, 0))[3]), ('RGBA', 0))
                with self.assertRaises(ValueError):
                    build({**labelled, 'labels': [{'text': 'Off', 'x': 1.2, 'y': 0.5}]}, Path(folder) / 'off')
                self.assertIn('Revise', Path(drawn['svg']).read_text())
                with self.assertRaises(FileExistsError):
                    build(flow, Path(folder) / 'intake')
            if office and pypdfium2:
                from PIL import Image
                report = helper('create-and-deliver-documents', 'documents.py').check(Path(folder) / 'themed.docx', Path(folder) / 'sheets')
                self.assertEqual((report['pages'], report['problems']), (2, []))
                for sheet in report['sheets']:  # Within the vision_analyze limits of ADR 0238 (<= 256 KiB base64).
                    raw = Path(sheet).read_bytes()
                    self.assertLessEqual(len(raw), 180 * 1024)
                    self.assertLessEqual(len(base64.b64encode(raw)), 256 * 1024)
                    self.assertLessEqual(max(Image.open(sheet).size), 1024)
                self.assertIn('14,600', [item['number'] for item in report['numbers']])
                # Live run, Haiku: an SVG drawn with its own names is reported, so the names go in labels.
                build = helper('diagrams', 'diagrams.py').build
                shape = '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100"><circle cx="100" cy="50" r="40" fill="#8c8"/>'
                for name, extra, problems in (('plain', '', 0), ('worded', '<text x="90" y="55">Nucleus</text>', 1)):
                    (Path(folder) / f'{name}.svg').write_text(shape + extra + '</svg>')
                    made = build({'kind': 'labelled', 'image': str(Path(folder) / f'{name}.svg'),
                                  'labels': [{'text': 'Nucleus', 'x': 0.5, 'y': 0.5}]}, Path(folder) / f'{name}-labelled')
                    self.assertEqual(len(made['problems']), problems, made['problems'])

    def test_failed_document_generation_leaves_no_artifact(self):
        generate = helper('create-and-deliver-documents', 'documents.py').generate
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'report.bin'
            with self.assertRaises(ValueError):
                generate({'title': 'Test', 'paragraphs': []}, 'unknown', path)
            self.assertFalse(path.exists())
            self.assertEqual(list(Path(folder).iterdir()), [])


class ProjectPlanChecks(unittest.TestCase):
    """ADR 0272: the project-plan helper does every date, slack and critical path calculation.
    It has no test of its own: the to-do helper test runs these checks (ADR 0217)."""

    def setUp(self):
        sys.path.insert(0, str(ROOT / 'project-plan'))
        self.addCleanup(sys.path.remove, str(ROOT / 'project-plan'))
        self.plan = helper('project-plan', 'plan.py')
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.plan.create(self.folder, 'launch', 'Website launch', '2026-11-07')  # A Saturday: the plan starts Monday.
        for text, days, after, people in (('Design the pages', 5, (), ['dana']), ('Write the copy', 3, (), ['lee']),
                                          ('Build the site', 4, ('T1', 'T2'), ['dana', 'sam'])):
            self.plan.add(self.folder, 'launch', text, days, after=after, people=people)
        self.plan.add(self.folder, 'launch', 'Launch', milestone=True, after=['T3'])
        self.plan.edit(self.folder, 'launch', 'T3', due='2026-11-18')

    def check_working_days_slack_and_critical_path(self):
        facts = self.plan.schedule(self.plan.plan_of(self.folder, 'launch'), datetime.date(2026, 11, 12))
        dates = {task['id']: (task['start_date'], task['finish_date'], task['slack'], task['late']) for task in facts['tasks']}
        self.assertEqual(dates, {'T1': ('2026-11-09', '2026-11-13', 0, False), 'T2': ('2026-11-09', '2026-11-11', 2, False),
                                 'T3': ('2026-11-16', '2026-11-19', 0, True), 'M1': ('2026-11-19', '2026-11-19', 0, False)})
        self.assertEqual((facts['start'], facts['finish'], facts['working_days'], facts['critical_path']),
                         ('2026-11-09', '2026-11-19', 9, ['T1', 'T3', 'M1']))
        self.assertEqual([task['days_late'] for task in facts['tasks'] if task['id'] == 'T3'], [1])
        # An email holds the same facts as text, and as inline-styled HTML.
        sent = self.plan.mail(self.folder, 'launch', datetime.date(2026, 11, 12))
        self.assertIn('Critical path: T1, T3, M1.', sent['text'])
        self.assertIn('T3 Build the site: 2026-11-16 to 2026-11-19 (dana, sam) LATE', sent['text'])
        self.assertEqual(sent['html'].count('background:#dc2626'), 5 + 4)  # The critical days of T1 and T3.
        # A start constraint and a canceled task move the schedule; the slack moves to the other branch.
        self.plan.edit(self.folder, 'launch', 'T2', start='2026-11-12')
        self.plan.edit(self.folder, 'launch', 'T1', status='canceled')
        facts = self.plan.schedule(self.plan.plan_of(self.folder, 'launch'), datetime.date(2026, 11, 12))
        self.assertEqual(facts['critical_path'], ['T2', 'T3', 'M1'])
        self.assertEqual(facts['finish'], '2026-11-20')
        # Phases are ## headings: a new task goes under its heading, and a loose task stays above the first one.
        self.plan.add(self.folder, 'launch', 'Test on phones', 2, after=['T3'], phase='Release')
        self.plan.add(self.folder, 'launch', 'Kickoff', 1)
        self.plan.add(self.folder, 'launch', 'Press release', 1, phase='Release', people=['lee'])
        lines = (self.folder / 'launch.md').read_text().split('\n')
        self.assertEqual(lines[lines.index('## Release') + 2:lines.index('## Release') + 4],
                         ['- [ ] T4 Test on phones days:2 after:T3', '- [ ] T6 Press release days:1 @lee'])
        self.assertLess(lines.index('- [ ] T5 Kickoff days:1'), lines.index('## Release'))
        facts = self.plan.schedule(self.plan.plan_of(self.folder, 'launch'), datetime.date(2026, 11, 12))
        self.assertEqual([(phase['name'], phase['tasks'], phase['start'], phase['finish'], phase['critical'])
                          for phase in facts['phases']],
                         [(None, ['T1', 'T2', 'T3', 'M1', 'T5'], '2026-11-09', '2026-11-20', True),
                          ('Release', ['T4', 'T6'], '2026-11-09', '2026-11-24', True)])
        # A baseline keeps each task's dates on its line; a later change shows as slip in working days.
        self.assertEqual(self.plan.baseline(self.folder, 'launch'), {'plan': 'launch', 'tasks': 6,
                                                                     'baseline': {'finish': '2026-11-24', 'slip': 0}})
        self.assertIn('T3 Build the site days:4 due:2026-11-18 after:T1,T2 base:2026-11-17/2026-11-20 @dana @sam',
                      (self.folder / 'launch.md').read_text())
        self.plan.edit(self.folder, 'launch', 'T3', days=6)
        facts = self.plan.schedule(self.plan.plan_of(self.folder, 'launch'), datetime.date(2026, 11, 12))
        self.assertEqual((facts['baseline'], {task['id']: task['slip'] for task in facts['tasks']}['T3']),
                         ({'finish': '2026-11-24', 'slip': 2}, 2))
        self.assertEqual(self.plan.baseline(self.folder, 'launch', clear=True)['baseline'], None)

    def check_changes_are_checked_and_a_refusal_changes_nothing(self):
        path = self.folder / 'launch.md'
        before = path.read_text()
        refusals = (lambda: self.plan.link(self.folder, 'launch', 'T1', 'M1'),
                    lambda: self.plan.link(self.folder, 'launch', 'T1', 'T9'),
                    lambda: self.plan.add(self.folder, 'launch', 'No length'),
                    lambda: self.plan.add(self.folder, 'launch', 'Sneaky due:2026-12-01', 2),
                    lambda: self.plan.edit(self.folder, 'launch', 'T1', progress=120),
                    lambda: self.plan.edit(self.folder, 'launch', 'T1', due='2026-02-30'),
                    lambda: self.plan.edit(self.folder, 'launch', 'M1', days=3),
                    lambda: self.plan.edit(self.folder, 'launch', 'T1', people=['Dana Smith']),
                    lambda: self.plan.add(self.folder, 'launch', 'Sneaky base:2026-11-01/2026-11-02', 2),
                    lambda: self.plan.edit(self.folder, 'launch', 'T1', add_notes=['A line'] * 21),
                    lambda: self.plan.create(self.folder, '../escape', 'Out', '2026-11-09'))
        for refused in refusals:
            with self.assertRaises(ValueError):
                refused()
        self.assertEqual(path.read_text(), before)
        (self.folder / 'plan.py').write_text('')
        with self.assertRaisesRegex(ValueError, 'every agent'):
            self.plan.summary(self.folder)
        (self.folder / 'plan.py').unlink()
        task = self.plan.find(self.plan.plan_of(self.folder, 'launch'), 'T1')
        self.plan.edit(self.folder, 'launch', 'T1', expected=task['digest'], progress=40)
        with self.assertRaises(LookupError):
            self.plan.edit(self.folder, 'launch', 'T1', expected=task['digest'], progress=60)
        # Indented lines under a task are its notes; a note changes the digest that the app sends back.
        task = self.plan.find(self.plan.plan_of(self.folder, 'launch'), 'T1')
        self.plan.edit(self.folder, 'launch', 'T1', add_notes=['Ask legal  about the logo'])
        self.assertEqual(self.plan.find(self.plan.plan_of(self.folder, 'launch'), 'T1')['notes'], ['Ask legal about the logo'])
        with self.assertRaises(LookupError):
            self.plan.edit(self.folder, 'launch', 'T1', expected=task['digest'], progress=50)
        self.plan.edit(self.folder, 'launch', 'T1', status='done', today='2026-11-13')
        self.assertIn('- [x] T1 Design the pages days:5 done:2026-11-13 @dana\n  Ask legal about the logo\n', path.read_text())
        self.plan.edit(self.folder, 'launch', 'T1', notes=[])
        self.assertEqual(path.read_text().split('\n')[:3], ['# Website launch', 'start:2026-11-07', ''])
        with path.open('a') as handle:
            handle.write('- [ ] T7 Loose line due Friday\n')
        self.assertEqual([item['problem'] for item in self.plan.check(self.folder)['problems']],
                         ['A task needs days:N, from 1 to 1000.'])

    def check_summary_gives_progress_and_work_for_each_person(self):
        # On the weekend before the plan starts, no working day has passed, so nothing is behind.
        self.assertEqual(self.plan.summary(self.folder, '2026-11-07')['plans'][0]['behind'], [])
        self.plan.edit(self.folder, 'launch', 'T1', progress=20)
        self.plan.edit(self.folder, 'launch', 'T2', status='done', today='2026-11-11')
        facts = self.plan.summary(self.folder, '2026-11-12')
        launch = facts['plans'][0]
        self.assertEqual(launch['percent_done'], round((5 * 20 + 3 * 100) / 12))
        self.assertEqual([task['id'] for task in launch['behind']], ['T1'])
        self.assertEqual([task['id'] for task in launch['late']], ['T3'])
        self.assertEqual(launch['counts'], {'open': 2, 'in_progress': 1, 'done': 1, 'canceled': 0})
        self.assertEqual({name: {key: [task['id'] for task in value] for key, value in entry.items()}
                          for name, entry in facts['people'].items()},
                         {'dana': {'now': ['T1'], 'next': ['T3'], 'late': ['T1', 'T3']},
                          'sam': {'now': [], 'next': ['T3'], 'late': ['T3']}})
        # The working days of each person's open tasks in each week, from every plan.
        load = facts['workload']
        self.assertEqual((load['weeks'], {name: [cell['days'] for cell in cells] for name, cells in load['people'].items()},
                          load['over'], load['people']['sam'][1]['tasks']),
                         (['2026-11-09', '2026-11-16'], {'dana': [5, 4], 'sam': [0, 4]}, {}, ['launch T3']))

    def check_app_is_owner_only_and_saves_through_the_helper(self):
        app = helper('project-plan', 'plan_app.py')
        shown = app.state(self.folder, '2026-11-12')
        task = next(item for item in shown['plans'][0]['tasks'] if item['id'] == 'T2')
        app.change(self.folder, {'plan': 'launch', 'task': 'T2', 'digest': task['digest'], 'progress': 50})
        with self.assertRaises(LookupError):
            app.change(self.folder, {'plan': 'launch', 'task': 'T2', 'digest': task['digest'], 'status': 'done'})
        for bad in ({'plan': 'launch', 'task': 'T2', 'progress': 5, 'due': 'none'}, {'plan': 'launch', 'extra': 1},
                    {'plan': 'launch', 'task': 'T2', 'people': 'dana'}, {'plan': 'launch', 'task': 'T2', 'notes': 'one'}):
            with self.assertRaises(ValueError):
                app.change(self.folder, bad)
        app.add(self.folder, {'plan': 'launch', 'text': 'Book the venue', 'days': 2, 'after': ['T2'], 'person': ['lee'],
                              'phase': 'Events'})
        self.assertIn('## Events\n\n- [ ] T4 Book the venue days:2 after:T2 @lee', (self.folder / 'launch.md').read_text())
        self.assertIn('- [~] T2 Write the copy days:3 progress:50 @lee', (self.folder / 'launch.md').read_text())
        app.change(self.folder, {'plan': 'launch', 'task': 'T2', 'notes': ['Call the printer', '']})
        self.assertIn('progress:50 @lee\n  Call the printer\n', (self.folder / 'launch.md').read_text())
        # A line drawn from one bar to another makes that task wait for the first; a loop is refused.
        app.change(self.folder, {'plan': 'launch', 'task': 'T4', 'link': 'T1'})
        self.assertIn('T4 Book the venue days:2 after:T2,T1 @lee', (self.folder / 'launch.md').read_text())
        with self.assertRaisesRegex(ValueError, 'loop'):
            app.change(self.folder, {'plan': 'launch', 'task': 'T1', 'link': 'T4'})
        app.change(self.folder, {'plan': 'launch', 'task': 'T4', 'unlink': 'T1'})
        self.assertIn('T4 Book the venue days:2 after:T2 @lee', (self.folder / 'launch.md').read_text())
        service = app.server(0, self.folder)
        threading.Thread(target=service.serve_forever, daemon=True).start()
        self.addCleanup(service.server_close)
        self.addCleanup(service.shutdown)
        base = f'http://127.0.0.1:{service.server_address[1]}'
        with self.assertRaises(HTTPError) as refused:
            urlopen(base + '/api/state', timeout=5)
        self.assertEqual(refused.exception.code, 403)
        with urlopen(Request(base + '/api/state', headers={'X-Dezk-App-Owner': '1'}), timeout=5) as answer:
            self.assertEqual(json.load(answer)['plans'][0]['critical_path'], ['T1', 'T3', 'M1'])
        # A visitor shared to view sees the plan and cannot change it; one shared to edit can.
        with urlopen(Request(base + '/api/state', headers={'X-Dezk-App-Access': 'view'}), timeout=5) as answer:
            self.assertEqual(json.load(answer)['edit'], False)
        with self.assertRaises(HTTPError) as viewer:
            urlopen(Request(base + '/api/add', method='POST', data=b'{}', headers={
                'X-Dezk-App-Access': 'view', 'X-Plan-Request': '1', 'Content-Type': 'application/json'}), timeout=5)
        self.assertEqual(viewer.exception.code, 403)
        edited = Request(base + '/api/add', method='POST', headers={'X-Dezk-App-Access': 'edit', 'X-Plan-Request': '1',
                         'Content-Type': 'application/json'}, data=json.dumps({'plan': 'launch', 'text': 'Thank the team', 'days': 1}).encode())
        with urlopen(edited, timeout=5) as answer:
            self.assertEqual(json.load(answer), {'saved': True})
        self.assertIn('Thank the team', (self.folder / 'launch.md').read_text())
        # A complete new helper copy restarts the running app; a broken copy does not.
        watched = self.folder / 'watched.py'
        watched.write_text('value = 1\n')
        with patch('os.execv') as restart:
            stop = app.reload_when_replaced([watched], interval=0.05)
            self.addCleanup(stop.set)
            watched.write_text('value = (\n')
            time.sleep(0.4)
            self.assertFalse(restart.called)
            watched.write_text('value = 22\n')
            for _ in range(80):
                if restart.called:
                    break
                time.sleep(0.05)
            stop.set()
        self.assertEqual(restart.call_count, 1)
        self.assertEqual(restart.call_args.args[0], sys.executable)
        posted = Request(base + '/api/change', method='POST', headers={'X-Dezk-App-Owner': '1', 'Content-Type': 'application/json'},
                         data=json.dumps({'plan': 'launch', 'task': 'T1', 'progress': 10}).encode())
        with self.assertRaises(HTTPError) as missing:
            urlopen(posted, timeout=5)
        self.assertEqual(missing.exception.code, 404)
        # Delete removes a task and its notes; a task that waited for it waits for what it waited for.
        self.plan.edit(self.folder, 'launch', 'T3', add_notes=['Ask the host'])
        task = next(item for item in app.state(self.folder)['plans'][0]['tasks'] if item['id'] == 'T3')
        for bad, error in (({'delete': 'yes'}, ValueError), ({'delete': True, 'digest': 'stale'}, LookupError)):
            with self.assertRaises(error):
                app.change(self.folder, {'plan': 'launch', 'task': 'T3', **bad})
        self.assertEqual(app.change(self.folder, {'plan': 'launch', 'task': 'T3', 'digest': task['digest'], 'delete': True}),
                         {'plan': 'launch', 'deleted': 'T3', 'now_wait_for': {'M1': ['T1', 'T2']}})
        text = (self.folder / 'launch.md').read_text()
        self.assertNotIn('T3 ', text)
        self.assertNotIn('Ask the host', text)
        self.assertIn('M1 Launch milestone after:T1,T2', text)
