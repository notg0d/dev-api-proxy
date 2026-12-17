"""Exercise readiness, measured traffic, console navigation, and graceful exits."""

import asyncio
import codecs
from contextlib import closing
import io
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import logging
import os
from pathlib import Path
import queue
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
import uvicorn

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import chat_proxy
import proxy
import xingchi_proxy
from request_guard import ProxyRequestGuard
from request_telemetry import SessionSnapshot
from service import SHUTDOWN_GRACE_S
from startup_status import DashboardStatus, TerminalStyle, build_dashboard
from terminal_dashboard import Dashboard, DashboardLog, dashboard_console
from version import VERSION


def traffic_stats():
    return {"http_requests_total": 0, "http_requests_active": 0, "http_errors_total": 0,
            "upstream_retries_total": 0}


class ConsoleSession:
    def __init__(self, command, environment):
        self.process = subprocess.Popen(command, cwd=ROOT, env=environment, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, encoding="utf-8", bufsize=1)
        self.chunks = queue.Queue()
        self.transcript = ""
        self.reader = threading.Thread(target=self.read_output, daemon=True)
        self.reader.start()

    def read_output(self):
        decoder = codecs.getincrementaldecoder("utf-8")()
        for chunk in iter(lambda: self.process.stdout.buffer.read1(4096), b""):
            self.chunks.put(decoder.decode(chunk))
        self.chunks.put(decoder.decode(b"", final=True))
        self.chunks.put(None)

    def until(self, text):
        deadline = time.monotonic() + 15
        while text not in re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", self.transcript):
            if time.monotonic() >= deadline:
                raise AssertionError("Timed out before " + text + ": " + self.transcript[-2000:])
            try:
                char = self.chunks.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                raise AssertionError("Timed out before " + text + ": " + self.transcript[-2000:]) from None
            if char is None:
                raise AssertionError("Proxy exited before " + text + ": " + self.transcript[-2000:])
            self.transcript += char

    def key(self, value):
        self.process.stdin.write(value)
        self.process.stdin.flush()

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=5)
        self.reader.join(timeout=2)
        self.process.stdin.close()
        self.process.stdout.close()


class ReadinessTests(unittest.IsolatedAsyncioTestCase):
    async def test_ready_requires_our_bound_process_and_expected_apis(self):
        server = uvicorn.Server(uvicorn.Config(FastAPI(), log_config=None))
        ui = Dashboard(mode="combined", host="::", port=9001, stats=traffic_stats(),
                       summary=lambda style: [], interactive=False, log=None)
        health = {"proxy": "dev-api-proxy", "pid": os.getpid(), "status": "ok", "listen": ":::9001",
                  "supported_apis": ["responses", "chat.completions"], "uptime_seconds": 3}
        calls = []

        def respond(request):
            calls.append(str(request.url))
            return httpx.Response(200, json=health)

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await ui.probe(client, server)
            self.assertEqual(calls, [])
            self.assertEqual(ui.status.phase, "Starting")
            server.started = True
            for changes in ({"pid": -1}, {"supported_apis": ["responses"]}, {"listen": "127.0.0.1:8789"}):
                with self.subTest(changes=changes):
                    original = dict(health)
                    health.update(changes)
                    await ui.probe(client, server)
                    self.assertEqual(ui.status.phase, "Unavailable")
                    health.clear()
                    health.update(original)
            await ui.probe(client, server)
            self.assertEqual(ui.status.phase, "Ready")
            self.assertEqual(ui.status.uptime, 3)
            self.assertEqual(calls[-1], "http://[::1]:9001/_health")

    async def test_failed_health_read_replaces_previous_ready_state(self):
        server = uvicorn.Server(uvicorn.Config(FastAPI(), log_config=None))
        server.started = True
        ui = Dashboard(mode="responses", host="127.0.0.1", port=8789, stats=traffic_stats(),
                       summary=lambda style: [], interactive=False, log=None)
        ui.status = DashboardStatus(phase="Ready", detail="Previously verified", uptime=1)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(503))) as client:
            await ui.probe(client, server)
        self.assertEqual(ui.status.phase, "Unavailable")


