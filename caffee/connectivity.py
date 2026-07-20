"""Is there internet, a captive portal, or nothing at all?

wicafe polled a single host and only looked at status codes, so a portal that
answers 200 with its own interstitial read as "online" and a slow neverssl read
as "offline". This checks several endpoints and matches on body content.
"""

from __future__ import annotations

import enum
import logging
import random
import re
from dataclasses import dataclass
from urllib.parse import urlparse

import requests

log = logging.getLogger(__name__)

TIMEOUT = 5


class Status(enum.Enum):
    ONLINE = "online"
    PORTAL = "portal"
    OFFLINE = "offline"


@dataclass(frozen=True)
class Endpoint:
    url: str
    expect_status: int
    expect_body: str | None  # substring; None means body must be empty

    def matches(self, response: requests.Response) -> bool:
        if response.status_code != self.expect_status:
            return False
        if self.expect_body is None:
            return not response.content.strip()
        return self.expect_body.lower() in response.text.lower()


ENDPOINTS = (
    Endpoint("http://captive.apple.com/hotspot-detect.html", 200, "success"),
    Endpoint("http://connectivitycheck.gstatic.com/generate_204", 204, None),
    Endpoint("http://neverssl.com/", 200, "neverssl"),
)

# Wi2 blocks DNS until you authenticate, so every hostname lookup fails and the
# network looks "offline" when a portal is in fact sitting right there. These
# need no resolver. Cloudflare is used because it reliably answers plain HTTP
# on a raw IP; 8.8.8.8 and 9.9.9.9 time out or reset even on a healthy network.
IP_ENDPOINTS = ("http://1.1.1.1/", "http://1.0.0.1/")

# Hints that a body is a portal page rather than a real upstream response.
PORTAL_HINTS = ("wi2", "login", "agree", "同意", "captive", "terms")

_DNS_MARKERS = ("nameresolutionerror", "failed to resolve", "nodename nor servname")


def _is_dns_failure(exc: Exception) -> bool:
    return any(marker in str(exc).lower() for marker in _DNS_MARKERS)


def _benign_hosts() -> set[str]:
    """Redirect targets that mean 'we reached the real upstream'.

    Not just the host we asked for: Cloudflare bounces 1.0.0.1 to
    https://1.1.1.1/, which would otherwise look like interception.
    """
    return {urlparse(url).hostname or "" for url in IP_ENDPOINTS}


def _looks_like_portal(response: requests.Response, requested_host: str) -> str | None:
    """Return a portal URL if this response smells like interception.

    A raw-IP request redirected somewhere unrelated is the giveaway: on a
    healthy network the probe IPs only ever redirect among themselves.
    """
    location = response.headers.get("Location")
    if location:
        target = urlparse(location).hostname or ""
        if target and target not in _benign_hosts() | {requested_host}:
            return location

    body = response.text[:4000].lower()
    if any(hint in body for hint in PORTAL_HINTS):
        return response.url or location
    return None


def _probe_gateway(timeout: int) -> Probe | None:
    """Ask the local gateway directly.

    On a captive network the gateway stays reachable before authentication and
    is usually what serves or redirects to the portal, while the wider internet
    is blackholed. Probing only public IPs misses the portal entirely.
    """
    from caffee import netinfo

    gateway = netinfo.default_gateway()
    if not gateway or not re.fullmatch(r"[\d.]+", gateway):
        return None

    for url in (f"http://{gateway}/", f"https://{gateway}/"):
        try:
            # verify=False: a gateway's cert is self-signed or issued for the
            # portal hostname, never for its bare IP. We only read the shape of
            # the response, and send nothing sensitive.
            import urllib3

            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            response = requests.get(
                url, allow_redirects=False, timeout=timeout, verify=False
            )
        except requests.RequestException as exc:
            log.debug("gateway probe %s failed: %s", url, exc)
            continue

        portal_url = _looks_like_portal(response, gateway)
        if portal_url:
            return Probe(
                Status.PORTAL,
                portal_url=portal_url,
                detail=f"gateway {gateway} serves a portal -> {portal_url}",
            )
        # The gateway answered HTTP at all — worth inspecting by hand.
        return Probe(
            Status.PORTAL,
            portal_url=url,
            detail=f"gateway {gateway} answered {response.status_code} on HTTP",
        )
    return None


