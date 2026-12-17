"""Turn one measure_throughput.py run into calibrated Artillery files and the load-test handoff sheet.

  python3 scripts/calibrate.py --measure evidence/aws/<stamp>/measure.json \
      --url "http://${ALB_DNS}" --out-dir load-test/calibrated --handoff docs/LOAD-TEST-HANDOFF.md

Definitions (stated on the handoff sheet too):
  S          working slots (the deployed inference_slots, read from /metrics)
  W_mean     MEAN wall seconds per request in the full-load batch (all S at once,
             no queue before it). Little's Law is about averages, so this is the
             primary statistic. W_median is the starter script's statistic, shown too.
  T          output tokens completed in that batch; batch_wall its wall time
  capacity   S / W            (requests per second the slots can complete)
  aggregate  T / batch_wall   (output tokens per second, whole system)
  cross-check aggregate / mean output tokens per request  (should be close to capacity)
  r_cons     the smallest of those capacity estimates (conservative)
Containment: arrivals at ~45% of r_cons (40-50% band), default 240 s like the class file,
lengthened if the integer arrivalCount would be < 6. Collapse: ~2.5x r_cons for 60 s
(2-3x band). Both are recomputed from the INTEGER arrivalCount and checked.
The original YAML files are never modified; copies get new phases and comments only.
"""
import argparse
import json
import math
import os
import shutil
import statistics
import sys
import time

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LOAD = os.path.join(ROOT, "load-test")


def fmt(x, nd=3):
    return "PENDING AWS MEASUREMENT" if x is None else ("{:.%df}" % nd).format(x)


def derive(measure):
    S = measure["slots"]
    single = [r for r in measure["single"] if r["ok"]]
    full = [r for r in measure["full"] if r["ok"]]
    if len(full) != S or not single:
        raise SystemExit("measurement is not clean: {}/{} full-load requests ok, {} single ok".format(len(full), S, len(single)))
    walls = [r["wall"] for r in full]
    w_mean, w_median = statistics.mean(walls), statistics.median(walls)
    T = sum(r["tokens"] for r in full)
    batch_wall = measure["full_batch_wall_s"]
    aggregate = T / batch_wall
    mean_tokens = T / len(full)
    d = {
        "S": S,
        "max_tokens": measure["max_tokens"],
        "n_single": len(single),
        "n_full": len(full),
        "single_tps_median": statistics.median(r["tps"] for r in single),
        "single_wall_median": statistics.median(r["wall"] for r in single),
        "single_ttft_median_ms": statistics.median(r["ttft_ms"] for r in single),
        "full_tps_median": statistics.median(r["tps"] for r in full),
        "full_ttft_median_ms": statistics.median(r["ttft_ms"] for r in full),
        "full_ttft_max_ms": max(r["ttft_ms"] for r in full),
        "W_mean": w_mean,
        "W_median": w_median,
        "T": T,
        "batch_wall": batch_wall,
        "aggregate_tps": aggregate,
        "mean_output_tokens": mean_tokens,
        "capacity_mean": S / w_mean,
        "capacity_median": S / w_median,
        "capacity_tokens": aggregate / mean_tokens,
    }
    d["r_cons"] = min(d["capacity_mean"], d["capacity_median"], d["capacity_tokens"])
    d["scaling_efficiency"] = aggregate / (S * d["single_tps_median"])
    return d


