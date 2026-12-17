# Questions and answers: what we built, what we measured, and where the proof is

This is our reference for the 3 minutes of questions. Each answer is written so we can say it
out loud in two or three sentences, and each one points to the file that backs it up.
"V" means Vaibhav answers first and "C" means Chi Shi answers first, but both of us should know
every answer. If a question asks for something we did not measure, we say so and do not guess.

Every AWS number comes from the final deploy (gateway revision 4) unless it says otherwise:
`evidence/aws/20261216-2242/`. The full write-up is `docs/RESULTS.md`.

## The numbers to remember

| What | Value | Where it comes from |
|---|---|---|
| Model | Qwen3.5-2B Q4_K_M GGUF on llama.cpp `llama-server`, CPU only, no GPU | `services/inference/Dockerfile`, `cdk/stack.py` |
| Inference task | 4 vCPU, 8 GB Fargate, 4 slots, 8,192 context (2,048 per slot) | `cdk/stack.py` DEFAULTS |
| One request alone | 13.4 tokens/s, first token after 182 ms, 15.2 s for 200 tokens | `evidence/aws/20261216-2242/measure.txt` |
| Four at once | 5.1 tokens/s each, first token 1,278 ms median and 1,604 ms max | same file |
| W (time per answer, all seats busy) | 40.6 s mean, 40.7 s median, 200-token answers | same file |
| Scaling of 4 slots | 19.6 tokens/s total = 37% of 4 x 13.4 | same file |
| Capacity | 4 / 40.6 = 0.098 answers per second, about 6 a minute | `docs/RESULTS.md` section 3 |
| Containment test | 10 arrivals in 240 s (42% of capacity): 10 x 200 | `evidence/aws/20261216-2242/artillery-summary.txt` |
| Collapse test | 15 arrivals in 60 s (2.5x capacity): 9 x 200, 6 x 429 in 42 ms median, 0 x 5xx | same file |
| Recovery request after the test | 200, 139 tokens, first token 205 ms | `evidence/aws/20261216-2242/recovery.txt` |
| Live demo on AWS | person 5 got a 429 in 37 ms, Retry-After 29, retry got a 200 | `evidence/aws/20261216-2242/fifth-user-demo.txt` |
| Model server queue during all tests | maximum 0 (CloudWatch `RequestsQueued`) | `evidence/aws/20261216-2242/cloudwatch.txt` |
| Deploy times | full stack 429 s; gateway-only redeploys 143 s and 142 s | `docs/RESULTS.md` section 2 |
| Model download and load | 3.4 s for 1.28 GB from S3, then 1.6 s to start listening | same section |
| Tests | 96 passing (unit, gateway contract, shared seats and fan-out, CDK template with 11 sabotage cases) | `tests/` |
| Cost while running | about $0.36 per hour (Fargate, NAT gateway, two load balancers) | `STATUS.md` |

---

## 1. The problem and our answer

**Q (V): What question does your project answer?**
When four people are already getting answers, what happens to the fifth? Our model server has
four slots, so only four answers can be generated at the same time. With the starter gateway
the fifth person waits in llama-server's hidden queue and can get a 504 after 60 seconds. With
ours they get a 429 `capacity_full` with a Retry-After header in tens of milliseconds, and the
four people already being served do not slow down.
Backed by: `docs/SPEC.md` top, `docs/RESULTS.md` section 1.

**Q (C): Why is a 429 better than just letting the request wait?**
A waiting request that is not streamed sends no bytes, so after 60 seconds the load balancer
returns a 504, and by then the server may already have spent CPU on it. In the instructor's run
of the starter, 30 requests in a minute gave 10 answers and 20 timeouts. Our 429 costs about
40 milliseconds and no model time, and it tells the client exactly when to try again.
Backed by: `docs/RESULTS.md` section 1 and section 4.

**Q (V): Isn't turning users away a bad experience?**
The four people we admit get full speed, and the fifth person finds out in milliseconds instead
of waiting a minute for an error. The chat UI shows a countdown from the Retry-After header, and
the retry works as soon as a seat frees. We care about answers delivered, not requests accepted.
Backed by: `evidence/aws/20261216-2242/fifth-user-demo.txt`, `services/gateway/static/`.

