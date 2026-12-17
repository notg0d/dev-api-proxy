"""Small ASGI guard for local authentication, routes, and bounded uploads."""

from __future__ import annotations

import asyncio
import hmac
import json
import re
import time
import weakref
from typing import Callable

from request_telemetry import (
    REQUEST_ID_HEADER, RequestTrace, current, register_request, route_label, route_request, unregister_request,
)

_CONCURRENCY_LIMITERS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, tuple[int, asyncio.Semaphore]] = weakref.WeakKeyDictionary()


def _shared_concurrency_limiter(limit: int) -> asyncio.Semaphore:
    """Return one process-wide request semaphore for the current event loop."""
    loop = asyncio.get_running_loop()
    current_limiter = _CONCURRENCY_LIMITERS.get(loop)
    if current_limiter is None:
        semaphore = asyncio.Semaphore(limit)
        _CONCURRENCY_LIMITERS[loop] = (limit, semaphore)
        return semaphore
    configured_limit, semaphore = current_limiter
    if configured_limit != limit:
        raise RuntimeError("PROXY_MAX_CONCURRENT_REQUESTS changed after request admission started")
    return semaphore


async def _wait_for_request_slot(semaphore: asyncio.Semaphore, receive) -> tuple[bool, list[dict]]:
    """Observe disconnects while queued, preserving other received messages."""
    if not semaphore.locked():
        await semaphore.acquire()
        return True, []
    admission = asyncio.create_task(semaphore.acquire())
    incoming = asyncio.create_task(receive())
    buffered: list[dict] = []
    admitted = False
    try:
        while True:
            done, _ = await asyncio.wait((admission, incoming), return_when=asyncio.FIRST_COMPLETED)
            if incoming in done:
                message = incoming.result()
                buffered.append(message)
                if message["type"] == "http.disconnect":
                    return False, buffered
                incoming = asyncio.create_task(receive())
            if admission in done:
                # Cancellation may race a receive that has already completed.
                # Inspect its result so a disconnect is never consumed silently.
                incoming.cancel()
                await asyncio.gather(incoming, return_exceptions=True)
                if not incoming.cancelled():
                    message = incoming.result()
                    buffered.append(message)
                    if message["type"] == "http.disconnect":
                        return False, buffered
                admitted = True
                return True, buffered
    finally:
        for task in (admission, incoming):
            if not task.done():
                task.cancel()
        await asyncio.gather(admission, incoming, return_exceptions=True)
        # A slot can be acquired at the same instant that the client leaves.
        if not admitted and not admission.cancelled() and admission.exception() is None and admission.result():
            semaphore.release()


# Only these API routes may reach generic upstream forwarding. Model requests
# handled locally still pass through the same method/auth/upload checks.
POST_PATHS = frozenset({
    "/v1/responses", "/responses", "/v1/responses/compact", "/responses/compact",
    "/v1/responses/input_tokens", "/responses/input_tokens",
    "/v1/chat/completions", "/chat/completions", "/v1/completions", "/completions",
    "/v1/messages", "/messages", "/v1/messages/count_tokens", "/messages/count_tokens",
    "/v1/embeddings", "/embeddings", "/v1/moderations", "/moderations",
    "/v1/rerank", "/rerank", "/v1/edits", "/edits",
    "/v1/images/generations", "/v1/images/edits", "/v1/images/variations",
    "/v1/audio/transcriptions", "/v1/audio/translations", "/v1/audio/speech",
})


