# Course map: what came from class, what we changed, and the evidence

Baseline = the INFO7375 Week 12 starter `capstone-llm-serving/` (W12L1.zip) plus the W12L2
overlay (`load-test/*.yml`, `load-test/prompts.csv`, `scripts/break_scenarios.py`).
Course material (not part of this repo) is cited by its path in the course
`reference/` folder: `W4L1/...` = week 4, lecture 1; `mt/` = midterm. Code from earlier weeks
ships inside each week's zip, cited as `zip :: path inside it`. Pristine starter copies live
outside the repo in `../_reference/pristine/`. Reproduce the diffs from the folder that contains both:

```bash
diff -u _reference/pristine/capstone-llm-serving/cdk/stack.py capstone-llm-serving/cdk/stack.py   # = docs/stack-diff.patch
diff -ruN -x .venv -x evidence -x docs -x '*.gguf' -x cdk.out _reference/pristine/capstone-llm-serving capstone-llm-serving
```

Classification: **inherited** (kept as is), **adapted** (course code changed for a new problem),
**new** (written here, idea from class), **considered** (discussed, not built).

## 0. Design patterns at a glance

| Pattern (course wording) | Taught in | Where it is in our code | What it does here |
|---|---|---|---|
| Strategy | W1 `week1-shipping-estimator/lambda/strategy.py`; W12 starter `SafetyFilter` | `safety.py :: SafetyFilter` + 4 filters (incl. `NormalizedSafetyFilter` + `HoldbackGuard`); `ratelimit.py :: TokenBudgetLimiter` / `NoopRateLimiter` | swap safety and quota behaviour without touching the request path |
| Factory | W1 `lambda/factory.py :: ShippingStrategyFactory`; W12 starter `make_safety_filter` | `safety.py :: make_safety_filter`, `ratelimit.py :: make_rate_limiter, POLICIES` | `SAFETY_MODE` / `QUOTA_POLICY` env values pick the strategy; unknown names fail loudly |
| Observer (publish-subscribe) | W5 `W5L1/sd-observer.ipynb :: Subject, Observer` | `telemetry.py :: OutcomeBus, RequestOutcome`, consumers `log_consumer`, `emf_consumer`, `LiveStats` | one outcome event per request feeds logs, CloudWatch EMF and live stats |
| Singleton (one shared client per process) | W2 `week2-shipping-estimator.zip :: lambda/repository.py` (`_table`, "also a Singleton"); W6 `W6L2/sd-data-storage-atomic.ipynb` lifespan | `main.py :: lifespan` (one `httpx.AsyncClient`, `SlotPool`, limiter) | connection reuse; state lives exactly once per gateway process |
| Proxy / reverse proxy | W6 `W6L1/sd-proxy.ipynb` ("A proxy controls access to the original object"); W7 nginx | the gateway itself, in front of llama-server | same chat contract, but access is checked (bounds, safety, seat, quota) before the real server is touched |
| Bulkhead + timeouts | W4 `W4L1/sd-microservices.ipynb` 1.6.6 (named); `week4-microservices-2.zip` timeouts | `admission.py :: SlotPool, Lease`; `main.py :: generate` timeouts | the model's 4 slots are an isolated pool; overflow gets 429, never a hidden queue |
| Circuit breaker | W4 `W4L1/sd-microservices.ipynb` 1.6.6 (named there; the course code implements only timeouts) | `breaker.py :: CircuitBreaker`; `main.py :: chat` step 4 and `finalize` | while llama-server keeps failing, `503` + `Retry-After` at once, before a seat is taken |
| Admission control | `mt/week5-midterm-starter.zip :: cdk/waiting_room.py` (`WaitingRoom`); W12 notebook extension list | `admission.py :: SlotPool.try_acquire` (capacity = slots x tasks) | the answer to "what happens to the fifth": `429 capacity_full` + `Retry-After` |
| Token bucket, layered limits | W10 `week10-gate/scripts/standin/limiters.py :: TokenBucket`; Lesson 8 "the limits are layered" | `ratelimit.py :: TokenBucket, TokenBudgetLimiter` (per label + global) | fair use of requests, input and output tokens per minute |
| Idempotency | W5 consumers, W7 Idempotency-Key, W11 `saga.py` | `Lease.release`, `TokenBudgetLimiter.settle`, `main.py :: finalize` | cleanup can run twice (disconnect + reaper) without double-releasing or double-refunding |
| Atomic conditional write | W6 `inventory_service/main.py :: decrement_stock` | `shared.py :: RedisSlotPool` (one Lua script in Redis, shared by both gateways); `admission.py :: SlotPool.try_acquire` in single-process mode | never more than 4 admitted across all gateways, even under a race |
| Fan-out (publish-subscribe) | W5 SNS/SQS fan-out, `W5L1/sd-observer.ipynb` | `shared.py :: OutcomeFanout` (Redis channel `littles:outcomes`) | every gateway hears every outcome; Retry-After and `/metrics` use the whole cluster |
| Retry-After / polite retry | W7 `W7L1/sd-headers.ipynb`, W10 | `main.py :: error_response` | clients know when to come back |
| Windowed stream stats (event time) | W8 tumbling windows, event vs processing time | `telemetry.py :: LiveStats` (60 s sliding window keyed on completion time) | live "last minute" numbers for the UI and `/metrics` |
| Little's Law | W12 `measure_throughput.py`, load-test comments; W4 thread-pool formula | `scripts/calibrate.py`, `docs/RESULTS.md` | capacity = S / W = 4 / 40.6 s = 0.098/s sets both Artillery specs |
| Deployment circuit breaker | W7 `week7-cdn-edge.zip :: cdk/stack.py` `DeploymentCircuitBreaker(rollback=True)` | `cdk/stack.py` (both services) | a bad deploy rolls back instead of serving errors |
| Template tests with sabotage | W9 `week9-search-recs/tests/test_cdk_stack.py :: problems` | `tests/test_cdk_stack.py` | expensive or exposed drift fails offline |

