#!/usr/bin/env python3
"""Run the tool runner behind the host-opened generation-bound vsock connection."""

import contextvars
import socket
import threading
from importlib import import_module

from .bridge import TurnBridge
from .diagnostics import stage
from .protocol import HostProtocolError

PORT = 5254
# ADR 0243 slice 11: the model runs on the host, so nothing in the guest listens for a model request.
# Hermes's configuration still names an endpoint, and this one has no listener.
UNUSED_MODEL_URL = 'http://127.0.0.1:9/v1'


def prepare_agent_imports(base_url):
    """Load static agent code before admission; never create a turn or agent."""
    from .bootstrap import install_upstream_seams, set_lazy_install_gate
    frozen = install_upstream_seams(base_url)
    set_lazy_install_gate(frozen, False)
    # AIAgent defers these static imports until its constructor.
    # Load code only; each admitted turn still creates its own agent and client.
    for name in ('run_agent', 'agent.agent_init', 'agent.agent_runtime_helpers', 'openai'):
        import_module(name)


# Longer than any host turn; the host ends a turn at its own deadline.
TURN_IDLE_SECONDS = 1800


def serve_tool_runner(bridge, tools_factory=None):
    """ADR 0243: a host-driven turn."""
    from .tool_runner import HermesTools, ToolRunner
    make = tools_factory or (lambda: HermesTools(UNUSED_MODEL_URL, bridge))
    with stage('tool-runner'):
        ToolRunner(bridge, make()).serve()


def serve_connection(connection, tools_factory=None):
    with stage('admission'):
        connection.settimeout(300)
        bridge = TurnBridge(connection)
    # The host may run model rounds and its own tools for minutes between two guest calls, and it
    # ends the turn itself at the turn deadline. The guest waits for it as long as a turn can last.
    connection.settimeout(TURN_IDLE_SECONDS)
    # ADR 0243 slice 11: the host loop is the only turn path, so another turn fails closed.
    if bridge.turn.get('driver') != 'host':
        raise HostProtocolError('This turn does not name the host loop.')
    return serve_tool_runner(bridge, tools_factory)


def serve_turn(connection):
    with connection:
        try:
            serve_connection(connection)
            print("HERMES_GUEST_TURN_ENDED", flush=True)
        except Exception:
            # Detailed stage evidence is closed metadata from serve_connection.
            print("HERMES_GUEST_TURN_FAILED", flush=True)


def main(prepare_imports=prepare_agent_imports):
    prepare_imports(UNUSED_MODEL_URL)
    with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as listener:
        listener.bind((socket.VMADDR_CID_ANY, PORT))
        listener.listen(16)
        print("HERMES_GUEST_READY", flush=True)
        while True:
            connection, _ = listener.accept()
            # ADR 0300: each turn's connection has its own thread, so turns of different agents run at once.
            # A thread starts with an empty context, so no turn's scope leaks into another.
            threading.Thread(target=serve_turn, args=(connection,), daemon=True,
                             context=contextvars.Context()).start()


if __name__ == "__main__":
    main()
