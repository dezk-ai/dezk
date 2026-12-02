#!/usr/bin/env python3
"""Synthetic endpoints confined to one fixture network namespace.

The site serves plain HTTP. A qualifier can start its own script that calls main() with other server classes.
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))  # The reader dezk_env, source first
from control_plane import dezk_env  # noqa: E402
import http.server
import json
import select
import socket
import struct
import threading
import time
from pathlib import Path
import sys

LOG = None


class Site(http.server.BaseHTTPRequestHandler):
    """The default page of the site and its synthetic sign-in; a qualifier's server class can give its own handler."""

    def log_message(self, *args):
        pass

    def record(self):
        """Log one GET line: the site, the path, the port and whether the synthetic sign-in cookie is set."""
        with LOG.open('a') as out:
            out.write(json.dumps({'site': self.server.server_address[0], 'path': self.path, 'method': 'GET',
                                  'port': self.server.server_address[1],
                                  'logged_in': 'demo_login=approved' in self.headers.get('Cookie', ''),
                                  'time': time.monotonic()})+'\n')

    def do_GET(self):
        self.record()
        self.default_page()

    def default_page(self):
        logged = 'demo_login=approved' in self.headers.get('Cookie', '')
        body = ('<!doctype html><html><body style="font:24px sans-serif;background:#eff6ff;padding:24px">'
                '<h1>Workspace browser test page</h1>' +
                ('<p>Logged in: synthetic user</p>' if logged else
                 '<p>Not logged in</p><form method="POST" action="/login">'
                 '<input style="position:absolute;left:40px;top:200px;width:300px;height:40px" name="name">'
                 '<button style="position:absolute;left:40px;top:270px;width:160px;height:40px">Sign in</button></form>') +
                '<p style="position:absolute;left:40px;top:340px">Controlled fixture. No customer data.</p></body></html>').encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get('Content-Length', '0'))
        if self.path != '/login' or length > 1024:
            self.send_error(400); return
        self.rfile.read(length)  # Never log typed values.
        self.send_response(303)
        self.send_header('Set-Cookie', 'demo_login=approved; Max-Age=86400; HttpOnly; SameSite=Strict; Path=/')
        self.send_header('Location', '/')
        self.end_headers()


def dns_response(data):
    """Answer only the fixture names while preserving the received question."""
    offset, labels = 12, []
    while data[offset]:
        size = data[offset]; offset += 1
        labels.append(data[offset:offset+size].decode('ascii')); offset += size
    offset += 1
    kind = struct.unpack('!H', data[offset:offset+2])[0]
    name = '.'.join(labels).lower()
    address = {'allowed.test': '10.77.0.10', 'denied.test': '10.77.0.11'}.get(name)
    answer = (b'\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x01\x00\x04' + socket.inet_aton(address)) if address and kind == 1 else b''
    return data[:2]+struct.pack('!5H',0x8180,1, bool(answer),0,0)+data[12:offset+4]+answer


def dns(address):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        # A live alternate receiver makes guest DNS denial attributable to the
        # packet policy, rather than an absent service.
        # Bind the exact receiver so replies retain its admitted source address.
        sock.bind((address, 53))
        while True:
            data, peer = sock.recvfrom(512)
            try:
                sock.sendto(dns_response(data), peer)
            except (ValueError, IndexError, UnicodeError, struct.error):
                pass


class FixtureServer(http.server.ThreadingHTTPServer):
    """The plain HTTP listener of the site; a qualifier can give main() another server class."""


class IPv6Site(FixtureServer):
    address_family = socket.AF_INET6


def main(logfile, *, primary_dns=True, server_class=None, ipv6_class=None):
    global LOG
    LOG = Path(logfile)
    server_class, ipv6_class = server_class or FixtureServer, ipv6_class or IPv6Site
    for address, port in (('10.77.0.10', 8080), ('10.77.0.11', 8080), ('10.77.0.10', 80)):
        server = server_class((address, port), Site)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    server = ipv6_class(('fd77::10', 8080), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=dns, args=('10.77.0.11',), daemon=True).start()
    if primary_dns:
        dns('10.77.0.53')
    else:
        while True:
            time.sleep(3600)


if __name__ == '__main__':
    dezk_env.migrate()
    if len(sys.argv) not in (2, 3) or (len(sys.argv) == 3 and sys.argv[2] != '--no-primary-dns'):
        raise SystemExit(2)
    main(sys.argv[1], primary_dns=len(sys.argv) == 2)
