"""Token-aware rate limiting: RPM, input tokens/min, output tokens/min.

Course reuse
  * Week 10 week10-gate/scripts/standin/limiters.py, TokenBucket.allow(t, cost)
    and retry_after(t, cost): continuous refill, banked idle time up to the
    burst, an explicit clock so tests are deterministic, and an exact
    Retry-After. Adapted here with debit()/credit() so a reservation can be
    corrected after the request finishes.
  * Week 1 Strategy + Factory (week1-shipping-estimator/lambda/factory.py,
    ShippingStrategyFactory.get_strategy): QuotaPolicy objects are the
    strategies, make_rate_limiter() is the factory, selected by the
    QUOTA_POLICY setting that CDK passes in.
  * Week 11 saga idempotency: settle() runs at most once per reservation, so
    replaying cleanup cannot double-refund tokens.

Charging model (one choice, applied everywhere): ATOMIC RESERVATION, UNUSED
OUTPUT REFUNDED.
  * At admission we reserve 1 request, the input estimate and max_tokens of
    output from every bucket that applies, all-or-nothing.
  * At the end we reconcile: input is corrected to llama-server's
    usage.prompt_tokens (debit or credit), output is corrected to the tokens
    actually generated, so a 200-token cap that stops at 40 tokens is charged
    40, not 200.
  * If the stream was interrupted and usage never arrived, output is charged
    as the tokens we saw plus a small in-flight allowance (capped at the
    reservation), and input keeps its estimate.

Identity: user_id comes from the request body and is NOT verified (see the
Week 12 "Spoofable User IDs" passage). Per-label buckets give fairness among
honest clients only. Rotating labels gets fresh label buckets but still hits
the GLOBAL buckets and the gateway SlotPool, which is what protects the
server. A real fix needs verified identity (Week 10 Cognito), out of scope.

Storage is bounded: at most max_identities label states; idle ones are
evicted least-recently-used first. A bucket that has refilled to full holds
no information, so dropping it is exact; dropping a partly drained one
forgives its debt, which is the same as a label rotation and is bounded by
the global buckets.
"""
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Dict, Optional, Union

IN_FLIGHT_ALLOWANCE_TOKENS = 8  # tokens that may be generated after we stop reading


# ----------------------------------------------------------------------------
# Week 10 TokenBucket, adapted
# ----------------------------------------------------------------------------
class TokenBucket:
    """A bucket of `burst` tokens that refills at `rate` tokens per second.

    Same algorithm as Week 10. Additions: debit() may overdraw down to
    -burst (bounded debt, used when the real cost turns out higher than the
    estimate), and credit() refunds up to the burst.
    """

    def __init__(self, rate: float, burst: float):
        if rate <= 0 or burst <= 0:
            raise ValueError("rate and burst must be positive")
        self.rate, self.burst, self.tokens, self.last = rate, burst, burst, None

    def _refill(self, t: float) -> None:
        if self.last is not None:
            # a clock that steps BACKWARDS must never take tokens away (Week 10)
            self.tokens = min(self.burst, self.tokens + max(0, t - self.last) * self.rate)
        self.last = t if self.last is None else max(self.last, t)

    def can_afford(self, t: float, cost: float) -> bool:
        self._refill(t)
        return self.tokens >= cost

    def allow(self, t: float, cost: float = 1) -> bool:
        if self.can_afford(t, cost):
            self.tokens -= cost
            return True
        return False

    def debit(self, t: float, amount: float) -> None:
        self._refill(t)
        self.tokens = max(-self.burst, self.tokens - amount)

    def credit(self, t: float, amount: float) -> None:
        self._refill(t)
        self.tokens = min(self.burst, self.tokens + amount)

    def retry_after(self, t: float, cost: float = 1) -> float:
        """Seconds until `cost` would be accepted (exact, Week 10)."""
        self._refill(t)
        return max(0.0, (cost - self.tokens) / self.rate)

    def is_full(self, t: float) -> bool:
        self._refill(t)
        return self.tokens >= self.burst


# ----------------------------------------------------------------------------
# Policies (Strategy) and the factory
# ----------------------------------------------------------------------------
@dataclass(frozen=True)
class Budget:
    """Per-minute limits. 0 means "no limit on this dimension"."""

    rpm: int = 0
    itpm: int = 0
    otpm: int = 0


@dataclass(frozen=True)
class QuotaPolicy:
    name: str
    per_label: Budget
    global_: Budget
    per_label_concurrency: Optional[int] = None  # None = the number of slots
    max_identities: int = 10_000