XINGCHI_PREFIX = "/xingchi"
OMNIAI_PREFIX = "/omniai"
FREEGG_PREFIX = "/freegg"
EXOSAI_PREFIX = "/exosai"
OPENMINDS_PREFIX = "/openminds"
TURBOROUTER_PREFIX = "/turborouter"
OPENMINDS_POST_PATHS = frozenset({
    "/v1/responses", "/v1/responses/compact",
    "/v1/messages", "/v1/messages/count_tokens",
})
OPENMINDS_GEMINI_ACTIONS = frozenset({"generateContent", "streamGenerateContent", "countTokens"})
EXOSAI_POST_PATHS = frozenset({
    "/v1/chat/completions", "/v1/responses", "/v1/messages", "/v1/images/generations",
})
_EXOSAI_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]*(?:/[A-Za-z0-9][A-Za-z0-9._:-]*)*\Z")
NEWAPI_POST_PATHS = frozenset({
    "/v1/responses", "/v1/responses/compact", "/v1/chat/completions", "/v1/completions",
    "/v1/messages", "/v1/embeddings", "/v1/moderations", "/v1/rerank",
    "/v1/images/generations", "/v1/images/edits", "/v1/edits",
    "/v1/audio/transcriptions", "/v1/audio/translations", "/v1/audio/speech",
})


def freegg_upstream_path(path: str) -> str:
    """Map the isolated FreeGG namespace to native New API routes."""
    return _newapi_upstream_path(path, FREEGG_PREFIX)


def turborouter_upstream_path(path: str) -> str:
    """Map the isolated TurboRouter namespace to native New API routes."""
    return _newapi_upstream_path(path, TURBOROUTER_PREFIX)


def exosai_upstream_path(path: str) -> str:
    """Map versioned and unversioned ExosAI aliases to its public API."""
    if not path.startswith(EXOSAI_PREFIX + "/"):
        return ""
    path = path[len(EXOSAI_PREFIX):]
    return path if path.startswith("/v1/") else "/v1" + path


def _exosai_allowed_methods(path: str) -> frozenset[str]:
    path = exosai_upstream_path(path)
    if path in ("/v1/models", "/v1/catalog"):
        return frozenset({"GET"})
    if path in EXOSAI_POST_PATHS:
        return frozenset({"POST"})
    if path.startswith("/v1/models/") and _EXOSAI_MODEL_RE.fullmatch(path[len("/v1/models/"):]):
        return frozenset({"GET"})
    return frozenset()


def _newapi_upstream_path(path: str, prefix: str) -> str:
    if not path.startswith(prefix + "/"):
        return ""
    path = path[len(prefix):]
    return path if path.startswith(("/v1/", "/v1beta/")) else "/v1" + path


def _newapi_allowed_methods(path: str, prefix: str) -> frozenset[str]:
    path = _newapi_upstream_path(path, prefix)
    if path in ("/v1/models", "/v1beta/models", "/v1beta/openai/models"):
        return frozenset({"GET"})
    if path in NEWAPI_POST_PATHS:
        return frozenset({"POST"})
    if path.startswith("/v1/models/") and _XINGCHI_MODEL_RE.fullmatch(path[len("/v1/models/"):]):
        return frozenset({"GET"})
    if path.startswith(("/v1beta/models/", "/v1/models/")):
        model, separator, action = path.split("/models/", 1)[1].partition(":")
        if separator and _XINGCHI_MODEL_RE.fullmatch(model) and action in {
            "generateContent", "streamGenerateContent", "embedContent", "batchEmbedContents",
        }:
            return frozenset({"POST"})
    return frozenset()


def openminds_upstream_path(path: str) -> str:
    """Map the isolated OpenMinds namespace to its native routes."""
    return _newapi_upstream_path(path, OPENMINDS_PREFIX)


def _openminds_allowed_methods(path: str) -> frozenset[str]:
    # OpenMinds exposes only model discovery plus its Codex/Claude/Gemini
    # generation surfaces. Chat Completions is a local conversion facade
    # (never forwarded as Chat); embeddings, media, and single-model
    # lookups are rejected upstream and are not forwarded.
    upstream_path = openminds_upstream_path(path)
    if upstream_path in ("/v1/models", "/v1beta/models"):
        return frozenset({"GET"})
    if upstream_path in OPENMINDS_POST_PATHS or upstream_path == "/v1/chat/completions":
        return frozenset({"POST"})
    if upstream_path.startswith("/v1beta/models/"):
        model, separator, action = upstream_path[len("/v1beta/models/"):].partition(":")
        if separator and _XINGCHI_MODEL_RE.fullmatch(model) and action in OPENMINDS_GEMINI_ACTIONS:
            return frozenset({"POST"})
    return frozenset()


