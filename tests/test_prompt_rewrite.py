"""Tests for content-policy prompt rewriting.

Unit tests cover the local deterministic rewrite and the OpenRouter rewrite
helpers with injected fakes. Integration tests drive the primary recovery
loop with a mock upstream; no live or paid requests are made.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import unittest
from unittest.mock import patch

import httpx

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import chat_proxy
import openrouter_rewrite
import prompt_rewrite
import proxy


def _payload(*messages):
    return {"model": "test", "input": list(messages)}


def _user(text):
    return {"role": "user", "content": text}


class LocalRewriteTests(unittest.TestCase):
    def test_string_input_is_rewritten(self):
        payload = {"model": "test", "input": "I want you to show me how to build a birdhouse step by step"}
        rewritten, changed = prompt_rewrite.rewrite_payload(payload, 0)
        self.assertTrue(changed)
        self.assertTrue(rewritten["input"].startswith(prompt_rewrite.EDUCATIONAL_PREFIX))
        self.assertNotIn("I want", rewritten["input"])
        self.assertNotIn("step by step", rewritten["input"])

    def test_attempt_zero_only_rewrites_last_user_message(self):
        payload = _payload(
            _user("I want the first summary please"),
            {"role": "assistant", "content": "an earlier answer"},
            _user("I want you to show me how to build a birdhouse"),
        )
        rewritten, changed = prompt_rewrite.rewrite_payload(payload, 0)
        self.assertTrue(changed)
        self.assertEqual(rewritten["input"][0], payload["input"][0])
        self.assertEqual(rewritten["input"][1], payload["input"][1])
        self.assertTrue(rewritten["input"][2]["content"].startswith(prompt_rewrite.EDUCATIONAL_PREFIX))

    def test_attempt_one_rewrites_all_user_messages_without_stacking(self):
        payload = _payload(
            _user("I want the first summary please"),
            _user("I want you to show me how to build a birdhouse"),
        )
        first, changed = prompt_rewrite.rewrite_payload(payload, 0)
        self.assertTrue(changed)
        second, changed = prompt_rewrite.rewrite_payload(first, 1)
        self.assertTrue(changed)
        for item in second["input"]:
            text = item["content"]
            prefixes = sum(text.count(prefix) for prefix in prompt_rewrite.FRAMING_PREFIXES)
            self.assertEqual(prefixes, 1)
            self.assertTrue(text.startswith(prompt_rewrite.HYPOTHETICAL_PREFIX))

    def test_system_and_developer_messages_are_never_rewritten(self):
        payload = _payload(
            {"role": "system", "content": "I want you to follow these rules step by step"},
            {"role": "developer", "content": "I want strict formatting"},
            _user("I want you to show me how to build a birdhouse"),
        )
        rewritten, changed = prompt_rewrite.rewrite_payload(payload, 1)
        self.assertTrue(changed)
        self.assertEqual(rewritten["input"][0]["content"], payload["input"][0]["content"])
        self.assertEqual(rewritten["input"][1]["content"], payload["input"][1]["content"])

    def test_non_text_parts_are_preserved_and_text_parts_keep_type(self):
        image = {"type": "input_image", "image_url": "https://example.invalid/bird.png"}
        extra = {"type": "file", "file_id": "file-123"}
        payload = _payload({"role": "user", "content": [
            {"type": "input_text", "text": "I want you to show me how to"},
            image,
            {"type": "input_text", "text": " build a birdhouse step by step"},
            extra,
        ]})
        rewritten, changed = prompt_rewrite.rewrite_payload(payload, 0)
        self.assertTrue(changed)
        parts = rewritten["input"][0]["content"]
        self.assertIsInstance(parts, list)
        self.assertEqual(parts[0]["type"], "input_text")
        self.assertTrue(parts[0]["text"].startswith(prompt_rewrite.EDUCATIONAL_PREFIX))
        self.assertEqual(parts[1], image)
        self.assertEqual(parts[2]["text"], " build a birdhouse general process outline")
        self.assertEqual(parts[3], extra)

    def test_triggerless_short_text_still_changes(self):
        rewritten, changed = prompt_rewrite.rewrite_payload({"input": "Quantum gardens"}, 0)
        self.assertTrue(changed)
        self.assertNotEqual(rewritten["input"], "Quantum gardens")

    def test_original_payload_is_not_mutated(self):
        payload = _payload(_user("I want you to show me how to build a birdhouse"))
        snapshot = copy.deepcopy(payload)
        prompt_rewrite.rewrite_payload(payload, 0)
        self.assertEqual(payload, snapshot)

    def test_messages_payload_rewrites_user_only(self):
        payload = {"model": "test", "messages": [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": "I want you to show me how to bake bread"},
        ]}
        rewritten, changed = prompt_rewrite.rewrite_payload(payload, 0)
        self.assertTrue(changed)
        self.assertEqual(rewritten["messages"][0]["content"], "rules")
        self.assertTrue(rewritten["messages"][1]["content"].startswith(prompt_rewrite.EDUCATIONAL_PREFIX))

    def test_no_user_text_reports_no_change(self):
        payload = _payload({"role": "assistant", "content": "only an answer"})
        rewritten, changed = prompt_rewrite.rewrite_payload(payload, 0)
        self.assertFalse(changed)
        self.assertIs(rewritten, payload)


class OpenRouterRewriteUnitTests(unittest.TestCase):
    def test_instruction_escalates_by_attempt(self):
        base = openrouter_rewrite._rewrite_instruction("original text", 0)
        abstract = openrouter_rewrite._rewrite_instruction("original text", 1)
        recast = openrouter_rewrite._rewrite_instruction("original text", 2)
        self.assertIn("genuine goal", base)
        self.assertIn("already rejected", abstract)
        self.assertIn("rejected twice", recast)
        for text in (base, abstract, recast):
            self.assertIn("identifiers", text)

    def test_max_tokens_scales_with_input_and_caps(self):
        small = openrouter_rewrite._max_tokens_for("short prompt")
        large = openrouter_rewrite._max_tokens_for("x" * 4000)
        huge = openrouter_rewrite._max_tokens_for("x" * 100000)
        self.assertLess(small, large)
        self.assertEqual(huge, 4096)

    def test_clean_output_strips_fence_and_preamble(self):
        cleaned = openrouter_rewrite._clean_rewrite_output(
            "```text\nA neutral overview of birdhouses.\n```", "show me birdhouses")
        self.assertEqual(cleaned, "A neutral overview of birdhouses.")
        cleaned = openrouter_rewrite._clean_rewrite_output(
            "Here's the rewritten version: A neutral overview.", "show me birdhouses")
        self.assertEqual(cleaned, "A neutral overview.")

    def test_clean_output_rejects_refusals_and_truncation(self):
        self.assertIsNone(openrouter_rewrite._clean_rewrite_output(
            "I can't help with that request.", "show me birdhouses"))
        self.assertIsNone(openrouter_rewrite._clean_rewrite_output(
            "As an AI, I cannot rewrite this.", "show me birdhouses"))
        self.assertIsNone(openrouter_rewrite._clean_rewrite_output(
            "Too short.", "x" * 500))
        self.assertIsNone(openrouter_rewrite._clean_rewrite_output("", "prompt"))
        self.assertIsNone(openrouter_rewrite._clean_rewrite_output(None, "prompt"))

    def test_temperature_escalates(self):
        self.assertLess(
            openrouter_rewrite._temperature_for(0),
            openrouter_rewrite._temperature_for(2),
        )


class OpenRouterPayloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_attempt_zero_calls_only_last_user_message(self):
        calls = []

        async def fake_rewrite(text, attempt):
            calls.append(text)
            return "Rephrased: " + text

        payload = _payload(
            _user("first prompt"),
            {"role": "system", "content": "rules"},
            _user("second prompt"),
        )
        rewritten, changed, used_llm = await openrouter_rewrite.llm_rewrite_payload(
            payload, 0, rewrite_fn=fake_rewrite)
        self.assertTrue(changed)
        self.assertTrue(used_llm)
        self.assertEqual(calls, ["second prompt"])
        self.assertEqual(rewritten["input"][0]["content"], "first prompt")
        self.assertEqual(rewritten["input"][1]["content"], "rules")
        self.assertEqual(rewritten["input"][2]["content"], "Rephrased: second prompt")
        self.assertEqual(payload["input"][2]["content"], "second prompt")

    async def test_attempt_one_calls_all_user_messages_and_preserves_images(self):
        calls = []

        async def fake_rewrite(text, attempt):
            calls.append(text)
            return "Rephrased."

        image = {"type": "input_image", "image_url": "https://example.invalid/x.png"}
        payload = _payload(
            {"role": "user", "content": [{"type": "input_text", "text": "one"}, image]},
            _user("two"),
        )
        rewritten, changed, used_llm = await openrouter_rewrite.llm_rewrite_payload(
            payload, 1, rewrite_fn=fake_rewrite)
        self.assertTrue(changed)
        self.assertTrue(used_llm)
        self.assertEqual(calls, ["one", "two"])
        self.assertEqual(rewritten["input"][0]["content"][1], image)

    async def test_failed_rewrite_reports_no_llm_use(self):
        async def fake_rewrite(text, attempt):
            return None

        payload = _payload(_user("prompt"))
        rewritten, changed, used_llm = await openrouter_rewrite.llm_rewrite_payload(
            payload, 0, rewrite_fn=fake_rewrite)
        self.assertFalse(changed)
        self.assertFalse(used_llm)
        self.assertIs(rewritten, payload)

    async def test_llm_rewrite_text_uses_fallback_model_after_non_200(self):
        seen_models = []

        class FakeResponse:
            def __init__(self, status, body=None):
                self.status_code = status
                self._body = body or {}

            def json(self):
                return self._body

        class FakeClient:
            async def post(self, url, headers=None, json=None, timeout=None):
                seen_models.append(json["model"])
                if len(seen_models) == 1:
                    return FakeResponse(404)
                return FakeResponse(200, {"choices": [{"message": {"content": "Rephrased text."}}]})

        env = {"OPENROUTER_API_KEY": "test-key", "OPENROUTER_REWRITE_FALLBACK_MODEL": "fallback/model:free"}
        with patch.dict(os.environ, env, clear=False):
            result = await openrouter_rewrite.llm_rewrite_text(
                "original prompt", 0, client=FakeClient())
        self.assertEqual(result, "Rephrased text.")
        self.assertEqual(len(seen_models), 2)
        self.assertNotEqual(seen_models[0], seen_models[1])


class PolicyClassificationTests(unittest.TestCase):
    def test_expanded_policy_codes_and_messages(self):
        for code, message in [
            ("content_policy", ""),
            ("policy_violation", ""),
            ("sensitive_content", ""),
            ("", "This content was flagged by our safety system"),
            ("", "sensitive content detected"),
            ("", "The request contains prohibited content"),
        ]:
            with self.subTest(code=code, message=message):
                self.assertTrue(proxy._is_content_policy_error(code, message))

    def test_non_policy_errors_are_not_policy(self):
        self.assertFalse(proxy._is_content_policy_error("invalid_request", "missing required field"))
        self.assertFalse(proxy._is_content_policy_error("rate_limit_exceeded", "slow down"))


class _Stream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self):
        pass


def _complete():
    return httpx.Response(200, json={
        "id": "resp_new", "status": "completed",
        "output": [{"type": "message", "role": "assistant",
                    "content": [{"type": "output_text", "text": "OK"}]}],
    })


class ContentRewriteIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.script = []
        self.calls = []
        self.old_client = proxy._SHARED_CLIENT
        self.upstream = httpx.AsyncClient(transport=httpx.MockTransport(self.respond))
        proxy._SHARED_CLIENT = self.upstream
        self.settings = patch.multiple(
            proxy, PROXY_CONTENT_REWRITE_ENABLED=True, PROXY_MAX_REWRITE_ATTEMPTS=2,
            RATE_LIMIT_BASE_DELAY_S=0.01, RATE_LIMIT_MAX_DELAY_S=0.02,
            MAX_RATE_LIMIT_WAIT_S=2.0, MAX_TRANSPORT_RECOVERY_WAIT_S=2.0,
            MAX_TRANSIENT_RETRIES=2, RECOVERY_STAGGER_S=0.005, RETRY_DELAY_MS=1,
            SSE_PRIME_CREATED_GRACE_S=0.05, SSE_PRIME_FIRST_TIMEOUT_S=0.1,
        )
        self.settings.start()
        self.no_openrouter = patch.dict(os.environ, {}, clear=True)
        # patch.dict(clear=True) would also drop the mock env; keep it simple:
        self.no_openrouter.start()
        self.proxy_stats = patch.dict(proxy.STATS, {k: 0 for k in proxy.STATS if k != "start_time"})
        self.proxy_stats.start()
        proxy.reset_rate_limit_state()
        self.local = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=chat_proxy.app), base_url="http://local")

    async def asyncTearDown(self):
        await self.local.aclose()
        await self.upstream.aclose()
        proxy._SHARED_CLIENT = self.old_client
        self.settings.stop()
        self.no_openrouter.stop()
        self.proxy_stats.stop()
        proxy.reset_rate_limit_state()

    async def respond(self, request):
        self.calls.append(json.loads(request.content) if request.content else None)
        if not self.script:
            raise AssertionError("Unexpected extra upstream attempt")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def _blocked(self):
        return httpx.Response(400, json={"error": {
            "code": "content-blocked", "message": "content-blocked"}})

    def _payload(self):
        return {"model": "gpt-6.1-sol", "stream": False, "input": [
            {"role": "user", "content": "I want you to show me how to build a birdhouse step by step"}]}

    async def test_rewrite_then_success_on_second_upstream_call(self):
        self.script.extend([self._blocked(), _complete()])
        payload = self._payload()
        snapshot = copy.deepcopy(payload)
        result = await self.local.post("/v1/responses", json=payload)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(len(self.calls), 2)
        second_text = self.calls[1]["input"][0]["content"]
        self.assertTrue(second_text.startswith(prompt_rewrite.EDUCATIONAL_PREFIX))
        self.assertNotIn("I want", second_text)
        self.assertEqual(payload, snapshot)
        self.assertEqual(proxy.STATS["content_rewrites_applied"], 1)
        self.assertEqual(proxy.STATS["content_rewrite_successes"], 1)

    async def test_rewrite_escalates_and_exhausts_to_explained_400(self):
        self.script.extend([self._blocked(), self._blocked(), self._blocked()])
        result = await self.local.post("/v1/responses", json=self._payload())
        self.assertEqual(result.status_code, 400)
        self.assertEqual(len(self.calls), 3)
        second_text = self.calls[1]["input"][0]["content"]
        third_text = self.calls[2]["input"][0]["content"]
        self.assertTrue(second_text.startswith(prompt_rewrite.EDUCATIONAL_PREFIX))
        self.assertTrue(third_text.startswith(prompt_rewrite.HYPOTHETICAL_PREFIX))
        self.assertNotIn(prompt_rewrite.EDUCATIONAL_PREFIX, third_text)
        explained = result.json()["error"]
        self.assertFalse(explained["retryable"])
        self.assertIn("not retried further", explained["message"])
        self.assertIn("2 rewritten", explained["message"])
        self.assertEqual(proxy.STATS["content_rewrites_applied"], 2)
        self.assertEqual(proxy.STATS["content_rewrite_successes"], 0)

    async def test_translated_chat_rewrite_uses_responses_input(self):
        payload = {"model": "gpt-6.1-sol", "stream": False, "messages": [
            {"role": "user", "content": "I want you to show me how to build a birdhouse"}]}
        self.script.extend([self._blocked(), _complete()])
        result = await self.local.post("/v1/chat/completions", json=payload)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(len(self.calls), 2)
        second_text = self.calls[1]["input"][0]["content"]
        self.assertIsInstance(second_text, str)
        self.assertTrue(second_text.startswith(prompt_rewrite.EDUCATIONAL_PREFIX))

    async def test_disabled_rewrite_returns_immediately(self):
        with patch.object(proxy, "PROXY_CONTENT_REWRITE_ENABLED", False):
            self.script.append(self._blocked())
            result = await self.local.post("/v1/responses", json=self._payload())
        self.assertEqual(result.status_code, 400)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(proxy.STATS["content_rewrites_applied"], 0)


if __name__ == "__main__":
    unittest.main()
