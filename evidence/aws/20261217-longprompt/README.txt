Long-prompt probe against the final deploy (gateway rev 4), 2026-12-17 14:29:55Z - 14:31:56Z.
Synthetic prompt only (prompt.txt, built by make_prompt.py and sized with the local tokenizer).
Run: source info7375.env && python3 probe.py prompt.txt result.json
Each request: streamed, max_tokens 64, 1,821 input tokens (llama-server count), distinct user_id.

Phase 1, one request alone:
  200, first token after 31.8 s (prefill about 57 tokens/s), done at 36.2 s, finish_reason stop.
Phase 2, four at once (same prompt):
  c1: 200, first token after 0.2 s, done at 78.7 s. The prompt was already cached in that slot
      from phase 1, so this one skipped prefill (an artifact of sending the same prompt).
  c2, c3, c4: HTTP 200 headers, then the connection closed at 60.1 s before any token
      (public ALB idle timeout 60 s; three full prefills shared the 4 vCPUs).
Gateway afterwards (/metrics, result.json): admitted +5, completed +2, aborted +3,
  timeouts 0, upstream_errors 0, breaker closed (consecutive_failures 0), reservations 0,
  all 4 llama-server slots idle.
Meaning: one long prompt works; several long prompts at the same moment can pass the 60 s
idle timeout before the first token. Not changed in code. Possible fix: admit by total
prompt tokens being prefilled (about 3,000 = about 50 s at 57 tokens/s) and answer 429 above it.
