"""Native ExosAI relay with an isolated API-key fallback and route allowlist."""

import os

import xingchi_proxy
from request_guard import EXOSAI_PREFIX, exosai_upstream_path


def _upstream_base(raw: str) -> str:
    try:
        return xingchi_proxy._upstream_base(raw)
    except ValueError as exc:
        raise ValueError(str(exc).replace("XINGCHI_UPSTREAM", "EXOSAI_UPSTREAM")) from None


UPSTREAM = _upstream_base(os.environ.get("EXOSAI_UPSTREAM", "https://api.exosai.tech"))


def register_routes(app, backend) -> None:
    """Preserve ExosAI's native formats without automatically repeating requests."""
    xingchi_proxy.register_routes(
        app, backend, provider="exosai", upstream=lambda: UPSTREAM,
        prefix=EXOSAI_PREFIX, path_mapper=exosai_upstream_path, retry_requests=False,
    )
