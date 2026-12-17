# Configuration reference

Configure private values in the repository's `.env` or in the process environment.
Copy `.env.example` only when `.env` does not exist.
Restart the proxy after changing its configuration.

## Precedence

`proxy.py` loads `.env` before native provider modules read their settings.
Existing process environment values usually take precedence.
The exception is `PROXY_MAX_BODY_BYTES`: its local `.env` value overrides an inherited value.
The PowerShell launcher applies the same upload-limit rule.
The supervisor's worker import applies it too.
For `PROXY_MAX_CONCURRENT_REQUESTS`, the process environment takes precedence, as it does for other settings.

The loader supports simple `NAME=value` lines and matching outer quotes.
It does not expand shell expressions or OpenCode `{env:...}` and `{file:...}` substitutions.
Do not duplicate a setting in `.env`.

Client apps do not automatically load this file.
Configure client credentials separately or use proxy-side fallbacks for provider-qualified models.

## Providers and authentication

| Variable | Built-in default | Purpose |
| --- | --- | --- |
| `AGENTROUTER_UPSTREAM` | `https://agentrouter.org` | Primary server base, without `/v1`; name retained for compatibility |
| `CODEX_GATEWAY_API_KEY` | Empty | First primary fallback key |
| `AGENTROUTER_API_KEY` | Empty | Second primary fallback key |
| `XINGCHI_UPSTREAM` | `https://api.xingchiapi.com` | Xingchi server; optional trailing `/v1` is normalized |
| `XINGCHI_API_KEY` | Empty | Default Xingchi fallback, including Responses and Chat |
| `XINGCHI_ANTHROPIC_API_KEY` | Empty | Preferred Xingchi fallback for Messages, token counts, and the Antigravity model catalog |
| `XINGCHI_USER_AGENT` | Empty | Optional Xingchi `User-Agent` override outside Anthropic Messages; empty preserves the caller's value |
| `OMNIAI_UPSTREAM` | `https://sub.omniai.cc` | OmniAi server; optional trailing `/v1` is normalized |
| `OMNIAI_API_KEY` | Empty | OmniAi fallback only; use an OmniAi Bearer key |
| `FREEGG_UPSTREAM` | `https://freegg.app` | FreeGG server; optional trailing `/v1` is normalized |
| `FREEGG_API_KEY` | Empty | FreeGG fallback only |
| `EXOSAI_UPSTREAM` | `https://api.exosai.tech` | ExosAI API server; optional trailing `/v1` is normalized |
| `EXOSAI_API_KEY` | Empty | ExosAI fallback only; use an ExosAI Bearer key |
| `OPENMINDS_UPSTREAM` | `https://openminds.one` | OpenMinds server; optional trailing `/v1` is normalized |
| `OPENMINDS_API_KEY` | Empty | OpenMinds fallback only; use an OpenMinds Bearer key |
| `TURBOROUTER_UPSTREAM` | `https://turborouter.us.ci` | TurboRouter server; optional trailing `/v1` is normalized |
| `TURBOROUTER_API_KEY` | Empty | TurboRouter fallback only; use a TurboRouter Bearer key |
| `PROXY_AUTH_TOKEN` | Empty | Separate local access token; required on non-loopback startup |

Native server settings must be HTTP(S) origins, with optional `/v1`.
Credentials, query strings, fragments, and other path prefixes are rejected there.
Keep API keys out of URLs.

If Xingchi issued a separate Claude key, set `XINGCHI_ANTHROPIC_API_KEY` without replacing
`XINGCHI_API_KEY`. Put it in the private `.env` or in the Windows user environment when
starting through `start-proxy.ps1`. If it is unset, these routes use `XINGCHI_API_KEY`
as before. Restart the worker to load the new key.

