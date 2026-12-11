"""USD per million text tokens; models.dev snapshot retrieved 2026-12-11."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import json
import os


@dataclass(frozen=True, slots=True)
class ModelPrice:
    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal
    inferred: bool = False


_REFERENCE = {
    "claude-fable-5": ((10, 50, 1, 12.5),),
    "claude-fable-5-1": ((10, 50, 0.25, 12.5),),
    "claude-fable-5-2": ((8, 40, 0.2, 10),),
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
    "claude-sonnet-4-6": ((3, 15, 0.3, 3.75),),
    "claude-sonnet-5": ((2, 10, 0.2, 2.5),),
    "claude-sonnet-5-5": ((2, 10, 0.1, 2.5),),
    "deep-research-max-preview-04-2026": ((2, 12, 0.2, 2), (200000, 4, 18, 0.4, 4),),
    "deep-research-preview-04-2026": ((2, 12, 0.2, 2), (200000, 4, 18, 0.4, 4),),
    "gemini-2.5-flash": ((0.3, 2.5, 0.03, 0.3),),
    "gemini-2.5-flash-image": ((0.3, 2.5, 0.3, 0.3),),
    "gemini-2.5-flash-lite": ((0.1, 0.4, 0.01, 0.1),),
    "gemini-2.5-flash-preview-tts": ((0.5, 10, 0.5, 0.5),),
    "gemini-2.5-pro": ((0.75, 3.75, 0.075, 0.75),),
    "gemini-2.5-pro-preview-tts": ((1, 20, 1, 1),),
    "gemini-3-flash-preview": ((0.5, 3, 0.05, 0.5),),
    "gemini-3-pro-image": ((2, 12, 2, 2),),
    "gemini-3.1-flash-image": ((0.5, 3, 0.5, 0.5),),
    "gemini-3.1-flash-lite": ((0.25, 1.5, 0.025, 0.25),),
    "gemini-3.1-flash-lite-image": ((0.25, 1.5, 0.25, 0.25),),
    "gemini-3.1-flash-live-preview": ((0.75, 4.5, 0.75, 0.75),),
    "gemini-3.1-flash-tts-preview": ((1, 20, 1, 1),),
    "gemini-3.1-pro-preview": ((2, 12, 0.2, 2), (200000, 4, 18, 0.4, 4),),
    "gemini-3.1-pro-preview-customtools": ((2, 12, 0.2, 2), (200000, 4, 18, 0.4, 4),),
    "gemini-3.5-flash": ((1.5, 9, 0.15, 1.5),),
    "gemini-3.5-flash-lite": ((0.3, 2.5, 0.03, 0.3),),
    "gemini-3.5-live-translate-preview": ((3.5, 21, 3.5, 3.5),),
    "gemini-3.6-flash": ((0.75, 3.75, 0.075, 0.75),),
    "gemini-3.7-flash": ((0.75, 3.75, 0.075, 0.75),),
    "gemini-3.8-flash": ((0.75, 3.75, 0.075, 0.75),),
    "gemini-4-argon": ((4, 20, 0.2, 4),),
    "gemini-4-carbon": ((4, 20, 0.2, 4),),
    "gemini-4-hydrogen": ((1.5, 7.5, 0.075, 1.5),),
    "gemini-4-neon": ((3, 15, 0.15, 3),),
    "gemini-embedding-001": ((0.15, 0, 0.15, 0.15),),
    "gemini-embedding-2": ((0.2, 0, 0.2, 0.2),),
    "gemini-flash-latest": ((0.75, 3.75, 0.075, 0.75),),
    "gemini-flash-lite-latest": ((0.3, 2.5, 0.03, 0.3),),
    "gemini-pro-latest": ((2, 12, 0.2, 2), (200000, 4, 18, 0.4, 4),),
    "gemma-4-26b-a4b-it": ((0, 0, 0, 0),),
    "gemma-4-31b-it": ((0, 0, 0, 0),),
    "gpt-4.1": ((2, 8, 0.5, 2),),
    "gpt-4.1-mini": ((0.4, 1.6, 0.1, 0.4),),
    "gpt-4o": ((2.5, 10, 1.25, 2.5),),
    "gpt-4o-2024-08-06": ((2.5, 10, 1.25, 2.5),),
    "gpt-4o-2024-11-20": ((2.5, 10, 1.25, 2.5),),
    "gpt-4o-mini": ((0.15, 0.6, 0.075, 0.15),),
    "gpt-5": ((1.25, 10, 0.125, 1.25),),
    "gpt-5-mini": ((0.25, 2, 0.025, 0.25),),
    "gpt-5-nano": ((0.05, 0.4, 0.005, 0.05),),
    "gpt-5-pro": ((15, 120, 15, 15),),
    "gpt-5.1": ((1.25, 10, 0.125, 1.25),),
    "gpt-5.2": ((1.75, 14, 0.175, 1.75),),
    "gpt-5.2-pro": ((21, 168, 21, 21),),
    "gpt-5.3-codex": ((1.75, 14, 0.175, 1.75),),
    "gpt-5.4": ((2.5, 15, 0.25, 2.5), (272000, 5, 22.5, 0.5, 5),),
    "gpt-5.4-mini": ((0.75, 4.5, 0.075, 0.75),),
    "gpt-5.4-nano": ((0.2, 1.25, 0.02, 0.2),),
    "gpt-5.4-pro": ((30, 180, 30, 30), (272000, 60, 270, 60, 60),),
    "gpt-5.5": ((5, 30, 0.5, 5), (272000, 10, 45, 1, 10),),
    "gpt-5.5-pro": ((30, 180, 30, 30), (272000, 60, 270, 60, 60),),
    "gpt-5.6": ((5, 30, 0.5, 6.25), (272000, 10, 45, 1, 12.5),),
    "gpt-5.6-luna": ((0.2, 1.2, 0.02, 0.25), (272000, 0.4, 1.8, 0.04, 0.5),),
    "gpt-5.6-sol": ((5, 30, 0.5, 6.25), (272000, 10, 45, 1, 12.5),),
    "gpt-5.6-terra": ((2, 12, 0.2, 2.5), (272000, 4, 18, 0.4, 5),),
    "gpt-6-astra": ((10, 50, 1, 12.5), (272000, 20, 75, 2, 25),),
    "gpt-6-astra-healthcare": ((10, 50, 1, 10), (272000, 20, 75, 2, 20),),
    "gpt-6-luna": ((0.1, 0.5, 0.01, 0.125), (272000, 0.2, 0.75, 0.02, 0.25),),
    "gpt-6-sol": ((2, 10, 0.2, 2.5), (272000, 4, 15, 0.4, 5),),
    "gpt-6.1-sol": ((2, 10, 0.1, 2.5), (272000, 4, 15, 0.2, 5),),
    "gpt-6.1-sol-healthcare": ((2, 10, 0.1, 2), (272000, 4, 15, 0.2, 4),),
    "gpt-6.1-terra": ((1, 5, 0.05, 1.25), (272000, 2, 7.5, 0.1, 2.5),),
    "gpt-6.2-astra": ((8, 40, 0.4, 10), (272000, 16, 60, 0.8, 20),),
    "gpt-6.2-astra-healthcare": ((8, 40, 0.4, 10), (272000, 16, 60, 0.8, 20),),
    "gpt-6.2-sol": ((2, 10, 0.1, 2.5), (272000, 4, 15, 0.2, 5),),
    "gpt-6.2-sol-healthcare": ((2, 10, 0.1, 2.5), (272000, 4, 15, 0.2, 5),),
    "gpt-daybreak-blue-latest": ((5, 30, 0.5, 6.25), (272000, 10, 45, 1, 12.5),),
    "gpt-daybreak-red-latest": ((12.5, 75, 1.25, 15.625),),
    "o3": ((2, 8, 0.5, 2),),
    "o3-pro": ((20, 80, 20, 20),),
    "text-embedding-3-large": ((0.13, 0, 0.13, 0.13),),
    "text-embedding-3-small": ((0.02, 0, 0.02, 0.02),),
    "text-embedding-ada-002": ((0.1, 0, 0.1, 0.1),),
}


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


def model_price(provider: str, model: str, input_tokens: int) -> tuple[ModelPrice | None, str]:
    prices = _configured_prices(os.environ.get("PROXY_MODEL_PRICING", ""))
    if prices is None:
        return None, "invalid pricing config"
    for key in (provider + "/" + model, provider + "/*", model):
        if key in prices:
            return prices[key], "inferred price" if prices[key].inferred else "configured"
    reference = _REFERENCE.get(model.removeprefix("models/"))
    if reference is None:
        return None, "price unavailable"
    rates = reference[0]
    for tier in reference[1:]:
        if input_tokens > tier[0]:
            rates = tier[1:]
    return ModelPrice(*(Decimal(str(rate)) for rate in rates)), "list price"