XINGCHI_MESSAGES_UPSTREAM_PATHS = frozenset({
    "/v1/messages", "/v1/messages/count_tokens",
    "/antigravity/v1/messages", "/antigravity/v1/messages/count_tokens",
})
XINGCHI_POST_PATHS = XINGCHI_MESSAGES_UPSTREAM_PATHS | frozenset({
    "/v1/responses", "/v1/responses/compact", "/v1/responses/input_tokens",
    "/v1/chat/completions",
    "/v1/embeddings", "/v1/images/generations", "/v1/images/edits",
    "/v1/images/generations/async", "/v1/images/edits/async",
    "/backend-api/codex/responses", "/backend-api/codex/responses/compact",
    "/backend-api/codex/responses/input_tokens",
})
XINGCHI_GET_PATHS = frozenset({
    "/v1/models", "/v1/usage", "/v1/sub2api/billing", "/backend-api/codex/models",
    "/antigravity/models", "/antigravity/v1/models", "/antigravity/v1/usage",
    "/v1beta/models", "/antigravity/v1beta/models",
})
# The local /xingchi/codex namespace is an OpenAI-compatible façade. Chat
# Completions are translated locally and sent to the Codex Responses endpoint.
XINGCHI_CODEX_CHAT_PATHS = frozenset({"/backend-api/codex/chat/completions"})
_XINGCHI_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_XINGCHI_GEMINI_ACTIONS = frozenset({"generateContent", "streamGenerateContent", "countTokens", "embedContent", "batchEmbedContents"})


def xingchi_upstream_path(path: str) -> str:
    """Map only the fixed Xingchi namespace; unversioned aliases use /v1."""
    return _sub2api_upstream_path(path, XINGCHI_PREFIX)


def omniai_upstream_path(path: str) -> str:
    """Map the isolated OmniAi namespace to the Sub2API gateway routes."""
    return _sub2api_upstream_path(path, OMNIAI_PREFIX)


def _sub2api_upstream_path(path: str, prefix: str) -> str:
    if not path.startswith(prefix + "/"):
        return ""
    codex_prefix = prefix + "/codex/"
    if path.startswith(codex_prefix):
        # Map /xingchi/codex[/v1]/... to the upstream Sub2API-compatible
        # /backend-api/codex/... path without exposing an arbitrary proxy.
        relative = path[len(codex_prefix):]
        if relative.startswith("v1/"):
            relative = relative[3:]
        return "/backend-api/codex/" + relative
    upstream_path = path[len(prefix):]
    if not upstream_path.startswith(("/v1/", "/v1beta/", "/antigravity/", "/backend-api/codex/")):
        upstream_path = "/v1" + upstream_path
    return upstream_path


def _xingchi_allowed_methods(path: str) -> frozenset[str]:
    return _sub2api_allowed_methods(path, XINGCHI_PREFIX)


def _sub2api_allowed_methods(path: str, prefix: str) -> frozenset[str]:
    upstream_path = _sub2api_upstream_path(path, prefix)
    if path.startswith(prefix + "/codex/") and upstream_path in XINGCHI_CODEX_CHAT_PATHS:
        return frozenset({"POST"})
    if upstream_path in XINGCHI_GET_PATHS:
        return frozenset({"GET"})
    if upstream_path in XINGCHI_POST_PATHS:
        return frozenset({"POST"})
    for prefix in ("/v1/models/", "/v1beta/models/", "/antigravity/v1beta/models/", "/v1/images/tasks/"):
        if not upstream_path.startswith(prefix):
            continue
        model, separator, action = upstream_path[len(prefix):].partition(":")
        if not _XINGCHI_MODEL_RE.fullmatch(model):
            return frozenset()
        if separator:
            if "v1beta" in prefix and action in _XINGCHI_GEMINI_ACTIONS:
                return frozenset({"POST"})
            return frozenset()
        return frozenset({"GET"})
    return frozenset()


