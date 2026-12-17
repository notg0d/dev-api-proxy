"""Model sync uses local fixtures only. No live clients or provider accounts."""

import asyncio
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import httpx

import client_json
import sync_models as sync


ORIGIN = sync.ORIGIN
HEALTH = {"proxy": "dev-api-proxy", "status": "ok", "proxy_auth_enabled": True}
GPT = "gpt-6.3-astra"
CLAUDE = "claude-opus-5-5-low"
FREE = {"id": "ergo-1.0", "display_name": "Ergo (Free)", "access": {"billing_mode": "free"},
        "context_length": 1048576, "capabilities": {"chat": True, "streaming": True, "images": False,
                                                   "responses": False, "responsesStreaming": False},
        "reasoning_efforts": ["none", "high", "invalid"]}
TEMPLATE = {"slug": GPT, "display_name": "GPT-6.3 Astra", "visibility": "list", "supported_in_api": True,
            "shell_type": "shell_command", "context_window": 272000, "minimal_client_version": "0.177.0",
            "comp_hash": "hash", "input_modalities": ["text", "image"], "prefer_websockets": True,
            "supported_reasoning_levels": [{"effort": "high"}, {"effort": "persistent"}],
            "truncation_policy": {"mode": "tokens", "limit": 10000},
            "model_messages": {"instructions_template": "fixture template"}}


def sources():
    return {"exosai": {FREE["id"]: deepcopy(FREE)}, "xingchi": {GPT: {"id": GPT, "display_name": "GPT-6.3 Astra"}},
            "xingchi-anthropic": {CLAUDE: {"id": CLAUDE}, "gemini-4-carbon": {"id": "gemini-4-carbon"}},
            "codex": {GPT: deepcopy(TEMPLATE)}}


