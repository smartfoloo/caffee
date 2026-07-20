"""macOS wifi control via networksetup / ipconfig / system_profiler.

Deliberately avoids the `airport` binary: Apple removed it in macOS 14, so
anything depending on it is already broken on current systems.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
from dataclasses import dataclass
from functools import lru_cache

from caffee.errors import WifiError

log = logging.getLogger(__name__)

TIMEOUT = 15


@dataclass(frozen=True)
class Network:
    ssid: str
    rssi: int | None  # dBm; None when unparseable
    security: str | None

    @property
    def is_open(self) -> bool:
        return self.security is not None and "none" in self.security.lower()


def _run(args: list[str], *, timeout: int = TIMEOUT) -> str:
    """Run a command, returning stdout. Raises WifiError on failure."""
    try:
        proc = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise WifiError(f"{args[0]} timed out after {timeout}s") from exc
    except FileNotFoundError as exc:
        raise WifiError(f"{args[0]} not found") from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise WifiError(f"{' '.join(args)} failed ({proc.returncode}): {detail}")
    return proc.stdout


@lru_cache(maxsize=1)
def interface() -> str:
    """The Wi-Fi device name. Not hardcoded to en0 — it isn't always en0."""
    out = _run(["networksetup", "-listallhardwareports"])
    # Blocks look like:
    #   Hardware Port: Wi-Fi
    #   Device: en0
    match = re.search(r"^Hardware Port: Wi-Fi\nDevice: (\S+)", out, re.MULTILINE)
    if not match:
        raise WifiError("no Wi-Fi hardware port found")
    return match.group(1)


def current_ssid(iface: str | None = None) -> str | None:
    """SSID we're associated with, or None if not associated."""
    iface = iface or interface()
    try:
        out = _run(["ipconfig", "getsummary", iface], timeout=10)
    except WifiError as exc:
        log.debug("getsummary failed: %s", exc)
        return None

    match = re.search(r"^\s*SSID\s*:\s*(.+)$", out, re.MULTILINE)
    return match.group(1).strip() if match else None


def scan(iface: str | None = None) -> list[Network]:
    """Visible networks, strongest first.

    Uses system_profiler rather than a CoreWLAN scan: it reports what the OS
    already knows without requiring Location Services permission, which a
    background LaunchAgent will not reliably have.
    """
    try:
        out = _run(["system_profiler", "SPAirPortDataType", "-json"], timeout=30)
        data = json.loads(out)
    except (WifiError, json.JSONDecodeError) as exc:
        log.warning("scan failed: %s", exc)
        return []

    iface = iface or interface()
    networks: list[Network] = []

    for adapter in data.get("SPAirPortDataType", []):
        for entry in adapter.get("spairport_airport_interfaces", []):
            if entry.get("_name") != iface:
                continue
            candidates = list(entry.get("spairport_other_local_wireless_networks", []))
            candidates += list(
                entry.get("spairport_airport_other_local_wireless_networks", [])
            )
            current = entry.get("spairport_current_network_information")
            if current:
                candidates.append(current)

            for net in candidates:
                ssid = net.get("_name")
                if not ssid:
                    continue
                networks.append(
                    Network(
                        ssid=ssid,
                        rssi=_parse_rssi(net.get("spairport_signal_noise")),
                        security=net.get("spairport_security_mode"),
                    )
                )

    # Dedupe by SSID, keeping the strongest sighting.
    best: dict[str, Network] = {}
    for net in networks:
        seen = best.get(net.ssid)
        if seen is None or (net.rssi or -999) > (seen.rssi or -999):
            best[net.ssid] = net

    return sorted(best.values(), key=lambda n: n.rssi or -999, reverse=True)


def _parse_rssi(value: str | None) -> int | None:
    """'-57 dBm / -94 dBm' -> -57"""
    if not value:
        return None
    match = re.search(r"(-?\d+)\s*dBm", value)
    return int(match.group(1)) if match else None


def join(ssid: str, password: str | None = None, iface: str | None = None) -> None:
    """Associate with an SSID. Raises WifiError if the join fails."""
    iface = iface or interface()
    args = ["networksetup", "-setairportnetwork", iface, ssid]
    if password:
        args.append(password)

    out = _run(args, timeout=30)
    # networksetup exits 0 even when the join fails; it reports via stdout.
    if out.strip():
        raise WifiError(f"could not join {ssid!r}: {out.strip()}")


def power(on: bool, iface: str | None = None) -> None:
    iface = iface or interface()
    _run(["networksetup", "-setairportpower", iface, "on" if on else "off"])


def cycle_power(iface: str | None = None) -> None:
    """Last-resort radio bounce when repeated joins fail."""
    import time

    iface = iface or interface()
    log.info("cycling wifi radio on %s", iface)
    power(False, iface)
    time.sleep(2)
    power(True, iface)
    time.sleep(3)
