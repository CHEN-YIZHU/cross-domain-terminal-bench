"""Process-wide limit on in-flight model requests (batch annotation and agents together).

Until 2026-11-15 the limit was a pool of lock files on the batch PFS. Every waiting request
re-opened all of them on every pass; with ~1,400 requests waiting for 512 slots the event loops
spent their time scanning lock files instead of reading responses, the gateway closed the
unanswered connections after a few minutes (APIConnectionError), and the requests retried while
still holding their slots: no request completed for hours.

Now waiters queue in memory (FIFO, agents first since they hold CCE sessions while they wait) and
are woken by `release`; nothing polls. The configured maximum (`model_slots` + `model_agent_slots`)
is read again every 10 s, and the effective limit adapts: when connection errors and timeouts (the
gateway not answering) are widespread it is cut by 15% at most every 30 s, successes raise it
back step by step. All model calls of the batch run in the drive process, so an in-process limit
is the batch limit.

Widespread (2026-11-15, r39): at least `model_cut_min_events` (30) such errors in the last 60 s
and at least `model_cut_share` (20%) of the answers in that minute. Until r38 every single
timeout could cut: a few long generations timing out drove the limit from 1,280 to 853 while 400
requests were in flight and none waited. A cut starts from what is in flight when that is below
the limit (cutting an unused limit changes nothing).
"""
from __future__ import annotations

import asyncio
import collections
import threading
import time
from typing import Any

from .common import config


def _wake(fut: asyncio.Future) -> None:
    if not fut.done():
        fut.set_result(None)


class Limiter:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.in_use = 0
        self.queues: dict[str, collections.deque] = {"agent": collections.deque(), "batch": collections.deque()}
        self.granted: set[int] = set()
        self.maximum = 0
        self.limit = 0
        self.floor = 32
        self.checked = 0.0
        self.successes = 0
        self.last_cut = 0.0
        self.cut_min_events = 30
        self.cut_share = 0.2
        self.recent_ok: collections.deque = collections.deque()
        self.recent_congested: collections.deque = collections.deque()
        self.stats: collections.Counter = collections.Counter()

    # --- limit -----------------------------------------------------------------------------
    def _refresh(self) -> None:
        now = time.time()
        if now - self.checked < 10 and self.maximum:
            return
        self.checked = now
        cfg = config()
        maximum = int(cfg.get("model_slots", 256)) + int(cfg.get("model_agent_slots", 0))
        self.floor = int(cfg.get("model_slots_floor", 32))
        self.cut_min_events = int(cfg.get("model_cut_min_events", 30))
        self.cut_share = float(cfg.get("model_cut_share", 0.2))
        if maximum != self.maximum:
            # A new configured maximum applies at once (raising it is the operator's call).
            self.maximum = maximum
            self.limit = maximum
        self.limit = max(self.floor, min(self.limit, self.maximum))

    def _grant(self) -> None:
        while self.in_use < self.limit:
            queue = self.queues["agent"] if self.queues["agent"] else self.queues["batch"]
            if not queue:
                return
            kind, item = queue.popleft()
            if kind == "future":
                loop, fut = item
                if fut.done():
                    continue
                self.in_use += 1
                self.granted.add(id(fut))
                loop.call_soon_threadsafe(_wake, fut)
            else:
                self.in_use += 1
                item.set()

    # --- acquire / release ------------------------------------------------------------------
    async def acquire_async(self, lane: str = "batch") -> None:
        loop = asyncio.get_running_loop()
        with self.lock:
            self._refresh()
            if not any(self.queues.values()) and self.in_use < self.limit:
                self.in_use += 1
                return
            fut = loop.create_future()
            self.queues[lane].append(("future", (loop, fut)))
        try:
            await fut
        except BaseException:
            with self.lock:
                if id(fut) in self.granted:  # woken and cancelled at the same time: give it back
                    self.granted.discard(id(fut))
                    self.in_use -= 1
                    self._grant()
                else:
                    try:
                        self.queues[lane].remove(("future", (loop, fut)))
                    except ValueError:
                        pass
            raise
        with self.lock:
            self.granted.discard(id(fut))

    def acquire(self, lane: str = "agent") -> None:
        event = threading.Event()
        with self.lock:
            self._refresh()
            if not any(self.queues.values()) and self.in_use < self.limit:
                self.in_use += 1
                return
            self.queues[lane].append(("event", event))
        event.wait()

    def release(self) -> None:
        with self.lock:
            self.in_use = max(0, self.in_use - 1)
            self._refresh()
            self._grant()

    # --- congestion feedback ----------------------------------------------------------------
    def _trim(self, now: float) -> None:
        for recent in (self.recent_ok, self.recent_congested):
            while recent and now - recent[0] > 60:
                recent.popleft()

    def success(self) -> None:
        with self.lock:
            now = time.time()
            self.stats["ok"] += 1
            self.recent_ok.append(now)
            self._trim(now)
            self.successes += 1
            if self.successes >= 20 and self.limit < self.maximum:
                self.successes = 0
                self.limit = min(self.maximum, self.limit + 16)
                self._grant()

    def failure(self, congested: bool) -> None:
        with self.lock:
            now = time.time()
            self.stats["congested" if congested else "error"] += 1
            if not congested:
                return
            self.recent_congested.append(now)
            self._trim(now)
            failing = len(self.recent_congested)
            if failing < self.cut_min_events or failing < self.cut_share * (failing + len(self.recent_ok)) or now - self.last_cut <= 30:
                return
            self.last_cut = now
            self.limit = max(self.floor, int(min(self.limit, max(self.in_use, 1)) * 0.85))
            self.successes = 0
            self.stats["cuts"] += 1

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            self._trim(time.time())
            return {"limit": self.limit, "maximum": self.maximum, "in_use": self.in_use,
                    "waiting": sum(len(q) for q in self.queues.values()), "waiting_agent": len(self.queues["agent"]),
                    "ok_last_minute": len(self.recent_ok), "congested_last_minute": len(self.recent_congested), **self.stats}


LIMITER = Limiter()