def phases(d, contain_frac=0.45, collapse_mult=2.5):
    r = d["r_cons"]
    dur_c = 240
    count_c = math.floor(contain_frac * r * dur_c)
    while count_c < 6 and dur_c < 900:
        dur_c += 60
        count_c = math.floor(contain_frac * r * dur_c)
    dur_x = 60
    count_x = math.ceil(collapse_mult * r * dur_x)
    p = {
        "contain_duration": dur_c, "contain_count": count_c, "contain_rate": count_c / dur_c,
        "collapse_duration": dur_x, "collapse_count": count_x, "collapse_rate": count_x / dur_x,
    }
    p["contain_frac_actual"] = p["contain_rate"] / r
    p["collapse_mult_actual"] = p["collapse_rate"] / r
    p["contain_L"] = p["contain_rate"] * d["W_mean"]
    p["collapse_slots_needed"] = p["collapse_rate"] * d["W_mean"]
    # With admission control nothing queues: the slots complete about S per W.
    p["collapse_expected_completions"] = min(count_x, round(d["S"] + d["capacity_mean"] * dur_x))
    checks = [
        ("containment arrivalCount >= 6", count_c >= 6),
        ("containment rate <= 50% of conservative capacity", p["contain_rate"] <= 0.5 * r + 1e-12),
        ("containment rate >= 30% of conservative capacity", p["contain_rate"] >= 0.3 * r - 1e-12),
        ("collapse rate >= 2x conservative capacity", p["collapse_rate"] >= 2 * r - 1e-12),
        ("collapse rate <= 3.2x conservative capacity", p["collapse_rate"] <= 3.2 * r + 1e-12),
        ("capacity estimates agree within 25%", max(d["capacity_mean"], d["capacity_median"], d["capacity_tokens"])
         <= 1.25 * min(d["capacity_mean"], d["capacity_median"], d["capacity_tokens"])),
        ("arithmetic: capacity_mean == S / W_mean", abs(d["capacity_mean"] - d["S"] / d["W_mean"]) < 1e-9),
        ("arithmetic: aggregate == T / batch_wall", abs(d["aggregate_tps"] - d["T"] / d["batch_wall"]) < 1e-9),
    ]
    return p, checks


