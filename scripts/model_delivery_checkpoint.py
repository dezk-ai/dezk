"""Fixture pause in delivery after a fully drained real model response.

Only the controlled worker uses this adapter. It buffers at most the approved
answer limit in memory and never writes answer text into checkpoint metadata.
It does not exercise cancellation of computation still running on the GPU.
"""
import asyncio
from contextlib import aclosing

from workspaces.conversations import ANSWER_LIMIT
from workspaces.firecracker import ProviderDenied, durable_json
from workspaces.async_host_gate import async_gate, gate_value


class DeliveryCheckpoint:
    def __init__(self, transport, gate, root, run):
        self.transport, self.gate, self.root, self.run = transport, gate, root, run
        self.proof = None
        self._gate = async_gate(gate)

    async def events(self, payload, credential):
        chunks, size, terminal = [], 0, None
        async with aclosing(self.transport.events(payload, credential)) as stream:
            async for event in stream:
                if event['type'] == 'response.output_text.delta':
                    text = event['delta']
                    size += len(text.encode())
                    if size > ANSWER_LIMIT:
                        raise ProviderDenied('Delivery fixture answer exceeded its bound.')
                    chunks.append(text)
                elif event['type'] == 'response.completed':
                    terminal = event['response']['usage']
                else:
                    raise ProviderDenied('Delivery fixture requires a completed text answer.')
        # The real transport clears the gate only after terminal framing and
        # EOF. Neither an idle model listing nor this fixture resets the gate.
        if terminal is None or not gate_value(await self._gate.idle(), 'idle'):
            raise ProviderDenied('Delivery fixture lacks provider completion proof.')
        answer = ''.join(chunks)
        if len(answer) < 2:
            raise ProviderDenied('Delivery fixture needs an answer suffix to withhold.')
        yield {'type': 'response.output_text.delta', 'sequence_number': 0, 'delta': answer[0]}
        # The broker has persisted and delivered the prefix before requesting
        # this next event. Its ordinary authority polling cancels this wait.
        self.proof = {'run': self.run, 'provider_stream_drained': True,
            'host_gate_idle_before_revocation': True, 'provider_usage': terminal,
            'prefix_bytes': len(answer[0].encode()), 'withheld_bytes': len(answer[1:].encode())}
        durable_json(self.root / 'delivery-ready.json', self.proof)
        await asyncio.Event().wait()

    async def stop_readers(self):
        """Close only existing local readers before their selected gate owner."""
        if callable(getattr(type(self.transport), 'stop_readers', None)):
            await self.transport.stop_readers()
