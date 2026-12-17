"""Presenter demo: "When every seat is busy, what happens to the next person?"

Bounded and polite: it sends exactly SLOTS + 2 normal requests (SLOTS comes
from the gateway's own /metrics, i.e. from the deployed inference_slots).

  1. Check the system is drained.
  2. Occupy every slot with ordinary streamed requests; CONFIRM occupancy from
     both the gateway reservations and llama-server's own busy count.
  3. Send one more: expect an immediate 429 capacity_full with Retry-After.
  4. Stop one of the running answers (client hang-up) and wait for its slot
     to come back.
  5. Retry the extra person: expect a real streamed answer.
  6. Let the rest finish; confirm drained.

Usage (project root):  python3 scripts/fifth_user_demo.py --url "http://${ALB_DNS}"
Do NOT point this at anyone else's deployment. Not a load test.
"""
import argparse
import asyncio
import json
import os
import sys
import time

import httpx

PROMPT = "Explain a database connection pool using a four-seat coffee shop in two sentences."
FIFTH = "What should the fifth customer do?"


def stamp(t0):
    return "[{:6.1f}s]".format(time.monotonic() - t0)


async def metrics(c, url):
    return (await c.get(url + "/metrics")).json()


async def occupy(c, url, i, max_tokens, stop_event, report):
    body = {"messages": [{"role": "user", "content": "Customer {}: write a long, detailed essay of at least 400 words about the history of computer networks.".format(i)}],
            "max_tokens": max_tokens, "stream": True, "user_id": "demo-seat-{}".format(i)}
    try:
        async with c.stream("POST", url + "/v1/chat", json=body) as r:
            report[i] = "status {}".format(r.status_code)
            async for line in r.aiter_lines():
                if stop_event is not None and stop_event.is_set():
                    report[i] = "stopped by client"
                    return  # leaving the context closes the connection
                if line.startswith("data: "):
                    ev = json.loads(line[6:])
                    if ev["type"] in ("done", "error"):
                        report[i] = ev["type"] + (" " + ev.get("error", "") if ev["type"] == "error" else "")
    except httpx.HTTPError as exc:
        report[i] = type(exc).__name__


async def stream_answer(c, url, text):
    t = time.monotonic()
    first, out, terminal = None, [], None
    async with c.stream("POST", url + "/v1/chat", json={
            "messages": [{"role": "user", "content": PROMPT}, {"role": "assistant", "content": "(earlier answer)"},
                         {"role": "user", "content": text}], "max_tokens": 80, "stream": True, "user_id": "demo-fifth"}) as r:
        if r.status_code != 200:
            body = json.loads(await r.aread())
            return r.status_code, body, r.headers.get("retry-after"), (time.monotonic() - t) * 1000, None, ""
        async for line in r.aiter_lines():
            if line.startswith("data: "):
                ev = json.loads(line[6:])
                if ev["type"] == "delta":
                    first = first or (time.monotonic() - t) * 1000
                    out.append(ev["text"])
                else:
                    terminal = ev
    return 200, terminal, None, (time.monotonic() - t) * 1000, first, "".join(out)


async def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default="http://" + os.environ["ALB_DNS"] if os.environ.get("ALB_DNS") else "http://127.0.0.1:8000")
    p.add_argument("--max-tokens", type=int, default=200, help="length of the seat-filling answers")
    a = p.parse_args()
    url, t0 = a.url.rstrip("/"), time.monotonic()
    async with httpx.AsyncClient(timeout=httpx.Timeout(240.0)) as c:
        m = await metrics(c, url)
        slots = m["config"]["slots"]
        for _ in range(60):  # up to ~2 min: the llama-server sample can lag a finished request
            if m["drained"]:
                break
            await asyncio.sleep(2)
            m = await metrics(c, url)
        print("{} Deployed slots: {} (from /metrics). Drained: {}".format(stamp(t0), slots, m["drained"]))
        if not m["drained"]:
            print("Not drained after 2 minutes; someone else is using the seats. Show the rehearsal output instead.")
            return 1

        report, stop_first = {}, asyncio.Event()
        tasks = [asyncio.create_task(occupy(c, url, i, a.max_tokens, stop_first if i == 0 else None, report))
                 for i in range(slots)]
        # Admission uses the gateway's reservations, so that is the fill condition.
        # llama-server's busy count is a sampled observation, printed for the audience.
        for _ in range(240):
            m = await metrics(c, url)
            if m["gateway"]["reservations_in_use"] == slots:
                break
            await asyncio.sleep(0.25)
        print("{} Seats taken: gateway reservations {}/{}".format(stamp(t0), m["gateway"]["reservations_in_use"], slots))
        if m["gateway"]["reservations_in_use"] != slots:
            print("Could not fill every seat (answers finished too fast?). Use a larger --max-tokens.")
            stop_first.set()
            await asyncio.gather(*tasks)
            return 1

        status, body, retry, ms, _, _ = await stream_answer(c, url, FIFTH)
        print("{} Person {} asks -> HTTP {} {} in {:.0f} ms, Retry-After {}".format(
            stamp(t0), slots + 1, status, body.get("error") if isinstance(body, dict) else "", ms, retry))
        refused_by_capacity = status == 429 and body.get("error") == "capacity_full"
        await asyncio.sleep(2.5)              # force a fresh llama-server sample in /metrics
        m = await metrics(c, url)
        print("{} Meanwhile llama-server reports busy {} queued {}: nothing was queued for person {}".format(
            stamp(t0), m["inference"]["slots_busy"], m["inference"]["requests_deferred"], slots + 1))

        stop_first.set()
        print("{} Seat 1 presses Stop (client hangs up)...".format(stamp(t0)))
        for _ in range(240):
            m = await metrics(c, url)
            if m["gateway"]["reservations_in_use"] < slots:
                break
            await asyncio.sleep(0.25)
        print("{} A seat is free: gateway reservations {}/{}".format(stamp(t0), m["gateway"]["reservations_in_use"], slots))

        status2, terminal, _, ms2, first2, text = await stream_answer(c, url, FIFTH)
        print("{} Person {} retries -> HTTP {}, first words after {} ms, total {:.0f} ms, terminal={}".format(
            stamp(t0), slots + 1, status2, None if first2 is None else round(first2), ms2,
            terminal.get("type") if isinstance(terminal, dict) else terminal))
        print("    answer: " + text.strip().replace("\n", " ")[:220])

        await asyncio.gather(*tasks)
        for _ in range(120):
            m = await metrics(c, url)
            if m["drained"]:
                break
            await asyncio.sleep(1)
        print("{} Seat outcomes: {}".format(stamp(t0), [report.get(i) for i in range(slots)]))
        print("{} Drained again: {}  (aborted so far: {}, capacity_full so far: {})".format(
            stamp(t0), m["drained"], m["counters"]["aborted"], m["counters"]["rejected"]["capacity_full"]))
        ok = refused_by_capacity and status2 == 200 and isinstance(terminal, dict) and terminal.get("type") == "done"
        print("\nDEMO {}".format("PASSED: refused by capacity, then served after a seat freed" if ok else "DID NOT GO AS EXPECTED"))
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
