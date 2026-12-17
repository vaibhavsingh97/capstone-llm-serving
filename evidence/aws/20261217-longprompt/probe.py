"""Long-prompt probe: 1 streamed request alone, then 4 at once. Synthetic prompt only."""
import asyncio, json, os, sys, time, httpx
BASE = "http://" + os.environ["ALB_DNS"]
PROMPT = open(sys.argv[1]).read()
OUT = sys.argv[2]
MAX_TOKENS = 64
records = []

async def one(client, tag):
    body = {"messages": [{"role": "user", "content": PROMPT}], "max_tokens": MAX_TOKENS,
            "stream": True, "user_id": f"probe-long-{tag}"}
    r = {"tag": tag}
    t0 = time.monotonic()
    try:
        async with client.stream("POST", BASE + "/v1/chat", json=body, timeout=httpx.Timeout(10, read=180)) as resp:
            r["status"] = resp.status_code
            r["headers_s"] = round(time.monotonic() - t0, 2)
            r["retry_after"] = resp.headers.get("retry-after")
            if resp.status_code != 200:
                r["body"] = (await resp.aread()).decode()[:300]
            else:
                async for line in resp.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    ev = json.loads(line[6:])
                    if ev["type"] == "delta" and "first_delta_s" not in r:
                        r["first_delta_s"] = round(time.monotonic() - t0, 2)
                    elif ev["type"] in ("done", "error"):
                        r["terminal"] = ev["type"]
                        r.update({k: ev.get(k) for k in ("error", "status", "input_tokens", "output_tokens",
                                                          "ttft_ms", "total_ms", "finish_reason") if k in ev})
    except Exception as exc:
        r["exception"] = type(exc).__name__
    r["client_total_s"] = round(time.monotonic() - t0, 2)
    records.append(r)
    print(json.dumps(r), flush=True)

async def metrics(client):
    m = (await client.get(BASE + "/metrics", timeout=10)).json()
    return m

async def wait_drained(client):
    for _ in range(60):
        m = await metrics(client)
        if m.get("drained", m.get("gateway", {}).get("drained")):
            return m
        await asyncio.sleep(3)
    return m

async def main():
    async with httpx.AsyncClient() as client:
        m0 = await wait_drained(client)
        print("before:", json.dumps(m0.get("gateway", m0))[:1500], flush=True)
        print("== phase 1: one long prompt alone", flush=True)
        await one(client, "single")
        await wait_drained(client)
        print("== phase 2: four long prompts at once", flush=True)
        await asyncio.gather(*(one(client, f"c{i}") for i in range(1, 5)))
        await asyncio.sleep(2)
        m1 = await metrics(client)
        print("after:", json.dumps(m1.get("gateway", m1))[:2500], flush=True)
        json.dump({"records": records, "metrics_before": m0, "metrics_after": m1}, open(OUT, "w"), indent=2)

asyncio.run(main())