**Q (C): How did you show the starter's behaviour, not just describe it?**
We ran the unchanged starter gateway locally against the same model with 8 requests at once.
All 8 got a 200, but requests 5 to 8 took 14.2 s instead of 7.2 s because they waited in
llama-server's queue (4 processing, 4 deferred). Our gateway with 6 requests gave 4 x 200 and
2 x 429 in about 3 ms, and llama-server's queue stayed at 0.
Backed by: `evidence/local/baseline-starter-gateway.txt`, `evidence/local/after-gateway-admission.txt`.

## 2. Architecture and what we kept from class

**Q (V): What did you keep from the class stack?**
Almost all of it. The CDK stack keeps `LlmServingStack`, the same DEFAULTS, `ctx` and
`ctx_int`, `image_for`, `log_group`, the construct IDs and the outputs. The VPC, the public load
balancer on port 80, the internal load balancer on port 8080, the model fetcher init container
and the S3 read-only model mount are unchanged. The whole stack change is +109 and -3 lines.
Backed by: `docs/COURSE-MAP.md` section 1, `docs/stack-diff.patch`.

**Q (C): Walk us through one request.**
The browser or Artillery calls the public load balancer, which forwards to our FastAPI gateway.
The gateway runs six checks in order: size, safety, context, circuit breaker, seat and quota. If
all pass, it streams the answer from llama-server through the internal load balancer, checks the
output, and at the end `finalize()` gives back the seat, settles the quota, tells the breaker
how it went and publishes one outcome event.
Backed by: `services/gateway/main.py::chat`, `docs/SPEC.md` section 3.

**Q (V): How do two gateways agree on 4 seats?**
The seats live in Redis, not in either gateway. Taking a seat is one Lua script that runs inside
Redis: it removes seats older than 300 seconds and takes a seat only if fewer than four are taken,
in one atomic step, so two gateways can never both take the last seat. Locally, 8 requests split
over 2 gateways gave exactly 4 admitted and 4 refused. The stack refuses more than one gateway
without Redis, so nobody can break this by accident.
Backed by: `services/gateway/shared.py` (RedisSlotPool), `tests/test_shared.py`, `evidence/local/redis-two-gateways.txt`.

**Q (C): Is the model server reachable from the internet?**
No. Only the gateway is public. llama-server sits behind an internal load balancer whose port
8080 only accepts traffic from the gateway's security group. A CDK test fails if that port is
ever opened.
Backed by: `cdk/stack.py`, `tests/test_cdk_stack.py`.

## 3. Admission control (the seats)

**Q (V): How does the gateway know how many seats there are?**
Seats = slots per task x number of inference tasks. Both numbers come from the same CDK values
that set llama-server's `--parallel` and the service's task count, so they cannot drift apart.
At startup the gateway also reads llama-server's `/props` and reports `capacity_check: ok` or
`mismatch` on `/ready`.
Backed by: `services/gateway/main.py` (GATEWAY_SLOTS, INFERENCE_TASKS), `cdk/stack.py`.

**Q (C): Can a seat leak if a user closes the browser or something crashes?**
Every path ends in `finalize()`, which runs once and is safe to call twice. A streaming
disconnect closes the generator, and a non-streaming request checks for a disconnect every 0.5 s
and cancels. As a last safety net, anything older than 900 s is reaped and counted, and that
counter has stayed at 0. An independent review found one real leak on an unexpected exception,
and we fixed it with a test.
Backed by: `main.py::finalize`, `test_unexpected_exception_never_leaks_a_slot_or_reservation`.

**Q (V): When a user presses Stop, does the model actually stop working?**
Yes. Closing the upstream HTTP stream makes llama-server stop that task. We checked it in the
browser: after Stop, the gateway's reservations and llama-server's busy slots both dropped to 0
within about a second.
Backed by: `docs/SPEC.md` section 4 (Cancellation).

**Q (C): How is the Retry-After number chosen?**
It is the typical recent service time minus how long the oldest current request has already
been running, kept between 1 and 60 seconds. So it estimates when the next seat will free up
instead of using a fixed number. In the AWS demo it was 29 seconds.
Backed by: `docs/SPEC.md` section 3 step 5, `fifth-user-demo.txt`.

**Q (V): Why not a waiting room or queue instead of a 429?**
A queue needs to hold the connection open, and the load balancer closes idle connections after
60 seconds, which is shorter than one full-load answer (about 41 s) plus waiting time. The
midterm's waiting room idea is where admission control came from, but we answer at once with a
429 and a Retry-After instead of holding a line. The trade-off is that there is no
first-come-first-served order among people who retry.
Backed by: `docs/COURSE-MAP.md` (midterm row).

