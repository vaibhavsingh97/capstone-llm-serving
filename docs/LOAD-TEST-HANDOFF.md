# Load-test handoff (one screen)

Generated 2026-12-16 23:40 EST by `scripts/calibrate.py` from `evidence/aws/20261216-2337/measure.json`. Measured 2026-12-16T23:37:59-0500 against the public ALB.
Numbers below are from that one run; small samples (n=3 and n=4), so p99-style claims are not made.

| Deployment | |
|---|---|
| Base URL | http://$ALB_DNS  (the PublicAlbDns stack output; kept out of Git) |
| Health (liveness) | GET http://$ALB_DNS/health |
| Readiness (model reachable) | GET http://$ALB_DNS/ready |
| Safe live metrics (JSON) | GET http://$ALB_DNS/metrics  (drained=true means idle) |
| Chat UI | http://$ALB_DNS/ |
| Model | Qwen3.5-2B-Q4_K_M on llama.cpp (Fargate CPU) |
| llama.cpp build | b12973-59b716523 |
| Inference task | 4096 CPU units, 8192 MiB, Fargate Linux x86_64, no GPU |
| Host CPU | not captured (ECS exec is off; Fargate picks the host CPU) |
| Slots x context per slot | 4 x 2048 |
| max_tokens cap / default | 512 / 256 |
| Quota policy | standard |

| Measured (`measure_throughput.py --slots 4 --max-tokens 200`) | |
|---|---|
| Single request: tokens/s (median, n=3) | 13.4 |
| Single request: TTFT ms (median) | 182 |
| Single request: seconds (median) | 15.1 |
| Full load (4 at once): tokens/s per request (median) | 5.1 |
| Full load: TTFT ms (median / max, n=4) | 613 / 620 |
| Full load: seconds per request W (MEAN / median) | 39.7 / 39.7 |
| Aggregate output tokens/s = T / batch_wall | 20.1 = 800 / 39.7 |
| Mean output tokens per answer (cap 200) | 200 |
| Scaling efficiency (aggregate / (S x single)) | 38% |
| Capacity S / W_mean | 0.1008 req/s |
| Capacity S / W_median (starter script) | 0.1007 req/s |
| Capacity cross-check aggregate / mean tokens | 0.1007 req/s |
| Conservative sustainable rate r_cons | 0.1007 req/s (6.0 answers/min) |

| Load tests | |
|---|---|
| Containment phase | duration 240 s, arrivalCount 10 -> 0.0417 req/s (41% of r_cons), L = 1.65 slots |
| Collapse phase | duration 60 s, arrivalCount 16 -> 0.2667 req/s (2.6x r_cons) |
| Artillery http.timeout | 180 s (class files) |
| Expected under overload | 429 capacity_full within milliseconds, Retry-After header; no queueing. No ALB 504 for the class 200-token stream:false payload; a non-streaming answer longer than ~300 tokens at full load can exceed the 60 s ALB idle timeout |

**Try it**

```bash
source info7375.env   # sets ALB_DNS (git-ignored)
/usr/bin/curl -s http://$ALB_DNS/v1/chat -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"Explain what a load balancer does in three short paragraphs."}],"max_tokens":200,"stream":false,"user_id":"artillery"}'
cd load-test/calibrated   # prompts.csv sits beside the YAML files
artillery run --output containment.json --target http://$ALB_DNS load-test-containment.yml
# wait until: curl -s http://$ALB_DNS/metrics | grep -o '"drained":[a-z]*'  ->  "drained":true  (/debug/slots is 404 by design; use /metrics)
artillery run --output collapse.json --target http://$ALB_DNS load-test.yml
```

Original class files (unchanged payload, our measured rates differ): `load-test/load-test-containment.yml` (12 in 240 s = 0.05/s) and `load-test/load-test.yml` (30 in 60 s = 0.5/s).

Notes for the load test: the endpoint is plain HTTP, so send synthetic prompts only. One `user_id` for every request is fine: per-label quotas are sized above what the system can deliver, so Artillery measures slot capacity, not quota (a quota rejection would say `rate_limited`, never `capacity_full`). Expect `429` responses with `Retry-After` under overload; Artillery counts them as completed vusers, so read `http.codes`.

Self-checks after rounding: PASS containment arrivalCount >= 6; PASS containment rate <= 50% of conservative capacity; PASS containment rate >= 30% of conservative capacity; PASS collapse rate >= 2x conservative capacity; PASS collapse rate <= 3.2x conservative capacity; PASS capacity estimates agree within 25%; PASS arithmetic: capacity_mean == S / W_mean; PASS arithmetic: aggregate == T / batch_wall
