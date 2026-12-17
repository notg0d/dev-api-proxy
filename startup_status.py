"""Build a consistent, credential-safe startup summary for every launcher."""

from __future__ import annotations

import ipaddress
import math
import os
import re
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
        color = os.name != "nt" or bool(os.environ.get("FORCE_COLOR", "0") != "0"
                                          or os.environ.get("WT_SESSION") or os.environ.get("ANSICON")
                                          or os.environ.get("TERM", "").startswith("xterm"))
    unicode_supported = True
    try:
        "\u256d\u2500\u256e\u2502\u251c\u2524\u2570\u256f".encode(stream.encoding or "ascii")
    except (UnicodeEncodeError, LookupError):
        unicode_supported = False
    return TerminalStyle(width, color and "NO_COLOR" not in os.environ, unicode_supported)


def _cell_width(text: str) -> int:
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    return sum(0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in ("W", "F")
               else 1 for char in text)


def _traffic_plot(
    values: Sequence[float], durations: Sequence[float], *, width: int, height: int,
    age: float, unicode: bool,
) -> tuple[list[str], float, float, float]:
    """Draw completed measurements on a fixed 60-second axis; gaps stay blank."""
    spans = durations if durations else [1.0] * len(values)
    intervals = []
    end = -max(0.0, age)
    for value, duration in reversed(tuple(zip(values, spans))):
        intervals.append((end - duration, end, value))
        end -= duration
    intervals = [(max(left, -60.0), min(right, 0.0), value) for left, right, value in intervals
                 if right > -60.0 and left < 0.0]
    measured_peak = max((value for _, _, value in intervals), default=0.0)
    peak = max(1.0, math.ceil(measured_peak))
    cells = []
    for column in range(width):
        instant = -60.0 + (column + 0.5) * 60.0 / width
        value = next((value for left, right, value in intervals if left <= instant < right), None)
        cells.append(value)
    levels = " ▁▂▃▄▅▆▇█" if unicode else " .:-=+*#@"
    lines = []
    for row in range(height):
        line = ""
        for value in cells:
            filled = 0.0 if value is None else value / peak * height - (height - row - 1)
            level = max(0, min(8, round(filled * 8)))
            line += levels[level] if value is not None else " "
        label = f"{peak:>5g}" if row == 0 else "    0" if row == height - 1 else "     "
        lines.append(f"{label} {'│' if unicode else '|'} {line}")
    observed = sum(right - left for left, right, _ in intervals)
    mean = sum(value * (right - left) for left, right, value in intervals) / observed if observed else 0.0
    return lines, peak, mean, measured_peak


