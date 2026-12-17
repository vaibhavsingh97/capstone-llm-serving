"""Preflight / smoke check for a running gateway (local, Docker or AWS).

Declares READY only if every check passes:
  * /health (liveness) and /ready (inference reachable, capacity check ok)
  * the exact class TA request returns a real, non-empty, non-blocked answer
    with the starter's JSON fields and types
  * a streamed request ends with exactly one terminal `done`
  * /metrics is fresh (not stale) and the system is drained (no reservations,
    no busy or queued llama-server slots)
  * raw debug endpoints are closed when diagnostic_mode=public

Usage (from the project root):
  python3 scripts/preflight.py --url http://127.0.0.1:8000
  python3 scripts/preflight.py --url "http://${ALB_DNS}" --expect-public --out evidence/aws/<stamp>/preflight.json
Exit code 0 = READY, 1 = NOT READY.
"""
import argparse
import json
import os
import sys
import time

import httpx

CLASS_REQUEST = {
    "messages": [{"role": "user", "content": "Explain what a load balancer does in three short paragraphs."}],
    "max_tokens": 200,
    "stream": False,
    "user_id": "artillery",
}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    default = "http://" + os.environ["ALB_DNS"] if os.environ.get("ALB_DNS") else "http://127.0.0.1:8000"
    p.add_argument("--url", default=default)
    p.add_argument("--expect-public", action="store_true", help="require /debug/slots and /debug/config to be 404")
    p.add_argument("--expect-slots", type=int, default=None, help="require this many gateway slots")
    p.add_argument("--drain-wait", type=float, default=120.0, help="seconds to wait for a drained system")
    p.add_argument("--out", default=None, help="write the results as JSON here")
    a = p.parse_args()
    url = a.url.rstrip("/")
    results = []

    def check(name, ok, detail=""):
        results.append({"check": name, "ok": bool(ok), "detail": detail})
        print("  [{}] {}{}".format("PASS" if ok else "FAIL", name, "  ({})".format(detail) if detail else ""))
        return ok

    print("Preflight against {}  ({})".format(url, time.strftime("%Y-%m-%dT%H:%M:%S%z")))
    with httpx.Client(timeout=httpx.Timeout(180.0)) as c:
        r = c.get(url + "/health")
        check("GET /health 200", r.status_code == 200, r.text[:60])
        r = c.get(url + "/ready")
        ready = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        check("GET /ready 200", r.status_code == 200, json.dumps(ready))
        check("capacity_check ok (gateway slots == llama-server slots, same ctx)", ready.get("capacity_check") == "ok")

        m = c.get(url + "/metrics").json()
        cfg = m.get("config", {})
        print("  config: slots={slots} ctx/slot={context_per_slot} max_out={max_output_tokens} "
              "quota={q} diag={diagnostic_mode} safety={safety_mode}".format(q=m.get("quota", {}).get("policy"), **cfg))
        if a.expect_slots is not None:
            check("gateway slots == {}".format(a.expect_slots), cfg.get("slots") == a.expect_slots)

        deadline = time.time() + a.drain_wait
        while True:
            m = c.get(url + "/metrics").json()
            if m.get("drained") or time.time() > deadline:
                break
            time.sleep(3)
        check("drained before testing (no reservations, no busy/queued slots)", m.get("drained"),
              "reserved={} busy={} queued={}".format(m["gateway"]["reservations_in_use"],
                                                     m["inference"]["slots_busy"], m["inference"]["requests_deferred"]))
        check("/metrics inference sample fresh", not m["inference"]["stale"], "age {}s".format(m["inference"]["sample_age_s"]))

        t0 = time.time()
        r = c.post(url + "/v1/chat", json=CLASS_REQUEST)
        wall = time.time() - t0
        ok = r.status_code == 200
        d = r.json() if ok else {}
        check("class TA request -> 200", ok, "status {} in {:.1f}s".format(r.status_code, wall))
        if ok:
            types_ok = (isinstance(d.get("text"), str) and isinstance(d.get("output_tokens"), int)
                        and isinstance(d.get("thinking_tokens"), int) and isinstance(d.get("blocked"), bool)
                        and isinstance(d.get("ttft_ms"), (int, float)) and isinstance(d.get("total_ms"), (int, float))
                        and isinstance(d.get("tokens_per_second"), (int, float)))
            check("starter JSON fields and types", types_ok)
            check("real answer: non-empty, not blocked, tokens > 0",
                  d.get("text", "").strip() and not d.get("blocked") and d.get("output_tokens", 0) > 0,
                  "{} tokens, ttft {} ms, {} tok/s".format(d.get("output_tokens"), d.get("ttft_ms"), d.get("tokens_per_second")))
            check("Cache-Control: no-store", r.headers.get("cache-control") == "no-store")

        events, terminal = [], []
        with c.stream("POST", url + "/v1/chat", json=dict(CLASS_REQUEST, max_tokens=40, stream=True)) as s:
            for line in s.iter_lines():
                if line.startswith("data: "):
                    ev = json.loads(line[6:])
                    events.append(ev["type"])
                    if ev["type"] in ("done", "error"):
                        terminal.append(ev)
        check("SSE: deltas then exactly one terminal `done`",
              len(terminal) == 1 and terminal[0]["type"] == "done" and events.count("delta") > 0
              and events[-1] == "done", "{} deltas, terminal={}".format(events.count("delta"), [t["type"] for t in terminal]))

        if a.expect_public:
            check("/debug/slots closed (404)", c.get(url + "/debug/slots").status_code == 404)
            check("/debug/config closed (404)", c.get(url + "/debug/config").status_code == 404)

    ok = all(x["ok"] for x in results)
    print("\n{}: {} of {} checks passed".format("READY" if ok else "NOT READY", sum(x["ok"] for x in results), len(results)))
    if a.out:
        os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
        with open(a.out, "w") as f:
            json.dump({"url_kind": "public-alb" if "elb.amazonaws.com" in url else "local",
                       "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "ready": ok, "results": results,
                       "config": cfg}, f, indent=2)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
