"""Run Uvicorn with verified local readiness and an optional terminal dashboard."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import replace
import logging
import os
from pathlib import Path
import queue
import re
import shutil
import sys
import threading
import time

import httpx
from fastapi import FastAPI
import uvicorn

from service import SHUTDOWN_GRACE_S, RotatingFileLogger
from startup_status import DashboardStatus, TerminalStyle, build_dashboard, terminal_style
from version import VERSION


STOPPING_DETAIL = f"Waiting for active requests to finish (up to {SHUTDOWN_GRACE_S}s)"


class DashboardLog(logging.Handler):
    """Keep a bounded log view and reuse the supervisor's rotating file sink."""

    def __init__(self, path: Path, redact: Callable[[str], str]) -> None:
        super().__init__()
        self.lines: deque[str] = deque(maxlen=100)
        self.summary_lines: deque[str] = deque(maxlen=100)
        self.sink = RotatingFileLogger(path)
        self.redact = redact
        self.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        line = self.redact(self.format(record))
        if not (record.name == "uvicorn.access"
                and re.search(r'"[A-Z]+ /_health(?:\?[^ ]*)? HTTP/', line)):
            stamp = time.strftime("%H:%M:%S", time.localtime(record.created))
            self.lines.append(f"{stamp} {line}")
            compact = getattr(record, "proxy_compact", None)
            if compact:
                self.summary_lines.append(f"{stamp} {self.redact(compact)}")
            elif record.levelno >= logging.WARNING and not getattr(record, "proxy_detail", False):
                self.summary_lines.append(f"{stamp} {line}")
        self.sink.write_raw(line)

    def recent(self, *, summary: bool = False) -> tuple[str, ...]:
        self.acquire()
        try:
            return tuple(reversed(self.summary_lines if summary else self.lines))
        finally:
            self.release()


class TerminalInput:
    """Nonblocking key input; the console's Ctrl+C signal remains enabled."""

    def __init__(self) -> None:
        self.pending: queue.Queue[str] = queue.Queue()
        self.fd: int | None = None

    @contextmanager
    def capture(self) -> Iterator[None]:
        if not sys.stdin.isatty():
            def read_pipe() -> None:
                while True:
                    key = os.read(sys.stdin.fileno(), 1).decode("ascii", errors="ignore")
                    self.pending.put(key)
                    if not key:
                        return
            threading.Thread(target=read_pipe, name="dashboard-input", daemon=True).start()
            yield
        elif os.name == "nt":
            yield
        else:
            import termios
            import tty

            self.fd = sys.stdin.fileno()
            saved = termios.tcgetattr(self.fd)
            try:
                tty.setcbreak(self.fd)
                yield
            finally:
                termios.tcsetattr(self.fd, termios.TCSADRAIN, saved)

    def read(self) -> str | None:
        if not sys.stdin.isatty():
            try:
                return self.pending.get_nowait()
            except queue.Empty:
                return None
        if os.name == "nt":
            import msvcrt

            if msvcrt.kbhit():
                key = msvcrt.getwch()
                if key in ("\x00", "\xe0"):
                    msvcrt.getwch()
                    return None
                return key
            return None
        import select

        if self.fd is not None and select.select([self.fd], [], [], 0)[0]:
            return os.read(self.fd, 1).decode("ascii", errors="ignore")
        return None


class Dashboard:
    def __init__(
        self, *, mode: str, host: str, port: int, stats: Mapping[str, int | float],
        summary: Callable[[TerminalStyle | None], list[str]], interactive: bool, log: DashboardLog | None,
    ) -> None:
        self.mode, self.host, self.port = mode, host, port
        probe_host = host.strip("[]")
        probe_host = "127.0.0.1" if probe_host in ("0.0.0.0", "*") else "::1" if probe_host == "::" else probe_host
        self.base_url = f"http://{'[' + probe_host + ']' if ':' in probe_host else probe_host}:{port}"
        self.stats, self.summary, self.interactive, self.log = stats, summary, interactive, log
        self.status = DashboardStatus()
        self.view = "dashboard"
        self.scroll = 0
        self.ready = False
        self.keys = TerminalInput()
        self.last_plain_phase = ""

    async def probe(self, client: httpx.AsyncClient, server: uvicorn.Server) -> None:
        if not server.started:
            return
        try:
            response = await client.get(self.base_url + "/_health")
            response.raise_for_status()
            health = response.json()
            required = {"responses", "chat.completions"} if self.mode == "combined" else {"responses"}
            valid = (isinstance(health, dict) and health.get("status") == "ok"
                     and health.get("proxy") == "dev-api-proxy" and health.get("pid") == os.getpid()
                     and health.get("listen") == f"{self.host}:{self.port}"
                     and isinstance(health.get("supported_apis"), list)
                     and required.issubset(health["supported_apis"]))
            if not valid:
                self.status = replace(self.status, phase="Unavailable", detail="Listener identity or API capabilities did not match")
                return
            self.ready = True
            self.status = replace(self.status, phase="Ready", detail="Local listener health verified", uptime=float(health["uptime_seconds"]))
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            self.status = replace(self.status, phase="Unavailable", detail="Local listener health could not be verified")

    def handle_key(self, key: str, server: uvicorn.Server) -> None:
        key = key.lower()
        if key in ("q", "\x03", ""):
            server.should_exit = True
            self.status = replace(self.status, phase="Stopping", detail=STOPPING_DETAIL)
        elif key == "l":
            self.view = "log_detail" if self.view == "logs" else "logs"
            self.scroll = 0
        elif key in ("d", "h", "c"):
            self.view = {"d": "dashboard", "h": "health", "c": "config"}[key]
            self.scroll = 0
        elif key == "j":
            self.scroll += 1
        elif key == "k":
            self.scroll = max(0, self.scroll - 1)

    def render(self) -> None:
        self.status = replace(
            self.status, requests=int(self.stats["http_requests_total"]), active=int(self.stats["http_requests_active"]),
            retries=int(self.stats["upstream_retries_total"]), errors=int(self.stats["http_errors_total"]),
        )
        if not self.interactive:
            if self.status.phase != self.last_plain_phase:
                print(f"  Status       {self.status.phase}: {self.status.detail}", flush=True)
                self.last_plain_phase = self.status.phase
            return
        size = shutil.get_terminal_size()
        style = terminal_style(size.columns) or TerminalStyle(min(size.columns, 108), unicode=False)
        frame = build_dashboard(
            mode=self.mode, version=VERSION, base_url=self.base_url, status=self.status, terminal=style,
            rows=size.lines, view=self.view, logs=self.log.recent(summary=self.view != "log_detail") if self.log is not None else (),
            configuration=self.summary(style) if self.view == "config" else (), scroll=self.scroll,
        )
        self.scroll = frame.scroll
        sys.stdout.write("\x1b[H\x1b[2J" + "\n".join(frame.lines))
        sys.stdout.flush()

    async def monitor(self, server: uvicorn.Server) -> None:
        started = time.monotonic()
        next_refresh = 0.0
        async with httpx.AsyncClient(timeout=0.5, trust_env=False) as client:
            while True:
                now = time.monotonic()
                changed = False
                if self.interactive:
                    key = self.keys.read()
                    if key is not None:
                        self.handle_key(key, server)
                        changed = True
                if server.should_exit:
                    changed = changed or self.status.phase != "Stopping"
                    self.status = replace(self.status, phase="Stopping", detail=STOPPING_DETAIL)
                elif now >= next_refresh:
                    await self.probe(client, server)
                    if not server.started and now - started >= 10:
                        self.status = replace(self.status, phase="Unavailable", detail="Startup has not passed its health check; see logs")
                if now >= next_refresh or changed:
                    self.render()
                if now >= next_refresh:
                    next_refresh = now + (1.0 if self.ready else 0.25)
                await asyncio.sleep(0.05)