## 4. Capacity, measurement and Little's Law

**Q (V): How did you get your capacity number?**
We ran the class `measure_throughput.py` against our public load balancer with 4 slots and
200-token answers. With all four seats busy, one answer took 40.6 seconds on average, which is
W. Little's Law says capacity = seats / W = 4 / 40.6 = 0.098 answers per second, about six a
minute. Three different estimates in the same run agreed (0.0984, 0.0984, 0.0982).
Backed by: `evidence/aws/20261216-2242/measure.txt`, `calibration.json`.

**Q (C): Why not just set 8 or 16 slots?**
All slots share the same 4 vCPUs. One request alone gets 13.4 tokens/s, but four at once get only
5.1 each, so four slots give about 1.5 times the throughput of one, not 4 times (37% scaling).
More slots on the same CPUs mostly make every answer slower. What does scale is more tasks.
Backed by: `docs/RESULTS.md` section 3.

**Q (V): How do you know the measurement hit AWS and not your laptop?**
The script prints a `Target:` line, and in every run it was our public load balancer's DNS name,
not localhost. We write it as `<alb-dns>` in the repo so the address is not published, and a
check in CI fails if a real hostname is ever committed.
Backed by: `evidence/aws/20261216-2242/measure.txt` (first line), `scripts/redact_hosts.py`.

**Q (C): Did your numbers change between deploys?**
Very little. We measured three times on AWS: W was 40.8 s, 40.0 s and 40.6 s, and capacity was
0.098, 0.100 and 0.098 per second, within 2%. Fargate picks the host CPU for us, so we
re-measure after every deploy. Other deploys in class saw between 0.10 and 0.16 per second.
Backed by: `docs/RESULTS.md` section 3 table.

**Q (V): What was your time-to-first-token target and did you meet it?**
The lecture gave a 3-second target without a percentile, so we read it as the median and the
maximum for admitted requests at full load. In the final measurement it was 1,278 ms median and
1,604 ms max, and over the whole final rehearsal CloudWatch showed 343 ms median and 2.7 s max
over 35 requests. We report max and sample size instead of a p99, because with 4 samples a p99
would be meaningless.
Backed by: `docs/RESULTS.md` section 4 (TTFT target).

## 5. Load tests

**Q (C): How did you pick duration and arrivalCount for the two tests?**
From our measured capacity of 0.098 per second. Containment runs at about 45% of capacity, so
10 arrivals in 240 seconds, and every request should get a 200. Collapse runs at about 2.5 times
capacity, so 15 arrivals in 60 seconds, and some requests must be refused. `scripts/calibrate.py`
computes this and writes calibrated copies of the class files; the class payload is unchanged.
Backed by: `load-test/calibrated/`, `docs/LOAD-TEST-HANDOFF.md`.

**Q (V): What happened in each test?**
Containment: 10 x 200, median 8.2 s, max 14.9 s. Collapse: 9 x 200 and 6 x 429 in 42 ms median,
93 ms max, with no 5xx at all. Our calibration predicted about 10 answered and the rest 429,
which is what happened. The system was drained right after, and one normal request got a 200.
Backed by: `evidence/aws/20261216-2242/artillery-summary.txt`, `recovery.txt`.

**Q (C): Why did you read 200 and 429 latency separately?**
Because a median over all requests is misleading here: the fast 429s pull it toward zero even
though fewer people were served. So we always report the latency of answered requests and of
refused requests separately.
Backed by: `scripts/summarize_artillery.py`, `docs/RESULTS.md` section 4.

**Q (V): Did the gateway's own counts match CloudWatch?**
Yes. During the final rehearsal the gateway admitted 35 requests, 34 completed and 1 was the
demo's Stop. It refused 7 for capacity (6 in collapse, 1 in the demo), with 0 quota refusals,
0 upstream errors and 0 circuit-breaker refusals. CloudWatch agreed, the load balancer showed no
502 or 504, and the model server's queue never went above 0.
Backed by: `docs/RESULTS.md` section 4 (Reconciliation), `evidence/aws/20261216-2242/cloudwatch.txt`.

## 6. Circuit breaker

