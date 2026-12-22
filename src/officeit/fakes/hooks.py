import logging
from collections.abc import Callable
from typing import Annotated, Any

import httpx
from fastapi import Body

log = logging.getLogger(__name__)

type JsonBody = Annotated[dict[str, Any], Body()]
type Hook = Callable[[str, dict[str, Any]], None]


def silent(_system: str, _body: dict[str, Any]) -> None:
    """Used where nobody listens."""


def http_hook(base_url: str, token: str) -> Hook:
    """Delivers webhooks the way the real services do: once, without looking at the answer."""

    def send(system: str, body: dict[str, Any]) -> None:
        try:
            httpx.post(f"{base_url}/hooks/{system}/{token}", json=body, timeout=5)
        except httpx.TransportError as error:
            log.warning("the %s webhook was not delivered: %s", system, error)

    return send
