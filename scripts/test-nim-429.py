"""Deterministic regression test for upstream 429 / rate-limit behavior.

Starts scripts/mock-nim.py on a unique port and verifies:
  * With NIM_FORCE_429=1, chat/completions returns HTTP 429 + Retry-After,
    while /health and /v1/models remain unaffected.
  * Without NIM_FORCE_429, chat/completions returns HTTP 200 and
    /v1/models returns the expected model list.

No live provider credentials or network calls are used. The mock binds to a
unique port so an unrelated listener cannot be mistaken for it, and the
normal-mode fixture explicitly clears inherited NIM_FORCE_429 /
NIM_RETRY_AFTER flags.

Usage: python3 scripts/test-nim-429.py
"""
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
MOCK_NIM = os.path.join(ROOT, "mock-nim.py")
TOKEN = "smoke-limiter-token"

# Pick a unique, ephemeral port so startup cannot mistake an unrelated
# listener already bound to the default 8000 for this mock.
def pick_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]

PORT = pick_port()
BASE = f"http://127.0.0.1:{PORT}"


def start_mock(env_extra=None, clear_flags=None):
    env = dict(os.environ)
    # Explicitly clear inherited rate-limit flags so normal mode is not
    # silently affected by the caller's environment.
    env.pop("NIM_FORCE_429", None)
    env.pop("NIM_RETRY_AFTER", None)
    if clear_flags:
        for key in clear_flags:
            env.pop(key, None)
    if env_extra:
        env.update(env_extra)
    env["NIM_PORT"] = str(PORT)
    proc = subprocess.Popen(
        [sys.executable, MOCK_NIM],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    # Wait for this mock (on our unique port) to accept connections.
    for _ in range(50):
        try:
            urllib.request.urlopen(f"{BASE}/health", timeout=1)
            return proc
        except Exception:
            time.sleep(0.2)
    proc.kill()
    proc.wait()
    raise RuntimeError("mock-nim.py did not become healthy on port %d" % PORT)


def stop_mock(proc):
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def get(path):
    req = urllib.request.Request(
        f"{BASE}{path}",
        headers={"Authorization": f"Bearer {TOKEN}"},
        method="GET",
    )
    return urllib.request.urlopen(req, timeout=10)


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


def assert_models_list(resp):
    payload = json.loads(resp.read())
    data = payload["data"]
    assert isinstance(data, list) and len(data) == 1
    assert data[0]["id"] == "nvidia/nemotron-3-ultra-550b-a55b"
    assert data[0]["owned_by"] == "nvidia"


def test_429_mode():
    """With NIM_FORCE_429=1, chat/completions returns 429 + Retry-After;
    /health and /v1/models are unaffected."""
    proc = start_mock({"NIM_FORCE_429": "1", "NIM_RETRY_AFTER": "3"})
    try:
        # chat/completions -> 429 + Retry-After
        try:
            post_chat()
            raise AssertionError("expected HTTP 429, got success")
        except urllib.error.HTTPError as exc:
            assert exc.code == 429, f"expected 429, got {exc.code}"
            retry_after = exc.headers.get("Retry-After")
            assert retry_after == "3", f"expected Retry-After: 3, got {retry_after!r}"
            payload = json.loads(exc.read())
            assert "rate limit" in payload["error"]["message"].lower(), payload
        # /health unaffected
        health = get("/health")
        assert json.loads(health.read()) == {"status": "healthy"}
        # /v1/models unaffected (authenticated)
        models = get("/v1/models")
        assert models.status == 200, f"expected 200, got {models.status}"
        assert_models_list(models)
    finally:
        stop_mock(proc)


def test_normal_mode():
    """Without NIM_FORCE_429, chat/completions returns 200 and /v1/models
    returns the expected model list. Inherited rate-limit flags are cleared."""
    proc = start_mock(clear_flags=["NIM_FORCE_429", "NIM_RETRY_AFTER"])
    try:
        # chat/completions -> 200
        resp = post_chat(stream=False)
        assert resp.status == 200, f"expected 200, got {resp.status}"
        payload = json.loads(resp.read())
        assert payload["choices"][0]["message"]["content"] == "soatrix-route-ok"
        assert payload["choices"][0]["finish_reason"] == "stop"
        # /v1/models -> 200 with expected model list
        models = get("/v1/models")
        assert models.status == 200, f"expected 200, got {models.status}"
        assert_models_list(models)
    finally:
        stop_mock(proc)


def main():
    test_429_mode()
    print("[test-nim-429] PASS: 429 mode returns HTTP 429 + Retry-After; health/models unaffected")
    test_normal_mode()
    print("[test-nim-429] PASS: normal mode returns HTTP 200 completion and /v1/models")
    print("[test-nim-429] ALL PASS")


if __name__ == "__main__":
    main()
