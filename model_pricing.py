"""Standard USD per million tokens. Sources and effective dates in docs/windows-service.md."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import json
import os


@dataclass(frozen=True, slots=True)
class ModelPrice:
    input: Decimal
    output: Decimal | None
    cache_read: Decimal | None
    cache_write: Decimal
    inferred: bool = False
    long_write: Decimal | None = None
    long_write_ttl: str = ""
    image_input: Decimal | None = None
    image_output: Decimal | None = None


# Standard input, output, cached input and short cache write. Further rows start
# with the largest prompt size billed at the previous rate (inclusive).
_REFERENCE = {
    "amazon.ergo-1.0": ((1, 3, 0.03, 1.25),),  # Global cross-region inference
    "chat-latest": ((5, 30, 0.5, 5),),
    "claude-fable-5": ((10, 50, 1, 12.5),),
    "claude-fable-5-1": ((10, 50, 0.25, 12.5),),
    "claude-fable-5-2": ((8, 40, 0.2, 10),),
    "claude-mythos-5": ((10, 50, 1, 12.5),),
    "claude-mythos-5-1": ((10, 50, 0.25, 12.5),),
    "claude-mythos-5-2": ((8, 40, 0.2, 10),),
    "claude-haiku-4-5": ((1, 5, 0.1, 1.25),),
    "claude-haiku-4-5-20251001": ((1, 5, 0.1, 1.25),),
    "claude-haiku-5-5": ((0.1, 0.5, 0.01, 0.125), (100000, 0.5, 2.5, 0.05, 0.625),),
    "claude-opus-4-5": ((5, 25, 0.5, 6.25),),
    "claude-opus-4-5-20251101": ((5, 25, 0.5, 6.25),),
    "claude-opus-4-6": ((5, 25, 0.5, 6.25),),
    "claude-opus-4-7": ((5, 25, 0.5, 6.25),),
    "claude-opus-4-8": ((5, 25, 0.5, 6.25),),
    "claude-opus-5": ((5, 25, 0.5, 6.25),),
    "claude-opus-5-5": ((4, 20, 0.2, 5),),
    "claude-sonnet-4-5": ((3, 15, 0.3, 3.75),),
    "claude-sonnet-4-6": ((3, 15, 0.3, 3.75),),
    "claude-sonnet-5": ((2, 10, 0.2, 2.5),),
    "claude-sonnet-5-5": ((2, 10, 0.1, 2.5),),
    "deep-research-max-preview-04-2026": ((2, 12, 0.2, 2), (200000, 4, 18, 0.4, 4),),
    "deep-research-preview-04-2026": ((2, 12, 0.2, 2), (200000, 4, 18, 0.4, 4),),
    "deepseek-flash": ((0.15, 0.6, 0.003, 0.15),),
    "deepseek-v4-pro": ((0.66, 1.98, 0.022, 0.66),),
    "gemini-2.5-flash": ((0.3, 2.5, 0.03, 0.3),),
    "gemini-2.5-flash-image": ((0.3, 2.5, None, 0.3),),
    "gemini-2.5-flash-lite": ((0.1, 0.4, 0.01, 0.1),),
    "gemini-2.5-flash-preview-tts": ((0.5, 10, 0.5, 0.5),),
    "gemini-2.5-pro-preview-tts": ((1, 20, 1, 1),),
    "gemini-3-flash-preview": ((0.5, 3, 0.05, 0.5),),
    "gemini-3-pro-image": ((2, 12, None, 2),),
    "gemini-3.1-flash-image": ((0.5, 3, None, 0.5),),
    "gemini-3.1-flash-lite": ((0.25, 1.5, 0.025, 0.25),),
    "gemini-3.1-flash-lite-image": ((0.25, 1.5, None, 0.25),),
    "gemini-3.1-flash-live-preview": ((0.75, 4.5, 0.75, 0.75),),
    "gemini-3.1-flash-tts-preview": ((1, 20, 1, 1),),
    "gemini-3.1-pro-preview": ((2, 12, 0.2, 2), (200000, 4, 18, 0.4, 4),),
    "gemini-3.1-pro-preview-customtools": ((2, 12, 0.2, 2), (200000, 4, 18, 0.4, 4),),
    "gemini-3.5-flash-lite": ((0.3, 2.5, 0.03, 0.3),),
    "gemini-3.5-live-translate-preview": ((3.5, 21, 3.5, 3.5),),
    "gemini-3.6-flash": ((0.75, 3.75, 0.075, 0.75),),
    "gemini-3.8-flash": ((0.75, 3.75, 0.075, 0.75),),
    "gemini-4-argon": ((4, 20, 0.2, 4),),
    "gemini-4-carbon": ((4, 20, 0.2, 4),),
    "gemini-4-hydrogen": ((1.5, 7.5, 0.075, 1.5),),
    "gemini-4-neon": ((3, 15, 0.15, 3),),
    "gemini-embedding-001": ((0.15, 0, 0.15, 0.15),),
    "gemini-embedding-2": ((0.2, 0, 0.2, 0.2),),
    "gemini-flash-lite-latest": ((0.3, 2.5, 0.03, 0.3),),
    "gemini-pro-latest": ((2, 12, 0.2, 2), (200000, 4, 18, 0.4, 4),),
    "gemma-4-26b-a4b-it": ((0, 0, 0, 0),),
    "gemma-4-31b-it": ((0, 0, 0, 0),),
    "glm-5": ((1, 3.2, 0.2, 1),),
    "glm-5.1": ((1.4, 4.4, 0.26, 1.4),),
    "glm-5.2": ((1.4, 4.4, 0.26, 1.4),),
    "glm-5.3": ((1.4, 4.4, 0.26, 1.4),),
    "glm-5.3-flash": ((0.15, 0.5, 0.03, 0.15),),
    "glm-5.3-flashx": ((0.37, 1.25, 0.075, 0.37),),
    "glm-5.4": ((1.4, 4.4, 0.26, 1.4),),
    "gpt-4.1": ((2, 8, 0.5, 2),),
    "gpt-4.1-mini": ((0.4, 1.6, 0.1, 0.4),),
    "gpt-4.1-nano": ((0.1, 0.4, 0.025, 0.1),),
    "gpt-4o": ((2.5, 10, 1.25, 2.5),),
    "gpt-4o-2024-08-06": ((2.5, 10, 1.25, 2.5),),
    "gpt-4o-2024-11-20": ((2.5, 10, 1.25, 2.5),),
    "gpt-4o-mini": ((0.15, 0.6, 0.075, 0.15),),
    "gpt-5": ((1.25, 10, 0.125, 1.25),),
    "gpt-5-mini": ((0.25, 2, 0.025, 0.25),),
    "gpt-5-nano": ((0.05, 0.4, 0.005, 0.05),),
    "gpt-5-pro": ((15, 120, None, 15),),
    "gpt-5-search-api": ((1.25, 10, 0.125, 1.25),),
    "gpt-5.1": ((1.25, 10, 0.125, 1.25),),
    "gpt-5.2": ((1.75, 14, 0.175, 1.75),),
    "gpt-5.2-pro": ((21, 168, None, 21),),
    "gpt-5.3-codex": ((1.75, 14, 0.175, 1.75),),
    "gpt-5.4": ((2.5, 15, 0.25, 2.5), (272000, 5, 22.5, 0.5, 5),),
    "gpt-5.4-mini": ((0.75, 4.5, 0.075, 0.75),),
    "gpt-5.4-nano": ((0.2, 1.25, 0.02, 0.2),),
    "gpt-5.4-pro": ((30, 180, None, 30), (272000, 60, 270, None, 60),),
    "gpt-5.5": ((5, 30, 0.5, 5), (272000, 10, 45, 1, 10),),
    "gpt-5.5-pro": ((30, 180, None, 30), (272000, 60, 270, None, 60),),
    "gpt-5.5-cyber-preview": ((12.5, 75, 1.25, 12.5),),
    "gpt-5.6-cyber": ((12.5, 75, 1.25, 15.625),),
    "gpt-5.6-luna": ((0.2, 1.2, 0.02, 0.25), (272000, 0.4, 1.8, 0.04, 0.5),),
    "gpt-5.6-sol": ((5, 30, 0.5, 6.25), (272000, 10, 45, 1, 12.5),),
    "gpt-5.6-terra": ((2, 12, 0.2, 2.5), (272000, 4, 18, 0.4, 5),),
    "gpt-6-astra": ((10, 50, 1, 12.5), (272000, 20, 75, 2, 25),),
    "gpt-6-astra-healthcare": ((10, 50, 1, 10), (272000, 20, 75, 2, 20),),
    "gpt-6-cyber": ((20, 100, 2, 25), (272000, 40, 150, 4, 50),),
    "gpt-6-luna": ((0.1, 0.5, 0.01, 0.125), (272000, 0.2, 0.75, 0.02, 0.25),),
    "gpt-6-sol": ((2, 10, 0.2, 2.5), (272000, 4, 15, 0.4, 5),),
    "gpt-6.1-sol": ((2, 10, 0.1, 2.5), (272000, 4, 15, 0.2, 5),),
    "gpt-6.1-sol-healthcare": ((2, 10, 0.1, 2), (272000, 4, 15, 0.2, 4),),
    "gpt-6.1-terra": ((1, 5, 0.05, 1.25), (272000, 2, 7.5, 0.1, 2.5),),
    "gpt-6.2-astra": ((8, 40, 0.4, 10), (272000, 16, 60, 0.8, 20),),
    "gpt-6.2-sol": ((2, 10, 0.1, 2.5), (272000, 4, 15, 0.2, 5),),
    "gpt-6.3-astra": ((8, 40, 0.4, 10), (272000, 16, 60, 0.8, 20),),
    # Direct Images usage reports text and image input, and image output.
    "gpt-image-2": ((5, None, None, 5),),
    "gpt-rosalind-discovery": ((5, 25, 0.5, 5),),
    "gpt-rosalind-research": ((5, 25, 0.5, 5),),
    # xAI starts the long rate at exactly 200,000 prompt tokens.
    "grok-4.5": ((2, 6, 0.3, 2), (199999, 4, 12, 0.6, 4),),
    "grok-4.6": ((2, 6, 0.5, 2), (199999, 4, 12, 1, 4),),
    "grok-4.7": ((2, 6, 0.5, 2), (199999, 4, 12, 1, 4),),
    "kimi-k2.6": ((0.95, 4, 0.16, 0.95),),
    "kimi-k2.7-code": ((0.95, 4, 0.19, 0.95),),
    "kimi-k2.7-code-highspeed": ((1.9, 8, 0.38, 1.9),),
    "kimi-k3": ((3, 15, 0.3, 3),),
    "kimi-k3.1-pro": ((2, 10, 0.2, 2),),
    "kimi-k3.1-pro-highspeed": ((4, 20, 0.2, 4),),
    "minimax-m3": ((0.3, 1.2, 0.06, 0.3), (512000, 0.6, 2.4, 0.12, 0.6),),
    "minimax-m3.1-flash": ((0.15, 0.6, 0.015, 0.15),),
    "minimax-m4": ((0.8, 3.1, 0.05, 0.8),),
    "mistral-large-4-0": ((0.7, 2.1, 0.07, 0.7),),
    "o3": ((2, 8, 0.5, 2),),
    "o3-mini": ((1.1, 4.4, 0.55, 1.1),),
    "o3-pro": ((20, 80, None, 20),),
    "o4-mini": ((1.1, 4.4, 0.275, 1.1),),
    # Model Studio International. Alibaba publishes no public hit rate for 2.4T.
    "qwen3.8-2.4t-a95b": ((2, 6, None, 2.5),),
    "qwen3.8-27b": ((0.5, 3, 0.1, 0.625),),
    "text-embedding-3-large": ((0.13, 0, 0.13, 0.13),),
    "text-embedding-3-small": ((0.02, 0, 0.02, 0.02),),
    "text-embedding-ada-002": ((0.1, 0, 0.1, 0.1),),
    # Only the Inkling 2 models have published Tinker production serving rates.
    "thinkingmachines/inkling-2-mini": ((0.15, 0.5, 0.015, 0.15),),
    "thinkingmachines/inkling-2-small": ((0.3, 1, 0.03, 0.3),),
    "us.amazon.ergo-1.0": ((1.1, 3.3, 0.033, 1.375),),
}


# Image input and output rates. Gemini charges the same for text and image input.
_IMAGE_RATES = {
    "gemini-2.5-flash-image": (Decimal("0.3"), Decimal(30)),
    "gemini-3-pro-image": (Decimal(2), Decimal(120)),
    "gemini-3.1-flash-image": (Decimal("0.5"), Decimal(60)),
    "gemini-3.1-flash-lite-image": (Decimal("0.25"), Decimal(30)),
    "gpt-image-2": (Decimal(8), Decimal(30)),
}


_ALIASES = {
    "deepseek-v4-flash": "deepseek-flash",
    "deepseek-v4-flash-vision-exp": "deepseek-flash",
    "deepseek-v4.1-flash": "deepseek-flash",
    "deepseek-v4.1-flash-1017": "deepseek-flash",
    "deepseek-v4-pro-0813": "deepseek-v4-pro",
    "ergo-1.0": "amazon.ergo-1.0",
    "gemini-2.5-pro": "gemini-3.8-flash",
    "gemini-3.5-flash": "gemini-3.6-flash",
    "gemini-3.7-flash": "gemini-3.8-flash",
    "gemini-flash-latest": "gemini-3.8-flash",
    "global.amazon.ergo-1.0": "amazon.ergo-1.0",
    # The published Codex model cards share these rates. Spark has no list rate.
    "gpt-5-codex": "gpt-5",
    "gpt-5.1-codex": "gpt-5.1",
    "gpt-5.1-codex-max": "gpt-5.1",
    "gpt-5.1-codex-mini": "gpt-5-mini",
    "gpt-5.2-codex": "gpt-5.2",
    "gpt-5.6": "gpt-5.6-sol",
    "gpt-daybreak-blue-latest": "gpt-5.6-sol",
    "gpt-daybreak-red-latest": "gpt-5.6-cyber",
    # Identical published rates, including both cache lifetimes and context tiers.
    "gpt-6-luna-healthcare": "gpt-6-luna",
    "gpt-6-astra-law": "gpt-6-astra-healthcare",
    "gpt-6-rosalind": "gpt-6-astra",
    "gpt-6.1-terra-healthcare": "gpt-6.1-terra",
    "gpt-6.2-astra-healthcare": "gpt-6.2-astra",
    "gpt-6.2-astra-law": "gpt-6.2-astra",
    "gpt-6.2-sol-healthcare": "gpt-6.2-sol",
    "gpt-6.3-astra-healthcare": "gpt-6.3-astra",
    "gpt-image-2.5-flare": "gpt-image-2",
    "gpt-image-2.5-sunburst": "gpt-image-2",
    "gpt-image-2.6-flare": "gpt-image-2",
    "gpt-image-2.6-sunburst": "gpt-image-2",
    "grok-4.5-latest": "grok-4.5",
    "grok-4.6-latest": "grok-4.6",
    "grok-4.7-latest": "grok-4.7",
    "grok-build-latest": "grok-4.5",
    "mistral-large-4": "mistral-large-4-0",
    "mistral-large-latest": "mistral-large-4-0",
}
_SHORT_CONTEXT_ONLY = {
    "gpt-5.5-cyber-preview", "gpt-5.6-cyber", "gpt-rosalind-discovery", "gpt-rosalind-research",
}
_VENDORS = {"deepseek": "deepseek-", "z-ai": "glm-", "zai": "glm-", "moonshotai": "kimi-",
            "minimax": "minimax-", "mistralai": "mistral-", "qwen": "qwen", "amazon": "ergo-"}


def _reference_id(provider: str, model: str) -> str:
    name = model.removeprefix("models/").lower()
    if provider == "exosai":
        name = name.removesuffix(":free")
    vendor, _, bare = name.partition("/")
    if vendor in _VENDORS and bare.startswith(_VENDORS[vendor]):
        name = bare
    if provider == "xingchi" and name == "gpt-6":  # Xingchi lists this ID as GPT-6 (Astra).
        return "gpt-6-astra"
    if provider in ("xingchi", "xingchi-anthropic") and name.startswith(("claude-", "gemini-")):
        base, _, suffix = name.rpartition("-")
        if suffix in ("low", "medium", "high", "thinking", "tiered"):
            name = base
        name = {"gemini-3-flash": "gemini-3-flash-preview", "gemini-3.1-pro": "gemini-3.1-pro-preview"}.get(name, name)
    return _ALIASES.get(name, name)


# Inclusive MMDD ranges from the State Council holiday notices, 2026 and 2027.
_CN_HOLIDAYS = {
    2026: ((101, 103), (215, 223), (404, 406), (501, 505), (619, 621), (925, 927), (1001, 1007)),
    2027: ((101, 103), (205, 213), (403, 405), (501, 505), (609, 609), (915, 915), (1001, 1007)),
}


def _deepseek_peak(utc: datetime) -> bool:
    day = utc.month * 100 + utc.day
    return (utc.weekday() < 5 and (1 <= utc.hour < 4 or 6 <= utc.hour < 10)
            and not any(start <= day <= end for start, end in _CN_HOLIDAYS.get(utc.year, ())))


@lru_cache(maxsize=1)
def _configured_prices(raw: str) -> dict[str, ModelPrice] | None:
    if not raw.strip():
        return {}
    if len(raw) > 65536:
        return None
    try:
        items = json.loads(raw)
        if not isinstance(items, dict):
            return None
        prices = {}
        for key, value in items.items():
            if not isinstance(key, str) or not isinstance(value, dict):
                return None
            rates = [value["input"], value["output"], value.get("cache_read", value["input"]),
                     value.get("cache_write", value["input"])]
            if any(isinstance(rate, bool) or not isinstance(rate, (str, int, float)) for rate in rates):
                return None
            decimals = [Decimal(str(rate)) for rate in rates]
            if any(not rate.is_finite() or rate < 0 or rate > 1000000 for rate in decimals):
                return None
            inferred = value.get("inferred", False)
            if not isinstance(inferred, bool):
                return None
            prices[key] = ModelPrice(*decimals, inferred=inferred)
        return prices
    except (ValueError, KeyError, InvalidOperation, RecursionError):
        return None


def model_price(provider: str, model: str, input_tokens: int, *, at: datetime | None = None,
                explicit_cache: bool = False) -> tuple[ModelPrice | None, str]:
    prices = _configured_prices(os.environ.get("PROXY_MODEL_PRICING", ""))
    if prices is None:
        return None, "invalid pricing config"
    for key in (provider + "/" + model, provider + "/*", model):
        if key in prices:
            return prices[key], "inferred price" if prices[key].inferred else "configured"
    name = _reference_id(provider, model)
    reference = _REFERENCE.get(name)
    if reference is None or (name in _SHORT_CONTEXT_ONLY and input_tokens > 272000):
        return None, "price unavailable"
    rates = reference[0]
    for tier in reference[1:]:
        if input_tokens > tier[0]:
            rates = tier[1:]
    utc = at.astimezone(timezone.utc) if at is not None else datetime.now(timezone.utc)
    if name in ("gemini-3.6-flash", "gemini-3.8-flash") and utc.date() >= date(2027, 1, 1):
        rates = (1.5, 7.5, 0.15, 1.5)
    factor = 2 if name.startswith("deepseek-") and _deepseek_peak(utc) else 1
    base, output, read, write = (Decimal(str(rate)) * factor if rate is not None else None for rate in rates)
    if name == "qwen3.8-27b" and explicit_cache:
        read = base * Decimal("0.1")
    long_write = None
    long_write_ttl = ""
    if name.startswith("gpt-") and write > base:  # OpenAI 12-hour writes
        long_write = base * Decimal("2.5")
        long_write_ttl = "12h"
    elif name.startswith(("claude-", "kimi-k3")):  # Anthropic and Kimi 1-hour writes
        long_write = base * 2
        long_write_ttl = "1h"
    elif name.startswith("gemini-4-") and utc.date() >= date(2027, 1, 12):
        write = base * Decimal("1.25")
    image_input, image_output = _IMAGE_RATES.get(name, (None, None))
    return ModelPrice(base, output, read, write, long_write=long_write, long_write_ttl=long_write_ttl,
                      image_input=image_input, image_output=image_output), "list price"
