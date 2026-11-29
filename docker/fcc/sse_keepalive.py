"""FCC Docker's Anthropic SSE transport keep-alive (no provider retries)."""
import asyncio
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil

PING = 'event: ping\ndata: {"type":"ping"}\n\n'
_END = object()


def _interval():
    value = float(os.environ.get("FCC_SSE_KEEPALIVE_SECONDS", "15"))
    if not math.isfinite(value) or not (value == 0 or 1 <= value <= 60):
        raise ValueError("FCC_SSE_KEEPALIVE_SECONDS must be 0 or 1-60")
    return value


def _headers(headers):
    result = {k: v for k, v in headers.items()
              if k.lower() not in {"cache-control", "x-accel-buffering", "content-length"}}
    result.update({"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})
    return result


def _error_frame(response=None):
    # HTTP status cannot be changed after SSE headers have been committed.
    # Keep FCC's own Anthropic error payload if it has one.
    payload = {"type": "error", "error": {
        "type": "api_error", "message": "Inference stream failed before completion."
    }}
    if response is not None and response.status_code >= 400:
        try:
            candidate = json.loads(response.body)
            if (isinstance(candidate, dict) and candidate.get("type") == "error"
                    and isinstance(candidate.get("error"), dict)):
                payload = candidate
        except (AttributeError, ValueError, TypeError):
            pass
    return "event: error\ndata: " + json.dumps(payload, separators=(",", ":")) + "\n\n"


class KeepaliveBody:
    """One bounded reader, never cancel inference merely to emit a heartbeat."""

    def __init__(self, interval, response_type, *, source=None, pending=None):
        self.interval = interval
        self.response_type = response_type
        self.source = source
        self.pending = pending
        self.inner = None
        self.reader = None
        self.queue = asyncio.Queue(maxsize=1)
        self.first_ping = pending is not None
        self.done = False
        self.closed = False

    def __aiter__(self):
        return self

    async def _read(self):
        try:
            async for chunk in self.source:
                # FCC PublicResponseStream publishes complete SSE packets.
                await self.queue.put(chunk)
        except Exception:
            # FCC normally emits its own terminal error frames. If an
            # unexpected exception escapes, never manufacture message_stop.
            await self.queue.put(_error_frame())
        await self.queue.put(_END)

    async def __anext__(self):
        if self.done or self.closed:
            raise StopAsyncIteration
        if self.first_ping:
            self.first_ping = False
            return PING
        if self.pending is not None:
            if not (await asyncio.wait({self.pending}, timeout=self.interval))[0]:
                return PING
            task, self.pending = self.pending, None
            try:
                response = task.result()
            except Exception:
                self.done = True
                return _error_frame()
            if not isinstance(response, self.response_type):
                self.done = True
                return _error_frame(response)
            self.inner = response
            self.source = response.body_iterator
        if self.reader is None:
            self.reader = asyncio.create_task(self._read(), name="fcc-sse-reader")
        try:
            chunk = await asyncio.wait_for(self.queue.get(), timeout=self.interval)
        except TimeoutError:
            return PING
        if chunk is _END:
            self.done = True
            raise StopAsyncIteration
        return chunk

    async def aclose(self):
        if self.closed:
            return
        self.closed = True
        # Disconnect/termination must cancel the pending work and close the
        # original stream before FCC releases its response-scoped resources.
        if self.pending is not None:
            self.pending.cancel()
            result, = await asyncio.gather(self.pending, return_exceptions=True)
            self.pending = None
            if isinstance(result, self.response_type):
                self.inner = result
        if self.reader is not None:
            self.reader.cancel()
            await asyncio.gather(self.reader, return_exceptions=True)
        if self.inner is not None:
            await self.inner.aclose()
        elif self.source is not None:
            close = getattr(self.source, "aclose", None)
            if close is not None:
                await close()


def wrap_anthropic_response(original, response_type, headers, *, interval=None):
    interval = _interval() if interval is None else interval
    if interval == 0:
        return original

    async def wrapped(*args, **kwargs):
        # Allow ordinary fast HTTP errors (including rate limits) to retain
        # their original status and headers. Commit SSE only when necessary.
        task = asyncio.create_task(original(*args, **kwargs), name="fcc-sse-prefetch")
        try:
            ready, _ = await asyncio.wait({task}, timeout=interval)
            if ready:
                response = task.result()
                if isinstance(response, response_type):
                    response.body_iterator = KeepaliveBody(
                        interval, response_type, source=response.body_iterator
                    )
                    response.headers["Cache-Control"] = "no-cache, no-transform"
                    response.headers["X-Accel-Buffering"] = "no"
                return response
            return response_type(
                KeepaliveBody(interval, response_type, pending=task),
                media_type="text/event-stream",
                headers=_headers(headers),
            )
        except BaseException:
            task.cancel()
            result, = await asyncio.gather(task, return_exceptions=True)
            if isinstance(result, response_type):
                await result.aclose()
            raise

    return wrapped


def install():
    """Install alongside the pinned FCC package; fail closed on API drift."""
    import ast

    spec = importlib.util.find_spec("free_claude_code")
    if spec is None or not spec.submodule_search_locations:
        raise SystemExit("FCC package missing")
    api = Path(next(iter(spec.submodule_search_locations))) / "api"
    target = api / "response_streams.py"
    source = target.read_text()
    tree = ast.parse(source)
    names = {node.name for node in tree.body
             if isinstance(node, (ast.ClassDef, ast.AsyncFunctionDef, ast.FunctionDef))}
    if not {"ManagedStreamingResponse", "anthropic_sse_streaming_response"} <= names:
        raise SystemExit("FCC streaming API changed; review the keep-alive integration")
    marker = "# Soatrix FCC Docker SSE transport hook"
    if marker in source:
        raise SystemExit("FCC SSE hook already installed")
    shutil.copyfile(__file__, api / "soatrix_sse_keepalive.py")
    target.write_text(source + "\n" + marker + "\n"
        "from .soatrix_sse_keepalive import wrap_anthropic_response\n"
        "anthropic_sse_streaming_response = wrap_anthropic_response(\n"
        "    anthropic_sse_streaming_response, ManagedStreamingResponse,\n"
        "    ANTHROPIC_SSE_RESPONSE_HEADERS,\n"
        ")\n")


if __name__ == "__main__":
    install()