Taught but deliberately not used (section 3 says why): Repository (W2, suggested for a W12
conversation store), Mediator, Command, SAGA orchestration and transactional outbox (W11),
cache-aside / write-through (W6), CDC and dual write (W11), OAuth/JWT (W10). Fan-out (W5) is now used, through Redis pub/sub instead of SNS/SQS.

## 1. The Week 12 core (what a TA should recognize)

| Starter piece | Status | Where now | Change |
|---|---|---|---|
| `LlmServingStack`, `SERVICE_DIRS`, `SERVICES_ROOT`, `DEFAULTS`, `ctx`, `ctx_int`, `image_for`, `log_group`, SPEC comments, construct IDs, 5 outputs | inherited + adapted | `cdk/stack.py` | `ctx`/`ctx_int` now validate types, ranges and choices; 4 new DEFAULTS; gateway env; dashboard row; tag; circuit breakers |
| VPC 2 AZ / 1 NAT, public ALB :80, internal ALB :8080 explicit HTTP, `open=False`, gateway-only ingress | inherited | `cdk/stack.py` | none (checked by `tests/test_cdk_stack.py::problems`) |
| ModelFetcher init container, SUCCESS dependency, read-only mount, S3 read grant | inherited | `cdk/stack.py`, `services/model_fetcher/` | none |
| Sizing 4096/8192, 4 threads, 4 slots, 8192 ctx; gateway 512/1024, 1 worker | inherited | `cdk/stack.py`, gateway `Dockerfile` | none; one worker is now load-bearing (comment added) |
| `POST /v1/chat` contract, JSON fields, SSE delta/done/error | inherited + fixed | `services/gateway/main.py` | additive fields; exactly one terminal SSE event; errors no longer leak upstream text |
| `generate()` always streams upstream, TTFT, usage/timings | adapted | `main.py::generate` | truncation/protocol detection, monotonic clock, usage for quotas, safety guard |
| `RateLimiter` hook / `NoopRateLimiter` | adapted | `ratelimit.py` | hook gains `reserve`/`settle`; Noop kept as `quota_policy=off` |
| `SafetyFilter` Strategy, `KeywordSafetyFilter`, `make_safety_filter` | inherited + extended | `safety.py` | moved out of main.py unchanged; new `NormalizedSafetyFilter` |
| EMF `emit_metrics`, `INFO7375/LLM`, `Service=gateway`, metric names | inherited + extended | `telemetry.py` | new metric names, one outcome event per request |
| `poll_inference_metrics`, `requests_processing/deferred` | adapted | `main.py` | also samples sanitized `/slots`, verifies `/props`, reaps leaked leases |
| `/health`, `/debug/*` | inherited + gated | `main.py` | `/ready` and `/metrics` added; `/debug/slots` and `/debug/config` only in `diagnostic_mode=instructor` |
| `measure_throughput.py`, `seed.py`, `break_scenarios.py`, both YAML files, `prompts.csv` | inherited | `scripts/`, `load-test/` | measure: additive `--json-out` + warnings; break: canary context, D2; YAML untouched (calibrated copies generated) |
| Inference image pin `server-b12973` | inherited, re-verified | `services/inference/Dockerfile` | digest added; b12977 (native build) is not published |

