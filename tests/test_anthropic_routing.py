"""Verify the public Anthropic routes through both proxy apps."""

import json
import os
import unittest
from unittest.mock import patch

from anyio import fail_after
import httpx

import chat_proxy
import proxy
import xingchi_proxy
from tests.test_xingchi_proxy import ByteStream


class AnthropicRoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        for setting in (
            patch.object(proxy, "PROXY_AUTH_TOKEN", "local-token"),
            patch.object(chat_proxy, "UPSTREAM", "https://primary.example"),
            patch.object(xingchi_proxy, "UPSTREAM", "https://xingchi.example"),
            patch.object(xingchi_proxy, "XINGCHI_SESSION_FILTER_MODE", 0),
            patch.dict(os.environ, {
                "XINGCHI_API_KEY": "xingchi-key-fixture",
                "XINGCHI_ANTHROPIC_API_KEY": "anthropic-key-fixture",
            }, clear=True),
        ):
            setting.start()
            self.addCleanup(setting.stop)
        self.headers = {
            "x-proxy-token": "local-token",
            "x-proxy-model-routing": "1",
            "authorization": "Bearer unrelated-client-key",
            "x-api-key": "unrelated-api-key",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "fixture-beta",
        }

    async def test_native_xingchi_messages_keep_the_callers_identity_and_body(self) -> None:
        requests: list[httpx.Request] = []

        async def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, json={})

        body = b'{ "model": "claude-test", "metadata": {"session_id": "client-session"}, "messages": [] }'
        headers = {
            "x-proxy-token": "local-token",
            "content-type": "application/json",
            "user-agent": "original-anthropic-client/1",
            "x-client-request-id": "original-request",
        }
        self.addCleanup(xingchi_proxy.reset_session_filter_state)
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(respond)) as upstream,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=proxy.app), base_url="http://local") as client,
        ):
            with (
                patch.object(proxy, "_SHARED_CLIENT", upstream),
                patch.object(xingchi_proxy, "USER_AGENT", "responses-client/1"),
                patch.object(xingchi_proxy, "XINGCHI_SESSION_FILTER_MODE", 2),
            ):
                for path in ("/xingchi/v1/messages", "/xingchi/antigravity/v1/messages/count_tokens"):
                    response = await client.post(path + "?session_id=client-session", headers=headers, content=body)
                    self.assertEqual(response.status_code, 200)
        self.assertEqual(len(requests), 2)
        for request in requests:
            with self.subTest(path=request.url.path):
                self.assertEqual(request.headers["user-agent"], headers["user-agent"])
                self.assertEqual(request.headers["x-client-request-id"], headers["x-client-request-id"])
                self.assertNotIn("session_id", request.headers)
                self.assertEqual(request.url.params["session_id"], "client-session")
                self.assertEqual(request.content, body)

    async def test_messages_aliases_stream_to_the_selected_xingchi_endpoint(self) -> None:
        cases = (
            ("/messages", "xingchi/claude-test", "/v1/messages"),
            ("/v1/messages", "xingchi/antigravity/claude-test", "/antigravity/v1/messages"),
        )
        delta = b'event: content_block_delta\ndata: {"type":"content_block_delta","delta":{"text":"hello"}}\n\n'
        stop = b'event: message_stop\ndata: {"type":"message_stop"}\n\n'
        for app in (proxy.app, chat_proxy.app):
            for local_path, model, upstream_path in cases:
                with self.subTest(app=app.description, local_path=local_path):
                    stream = ByteStream([delta, stop], stall=True)
                    payload = {"model": model, "stream": True, "max_tokens": 64,
                               "messages": [{"role": "user", "content": "hello"}]}

                    async def respond(request: httpx.Request) -> httpx.Response:
                        self.assertEqual(request.url.host, "xingchi.example")
                        self.assertEqual(request.url.path, upstream_path)
                        self.assertEqual(request.url.params.get_list("beta"), ["true", "other"])
                        self.assertEqual(request.headers["authorization"], "Bearer anthropic-key-fixture")
                        self.assertEqual(request.headers["anthropic-version"], "2023-06-01")
                        self.assertEqual(request.headers["anthropic-beta"], "fixture-beta")
                        for name in ("x-api-key", "x-proxy-token", "x-proxy-model-routing"):
                            self.assertNotIn(name, request.headers)
                        self.assertEqual(json.loads(request.content), {**payload, "model": "claude-test"})
                        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

                    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as upstream:
                        with patch.object(proxy, "_SHARED_CLIENT", upstream):
                            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                                         base_url="http://local") as client:
                                with fail_after(2):
                                    result = await client.post(local_path + "?beta=true&beta=other",
                                                               headers=self.headers, json=payload)
                    self.assertEqual(result.status_code, 200, result.text)
                    self.assertEqual(result.headers["content-type"], "text/event-stream")
                    self.assertEqual(result.content, delta + stop)
                    self.assertTrue(stream.closed)

    async def test_count_tokens_supports_both_aliases_and_keeps_unqualified_primary(self) -> None:
        cases = (
            ("/messages/count_tokens", "xingchi/antigravity/claude-test",
             "https://xingchi.example/antigravity/v1/messages/count_tokens", "Bearer anthropic-key-fixture"),
            ("/v1/messages/count_tokens", "xingchi/claude-test",
             "https://xingchi.example/v1/messages/count_tokens", "Bearer anthropic-key-fixture"),
            ("/v1/messages/count_tokens", "claude-test",
             "https://primary.example/v1/messages/count_tokens", "Bearer unrelated-client-key"),
        )
        for local_path, model, target, authorization in cases:
            with self.subTest(local_path=local_path, model=model):
                payload = {"model": model, "messages": [{"role": "user", "content": "hello"}]}
                headers = self.headers.copy()
                if model == "claude-test":
                    del headers["x-proxy-model-routing"]

                async def respond(request: httpx.Request) -> httpx.Response:
                    self.assertEqual(str(request.url), target)
                    self.assertEqual(request.headers["authorization"], authorization)
                    self.assertEqual(json.loads(request.content), {**payload, "model": "claude-test"})
                    return httpx.Response(200, json={"input_tokens": 7})

                async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as upstream:
                    with patch.object(proxy, "_SHARED_CLIENT", upstream):
                        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=chat_proxy.app),
                                                     base_url="http://local") as client:
                            result = await client.post(local_path, headers=headers, json=payload)
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json(), {"input_tokens": 7})

    async def test_dedicated_key_does_not_replace_gpt_or_explicit_native_credentials(self) -> None:
        requests: list[httpx.Request] = []

        async def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, json={})

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(respond)) as upstream,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=chat_proxy.app), base_url="http://local") as client,
        ):
            with patch.object(proxy, "_SHARED_CLIENT", upstream):
                local = {"x-proxy-token": "local-token"}
                responses = (
                    await client.post("/v1/responses", headers=local, json={"model": "xingchi/gpt-test"}),
                    await client.get("/xingchi/v1/models", headers=local),
                    await client.get("/xingchi/antigravity/v1/models", headers=local),
                    await client.post("/xingchi/messages", headers=local, json={"model": "claude-test"}),
                    await client.post("/xingchi/v1/messages", headers={**local, "x-api-key": "native-client-key"},
                                      json={"model": "xingchi/antigravity/claude-test"}),
                )
        self.assertEqual([response.status_code for response in responses], [200] * 5)
        self.assertEqual(
            [(req.url.path, req.headers.get("authorization"), req.headers.get("x-api-key")) for req in requests],
            [
                ("/v1/responses", "Bearer xingchi-key-fixture", None),
                ("/v1/models", "Bearer xingchi-key-fixture", None),
                ("/antigravity/v1/models", "Bearer anthropic-key-fixture", None),
                ("/v1/messages", "Bearer anthropic-key-fixture", None),
                ("/antigravity/v1/messages", None, "native-client-key"),
            ],
        )

    async def test_root_messages_accept_only_the_dedicated_key_or_the_legacy_shared_key(self) -> None:
        requests: list[httpx.Request] = []

        async def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, json={"input_tokens": 1})

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(respond)) as upstream,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=proxy.app), base_url="http://local") as client,
        ):
            with patch.object(proxy, "_SHARED_CLIENT", upstream):
                for unset in ("XINGCHI_API_KEY", "XINGCHI_ANTHROPIC_API_KEY"):
                    with self.subTest(unset=unset), patch.dict(os.environ, {unset: ""}):
                        response = await client.post("/messages/count_tokens", headers=self.headers, json={
                            "model": "xingchi/antigravity/claude-test",
                            "messages": [{"role": "user", "content": "hello"}],
                        })
                        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            [request.headers.get("authorization") for request in requests],
            ["Bearer anthropic-key-fixture", "Bearer xingchi-key-fixture"],
        )

    def test_dedicated_key_is_redacted_from_transport_diagnostics(self) -> None:
        diagnostic = proxy.describe_exception(httpx.ReadError("rejected credential anthropic-key-fixture"))
        self.assertEqual(diagnostic, "ReadError: rejected credential [redacted]")

    async def test_marked_root_messages_reject_unqualified_models_without_forwarding(self) -> None:
        upstream_requests: list[httpx.Request] = []

        async def respond(request: httpx.Request) -> httpx.Response:
            upstream_requests.append(request)
            return httpx.Response(200, json={})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as upstream:
            with patch.object(proxy, "_SHARED_CLIENT", upstream):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=chat_proxy.app),
                                             base_url="http://local") as client:
                    result = await client.post("/v1/messages", headers=self.headers, json={"model": "claude-test"})
        self.assertEqual(result.status_code, 400)
        self.assertEqual(result.json()["error"]["code"], "provider_qualified_model_required")
        self.assertEqual(upstream_requests, [])
