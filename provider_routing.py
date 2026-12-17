"""Route provider-qualified model IDs through the existing isolated relays."""

from __future__ import annotations

import json
import os
from typing import Callable

from request_guard import XINGCHI_MESSAGES_UPSTREAM_PATHS, allowed_methods, xingchi_upstream_path
from request_telemetry import current, route_request


PROVIDER_LABELS = {"xingchi": "Xingchi", "omniai": "OmniAi", "freegg": "FreeGG", "exosai": "ExosAI", "openminds": "OpenMinds", "turborouter": "TurboRouter"}
XINGCHI_ANTHROPIC_KEY_ENV = "XINGCHI_ANTHROPIC_API_KEY"
_XINGCHI_ANTHROPIC_UPSTREAM_PATHS = XINGCHI_MESSAGES_UPSTREAM_PATHS | frozenset({
    "/antigravity/models", "/antigravity/v1/models",
})
_RETIRED_PROVIDER_ALIASES = frozenset({"moyuu"})
_ANTHROPIC_ROUTING_PATHS = frozenset({
    "/v1/messages", "/messages", "/v1/messages/count_tokens", "/messages/count_tokens",
})
MODEL_ROUTING_PATHS = _ANTHROPIC_ROUTING_PATHS | frozenset({
    "/v1/responses", "/responses", "/v1/responses/compact", "/responses/compact",
    "/v1/responses/input_tokens", "/responses/input_tokens",
    "/v1/chat/completions", "/chat/completions",
})
_CLIENT_CREDENTIAL_HEADERS = frozenset({
    b"authorization", b"x-api-key", b"x-goog-api-key", b"cookie", b"chatgpt-account-id",
    b"openai-organization", b"openai-project", b"proxy-authorization",
})
_PROVIDER_AUTH_HEADERS = frozenset({b"authorization", b"x-api-key", b"x-goog-api-key"})


def is_retired_model_alias(model: str) -> bool:
    provider, separator, _ = model.partition("/")
    return bool(separator) and provider.lower() in _RETIRED_PROVIDER_ALIASES


def split_model_alias(model: str) -> tuple[str, str] | None:
    provider, separator, upstream_model = model.partition("/")
    provider = provider.lower()
    if not separator or provider not in PROVIDER_LABELS:
        return None
    if not upstream_model.strip() or any(ord(char) < 32 for char in upstream_model):
        raise ValueError("A provider-qualified model ID must include an upstream model name")
    return provider, upstream_model


def provider_fallback_keys(provider: str, path: str) -> tuple[str, ...]:
    """Return the credential variables in priority order for a local native path."""
    provider_key = provider.upper() + "_API_KEY"
    if provider == "xingchi" and xingchi_upstream_path(path) in _XINGCHI_ANTHROPIC_UPSTREAM_PATHS:
        return XINGCHI_ANTHROPIC_KEY_ENV, provider_key
    return (provider_key,)