def _scaled(b: Budget, k: int) -> Budget:
    return Budget(rpm=b.rpm * k, itpm=b.itpm * k, otpm=b.otpm * k)


def _standard(slots: int) -> QuotaPolicy:
    # Sized from the Fargate measurements (19-33 aggregate tok/s, i.e. about
    # 1,150-2,000 output tok/min for the WHOLE system): one label may use the
    # entire system, so the class benchmarks (one user_id for every request)
    # measure slot capacity, not quota. The global input budget bounds prefill
    # (long prompts, Scenario B) for all labels together.
    return QuotaPolicy(
        name="standard",
        per_label=Budget(rpm=30, itpm=10_000, otpm=3_000),
        global_=Budget(rpm=120, itpm=15_000, otpm=0),
        per_label_concurrency=slots,
    )


def _strict(slots: int) -> QuotaPolicy:
    # For demonstrating quota behaviour locally; NOT for TA load tests.
    return QuotaPolicy(
        name="strict",
        per_label=Budget(rpm=6, itpm=2_000, otpm=1_200),
        global_=Budget(rpm=60, itpm=8_000, otpm=0),
        per_label_concurrency=min(2, slots),
    )


POLICIES = {"standard": _standard, "strict": _strict}


# ----------------------------------------------------------------------------
# Results
# ----------------------------------------------------------------------------
@dataclass
class Reservation:
    identity: str
    est_input: int
    reserved_output: int
    reserved_at: float
    settled: bool = False
    charged_input: Optional[int] = None
    charged_output: Optional[int] = None


@dataclass(frozen=True)
class Rejection:
    limit: str          # rpm | itpm | otpm | concurrency
    scope: str          # label | global
    retry_after_s: int


@dataclass
class _LabelState:
    buckets: Dict[str, TokenBucket] = field(default_factory=dict)
    in_flight: int = 0


# ----------------------------------------------------------------------------
# Hook interface (the starter's RateLimiter, with a settle step added)
# ----------------------------------------------------------------------------
class RateLimiter:
    name = "abstract"

    def reserve(self, identity: str, est_input: int, max_output: int) -> Union[Reservation, Rejection]:
        raise NotImplementedError

    def settle(self, res: Reservation, actual_input: Optional[int], actual_output: Optional[int],
               observed_output: int = 0) -> None:
        raise NotImplementedError

    def snapshot(self) -> dict:
        return {"policy": self.name}


class NoopRateLimiter(RateLimiter):
    """The starter's limiter: allows everything. Kept as quota_policy=off."""

    name = "off"

    def __init__(self, clock=time.monotonic):
        self._clock = clock

    def reserve(self, identity, est_input, max_output):
        return Reservation(identity, est_input, max_output, self._clock())

    def settle(self, res, actual_input, actual_output, observed_output=0):
        res.settled = True


def _per_second(per_minute: int) -> float:
    return per_minute / 60.0