def link_state() -> dict:
    """Enough detail to tell 'not associated yet' from 'associated but blocked'."""
    from caffee import netinfo
    from caffee.wifi import backend as wifi

    iface = wifi.interface()
    address = None
    try:
        import subprocess

        out = subprocess.run(
            ["ipconfig", "getifaddr", iface],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
        address = out or None
    except Exception:  # noqa: BLE001 - diagnostics must never raise
        pass

    return {
        "ssid": wifi.current_ssid(iface),
        "ip": address,
        "gateway": netinfo.default_gateway(),
    }


def _probe_by_ip(timeout: int) -> Probe:
    """Classify without DNS. Used when hostname lookups fail."""
    gateway_result = _probe_gateway(timeout)
    if gateway_result is not None:
        return gateway_result

    reached_upstream = False

    for url in IP_ENDPOINTS:
        host = urlparse(url).hostname or ""
        try:
            response = requests.get(url, allow_redirects=False, timeout=timeout)
        except requests.RequestException as exc:
            log.debug("ip probe %s failed: %s", url, exc)
            continue

        portal_url = _looks_like_portal(response, host)
        if portal_url:
            return Probe(
                Status.PORTAL,
                portal_url=portal_url,
                detail=f"DNS blocked; {url} intercepted -> {portal_url}",
            )
        reached_upstream = True

    if reached_upstream:
        # We can reach the open internet by IP but cannot resolve names. Not a
        # portal, but not usable either.
        return Probe(
            Status.OFFLINE,
            detail="reached upstream by IP but DNS is not resolving",
        )
    return Probe(Status.OFFLINE, detail="no DNS and no route to the open internet")


@dataclass
class Probe:
    status: Status
    portal_url: str | None = None
    detail: str = ""


def probe(endpoints=ENDPOINTS, timeout: int = TIMEOUT) -> Probe:
    """Classify the current network.

    Any endpoint answering as expected means ONLINE — one blocked or slow
    domain cannot make us think we are offline. A redirect, or a 200 whose
    body is not what we asked for, means a portal is intercepting. OFFLINE is
    only declared when at least two endpoints fail at the transport layer.
    """
    order = list(endpoints)
    random.shuffle(order)

    dns_failures = 0
    transport_failures = 0
    portal: Probe | None = None

    for endpoint in order:
        try:
            response = requests.get(
                endpoint.url, allow_redirects=False, timeout=timeout
            )
        except requests.RequestException as exc:
            transport_failures += 1
            if _is_dns_failure(exc):
                dns_failures += 1
            log.debug("%s unreachable: %s", endpoint.url, exc)
            if transport_failures >= 2:
                # Do not call this offline yet: a captive portal that blocks
                # DNS looks identical to a dead network from up here. But if
                # an earlier endpoint already revealed a portal, don't throw
                # that evidence away chasing IP probes.
                if portal is not None:
                    return portal
                return _probe_by_ip(timeout)
            continue

        if endpoint.matches(response):
            return Probe(Status.ONLINE)

        # Something answered, but not what we asked for.
        if portal is None:
            location = response.headers.get("Location")
            portal = Probe(
                Status.PORTAL,
                portal_url=location or response.url,
                detail=(
                    f"{endpoint.url} -> {response.status_code}"
                    + (f", Location: {location}" if location else ", unexpected body")
                ),
            )

    if portal is not None:
        return portal
    if dns_failures:
        return _probe_by_ip(timeout)
    return Probe(Status.OFFLINE, detail="all endpoints failed")
