"""Thread-safe bounded byte-budget LRU cache shared by raster and vector tiles."""
from __future__ import annotations

from collections import OrderedDict
import threading
from typing import Callable, Hashable


class ByteLruCache:
    """In-memory LRU cache bounded by total stored bytes and per-entry bytes."""

    def __init__(self, max_bytes: int, *, max_entry_bytes: int = 1024 * 1024) -> None:
        self.max_bytes = max(0, int(max_bytes))
        self.max_entry_bytes = max(0, int(max_entry_bytes))
        self._items: OrderedDict[Hashable, bytes] = OrderedDict()
        self._used_bytes = 0
        self._lock = threading.RLock()

    @property
    def used_bytes(self) -> int:
        with self._lock:
            return self._used_bytes

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def get(self, key: Hashable) -> bytes | None:
        with self._lock:
            value = self._items.get(key)
            if value is not None:
                self._items.move_to_end(key)
            return value

    def put(self, key: Hashable, data: bytes) -> None:
        size = len(data)
        if size > self.max_entry_bytes or size > self.max_bytes:
            return
        with self._lock:
            previous = self._items.pop(key, None)
            if previous is not None:
                self._used_bytes -= len(previous)
            while self._items and self._used_bytes + size > self.max_bytes:
                _, removed = self._items.popitem(last=False)
                self._used_bytes -= len(removed)
            self._items[key] = data
            self._used_bytes += size

    def delete_where(self, predicate: Callable[[Hashable], bool]) -> int:
        with self._lock:
            keys = [key for key in self._items if predicate(key)]
            for key in keys:
                removed = self._items.pop(key, None)
                if removed is not None:
                    self._used_bytes -= len(removed)
            return len(keys)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._used_bytes = 0
