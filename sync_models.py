"""Add compatible models and refresh limits and efforts in existing local clients."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

import httpx

try:
    import tomllib
except ImportError:  # Python 3.10 can still sync the JSON clients.
    tomllib = None

import client_json
from dashboard_models import ModelDiscovery
from model_catalog import provider_model
from provider_routing import PROVIDER_LABELS, is_retired_model_alias, split_model_alias


ORIGIN = "http://127.0.0.1:8789"
ROUTES = {key: path for key, _, path, _ in ModelDiscovery.PROVIDER_SPECS}
ROUTES["codex"] = "/xingchi/backend-api/codex/models"
PICKER_CLIENT = "ChatGPT Desktop / Codex"
PICKER_TIMEOUT_S = 90
# The scheduled sync must survive a worker that is restarting or briefly
# unreachable instead of failing the whole run on the first refused socket.
HEALTH_WAIT_S = 30.0
HEALTH_RETRY_S = 2.0
ANTIGRAVITY = "xingchi/antigravity/"
LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
MODEL_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]*(?:/[a-zA-Z0-9][a-zA-Z0-9_.+-]*)?(?::[a-zA-Z0-9._-]+)?")
GPT = re.compile(r"(?:gpt-[0-9][a-z0-9.-]*|o[1-9][a-z0-9.-]*)")
REFERENCE_URL = "https://models.dev/api.json"
# Use the originating vendor's metadata, not an arbitrary gateway's reduced limits.
REFERENCE_PROVIDERS = ("openai", "anthropic", "google", "deepseek", "zai", "xai",
                       "moonshotai", "minimax", "qwen", "mistral", "openrouter")
Catalog = dict[str, dict]
Catalogs = dict[str, Catalog]


def _object(value) -> dict:
    return value if isinstance(value, dict) else {}


def _positive(value, default: int) -> int:
    return value if type(value) is int and 0 < value <= 100_000_000 else default


def _context_window(key: str, row: dict, metadata: dict) -> int:
    for candidate in (row.get("context_length"), row.get("context_window"),
                      row.get("contextWindow"), metadata.get("context_window"),
                      metadata.get("contextWindow"), _object(metadata.get("limit")).get("context")):
        value = _positive(candidate, 0)
        if value:
            return value
    return 0


def _catalog_model_id(value: str) -> str:
    value = value.lower().rsplit("/", 1)[-1].removesuffix(":free")
    if value.startswith("claude-"):
        value = re.sub(r"-(?:low|medium|high|thinking)$", "", value)
    return re.sub(r"(claude-(?:opus|sonnet|haiku|fable|mythos))-(\d+)-(\d+)", r"\1-\2.\3", value)


async def reference_catalog(*, transport=None) -> Catalog:
    """Read public model metadata; an unavailable reference never blocks local sync."""
    try:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=20, transport=transport) as client:
            buf = bytearray()
            async with client.stream("GET", REFERENCE_URL, headers={"Accept": "application/json"}) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes():
                    if len(buf) + len(chunk) > 12 * 1024 * 1024:
                        raise ValueError("Oversized public model catalog")
                    buf.extend(chunk)
            payload = client_json.loads(bytes(buf))
    except (httpx.HTTPError, ValueError, RecursionError):
        print("Reference model metadata unavailable; unknown limits and efforts stay unchanged")
        return {}
    result = {}
    for provider_id in REFERENCE_PROVIDERS:
        for model_id, row in _object(_object(payload.get(provider_id)).get("models")).items():
            if not isinstance(model_id, str) or not isinstance(row, dict):
                continue
            row = {**row, "__provider__": provider_id}
            ids = (model_id, row.get("canonical_model_id", ""))
            for candidate in ids:
                if isinstance(candidate, str) and candidate:
                    result.setdefault(_catalog_model_id(candidate), row)
    return result


def _reference_metadata(key: str, sources: Catalogs, provider: str = "") -> dict:
    reference = sources.get("__reference__", {})
    row = _object(reference.get(_catalog_model_id(key)))
    # Effort-encoded Claude aliases are separate gateway products. Only their
    # base context is a useful reference; do not offer controls on a fixed preset.
    if re.search(r"-(?:low|medium|high|thinking)$", key) and key.startswith("claude-"):
        return {"limit": _object(row.get("limit"))}
    return row


def _reasoning_metadata(key: str, row: dict, metadata: dict) -> dict | None:
    supported = _object(row.get("capabilities")).get("reasoning")
    if supported is False:
        return {"supported": False}
    levels = row.get("reasoning_efforts")
    if isinstance(levels, list):
        return {"supported": True, "effort": [value for value in LEVELS if value in levels]}
    levels = metadata.get("supported_reasoning_levels")
    if isinstance(levels, list):
        levels = [_object(v).get("effort") for v in levels]
        return {"supported": True, "effort": [value for value in LEVELS if value in levels]}
    options = metadata.get("reasoning_options")
    levels = []
    if isinstance(options, list):
        effort = next((_object(option).get("values") for option in options
                       if _object(option).get("type") == "effort"), None)
        toggle = any(_object(option).get("type") == "toggle" for option in options)
        if isinstance(effort, list):
            levels = [value for value in LEVELS if value in effort]
        if effort is not None or toggle:
            result = {"supported": True}
            if levels:
                result["effort"] = levels
            if toggle:
                result["toggle"] = True
            return result
    if supported is True or type(metadata.get("reasoning")) is bool:
        return {"supported": supported is True or metadata.get("reasoning") is True}
    return None


def _standard_variant(value: dict) -> bool:
    """Identify sync-owned effort-only presets, never richer custom presets."""
    return (value.get("id") in LEVELS and set(value) <= {"id", "settings"}
            and _object(value.get("settings")) in ({}, {"reasoningEffort": value["id"]}))


def _set_model_metadata(models: dict | list, key: str, row: dict, metadata: dict,
                        *, omo: bool, legacy: bool, upstream: str = "") -> bool:
    if isinstance(models, list):
        target = next((item for item in models if item.get("id") == key
                       or (upstream and item.get("upstreamModelId") == upstream)), None)
    else:
        target = models.get(key)
    if not isinstance(target, dict):
        return False
    changed = False
    context = _context_window(key, row, metadata)
    if context:
        if omo:
            changed |= target.get("contextWindow") != context
            target["contextWindow"] = context
        else:
            limit = target.setdefault("limit", {})
            if isinstance(limit, dict):
                changed |= limit.get("context") != context
                limit["context"] = context
                input_limit = _positive(row.get("context_window"),
                                        _positive(_object(metadata.get("limit")).get("input"), 0))
                if input_limit and input_limit < context:
                    changed |= limit.get("input") != input_limit
                    limit["input"] = input_limit
    reasoning = _reasoning_metadata(key, row, metadata)
    if reasoning and omo:
        level_map = {("off" if level == "none" else level): level
                     for level in reasoning.get("effort", [])}
        changed |= target.get("reasoning") != reasoning["supported"]
        changed |= target.get("thinkingLevelMap") != level_map
        target["reasoning"] = reasoning["supported"]
        if level_map:
            target["thinkingLevelMap"] = level_map
        elif target.get("reasoning") is False and isinstance(target.get("thinkingLevelMap"), dict):
            changed |= bool(target["thinkingLevelMap"])
            target["thinkingLevelMap"] = {}
    elif reasoning and not legacy:
        capabilities = target.setdefault("capabilities", {})
        if isinstance(capabilities, dict):
            changed |= capabilities.get("reasoning") != reasoning
            capabilities["reasoning"] = reasoning
            if isinstance(target.get("variants"), list):
                variants = [v for v in target["variants"] if not (
                    isinstance(v, dict) and _standard_variant(v))]
                changed |= variants != target["variants"]
                target["variants"] = variants
    elif reasoning and legacy and isinstance(target.get("variants", {}), dict):
        variants = target.get("variants", {})
        custom = {k: v for k, v in variants.items() if k not in LEVELS or v not in (
            {}, {"options": {"reasoningEffort": k}})}
        for level in reasoning.get("effort", []):
            custom.setdefault(level, {})
        changed |= variants != custom
        target["variants"] = custom
    return changed


def _metadata_catalog(payload: dict) -> Catalog:
    rows = payload.get("data")
    if not isinstance(rows, list) or len(rows) > ModelDiscovery.MAX_MODELS:
        raise ValueError("Invalid metadata list")
    result = {}
    for row in rows:
        key = _object(row).get("id")
        if isinstance(key, str) and len(key) <= 96 and MODEL_ID.fullmatch(key):
            result[key] = row
    return result


def _eligible(provider: str, row: dict) -> bool:
    if row.get("maintenance") or row.get("deprecated"):
        return False
    if provider == "exosai":
        return _object(row.get("access")).get("billing_mode") == "free"
    if provider == "codex":
        template = _object(row.get("model_messages")).get("instructions_template") or row.get("base_instructions")
        return (row.get("visibility") == "list" and row.get("supported_in_api") is True
                and isinstance(template, str) and bool(template.strip())
                and isinstance(row.get("display_name"), str) and bool(row["display_name"].strip())
                and isinstance(row.get("shell_type"), str) and isinstance(row.get("truncation_policy"), dict)
                and isinstance(row.get("supported_reasoning_levels"), list) and _positive(row.get("context_window"), 0) > 0
                and isinstance(row.get("input_modalities", []), list))
    return True


def catalog(provider: str, payload: dict) -> Catalog:
    rows = payload.get("models" if provider == "codex" else "data")
    if not isinstance(rows, list) or len(rows) > ModelDiscovery.MAX_MODELS:
        raise ValueError("Invalid model list")
    result = {}
    for row in rows:
        key = _object(row).get("slug" if provider == "codex" else "id")
        if (not isinstance(key, str) or len(key) > 96 or not MODEL_ID.fullmatch(key)
                or key.startswith(("sk-", "ghp_", "github_pat_")) or is_retired_model_alias(key)
                or split_model_alias(key) is not None or not _eligible(provider, row)):
            continue
        if key in result and row != result[key]:
            raise ValueError("Conflicting model definitions")
        result[key] = row
    return result


async def discover(origin: str, *, transport=None) -> Catalogs:
    """Fetch metadata only. Never follow redirects or send provider credentials."""
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", origin):
        raise ValueError("Expected a loopback origin")
    async with httpx.AsyncClient(base_url=origin, transport=transport, trust_env=False,
                                 follow_redirects=False) as client:
        async def read(path: str, headers: dict, timeout: float) -> dict:
            buf = bytearray()
            async with client.stream("GET", path, headers=headers, timeout=httpx.Timeout(timeout, connect=3)) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes():
                    if len(buf) + len(chunk) > ModelDiscovery.MAX_RESPONSE_BYTES:
                        raise ValueError("Oversized catalog")
                    buf.extend(chunk)
            return client_json.loads(bytes(buf))

        health = None
        health_deadline = asyncio.get_running_loop().time() + HEALTH_WAIT_S
        while True:
            try:
                health = await asyncio.wait_for(read("/_health", {}, 5), 5)
                break
            except (httpx.TransportError, asyncio.TimeoutError):
                remaining = health_deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise
                await asyncio.sleep(min(HEALTH_RETRY_S, remaining))
        if health.get("status") != "ok" or health.get("proxy") != "dev-api-proxy":
            raise ValueError("Unexpected listener")
        headers = {"Accept": "application/json"}
        if health.get("proxy_auth_enabled"):
            token = os.environ.get("PROXY_AUTH_TOKEN", "").strip()
            if not token:
                raise ValueError("Missing local token")
            headers["X-Proxy-Token"] = token

        async def fetch(key: str, path: str) -> Catalog:
            try:
                # Full desktop definitions can take longer than the ID lists. Keep
                # the HTTP read timeout aligned with the overall request deadline.
                timeout = PICKER_TIMEOUT_S if key == "codex" else 25
                rows = catalog(key, await asyncio.wait_for(read(path, headers, timeout), timeout))
                print(f"{key}  {len(rows)} eligible entries" if rows else f"{key}  skipped empty catalog")
                return rows
            except (ValueError, RecursionError, httpx.HTTPError, asyncio.TimeoutError) as exc:
                reason = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
                print(f"{key}  skipped unavailable catalog ({reason})")
                return {}

        results = await asyncio.gather(*(fetch(key, path) for key, path in ROUTES.items()))
        catalogs = {key: rows for key, rows in zip(ROUTES, results) if rows}
        try:
            rows = _metadata_catalog(await asyncio.wait_for(read("/exosai/v1/catalog", headers, 25), 25))
            if rows:
                catalogs["exosai-all"] = rows
            print(f"exosai-all  {len(rows)} metadata entries" if rows else "exosai-all  skipped empty catalog")
        except (ValueError, RecursionError, httpx.HTTPError, asyncio.TimeoutError) as exc:
            reason = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
            print(f"exosai-all  skipped unavailable catalog ({reason})")
        return catalogs


def _responses(provider: str, row: dict) -> bool:
    caps = _object(row.get("capabilities"))
    if provider == "exosai":
        return caps.get("responses") is True and caps.get("responsesStreaming") is True
    if caps.get("responses") is False or caps.get("responsesStreaming") is False:
        return False
    endpoints = row.get("supported_endpoint_types")
    if isinstance(endpoints, list):
        return any(endpoint in endpoints for endpoint in ("openai-response", "openai-responses", "responses"))
    return endpoints is None and (caps.get("responses") is True or bool(GPT.fullmatch(row["id"])))


def _label(key: str, row: dict) -> str:
    name = row.get("display_name") or row.get("name")
    if isinstance(name, str) and name.isprintable() and 0 < len(name.strip()) <= 100 and not re.search(r"[{}]", name):
        return name.strip()
    return key


def _model(key: str, row: dict, metadata: dict, *, provider: str, omo: bool, legacy: bool) -> dict:
    exosai = provider == "exosai"
    claude = key.startswith("claude-")
    name = _label(key, row)
    if exosai:
        name = re.sub(r"(?:\s*\(free\))+$", "", name, flags=re.I) + " (Free)"
    label = PROVIDER_LABELS.get(provider, "Xingchi" if provider == "xingchi-anthropic" else "Primary")
    name = f"{label} · {name}"
    if legacy:
        model = {"name": name}
        context = _context_window(key, row, metadata)
        if context:
            model["limit"] = {"context": context, "output": min(32_000, context,
                                                                  _positive(row.get("max_output_tokens"), 32_000))}
        reasoning_metadata = _reasoning_metadata(key, row, metadata)
        if reasoning_metadata and reasoning_metadata.get("effort"):
            model["variants"] = {level: {} for level in reasoning_metadata["effort"]}
        return model
    caps = _object(row.get("capabilities"))
    context = _context_window(key, row, metadata) or 200_000
    output = min(32_000, context, _positive(row.get("max_output_tokens"), 32_000))
    inputs = ["text"]
    if caps.get("images") is True or claude or "image" in (metadata.get("input_modalities") or []):
        inputs.append("image")
    reasoning_metadata = _reasoning_metadata(key, row, metadata)
    reasoning = _object(reasoning_metadata).get("supported") is True
    levels = _object(reasoning_metadata).get("effort", [])
    if omo:
        model = {"id": key, "name": name, "contextWindow": context, "maxTokens": output, "input": inputs}
        if reasoning_metadata:
            model["reasoning"] = reasoning
        if levels:
            model["thinkingLevelMap"] = {("off" if v == "none" else v): v if v in levels else None for v in LEVELS}
        return model
    model = {"name": name, "limit": {"context": context, "output": output}}
    if exosai or claude:
        capabilities = {"tools": caps.get("tools", True) is True, "input": inputs, "output": ["text"]}
        if exosai:
            model["cost"] = {"input": 0, "output": 0}
            capabilities["freeform"] = []
            if levels:
                capabilities["reasoning"] = {"supported": True, "effort": levels}
        model["capabilities"] = capabilities
    if reasoning_metadata:
        model.setdefault("capabilities", {})["reasoning"] = reasoning_metadata
    return model


def _add(models: dict | list, key: str, model: dict, upstream: str = "") -> bool:
    if isinstance(models, list):
        if any(row.get("id") == key or (upstream and row.get("upstreamModelId") == upstream) for row in models):
            return False
        models.append(model)
    else:
        if key in models or (upstream and any(_object(row).get("modelID") == upstream for row in models.values())):
            return False
        models[key] = model
    return True


def _add_sdk(models: dict | list, rows: Catalog, origin: str, omo: bool, sources: Catalogs) -> int:
    # Only extend an existing local Claude Code integration. Do not clone a user's auth fields.
    if omo:
        ready = any(r.get("api") == "claude-sdk-oauth" and r.get("baseUrl") == origin
                    and str(r.get("upstreamModelId", "")).startswith(ANTIGRAVITY) for r in models)
    else:
        ready = any(_object(r.get("settings")).get("baseURL") == origin
                    and _object(r.get("settings")).get("authToken") == "local-proxy"
                    and _object(r.get("headers")).get("X-Proxy-Model-Routing") == "1"
                    and str(r.get("modelID", "")).startswith(ANTIGRAVITY) for r in models.values())
    if not ready:
        return 0
    count = 0
    for key, row in rows.items():
        if not _claude_messages(row):
            continue
        alias, upstream = "xingchi-" + key.removeprefix("claude-"), ANTIGRAVITY + key
        name = "Xingchi · " + _label(key, row) + " (Claude Code)"
        if omo:
            model = {"id": alias, "name": name, "upstreamModelId": upstream, "api": "claude-sdk-oauth",
                     "baseUrl": origin, "contextWindow": 200_000, "maxTokens": 32_000, "input": ["text", "image"]}
        else:
            model = {"modelID": upstream, "name": name, "settings": {"baseURL": origin, "authToken": "local-proxy"},
                      "headers": {"X-Proxy-Model-Routing": "1"}}
        metadata = _reference_metadata(key, sources)
        codex_metadata = sources.get("codex", {}).get(key, {})
        if codex_metadata:
            metadata = {**metadata, **codex_metadata}
        context = _context_window(key, row, metadata)
        if context:
            if omo:
                model["contextWindow"] = context
            else:
                model["limit"] = {"context": context}
        existing_key = alias if not isinstance(models, list) else None
        if isinstance(models, list):
            existing = next((item for item in models if item.get("id") == alias
                             or item.get("upstreamModelId") == upstream), None)
            if existing is not None:
                existing_key = existing.get("id", alias)
        if isinstance(existing_key, str):
            _set_model_metadata(models, existing_key, {**row, **codex_metadata}, metadata,
                                omo=omo, legacy=False, upstream=upstream)
        reasoning = _reasoning_metadata(key, {**row, **codex_metadata}, metadata)
        if reasoning and not omo:
            model["capabilities"] = {"reasoning": reasoning}
        elif reasoning and omo:
            model["reasoning"] = reasoning["supported"]
            if reasoning.get("effort"):
                model["thinkingLevelMap"] = {("off" if level == "none" else level): level
                                              for level in reasoning["effort"]}
        count += _add(models, alias, model, upstream)
    return count


def _repair(definition: dict, models: dict | list, provider: str, omo: bool, rows: Catalog) -> None:
    if omo:
        headers = _object(definition.get("headers"))
        if provider == "exosai" and headers.get("X-ExosAI-Client") == "opencode":
            headers["X-ExosAI-Client"] = "omo"
        for row in models:
            if isinstance(row.get("name"), str):
                row["name"] = row["name"].replace(" ┬À ", " · ").replace(" (Free) (Free)", " (Free)")
    elif provider in ("xingchi-anthropic", "exosai"):
        for key, row in models.items():
            if provider == "xingchi-anthropic" and row.get("modelID") != ANTIGRAVITY + key:
                continue
            if provider == "exosai" and key not in rows:
                continue
            limit = row.get("limit")
            if isinstance(limit, dict) and "output" not in limit:
                limit["output"] = min(_positive(limit.get("context"), 32_000), 32_000)


# Match both the provider ID and its actual transport. A model ID alone is not a route.
_DESTINATIONS = {
    "Primary": ("primary", "responses", "/v1"),
    "AgentRouter-openai-gateway": ("primary", "responses", "/v1"),
    "AgentRouter-anthropic-gateway": ("primary", "messages", ""),
    "FreeGG": ("freegg", "responses", "/freegg/v1"),
    "FreeGG-Anthropic": ("freegg", "messages", "/freegg"),
    "Xingchi": ("xingchi", "responses", "/xingchi/v1"),
    "OmniAi": ("omniai", "responses", "/omniai/v1"),
    "OmniAi-Anthropic": ("omniai", "messages", "/omniai"),
    "Xingchi-Anthropic": ("xingchi-anthropic", "messages", ""),
    "ExosAI": ("exosai", "chat", "/exosai/v1"),
    "OpenMinds": ("openminds", "responses", "/openminds/v1"),
    "OpenMinds-Anthropic": ("openminds", "messages", "/openminds"),
    "TurboRouter": ("turborouter", "responses", "/turborouter/v1"),
    "TurboRouter-Anthropic": ("turborouter", "messages", "/turborouter"),
    "TurboRouter-Chat": ("turborouter", "chat", "/turborouter/v1"),
}
_ADAPTERS = {
    "responses": ("@opencode/ai/providers/openai-compatible/responses", "openai-responses", "@ai-sdk/openai"),
    "messages": ("@opencode/ai/providers/anthropic-compatible", "anthropic-messages", "@ai-sdk/anthropic"),
    "chat": ("@opencode/ai/providers/openai-compatible", "openai-completions", "@ai-sdk/openai-compatible"),
}


def _claude_messages(row: dict) -> bool:
    endpoints = row.get("supported_endpoint_types")
    return (row["id"].startswith("claude-") and _object(row.get("capabilities")).get("anthropic") is not False
            and (endpoints is None or (isinstance(endpoints, list) and "anthropic" in endpoints)))


def _compatible(provider: str, api: str, row: dict) -> bool:
    if api == "responses":
        return _responses(provider, row)
    if api == "chat":
        endpoints = row.get("supported_endpoint_types")
        if provider == "turborouter" and isinstance(endpoints, list):
            # New API catalogs tag chat-only models "openai" without capabilities.
            return "openai" in endpoints and "openai-response" not in endpoints
        caps = _object(row.get("capabilities"))
        return caps.get("chat") is True and caps.get("streaming") is not False
    endpoints = row.get("supported_endpoint_types")
    if row["id"].startswith("claude-"):
        return _claude_messages(row)
    return (isinstance(endpoints, list) and "anthropic" in endpoints and not _responses(provider, row)
            and provider != "xingchi-anthropic")


def update_agents(config: dict, sources: Catalogs, *, omo: bool, origin: str, repair: bool = False) -> int:
    added = 0
    for section in (("providers",) if omo else ("providers", "provider")):
        legacy = section == "provider"
        for name, definition in _object(config.get(section)).items():
            models = _object(definition).get("models")
            if not isinstance(models, list if omo else dict):
                continue
            if name not in _DESTINATIONS and name not in ("anthropic-subscription", "claude-agent"):
                continue
            if not all(isinstance(m, dict) for m in (models if omo else models.values())):
                raise ValueError("Invalid model definitions")
            if name == ("anthropic-subscription" if omo else "claude-agent") and not legacy:
                added += _add_sdk(models, sources.get("xingchi-anthropic", {}), origin, omo, sources)
                continue
            if name not in _DESTINATIONS:
                continue
            provider, api, path = _DESTINATIONS[name]
            adapter = definition.get("api" if omo else "npm" if legacy else "package")
            if adapter != _ADAPTERS[api][1 if omo else 2 if legacy else 0]:
                continue
            options = definition if omo else _object(definition.get("options" if legacy else "settings"))
            base = str(options.get("baseUrl" if omo else "baseURL", "")).rstrip("/")
            if base != origin + path and not (api == "messages" and base == origin + path + "/v1"):
                continue
            if provider == "xingchi-anthropic" and _object(definition.get("headers")).get("X-Proxy-Model-Routing") != "1":
                continue
            if repair and not legacy:
                _repair(definition, models, provider, omo, sources.get(provider, {}))
            rows = {**sources.get("exosai-all", {}), **sources.get(provider, {})} if provider == "exosai" else sources.get(provider, {})
            entries = [(item.get("id"), item) for item in models] if omo else list(models.items())
            for local_key, target in entries:
                key = target.get("upstreamModelId" if omo else "modelID", local_key)
                if isinstance(key, str) and key.startswith(ANTIGRAVITY) and provider == "xingchi-anthropic":
                    key = key.removeprefix(ANTIGRAVITY)
                if not isinstance(key, str):
                    continue
                row = rows.get(key, {"id": key})
                metadata = _reference_metadata(key, sources, provider)
                if provider == "xingchi":
                    metadata = {**metadata, **sources.get("codex", {}).get(key, {})}
                _set_model_metadata(models, local_key, row, metadata, omo=omo, legacy=legacy)
            for key, row in sources.get(provider, {}).items():
                if not _compatible(provider, api, row):
                    continue
                metadata = sources.get("codex", {}).get(key, {}) if provider == "xingchi" else {}
                if not metadata:
                    metadata = _reference_metadata(key, sources, provider)
                # A bare Xingchi ID has no limits or reasoning metadata. Wait for
                # the full catalog so an outage cannot lock in a partial entry.
                if provider == "xingchi" and not metadata and not _positive(row.get("context_length"), 0):
                    continue
                upstream = ANTIGRAVITY + key if provider == "xingchi-anthropic" else ""
                _set_model_metadata(models, key, row, metadata, omo=omo, legacy=legacy, upstream=upstream)
                model = _model(key, row, metadata, provider=provider, omo=omo, legacy=legacy)
                if provider == "xingchi-anthropic":
                    model["upstreamModelId" if omo else "modelID"] = upstream
                added += _add(models, key, model, upstream)
    return added


def update_claude(config: dict, rows: Catalog, origin: str) -> int:
    env = _object(config.get("env"))
    options = _object(config.get("modelPicker")).get("options")
    if (env.get("ANTHROPIC_BASE_URL") != origin or not isinstance(options, list)
            or not re.search(r"(?im)^X-Proxy-Model-Routing:\s*1\s*$", str(env.get("ANTHROPIC_CUSTOM_HEADERS", "")))):
        return 0
    known = {_object(item).get("model") for item in options}
    before = len(options)
    for key, row in rows.items():
        if _claude_messages(row) and ANTIGRAVITY + key not in known:
            options.append({"model": ANTIGRAVITY + key, "label": "Xingchi · " + _label(key, row)})
    return len(options) - before


def update_picker(config: dict, sources: Catalogs) -> int:
    models = config.get("models")
    if not isinstance(models, list) or not all(isinstance(_object(m).get("slug"), str) for m in models):
        raise ValueError("Invalid picker")
    known = {m["slug"] for m in models}
    if len(known) != len(models):
        raise ValueError("Duplicate picker IDs")
    priority = max((m.get("priority", -1) for m in models if type(m.get("priority")) is int), default=-1) + 1
    priority = max(priority, len(models))
    templates = sources.get("codex", {})
    for item in models:
        slug = item["slug"]
        if "/" in slug:
            provider, key = slug.split("/", 1)
            current = sources.get(provider, {}).get(key)
        else:
            key = slug
            current = templates.get(key)
        template = templates.get(key.removesuffix(":free") if isinstance(key, str) else "")
        if not current or not template:
            continue
        for field in ("context_window", "supported_reasoning_levels", "input_modalities", "output_modalities",
                      "max_output_tokens", "reasoning", "modalities", "limit", "capabilities"):
            if field in template and item.get(field) != template[field]:
                item[field] = template[field]
    for provider in PROVIDER_LABELS:
        for key, row in sources.get(provider, {}).items():
            slug = f"{provider}/{key}"
            if slug in known or not _responses(provider, row):
                continue
            template = templates.get(key.removesuffix(":free") if provider == "exosai" else key)
            if not template:
                continue
            # The local provider router supports HTTP Responses, including SSE.
            item = provider_model({**template, "slug": key}, provider, priority)
            item["prefer_websockets"] = False
            models.append(item)
            priority += 1
    return len(models) - len(known)


def _picker_path(home: Path, origin: str) -> Path | None:
    directory = home / ".codex"
    config = directory / "config.toml"
    if tomllib is None or not config.is_file():
        return None
    settings = tomllib.loads(config.read_text(encoding="utf-8-sig"))
    active = settings.get("model_provider")
    gateway = _object(_object(settings.get("model_providers")).get(active))
    urls = {origin + "/v1", *(origin + "/" + name + "/v1" for name in PROVIDER_LABELS)}
    if (str(gateway.get("base_url", "")).rstrip("/") not in urls or gateway.get("wire_api") != "responses"
            or _object(gateway.get("http_headers")).get("X-Proxy-Model-Routing") != "1"):
        return None
    path = Path(settings.get("model_catalog_json", ""))
    if path.is_absolute() and path.parent.resolve() == directory.resolve() and path.suffix == ".json":
        return path
    return None


def _check_picker(path: Path) -> None:
    # The installed CLI validates the complete staged catalog, including all
    # required instruction fields. Its diagnostic output can contain settings.
    executable = shutil.which("codex")
    if not executable:
        raise FileNotFoundError("Codex CLI unavailable")
    subprocess.run([executable, "app-server", "-c", f"model_catalog_json='{path.as_posix()}'",
                    "--print-startup-config"], cwd=path.parent, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=True)


def _report_exosai(config: dict, rows: Catalog) -> None:
    if not rows:
        return
    stale = 0
    for section in ("agents", "agent"):
        for agent in _object(config.get(section)).values():
            selection = _object(agent).get("model")
            if isinstance(selection, str):
                provider, _, key = selection.partition("/")
            else:
                provider = _object(selection).get("providerID")
                key = _object(selection).get("model")
            if provider == "ExosAI" and isinstance(key, str) and key.split("#")[0] not in rows:
                stale += 1
    if stale:
        print(f"OpenCode  retained {stale} agent selections outside the current free ExosAI catalog")


@dataclass
class Change:
    path: Path
    original: bytes
    updated: bytes
    additions: int
    picker: bool = False

    def save(self, apply: bool) -> None:
        if not apply and not self.picker:
            return
        path = self.path
        mode = stat.S_IMODE(path.stat().st_mode) & 0o600
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".sync-", suffix=".json", delete=False) as stream:
            staged = Path(stream.name)
        try:
            staged.write_bytes(self.updated)
            if self.picker:
                _check_picker(staged)
            if not apply:
                return
            if path.is_symlink() or path.read_bytes() != self.original:
                raise ValueError("Client file changed during sync")
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            backup = path.with_name(f"{path.name}.bak-{stamp}")
            with open(backup, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
                stream.write(self.original)
                stream.flush()
                os.fsync(stream.fileno())
            if backup.read_bytes() != self.original or path.read_bytes() != self.original:
                raise ValueError("Backup or original changed during sync")
            staged.chmod(mode)
            staged.replace(path)
            print(f"  backup {backup.name}")
        finally:
            staged.unlink(missing_ok=True)


def sync(home: Path, sources: Catalogs, *, origin: str = ORIGIN, apply: bool = False, repair: bool = False) -> int:
    """Update independent clients separately. Never print configuration or exception text."""
    if not any(sources.values()):
        print("No usable catalogs. Client files unchanged.")
        return 1
    clients = [("OpenCode", home / ".config/opencode/opencode.jsonc"),
               ("OpenCode", home / ".config/opencode/opencode.json"),
               ("OMO", home / ".omo/agent/models.json"), ("Claude Code", home / ".claude/settings.json"),
               (PICKER_CLIENT, None)]
    failures = changed = 0
    for client, path in clients:
        try:
            picker = client == PICKER_CLIENT
            if picker:
                if not sources.get("codex"):
                    print(f"{client}  skipped (Codex model definitions unavailable or empty)")
                    continue
                path = _picker_path(home, origin)
            if path is None or not path.is_file():
                if picker:
                    reason = "requires Python 3.11+" if tomllib is None else "no matching local model catalog configured"
                    print(f"{client}  skipped ({reason})")
                continue
            if path.is_symlink():
                raise ValueError("Symlinked configuration")
            raw = path.read_bytes()
            jsonc = client == "OpenCode"
            config = client_json.loads(raw, jsonc=jsonc)
            summary = ""
            if picker:
                count = update_picker(config, sources)
                listed = sum(model.get("visibility") == "list" for model in config["models"])
                summary = f" ({listed} listed models)"
            elif client == "Claude Code":
                count = update_claude(config, sources.get("xingchi-anthropic", {}), origin)
            else:
                if jsonc:
                    _report_exosai(config, sources.get("exosai", {}))
                count = update_agents(config, sources, omo=client == "OMO", origin=origin, repair=repair)
            replace_paths = []
            for section in ("providers", "provider"):
                for name, definition in _object(config.get(section)).items():
                    models = _object(definition).get("models", {})
                    entries = enumerate(models) if isinstance(models, list) else _object(models).items()
                    for key, model in entries:
                        if "variants" in _object(model):
                            replace_paths.append((section, name, "models", key, "variants"))
                        if "thinkingLevelMap" in _object(model):
                            replace_paths.append((section, name, "models", key, "thinkingLevelMap"))
                        if isinstance(_object(model).get("capabilities"), dict) and \
                                "reasoning" in model["capabilities"]:
                            replace_paths.append((section, name, "models", key, "capabilities", "reasoning"))
            if picker:
                for index, model in enumerate(config["models"]):
                    for field in ("supported_reasoning_levels", "input_modalities", "output_modalities",
                                  "modalities", "capabilities", "limit"):
                        if field in model:
                            replace_paths.append(("models", index, field))
            updated = client_json.render(raw, config, jsonc=jsonc, replace_paths=replace_paths)
            if raw == updated:
                print(f"{client}  {path.name} unchanged{summary}")
                continue
            change = Change(path, raw, updated, count, picker)
            change.save(apply)
            changed += 1
            print(f"{client}  {'updated' if apply else 'would update'} {path.name} (+{count} entries){summary}")
        except (ValueError, TypeError, RecursionError, OSError, subprocess.SubprocessError) as exc:
            failures += 1
            print(f"{client}  skipped invalid or inaccessible configuration ({type(exc).__name__})")
    print(f"{'Applied' if apply else 'Dry run'}  {changed} file changes, {failures} client errors")
    return int(bool(failures))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Back up and atomically update changed files")
    mode.add_argument("--dry-run", action="store_true", help="Preview changes without replacing files (default)")
    parser.add_argument("--repair", action="store_true", help="Also repair known labels, missing output limits and OMO client header")
    parser.add_argument("--port", type=int, default=8789, help="Loopback proxy port")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    origin = f"http://127.0.0.1:{args.port}"
    try:
        sources = asyncio.run(discover(origin))
    except (ValueError, RecursionError, httpx.HTTPError, asyncio.TimeoutError) as exc:
        print(f"Local proxy health or authentication check failed ({type(exc).__name__}). Client files unchanged.")
        return 1
    sources["__reference__"] = asyncio.run(reference_catalog())
    print(f"reference  {len(sources['__reference__'])} model metadata entries")
    return sync(Path.home(), sources, origin=origin, apply=args.apply, repair=args.repair)


if __name__ == "__main__":
    raise SystemExit(main())
