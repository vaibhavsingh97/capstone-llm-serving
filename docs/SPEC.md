# SPEC: "Design Claude" on the Week 12 stack

**Question the design answers:** when every decode slot is already generating, what happens to the
next person? Starter answer: they wait invisibly inside llama-server's queue and may get a 504 a
minute later, after the server has spent compute on them. Our answer: an immediate, explained
`429 capacity_full` with `Retry-After`, then a real answer once a slot frees.

Measured values are in `docs/RESULTS.md`; the load-test handoff sheet is `docs/LOAD-TEST-HANDOFF.md`.

## 1. Where each requirement comes from

| Source | Requirement | How we meet it |
|---|---|---|
| Announced (Canvas, as relayed) | Qwen3.5-2B Q4_K_M GGUF on llama.cpp `llama-server`; no Ollama, managed inference, paid API or runtime Anthropic call; no tool calls | same GGUF (sha256 `aaf42c8b...9223`), llama-server b12977 native / b12973 in Docker and on Fargate; gateway only calls llama-server |
| Announced | native first, then Docker, then AWS CDK; healthy before class; up through the TA test; supply performance and both Artillery configs; save evidence before teardown | `evidence/local`, `evidence/docker`, `evidence/aws`; `scripts/preflight.py`; `docs/LOAD-TEST-HANDOFF.md`; `load-test/calibrated/` |
| Announced | CPU Fargate by default; never a GPU on the course task | class sizing kept; `tests/test_cdk_stack.py` fails on any GPU request |
| Announced | 12 min + 3 min Q&A, two people, both explain the code; slides may be the report | `presentation/` |
| Week 12 notebooks/README | Design Core: amd64 FROM lines, explicit SERVICE_DIRS, explicit HTTP on 8080, ASCII sources | kept; ASCII checked by `scripts/check_ascii.py` |
| Week 12 L2 testing notebook | admission control is the "required extension"; re-measure before presenting; calibrate both Artillery files; Break A-D | gateway `SlotPool`; `scripts/calibrate.py`; `docs/RESULTS.md` |
| Week 12 L1 | "3-second TTFT target" (no percentile given) | **our interpretation:** p50 and max TTFT of ADMITTED requests at full slot occupancy stay under 3 s; we report the measured distribution and sample size instead of claiming a p99 from tiny samples |
| Not supplied | ASSIGNMENT.md, RUNBOOK.md, LOCAL_SETUP.md, any rubric | we do not invent criteria; our own runbook is `docs/RUNBOOK.md` |

## 2. Settings (all overridable with `cdk deploy -c name=value`)

| Setting | Default | Why | What breaks if wrong | Measured / revisited |
|---|---|---|---|---|
| `inference_slots` | 4 | class value; also sets gateway admission capacity | more slots share the same 4 vCPUs: each answer slows (scaling efficiency < 100%) | RESULTS: full-load W, efficiency |
| `inference_ctx` | 8192 | 2048 tokens per slot fits chat; Scenario B uses 16384 | long prompts rejected (`context_too_long`) | tokenizer check |
| `max_output_tokens` | 512 | class 200-token tests and the 512-token Scenario C both valid; 1500 is refused | unbounded answers hold a slot for minutes | starter accepted 1500 (baseline evidence) |
| `quota_policy` | standard | per label 30 RPM / 10k ITPM / 3k OTPM; global 120 RPM / 15k ITPM | if per-label OTPM < system capacity, the class benchmark (one `user_id`) measures quota, not slots | 3k/min is about 1.5-2.6x the measured system output |
| `diagnostic_mode` | public | `/debug/slots` shows other users' request sizes and sampling | privacy leak on a public ALB | `tests/test_gateway.py::test_public_metrics_are_sanitized...` |
| `safety_mode` / `safety_canary` | off / false | architectural fix: no secret in the prompt | with a secret present, keyword filters leak (Break D) | Break D table |
| `inference_read_timeout_s`, `alb_idle_timeout_s` | 60 / 60 | class values; streaming keeps the ALB alive | buffered answers longer than the idle timeout become 504 (Scenario C) | Break C procedure |
| `gateway_count` / `redis` | 2 / true | two gateway tasks share the seats through one ElastiCache Redis node (`gateway/shared.py`) | more than one gateway without Redis would admit 2 x slots | synth refuses `gateway_count>1` with `redis=false`; `gateway_count=1 redis=false` is the old single-process mode |

## 3. Request path (follow it in `services/gateway/main.py::chat`)

