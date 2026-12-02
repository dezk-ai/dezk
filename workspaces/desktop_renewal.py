"""The renewable desktop attachment state of the node desktop gateway.

An internal change retired the old gateway that read per-consumer published authority.
These checks are application guards, not proof of browser semantics or a
production isolation guarantee.
"""
import time
from uuid import uuid4

from .desktop_gateway import Attachment


class RenewableAttachment(Attachment):
    def __init__(self, binding):
        super().__init__(binding)
        self.identifier = str(uuid4())
        self.started = time.monotonic()
        self.started_wall = time.time()
        self.last_input = self.started
        self.renewal_binding = None
        self.prepared = None
        self.sequence = 0
        self.end_reason = None
