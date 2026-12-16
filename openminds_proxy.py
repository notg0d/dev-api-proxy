"""Native OpenMinds relay with provider-specific routes and credentials.

OpenMinds (https://openminds.one) only serves its Codex, Claude Code, and
Gemini CLI surfaces: Responses and Anthropic Messages are streaming-only,
Chat Completions and the auxiliary OpenAI endpoints are rejected upstream.
The proxy still accepts Chat locally and converts it to a streaming
Responses request, mirroring the FreeGG conversion path.
"""

import os

import xingchi_proxy
from request_guard import OPENMINDS_PREFIX, openminds_upstream_path


def _upstream_base(raw: str) -> str:
    try:
        return xingchi_proxy._upstream_base(raw)
    except ValueError as exc:
        raise ValueError(str(exc).replace("XINGCHI_UPSTREAM", "OPENMINDS_UPSTREAM")) from None


UPSTREAM = _upstream_base(os.environ.get("OPENMINDS_UPSTREAM", "https://openminds.one"))


def register_routes(app, backend) -> None:
    """Install OpenMinds' converted Chat route and its native relay."""
    xingchi_proxy.register_chat_conversion(
        app, backend, prefix=OPENMINDS_PREFIX, upstream=UPSTREAM, provider="openminds",
    )
    xingchi_proxy.register_routes(
        app, backend, provider="openminds", upstream=lambda: UPSTREAM,
        prefix=OPENMINDS_PREFIX, path_mapper=openminds_upstream_path,
    )
