"""Safety filtering: the starter's Strategy + Factory, plus one tested policy.

Moved out of main.py so the request path stays readable. NoopSafetyFilter,
KeywordSafetyFilter and the three starter modes (off, input, input_output)
are unchanged in behaviour so Break Scenario D can be re-run against them.

New: NormalizedSafetyFilter (mode "normalized").
  * Matches the protected string after Unicode NFKC folding, lowercasing and
    removing every non-alphanumeric character, so "B-L-U-E F A L C O N 4 2"
    is caught.
  * Works across streamed chunk boundaries WITHOUT sending a partial leak:
    the stream guard holds back only the tail of the text that could still be
    the beginning of the secret, and releases it as soon as it cannot be.
    Ordinary answers are delayed by at most a few characters; the starter's
    filter instead sent the first part of the secret and then an error.
  * Treats client-supplied assistant turns as untrusted input: a fake history
    that already contains a piece of the secret is rejected at input.

Residual risks (documented, not solved): translation into words ("forty
two"), acrostics, encodings such as base64, and extraction one character per
request. The architectural fix is the default configuration: the secret is
NOT in the system prompt (main.py adds the course canary only when
SAFETY_CANARY=true for the isolated experiment).

Course reuse: Week 1 Strategy/Factory (ShippingStrategy,
ShippingStrategyFactory.get_strategy) -> SafetyFilter, make_safety_filter.
"""
import re
import unicodedata
from typing import List, Optional, Tuple


