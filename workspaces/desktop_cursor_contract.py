"""Read-only cursor display state from an already bound interactive attachment.

This call grants no input or workspace authority.
The caller supplies the owner from its authenticated binding, never from a URL.
"""
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class CursorState:
    x: int | None = None
    y: int | None = None

    def __post_init__(self):
        if self.x is None and self.y is None:
            return
        if (type(self.x) is not int or type(self.y) is not int
                or not 0 <= self.x < 1024 or not 0 <= self.y < 768):
            raise ValueError('Invalid desktop cursor position.')


class WatchCursor(Protocol):
    def __call__(self, owner: dict[str, str], generation: int) -> CursorState | None:
        """Return the active matching attachment's last sent position.

        None means no matching live controller; end or refuse the modern watch.
        CursorState() means an active controller has sent no pointer position.
        """
        ...
