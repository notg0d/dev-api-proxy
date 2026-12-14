"""Provider-aware request logs. Keep metadata, never request or error bodies."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
import json
import logging
import os
import re
from secrets import token_hex
import time

from session_cost import SessionUsage


logger = logging.getLogger("dev-api-proxy.requests")
REQUEST_LOG_VERSION = 1
REQUEST_ID_HEADER = b"x-proxy-request-id"
_JSON_PROBE_LIMIT = 64 * 1024
_LABEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,95}\Z")
_PRIVATE_PREFIX = re.compile(r"(?:^|/)(?:sk-|ghp_|gho_|github_pat_)", re.IGNORECASE)
_DYNAMIC_PATH = re.compile(r"(/(?:models|images/tasks)/)[^/]+(?:/[^/]+)*$")
_ACTIONS = frozenset({"generateContent", "streamGenerateContent", "countTokens", "embedContent", "batchEmbedContents"})
_SECRET_NAMES = (
    "PROXY_AUTH_TOKEN", "CODEX_GATEWAY_API_KEY", "AGENTROUTER_API_KEY", "CODEX_AGENTROUTER_GATEWAY_KEY",
    "XINGCHI_API_KEY", "XINGCHI_ANTHROPIC_API_KEY", "FREEGG_API_KEY", "EXOSAI_API_KEY",
)


def _label(value: object) -> str:
    if not isinstance(value, str) or not _LABEL.fullmatch(value) or _PRIVATE_PREFIX.search(value):
        return ""
    if any(value == os.environ.get(name) for name in _SECRET_NAMES):
        return ""
    return value


def route_label(path: str) -> str:
    """Keep fixed routes and actions, not dynamic model names or task identifiers."""
    if path in {"/v1beta/openai/models", "/xingchi/v1beta/openai/models", "/freegg/v1beta/openai/models"}:
        return path
    match = _DYNAMIC_PATH.search(path)
    if match:
        action = path.rsplit(":", 1)[-1]
        path = path[:match.start()] + match[1] + "{id}" + (f":{action}" if action in _ACTIONS else "")
    return path if len(path) <= 160 and re.fullmatch(r"/[A-Za-z0-9_./:{}-]+", path) else "/<unmatched>"


def error_reason(code: object, message: object = "", status: int | None = None, *, default: str = "upstream_error") -> str:
    """Summarize known failure classes without writing upstream message text."""
    name = code[:96].lower() if isinstance(code, str) else ""
    text = message[:2048].lower() if isinstance(message, str) else ""
    # Some relays return a content-policy code for an explicit quota response.
    if status == 429 and "request quota exceeded" in text:
        return "quota_or_billing"
    if name in {"insufficient_quota", "quota_exceeded", "budget_exceeded", "billing_hard_limit_reached",
                "insufficient_balance", "insufficient_credits", "spend_cap_exceeded", "token_quota_exceeded",
                "model_daily_quota_exceeded"}:
        return "quota_or_billing"
    if name in {"session_limit_exceeded", "session_request_limit_exceeded"}:
        return "session_limit"
    if name in {"content_filter", "content_policy_violation", "content_blocked", "content-blocked", "sensitive_words",
                "content_policy", "policy_violation", "sensitive_content"}:
        return "content_policy"
    if status == 401 or name in {"authentication_error", "invalid_api_key", "unauthorized"}:
        return "authentication"
    if status == 403 or name in {"permission_denied", "client_not_allowed", "access_denied"}:
        return "permission"
    if name in {"tokens_limit_exceeded", "token_rate_limit_exceeded"} or re.search(r"\btoken[s -]*rate[- ]*limit|\btokens? per min|\btpm limit", text):
        return "token_rate_limit"
    if name in {"requests_limit_exceeded", "request_rate_limit_exceeded"} or re.search(r"\brequests? per min|\brequests?[- ]+rate[- ]*limit|\brpm limit", text):
        return "request_rate_limit"
    if status == 429 or name in {"rate_limit_exceeded", "rate_limit_error", "too_many_requests"}:
        return "rate_limit"
    if status == 402:
        return "quota_or_billing"
    if status == 413 or name == "context_length_exceeded":
        return "size_limit"
    if status is not None and status >= 500:
        return "upstream_http_error"
    return default


def payload_problem(obj: dict, *, error_status: bool = False) -> tuple[str, object, object] | None:
    """Extract only structured failure metadata, including Responses envelopes."""
    nested = obj.get("response")
    response = nested if isinstance(nested, dict) else obj
    error = obj.get("error") or response.get("error")
    if isinstance(error, dict):
        return "failed", error.get("code") or error.get("type") or error.get("status"), error.get("message")
    if error:
        return "failed", "", error if isinstance(error, str) else ""
    if obj.get("type") == "error" or (error_status and (obj.get("code") or obj.get("message"))):
        return "failed", obj.get("code") or obj.get("type"), obj.get("message")
    if response.get("status") in ("failed", "cancelled"):
        return "failed", response["status"], ""
    if response.get("status") == "incomplete":
        details = response.get("incomplete_details")
        return "incomplete", details.get("reason") if isinstance(details, dict) else "", ""
    return None


@dataclass
class RequestTrace:
    method: str
    route: str
    provider: str
    request_id: str = field(default_factory=lambda: token_hex(6))
    started_at: float = field(default_factory=time.monotonic)
    routed: str = ""
    model: str = ""
    upstream: str = ""
    endpoint: str = ""
    attempts: int = 0
    retries: int = 0
    bytes_received: int = 0
    upstream_status: int | None = None
    upstream_id: str = ""
    status: int | None = None
    retry_after: str = ""
    mode: str = "http"
    complete: bool = False
    disconnected: bool = False
    terminal: str = ""
    origin: str = ""
    reason: str = ""
    code: str = ""
    phase: str = ""
    usage: SessionUsage = field(default_factory=SessionUsage)

    def note_problem(self, origin: str, reason: str, code: object = "", phase: str = "") -> None:
        self.origin, self.reason, self.code, self.phase = origin, _label(reason), _label(code), _label(phase)

    def note_payload(self, obj: dict, status: int | None) -> None:
        self.usage.observe(obj)
        problem = payload_problem(obj, error_status=(status or self.status or 0) >= 400)
        if problem is not None:
            outcome, code, message = problem
            origin = self.origin or ("upstream" if self.upstream_status is not None else "proxy")
            reason = error_reason(code, message, status if origin == "upstream" else None,
                                  default="upstream_error" if origin == "upstream" else "local_rejection")
            if outcome == "incomplete":
                self.terminal = "incomplete"
                reason = "incomplete_response"
            elif self.mode == "sse":
                self.terminal = "failed"
            if not self.reason:
                self.note_problem(origin, reason, code)
            elif not self.code:
                self.code = _label(code)

    def observe_headers(self, status: int, headers: list[tuple[bytes, bytes]]) -> None:
        self.status = status
        for name, value in headers:
            if name.lower() == b"content-type" and b"text/event-stream" in value.lower():
                self.mode = "sse"
            if name.lower() == b"retry-after" and re.fullmatch(rb"[0-9]{1,9}", value):
                self.retry_after = value.decode("ascii")

    def observe_body(self, body: bytes) -> None:
        if self.mode == "sse" or not body or len(body) > _JSON_PROBE_LIMIT or not body.lstrip().startswith(b"{"):
            return
        try:
            obj = json.loads(body)
        except (ValueError, RecursionError):
            return
        if isinstance(obj, dict):
            self.note_payload(obj, self.upstream_status)

    def finish(self, *, raised: bool = False, cancelled: bool = False) -> str:
        if self.disconnected or self.status == 499:
            outcome = "cancelled"
            self.note_problem("client", "client_disconnected")
        elif cancelled:
            outcome = "cancelled"
            self.note_problem("proxy", "request_cancelled")
        elif raised or not self.complete or self.status is None:
            outcome = "failed"
            self.note_problem("proxy", "internal_error" if raised else "response_not_sent")
        elif not 200 <= self.status < 300:
            outcome = "failed"
            if not self.reason:
                self.note_problem("proxy" if self.upstream_status is None else "upstream",
                                  "local_rejection" if self.upstream_status is None else error_reason("", status=self.upstream_status))
        elif self.terminal in ("failed", "incomplete") or self.reason:
            outcome = self.terminal if self.terminal in ("failed", "incomplete") else "failed"
        elif self.mode == "sse" and not self.terminal:
            outcome = "forwarded"
        else:
            outcome = "success"

        duration = round((time.monotonic() - self.started_at) * 1000)
        status = self.status if self.status is not None else "-"
        fields = [f"id={self.request_id}", f"status={status}", f"mode={self.mode}",
                  f"attempts={self.attempts}", f"retries={self.retries}", f"duration_ms={duration}"]
        if self.reason:
            fields.extend((f"origin={self.origin}", f"reason={self.reason}"))
        for key, value in (("code", self.code), ("phase", self.phase), ("retry_after_s", self.retry_after),
                           ("model", self.model), ("upstream", self.upstream), ("endpoint", self.endpoint),
                           ("upstream_status", self.upstream_status), ("upstream_id", self.upstream_id), ("routed", self.routed)):
            if value is not None and value != "":
                fields.append(f"{key}={value}")
        fields.extend((f"method={self.method}", f"route={self.route}"))
        compact = f"{self.provider} {outcome} {status} {duration / 1000:g}s"
        if self.reason:
            compact += f" {self.reason}"
        if self.model:
            compact += f" {self.model}"
        logger.log(logging.WARNING if outcome in ("failed", "incomplete") else logging.INFO,
                   "[%s %s] %s", self.provider, outcome, " ".join(fields), extra={"proxy_compact": compact})
        return outcome


current: ContextVar[RequestTrace | None] = ContextVar("proxy_request_trace", default=None)


@dataclass(frozen=True, slots=True)
class SessionSnapshot:
    request_id: str
    provider: str
    model: str
    route: str
    elapsed: float
    attempts: int
    retries: int
    mode: str
    state: str
    bytes_received: int
    estimated_cost_usd: Decimal | None = None
    cost_basis: str = "price unavailable"
    output_tokens: int = 0
    output_rough: bool = True

    @property
    def tps_label(self) -> str:
        if self.elapsed <= 0 or self.output_tokens == 0 and self.output_rough:
            return "TPS waiting for output"
        return f"TPS {self.output_tokens / self.elapsed:.1f} avg ({'rough' if self.output_rough else 'usage'})"

    @property
    def cost_label(self) -> str:
        if self.estimated_cost_usd is None:
            return f"Est cost: {self.cost_basis}"
        amount = ("<$0.0001" if 0 < self.estimated_cost_usd < Decimal("0.0001")
                  else f"${self.estimated_cost_usd:.4f}")
        return f"Est {amount} ({self.cost_basis})"


_active_requests: dict[str, RequestTrace] = {}


def register_request(trace: RequestTrace) -> None:
    _active_requests[trace.request_id] = trace


def unregister_request(trace: RequestTrace) -> None:
    _active_requests.pop(trace.request_id, None)


def active_sessions() -> tuple[SessionSnapshot, ...]:
    now = time.monotonic()
    return tuple(
        SessionSnapshot(
            request_id=trace.request_id,
            provider=_label(trace.provider) or "unknown",
            model=_label(trace.model),
            route=trace.route,
            elapsed=max(0.0, now - trace.started_at),
            attempts=trace.attempts,
            retries=trace.retries,
            mode=trace.mode,
            state=trace.terminal or ("streaming" if trace.mode == "sse" else "active"),
            bytes_received=trace.bytes_received,
            estimated_cost_usd=estimate[0],
            cost_basis=estimate[1],
            output_tokens=trace.usage.total_output_tokens,
            output_rough=trace.usage.output_rough,
        )
        for trace in _active_requests.values()
        for estimate in (trace.usage.estimate(
            "xingchi-anthropic" if (trace.routed or trace.route).startswith("/xingchi/antigravity/") else trace.provider, trace.model,
        ),)
    )


def route_request(*, provider: str = "", model: object = None, routed: str = "") -> None:
    if (trace := current.get()) is not None:
        if provider:
            trace.provider = provider
        if model is not None:
            trace.model = _label(model)
        if routed:
            trace.routed = route_label(routed)


def begin_attempt(host: str, path: str, *, retry: bool) -> None:
    if (trace := current.get()) is not None:
        if trace.attempts:
            provider = "xingchi-anthropic" if (trace.routed or trace.route).startswith("/xingchi/antigravity/") else trace.provider
            trace.usage.next_attempt(provider, trace.model)
        trace.attempts += 1
        trace.retries += int(retry)
        endpoint = re.search(r"/(?:backend-api/codex|antigravity|v1beta|v1)/.*$", path)
        trace.upstream, trace.endpoint = _label(host), route_label(endpoint[0]) if endpoint else ""
        trace.upstream_status, trace.upstream_id = None, ""
        trace.note_problem("", "")
        if trace.attempts == 1:
            fields = f"id={trace.request_id} method={trace.method} route={trace.route}"
            for key, value in (("upstream", trace.upstream), ("endpoint", trace.endpoint), ("model", trace.model), ("routed", trace.routed)):
                if value:
                    fields += f" {key}={value}"
            logger.info("[%s start] %s", trace.provider, fields,
                        extra={"proxy_compact": f"{trace.provider} start {trace.model or trace.routed or trace.route}"})


def upstream_headers(status: int, request_id: str) -> None:
    if (trace := current.get()) is not None:
        trace.upstream_status = status
        trace.upstream_id = _label(request_id)


def note_problem(origin: str, reason: str, code: object = "", phase: str = "") -> None:
    if (trace := current.get()) is not None:
        trace.note_problem(origin, reason, code, phase)


def note_payload(obj: dict) -> None:
    if (trace := current.get()) is not None:
        trace.note_payload(obj, trace.upstream_status)


def log_retry(retry: int, limit: int, delay: float, reason: str, *, stage: str, code: object = "") -> None:
    if (trace := current.get()) is not None:
        fields = f"id={trace.request_id} retry={retry}/{limit} wait_s={delay:.2f} stage={stage} reason={reason}"
        if trace.upstream_status is not None:
            fields += f" upstream_status={trace.upstream_status}"
        if (safe_code := _label(code)):
            fields += f" code={safe_code}"
        if trace.upstream:
            fields += f" upstream={trace.upstream}"
        if trace.model:
            fields += f" model={trace.model}"
        logger.warning("[%s retry] %s", trace.provider, fields,
                       extra={"proxy_compact": f"{trace.provider} retry {retry}/{limit} in {delay:.1f}s {reason}"})


def stream_end(outcome: str, reason: str = "", code: object = "") -> None:
    if (trace := current.get()) is None:
        return
    if not trace.terminal or outcome == "failed" or (outcome == "incomplete" and trace.terminal == "success"):
        trace.terminal = outcome
        if reason:
            trace.note_problem("upstream", reason, code, "stream")


def observe_event(event: str, payload: dict | None, marker: str) -> None:
    """Observe already-decoded SSE frames. Never change forwarded bytes."""
    trace = current.get()
    if trace is None:
        return
    event = event.lower()
    if isinstance(payload, dict):
        trace.usage.observe(payload, event)
        if (problem := payload_problem(payload)) is not None:
            outcome, code, message = problem
            stream_end(outcome, "incomplete_response" if outcome == "incomplete" else error_reason(code, message), code)
            return
        delta = payload.get("delta")
        if event == "message_delta" and isinstance(delta, dict) and delta.get("stop_reason") == "max_tokens":
            stream_end("incomplete", "incomplete_response", "max_tokens")
        if event in ("message_stop", "response.completed", "image_generation.completed", "image_edit.completed"):
            stream_end("success")
        elif event == "response.incomplete":
            details = payload.get("response", payload)
            details = details.get("incomplete_details") if isinstance(details, dict) else None
            stream_end("incomplete", "incomplete_response", details.get("reason") if isinstance(details, dict) else "")
        feedback = payload.get("promptFeedback")
        if isinstance(feedback, dict) and feedback.get("blockReason"):
            stream_end("failed", "content_policy", feedback.get("blockReason"))
        for key, stop_key in (("candidates", "finishReason"), ("choices", "finish_reason")):
            options = payload.get(key)
            for item in options if isinstance(options, list) else ():
                finish = item.get(stop_key) if isinstance(item, dict) else None
                if finish in ("MAX_TOKENS", "length"):
                    stream_end("incomplete", "incomplete_response", finish)
                elif finish in ("SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "RECITATION", "content_filter"):
                    stream_end("failed", "content_policy", finish)
                elif isinstance(finish, str) and finish and key == "candidates":
                    stream_end("success")
    if marker == "[DONE]":
        stream_end("success")
    elif event in ("response.failed", "error"):
        stream_end("failed", "upstream_error", event)


class _DetailContext(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if (trace := current.get()) is not None:
            record.msg = f"[{trace.provider} id={trace.request_id}] {record.getMessage()}"
            record.args = ()
            record.proxy_detail = True
        return True


def detail_logger(name: str) -> logging.Logger:
    result = logging.getLogger(name)
    if not any(isinstance(existing, _DetailContext) for existing in result.filters):
        result.addFilter(_DetailContext())
    return result
