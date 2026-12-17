"""Shared state for running more than one gateway: seats in Redis, events fanned out.

Why this exists
  admission.SlotPool lives in one process. With two gateway tasks behind the
  public ALB, each would count its own seats and together they would admit
  2 x slots. Here the seats live in Redis, so every gateway sees the same 4.

RedisSlotPool (Week 6 atomic conditional write, Week 4 bulkhead, shared)
  One sorted set holds the seats taken: member = lease id, score = the time it
  was taken (Redis server clock, so gateways never disagree about time).
  One Lua script runs atomically inside Redis: drop seats older than the TTL
  (a gateway that crashed while holding seats), then take a seat only if fewer
  than `capacity` are taken. There is no window between the check and the take.
  Release is one ZREM. A seat never outlives SEAT_TTL_S, even if its gateway
  dies, so a crash cannot leak capacity for longer than that.

OutcomeFanout (Week 5 fan-out / publish-subscribe, across processes)
  Every gateway publishes each finished request (and each rejection) on one
  Redis channel; every gateway subscribes. Each subscriber feeds remote events
  into its own LiveStats and a per-gateway cluster view, so Retry-After hints
  use service times from the whole cluster and /metrics shows every gateway.
  Pub/sub is fire-and-forget: a gateway that is down misses events, which is
  acceptable for statistics and is never used for admission decisions.
"""
import asyncio
import json
import os
import time
import uuid
from dataclasses import asdict
from typing import Dict, Optional

from admission import Lease

SEAT_KEY = "littles:seats"
CHANNEL = "littles:outcomes"

# KEYS[1] = seats zset. ARGV = capacity, ttl_s, lease_id.
# Returns {taken (1/0), in_use after, expired_removed, oldest_taken_at or -1, now}.
ACQUIRE_LUA = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local expired = redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - tonumber(ARGV[2]))
local n = redis.call('ZCARD', KEYS[1])
local taken = 0
if n < tonumber(ARGV[1]) then
  redis.call('ZADD', KEYS[1], now, ARGV[3])
  n = n + 1
  taken = 1
end
local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
local o = -1
if oldest[2] then o = oldest[2] end
return {taken, n, expired, tostring(o), tostring(now)}
"""

# Same cleanup and read, without taking a seat.
PEEK_LUA = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local expired = redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - tonumber(ARGV[1]))
local n = redis.call('ZCARD', KEYS[1])
local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
local o = -1
if oldest[2] then o = oldest[2] end
return {n, expired, tostring(o), tostring(now)}
"""


class SeatStoreUnavailable(Exception):
    """Redis could not be reached; the caller refuses the request (fail closed)."""


class RedisLease(Lease):
    """A seat held in Redis. release() is sync and idempotent like Lease; the
    ZREM runs as a task, and the TTL is the safety net if it never lands."""

    __slots__ = ()

    def release(self) -> bool:
        if self._released:
            return False
        self._released = True
        self.pool._schedule_release(self.lease_id)
        return True


class RedisSlotPool:
    """Cluster-wide seat pool. Same reading interface as SlotPool, async acquire."""

    def __init__(self, client, capacity: int, ttl_s: float = 300.0, clock=time.monotonic):
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        self.client = client
        self.capacity = capacity
        self.ttl_s = ttl_s
        self._clock = clock
        self._acquire = client.register_script(ACQUIRE_LUA)
        self._peek = client.register_script(PEEK_LUA)
        self._in_use = 0
        self._oldest_age: Optional[float] = None
        self.reaped = 0                 # seats expired by the TTL (a gateway died holding them)
        self.double_release_attempts = 0
        self.errors = 0
        self._tasks = set()

    # --- reading interface used by main.py (/metrics, poller, Retry-After) ---
    @property
    def in_use(self) -> int:
        return self._in_use

    @property
    def available(self) -> int:
        return self.capacity - self._in_use

    def oldest_age_s(self) -> Optional[float]:
        return self._oldest_age

    def retry_after_s(self, typical_service_s: float, floor: int = 1, ceiling: int = 60) -> int:
        oldest = self._oldest_age
        if oldest is None:
            return floor
        remaining = typical_service_s - oldest
        return int(max(floor, min(ceiling, round(remaining + 0.5))))

    def reap(self, max_age_s: float) -> int:
        return 0  # Redis expires seats itself (SEAT_TTL_S); counted in `reaped`

    def _update(self, n, expired, oldest, now) -> None:
        self._in_use = int(n)
        self.reaped += int(expired)
        o = float(oldest)
        self._oldest_age = None if o < 0 else max(0.0, float(now) - o)

    # --- the atomic operations ---
    async def acquire(self) -> Optional[RedisLease]:
        lease_id = uuid.uuid4().hex[:12]
        try:
            taken, n, expired, oldest, now = await self._acquire(
                keys=[SEAT_KEY], args=[self.capacity, self.ttl_s, lease_id])
        except Exception as exc:  # noqa: BLE001 - any Redis failure means "cannot decide"
            self.errors += 1
            raise SeatStoreUnavailable(type(exc).__name__) from exc
        self._update(n, expired, oldest, now)
        if int(taken) != 1:
            return None
        return RedisLease(self, lease_id, self._clock())

    async def refresh(self) -> None:
        try:
            n, expired, oldest, now = await self._peek(keys=[SEAT_KEY], args=[self.ttl_s])
            self._update(n, expired, oldest, now)
        except Exception:  # noqa: BLE001 - a stale reading is acceptable here
            self.errors += 1

    def _schedule_release(self, lease_id: str) -> None:
        self._in_use = max(0, self._in_use - 1)
        try:
            task = asyncio.get_running_loop().create_task(self._release(lease_id))
        except RuntimeError:
            return  # no loop (shutdown): the TTL frees the seat
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _release(self, lease_id: str) -> None:
        try:
            removed = await self.client.zrem(SEAT_KEY, lease_id)
            if not removed:
                self.double_release_attempts += 1
        except Exception:  # noqa: BLE001 - the TTL is the safety net
            self.errors += 1


