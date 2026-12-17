# Providers and API routes

Use the local namespace that matches your provider key and model access.
Both proxy modes install the same Xingchi, OmniAi, FreeGG, ExosAI, OpenMinds, TurboRouter, and model-prefix routes.
The exact route and method allowlist is in `../request_guard.py`.

## Client base URLs

These examples use the default combined mode on port `8789`. It serves Chat, Responses, and the provider routes together.
The standalone `proxy.py` entry point also uses `8789`. It provides Responses recovery and provider APIs; primary Chat uses buffered passthrough rather than Chat-to-Responses conversion.

| Provider | Responses / Chat | Anthropic | Gemini |
| --- | --- | --- | --- |
| Primary | `http://127.0.0.1:8789/v1` | `http://127.0.0.1:8789` | Not exposed as a primary Gemini namespace |
| Xingchi | `http://127.0.0.1:8789/xingchi/v1` | `http://127.0.0.1:8789/xingchi` | `http://127.0.0.1:8789/xingchi/v1beta` |
| OmniAi | `http://127.0.0.1:8789/omniai/v1` | `http://127.0.0.1:8789/omniai` | `http://127.0.0.1:8789/omniai/v1beta` |
| FreeGG | `http://127.0.0.1:8789/freegg/v1` | `http://127.0.0.1:8789/freegg` | `http://127.0.0.1:8789/freegg/v1beta` |
| ExosAI | `http://127.0.0.1:8789/exosai/v1` | `http://127.0.0.1:8789/exosai` | Not exposed |
| OpenMinds | `http://127.0.0.1:8789/openminds/v1` | `http://127.0.0.1:8789/openminds` | `http://127.0.0.1:8789/openminds/v1beta` |
| TurboRouter | `http://127.0.0.1:8789/turborouter/v1` | `http://127.0.0.1:8789/turborouter` | `http://127.0.0.1:8789/turborouter/v1beta` |

Clients differ in whether their base URL includes `/v1`.
Check the final request path. Do not produce `/v1/v1/...`.
The native relays also accept unversioned aliases, such as `/xingchi/responses`.

## Authentication

Direct native routes accept `Authorization: Bearer ...`, `x-api-key`, or `x-goog-api-key`.
A supplied native authentication header prevents fallback-key injection.
Without one, the relay uses its provider-specific variable:

| Namespace | Fallback variable | Default server |
| --- | --- | --- |
| `/xingchi` | `XINGCHI_API_KEY` | `https://api.xingchiapi.com` |
| `/omniai` | `OMNIAI_API_KEY` | `https://sub.omniai.cc` |
| `/freegg` | `FREEGG_API_KEY` | `https://freegg.app` |
| `/exosai` | `EXOSAI_API_KEY` | `https://api.exosai.tech` |
| `/openminds` | `OPENMINDS_API_KEY` | `https://openminds.one` |
| `/turborouter` | `TURBOROUTER_API_KEY` | `https://turborouter.us.ci` |

Xingchi Messages and token counts (standard and Antigravity), plus the Antigravity
model catalog, prefer `XINGCHI_ANTHROPIC_API_KEY` when supplied. If it is unset,
they use `XINGCHI_API_KEY`. Other Xingchi routes are unchanged.

Primary routes preserve `Authorization` and otherwise try `CODEX_GATEWAY_API_KEY`, then `AGENTROUTER_API_KEY`.
`OPENAI_API_KEY` is not a primary proxy fallback.
Do not reuse an unrelated provider key.
Prefer header authentication over query-string keys, which can appear in request logs.

Local authentication is independent. Set `PROXY_AUTH_TOKEN` and send it as `X-Proxy-Token` when required.
The proxy never forwards that local token.

## Primary routes

`POST /v1/responses` and `/responses` use primary history recovery and image pruning.
Combined mode also recovers translated primary Chat Completions on `/v1/chat/completions` and `/chat/completions`.

Other permitted primary routes use buffered forwarding:

- Discovery: `/v1/models`, `/models`, and single-model paths.
- Responses subpaths: `compact` and `input_tokens`.
- Completions, Anthropic messages and token counts, embeddings, moderation, rerank, and edits.
- The permitted `/v1/images/...` and `/v1/audio/...` endpoints.

Generic forwarding does not convert APIs or inspect SSE before output.
It buffers SSE instead of relaying events incrementally.
Primary forwarding collapses repeated query parameter names; native relays preserve them.
Use `request_guard.py` rather than this summary to determine every permitted path.

On `/messages`, `/v1/messages`, and their `count_tokens` subpaths, a provider-qualified `model`
uses the selected provider's native relay instead of primary forwarding. Unqualified models
keep the primary route. Use `xingchi/<model>` for Xingchi's standard API or
`xingchi/antigravity/<model>` for its Antigravity compatibility API. The proxy removes the
qualifier before forwarding and relays Anthropic SSE without Chat or Responses conversion.
Unnamespaced requests use the selected provider's proxy-side key, not the caller's API key.

Set `AGENTROUTER_UPSTREAM` to the server base **without `/v1`**.
The proxy appends the required primary API path.

## Xingchi route matrix

| Client route | Upstream route | Method |
| --- | --- | --- |
| `/xingchi/v1/responses` | `/v1/responses` | `POST` |
| `/xingchi/v1/responses/compact` | `/v1/responses/compact` | `POST` |
| `/xingchi/v1/responses/input_tokens` | `/v1/responses/input_tokens` | `POST` |
| `/xingchi/v1/chat/completions` | Converted to `/v1/responses` | `POST` |
| `/xingchi/v1/messages` | `/v1/messages` | `POST` |
| `/xingchi/v1/messages/count_tokens` | `/v1/messages/count_tokens` | `POST` |
| `/xingchi/v1/models`, `/xingchi/v1/models/{model}` | Same path without the provider prefix | `GET` |
| `/xingchi/v1/usage`, `/xingchi/v1/sub2api/billing` | Same path without the provider prefix | `GET` |
| `/xingchi/v1/embeddings` | `/v1/embeddings` | `POST` |
| `/xingchi/v1/images/generations`, `/xingchi/v1/images/edits` | Same path without the provider prefix | `POST` |
| Image `generations/async` and `edits/async` subpaths | Same path without the provider prefix | `POST` |
| `/xingchi/v1/images/tasks/{task_id}` | `/v1/images/tasks/{task_id}` | `GET` |
| `/xingchi/v1beta/models`, single-model paths | Same path without the provider prefix | `GET` |
| `/xingchi/v1beta/models/{model}:{action}` | Same path without the provider prefix | `POST` |

Gemini actions: `generateContent`, `streamGenerateContent`, `countTokens`, `embedContent`, and `batchEmbedContents`.
Use `?alt=sse` when the Gemini client requires it.

### Compatibility paths

The `/xingchi` namespace permits these Sub2API paths:

- `/backend-api/codex/models`, `/backend-api/codex/responses`, and the Responses `compact` and `input_tokens` subpaths.
- `/antigravity/models`, `/antigravity/v1/models`, `/antigravity/v1/usage`, and `/antigravity/v1/messages` with `count_tokens`.
- `/antigravity/v1beta/models` and the permitted Gemini model actions.

The `/xingchi/codex/v1` facade maps Responses and discovery to `/backend-api/codex/...`.
Its Chat Completions route converts to `/backend-api/codex/responses`.
It uses the provider API key, not a fabricated ChatGPT OAuth session.
Compatibility paths can be unavailable on a particular deployment.

## Xingchi session filtering

`XINGCHI_SESSION_FILTER_MODE` controls filtering only on Xingchi requests other than
Anthropic Messages and token counts. Those endpoints preserve the caller's User-Agent,
session metadata, and native request body apart from any provider-qualified model rewrite.

