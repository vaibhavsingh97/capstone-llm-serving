# Little's: the INFO7375 Week 12 LLM-serving stack, extended

Team: Vaibhav Singh and Chi Shi. Northeastern INFO7375 Systems Design, Fall 2026 capstone.

Little's is a chat assistant on the INFO7375 Week 12 `capstone-llm-serving` stack (Python CDK +
FastAPI gateway + llama-server running Qwen3.5-2B Q4_K_M on CPU Fargate). We extended it to answer
one question:

> **When four people are already generating answers, what happens to the fifth?**
>
> Starter: the fifth waits inside llama-server's hidden queue, possibly until the ALB returns a 504
> after the server has spent its compute anyway. Ours: an immediate `429 capacity_full` with
> `Retry-After`, nothing generated, and a real answer as soon as a slot frees.

Every answer comes from the class GGUF on llama-server. No other model, no paid API, no tool calls.

## Five-minute reviewer path

1. **Start at `cdk/stack.py`.** Same `LlmServingStack`, names, `DEFAULTS`, construct IDs and outputs as
   the starter; `docs/stack-diff.patch` is the whole change (+141/-5). The key line: the gateway gets
   `GATEWAY_SLOTS = ctx("inference_slots")`, the same value as llama-server's `LLAMA_PARALLEL`.
2. **Follow a request:** public ALB :80 -> `services/gateway/main.py::chat` (steps 1-9 in its
   docstring) -> `breaker.py::CircuitBreaker.allow` -> `admission.py::SlotPool.try_acquire` -> `ratelimit.py::TokenBudgetLimiter.reserve` ->
   `main.py::generate` -> internal ALB :8080 -> llama-server `/v1/chat/completions` -> `main.py::finalize`.
3. **See the evidence:** `docs/RESULTS.md` (before/after, AWS measurements, Artillery, Break A-D),
   `docs/LOAD-TEST-HANDOFF.md` (one screen for the load test), `docs/COURSE-MAP.md` (what came from which week).
4. **Reproduce locally** (below) or hit the deployed URL in `docs/LOAD-TEST-HANDOFF.md`.

## Layout

```
cdk/                     app.py, stack.py (all SPEC values, overridable with -c)
services/gateway/        main.py (request path), admission.py, breaker.py, ratelimit.py, safety.py,
                         shared.py (Redis seats + fan-out), telemetry.py, tokens.py, static/ (chat UI: saved chats, search, retry for me, read aloud, export; /status live dashboard; no build step)
services/inference/      pinned llama.cpp server image (b12973) + entrypoint (unchanged flags)
services/model_fetcher/  init container, S3 -> task volume (unchanged)
scripts/                 seed.py, measure_throughput.py, break_scenarios.py (class)
                         preflight.py, fifth_user_demo.py, calibrate.py, summarize_artillery.py,
                         token_check.py, check_ascii.py, redact_hosts.py (ours)
load-test/               class YAML files + prompts.csv (unchanged); calibrated/ = generated copies
tests/                   unit, gateway contract (fake upstream), CDK template + sabotage
docs/                    SPEC, COURSE-MAP, RESULTS, LOAD-TEST-HANDOFF, TA-SUBMISSION, RUNBOOK, diffs
presentation/            offline deck (slides.html, slides.pdf), word-for-word SCRIPT.md, Q&A
evidence/                raw outputs by stage (private/ is git-ignored)
```

## Setup

Requirements found on our machine (2026-12-16): macOS on Apple M3 Pro, Python 3.12 via `uv`,
Docker 29, Node 24 with AWS CDK CLI 2.1149 and Artillery 2.0.34, AWS CLI 2.34,
Homebrew `llama-server` build 12977.

```bash
cd capstone-llm-serving
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r services/gateway/requirements.txt -r cdk/requirements.txt \
    -r scripts/requirements.txt pytest pytest-asyncio
.venv/bin/python -m pytest -q            # 96 tests, no network, no AWS
.venv/bin/python scripts/check_ascii.py
```

Model (kept out of Git and Docker contexts):
`hf download unsloth/Qwen3.5-2B-GGUF --include "*Q4_K_M*" --local-dir models/`
(we used revision `f6d5376b`, sha256 `aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223`, 1,280,835,840 bytes).

## Run it: native model, then Docker gateway

```bash
# Terminal 1 - Stage A: the model, natively (same flags as the cloud container)
llama-server --model models/Qwen3.5-2B-Q4_K_M.gguf --host 127.0.0.1 --port 8080 \
  --parallel 4 --ctx-size 8192 --metrics --jinja --temp 0.7 --top-p 0.8 --top-k 20 --min-p 0.0 \
  --chat-template-kwargs '{"enable_thinking":false}'

# Terminal 2 - Stage B: the gateway in Docker (reaches the host through host.docker.internal)
docker compose up --build -d gateway
.venv/bin/python scripts/preflight.py --url http://127.0.0.1:8000        # expect READY
.venv/bin/python scripts/fifth_user_demo.py --url http://127.0.0.1:8000  # expect DEMO PASSED
open http://127.0.0.1:8000/                                              # the chat UI
```

