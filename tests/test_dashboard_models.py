from __future__ import annotations

import asyncio
import json
import os
import unittest
from unittest.mock import patch

import anyio
import httpx

from dashboard_models import CatalogState, ModelDiscovery


class DashboardModelDiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_refresh_restores_state_and_releases_waiters(self) -> None:
        entered = asyncio.Event()
        calls = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                entered.set()
                await asyncio.Future()
            return httpx.Response(200, json={"data": [{"id": "after-cancel"}]})

        with patch.dict(os.environ, {"XINGCHI_API_KEY": "configured"}, clear=True):
            async with ModelDiscovery("http://127.0.0.1", transport=httpx.MockTransport(handler)) as discovery:
                first = asyncio.create_task(discovery.refresh("xingchi"))
                await entered.wait()
                first.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await first
                restored = discovery.catalogs["xingchi"]
                self.assertEqual(restored.state, CatalogState.ERROR)
                self.assertEqual(restored.message, "Discovery cancelled; R retries the catalog.")
                retried = await discovery.refresh("xingchi")
                self.assertEqual(retried.models[0].id, "after-cancel")

    async def test_refresh_exposes_loading_then_safe_printable_models_and_keeps_cache_on_error(self) -> None:
        opened, release = anyio.Event(), anyio.Event()
        calls = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls > 1:
                return httpx.Response(401, text="private provider details")
            opened.set()
            await release.wait()
            return httpx.Response(200, json={"data": [{"id": "model\x1b[2J-key-secret", "owned_by": "owner\nline"}]})

        with patch.dict(os.environ, {"XINGCHI_API_KEY": "key-secret"}, clear=True):
            async with ModelDiscovery("http://127.0.0.1", transport=httpx.MockTransport(handler)) as discovery:
                async with anyio.create_task_group() as group:
                    group.start_soon(discovery.refresh, "xingchi")
                    await opened.wait()
                    self.assertEqual(discovery.catalogs["xingchi"].state, CatalogState.LOADING)
                    release.set()
                ready = discovery.catalogs["xingchi"]
                self.assertNotIn("\x1b", ready.models[0].id)
                self.assertNotIn("key-secret", ready.models[0].id)
                failed = await discovery.refresh("xingchi")
                self.assertEqual(failed.state, CatalogState.ERROR)
                self.assertIn("Authentication", failed.message)
                self.assertEqual(failed.models, ready.models)

    async def test_empty_catalog_and_timeout_have_explicit_distinct_states(self) -> None:
        calls = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(200, json={"data": []})
            raise httpx.ReadTimeout("private error", request=request)

        with patch.dict(os.environ, {"EXOSAI_API_KEY": "configured"}, clear=True):
            async with ModelDiscovery("http://127.0.0.1", transport=httpx.MockTransport(handler)) as discovery:
                empty = await discovery.refresh("exosai")
                timeout = await discovery.refresh("exosai")
        self.assertEqual(empty.state, CatalogState.READY_EMPTY)
        self.assertEqual(timeout.state, CatalogState.ERROR)
        self.assertIn("timed out", timeout.message)
        self.assertNotIn("private", timeout.message)

    async def test_requests_local_routes_without_provider_credentials(self) -> None:
        requests: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, json={"data": [{"id": "gpt-z"}, {"id": "gpt-a"}]})

        env = {"PROXY_AUTH_TOKEN": "local-secret", "CODEX_GATEWAY_API_KEY": "provider-secret"}
        with patch.dict(os.environ, env, clear=True):
            async with ModelDiscovery(
                "http://127.0.0.1:8789", transport=httpx.MockTransport(handler),
            ) as discovery:
                result = await discovery.refresh("primary")

        self.assertEqual(result.state, CatalogState.READY)
        self.assertEqual(tuple(model.id for model in result.models), ("gpt-a", "gpt-z"))
        self.assertEqual(requests[0].url.path, "/v1/models")
        self.assertEqual(requests[0].headers["x-proxy-token"], "local-secret")
        self.assertNotIn("provider-secret", str(requests[0].headers))
        self.assertNotIn("provider-secret", repr(discovery.providers))

    async def test_parses_gemini_models_and_deduplicates_stably(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"models": [
                {"name": "models/gemini-z", "displayName": "Z", "inputTokenLimit": 9000},
                {"name": "models/gemini-a", "inputTokenLimit": 1000},
                {"name": "models/gemini-a", "inputTokenLimit": 2000},
            ]})

        with patch.dict(os.environ, {"XINGCHI_ANTHROPIC_API_KEY": "configured"}, clear=True):
            async with ModelDiscovery(
                "http://localhost:8789", transport=httpx.MockTransport(handler),
            ) as discovery:
                result = await discovery.refresh("xingchi-anthropic")

        self.assertEqual(tuple(model.id for model in result.models), ("models/gemini-a", "models/gemini-z"))
        self.assertEqual(result.models[1].context_window, 9000)

    async def test_unconfigured_provider_is_explicit_and_does_not_request(self) -> None:
        calls = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(200, json={"data": []})

        with patch.dict(os.environ, {}, clear=True):
            async with ModelDiscovery(
                "http://127.0.0.1", transport=httpx.MockTransport(handler),
            ) as discovery:
                result = await discovery.refresh("freegg")

        self.assertEqual(result.state, CatalogState.NOT_CONFIGURED)
        self.assertIn("FREEGG_API_KEY", result.message)
        self.assertEqual(calls, 0)

    async def test_concurrent_refreshes_share_one_request(self) -> None:
        calls = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            entered.set()
            await release.wait()
            return httpx.Response(200, json={"data": [{"id": "shared"}]})

        results = []
        entered, release = asyncio.Event(), asyncio.Event()
        with patch.dict(os.environ, {"CODEX_GATEWAY_API_KEY": "configured"}, clear=True):
            async with ModelDiscovery(
                "http://127.0.0.1", transport=httpx.MockTransport(handler),
            ) as discovery:
                second_started = asyncio.Event()

                async def refresh(*, second: bool = False) -> None:
                    if second:
                        second_started.set()
                    results.append(await discovery.refresh("primary"))

                async def refresh_second() -> None:
                    await refresh(second=True)

                async with anyio.create_task_group() as task_group:
                    task_group.start_soon(refresh)
                    await entered.wait()
                    task_group.start_soon(refresh_second)
                    await second_started.wait()
                    release.set()

        self.assertEqual(calls, 1)
        self.assertEqual([result.models[0].id for result in results], ["shared", "shared"])

    async def test_malformed_oversized_and_http_failures_are_safe_errors(self) -> None:
        responses = [
            httpx.Response(200, json={"data": {"id": "wrong"}}),
            httpx.Response(500, text="provider-key=secret upstream details"),
            httpx.Response(302, headers={"location": "https://example.invalid/v1/models"}),
            httpx.Response(200, content=b"x" * 32, headers={"content-length": "32"}),
        ]

        async def handler(request: httpx.Request) -> httpx.Response:
            return responses.pop(0)

        with patch.dict(os.environ, {"CODEX_GATEWAY_API_KEY": "configured"}, clear=True):
            async with ModelDiscovery(
                "http://127.0.0.1", transport=httpx.MockTransport(handler),
            ) as discovery:
                first = await discovery.refresh("primary")
                second = await discovery.refresh("primary")
                third = await discovery.refresh("primary")
                with patch.object(ModelDiscovery, "MAX_RESPONSE_BYTES", 16):
                    fourth = await discovery.refresh("primary")

        self.assertEqual(first.state, CatalogState.ERROR)
        self.assertEqual(second.state, CatalogState.ERROR)
        self.assertEqual(third.state, CatalogState.ERROR)
        self.assertEqual(fourth.state, CatalogState.ERROR)
        self.assertNotIn("secret", second.message)

    async def test_refresh_replaces_cached_models_and_catalog_is_immutable(self) -> None:
        payloads = [
            {"data": [{"id": "old"}]},
            {"data": [{"id": "new"}]},
        ]

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=json.dumps(payloads.pop(0)).encode())

        with patch.dict(os.environ, {"AGENTROUTER_API_KEY": "configured"}, clear=True):
            async with ModelDiscovery(
                "http://127.0.0.1", transport=httpx.MockTransport(handler),
            ) as discovery:
                first = await discovery.refresh("primary")
                second = await discovery.refresh("primary")
                with self.assertRaises(TypeError):
                    discovery.catalogs["primary"] = second

        self.assertEqual(first.models[0].id, "old")
        self.assertEqual(second.models[0].id, "new")
        self.assertIsNotNone(second.updated_at)


if __name__ == "__main__":
    unittest.main()
