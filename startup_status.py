"""Build a consistent, credential-safe startup summary for every launcher."""

from __future__ import annotations

import ipaddress
import os
import shutil
import sys
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from request_telemetry import SessionSnapshot


@dataclass(frozen=True, slots=True)
class TerminalStyle:
    """Terminal capabilities, independent of the startup configuration."""

    columns: int
    color: bool = False
    unicode: bool = True


@dataclass(frozen=True, slots=True)
class DashboardStatus:
    phase: str = "Starting"
    detail: str = "Waiting for the local listener health check"
    uptime: float | None = None
    requests: int = 0
    active: int = 0
    retries: int = 0
    errors: int = 0
    pulse: str = "."


@dataclass(frozen=True, slots=True)
class TerminalFrame:
    lines: tuple[str, ...]
    scroll: int = 0


def terminal_style(width: int | None = None, color: bool | None = None) -> TerminalStyle | None:
    """Use the console layout only on terminals, including launcher-owned pipes."""
    stream = sys.stdout
    if stream is None or os.environ.get("TERM") == "dumb":
        return None
    if width is None:
        if not stream.isatty():
            return None
        width = shutil.get_terminal_size().columns
    if width <= 0:
        return None
    if color is None:
        color = os.name != "nt" or bool(os.environ.get("WT_SESSION") or os.environ.get("ANSICON")
                                          or os.environ.get("TERM", "").startswith("xterm"))
    unicode_supported = True
    try:
        "\u256d\u2500\u256e\u2502\u251c\u2524\u2570\u256f".encode(stream.encoding or "ascii")
    except (UnicodeEncodeError, LookupError):
        unicode_supported = False
    return TerminalStyle(width, color and "NO_COLOR" not in os.environ, unicode_supported)


def _cell_width(text: str) -> int:
    return sum(0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in ("W", "F")
               else 1 for char in text)


def _wrap_line(text: str, columns: int) -> list[str]:
    """Wrap without clipping URLs, paths, combining marks, or wide characters."""
    lines = []
    while _cell_width(text) > columns:
        used = 0
        end = 0
        for index, char in enumerate(text):
            used += _cell_width(char)
            if used > columns:
                break
            end = index + 1
        if not end:
            end = 1
        space = text.rfind(" ", 0, end + 1)
        cut = space if space > 0 and text[:space].strip() else end
        lines.append(text[:cut].rstrip())
        text = "  " + text[cut:].lstrip() if columns > 4 else text[cut:].lstrip()
    return [*lines, text]


def _render_terminal(
    lines: list[str], style: TerminalStyle, *, max_rows: int | None = None,
    scroll: int = 0, footer: Sequence[str] = (),
) -> TerminalFrame:
    """Frame the shared summary; leave normal terminal scrolling and input alone."""
    columns = max(4, style.columns - 2)
    framed = columns >= 24
    inner = columns - 4 if framed else columns
    top_left, top_right, bottom_left, bottom_right, horizontal, vertical, left, right = (
        ("\u256d", "\u256e", "\u2570", "\u256f", "\u2500", "\u2502", "\u251c", "\u2524")
        if style.unicode else ("+", "+", "+", "+", "-", "|", "+", "+")
    )
    reset = "\x1b[0m" if style.color else ""
    border = "\x1b[2m" if style.color else ""
    heading = "\x1b[1;36m" if style.color else ""
    output = [""]
    start = 0

    def rule(start: str, end: str) -> str:
        return f"  {border}{start}{horizontal * (columns - 2)}{end}{reset}"

    def row(text: str, emphasis: bool = False) -> None:
        text = "".join(char if char.isprintable() else " " for char in text)
        for wrapped in _wrap_line(text, inner):
            ink = heading if emphasis else ""
            value = f"{ink}{wrapped}{reset}" if ink else wrapped
            if framed:
                padding = " " * (inner - _cell_width(wrapped))
                output.append(f"  {border}{vertical}{reset} {value}{padding} {border}{vertical}{reset}")
            else:
                output.append(value)

    if framed:
        output.append(rule(top_left, top_right))
    row(lines[1].strip(), emphasis=True)
    if framed:
        output.append(rule(left, right))
    body_start = len(output)
    for line in lines[3:-1]:
        is_heading = line.startswith("  ") and not line.startswith("   ")
        row(line[4:] if line.startswith("    ") else line.strip(), emphasis=is_heading)
    footer_start = len(output)
    for line in footer:
        row(line)
    footer_rows = output[footer_start:]
    del output[footer_start:]
    if max_rows is not None:
        capacity = max(1, max_rows - body_start - len(footer_rows) - (2 if framed else 1))
        content = output[body_start:]
        start = min(max(0, scroll), max(0, len(content) - capacity))
        output[body_start:] = content[start:start + capacity]
    output.extend(footer_rows)
    if framed:
        output.append(rule(bottom_left, bottom_right))
    output.append("")
    return TerminalFrame(tuple(output), start)


