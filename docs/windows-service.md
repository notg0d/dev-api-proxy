# Windows launcher and background service

Use `start-proxy.ps1` for interactive or headless Windows startup.
Use `install-autostart.ps1` to register a task at user logon.
These scripts do not start the gateway before logon or provide a system-wide public service.

## Modes

| Mode | Worker | Default port | Scheduled-task name |
| --- | --- | --- | --- |
| `responses` | `proxy.py` | `8789` | `AgentRouterCodexProxy` |
| `combined` | `chat_proxy.py` | `8789` | `AgentRouterCombinedProxy` |

The legacy task names preserve existing installations. They do not restrict which upstream or client you can use.
Combined mode is the launcher default and serves primary Responses, Chat Completions, and all native provider namespaces on port `8789`.
Responses-only mode remains available on the same port.

## Interactive startup

```powershell
.\start-proxy.ps1 -Mode combined
.\start-proxy.ps1 -Mode combined -Port 9001
.\start-proxy.ps1 -Mode combined -Verbose_
.\start-proxy.ps1 -Mode combined -NoDashboard
```

The launcher loads `.env`, resolves Python, verifies dependencies, and prints one shared startup summary.
System Python is valid when `.venv` is absent.
`-Verbose_` adds environment and dependency details.

This example uses combined mode, the limits from `.env.example`, and a Xingchi fallback key:

```text
  dev-api-proxy | combined
  ------------------------------------------------------------------------
    Version      1.16.0
    Listen       http://127.0.0.1:8789 (loopback only)
    Primary API  Responses + Chat Completions
    Transport    HTTP + SSE (no WebSockets)

  Provider routes
    Provider     Local path   Key source        Upstream
    Primary      /v1          client            https://agentrouter.org
    Xingchi      /xingchi/v1  client/fallback   https://api.xingchiapi.com
    OmniAi       /omniai/v1   client/fallback   https://sub.omniai.cc
    FreeGG       /freegg/v1   client            https://freegg.app
    ExosAI       /exosai/v1   client            https://api.exosai.tech
    OpenMinds    /openminds/v1 client           https://openminds.one
    TurboRouter  /turborouter/v1 client         https://turborouter.us.ci

  Runtime settings
    Local auth   disabled
    Limits       upload 1 GiB; SSE frame 8 MiB
    Timeouts     connect 20s; read 600s
    Xingchi      session filter: disabled (mode 0)

  Diagnostics
    Health       http://127.0.0.1:8789/_health
    Stats        http://127.0.0.1:8789/_stats
    Control      Ctrl+C
```