For Xingchi Responses and converted Chat requests, `XINGCHI_USER_AGENT` can identify
the originating integration, for example a versioned OpenCode identifier.
The override also applies to history summaries. Xingchi Messages and token counts
(standard and Antigravity) keep the real caller's User-Agent and do not run session filtering.
For a Claude Code-only key, see the [Claude Code client setup](clients.md#claude-code-only-xingchi-keys).
Restart the proxy service after changing this setting so its workers inherit the new value.

## Listener and upload limits

| Variable | Built-in default | Purpose |
| --- | --- | --- |
| `PROXY_PORT` | `8789` | Standalone Responses app port |
| `CHAT_PROXY_PORT` | `8789` | Combined-mode port |
| `PROXY_MODEL_PRICING` | Empty | Optional flat USD rates per million tokens. Leave empty for [standard API prices](windows-service.md#session-cost-estimates). |
| `PROXY_MAX_BODY_BYTES` | `20971520` | Maximum uploaded body: 20 MiB |
| `PROXY_MAX_CONCURRENT_REQUESTS` | `0` | Shared process-wide cap on admitted provider requests; `0` disables the cap |
| `PROXY_BODY_UPLOAD_TIMEOUT_S` | `60` | Total upload deadline in seconds |
| `PROXY_MAX_SSE_FRAME_BYTES` | `8388608` | Maximum upstream SSE frame: 8 MiB |
| `PROXY_MAX_SSE_PRIME_BYTES` | `8388608` | Maximum primary pre-commit buffer: 8 MiB |
| `PROXY_MAX_IMAGES` | `35` | Primary recovery-pipeline image cap |

`.env.example` sets the upload limit to `1073741824`, or 1 GiB.
This is an example configuration, not the fallback used when the setting is absent.
The guard checks declared and chunked bodies on all permitted routes.
Primary recovery and model-alias rewrites also check serialized-body size.
Filtered JSON is size-checked by the Xingchi filter.
The proxy also checks the size of rewritten [ExosAI Chat requests](providers.md#exosai).
Xingchi and FreeGG Chat conversion has no separate converted-size check when filtering is disabled.

The body and timeout settings apply per request. `PROXY_MAX_CONCURRENT_REQUESTS`
limits admitted provider requests across all provider namespaces in one proxy
process. It also holds a slot for the duration of streaming responses. It does not
coordinate limits across separate proxy processes.
Increasing the local limit does not increase an upstream service's limit.
The standard launcher checks the active cap before it reuses a listener.
If the running worker does not report the configured cap, stop it after active requests finish and restart it.
The limit is shared by apps served on the same Uvicorn event loop.

The listen host is not an `.env` setting.
Use `--host` with Python or `-BindHost` with the PowerShell launcher.
Use `--port` or `-Port` to override the selected default.
The PowerShell launcher defaults to combined mode on port `8789`; both modes share that default. Pass `-Port` to override it.

## Xingchi filtering

| Variable | Default | Purpose |
| --- | --- | --- |
| `XINGCHI_SESSION_FILTER_MODE` | `0` | `0`: disabled; `1`: metadata filtering; `2`: filtering, session-header rotation, and history compaction |
| `XINGCHI_CONTEXT_COMPACTION` | `model` | Mode `2` only: `model` uses cached summaries; `local` uses text excerpts without a summary request |
| `XINGCHI_SESSION_FILTER_NAMES` | Empty | Comma-separated extra names to remove |

The mode must be `0`, `1`, or `2`.
Session IDs rotate at `88` sends, including retry attempts.
Mode `2` compacts older Responses history at `88` model turns, before Xingchi's 100-turn payload limit.
With `model`, each uncached summary chunk needs an additional model request.
Use `local` if the provider rejects the separate summary request with `403`.
Either strategy can omit older details. The original history remains in the client.
State, counters, and summaries are in memory, per process.
Do not add required request fields or authentication headers to the extra-name list.
See [filter semantics](providers.md#xingchi-session-filtering).

## Timeouts and recovery

| Variable | Default | Purpose |
| --- | --- | --- |
| `PROXY_CONNECT_TIMEOUT_S` | `20` | Upstream connect timeout |
| `PROXY_READ_TIMEOUT_S` | `600` | Upstream read timeout |
| `PROXY_POOL_TIMEOUT_S` | `2` | Maximum wait for an available connection in the local HTTPX pool |
| `PROXY_RETRY_DELAY_MS` | `300` | Delay factor for primary resource-mismatch retries |
| `PROXY_RETRY_ON_5XX` | `1` | Eligible server-error recovery |
| `PROXY_RETRY_AMBIGUOUS_ERRORS` | `1` | Eligible ambiguous read/write failures and primary empty/stalled streams |
| `PROXY_MAX_TRANSIENT_RETRIES` | `6` | Maximum primary transient retries, excluding the first attempt |
| `PROXY_MAX_RATE_LIMIT_WAIT_S` | `90` | Primary HTTP/rate-limit recovery window from initial launch |
| `PROXY_MAX_TRANSPORT_RECOVERY_WAIT_S` | `90` | Primary transport window from first eligible transport failure |
| `PROXY_RATE_LIMIT_BASE_S` | `2` | Base primary calculated backoff |
| `PROXY_RATE_LIMIT_MAX_DELAY_S` | `15` | Cap on calculated primary backoff, not upstream hints |
| `PROXY_RECOVERY_STAGGER_S` | `0.6` | Primary launch spacing after rate limits |
| `PROXY_SSE_PRIME_FIRST_TIMEOUT_S` | `45` | Initial primary SSE inspection timeout |
| `PROXY_SSE_PRIME_CREATED_GRACE_S` | `3` | Primary inspection grace after setup events |

HTTPX also uses a 60-second write timeout.
Pool timeout returns a local `503 proxy_upstream_pool_busy` without an automatic proxy retry.
The native relay's two-retry, eight-second budget is defined in `xingchi_proxy.py`, not these primary retry settings.
Provider Chat conversion has one possible transport retry and no native HTTP retry window.
Recovery windows limit waits and new launches, not an in-flight model generation.
See the [recovery matrix](transport-reliability.md#recovery-matrix).

Size and upload-time settings validated by `_positive_setting()` must be positive and finite.
Other settings retain their existing parsing behavior; do not assume every numeric setting has the same validator.

## Content-policy rewrite

| Variable | Default | Purpose |
| --- | --- | --- |
| `PROXY_CONTENT_REWRITE_ENABLED` | `0` | Opt-in retry of pre-commit content-policy rejections with rephrased user text |
| `PROXY_MAX_REWRITE_ATTEMPTS` | `2` | Maximum rewritten retries per request; `0` disables rewriting |
| `OPENROUTER_API_KEY` or `OPENROUTER_KEY` | Empty | Enables the OpenRouter rewrite engine; without a key the local deterministic rewrite is used |
| `OPENROUTER_REWRITE_MODEL` | `nvidia/nemotron-3.5-super-vl:free` | Primary rewrite model |
| `OPENROUTER_REWRITE_FALLBACK_MODEL` | Empty | Optional second rewrite model, tried when the primary returns a non-`200` response |
| `OPENROUTER_REWRITE_TIMEOUT_S` | `15` | Per-call rewrite timeout in seconds |
| `OPENROUTER_REWRITE_MAX_TIME_S` | `60` | Overall rewrite budget per rejection in seconds |

This applies only to the primary Responses path and to Chat requests translated onto it.
Native Xingchi, OmniAi, FreeGG, ExosAI, OpenMinds, and TurboRouter relays are not rewritten, and a rejection after partial
streamed output is never replayed.
Attempt `0` rephrases only the last user message; later attempts widen to all user messages
and increase abstraction. System, developer, assistant, and tool-output items are left
unchanged, and non-text parts such as images are preserved.
With an OpenRouter key configured, the rejected user text is sent to OpenRouter for the
rephrase; the local engine sends nothing upstream just to rewrite. Neither engine can
guarantee that a provider accepts the result: the deterministic local rewrite changes
directive phrasing and framing but cannot remove an unknown flagged term, so the LLM
engine's abstraction escalation is the stronger path. When attempts are exhausted, the
explained `400` content-policy response is returned. See
[content policy](transport-reliability.md#content-policy).

## Logs and automatic updates

| Variable | Default | Purpose |
| --- | --- | --- |
| `PROXY_VERBOSE` | `1` | Additional primary request diagnostics |
| `PROXY_AUTO_UPDATE` | `1` | Enable the supervisor's updater |
| `PROXY_AUTO_UPDATE_ON_START` | `1` | Check and apply an eligible update before supervisor startup |
| `PROXY_AUTO_UPDATE_INTERVAL_S` | `3600` | Background check interval; minimum 60 seconds |
| `PROXY_AUTO_UPDATE_REMOTE` | `origin` when untracked | Remote fallback when no branch tracking configuration exists |

`-NoAutoUpdate` disables updates in a scheduled-task installation.
`--no-auto-update` disables them in `service.py`.
Direct `python proxy.py` and `python chat_proxy.py` do not start the updater.
Logs can contain upstream messages. Review and redact private content before sharing them.
See [request logs and status fields](transport-reliability.md#request-logs).

## Picker headers

These are client headers, not environment settings:

| Header | Purpose |
| --- | --- |
| `X-Proxy-Token` | Local authentication |
| `X-Proxy-Model-Routing: 1` | Require decodable JSON for the provider-labelled picker protocol |

Both headers are removed before upstream transmission.
Unqualified requests and ordinary direct native authentication retain their existing behavior.
See [client setup](clients.md) for the model-prefix credential rules.

`X-Proxy-Request-Id` is a response header generated by the proxy. Use it to correlate request logs.