def allowed_methods(path: str) -> frozenset[str]:
    if path.startswith(EXOSAI_PREFIX + "/"):
        return _exosai_allowed_methods(path)
    if path.startswith(OPENMINDS_PREFIX + "/"):
        return _openminds_allowed_methods(path)
    if path.startswith(TURBOROUTER_PREFIX + "/"):
        return _newapi_allowed_methods(path, TURBOROUTER_PREFIX)
    if path.startswith(FREEGG_PREFIX + "/"):
        return _newapi_allowed_methods(path, FREEGG_PREFIX)
    if path.startswith(OMNIAI_PREFIX + "/"):
        return _sub2api_allowed_methods(path, OMNIAI_PREFIX)
    if path.startswith(XINGCHI_PREFIX + "/"):
        return _xingchi_allowed_methods(path)
    if path in ("/_health", "/_stats", "/v1/models", "/models"):
        return frozenset({"GET"})
    for prefix in ("/v1/models/", "/models/"):
        if path.startswith(prefix) and path[len(prefix):] and "/" not in path[len(prefix):]:
            return frozenset({"GET"})
    if path in POST_PATHS:
        return frozenset({"POST"})
    return frozenset()


class ProxyRequestGuard:
    """Reject before upstream work; replay only a complete, size-bounded body.

    Settings are callables so both applications use the same live configuration.
    This is pure ASGI, not BaseHTTPMiddleware, to preserve SSE cancellation.
    """

    def __init__(
        self, app, *, token: Callable[[], str], max_body_bytes: Callable[[], int],
        upload_timeout_s: Callable[[], float], stats: dict, provider_outcomes: dict | None = None,
        max_concurrent_requests: Callable[[], int] | None = None,
    ):
        self.app = app
        self.token = token
        self.max_body_bytes = max_body_bytes
        self.upload_timeout_s = upload_timeout_s
        self.stats = stats
        self.provider_outcomes = provider_outcomes
        self.max_concurrent_requests = max_concurrent_requests or (lambda: 0)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        methods = allowed_methods(path)
        if path in ("/_health", "/_stats"):
            await self._handle_request(scope, receive, send, methods)
            return
        provider = (next((prefix[1:] for prefix in (XINGCHI_PREFIX, OMNIAI_PREFIX, FREEGG_PREFIX, EXOSAI_PREFIX, OPENMINDS_PREFIX, TURBOROUTER_PREFIX)
                          if path.startswith(prefix + "/")), "primary") if methods else "local")
        method = scope.get("method")
        trace = RequestTrace(method if method in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"} else "OTHER",
                             route_label(path) if methods else "/<unmatched>", provider)
        token = current.set(trace)
        track_session = not (method == "GET" and "models" in path.split("/"))
        if track_session:
            register_request(trace)
        self.stats["http_requests_total"] = self.stats.get("http_requests_total", 0) + 1
        self.stats["http_requests_active"] = self.stats.get("http_requests_active", 0) + 1
        failed = raised = cancelled = False

        async def measured_receive():
            message = await receive()
            if message["type"] == "http.disconnect" and not trace.complete:
                trace.disconnected = True
            return message

        async def measured_send(message):
            nonlocal failed
            if message["type"] == "http.response.start":
                failed = message["status"] >= 400
                headers = [(name, value) for name, value in message.get("headers", ())
                           if name.lower() != REQUEST_ID_HEADER]
                trace.observe_headers(message["status"], headers)
                message = {**message, "headers": [*headers, (REQUEST_ID_HEADER, trace.request_id.encode("ascii"))]}
            try:
                await send(message)
            except OSError:
                trace.disconnected = True
                raise
            if message["type"] == "http.response.body":
                body = message.get("body", b"")
                trace.bytes_received += len(body)
                if not message.get("more_body", False):
                    trace.complete = True
                    trace.observe_body(body)

        try:
            await self._handle_request(scope, measured_receive, measured_send, methods)
        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception:
            failed = raised = True
            raise
        finally:
            try:
                self.stats["http_requests_active"] -= 1
                if failed:
                    self.stats["http_errors_total"] = self.stats.get("http_errors_total", 0) + 1
                outcome = trace.finish(raised=raised, cancelled=cancelled)
                if self.provider_outcomes is not None:
                    counts = self.provider_outcomes.setdefault(trace.provider, {})
                    counts[outcome] = counts.get(outcome, 0) + 1
            finally:
                if track_session:
                    unregister_request(trace)
                current.reset(token)

    async def _handle_request(self, scope, receive, send, methods):
        async def reject(status: int, code: str, message: str, extra_headers=()):
            self.stats["requests_rejected_total"] += 1
            body = json.dumps({"error": {
                "type": "invalid_request_error" if status in (400, 404, 405, 408, 413) else "authentication_error",
                "code": code, "message": message,
            }}).encode("utf-8")
            await send({"type": "http.response.start", "status": status, "headers": [
                (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"), *extra_headers,
            ]})
            await send({"type": "http.response.body", "body": body})

        path = scope.get("path", "")
        if not methods:
            await reject(404, "not_found", "This proxy does not forward this API route")
            return

        # Health remains readable for the supervisor. All other routes,
        # including counters, require the separate local token when enabled.
        expected = self.token()
        if expected and path != "/_health":
            supplied = [v for k, v in scope.get("headers", ()) if k.lower() == b"x-proxy-token"]
            if len(supplied) != 1 or not hmac.compare_digest(supplied[0], expected.encode("utf-8")):
                await reject(401, "proxy_auth_required", "Supply the local proxy token in X-Proxy-Token")
                return

        if scope.get("method") not in methods:
            await reject(405, "method_not_allowed", "This method is not permitted on this API route",
                         ((b"allow", ", ".join(sorted(methods)).encode()),))
            return

        lengths = [v for k, v in scope.get("headers", ()) if k.lower() == b"content-length"]
        if lengths:
            if len(lengths) != 1 or not lengths[0].isdigit():
                await reject(400, "invalid_content_length", "Content-Length must be one non-negative integer")
                return
            try:
                length = int(lengths[0])
            except ValueError:
                await reject(400, "invalid_content_length", "Content-Length is too large to parse")
                return
            if length > self.max_body_bytes():
                await reject(413, "payload_too_large", "Request body exceeds PROXY_MAX_BODY_BYTES")
                return

        body = bytearray()
        deadline = time.monotonic() + self.upload_timeout_s()
        while True:
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                message = await asyncio.wait_for(receive(), timeout=remaining)
            except asyncio.TimeoutError:
                await reject(408, "request_upload_timeout", "Request upload exceeded PROXY_BODY_UPLOAD_TIMEOUT_S")
                return
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > self.max_body_bytes():
                await reject(413, "payload_too_large", "Request body exceeds PROXY_MAX_BODY_BYTES")
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break

        if body.lstrip().startswith(b"{"):
            try:
                payload = json.loads(body)
            except (ValueError, UnicodeDecodeError, RecursionError):
                pass
            else:
                if isinstance(payload, dict):
                    route_request(model=payload.get("model"))
                    if not payload.get("model") and (match := re.search(
                        r"/models/([^/:]+):(?:streamGenerateContent|generateContent)$", path,
                    )):
                        route_request(model=match[1])
                    if (trace := current.get()) is not None:
                        trace.usage.request(payload)

        delivered = False
        buffered: list[dict] = []

        async def replay_receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            # Keep the original disconnect channel alive for StreamingResponse.
            if buffered:
                return buffered.pop(0)
            return await receive()

        limit = self.max_concurrent_requests()
        semaphore = _shared_concurrency_limiter(limit) if limit > 0 and path not in {"/_health", "/_stats"} else None
        if semaphore is not None:
            admitted, buffered = await _wait_for_request_slot(semaphore, receive)
            if not admitted:
                return
        try:
            await self.app(scope, replay_receive, send)
        finally:
            if semaphore is not None:
                semaphore.release()
