"""Build a synthetic ~N-token prompt (no private data) and size it with the local llama-server."""
import json, sys, httpx, itertools
target = int(sys.argv[1]) if len(sys.argv) > 1 else 1750
subjects = ["The load balancer", "A cache layer", "The message queue", "Each worker", "The database replica",
            "A rate limiter", "The health check", "An autoscaling group", "The circuit breaker", "A retry policy"]
verbs = ["absorbs bursts of traffic", "keeps p99 latency stable", "fails over within seconds",
         "drops work it cannot finish", "reports its depth every ten seconds", "protects the slowest dependency",
         "spreads requests across zones", "sheds load before the queue grows", "recovers after a short cool-down"]
whens = ["during a regional outage", "when demand doubles at noon", "after a bad deploy",
         "while a replica rebuilds", "under a sustained spike", "on a quiet weekend night"]
lines, n = [], 0
for i, (s, v, w) in enumerate(itertools.product(subjects, verbs, whens), 1):
    lines.append(f"Note {i}: {s} {v} {w}, and operators confirm it in the weekly review.")
    if i % 20 == 0:
        text = "\n".join(lines) + "\n\nSummarize the notes above in two sentences."
        n = len(httpx.post("http://127.0.0.1:8080/tokenize", json={"content": text}).json()["tokens"])
        if n >= target:
            break
print(json.dumps({"tokens": n, "chars": len(text), "lines": len(lines)}), file=sys.stderr)
open(sys.argv[2], "w").write(text)