class TrafficTests(unittest.IsolatedAsyncioTestCase):
    async def test_both_modes_count_each_client_request_once_and_exclude_diagnostics(self):
        for module in (proxy, chat_proxy):
            with self.subTest(mode=module.__name__), patch.object(proxy, "PROXY_AUTH_TOKEN", ""):
                before = {key: proxy.STATS[key] for key in traffic_stats()}
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=module.app), base_url="http://local") as client:
                    await client.get("/_health")
                    await client.get("/_stats")
                    response = await client.post("/v1/responses", json={})
                    counters = (await client.get("/_health")).json().get("responses_stats", proxy.STATS)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(counters["http_requests_total"], before["http_requests_total"] + 1)
                self.assertEqual(counters["http_errors_total"], before["http_errors_total"] + 1)
                self.assertEqual(counters["http_requests_active"], before["http_requests_active"])

    async def test_active_request_is_held_until_stream_finishes_without_buffering(self):
        opened, release = asyncio.Event(), asyncio.Event()
        stats = {"requests_rejected_total": 0}
        sent = []

        async def upstream(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"first", "more_body": True})
            opened.set()
            await release.wait()
            await send({"type": "http.response.body", "body": b"last"})

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(message):
            sent.append(message)

        guard = ProxyRequestGuard(upstream, token=lambda: "", max_body_bytes=lambda: 1024,
                                  upload_timeout_s=lambda: 10, stats=stats)
        request = asyncio.create_task(guard({"type": "http", "method": "POST", "path": "/v1/responses", "headers": []}, receive, send))
        try:
            await asyncio.wait_for(opened.wait(), 2)
            self.assertEqual(stats["http_requests_active"], 1)
            self.assertEqual(sent[-1]["body"], b"first")
        finally:
            release.set()
            await request
        self.assertEqual(stats["http_requests_active"], 0)
        self.assertEqual(stats["http_requests_total"], 1)
        self.assertEqual(sent[-1]["body"], b"last")

    async def test_retry_counter_tracks_repeated_transport_launches(self):
        calls = 0

        def respond(request):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise httpx.ConnectError("fixture connection failure", request=request)
            return httpx.Response(200, json={"ok": True})

        before = proxy.STATS["upstream_retries_total"]
        with patch("proxy.asyncio.sleep", return_value=None):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                response = await proxy._send_with_transport_retry(client, "GET", "http://fixture/v1/models", {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(proxy.STATS["upstream_retries_total"], before + 1)

    async def test_outer_recovery_counts_each_retry_and_exosai_keeps_one_attempt(self):
        for path, retries in (("/v1/responses", 1), ("/xingchi/v1/responses", 1),
                              ("/freegg/v1/responses", 1), ("/exosai/v1/responses", 0)):
            with self.subTest(path=path):
                calls = []

                def respond(request):
                    calls.append(request)
                    if len(calls) == 1:
                        return httpx.Response(503, json={"error": {"code": "server_error", "message": "temporarily unavailable"}})
                    return httpx.Response(200, json={"id": "resp_fixture", "output": []})

                before = proxy.STATS["upstream_retries_total"]
                async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as upstream:
                    with patch.object(proxy, "_SHARED_CLIENT", upstream), patch.object(proxy, "PROXY_AUTH_TOKEN", ""), \
                            patch.object(proxy, "_sleep_unless_disconnected", return_value=True), \
                            patch.object(xingchi_proxy, "_wait_retry", return_value=None):
                        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=proxy.app), base_url="http://local") as client:
                            response = await client.post(path, json={"model": "fixture", "input": "hello"})
                self.assertEqual(response.status_code, 200 if retries else 503)
                self.assertEqual(len(calls), retries + 1)
                self.assertEqual(proxy.STATS["upstream_retries_total"], before + retries)


