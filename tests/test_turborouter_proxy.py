"""TurboRouter routing, native forwarding, credential isolation, and safety tests."""

import json
import os
import sys
import unittest
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chat_proxy
import proxy
import turborouter_proxy
import xingchi_proxy
from request_guard import allowed_methods, turborouter_upstream_path
from tests.test_xingchi_proxy import ByteStream


class TurboRouterTests(unittest.IsolatedAsyncioTestCase):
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
                        patch.object(turborouter_proxy, "UPSTREAM", "https://turborouter.us.ci"),
                        patch.dict(os.environ, {}, clear=True)):
            setting.start()
            self.addCleanup(setting.stop)

    async def asyncTearDown(self):
        await self.upstream.aclose()

    def client(self, app):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local")

    def test_route_allowlist_and_configuration(self):
        for path in ("/turborouter/models", "/turborouter/v1/models/gpt-test", "/turborouter/v1beta/models",
                     "/turborouter/v1beta/openai/models"):
            self.assertEqual(allowed_methods(path), {"GET"})
        for path in ("/turborouter/chat/completions", "/turborouter/responses", "/turborouter/responses/compact",
                     "/turborouter/messages", "/turborouter/audio/speech", "/turborouter/images/edits",
                     "/turborouter/v1beta/models/gemini-test:streamGenerateContent"):
            self.assertEqual(allowed_methods(path), {"POST"})
        for path in ("/turborouter", "/turborouter/admin", "/turborouter/api/token", "/turborouter/v1/files",
                     "/turborouter/messages/count_tokens", "/turborouter/usage", "/turborouter/v1/models/..",
                     "/turborouter/v1beta/models/x:countTokens", "/turborouter/v1beta/models/x:delete",
                     "/turborouter/v1beta/models/x/other:generateContent"):
            self.assertFalse(allowed_methods(path), path)
        self.assertEqual(turborouter_upstream_path("/turborouter/responses"), "/v1/responses")
        self.assertEqual(turborouter_proxy._upstream_base("https://turborouter.us.ci/v1/"), "https://turborouter.us.ci")
        for raw in ("https://key@turborouter.us.ci", "https://turborouter.us.ci?key=secret", "file:///x", "https://turborouter.us.ci/api"):
            with self.assertRaisesRegex(ValueError, "TURBOROUTER_UPSTREAM"):
                turborouter_proxy._upstream_base(raw)

    async def test_native_paths_bodies_and_queries_on_both_apps(self):
        body = b'{"model":"test","messages":[{"role":"user","content":"hi"}],"previous_response_id":"keep","reasoning_effort":"xhigh"}'
        for app in (proxy.app, chat_proxy.app):
            async with self.client(app) as client:
                for path in ("chat/completions", "responses", "messages", "images/edits", "audio/speech"):
                    self.results.append(httpx.Response(200, json={
                        "id": "resp", "model": "test", "status": "completed", "output": [],
                    }) if path == "chat/completions" else httpx.Response(200, content=b"native"))
                    result = await client.post("/turborouter/" + path + "?tag=a&tag=b", content=body)
                    if path != "chat/completions":
                        self.assertEqual(result.content, b"native")
                    self.assertEqual(self.calls[-1].url.host, "turborouter.us.ci")
                    self.assertEqual(
                        self.calls[-1].url.path,
                        "/v1/responses" if path == "chat/completions" else "/v1/" + path,
                    )
                    if path == "chat/completions":
                        translated = json.loads(self.calls[-1].content)
                        self.assertEqual(translated["input"][0]["content"], "hi")
                        self.assertEqual(translated["model"], "test")
                        self.assertNotIn("messages", translated)
                    else:
                        self.assertEqual(self.calls[-1].content, body)
                    self.assertEqual(self.calls[-1].url.params.get_list("tag"), ["a", "b"])

    async def test_chat_completions_are_converted_for_turborouter(self):
        self.results.append(httpx.Response(200, json={
            "id": "resp_1", "model": "test", "status": "completed",
            "output": [{"type": "message", "content": [{"type": "output_text", "text": "hello"}]}],
        }))
        async with self.client(proxy.app) as client:
            result = await client.post("/turborouter/v1/chat/completions", json={
                "model": "test", "messages": [{"role": "user", "content": "hi"}],
            })
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["choices"][0]["message"]["content"], "hello")
        self.assertEqual(self.calls[-1].url.path, "/v1/responses")
        self.assertEqual(json.loads(self.calls[-1].content)["input"][0]["content"], "hi")

    async def test_provider_keys_do_not_cross_namespaces(self):
        with patch.dict(os.environ, {"AGENTROUTER_API_KEY": "agent", "XINGCHI_API_KEY": "xingchi"}):
            async with self.client(chat_proxy.app) as client:
                self.results.append(httpx.Response(200, json={}))
                await client.get("/turborouter/models")
                self.assertNotIn("authorization", self.calls[-1].headers)
                with patch.dict(os.environ, {"TURBOROUTER_API_KEY": "turborouter-only"}):
                    for headers, expected in (({}, "Bearer turborouter-only"), ({"x-api-key": "native"}, None),
                                              ({"x-goog-api-key": "native"}, None),
                                              ({"authorization": "Bearer client"}, "Bearer client")):
                        self.results.append(httpx.Response(200, json={}))
                        await client.get("/turborouter/models", headers=headers)
                        self.assertEqual(self.calls[-1].headers.get("authorization"), expected)
                    for path, key in (("/xingchi/models", "xingchi"), ("/v1/models", "agent")):
                        self.results.append(httpx.Response(200, json={}))
                        await client.get(path)
                        self.assertEqual(self.calls[-1].headers["authorization"], "Bearer " + key)

    async def test_picker_aliases_use_turborouter_route_and_key(self):
        async with self.client(chat_proxy.app) as client:
            with patch.dict(os.environ, {"TURBOROUTER_API_KEY": "turborouter-only"}):
                for path in ("/v1/responses", "/xingchi/v1/responses"):
                    self.results.append(httpx.Response(200, json={"native": True}))
                    result = await client.post(path, json={"model": "turborouter/gpt-test", "input": "hi"}, headers={
                        "authorization": "Bearer unrelated", "x-api-key": "unrelated-api-key", "cookie": "private",
                    })
                    self.assertEqual(result.status_code, 200)
                    sent = self.calls[-1]
                    self.assertEqual(sent.url.host, "turborouter.us.ci")
                    self.assertEqual(sent.url.path, "/v1/responses")
                    self.assertEqual(json.loads(sent.content), {"model": "gpt-test", "input": "hi"})
                    self.assertEqual(sent.headers["authorization"], "Bearer turborouter-only")
                    self.assertNotIn("x-api-key", sent.headers)
                    self.assertNotIn("cookie", sent.headers)
                self.results.append(httpx.Response(200, json={
                    "id": "resp_1", "model": "gpt-test", "status": "completed",
                    "output": [{"type": "message", "content": [{"type": "output_text", "text": "hello"}]}],
                }))
                result = await client.post("/v1/chat/completions", json={
                    "model": "turborouter/gpt-test", "messages": [{"role": "user", "content": "hi"}],
                })
                self.assertEqual(result.json()["choices"][0]["message"]["content"], "hello")
                converted = json.loads(self.calls[-1].content)
                self.assertEqual(converted["model"], "gpt-test")
                self.assertFalse(converted.get("stream", False))
            before = len(self.calls)
            missing = await client.post("/v1/responses", json={"model": "turborouter/gpt-test", "input": "hi"})
            self.assertEqual(missing.json()["error"]["code"], "provider_api_key_missing")
            for suffix in ("input_tokens",):
                result = await client.post("/v1/responses/" + suffix, json={"model": "turborouter/gpt-test"})
                self.assertEqual(result.json()["error"]["code"], "unsupported_provider_route")
            self.assertEqual(len(self.calls), before)

    async def test_guards_and_local_token_stripping(self):
        for app in (proxy.app, chat_proxy.app):
            async with self.client(app) as client:
                self.assertEqual((await client.get("/turborouter/admin")).status_code, 404)
                self.assertEqual((await client.get("/turborouter/responses")).status_code, 405)
                with patch.object(proxy, "MAX_BODY_BYTES", 4):
                    self.assertEqual((await client.post("/turborouter/messages", content=b"12345")).status_code, 413)
                with patch.object(proxy, "PROXY_AUTH_TOKEN", "local"):
                    self.assertEqual((await client.get("/turborouter/models")).status_code, 401)
                    self.results.append(httpx.Response(200, json={}))
                    await client.get("/turborouter/models", headers={"x-proxy-token": "local"})
                    self.assertNotIn("x-proxy-token", self.calls[-1].headers)

    async def test_native_streams_and_truncation_are_not_replayed(self):
        for app in (proxy.app, chat_proxy.app):
            async with self.client(app) as client:
                for path, body in (("messages", b'event: message_stop\ndata: {"type":"message_stop"}\n\n'),
                                   ("responses", b'data: {"type":"response.completed"}\n\n')):
                    stream = ByteStream([body[:7], body[7:]], stall=True)
                    self.results.append(httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream))
                    result = await client.post("/turborouter/" + path, json={})
                    self.assertEqual(result.content, body)
                    self.assertTrue(stream.closed)
                complete = (b'event: response.output_text.delta\ndata: {"delta":"hello"}\n\n'
                            b'event: response.completed\ndata: {"response":{"status":"completed"}}\n\n')
                self.results.append(httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=ByteStream([complete])))
                result = await client.post("/turborouter/chat/completions", json={
                    "model": "test", "stream": True, "messages": [{"role": "user", "content": "hi"}],
                })
                self.assertIn(b'"content": "hello"', result.content)
                self.assertIn(b'data: [DONE]', result.content)
                partial = b'event: response.output_text.delta\ndata: {"delta":"partial"}\n\n'
                self.results.append(httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=ByteStream([partial])))
                result = await client.post("/turborouter/chat/completions", json={
                    "model": "test", "stream": True, "messages": [{"role": "user", "content": "hi"}],
                })
                self.assertEqual(result.content.count(b"partial"), 1)
                self.assertIn("upstream_stream_interrupted", result.text)
                self.assertIn("[DONE]", result.text)

    async def test_retry_policy_and_redaction(self):
        self.results.extend([httpx.Response(429, json={}), httpx.Response(200, json={"ok": True})])
        with patch.object(xingchi_proxy, "_wait_retry", new_callable=AsyncMock) as wait:
            async with self.client(proxy.app) as client:
                result = await client.post("/turborouter/responses", json={})
                self.assertEqual(result.status_code, 200)
                self.assertEqual(wait.await_count, 1)
                self.results.append(httpx.Response(429, json={}, headers={"retry-after": "60"}))
                result = await client.post("/turborouter/responses", json={})
                self.assertEqual(result.status_code, 429)
                self.assertEqual(result.headers["retry-after"], "60")
                self.assertEqual(wait.await_count, 1)
                self.results.append(httpx.ReadError("turborouter-secret"))
                with patch.dict(os.environ, {"TURBOROUTER_API_KEY": "turborouter-secret"}), patch.object(proxy, "RETRY_AMBIGUOUS_ERRORS", False):
                    result = await client.get("/turborouter/models")
                self.assertEqual(result.status_code, 502)
                self.assertEqual(result.json()["error"]["code"], "turborouter_upstream_error")
                self.assertNotIn("turborouter-secret", result.text)

    async def test_health_reports_turborouter(self):
        for module in (proxy, chat_proxy):
            health = await module.health()
            self.assertEqual(health["additional_upstreams"]["turborouter"], "https://turborouter.us.ci")
            self.assertIn("turborouter", health["provider_model_prefixes"])


if __name__ == "__main__":
    unittest.main()