Expected signals: `/ready` -> `{"status":"ready","inference":"ok","capacity_check":"ok"}`; with four
long requests running, a fifth returns `429 {"error":"capacity_full", ...}` with `Retry-After`, and
`GET /metrics` shows `reservations_in_use: 4`, llama-server `requests_deferred: 0`.

## Deploy (AWS CDK)

```bash
# one time: upload the model to YOUR private bucket (class script)
python3 scripts/seed.py --file models/Qwen3.5-2B-Q4_K_M.gguf --bucket <your-bucket> --key models/Qwen3.5-2B-Q4_K_M.gguf
# set model_bucket in cdk/cdk.json (ours: info7375-models-vaibhavsingh), then:
cd cdk
export PATH="$PWD/../.venv/bin:$PATH"      # python3 with aws-cdk-lib for `app.py`
cdk synth > /dev/null && echo "synth OK"
cdk diff LlmServingStack
cdk deploy LlmServingStack                 # about 5-10 minutes; we used --require-approval never after reviewing the diff
cd ..
get_out() { aws cloudformation describe-stacks --stack-name LlmServingStack \
  --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
cat > info7375.env << EOF
export ALB_DNS=$(get_out PublicAlbDns)
export CLUSTER=$(get_out ClusterName)
export GATEWAY_SERVICE=$(get_out GatewayServiceName)
export INFERENCE_SERVICE=$(get_out InferenceServiceName)
export DASHBOARD_URL="$(get_out DashboardUrl)"
EOF
source info7375.env && echo "$ALB_DNS"     # confirm this is OUR stack before sending load
.venv/bin/python scripts/preflight.py --url "http://$ALB_DNS" --expect-public --expect-slots 4
```

Overrides work as in class: `cdk deploy -c inference_slots=1` changes llama-server's `--parallel`
AND the gateway's admission capacity together. By default 2 gateway tasks share the seats through
an ElastiCache Redis node (`services/gateway/shared.py`). Bad values (`-c gateway_count=2 -c redis=false`,
`-c quota_policy=unlimited`, `-c max_output_tokens=2048` with 2048-token slots) fail at synth.

## Rehearsal-day command sequence

```bash
source info7375.env
.venv/bin/python scripts/preflight.py --url "http://$ALB_DNS" --expect-public   # READY?
STAMP=$(date +%Y%m%d-%H%M); mkdir -p evidence/aws/$STAMP
.venv/bin/python scripts/measure_throughput.py --url "http://$ALB_DNS" --slots 4 --max-tokens 200 \
    --json-out evidence/aws/$STAMP/measure.json | tee evidence/aws/$STAMP/measure.txt
.venv/bin/python scripts/calibrate.py --measure evidence/aws/$STAMP/measure.json --url "http://$ALB_DNS"
(cd load-test/calibrated && artillery run --output ../../evidence/aws/$STAMP/containment.json --target "http://$ALB_DNS" load-test-containment.yml)
# wait for drained=true in /metrics, then:
(cd load-test/calibrated && artillery run --output ../../evidence/aws/$STAMP/collapse.json --target "http://$ALB_DNS" load-test.yml)
.venv/bin/python scripts/summarize_artillery.py evidence/aws/$STAMP/containment.json evidence/aws/$STAMP/collapse.json
.venv/bin/python scripts/fifth_user_demo.py --url "http://$ALB_DNS"           # presenter demo
.venv/bin/python scripts/redact_hosts.py      # before committing: hostnames -> <alb-dns> (CI checks this)
```

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `curl` returns odd 404s from llama-server | your shell may alias `curl` (ours aliased it to `curlie`); use `/usr/bin/curl` |
| gateway `/ready` 503 `loading` | model still loading or inference task restarting; `/health` stays 200 on purpose |
| `capacity_check: mismatch` in `/ready` | llama-server slots or context differ from the gateway's settings; redeploy with one `-c inference_slots` value |
| every chat is `429 capacity_full` | something holds the slots: check `/metrics` `gateway.reservations_in_use` and `inference.slots_busy`; wait for `drained: true` |
| `429 rate_limited` in a benchmark | a quota, not capacity, was the bottleneck: label it, or rerun with `-c quota_policy=off` for a pure-capacity experiment |
| `cdk` / `artillery`: "No version is set" (asdf) | `export PATH="$(asdf where nodejs 24.9.0)/bin:$PATH"` |
| `server-b12977` image not found | not published; the Dockerfile pins b12973 by digest |

## Teardown (only after evidence is saved and the TA test is over)

```bash
cd cdk && cdk destroy LlmServingStack --force && cd ..
aws cloudformation describe-stacks --query "Stacks[].StackName" --output text   # LlmServingStack gone
```

Remains after destroy, by design: the model bucket (about $0.03/month), CDK bootstrap assets (ECR
images, S3 templates) and nothing else from this stack (log groups are `DESTROY`).

## Credits

Starter code, notebooks, load tests and break scenarios: INFO7375 Week 12 materials (instructor).
Earlier-week patterns reused: see `docs/COURSE-MAP.md`.