### `cdk/stack.py` before/after (full diff: `docs/stack-diff.patch`, +141/-5 lines)

| Aspect | Starter | Ours |
|---|---|---|
| Context parsing | `ctx()` returns any string, `ctx_int()` is `int()` | choices and integer ranges checked; cross-checks (ctx per slot >= 512, max_output fits) |
| Gateway capacity | not configured | `GATEWAY_SLOTS = ctx("inference_slots")` (same value as `LLAMA_PARALLEL`), `INFERENCE_CTX = ctx("inference_ctx")` |
| Gateway count | any | must be 1 (admission state is per process) |
| Debug exposure | `EXPOSE_DEBUG: "true"` | `DIAGNOSTIC_MODE` (default `public`) |
| New settings | - | `max_output_tokens` 512, `quota_policy` standard, `diagnostic_mode` public, `safety_canary` false |
| Dashboard | 3 rows | + gateway reservations on row 1, + internal ALB 5xx, + row "429s by cause / admitted-completed-aborted / aggregate tokens per minute" |
| Deploy safety | none | ECS deployment circuit breaker with rollback; `class=info7375` cost tag |
| Scale-out | `inference_count` only changes the inference service | also sets gateway `INFERENCE_TASKS` (admission = slots x tasks) and internal ALB `least_outstanding_requests` routing (deployed with one task; two tasks not measured) |

## 2. Earlier weeks reused (each with the evidence a reader can check)

