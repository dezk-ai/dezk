"""ADR 0183 edge-to-host call shape; application guards, not isolation."""

WARMUP_SECONDS = 60
WARMUP_PURPOSE = 'typing-warmup'
WARMUP_STATES = frozenset({'queued', 'pending', 'skipped'})
