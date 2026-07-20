"""Portal reconnaissance without touching system settings.

Replaces the mitmproxy-based capture, which cannot work here: macOS suppresses
the captive-portal popup while a system proxy is set, and an unauthenticated
captive network blocks the proxy's own outbound connections. Instead we talk to
the portal directly from this process — captive portals allowlist their own
domain, so this works while unauthenticated, needs no CA, and changes nothing
about the system.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urljoin, urlparse

import requests

from caffee.paths import CAPTURE_DIR, ensure_dirs

log = logging.getLogger(__name__)

TIMEOUT = 10
MAX_HOPS = 10
MAX_SCRIPTS = 20

# What we are hunting for in the portal's HTML and JS bundles.
LOGIN_METHOD_RE = re.compile(r"""login_method["'\s:=]+["']([A-Za-z0-9_-]+)["']""")
AUTH_ENDPOINT_RE = re.compile(r"""["'](/[A-Za-z0-9_/-]*(?:auth|login)[A-Za-z0-9_/-]*)["']""")
SCRIPT_SRC_RE = re.compile(r"""<script[^>]+src=["']([^"']+)["']""", re.IGNORECASE)
FORM_RE = re.compile(r"<form\b[^>]*>.*?</form>", re.IGNORECASE | re.DOTALL)


def _verify_for(url: str) -> bool:
    """Skip cert verification only for bare-IP URLs.

    Same rationale as connectivity._probe_gateway: a gateway/portal serving
    on its bare IP presents a self-signed or portal-hostname cert that will
    never validate for the IP itself, and we only read the response shape.
    A real hostname gets normal verification.
    """
    host = urlparse(url).hostname or ""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return True
    return False


@dataclass
class Hop:
    url: str
    status: int
    location: str | None
    content_type: str
    body: str


@dataclass
class Recon:
    started: str
    ssid: str | None
    hops: list[Hop] = field(default_factory=list)
    scripts: dict[str, str] = field(default_factory=dict)
    login_methods: list[str] = field(default_factory=list)
    auth_endpoints: list[str] = field(default_factory=list)
    forms: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "started": self.started,
            "ssid": self.ssid,
            "hops": [vars(h) for h in self.hops],
            "scripts": self.scripts,
            "findings": {
                "login_methods": self.login_methods,
                "auth_endpoints": self.auth_endpoints,
                "forms": self.forms,
            },
        }


# Portal bundles ship the login logic concatenated *after* a full copy of
# jQuery, so a small cap silently hides the only part that matters. Veloce's
# login-min.js is 105KB and its login_method sits past the 100KB mark.
SCRIPT_LIMIT = 2_000_000
BODY_LIMIT = 200_000


def _truncate(text: str, limit: int = BODY_LIMIT) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n...[{len(text)} bytes]"


def follow(start_url: str, session: requests.Session | None = None) -> list[Hop]:
    """Walk the redirect chain by hand so every intermediate body is kept."""
    session = session or requests.Session()
    hops: list[Hop] = []
    url = start_url

    for _ in range(MAX_HOPS):
        verify = _verify_for(url)
        if not verify:
            import urllib3

            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        try:
            response = session.get(
                url, allow_redirects=False, timeout=TIMEOUT, verify=verify
            )
        except requests.RequestException as exc:
            log.warning("hop to %s failed: %s", url, exc)
            break

        location = response.headers.get("Location")
        hops.append(
            Hop(
                url=url,
                status=response.status_code,
                location=location,
                content_type=response.headers.get("Content-Type", ""),
                body=_truncate(response.text),
            )
        )

        if not location:
            # Some portals redirect via <meta refresh> or JS instead of 3xx.
            meta = re.search(
                r"""<meta[^>]+http-equiv=["']refresh["'][^>]+url=([^"'>\s]+)""",
                response.text,
                re.IGNORECASE,
            )
            if not meta:
                break
            location = meta.group(1)

        url = urljoin(url, location)

    return hops


def fetch_scripts(base_url: str, html: str, session: requests.Session) -> dict[str, str]:
    """Download the portal's JS bundles — that is where login_method lives."""
    scripts: dict[str, str] = {}
    for src in SCRIPT_SRC_RE.findall(html)[:MAX_SCRIPTS]:
        url = urljoin(base_url, src)
        if urlparse(url).scheme not in ("http", "https"):
            continue
        verify = _verify_for(url)
        if not verify:
            import urllib3

            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        try:
            response = session.get(url, timeout=TIMEOUT, verify=verify)
        except requests.RequestException as exc:
            log.debug("script %s failed: %s", url, exc)
            continue
        scripts[url] = _truncate(response.text, SCRIPT_LIMIT)
    return scripts


def analyse(start_url: str, ssid: str | None = None) -> Recon:
    """Follow the portal, pull its scripts, and extract login candidates."""
    session = requests.Session()
    result = Recon(started=datetime.now().isoformat(timespec="seconds"), ssid=ssid)
    result.hops = follow(start_url, session)

    if not result.hops:
        return result

    final = result.hops[-1]
    result.scripts = fetch_scripts(final.url, final.body, session)

    haystacks = [h.body for h in result.hops] + list(result.scripts.values())
    methods: list[str] = []
    endpoints: list[str] = []
    for text in haystacks:
        methods += LOGIN_METHOD_RE.findall(text)
        endpoints += AUTH_ENDPOINT_RE.findall(text)

    result.login_methods = sorted(set(methods))
    result.auth_endpoints = sorted(set(endpoints))
    result.forms = [_truncate(f, 2000) for h in result.hops for f in FORM_RE.findall(h.body)]
    return result


def save(result: Recon, ssid: str | None) -> "Path":  # noqa: F821
    from pathlib import Path  # local: keeps module import cheap

    ensure_dirs()
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", ssid or "nossid").strip("_") or "nossid"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path: Path = CAPTURE_DIR / f"recon-{safe}-{stamp}.json"
    path.write_text(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return path