| Mode | Behavior |
| --- | --- |
| `0` | Disabled; preserve native metadata |
| `1` | Remove recognized session headers, query parameters, and JSON fields |
| `2` | Filter metadata, rotate upstream session IDs, and compact older Responses history |

Names are matched without case or punctuation differences.
The filter also matches Codex names containing `session` or `requestid`.
Additional comma-separated names come from `XINGCHI_SESSION_FILTER_NAMES`.

Protected JSON subtrees are `input`, `messages`, `tools`, `functions`, `text`, and `response_format`.
The default filter does not recursively remove application data inside those subtrees.
Do not configure mandatory fields or authentication headers as extra filter names.
An extra name can remove the whole matching field.

Mode `2` recognizes session and thread headers, including `x-opencode-session` and normalized Codex aliases.
It assigns a fresh upstream ID on first use and synchronizes recognized headers to that ID.
It also sends `session_id` when the client has no recognized session header.
Clients without session headers share a rotation counter per upstream credential set.
Different credential sets have separate counters, including when they use the same client session ID.
The ID rotates when its send count reaches `88`. HTTP and transport retry attempts count toward this threshold.
Custom header exclusions still apply, including an explicit exclusion of `session_id`.
Other matching query and JSON fields are removed, not replaced with the new ID.
State is process-local and stored in memory. A restart assigns fresh upstream IDs.
The same filter applies to OpenCode, desktop picker requests, and Codex through the Xingchi routes.
This includes `/xingchi/codex/v1` and the native `/xingchi/backend-api/codex` compatibility paths.

Uncompressed, gzip, and deflate JSON can be filtered without additional packages.
Brotli and Zstandard require their optional decoders; unavailable or invalid encodings fail locally.
Non-JSON bodies, such as multipart images, are not rewritten by the session filter.
Mode `2` compacts Responses history when a request contains at least `88` model-turn items.
The proxy counts assistant messages and model tool calls.
The proxy keeps recent context and the links between tool calls and their results.
Mode `2` also corrects the content type of Codex agent messages that contain clear plain text labelled as encrypted.
The generation request keeps its original instructions, tools, and output format.
Compaction changes only the forwarded request. The client's saved history remains unchanged.
After compaction, the proxy removes `previous_response_id` so the request cannot reattach the old server-side chain.

### Model summary

Set `XINGCHI_CONTEXT_COMPACTION=model` to use model summaries. This is the default.
The proxy normally summarizes older context in 64-turn chunks.
Larger tool-call groups stay together if they fit below the summary request's 88-turn threshold.
Each uncached chunk uses a regular model request, with no tools and a maximum of 4,096 output tokens.
Each later chunk includes the previous summary, so long histories do not create oversized summary requests.
The proxy caches up to 16 summaries for one hour, isolated by credentials, model, endpoint, and prefix.
Summary text is limited to 256 KiB. Complete response bodies and streams have a separate 16 MiB limit.
Streaming metadata does not consume the summary-text limit.
Summaries can omit older details. Failed, incomplete, oversized, empty, or turn-limit notice summaries produce an explicit error.
Partial summaries are never forwarded.

### Local compaction

If a history summary request returns `403`, set `XINGCHI_CONTEXT_COMPACTION=local` and restart the proxy.
The proxy replaces the older prefix with a text excerpt of up to 256 KiB and sends only the generation request.
It keeps the first older user message with text and gives priority to recent text from that prefix.
Each excerpt can omit long text, images, and other non-text content.
Xingchi still checks the generation request with the original provider credentials and permissions.
Check `xingchi_context_strategy` in `/_health` to confirm that the worker uses `local`.

Manual `/responses/compact` requests remain unchanged. Modes `0` and `1` do not compact history.
These settings do not increase provider quotas or remove token limits.

On non-Messages Xingchi routes, `XINGCHI_USER_AGENT` can supply the originating
client's identifier. An empty value preserves the caller's header. Converted Chat
and summary requests still use this override; other providers do not.

