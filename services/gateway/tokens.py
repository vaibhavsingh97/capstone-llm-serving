"""Prompt size: estimates, a guaranteed upper bound, and an exact count.

Why not len(text) // 4: measured with this model's tokenizer (llama-server
/tokenize, b12977), chars/4 under-counts digit-heavy text 2.2x (350 chars of
log lines = 190 tokens, chars/4 says 87) and Hindi 1.6x. See
docs/RESULTS.md "Tokenizer check" and scripts/token_check.py.

Three numbers, three jobs:
  upper_bound()  Qwen3.5 uses a byte-level BPE, so every token covers at
                 least one UTF-8 byte: tokens <= bytes. Add the chat-template
                 overhead and this can never under-count. Cheap, no I/O.
  estimate()     A closer, still conservative guess for quota reservation:
                 digits count 1 each, other text ~3 chars/token. Reconciled
                 later against usage.prompt_tokens, so its error is temporary.
  exact_count()  Ask llama-server to render the chat template (/apply-template)
                 and tokenize it (/tokenize). Exact, but two round trips, so
                 the gateway only calls it when upper_bound() does not fit.
"""
import math
from typing import List, Optional

import httpx

# Measured on b12977 with enable_thinking=false: 1 message renders to 13
# tokens with a 1-token body, 2 -> 19, 4 -> 31. So about 7 fixed (assistant
# header + empty think block) + 6 per message. Rounded up for margin.
TEMPLATE_FIXED_TOKENS = 8
TEMPLATE_PER_MESSAGE_TOKENS = 6


def _overhead(n_messages: int) -> int:
    return TEMPLATE_FIXED_TOKENS + TEMPLATE_PER_MESSAGE_TOKENS * n_messages


def upper_bound(messages: List[dict]) -> int:
    body = sum(len(str(m.get("content", "")).encode("utf-8")) for m in messages)
    return body + _overhead(len(messages))


def _estimate_text(text: str) -> int:
    digits = sum(1 for ch in text if ch.isdigit() and ch.isascii())
    ascii_other = sum(1 for ch in text if ch.isascii()) - digits
    non_ascii_bytes = len(text.encode("utf-8")) - digits - ascii_other
    return digits + math.ceil(ascii_other / 3) + math.ceil(non_ascii_bytes / 3)


def estimate(messages: List[dict]) -> int:
    return sum(_estimate_text(str(m.get("content", ""))) for m in messages) + _overhead(len(messages))


async def exact_count(client: httpx.AsyncClient, base_url: str, messages: List[dict],
                      enable_thinking: bool, timeout_s: float = 3.0) -> Optional[int]:
    """Rendered prompt tokens per llama-server, or None if it could not tell us.

    Both endpoints are served by llama-server's HTTP threads, not by a decode
    slot, so they answer even when every slot is busy (verified locally).
    """
    try:
        r = await client.post(
            base_url + "/apply-template",
            json={"messages": messages, "chat_template_kwargs": {"enable_thinking": enable_thinking}},
            timeout=timeout_s,
        )
        if r.status_code != 200:
            return None
        prompt = r.json().get("prompt")
        if not isinstance(prompt, str):
            return None
        r = await client.post(
            base_url + "/tokenize",
            json={"content": prompt, "add_special": False, "parse_special": True},
            timeout=timeout_s,
        )
        if r.status_code != 200:
            return None
        tokens = r.json().get("tokens")
        return len(tokens) if isinstance(tokens, list) else None
    except (httpx.HTTPError, ValueError):
        return None