class RenderingTests(unittest.TestCase):
    def test_session_cost_is_visible_on_dashboard_and_sessions_after_narrow_reflow(self):
        session = SessionSnapshot("request-a", "xingchi", "gpt-5", "/v1/responses", 2.5, 1, 0, "sse",
                                  "streaming", 512, Decimal("0.0018"), "usage; list price")
        for view in ("dashboard", "sessions"):
            for columns, rows in ((40, 18), (80, 24), (120, 36)):
                with self.subTest(view=view, columns=columns, rows=rows):
                    frame = build_dashboard(mode="combined", version=VERSION, base_url="http://127.0.0.1:8789",
                        status=DashboardStatus(phase="Ready", active=1), terminal=TerminalStyle(columns, unicode=False),
                        rows=rows, view=view, sessions=(session,))
                    self.assertIn("$0.0018", "\n".join(frame.lines))
                    self.assertEqual(len(frame.lines), rows)
                    self.assertTrue(all(len(line) == columns for line in frame.lines))

    def test_full_terminal_dimensions_and_live_session_details(self):
        session = SessionSnapshot("request-a", "xingchi", "gpt-live", "/v1/responses", 2.5, 2, 1, "sse", "streaming", 512)
        for columns, rows in ((20, 8), (24, 12), (40, 18), (80, 24), (140, 44)):
            for view in ("dashboard", "sessions", "models", "logs", "health", "config"):
                with self.subTest(columns=columns, rows=rows, view=view):
                    frame = build_dashboard(
                        mode="combined", version=VERSION, base_url="http://127.0.0.1:8789",
                        status=DashboardStatus(phase="Ready", active=1), terminal=TerminalStyle(columns, unicode=False),
                        rows=rows, view=view, sessions=(session,),
                        model_lines=["Primary: ready", "gpt-catalog  context 32,768"],
                    )
                    self.assertEqual(len(frame.lines), rows)
                    self.assertTrue(all(len(line) == columns for line in frame.lines))
                    if view == "sessions" and columns >= 40:
                        self.assertIn("gpt-live", "\n".join(frame.lines))
                        self.assertIn("streaming", "\n".join(frame.lines))

    def test_changed_line_updates_do_not_clear_steady_screen(self):
        ui = Dashboard(mode="combined", host="127.0.0.1", port=8789, stats=traffic_stats(),
                       summary=lambda style: [], interactive=True, log=None)
        ui.animations = False
        stream = io.StringIO()
        with patch("terminal_dashboard.shutil.get_terminal_size", return_value=os.terminal_size((80, 24))), \
             patch("terminal_dashboard.sys.stdout", stream):
            ui.render()
            first = stream.getvalue()
            stream.seek(0)
            stream.truncate()
            ui.render()
            self.assertEqual(stream.getvalue(), "")
            ui.stats["http_requests_total"] += 1
            ui.render()
            update = stream.getvalue()
        self.assertIn("\x1b[2J", first)
        self.assertNotIn("\x1b[2J", update)
        self.assertLess(len(update), len(first) // 2)

    def test_models_search_provider_selection_and_motion_keys(self):
        ui = Dashboard(mode="combined", host="127.0.0.1", port=8789, stats=traffic_stats(),
                       summary=lambda style: [], interactive=True, log=None)
        server = uvicorn.Server(uvicorn.Config(FastAPI(), log_config=None))
        ui.handle_key("m", server)
        self.assertEqual(ui.view, "models")
        ui.handle_key("2", server)
        self.assertEqual(ui.selected_provider, 1)
        ui.handle_key("/", server)
        for key in "gpt":
            ui.handle_key(key, server)
        ui.handle_key("\r", server)
        self.assertEqual(ui.model_query, "gpt")
        self.assertFalse(server.should_exit)
        ui.handle_key("r", server)
        self.assertTrue(ui.model_refresh_requested)
        ui.handle_key("a", server)
        self.assertFalse(ui.animations)
        ui.handle_key("s", server)
        self.assertEqual(ui.view, "sessions")
        ui.handle_key("", server)
        self.assertTrue(server.should_exit)

    def test_views_keep_shortcuts_inside_narrow_and_short_viewports(self):
        for columns, rows in ((40, 18), (60, 24), (100, 30)):
            for view in ("dashboard", "health", "logs", "config"):
                with self.subTest(columns=columns, rows=rows, view=view):
                    frame = build_dashboard(
                        mode="combined", version=VERSION, base_url="http://127.0.0.1:8789",
                        status=DashboardStatus(phase="Unavailable", detail="Health check failed"),
                        terminal=TerminalStyle(columns, unicode=False), rows=rows, view=view,
                        logs=["long event " * 30] * 20,
                        configuration=proxy.startup_summary(mode="combined", port=8789,
                                                            terminal=TerminalStyle(columns, unicode=False), framed=False),
                    )
                    lines = frame.lines
                    self.assertLessEqual(len(lines), rows)
                    self.assertTrue(all(len(line) <= columns for line in lines))
                    self.assertIn("Ctrl+C Stop", "\n".join(lines))
                    self.assertIn("Q Stop", "\n".join(lines))
                    if view == "config" and columns < 88:
                        self.assertNotIn("Key source", "\n".join(lines))
                    if view == "dashboard":
                        for metric in ("Uptime", "Requests", "Active", "Retries", "HTTP errors"):
                            self.assertIn(metric, "\n".join(lines))
                        rendered = "\n".join(lines)
                        for feature in ("All APIs", "http://127.0.0.1:8789", "Responses + Chat"):
                            self.assertIn(feature, rendered)
                        providers = (("Xingchi", "OmniAi", "FreeGG", "ExosAI", "OpenMinds", "TurboRouter") if columns < 60 else
                                     ("/xingchi/v1", "/omniai/v1", "/freegg/v1", "/exosai/v1", "/openminds/v1", "/turborouter/v1"))
                        for provider in providers:
                            self.assertIn(provider, rendered)

    def test_health_view_lists_every_primary_and_native_api_path(self):
        for columns, rows in ((40, 18), (80, 24)):
            with self.subTest(columns=columns):
                frame = build_dashboard(
                    mode="combined", version=VERSION, base_url="http://127.0.0.1:8789",
                    status=DashboardStatus(phase="Ready", detail="Local listener health verified"),
                    terminal=TerminalStyle(columns, unicode=False), rows=rows, view="health",
                )

                rendered = "\n".join(frame.lines)
                features = ("http://127.0.0.1:8789/_health", "Responses + Chat",
                            "Xingchi", "OmniAi", "FreeGG", "ExosAI", "OpenMinds", "TurboRouter") if columns < 60 else (
                            "http://127.0.0.1:8789/_health", "Responses + Chat Completions",
                            "/xingchi/v1", "/omniai/v1", "/freegg/v1", "/exosai/v1", "/openminds/v1", "/turborouter/v1")
                for feature in features:
                    self.assertIn(feature, rendered)

    def test_scroll_clamps_to_content_end_so_one_key_can_scroll_back(self):
        options = dict(mode="responses", version=VERSION, base_url="http://127.0.0.1:8789",
                       status=DashboardStatus(), terminal=TerminalStyle(60, unicode=False), rows=18,
                       view="logs", logs=[f"entry {n}" for n in range(30)])
        end = build_dashboard(**options, scroll=1000)
        previous = build_dashboard(**options, scroll=end.scroll - 1)
        self.assertLess(end.scroll, 1000)
        self.assertNotEqual(previous.lines, end.lines)

    def test_log_capture_redacts_before_display_and_disk_and_restores_console(self):
        root = logging.getLogger()
        original = list(root.handlers)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "proxy.log"
            handler = DashboardLog(path, lambda text: text.replace("fixture-secret", "[redacted]"))
            output = io.StringIO()
            with patch("terminal_dashboard.sys.stdout", output):
                with self.assertRaisesRegex(RuntimeError, "fixture exit"):
                    with dashboard_console(handler):
                        root.warning("token=fixture-secret")
                        raise RuntimeError("fixture exit")
            self.assertEqual(root.handlers, original)
            self.assertIn("[redacted]", path.read_text(encoding="utf-8"))
            self.assertNotIn("fixture-secret", "".join(handler.lines))
            self.assertIn("\x1b[?25h\x1b[?1049l", output.getvalue())

    def test_log_view_excludes_health_access_requests_without_discarding_disk_logs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "proxy.log"
            with closing(DashboardLog(path, lambda text: text)) as handler:
                access = logging.Logger("uvicorn.access", logging.INFO)
                access.addHandler(handler)
                for target in ("/v1/models", "/_healthz", "/_health", "/_health?probe=dashboard"):
                    access.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1234", "GET", target, "1.1", 200)
                diagnostics = logging.Logger("dev-api-proxy.responses", logging.WARNING)
                diagnostics.addHandler(handler)
                diagnostics.warning("Health check failed for /_health")
                visible = "\n".join(handler.recent())
            self.assertIn('GET /v1/models HTTP/1.1', visible)
            self.assertIn('GET /_healthz HTTP/1.1', visible)
            self.assertIn("Health check failed for /_health", visible)
            self.assertNotIn('GET /_health HTTP/1.1', visible)
            self.assertNotIn('GET /_health?probe=dashboard HTTP/1.1', visible)
            saved = path.read_text(encoding="utf-8")
            self.assertIn('GET /_health HTTP/1.1', saved)
            self.assertIn('GET /_health?probe=dashboard HTTP/1.1', saved)


class ConsoleProcessTests(unittest.TestCase):
    def environment(self):
        return {**os.environ, **dict.fromkeys((
                    "CODEX_GATEWAY_API_KEY", "AGENTROUTER_API_KEY", "CODEX_AGENTROUTER_GATEWAY_KEY",
                    "XINGCHI_API_KEY", "XINGCHI_ANTHROPIC_API_KEY", "FREEGG_API_KEY", "EXOSAI_API_KEY",
                    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
                ), ""), "NO_PROXY": "*", "no_proxy": "*",
                "PYTHONIOENCODING": "utf-8", "TERM": "xterm-256color",
                "AGENTROUTER_UPSTREAM": "http://127.0.0.1:1", "PROXY_AUTH_TOKEN": "",
                "PROXY_SUPPRESS_STARTUP_SUMMARY": "0"}

    def test_console_worker_ignores_inherited_proxy_and_upstream_credentials(self):
        forwarded = []

        class ProxyTrap(BaseHTTPRequestHandler):
            def do_GET(self):
                forwarded.append(self.headers.get("Authorization"))
                self.send_response(418)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), ProxyTrap) as trap:
            trap_thread = threading.Thread(target=trap.serve_forever, daemon=True)
            trap_thread.start()
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            proxy_url = f"http://127.0.0.1:{trap.server_port}"
            inherited = {name: proxy_url for name in (
                "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")}
            inherited.update(NO_PROXY="", no_proxy="", CODEX_GATEWAY_API_KEY="fixture-private-gateway-key",
                             AGENTROUTER_API_KEY="fixture-private-primary-key")
            console = None
            try:
                with patch.dict(os.environ, inherited):
                    console = ConsoleSession([sys.executable, "-B", "chat_proxy.py", "--port", str(port), "--dashboard"],
                                             self.environment())
                console.until("Local listener health verified")
                response = httpx.get(f"http://127.0.0.1:{port}/v1/models", timeout=10, trust_env=False)
                self.assertEqual(response.status_code, 502)
                self.assertEqual(forwarded, [])
            finally:
                if console is not None:
                    console.close()
                trap.shutdown()
                trap_thread.join(timeout=2)

    def test_real_entrypoints_verify_health_navigate_and_stop(self):
        for entry in ("proxy.py", "chat_proxy.py"):
            with self.subTest(entry=entry), socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            reservation.close()
            console = ConsoleSession([sys.executable, "-B", entry, "--port", str(port), "--dashboard"], self.environment())
            try:
                console.until("Local listener health verified")
                self.assertIn(f"v{VERSION}", console.transcript)
                response = httpx.get(f"http://127.0.0.1:{port}/v1/models", timeout=10, trust_env=False)
                self.assertEqual(response.status_code, 502)
                health = httpx.get(f"http://127.0.0.1:{port}/_health", trust_env=False).json()
                counters = health.get("responses_stats", health["stats"])
                self.assertEqual(counters["http_requests_total"], 1)
                self.assertEqual(counters["http_errors_total"], 1)
                self.assertEqual(counters["upstream_retries_total"], 1)
                console.key("h")
                console.until("Listener health")
                console.key("l")
                console.until("Recent logs")
                console.until("primary failed 502")
                console.key("l")
                console.until("Log details")
                console.until(f'id={response.headers["x-proxy-request-id"]}')
                self.assertNotIn("GET /_health HTTP/", console.transcript)
                console.key("c")
                console.until("Provider routes")
                console.until("Primary  /v1  [client")
                console.key("d")
                console.key("q" if entry == "proxy.py" else "\x03")
                console.until("Status       Stopped.")
                self.assertEqual(console.process.wait(timeout=10), 0)
                self.assertIn("\x1b[?25h\x1b[?1049l", console.transcript)
                with socket.socket() as probe:
                    self.assertNotEqual(probe.connect_ex(("127.0.0.1", port)), 0)
            finally:
                console.close()

    def test_stop_drains_an_accepted_request_before_the_process_exits(self):
        fixture = '''import asyncio, os, sys, time
from pathlib import Path
from fastapi import FastAPI
from request_guard import ProxyRequestGuard
from terminal_dashboard import run_server
app = FastAPI()
port = int(sys.argv[1])
release = Path(sys.argv[2])
started = time.monotonic()
stats = {"http_requests_total":0,"http_requests_active":0,"http_errors_total":0,"upstream_retries_total":0}
app.add_middleware(ProxyRequestGuard,token=lambda:"",max_body_bytes=lambda:1024,upload_timeout_s=lambda:5,stats=stats)
@app.get("/_health")
async def health():
    return {"status":"ok","proxy":"dev-api-proxy","pid":os.getpid(),"listen":f"127.0.0.1:{port}","supported_apis":["responses"],"uptime_seconds":time.monotonic()-started}
@app.get("/v1/models")
async def held_request():
    while not release.exists():
        await asyncio.sleep(0.01)
    return {"result":"completed"}
raise SystemExit(run_server(app,mode="responses",host="127.0.0.1",port=port,stats=stats,summary=lambda style:[],redact=lambda text:text,dashboard=True))
'''
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        with tempfile.TemporaryDirectory() as directory:
            release = Path(directory) / "release"
            console = ConsoleSession([sys.executable, "-B", "-c", fixture, str(port), str(release)], self.environment())
            result = queue.Queue()

            def request():
                try:
                    result.put(httpx.get(f"http://127.0.0.1:{port}/v1/models", timeout=15, trust_env=False))
                except httpx.HTTPError as exc:
                    result.put(exc)

            client = threading.Thread(target=request, daemon=True)
            try:
                console.until("Local listener health verified")
                client.start()
                console.until("Active       1")
                console.key("q")
                console.until("Waiting for active requests to finish")
                self.assertIsNone(console.process.poll())
                release.write_text("finish", encoding="utf-8")
                response = result.get(timeout=10)
                self.assertIsInstance(response, httpx.Response)
                self.assertEqual(response.json(), {"result": "completed"})
                console.until("Status       Stopped.")
                self.assertEqual(console.process.wait(timeout=10), 0)
            finally:
                release.touch(exist_ok=True)
                console.close()
                if client.ident is not None:
                    client.join(timeout=2)

    def test_q_and_sigint_cancel_a_stalled_request_after_the_shutdown_grace(self):
        fixture = '''import asyncio, os, signal, sys
from pathlib import Path
from fastapi import FastAPI
import terminal_dashboard as terminal
port = int(sys.argv[1])
directory = Path(sys.argv[2])
dashboard = sys.argv[3] == "q"
log_handler = terminal.DashboardLog
terminal.DashboardLog = lambda path, redact: log_handler(directory / "fixture.log", redact)
app = FastAPI()
stats = {"http_requests_total":0,"http_requests_active":0,"http_errors_total":0,"upstream_retries_total":0}
@app.get("/_health")
async def health():
    return {"status":"ok","proxy":"dev-api-proxy","pid":os.getpid(),"listen":f"127.0.0.1:{port}","supported_apis":["responses"],"uptime_seconds":0}
@app.get("/v1/models")
async def stalled_request():
    (directory / "started").touch()
    try:
        if not dashboard:
            while not (directory / "sigint").exists():
                await asyncio.sleep(0.01)
            signal.raise_signal(signal.SIGINT)
        await asyncio.Event().wait()
    finally:
        (directory / "cancelled").touch()
raise SystemExit(terminal.run_server(app,mode="responses",host="127.0.0.1",port=port,stats=stats,summary=lambda style:[],redact=lambda text:text,dashboard=dashboard))
'''
        for control in ("q", "sigint"):
            with self.subTest(control=control), tempfile.TemporaryDirectory() as temporary, socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
                reservation.close()
                directory = Path(temporary)
                console = ConsoleSession([sys.executable, "-B", "-c", fixture, str(port), temporary, control], self.environment())
                pending = socket.socket()
                try:
                    console.until("Local listener health verified")
                    pending.settimeout(2)
                    pending.connect(("127.0.0.1", port))
                    pending.sendall(b"GET /v1/models HTTP/1.1\r\nHost: localhost\r\n\r\n")
                    deadline = time.monotonic() + 3
                    while not (directory / "started").exists() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue((directory / "started").exists())
                    if control == "q":
                        console.key("q")
                    else:
                        (directory / "sigint").touch()
                    self.assertEqual(console.process.wait(timeout=SHUTDOWN_GRACE_S + 4), 0)
                    self.assertTrue((directory / "cancelled").exists())
                    console.until("Status       Stopped.")
                    self.assertIn("Waiting for active requests to finish", console.transcript)
                    with socket.socket() as probe:
                        self.assertNotEqual(probe.connect_ex(("127.0.0.1", port)), 0)
                finally:
                    pending.close()
                    console.close()

    def test_bind_failure_never_reports_ready_and_returns_failure(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            proc = subprocess.run([sys.executable, "-B", "proxy.py", "--port", str(listener.getsockname()[1]), "--no-dashboard"],
                                  cwd=ROOT, env=self.environment(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, encoding="utf-8", timeout=15)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Status       Failed.", proc.stdout)
        self.assertNotIn("Local listener health verified", proc.stdout)
        self.assertNotIn("\x1b", proc.stdout)


if __name__ == "__main__":
    unittest.main()