The behavior was informed by [XingChi-Session-Filter](https://github.com/nayumiDEV/XingChi-Session-Filter).
The original project is GPL-3.0; its binaries are not bundled with this proxy.

## FreeGG

FreeGG runs New API.

| Client route | Method |
| --- | --- |
| `/freegg/v1/models`, single-model paths | `GET` |
| `/freegg/v1/responses`, `/freegg/v1/responses/compact` | `POST` |
| `/freegg/v1/chat/completions` | `POST`, converted to Responses |
| `/freegg/v1/completions`, `/freegg/v1/messages` | `POST`, native relay |
| `/freegg/v1/embeddings`, `/freegg/v1/moderations`, `/freegg/v1/rerank` | `POST` |
| `/freegg/v1/images/generations`, `/freegg/v1/images/edits`, `/freegg/v1/edits` | `POST` |
| `/freegg/v1/audio/transcriptions`, `/freegg/v1/audio/translations`, `/freegg/v1/audio/speech` | `POST` |
| `/freegg/v1beta/models`, `/freegg/v1beta/openai/models` | `GET` |
| `/freegg/v1beta/models/{model}:{action}`, `/freegg/v1/models/{model}:{action}` | `POST` |

Gemini actions: `generateContent`, `streamGenerateContent`, `embedContent`, and `batchEmbedContents`.
Responses input-token counts, Anthropic token counts, Gemini `countTokens`, account administration, files, and WebSockets are not exposed.
The Xingchi session filter does not apply to FreeGG.

[Public status](https://freegg.app/api/status) previously reported New API `v1.0.0-rc.49`.
The [matching gateway source](https://github.com/QuantumNous/new-api/blob/v1.0.0-rc.49/router/relay-router.go) informed the route allowlist.
Authenticated model access, generation, prices, and quotas were not verified by those public probes.

## ExosAI

Use the API host `https://api.exosai.tech`, with an ExosAI Bearer key.
The website host `https://exosai.tech` is not the API host.
ExosAI has a separate `/exosai` namespace and `EXOSAI_API_KEY` fallback.

| Client route | Upstream route | Method |
| --- | --- | --- |
| `/exosai/v1/chat/completions` | `/v1/chat/completions` | `POST`, native Chat |
| `/exosai/v1/responses` | `/v1/responses` | `POST`, native Responses |
| `/exosai/v1/messages` | `/v1/messages` | `POST`, native Anthropic |
| `/exosai/v1/images/generations` | `/v1/images/generations` | `POST` |
| `/exosai/v1/models`, `/exosai/v1/models/{model}` | Same path without `/exosai` | `GET` |
| `/exosai/v1/catalog` | `/v1/catalog` | `GET`, public upstream catalog |

Each route also accepts an unversioned alias, such as `/exosai/chat/completions`.
Model lookup accepts IDs with provider prefixes or suffixes, such as `deepseek/deepseek-v4.1-flash` and `deepseek-v4.1-flash:free`.
The allowlist excludes compaction, token counts, Gemini routes, audio, embeddings, and account administration.

ExosAI Chat stays native. The proxy does not translate it to Responses or apply Xingchi filtering.
For a JSON Chat request, the proxy sends one positive integer as `max_tokens`.
It uses the first valid value in this order.

1. `max_tokens`
2. `max_completion_tokens`
3. `4096` if neither field contains a positive integer

The proxy removes `max_completion_tokens` when it rewrites the request. Strings, booleans, and fractions do not qualify.
This prevents `max_tokens must be a positive integer.` when a client omits the field or sends an invalid limit.
The same rule applies to bounded gzip and deflate JSON. The proxy leaves opaque native bodies unchanged.
This conversion affects only ExosAI Chat.

Each ExosAI request uses one upstream attempt. The proxy returns the provider's HTTP error body and retry hints.
For HTTP `429` with `Request quota exceeded. Try again later.`, the request log shows `quota_or_billing`.
This classification also applies when the provider sends `content_policy_violation` with that quota message.
The message alone does not identify the quota or reset time. Check **Limits** in the ExosAI dashboard.

| Status and provider code | Action |
| --- | --- |
| `429 rate_limit_error` | Follow `Retry-After` if present. Check the key's rolling one-minute and 24-hour request limits. |
| `429 ip_locked` | Stop retries. Correct the cause of repeated failures and wait for the temporary block to expire. |
| `429 model_daily_quota_exceeded` | Check the model's remaining tokens and UTC reset time. Reduce the input or `max_tokens` if the smaller request fits. |
| `429 token_quota_exceeded` | Check the token budget for this key. |
| `429 spend_cap_exceeded` | Check the key and account spending caps. |
| `402 insufficient_credits` | Check the available balance for the selected model. |

For daily model quotas, ExosAI reserves the input and maximum output together.
The account shares this allowance across keys and protocols. Buying credits does not increase the daily allowance.
If the catalog includes `rate_limits.daily_tokens_by_plan`, check the entry for your plan.

The proxy preserves the caller's identity headers. Set `X-ExosAI-Client: opencode` only in an actual OpenCode integration.
The service applies model access and coding-client restrictions.

Check `access.billing_mode` and `capabilities` in the authenticated `/exosai/v1/models` list.
Use Chat in OpenCode and OMO. Verify Responses support before selecting ExosAI in ChatGPT desktop or Codex.
The [client sync script](clients.md#sync-models-from-the-proxy) skips new Chat-only entries in the desktop picker.
The public catalog is not a substitute for the authenticated model list.

See [API endpoints](https://docs.exosai.tech/endpoints), [authentication](https://docs.exosai.tech/authentication),
[model directory](https://docs.exosai.tech/model-directory), [public catalog](https://api.exosai.tech/v1/catalog),
[rate limits](https://docs.exosai.tech/rate-limits), and [error codes](https://docs.exosai.tech/errors-and-status-codes).

## OpenMinds

Use the API host `https://openminds.one`, with an OpenMinds Bearer key.
OpenMinds has a separate `/openminds` namespace and `OPENMINDS_API_KEY` fallback.
The service exposes only its Codex CLI, Claude Code, and Gemini CLI surfaces; unauthenticated probes on 2026-12-15 returned `401` for the routes below and `404 unsupported_endpoint` for Chat Completions, completions, embeddings, moderations, rerank, images, audio, Responses input-token counts, and single-model lookups.

| Client route | Method |
| --- | --- |
| `/openminds/v1/models`, `/openminds/v1beta/models` | `GET` |
| `/openminds/v1/responses`, `/openminds/v1/responses/compact` | `POST`, native Responses |
| `/openminds/v1/chat/completions` | `POST`, converted locally to streaming Responses |
| `/openminds/v1/messages`, `/openminds/v1/messages/count_tokens` | `POST`, native Anthropic |
| `/openminds/v1beta/models/{model}:generateContent`, `:streamGenerateContent`, `:countTokens` | `POST` |

Each route also accepts an unversioned alias, such as `/openminds/responses`.
Responses and Messages are streaming-only upstream: a native request without `"stream": true` keeps the upstream `400 stream_required` response.
Chat conversion always sends `"stream": true` upstream. Streaming chat clients receive translated SSE; non-streaming clients receive one buffered JSON completion built from the final Responses object, and a stream that ends without one returns `502`.
The Xingchi session filter does not apply to OpenMinds.
No authenticated generation was verified during setup; model access depends on the OpenMinds account and its daily quota.
The [guide](https://openminds.one/guide/) recommends a 320,000-token context ceiling and automatic compaction in Codex.

## TurboRouter

Use the API host `https://turborouter.us.ci`, with a TurboRouter Bearer key.
TurboRouter has a separate `/turborouter` namespace and `TURBOROUTER_API_KEY` fallback.
It is a New API gateway, so the proxy exposes the standard FreeGG surface:

| Client route | Method |
| --- | --- |
| `/turborouter/v1/models`, single-model paths | `GET` |
| `/turborouter/v1/responses`, `/turborouter/v1/responses/compact` | `POST` |
| `/turborouter/v1/chat/completions` | `POST`, converted to Responses |
| `/turborouter/v1/completions`, `/turborouter/v1/messages` | `POST`, native relay |
| `/turborouter/v1/embeddings`, `/turborouter/v1/moderations`, `/turborouter/v1/rerank` | `POST` |
| `/turborouter/v1/images/generations`, `/turborouter/v1/images/edits`, `/turborouter/v1/edits` | `POST` |
| `/turborouter/v1/audio/transcriptions`, `/turborouter/v1/audio/translations`, `/turborouter/v1/audio/speech` | `POST` |
| `/turborouter/v1beta/models`, `/turborouter/v1beta/openai/models` | `GET` |
| `/turborouter/v1beta/models/{model}:{action}`, `/turborouter/v1/models/{model}:{action}` | `POST` |

Gemini actions: `generateContent`, `streamGenerateContent`, `embedContent`, and `batchEmbedContents`.
Responses input-token counts, Anthropic token counts, Gemini `countTokens`, account administration, files, and WebSockets are not exposed.
The Xingchi session filter does not apply to TurboRouter.

An unauthenticated probe returned `401 new_api_error` for `GET /v1/models`, confirming the standard New API surface.
Authenticated model access, generation, prices, and quotas were not verified by the public probes.

## OmniAi

Use the API host `https://sub.omniai.cc`, with an OmniAi Bearer key.
OmniAi has a separate `/omniai` namespace and `OMNIAI_API_KEY` fallback.
It is a Sub2API gateway, so the proxy exposes the same native surface as Xingchi,
without Xingchi session filtering or history compaction:

| Client route | Upstream route | Method |
| --- | --- | --- |
| `/omniai/v1/responses`, `compact`, and `input_tokens` subpaths | Same path without the provider prefix | `POST` |
| `/omniai/v1/chat/completions` | Native relay | `POST` |
| `/omniai/v1/messages`, `/omniai/v1/messages/count_tokens` | Same path without the provider prefix | `POST` |
| `/omniai/v1/models`, single-model paths | Same path without the provider prefix | `GET` |
| `/omniai/v1/usage`, `/omniai/v1/sub2api/billing` | Same path without the provider prefix | `GET` |
| `/omniai/v1/embeddings`, `/omniai/v1/images/generations`, `/omniai/v1/images/edits` | Same path without the provider prefix | `POST` |
| `/omniai/v1/images/tasks/{task_id}` | Same path without the provider prefix | `GET` |
| `/omniai/v1beta/models/{model}:{action}` | Same path without the provider prefix | `POST` |

Gemini actions: `generateContent`, `streamGenerateContent`, `countTokens`, `embedContent`, and `batchEmbedContents`.
The Antigravity paths (`/antigravity/models`, `/antigravity/v1/messages`, and related discovery routes) use the same Sub2API mapping.
The `/omniai/codex/v1` facade maps Responses and discovery to `/backend-api/codex/...`; its Chat Completions route converts to `/backend-api/codex/responses`.
The Xingchi session filter does not apply to OmniAi.

An unauthenticated probe returned `401` for `GET /v1/models`.
Authenticated model access and generation depend on the OmniAi account and its key, and were not verified by public probes.

## Errors and limits

Native relays preserve upstream status codes and error bodies, including `413`.
They do not use primary Azure-style history recovery or image pruning.
Native SSE is relayed incrementally, with bounded frames and cleanup on disconnect.
Converted Chat uses its own response translator and retry behavior.
See [Transport reliability](transport-reliability.md) before enabling or depending on retries.

Local route support does not guarantee that a provider account can use the endpoint or model.
