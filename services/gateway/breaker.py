"""Circuit breaker for the one dependency that matters: llama-server.

Course origin: Week 4, sd-microservices.ipynb section 1.6.6, "Resilience patterns
as codified vocabulary": the circuit breaker stops "calling a dependency that's
clearly failing, instead of retrying into it repeatedly". The course names it;
this is our implementation for the gateway -> llama-server hop.

Why the gateway needs it: when llama-server is down (task restart, model still
loading, crash), every chat request otherwise waits for its own failure (connect
timeout, upstream 503, a broken stream) while holding a seat. With the breaker
open, chat() answers 503 upstream_unavailable at once with Retry-After, before
taking a seat or calling the model.

States (no background timer; the state is derived from the clock on read):
  closed     normal. `threshold` CONSECUTIVE upstream failures -> open.
  open       for `open_s` seconds every request is refused immediately.
  half_open  after `open_s`, requests go through again; the first outcome
             decides: a success closes the breaker, a failure re-opens it.

Half-open lets every request through rather than one probe, so a probe that is
later refused by admission or quota can never leave the breaker stuck; at most
the 4 seats can test a still-broken server at once.

Only upstream FAILURES count (unreachable, upstream 5xx, timeout, broken or
malformed stream). A 429 (demand), a client's mistake, a client disconnect or a
gateway bug says nothing about llama-server's health and is not counted.
Scope: one gateway process, like SlotPool.
"""
import math
import time


class CircuitBreaker:
    def __init__(self, threshold: int = 3, open_s: float = 10.0, clock=time.monotonic):
        if threshold < 1 or open_s <= 0:
            raise ValueError("threshold must be >= 1 and open_s > 0")
        self.threshold = threshold
        self.open_s = open_s
        self._clock = clock
        self._failures = 0           # consecutive, while closed
        self._opened_at = None       # None = closed
        self.opens = 0               # times the breaker tripped
        self.short_circuited = 0     # requests refused while open

    @property
    def state(self) -> str:
        if self._opened_at is None:
            return "closed"
        if self._clock() - self._opened_at < self.open_s:
            return "open"
        return "half_open"

    def allow(self) -> bool:
        """True if a request may call llama-server now. Counts refusals."""
        if self.state == "open":
            self.short_circuited += 1
            return False
        return True

    def retry_after_s(self) -> int:
        if self._opened_at is None:
            return 0
        remaining = self.open_s - (self._clock() - self._opened_at)
        return max(1, math.ceil(remaining))

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None

    def record_failure(self) -> None:
        if self._opened_at is not None:
            # half_open (or a late failure from a request admitted before the
            # trip): stay open for another full window.
            self._opened_at = self._clock()
            return
        self._failures += 1
        if self._failures >= self.threshold:
            self._opened_at = self._clock()
            self._failures = 0
            self.opens += 1

    def snapshot(self) -> dict:
        return {
            "state": self.state,
            "threshold": self.threshold,
            "open_s": self.open_s,
            "consecutive_failures": self._failures,
            "opens": self.opens,
            "short_circuited": self.short_circuited,
        }
