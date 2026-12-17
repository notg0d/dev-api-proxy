# dev-api-proxy

**A local API gateway for OpenCode, OMO, ChatGPT desktop, Codex, and Claude Code.**

Use one local listener for primary Responses recovery and separate Xingchi, OmniAi, FreeGG, ExosAI, OpenMinds, and TurboRouter routes.
AgentRouter is the default primary upstream. You can configure another compatible server.

[Quick start](#installation) · [Client setup](docs/clients.md) · [Provider URLs](#api-routes) · [Diagnostics](#diagnostics) · [Configuration](docs/configuration.md)

**[Release notes for v1.19.0](docs/releases/v1.19.0.md)** · [Published releases](https://github.com/notg0d/dev-api-proxy/releases)

## Installation

### 1. Install

Use Python **3.10 or newer**. Python 3.14 has been tested on Windows.
Clone the repository:

```bash
git clone https://github.com/notg0d/dev-api-proxy.git
cd dev-api-proxy
```

Create a virtual environment, install the dependencies, and create `.env` if it does not exist.

**Windows (PowerShell)**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

**macOS and Linux (Bash or Zsh)**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
if [ ! -e .env ]; then cp .env.example .env; fi
```

Keep an existing `.env`. It can contain private keys and local settings.
The Windows launcher can use system Python when `.venv` is absent.

### 2. Configure and start

Set the [provider fallback keys](#api-key) you need in `.env`, or let a direct client supply its own provider key.
Start combined mode:

```bash
python chat_proxy.py
```

On Windows, you can also use the PowerShell launcher:

```powershell
.\start-proxy.ps1 -Mode combined
```

### 3. Verify the listener

The [startup summary](docs/windows-service.md#interactive-startup) shows the listen address, provider paths, and active settings.
Open the **Health** URL shown in the summary. The default is `http://127.0.0.1:8789/_health`.
Look for `"status": "ok"`.
This confirms the local listener. It does not test provider access.

Choose a [provider URL](#api-routes) and follow the [client setup guide](docs/clients.md).

### 4. Preview new models (optional)

With the proxy running and the virtual environment active, preview new models for your existing local connections.

```bash
python sync_models.py --dry-run
```

Review the results before you use `--apply`. The script backs up each file before it replaces it.
See [client compatibility and scheduling](docs/clients.md#sync-models-from-the-proxy) for the requirements and the OpenCode Automations example.

## What it does

- Accepts Responses requests and, in combined mode, primary Chat Completions requests.
- Converts primary, Xingchi, FreeGG, OpenMinds, and TurboRouter Chat Completions requests to Responses.
- Relays ExosAI Chat, Responses, Anthropic, discovery, and image routes in their native formats.
- Keeps each native provider's routes, keys, formats, and retry state separate.
- Adds provider-labelled models to the ChatGPT desktop model picker through a generated catalog.
- [Syncs compatible models](docs/clients.md#sync-models-from-the-proxy) to existing OpenCode, OMO, Claude Code, and Codex configurations.
- [Estimates active request costs](docs/windows-service.md#session-cost-estimates) from standard API prices or your custom rates.
- Supports optional Xingchi session filtering, session-header rotation, and history compaction.
- Applies local authentication, upload limits, SSE limits, and disconnect cancellation.
- Can cap in-flight provider requests process-wide with `PROXY_MAX_CONCURRENT_REQUESTS`.
- Reports request starts, retries, and outcomes by provider.

It uses HTTP and server-sent events (SSE), not Responses WebSockets.
It cannot increase account quotas, model capacity, or upstream upload limits.
Retries can repeat accepted work and cause additional charges.

## Documentation

| Guide | Contents |
| --- | --- |
| [Providers and API routes](docs/providers.md) | Endpoints, conversion policy, authentication, and service references |
| [Desktop and CLI clients](docs/clients.md) | Client setup, model synchronization, scheduling, and key storage |
| [Configuration reference](docs/configuration.md) | Environment variables, defaults, limits, and precedence |
| [Transport reliability](docs/transport-reliability.md) | Recovery budgets, retry differences, stream ownership, and diagnostics |
| [Windows service and dashboard](docs/windows-service.md) | Launcher, dashboard controls, cost estimates, scheduled tasks, and updates |
| [Development and releases](docs/development.md) | Modules, validation, and release procedure |
| [Changelog](CHANGELOG.md) | Release changes and upgrade notes |

## API routes

| Program | Default port | Primary API |
| --- | --- | --- |
| `chat_proxy.py` (default launcher) | `8789` | Responses, Chat Completions, and provider APIs |
| `proxy.py` (standalone) | `8789` | Responses and provider APIs |

Both apps expose the same native provider namespaces and provider-model router.
Use the default combined app to serve every API from one listener.
Other permitted primary routes use buffered forwarding, not primary recovery.
See `allowed_methods()` in `request_guard.py` for the exact allowlist.
Unknown routes return `404`. Incorrect methods return `405`.

| Provider | Client base URL on port `8789` | Default upstream |
| --- | --- | --- |
| Primary | `http://127.0.0.1:8789/v1` | `https://agentrouter.org` |
| Xingchi | `http://127.0.0.1:8789/xingchi/v1` | `https://api.xingchiapi.com` |
| OmniAi | `http://127.0.0.1:8789/omniai/v1` | `https://sub.omniai.cc` |
| FreeGG | `http://127.0.0.1:8789/freegg/v1` | `https://freegg.app` |
| ExosAI | `http://127.0.0.1:8789/exosai/v1` | `https://api.exosai.tech` |
| OpenMinds | `http://127.0.0.1:8789/openminds/v1` | `https://openminds.one` |
| TurboRouter | `http://127.0.0.1:8789/turborouter/v1` | `https://turborouter.us.ci` |

The standalone `proxy.py` entry point also defaults to port `8789`. It provides Responses recovery and provider APIs, with buffered passthrough for primary Chat instead of Chat-to-Responses conversion.
For Anthropic and Gemini clients, see [protocol-specific URLs](docs/providers.md#client-base-urls).

### XingchiAPI routes

Xingchi has isolated Responses, Anthropic, Gemini, discovery, image, Codex-compatibility, and Antigravity routes.
Its Chat Completions requests are converted to Responses.
The default preserves native session headers and metadata.
Use `xingchi/<model>` or `xingchi/antigravity/<model>` on the root Anthropic Messages and token-count routes.
See [Xingchi Claude client setup](docs/clients.md#xingchi-claude-in-opencode-omo-and-claude-code).

Set `XINGCHI_SESSION_FILTER_MODE` to:

- `0`: disabled, the default.
- `1`: remove session metadata from headers, query parameters, and JSON outside protected conversation fields.
- `2`: filter metadata, rotate session headers at 88 sends, and compact history at 88 model turns.

Rotation state and summary caches are in memory, per process. Retry attempts count toward rotation.
Mode `2` compacts older context in forwarded Responses requests, including requests converted from Chat Completions.
It retains recent turns and leaves the client's saved conversation unchanged.
By default, each uncached summary chunk uses an additional model request.
If that request returns `403`, set `XINGCHI_CONTEXT_COMPACTION=local` in `.env` and restart the proxy.
Local compaction keeps bounded text excerpts and sends no summary requests. It can omit older details.
The proxy cannot increase provider quotas.
See [Xingchi session filtering](docs/providers.md#xingchi-session-filtering).

Xingchi Messages preserves the caller's `User-Agent` and session metadata.
See [Xingchi client configuration](docs/configuration.md#providers-and-authentication) and [Claude Code-only keys](docs/clients.md#claude-code-only-xingchi-keys).

### FreeGG routes

FreeGG has its own `/freegg` namespace and `FREEGG_API_KEY` fallback.
Its Chat Completions requests are converted to Responses for compatibility.
Native Anthropic, Gemini, image, audio, and other permitted routes remain available.
Responses input-token counts and Anthropic token-count routes are not exposed for FreeGG.
See [FreeGG routes](docs/providers.md#freegg).

### ExosAI routes

ExosAI has its own `/exosai` namespace and `EXOSAI_API_KEY` fallback.
Chat, Responses, Anthropic, image generation, and model discovery stay native.
Requests use one upstream attempt, with errors and retry hints preserved for the client.
Use native Chat in OpenCode and OMO. Check for streaming Responses support before selecting ExosAI in ChatGPT desktop or Codex.
Compaction and token-count routes are not exposed for ExosAI.
See [ExosAI routes and compatibility](docs/providers.md#exosai).

### OpenMinds routes

OpenMinds has its own `/openminds` namespace and `OPENMINDS_API_KEY` fallback.
It serves only Codex-style Responses, Anthropic Messages, and Gemini generation, and Responses and Messages requests must stream (`"stream": true`); the proxy preserves the upstream `400` for non-streaming native calls.
Its Chat Completions requests are converted locally to a streaming Responses request, and non-streaming chat clients receive one buffered JSON completion.
Embeddings, media, audio, input-token counts, and single-model lookups are not exposed.
See [OpenMinds routes](docs/providers.md#openminds).

### TurboRouter routes

TurboRouter has its own `/turborouter` namespace and `TURBOROUTER_API_KEY` fallback.
It runs New API, so the proxy exposes the standard Responses, Anthropic Messages, Gemini, Chat, embeddings, media, and audio surfaces, converting Chat Completions to Responses like FreeGG.
See [TurboRouter routes](docs/providers.md#turborouter).

### OmniAi routes

OmniAi has its own `/omniai` namespace and `OMNIAI_API_KEY` fallback.
It runs Sub2API, so the proxy exposes the native Responses, Anthropic Messages, Gemini, Chat, embeddings, and image surfaces without Xingchi session filtering. Only its Codex facade converts Chat Completions.
See [OmniAi routes](docs/providers.md#omniai).

### Chat Completions conversion

| Request path | Behavior |
| --- | --- |
| Primary Chat in combined mode | Convert to Responses and use primary recovery |
| Xingchi, FreeGG, or TurboRouter Chat | Convert directly to that provider's Responses endpoint |
| OpenMinds Chat | Convert to a streaming Responses request; buffer one JSON completion when the client did not ask to stream |
| Xingchi Codex-facade Chat | Convert to `/backend-api/codex/responses` |
| ExosAI Chat | Keep native Chat Completions and normalize the [output token limit](docs/providers.md#exosai) |
| OmniAi Chat | Keep native Chat Completions; the `/omniai/codex/v1` facade converts to `/backend-api/codex/responses` |

Converted output includes text, reasoning, and function calls.
Conversion does not implement every OpenAI API feature.
Native relays and converted provider Chat use different retry policies.
See the [recovery matrix](docs/transport-reliability.md#recovery-matrix).

## API key

Use a key accepted by the selected provider. Do not reuse keys across unrelated services.
Direct native routes accept `Authorization: Bearer ...`, `x-api-key`, or `x-goog-api-key`.
Without a client key, each native relay uses only its own configured fallback:

```dotenv
XINGCHI_API_KEY=your-xingchi-key
# Optional, for accounts with a separate Claude key:
# XINGCHI_ANTHROPIC_API_KEY=your-xingchi-claude-key
OMNIAI_API_KEY=your-omniai-key
FREEGG_API_KEY=your-freegg-key
EXOSAI_API_KEY=your-exosai-key
OPENMINDS_API_KEY=your-openminds-key
TURBOROUTER_API_KEY=your-turborouter-key
```

Primary forwarding preserves `Authorization` and otherwise tries `CODEX_GATEWAY_API_KEY`, then `AGENTROUTER_API_KEY`.
Keep real keys in private settings, environment variables, or private files. Never commit them.
Client processes do not automatically load the proxy's `.env`.

### Local authentication

Set `PROXY_AUTH_TOKEN` to require a separate local access token:

```text
X-Proxy-Token: your-local-token
Authorization: Bearer your-provider-key
```

The proxy removes `X-Proxy-Token` before upstream transmission.
`/_health` stays available for supervisor probes. Other permitted routes require the token when enabled.
Missing, incorrect, and duplicate local tokens return `401`.

**Keep the default loopback listener unless a firewall controls access.**
Non-loopback startup requires `PROXY_AUTH_TOKEN`.
The token does not encrypt traffic. Use TLS before transmitting credentials over a network.
Do not expose this gateway as a public service.

## Local agent configuration

### OpenCode

Use `~/.config/opencode/opencode.jsonc` for global desktop and CLI provider definitions.
Use separate provider entries for the primary, Xingchi, OmniAi, FreeGG, ExosAI, OpenMinds, and TurboRouter routes.
The model display name does not change its wire ID or provider URL.
See [OpenCode setup](docs/clients.md#opencode-desktop-and-cli) and [the example](examples/opencode.jsonc).

### Multiple providers in the desktop model picker

ChatGPT desktop can use one gateway connection with provider-qualified model IDs:

| Picker choice | Wire model sent by the client | Actual upstream model |
| --- | --- | --- |
| `Xingchi · GPT-6.1 Sol` | `xingchi/gpt-6.1-sol` | `gpt-6.1-sol` on Xingchi |
| `OmniAi · GPT-6.1 Sol` | `omniai/gpt-6.1-sol` | `gpt-6.1-sol` on OmniAi |
| `FreeGG · GPT-6.1 Sol` | `freegg/gpt-6.1-sol` | `gpt-6.1-sol` on FreeGG |
| `ExosAI · GPT-6.1 Sol` | `exosai/gpt-6.1-sol` | `gpt-6.1-sol` on ExosAI, subject to Responses support |
| `OpenMinds · GPT-6.1 Sol` | `openminds/gpt-6.1-sol` | `gpt-6.1-sol` on OpenMinds |
| `TurboRouter · GPT-6.1 Sol` | `turborouter/gpt-6.1-sol` | `gpt-6.1-sol` on TurboRouter |

The proxy routes these IDs to the selected provider. It does not merely relabel the models.
Cross-provider choices use that provider's proxy-side key, never the original connection's key.
The generated catalog retains old IDs as hidden compatibility entries and namespaces compaction fingerprints by provider.
See [ChatGPT desktop picker setup](docs/clients.md#several-providers-in-chatgpts-main-picker).

### Codex example

Codex and ChatGPT desktop share the user-level `.codex/config.toml` on Windows.
CLI profiles are separate files; they are not the desktop setup procedure.
See [direct provider setup](docs/clients.md#chatgpt-desktop-and-codex) and [CLI profiles](docs/clients.md#codex-cli-profiles).

OmniAi and Moyuu routes and model aliases are no longer supported.
Remove their provider entries from client configuration and regenerate any provider-labelled catalog.
Requests to `/omniai` and `/moyuu` return `404`; old `omniai/` and `moyuu/` model aliases return `400`.

## Session recovery

Primary Responses recovery uses supplied conversation history after a recognized cross-resource or state-reference failure.
It removes response pointers, server-minted item IDs, reasoning state, and incompatible encrypted content.
It preserves function `call_id` values and applies the primary image limit.

The proxy cannot reconstruct missing history or decrypt foreign compaction checkpoints.
Insufficient replayable history returns `400` with `recovery_history_missing`.
Native provider relays do not use this recovery pipeline or its image pruning.
The proxy does not read, edit, or delete local chat history.

## Rate limits and timeouts

Primary recovery has a shared cooldown and bounded retry count.
Xingchi and FreeGG native relays use up to two retries within an eight-second window.
ExosAI uses one attempt and returns errors without automatic retries.
Known permanent errors do not receive automatic recovery.
After client response headers, the proxy never replays text, tool calls, or the request.

A retry after accepted work can cause duplicate execution or charges.
For conservative retry behavior, set:

```dotenv
PROXY_RETRY_ON_5XX=0
PROXY_RETRY_AMBIGUOUS_ERRORS=0
```

These settings do not guarantee exactly-once execution.
See [Transport reliability](docs/transport-reliability.md) for route-specific limits and error handling.

## Proxy configuration

The built-in upload limit is **20 MiB**. `.env.example` sets **1 GiB** for local coding sessions.
The `.env` upload limit overrides an inherited value; other existing environment values take precedence.
Limits apply per request, not to total process memory or concurrent uploads.
A larger local limit cannot override an upstream limit.
See the [complete configuration reference](docs/configuration.md).

## Windows background service

```powershell
.\start-proxy.ps1 -Mode combined -Background
.\install-autostart.ps1 -Mode combined
```

The default launcher runs combined mode on port `8789`, serving Responses, Chat Completions, and the provider routes.
Responses-only mode remains available on the same port with `-Mode responses`. The supervisor writes rotating logs to `logs/proxy.log`.
Scheduled-task names retain their legacy names for compatibility.
See [Windows service setup](docs/windows-service.md).

## Diagnostics

Press **L** on the dashboard for provider activity. Press **L** again for full details. Use **J/K** to scroll.
Follow `logs/proxy.log` for the file output from a dashboard or background worker.
Use `X-Proxy-Request-Id` from a response to find its start, retries, and final outcome.
See [how to read request logs](docs/transport-reliability.md#request-logs).

```powershell
(Invoke-RestMethod http://127.0.0.1:8789/_health).request_log_version
(Invoke-RestMethod http://127.0.0.1:8789/_stats).provider_outcomes
Get-Content .\logs\proxy.log -Tail 20 -Wait
```

Supply `X-Proxy-Token` for `/_stats` when local authentication is enabled.
`request_log_version: 1` confirms the running worker has provider-aware logs.
`provider_outcomes` counts completed request outcomes by provider since the worker started.

| Symptom | Next action |
| --- | --- |
| `429` with `origin=upstream` | Use the provider and reason in the log. Honor `Retry-After` if present. |
| ExosAI `429` with `reason=quota_or_billing` | Check the [provider limits and error code](docs/providers.md#exosai) before retrying. |
| `429` with `reason=shared_cooldown` | The proxy waited on an earlier primary limit. This is not a new upstream response. |
| `503` with `reason=pool_busy` | Let active requests finish. This is a local connection limit, not an upstream quota. |
| SSE with HTTP `200` and outcome `failed` or `incomplete` | Read the terminal outcome. HTTP headers alone do not show whether the stream succeeded. |
| Local `413` | Check `PROXY_MAX_BODY_BYTES` and request size |
| Upstream `413` | Shorten history, reduce images, or compact client-side; the service controls its own limit |
| `provider_api_key_missing` | Configure the selected provider's fallback key on the proxy |
| `xingchi_context_compaction_failed` with HTTP `403` | Set `XINGCHI_CONTEXT_COMPACTION=local` and restart the proxy |
| Other `xingchi_context_compaction_failed` errors | Retry `/compact` or start a new session; the client's saved history remains unchanged |
| New feature absent from health | Stop the old worker and restart it; the launcher can reuse an existing process |
| Model absent or unauthorized | Check the client credential source and account model access |
| Interrupted stream | Review the cause; delivered output is not replayed |
| ChatGPT `Connection for host ID local not found` | Inspect desktop launch logs; this is an internal app-host error, not a provider URL |

## Tests

```powershell
python -m unittest discover -s tests -v
.\tests\test_launchers.ps1
```

The tests use mock upstreams and temporary loopback servers, not paid model requests.
See [Development and releases](docs/development.md) for validation and publication steps.

## Updating

Wait for active requests to finish before stopping the proxy.
Update a clean checkout, preserve `.env`, then restart the selected proxy mode.
Restart ChatGPT desktop after changing its provider or catalog configuration.
OpenCode watches configuration files; a config change alone does not require a service restart.
See [v1.19.0 upgrade notes](docs/releases/v1.19.0.md#upgrade).
