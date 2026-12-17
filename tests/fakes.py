"""TEST DOUBLE: a scripted stand-in for llama-server, used only by unit tests.

It never produces model output; it replays SSE frames that copy the shape
recorded from the real llama-server b12977 (see evidence/local/stage-a-native.txt).
Nothing here is used by the gateway at runtime or in any reported measurement.
"""
import asyncio
import json
from typing import List, Optional

import httpx


def chunk(content=None, finish=None, reasoning=None, usage=None, timings=None):
    delta = {}
    if content is not None:
        delta["content"] = content
    if reasoning is not None:
        delta["reasoning_content"] = reasoning
    obj = {"choices": [{"finish_reason": finish, "index": 0, "delta": delta}], "object": "chat.completion.chunk"}
    if timings:
        obj["timings"] = timings
    if usage is not None:
        obj = {"choices": [], "usage": usage, "object": "chat.completion.chunk"}
    return "data: " + json.dumps(obj) + "\n\n"


def normal_stream(pieces: List[str], prompt_tokens=30):
    frames = [chunk(content=p) for p in pieces]
    frames.append(chunk(finish="stop", timings={"prompt_n": prompt_tokens, "cache_n": 0, "predicted_n": len(pieces)}))
    frames.append(chunk(usage={"completion_tokens": len(pieces), "prompt_tokens": prompt_tokens}))
    frames.append("data: [DONE]\n\n")
    return frames


class FakeLlama:
    def __init__(self):
        self.frames: List[str] = normal_stream(["Hello", ",", " world", "."])
        self.status = 200
        self.error_body = '{"error":{"message":"boom at 10.0.0.12"}}'
        self.hold: Optional[asyncio.Event] = None   # block before the first frame until set
        self.frame_delay = 0.0
        self.connect_error = False
        self.slots = 4
        self.n_ctx = 2048
        self.token_count = 50
        self.started = 0
        self.closed = 0      # upstream streams whose body iterator was closed
        self.completed = 0   # upstream streams that sent every frame
        self.payloads: List[dict] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    async def _body(self):
        self.started += 1
        try:
            if self.hold is not None:
                await self.hold.wait()
            for f in self.frames:
                if self.frame_delay:
                    await asyncio.sleep(self.frame_delay)
                yield f.encode()
            self.completed += 1
        finally:
            self.closed += 1

    async def handler(self, request: httpx.Request) -> httpx.Response:
        if self.connect_error:
            raise httpx.ConnectError("refused", request=request)
        path = request.url.path
        if path == "/v1/chat/completions":
            self.payloads.append(json.loads(request.content))
            if self.status != 200:
                return httpx.Response(self.status, content=self.error_body.encode())
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=self._body())
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/metrics":
            return httpx.Response(200, text="llamacpp:requests_processing 0\nllamacpp:requests_deferred 0\n")
        if path == "/slots":
            return httpx.Response(200, json=[{"id": i, "is_processing": False, "n_ctx": self.n_ctx,
                                              "params": {"secret": "should never leak"}} for i in range(self.slots)])
        if path == "/props":
            return httpx.Response(200, json={"total_slots": self.slots, "build_info": "fake",
                                             "default_generation_settings": {"n_ctx": self.n_ctx}})
        if path == "/apply-template":
            return httpx.Response(200, json={"prompt": "rendered"})
        if path == "/tokenize":
            return httpx.Response(200, json={"tokens": list(range(self.token_count))})
        return httpx.Response(404)
