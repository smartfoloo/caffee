"""Handler protocol and registry.

Login flows are registered, not branched on. Adding a venue means adding a
module under caffee/handlers/ — no edits to the dispatcher.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Protocol, runtime_checkable

import requests

from caffee.errors import PortalChanged

log = logging.getLogger(__name__)


@dataclass
class PortalContext:
    """Everything a handler needs to decide whether it applies, and to log in."""

    session: requests.Session
    portal_url: str
    html: str = ""
    scripts: dict[str, str] = field(default_factory=dict)
    ssid: str | None = None

    @property
    def haystack(self) -> str:
        """Portal HTML plus every script body, for cheap substring matching."""
        return self.html + "\n" + "\n".join(self.scripts.values())


@runtime_checkable
class Handler(Protocol):
    name: str
    priority: int

    def matches(self, ctx: PortalContext) -> bool: ...

    def login(self, ctx: PortalContext) -> None:
        """Authenticate, or raise NetworkBlip / PortalChanged / LoginRejected."""


_REGISTRY: list[Handler] = []


def register(handler_cls: Callable[[], Handler]) -> Callable[[], Handler]:
    """Class decorator: add a handler to the registry."""
    _REGISTRY.append(handler_cls())
    return handler_cls


def registry() -> list[Handler]:
    """Registered handlers, lowest priority number first."""
    return sorted(_REGISTRY, key=lambda h: h.priority)


def candidates(ctx: PortalContext) -> list[Handler]:
    return [h for h in registry() if h.matches(ctx)]


def check_wi2_result(response: requests.Response, who: str) -> None:
    """Validate a Wi2 XHR reply.

    Wi2 answers a *failed* login with HTTP 200 and {"result": false,
    "message": ...}. wicafe only checks the status code, so it reports success
    on failure. Success is result === 1 or "true", exactly as the portal's own
    JS tests it.
    """
    if response.status_code != 200:
        raise PortalChanged(
            f"{who}: expected HTTP 200, got {response.status_code}", response=response
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise PortalChanged(
            f"{who}: response was not JSON ({response.text[:200]!r})", response=response
        ) from exc

    result = payload.get("result")
    if result in (1, "1", True, "true"):
        return

    message = payload.get("message") or payload.get("error") or "no message"
    raise PortalChanged(f"{who}: portal rejected the login ({message})", response=response)
