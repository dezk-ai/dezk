#!/usr/bin/python3
"""Untrusted fixed Unix-to-vsock bridge. Host gateway owns all authority."""
import selectors
import socket
import threading
import time
from pathlib import Path

UNIX = '/run/user/1000/desktop.vnc'
deadline = time.monotonic()+15
while not Path(UNIX).is_socket():
    if time.monotonic() >= deadline:
        raise RuntimeError('Desktop server unavailable')
    time.sleep(.05)


def serve(peer):
    # One display client per connection; several may watch at once (the owner's
    # view-only watch beside a probe, or two of the owner's tabs). Each is its own
    # VNC session on the compositor. Transport lifetime follows the host-controlled
    # connection; this untrusted relay cannot issue or extend authority.
    with peer, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as desktop:
        try:
            desktop.settimeout(3)
            desktop.connect(UNIX)
            peer.settimeout(3)
            with selectors.DefaultSelector() as selector:
                selector.register(peer, selectors.EVENT_READ, desktop)
                selector.register(desktop, selectors.EVENT_READ, peer)
                while True:
                    events = selector.select(1)
                    for key, _ in events:
                        block = key.fileobj.recv(65536)
                        if not block:
                            raise ConnectionError('Desktop stream ended')
                        key.data.sendall(block)
        except (OSError, ConnectionError):
            pass


with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as listener:
    listener.bind((socket.VMADDR_CID_ANY, 5900))
    listener.listen(4)
    print('DESKTOP_RELAY_READY', flush=True)
    while True:
        peer, _ = listener.accept()
        threading.Thread(target=serve, args=(peer,), daemon=True).start()