class ClusterView:
    """What this gateway has heard from every gateway (including itself)."""

    def __init__(self, self_id: str, clock=time.monotonic):
        self.self_id = self_id
        self._clock = clock
        self.gateways: Dict[str, dict] = {}

    def _g(self, gw: str) -> dict:
        g = self.gateways.get(gw)
        if g is None:
            g = self.gateways[gw] = {"completed": 0, "other_outcomes": 0, "rejected": {}, "last_seen": 0.0}
        g["last_seen"] = self._clock()
        return g

    def outcome(self, gw: str, outcome: str) -> None:
        g = self._g(gw)
        if outcome == "completed":
            g["completed"] += 1
        else:
            g["other_outcomes"] += 1

    def rejection(self, gw: str, reason: str) -> None:
        g = self._g(gw)
        g["rejected"][reason] = g["rejected"].get(reason, 0) + 1

    def snapshot(self) -> dict:
        now = self._clock()
        per = {gw: {"completed": g["completed"], "other_outcomes": g["other_outcomes"],
                    "rejected": dict(g["rejected"]), "last_heard_s": round(now - g["last_seen"], 1),
                    "self": gw == self.self_id}
               for gw, g in sorted(self.gateways.items())}
        return {
            "gateway_id": self.self_id,
            "gateways_heard": len(per),
            "completed_total": sum(g["completed"] for g in per.values()),
            "rejected_total": sum(sum(g["rejected"].values()) for g in per.values()),
            "per_gateway": per,
        }


class OutcomeFanout:
    """Publish this gateway's events; deliver every gateway's events locally."""

    def __init__(self, client, gateway_id: str, on_remote_outcome, view: ClusterView, log, sub_client=None):
        self.client = client
        # The subscriber needs a connection without a read timeout: an idle
        # channel must not look like a dead one (that would drop messages).
        self.sub_client = sub_client or client
        self.gateway_id = gateway_id
        self.on_remote_outcome = on_remote_outcome
        self.view = view
        self.log = log
        self.published = 0
        self.received = 0
        self.errors = 0
        self._tasks = set()
        self._listener: Optional[asyncio.Task] = None

    def _send(self, payload: dict) -> None:
        payload["gw"] = self.gateway_id
        try:
            task = asyncio.get_running_loop().create_task(self._publish(json.dumps(payload)))
        except RuntimeError:
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _publish(self, data: str) -> None:
        try:
            await self.client.publish(CHANNEL, data)
            self.published += 1
        except Exception:  # noqa: BLE001 - statistics only; never blocks a request
            self.errors += 1

    # Subscribed to the local OutcomeBus (sync, like every other consumer).
    def publish_outcome(self, outcome) -> None:
        self._send({"kind": "outcome", "o": asdict(outcome)})

    def publish_rejection(self, reason: str) -> None:
        self._send({"kind": "reject", "reason": reason})

    def start(self, outcome_cls) -> None:
        self._listener = asyncio.get_running_loop().create_task(self._listen(outcome_cls))

    async def stop(self) -> None:
        if self._listener:
            self._listener.cancel()

    async def _listen(self, outcome_cls) -> None:
        while True:
            pubsub = self.sub_client.pubsub()
            try:
                await pubsub.subscribe(CHANNEL)
                async for msg in pubsub.listen():
                    if msg.get("type") != "message":
                        continue
                    self.received += 1
                    try:
                        ev = json.loads(msg["data"])
                        gw = ev.get("gw", "?")
                        if ev.get("kind") == "outcome":
                            self.view.outcome(gw, ev["o"].get("outcome", "?"))
                            if gw != self.gateway_id:
                                self.on_remote_outcome(outcome_cls(**ev["o"]))
                        elif ev.get("kind") == "reject":
                            self.view.rejection(gw, ev.get("reason", "?"))
                    except Exception:  # noqa: BLE001 - one bad message must not stop the listener
                        self.errors += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - reconnect after a Redis hiccup
                self.errors += 1
                self.log(event="fanout_reconnect", error=type(exc).__name__)
                await asyncio.sleep(1.0)
            finally:
                try:
                    await pubsub.aclose()
                except Exception:  # noqa: BLE001
                    pass

    def snapshot(self) -> dict:
        return {"channel": CHANNEL, "published": self.published, "received": self.received, "errors": self.errors}


def gateway_id() -> str:
    """A short id for this process: the ECS task id when available, else random."""
    meta = os.environ.get("ECS_CONTAINER_METADATA_URI_V4", "")
    if meta:
        return "gw-" + meta.rstrip("/").split("/")[-1].split("-")[0][:8]
    return "gw-" + uuid.uuid4().hex[:8]