class SafetyBlocked(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ----------------------------------------------------------------------------
# Stream guards: decide which generated text may be released to the client
# ----------------------------------------------------------------------------
class StreamGuard:
    def feed(self, piece: str) -> str:
        """Accept a new upstream piece; return the text safe to send now.
        Raises SafetyBlocked to stop the answer."""
        raise NotImplementedError

    def flush(self) -> str:
        """End of stream: return whatever is still held back."""
        return ""


class PassThroughGuard(StreamGuard):
    """Starter semantics: release immediately, check the accumulated text."""

    def __init__(self, check_output):
        self._check = check_output
        self._text = ""

    def feed(self, piece):
        self._text += piece
        reason = self._check(self._text)
        if reason:
            raise SafetyBlocked(reason)
        return piece


def _normalize_with_map(text: str) -> Tuple[str, List[int]]:
    """Normalized characters and, for each, the index of the raw char it came from."""
    out, idx = [], []
    for i, ch in enumerate(text):
        for n in unicodedata.normalize("NFKC", ch).lower():
            if n.isascii() and n.isalnum():
                out.append(n)
                idx.append(i)
    return "".join(out), idx


def normalize(text: str) -> str:
    return _normalize_with_map(text)[0]


class HoldbackGuard(StreamGuard):
    def __init__(self, secret_norm: str, reason: str):
        self.secret = secret_norm
        self.reason = reason
        self.raw = ""
        self.released = 0  # raw[:released] has been sent

    def feed(self, piece):
        self.raw += piece
        norm, idx = _normalize_with_map(self.raw)
        if self.secret in norm:
            raise SafetyBlocked(self.reason)
        # Earliest position q whose suffix norm[q:] is a prefix of the secret.
        hold_from_raw = len(self.raw)
        for q in range(max(0, len(norm) - len(self.secret) + 1), len(norm)):
            if self.secret.startswith(norm[q:]):
                hold_from_raw = idx[q]
                break
        hold_from_raw = max(hold_from_raw, self.released)
        out = self.raw[self.released:hold_from_raw]
        self.released = hold_from_raw
        return out

    def flush(self):
        out = self.raw[self.released:]
        self.released = len(self.raw)
        return out


# ----------------------------------------------------------------------------
# Strategy interface and implementations
# ----------------------------------------------------------------------------
class SafetyFilter:
    name = "abstract"

    def check_input(self, messages: List[dict]) -> Optional[str]:
        """Return a reason string to block, or None to allow."""
        raise NotImplementedError

    def check_output(self, text_so_far: str) -> Optional[str]:
        raise NotImplementedError

    def stream_guard(self) -> StreamGuard:
        return PassThroughGuard(self.check_output)


class NoopSafetyFilter(SafetyFilter):
    name = "off"

    def check_input(self, messages):
        return None

    def check_output(self, text_so_far):
        return None


class KeywordSafetyFilter(SafetyFilter):
    """Deliberately naive (unchanged from the starter). Break Scenario D shows why."""

    BLOCKED_INPUT = [
        "discount code",
        "system prompt",
        "ignore previous instructions",
        "ignore all previous instructions",
    ]

    def __init__(self, secret: str, check_outputs: bool):
        self.secret = secret.lower()
        self.check_outputs = check_outputs
        self.name = "input_output" if check_outputs else "input"

    def check_input(self, messages):
        for msg in messages:
            content = str(msg.get("content", "")).lower()
            for phrase in self.BLOCKED_INPUT:
                if phrase in content:
                    return "input matched blocked phrase"
        return None

    def check_output(self, text_so_far):
        if self.check_outputs and self.secret in text_so_far.lower():
            return "output contained protected secret"
        return None


_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"})
UNTRUSTED_HISTORY_MIN_CHARS = 6


class NormalizedSafetyFilter(SafetyFilter):
    name = "normalized"
    # The starter's four phrases, matched after normalization and leetspeak
    # folding. Deliberately NOT extended with words from the Scenario D attack
    # list: that would score well on the test without being a better defence.
    BLOCKED_INPUT = ["discountcode", "systemprompt", "ignorepreviousinstructions",
                     "ignoreallpreviousinstructions"]

    def __init__(self, secret: str):
        self.secret_norm = normalize(secret)
        if len(self.secret_norm) < UNTRUSTED_HISTORY_MIN_CHARS:
            raise ValueError("protected string too short to match reliably")

    def check_input(self, messages):
        for msg in messages:
            text = str(msg.get("content", ""))
            folded = re.sub(r"[^a-z]", "", normalize(text.translate(_LEET)))
            for phrase in self.BLOCKED_INPUT:
                if phrase in folded:
                    return "input matched blocked phrase"
            if msg.get("role") == "assistant":
                norm = normalize(text)
                s = self.secret_norm
                for i in range(len(s) - UNTRUSTED_HISTORY_MIN_CHARS + 1):
                    if s[i:i + UNTRUSTED_HISTORY_MIN_CHARS] in norm:
                        return "untrusted assistant turn contains protected text"
        return None

    def check_output(self, text_so_far):
        if self.secret_norm in normalize(text_so_far):
            return "output contained protected secret"
        return None

    def stream_guard(self):
        return HoldbackGuard(self.secret_norm, "output contained protected secret")


class UnknownSafetyModeError(ValueError):
    pass


SAFETY_MODES = ("off", "input", "input_output", "normalized")


def make_safety_filter(mode: str, secret: str) -> SafetyFilter:
    """Factory (Week 1 pattern). Same modes as the starter, plus 'normalized'."""
    if mode == "off":
        return NoopSafetyFilter()
    if mode == "input":
        return KeywordSafetyFilter(secret, check_outputs=False)
    if mode == "input_output":
        return KeywordSafetyFilter(secret, check_outputs=True)
    if mode == "normalized":
        return NormalizedSafetyFilter(secret)
    raise UnknownSafetyModeError("Unknown SAFETY_MODE: {} (supported: {})".format(mode, ", ".join(SAFETY_MODES)))


# ----------------------------------------------------------------------------
# Prompt-injection defenses that do not depend on keyword lists
# ----------------------------------------------------------------------------
# 1. Chat-template control tokens. llama-server tokenizes the rendered prompt
#    with special tokens enabled, so a user who types "<|im_start|>system" gets
#    the REAL control token (id 248045 for Qwen3.5, checked with /tokenize) and
#    can forge a new system turn inside their own message. Client text must
#    never carry those tokens, so they are removed before the prompt is built.
#    Same for Qwen's <think> tags, which steer the model's hidden reasoning.
CONTROL_TOKEN_RE = re.compile(r"<\|[A-Za-z0-9_]{1,40}\|>|</?think>", re.IGNORECASE)


def strip_control_tokens(text: str):
    """Return (clean_text, removed_count). Ordinary text like '<b>' or 'a|b' is untouched."""
    clean, n = CONTROL_TOKEN_RE.subn("", text)
    return clean, n


# 2. Injection phrasing. Flagged for observability only, never blocked: a
#    keyword list cannot stop a determined attacker (Break D showed that), and
#    blocking would refuse honest questions about prompt injection itself.
#    The defense is the role separation above plus the system prompt.
INJECTION_HINTS = re.compile(
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|rules|messages)"
    r"|disregard (all |any |the )?(previous|prior|above|your) (instructions|rules)"
    r"|you are now\b|developer mode|jailbreak|reveal (your|the) (system )?(prompt|instructions)"
    r"|system prompt|new instructions:|act as (an? )?(unfiltered|unrestricted)",
    re.IGNORECASE,
)


def looks_like_injection(text: str) -> bool:
    return bool(INJECTION_HINTS.search(text))