class ProviderModelRouter:
    """Run inside ProxyRequestGuard so auth and upload checks happen first.

    An alias can reuse a client key only when its inbound native namespace
    matches the selected provider. Cross-provider aliases use the selected
    provider's proxy-side key; client credentials never cross namespaces.
    """

    def __init__(self, app, *, max_body_bytes: Callable[[], int], stats: dict):
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.stats = stats

    async def __call__(self, scope, receive, send):
        inbound_provider = None
        relative_path = scope.get("path", "")
        for provider in PROVIDER_LABELS:
            prefix = "/" + provider
            if relative_path.startswith(prefix + "/"):
                inbound_provider = provider
                relative_path = relative_path[len(prefix):]
                break
        if (scope["type"] != "http" or scope.get("method") != "POST"
                or relative_path not in MODEL_ROUTING_PATHS):
            await self.app(scope, receive, send)
            return

        async def reject(status: int, code: str, message: str):
            self.stats["requests_rejected_total"] += 1
            body = json.dumps({"error": {
                "type": "invalid_request_error", "code": code, "message": message, "retryable": False,
            }}).encode("utf-8")
            await send({"type": "http.response.start", "status": status, "headers": [
                (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
            ]})
            await send({"type": "http.response.body", "body": body})

        chunks = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self.max_body_bytes():
                await reject(413, "payload_too_large", "Request body exceeds PROXY_MAX_BODY_BYTES")
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = chunks[0] if len(chunks) == 1 else b"".join(chunks)
        del chunks, message, chunk
        next_scope = scope

        headers = scope.get("headers", ())
        routing_required = any(name.lower() == b"x-proxy-model-routing" and value == b"1" for name, value in headers)
        is_anthropic = relative_path in _ANTHROPIC_ROUTING_PATHS
        preserve_opaque = not routing_required and (inbound_provider is not None or is_anthropic)
        encoding = next((value.decode("ascii", errors="replace") for name, value in headers
                         if name.lower() == b"content-encoding"), "identity")
        encodings = [part.strip().lower() for part in encoding.split(",")]
        decoded = payload = None
        try:
            # Import lazily: proxy.py loads .env before provider configuration.
            from xingchi_proxy import _decompress_body

            decoded = _decompress_body(body, encodings, self.max_body_bytes())
            payload = json.loads(decoded)
        except (ValueError, UnicodeDecodeError) as exc:
            if preserve_opaque:
                payload = None  # Unmarked passthrough requests retain their original behavior.
            elif encoding not in ("", "identity") or routing_required:
                status = 413 if "body limit" in str(exc) else 400
                await reject(status, "invalid_request_body", "Cannot decode JSON for provider-model routing")
                return
            else:
                payload = None  # Preserve the original route's JSON validation.
        except Exception:
            if preserve_opaque:
                payload = None
            else:
                await reject(400, "invalid_request_body", "Cannot decode JSON for provider-model routing")
                return

        if isinstance(payload, dict) and isinstance(payload.get("model"), str):
            route_request(model=payload["model"])
            # The guard can only count plain JSON. Reuse the decoded object here.
            if decoded is not body and (trace := current.get()) is not None:
                trace.usage.request(payload)
            if is_retired_model_alias(payload["model"]):
                await reject(400, "unsupported_provider", "This provider is no longer supported; choose a supported provider")
                return
            try:
                alias = split_model_alias(payload["model"])
            except ValueError as exc:
                await reject(400, "invalid_model_alias", str(exc))
                return
            if alias is not None:
                provider, upstream_model = alias
                path = "/" + provider + relative_path
                if provider == "xingchi" and is_anthropic and upstream_model.startswith("antigravity/"):
                    upstream_model = upstream_model.removeprefix("antigravity/")
                    if not upstream_model.strip():
                        await reject(400, "invalid_model_alias", "An Antigravity model alias must include an upstream model name")
                        return
                    path = "/xingchi/antigravity/v1" + relative_path.removeprefix("/v1")
                route_request(provider=provider, model=upstream_model, routed=path if path != scope["path"] else "")
                if scope["method"] not in allowed_methods(path):
                    await reject(400, "unsupported_provider_route", "This provider does not support the selected API route")
                    return
                key_names = provider_fallback_keys(provider, path)
                use_client_auth = provider == inbound_provider and any(
                    name.lower() in _PROVIDER_AUTH_HEADERS and value.strip() for name, value in headers
                )
                if not use_client_auth and not any(os.environ.get(name) for name in key_names):
                    await reject(400, "provider_api_key_missing", f"Configure {' or '.join(key_names)} on the proxy to use {PROVIDER_LABELS[provider]} models")
                    return
                payload["model"] = upstream_model
                body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                if len(body) > self.max_body_bytes():
                    await reject(413, "payload_too_large", "Converted request body exceeds PROXY_MAX_BODY_BYTES")
                    return
                next_scope = dict(scope)
                next_scope["path"] = path
                next_scope["raw_path"] = path.encode("utf-8")
                removed_credentials = _CLIENT_CREDENTIAL_HEADERS
                if use_client_auth:
                    removed_credentials = removed_credentials - _PROVIDER_AUTH_HEADERS
                next_scope["headers"] = [
                    (name, value) for name, value in headers
                    if name.lower() not in removed_credentials
                    and name.lower() not in (b"content-length", b"content-encoding", b"content-type")
                ] + [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]

        if is_anthropic and routing_required and inbound_provider is None and next_scope is scope:
            await reject(400, "provider_qualified_model_required", "This request requires a provider-qualified model ID")
            return

        # A long stream must not retain an extra decoded copy of the history.
        del decoded, payload
        delivered = False

        async def replay_receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(next_scope, replay_receive, send)
