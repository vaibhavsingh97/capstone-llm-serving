"""Structured logs, CloudWatch EMF metrics, and live statistics.

log() and emit_metrics() are the starter's functions, moved here unchanged
in format (same namespace, same Service=gateway dimension, same metric
names) with new metric names added.

Course reuse
  * Week 5 Observer (event-driven order lab): every finished request becomes
    ONE immutable RequestOutcome that is published to independent consumers
    (log line, EMF metrics, live stats, counters). Before, the starter wrote
    the log line and the metrics separately in several places. publish() is
    called exactly once per request by main.finalize(), which is guarded so a
    second cleanup path cannot double-count. This is in-process only: there
    is no queue and no durable delivery, and none is claimed.
  * Week 8 stream processing: LiveStats keeps a sliding window. Event time is
    the request's completion time on the gateway's monotonic clock; the
    window is the last WINDOW_S seconds; events older than that are dropped
    on every read, so an idle period empties the window instead of freezing
    the last value. Percentiles are over that window and report n.
"""
import json
import math
import os
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Callable, Deque, Dict, List, Optional, Tuple

METRIC_NAMESPACE = os.environ.get("METRIC_NAMESPACE", "INFO7375/LLM")
EMIT_METRICS = os.environ.get("EMIT_METRICS", "true").lower() == "true"


def log(**fields):
    fields["component"] = "gateway"
    fields["ts"] = round(time.time(), 3)
    print(json.dumps(fields), flush=True)


UNITS = {
    # starter metrics
    "TTFTms": "Milliseconds",
    "TotalMs": "Milliseconds",
    "OutputTokens": "Count",
    "OutputTokensPerSecond": "Count/Second",
    "SlotsBusy": "Count",
    "RequestsQueued": "Count",
    "SafetyBlocks": "Count",
    "UpstreamErrors": "Count",
    # added
    "Admitted": "Count",
    "Completed": "Count",
    "Rejected429": "Count",
    "RejectedCapacity": "Count",
    "RejectedRateLimit": "Count",
    "RejectedCircuitOpen": "Count",
    "InvalidRequests": "Count",
    "Aborted": "Count",
    "UpstreamTimeouts": "Count",
    "GatewayReservations": "Count",
    "FirstVisibleMs": "Milliseconds",
    "InputTokens": "Count",
}


def emit_metrics(**values):
    """CloudWatch Embedded Metric Format: a JSON log line that CloudWatch
    turns into metrics automatically. No SDK, no extra API calls."""
    if not EMIT_METRICS or not values:
        return
    doc = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": METRIC_NAMESPACE,
                    "Dimensions": [["Service"]],
                    "Metrics": [{"Name": k, "Unit": UNITS.get(k, "None")} for k in values],
                }
            ],
        },
        "Service": "gateway",
    }
    doc.update(values)
    print(json.dumps(doc), flush=True)


# ----------------------------------------------------------------------------
# The event
# ----------------------------------------------------------------------------
@dataclass(frozen=True)
class RequestOutcome:
    request_id: str
    outcome: str                 # completed | blocked_output | aborted | upstream_error | timeout
    status: int                  # HTTP status the client got (200 for streams that started)
    stream: bool
    user_hash: str               # sha256(user_id)[:8]; never the raw label
    input_tokens: Optional[int]  # llama-server usage.prompt_tokens when known
    output_tokens: int
    thinking_tokens: int
    ttft_ms: Optional[float]     # upstream first token (content or thinking)
    first_visible_ms: Optional[float]  # first text released to the client after safety
    total_ms: float
    tokens_per_second: float
    finish_reason: Optional[str]
    error: Optional[str] = None
    charged_input: Optional[int] = None
    charged_output: Optional[int] = None


class OutcomeBus:
    """Tiny in-process Observer: subscribers get every outcome, in order."""

    def __init__(self):
        self._subs: List[Callable[[RequestOutcome], None]] = []

    def subscribe(self, fn: Callable[[RequestOutcome], None]) -> None:
        self._subs.append(fn)

    def publish(self, outcome: RequestOutcome) -> None:
        for fn in self._subs:
            try:
                fn(outcome)
            except Exception as exc:  # noqa: BLE001 - one consumer must not break another
                log(event="outcome_consumer_failed", consumer=getattr(fn, "__name__", "?"), error=type(exc).__name__)


def log_consumer(o: RequestOutcome) -> None:
    fields = asdict(o)
    fields["event"] = "request_complete"
    log(**fields)