@contextmanager
def dashboard_console(log: DashboardLog) -> Iterator[None]:
    """Restore logging, cursor, input mode, and the normal screen on every exit."""
    names = ("", "uvicorn", "uvicorn.error", "uvicorn.access", "httpx")
    saved = [(logging.getLogger(name), list(logging.getLogger(name).handlers), logging.getLogger(name).propagate,
              logging.getLogger(name).level) for name in names]
    console_mode = None
    if os.name == "nt" and sys.stdout.isatty():
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.GetStdHandle(-11)
        mode = ctypes.c_ulong()
        if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
            console_mode = (kernel, handle, mode.value)
            kernel.SetConsoleMode(handle, mode.value | 4)
    try:
        for logger, _, _, _ in saved:
            logger.handlers = [log] if logger.name == "root" else []
            logger.propagate = logger.name not in ("root", "uvicorn.access")
        logging.getLogger("httpx").setLevel(logging.WARNING)
        sys.stdout.write("\x1b[?1049h\x1b[?25l")
        sys.stdout.flush()
        yield
    finally:
        sys.stdout.write("\x1b[0m\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
        if console_mode is not None:
            kernel, handle, previous = console_mode
            kernel.SetConsoleMode(handle, previous)
        for logger, handlers, propagate, level in saved:
            logger.handlers, logger.propagate, logger.level = handlers, propagate, level
        log.close()


def run_server(
    app: FastAPI, *, mode: str, host: str, port: int, stats: Mapping[str, int | float],
    summary: Callable[[TerminalStyle | None], list[str]], redact: Callable[[str], str],
    dashboard: bool | None = None,
) -> int:
    interactive = (terminal_style() is not None and sys.stdin.isatty()) if dashboard is None else dashboard
    log_path = Path(__file__).resolve().parent / "logs" / "proxy.log"
    log = DashboardLog(log_path, redact) if interactive else None
    ui = Dashboard(mode=mode, host=host, port=port, stats=stats, summary=summary, interactive=interactive, log=log)
    server = uvicorn.Server(uvicorn.Config(
        app, host=host, port=port, timeout_keep_alive=600, timeout_graceful_shutdown=SHUTDOWN_GRACE_S,
        log_config=None, log_level="info", access_log=False,
    ))
    saved_summary = os.environ.get("PROXY_SUPPRESS_STARTUP_SUMMARY")
    http_logger = logging.getLogger("httpx")
    saved_http_level = http_logger.level
    http_logger.setLevel(logging.WARNING)
    os.environ["PROXY_SUPPRESS_STARTUP_SUMMARY"] = "1"
    code = 0

    async def serve() -> None:
        monitor = asyncio.create_task(ui.monitor(server))
        try:
            await server.serve()
        finally:
            monitor.cancel()
            with suppress(asyncio.CancelledError):
                await monitor

    try:
        if interactive and log is not None:
            with dashboard_console(log), ui.keys.capture():
                ui.render()
                asyncio.run(serve())
        else:
            print("\n".join(summary(None)), flush=True)
            ui.render()
            asyncio.run(serve())
        if not server.started:
            code = 1
    except KeyboardInterrupt:
        pass
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    finally:
        http_logger.setLevel(saved_http_level)
        if saved_summary is None:
            os.environ.pop("PROXY_SUPPRESS_STARTUP_SUMMARY", None)
        else:
            os.environ["PROXY_SUPPRESS_STARTUP_SUMMARY"] = saved_summary
    phase = "Stopped" if code == 0 else "Failed"
    print(f"  Status       {phase}." + (f" Logs: {log_path}" if interactive else ""), flush=True)
    return code