def opencode(name, path, package, models=None):
    return {"providers": {name: {"settings": {"baseURL": ORIGIN + path}, "package": "@opencode/ai/providers/" + package,
                                 "models": models or {}}}}


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_desktop_catalog_has_a_longer_read_and_total_timeout(self):
        read_timeouts = {}

        def handler(request):
            path = request.url.path
            read_timeouts[path] = request.extensions["timeout"]["read"]
            if path == "/_health":
                return httpx.Response(200, json={**HEALTH, "proxy_auth_enabled": False})
            if path == sync.ROUTES["codex"]:
                return httpx.Response(200, json={"models": [TEMPLATE]})
            return httpx.Response(200, json={"data": []})

        with patch.object(asyncio, "wait_for", wraps=asyncio.wait_for) as deadlines, redirect_stdout(io.StringIO()):
            result = await sync.discover(ORIGIN, transport=httpx.MockTransport(handler))
        self.assertEqual(result, {"codex": {GPT: TEMPLATE}})
        self.assertEqual(read_timeouts.pop(sync.ROUTES["codex"]), 90)
        self.assertEqual(read_timeouts.pop("/_health"), 5)
        self.assertEqual(set(read_timeouts.values()), {25})
        self.assertCountEqual([call.args[1] for call in deadlines.await_args_list], [5, 90, *read_timeouts.values()])

    async def test_catalog_failures_are_isolated_and_do_not_leak_credentials(self):
        paths = []

        async def handler(request):
            paths.append(request.url.path)
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.host, "127.0.0.1")
            self.assertNotIn("authorization", request.headers)
            if request.url.path == "/_health":
                self.assertNotIn("x-proxy-token", request.headers)
                return httpx.Response(200, json=HEALTH)
            self.assertEqual(request.headers["x-proxy-token"], "local-fixture")
            if request.url.path == sync.ROUTES["exosai"]:
                return httpx.Response(200, json={"data": [FREE]})
            if request.url.path == sync.ROUTES["xingchi"]:
                raise httpx.ReadTimeout("private-error")
            if request.url.path == sync.ROUTES["codex"]:
                return httpx.Response(200, content=b'{"models": [')
            if request.url.path == sync.ROUTES["freegg"]:
                return httpx.Response(302, headers={"location": "https://outside.invalid/"})
            if request.url.path == sync.ROUTES["xingchi-anthropic"]:
                return httpx.Response(200, json={"data": []})
            return httpx.Response(429, text="private-error")

        output = io.StringIO()
        with patch.dict(os.environ, {"PROXY_AUTH_TOKEN": "local-fixture", "EXOSAI_API_KEY": "upstream-fixture"}), redirect_stdout(output):
            result = await sync.discover(ORIGIN, transport=httpx.MockTransport(handler))
        self.assertCountEqual(paths, ["/_health", *sync.ROUTES.values(), "/exosai/v1/catalog"])
        self.assertEqual(result, {"exosai": {FREE["id"]: FREE}})
        self.assertNotIn("private-error", output.getvalue())
        self.assertNotIn("fixture", output.getvalue())

    async def test_reject_non_local_or_unexpected_listener_and_missing_token(self):
        def handler(request):
            self.assertEqual(request.url.path, "/_health")
            return httpx.Response(200, json=health)

        with patch.dict(os.environ, {"PROXY_AUTH_TOKEN": ""}):
            for origin, health in ((ORIGIN, {"status": "ok"}), (ORIGIN, HEALTH),
                                   ("http://outside.invalid:8789", HEALTH), (ORIGIN + "@outside.invalid", HEALTH)):
                with self.subTest(origin=origin), self.assertRaises(ValueError):
                    await sync.discover(origin, transport=httpx.MockTransport(handler))

    async def test_health_transport_failures_retry_within_the_wait_window(self):
        attempts = 0

        def handler(request):
            nonlocal attempts
            if request.url.path == "/_health":
                attempts += 1
                if attempts < 3:
                    raise httpx.ConnectError("worker restarting", request=request)
                return httpx.Response(200, json={**HEALTH, "proxy_auth_enabled": False})
            return httpx.Response(200, json={"data": []})

        with patch.object(sync, "HEALTH_RETRY_S", 0.01), patch.object(sync, "HEALTH_WAIT_S", 2.0), \
                redirect_stdout(io.StringIO()):
            result = await sync.discover(ORIGIN, transport=httpx.MockTransport(handler))
        self.assertEqual(attempts, 3)
        self.assertEqual(result, {})

    async def test_health_transport_failure_still_fails_after_the_wait_window(self):
        def handler(request):
            raise httpx.ConnectError("worker down", request=request)

        with patch.object(sync, "HEALTH_RETRY_S", 0.01), patch.object(sync, "HEALTH_WAIT_S", 0.05), \
                redirect_stdout(io.StringIO()):
            with self.assertRaises(httpx.ConnectError):
                await sync.discover(ORIGIN, transport=httpx.MockTransport(handler))

    async def test_reject_oversize_duplicate_and_malformed_catalogs(self):
        with self.assertRaises(ValueError):
            sync.catalog("xingchi", {"data": [{"id": GPT}, {"id": GPT, "display_name": "conflict"}]})
        for rows in (None, {"nested": 1}, [FREE] * (sync.ModelDiscovery.MAX_MODELS + 1)):
            with self.assertRaises(ValueError):
                sync.catalog("exosai", {"data": rows})
        invalid = [None, {}, {"id": "xingchi/other"}, {"id": "../x"}, {"id": "{file:local}"}, {"id": "\n"}]
        self.assertEqual(sync.catalog("xingchi", {"data": invalid}), {})

        def handler(request):
            if request.url.path == "/_health":
                return httpx.Response(200, json={**HEALTH, "proxy_auth_enabled": False})
            return httpx.Response(200, json={"data": [FREE, {"id": "a" * 90}]})

        with patch.object(sync.ModelDiscovery, "MAX_RESPONSE_BYTES", 120), redirect_stdout(io.StringIO()):
            self.assertEqual(await sync.discover(ORIGIN, transport=httpx.MockTransport(handler)), {})


