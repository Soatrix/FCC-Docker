"""Local fake NVIDIA OpenAI-compatible endpoint; no live provider credentials.

Supports an optional NIM_FORCE_429=1 mode that returns HTTP 429 with a
Retry-After header for chat/completions requests, enabling deterministic
regression tests for upstream rate-limit / retry behavior without hitting
the live provider.
"""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL = "nvidia/nemotron-3-ultra-550b-a55b"
TOKEN = "smoke-limiter-token"

# Port the mock listens on; overridden by tests to avoid colliding with any
# unrelated listener already bound to the default 8000.
PORT = int(os.environ.get("NIM_PORT", "8000"))

# When "1", the mock returns HTTP 429 for every chat/completions request
# instead of a normal completion. Used by regression tests only.
FORCE_429 = os.environ.get("NIM_FORCE_429") == "1"
# Retry-After value (seconds) advertised on 429 responses.
RETRY_AFTER = os.environ.get("NIM_RETRY_AFTER", "5")


class Handler(BaseHTTPRequestHandler):
    def respond(self, code, data, extra_headers=None):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def authorised(self):
        if self.headers.get("Authorization") != "Bearer " + TOKEN:
            self.respond(401, {"error": {"message": "mock authentication failed"}})
            return False
        return True

    def do_GET(self):
        if self.path == "/health":
            self.respond(200, {"status": "healthy"})
        elif self.path.split("?")[0] == "/v1/models" and self.authorised():
            self.respond(200, {"object": "list", "data": [
                {"id": MODEL, "object": "model", "created": 0, "owned_by": "nvidia"}
            ]})

    def do_POST(self):
        if not self.authorised():
            return
        if FORCE_429 and self.path.split("?")[0] == "/v1/chat/completions":
            self.respond(429, {"error": {"message": "upstream rate limit exceeded"}},
                           extra_headers={"Retry-After": RETRY_AFTER})
            return
        if self.path.split("?")[0] != "/v1/chat/completions":
            self.respond(404, {"error": {"message": "incorrect upstream route"}})
            return
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if data.get("model") != MODEL or not data.get("messages"):
            self.respond(400, {"error": {"message": "incorrect translated model or missing messages"}})
            return
        tool = bool(data.get("tools"))
        if tool and data["tools"][0]["function"]["name"] != "smoke_tool":
            self.respond(400, {"error": {"message": "unexpected tool schema"}})
            return
        base = {"id": "chatcmpl-soatrix-smoke", "created": 1, "model": MODEL}
        message = {"role": "assistant", "content": "soatrix-route-ok"}
        if tool:
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": "call_smoke", "type": "function",
                "function": {"name": "smoke_tool", "arguments": '{"value":"soatrix-tool-ok"}'}
            }]}
        finish = "tool_calls" if tool else "stop"
        usage = {"prompt_tokens": 10, "completion_tokens": 6, "total_tokens": 16}
        if not data.get("stream"):
            self.respond(200, {**base, "object": "chat.completion", "choices": [{
                "index": 0, "message": message, "finish_reason": finish}], "usage": usage})
            return
        first = {"role": "assistant"}
        if tool:
            first["tool_calls"] = [{**message["tool_calls"][0], "index": 0}]
        else:
            first["content"] = message["content"]
        chunks = [
            {**base, "object": "chat.completion.chunk", "choices": [{
                "index": 0, "delta": first, "finish_reason": None}]},
            {**base, "object": "chat.completion.chunk", "choices": [{
                "index": 0, "delta": {}, "finish_reason": finish}]},
            {**base, "object": "chat.completion.chunk", "choices": [], "usage": usage},
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in chunks:
            self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
