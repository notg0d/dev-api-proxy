from decimal import Decimal
import json
import os
import unittest
from unittest.mock import patch

from model_pricing import model_price
from session_cost import SessionUsage


class SessionCostTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {"PROXY_MODEL_PRICING": ""})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_reference_price_and_context_tier_change_the_calculated_cost(self):
        for tokens, expected in ((272000, "0.695"), (272001, "1.382505")):
            with self.subTest(tokens=tokens):
                usage = SessionUsage(input_tokens=tokens, output_tokens=1000)
                cost, basis = usage.estimate("primary", "gpt-5.4")
                self.assertEqual(cost, Decimal(expected))
                self.assertEqual(basis, "usage; list price")

    def test_provider_override_wins_and_zero_prices_are_valid(self):
        os.environ["PROXY_MODEL_PRICING"] = json.dumps({
            "gpt-5": {"input": 7, "output": 11},
            "xingchi/gpt-5": {"input": 0, "output": 0},
        })
        usage = SessionUsage(input_tokens=1_000_000, output_tokens=100_000)
        self.assertEqual(usage.estimate("xingchi", "gpt-5"), (Decimal(0), "usage; configured"))
        self.assertEqual(usage.estimate("freegg", "gpt-5"), (Decimal("8.1"), "usage; configured"))

    def test_agentrouter_model_tiers_are_distinct_and_do_not_leak_to_freegg(self):
        os.environ["PROXY_MODEL_PRICING"] = json.dumps({
            "primary/gpt-6.2-astra": {"input": 8, "output": 40},
            "primary/gpt-6.2-sol": {"input": 4, "output": 20},
            "freegg/*": {"input": 1, "output": 1},
        })
        usage = SessionUsage(input_tokens=1_000_000, output_tokens=100_000)
        self.assertEqual(usage.estimate("primary", "gpt-6.2-astra"), (Decimal("12"), "usage; configured"))
        self.assertEqual(usage.estimate("primary", "gpt-6.2-sol"), (Decimal("6"), "usage; configured"))
        for model in ("gpt-6.2-astra", "gpt-6.2-sol"):
            self.assertEqual(usage.estimate("freegg", model), (Decimal("1.1"), "usage; configured"))

    def test_xingchi_inferred_rates_reconcile_with_rounded_single_model_usage(self):
        os.environ["PROXY_MODEL_PRICING"] = json.dumps({
            "xingchi/gpt-6.1-sol": {"input": 2, "output": 10, "cache_read": 0.1, "inferred": True},
        })
        usage = SessionUsage(input_tokens=73_250_000 + 47_610_000, output_tokens=646_590, cached_tokens=47_610_000)
        cost, basis = usage.estimate("xingchi", "gpt-6.1-sol")
        self.assertEqual(cost, Decimal("157.7269"))
        self.assertEqual(basis, "usage; inferred price")
        difference = abs(cost - Decimal("157.7308"))
        self.assertEqual(difference, Decimal("0.0039"))
        rounding_bound = (Decimal("0.005") * 2 + Decimal("0.005") * Decimal("0.1")
                          + Decimal("0.000005") * 10)
        self.assertLessEqual(difference, rounding_bound)

    def test_invalid_config_is_explicit_and_never_replaces_it_with_list_prices(self):
        for config in ('{', '[]', '{"gpt-5":{"input":-1,"output":1}}',
                       '{"gpt-5":{"input":true,"output":1}}',
                       '{"gpt-5":{"input":"NaN","output":1}}',
                       '{"gpt-5":{"input":2,"output":10,"inferred":"true"}}'):
            with self.subTest(config=config):
                os.environ["PROXY_MODEL_PRICING"] = config
                self.assertEqual(model_price("primary", "gpt-5", 1), (None, "invalid pricing config"))

    def test_provider_wide_rate_covers_unknown_models_and_cached_input(self):
        os.environ["PROXY_MODEL_PRICING"] = json.dumps({"freegg/*": {"input": 1, "output": 1}})
        usage = SessionUsage(input_tokens=1_000_000, output_tokens=100_000, cached_tokens=400_000)
        for model in ("gpt-5", "provider-custom-model"):
            with self.subTest(model=model):
                self.assertEqual(usage.estimate("freegg", model), (Decimal("1.1"), "usage; configured"))
        self.assertEqual(usage.estimate("xingchi", "provider-custom-model"), (None, "price unavailable"))

    def test_exact_model_overrides_provider_rate_and_provider_rate_overrides_generic_model(self):
        os.environ["PROXY_MODEL_PRICING"] = json.dumps({
            "freegg/*": {"input": 1, "output": 1},
            "gpt-5": {"input": 8, "output": 40},
            "freegg/gpt-5-mini": {"input": 4, "output": 20},
        })
        usage = SessionUsage(input_tokens=1_000_000, output_tokens=100_000)
        self.assertEqual(usage.estimate("freegg", "gpt-5"), (Decimal("1.1"), "usage; configured"))
        self.assertEqual(usage.estimate("freegg", "gpt-5-mini"), (Decimal("6"), "usage; configured"))
        self.assertEqual(usage.estimate("primary", "gpt-5"), (Decimal("12"), "usage; configured"))

    def test_unknown_model_is_unavailable_and_cache_usage_is_not_double_counted(self):
        usage = SessionUsage()
        self.assertEqual(usage.estimate("primary", "unknown"), (None, "price unavailable"))
        usage.observe({"response": {"usage": {"input_tokens": 1000, "output_tokens": 100,
                                              "input_tokens_details": {"cached_tokens": 400},
                                              "output_tokens_details": {"reasoning_tokens": 50}}}})
        self.assertEqual(usage.estimate("primary", "gpt-5"), (Decimal("0.0018"), "usage; list price"))

    def test_rough_text_estimate_is_replaced_by_cumulative_chat_usage(self):
        usage = SessionUsage()
        usage.request({"messages": [{"role": "user", "content": "abcd" * 100}],
                       "input": [{"type": "input_image", "image_url": "data:image/png;base64," + "A" * 8000}]})
        usage.observe({"choices": [{"delta": {"content": "abcd" * 20}}]})
        self.assertEqual(usage.estimate("primary", "gpt-5"), (Decimal("0.000325"), "rough; list price"))
        for _ in range(2):
            usage.observe({"usage": {"prompt_tokens": 50, "completion_tokens": 10,
                                     "prompt_tokens_details": {"cached_tokens": 10}}})
        self.assertEqual(usage.estimate("primary", "gpt-5"), (Decimal("0.00015125"), "usage; list price"))

    def test_reported_usage_in_same_text_chunk_takes_precedence_over_character_estimate(self):
        usage = SessionUsage()
        usage.observe({"choices": [{"delta": {"content": "abcd" * 100}}],
                       "usage": {"prompt_tokens": 50, "completion_tokens": 10}})
        self.assertEqual(usage.estimate("primary", "gpt-5"), (Decimal("0.0001625"), "usage; list price"))

    def test_anthropic_cumulative_updates_keep_cache_counts_and_replace_output(self):
        usage = SessionUsage()
        usage.observe({"message": {"type": "message", "usage": {"input_tokens": 100,
            "cache_read_input_tokens": 400, "cache_creation_input_tokens": 200, "output_tokens": 1}}}, "message_start")
        for output in (50, 100, 100):
            usage.observe({"usage": {"output_tokens": output}}, "message_delta")
        self.assertEqual(usage.estimate("xingchi", "claude-sonnet-4-6"),
                         (Decimal("0.00267"), "usage; list price"))

    def test_gemini_output_includes_thoughts_and_cached_input_is_discounted(self):
        usage = SessionUsage()
        for _ in range(2):
            usage.observe({"usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 100,
                                            "thoughtsTokenCount": 20, "cachedContentTokenCount": 400}})
        self.assertEqual(usage.estimate("freegg", "gemini-2.5-flash"),
                         (Decimal("0.000492"), "usage; list price"))

    def test_retry_keeps_observed_attempt_cost_and_resets_cumulative_counts(self):
        usage = SessionUsage(input_tokens=1000, output_tokens=100)
        usage.next_attempt("primary", "gpt-5")
        usage.observe({"usage": {"input_tokens": 500, "output_tokens": 50}})
        self.assertEqual(usage.estimate("primary", "gpt-5"), (Decimal("0.003375"), "usage; list price"))

    def test_invalid_usage_does_not_crash_or_replace_valid_counts(self):
        usage = SessionUsage(input_tokens=100, output_tokens=10)
        usage.observe({"usage": {"input_tokens": True, "output_tokens": -5}})
        self.assertEqual(usage.estimate("primary", "gpt-5"), (Decimal("0.000225"), "usage; list price"))
