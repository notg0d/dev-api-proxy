"""Verify shared startup output, credential safety, and duplicate suppression."""

import contextlib
import io
import os
import re
import sys
import unicodedata
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chat_proxy
import proxy
from startup_status import TerminalStyle, build_summary, display_url, format_bytes, terminal_style


class StartupStatusTests(unittest.TestCase):
    def test_public_configuration_and_ipv6_probe(self):
        lines = build_summary(
            mode="combined", host="::", port=9001,
            providers=[("Primary", "https://username:private-key@example.com/v1?token=secret#private", "/v1", True),
                       ("FreeGG", "https://freegg.app", "/freegg/v1", False)],
            session_filter="session filter: disabled (mode 0)", auth_enabled=True,
            max_body_bytes=1073741824, max_sse_frame_bytes=8388608,
            connect_timeout_s=20, read_timeout_s=600,
            log_path="logs/proxy.log", control="background supervisor",
        )
        text = "\n".join(lines)
        self.assertIn("http://[::]:9001 (firewall required)", text)
        self.assertIn("http://[::1]:9001/_health", text)
        self.assertIn("Responses + Chat Completions", text)
        self.assertRegex(text, r"Provider +Local path +Key source +Upstream\n")
        self.assertRegex(text, r"Primary +/v1 +client/fallback +https://example\.com/v1\n")
        self.assertRegex(text, r"FreeGG +/freegg/v1 +client +https://freegg\.app\n")
        self.assertIn("upload 1 GiB; SSE frame 8 MiB", text)
        self.assertIn("X-Proxy-Token required", text)
        self.assertIn("Log          logs/proxy.log", text)
        self.assertIn("Control      background supervisor", text)
        self.assertNotIn("\x1b", text)
        for secret in ("username", "private-key", "secret", "#private"):
            self.assertNotIn(secret, text)

    def test_byte_sizes_and_invalid_url_redaction(self):
        for size, expected in ((0, "0 B"), (512, "512 B"), (1024, "1 KiB"), (20971520, "20 MiB")):
            self.assertEqual(format_bytes(size), expected)
        for raw in ("private-key", "https://host:badport", "file:///private-key"):
            self.assertEqual(display_url(raw), "[invalid upstream URL]")
        self.assertEqual(display_url("https://[::1]:1234/?key=secret"), "https://[::1]:1234")

    def test_summary_does_not_disclose_provider_keys(self):
        output = io.StringIO()
        with patch.dict(os.environ, {"XINGCHI_API_KEY": "private-xingchi-key", "FREEGG_API_KEY": "private-freegg-key",
                                     "EXOSAI_API_KEY": "private-exosai-key"},
                        clear=True), \
                patch.object(proxy, "PROXY_AUTH_TOKEN", "private-local-token"), contextlib.redirect_stdout(output):
            proxy.print_startup_summary(mode="combined", host="127.0.0.1", port=8789)
        text = output.getvalue()
        self.assertEqual(text.count("dev-api-proxy | combined"), 1)
        self.assertIn("Version      " + proxy.VERSION, text)
        self.assertRegex(text, r"Xingchi +/xingchi/v1 +client/fallback ")
        self.assertRegex(text, r"FreeGG +/freegg/v1 +client/fallback ")
        self.assertRegex(text, r"ExosAI +/exosai/v1 +client/fallback ")
        self.assertNotIn("private-", text)
        self.assertNotIn("No fallback AgentRouter", text)


