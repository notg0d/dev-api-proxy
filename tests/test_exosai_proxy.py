"""ExosAI keeps native formats, credentials, stream ownership, and one attempt."""

import json
import os
import unittest
from unittest.mock import patch

import httpx

import chat_proxy
import exosai_proxy
import proxy
import xingchi_proxy
from request_guard import allowed_methods, exosai_upstream_path
from tests.test_xingchi_proxy import ByteStream


class ExosAITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.results = []

        async def respond(request):
            self.calls.append(request)
            result = self.results.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        self.upstream = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        for setting in (patch.object(proxy, "_SHARED_CLIENT", self.upstream),
                        patch.object(proxy, "PROXY_AUTH_TOKEN", ""),
                        patch.object(exosai_proxy, "UPSTREAM", "https://api.exosai.tech"),
                        patch.dict(os.environ, {}, clear=True)):
            setting.start()
            self.addCleanup(setting.stop)

    async def asyncTearDown(self):
        await self.upstream.aclose()

    def client(self, app):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local")

    def test_documented_route_allowlist_and_server_configuration(self):
        for suffix in ("models", "catalog", "models/gpt-6.1-sol", "models/deepseek/deepseek-v4.1-flash",
                       "models/deepseek-v4.1-flash:free"):
            for version in ("", "v1/"):
                self.assertEqual(allowed_methods("/exosai/" + version + suffix), {"GET"})
        for suffix in ("responses", "chat/completions", "messages", "images/generations"):
            for version in ("", "v1/"):
                path = "/exosai/" + version + suffix
                self.assertEqual(allowed_methods(path), {"POST"})
                self.assertEqual(exosai_upstream_path(path), "/v1/" + suffix)
        for suffix in ("", "admin", "api/user/usage", "v1/files", "v1/audio/speech", "v1/embeddings",
                       "v1/responses/compact", "v1/responses/input_tokens", "v1/messages/count_tokens",
                       "v1beta/models", "v1/models/..", "v1/models/a/../b", "v1/models/a//b"):
            self.assertFalse(allowed_methods("/exosai/" + suffix))
        self.assertEqual(exosai_proxy._upstream_base("https://api.exosai.tech/v1/"), "https://api.exosai.tech")
        for raw in ("https://key@api.exosai.tech", "https://api.exosai.tech?key=secret", "file:///x",
                    "https://api.exosai.tech/api"):
            with self.assertRaisesRegex(ValueError, "EXOSAI_UPSTREAM"):
                exosai_proxy._upstream_base(raw)

    async def test_native_bodies_queries_and_actual_client_identity_are_preserved(self):
        body = b'{ "model":"gpt-test", "messages":[{"role":"user","content":"hi"}], "session_id":"keep" }'
        with patch.object(xingchi_proxy, "XINGCHI_SESSION_FILTER_MODE", 2), \
                patch.object(xingchi_proxy, "USER_AGENT", "xingchi-only-client"):
            for app in (proxy.app, chat_proxy.app):
                async with self.client(app) as client:
                    for suffix in ("chat/completions", "responses", "messages", "images/generations"):
                        self.results.append(httpx.Response(200, content=b"native"))
                        result = await client.post("/exosai/" + suffix + "?tag=a&tag=b", content=body, headers={
                            "user-agent": "actual-client", "x-exosai-client": "opencode",
                            "session-id": "original-session",
                        })
                        self.assertEqual(result.content, b"native")
                        sent = self.calls[-1]
                        self.assertEqual(sent.url.host, "api.exosai.tech")
                        self.assertEqual(sent.url.path, "/v1/" + suffix)
                        self.assertEqual(sent.content, body)
                        self.assertEqual(sent.url.params.get_list("tag"), ["a", "b"])
                        self.assertEqual(sent.headers["user-agent"], "actual-client")
                        self.assertEqual(sent.headers["x-exosai-client"], "opencode")
                        self.assertEqual(sent.headers["session-id"], "original-session")

    async def test_only_exosai_fallback_is_used_and_client_auth_wins(self):
        with patch.dict(os.environ, {"AGENTROUTER_API_KEY": "primary", "XINGCHI_API_KEY": "xingchi",
                                     "FREEGG_API_KEY": "freegg"}):
            async with self.client(chat_proxy.app) as client:
                self.results.append(httpx.Response(200, json={"data": []}))
                await client.get("/exosai/v1/models")
                self.assertNotIn("authorization", self.calls[-1].headers)
                with patch.dict(os.environ, {"EXOSAI_API_KEY": "exosai-only"}):
                    for headers, expected in (({}, "Bearer exosai-only"),
                                              ({"authorization": "Bearer client-key"}, "Bearer client-key"),
                                              ({"x-api-key": "native-key"}, None)):
                        self.results.append(httpx.Response(200, json={"data": []}))
                        await client.get("/exosai/models", headers=headers)
                        self.assertEqual(self.calls[-1].headers.get("authorization"), expected)

    async def test_provider_picker_routes_and_strips_other_provider_credentials(self):
        for app in (proxy.app, chat_proxy.app):
            async with self.client(app) as client:
                with patch.dict(os.environ, {"EXOSAI_API_KEY": "exosai-only"}):
                    for path in ("/v1/responses", "/xingchi/v1/responses", "/v1/chat/completions"):
                        self.results.append(httpx.Response(200, json={"native": True}))
                        result = await client.post(path, json={"model": "exosai/vendor/model:free", "input": "hi"}, headers={
                            "authorization": "Bearer anchor-key", "x-api-key": "anchor-native-key", "cookie": "private",
                        })
                        self.assertEqual(result.status_code, 200)
                        sent = self.calls[-1]
                        self.assertEqual(sent.url.host, "api.exosai.tech")
                        self.assertEqual(sent.url.path, "/v1/chat/completions" if path.endswith("completions") else "/v1/responses")
                        self.assertEqual(json.loads(sent.content)["model"], "vendor/model:free")
                        self.assertEqual(sent.headers["authorization"], "Bearer exosai-only")
                        self.assertNotIn("x-api-key", sent.headers)
                        self.assertNotIn("cookie", sent.headers)
                self.results.append(httpx.Response(200, json={}))
                result = await client.post("/exosai/responses", json={"model": "exosai/gpt-test", "input": "hi"},
                                           headers={"authorization": "Bearer matching-client"})
                self.assertEqual(result.status_code, 200)
                self.assertEqual(self.calls[-1].headers["authorization"], "Bearer matching-client")
                before = len(self.calls)
                missing = await client.post("/v1/responses", json={"model": "exosai/gpt-test", "input": "hi"})
                self.assertEqual(missing.json()["error"]["code"], "provider_api_key_missing")
                for suffix in ("compact", "input_tokens"):
                    result = await client.post("/xingchi/v1/responses/" + suffix, json={"model": "exosai/gpt-test"})
                    self.assertEqual(result.json()["error"]["code"], "unsupported_provider_route")
                self.assertEqual(len(self.calls), before)

    async def test_http_errors_and_retry_hints_are_preserved_without_repetition(self):
        for app in (proxy.app, chat_proxy.app):
            async with self.client(app) as client:
                for status in (401, 402, 403, 429, 500, 502, 503, 504):
                    body = {"error": {"code": "fixture", "request_id": "req-test", "retryable": status >= 429}}
                    self.results.append(httpx.Response(status, json=body, headers={"retry-after": "0", "x-request-id": "req-test"}))
                    before = len(self.calls)
                    result = await client.post("/exosai/chat/completions", json={"model": "test", "messages": []})
                    self.assertEqual(result.status_code, status)
                    self.assertEqual(result.json(), body)
                    self.assertEqual(result.headers["retry-after"], "0")
                    self.assertEqual(result.headers["x-request-id"], "req-test")
                    self.assertEqual(len(self.calls), before + 1)

    async def test_transport_failures_use_one_attempt_and_redact_the_exosai_key(self):
        for error in (httpx.ConnectError, httpx.ReadError):
            self.results.append(error("sensitive-exosai-key"))
            before = len(self.calls)
            with patch.dict(os.environ, {"EXOSAI_API_KEY": "sensitive-exosai-key"}):
                async with self.client(proxy.app) as client:
                    result = await client.post("/exosai/responses", json={"model": "test", "input": "hi"})
            self.assertEqual(result.status_code, 502)
            self.assertEqual(result.json()["error"]["code"], "exosai_upstream_error")
            self.assertNotIn("sensitive-exosai-key", result.text)
            self.assertEqual(len(self.calls), before + 1)

    async def test_stream_completion_and_truncation_close_without_replay(self):
        for app in (proxy.app, chat_proxy.app):
            async with self.client(app) as client:
                for suffix, frames in (
                    ("chat/completions", b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\ndata: [DONE]\n\n'),
                    ("responses", b'event: response.completed\ndata: {"type":"response.completed"}\n\n'),
                    ("messages", b'event: message_stop\ndata: {"type":"message_stop"}\n\n'),
                ):
                    stream = ByteStream([frames[:7], frames[7:]], stall=True)
                    self.results.append(httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream))
                    result = await client.post("/exosai/" + suffix, json={"stream": True})
                    self.assertEqual(result.content, frames)
                    self.assertTrue(stream.closed)
                partial = b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
                stream = ByteStream([partial])
                self.results.append(httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream))
                before = len(self.calls)
                result = await client.post("/exosai/chat/completions", json={"stream": True})
                self.assertEqual(result.content.count(b"partial"), 1)
                self.assertIn("upstream_stream_interrupted", result.text)
                self.assertNotIn("[DONE]", result.text)
                self.assertTrue(stream.closed)
                self.assertEqual(len(self.calls), before + 1)

    async def test_guards_run_before_exosai_and_local_auth_is_removed(self):
        for app in (proxy.app, chat_proxy.app):
            async with self.client(app) as client:
                before = len(self.calls)
                self.assertEqual((await client.get("/exosai/api/user/usage")).status_code, 404)
                self.assertEqual((await client.get("/exosai/responses")).status_code, 405)
                with patch.object(proxy, "MAX_BODY_BYTES", 4):
                    self.assertEqual((await client.post("/exosai/responses", content=b"12345")).status_code, 413)
                with patch.object(proxy, "PROXY_AUTH_TOKEN", "local"):
                    self.assertEqual((await client.get("/exosai/catalog")).status_code, 401)
                    self.assertEqual(len(self.calls), before)
                    self.results.append(httpx.Response(200, json={"data": []}))
                    await client.get("/exosai/catalog", headers={"x-proxy-token": "local"})
                    self.assertNotIn("x-proxy-token", self.calls[-1].headers)

    async def test_health_reports_the_exosai_upstream(self):
        for module in (proxy, chat_proxy):
            health = await module.health()
            self.assertEqual(health["additional_upstreams"]["exosai"], "https://api.exosai.tech")
            self.assertIn("exosai", health["provider_model_prefixes"])