class TokenBudgetLimiter(RateLimiter):
    def __init__(self, policy: QuotaPolicy, slots: int, max_output_cap: int, clock=time.monotonic):
        self.policy = policy
        self.name = policy.name
        self._clock = clock
        self.concurrency = policy.per_label_concurrency or slots
        self.max_identities = policy.max_identities
        self._labels: "OrderedDict[str, _LabelState]" = OrderedDict()
        self._global = self._new_buckets(policy.global_)
        self.evictions = 0
        # A request at the output cap must be satisfiable from a full bucket,
        # otherwise it could never be admitted (an infinite Retry-After).
        for scope, budget in (("label", policy.per_label), ("global", policy.global_)):
            if budget.otpm and budget.otpm < max_output_cap:
                raise ValueError("{} otpm {} < max_output_tokens {}".format(scope, budget.otpm, max_output_cap))

    @staticmethod
    def _new_buckets(budget: Budget) -> Dict[str, TokenBucket]:
        out = {}
        for dim in ("rpm", "itpm", "otpm"):
            per_min = getattr(budget, dim)
            if per_min:
                out[dim] = TokenBucket(rate=_per_second(per_min), burst=per_min)
        return out

    def _state(self, identity: str, now: float) -> _LabelState:
        state = self._labels.get(identity)
        if state is not None:
            self._labels.move_to_end(identity)
            return state
        if len(self._labels) >= self.max_identities:
            self._evict(now)
        state = _LabelState(buckets=self._new_buckets(self.policy.per_label))
        self._labels[identity] = state
        return state

    def _evict(self, now: float) -> None:
        # Prefer states that hold no information (idle and full), then LRU idle.
        for key, st in list(self._labels.items()):
            if st.in_flight == 0 and all(b.is_full(now) for b in st.buckets.values()):
                del self._labels[key]
                self.evictions += 1
                return
        for key, st in list(self._labels.items()):
            if st.in_flight == 0:
                del self._labels[key]
                self.evictions += 1
                return
        # Every stored label has a request in flight; in-flight work is bounded
        # by the slot pool, so this only happens if max_identities < slots.
        raise RuntimeError("identity table full of in-flight labels")

    def reserve(self, identity: str, est_input: int, max_output: int) -> Union[Reservation, Rejection]:
        now = self._clock()
        state = self._state(identity, now)
        if state.in_flight >= self.concurrency:
            return Rejection("concurrency", "label", 1)

        costs = {"rpm": 1, "itpm": est_input, "otpm": max_output}
        worst: Optional[Rejection] = None
        for scope, buckets in (("global", self._global), ("label", state.buckets)):
            for dim, bucket in buckets.items():
                cost = costs[dim]
                if not bucket.can_afford(now, cost):
                    wait = bucket.retry_after(now, cost)
                    rej = Rejection(dim, scope, max(1, int(wait + 0.999)))
                    if worst is None or rej.retry_after_s > worst.retry_after_s:
                        worst = rej
        if worst is not None:
            return worst

        # All-or-nothing debit (no await between check and debit).
        for buckets in (self._global, state.buckets):
            for dim, bucket in buckets.items():
                bucket.debit(now, costs[dim])
        state.in_flight += 1
        return Reservation(identity, est_input, max_output, now)

    def settle(self, res: Reservation, actual_input: Optional[int], actual_output: Optional[int],
               observed_output: int = 0) -> None:
        if res.settled:
            return  # idempotent: a second cleanup path changes nothing
        res.settled = True
        now = self._clock()

        if actual_output is None:
            # Interrupted: no usage block. Charge what we saw plus what may have
            # been generated before the upstream noticed we left.
            actual_output = min(res.reserved_output, observed_output + IN_FLIGHT_ALLOWANCE_TOKENS)
        if actual_input is None:
            actual_input = res.est_input
        res.charged_input, res.charged_output = actual_input, actual_output

        d_in = actual_input - res.est_input
        d_out = actual_output - res.reserved_output
        state = self._labels.get(res.identity)
        targets = [self._global] + ([state.buckets] if state is not None else [])
        for buckets in targets:
            for dim, delta in (("itpm", d_in), ("otpm", d_out)):
                bucket = buckets.get(dim)
                if bucket is None or delta == 0:
                    continue
                if delta > 0:
                    bucket.debit(now, delta)
                else:
                    bucket.credit(now, -delta)
        if state is not None and state.in_flight > 0:
            state.in_flight -= 1

    def snapshot(self) -> dict:
        p = self.policy
        return {
            "policy": p.name,
            "per_label": {"rpm": p.per_label.rpm, "itpm": p.per_label.itpm, "otpm": p.per_label.otpm,
                          "concurrency": self.concurrency},
            "global": {"rpm": p.global_.rpm, "itpm": p.global_.itpm, "otpm": p.global_.otpm},
            "tracked_labels": len(self._labels),
            "max_labels": self.max_identities,
            "evictions": self.evictions,
        }


class UnknownQuotaPolicyError(ValueError):
    pass


def make_rate_limiter(policy: str, slots: int, max_output_cap: int, clock=time.monotonic,
                      scale: int = 1) -> RateLimiter:
    """Factory (Week 1 pattern): QUOTA_POLICY string -> limiter object.

    scale = number of inference tasks: budgets grow with the capacity they
    protect, so a scaled-out system is not throttled back to one task's worth."""
    if policy == "off":
        return NoopRateLimiter(clock=clock)
    builder = POLICIES.get(policy)
    if builder is None:
        raise UnknownQuotaPolicyError(
            "Unknown QUOTA_POLICY '{}'. Supported: off, {}".format(policy, ", ".join(sorted(POLICIES)))
        )
    base = builder(slots)
    if scale > 1:
        base = QuotaPolicy(name=base.name, per_label=_scaled(base.per_label, scale),
                           global_=_scaled(base.global_, scale),
                           per_label_concurrency=base.per_label_concurrency,
                           max_identities=base.max_identities)
    return TokenBudgetLimiter(base, slots, max_output_cap, clock=clock)
