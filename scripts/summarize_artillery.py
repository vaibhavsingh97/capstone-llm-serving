"""Summarize Artillery --output JSON files without hiding the status codes.

  python3 scripts/summarize_artillery.py evidence/aws/<stamp>/containment.json evidence/aws/<stamp>/collapse.json

Why: Artillery counts an HTTP 504 or 429 as a completed virtual user
(vusers.failed stays 0, Week 12 testing notes). So this prints, per run:
  * the status-code histogram and transport errors (timeouts, resets)
  * latency separately for 2xx, 4xx and 5xx: a flood of 3 ms 429s would
    otherwise pull the overall median down while FEWER people were served
  * goodput = 200 responses per second of test time (first request to last
    response), i.e. answers delivered, not requests handled
"""
import json
import sys


def pick(summaries, key):
    s = summaries.get(key)
    if not s:
        return None
    return {k: round(s[k], 1) for k in ("min", "median", "p95", "p99", "max") if k in s}


def summarize(path):
    data = json.load(open(path))
    agg = data["aggregate"]
    c, s = agg.get("counters", {}), agg.get("summaries", {})
    codes = {k.split(".")[-1]: v for k, v in c.items() if k.startswith("http.codes.")}
    errors = {k[len("errors."):]: v for k, v in c.items() if k.startswith("errors.")}
    first, last = agg.get("firstCounterAt") or agg.get("firstMetricAt"), agg.get("lastCounterAt") or agg.get("lastMetricAt")
    span_s = (last - first) / 1000 if first and last else None
    ok = codes.get("200", 0)
    out = {
        "file": path,
        "requests": c.get("http.requests", 0),
        "responses": c.get("http.responses", 0),
        "vusers_created": c.get("vusers.created", 0),
        "vusers_failed": c.get("vusers.failed", 0),
        "status_codes": codes,
        "transport_errors": errors,
        "latency_ms_all": pick(s, "http.response_time"),
        "latency_ms_2xx": pick(s, "http.response_time.2xx"),
        "latency_ms_4xx": pick(s, "http.response_time.4xx"),
        "latency_ms_5xx": pick(s, "http.response_time.5xx"),
        "span_s": None if span_s is None else round(span_s, 1),
        "goodput_answers_per_s": None if not span_s else round(ok / span_s, 4),
    }
    return out


def main(paths):
    rows = [summarize(p) for p in paths]
    for r in rows:
        print("== {}".format(r["file"]))
        print("  requests {} responses {}  vusers created {} failed {}".format(
            r["requests"], r["responses"], r["vusers_created"], r["vusers_failed"]))
        print("  status codes: {}   transport errors: {}".format(r["status_codes"], r["transport_errors"] or "none"))
        for k in ("latency_ms_2xx", "latency_ms_4xx", "latency_ms_5xx", "latency_ms_all"):
            if r[k]:
                print("  {:<15} {}".format(k, r[k]))
        print("  goodput: {} answers/s over {} s (first request to last response)".format(r["goodput_answers_per_s"], r["span_s"]))
    with open(paths[0].rsplit("/", 1)[0] + "/artillery-summary.json", "w") as f:
        json.dump(rows, f, indent=2)
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1:]))
