# Desktop and CLI client setup

Run the proxy before using a client. The examples use combined mode on port `8789`.
Choose models available to the selected provider account.
The example model names do not establish access, prices, or token limits.

## Sync models from the proxy

Use `sync_models.py` to add compatible models and refresh metadata in existing local connections.
The script keeps agent selections, defaults, credentials, comments, and unrelated settings.
It refreshes context limits and known reasoning controls for models that already exist.
It reports OpenCode agent selections outside the current free ExosAI catalog and leaves them in place.

1. Start the proxy and configure its provider keys. The script uses `http://127.0.0.1:8789` by default.
2. If the proxy requires local authentication, set `PROXY_AUTH_TOKEN` in the environment that runs the script.
3. From the repository root, preview the changes. Use `--port` for a different loopback port.

   ```powershell
   .\.venv\Scripts\python.exe .\sync_models.py --dry-run
   ```

4. Review the counts and skipped catalogs. Apply the changes, then run another preview.

   ```powershell
   .\.venv\Scripts\python.exe .\sync_models.py --apply
   .\.venv\Scripts\python.exe .\sync_models.py --dry-run
   ```

After a successful update, the second preview should report `0 file changes, 0 client errors` if the catalogs are unchanged.
Check the per-client lines too. The script skips missing files and connections that do not match the local proxy.
Discovery uses metadata requests through the proxy. It does not follow redirects or send upstream credentials from the script.
An unavailable catalog does not prevent updates from other catalogs. If all catalogs fail, the script exits without changes.
Provider catalogs take priority for context and reasoning metadata. The ExosAI catalog supplies metadata for existing paid models but does not add them.
The script uses exact model matches from models.dev when a provider catalog omits metadata. Unknown values stay unchanged.
The Codex desktop picker needs its Codex metadata catalog. If that catalog is unavailable, the script skips the picker.

| Client | Files under the home directory | Selection rules |
| --- | --- | --- |
| OpenCode | `.config/opencode/opencode.jsonc` and `.config/opencode/opencode.json` | Match an existing provider, package, and loopback URL. Keep provider enablement and agent selections. |
| OMO | `.omo/agent/models.json` | Match the provider, API, and loopback URL. Keep `settings.json` unchanged. |
| Claude Code | `.claude/settings.json` | Extend `modelPicker.options` for a local Messages connection with `X-Proxy-Model-Routing: 1`. |
| ChatGPT desktop and Codex | The JSON catalog selected by `.codex/config.toml` | Require an absolute path directly under `.codex`, a local Responses gateway, and the routing header. |

