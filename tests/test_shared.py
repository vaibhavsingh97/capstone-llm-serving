"""Shared seats in Redis and the outcome fan-out (shared.py).

Runs against fakeredis with Lua support, so the real Lua script is executed.
Skipped when fakeredis[lua] is not installed.
"""
import asyncio

import pytest

fakeredis = pytest.importorskip("fakeredis")
pytest.importorskip("lupa")

from shared import ClusterView, OutcomeFanout, RedisSlotPool, SeatStoreUnavailable  # noqa: E402
from telemetry import RequestOutcome  # noqa: E402


def two_gateways(capacity=4, ttl_s=300.0):
    server = fakeredis.FakeServer()
    a = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
    b = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
    return RedisSlotPool(a, capacity, ttl_s), RedisSlotPool(b, capacity, ttl_s)


async def test_two_gateways_share_exactly_four_seats():
    gw1, gw2 = two_gateways()
    # 10 requests arrive at once, split across both gateways.
    results = await asyncio.gather(*[(gw1 if i % 2 else gw2).acquire() for i in range(10)])
    leases = [r for r in results if r is not None]
    assert len(leases) == 4
    await gw1.refresh()
    await gw2.refresh()
    assert gw1.in_use == gw2.in_use == 4


async def test_release_frees_a_seat_for_the_other_gateway_and_is_idempotent():
    gw1, gw2 = two_gateways()
    held = [await gw1.acquire() for _ in range(4)]
    assert await gw2.acquire() is None
    assert held[0].release() is True
    assert held[0].release() is False
    await asyncio.sleep(0.05)  # the ZREM runs as a task
    assert await gw2.acquire() is not None


async def test_seats_of_a_crashed_gateway_expire_after_the_ttl():
    gw1, gw2 = two_gateways(ttl_s=0.3)
    for _ in range(4):
        assert await gw1.acquire() is not None  # gw1 then "crashes" without releasing
    assert await gw2.acquire() is None
    await asyncio.sleep(0.4)
    assert await gw2.acquire() is not None
    assert gw2.reaped == 4


async def test_unreachable_store_fails_closed():
    class Broken:
        def register_script(self, _src):
            async def call(**_kw):
                raise ConnectionError("down")
            return call

    pool = RedisSlotPool(Broken(), 4)
    with pytest.raises(SeatStoreUnavailable):
        await pool.acquire()
    assert pool.errors == 1


def outcome(rid="r1", status="completed"):
    return RequestOutcome(request_id=rid, outcome=status, status=200, stream=True, user_hash="ab12cd34",
                          input_tokens=10, output_tokens=20, thinking_tokens=0, ttft_ms=150.0,
                          first_visible_ms=160.0, total_ms=4000.0, tokens_per_second=5.0, finish_reason="stop")


async def test_fanout_delivers_each_gateways_events_to_every_gateway():
    server = fakeredis.FakeServer()
    ca = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
    cb = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
    remote_seen_by_b = []
    view_a, view_b = ClusterView("gw-a"), ClusterView("gw-b")
    fa = OutcomeFanout(ca, "gw-a", lambda o: None, view_a, lambda **k: None)
    fb = OutcomeFanout(cb, "gw-b", remote_seen_by_b.append, view_b, lambda **k: None)
    fa.start(RequestOutcome)
    fb.start(RequestOutcome)
    await asyncio.sleep(0.1)  # let both subscribe
    fa.publish_outcome(outcome("from-a"))
    fb.publish_rejection("capacity_full")
    for _ in range(50):
        if view_a.snapshot()["gateways_heard"] == 2 and view_b.snapshot()["gateways_heard"] == 2:
            break
        await asyncio.sleep(0.02)
    await fa.stop()
    await fb.stop()
    # b fed a's outcome into its own stats; a's own outcome is not fed back to a.
    assert [o.request_id for o in remote_seen_by_b] == ["from-a"]
    snap = view_a.snapshot()
    assert snap["gateways_heard"] == 2
    assert snap["completed_total"] == 1 and snap["rejected_total"] == 1
    assert snap["per_gateway"]["gw-b"]["rejected"] == {"capacity_full": 1}