class CompatibilityTests(unittest.TestCase):
    def test_existing_models_refresh_context_effort_and_preserve_custom_settings(self):
        model = {"name": "existing", "limit": {"context": 200000, "output": 32000},
                 "variants": [{"id": "custom", "body": {"tier": "fast"}},
                              {"id": "low", "settings": {"reasoningEffort": "low"}},
                              {"id": "max", "settings": {"reasoningEffort": "max"}}],
                 "capabilities": {"tools": True}}
        config = opencode("OpenMinds", "/openminds/v1", "openai-compatible/responses", {"gpt-6.1-sol": model})
        catalogs = {"openminds": {"gpt-6.1-sol": {"id": "gpt-6.1-sol", "context_length": 1050000,
                     "reasoning_efforts": ["low", "high"]}}}
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 0)
        self.assertEqual(model["limit"]["context"], 1050000)
        self.assertEqual(model["capabilities"], {"tools": True,
                         "reasoning": {"supported": True, "effort": ["low", "high"]}})
        self.assertEqual(model["variants"], [{"id": "custom", "body": {"tier": "fast"}}])
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 0)
        self.assertEqual(model["limit"]["context"], 1050000)

    def test_provider_context_precedes_reference_and_max_is_not_default(self):
        row = {"id": GPT, "context_length": 300000, "max_context_window": 872000}
        self.assertEqual(sync._context_window(GPT, row, {"limit": {"context": 1050000}}), 300000)
        self.assertEqual(sync._context_window(GPT, {"id": GPT, "max_context_window": 872000}, {}), 0)

    def test_reference_catalog_uses_exact_known_model_metadata(self):
        payload = {"openai": {"models": {"gpt-6.1-sol": {
            "limit": {"context": 1050000, "input": 922000}, "reasoning": True,
            "reasoning_options": [{"type": "effort", "values": ["low", "high"]}]}}}}
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
        result = asyncio.run(sync.reference_catalog(transport=transport))
        self.assertEqual(result["gpt-6.1-sol"]["limit"]["context"], 1050000)
        self.assertEqual(sync._reasoning_metadata(GPT, {}, result["gpt-6.1-sol"]),
                         {"supported": True, "effort": ["low", "high"]})

    def test_metadata_only_exosai_catalog_refreshes_paid_models_without_adding(self):
        config = opencode("ExosAI", "/exosai/v1", "openai-compatible",
                          {"paid-model": {"name": "saved", "limit": {"context": 200000}}})
        catalogs = {"exosai": {}, "exosai-all": {"paid-model": {
            "id": "paid-model", "context_length": 777777, "capabilities": {"reasoning": True}}}}
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 0)
        models = config["providers"]["ExosAI"]["models"]
        self.assertEqual(list(models), ["paid-model"])
        self.assertEqual(models["paid-model"]["limit"]["context"], 777777)
        self.assertEqual(models["paid-model"]["capabilities"]["reasoning"], {"supported": True})

    def test_picker_refreshes_stale_metadata_on_existing_choices(self):
        catalogs = sources()
        config = {"models": [{"slug": "xingchi/" + GPT, "priority": 7,
                              "context_window": 100000, "supported_reasoning_levels": []}]}
        self.assertGreaterEqual(sync.update_picker(config, catalogs), 0)
        item = next(model for model in config["models"] if model["slug"] == "xingchi/" + GPT)
        self.assertEqual(item["context_window"], TEMPLATE["context_window"])
        self.assertEqual(item["supported_reasoning_levels"], TEMPLATE["supported_reasoning_levels"])

    def test_exosai_filters_on_billing_and_chat_support_not_id(self):
        rows = [FREE, FREE, {**FREE, "id": "paid:free", "access": {"billing_mode": "metered"}},
                {**FREE, "id": "offline", "maintenance": True}, {**FREE, "id": "old", "deprecated": True},
                {**FREE, "id": "no-chat", "capabilities": {"chat": False}}, {"id": "unknown:free"}]
        catalogs = {"exosai": sync.catalog("exosai", {"data": rows})}
        config = opencode("ExosAI", "/exosai/v1", "openai-compatible")
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 1)
        models = config["providers"]["ExosAI"]["models"]
        self.assertEqual(list(models), [FREE["id"]])
        model = models[FREE["id"]]
        self.assertEqual(model["limit"], {"context": 1048576, "output": 32000})
        self.assertEqual(model["capabilities"]["input"], ["text"])
        self.assertEqual(model["capabilities"]["reasoning"]["effort"], ["none", "high"])
        self.assertEqual(model["name"].count("(Free)"), 1)
        self.assertEqual(model["cost"], {"input": 0, "output": 0})

    def test_scoped_routes_and_reasoning_metadata(self):
        catalogs = sources()
        catalogs["freegg"] = {GPT: {"id": GPT, "supported_endpoint_types": ["openai"]}}
        config = opencode("Xingchi", "/xingchi/v1", "openai-compatible/responses")
        providers = config["providers"]
        providers.update(opencode("FreeGG", "/freegg/v1", "openai-compatible/responses")["providers"])
        providers.update(opencode("ExosAI", "/exosai/v1", "openai-compatible/responses")["providers"])
        providers["Other"] = deepcopy(providers["Xingchi"])
        providers["Primary"] = deepcopy(providers["Xingchi"])
        catalogs["primary"] = catalogs["xingchi"]
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 1)
        model = providers["Xingchi"]["models"][GPT]
        self.assertEqual(model["limit"]["context"], 272000)
        self.assertEqual(model["capabilities"]["reasoning"], {"supported": True, "effort": ["high"]})
        for name in ("ExosAI", "FreeGG", "Other", "Primary"):
            self.assertEqual(providers[name]["models"], {})
        catalogs["freegg"][GPT]["supported_endpoint_types"].append("openai-response")
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 1)
        self.assertNotIn("variants", providers["FreeGG"]["models"][GPT])
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 0)

    def test_missing_codex_metadata_defers_bare_ids_and_keeps_other_clients_working(self):
        catalogs = sources()
        catalogs.pop("codex")
        config = opencode("Xingchi", "/xingchi/v1", "openai-compatible/responses")
        config["providers"].update(opencode("ExosAI", "/exosai/v1", "openai-compatible")["providers"])
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 1)
        self.assertEqual(config["providers"]["Xingchi"]["models"], {})
        self.assertIn(FREE["id"], config["providers"]["ExosAI"]["models"])
        config["providers"]["Xingchi"]["settings"]["baseURL"] = "https://unrelated.invalid"
        self.assertEqual(sync.update_agents(config, sources(), omo=False, origin=ORIGIN), 0)

    def test_anthropic_extensions_require_existing_routes_and_skip_non_claude(self):
        config = opencode("Xingchi-Anthropic", "/v1", "anthropic-compatible")
        adapter = config["providers"]["Xingchi-Anthropic"]
        adapter["models"]["claude-old"] = {"modelID": sync.ANTIGRAVITY + "claude-old", "limit": {"context": 100000}}
        config["providers"]["claude-agent"] = {"models": {"old": {"modelID": sync.ANTIGRAVITY + "claude-old",
            "settings": {"baseURL": ORIGIN, "authToken": "local-proxy"}, "headers": {"X-Proxy-Model-Routing": "1"}}}}
        self.assertEqual(sync.update_agents(config, sources(), omo=False, origin=ORIGIN), 1)
        self.assertNotIn(CLAUDE, adapter["models"])
        adapter["headers"] = {"X-Proxy-Model-Routing": "1"}
        self.assertEqual(sync.update_agents(config, sources(), omo=False, origin=ORIGIN, repair=True), 1)
        self.assertEqual(adapter["models"][CLAUDE]["modelID"], sync.ANTIGRAVITY + CLAUDE)
        self.assertEqual(adapter["models"]["claude-old"]["limit"]["output"], 32000)
        self.assertEqual(sync.update_agents(config, sources(), omo=False, origin=ORIGIN, repair=True), 0)
        claude = {"env": {"ANTHROPIC_BASE_URL": ORIGIN}, "model": "custom", "modelPicker": {"options": []}}
        rows = sources()["xingchi-anthropic"]
        self.assertEqual(sync.update_claude(claude, rows, ORIGIN), 0)
        claude["env"]["ANTHROPIC_CUSTOM_HEADERS"] = "X-Proxy-Model-Routing: 1"
        self.assertEqual(sync.update_claude(claude, rows, ORIGIN), 1)
        self.assertEqual(sync.update_claude(claude, rows, ORIGIN), 0)
        self.assertEqual(claude["modelPicker"]["options"][0]["model"], sync.ANTIGRAVITY + CLAUDE)
        self.assertEqual(claude["model"], "custom")

    def test_omo_additions_and_optional_repairs_keep_custom_values(self):
        provider = {"api": "openai-completions", "baseUrl": ORIGIN + "/exosai/v1", "headers": {"X-ExosAI-Client": "opencode"},
                    "models": [{"id": "old", "name": "ExosAI ┬À Test (Free) (Free)", "maxTokens": 121}]}
        config = {"providers": {"ExosAI": provider}}
        self.assertEqual(sync.update_agents(config, sources(), omo=True, origin=ORIGIN), 1)
        self.assertEqual(provider["headers"]["X-ExosAI-Client"], "opencode")
        self.assertEqual(sync.update_agents(config, sources(), omo=True, origin=ORIGIN, repair=True), 0)
        self.assertEqual(provider["headers"]["X-ExosAI-Client"], "omo")
        self.assertEqual(provider["models"][0], {"id": "old", "name": "ExosAI · Test (Free)", "maxTokens": 121})
        self.assertEqual(provider["models"][1]["maxTokens"], 32000)
        self.assertEqual(provider["models"][1]["thinkingLevelMap"]["off"], "none")

    def test_picker_preserves_instructions_and_uses_only_matching_responses_models(self):
        original = [{"slug": "exosai/old", "priority": 19}, {"slug": "old", "visibility": "hide"}]
        config = {"models": deepcopy(original)}
        catalogs = sources()
        catalogs["exosai"][GPT + ":free"] = {**FREE, "id": GPT + ":free"}
        catalogs["freegg"] = {"gpt-9": {"id": "gpt-9"}}
        self.assertEqual(sync.update_picker(config, catalogs), 1)
        self.assertEqual(config["models"][:2], original)
        added = config["models"][-1]
        self.assertEqual(added["slug"], "xingchi/" + GPT)
        for key in ("model_messages", "supported_reasoning_levels", "minimal_client_version"):
            self.assertEqual(added[key], TEMPLATE[key])
        self.assertEqual(added["priority"], 20)
        self.assertFalse(added["prefer_websockets"])
        self.assertTrue(catalogs["codex"][GPT]["prefer_websockets"])
        self.assertEqual(sync.update_picker(config, catalogs), 0)
        catalogs["exosai"][GPT + ":free"]["capabilities"] = {"responses": True, "responsesStreaming": True}
        self.assertEqual(sync.update_picker(config, catalogs), 1)
        self.assertEqual(config["models"][-1]["slug"], "exosai/" + GPT + ":free")

    def test_openminds_responses_and_anthropic_destinations(self):
        row = {"id": "gpt-6.1-sol", "display_name": "GPT-6.1 Sol", "context_length": 320000}
        claude = {"id": "claude-opus-5", "display_name": "Claude Opus 5"}
        catalogs = {"openminds": {"gpt-6.1-sol": row, "claude-opus-5": claude}}
        config = opencode("OpenMinds", "/openminds/v1", "openai-compatible/responses")
        config["providers"].update(opencode("OpenMinds-Anthropic", "/openminds", "anthropic-compatible")["providers"])
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 2)
        self.assertIn("gpt-6.1-sol", config["providers"]["OpenMinds"]["models"])
        self.assertIn("claude-opus-5", config["providers"]["OpenMinds-Anthropic"]["models"])
        self.assertTrue(config["providers"]["OpenMinds"]["models"]["gpt-6.1-sol"]["name"].startswith("OpenMinds · "))
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 0)

    def test_turborouter_responses_and_anthropic_destinations(self):
        row = {"id": "gpt-6.1-sol", "display_name": "GPT-6.1 Sol", "context_length": 320000}
        claude = {"id": "claude-opus-5", "display_name": "Claude Opus 5"}
        catalogs = {"turborouter": {"gpt-6.1-sol": row, "claude-opus-5": claude}}
        config = opencode("TurboRouter", "/turborouter/v1", "openai-compatible/responses")
        config["providers"].update(opencode("TurboRouter-Anthropic", "/turborouter", "anthropic-compatible")["providers"])
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 2)
        self.assertIn("gpt-6.1-sol", config["providers"]["TurboRouter"]["models"])
        self.assertIn("claude-opus-5", config["providers"]["TurboRouter-Anthropic"]["models"])
        self.assertTrue(config["providers"]["TurboRouter"]["models"]["gpt-6.1-sol"]["name"].startswith("TurboRouter · "))
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 0)

    def test_omniai_responses_and_anthropic_destinations(self):
        row = {"id": "gpt-6.1-sol", "display_name": "GPT-6.1 Sol", "context_length": 320000}
        claude = {"id": "claude-opus-5", "display_name": "Claude Opus 5"}
        catalogs = {"omniai": {"gpt-6.1-sol": row, "claude-opus-5": claude}}
        config = opencode("OmniAi", "/omniai/v1", "openai-compatible/responses")
        config["providers"].update(opencode("OmniAi-Anthropic", "/omniai", "anthropic-compatible")["providers"])
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 2)
        self.assertIn("gpt-6.1-sol", config["providers"]["OmniAi"]["models"])
        self.assertIn("claude-opus-5", config["providers"]["OmniAi-Anthropic"]["models"])
        self.assertTrue(config["providers"]["OmniAi"]["models"]["gpt-6.1-sol"]["name"].startswith("OmniAi · "))
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 0)

    def test_turborouter_chat_destination(self):
        row = {"id": "deepseek-v4.1-flash", "display_name": "DeepSeek V4.1 Flash",
               "supported_endpoint_types": ["openai"]}
        catalogs = {"turborouter": {"deepseek-v4.1-flash": row}}
        config = opencode("TurboRouter-Chat", "/turborouter/v1", "openai-compatible")
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 1)
        self.assertIn("deepseek-v4.1-flash", config["providers"]["TurboRouter-Chat"]["models"])
        self.assertEqual(sync.update_agents(config, catalogs, omo=False, origin=ORIGIN), 0)

    def test_no_fake_codex_metadata_or_hidden_choices(self):
        invalid = [{**TEMPLATE, "visibility": "hide"}, {**TEMPLATE, "supported_in_api": False},
                   {**TEMPLATE, "model_messages": None}, {"slug": GPT}, {**TEMPLATE, "slug": "xingchi/" + GPT}]
        self.assertEqual(sync.catalog("codex", {"models": invalid}), {})
        self.assertEqual(sync.catalog("codex", {"models": [TEMPLATE]}), {GPT: TEMPLATE})


class FileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.path = self.home / ".config/opencode/opencode.jsonc"
        self.path.parent.mkdir(parents=True)
        self.output = io.StringIO()
        context = redirect_stdout(self.output)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def test_dry_run_apply_backup_and_no_op_with_comments_and_agent_pins(self):
        config = opencode("ExosAI", "/exosai/v1", "openai-compatible", {"old": {"name": "custom"}})
        config.update({"model": "Xingchi/custom", "agents": {"my-agent": {"model": {"providerID": "ExosAI", "model": "old"}}}})
        config["providers"]["ExosAI"]["settings"]["apiKey"] = "private-fixture"
        raw = b'\xef\xbb\xbf// preserve\r\n' + json.dumps(config).encode()[:-1] + b',}\r\n'
        self.path.write_bytes(raw)
        self.assertEqual(sync.sync(self.home, sources()), 0)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), raw)
        self.assertEqual(sync.sync(self.home, sources(), apply=True), 0)
        updated = self.path.read_bytes()
        parsed = client_json.loads(updated, jsonc=True)
        self.assertEqual(parsed["model"], config["model"])
        self.assertEqual(parsed["agents"], config["agents"])
        self.assertTrue(updated.startswith(b'\xef\xbb\xbf// preserve\r\n'))
        parsed["providers"]["ExosAI"]["models"].pop(FREE["id"])
        self.assertEqual(parsed, config)
        self.assertEqual(sync.sync(self.home, sources(), apply=True), 0)
        self.assertEqual(self.path.read_bytes(), updated)
        self.assertEqual([f.read_bytes() for f in self.path.parent.glob("*.bak-*")], [raw])
        self.assertNotIn("private-fixture", self.output.getvalue())
        self.assertIn("retained 1 agent", self.output.getvalue())

    def test_simultaneous_edit_and_failed_replace_preserve_original(self):
        change = sync.Change(self.path, b'{}', b'{"model": 1}', 1)
        self.path.write_bytes(b'{"edited": true}')
        with self.assertRaises(ValueError):
            change.save(True)
        self.assertEqual(self.path.read_bytes(), b'{"edited": true}')
        self.path.write_bytes(b'{}')
        with patch.object(Path, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            change.save(True)
        self.assertEqual(self.path.read_bytes(), b'{}')
        self.assertFalse(list(self.path.parent.glob(".sync-*")))

    def test_empty_catalog_and_invalid_config_cannot_replace_files(self):
        self.path.write_bytes(b'{"unfinished":')
        for catalogs in ({}, {"exosai": {}}, sources()):
            self.assertEqual(sync.sync(self.home, catalogs, apply=True), 1)
        self.assertEqual(self.path.read_bytes(), b'{"unfinished":')
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    @unittest.skipIf(sync.tomllib is None, "Codex needs Python 3.11+")
    def test_staged_codex_validation_and_preserved_toml(self):
        codex = self.home / ".codex"
        codex.mkdir()
        picker = codex / "picker.json"
        picker.write_bytes(b'{"models":[]}')
        config = codex / "config.toml"
        raw = (f"model_provider='local'\nmodel_catalog_json='{picker.as_posix()}'\n[model_providers.local]\n"
               f"base_url='{ORIGIN}/xingchi/v1'\nwire_api='responses'\nhttp_headers={{'X-Proxy-Model-Routing'='1'}}\n").encode()
        config.write_bytes(raw)
        catalogs = sources()
        del catalogs["codex"]
        self.assertEqual(sync.sync(self.home, catalogs, apply=True), 0)
        self.assertIn("ChatGPT Desktop / Codex  skipped (Codex model definitions unavailable or empty)", self.output.getvalue())
        self.assertEqual(picker.read_bytes(), b'{"models":[]}')
        with patch.object(sync, "_check_picker", side_effect=subprocess.CalledProcessError(1, "codex")):
            self.assertEqual(sync.sync(self.home, sources(), apply=True), 1)
        self.assertEqual(picker.read_bytes(), b'{"models":[]}')
        self.assertFalse(list(codex.glob("*.bak-*")))
        with patch.object(sync, "_check_picker") as check:
            self.assertEqual(sync.sync(self.home, sources(), apply=True), 0)
            self.assertIn("ChatGPT Desktop / Codex  updated picker.json (+1 entries)", self.output.getvalue())
            self.assertEqual(sync.sync(self.home, sources(), apply=True), 0)
            self.assertIn("ChatGPT Desktop / Codex  picker.json unchanged (1 listed models)", self.output.getvalue())
            check.assert_called_once()
        self.assertEqual([p.read_bytes() for p in codex.glob("*.bak-*")], [b'{"models":[]}'])
        self.assertEqual(config.read_bytes(), raw)
        self.assertEqual(json.loads(picker.read_bytes())["models"][0]["slug"], "xingchi/" + GPT)
        config.write_bytes(raw.replace(b"127.0.0.1", b"example.org"))
        self.assertIsNone(sync._picker_path(self.home, ORIGIN))