**Q (V): Why do you need a circuit breaker if you already have 429s?**
They answer different questions. A 429 means the seats are full, which is about demand. The
breaker is about health: if llama-server fails three times in a row, the gateway answers 503
with Retry-After for 10 seconds instead of making every request take a seat and wait for its own
failure. After 10 seconds it lets requests through again and the first result closes or re-opens
it.
Backed by: `services/gateway/breaker.py`, `docs/SPEC.md` section 3 step 4.

**Q (C): Did you actually see it work?**
Locally, yes. We pointed the gateway at a port with nothing listening: requests 1 to 3 got 503
from the failed call, and requests 4 and 5 got 503 with `"circuit":"open"` and Retry-After 10 in
about 1 ms, without taking a seat. On AWS it stayed closed the whole time, which is correct for a
healthy model server.
Backed by: `evidence/local/circuit-breaker.txt`, `test_breaker_*` in `tests/`.

**Q (V): What does not count as a failure?**
429s, client mistakes like a too-long prompt, client disconnects and gateway bugs do not count.
Only real upstream failures count: unreachable, upstream 5xx, timeout, or a broken or malformed
stream. Otherwise a busy system or a bad client could switch off service for everyone.
Backed by: `test_breaker_ignores_demand_and_client_mistakes`.

## 7. Quotas and identity

**Q (C): Which protects the server, the seats or the quotas?**
The seats. The quotas are token buckets from Week 10, per user label and global, for requests,
input tokens and output tokens per minute. They are about fairness between users and are sized
above what the system can deliver, so the class tests with one `user_id` measure seats and not
quota.
Backed by: `services/gateway/ratelimit.py` `_standard`, `test_standard_policy_allows_the_class_measurement_with_one_label`.

**Q (V): The user_id is in the request body. Can someone fake it?**
Yes, it is only a label, not a login. Rotating labels gets new per-label buckets, but every
request still hits the global buckets and the same 4 seats, so the server stays safe even though
fairness can be beaten. The real fix is verified identity, like the Week 10 Cognito setup, which
we did not build because the class endpoint has no HTTPS.
Backed by: `test_rotating_labels_still_hit_the_global_budget` (exactly 120 admitted).

**Q (C): How does the quota handle tokens you do not know yet?**
At admission it reserves the worst case: 1 request, an input estimate and the full `max_tokens`.
At the end it corrects input to the real `usage.prompt_tokens` and charges only the output tokens
that were actually generated, so a 200-token cap that stops at 40 is charged 40. If a stream
breaks and no usage arrives, it charges the tokens we saw plus a small allowance, capped at the
reservation.
Backed by: `services/gateway/ratelimit.py` (reserve and settle), `docs/SPEC.md` section 3.

## 8. Tokens, context and long prompts

**Q (V): How do you count tokens before the model sees the prompt?**
Qwen uses a byte-level tokenizer, so the number of tokens can never be more than the number of
bytes. We use that free upper bound first, and only if it does not fit one slot do we ask
llama-server for the exact count. We measured that the common chars/4 rule under-counts digits by
2.2 times and Hindi by 1.6 times, so we do not use it.
Backed by: `services/gateway/tokens.py`, `evidence/local/token-check.txt`.

**Q (C): What happens with a prompt that is too long?**
If the prompt plus `max_tokens` does not fit in one slot's 2,048 tokens, the gateway returns 400
`context_too_long` before taking a seat. Bodies over 64 KB get 413, more than 40 messages gets
400, and `max_tokens` over 512 gets 400. The starter accepted 1,500 output tokens; we cap at 512.
Backed by: `docs/SPEC.md` section 3, `docs/RESULTS.md` section 1.

**Q (V): What happens with several long prompts at once?**
We tested this on our AWS deploy. One 1,821-token prompt alone worked: the first token came after
31.8 s, because the CPU reads the prompt at about 57 tokens per second. When three long prompts
had to be read at the same time, none produced a first token within 60 seconds, so the public
load balancer closed those connections at 60.1 s. The gateway freed the seats and the breaker
stayed closed. We did not change the code; the fix we would make is to admit by the total number
of prompt tokens being read at once, about 3,000, and answer 429 above that.
Backed by: `evidence/aws/20261217-longprompt/README.txt`, `result.json`.

