"""The id of the open-source Opik installation this server belongs to.

The packaged server runs in a container, where the id file under HOME is lost with
the container (Docker) or cannot be written at all (a read-only file system in
Kubernetes). The Opik backend keeps its own anonymous id in its database and reports
under it, so this server reports under the same one.
"""

from __future__ import annotations

import logging

import httpx

from opik_mcp.config import Settings, opik_rest_base

logger = logging.getLogger("opik_mcp.analytics")

_TIMEOUT_S = 2.0


class OpikInstallation:
    """Looks the id up once and remembers it. Not thread-safe: one worker uses it."""

    def __init__(self, settings: Settings, http_client: httpx.Client) -> None:
        base = opik_rest_base(settings) if settings.opik_mcp_auth == "none" else None
        self._url = f"{base}/v1/internal/usage/installation-id" if base else None
        self._http = http_client
        self._id: str | None = None

    def id(self) -> str | None:
        """The id, or ``None`` when Opik gives none."""
        # A failure is not remembered: this server can start before its Opik does.
        if self._id is None and self._url is not None:
            try:
                response = self._http.get(self._url, timeout=_TIMEOUT_S)
                response.raise_for_status()
                installation_id = response.json()["installation_id"]
                # Exactly as Opik reports it, upper case included: another spelling
                # would count as another installation.
                if isinstance(installation_id, str) and installation_id:
                    self._id = installation_id
            except Exception:
                logger.debug("no installation id from Opik", exc_info=True)
        return self._id
