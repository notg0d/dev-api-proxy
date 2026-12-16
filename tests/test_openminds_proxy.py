"""OpenMinds routing, streaming-only conversion, and credential isolation."""

import json
import os
import sys
import unittest
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chat_proxy
import openminds_proxy
import proxy
import xingchi_proxy
from request_guard import allowed_methods, openminds_upstream_path
from tests.test_xingchi_proxy import ByteStream


class OpenMindsTests(unittest.IsolatedAsyncioTestCase):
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
                        patch.object(openminds_proxy, "UPSTREAM", "https://openminds.one"),
                        patch.dict(os.environ, {}, clear=True)):
            setting.start()
            self.addCleanup(setting.stop)

    async def asyncTearDown(self):
        await self.upstream.aclose()

    def client(self, app):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local")

    def test_documented_route_allowlist_and_server_configuration(self):
        for path in ("/openminds/models", "/openminds/v1/models", "/openminds/v1beta/models"):
            self.assertEqual(allowed_methods(path), {"GET"})
        for path in ("/openminds/chat/completions", "/openminds/v1/chat/completions",
                     "/openminds/responses", "/openminds/v1/responses",
                     "/openminds/v1/responses/compact", "/openminds/messages",
                     "/openminds/v1/messages", "/openminds/v1/messages/count_tokens",
                     "/openminds/v1beta/models/gemini-test:generateContent",
                     "/openminds/v1beta/models/gemini-test:streamGenerateContent",
                     "/openminds/v1beta/models/gemini-test:countTokens"):
            self.assertEqual(allowed_methods(path), {"POST"}, path)
        self.assertEqual(openminds_upstream_path("/openminds/responses"), "/v1/responses")
        self.assertEqual(openminds_upstream_path("/openminds/v1beta/models"), "/v1beta/models")
        for path in ("/openminds", "/openminds/admin", "/openminds/v1/models/gpt-test",
                     "/openminds/v1/completions", "/openminds/v1/embeddings", "/openminds/v1/moderations",
                     "/openminds/v1/rerank", "/openminds/v1/images/generations", "/openminds/v1/audio/speech",
                     "/openminds/v1/responses/input_tokens", "/openminds/backend-api/codex/responses",
                     "/openminds/v1beta/models/gemini-test", "/openminds/v1beta/models/gemini-test:embedContent",
                     "/openminds/v1beta/models/gemini-test:delete", "/openminds/v1beta/openai/models",
                     "/openminds/v1/usage", "/openminds/v1/models/.."):
            self.assertFalse(allowed_methods(path), path)
        self.assertEqual(openminds_proxy._upstream_base("https://openminds.one/v1/"), "https://openminds.one")
        for raw in ("https://key@openminds.one", "https://openminds.one?key=secret", "file:///x",
                    "https://openminds.one/api"):
            with self.assertRaisesRegex(ValueError, "OPENMINDS_UPSTREAM"):
                openminds_proxy._upstream_base(raw)

    async def test_native_paths_bodies_and_queries_on_both_apps(self):
        body = b'{"model":"gpt-test","input":"hi","stream":true,"session_id":"keep"}'
        for app in (proxy.app, chat_proxy.app):
            async with self.client(app) as client:
                for path in ("responses", "v1/responses/compact", "messages",
                             "v1/messages/count_tokens", "v1beta/models/gemini-test:generateContent"):
                    self.results.append(httpx.Response(200, content=b"native"))
                    result = await client.post("/openminds/" + path + "?tag=a&tag=b", content=body)
                    self.assertEqual(result.content, b"native")
                    sent = self.calls[-1]
                    self.assertEqual(sent.url.host, "openminds.one")
                    expected = path if path.startswith("v1") else "v1/" + path
                    self.assertEqual(sent.url.path, "/" + expected)
                    self.assertEqual(sent.content, body)
                    self.assertEqual(sent.url.params.get_list("tag"), ["a", "b"])

    async def test_chat_conversion_forces_upstream_stream_for_streaming_clients(self):
        complete = (b'event: response.output_text.delta\ndata: {"delta":"hello"}\n\n'
                    b'event: response.completed\ndata: {"response":{"status":"completed"}}\n\n')
        self.results.append(httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=ByteStream([complete])))
        async with self.client(proxy.app) as client:
            result = await client.post("/openminds/v1/chat/completions", json={
                "model": "gpt-test", "stream": True, "messages": [{"role": "user", "content": "hi"}],
            })
        self.assertEqual(result.status_code, 200)
        self.assertIn(b'"content": "hello"', result.content)
        self.assertIn(b"data: [DONE]", result.content)
        sent = json.loads(self.calls[-1].content)
        self.assertEqual(self.calls[-1].url.path, "/v1/responses")
        self.assertTrue(sent["stream"])
        self.assertEqual(sent["input"][0]["content"], "hi")
        self.assertNotIn("messages", sent)

    async def test_chat_conversion_buffers_stream_for_non_streaming_clients(self):
        body = (b'event: response.output_text.delta\ndata: {"delta":"hello"}\n\n'
                b'event: response.completed\ndata: {"type":"response.completed","response":'
                b'{"id":"resp_1","model":"gpt-test","status":"completed",'
                b'"output":[{"type":"message","content":[{"type":"output_text","text":"hello"}]}]}}\n\n')
        self.results.append(httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=ByteStream([body])))
        async with self.client(chat_proxy.app) as client:
            result = await client.post("/openminds/chat/completions", json={
                "model": "gpt-test", "messages": [{"role": "user", "content": "hi"}],
            })
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["choices"][0]["message"]["content"], "hello")
        self.assertTrue(json.loads(self.calls[-1].content)["stream"])

    async def test_chat_conversion_rejects_stream_without_final_response(self):
        partial = b'event: response.output_text.delta\ndata: {"delta":"partial"}\n\n'
        self.results.append(httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=ByteStream([partial])))
        async with self.client(proxy.app) as client:
            result = await client.post("/openminds/chat/completions", json={
                "model": "gpt-test", "messages": [{"role": "user", "content": "hi"}],
            })
        self.assertEqual(result.status_code, 502)
        self.assertEqual(result.json()["error"]["code"], "openminds_upstream_error")
        self.assertNotIn("partial", result.text)

    async def test_provider_keys_do_not_cross_namespaces(self):
        with patch.dict(os.environ, {"AGENTROUTER_API_KEY": "agent", "XINGCHI_API_KEY": "xingchi",
                                     "FREEGG_API_KEY": "freegg"}):
            async with self.client(chat_proxy.app) as client:
                self.results.append(httpx.Response(200, json={}))
                await client.get("/openminds/v1/models")
                self.assertNotIn("authorization", self.calls[-1].headers)
                with patch.dict(os.environ, {"OPENMINDS_API_KEY": "openminds-only"}):
                    for headers, expected in (({}, "Bearer openminds-only"), ({"x-api-key": "native"}, None),
                                              ({"x-goog-api-key": "native"}, None),
                                              ({"authorization": "Bearer client"}, "Bearer client")):
                        self.results.append(httpx.Response(200, json={}))
                        await client.get("/openminds/models", headers=headers)
                        self.assertEqual(self.calls[-1].headers.get("authorization"), expected)
                    for path, key in (("/xingchi/models", "xingchi"), ("/freegg/models", "freegg"),
                                      ("/v1/models", "agent")):
                        self.results.append(httpx.Response(200, json={}))
                        await client.get(path)
                        self.assertEqual(self.calls[-1].headers["authorization"], "Bearer " + key)

    async def test_picker_aliases_use_openminds_route_and_key(self):
        async with self.client(chat_proxy.app) as client:
            with patch.dict(os.environ, {"OPENMINDS_API_KEY": "openminds-only"}):
                for path in ("/v1/responses", "/xingchi/v1/responses"):
                    self.results.append(httpx.Response(200, json={"native": True}))
                    result = await client.post(path, json={"model": "openminds/gpt-test", "input": "hi"}, headers={
                        "authorization": "Bearer unrelated", "x-api-key": "unrelated-api-key", "cookie": "private",
                    })
                    self.assertEqual(result.status_code, 200)
                    sent = self.calls[-1]
                    self.assertEqual(sent.url.host, "openminds.one")
                    self.assertEqual(sent.url.path, "/v1/responses")
                    self.assertEqual(json.loads(sent.content), {"model": "gpt-test", "input": "hi"})
                    self.assertEqual(sent.headers["authorization"], "Bearer openminds-only")
                    self.assertNotIn("x-api-key", sent.headers)
                    self.assertNotIn("cookie", sent.headers)
                self.results.append(httpx.Response(200, json={
                    "id": "resp_1", "model": "gpt-test", "status": "completed",
                    "output": [{"type": "message", "content": [{"type": "output_text", "text": "hello"}]}],
                }))
                result = await client.post("/v1/chat/completions", json={
                    "model": "openminds/gpt-test", "messages": [{"role": "user", "content": "hi"}],
                })
                self.assertEqual(result.json()["choices"][0]["message"]["content"], "hello")
                converted = json.loads(self.calls[-1].content)
                self.assertEqual(converted["model"], "gpt-test")
                self.assertTrue(converted["stream"])
            before = len(self.calls)
            missing = await client.post("/v1/responses", json={"model": "openminds/gpt-test", "input": "hi"})
            self.assertEqual(missing.json()["error"]["code"], "provider_api_key_missing")
            for suffix in ("input_tokens",):
                result = await client.post("/v1/responses/" + suffix, json={"model": "openminds/gpt-test"})
                self.assertEqual(result.json()["error"]["code"], "unsupported_provider_route")
            self.assertEqual(len(self.calls), before)

    async def test_guards_and_local_token_stripping(self):
        for app in (proxy.app, chat_proxy.app):
            async with self.client(app) as client:
                self.assertEqual((await client.get("/openminds/admin")).status_code, 404)
                self.assertEqual((await client.get("/openminds/responses")).status_code, 405)
                self.assertEqual((await client.get("/openminds/v1/models/gpt-test")).status_code, 404)
                with patch.object(proxy, "MAX_BODY_BYTES", 4):
                    self.assertEqual((await client.post("/openminds/messages", content=b"12345")).status_code, 413)
                with patch.object(proxy, "PROXY_AUTH_TOKEN", "local"):
                    self.assertEqual((await client.get("/openminds/v1/models")).status_code, 401)
                    self.results.append(httpx.Response(200, json={}))
                    await client.get("/openminds/v1/models", headers={"x-proxy-token": "local"})
                    self.assertNotIn("x-proxy-token", self.calls[-1].headers)

    async def test_native_streams_close_without_replay(self):
        async with self.client(proxy.app) as client:
            for path, frames in (
                    ("messages", b'event: message_stop\ndata: {"type":"message_stop"}\n\n'),
                    ("responses", b'data: {"type":"response.completed"}\n\n')):
                stream = ByteStream([frames[:7], frames[7:]], stall=True)
                self.results.append(httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream))
                result = await client.post("/openminds/" + path, json={"stream": True})
                self.assertEqual(result.content, frames)
                self.assertTrue(stream.closed)
            partial = b'data: {"delta":"partial"}\n\n'
            stream = ByteStream([partial])
            self.results.append(httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream))
            result = await client.post("/openminds/responses", json={"stream": True})
            self.assertEqual(result.content.count(b"partial"), 1)
            self.assertIn("upstream_stream_interrupted", result.text)
            self.assertTrue(stream.closed)

    async def test_retry_policy_and_redaction(self):
        self.results.extend([httpx.Response(429, json={}), httpx.Response(200, json={"ok": True})])
        with patch.object(xingchi_proxy, "_wait_retry", new_callable=AsyncMock) as wait:
            async with self.client(proxy.app) as client:
                result = await client.post("/openminds/responses", json={"stream": True})
                self.assertEqual(result.status_code, 200)
                self.assertEqual(wait.await_count, 1)
                self.results.append(httpx.Response(429, json={}, headers={"retry-after": "60"}))
                result = await client.post("/openminds/responses", json={"stream": True})
                self.assertEqual(result.status_code, 429)
                self.assertEqual(result.headers["retry-after"], "60")
                self.assertEqual(wait.await_count, 1)
                self.results.append(httpx.ReadError("openminds-secret"))
                with patch.dict(os.environ, {"OPENMINDS_API_KEY": "openminds-secret"}), patch.object(proxy, "RETRY_AMBIGUOUS_ERRORS", False):
                    result = await client.get("/openminds/v1/models")
                self.assertEqual(result.status_code, 502)
                self.assertEqual(result.json()["error"]["code"], "openminds_upstream_error")
                self.assertNotIn("openminds-secret", result.text)

    async def test_health_reports_openminds(self):
        for module in (proxy, chat_proxy):
            health = await module.health()
            self.assertEqual(health["additional_upstreams"]["openminds"], "https://openminds.one")
            self.assertIn("openminds", health["provider_model_prefixes"])


if __name__ == "__main__":
    unittest.main()