For a local Responses or Chat client, append its provider's **Local path** to the listen URL.
For other protocols, see [client base URLs](providers.md#client-base-urls).
`client/fallback` means the proxy has a fallback key. `client` means the client supplies the key.
The summary never prints key values.

Open the **Health** URL to confirm that the listener has started.
If local authentication is enabled, **Stats** requires an `X-Proxy-Token` header.
Press `Ctrl+C` to stop an interactive worker. If the dashboard is visible, you can also press `Q`.
The worker stops accepting connections and gives active requests up to five seconds to finish.
It cancels requests that exceed this time.

### Dashboard pages

The dashboard fills the terminal viewport and reflows when the window is resized.
The compact wordmark, selected tabs, and listener state stay above the workspace.
Wide windows add animated route tracks for providers with active requests and a larger traffic chart.
Smaller windows prioritize active models, estimated cost, and TPS with scrollable content and fixed stop controls.
Motion uses elapsed time at up to 30 frames per second: a decorative header ribbon, a gliding tab indicator,
busy-state spinners, and measured history scrolling. Updates write only changed rows.
Press `A` to pause motion, or start with `PROXY_TUI_ANIMATIONS=0`. Data and numeric values continue updating.
The decorative header ribbon does not report network health or request volume.
Terminal-default backgrounds and an ANSI focus accent work in light and dark themes. `NO_COLOR` disables color.

The traffic chart shows a 60-second window, with older measurements left and newer measurements right.
Its current, mean, and peak values are requests per second. Request deltas are divided by the actual elapsed
sampling time; `/_health` and `/_stats` are excluded. Model discovery counts as HTTP traffic.
Empty intervals have no observation.
The average is weighted by each measurement's duration. The vertical maximum is shown on the chart.

| Key | Action |
| --- | --- |
| `D` | Dashboard, traffic counters, and active model requests |
| `M` | Provider model catalogs |
| `S` | Active requests with provider, model, estimated USD cost, average output TPS, elapsed time, state, attempts, retries, and response bytes |
| `H` | Local listener health |
| `L` | Recent logs; press again for details |
| `C` | Provider routes and runtime settings |
| `1`–`5` on Models | Primary, Xingchi, Xingchi Anthropic, FreeGG, or ExosAI |
| `R` on Models | Reload the selected provider catalog |
| `/` on Models | Search model IDs; Enter finishes editing, Escape clears the filter outside editing |
| `J`/`K`, arrows, Page Up/Down | Scroll the current page |
| `A` | Pause or resume motion |
| `Q` / `Ctrl+C` | Gracefully stop the worker |

Model discovery makes read-only requests through the local provider routes using the server's loaded `.env` credentials.
It does not generate text or send provider keys from the dashboard.
Xingchi Anthropic discovery uses its separate key when configured, then the general Xingchi key.
Catalogs are cached in memory; loading, empty, missing-key, and error states are displayed explicitly.
Changing `.env` requires restarting the worker to load the new values.

Sessions are in-flight API requests in the current worker, not a persistent conversation history.
Completed, failed, and cancelled requests disappear after cleanup. Health checks and model discovery do not appear as sessions.

`TPS` is output tokens divided by elapsed request seconds, including waiting and retries; it is a request
average rather than the provider's decode speed. It includes observed output from earlier attempts.
`rough` uses four output characters per estimated token, and `usage` uses provider-reported cumulative counts.
Repeated cumulative updates replace the count rather than adding it again. Before output is seen, TPS says
`waiting for output`; it is independent of whether the model has a configured price.

### Session cost estimates

Leave `PROXY_MODEL_PRICING` empty for standard API list prices in USD per million tokens.
The Dashboard and Sessions pages show an estimate for each active request. Amounts below $0.0001 appear as `<$0.0001`.
The proxy uses a local [price table](../model_pricing.py). It makes no extra billing or token-count requests.
Model discovery updates client choices independently of this table.

| Text model | Input | Output | Cache read | Short write | Long write |
| --- | ---: | ---: | ---: | ---: | ---: |
| GPT-6.3 Astra, up to 272,000 input tokens | $8 | $40 | $0.40 | $10 | $20 |
| GPT-6.3 Astra, over 272,000 input tokens | $16 | $60 | $0.80 | $20 | $40 |
| GPT-6.2 Sol, up to 272,000 input tokens | $2 | $10 | $0.10 | $2.50 | $5 |
| Claude Opus 5.5 | $4 | $20 | $0.20 | $5 | $8 |
| Kimi K3.1 Pro Highspeed | $4 | $20 | $0.20 | $4 | $8 |
| Amazon Ergo 1.0, global | $1 | $3 | $0.03 | $1.25 | — |

For example, 100,000 uncached input tokens and 1,000 output tokens cost an estimated $0.84 on GPT-6.3 Astra.
The `list price` estimate can differ from your bill. A free gateway model can still show its manufacturer's list price.
Reseller discounts, service tiers, storage, audio, and tool charges can change the total.
The dashboard shows `price unavailable` if a model, context tier, or reported cache hit has no published rate.
For example, a gateway can still list `gpt-5.3-codex-spark` after [OpenAI retired Spark](https://developers.openai.com/codex/models/).
The proxy does not use the GPT-5.3 Codex rate for Spark.

- `rough` estimates one token per four text characters. It omits nontext input and hidden reasoning.
- `usage` uses the provider's cumulative token counts. Repeated updates replace earlier counts for the same attempt.
  Gemini output includes candidate and thought tokens. OpenAI and Anthropic output totals already include reasoning tokens.
- Cache reads and writes count once. OpenAI uses 30-minute and 12-hour writes. Claude and Kimi use 5-minute and 1-hour writes.
  Reported lifetime counts take precedence. For aggregate writes, the proxy uses a supported request lifetime or the short rate.
  Claude can specify a lifetime for individual content blocks. Mixed lifetimes require separate write counts for a list price.
- The estimate includes reported usage from earlier attempts. An attempt without usage leaves the estimate marked `rough`.

#### Image token prices

The proxy uses separate text and image rates when the provider reports the required token counts.
These rates are in USD per million tokens.

| Image model | Text input | Image input | Text output | Image output |
| --- | ---: | ---: | ---: | ---: |
| GPT Image 2 and the 2.5 and 2.6 Flare and Sunburst models | $5 | $8 | — | $30 |
| Gemini 2.5 Flash Image | $0.30 | $0.30 | $2.50 | $30 |
| Gemini 3 Pro Image | $2 | $2 | $12 | $120 |
| Gemini 3.1 Flash Image | $0.50 | $0.50 | $3 | $60 |
| Gemini 3.1 Flash Lite Image | $0.25 | $0.25 | $1.50 | $30 |

For the [OpenAI Images API](https://developers.openai.com/api/reference/resources/images.md), the proxy reads `input_tokens_details` and the image output count.
It does not estimate [image cache discounts](https://developers.openai.com/api/docs/guides/image-generation.md#cached-input-pricing) from a Responses tool call.
For Gemini, the proxy uses `usageMetadata.candidatesTokensDetails` and applies the text rate to thought tokens.
Missing or inconsistent token counts can cause `price unavailable`.
The proxy skips inspection of nonstreaming JSON responses larger than 64 KiB.

#### Price sources

The table uses these published sources, reviewed in December 2026.

- [OpenAI pricing](https://developers.openai.com/api/docs/pricing.md) and [prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching.md).
  The [model cards](https://developers.openai.com/api/docs/models.md) give additional rates, including [GPT-5.2 Codex](https://developers.openai.com/api/docs/models/gpt-5.2-codex.md) and [GPT-5.1 Codex Mini](https://developers.openai.com/api/docs/models/gpt-5.1-codex-mini.md).
- [Amazon Ergo pricing](https://aws.amazon.com/products/ergo/pricing/). The proxy uses the global rate for `ergo-1.0` and the US rate for `us.amazon.ergo-1.0`.
  Cache writes have a 30-minute lifetime.
- [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing.md) and [prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching.md). Haiku 5.5 uses the higher tier above 100,000 input tokens.
- [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing), [model redirects](https://ai.google.dev/gemini-api/docs/deprecations), and [caching](https://ai.google.dev/gemini-api/docs/caching).
  Gemini 3.6 and 3.8 Flash promotional rates end on December 31, 2026.
  From January 12, 2027, the Gemini 4 rate for reported writes is 1.25 times the input rate.
- [DeepSeek pricing](https://api-docs.deepseek.com/quick_start/pricing). Peak rates apply on weekdays from 01:00 to 04:00 and 06:00 to 10:00 UTC.
  The local holiday table excludes Chinese public holidays for 2026 and 2027. Update it for later years.
- [Grok 4.5](https://docs.x.ai/developers/models/grok-4.5.md), [4.6](https://docs.x.ai/developers/models/grok-4.6.md), and [4.7](https://docs.x.ai/developers/models/grok-4.7.md). The higher tier starts at 200,000 input tokens.
- [Kimi pricing](https://platform.kimi.ai/docs/pricing/chat) and [cache lifetimes](https://platform.kimi.ai/docs/guide/context-caching.md).
- [Alibaba Cloud Model Studio](https://www.alibabacloud.com/help/en/model-studio/model-pricing) and [context caching](https://www.alibabacloud.com/help/en/model-studio/context-cache).
  Qwen 3.8 uses International rates. For 27B, implicit reads cost 20% of the input rate and explicit reads cost 10%.
  For 2.4T, Alibaba directs customers to the console for cache-read prices. Requests with reported hits show `price unavailable`.
- [Tinker Serving](https://tinker-docs.thinkingmachines.ai/tinker/serverless.json) lists production rates for Inkling 2 Small and Mini.
  The proxy excludes first-generation Inkling Small because its [sampling prices](https://tinker-docs.thinkingmachines.ai/tinker/models/models_and_pricing/) apply to training.
- [Z.AI](https://docs.z.ai/guides/overview/pricing.md), [MiniMax](https://platform.minimax.io/docs/guides/pricing-paygo.md), and [Mistral](https://docs.mistral.ai/llms/inference/pricing/llms.txt).

### Custom prices

To use a flat rate, set `PROXY_MODEL_PRICING` in `.env`. This example uses USD per million tokens.

```dotenv
PROXY_MODEL_PRICING={"freegg/custom-model":{"input":1,"output":3},"exosai/example:free":{"input":0,"output":0}}
```

The proxy checks `provider/model`, `provider/*`, the plain model ID, then the built-in rates, in that order.
Only a final `/*` has wildcard meaning; model names otherwise match exactly.
Use `primary` for AgentRouter, `xingchi-anthropic` for `/xingchi/antigravity/`, or `xingchi`, `omniai`, `freegg`, `exosai`, `openminds`, and `turborouter` for their respective routes.
Set `input` and `output` to finite, nonnegative rates. Optional `cache_read` and `cache_write` default to `input`.
Custom rates apply to all input sizes, cache lifetimes, and times of day.
Optional `inferred: true` labels the rate as `inferred price` in the active-session estimate.
Zero is a valid configured rate. Invalid configuration shows `invalid pricing config` without logging the configuration value.
Restart the worker after changing `.env`.

### Network access

Python defaults to loopback. For a controlled LAN deployment:

```powershell
.\start-proxy.ps1 -Mode combined -BindHost 0.0.0.0
```

Configure `PROXY_AUTH_TOKEN` before a non-loopback launch.
Restrict access with a firewall and use TLS before sending credentials across the network.

## Existing listeners

The launcher checks identity, listen address, API capabilities, and upload limit before reusing a worker.
A matching worker is left running.
A stale upload limit or unrelated listener produces a conflict message, not forced replacement.

Re-running the launcher does not reload edited Python files into an existing worker.
Wait for requests to finish, stop that worker from its original terminal, then start it again.

## Headless startup

```powershell
.\start-proxy.ps1 -Mode combined -Background
```

This starts `service.py` through `pythonw.exe`. The launcher reports the result of its health check.
The supervisor starts a headless Uvicorn worker and restarts it after failures with bounded backoff.
Keys in the launching terminal do not stop a detached worker. Stop the supervisor, not only its worker.
It preserves the selected mode, host, and port across its own restarts.
Repeated rapid failures eventually stop the supervisor.

The Python supervisor uses `logs/service.pid` and `logs/proxy.log`.
The log contains the startup summary as plain text.
Both modes currently use these filenames; each still has its own worker and in-memory retry state.
Do not rely on a single PID file to distinguish two simultaneous supervisors.

`-Service` runs the PowerShell supervision loop with file logging instead of normal console output.
It differs from the detached Python supervisor used by `-Background`.

## Logon tasks

```powershell
.\install-autostart.ps1 -Mode combined
.\install-autostart.ps1 -Mode combined -NoAutoUpdate
.\install-autostart.ps1 -Mode combined -WhatIf_
```

The task runs as the current user with an interactive, limited principal.
The default logon delay is eight seconds.
`-WhatIf_` previews the task name, schedule, listen URL, and command without registering or starting a task.
Installation replaces an existing task with the same name and starts the new task immediately.
Use `-TaskName` for a distinct task and `-Port` for a custom listener.

To remove it:

```powershell
.\uninstall-autostart.ps1 -Mode combined
```

Removal stops and unregisters the selected task.
The script stops the listener only after a matching health probe.
It leaves unrelated listeners alone.
`-KeepRunning` skips explicit listener cleanup, but the task-removal step still stops the selected scheduled task.

### Migrate an older Responses task

An existing logon task retains its saved mode and port when source files are updated.
To replace the former default Responses task on port `8788` with the combined listener on `8789`:

```powershell
.\uninstall-autostart.ps1 -Mode responses -TaskName AgentRouterCodexProxy -Port 8788
.\install-autostart.ps1
```

Use the original task name and port if they were customized.
Listener cleanup requires the selected mode to match, so removing a Responses task does not stop a combined worker on `8789`.

## Logs

The interactive dashboard and supervisors write `logs/proxy.log`.
With `-NoDashboard`, interactive workers write full logs to the terminal instead.
Press **L** for recent provider activity. Press **L** again for request IDs, upstream status, and transport details.
Use **J/K** to scroll. See [request log fields](transport-reliability.md#request-logs).

```powershell
Get-Content .\logs\proxy.log -Tail 40 -Wait
```

Log rotation retains one previous file as `proxy.log.1`.
The default rotation threshold is 1,024 KiB. For supervised modes, use `-MaxLogKB` or `--max-log-kb` to change it.
Rotation is checked periodically, so the file can temporarily exceed the threshold.
The Python logger clamps its threshold to at least 64 KiB.

Review logs before sharing them. They can include model names, request identifiers, and socket diagnostics.

## Automatic updates

The Python supervisor checks for updates on startup and then every 3,600 seconds by default.
It applies only an eligible fast-forward update from the tracked branch.
Tracked local edits, detached HEAD, divergence, or fetch failures prevent application of an update.
Compilation is checked before a restart is requested.
Dependencies are synchronized only when `requirements.txt` changes.

```powershell
python updater.py --check
python updater.py --apply
```

The updater can roll back a failed compile by resetting the fast-forwarded tracked files to the previous commit.
Do not edit tracked files while an update is running; there is no exclusive filesystem lock.
`--check` fetches remote state and writes update diagnostics, but does not apply source changes.

See [Configuration](configuration.md#logs-and-automatic-updates) for update variables and [Development](development.md) for validation.
