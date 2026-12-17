# Changelog

## 1.19.0 - 2026-12-17

### Added

- OmniAi provider namespace at `/omniai/v1` with `OMNIAI_API_KEY` fallback, `/omniai/<model>` picker routing, dashboard discovery, and model-sync destinations for OpenCode and OMO. OmniAi is a Sub2API gateway, so the proxy exposes the native Responses, Anthropic Messages, Gemini, Chat, embeddings, and image surfaces without Xingchi session filtering or history compaction; only the `/omniai/codex/v1` facade converts Chat Completions.
- OmniAi model catalogs join the `sync_models.py` automation alongside the primary, Xingchi, FreeGG, ExosAI, OpenMinds, and TurboRouter catalogs.

### Changed

- Model synchronization now refreshes context limits and reasoning controls for models that already exist in client configurations, not only new models. Provider catalogs take priority; exact `models.dev` reference metadata fills gaps, and unknown values stay unchanged.
- `client_json.render()` accepts explicit `replace_paths` so sync can replace authorized model subtrees while preserving all surrounding text, comments, and formatting.

### Upgrade notes

Keep `.env` and restart the proxy worker. The OmniAi namespace is inert until `OMNIAI_API_KEY` is set or a client sends its own OmniAi key. Check that `/_health` reports version `1.19.0`.
See the [release notes](docs/releases/v1.19.0.md#upgrade).

## 1.18.0 - 2026-12-16

### Added

- TurboRouter provider namespace at `/turborouter/v1` with `TURBOROUTER_API_KEY` fallback, `/turborouter/<model>` picker routing, dashboard discovery, and model-sync destinations for OpenCode and OMO. TurboRouter is a New API gateway, so the full FreeGG surface applies: native Responses, Anthropic Messages, Gemini, embeddings, media, and audio, with Chat Completions converted to Responses.
- TurboRouter model catalogs join the `sync_models.py` automation alongside the primary, Xingchi, FreeGG, ExosAI, and OpenMinds catalogs.

### Upgrade notes

Keep `.env` and restart the proxy worker. The TurboRouter namespace is inert until `TURBOROUTER_API_KEY` is set or a client sends its own TurboRouter key. Check that `/_health` reports version `1.18.0`.
See the [release notes](docs/releases/v1.18.0.md#upgrade).

## 1.17.0 - 2026-12-16

### Added

- OpenMinds provider namespace at `/openminds/v1` with `OPENMINDS_API_KEY` fallback, `/openminds/<model>` picker routing, dashboard discovery, and model-sync destinations for OpenCode and OMO. Chat Completions are converted locally to OpenMinds' streaming-only Responses API; non-streaming chat clients receive one buffered JSON completion.
- OpenMinds model catalogs join the `sync_models.py` automation alongside the primary, Xingchi, FreeGG, and ExosAI catalogs.

### Fixed

- Model synchronization retries the local health check for up to 30 seconds on transport failures, so a scheduled run no longer fails outright while the proxy worker is restarting.
- The terminal dashboard no longer freezes after opening the Models view. Provider labels are derived from the discovery catalog, the Models view accepts provider keys `1`-`6`, and the monitor loop logs render, probe, and input faults to `logs/proxy.log` instead of exiting without a trace.

### Upgrade notes

Keep `.env` and restart the proxy worker. The OpenMinds namespace is inert until `OPENMINDS_API_KEY` is set or a client sends its own OpenMinds key. Check that `/_health` reports version `1.17.0`.
See the [release notes](docs/releases/v1.17.0.md#upgrade).

## 1.16.0 - 2026-12-14

### Added

- Opt-in content-policy rewrite on the primary Responses path and translated primary Chat. With `PROXY_CONTENT_REWRITE_ENABLED=1`, a pre-commit policy rejection is retried with rephrased user text up to `PROXY_MAX_REWRITE_ATTEMPTS` times.
- OpenRouter (`nvidia/nemotron-3.5-super-vl:free` by default) is the primary rewrite engine when `OPENROUTER_API_KEY` is set, with an optional fallback model. Without a key, the deterministic local rewrite in `prompt_rewrite.py` is used.
- Rewrite attempts escalate: the first attempt rephrases only the last user message, later attempts widen to all user messages and increase abstraction.
- `/_health` reports `content_rewrite_enabled`, `content_rewrite_max_attempts`, and `content_rewrite_openrouter_configured`; `/_stats` counts `content_rewrites_applied` and `content_rewrite_successes`.

### Improved

- Policy detection covers `content_policy`, `policy_violation`, and `sensitive_content` codes plus flagged/prohibited/unsafe-content messages, in classification and request telemetry.
- Rewrites preserve message structure: system, developer, assistant, and tool items stay unchanged, and images and other non-text parts survive.
- Model synchronization gives the full ChatGPT Desktop/Codex catalog a 90-second read timeout, reports skipped pickers with a reason, and prints the listed-model count for the picker catalog.

### Fixed

- Long prompts are no longer truncated by the rewrite engine's fixed 512-token reply cap, and refused or truncated rewrite replies are rejected instead of being forwarded as the new prompt.
- The desktop picker no longer fails silently when its catalog is unavailable, empty, or requires Python 3.11+.

### Upgrade notes

Keep `.env` and restart the proxy worker. The rewrite stays disabled until `PROXY_CONTENT_REWRITE_ENABLED=1` is set; native provider relays are not rewritten. Check that `/_health` reports version `1.16.0`.
See the [release notes](docs/releases/v1.16.0.md#upgrade) and [content-policy rewrite](docs/configuration.md#content-policy-rewrite).

## 1.15.0 - 2026-12-14

### Added

- `sync_models.py` adds compatible models to OpenCode, OMO, Claude Code, and the shared ChatGPT desktop and Codex catalog.
- The script previews changes by default. `--apply` backs up each changed file and replaces it atomically.
- The [client guide](docs/clients.md#sync-models-from-the-proxy) covers compatibility, optional repairs, and six-hour updates with OpenCode Automations.

### Improved

- Dashboard cost estimates use standard API rates for 127 reference models and 37 aliases. Custom rates still take precedence.
- Estimates account for context tiers, effective dates, cache lifetimes, and reported usage from earlier attempts.
- GPT Image and Gemini image estimates use separate token rates. Missing rates or required usage details show `price unavailable`.

### Fixed

- ExosAI Chat now sends one positive `max_tokens` value for supported JSON requests, including gzip and deflate requests.
- Explicit HTTP `429` quota messages now log `quota_or_billing` even when the provider returns a conflicting content policy code.

### Upgrade notes

Keep `.env` and restart the proxy worker. Client synchronization is optional and requires an existing local connection.
See the [release notes](docs/releases/v1.15.0.md#upgrade).

## 1.14.1 - 2026-12-11

### Improved

- Removed the `UI motion` caption from the dashboard header while retaining the animated ribbon and motion controls.

### Upgrade notes

Restart the selected proxy worker after updating to load the header change and shared version `1.14.1`.
See the [release notes](docs/releases/v1.14.1.md).

## 1.14.0 - 2026-12-11

### Added

- Provider model discovery with refresh and search in the Models view.
- Active request details with estimated USD cost and average output tokens per second on the Dashboard and Sessions pages. TPS includes waiting and retries, distinguishes rough estimates from provider usage, and works without a configured price.
- Provider-wide pricing overrides with `provider/*`, exact model overrides, and an `inferred price` label for estimated rates.
- An optional process-wide request cap through `PROXY_MAX_CONCURRENT_REQUESTS`. Streaming requests hold their slot until cleanup; the default `0` leaves the cap disabled.

### Improved

- A compact TUI wordmark, selected tabs, smooth tab transitions, animated motion ribbon, busy indicators, and route tracks for active providers, with motion at up to 30 frames per second.
- A 60-second traffic chart with current, duration-weighted average, and peak requests per second, measured independently of animation and health polling.
- Terminal resizing, narrow layouts, light and dark terminal themes, `NO_COLOR`, and motion pause controls.
- Windows launchers check the configured concurrency cap before reusing an existing listener.
- The console test reader handles continuous animation output in chunks and enforces its existing timeout while output is arriving.

### Upgrade notes

Restart the selected proxy worker after updating. The TUI, both apps' health responses, and OpenAPI metadata use the shared version `1.14.0`.
Keep `.env` and provider credentials. Custom pricing remains optional; configure account-specific rates with `PROXY_MODEL_PRICING`.
See the [dashboard guide](docs/windows-service.md#dashboard-pages) and [release notes](docs/releases/v1.14.0.md).

## 1.13.0 - 2026-12-03

### Improved

- Provider-aware request logs record starts, retries, terminal outcomes, and correlation IDs. The dashboard also has a compact log view.
- `/_stats` includes provider outcome counts. `/_health` reports the request log format version.
- Grouped startup summaries with aligned provider paths, key sources, runtime settings, and diagnostics.
- Clearer Windows launcher messages and logon task preview.
- A quick start in the README and a sample startup summary in the Windows service guide.
- The default launcher serves Responses, Chat Completions, and provider APIs together on port `8789`; the standalone Responses entry point also defaults to that port.
- The TUI identifies the unified listener, shows the shared release version, and lists its primary and provider routes.

## 1.12.2 - 2026-12-01

### Fixed

- Xingchi's standard and Antigravity Messages and token-count routes no longer apply the proxy's User-Agent override or session filtering. They preserve the actual caller's client headers and native payload, apart from a requested provider-qualified model rewrite.
- Documented how to use the real Claude Code runtime in OpenCode and OMO on the same combined listener as the other providers.

### Upgrade notes

Restart the proxy to load v1.12.2. On Claude Code-only accounts, use Claude Code or one of the documented runtime adapters instead of a raw Messages client. This release does not change Xingchi model eligibility or fix an upstream `503`.
See the [client setup](docs/clients.md#claude-code-only-xingchi-keys) and [release notes](docs/releases/v1.12.2.md).

## 1.12.1 - 2026-12-01

### Fixed

- Xingchi Messages, token counting, and the Antigravity model catalog prefer `XINGCHI_ANTHROPIC_API_KEY` when configured. GPT, Responses, and other Xingchi routes keep using `XINGCHI_API_KEY`.
- Shared-key setups continue to work without the new variable. Credentials supplied explicitly to native routes still take priority.

### Upgrade notes

If Xingchi issued a separate Claude key, add it to the private `.env` or the Windows user environment as `XINGCHI_ANTHROPIC_API_KEY`, leave `XINGCHI_API_KEY` unchanged, and restart the proxy.
See the [client setup](docs/clients.md#xingchi-claude-in-opencode-omo-and-claude-code) and [release notes](docs/releases/v1.12.1.md).

## 1.12.0 - 2026-12-01

### Added

- Provider-qualified Anthropic routing on root `/messages`, `/v1/messages`, and their `count_tokens` subpaths in both proxy modes. Token counting requires support from the selected provider.
- `xingchi/<model>` selects the standard Xingchi endpoint; `xingchi/antigravity/<model>` selects Antigravity explicitly. Messages SSE remains native.
- Setup instructions for OpenCode, OMO, and Claude Code.

### Behavior

Root aliases use the selected provider's proxy-side key. With `X-Proxy-Model-Routing: 1`, undecodable requests or those without a supported provider-qualified model fail locally. Unmarked unqualified requests keep the primary route.

### Upgrade notes

Restart the proxy to load v1.12.0. Set `XINGCHI_API_KEY` on the proxy and use the exact catalog ID for the desired endpoint.
See the [client setup](docs/clients.md#xingchi-claude-in-opencode-omo-and-claude-code) and [release notes](docs/releases/v1.12.0.md). Catalog listings and mock routing tests do not establish live model access.

## 1.11.0 - 2026-11-28

### Added

- Native ExosAI routes under `/exosai` for Chat, Responses, Anthropic Messages, image generation, models, and the public catalog.
- Separate `EXOSAI_UPSTREAM` and `EXOSAI_API_KEY` settings, `exosai/<model>` picker aliases, and ExosAI catalog labels.
- ExosAI client examples, startup output, health data, key redaction, and updater compilation checks.

### Behavior

ExosAI Chat stays native and uses one upstream attempt. Errors and retry hints remain available to the client.
Other providers keep their existing retry and conversion policies.
ExosAI compaction and token-count routes are excluded from the allowlist.

### Upgrade notes

Restart the proxy to load v1.11.0. Configure an ExosAI key separately from existing provider keys.
Use native Chat in OpenCode. Verify ExosAI model Responses support before selecting it in ChatGPT/Codex.
Regenerate provider-labelled catalogs to add ExosAI, then remove choices the provider does not support.

## 1.10.0 - 2026-11-28

### Removed

- OmniAi and Moyuu relays, fallback keys, picker entries, and client examples.
- Requests to the retired routes return `404`. Old picker aliases return `400 unsupported_provider`.

### Fixed

- Optional local Xingchi compaction can continue long requests without a separate summary call.
- If a model summary returns `403`, the error gives the local compaction setting.

### Upgrade notes

Restart the proxy to load v1.10.0. Remove OmniAi and Moyuu from client settings and regenerate any provider-labelled catalog.
If Xingchi rejects a summary request, set `XINGCHI_CONTEXT_COMPACTION=local` with `XINGCHI_SESSION_FILTER_MODE=2`.
Local compaction uses text excerpts for older history. Recent turns and the client's saved history stay intact.

## 1.9.0 - 2026-11-26

### Added

- Native Moyuu routes under `/moyuu`, with an isolated `MOYUU_API_KEY` fallback and `MOYUU_UPSTREAM` setting.
- Moyuu picker aliases such as `moyuu/gpt-6.1-sol`, catalog labels, and a provider-specific compaction fingerprint.
- Moyuu OpenCode and Codex examples, configuration rows, and provider notes recording public route probes.
- Automatic Xingchi history summaries in mode `2`, before the 100-turn payload limit.
- Optional `XINGCHI_USER_AGENT` override for native, converted Chat, and history summary requests.

### Improved

- FreeGG and Moyuu share one New API route allowlist instead of separate copies.
- Relay labels and generated catalog labels read from the single provider registry.
- Startup output, health, key redaction, launcher credential loading, and the updater module set include Moyuu.
- Xingchi session rotation counts every upstream send, including summaries and retry attempts.
- Session aliases include OpenCode and normalized Codex headers, with counters isolated by upstream credentials.

### Fixed

- Summary requests use bounded chunks instead of sending an oversized history back to the same 100-turn guard.
- Streaming metadata has a separate 16 MiB response limit from the 256 KiB summary-text limit.
- Empty, failed, incomplete, oversized, and turn-limit notice summaries are rejected instead of replacing history.
- The updater compiles `xingchi_context.py` before an update becomes active.

### Upgrade notes

Both modes now report `1.9.0`. Restart the proxy service so workers load all new modules and settings.
Preserve `.env`; add `MOYUU_API_KEY` only when you want a proxy-side Moyuu fallback.
Moyuu Chat Completions are converted to Responses, matching the existing New API policy.
Regenerate a provider-labelled catalog to add Moyuu picker entries; existing model IDs stay valid.
Moyuu responses input-token counts, Anthropic token counts, and Gemini `countTokens` are not exposed.

Xingchi history summaries require `XINGCHI_SESSION_FILTER_MODE=2`; the default remains `0`.
Each uncached summary chunk uses an additional model request. Summaries can omit older details.
For `403 client_not_allowed`, configure a versioned client identifier, such as `XINGCHI_USER_AGENT=opencode/2.4.2`.
Keep valid provider credentials; the header override does not change account or model permissions.

## 1.8.0 - 2026-11-22

### Added

- Native OmniAi routes, isolated authentication, and Sub2API compatibility paths.
- Provider-qualified model routing for Responses, Chat, compaction, and supported input-token counts.
- Provider-labelled desktop catalogs with hidden legacy IDs and provider-specific compaction fingerprints.
- Optional Xingchi metadata filtering and 88-request session-header rotation.
- A shared release version used by both proxy modes and startup diagnostics.
- Client examples and focused guides for providers, desktop setup, configuration, reliability, and Windows supervision.

### Improved

- Native relay retries now include eligible `500`, `502`, `503`, and `504` failures.
- Primary recovery recognizes maintenance-related errors before response commitment.
- Cross-provider picker choices remove unrelated credentials and require the selected provider's key.
- Encoded picker requests fail locally when required decoding is unavailable.
- Startup output lists all providers once and no longer warns about normal system-Python or client-key use.
- The updater's compilation set includes all provider, routing, catalog, and startup modules.
- Generated catalog output is atomic; source metadata and temporary files are kept out of publication paths.

### Upgrade notes

Both modes now report `1.8.0`, replacing their different legacy component-version strings.
Restart old workers to load the new modules; re-running the launcher can reuse an existing process.
Preserve `.env`. The built-in body-limit fallback remains 20 MiB; the example sets 1 GiB.
Session filtering is disabled unless explicitly enabled.
Picker aliases need a generated full Codex catalog, not a plain list of model IDs.
On canonical `/v1`, configure each provider's key on the proxy.
An existing matching native connection can retain its client key without sharing it with other providers.

Private client configuration, API keys, and user-specific model catalogs are not part of the release.
Model access and paid generation remain account-specific and are not established by the automated tests.

## Earlier releases

### 1.3.5 - 2026-11-20

- Persisted the local `.env` upload limit over stale inherited values.
- Set the example upload limit to 1 GiB and checked existing launcher workers for a matching limit.

See [GitHub releases](https://github.com/notg0d/dev-api-proxy/releases) for prior release notes and source archives.