In OpenCode and OMO, the script checks the provider ID, API adapter, and URL together.
Use `Xingchi` for GPT models over Responses and `ExosAI` for native Chat Completions.
Use `OpenMinds` for GPT models over its streaming Responses route, and `OpenMinds-Anthropic` with the `anthropic-compatible` package and base `http://127.0.0.1:8789/openminds` for Messages. OpenMinds Chat conversion is covered by the `OpenMinds` destination only when that provider uses the Responses package; a chat-package provider at `/openminds/v1` also works because conversion is local.
Use `TurboRouter` for GPT models over Responses, `TurboRouter-Anthropic` with the `anthropic-compatible` package and base `http://127.0.0.1:8789/turborouter` for Messages, and `TurboRouter-Chat` with the chat package for TurboRouter's chat-tagged models, whose catalog carries no Responses capability metadata.
Use `OmniAi` for GPT models over Responses and `OmniAi-Anthropic` with the `anthropic-compatible` package and base `http://127.0.0.1:8789/omniai` for Messages.
For Xingchi Antigravity, use `Xingchi-Anthropic` with the routing header or an existing [Claude Code adapter](#claude-code-only-xingchi-keys).
For ExosAI, it requires `access.billing_mode` set to `free` and Chat support with streaming enabled or unspecified.
New ExosAI entries in OpenCode V2 and OMO use a positive output limit of at most 32,000 tokens.

The desktop picker requires Python 3.11 or later and the `codex` CLI on `PATH`.
The script matches Responses models to full definitions from `/xingchi/backend-api/codex/models`.
It keeps minimum client versions and validates the staged catalog with `codex app-server --print-startup-config`.
New entries use HTTP. ExosAI must advertise both `responses` and `responsesStreaming` for a new picker entry.
Existing choices can remain visible after a provider withdraws support.
Restart ChatGPT desktop after a catalog change. A successful startup check does not confirm access to a model.

With `--apply`, each changed file gets a sibling `.bak-<UTC timestamp>` backup before atomic replacement.
Protect backups like the original files. To undo a change, restore the corresponding backup after checking for later edits.
Use `--repair` only to correct known OMO labels, the OMO ExosAI client header, and missing OpenCode output limits.
Preview repairs with `--dry-run --repair` before using `--apply --repair`.

### Schedule with OpenCode Automations

Create one **shell** action in the proxy project. Use absolute paths to the virtual environment and the script.
For a checkout at `C:\dev\dev-api-proxy`, use this command.

```powershell
C:\dev\dev-api-proxy\.venv\Scripts\python.exe C:\dev\dev-api-proxy\sync_models.py --apply
```

Set the cron expression to `0 0,6,12,18 * * *` and the time zone to `Asia/Kolkata` for six-hour updates.
Keep the proxy available at each scheduled time. The shell action runs without a model session.
Check the last output for skipped catalogs, changed files, and client errors.
Pause the automation before restoring a backup if the next run would add the same models again.

## OpenCode desktop and CLI

OpenCode desktop and CLI use the same global provider configuration:

```text
~/.config/opencode/opencode.jsonc
```

Use the current V2 `providers`, `package`, `settings`, and `models` fields.
See [the complete example](../examples/opencode.jsonc).

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "providers": {
    "Xingchi": {
      "name": "Xingchi (local proxy)",
      "package": "@opencode/ai/providers/openai-compatible/responses",
      "env": ["XINGCHI_API_KEY"],
      "settings": {
        "baseURL": "http://127.0.0.1:8789/xingchi/v1",
        "transport": "http",
        "encoding": "none",
      },
      "headers": { "X-Proxy-Token": "{env:PROXY_AUTH_TOKEN}" },
      "models": {
        "gpt-6.1-sol": { "name": "Xingchi · GPT-6.1 Sol" },
      },
    },
  },
}
```

Connect the provider through the desktop's provider settings or `/connect`, then use the main model picker.
A model's map key is its selectable ID. Its `name` is only the display label.
Keep separate provider definitions for separate native URLs and credentials.

For Responses, use `@opencode/ai/providers/openai-compatible/responses`.
For Chat Completions, use `@opencode/ai/providers/openai-compatible`.
The proxy converts primary, Xingchi, FreeGG, OpenMinds, and TurboRouter Chat requests to Responses.
OmniAi Chat stays native; only its `/omniai/codex/v1` facade converts Chat to the Codex Responses endpoint. See [OmniAi routes](providers.md#omniai).
OpenMinds conversion always streams upstream; see [OpenMinds routes](providers.md#openminds).
ExosAI Chat stays native. Use `@opencode/ai/providers/openai-compatible` with `http://127.0.0.1:8789/exosai/v1`.
The example includes a separate `ExosAI` provider with its own `EXOSAI_API_KEY` source.

For FreeGG Anthropic, use `@opencode/ai/providers/anthropic-compatible` and `/freegg/v1` as the package base.
It sends `/messages` relative to that base.
The proxy also accepts the unversioned `/freegg/messages` alias.
Use the API path convention required by your client package.

### Key sources

OpenCode supports saved provider accounts, server environment variables, and configuration references.
If you set a key in V2 configuration, use `settings.apiKey`, not a top-level provider `apiKey`.
Prefer references over literal keys:

```jsonc
"settings": {
  "baseURL": "http://127.0.0.1:8789/freegg/v1",
  "apiKey": "{env:FREEGG_API_KEY}"
}
```

