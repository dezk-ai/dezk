#!/usr/bin/env python3
"""agent-todo app: a live page with check marks over one member's to-do lists.

    python3 todo_app.py --port 8090 --folder <lists folder>

Only the member who published the app can read or change the lists. The platform edge sets
the owner header for that member on a members-only app and removes it from clients, so a
colleague or a public link gets no access.
It stores nothing of its own: the markdown files stay the source of truth, and each
change goes through todo.py, under the lock that the agent also uses.
The standard library only. Item text is data, and the page shows it as text; only a page address
that the extension of todo.py names is a link, and without an extension nothing is.
"""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import todo

OWNER = 'X-Dezk-App-Owner'
# ADR 0138 amendment: `view` or `edit` for a visitor who is not the owner.
ACCESS = 'X-Dezk-App-Access'
BODY_LIMIT = 8192

# The board page is its own file beside this one, read once when the app starts.
PAGE_FILE = Path(__file__).resolve().parent / 'todo_page.html'
PAGE = PAGE_FILE.read_text(encoding='utf-8')
PAGE_DIGEST = hashlib.sha256(PAGE.encode()).hexdigest()[:16]
ADD_STATUSES = ('open', 'in_progress', 'suggested')
# The page addresses that the board shows as links, from the extension of todo.py when it has one.
LINKS = todo.EXTENSION.LINKS if todo.EXTENSION is not None else ''


def state(folder, today=None):
    """Exact facts, and each item with the line and digest that a change must name."""
    today = today or todo.local_today(folder)  # The member's date, not the computer's
    seen = version(folder)
    lists = todo.lists_of(folder)
    for entry in lists:
        for item in entry['items']:
            planned = item['next_follow_up']
            item['next_due'] = item['status'] in todo.ACTIVE and bool(planned) and planned['date'] <= today
            item['overdue'] = item['status'] in todo.ACTIVE and bool(item['due']) and item['due'] < today
    return {'today': today, 'version': seen, 'page': PAGE_DIGEST, 'links': LINKS, 'lists': lists,
            'unreadable': [{'list': entry['name'], **line} for entry in lists for line in entry['unreadable']]}


def version(folder):
    """A digest of each list file's time and size and of the page, from stats alone, so that the
    page can ask often whether anything changed. It is taken before a read, so a change during the read
    shows at the next poll."""
    stamp = hashlib.sha256((PAGE_DIGEST + LINKS).encode())
    for path in todo.list_paths(folder):
        facts = path.stat()
        stamp.update(f'{path}\0{facts.st_mtime_ns}\0{facts.st_size}\n'.encode())
    return stamp.hexdigest()[:16]


def change(folder, value, today=None):
    """One change from the page. A refusal raises ValueError or LookupError and changes nothing."""
    if type(value) is not dict or not set(value) <= {'list', 'line', 'digest', 'status', 'due', 'follow_up', 'delete'}:
        raise ValueError('The change is not valid.')
    if 'delete' in value:
        if value['delete'] is not True or set(value) != {'list', 'line', 'digest', 'delete'}:
            raise ValueError('The change is not valid.')
        return todo.remove(folder, value.get('list'), value.get('line'), value.get('digest'))
    status, due, note = value.get('status'), value.get('due'), value.get('follow_up')
    if sum(item is not None for item in (status, due, note)) != 1 or (status is not None and type(status) is not str):
        raise ValueError('Make one change at a time.')
    todo.edit(folder, value.get('list'), value.get('line'), value.get('digest'), status=status, due=due, note=note,
              today=today)


def add(folder, value, today=None):
    if type(value) is not dict or not set(value) <= {'text', 'due', 'status', 'list'}:
        raise ValueError('The task is not valid.')
    status = value.get('status', 'open')
    if status not in ADD_STATUSES:
        raise ValueError('A new task is open, in progress or suggested.')
    todo.add(folder, value.get('text'), value.get('list', 'todo'), due=value.get('due'), status=status, today=today)


def server(port, folder):
    folder = Path(folder).resolve()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Do not log request content.

        def reply(self, code, value, html=False):
            data = value.encode() if html else json.dumps(value, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'text/html; charset=utf-8' if html else 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)

        def level(self):
            return 'edit' if self.headers.get(OWNER) == '1' else self.headers.get(ACCESS)

        def allowed(self, change=False):
            """The owner and an `edit` visitor change the lists; a `view` visitor only reads them."""
            if self.level() == 'edit' or self.level() == 'view' and not change:
                return True
            self.reply(403, {'error': 'You can view these lists, not change them.' if self.level() == 'view'
                             else 'Only the owner of these lists can open this app.'})
            return False

        def do_GET(self):
            if not self.allowed():
                return
            path = urlsplit(self.path).path
            if path == '/':
                return self.reply(200, PAGE, html=True)
            if path == '/api/state':
                try:
                    since = parse_qs(urlsplit(self.path).query).get('since', [''])[0]
                    if since and since == version(folder):
                        return self.reply(200, {'unchanged': True, 'version': since})
                    return self.reply(200, {**state(folder), 'edit': self.level() == 'edit'})
                except (OSError, UnicodeError, ValueError):
                    return self.reply(500, {'error': 'The lists could not be read.'})
            self.reply(404, {'error': 'Not found.'})

        def do_POST(self):
            if not self.allowed(True):
                return
            path = urlsplit(self.path).path
            if path not in ('/api/change', '/api/add') or self.headers.get('X-Todo-Request') != '1':
                return self.reply(404, {'error': 'Not found.'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 1 <= length <= BODY_LIMIT:
                    return self.reply(413, {'error': 'The change is too long.'})
                (change if path == '/api/change' else add)(folder, json.loads(self.rfile.read(length)))
                self.reply(200, {'saved': True})
            except LookupError as error:
                self.reply(409, {'error': str(error)})
            except (ValueError, OSError, UnicodeError) as error:
                self.reply(400, {'error': str(error) if type(error) is ValueError else 'The change was not saved.'})

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def reload_when_replaced(paths, interval=5.0):
    """Restart with the same arguments once an agent replaces these helper files.

    An agent copies a new skill revision's helpers over the old ones, but a running app keeps
    the code it loaded. Restart only when the copies stay unchanged for one more interval and
    compile, so a half-written or broken copy leaves the running app as it is."""
    import os
    import sys
    import threading

    def stamp():
        # The optional extension, todo_extension.py, has no stamp when it is missing; its arrival restarts too.
        return tuple((path.stat().st_mtime_ns, path.stat().st_size) if path.exists() else None for path in paths)

    stop = threading.Event()

    def watch():
        seen = stamp()
        while not stop.wait(interval):
            try:
                now = stamp()
                if now == seen:
                    continue
                if stop.wait(interval) or stamp() != now:
                    continue
                for path in paths:
                    if path.suffix == '.py' and path.exists():
                        compile(path.read_bytes(), str(path), 'exec')
            except (OSError, SyntaxError, ValueError):
                continue
            seen = now
            os.execv(sys.executable, [sys.executable, *sys.argv])

    threading.Thread(target=watch, daemon=True).start()
    return stop


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--folder', required=True)
    # Apps saved by an older version still carry --owner; it has no effect now.
    parser.add_argument('--owner', help=argparse.SUPPRESS)
    arguments = parser.parse_args()
    here = Path(__file__).resolve().parent
    reload_when_replaced([Path(__file__).resolve(), here / 'todo.py', PAGE_FILE, here / 'todo_extension.py'])
    server(arguments.port, arguments.folder).serve_forever()
