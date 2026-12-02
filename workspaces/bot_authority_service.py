"""The effect service process of a consumer over node dispatch.

Peer identities separate the source publisher from the host coordinator.
Binding and grant checks are application guards, not guest isolation evidence.
An internal change retired the old per-consumer dispatch authority.
"""
from contextlib import ExitStack
import json

from .firecracker import ProviderDenied


def service_process(config, uid, gid, initialize=False):
    import os
    import resource
    from .service_rpc import ServiceStop
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    os.setgroups([gid])
    os.setgid(gid)
    os.setuid(uid)
    # First, before the stores open; it only records.
    with ServiceStop() as stop:
        serve_consumer(stop, config, gid, initialize)


def role_classes(role):
    """The consumer class and the effect service class of a consumer ``role``: the classes of this module's content
    role, or those that an extension gives for a further role (the member ``roles`` of
    ``workspaces.conversation_service.request_part``). The open edition has only the content role, so the
    configuration of any other role refuses (docs/editions.md). This is an application guard."""
    from .bot_effects import BotEffectsService
    from .node_bot_runtime import NodeEffectConsumer
    if role == 'content':
        return NodeEffectConsumer, BotEffectsService
    from .conversation_service import request_part
    part = request_part()
    further = None if part is None or type(role) is not str else part.roles.get(role)
    if further is None:
        raise ProviderDenied('Unsupported agent effects role.')
    return further()


def serve_consumer(stop, config, gid, initialize):
    """Serve the consumer of ``config`` until ``stop``: its socket, stores and checks."""
    import fcntl
    from .service_rpc import serve
    # Each resource closes in the ExitStack (last opened, first closed),
    # each close on its own, also when a failure ends the startup.
    with ExitStack() as closing:
        if config.get('role') == 'content':
            # ADR 0279: a free-threaded build whose GIL came back on is slower, not unsafe.
            import sys
            print(f"content interpreter {sys.version.split()[0]} gil={getattr(sys, '_is_gil_enabled', lambda: True)()}",
                  file=sys.stderr, flush=True)
        if 'node_dispatch' not in config:
            # The old per-consumer dispatch authority is retired.
            raise ProviderDenied('Node effect authority requires shared dispatch.')
        lock = open(config['socket'] + '.lock', 'a')
        closing.callback(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        consumer_class, effects_class = role_classes(config.get('role'))
        from .node_bot_runtime import configured_effect_authority
        core = configured_effect_authority(config, consumer_class)
        consumer = core.consumer
        closing.callback(consumer.close)
        if config.get('effects') is not None:
            delivery = config['effects'].get('delivery')
            delivery_broker = None
            if delivery is not None:
                from .content_delivery import configured_content_delivery_broker
                delivery_broker = configured_content_delivery_broker(delivery,
                    content_database=config['effects'].get('content_database'))
                closing.callback(delivery_broker.close)
            # docs/editions.md (amendment of 2026-11-26): the node groups of an extension give the activity journal of the
            # effects that their configuration selects; the open edition has none and refuses a configuration that
            # names one (fail closed). A tree with extensions refuses without its node groups (``provided``).
            from .extensions import provided
            groups = provided('node_groups')
            if groups is None and config['effects'].get('fleet_activity') is not None:
                raise ProviderDenied('An effect activity journal is not offered in this edition.')
            activity = None if groups is None else closing.enter_context(groups.effects_activity(config['effects']))
            core = effects_class(core, config['effects'], initialize=initialize,
                                 delivery_broker=delivery_broker,activity_journal=activity)
            closing.callback(core.content.close)
        activity = getattr(core, 'activity_journal', None)
        if activity is not None:
            closing.callback(activity.close)
        turn_observer = getattr(getattr(core, 'content', None), 'turn_observer', None)
        if turn_observer is not None and not stop.requested:
            turn_observer.start()
            closing.callback(turn_observer.close)
        # ADR 0229 amendment of 2026-11-03: this entry point serves the content role on each install.
        content = getattr(core, 'content', None)
        if content is not None:
            from .conversation_packing import start_sweep
            start_sweep(content, closing, stop)
        # The store closes before the relay's 5 s join on every path, so a
        # parent's kill after its own timeout cannot come before this close.
        # A second close of the store does nothing.
        closing.callback(consumer.close)
        # The content role answers on a bounded pool (ADR 0056): its stores lock
        # their connections. Custody and dispatch stay one caller at a time.
        threads = config['effects'].get('threads', 8) if config.get('effects') is not None and config['role'] == 'content' else None
        stop.run(lambda: serve(config['socket'], core, gid, threads=threads), poll_interval=.1)


if __name__ == '__main__':
    import argparse
    from pathlib import Path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--uid', type=int, required=True)
    parser.add_argument('--gid', type=int, required=True)
    parser.add_argument('--initialize', action='store_true')
    args = parser.parse_args()
    service_process(json.loads(args.config.read_text()), args.uid, args.gid, args.initialize)
