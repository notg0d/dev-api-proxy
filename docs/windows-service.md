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
    Version      1.11.0
    Listen       http://127.0.0.1:8789 (loopback only)
    Primary API  Responses + Chat Completions
    Transport    HTTP + SSE (no WebSockets)

  Provider routes
    Provider     Local path   Key source        Upstream
    Primary      /v1          client            https://agentrouter.org
    Xingchi      /xingchi/v1  client/fallback   https://api.xingchiapi.com
    FreeGG       /freegg/v1   client            https://freegg.app
    ExosAI       /exosai/v1   client            https://api.exosai.tech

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
The ribbon is labelled `UI motion`; it does not report network health or request volume.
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

Each active request shows an estimated USD cost on the Dashboard and Sessions pages.
`rough` uses approximately one token per four text characters until provider usage arrives; reported usage replaces that estimate.
`usage` uses the token counts reported by Responses, Chat Completions, Anthropic Messages, or Gemini, including reported cache and reasoning tokens.
Amounts below $0.0001 are displayed as `<$0.0001`.

Default prices are an offline [models.dev](https://models.dev/api.json) snapshot from 2026-12-11 for OpenAI, Anthropic, and Google model IDs.
`list price` is a reference estimate; reseller rates, account discounts, service tiers, image/audio/tool fees, and cache-storage charges can differ.
Unknown model IDs show `price unavailable` rather than a zero cost. No billing or extra token-counting request is made.

To use your provider's rates, set `PROXY_MODEL_PRICING` in `.env` as a JSON object with USD prices per one million tokens:

```dotenv
PROXY_MODEL_PRICING={"freegg/*":{"input":1,"output":1},"primary/gpt-6.2-astra":{"input":8,"output":40},"primary/gpt-6.2-sol":{"input":4,"output":20},"xingchi/gpt-6.1-sol":{"input":2,"output":10,"cache_read":0.1,"inferred":true}}
```

Exact `provider/model` entries take precedence over provider-wide `provider/*` entries, then plain model entries, then the built-in snapshot.
Only a final `/*` has wildcard meaning; model names otherwise match exactly.
Provider names are `primary`, `xingchi`, `xingchi-anthropic` for the separate `/xingchi/antigravity/` namespace, `freegg`, and `exosai`.
AgentRouter uses `primary`. The example configures its supplied 6.2 Astra and 6.2 Sol prices separately.
`input` and `output` are required nonnegative finite rates; optional `cache_read` and `cache_write` default to `input`.
Optional `inferred: true` labels the rate as `inferred price` in the active-session estimate.
The example's Xingchi 6.1 Sol rates are inferred from single-model usage: 73.25M uncached input tokens at $2, 646.59K output at $10, and 47.61M cached input at $0.10 give $157.7269, compared with the reported $157.7308.
The $0.0039 difference is consistent with the displayed token counts being rounded; the aggregate does not uniquely prove the rates.
AgentRouter cache discounts were not supplied, so its cache rates default to the input price. The example also uses the input price for unreported Xingchi cache writes.
Zero is a valid configured rate. Invalid configuration shows `invalid pricing config` without logging the configuration value.
Restart the worker after changing `.env`.

Costs cover the active request, including reported usage from earlier attempts. Attempts without reported usage cannot be billed exactly and leave the estimate marked `rough`.
Rough estimates omit nontext input and hidden reasoning. Provider-reported output totals already include OpenAI/Anthropic reasoning; Gemini thought tokens are added to candidate tokens.
The snapshot's published context tiers are selected by prompt token count. Custom rates apply one flat tier.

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