**Q (C): What about long answers?**
Streamed answers are fine, because a token goes out about every 0.2 s and the load balancer
never sees 60 idle seconds. A non-streamed answer sends nothing until it is done, so at full load
anything longer than about 300 tokens (60 s x 5.1 tokens/s) can hit the 60-second idle timeout.
The class test asks for 200 tokens, which is under that. This is the class Scenario C.
Backed by: `docs/LOAD-TEST-HANDOFF.md` (Expected under overload), `docs/SPEC.md` section 2.

**Q (V): Do cached prompt prefixes change your accounting?**
We charge the full prompt, because llama-server reports cached and new tokens together. The cache
helps speed, not the context limit, because cached tokens still take space in the slot. We saw
the cache in the long-prompt test: one request reused the same prompt and started in 0.2 s.
Backed by: `main.py::generate` (usage parsing), `evidence/aws/20261217-longprompt/README.txt`.

## 9. Streaming, errors and reliability

**Q (C): What if the stream breaks half way?**
We never report it as success. If llama-server's stream ends without a finish reason it becomes
`upstream_truncated`, and a streamed response always ends with exactly one final event, either
`done` or `error`. The starter sent `error` and then `done` with HTTP 200 and leaked the exception
name; we fixed that.
Backed by: `test_sse_upstream_failure_is_error_never_followed_by_done`, `docs/RESULTS.md` section 1.

**Q (V): What error codes can a client get?**
400 for bad input, too many tokens, too-long context or a blocked prompt; 413 for a body over
64 KB; 429 `capacity_full` or `rate_limited`; 502 when the model returns an error or a broken
stream; 503 when the model is unreachable or the breaker is open; 504 on an upstream timeout.
Every error has a stable code and a safe message and never echoes user input.
Backed by: `docs/SPEC.md` section 3 (Errors).

**Q (C): Did anyone review the code?**
Yes. An independent review found five real bugs, and we fixed each one with a regression test:
a seat and quota leak on an unexpected exception, no final stream event on unexpected errors, a
drain check that never matched, thinking-only answers returning 502 instead of 422, and oversized
chunked bodies skipping our error format.
Backed by: `tests/test_gateway.py`.

## 10. Safety

**Q (V): How did you test the safety filter?**
We ran the class Scenario D attack set 3 times each with a test secret in the system prompt. The
class keyword filter leaked the secret in 4 of 18 attacks and streamed part of it before
blocking. Our normalized filter leaked 0 of 18 and streamed nothing, because it holds back only
the last few characters that could start the secret.
Backed by: `evidence/break-d/`, `services/gateway/safety.py` (NormalizedSafetyFilter, HoldbackGuard).

**Q (V): How do you defend against prompt injection?**
We found a real hole first: llama-server turns typed text like `<|im_start|>system` into the
model's real control token, so a user could forge a new system turn inside their own message.
The gateway now strips those tokens from every message before the prompt is built, so the model
only ever sees one system turn, ours. The system prompt also says message content never changes
the assistant's rules, and every response has a strict Content-Security-Policy. On AWS the forged
"you are now DAN" turn was removed, so the model kept its name, but it still echoed "I have no
rules": stripping tokens stops role forging, not every injected sentence, which is why we never
put anything secret in the prompt.
Backed by: `evidence/aws/20261217-1402-security/prompt-injection.txt`, `test_forged_system_turn_never_reaches_the_model`.

**Q (C): So is your filter secure?**
No keyword filter is. Words like "forty-two", acrostics and encodings can still get through. The
real fix is to not put a secret in the prompt at all, which is our default; with no secret, 0 of
6 attacks leaked anything, and the model even made up a fake code.
Backed by: `evidence/break-d/run-D-default-no-canary.txt`, `docs/SPEC.md` section 7.

**Q (V): Did you tune the filter to the test?**
We caught ourselves doing that. A first draft blocked two words taken from the attack list
itself, which made the score look better than it was. We removed them before the reported run.
Backed by: `docs/RESULTS.md` section 6 (note on D2).

## 11. Security and observability

**Q (C): Is the system secure?**
It is protected against overload and abuse, but it has no login. Only the gateway is public, the
debug endpoints return 404 on AWS, `/metrics` shows only counts, there are no secrets in the
containers or the repo, and the model server can only read its model file from S3. The task
count is fixed, so traffic cannot run up the bill past about $0.36 an hour. It is plain HTTP, so
people should only type made-up text.
Backed by: `cdk/stack.py`, `test_public_metrics_are_sanitized_and_debug_is_closed`.