def emf_consumer(o: RequestOutcome) -> None:
    values: Dict[str, float] = {"TotalMs": o.total_ms, "OutputTokens": o.output_tokens}
    if o.ttft_ms is not None:
        values["TTFTms"] = o.ttft_ms
        values["OutputTokensPerSecond"] = o.tokens_per_second
    if o.first_visible_ms is not None:
        values["FirstVisibleMs"] = o.first_visible_ms
    if o.input_tokens is not None:
        values["InputTokens"] = o.input_tokens
    if o.outcome == "completed":
        values["Completed"] = 1
    elif o.outcome == "aborted":
        values["Aborted"] = 1
    elif o.outcome == "timeout":
        values["UpstreamTimeouts"] = 1
        values["UpstreamErrors"] = 1
    elif o.outcome == "upstream_error":
        values["UpstreamErrors"] = 1
    elif o.outcome == "blocked_output":
        values["SafetyBlocks"] = 1
    emit_metrics(**values)


# ----------------------------------------------------------------------------
# Live stats (sliding window) and counters
# ----------------------------------------------------------------------------
def percentile(sorted_values: List[float], p: float) -> Optional[float]:
    """Nearest-rank percentile. With n < 100, p99 is simply the maximum."""
    if not sorted_values:
        return None
    k = max(0, math.ceil(p / 100.0 * len(sorted_values)) - 1)
    return sorted_values[k]


class LiveStats:
    def __init__(self, window_s: float = 60.0, clock=time.monotonic, max_events: int = 2000):
        self.window_s = window_s
        self._clock = clock
        self._events: Deque[Tuple[float, RequestOutcome]] = deque(maxlen=max_events)

    def consume(self, o: RequestOutcome) -> None:
        if o.outcome == "completed":
            self._events.append((self._clock(), o))

    def _prune(self) -> None:
        cutoff = self._clock() - self.window_s
        while self._events and self._events[0][0] < cutoff:
            self._events.popleft()

    def window(self) -> List[RequestOutcome]:
        self._prune()
        return [o for _, o in self._events]

    def typical_service_s(self, default: float = 20.0) -> float:
        """Median total time of recent completions, for the Retry-After hint."""
        totals = sorted(o.total_ms for o in self.window())
        med = percentile(totals, 50)
        return default if med is None else med / 1000.0

    def summary(self) -> dict:
        events = self.window()
        ttft = sorted(o.ttft_ms for o in events if o.ttft_ms is not None)
        visible = sorted(o.first_visible_ms for o in events if o.first_visible_ms is not None)
        total = sorted(o.total_ms for o in events)
        tps = sorted(o.tokens_per_second for o in events if o.tokens_per_second)
        out_tokens = sum(o.output_tokens for o in events)

        def r(v):
            return None if v is None else round(v, 1)

        return {
            "window_s": self.window_s,
            "event_time": "request completion (gateway monotonic clock)",
            "completed_n": len(events),
            "ttft_ms_p50": r(percentile(ttft, 50)),
            "ttft_ms_p99": r(percentile(ttft, 99)),
            "first_visible_ms_p50": r(percentile(visible, 50)),
            "total_ms_p50": r(percentile(total, 50)),
            "per_request_tokens_per_second_p50": r(percentile(tps, 50)),
            "aggregate_output_tokens_per_second": round(out_tokens / self.window_s, 2),
            "note": "p99 over fewer than 100 samples is the maximum; read completed_n",
        }


class Counters:
    """Cumulative since process start. Low-cardinality keys only."""

    REJECT_REASONS = ("capacity_full", "rate_limited", "circuit_open", "invalid_request",
                      "max_tokens_too_large", "request_too_large", "context_too_long",
                      "safety_block", "not_ready")

    def __init__(self):
        self.admitted = 0
        self.completed = 0
        self.aborted = 0
        self.blocked_output = 0
        self.upstream_errors = 0
        self.timeouts = 0
        self.rejected: Dict[str, int] = {k: 0 for k in self.REJECT_REASONS}

    def reject(self, reason: str) -> None:
        self.rejected[reason] = self.rejected.get(reason, 0) + 1

    def consume(self, o: RequestOutcome) -> None:
        if o.outcome == "completed":
            self.completed += 1
        elif o.outcome == "aborted":
            self.aborted += 1
        elif o.outcome == "blocked_output":
            self.blocked_output += 1
        elif o.outcome == "timeout":
            self.timeouts += 1
        elif o.outcome == "upstream_error":
            self.upstream_errors += 1

    def snapshot(self) -> dict:
        return {
            "admitted": self.admitted,
            "completed": self.completed,
            "aborted": self.aborted,
            "blocked_output": self.blocked_output,
            "upstream_errors": self.upstream_errors,
            "timeouts": self.timeouts,
            "rejected": dict(self.rejected),
            "rejected_429_total": self.rejected["capacity_full"] + self.rejected["rate_limited"],
        }