| Week | Original file :: symbol | Problem it solves here | Our file :: symbol | Changed behaviour | Evidence | Tradeoff | Class |
|---|---|---|---|---|---|---|---|
| W1 | `reference/week1-shipping-estimator/lambda/factory.py :: ShippingStrategyFactory.get_strategy`, `strategy.py :: ShippingStrategy` | choose safety and quota policies by configuration, one interface | `safety.py :: make_safety_filter`, `ratelimit.py :: make_rate_limiter, POLICIES` | `SAFETY_MODE` / `QUOTA_POLICY` select a strategy; unknown name is a clear error | `tests/test_units.py::test_factory_modes_behave_differently_on_the_same_output`, `::test_concurrency_cap_and_strict_policy_differ_from_standard`; Break D runs per mode | one more indirection for two or three variants | adapted |
| W2, W6 | `W2L1/week2-shipping-estimator.zip :: lambda/repository.py` (module-level `_table`, "also a Singleton"); `W6L2/sd-data-storage-atomic.ipynb` (lifespan context manager) | one reusable upstream client instead of one per request | `main.py :: lifespan` (`httpx.AsyncClient` created once, closed on shutdown) | client scoped to the FastAPI lifespan of one process | `tests/test_gateway.py` swaps the client per test; lifespan closes it | process-local: a second worker gets its own client and its own state | adapted |
| W2 | Repository pattern | durable conversation history | `static/app.js` saved chats (browser localStorage) with search | not built on the server: no verified identity or HTTPS, so saved chats and search stay in the browser and `/v1/chat` stays stateless | `docs/SPEC.md` section 9 | no cross-device history | considered |
| W3/W4 | `W4L1/week4-microservices-2.zip :: services/order_service/main.py :: create_engine(pool_size, max_overflow, pool_timeout=5)`; bulkhead named in `W4L1/sd-microservices.ipynb` 1.6.6; W3 per-worker cache note in the gateway Dockerfile | decode slots are a scarce pool; extra work must not queue invisibly | `admission.py :: SlotPool.try_acquire, Lease` | `max_overflow=0`, `pool_timeout=0`: full means 429 now | `tests/test_units.py::test_race_held_leases_admit_exactly_capacity`; `evidence/local/after-gateway-admission.txt` (6 concurrent -> 4 x 200, 2 x 429 in 3 ms, deferred 0) | one process only; a second gateway would double admissions | adapted |
| W4 | `W4L1/sd-microservices.ipynb` 1.6.6 circuit breaker ("instead of retrying into it repeatedly"; named, not implemented in the course code) | a failing model server must not hold seats while every request waits for its own failure | `breaker.py :: CircuitBreaker`; `main.py :: chat` (step 4), `finalize` (records success / failure) | 3 consecutive upstream failures -> open 10 s -> `503 upstream_unavailable`, `"circuit":"open"`, `Retry-After`; then half-open: first outcome closes or re-opens; 429s, 4xx and disconnects do not count | `tests/test_units.py::test_breaker_*`, `tests/test_gateway.py::test_breaker_*`; `evidence/local/circuit-breaker.txt` (real refusals: requests 4-5 refused in ~1 ms, no seat) | one process's view; while open, a recovered server waits up to 10 s for traffic | new (idea from class) |
| W4 | order service HTTPX timeouts; internal ALB per service | separate failure signals per hop | `main.py :: generate` (connect 2 s / read 60 s / pool 5 s, mapped to 503 / 504 / 502 codes), dashboard internal ALB 502/504 | stable error codes per failure type | `tests/test_gateway.py::test_upstream_unavailable_and_no_leak`, `::test_upstream_read_timeout_maps_to_504` | read timeout is silence between chunks, not total time | inherited |
| W5 | `W5L1/sd-observer.ipynb :: Subject, Observer` (and SNS pub/sub in `sd-event-driven.ipynb`) | one request outcome written to logs, metrics and live stats without duplicated code | `telemetry.py :: RequestOutcome, OutcomeBus`; `main.py :: finalize` | publish exactly once per request, consumers isolated | `tests/test_units.py::test_bus_delivers_to_every_consumer_and_isolates_failures`; every gateway test asserts the slot returns once | in-process only; no durable delivery claimed, no queue in the token path | adapted |
| W6 | `W6L1/week6-data-storage/services/inventory_service/main.py :: decrement_stock` (`ConditionExpression stock_count >= :qty`) | atomic check-and-decrement under contention | `admission.py :: SlotPool.try_acquire` (no `await` between check and increment) | same invariant (never below zero free slots), enforced by the single event loop instead of DynamoDB | race tests above | not shared across tasks; the shared version would be a DynamoDB conditional update or Redis with an expiring lease | adapted (one-process limit stated) |
| W7 | `W7L1/sd-headers.ipynb`, `sd-headers-lab.ipynb` (Retry-After, caching headers) | private answers must not be cached; throttles must say when to retry | `main.py :: api_headers, error_response, CachedStatic` | `Cache-Control: no-store` on API, `Retry-After` on 429, static assets `max-age=300` | `tests/test_gateway.py::test_exact_class_request_json_contract`, `::test_fifth_request_gets_429...` | none worth noting | adapted |
| W8 | `W8L1` stream processing: windows, event time vs processing time | a live "last 60 s" view that does not freeze when idle | `telemetry.py :: LiveStats` | event time = completion (monotonic), 60 s window, pruned on read | `tests/test_units.py::test_window_boundaries_and_idle_reset` | SSE delivery is not Kinesis; this is one process's memory | adapted |
| W9 | `W9L2/week9-search-recs/tests/test_cdk_stack.py :: problems, sabotage` | catch expensive or exposed template drift offline | `tests/test_cdk_stack.py :: problems, test_sabotage_is_noticed` | 11 sabotages (slot drift, writable mount, GPU, HTTPS on 8080, lost 429 widget, renamed output, S3 write, second gateway, rollback removed ...) | 24 CDK tests pass | cannot prove AWS accepts the template | adapted |
| W10 | `W10L1/week10-gate/scripts/standin/limiters.py :: TokenBucket.allow(t, cost), retry_after`; Lesson 8 "the limits are layered" | token-aware limits (RPM, input and output tokens per minute) with exact Retry-After | `ratelimit.py :: TokenBucket, TokenBudgetLimiter` | added `debit`/`credit` (bounded overdraft, refund), all-or-nothing reservation, bounded label table, global buckets | fake-clock tests `test_bucket_*`, `test_unused_output_is_refunded...`, `test_rotating_labels_still_hit_the_global_budget` | labels are unverified: fairness only among honest clients | adapted |
| W10 | `W10L1/week10-gate/mail_gate.py :: MailGate` (Cognito client credentials) | verified identity | - | not built (deadline); documented as the fix for spoofable `user_id` | `docs/SPEC.md` | - | considered |
| W11 | `W11L2b/week11-distributed-consensus/services/order_service/saga.py` (idempotency keys on compensations) | cleanup must not double-release a slot or double-refund tokens | `admission.py :: Lease.release`, `ratelimit.py :: TokenBudgetLimiter.settle`, `main.py :: finalize` | each is idempotent; finalize is synchronous so cancellation cannot interrupt it | `test_release_is_idempotent`, `test_settle_twice_does_not_double_refund`, disconnect tests | this is not a distributed saga: one process, no durable steps | adapted |
| W6, W7 | `W6L1/sd-proxy.ipynb` (Proxy: "controls access to the original object"); W7 reverse proxy (nginx) | clients must never reach the model server directly | the gateway (`main.py`) in front of llama-server behind an internal ALB | same `POST /v1/chat` contract; every check runs before the real server is touched | `tests/test_cdk_stack.py::problems` (port 8080 ingress only from security groups, never a CIDR) | one extra hop (~ms) | adapted (architecture level) |
| W7 | `W7L2/week7-cdn-edge.zip :: cdk/stack.py` `DeploymentCircuitBreaker(rollback=True)` | a bad image must not replace a working one | `cdk/stack.py` (gateway and inference services) | failed deploys roll back automatically | `tests/test_cdk_stack.py::problems` (both services keep the breaker with rollback) | a deployment guard, not a runtime circuit breaker | inherited |
| mt | `mt/week5-midterm-starter.zip :: cdk/waiting_room.py` (`WaitingRoom`, `admissions_per_second`) | admit only what the backend can serve | `admission.py :: SlotPool` | admits by concurrency (free slots), not by rate; no waiting line: an immediate 429 with `Retry-After` instead | collapse test: 6 x 429 in 42 ms, 0 x 504 (`docs/RESULTS.md`) | no first-come ordering among people who retry; a real waiting room would need a shared queue and a held connection longer than the 60 s ALB idle timeout | adapted |
| W12 L2 | `break_scenarios.py`, load tests, measurement workflow | the Break phase | same files + `scripts/calibrate.py`, `summarize_artillery.py`, `preflight.py`, `fifth_user_demo.py` | calibrated copies, load-test handoff sheet, readiness gate | `evidence/` | - | inherited + new |

## 3. Deliberately not built

SNS, SQS, Kinesis, OpenSearch, RAG, agents, Redis, Aurora, extra microservices, GPU. None of them
solves a problem we measured; the interactive token path must not go through a queue. A second
gateway needs shared admission state, so we added exactly that: Redis holds the seats (Week 6
conditional write as one Lua script, with expiring leases) and carries the outcome fan-out (Week 5).

## 4. Runtime model

The deployed system calls no paid model API at runtime: every answer is generated by the
Qwen3.5-2B GGUF on llama-server.
