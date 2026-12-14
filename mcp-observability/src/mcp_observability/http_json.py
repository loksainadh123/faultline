"""GET a JSON document from a backend (Prometheus, Loki, Tempo), with errors the model can read."""

from collections.abc import Mapping
from typing import Any

import httpx

from mcp_observability.toolkit import ToolCallError


class Backend:
    """One HTTP backend. Opens a client per request: tools are called a few dozen times
    per incident, so pooling would save little and leave connections to close."""

    def __init__(
        self,
        name: str,
        base_url: str,
        timeout_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.name = name
        self._base_url = base_url
        self._timeout_s = timeout_s
        self._transport = transport

    async def get_json(
        self, path: str, params: Mapping[str, str] | None = None, *, missing_ok: bool = False
    ) -> Any:
        """The decoded body; None for a 404 when `missing_ok`. Anything else is a ToolCallError."""
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=self._timeout_s, transport=self._transport
            ) as http:
                response = await http.get(path, params=params)
        except httpx.TimeoutException:
            raise ToolCallError(f"{self.name} did not answer within {self._timeout_s:g}s") from None
        except httpx.HTTPError as exc:
            raise ToolCallError(f"{self.name} is unreachable ({type(exc).__name__})") from None
        if response.status_code == 404 and missing_ok:
            return None
        body = _json_or_none(response)
        if response.status_code != 200 or body is None:
            detail = body.get("error") if isinstance(body, dict) else None
            raise ToolCallError(
                f"{self.name} rejected the request (HTTP {response.status_code}): "
                f"{detail or response.text[:200]}"
            )
        return body


def _json_or_none(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None
