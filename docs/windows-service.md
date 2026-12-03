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
