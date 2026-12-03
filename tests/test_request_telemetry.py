"""Check provider attribution, actual stream outcomes, and private-data exclusion."""

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import chat_proxy
import proxy
import request_telemetry as telemetry


def sse(*events):
    body = b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events)
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)


def event_lines(records, request_id):
    return [record.getMessage() for record in records if f"id={request_id} " in record.getMessage()]


class RequestTelemetryTests(unittest.IsolatedAsyncioTestCase):
    @asynccontextmanager
    async def client(self, respond, app=chat_proxy.app):
        proxy.reset_rate_limit_state()
        self.addCleanup(proxy.reset_rate_limit_state)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as upstream:
            with patch.multiple(proxy, _SHARED_CLIENT=upstream, PROXY_AUTH_TOKEN=""), \
                    patch.dict(proxy.PROVIDER_OUTCOMES, clear=True):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
                    yield client

    async def test_concurrent_provider_alias_and_token_throttle_have_distinct_ids(self):
        primary_host = httpx.URL(proxy.UPSTREAM).host
        primary_attempts = 0
        alias_sent = asyncio.Event()
        secret_body = "quoted-private-message"
        error = {"code": "rate_limit_exceeded", "message": f"Exceeded token rate limit. {secret_body}"}

        async def respond(request):
            nonlocal primary_attempts
            self.assertNotIn("x-proxy-request-id", request.headers)
            if request.url.host == primary_host:
                primary_attempts += 1
                if primary_attempts == 1:
                    await asyncio.wait_for(alias_sent.wait(), 2)
                    return sse({"type": "response.failed", "response": {"error": error}})
                return httpx.Response(429, headers={"retry-after": "15", "x-request-id": "req-throttle"}, json={"error": error})
            alias_sent.set()
            self.assertEqual(request.url.path, "/antigravity/v1/messages")
            self.assertEqual(json.loads(request.content)["model"], "claude-fixture")
            return httpx.Response(200, headers={"content-type": "text/event-stream", "x-request-id": "req-provider",
                                                "x-proxy-request-id": "forged-upstream-id"},
                                  content=b'event: message_stop\ndata: {"type":"message_stop"}\n\n')

        with patch.dict(os.environ, {"XINGCHI_ANTHROPIC_API_KEY": "fixture-private-key"}), \
                patch.multiple(proxy, MAX_TRANSIENT_RETRIES=1, _sleep_unless_disconnected=AsyncMock(return_value=True),
                               _wait_for_rate_limit_gate=AsyncMock(return_value=True)):
            async with self.client(respond) as client:
                with self.assertLogs(level="INFO") as logs:
                    primary, aliased = await asyncio.gather(
                        client.post("/v1/responses?key=private-query", headers={"X-Proxy-Request-Id": "inbound-spoof"},
                                    json={"model": "gpt-fixture", "input": "private-prompt", "stream": True}),
                        client.post("/v1/messages", json={"model": "xingchi/antigravity/claude-fixture", "messages": [], "stream": True}),
                    )
                health = (await client.get("/_health")).json()
                stats = (await client.get("/_stats")).json()

        self.assertEqual(primary.status_code, 429)
        self.assertEqual(aliased.status_code, 200)
        self.assertEqual(aliased.headers["x-request-id"], "req-provider")
        primary_id = primary.headers["x-proxy-request-id"]
        xingchi_id = aliased.headers["x-proxy-request-id"]
        self.assertRegex(xingchi_id, r"^[0-9a-f]{12}$")
        self.assertNotEqual(primary_id, xingchi_id)
        primary_log = event_lines(logs.records, primary_id)
        self.assertEqual([line.split("]")[0] for line in primary_log], ["[primary start", "[primary retry", "[primary failed"])
        retry, failed = primary_log[1:]
        for field in ("stage=sse_precommit", "reason=token_rate_limit", "upstream_status=200", "retry=1/1"):
            self.assertIn(field, retry)
        for field in ("reason=token_rate_limit", "attempts=2", "retries=1", "upstream_status=429", "retry_after_s=15",
                      "origin=upstream", "upstream_id=req-throttle", f"upstream={primary_host}"):
            self.assertIn(field, failed)
        routed = event_lines(logs.records, xingchi_id)
        self.assertEqual([line.split("]")[0] for line in routed], ["[xingchi start", "[xingchi success"])
        for field in ("mode=sse", "route=/v1/messages", "routed=/xingchi/antigravity/v1/messages", "model=claude-fixture"):
            self.assertIn(field, routed[-1])
        all_logs = "\n".join(logs.output)
        for secret in (secret_body, "fixture-private-key", "private-prompt", "private-query", "inbound-spoof", "forged-upstream-id"):
            self.assertNotIn(secret, all_logs)
        self.assertEqual(health["request_log_version"], telemetry.REQUEST_LOG_VERSION)
        self.assertEqual(stats["provider_outcomes"], {"primary": {"failed": 1}, "xingchi": {"success": 1}})

    async def test_stream_failure_incompleteness_and_uninspected_stream_are_not_success(self):
        delta = {"type": "response.output_text.delta", "delta": "partial"}
        cases = (
            ("/freegg/v1/responses", "failed", "upstream_stream_interrupted", sse(delta)),
            ("/exosai/v1/responses", "failed", "upstream_error", sse(delta, {
                "type": "error", "error": {"code": "server_error", "message": "private model error"},
            })),
            ("/v1/chat/completions", "incomplete", "incomplete_response", sse(delta, {
                "type": "response.incomplete", "response": {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}},
            })),
            ("/v1/messages", "forwarded", "", sse({"type": "message_stop"})),
            ("/xingchi/v1/messages", "incomplete", "incomplete_response", sse(
                {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}},
                {"type": "message_stop"},
            )),
            ("/xingchi/v1/messages", "success", "", sse(
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
                {"type": "message_stop"},
            )),
        )
        active_response = None
        async with self.client(lambda _: active_response) as client:
            for path, outcome, reason, active_response in cases:
                with self.subTest(path=path), self.assertLogs(telemetry.logger, level="INFO") as logs:
                    result = await client.post(path, json={"model": "fixture", "input": "hi", "stream": True,
                                                           "messages": [{"role": "user", "content": "hi"}]})
                    self.assertEqual(result.status_code, 200)
                    final = event_lines(logs.records, result.headers["x-proxy-request-id"])[-1]
                    self.assertIn(f" {outcome}]", final)
                    self.assertIn("mode=sse", final)
                    if reason:
                        self.assertIn(f"reason={reason}", final)
                    self.assertNotIn("private model error", final)

    async def test_model_lookup_masks_nested_discovery_suffix_in_logs(self):
        async with self.client(lambda _: httpx.Response(200, json={"id": "fixture"})) as client:
            with self.assertLogs(telemetry.logger, level="INFO") as logs:
                response = await client.get("/exosai/v1/models/private-model/v1beta/openai/models")

        self.assertEqual(response.status_code, 200)
        recorded = "\n".join(event_lines(logs.records, response.headers["x-proxy-request-id"]))
        self.assertNotIn("private-model", recorded)
        self.assertIn("route=/exosai/v1/models/{id}", recorded)
        self.assertIn("endpoint=/v1/models/{id}", recorded)

    async def test_http_failure_pool_failure_and_local_rejection_stay_distinct(self):
        def respond(request):
            if request.url.path.endswith("/models"):
                raise httpx.PoolTimeout("")
            return httpx.Response(403, json={"code": "client_not_allowed", "message": "private failure text"})

        async with self.client(respond, proxy.app) as client:
            with self.assertLogs(telemetry.logger, level="INFO") as logs:
                blocked = await client.post("/exosai/v1/responses", json={"model": "fixture"})
                pool = await client.get("/xingchi/v1/models")
                unknown = await client.get("/unknown-private-path?key=secret")
            self.assertEqual([blocked.status_code, pool.status_code, unknown.status_code], [403, 503, 404])
            with self.assertNoLogs(telemetry.logger, level="INFO"):
                await client.get("/_health")
                await client.get("/_stats")

        for response, fields in (
            (blocked, ("[exosai failed]", "origin=upstream", "reason=permission", "code=client_not_allowed", "attempts=1")),
            (pool, ("[xingchi failed]", "origin=proxy", "reason=pool_busy", "phase=pool_acquire", "retries=0")),
            (unknown, ("[local failed]", "route=/<unmatched>", "origin=proxy", "attempts=0")),
        ):
            final = event_lines(logs.records, response.headers["x-proxy-request-id"])[-1]
            for field in fields:
                self.assertIn(field, final)
        self.assertNotIn("unknown-private-path", "\n".join(logs.output))
        self.assertNotIn("private failure text", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