def _motion_ribbon(width: int, instant: float, unicode: bool) -> str:
    position = instant * 18 % (width + 12) - 6
    output = []
    for cell in range(width):
        distance = position - cell
        if 0 <= distance < 1:
            output.append("▏▎▍▌▋▊▉█"[min(7, int((1 - distance) * 8))] if unicode else ">")
        elif 1 <= distance < 3:
            output.append("▓" if unicode else "=")
        elif 3 <= distance < 6:
            output.append("▒" if unicode else "-")
        else:
            output.append("─" if unicode else "-")
    return "".join(output)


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
    model_lines: Sequence[str] = (), animations: bool = True, activity: Sequence[float] = (),
    transition: float = 1.0, motion_time: float = 0.0, previous_view: str = "dashboard",
    activity_durations: Sequence[float] = (), sample_age: float = 0.0,
) -> TerminalFrame:
    columns, rows = max(1, terminal.columns), max(1, rows)
    uptime = "Waiting" if status.uptime is None else f"{int(status.uptime) // 3600:02d}:{int(status.uptime) // 60 % 60:02d}:{int(status.uptime) % 60:02d}"
    if rows < 12 or columns < 24:
        compact = [f"dev-api-proxy | {status.phase}", f"Requests {status.requests}  Active {status.active}",
                   f"Errors {status.errors}", "D Home M Models S Sessions"]
        output = [part for line in compact for part in _wrap_line(line, columns)][:rows - 1]
        output.extend("" for _ in range(rows - len(output) - 1))
        output.append("Q Stop / Ctrl+C Stop"[:columns])
        return TerminalFrame(tuple(line + " " * (columns - _cell_width(line)) for line in output))
    inner = columns - 4
    reset, bold, muted, accent, selected = ("\x1b[0m", "\x1b[1m", "\x1b[2m", "\x1b[36m", "\x1b[7m") if terminal.color else ("", "", "", "", "")
    tl, tr, bl, br, h, v, ml, mr = ("╭", "╮", "╰", "╯", "─", "│", "├", "┤") if terminal.unicode else (
        "+", "+", "+", "+", "-", "|", "+", "+")

    def rule(left: str, right: str) -> str:
        return f"{muted}{left}{h * (columns - 2)}{right}{reset}"

    def row(text: str, ink: str = "") -> str:
        return f"{muted}{v}{reset} {ink}{text}{reset}{' ' * max(0, inner - _cell_width(text))} {muted}{v}{reset}"

    def wrap(text: str) -> list[str]:
        return _wrap_line("".join(char if char.isprintable() else " " for char in text), inner)

    title_mode = "All APIs" if mode == "combined" else "Responses"
    title = "<> dev-api-proxy"
    suffix = f"{title_mode} / v{version}"
    output = [rule(tl, tr)]
    if inner >= len(title) + len(suffix) + 6:
        gap = inner - len(title) - len(suffix)
        middle = " " * gap
        if gap >= 30:
            ribbon = _motion_ribbon(min(36, gap - 4), motion_time if animations else 0.0, terminal.unicode)
            middle = f"  {accent}{ribbon}{reset}" + " " * (gap - 2 - len(ribbon))
        output.append(row(bold + title + reset + middle + muted + suffix))
    else:
        output.extend(row(part, bold) for part in wrap(f"{title} | {title_mode}"))
    if rows >= 22:
        badge = "●" if terminal.unicode else "*"
        status_ink = "\x1b[31m" if terminal.color and status.phase == "Unavailable" else accent
        if inner >= len(base_url) + len(status.phase) + 5:
            status_text = f"{status_ink}{badge} {status.phase}{reset}  {base_url}"
            if _cell_width(status_text) + len(status.detail) + 3 <= inner:
                status_text += f"   {status.detail}"
            output.append(row(status_text))
    tabs = [("dashboard", "D Dashboard"), ("models", "M Models"), ("sessions", "S Sessions"),
            ("health", "H Health"), ("logs", "L Logs"), ("config", "C Config")]
    positions = {}
    nav_plain = ""
    nav_styled = ""
    for name, label in tabs:
        gap = 2 if nav_plain else 0
        positions[name] = (_cell_width(nav_styled) + gap, len(label))
        is_selected = view.split("_")[0] == name
        value = f"{selected}{bold}{label}{reset}" if is_selected and terminal.color else f"[{label}]" if is_selected else label
        if not terminal.color:
            positions[name] = (len(nav_plain) + gap, len(value))
        nav_plain += ("  " if nav_plain else "") + (f"[{label}]" if is_selected else label)
        nav_styled += ("  " if nav_styled else "") + value
    if _cell_width(nav_styled) <= inner:
        output.append(row(nav_styled))
        if rows >= 24:
            target, length = positions.get(view.split("_")[0], (0, 11))
            origin = positions.get(previous_view.split("_")[0], (target, length))[0]
            progress = max(0.0, min(1.0, transition)) if animations else 1.0
            start = min(inner - length, round(origin + (target - origin) * progress))
            output.append(row(" " * max(0, start) + ("━" if terminal.unicode else "=") * min(length, inner), accent))
    else:
        nav_row = ""
        for name, label in tabs:
            item = f"[{label}]" if view.split("_")[0] == name else label
            if _cell_width(nav_row) + len(item) + 2 > inner:
                output.append(row(nav_row, bold))
                nav_row = ""
            nav_row += ("  " if nav_row else "") + item
        output.extend(row(part, bold) for part in wrap(nav_row))
    output.append(rule(ml, mr))
    footer = (["1-7 Provider  R Refresh  / Search"] if view == "models" else [
        f"J/K Scroll  A Motion {'on' if animations else 'off'}"]) + ["Q Stop   Ctrl+C Stop"]
    footer_lines = [row(part) for line in footer for part in wrap(line)]
    capacity = max(1, rows - len(output) - len(footer_lines) - 2)
    content: list[tuple[str, str]] = []

    def add(text: str = "", ink: str = "") -> None:
        content.extend((part, ink) for part in wrap(text))

    pending = bool(status.active) or status.phase == "Starting" or any("loading" in line.lower() for line in model_lines)
    spinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏" if terminal.unicode else "|/-\\"
    indicator = spinner[int(motion_time * 12) % len(spinner)] if pending and animations else "·" if terminal.unicode else "."
    if view == "dashboard":
        if rows < 22:
            add(f"Status       {status.phase}", bold)
            if sessions:
                add(f"{sessions[0].provider}: {sessions[0].model or 'unresolved'}")
                add(sessions[0].cost_label)
                add(sessions[0].tps_label)
            add(f"Listen       {base_url}")
            add("APIs         Responses + Chat" if mode == "combined" else "API          Responses")
            add("Providers    Xingchi / OmniAi / FreeGG / ExosAI / OpenMinds / TurboRouter")
            add(f"Uptime       {uptime}")
            add(f"Requests     {status.requests:,}  Active       {status.active:,}")
            add(f"Retries      {status.retries:,}  HTTP errors {status.errors:,}")
        else:
            routes_text = "Routes /xingchi/v1, /omniai/v1, /freegg/v1, /exosai/v1, /openminds/v1, /turborouter/v1"
            overview = ["Overview", f"Requests     {status.requests:,}    Active       {status.active:,}    Uptime {uptime}",
                f"Retries   {status.retries:,}     HTTP errors  {status.errors:,}",
                "Primary API  Responses + Chat Completions" if mode == "combined" else "Primary API  Responses",
                routes_text]
            if columns >= 110 and rows >= 32:
                left_width = max(_cell_width(line) for line in overview) + 4
                routes = ["Routes / active requests"]
                for index, provider in enumerate(("primary", "xingchi", "omniai", "freegg", "exosai", "openminds", "turborouter")):
                    count = sum(session.provider == provider for session in sessions)
                    track = (_motion_ribbon(10, motion_time + index, terminal.unicode) if count and animations
                             else ("─" if terminal.unicode else "-") * 10)
                    routes.append(f"{provider:<8} {track} {count:>2}")
                for index, (left_text, right_text) in enumerate(zip(overview, routes)):
                    add(left_text + " " * (left_width - _cell_width(left_text)) + right_text, bold if index == 0 else "")
            else:
                for index, line in enumerate(overview):
                    add(line, bold if index == 0 else "")
            if _cell_width(routes_text) <= inner:
                add()
            latest = activity[-1] if activity else 0.0
            plot_height = 4 if capacity >= 20 else 2 if capacity >= 16 else 1
            plot, peak, mean, measured_peak = _traffic_plot(activity, activity_durations, width=max(1, inner - 8),
                height=plot_height, age=sample_age if animations else 0.0, unicode=terminal.unicode)
            add("Traffic / requests per second / 60s", bold)
            add(f"{latest:.1f} now   {mean:.1f} avg   {measured_peak:.1f} peak", accent)
            if capacity >= 15:
                content.extend((line, accent) for line in plot)
                add(f"{'-60s':>7} {' ' * max(0, inner - 18)}now / 0-{peak:g}", muted)
            else:
                content.extend((line, accent) for line in plot)
            add()
            add(f"{indicator} Active sessions / {len(sessions)}", bold)
            if not sessions:
                add("No active model requests; waiting for client traffic")
            for session in sessions[:4]:
                add(f"{session.provider:<10} {session.model or 'unresolved'}  {session.elapsed:.1f}s  {session.state}")
                add(f"  {session.cost_label}")
                add(f"  {session.tps_label}")
            if len(sessions) > 4:
                add(f"+{len(sessions) - 4} more / S opens all sessions", muted)
    elif view == "sessions":
        add(f"{indicator} Active sessions / {len(sessions)}", bold)
        if not sessions:
            add("No active model requests")
            add("Send a model request to this listener to see live details.")
        for session in sessions:
            add(f"{session.provider:<10} {session.model or 'unresolved'}  {session.elapsed:.1f}s  {session.state}", bold)
            add(f"  {session.cost_label}")
            add(f"  {session.tps_label}", accent)
            add(f"  {session.request_id}  {session.mode}  try {session.attempts}  retries {session.retries}  {format_bytes(session.bytes_received)}")
            add(f"  {session.route}")
            add()
    elif view == "models":
        add(f"{indicator} Provider models", bold)
        add("1-7 Provider  R Refresh  / Search", muted)
        for line in model_lines or ("No model catalogs have been loaded",):
            add(line.strip())
    elif view == "health":
        add("Listener health", bold)
        add(f"Status       {status.phase}")
        add(f"Health       {base_url}/_health")
        add("Identity     verified" if status.phase == "Ready" else "Identity     unverified")
        add(("APIs         Responses + Chat" if columns < 60 else "APIs         Responses + Chat Completions") if mode == "combined" else "API          Responses")
        add("Providers    Xingchi / OmniAi / FreeGG / ExosAI / OpenMinds / TurboRouter" if columns < 60 else "Routes /xingchi/v1, /omniai/v1, /freegg/v1, /exosai/v1, /openminds/v1, /turborouter/v1")
        add(f"Uptime       {uptime}")
        if rows >= 22:
            add("Checks the local listener; provider availability is not tested.", muted)
    elif view in ("logs", "log_detail"):
        add("Recent logs" if view == "logs" else "Log details", bold)
        add("L toggles details", muted)
        for line in logs or ("No log entries yet",):
            add(line)
    elif view == "config":
        for line in configuration[3:-1]:
            add(line.strip(), bold if line.startswith("  ") and not line.startswith("    ") else "")
    if status.phase != "Ready" and view != "health" and not (view == "dashboard" and rows < 22):
        content[0:0] = [(part, bold) for part in wrap(f"{status.phase} / {status.detail}")]
    start = min(max(0, scroll), max(0, len(content) - capacity))
    output.extend(row(part, ink) for part, ink in content[start:start + capacity])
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
