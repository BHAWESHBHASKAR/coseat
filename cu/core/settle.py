"""Wait briefly for the action's display to stop changing."""
from __future__ import annotations

import math

from PIL import ImageChops

from cu.backends.base import Backend, BackendError
from cu.core.state import State

SETTLE_TIMEOUT = 1.5
SETTLE_INTERVAL = 0.1
# A blinking caret or spinner changes a few thumbnail pixels forever; treat frames whose changed
# share is at or below this as stable.
STABLE_FRACTION = 0.003
PIXEL_DELTA = 24


def _stable(a, b) -> bool:
    if a is None or a.size != b.size:
        return False
    diff = ImageChops.difference(a, b).point(lambda v: 255 if v > PIXEL_DELTA else 0)
    changed = sum(diff.histogram()[255:])
    return changed <= STABLE_FRACTION * b.size[0] * b.size[1]


def settle(backend: Backend, state: State, display_id: str | None) -> int:
    start = state.clock()
    deadline = start + SETTLE_TIMEOUT
    previous = None
    for _ in range(math.ceil(SETTLE_TIMEOUT / SETTLE_INTERVAL)):
        if state.clock() >= deadline:
            break
        try:
            image = backend.capture(display_id)
        except BackendError:
            break
        image.thumbnail((96, 96))
        current = image.convert("L")
        if _stable(previous, current):
            break
        previous = current
        remaining = deadline - state.clock()
        if remaining > 0:
            state.sleep(min(SETTLE_INTERVAL, remaining))
    return round((state.clock() - start) * 1000)
