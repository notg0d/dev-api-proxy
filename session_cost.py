from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from model_pricing import model_price


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 2**53 else None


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
    prior_output_tokens: int = 0
    prior_output_rough: bool = False

    @property
    def total_output_tokens(self) -> int:
        return self.prior_output_tokens + (self.output_tokens or 0) + (self.output_characters + 3) // 4

    @property
    def output_rough(self) -> bool:
        return self.prior_output_rough or self.output_tokens is None or self.output_characters > 0

    def request(self, payload: dict) -> None:
        pending = [payload[key] for key in ("input", "instructions", "messages", "system", "contents", "tools") if key in payload]
        characters = 0
        while pending:
            value = pending.pop()
            if isinstance(value, str):
                characters += len(value)
            elif isinstance(value, list):
                pending.extend(value)
            elif isinstance(value, dict):
                if value.get("type") not in ("image", "image_url", "input_image", "input_audio", "file", "input_file"):
                    pending.extend(item for key, item in value.items() if key not in (
                        "type", "role", "image_url", "inlineData", "inline_data", "fileData", "file_data", "data", "url",
                    ))
        self.input_characters = characters

    def next_attempt(self, provider: str, model: str) -> None:
        self.prior_output_tokens = self.total_output_tokens
        self.prior_output_rough = self.output_rough
        if self.input_tokens is not None or self.output_tokens is not None:
            cost, basis = self.estimate(provider, model)
            if cost is not None:
                self.prior_cost = cost
            self.prior_uncertain = self.prior_uncertain or basis.startswith("rough")
        else:
            self.prior_uncertain = True
        self.input_tokens = self.output_tokens = None
        self.cached_tokens = self.cache_write_tokens = self.uncached_tokens = self.output_characters = 0
        self.google_candidates = self.google_thoughts = 0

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
            anthropic = event in ("message_start", "message_delta") or envelope.get("type") == "message"
            if anthropic:
                for field, key in (("uncached_tokens", "input_tokens"), ("cached_tokens", "cache_read_input_tokens"),
                                   ("cache_write_tokens", "cache_creation_input_tokens")):
                    count = _count(usage.get(key))
                    if count is not None:
                        setattr(self, field, count)
                if any(_count(usage.get(key)) is not None for key in (
                    "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
                )):
                    self.input_tokens = self.uncached_tokens + self.cached_tokens + self.cache_write_tokens
            else:
                count = _count(usage.get("input_tokens", usage.get("prompt_tokens")))
                if count is not None:
                    self.input_tokens = count
                details = usage.get("input_tokens_details", usage.get("prompt_tokens_details"))
                if isinstance(details, dict):
                    cached = _count(details.get("cached_tokens"))
                    if cached is not None:
                        self.cached_tokens = cached
                    written = _count(details.get("cache_write_tokens"))
                    if written is not None:
                        self.cache_write_tokens = written
            output = _count(usage.get("output_tokens", usage.get("completion_tokens")))
            if output is not None:
                self.output_tokens, self.output_characters = output, 0
                reported_output = True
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

    def estimate(self, provider: str, model: str) -> tuple[Decimal | None, str]:
        input_tokens = self.input_tokens if self.input_tokens is not None else (self.input_characters + 3) // 4
        output_tokens = (self.output_tokens or 0) + (self.output_characters + 3) // 4
        price, source = model_price(provider, model, input_tokens)
        if price is None:
            return None, source
        cached = min(self.cached_tokens, input_tokens)
        written = min(self.cache_write_tokens, input_tokens - cached)
        cost = self.prior_cost + ((input_tokens - cached - written) * price.input + output_tokens * price.output
                                 + cached * price.cache_read + written * price.cache_write) / 1_000_000
        rough = self.prior_uncertain or self.input_tokens is None or self.output_tokens is None or self.output_characters > 0
        return cost, f"{'rough' if rough else 'usage'}; {source}"
