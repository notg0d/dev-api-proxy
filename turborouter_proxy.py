"""Native TurboRouter/New API relay with provider-specific routes and credentials."""

import os
import xingchi_proxy
from request_guard import TURBOROUTER_PREFIX, turborouter_upstream_path


def _upstream_base(raw: str) -> str:
    try:
        return xingchi_proxy._upstream_base(raw)
    except ValueError as exc:
        raise ValueError(str(exc).replace("XINGCHI_UPSTREAM", "TURBOROUTER_UPSTREAM")) from None


UPSTREAM = _upstream_base(os.environ.get("TURBOROUTER_UPSTREAM", "https://turborouter.us.ci"))


def register_routes(app, backend) -> None:
    """Install TurboRouter's Responses-compatible relay and native API routes."""
    xingchi_proxy.register_chat_conversion(
        app, backend, prefix=TURBOROUTER_PREFIX, upstream=UPSTREAM, provider="turborouter",
    )
    xingchi_proxy.register_routes(
        app, backend, provider="turborouter", upstream=lambda: UPSTREAM,
        prefix=TURBOROUTER_PREFIX, path_mapper=turborouter_upstream_path,
    )
