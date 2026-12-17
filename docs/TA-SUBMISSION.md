# What to send the TAs (final deploy)

Answers in the order the announcement asks. Everything here comes from
`evidence/aws/20261216-2242/` (final deploy: gateway revision 4, measured 2026-12-16 22:42 ET).

**1. Public URL and hardware**
- PublicAlbDns: `http://<alb-dns>`. The real hostname is kept out of Git: get it with
  `source info7375.env && echo "http://$ALB_DNS"` (or the stack's `PublicAlbDns` output) when sending this.
- CPU: AWS Fargate, 4 vCPU / 8 GB inference task, x86_64. No GPU.

**2. Slots deployed:** 4 (one inference task, `--parallel 4`, 2048 tokens of context per slot).

**3. `measure_throughput.py` output from this deployment** (the `Target:` line was the public ALB, not localhost; hostname redacted here):

```
Target: http://<alb-dns>  slots: 4  max_tokens: 200

Warming up (first request may include model page-in)...
Phase 1 - one request at a time:
  requests ok / failed      : 3 / 0
  output tokens (median)    : 200
  TTFT ms (median)          : 182
  tokens/s per request (med): 13.4
  seconds per request (med) : 15.2

Phase 2 - 4 requests at once (all slots busy):
  requests ok / failed      : 4 / 0
  output tokens (median)    : 200
  TTFT ms (median)          : 1278
  tokens/s per request (med): 5.1
  seconds per request (med) : 40.7

Raw records written to evidence/aws/20261216-2242/measure.json

Aggregate tokens/s at full load : 19.6
Single-slot tokens/s            : 13.4
Scaling efficiency              : 37% of perfect (4 slots x single)

Little's Law with YOUR numbers (seconds per request at full load = 40.7s):
  max sustainable arrival rate with 4 slots: 0.10 requests/s
      arrivals/s    slots needed
            0.10             4.1
            0.25            10.2
            0.50            20.3
            1.00            40.7
            2.00            81.3
            5.00           203.3

Caveat: 'slots needed' assumes each slot keeps the full-load speed.
Adding slots on the same vCPUs makes every request slower, so the
real number is higher. Re-run with a different inference_slots to see.
```

**4. Load-test specs** (max sustainable rate measured above: 4 / 40.6 s = 0.098 requests/s)

| File | duration | arrivalCount | Rate | vs capacity |
|---|---|---|---|---|
| `load-test.yml` (collapse) | 60 s | 15 | 0.25 req/s | 2.5x above it |
| `load-test-containment.yml` (containment) | 240 s | 10 | 0.042 req/s | 42% of it |

Payload, `prompts.csv` and `http.timeout: 180` are unchanged from the class files. Our rehearsal of
both specs on this deploy: containment 10 x 200; collapse 9 x 200 + 6 x 429 (`capacity_full`,
Retry-After header, about 42 ms), 0 x 504; drained right after; the next class request returned 200.
Expect 429s, not queueing or 504s, when the load is above capacity.

**5. Credentials:** none. `/v1/chat` needs no credentials (`user_id` is a label for quotas, not authentication).

**6. Team:** Vaibhav Singh and Chi Shi