def build_dashboard(
    *, mode: str, version: str, base_url: str, status: DashboardStatus, terminal: TerminalStyle,
    rows: int, view: str = "dashboard", logs: Sequence[str] = (),
    configuration: Sequence[str] = (), scroll: int = 0, sessions: Sequence[SessionSnapshot] = (),
    model_lines: Sequence[str] = (), animations: bool = True, activity: Sequence[int] = (),
    transition: float = 1.0,
) -> TerminalFrame:
    """Render a full terminal viewport with a stable banner and bounded content."""
    uptime = "Waiting" if status.uptime is None else f"{int(status.uptime) // 3600:02d}:{int(status.uptime) // 60 % 60:02d}:{int(status.uptime) % 60:02d}"
    pulse = status.pulse if animations else "."
    banner = [
        r"  ____  _______     __     _    ____ ___ ",
        r" |  _ \| ____\ \   / /    / \  |  _ \_ _|",
        r" | | | |  _|  \ \ / /    / _ \ | |_) | | ",
        r" | |_| | |___  \ V /    / ___ \|  __/| | ",
        r" |____/|_____|  \_/    /_/   \_\_|  |___|",
    ]
    body = [f"    {pulse} Status       {status.phase}", f"    {status.detail}"]
    if view == "health" and rows < 22:
        body = [
            f"    Status       {status.phase}", f"    Health       {base_url}/_health",
            "    Identity     verified" if status.phase == "Ready" else "    Identity     unverified",
            "    APIs         Responses + Chat" if mode == "combined" else "    API          Responses",
            "    Providers    Xingchi/FreeGG/ExosAI", f"    Uptime       {uptime}",
        ]
    elif view == "health":
        body.extend([
            "", "  Listener health", f"    Health       {base_url}/_health",
            f"    Identity     {'dev-api-proxy (verified)' if status.phase == 'Ready' else 'Not currently verified'}",
            f"    API          {'Responses + Chat Completions' if mode == 'combined' else 'Responses'}",
            "    Provider APIs /xingchi/v1, /freegg/v1, /exosai/v1",
            f"    Uptime       {uptime}", "",
            "    Checks the local listener; provider availability is not tested.",
        ])
    elif view in ("logs", "log_detail"):
        body.extend(["", "  Recent logs" if view == "logs" else "  Log details", "    L toggles details"])
        body.extend((f"    {line}" for line in logs) if logs else ("    No log entries yet",))
    elif view == "models":
        body.extend(["", "  Provider models", "    1-5 Provider  R Refresh  / Search"])
        body.extend(model_lines or ["    No model catalogs have been loaded"])
    elif view == "sessions":
        if rows < 22:
            body = [f"    Status       {status.phase}"]
        body.extend(["", "  Active sessions"])
        if not sessions:
            body.append("    No active model requests")
        else:
            for session in sessions:
                body.append(f"    {session.provider:<10} {session.model or 'unresolved'}  {session.elapsed:>6.1f}s  {session.state}")
                body.append(f"      {session.cost_label}")
                body.append(f"      {session.request_id}  {session.mode}  try {session.attempts}  retries {session.retries}  {format_bytes(session.bytes_received)}")
                body.append(f"      {session.route}")
    elif view == "config":
        body.extend(["", *configuration[3:-1]])
    elif rows < 22:
        body = [f"    Status       {status.phase}",
            f"    Listen       {base_url}",
            "    APIs         Responses + Chat" if mode == "combined" else "    API          Responses",
            "    Providers    Xingchi/FreeGG/ExosAI",
            f"    Uptime       {uptime}",
            f"    Requests     {status.requests:,}  Active {status.active:,}",
            f"    Retries      {status.retries:,}  HTTP errors {status.errors:,}",
        ]
    else:
        body.extend([
            f"    Listen       {base_url}",
            f"    Primary API  {'Responses + Chat Completions' if mode == 'combined' else 'Responses'}",
            "    Provider APIs /xingchi/v1, /freegg/v1, /exosai/v1",
            "", "  Live traffic",
            f"    Uptime       {uptime}", f"    Requests     {status.requests:,}",
            f"    Active       {status.active:,}", f"    Retries      {status.retries:,}",
            f"    HTTP errors  {status.errors:,}", "",
            "    Traffic excludes health and stats checks.",
        ])
    if view == "dashboard" and rows >= 22:
        levels = " .:-=+*#%@"
        peak = max(1, max(activity, default=1))
        sparkline = "".join(levels[round(value / peak * (len(levels) - 1))] for value in activity)
        body[2:] = [
            f"    Listen       {base_url}",
            "    Primary API  Responses + Chat Completions" if mode == "combined" else "    Primary API  Responses",
            "    Provider APIs /xingchi/v1, /freegg/v1, /exosai/v1", "", "  Live traffic",
            f"    Uptime       {uptime}",
            f"    Requests     {status.requests:,}    Active       {status.active:,}",
            f"    Retries      {status.retries:,}    HTTP errors  {status.errors:,}",
            f"    Activity     [{sparkline}]  requests / second", "", "  Active sessions",
        ]
        if sessions:
            for session in sessions[:4]:
                body.append(f"    {session.provider:<10} {session.model or 'unresolved'}  {session.elapsed:.1f}s  {session.state}")
                body.append(f"      {session.cost_label}")
            if len(sessions) > 4:
                body.append(f"    +{len(sessions) - 4} more; S opens every active session")
        else:
            body.append("    No active model requests; waiting for client traffic")
    elif view == "dashboard" and sessions:
        body[1:1] = [f"    {sessions[0].provider}: {sessions[0].model or 'unresolved'}",
                     f"    {sessions[0].cost_label}"]
    columns, rows = max(1, terminal.columns), max(1, rows)
    if rows < 12 or columns < 24:
        compact = [f"dev-api-proxy | {status.phase} {pulse}", f"Requests {status.requests}  Active {status.active}",
                   f"Errors {status.errors}", "D Home M Models S Sessions"]
        wrapped = [part for line in compact for part in _wrap_line(line, columns)]
        output = wrapped[:rows - 1]
        output.extend("" for _ in range(rows - len(output) - 1))
        output.append("Q Stop / Ctrl+C Stop"[:columns])
        return TerminalFrame(tuple(line + " " * (columns - _cell_width(line)) for line in output))
    inner = columns - 4
    reset, accent, muted = ("\x1b[0m", "\x1b[1m", "\x1b[2m") if terminal.color else ("", "", "")
    tl, tr, bl, br, h, v, ml, mr = ("╭", "╮", "╰", "╯", "─", "│", "├", "┤") if terminal.unicode else (
        "+", "+", "+", "+", "-", "|", "+", "+")

    def rule(left: str, right: str) -> str:
        return f"{muted}{left}{h * (columns - 2)}{right}{reset}"

    def row(text: str, ink: str = "") -> str:
        return f"{muted}{v}{reset} {ink}{text}{reset}{' ' * max(0, inner - _cell_width(text))} {muted}{v}{reset}"

    def wrap(text: str) -> list[str]:
        return _wrap_line("".join(char if char.isprintable() else " " for char in text), inner)

    title_mode = "All APIs" if mode == "combined" else mode
    title = f"dev-api-proxy | {title_mode} | v{version}"
    nav = "D Dashboard  M Models  S Sessions  H Health  L Logs  C Config"
    if columns < 65:
        nav = "D Dashboard M Models S Sessions\nH Health L Logs C Config"
    output = [rule(tl, tr), *(row(part, accent) for part in wrap(title))]
    if view == "dashboard" and rows >= 30 and columns >= 66:
        reveal = round(max(0.0, min(1.0, transition)) * inner)
        for line in banner:
            visible = line[:reveal]
            center = max(0, (inner - len(line)) // 2)
            output.append(row(" " * center + visible, accent))
        output.append(row("LOCAL GATEWAY / LIVE OPERATIONS", muted))
    elif view == "dashboard" and rows >= 12:
        output.append(row("DEV API PROXY", accent))
    output.extend(row(part, accent if view.split("_")[0] in part.lower() else "")
                  for line in nav.splitlines() for part in wrap(line))
    output.append(rule(ml, mr))
    footer = (["1-5 Provider  R Refresh  / Search"] if view == "models" else
              ["J/K Scroll  A Motion" if columns < 65 else
               f"J/K Scroll  A Motion {'on' if animations else 'off'}  |  {view.replace('_', ' ').title()}" ]) + [
              "Q Stop   Ctrl+C Stop"]
    footer_lines = [row(part, muted) for line in footer for part in wrap(line)]
    content = [(part, line.startswith("  ") and not line.startswith("    "))
               for line in body for part in wrap(line[4:] if line.startswith("    ") else line.strip())]
    capacity = max(1, rows - len(output) - len(footer_lines) - 2)
    start = min(max(0, scroll), max(0, len(content) - capacity))
    output.extend(row(part, accent if heading else "") for part, heading in content[start:start + capacity])
    output.extend(row("") for _ in range(max(0, rows - len(output) - len(footer_lines) - 2)))
    output.extend([rule(ml, mr), *footer_lines, rule(bl, br)])
    return TerminalFrame(tuple(output[:rows]), start)


def format_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:g} {unit}"
        value /= 1024
    return f"{size} B"


