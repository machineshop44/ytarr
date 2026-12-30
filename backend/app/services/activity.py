"""In-memory list of background work for the top-bar activity indicator."""
from __future__ import annotations

import functools
import itertools
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Callable, Iterator

_lock = threading.Lock()
_tasks: dict[int, dict] = {}
_ids = itertools.count(1)
_local = threading.local()


class Task:
    def __init__(self, task_id: int | None) -> None:
        self._id = task_id

    def update(self, detail: str = "", done: int | None = None, total: int | None = None) -> None:
        if self._id is None:
            return
        with _lock:
            row = _tasks.get(self._id)
            if row is not None:
                row["detail"] = detail
                row["done"] = done
                row["total"] = total


@contextmanager
def track(label: str) -> Iterator[Task]:
    """Register work on this thread. Work nested inside another task is not listed twice."""
    if getattr(_local, "depth", 0):
        yield Task(None)
        return
    task_id = next(_ids)
    with _lock:
        _tasks[task_id] = {
            "id": task_id,
            "label": label,
            "detail": "",
            "done": None,
            "total": None,
            "started_at": datetime.now(timezone.utc).isoformat(),
        }
    _local.depth = 1
    try:
        yield Task(task_id)
    finally:
        _local.depth = 0
        with _lock:
            _tasks.pop(task_id, None)


def tracked(label: str | Callable[..., str]):
    """Decorator for monitor functions shaped like ``fn(db, source, ...)``."""

    def wrap(fn):
        @functools.wraps(fn)
        def inner(*args, **kwargs):
            try:
                text = label(*args, **kwargs) if callable(label) else label
            except Exception:  # noqa: BLE001
                text = "Working"
            with track(text):
                return fn(*args, **kwargs)

        return inner

    return wrap


def running() -> list[dict]:
    with _lock:
        return [dict(row) for row in _tasks.values()]
