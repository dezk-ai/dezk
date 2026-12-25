"""A public notes starter. No authentication: every visitor may read and edit notes."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3

# Any visitor may write, so the store has a fixed cap: at most this many notes of 500
# characters each. A write past it is refused until a note is deleted.
NOTE_LIMIT = 1000

PAGE = '''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Notes</title>
<style>:root{color-scheme:light dark;--line:#cbd5e1;--muted:#64748b}@media(prefers-color-scheme:dark){:root{--line:#334155;--muted:#94a3b8}}body{font:14px/1.5 system-ui,sans-serif;max-width:44rem;margin:2.5rem auto;padding:0 1rem}h1{font-size:1.375rem;margin:0 0 .35rem}.note-lead{color:var(--muted);margin:0 0 1rem}#form{display:flex;flex-wrap:wrap;gap:8px;align-items:flex-end;margin:0 0 1rem}#form label{display:grid;gap:4px;font-size:.8125rem;color:var(--muted);flex:1 1 16rem}button,input{font:inherit;min-height:32px;padding:4px 10px;border:1px solid var(--line);border-radius:6px;background:transparent;color:inherit}button{cursor:pointer}ul{list-style:none;padding:0;margin:0;border-top:1px solid var(--line)}li{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:.6rem 0;border-bottom:1px solid var(--line)}#status{min-height:1.25rem;font-size:.8125rem;color:var(--muted)}</style>
<h1>Notes</h1><p class="note-lead">Anyone with this app's link can read and edit these notes (limit 1,000).</p>
<form id="form"><label>New note <input id="text" required maxlength="500"></label><button>Save note</button></form>
<p id="status" role="status"></p><ul id="items"></ul>
<script>
const status=document.querySelector('#status');
async function request(path,options){const r=await fetch('./api/'+path,options);if(!r.ok)throw new Error('Request failed ('+r.status+')');return r.json();}
async function load(){const rows=await request('items');const list=document.querySelector('#items');list.replaceChildren();for(const row of rows){const li=document.createElement('li');const text=document.createElement('span');text.textContent=row.text+' ';const button=document.createElement('button');button.textContent='Delete';button.onclick=async()=>{try{await request('items/'+row.id,{method:'DELETE'});await load();status.textContent='Deleted';}catch(e){status.textContent=e.message;}};li.append(text,button);list.append(li);}}
document.querySelector('#form').onsubmit=async e=>{e.preventDefault();try{await request('items',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:document.querySelector('#text').value})});document.querySelector('#text').value='';await load();status.textContent='Saved';}catch(e){status.textContent=e.message;}};
load().catch(e=>status.textContent=e.message);
</script></html>'''


def server(port, database, limit=NOTE_LIMIT):
    database = Path(database).resolve()
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, text TEXT NOT NULL)')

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

        def do_GET(self):
            if self.path == '/':
                return self.reply(200, PAGE, html=True)
            if self.path == '/api/items':
                with sqlite3.connect(database) as db:
                    rows = [{'id': row[0], 'text': row[1]} for row in db.execute('SELECT id,text FROM items ORDER BY id')]
                return self.reply(200, rows)
            self.reply(404, {'error': 'not-found'})

        def do_POST(self):
            if self.path != '/api/items':
                return self.reply(404, {'error': 'not-found'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 1 <= length <= 8192:
                    return self.reply(413, {'error': 'body-limit'})
                value = json.loads(self.rfile.read(length))
                if type(value) is not dict or set(value) != {'text'} or type(value['text']) is not str or not 1 <= len(value['text'].strip()) <= 500:
                    raise ValueError()
            except (ValueError, UnicodeError):
                return self.reply(400, {'error': 'invalid-note'})
            with sqlite3.connect(database) as db:
                # One statement, so concurrent writers cannot pass the cap together.
                row = db.execute('INSERT INTO items(text) SELECT ? WHERE (SELECT count(*) FROM items) < ?',
                                 (value['text'], limit))
            if not row.rowcount:
                return self.reply(507, {'error': 'storage-full'})
            self.reply(201, {'id': row.lastrowid, 'text': value['text']})

        def do_DELETE(self):
            part = self.path.removeprefix('/api/items/')
            if not self.path.startswith('/api/items/') or not part.isascii() or not part.isdigit():
                return self.reply(404, {'error': 'not-found'})
            with sqlite3.connect(database) as db:
                row = db.execute('DELETE FROM items WHERE id=?', (part,))
            self.reply(200 if row.rowcount else 404, {'deleted': bool(row.rowcount)})

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8080)
    parser.add_argument('--database', default='notes.sqlite3')
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error('choose a port from 1024 through 65535')
    server(args.port, args.database).serve_forever()
