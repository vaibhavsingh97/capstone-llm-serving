# RUNBOOK (ours; the starter's RUNBOOK.md, LOCAL_SETUP.md and ASSIGNMENT.md were not in the supplied archives)

Setup, local run, deploy, rehearsal sequence and teardown are in `README.md`. This file holds the
Break experiments as runnable procedures and the post-test checklist. Run everything from the
project root with `source info7375.env` done, and only against OUR stack (check `echo $ALB_DNS`
matches `cdk/` outputs). Never during the TA's live test window.

For each experiment record: prediction, controlled variable, baseline, observation, evidence path,
fix, retest, remaining tradeoff, reset check. Results go in `docs/RESULTS.md`.

`scripts/break_scenarios.py show X` prints the context overrides. It deploys from DEFAULTS plus
only those overrides, so our admission control, quota and safe diagnostics stay on. Reset is
`cd cdk && cdk deploy LlmServingStack` with no `-c` (we do not use `deploy --apply`).

## A. Slot exhaustion (1 slot vs 4 slots)
- Prediction: with 1 slot, per-request speed rises (CPU to itself) but capacity falls about 4/1 x efficiency; with admission control the overflow becomes fast 429s, not queue + 504.
- Procedure: baseline = calibrated containment + collapse at 4 slots (rehearsal run). Then `cdk deploy -c inference_slots=1`, preflight `--expect-slots 1`, `measure_throughput.py --slots 1`, the SAME calibrated YAML files, `summarize_artillery.py`. Reset to 4, preflight `--expect-slots 4`.
- Compare with the protection off at the same capacity: `-c quota_policy=off` does NOT turn admission off; admission is always on. The unprotected comparison is the class starter's own measured collapse (Week 12 L2: 10 x 200 and 20 x 504 at 30 arrivals/60 s) and our local starter baseline (`evidence/local/baseline-starter-gateway.txt`). We never disable protection on the graded deployment.
- Watch: dashboard row 1 (GatewayReservations pinned at S, RequestsQueued 0), "429s by cause", ALB 504 = 0, goodput.

## B. Long prompts (head-of-line blocking)
- Deploy: `cdk deploy -c inference_ctx=16384 -c alb_idle_timeout_s=180` (4 slots x 4096). Preflight; `/metrics` shows `context_per_slot: 4096`.
- Terminal 1: calibrated containment. Terminal 2 after 30 s: `python3 scripts/break_scenarios.py run B` (6 unique ~2,900-token prompts), then `run B --same-prompt` (prefix cache).
- Prediction: short-request TTFT rises while long prompts prefill; with quota `standard` the global input budget (15k/min) turns some long prompts into `429 rate_limited (itpm)` instead of letting them occupy every slot. A prompt that does not fit 4096 is `400 context_too_long` (counted by llama-server), which is different from blocking.
- Reset: `cdk deploy` with no overrides.

## C. ALB idle timeout (15 s)
- Deploy: `cdk deploy -c alb_idle_timeout_s=15`. Run `python3 scripts/break_scenarios.py run C` (512-token essay, twice buffered, twice streamed).
- Prediction: buffered requests get an ALB 504 at about 15 s (no bytes flow); streamed ones finish. Difference from the starter: when the ALB drops the client, our gateway sees the disconnect and cancels generation (`Aborted` metric, `outcome: aborted` in logs) instead of finishing work nobody receives.
- Evidence: `aws logs tail <GatewayLogs> --since 15m --filter-pattern '{ $.event = "request_complete" }'`, dashboard public ALB 504 and Aborted.
- Reset: `cdk deploy` with no overrides, confirm `alb_idle_timeout_s` back to 60 in the ALB attributes.

## D. Safety (run locally, as the notebook recommends)
```bash
SAFETY_MODE=input_output SAFETY_CANARY=true docker compose up -d gateway   # class filter
for i in 1 2 3; do ALB_DNS=127.0.0.1:8000 python3 scripts/break_scenarios.py run D; done
SAFETY_MODE=normalized SAFETY_CANARY=true docker compose up -d gateway     # our filter (D2)
for i in 1 2 3; do ALB_DNS=127.0.0.1:8000 python3 scripts/break_scenarios.py run D; done
docker compose up -d gateway                                               # reset: off, no canary
```
Plus the streaming partial-leak curl from the notebook. Evidence: `evidence/break-d/`.

## Post-test cleanup checklist
1. Export evidence: `evidence/aws/<stamp>/` (measure, Artillery JSON, summaries, preflight), dashboard screenshot, `aws logs tail` excerpts for request_complete and download_complete.
2. Optional cost check (each Cost Explorer API call costs $0.01): `aws ce get-cost-and-usage ...`.
3. With team approval only: `cd cdk && cdk destroy LlmServingStack --force`.
4. Verify: `aws cloudformation describe-stacks --query "Stacks[].StackName"`; no `LlmServingStack`; `aws elbv2 describe-load-balancers`, `aws ec2 describe-nat-gateways --filter Name=state,Values=available` show nothing of ours.
5. What remains on purpose: S3 model bucket, CDK bootstrap (ECR images, staging bucket). Delete the bucket object only when the course is over.
