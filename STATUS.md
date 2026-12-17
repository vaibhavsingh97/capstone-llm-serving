# STATUS (checkpoint for the next session)

Last updated: 2026-12-16 ~19:00 US Eastern. Presentation: Thursday 2026-12-17.
**AWS stack LlmServingStack is LIVE** (deployed 23:33Z, about $0.36/hour). Do not destroy before the TA test.
ALB: see `info7375.env` (git-ignored) or `docs/LOAD-TEST-HANDOFF.md`.

## Verified
| Where | What | Evidence |
|---|---|---|
| Local native | llama-server b12977, model sha256 aaf42c8b..., 6 concurrent -> deferred 2 | evidence/local/stage-a-native.txt |
| Local baseline | starter gateway: all 200, users 5-8 wait 2x; SSE done-after-error | evidence/local/baseline-starter-gateway.txt |
| Local ours | 4 x 200 + 2 x 429 in 3 ms, deferred 0; UI tested in a browser | evidence/local/ |
| Docker | preflight 10/10, demo passed; b12973 image serves the GGUF | evidence/docker/ |
| Tests | 96 passed (units, gateway contract, shared seats + fan-out on fakeredis, CDK + sabotage); ASCII check | `.venv/bin/python -m pytest -q` |
| AWS (final deploy, gateway rev 4 with circuit breaker) | preflight 13/13; measure 13.4 / 5.1 tok/s, W 40.6 s, 0.098 req/s (Target: public ALB) | evidence/aws/20261216-2242 |
| AWS Artillery (final deploy) | containment 10 x 200; collapse 9 x 200 + 6 x 429 (42 ms), 0 x 504; queue max 0; recovery 200; demo passed; breaker never tripped | evidence/aws/20261216-2242/ |
| TA submission | URL, CPU, slots, measure output, specs, no credentials, names | docs/TA-SUBMISSION.md |
| AWS demo | fifth_user_demo PASSED (429 in 43 ms, Retry-After 27, recovery) | evidence/aws/20261216-1840/fifth-user-demo.txt |
| AWS sync redeploy | gateway rev 3 = repo code (2026-12-17 02:35Z); preflight 13/13; demo PASSED (429 in 36 ms) | evidence/aws/20261217-sync/ |
| AWS Redis cluster | gateway rev 6, 2 tasks + ElastiCache Redis (2026-12-17 18:51Z, 367 s); preflight 13/13; 8 at once via ALB: exactly 4 x 200 + 4 x 429 (77 ms) from both gateways; fan-out 0 errors; demo PASSED (429 in 29 ms) | evidence/aws/20261217-1352-redis/ |
| AWS /status page (gateway rev 8, 146 s) | live dashboard over /metrics at http://$ALB_DNS/status; HTTP 200 with strict CSP, 0 console errors; preflight 13/13; 2 gateways, drained | evidence/aws/20261217-1428-status/ |
| AWS Artillery (2 gateways + Redis, rev 7) | containment 10 x 200; collapse 8 x 200 + 8 x 429 (27 ms), 0 x 5xx; drained immediately | evidence/aws/20261217-1417-artillery/ |
| Prompt injection (AWS, gateway rev 7) | control tokens stripped (4 removed), hardened system prompt, CSP + security headers on UI and API; model kept its name but echoed "no rules"; seats still exactly 4 of 8 | evidence/aws/20261217-1402-security/, evidence/local/prompt-injection.txt |
| AWS UI redeploy | gateway rev 5 (2026-12-17 17:27Z, 146 s): chat UI with saved chats, search, Retry for me, read aloud, export; inference rev 2 untouched; preflight 13/13; demo PASSED (429 in 27 ms) | evidence/aws/20261217-1227-ui/ |
| Break D | local x3: class 4/18 leaks; ours 0/18; default 0/6 | evidence/break-d/ |
| Archive | dist/capstone-llm-serving-submission.zip verified in a clean dir (tests, synth, image build) | - |

## Open items
- Not executed on AWS: Break A (1 slot), B, C, 2-task scale-out measurement (each needs a redeploy + approval).
- Before class: re-run preflight, measure, calibrate (see presentation/SCRIPT.md "Before class").
- Slides: present presentation/slides-with-qr.html (15 slides incl. starter-vs-ours comparison, live QR code; git-ignored because it holds the ALB address); the committed slides.html and slides.pdf are the same deck with a QR placeholder. Read presentation/SCRIPT.md.

## Commands
- Tests: `.venv/bin/python -m pytest -q`
- CDK / Artillery CLIs: `export PATH="$PWD/.venv/bin:$(asdf where nodejs 24.9.0)/bin:$PATH"`
- Preflight: `source info7375.env && .venv/bin/python scripts/preflight.py --url "http://$ALB_DNS" --expect-public`

## Gotchas
- zsh aliases `curl` to `curlie`: use `/usr/bin/curl`.
- AWS CLI authenticates as the ROOT user. Recommend an IAM user/role.
- Week5EventDrivenStack is still deployed in us-east-1 (not part of this project).
