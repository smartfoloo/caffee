"""Dump everything the network hands us, for portals that hide themselves.

Wi2 blackholes traffic before authentication: DNS fails and arbitrary IPs are
unroutable, so there is no redirect to observe and no portal to detect at the
HTTP layer. The portal URL instead arrives out-of-band, via DHCP option 114
(RFC 8910 captive-portal URI) or the gateway itself.
"""

from __future__ import annotations

import logging
import re
import subprocess

from caffee.wifi import backend as wifi

log = logging.getLogger(__name__)


def _cmd(args: list[str], timeout: int = 10) -> str:
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
        return result.stdout
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        log.debug("%s failed: %s", args, exc)
        return ""


def dhcp_packet(iface: str) -> str:
    """DHCP lease details.

    `getpacket` reports "not found" on some connection types (an iPhone
    hotspot, for one), so `getsummary` is concatenated as a fallback — it
    carries the same options under slightly different names.
    """
    packet = _cmd(["ipconfig", "getpacket", iface])
    if "failed" in packet or not packet.strip():
        packet = ""
    return packet + "\n" + _cmd(["ipconfig", "getsummary", iface])


def default_gateway() -> str | None:
    match = re.search(r"gateway:\s*(\S+)", _cmd(["route", "-n", "get", "default"]))
    return match.group(1) if match else None


def captive_portal_url(iface: str) -> str | None:
    """DHCP option 114 — the portal URL, handed over without any DNS.

    ipconfig renders it either as a named option or as a raw numeric one,
    depending on macOS version, so both forms are matched.
    """
    packet = dhcp_packet(iface)
    patterns = (
        r"captive_portal_url[^:]*:\s*(\S+)",
        r"option_114[^:]*:\s*(\S+)",
        r"\b114\b[^:]*:\s*(\S+)",
    )
    for pattern in patterns:
        match = re.search(pattern, packet, re.IGNORECASE)
        if match:
            return match.group(1).strip().strip('"')

    # Some servers deliver it as a hex blob.
    hexmatch = re.search(
        r"(?:captive_portal_url|option_114)[^:]*:\s*((?:[0-9a-f]{2}\s*)+)",
        packet,
        re.IGNORECASE,
    )
    if hexmatch:
        try:
            raw = bytes.fromhex(re.sub(r"\s+", "", hexmatch.group(1)))
            text = raw.decode("utf-8", "ignore").strip("\x00")
            if text.startswith("http"):
                return text
        except ValueError:
            pass
    return None


def routers(iface: str) -> list[str]:
    packet = dhcp_packet(iface)
    found: list[str] = []
    match = re.search(r"^\s*router[^:]*:\s*\{?([^}\n]+)\}?", packet, re.IGNORECASE | re.MULTILINE)
    if match:
        found = re.findall(r"\d+\.\d+\.\d+\.\d+", match.group(1))

    # DHCP options are unavailable on some links; the routing table is not.
    gateway = default_gateway()
    if gateway and re.fullmatch(r"[\d.]+", gateway) and gateway not in found:
        found.append(gateway)
    return found


def nameservers(iface: str) -> list[str]:
    packet = dhcp_packet(iface)
    match = re.search(
        r"domain_name_server[^:]*:\s*\{?([^}\n]+)\}?", packet, re.IGNORECASE
    )
    if not match:
        return []
    return re.findall(r"\d+\.\d+\.\d+\.\d+", match.group(1))


def report() -> dict:
    iface = wifi.interface()
    return {
        "interface": iface,
        "ssid": wifi.current_ssid(iface),
        "captive_portal_url": captive_portal_url(iface),
        "routers": routers(iface),
        "nameservers": nameservers(iface),
        "dhcp_packet": dhcp_packet(iface),
        "default_route": _cmd(["route", "-n", "get", "default"]),
        "resolv": _cmd(["scutil", "--dns"])[:4000],
    }