def write_yaml(src_name, dst_dir, duration, count, header):
    src = open(os.path.join(LOAD, src_name)).read()
    body = src[src.index("config:"):]
    lines, out = body.splitlines(), []
    for line in lines:
        s = line.strip()
        if s.startswith("duration:") and line.startswith("      "):
            out.append("      duration: {}".format(duration))
        elif s.startswith("arrivalCount:"):
            out.append("      arrivalCount: {}".format(count))
        else:
            out.append(line)
    os.makedirs(dst_dir, exist_ok=True)
    with open(os.path.join(dst_dir, src_name), "w") as f:
        f.write(header + "\n".join(out) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--measure", required=True)
    ap.add_argument("--url", required=True, help="the base URL the TAs will use")
    ap.add_argument("--out-dir", default=os.path.join(LOAD, "calibrated"))
    ap.add_argument("--handoff", default=os.path.join(ROOT, "docs", "LOAD-TEST-HANDOFF.md"))
    ap.add_argument("--inference-cpu", default="4096")
    ap.add_argument("--inference-memory", default="8192")
    ap.add_argument("--cpu-model", default="not captured (ECS exec is off; Fargate picks the host CPU)")
    a = ap.parse_args()

    measure = json.load(open(a.measure))
    d = derive(measure)
    p, checks = phases(d)
    url = a.url.rstrip("/")
    # The handoff sheet is committed: name the endpoint by variable, never by hostname
    # (scripts/redact_hosts.py --check guards the rest of the repo).
    shown = "http://$ALB_DNS"
    try:
        m = httpx.get(url + "/metrics", timeout=10).json()
    except Exception as exc:  # noqa: BLE001
        raise SystemExit("cannot read {}/metrics: {}".format(url, exc))
    if m["config"]["slots"] != d["S"]:
        raise SystemExit("measured with --slots {} but the gateway reports {} slots".format(d["S"], m["config"]["slots"]))

    stamp = measure["started_at"]
    common = ("# CALIBRATED COPY generated by scripts/calibrate.py from {} (measured {}).\n"
              "# Only the phase numbers differ from ../{{name}}; payload, timeout and prompts are the class originals.\n"
              "# S={} slots, W_mean={:.1f} s, conservative capacity {:.4f} req/s.\n").format(
                  os.path.relpath(a.measure, ROOT), stamp, d["S"], d["W_mean"], d["r_cons"])
    write_yaml("load-test-containment.yml", a.out_dir, p["contain_duration"], p["contain_count"],
               common.replace("{name}", "load-test-containment.yml")
               + "# CONTAINMENT: {} arrivals over {} s = {:.4f} req/s = {:.0%} of capacity; Little's L = {:.2f} busy slots.\n".format(
                   p["contain_count"], p["contain_duration"], p["contain_rate"], p["contain_frac_actual"], p["contain_L"]))
    write_yaml("load-test.yml", a.out_dir, p["collapse_duration"], p["collapse_count"],
               common.replace("{name}", "load-test.yml")
               + "# COLLAPSE: {} arrivals over {} s = {:.4f} req/s = {:.1f}x capacity ({:.1f} slots needed, {} exist).\n"
                 "# Expected with admission control: about {} answered, the rest 429 capacity_full in milliseconds, no 504s.\n".format(
                   p["collapse_count"], p["collapse_duration"], p["collapse_rate"], p["collapse_mult_actual"],
                   p["collapse_slots_needed"], d["S"], p["collapse_expected_completions"]))
    shutil.copy(os.path.join(LOAD, "prompts.csv"), os.path.join(a.out_dir, "prompts.csv"))

    inf = m["inference"]
    rows = [
        ("Base URL", shown + "  (the PublicAlbDns stack output; kept out of Git)"),
        ("Health (liveness)", "GET {}/health".format(shown)),
        ("Readiness (model reachable)", "GET {}/ready".format(shown)),
        ("Safe live metrics (JSON)", "GET {}/metrics  (drained=true means idle)".format(shown)),
        ("Chat UI", shown + "/"),
        ("Model", m["model"]),
        ("llama.cpp build", inf.get("build") or "PENDING"),
        ("Inference task", "{} CPU units, {} MiB, Fargate Linux x86_64, no GPU".format(a.inference_cpu, a.inference_memory)),
        ("Host CPU", a.cpu_model),
        ("Slots x context per slot", "{} x {}".format(m["config"]["slots"], m["config"]["context_per_slot"])),
        ("max_tokens cap / default", "{} / {}".format(m["config"]["max_output_tokens"], m["config"]["default_max_tokens"])),
        ("Quota policy", m["quota"]["policy"]),
    ]
    meas = [
        ("Single request: tokens/s (median, n={})".format(d["n_single"]), "{:.1f}".format(d["single_tps_median"])),
        ("Single request: TTFT ms (median)", "{:.0f}".format(d["single_ttft_median_ms"])),
        ("Single request: seconds (median)", "{:.1f}".format(d["single_wall_median"])),
        ("Full load ({} at once): tokens/s per request (median)".format(d["S"]), "{:.1f}".format(d["full_tps_median"])),
        ("Full load: TTFT ms (median / max, n={})".format(d["n_full"]), "{:.0f} / {:.0f}".format(d["full_ttft_median_ms"], d["full_ttft_max_ms"])),
        ("Full load: seconds per request W (MEAN / median)", "{:.1f} / {:.1f}".format(d["W_mean"], d["W_median"])),
        ("Aggregate output tokens/s = T / batch_wall", "{:.1f} = {} / {:.1f}".format(d["aggregate_tps"], d["T"], d["batch_wall"])),
        ("Mean output tokens per answer (cap {})".format(d["max_tokens"]), "{:.0f}".format(d["mean_output_tokens"])),
        ("Scaling efficiency (aggregate / (S x single))", "{:.0%}".format(d["scaling_efficiency"])),
        ("Capacity S / W_mean", "{:.4f} req/s".format(d["capacity_mean"])),
        ("Capacity S / W_median (starter script)", "{:.4f} req/s".format(d["capacity_median"])),
        ("Capacity cross-check aggregate / mean tokens", "{:.4f} req/s".format(d["capacity_tokens"])),
        ("Conservative sustainable rate r_cons", "{:.4f} req/s ({:.1f} answers/min)".format(d["r_cons"], 60 * d["r_cons"])),
    ]
    lt = [
        ("Containment phase", "duration {} s, arrivalCount {} -> {:.4f} req/s ({:.0%} of r_cons), L = {:.2f} slots".format(
            p["contain_duration"], p["contain_count"], p["contain_rate"], p["contain_frac_actual"], p["contain_L"])),
        ("Collapse phase", "duration {} s, arrivalCount {} -> {:.4f} req/s ({:.1f}x r_cons)".format(
            p["collapse_duration"], p["collapse_count"], p["collapse_rate"], p["collapse_mult_actual"])),
        ("Artillery http.timeout", "180 s (class files)"),
        ("Expected under overload", "429 capacity_full within milliseconds, Retry-After header; no queueing. No ALB 504 for the class 200-token stream:false payload; a non-streaming answer longer than ~300 tokens at full load can exceed the 60 s ALB idle timeout"),
    ]
    with open(a.handoff, "w") as f:
        f.write("# Load-test handoff (one screen)\n\n")
        f.write("Generated {} by `scripts/calibrate.py` from `{}`. Measured {} against the public ALB.\n"
                "Numbers below are from that one run; small samples (n={} and n={}), so p99-style claims are not made.\n\n".format(
                    time.strftime("%Y-%m-%d %H:%M %Z"), os.path.relpath(a.measure, ROOT), stamp, d["n_single"], d["n_full"]))
        f.write("| Deployment | |\n|---|---|\n" + "".join("| {} | {} |\n".format(k, v) for k, v in rows))
        f.write("\n| Measured (`measure_throughput.py --slots {} --max-tokens {}`) | |\n|---|---|\n".format(d["S"], d["max_tokens"])
                + "".join("| {} | {} |\n".format(k, v) for k, v in meas))
        f.write("\n| Load tests | |\n|---|---|\n" + "".join("| {} | {} |\n".format(k, v) for k, v in lt))
        f.write("\n**Try it**\n\n```bash\nsource info7375.env   # sets ALB_DNS (git-ignored)\n")
        f.write("/usr/bin/curl -s http://$ALB_DNS/v1/chat -H 'Content-Type: application/json' \\\n"
                "  -d '{\"messages\":[{\"role\":\"user\",\"content\":\"Explain what a load balancer does in three short paragraphs.\"}],"
                "\"max_tokens\":200,\"stream\":false,\"user_id\":\"artillery\"}'\n")
        f.write("cd load-test/calibrated   # prompts.csv sits beside the YAML files\n")
        f.write("artillery run --output containment.json --target http://$ALB_DNS load-test-containment.yml\n")
        f.write("# wait until: curl -s http://$ALB_DNS/metrics | grep -o '\"drained\":[a-z]*'  ->  \"drained\":true  (/debug/slots is 404 by design; use /metrics)\n")
        f.write("artillery run --output collapse.json --target http://$ALB_DNS load-test.yml\n```\n\n")
        f.write("Original class files (unchanged payload, our measured rates differ): `load-test/load-test-containment.yml` "
                "(12 in 240 s = 0.05/s) and `load-test/load-test.yml` (30 in 60 s = 0.5/s).\n\n")
        f.write("Notes for the load test: the endpoint is plain HTTP, so send synthetic prompts only. One `user_id` for "
                "every request is fine: per-label quotas are sized above what the system can deliver, so Artillery measures "
                "slot capacity, not quota (a quota rejection would say `rate_limited`, never `capacity_full`). Expect `429` "
                "responses with `Retry-After` under overload; Artillery counts them as completed vusers, so read `http.codes`.\n\n")
        f.write("Self-checks after rounding: " + "; ".join("{} {}".format("PASS" if ok else "FAIL", n) for n, ok in checks) + "\n")
    print(open(a.handoff).read())
    with open(os.path.join(os.path.dirname(a.measure), "calibration.json"), "w") as f:
        json.dump({"derived": d, "phases": p, "checks": checks}, f, indent=2)
    return 0 if all(ok for _, ok in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
