import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GATEWAY = os.path.join(ROOT, "services", "gateway")
for p in (GATEWAY, os.path.join(ROOT, "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

# Deterministic gateway configuration for tests (set before main is imported).
os.environ.setdefault("EMIT_METRICS", "false")
os.environ.setdefault("GATEWAY_SLOTS", "4")
os.environ.setdefault("CONTEXT_PER_SLOT", "2048")
os.environ.setdefault("MAX_OUTPUT_TOKENS", "512")
os.environ.setdefault("QUOTA_POLICY", "standard")
os.environ.setdefault("INFERENCE_URL", "http://fake-llama")
os.environ.setdefault("METRICS_POLL_S", "3600")


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt
