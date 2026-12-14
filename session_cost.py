from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal

from model_pricing import ModelPrice, model_price


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 2**53 else None


def _image_tokens(details: object, total: int | None) -> int | None:
    if not isinstance(details, dict):
        return None
    text = _count(details.get("text_tokens"))
    images = _count(details.get("image_tokens"))
    return images if text is not None and images is not None and text + images == total else None


def _gemini_image_tokens(details: object, candidates: int) -> int | None:
    # Thoughts are priced as text, outside the candidates breakdown.
    if not isinstance(details, list):
        return 0 if candidates == 0 else None
    images = total = 0
    for row in details:
        if not isinstance(row, dict) or row.get("modality") not in ("TEXT", "IMAGE"):
            return None
        count = _count(row.get("tokenCount"))
        if count is None:
            return None
        total += count
        if row["modality"] == "IMAGE":
            images += count
    return images if total == candidates else None


def _claude_write_ttl(payload: dict) -> str:
    """Only actual cache breakpoints count. Ignore tool schemas and arguments."""
    lifetimes = set()

    def record(block: object) -> None:
        marker = block.get("cache_control") if isinstance(block, dict) else None
        if isinstance(marker, dict) and marker.get("type") == "ephemeral":
            lifetimes.add("1h" if marker.get("ttl") == "1h" else "5m")

    record(payload)
    for key in ("system", "tools", "messages"):
        blocks = payload.get(key)
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            if key == "messages":
                content = block.get("content") if isinstance(block, dict) else None
                if isinstance(content, list):
                    for part in content:
                        record(part)
            else:
                record(block)
    return "mixed" if len(lifetimes) > 1 else next(iter(lifetimes), "")


@dataclass
class SessionUsage:
    input_characters: int = 0
    output_characters: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    uncached_tokens: int = 0
    google_candidates: int = 0
    google_thoughts: int = 0
    prior_cost: Decimal = Decimal(0)
    prior_uncertain: bool = False
    prior_pricing_error: str = ""
    prior_output_tokens: int = 0
    prior_output_rough: bool = False
    long_write_tokens: int = 0
    requested_write_ttl: str = ""
    _claude_ttl: str = ""
    explicit_cache: bool = False
    _has_write_split: bool = False
    priced_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    image_input_tokens: int | None = None
    image_output_tokens: int | None = None

    @property
    def total_output_tokens(self) -> int:
        return self.prior_output_tokens + (self.output_tokens or 0) + (self.output_characters + 3) // 4

    @property
    def output_rough(self) -> bool:
        return self.prior_output_rough or self.output_tokens is None or self.output_characters > 0

    def request(self, payload: dict) -> None:
        # Retain only cache settings needed for pricing, never cache keys or request text.
        options = payload.get("prompt_cache_options", payload.get("cache_control"))
        ttl = options.get("ttl") if isinstance(options, dict) else None
        self.requested_write_ttl = ttl if ttl in ("1h", "12h") else ""
        self._claude_ttl = _claude_write_ttl(payload)
        self.explicit_cache = isinstance(options, dict) and (
            options.get("mode") == "explicit" or options.get("type") == "ephemeral"
        )
        pending = [payload[key] for key in ("input", "instructions", "messages", "system", "contents", "tools") if key in payload]
        characters = 0
        while pending:
            value = pending.pop()
            if isinstance(value, str):
                characters += len(value)
            elif isinstance(value, list):
                pending.extend(value)
            elif isinstance(value, dict):
                marker = value.get("cache_control")
                if isinstance(marker, dict) and marker.get("type") == "ephemeral":
                    self.explicit_cache = True
                if value.get("type") not in ("image", "image_url", "input_image", "input_audio", "file", "input_file"):
                    pending.extend(item for key, item in value.items() if key not in (
                        "type", "role", "cache_control", "image_url", "inlineData", "inline_data", "fileData", "file_data", "data", "url",
                    ))
        self.input_characters = characters

    def next_attempt(self, provider: str, model: str) -> None:
        self.prior_output_tokens = self.total_output_tokens
        self.prior_output_rough = self.output_rough
        if self.input_tokens is not None or self.output_tokens is not None:
            cost, basis = self.estimate(provider, model)
            if cost is not None:
                self.prior_cost = cost
            else:
                self.prior_pricing_error = basis
            self.prior_uncertain = self.prior_uncertain or basis.startswith("rough")
        else:
            self.prior_uncertain = True
        self.input_tokens = self.output_tokens = None
        self.image_input_tokens = self.image_output_tokens = None
        self.cached_tokens = self.cache_write_tokens = self.uncached_tokens = self.output_characters = 0
        self.long_write_tokens = 0
        self._has_write_split = False
        self.priced_at = datetime.now(timezone.utc)
        self.google_candidates = self.google_thoughts = 0

    def _observe_writes(self, total, split, short_key: str, long_key: str) -> bool:
        """Replace cumulative counters. A lifetime split describes the same writes as the total."""
        total = _count(total)
        short = _count(split.get(short_key)) if isinstance(split, dict) else None
        long = _count(split.get(long_key)) if isinstance(split, dict) else None
        if short is None and long is None:
            if total is None:
                return False
            self.cache_write_tokens = total
            self.long_write_tokens = min(self.long_write_tokens, total)
            if total == 0:
                self._has_write_split = False
            return True

        # Some streams send the counters separately or omit the aggregate.
        if total is None:
            if short is not None and long is not None:
                total = short + long
            elif self._has_write_split:
                previous_short = self.cache_write_tokens - self.long_write_tokens
                total = (previous_short if short is None else short) + (self.long_write_tokens if long is None else long)
            else:
                total = max(self.cache_write_tokens, short or 0, long or 0)
        self.cache_write_tokens = total
        self.long_write_tokens = min(long, total) if long is not None else max(0, total - short)
        self._has_write_split = True
        return True

    def observe(self, payload: dict, event: str = "") -> None:
        envelope = payload.get("response", payload.get("message", payload))
        if not isinstance(envelope, dict):
            return
        usage = envelope.get("usage")
        google = envelope.get("usageMetadata")
        reported_output = False
        if isinstance(google, dict):
            prompt = _count(google.get("promptTokenCount"))
            candidates = _count(google.get("candidatesTokenCount"))
            thoughts = _count(google.get("thoughtsTokenCount"))
            if prompt is not None:
                self.input_tokens = prompt
            if "candidatesTokensDetails" in google or (candidates is not None and candidates != self.google_candidates):
                total = self.google_candidates if candidates is None else candidates
                self.image_output_tokens = _gemini_image_tokens(google.get("candidatesTokensDetails"), total)
            if candidates is not None or thoughts is not None:
                if candidates is not None:
                    self.google_candidates = candidates
                if thoughts is not None:
                    self.google_thoughts = thoughts
                self.output_tokens = self.google_candidates + self.google_thoughts
                self.output_characters = 0
                reported_output = True
            cached = _count(google.get("cachedContentTokenCount"))
            if cached is not None:
                self.cached_tokens = cached
        elif isinstance(usage, dict):
            anthropic = (event in ("message_start", "message_delta") or envelope.get("type") == "message"
                         or ("cache_creation" in usage and "prompt_tokens" not in usage))
            if anthropic:
                ordinary = _count(usage.get("input_tokens"))
                cached = _count(usage.get("cache_read_input_tokens"))
                if ordinary is not None:
                    self.uncached_tokens = ordinary
                if cached is not None:
                    self.cached_tokens = cached
                writes = self._observe_writes(usage.get("cache_creation_input_tokens"), usage.get("cache_creation"),
                                              "ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")
                if ordinary is not None or cached is not None or writes:
                    self.input_tokens = self.uncached_tokens + self.cached_tokens + self.cache_write_tokens
            else:
                count = _count(usage.get("input_tokens", usage.get("prompt_tokens")))
                details = usage.get("input_tokens_details", usage.get("prompt_tokens_details"))
                if count is not None and count != self.input_tokens:
                    self.input_tokens = count
                    self.image_input_tokens = None
                if isinstance(details, dict) and ("image_tokens" in details or "text_tokens" in details):
                    self.image_input_tokens = _image_tokens(details, self.input_tokens)
                cached = _count(details.get("cached_tokens")) if isinstance(details, dict) else None
                if cached is None:
                    cached = _count(usage.get("prompt_cache_hit_tokens"))
                if cached is not None:
                    self.cached_tokens = cached
                if isinstance(details, dict):
                    written = details.get("cache_write_tokens", details.get("cache_creation_input_tokens"))
                    self._observe_writes(written, details.get("cache_write_tokens_details"),
                                         "ttl_30m_tokens", "ttl_12h_tokens")
            output = _count(usage.get("output_tokens", usage.get("completion_tokens")))
            if output is not None:
                self.output_tokens, self.output_characters = output, 0
                reported_output = True
                # The Images API reports image output directly on completed events.
                self.image_output_tokens = _image_tokens(usage.get("output_tokens_details"), output)
                if "output_tokens_details" not in usage and self.image_input_tokens is not None:
                    self.image_output_tokens = output
        if reported_output:
            return
        delta = payload.get("delta")
        if isinstance(delta, str):
            self.output_characters += len(delta)
        elif isinstance(delta, dict):
            self.output_characters += sum(len(delta[key]) for key in ("text", "thinking", "partial_json")
                                          if isinstance(delta.get(key), str))
        choices = payload.get("choices")
        for choice in choices if isinstance(choices, list) else ():
            delta = choice.get("delta") if isinstance(choice, dict) else None
            if not isinstance(delta, dict):
                continue
            self.output_characters += sum(len(delta[key]) for key in ("content", "reasoning_content")
                                          if isinstance(delta.get(key), str))
            calls = delta.get("tool_calls")
            for call in calls if isinstance(calls, list) else ():
                function = call.get("function") if isinstance(call, dict) else None
                if isinstance(function, dict) and isinstance(function.get("arguments"), str):
                    self.output_characters += len(function["arguments"])
        candidates = payload.get("candidates")
        for candidate in candidates if isinstance(candidates, list) else ():
            content = candidate.get("content") if isinstance(candidate, dict) else None
            parts = content.get("parts") if isinstance(content, dict) else None
            if not isinstance(google, dict) or (_count(google.get("candidatesTokenCount")) is None
                                              and _count(google.get("thoughtsTokenCount")) is None):
                self.output_characters += sum(len(part["text"]) for part in parts if isinstance(part, dict)
                                              and isinstance(part.get("text"), str)) if isinstance(parts, list) else 0

    def _image_cost(self, price: ModelPrice) -> Decimal | None:
        # Never infer image counts from base64, prompt length, or dimensions.
        if (price.image_input is None or price.image_output is None or self.input_tokens is None
                or self.output_tokens is None or self.output_characters or self.cache_write_tokens or self.cached_tokens):
            return None
        image_input = self.image_input_tokens if price.image_input != price.input and self.input_tokens else 0
        image_output = self.image_output_tokens if self.output_tokens else 0
        if (image_input is None or image_output is None or not 0 <= image_input <= self.input_tokens
                or not 0 <= image_output <= self.output_tokens):
            return None
        text_output = self.output_tokens - image_output
        if text_output and price.output is None:
            return None
        return ((self.input_tokens - image_input) * price.input + image_input * price.image_input
                + text_output * (price.output or 0) + image_output * price.image_output) / 1_000_000

    def estimate(self, provider: str, model: str) -> tuple[Decimal | None, str]:
        if self.prior_pricing_error:
            return None, self.prior_pricing_error
        input_tokens = self.input_tokens if self.input_tokens is not None else (self.input_characters + 3) // 4
        output_tokens = (self.output_tokens or 0) + (self.output_characters + 3) // 4
        price, source = model_price(provider, model, input_tokens, at=self.priced_at,
                                    explicit_cache=self.explicit_cache or self.cache_write_tokens > 0)
        if price is None:
            return None, source
        if price.image_output is not None:
            amount = self._image_cost(price)
            if amount is None:
                return None, "price unavailable"
            return self.prior_cost + amount, f"{'rough' if self.prior_uncertain else 'usage'}; {source}"
        cached = min(self.cached_tokens, input_tokens)
        if price.output is None or (cached and price.cache_read is None):
            return None, "price unavailable"
        written = min(self.cache_write_tokens, input_tokens - cached)
        long_writes = min(self.long_write_tokens, written) if price.long_write is not None else 0
        if written and not self._has_write_split and price.long_write_ttl:
            ttl = self.requested_write_ttl
            if self._claude_ttl and model.lower().removeprefix("models/").startswith("claude-"):
                ttl = self._claude_ttl
            if ttl == "mixed":
                return None, "price unavailable"
            if ttl == price.long_write_ttl:
                long_writes = written
        cost = self.prior_cost + ((input_tokens - cached - written) * price.input + output_tokens * price.output
                                 + cached * (price.cache_read or 0) + (written - long_writes) * price.cache_write
                                 + long_writes * (price.long_write or 0)) / 1_000_000
        rough = self.prior_uncertain or self.input_tokens is None or self.output_tokens is None or self.output_characters > 0
        return cost, f"{'rough' if rough else 'usage'}; {source}"