For a private key file containing only the key, without a trailing newline:

```jsonc
"apiKey": "{file:~/.secrets/freegg.key}"
```

Do not reference an entire TOML or JSON configuration as a key file.
It would substitute the whole file, not one credential field.
Omit an explicit `settings.apiKey` when a saved OpenCode connection should supply the credential.
Do not overwrite that connection with an unresolved empty environment substitution.

Config files are watched. A provider-config edit alone does not require restarting the OpenCode service.
Use `/reload` if a full configuration reload is needed.
Environment changes must reach the service process; changing a terminal's environment does not update a running desktop service.
Use OpenCode's supported credential and service-environment controls, not direct database edits.

References: [OpenCode providers](https://opencode.ai/docs/providers), [configuration](https://opencode.ai/docs/config), and [credential storage](https://opencode.ai/docs/cli/providers).

## OMO Responses

In `~/.omo/agent/models.json`, keep separate providers with `api: "openai-responses"`.
Use `baseUrl: "http://127.0.0.1:8789/v1"` for the primary server.
Use `baseUrl: "http://127.0.0.1:8789/xingchi/v1"` for Xingchi.
A model can have the same name in both providers. The selected route determines which provider receives the request.
See [the request log](transport-reliability.md#request-logs) to verify the actual provider and upstream host.

For ExosAI, use `api: "openai-completions"` and `baseUrl: "http://127.0.0.1:8789/exosai/v1"`.
Set a positive `maxTokens` value on each model. See [ExosAI limits and quota errors](providers.md#exosai).

## Xingchi Claude in OpenCode, OMO, and Claude Code

Check `/xingchi/v1/models` for the standard catalog and `/xingchi/antigravity/v1/models`
for the Antigravity catalog. A listed model does not guarantee inference access with your key.
Use the exact provider ID, including any effort suffix. Do not substitute one Opus version for another.

For the root Messages paths, configure `XINGCHI_ANTHROPIC_API_KEY` on the proxy if
Xingchi issued you a separate Claude key, then restart the worker. Leave `XINGCHI_API_KEY`
as the GPT key; it also covers Messages if both APIs use one shared key.
Use `xingchi/<model>` for the standard endpoint or `xingchi/antigravity/<model>` for Antigravity.
A client that requires an Anthropic credential can use the placeholder `local-proxy`: the
proxy strips client credentials for root aliases and uses its own Xingchi key. Use only a
loopback listener for this setup, and send `X-Proxy-Token` separately if local auth is enabled.

| Client | Configuration and base URL | Model field |
| --- | --- | --- |
| OpenCode V2 | Add a separate `providers` entry with `package: "@opencode/ai/providers/anthropic-compatible"` and `settings.baseURL: "http://127.0.0.1:8789/v1"`. Set `settings.apiKey` to the loopback placeholder. | Set the model's `modelID` to the qualified ID; keep the picker key short. |
| OMO | Add a separate provider in `~/.omo/agent/models.json` with `api: "anthropic-messages"` and `baseUrl: "http://127.0.0.1:8789"`. Set its `apiKey` to the placeholder. | Set each model's `upstreamModelId` to the qualified ID. |
| Claude Code | Set `ANTHROPIC_BASE_URL` to `http://127.0.0.1:8789` and `ANTHROPIC_AUTH_TOKEN` to the placeholder in the `env` block of `~/.claude/settings.json`. | Add rows with qualified IDs to `modelPicker.options`, or pass a qualified ID to `claude --model`. |

In all three clients, send `X-Proxy-Model-Routing: 1` so an undecodable body or an unqualified
model fails locally instead of reaching the primary endpoint. Use provider `headers` in OpenCode and OMO, or
`ANTHROPIC_CUSTOM_HEADERS: "X-Proxy-Model-Routing: 1"` in Claude Code's `env` block.
The default launcher serves both primary APIs on port `8789`.
See the [Claude Code gateway setup](https://code.claude.com/docs/en/llm-gateway-connect)
and [model configuration](https://code.claude.com/docs/en/model-config) for picker details.

### Claude Code-only Xingchi keys

`本站 Claude 模型仅支持 Claude Code 客户端使用` means Xingchi requires the Claude Code
client. The direct Anthropic adapters in the table above do not run Claude Code.
Use Claude Code itself or a client adapter that runs the real Claude Code executable.
Combined mode serves Claude Code, Responses, and Chat from the same port (`8789` by default).
Xingchi can still restrict which integrations it accepts. The proxy does not manufacture
client identity and does not rewrite the caller's User-Agent or session metadata on Xingchi Messages routes.

- **OpenCode V2:** Use the built-in [`claude-agent` provider](https://opencode.ai/docs/claude-agent).
  Add a model under `providers.claude-agent.models`, for example:

  ```json
  "xingchi-opus-5-5-medium": {
    "name": "Xingchi Opus 5.5 Medium (Claude Code)",
    "modelID": "xingchi/antigravity/claude-opus-5-5-medium",
    "settings": {
      "baseURL": "http://127.0.0.1:8789",
      "authToken": "local-proxy"
    },
    "headers": { "X-Proxy-Model-Routing": "1" }
  }
  ```

- **OMO:** Use the built-in `anthropic-subscription` provider with its Claude Agent SDK,
  not a separate provider ID with the same API type. Add a model under
  `providers.anthropic-subscription.models` in `~/.omo/agent/models.json`:

  ```json
  {
    "id": "xingchi-opus-5-5-medium",
    "name": "Xingchi Opus 5.5 Medium (Claude Code)",
    "upstreamModelId": "xingchi/antigravity/claude-opus-5-5-medium",
    "api": "claude-sdk-oauth",
    "baseUrl": "http://127.0.0.1:8789",
    "contextWindow": 200000,
    "maxTokens": 32000,
    "input": ["text", "image"]
  }
  ```

  In a dedicated shell without other Claude authentication overrides, opt in to the
  SDK's ambient connection for this session. The placeholder is not an Anthropic or Xingchi credential.

  ```powershell
  $env:ANTHROPIC_AUTH_TOKEN = 'local-proxy'
  $env:ANTHROPIC_CUSTOM_HEADERS = 'X-Proxy-Model-Routing: 1'
  $env:SENPI_CLAUDE_SDK_OAUTH_ENABLED = '1'
  $env:SENPI_CLAUDE_SDK_OAUTH_TOKEN_INJECTION = 'ambient'
  omo --provider anthropic-subscription --model xingchi-opus-5-5-medium --no-model-fallback
  ```

Keep `XINGCHI_ANTHROPIC_API_KEY` on the proxy. If local authentication is enabled, add
`X-Proxy-Token` to the adapter's local headers without placing it in shared config.
An error from Xingchi after these changes is an upstream admission decision, not proof
that the adapter sent a direct Anthropic request.

## ChatGPT desktop and Codex

The current ChatGPT desktop app uses the Codex backend.
On Windows it reads:

```text
%USERPROFILE%\.codex\config.toml
```

Native Codex uses the same user-level file.
On macOS or Linux, the default is `~/.codex/config.toml`.
WSL uses its Linux home unless `CODEX_HOME` points elsewhere.

### Separate provider definitions

Keep root settings before the first TOML table. Merge definitions without duplicating an existing table.

```toml
model = "gpt-6.1-sol"
model_provider = "xingchi"

[model_providers.xingchi]
name = "Xingchi (local proxy)"
base_url = "http://127.0.0.1:8789/xingchi/v1"
wire_api = "responses"
env_key = "XINGCHI_API_KEY"
requires_openai_auth = false
supports_websockets = false
env_http_headers = { "X-Proxy-Token" = "PROXY_AUTH_TOKEN" }

[model_providers.freegg]
name = "FreeGG (local proxy)"
base_url = "http://127.0.0.1:8789/freegg/v1"
wire_api = "responses"
env_key = "FREEGG_API_KEY"
requires_openai_auth = false
supports_websockets = false
env_http_headers = { "X-Proxy-Token" = "PROXY_AUTH_TOKEN" }

[model_providers.exosai]
name = "ExosAI (local proxy)"
base_url = "http://127.0.0.1:8789/exosai/v1"
wire_api = "responses"
env_key = "EXOSAI_API_KEY"
requires_openai_auth = false
supports_websockets = false
request_max_retries = 0
stream_max_retries = 0
capabilities = { remote_compaction = "unsupported" }
env_http_headers = { "X-Proxy-Token" = "PROXY_AUTH_TOKEN" }
```

Codex requires Responses. ExosAI documents that endpoint, but its public catalog currently marks model Responses support as false.
Verify authenticated support before using ExosAI with Codex or ChatGPT desktop.
The provider definition registers a connection; it does not establish model access.

Restart ChatGPT desktop after editing its provider configuration.
Where available, open **Settings → Model Providers** and use **Switch provider** for new chats.
Changing the configured provider ID can prevent directly resuming chats saved under another provider.
Keep existing provider IDs for routes that remain available.
If an older chat uses OmniAi or Moyuu, select a supported provider and model before you resume it.

Each provider needs its own credential.
Windows desktop apps launched from Explorer may not inherit variables set in a terminal.
Use the app's supported authentication controls, Windows user environment, or a configured credential helper.

Codex also accepts `experimental_bearer_token` in a private user-level provider definition.
That direct-key setting is discouraged; never put it in project files or published examples.
Do not combine a direct key, `env_key`, and command-backed `auth` for the same provider.
Protect private configuration, key files, and backups from other users.

References: [Windows desktop configuration](https://learn.chatgpt.com/docs/windows/windows-app) and [gateway setup](https://learn.chatgpt.com/docs/enterprise/connect-to-a-gateway).

## Several providers in ChatGPT's main picker

ChatGPT's ordinary model list belongs to its selected gateway connection.
Provider-labelled aliases let that one connection route models to different native relays.
For example, `freegg/gpt-6.1-sol` becomes `gpt-6.1-sol` on FreeGG.

### Prepare a valid source catalog

Obtain full, unqualified Codex model metadata from an existing client catalog or a compatible gateway catalog endpoint.
A plain OpenAI list containing only model IDs is insufficient.
The `model/list` picker response is also not a replacement for full Codex model metadata.

The source must include the fields required by your Codex version.
These include `slug`, display metadata, reasoning levels, shell type, visibility, truncation policy, and model instructions.
Instructions must be supplied through `model_messages.instructions_template` or supported legacy `base_instructions`.
Do not fabricate model instructions, capabilities, or account availability.

Generate a separate output:

```powershell
python model_catalog.py --source source-models.json --output provider-picker-models.json
```

The generator:

- Creates Xingchi, OmniAi, FreeGG, ExosAI, OpenMinds, and TurboRouter labels and matching `provider/model` IDs.
- Copies source model instructions, capabilities, and reasoning options.
- Gives each provider its own compaction fingerprint prefix.
- Retains unqualified IDs as hidden compatibility entries for older chats.
- Writes output atomically and does not overwrite the source.

Four source models produce twenty labelled picker choices and four hidden compatibility entries.
Remove generated choices that the selected provider does not list or support through Responses.
Use `--overwrite` only to replace a previously generated output.
Do not publish source or generated catalogs containing private instructions.

### Configure the gateway

Use [the picker template](../examples/chatgpt-picker.toml), with an absolute path to the generated catalog.
For a new configuration, the ordinary `/v1` base is suitable:

```toml
model = "xingchi/gpt-6.1-sol"
model_provider = "local-proxy"
model_catalog_json = 'C:\path\to\provider-picker-models.json'

[model_providers.local-proxy]
name = "Local provider picker"
base_url = "http://127.0.0.1:8789/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
http_headers = { "X-Proxy-Model-Routing" = "1" }
env_http_headers = { "X-Proxy-Token" = "PROXY_AUTH_TOKEN" }

[features]
enable_request_compression = false
```

For this canonical base, configure a proxy-side key for each provider you want to select.
Use `XINGCHI_API_KEY`, `FREEGG_API_KEY`, `EXOSAI_API_KEY`, `OPENMINDS_API_KEY`, or `TURBOROUTER_API_KEY` for the provider you select.
The client gateway does not need an unrelated upstream key.

For an existing Xingchi connection, you can keep its provider ID, native base URL, and existing client key.
Add the routing header, use the generated catalog, and change the selected model to `xingchi/<model>`.
A matching native alias retains its client Xingchi authentication.
Other provider choices discard that key and use the selected provider's proxy-side fallback.
This avoids changing saved chats to another gateway provider ID.

### Routing and key isolation

| Inbound connection | Alias | Credential used upstream |
| --- | --- | --- |
| `/xingchi/v1` | `xingchi/<model>` | Matching client key, or Xingchi fallback |
| `/xingchi/v1` | `freegg/<model>` | Proxy-side FreeGG key; the client Xingchi key is removed |
| `/xingchi/v1` | `exosai/<model>` | Proxy-side ExosAI key; the client Xingchi key is removed |
| `/xingchi/v1` | `openminds/<model>` | Proxy-side OpenMinds key; the client Xingchi key is removed |
| `/xingchi/v1` | `turborouter/<model>` | Proxy-side TurboRouter key; the client Xingchi key is removed |

Cookie and unrelated account-routing credentials are removed from aliased requests.
Missing fallback keys return `400` with `provider_api_key_missing`, without an upstream request.
Unsupported provider routes return `unsupported_provider_route`; they do not fall back to the anchor provider.
FreeGG, ExosAI, OpenMinds, and TurboRouter input-token counts are unsupported by the current allowlist.
ExosAI also does not expose `/responses/compact`.

`X-Proxy-Model-Routing: 1` makes undecodable picker requests fail locally instead of silently using the original native path.
The header is removed before upstream transmission.
Keep request compression disabled unless every required decoder is available and tested.

Restart the proxy and ChatGPT desktop after setup.
Select the provider-labelled model in the main picker.
Start a new chat when changing upstream providers to avoid incompatible response references or compaction state.
Catalog labels and routing do not prove live model access or increase provider limits.

## Codex CLI profiles

Modern Codex profiles are separate files beside `config.toml`:

```toml
# ~/.codex/xingchi.config.toml
model_provider = "xingchi"
model = "gpt-6.1-sol"
```

```powershell
codex --profile xingchi
```

The provider definition remains in the main user-level config.
Use matching model metadata for that provider, or existing hidden compatibility metadata when appropriate.
Profiles are a CLI convenience, not the ChatGPT desktop provider-registration procedure.
See [Codex profiles](https://learn.chatgpt.com/docs/config-file/config-advanced#profiles).

## Other compatible clients

Use the provider's local base URL, HTTP Responses or Chat protocol, and an appropriate account key.
Clients that append `/v1` themselves should receive a base without that suffix.
For OpenMinis, select its custom API-key provider, not its built-in ChatGPT OAuth integration.
Use `/xingchi/codex` only when the account needs the Codex compatibility facade.
That facade does not create or impersonate a ChatGPT OAuth session.

For another device, replace `127.0.0.1` with the reachable proxy address and configure the listener explicitly.
Supply `X-Proxy-Token` separately when local authentication is enabled.
Use a firewall and TLS; do not expose a shared-key proxy publicly.

## Desktop launch errors

`Connection for host ID local not found` names ChatGPT's internal desktop-host connection.
It does not identify a provider URL or prove that the proxy failed.
Check the desktop launch log, local backend state, and any full popup stack trace.
If the popup persists, record the time and app version before changing settings.
Do not delete chat databases, credentials, or application state as a first troubleshooting step.

For proxy activation and transport errors, use [diagnostics in the README](../README.md#diagnostics) and [Transport reliability](transport-reliability.md).
