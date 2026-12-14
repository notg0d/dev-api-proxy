from datetime import datetime, timezone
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

    def test_standard_api_prices_and_inclusive_boundaries(self):
        for provider, model, tokens, rates in (
            ("primary", "chat-latest", 100, (5, 30, 0.5, 5)),
            ("primary", "gpt-4.1-nano", 100, (0.1, 0.4, 0.025, 0.1)),
            ("primary", "gpt-5-search-api", 100, (1.25, 10, 0.125, 1.25)),
            ("primary", "gpt-5.5-cyber-preview", 272000, (12.5, 75, 1.25, 12.5)),
            ("primary", "o3-mini", 100, (1.1, 4.4, 0.55, 1.1)),
            ("primary", "o4-mini", 100, (1.1, 4.4, 0.275, 1.1)),
            ("xingchi", "gpt-6.3-astra", 272000, (8, 40, 0.4, 10)),
            ("xingchi", "gpt-6.3-astra", 272001, (16, 60, 0.8, 20)),
            ("primary", "gpt-6.3-astra-healthcare", 272000, (8, 40, 0.4, 10)),
            ("primary", "gpt-6.3-astra-healthcare", 272001, (16, 60, 0.8, 20)),
            ("primary", "gpt-6.1-terra-healthcare", 272000, (1, 5, 0.05, 1.25)),
            ("primary", "gpt-6-luna-healthcare", 272001, (0.2, 0.75, 0.02, 0.25)),
            ("primary", "gpt-6.2-astra-law", 272000, (8, 40, 0.4, 10)),
            ("primary", "gpt-6-astra-law", 272001, (20, 75, 2, 20)),
            ("primary", "gpt-6-rosalind", 272001, (20, 75, 2, 25)),
            ("primary", "gpt-rosalind-research", 272000, (5, 25, 0.5, 5)),
            ("primary", "gpt-rosalind-discovery", 272000, (5, 25, 0.5, 5)),
            ("primary", "gpt-6.2-sol", 272000, (2, 10, 0.1, 2.5)),
            ("freegg", "gpt-6.1-sol", 272001, (4, 15, 0.2, 5)),
            ("xingchi", "gpt-6", 100, (10, 50, 1, 12.5)),
            ("exosai", "ergo-1.0", 100, (1, 3, 0.03, 1.25)),
            ("primary", "global.amazon.ergo-1.0", 100, (1, 3, 0.03, 1.25)),
            ("primary", "us.amazon.ergo-1.0", 100, (1.1, 3.3, 0.033, 1.375)),
            ("exosai", "gpt-6.2-sol:free", 100, (2, 10, 0.1, 2.5)),
            ("exosai", "grok-4.7:free", 199999, (2, 6, 0.5, 2)),
            ("exosai", "grok-4.6:free", 200000, (4, 12, 1, 4)),
            ("exosai", "grok-4.5:free", 200000, (4, 12, 0.6, 4)),
            ("exosai", "grok-build-latest:free", 199999, (2, 6, 0.3, 2)),
            ("exosai", "grok-4.7-latest", 200000, (4, 12, 1, 4)),
            ("xingchi-anthropic", "claude-opus-5-5-medium", 100, (4, 20, 0.2, 5)),
            ("xingchi-anthropic", "claude-sonnet-4-5-thinking", 100, (3, 15, 0.3, 3.75)),
            ("xingchi-anthropic", "gemini-3.1-pro-high", 200001, (4, 18, 0.4, 4)),
            ("exosai", "z-ai/glm-5.3", 100, (1.4, 4.4, 0.26, 1.4)),
            ("exosai", "moonshotai/kimi-k3.1-pro", 100, (2, 10, 0.2, 2)),
            ("exosai", "kimi-k3.1-pro-highspeed:free", 100, (4, 20, 0.2, 4)),
            ("exosai", "kimi-k2.7-code-highspeed", 100, (1.9, 8, 0.38, 1.9)),
            ("exosai", "mistralai/mistral-large-4-0", 100, (0.7, 2.1, 0.07, 0.7)),
            ("exosai", "minimax/minimax-m3", 512001, (0.6, 2.4, 0.12, 0.6)),
            ("exosai", "thinkingmachines/inkling-2-small", 100, (0.3, 1, 0.03, 0.3)),
            ("exosai", "thinkingmachines/inkling-2-mini", 100, (0.15, 0.5, 0.015, 0.15)),
            ("exosai", "qwen/qwen3.8-27b", 100, (0.5, 3, 0.1, 0.625)),
        ):
            with self.subTest(model=model, tokens=tokens):
                price, source = model_price(provider, model, tokens)
                self.assertEqual(source, "list price")
                self.assertEqual((price.input, price.output, price.cache_read, price.cache_write),
                                 tuple(Decimal(str(r)) for r in rates))

    def test_list_prices_do_not_guess_unrelated_variants_or_shadow_custom_rates(self):
        for provider, model in (("freegg", "gpt-6"), ("exosai", "ergo-1.0-custom"), ("exosai", "other/glm-5.3"),
                                ("exosai", "qwen/qwen3.8-27b-variant"), ("xingchi", "gpt-5.3-codex-spark"),
                                ("exosai", "grok-4.7-changed:free"), ("primary", "gpt-6.2-sol:free")):
            self.assertEqual(model_price(provider, model, 1), (None, "price unavailable"))
        os.environ["PROXY_MODEL_PRICING"] = '{"exosai/grok-4.7:free":{"input":0,"output":0}}'
        self.assertEqual(SessionUsage(input_tokens=100, output_tokens=10).estimate("exosai", "grok-4.7:free"),
                         (Decimal(0), "usage; configured"))

    def test_codex_cards_and_models_without_a_long_context_rate(self):
        for model, base in (("gpt-5-codex", "gpt-5"), ("gpt-5.1-codex", "gpt-5.1"),
                            ("gpt-5.1-codex-max", "gpt-5.1"), ("gpt-5.1-codex-mini", "gpt-5-mini"),
                            ("gpt-5.2-codex", "gpt-5.2")):
            self.assertEqual(model_price("xingchi", model, 100), model_price("primary", base, 100))
        for model in ("gpt-5.5-cyber-preview", "gpt-5.6-cyber", "gpt-rosalind-research", "gpt-rosalind-discovery"):
            self.assertEqual(model_price("primary", model, 272001), (None, "price unavailable"))

    def test_training_only_sampling_rates_do_not_price_production_traffic(self):
        usage = SessionUsage(input_tokens=100, output_tokens=10)
        for model in ("thinkingmachines/Inkling", "thinkingmachines/Inkling-Small", "thinkingmachines/inkling-small:free"):
            self.assertEqual(usage.estimate("exosai", model), (None, "price unavailable"))

    def test_no_cached_input_rate_for_openai_pro_models(self):
        for model in ("gpt-5-pro", "gpt-5.2-pro", "gpt-5.4-pro", "gpt-5.5-pro", "o3-pro"):
            with self.subTest(model=model):
                usage = SessionUsage(input_tokens=1000, output_tokens=10)
                self.assertEqual(usage.estimate("primary", model)[1], "usage; list price")
                usage.cached_tokens = 100
                self.assertEqual(usage.estimate("primary", model), (None, "price unavailable"))

    def test_gpt_image_usage_prices_text_and_image_input_separately(self):
        report = {"input_tokens": 1000, "output_tokens": 2000,
                  "input_tokens_details": {"text_tokens": 200, "image_tokens": 800}}
        for model in ("gpt-image-2", "gpt-image-2.5-sunburst", "gpt-image-2.5-flare",
                      "gpt-image-2.6-sunburst", "gpt-image-2.6-flare"):
            with self.subTest(model=model):
                usage = SessionUsage()
                usage.observe({"usage": report}, "image_edit.completed")
                self.assertEqual(usage.estimate("xingchi", model), (Decimal("0.0674"), "usage; list price"))
                usage.next_attempt("xingchi", model)
                self.assertIsNone(usage.image_input_tokens)
                self.assertIsNone(usage.image_output_tokens)
                usage.observe({"usage": {**report, "output_tokens_details": {"text_tokens": 0, "image_tokens": 2000}}})
                self.assertEqual(usage.estimate("xingchi", model)[0], Decimal("0.1348"))

    def test_image_estimates_require_a_supported_usage_breakdown_unless_overridden(self):
        model = "gpt-image-2.6-flare"
        base = {"input_tokens": 100, "output_tokens": 1000}
        report = {**base, "input_tokens_details": {"text_tokens": 100, "image_tokens": 0}}
        for invalid in ({}, base, {**base, "input_tokens_details": {"text_tokens": 99, "image_tokens": True}},
                        {**base, "input_tokens_details": {"text_tokens": 100, "image_tokens": 1}},
                        {**report, "output_tokens_details": {"text_tokens": 1, "image_tokens": 999}},
                        {**report, "output_tokens_details": {"text_tokens": 0, "image_tokens": 1}},
                        {**base, "input_tokens_details": {"text_tokens": 100, "image_tokens": 0, "cached_tokens": 10}}):
            usage = SessionUsage()
            usage.observe({"usage": invalid})
            self.assertEqual(usage.estimate("xingchi", model), (None, "price unavailable"))
        usage = SessionUsage()
        usage.observe({"usage": report})
        for retired in ("gpt-image-1", "gpt-image-1.5"):
            self.assertEqual(usage.estimate("xingchi", retired), (None, "price unavailable"))
        os.environ["PROXY_MODEL_PRICING"] = '{"xingchi/*":{"input":1,"output":2}}'
        self.assertEqual(usage.estimate("xingchi", model), (Decimal("0.0021"), "usage; configured"))

    def test_gemini_image_output_excludes_text_and_thoughts(self):
        report = {"promptTokenCount": 1000, "candidatesTokenCount": 1020, "thoughtsTokenCount": 80,
                  "candidatesTokensDetails": [{"modality": "TEXT", "tokenCount": 20},
                                              {"modality": "IMAGE", "tokenCount": 1000}]}
        usage = SessionUsage()
        for _ in range(2):
            usage.observe({"usageMetadata": report})
        usage.observe({"usageMetadata": {"candidatesTokenCount": 1020}})
        for model, expected in (("gemini-2.5-flash-image", "0.03055"), ("gemini-3-pro-image", "0.1232"),
                                ("gemini-3.1-flash-image", "0.0608"), ("gemini-3.1-flash-lite-image", "0.0304")):
            self.assertEqual(usage.estimate("xingchi-anthropic", model), (Decimal(expected), "usage; list price"))
        usage.observe({"usageMetadata": {"candidatesTokenCount": 1100}})
        self.assertEqual(usage.estimate("freegg", "gemini-3-pro-image"), (None, "price unavailable"))
        for details in (None, [None], [{"modality": "IMAGE", "tokenCount": 1099}],
                        [{"modality": "IMAGE", "tokenCount": -1}], [{"modality": "AUDIO", "tokenCount": 1100}]):
            usage.observe({"usageMetadata": {"candidatesTokensDetails": details}})
            self.assertEqual(usage.estimate("freegg", "gemini-3-pro-image"), (None, "price unavailable"))

    def test_ergo_standard_cache_prices_apply_to_free_chat(self):
        usage = SessionUsage()
        usage.observe({"usage": {"prompt_tokens": 1000, "completion_tokens": 100,
                                  "prompt_tokens_details": {"cached_tokens": 400, "cache_write_tokens": 200}}})
        self.assertEqual(usage.estimate("exosai", "ergo-1.0"), (Decimal("0.000962"), "usage; list price"))

    def test_qwen_explicit_and_implicit_cache_reads_and_creation(self):
        model = "qwen/qwen3.8-27b"
        usage = SessionUsage()
        usage.observe({"usage": {"prompt_tokens": 1000, "completion_tokens": 100,
                                  "prompt_tokens_details": {"cached_tokens": 400}}})
        self.assertEqual(usage.estimate("exosai", model)[0], Decimal("0.00064"))
        usage.request({"messages": [{"content": [{"type": "text", "cache_control": {"type": "ephemeral"}}]}]})
        self.assertEqual(usage.estimate("exosai", model)[0], Decimal("0.00062"))
        for _ in range(2):
            usage.observe({"usage": {"prompt_tokens_details": {"cache_creation_input_tokens": 200}}})
        self.assertEqual(usage.estimate("exosai", model)[0], Decimal("0.000645"))
        os.environ["PROXY_MODEL_PRICING"] = '{"exosai/*":{"input":1,"output":2,"cache_read":0.25}}'
        self.assertEqual(usage.estimate("exosai", model), (Decimal("0.0009"), "usage; configured"))

    def test_unpublished_cache_price_only_blocks_affected_requests_including_retries(self):
        model = "qwen/qwen3.8-2.4t-a95b"
        usage = SessionUsage(input_tokens=1000, output_tokens=100, cache_write_tokens=200)
        self.assertEqual(usage.estimate("exosai", model), (Decimal("0.0027"), "usage; list price"))
        usage.cached_tokens = 400
        self.assertEqual(usage.estimate("exosai", model), (None, "price unavailable"))
        usage.next_attempt("exosai", model)
        usage.observe({"usage": {"prompt_tokens": 1000, "completion_tokens": 100}})
        self.assertEqual(usage.estimate("exosai", model), (None, "price unavailable"))

    def test_mixed_cache_write_lifetimes_and_cumulative_reports(self):
        usage = SessionUsage()
        for _ in range(2):
            usage.observe({"usage": {"input_tokens": 12000, "output_tokens": 100, "input_tokens_details": {
                "cached_tokens": 4000, "cache_write_tokens": 7000,
                "cache_write_tokens_details": {"ttl_30m_tokens": 5000, "ttl_12h_tokens": 2000},
            }}})
        # Ordinary 8 + reads 1.60 + writes 50 + 40 + output 4, in thousandths of a dollar.
        self.assertEqual(usage.estimate("xingchi", "gpt-6.3-astra")[0], Decimal("0.1036"))
        usage.next_attempt("xingchi", "gpt-6.3-astra")
        self.assertEqual(usage.long_write_tokens, 0)
        usage = SessionUsage()
        usage.observe({"type": "message", "usage": {"input_tokens": 100, "cache_creation_input_tokens": 1000,
                       "cache_creation": {"ephemeral_1h_input_tokens": 600, "ephemeral_5m_input_tokens": 400}}})
        usage.observe({"usage": {"output_tokens": 100}}, "message_delta")
        self.assertEqual(usage.estimate("xingchi", "claude-opus-5-5")[0], Decimal("0.0092"))
        os.environ["PROXY_MODEL_PRICING"] = '{"claude-opus-5-5":{"input":1,"output":2,"cache_write":3}}'
        self.assertEqual(usage.estimate("xingchi", "claude-opus-5-5")[0], Decimal("0.0033"))

    def test_lifetime_only_usage_is_cumulative_and_does_not_duplicate_writes(self):
        usage = SessionUsage()
        for _ in range(2):
            usage.observe({"usage": {"input_tokens": 12000, "output_tokens": 100, "input_tokens_details": {
                "cached_tokens": 4000, "cache_write_tokens_details": {"ttl_30m_tokens": 5000, "ttl_12h_tokens": 2000},
            }}})
        usage.observe({"usage": {"input_tokens_details": {"cache_write_tokens": 7000}}})
        self.assertEqual((usage.cache_write_tokens, usage.long_write_tokens), (7000, 2000))
        self.assertEqual(usage.estimate("primary", "gpt-6.3-astra-healthcare")[0], Decimal("0.1036"))

        usage = SessionUsage()
        usage.observe({"message": {"usage": {"input_tokens": 100, "cache_read_input_tokens": 500}}}, "message_start")
        for key, count in (("ephemeral_5m_input_tokens", 400), ("ephemeral_1h_input_tokens", 600),
                           ("ephemeral_1h_input_tokens", 600)):
            usage.observe({"usage": {"cache_creation": {key: count}}}, "message_delta")
        usage.observe({"usage": {"output_tokens": 100}}, "message_delta")
        self.assertEqual((usage.input_tokens, usage.cache_write_tokens, usage.long_write_tokens), (1600, 1000, 600))
        self.assertEqual(usage.estimate("xingchi-anthropic", "claude-opus-5-5")[0], Decimal("0.0093"))

    def test_aggregate_writes_use_supported_request_lifetime_and_keep_it_on_retry(self):
        for field, output, details in (("prompt_tokens", "completion_tokens", "prompt_tokens_details"),
                                       ("input_tokens", "output_tokens", "input_tokens_details")):
            for ttl, expected in (("5m", "0.004"), ("1h", "0.008"), ("12h", "0.004"), (None, "0.004")):
                with self.subTest(field=field, ttl=ttl):
                    usage = SessionUsage()
                    usage.request({"prompt_cache_options": {"ttl": ttl}})
                    report = {"usage": {field: 1000, output: 0, details: {"cache_write_tokens": 1000}}}
                    usage.observe(report)
                    usage.observe(report)
                    model = "moonshotai/kimi-k3.1-pro-highspeed"
                    self.assertEqual(usage.estimate("exosai", model)[0], Decimal(expected))
                    usage.next_attempt("exosai", model)
                    usage.observe(report)
                    self.assertEqual(usage.estimate("exosai", model), (2 * Decimal(expected), "usage; list price"))

    def test_reported_lifetimes_override_request_and_configured_rates_remain_flat(self):
        usage = SessionUsage()
        usage.request({"prompt_cache_options": {"ttl": "12h"}})
        usage.observe({"usage": {"input_tokens": 1000, "output_tokens": 0,
                                  "input_tokens_details": {"cache_write_tokens": 1000}}})
        self.assertEqual(usage.estimate("primary", "gpt-6.3-astra")[0], Decimal("0.020"))
        usage.observe({"usage": {"input_tokens_details": {"cache_write_tokens_details": {"ttl_30m_tokens": 1000}}}})
        self.assertEqual(usage.estimate("primary", "gpt-6.3-astra")[0], Decimal("0.010"))

        usage = SessionUsage()
        usage.request({"cache_control": {"type": "ephemeral", "ttl": "1h"}})
        usage.observe({"type": "message", "usage": {"input_tokens": 0, "cache_creation_input_tokens": 1000,
                                                   "output_tokens": 0}})
        self.assertEqual(usage.estimate("exosai", "kimi-k3.1-pro")[0], Decimal("0.004"))
        usage.observe({"usage": {"cache_creation": {"ephemeral_1h_input_tokens": 0}}}, "message_delta")
        self.assertEqual(usage.estimate("exosai", "kimi-k3.1-pro")[0], Decimal("0.002"))
        usage.next_attempt("exosai", "kimi-k3.1-pro")
        usage.observe({"type": "message", "usage": {"input_tokens": 0, "cache_creation_input_tokens": 1000,
                                                   "output_tokens": 0}})
        self.assertEqual(usage.estimate("exosai", "kimi-k3.1-pro")[0], Decimal("0.006"))
        os.environ["PROXY_MODEL_PRICING"] = '{"exosai/*":{"input":1,"output":2,"cache_write":3}}'
        self.assertEqual(usage.estimate("exosai", "kimi-k3.1-pro"), (Decimal("0.005"), "usage; configured"))

    def test_claude_cache_breakpoints_and_mixed_aggregate_writes(self):
        model = "claude-opus-5-5-high"
        long = {"type": "ephemeral", "ttl": "1h"}
        short = {"type": "ephemeral"}
        write = {"type": "message", "usage": {"input_tokens": 0, "cache_creation_input_tokens": 1000,
                                               "output_tokens": 0}}
        usage = SessionUsage()
        for payload in ({"system": [{"type": "text", "cache_control": long}]},
                        {"tools": [{"cache_control": long, "input_schema": {"cache_control": short}}]},
                        {"messages": [{"role": "user", "content": [{"type": "text", "cache_control": long}]}]}):
            usage.request(payload)
            usage.observe(write)
            self.assertEqual(usage.estimate("xingchi-anthropic", model)[0], Decimal("0.008"))
            self.assertEqual(usage.estimate("exosai", "kimi-k3.1-pro")[0], Decimal("0.002"))
        usage.request({"cache_control": short, "system": [{"cache_control": long}]})
        self.assertEqual(usage.estimate("xingchi-anthropic", model), (None, "price unavailable"))
        usage.observe({"usage": {"cache_creation": {"ephemeral_5m_input_tokens": 600,
                                                     "ephemeral_1h_input_tokens": 400}}}, "message_delta")
        self.assertEqual(usage.estimate("xingchi-anthropic", model)[0], Decimal("0.0062"))
        usage.next_attempt("xingchi-anthropic", model)
        usage.observe(write)
        self.assertEqual(usage.estimate("xingchi-anthropic", model), (None, "price unavailable"))
        os.environ["PROXY_MODEL_PRICING"] = '{"xingchi-anthropic/*":{"input":1,"output":2,"cache_write":3}}'
        self.assertEqual(usage.estimate("xingchi-anthropic", model)[0], Decimal("0.0092"))

    def test_deepseek_clock_cache_and_holidays(self):
        for day, hour, peak in ((13, 1, False), (14, 1, True), (14, 4, False), (14, 6, True), (14, 10, False)):
            usage = SessionUsage(priced_at=datetime(2026, 12, day, hour, tzinfo=timezone.utc))
            usage.observe({"usage": {"prompt_tokens": 1000, "completion_tokens": 100, "prompt_cache_hit_tokens": 800}})
            expected = Decimal("0.0000924") * (2 if peak else 1)
            self.assertEqual(usage.estimate("exosai", "deepseek-v4.1-flash:free")[0], expected)
        price, _ = model_price("exosai", "deepseek/deepseek-v4-pro", 5, at=datetime(2027, 1, 1, 3, tzinfo=timezone.utc))
        self.assertEqual(price.input, Decimal("0.66"))

    def test_announced_gemini_effective_dates(self):
        def price(name, year, month, day):
            return model_price("xingchi-anthropic", name, 1, at=datetime(year, month, day, tzinfo=timezone.utc))[0]
        self.assertEqual(price("gemini-3.8-flash-low", 2026, 12, 31).input, Decimal("0.75"))
        self.assertEqual(price("gemini-3.8-flash-low", 2027, 1, 1).input, Decimal("1.5"))
        self.assertEqual(price("models/gemini-4-carbon", 2027, 1, 11).cache_write, 4)
        self.assertEqual(price("models/gemini-4-carbon", 2027, 1, 12).cache_write, 5)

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
