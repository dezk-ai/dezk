"""The hooks that a model transport calls for an observer of its provider call, with no content or authority inputs.

A transport calls them with the observer that its ``call_timing`` holds, if any; without one each hook does nothing.
``stream_break`` gives the closed facts of a broken stream for the turn's failure record.
"""


def decoded_output(decoder):
    timing = getattr(decoder, 'call_timing', None)
    if timing is not None:
        timing.output(decoder.call_received_at)


def unobserved_output(decoder):
    timing = getattr(decoder, 'call_timing', None)
    if timing is not None:
        timing.unobserved_output()


def provider_usage(decoder, value):
    """The provider's first usage counters of a call with prompt caching, counters only."""
    timing = getattr(decoder, 'call_timing', None)
    if timing is not None:
        timing.provider_usage(value)


def producer_event(timing, event):
    if timing is not None and event.get('type') in ('response.completed', 'response.incomplete'):
        response = event['response']
        timing.terminal(completed=event['type'] == 'response.completed',
                        usage=response['usage'], cache=response.get('cache'))


def stream_break(exc, *, reused, began, previous_end, headers_at, received, model):
    """Closed facts about a broken provider stream, never provider text.

    The error classes along the cause chain (aiohttp puts the parser's error under
    ClientPayloadError), whether the socket was reused, how long the transport sat idle
    since its previous stream, how far this stream got, and the model. Clocks are monotonic."""
    import time
    names, error = [], exc
    while error is not None and len(names) < 3:
        names.append(type(error).__name__)
        error = error.__cause__
    return {
        'error': '<'.join(names),
        'reused': reused,
        'idle_seconds': None if previous_end is None else round(began - previous_end, 1),
        'bytes': received,
        'stream_seconds': None if headers_at is None else round(time.monotonic() - headers_at, 1),
        'model': model,
    }
