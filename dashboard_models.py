"""Discover model catalogs from the local provider proxy."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import json
import os
from types import MappingProxyType
from types import TracebackType
from typing import Final, TypeAlias
from urllib.parse import urlsplit

import httpx


JsonValue: TypeAlias = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]


class CatalogState(str, Enum):
    IDLE = "idle"
    LOADING = "loading"
    READY = "ready"
    READY_EMPTY = "ready-empty"
    ERROR = "error"
    NOT_CONFIGURED = "not-configured"


@dataclass(frozen=True, slots=True)
class ModelEntry:
    id: str
    owner: str = ""
    context_window: int | None = None


@dataclass(frozen=True, slots=True)
class ProviderDescriptor:
    id: str
    name: str
    path: str
    configured: bool
    key_env: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ModelCatalog:
    state: CatalogState
    message: str
    models: tuple[ModelEntry, ...]
    updated_at: datetime | None
    provider: str


class _CatalogPayloadError(Exception):
    pass


class ModelDiscovery:
    """Load and cache model catalogs exposed by this process's listener.

    Discovery sends only the optional local ``X-Proxy-Token``. Provider keys
    remain in the relay process and are never read into request headers.
    """

    MAX_RESPONSE_BYTES: Final[int] = 2 * 1024 * 1024
    MAX_MODELS: Final[int] = 2_000
    REQUEST_TIMEOUT_S: Final[float] = 8.0
    PROVIDER_SPECS: Final[tuple[tuple[str, str, str, tuple[str, ...]], ...]] = (
        ("primary", "Primary", "/v1/models", ("CODEX_GATEWAY_API_KEY", "AGENTROUTER_API_KEY")),
        ("xingchi", "Xingchi", "/xingchi/v1/models", ("XINGCHI_API_KEY",)),
        ("xingchi-anthropic", "Xingchi Anthropic", "/xingchi/antigravity/v1/models",
         ("XINGCHI_ANTHROPIC_API_KEY", "XINGCHI_API_KEY")),
        ("omniai", "OmniAi", "/omniai/v1/models", ("OMNIAI_API_KEY",)),
        ("freegg", "FreeGG", "/freegg/v1/models", ("FREEGG_API_KEY",)),
        ("exosai", "ExosAI", "/exosai/v1/models", ("EXOSAI_API_KEY",)),
        ("openminds", "OpenMinds", "/openminds/v1/models", ("OPENMINDS_API_KEY",)),
        ("turborouter", "TurboRouter", "/turborouter/v1/models", ("TURBOROUTER_API_KEY",)),
    )

    def __init__(
        self,
        base_url: str,
        *,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = self._validate_base_url(base_url)
        if client is not None and transport is not None:
            raise ValueError("client and transport are mutually exclusive")
        self._owns_client = client is None
        self._client = client if client is not None else httpx.AsyncClient(
            timeout=httpx.Timeout(connect=3.0, read=8.0, write=3.0, pool=3.0),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
        self._proxy_token = os.environ.get("PROXY_AUTH_TOKEN", "").strip()
        self._providers = tuple(
            ProviderDescriptor(
                id=provider_id,
                name=name,
                path=path,
                configured=any(os.environ.get(key, "").strip() for key in key_env),
                key_env=key_env,
            )
            for provider_id, name, path, key_env in self.PROVIDER_SPECS
        )
        self._provider_by_id = {provider.id: provider for provider in self._providers}
        self._catalogs = {
            provider.id: self._initial_catalog(provider)
            for provider in self._providers
        }
        self._inflight: dict[str, asyncio.Event] = {}
        self._closed = False

    @property
    def providers(self) -> tuple[ProviderDescriptor, ...]:
        return self._providers

    @property
    def catalogs(self) -> Mapping[str, ModelCatalog]:
        return MappingProxyType(self._catalogs)

    async def refresh(self, provider_id: str) -> ModelCatalog:
        """Refresh one provider, sharing an in-flight request with callers."""
        if self._closed:
            raise RuntimeError("model discovery is closed")
        provider = self._provider_by_id.get(provider_id)
        if provider is None:
            raise ValueError("unknown model provider")
        if not provider.configured:
            catalog = self._initial_catalog(provider)
            self._catalogs[provider.id] = catalog
            return catalog

        waiter = self._inflight.get(provider.id)
        if waiter is not None:
            await waiter.wait()
            return self._catalogs[provider.id]
        waiter = asyncio.Event()
        self._inflight[provider.id] = waiter
        previous = self._catalogs[provider.id]
        self._catalogs[provider.id] = ModelCatalog(
            CatalogState.LOADING, "Loading models...", previous.models, previous.updated_at, provider.id,
        )
        try:
            catalog = await self._load(provider)
            self._catalogs[provider.id] = catalog
            return catalog
        except asyncio.CancelledError:
            self._catalogs[provider.id] = ModelCatalog(
                CatalogState.ERROR, "Discovery cancelled; R retries the catalog.", previous.models,
                previous.updated_at, provider.id,
            )
            raise
        finally:
            self._inflight.pop(provider.id, None)
            waiter.set()

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            if self._owns_client:
                await self._client.aclose()

    async def __aenter__(self) -> ModelDiscovery:
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None,
                        exc_value: BaseException | None,
                        traceback: TracebackType | None) -> None:
        await self.close()

    async def _load(self, provider: ProviderDescriptor) -> ModelCatalog:
        try:
            payload = await asyncio.wait_for(self._get_json(provider), timeout=self.REQUEST_TIMEOUT_S)
            models = _parse_models(payload)
        except (httpx.HTTPError, asyncio.TimeoutError, UnicodeDecodeError, json.JSONDecodeError,
                RecursionError, _CatalogPayloadError) as exc:
            if isinstance(exc, httpx.HTTPStatusError):
                status = exc.response.status_code
                message = ("Authentication failed; check the provider key in .env." if status in (401, 403)
                           else "Provider rate limited discovery; retry later." if status == 429
                           else f"Provider returned HTTP {status}; R retries discovery.")
            elif isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)):
                message = "Discovery timed out; R retries the catalog."
            elif isinstance(exc, httpx.HTTPError):
                message = "Cannot reach the provider through the local proxy."
            else:
                message = "Provider returned an invalid or oversized model catalog."
            previous = self._catalogs[provider.id]
            return ModelCatalog(
                state=CatalogState.ERROR,
                message=message,
                models=previous.models,
                updated_at=previous.updated_at,
                provider=provider.id,
            )
        state = CatalogState.READY if models else CatalogState.READY_EMPTY
        message = "Models loaded." if models else "No models reported by provider."
        return ModelCatalog(
            state=state,
            message=message,
            models=models,
            updated_at=datetime.now(timezone.utc),
            provider=provider.id,
        )

    async def _get_json(self, provider: ProviderDescriptor) -> Mapping[str, JsonValue]:
        headers = {"accept": "application/json"}
        if self._proxy_token:
            headers["X-Proxy-Token"] = self._proxy_token
        chunks: list[bytes] = []
        size = 0
        async with self._client.stream("GET", self._base_url + provider.path, headers=headers) as response:
            if not 200 <= response.status_code < 300:
                raise httpx.HTTPStatusError("model catalog request failed", request=response.request, response=response)
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > self.MAX_RESPONSE_BYTES:
                    raise _CatalogPayloadError
                chunks.append(chunk)
        decoded: JsonValue = json.loads(b"".join(chunks).decode("utf-8"))
        if not isinstance(decoded, dict):
            raise _CatalogPayloadError
        return decoded

    @staticmethod
    def _validate_base_url(base_url: str) -> str:
        parts = urlsplit(base_url.strip())
        try:
            port = parts.port
        except ValueError as exc:
            raise ValueError("base_url must contain a valid listener origin") from exc
        hostname = parts.hostname
        if parts.scheme not in ("http", "https") or not hostname or parts.username or parts.password:
            raise ValueError("base_url must be the listener's HTTP(S) origin")
        if parts.query or parts.fragment or parts.path not in ("", "/"):
            raise ValueError("base_url must not contain a path, query, or fragment")
        host = f"[{hostname}]" if ":" in hostname else hostname
        return f"{parts.scheme}://{host}{f':{port}' if port is not None else ''}"

    @staticmethod
    def _initial_catalog(provider: ProviderDescriptor) -> ModelCatalog:
        if provider.configured:
            return ModelCatalog(CatalogState.IDLE, "R loads this provider's models.", (), None, provider.id)
        variables = " or ".join(provider.key_env)
        return ModelCatalog(
            CatalogState.NOT_CONFIGURED,
            f"Configure {variables} to discover models.",
            (),
            None,
            provider.id,
        )


def _parse_models(payload: Mapping[str, JsonValue]) -> tuple[ModelEntry, ...]:
    """Parse OpenAI ``data`` and Gemini ``models`` response shapes."""
    raw = payload.get("data")
    if raw is None:
        raw = payload.get("models")
    if not isinstance(raw, list):
        raise _CatalogPayloadError
    entries: dict[str, ModelEntry] = {}
    invalid = False
    for item in raw[: ModelDiscovery.MAX_MODELS + 1]:
        if not isinstance(item, dict):
            invalid = True
            continue
        model_id = item.get("id", item.get("name", item.get("model")))
        if not isinstance(model_id, str) or not model_id.strip():
            invalid = True
            continue
        model_id = _display_text(model_id)
        if not model_id:
            continue
        owner = item.get("owned_by", item.get("owner", ""))
        owner = _display_text(owner) if isinstance(owner, str) else ""
        context_window = item.get("context_window", item.get("contextWindow", item.get("inputTokenLimit")))
        if isinstance(context_window, bool) or not isinstance(context_window, int) or context_window <= 0:
            context_window = None
        entries.setdefault(model_id, ModelEntry(model_id, owner, context_window))
    if len(raw) > ModelDiscovery.MAX_MODELS or (raw and not entries and invalid):
        raise _CatalogPayloadError
    return tuple(sorted(entries.values(), key=lambda model: model.id.casefold()))


def _display_text(value: str) -> str:
    for name in ("PROXY_AUTH_TOKEN", "CODEX_GATEWAY_API_KEY", "AGENTROUTER_API_KEY", "XINGCHI_API_KEY",
                 "XINGCHI_ANTHROPIC_API_KEY", "OMNIAI_API_KEY", "FREEGG_API_KEY", "EXOSAI_API_KEY",
                 "OPENMINDS_API_KEY", "TURBOROUTER_API_KEY"):
        secret = os.environ.get(name, "")
        if secret:
            value = value.replace(secret, "[redacted]")
    return " ".join("".join(char if char.isprintable() else " " for char in value).split())[:256]