def display_url(raw: str) -> str:
    """Exclude credentials, queries, fragments, and terminal control characters."""
    try:
        parts = urlsplit(raw)
        host = parts.hostname
        if parts.scheme not in ("http", "https") or not host:
            return "[invalid upstream URL]"
        host = f"[{host}]" if ":" in host else host
        netloc = f"{host}:{parts.port}" if parts.port is not None else host
        safe = urlunsplit((parts.scheme, netloc, parts.path.rstrip("/"), "", ""))
        return "".join(char for char in safe if char.isprintable())
    except ValueError:
        return "[invalid upstream URL]"


def build_summary(
    *, mode: str, host: str, port: int, providers: Sequence[tuple[str, str, str, bool]], session_filter: str,
    auth_enabled: bool, max_body_bytes: int, max_sse_frame_bytes: int,
    connect_timeout_s: float, read_timeout_s: float, log_path: str | None = None,
    control: str = "Ctrl+C",
    version: str | None = None,
    terminal: TerminalStyle | None = None,
    framed: bool = True,
) -> list[str]:
    """Return lines containing only public configuration and credential presence."""
    host = host.strip().strip("[]") or "127.0.0.1"
    try:
        loopback = host.lower() == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host.lower() == "localhost"
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "*") else "::1" if host == "::" else host
    url_host = f"[{host}]" if ":" in host else host
    probe_url_host = f"[{probe_host}]" if ":" in probe_host else probe_host
    probe_base = f"http://{probe_url_host}:{port}"
    bind_note = "loopback only" if loopback else "firewall required"
    apis = "Responses + Chat Completions" if mode == "combined" else "Responses"
    provider_row = "    {:<12} {:<12} {:<17} {}"
    session_status, *session_details = session_filter.split("; ")
    detail_indent = "      " if terminal is not None and terminal.columns < 88 else "                 "
    lines = [
        "",
        f"  dev-api-proxy | {mode}",
        "  " + "-" * 72,
        *([f"    Version      {version}"] if version else []),
        f"    Listen       http://{url_host}:{port} ({bind_note})",
        f"    Primary API  {apis}",
        "    Transport    HTTP + SSE (no WebSockets)",
        "",
        "  Provider routes",
        *([provider_row.format("Provider", "Local path", "Key source", "Upstream")]
          if terminal is None or terminal.columns >= 88 else []),
    ]
    for name, upstream, route, fallback_present in providers:
        key_source = "client/fallback" if fallback_present else "client"
        if terminal is not None and terminal.columns < 88:
            lines.extend([f"    {name}  {route}  [{key_source}]", f"      {display_url(upstream)}"])
        else:
            lines.append(provider_row.format(name, route, key_source, display_url(upstream)))
    lines.extend([
        "",
        "  Runtime settings",
        f"    Local auth   {'enabled (X-Proxy-Token required)' if auth_enabled else 'disabled'}",
        f"    Limits       upload {format_bytes(max_body_bytes)}; SSE frame {format_bytes(max_sse_frame_bytes)}",
        f"    Timeouts     connect {connect_timeout_s:g}s; read {read_timeout_s:g}s",
        f"    Xingchi      {session_status}",
        *(f"{detail_indent}{detail}" for detail in session_details),
        "",
        "  Diagnostics",
        f"    Health       {probe_base}/_health",
        f"    Stats        {probe_base}/_stats",
    ])
    if log_path:
        lines.append(f"    Log          {log_path}")
    lines.extend([f"    Control      {control}", ""])
    return list(_render_terminal(lines, terminal).lines) if terminal is not None and framed else lines