class TerminalStartupTests(unittest.TestCase):
    def test_terminal_width_preserves_routes_urls_and_wide_log_paths(self):
        upstream = "https://username:private-key@example.com/" + "a" * 100 + "?token=secret"
        log_path = "logs/" + "\u4ee3\u7406" * 12 + "/proxy.log"
        for columns in (30, 40, 60, 80, 100, 120):
            with self.subTest(columns=columns):
                lines = build_summary(
                    mode="combined", host="::", port=9001,
                    providers=[("Primary", upstream, "/v1", True)],
                    session_filter="session filter: disabled (mode 0)", auth_enabled=True,
                    max_body_bytes=1073741824, max_sse_frame_bytes=8388608,
                    connect_timeout_s=20, read_timeout_s=600, log_path=log_path,
                    terminal=TerminalStyle(min(columns, 108), unicode=False),
                )
                content = "".join(line[4:-2].strip().replace(" ", "") for line in lines if line.startswith("  | "))
                for expected in ("https://example.com/" + "a" * 100, "/v1", "client/fallback", log_path,
                                 "http://[::1]:9001/_health", "http://[::1]:9001/_stats"):
                    self.assertIn(expected, content)
                for line in lines:
                    cells = sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in line)
                    self.assertLessEqual(cells, columns)
                for secret in ("username", "private-key", "token=secret"):
                    self.assertNotIn(secret, "\n".join(lines))

    def test_terminal_capabilities_respect_redirects_encoding_and_no_color(self):
        with io.TextIOWrapper(io.BytesIO(), encoding="ascii") as stream, \
                patch("startup_status.sys.stdout", stream), patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(terminal_style())
            style = terminal_style(80, True)
            self.assertEqual(style, TerminalStyle(80, color=True, unicode=False))
            with patch.dict(os.environ, {"NO_COLOR": "1"}):
                self.assertEqual(terminal_style(80, True), TerminalStyle(80, unicode=False))
            with patch.dict(os.environ, {"TERM": "dumb"}):
                self.assertIsNone(terminal_style(80, True))
            with patch.object(stream, "isatty", return_value=True), \
                    patch("startup_status.shutil.get_terminal_size", return_value=os.terminal_size((72, 24))):
                self.assertEqual(terminal_style(color=False), TerminalStyle(72, unicode=False))
            self.assertIsNone(terminal_style(0, True))

    def test_launcher_console_override_styles_output_without_disclosing_keys(self):
        output = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", write_through=True)
        try:
            with patch.dict(os.environ, {"XINGCHI_API_KEY": "private-xingchi-key"}, clear=True), \
                    contextlib.redirect_stdout(output):
                proxy.print_startup_summary(mode="combined", terminal_width=80, terminal_color=True)
            text = output.buffer.getvalue().decode("utf-8")
            self.assertIn("\x1b[1;36m", text)
            plain = re.sub(r"\x1b\[[0-9;]*m", "", text)
            self.assertIn("\u256d", plain)
            self.assertIn("Xingchi  /xingchi/v1  [client/fallback]", plain)
            self.assertNotIn("private-xingchi-key", plain)
        finally:
            output.close()


class StartupLifespanTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_application_prints_one_summary(self):
        for module, mode in ((proxy, "responses"), (chat_proxy, "combined")):
            output = io.StringIO()
            with patch.object(module, "LISTEN_HOST", "127.0.0.1"), patch.object(proxy, "_SHARED_CLIENT", None), \
                    patch.dict(os.environ, {}, clear=True), contextlib.redirect_stdout(output):
                async with module._app_lifespan(module.app):
                    pass
            self.assertEqual(output.getvalue().count(f"dev-api-proxy | {mode}"), 1)
            self.assertIn("/xingchi/v1", output.getvalue())
            self.assertIn("/freegg/v1", output.getvalue())
            self.assertIn("/exosai/v1", output.getvalue())

    async def test_launcher_suppresses_only_the_duplicate_worker_summary(self):
        for module in (proxy, chat_proxy):
            output = io.StringIO()
            with patch.object(module, "LISTEN_HOST", "127.0.0.1"), patch.object(proxy, "_SHARED_CLIENT", None), \
                    patch.dict(os.environ, {"PROXY_SUPPRESS_STARTUP_SUMMARY": "1"}), contextlib.redirect_stdout(output):
                async with module._app_lifespan(module.app):
                    pass
            self.assertEqual(output.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
