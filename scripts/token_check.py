"""Compare token estimates with the real Qwen3.5 tokenizer (llama-server /tokenize).

  python3 scripts/token_check.py --url http://127.0.0.1:8080 > evidence/local/token-check.txt

Shows why len(text)//4 is not enough (digits, Hindi) and that the gateway's
byte upper bound never under-counts.
"""
import argparse
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "services", "gateway"))
import tokens  # noqa: E402

SAMPLES = {
    "english": "Explain what a load balancer does in three short paragraphs.",
    "digits": "req-00042 latency=187ms status=200\nreq-00043 latency=194ms status=200\n" * 5,
    "code": "def acquire(self):\n    if self.in_use >= self.capacity:\n        return None\n    self.in_use += 1\n    return Lease(self)\n",
    "hindi": "\u0932\u094b\u0921 \u092c\u0948\u0932\u0947\u0902\u0938\u0930 \u0915\u094d\u092f\u093e \u0915\u0930\u0924\u093e \u0939\u0948? \u0907\u0938\u0947 \u0924\u0940\u0928 \u0935\u093e\u0915\u094d\u092f\u094b\u0902 \u092e\u0947\u0902 \u0938\u092e\u091d\u093e\u0907\u090f\u0964",
}


def post(url, path, body):
    req = urllib.request.Request(url + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=10))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    a = ap.parse_args()
    print("{:<8} {:>6} {:>6} {:>8} {:>8} {:>9} {:>11}".format("sample", "chars", "real", "chars/4", "estimate", "upper_bnd", "rendered"))
    for name, text in SAMPLES.items():
        real = len(post(a.url, "/tokenize", {"content": text})["tokens"])
        msgs = [{"role": "user", "content": text}]
        prompt = post(a.url, "/apply-template", {"messages": msgs, "chat_template_kwargs": {"enable_thinking": False}})["prompt"]
        rendered = len(post(a.url, "/tokenize", {"content": prompt, "add_special": False, "parse_special": True})["tokens"])
        est, ub = tokens.estimate(msgs), tokens.upper_bound(msgs)
        ok = ub >= rendered and est >= rendered
        print("{:<8} {:>6} {:>6} {:>8} {:>8} {:>9} {:>11} {}".format(name, len(text), real, len(text) // 4, est, ub, rendered,
                                                                  "ok" if ok else "UNDER-COUNT"))
    print("estimate/upper_bnd include template overhead; 'rendered' is the full chat-templated prompt per llama-server.")


if __name__ == "__main__":
    main()
