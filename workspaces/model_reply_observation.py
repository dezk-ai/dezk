"""Advisory reply counts for controlled worker reports; no content or authority."""
from collections.abc import Mapping


def reply_observation(round_number, source, decoded_bytes, broker_bytes):
    """Copy validated scalar metadata; an unavailable provider stays unknown."""
    from .conversations import ANSWER_LIMIT
    from .model_protocol import MAX_ROUNDS
    if (type(round_number) is not int or not 1 <= round_number <= MAX_ROUNDS
            or any(type(v) is not int or not 0 <= v <= ANSWER_LIMIT
                   for v in (decoded_bytes, broker_bytes))):
        raise ValueError('Invalid reply observation count.')
    provider_bytes = reason = None
    try:
        shape = source.last_stream
        if isinstance(shape, Mapping):
            value = shape.get('text_bytes')
            if type(value) is int and 0 <= value <= ANSWER_LIMIT:
                provider_bytes = value
            value = shape.get('finish_reason')
            if type(value) is str and value in ('stop', 'length', 'tool_calls'):
                reason = value
    except Exception:
        pass  # A diagnostic reader cannot change a model outcome.
    return {'round': round_number, 'provider_text_bytes': provider_bytes,
            'decoded_text_bytes': decoded_bytes, 'broker_text_bytes': broker_bytes,
            'finish_reason': reason}
