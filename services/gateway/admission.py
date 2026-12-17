"""Admission control: decode slots as a scarce pool.

Problem (Week 12, Break Scenario A): llama-server has N decode slots. The
starter gateway accepts everything, so request N+1 waits inside llama-server's
queue ("requests_deferred") until the ALB idle timeout turns it into a 504
after the server has already spent compute on it.

Fix: the gateway holds one Lease per request that is generating. When every
lease is out, the next request gets an immediate 429 (capacity_full) and no
generation budget is spent on it.

Course reuse
  * Week 3/4 connection pool (week4-microservices-2/services/order_service/main.py,
    create_engine(pool_size=..., max_overflow=..., pool_timeout=5)): a fixed
    number of expensive resources, borrowed per request and returned. Here
    max_overflow = 0 and pool_timeout = 0: we never wait for a slot.
  * Week 11 saga (order_service/saga.py, idempotency keys on compensations):
    Lease.release() is idempotent, so a cleanup path that runs twice (normal
    finish + cancellation handler) cannot give a slot back twice.

Scope (be honest about it): this counter lives in ONE Python process. It is
race-safe because asyncio runs one coroutine at a time and try_acquire()
contains no await, so check-and-increment cannot interleave. It is only
correct with one Uvicorn worker and one gateway task; cdk/stack.py refuses
gateway_count != 1 for that reason. A second gateway would need a shared
store (Week 6 conditional write / Redis INCR with an expiring lease).
"""
import time
import uuid
from typing import Dict, Optional


class Lease:
    """One borrowed decode slot. Release exactly once, however many times called."""

    __slots__ = ("pool", "lease_id", "acquired_at", "_released")

    def __init__(self, pool: "SlotPool", lease_id: str, acquired_at: float):
        self.pool = pool
        self.lease_id = lease_id
        self.acquired_at = acquired_at
        self._released = False

    @property
    def released(self) -> bool:
        return self._released

    def release(self) -> bool:
        """Return the slot. Returns True the first time, False on any repeat."""
        if self._released:
            return False
        self._released = True
        self.pool._return(self)
        return True


class SlotPool:
    """Non-blocking bounded counter of in-flight generations."""

    def __init__(self, capacity: int, clock=time.monotonic):
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        self.capacity = capacity
        self._clock = clock
        self._leases: Dict[str, Lease] = {}
        self.double_release_attempts = 0  # visible in tests
        self.reaped = 0  # leases force-released by reap(); should stay 0

    @property
    def in_use(self) -> int:
        return len(self._leases)

    @property
    def available(self) -> int:
        return self.capacity - len(self._leases)

    def try_acquire(self) -> Optional[Lease]:
        """Take a slot now or return None. Never waits, never retries.

        No `await` in here: under asyncio this check-and-set is atomic.
        """
        if len(self._leases) >= self.capacity:
            return None
        lease = Lease(self, uuid.uuid4().hex[:12], self._clock())
        self._leases[lease.lease_id] = lease
        return lease

    def _return(self, lease: Lease) -> None:
        if self._leases.pop(lease.lease_id, None) is None:
            # Should be impossible because Lease guards itself; count it anyway.
            self.double_release_attempts += 1

    def reap(self, max_age_s: float) -> int:
        """Safety net for a leaked lease (a code path that forgot to release).

        The Week 12 notes warn that a plain INCR/DECR counter "slowly loses
        capacity" when a request dies without decrementing. finalize() should
        make that impossible; this reaper makes it bounded and visible if it
        ever happens. max_age_s must be far above the longest real request.
        """
        now = self._clock()
        stale = [lease for lease in self._leases.values() if now - lease.acquired_at > max_age_s]
        for lease in stale:
            lease.release()
        self.reaped += len(stale)
        return len(stale)

    def oldest_age_s(self) -> Optional[float]:
        if not self._leases:
            return None
        now = self._clock()
        return max(now - lease.acquired_at for lease in self._leases.values())

    def retry_after_s(self, typical_service_s: float, floor: int = 1, ceiling: int = 60) -> int:
        """A useful Retry-After hint: when is the oldest lease likely to finish?

        typical_service_s comes from recently completed requests (LiveStats).
        This is a hint, not a promise; the client must still handle another 429.
        """
        oldest = self.oldest_age_s()
        if oldest is None:
            return floor
        remaining = typical_service_s - oldest
        return int(max(floor, min(ceiling, round(remaining + 0.5))))
