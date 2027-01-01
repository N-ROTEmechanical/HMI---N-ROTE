"""Databáze tagů: všechny hodnoty z PLC, CAN modulů a panelu pod jednotnými jmény.

Adaptéry do ní píší (set/update), logika a grafika odebírají změny (subscribe).
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Callable


class TagDB:
    def __init__(self):
        self.values: dict[str, Any] = {}
        self.stamp: dict[str, float] = {}
        self._subs: list[Callable[[dict], None]] = []
        self._queues: list[asyncio.Queue] = []

    def get(self, name, default=None):
        return self.values.get(name, default)

    def set(self, name: str, value: Any) -> bool:
        return self.update({name: value})

    def update(self, changes: dict) -> bool:
        diff = {k: v for k, v in changes.items() if self.values.get(k, _MISSING) != v}
        if not diff:
            return False
        now = time.time()
        for k, v in diff.items():
            self.values[k] = v
            self.stamp[k] = now
        for fn in list(self._subs):
            fn(diff)
        for q in list(self._queues):
            try:
                q.put_nowait(diff)
            except asyncio.QueueFull:       # pomalý klient: místo ztracených změn dostane celý aktuální stav
                while not q.empty():
                    q.get_nowait()
                q.put_nowait(dict(self.values))
        return True

    def subscribe(self, fn: Callable[[dict], None]):
        self._subs.append(fn)

    def queue(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._queues.append(q)
        return q

    def unqueue(self, q):
        if q in self._queues:
            self._queues.remove(q)

    def prefix(self, p: str) -> dict:
        return {k: v for k, v in self.values.items() if k.startswith(p)}


_MISSING = object()