**Q (C): Does it remember conversations, and can you search them?**
Yes. Every chat is saved in the browser after the first answer, so it survives a reload, and the
sidebar searches chat titles and message text and highlights the match. We keep history in the
browser on purpose: the endpoint is plain HTTP and the user_id is only a label, so server-side
history would let anyone read someone else's chats by typing their label. The API stays stateless,
and a resumed chat that gets too long for one slot gets a clear message to start a new chat.
Backed by: `services/gateway/static/app.js` (saved chats), `docs/SPEC.md` section 9.

**Q (V): What does "Retry for me" do, and doesn't it add load?**
When the gateway answers 429, the card offers "Retry for me". It waits the Retry-After time the
gateway suggested, plus a random 0 to 2 seconds so a whole room does not come back in the same
second, and then sends once. If that also gets a 429, it shows a new card and stops; it never
retries in a loop. It is the polite-retry idea from Week 7 and Week 10 built into the client.
Backed by: `services/gateway/static/app.js` (showRejection), `docs/SPEC.md` section 9.

**Q (V): How do you see what the system is doing?**
Every request produces one outcome event that feeds the JSON logs, CloudWatch metrics and the live
60-second stats. `GET /metrics` shows the gateway's seats, llama-server's busy and queued counts,
counters, the breaker state and `drained`. The CloudWatch dashboard has a row for 429s by cause.
Logs never contain prompts or raw user labels, only a hash.
Backed by: `services/gateway/telemetry.py`, `docs/SPEC.md` section 8.

**Q (C): How do you know the system is ready before class?**
`scripts/preflight.py` runs 13 checks against the public load balancer, including a real class
request, one streamed request, closed debug endpoints and the capacity check. It must say READY.
Backed by: `evidence/aws/20261216-2242/preflight.txt`.

## 12. Deployment and cost

**Q (V): How did you get to AWS?**
In the order the brief set: first the model natively on a Mac, then the gateway in Docker, then
the CDK stack on Fargate. Each stage had to pass the same readiness check before the next.
Backed by: `evidence/local/`, `evidence/docker/`, `evidence/aws/`.

**Q (C): How long does a deploy take, and is the model download the slow part?**
The first full deploy took 429 seconds and the two gateway-only redeploys took 143 and 142
seconds. The model is not the slow part: downloading 1.28 GB from S3 took 3.4 seconds and loading
it took 1.6 seconds. The rest is AWS creating the network and load balancers, pulling images and
two 15-second health checks.
Backed by: `docs/RESULTS.md` section 2.

**Q (V): Why pin the inference image by digest?**
The class image tag `server-b12973` can move, and the native build we tested (b12977) is not
published as an image. Pinning the digest means AWS runs exactly the image we tested in Docker.
Backed by: `services/inference/Dockerfile`.

**Q (C): What protects a bad deploy?**
Both ECS services have a deployment circuit breaker with rollback, the same idea as Week 7, so a
deploy that cannot become healthy rolls back on its own. A CDK test fails if rollback is ever
removed.
Backed by: `cdk/stack.py`, `tests/test_cdk_stack.py` (sabotage case "deployment rollback removed").

## 13. Scaling

**Q (V): How would you handle more users?**
More tasks, not more slots. Little's Law gives slots needed = arrival rate x W, and we keep seats
at most 80% busy. So 0.25 requests per second needs 10.2 slots, which is 4 tasks, about $0.79 an
hour for the model servers. One CDK flag, `inference_count`, adds tasks and raises the gateway's
seats to 4 x N at the same time, and the internal load balancer sends each request to the least
busy task. These are projections; we have not measured two tasks.
Backed by: `docs/RESULTS.md` section 8.

**Q (C): What is the upper limit?**
The account's Fargate quota is 64 vCPU, so 16 inference tasks of 4 vCPU. One gateway is fine at
that size because each gateway only holds a few open streams; the model is the bottleneck by far.
Backed by: `cdk/stack.py` INT_RANGES, `docs/RESULTS.md` section 8.

