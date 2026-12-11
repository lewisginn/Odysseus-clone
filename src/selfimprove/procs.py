"""Gate processes that are running right now, so an item timeout can end them.

Gates run in worker threads (``asyncio.to_thread``). When the per-item timeout
fires, cancelling the coroutine does not stop the thread or the process it
started; the runner calls ``kill_all`` and then ``wait_idle`` before it checks
git settings and removes the worktree.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Callable, Dict, Iterator

_lock = threading.Lock()
_active: Dict[int, Callable[[], None]] = {}
_next = 0


@contextmanager
def registered(kill: Callable[[], None]) -> Iterator[None]:
    """Register ``kill`` (ends one running gate process) for the duration of the block."""
    global _next
    with _lock:
        _next += 1
        key = _next
        _active[key] = kill
    try:
        yield
    finally:
        with _lock:
            _active.pop(key, None)


def active() -> int:
    with _lock:
        return len(_active)


def kill_all() -> int:
    with _lock:
        kills = list(_active.values())
    for kill in kills:
        try:
            kill()
        except Exception:
            pass
    return len(kills)


def wait_idle(timeout: float = 30.0, poll: float = 0.05) -> bool:
    """Wait until no gate process is registered. True if that happened in time."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not active():
            return True
        time.sleep(poll)
    return not active()
