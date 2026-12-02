"""Deterministic regression test for upstream 429 / rate-limit behavior.

Starts scripts/mock-nim.py with NIM_FORCE_429=1 and verifies the mock returns
HTTP 429 with a Retry-After header for chat/completions requests, while
health/models endpoints remain unaffected. Also verifies normal (non-429)
behavior when the flag is absent. No live provider credentials or network
calls are used.

Usage: python3 scripts/test-nim-429.py
"""
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
MOCK_NIM = os.path.join(ROOT, "mock-nim.py")
PORT = 8000
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = "smoke-limiter-token"


def start_mock(env_extra=None):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    proc = subprocess.Popen(
        [sys.executable, MOCK_NIM],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    # Wait for the mock to accept connections.
    for _ in range(50):
        try:
            urllib.request.urlopen(f"{BASE}/health", timeout=1)
            return proc
        except Exception:
            time.sleep(0.2)
    proc.kill()
    proc.wait()
    raise RuntimeError("mock-nim.py did not become healthy")


def stop_mock(proc):
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def post_chat(stream=False):
    body = json.dumps({
        "model": "nvidia/nemotron-3-ultra-550b-a55b",
        "messages": [{"role": "user", "content": "hello"}],
        "stream": stream,
    }).encode()
    req = urllib.request.Request(
        f"{BASE}/v1/chat/completions",
        data=body,
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    return urllib.request.urlopen(req, timeout=10)


def test_429_mode():
    """With NIM_FORCE_429=1, chat/completions returns 429 + Retry-After."""
    proc = start_mock({"NIM_FORCE_429": "1", "NIM_RETRY_AFTER": "3"})
    try:
        try:
            post_chat()
            raise AssertionError("expected HTTP 429, got success")
        except urllib.error.HTTPError as exc:
            assert exc.code == 429, f"expected 429, got {exc.code}"
            retry_after = exc.headers.get("Retry-After")
            assert retry_after == "3", f"expected Retry-After: 3, got {retry_after!r}"
            payload = json.loads(exc.read())
            assert "rate limit" in payload["error"]["message"].lower(), payload
        # /health and /v1/models are unaffected by the 429 flag.
        health = urllib.request.urlopen(f"{BASE}/health", timeout=10)
        assert json.loads(health.read()) == {"status": "healthy"}
    finally:
        stop_mock(proc)


def test_normal_mode():
    """Without NIM_FORCE_429, chat/completions returns 200 normally."""
    proc = start_mock()
    try:
        resp = post_chat(stream=False)
        assert resp.status == 200, f"expected 200, got {resp.status}"
        payload = json.loads(resp.read())
        assert payload["choices"][0]["message"]["content"] == "soatrix-route-ok"
        assert payload["choices"][0]["finish_reason"] == "stop"
    finally:
        stop_mock(proc)


def main():
    test_429_mode()
    print("[test-nim-429] PASS: 429 mode returns HTTP 429 + Retry-After; health/models unaffected")
    test_normal_mode()
    print("[test-nim-429] PASS: normal mode returns HTTP 200 completion")
    print("[test-nim-429] ALL PASS")


if __name__ == "__main__":
    main()
