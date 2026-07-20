"""Configuration, with defaults that work unconfigured."""

from __future__ import annotations

import logging
import tomllib
from dataclasses import dataclass, field

from caffee.paths import CONFIG_FILE

log = logging.getLogger(__name__)

DEFAULT_SSIDS = [
    "Wi2premium",
    "Wi2premium_club",
    "Wi2_free_at_STARBUCKS",
    "Wi2_free_at_DOUTOR",
    "Wi2",
    "wifi_square",
]


@dataclass
class Config:
    poll_interval_online: int = 30
    poll_interval_portal: int = 3
    interface: str = "auto"
    known_ssids: list[str] = field(default_factory=lambda: list(DEFAULT_SSIDS))
    rejoin_after_failures: int = 3
    browser_fallback: bool = True
    login_email: str = "a@example.com"
    notify_on_reconnect: bool = True


def load(path=None) -> Config:
    path = path or CONFIG_FILE
    if not path.exists():
        return Config()

    try:
        data = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        log.error("could not read %s (%s); using defaults", path, exc)
        return Config()

    wifi = data.get("wifi", {})
    login = data.get("login", {})
    notify = data.get("notify", {})

    return Config(
        poll_interval_online=data.get("poll_interval_online", 30),
        poll_interval_portal=data.get("poll_interval_portal", 3),
        interface=wifi.get("interface", "auto"),
        known_ssids=wifi.get("known_ssids", list(DEFAULT_SSIDS)),
        rejoin_after_failures=wifi.get("rejoin_after_failures", 3),
        browser_fallback=login.get("browser_fallback", True),
        login_email=login.get("email", "a@example.com"),
        notify_on_reconnect=notify.get("on_reconnect", True),
    )