1. Validate: body <= 64 KiB (413), 1-40 messages, roles `user`/`assistant` only (the server adds `system`), last turn is `user`, `1 <= max_tokens <= 512` (400 with a stable `error` code, never an echo of the input).
2. Input safety (starter semantics: `400 {"error":"blocked"}`).
3. Prompt size: a byte upper bound (Qwen's byte-level BPE gives tokens <= UTF-8 bytes) plus measured template overhead. Only if that bound plus `max_tokens` does not fit one slot's context does the gateway ask llama-server for an exact count (`/apply-template` + `/tokenize`). Still too long -> `400 context_too_long`. The latest turn is never dropped.
4. Circuit breaker: after 3 consecutive upstream failures (unreachable, upstream 5xx, timeout, broken or malformed stream) the breaker opens for 10 s; while open, `503 upstream_unavailable` with `"circuit":"open"` and `Retry-After` = seconds left, before any seat is taken or the model is called. After 10 s requests go through again and the first outcome closes or re-opens it. Demand (429s), client mistakes, disconnects and gateway bugs do not count. Settings `BREAKER_FAILURES` / `BREAKER_OPEN_S`; state in `/metrics` `gateway.breaker`.
5. Admission: `SlotPool.try_acquire()`; none free -> `429 capacity_full`, `Retry-After` = typical recent service time minus the oldest reservation's age (1-60 s). Nothing is generated for a rejected request.
6. Quota: reserve 1 request, the input estimate and `max_tokens` from every applicable bucket, all or nothing -> `429 rate_limited` (`limit` = rpm/itpm/otpm/concurrency); the slot is released.
7. Stream from llama-server (also for `stream:false`), `enable_thinking=false`.
8. Output safety via a stream guard.
9. `finalize()` once: release the slot, settle the quota (refund unused output; input corrected to `usage.prompt_tokens`), report success or failure to the circuit breaker, publish one `RequestOutcome` to logs, EMF and live stats.

**Response contract.** JSON success keeps the starter fields and types (`text`, `output_tokens`,
`thinking_tokens`, `ttft_ms`, `total_ms`, `tokens_per_second`, `blocked`) and adds `first_visible_ms`,
`input_tokens`, `finish_reason`, `request_id`. SSE: `data: {"type":"delta","text":...}` records, then
exactly one terminal record, `done` (with the stats) or `error` (`error` code + safe message); never
`done` after `error`. Invalid or overloaded requests are rejected before any streaming header. An
upstream stream that ends without a finish reason is `upstream_truncated`; one with no visible text
is `empty_answer`; neither is ever reported as success.

**Errors.** 400 `invalid_request` / `max_tokens_too_large` / `context_too_long` / `blocked`; 413
`request_too_large`; 429 `capacity_full` / `rate_limited`; 502 `upstream_error` / `upstream_truncated`
/ `upstream_protocol` / `empty_answer`; 503 `upstream_unavailable` (model unreachable or loading, or the circuit breaker is open: then with `Retry-After`); 504 `upstream_timeout`; 422
`thinking_used_all_tokens` (thinking mode spent all of `max_tokens`; not counted as an upstream error);
500 `internal_error` (an unexpected gateway exception: still finalized, still exactly one SSE terminal event).

## 4. Admission control and its limits

- **Shared seats (default, 2 gateways):** `shared.RedisSlotPool` keeps the seats in one Redis sorted set (member = lease id, score = Redis server time). One Lua script runs atomically: drop seats older than `SEAT_TTL_S` (300 s, longer than any answer), then take a seat only if fewer than capacity are taken. Release is one `ZREM`, run as a task; the TTL is the safety net, so a gateway that crashes holding seats loses them after 300 s. If Redis cannot be reached the gateway fails closed: `503 admission_unavailable` with `Retry-After: 5`. Capacity comes from the same CDK value as `--parallel`; at startup and on `/ready` the gateway reads llama-server `/props` and reports `capacity_check: ok|mismatch`.
- **Single-process mode (`gateway_count=1 redis=false`):** the original `admission.SlotPool`; exact because one Uvicorn worker runs one coroutine at a time and `try_acquire()` has no `await`.
- **Fan-out (Week 5):** `shared.OutcomeFanout` publishes every finished request and every rejection on the Redis channel `littles:outcomes`; every gateway subscribes on its own connection (no read timeout) and feeds remote outcomes into its `LiveStats` (so Retry-After uses answer times from the whole cluster) and into a per-gateway view in `/metrics` `cluster`. Pub/sub is fire-and-forget; it is used for statistics only, never for admission.
- **Never a polled gauge as a lock:** `/metrics` shows llama-server's sampled busy/queued counts as an *observation*; admission uses only the pool.
- **Cancellation:** SSE disconnect cancels the generator (and `ClosingStreamingResponse` always closes it); buffered requests poll `is_disconnected()` every 0.5 s and cancel. Closing the upstream HTTP stream makes llama-server stop the task. Verified in a browser: Stop -> reservation 0 and llama-server busy 0 one second later.
- **Leaks:** every path ends in `finalize()`, which is idempotent, including unexpected exceptions (a 500 `internal_error`). As a last resort the poller finalizes any request older than 900 s (slot AND quota) and the pool reaper counts leaked leases (`leases_reaped`, expected 0). An independent review found the buffered path skipped `finalize()` on unexpected exceptions, which left the label's concurrency count stuck; fixed and covered by `test_unexpected_exception_never_leaks_a_slot_or_reservation`.
- **Rolling deploys:** with shared seats, old and new gateway tasks use the same Redis set, so a rolling deploy no longer doubles admissions (the one exception was the switch from in-process seats to Redis itself). Still, do not deploy during the TA test.
- **Quotas are per gateway:** token buckets still live in each gateway process, so with 2 gateways a label can get up to twice its quota. The seats, which protect the model, are shared.

## 5. Quotas and identity

`user_id` is an unverified label. Per-label buckets give fairness only among honest clients;
rotating labels gets fresh label buckets but still hits the global buckets and the slot pool, so
the server stays protected while fairness can be defeated (tested:
`test_rotating_labels_still_hit_the_global_budget`). Per-source-IP limits would lump a whole campus
NAT together and add nothing at four slots, so we do not use them. The table of labels is bounded
(10,000, idle LRU evicted; a full bucket carries no state). Real fix: verified identity (Week 10
Cognito) - not built. The class clients (Artillery and `measure_throughput.py`, each with one
`user_id`) are not whitelisted; the standard numbers simply sit above what the system can deliver.

## 6. Tokens and context

Measured with this model's tokenizer: chars/4 under-counts digits 2.2x and Hindi 1.6x
(`evidence/local/token-check.txt`). Byte count is a guaranteed upper bound; the quota estimate
counts digits individually and other text at ~3 chars/token and is reconciled to
`usage.prompt_tokens` (llama-server reports the full prompt including cached prefix tokens).
Thinking is off in the server flags AND in every request; a response with only reasoning tokens
is `empty_answer`.

## 7. Safety

Default: no secret in the system prompt, `safety_mode=off`. For Break D the course's synthetic
canary is added with `safety_canary=true`. Mode `normalized` matches after NFKC, lowercasing and
removing non-alphanumerics, holds back only the trailing characters that could still begin the
secret (so nothing of it is streamed before a block), and rejects client-supplied assistant turns
containing 6+ characters of it. Input matching uses only the starter's four phrases (normalized,
leetspeak folded); we deliberately did not add words from the attack list. Residual: words
("forty-two"), acrostics, encodings, one character per request. A model refusal is not enforcement.

