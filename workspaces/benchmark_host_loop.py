"""Benchmark the host turn loop with a scripted model. No model is called.

Run one step with:
  BENCH_TURNS=200 BENCH_CONCURRENCY=50 BENCH_MODEL_SECONDS=2 \
    python manage.py test workspaces.benchmark_host_loop --noinput
It uses the real broker and ledger on PostgreSQL and a transport that waits and
returns canned text. A guest, a computer and the content service are not part of this run.
"""
import asyncio
from copy import deepcopy
import hashlib
import json
import os
import resource
import time
from unittest import IsolatedAsyncioTestCase
from uuid import uuid4

from .conversations import ConversationStore
from testing.model_broker_v2_fixture import ModelBrokerV2Fixture, completed, text_event
from testing.policy_fixture_records import fixture_policy_store


class ScriptedProvider:
    """A provider that takes `seconds`, then returns one canned answer."""

    def __init__(self, seconds):
        self.seconds = seconds

    async def events(self, payload, credential):
        await asyncio.sleep(self.seconds)
        for event in completed(text_event('Scripted answer.')):
            yield event


class HostLoopBenchmark(ModelBrokerV2Fixture, IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.policy_store.close()
        self.policy_store = fixture_policy_store(capacity=1_000_000)
        self.addCleanup(self.policy_store.close)

    async def turn(self, provider, gate, latencies):
        async with gate:
            started = time.perf_counter()
            grant = {**self.grant, **{name: str(uuid4()) for name in ('run', 'conversation', 'message')}}
            records = []

            def context(_grant):
                return {'base_cursor': 1, 'generation': grant['generation'], 'prefix': deepcopy(self.prefix),
                        'records': deepcopy(records), 'transcript_start': 0, 'transcript_end': len(records),
                        'next_sequence': len(records), 'guest_hub_skills': True}

            def append(_grant, round_number, sequence, origin, record):
                wrapper = ConversationStore.agent_record(round_number, origin, record)
                records.append(wrapper)
                digest = hashlib.sha256(ConversationStore.agent_record_bytes(wrapper)).hexdigest()
                return {'schema': 1, 'message': grant['message'], 'generation': grant['generation'],
                        'round': round_number, 'sequence': sequence, 'transcript_end': sequence + 1,
                        'origin': origin, 'record_digest': digest}

            # Each worker opens its own ledger for one run, as a real turn does.
            ledger = self.model_ledger()
            self.addCleanup(ledger.close)
            broker = self.broker(provider, ledger=ledger, authorize=lambda channel: deepcopy(grant),
                                 agent_context=context, agent_append=append)
            broker.turn('trusted')
            terminal = await broker.respond_v2('trusted', self.request(), deliver=self.deliver)
            if terminal['outcome'] != 'completed':
                raise AssertionError((len(latencies), terminal['outcome'], broker.last_diagnostic))
            latencies.append(time.perf_counter() - started)

    async def test_step(self):
        turns = int(os.environ.get('BENCH_TURNS', '50'))
        concurrency = int(os.environ.get('BENCH_CONCURRENCY', '1'))
        seconds = float(os.environ.get('BENCH_MODEL_SECONDS', '0'))
        provider, gate, latencies = ScriptedProvider(seconds), asyncio.Semaphore(concurrency), []
        # Stage 2: the seconds from the process spawn to a ready turn, when the runner names the spawn time.
        spawned = os.environ.get('BENCH_SPAWNED')
        startup = round(time.time() - float(spawned), 2) if spawned else None
        # Parallel runs wait for one start time, so their load overlaps.
        await asyncio.sleep(max(0, float(os.environ.get('BENCH_START', '0')) - time.time()))
        started, cpu = time.perf_counter(), time.process_time()
        results = await asyncio.gather(*(self.turn(provider, gate, latencies) for _ in range(turns)),
                                       return_exceptions=True)
        failures = [item for item in results if item is not None]
        if failures:
            raise failures[0]
        wall, cpu = time.perf_counter() - started, time.process_time() - cpu
        latencies.sort()
        print(json.dumps({
            'turns': turns, 'concurrency': concurrency, 'model_seconds': seconds,
            'wall_seconds': round(wall, 2), 'turns_per_second': round(turns / wall, 1),
            'cpu_ms_per_turn': round(1000 * cpu / turns, 1),
            'p50_ms': round(1000 * latencies[len(latencies) // 2]),
            'p95_ms': round(1000 * latencies[int(len(latencies) * .95)]),
            'peak_rss_mb': round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
            'startup_seconds': startup}), flush=True)