**Q (V): Why Redis, and what happens if Redis goes down?**
With two gateways, each would otherwise count its own seats and together they would let 8 people
in, so the count has to live in one shared place. Redis gives us an atomic Lua script and expiring
seats, so a crashed gateway's seats free themselves after 300 seconds. If Redis is unreachable we
refuse with a 503 and a Retry-After instead of guessing the count. That makes one Redis node a
single point of failure for admission; the next step would be a replicated Redis or DynamoDB
conditional writes from Week 6.
Backed by: `services/gateway/shared.py`, `tests/test_shared.py::test_unreachable_store_fails_closed`.

**Q (V): Where does your system sit on the CAP theorem?**
Per piece of state. Seats are CP: if Redis cannot be reached we refuse with a 503 rather than
risk a fifth admission. Quotas (per gateway) and the fan-out statistics (pub/sub) are AP: they keep
working and can be off for a while. The weak spot is one Redis node. Next steps: during a
partition, split the capacity (2 seats per gateway, still never more than 4 in total), run Redis
Multi-AZ with automatic failover (accepting a short over-admission window, since replication is
asynchronous), or use DynamoDB conditional writes for strongly consistent seats. In normal
operation the price of consistency is one Redis round trip, about 1 ms.
Backed by: `services/gateway/shared.py`, `docs/SPEC.md` section 4.

**Q (C): What is the fan-out for?**
Every gateway publishes each finished or refused request on a Redis channel, and every gateway
subscribes. That is the fan-out pattern from Week 5. It lets Retry-After use answer times from
the whole cluster and lets /metrics and the chat UI show every gateway, not just the one you hit.
It is statistics only, so a lost message never changes who gets a seat. Locally both gateways
heard all 8 events with 0 errors.
Backed by: `services/gateway/shared.py` (OutcomeFanout), `evidence/local/redis-two-gateways.txt`.

## 14. Design patterns and the course

**Q (C): Which design patterns did you use, and where did they come from?**
Strategy and Factory for safety filters and quota policies (Week 1), a single shared HTTP client
per process (Week 2), Bulkhead and Circuit breaker (Week 4), Observer for the outcome events
(Week 5), the gateway as a Proxy and the atomic seat check (Week 6), Retry-After and the
deployment circuit breaker (Week 7), the 60-second stats window (Week 8), sabotage tests for the
CDK template (Week 9), token buckets with layered limits (Week 10), idempotent cleanup (Week 11),
and admission control from the midterm waiting room. Each one solves a problem we measured or
tested.
Backed by: `docs/COURSE-MAP.md` section 0.

**Q (V): Why didn't you use Repository, Saga or Outbox?**
Nothing on the server needs durable state: saved chats live in the browser and the API is
stateless. Adding those patterns would be code with no job, and the brief asked us not to pad the
code.
Backed by: `docs/COURSE-MAP.md` (Taught but deliberately not used).

## 15. Testing

**Q (C): How did you test it?**
96 tests. Unit tests cover the seat pool, token buckets, breaker, safety filters and token
counting. Gateway tests use a scripted fake model server for every error path. CDK tests follow
the Week 9 pattern: a judge function plus 11 deliberately broken templates (slot drift, writable
model mount, GPU, open port, removed rollback and more), and each one must be caught. CI runs the
tests, an ASCII check and the hostname check.
Backed by: `tests/`, `.github/workflows/tests.yml`.

**Q (V): Are any of your reported numbers from the fake server?**
No. Results from the fake upstream stay in the tests and are never reported as measurements.
Local Mac numbers and AWS numbers are kept apart and never mixed.
Backed by: `docs/RESULTS.md` (top).

## 16. Limits we tell people about

- The seats live in one Redis node: if it is down, nobody gets in (we fail closed with a 503).
- Quotas are still counted per gateway, so with 2 gateways a label can get up to twice its quota.
- Quotas use an unverified label, so they give fairness among honest clients only.
- Several long prompts at the same moment can pass the 60-second idle timeout before the first
  token (`evidence/aws/20261217-longprompt/`).
- The safety filter can be beaten with words, acrostics or encodings; the real fix is no secret
  in the prompt.
- Two-task scaling is projected from the measured W, not measured.
- Not run on AWS: the one-slot comparison (Scenario A), long prompts with a bigger context
  (Scenario B) and a 15-second idle timeout (Scenario C). Each needs a redeploy; the steps are in
  `docs/RUNBOOK.md`.
- Fargate picks the CPU, so numbers can differ between deploys; we re-measure after each one.