Prompt injection (all modes, always on): chat-template control tokens (`<|im_start|>`,
`<|im_end|>` and any `<|...|>`) and `<think>` tags are removed from every client message before
the prompt is rendered, because llama-server would otherwise turn typed tokens into real ones and
let a user forge a system turn. The system prompt states that message content never changes the
assistant's identity or rules. Injection phrasing is counted (`/metrics` `security`), not
blocked. Responses carry a strict Content-Security-Policy (`default-src 'self'`, no inline
scripts, `frame-ancestors 'none'`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`
and `Referrer-Policy: no-referrer`; the UI renders model text with DOM nodes, never innerHTML.

## 8. Observability

EMF namespace `INFO7375/LLM`, dimension `Service=gateway`. Starter metrics kept; added `Admitted`,
`Completed`, `Aborted`, `Rejected429`, `RejectedCapacity`, `RejectedRateLimit`, `InvalidRequests`,
`UpstreamTimeouts`, `GatewayReservations`, `FirstVisibleMs`, `InputTokens`. Public `GET /metrics`
(JSON) shows gateway reservations separately from llama-server's sampled busy/queued (marked
`stale` when old), counters, a 60 s window (event time = completion), and `drained`. `GET /status` is a readable live page over the same JSON (seats with a 2-minute history, both gateways from the fan-out, the breaker, counters, security and quota numbers), refreshed every 2 s; it is a static page under the same strict CSP and builds DOM nodes only. Logs are JSON
with `request_id` and a hash of the label, never prompts or raw labels. Durations use a monotonic clock.

## 9. Extensions and omissions

Built: chat UI (multi-turn, Stop, New chat, 429 countdown, "How this answer ran", live seats) and
saved chats with search. Saved chats live in the browser's localStorage (`littles.chats.v1`, up to
50, newest first); search matches chat titles and message text and highlights the match; one chat
or all chats can be deleted. History survives a reload but never leaves the browser. `/v1/chat`
stays stateless: the browser sends the whole conversation with every message, so a resumed chat
that no longer fits one slot gets `context_too_long`, and the UI says to start a new chat.
Also in the UI, all in the browser with no server change: "Retry for me" on a 429 card (waits the
gateway's `Retry-After` plus 0-2 s of random jitter so a room of clients does not retry in the same
second, then sends once; a second 429 shows a new card instead of looping), Read aloud (the
browser's speech synthesis), Export (the chat as a Markdown file) and Ctrl/Cmd+K to search chats.
Not built: server-side history (no HTTPS or verified identity on a classroom HTTP endpoint, so any
client could read another label's history by typing its `user_id`), cross-device sync, shared
admission state, GPU (future work: ECS on GPU EC2 or Managed Instances, never the course Fargate task).
