"""The always-on loop: watch the network, log back in when Wi2 drops us.

Wi2 sessions expire on their own — roughly hourly on the free tiers — and an
expiry looks exactly like a fresh arrival: the next plain-HTTP request gets
intercepted again. So there is no session timer here and no expiry to keep in
sync with the portal. Polling connectivity catches session expiry, a dropped
association, and walking into a new cafe through one code path.

Recovery is driven by the exception types in caffee.errors, not by branching on
strings: NetworkBlip retries, PortalChanged moves to the next handler,
LoginRejected backs off hard because retrying cannot help.
"""

from __future__ import annotations

import fcntl
import logging
import os
import random
import signal
import subprocess
import threading
from dataclasses import dataclass
from datetime import datetime

import requests

from caffee import connectivity, recon
from caffee.config import Config
from caffee.errors import LoginRejected, NetworkBlip, PortalChanged, WifiError
from caffee.handlers import PortalContext, candidates
from caffee.paths import FAILURE_DIR, LOCK_FILE, ensure_dirs
from caffee.wifi import backend as wifi

log = logging.getLogger(__name__)

BLIP_RETRIES = 2
MAX_BACKOFF = 900
UNKNOWN_NETWORK_SLEEP = 300


class AlreadyRunning(Exception):
    """Another caffee daemon holds the lock."""


@dataclass
class Stats:
    logins: int = 0
    failures: int = 0
    rejoins: int = 0


def notify(message: str, title: str = "caffee") -> None:
    """Best-effort macOS notification. Never let this break the loop.

    message/title are passed as argv (item 1/2), not interpolated into the
    script text — Python's repr() quoting is not valid AppleScript quoting.
    """
    try:
        subprocess.run(
            [
                "osascript",
                "-e", "on run argv",
                "-e", "display notification (item 1 of argv) with title (item 2 of argv)",
                "-e", "end run",
                message,
                title,
            ],
            capture_output=True,
            timeout=5,
        )
    except Exception as exc:  # noqa: BLE001 - cosmetic only
        log.debug("notification failed: %s", exc)


class Daemon:
    def __init__(self, config: Config, once: bool = False):
        self.config = config
        self.once = once
        self.stats = Stats()
        self._stop = threading.Event()
        self._offline_streak = 0
        self._login_failures = 0
        self._rejoins_without_recovery = 0
        self._lock_handle = None

    # ---- lifecycle -------------------------------------------------------

    def _acquire_lock(self) -> None:
        """One daemon per machine.

        A LaunchAgent plus a hand-started `caffee run` would otherwise race:
        two loops hitting the same portal look like a retry storm and can get
        the device throttled.
        """
        ensure_dirs()
        # Open with "a" (never truncates) so a losing process can't wipe the
        # winning process's PID before flock() tells us who lost.
        handle = LOCK_FILE.open("a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise AlreadyRunning(f"another caffee daemon is running ({LOCK_FILE})") from exc
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        self._lock_handle = handle

    def _install_signals(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: self._stop.set())

    def sleep(self, seconds: float) -> None:
        """Interruptible sleep, so SIGTERM from launchd exits promptly."""
        if self.once:
            # `caffee run --once` should return immediately, not wait out
            # the poll interval before exiting.
            return
        self._stop.wait(seconds)

    def run(self) -> int:
        self._acquire_lock()
        self._install_signals()
        log.info(
            "caffee daemon started; watching %s", ", ".join(self.config.known_ssids)
        )

        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - a daemon must not die on a bug
                log.exception("unexpected error in poll loop; continuing")
                self.sleep(self.config.poll_interval_online)
            if self.once:
                break

        log.info(
            "caffee daemon stopped (logins=%d failures=%d rejoins=%d)",
            self.stats.logins,
            self.stats.failures,
            self.stats.rejoins,
        )
        return 0

    # ---- state machine ---------------------------------------------------

    def tick(self) -> connectivity.Status:
        result = connectivity.probe()
        log.debug("probe: %s %s", result.status.value, result.detail)

        if result.status is connectivity.Status.ONLINE:
            self._offline_streak = 0
            self._login_failures = 0
            self._rejoins_without_recovery = 0
            self.sleep(self.config.poll_interval_online)
            return result.status

        if result.status is connectivity.Status.PORTAL:
            # A portal answering proves the link recovered — traffic flows,
            # it's just intercepted. Only login remains.
            self._offline_streak = 0
            self._rejoins_without_recovery = 0
            self.handle_portal(result)
            return result.status

        self.handle_offline(result)
        return result.status

    def handle_offline(self, result: connectivity.Probe) -> None:
        self._offline_streak += 1
        log.info(
            "offline (%d/%d): %s",
            self._offline_streak,
            self.config.rejoin_after_failures,
            result.detail,
        )

        if self._offline_streak >= self.config.rejoin_after_failures:
            self.rejoin()
            self._offline_streak = 0

        self.sleep(self.config.poll_interval_portal)

    def rejoin(self) -> bool:
        """Re-associate with the strongest known SSID in range.

        Falls back to bouncing the radio: a wedged association reports a
        healthy-looking interface while passing no traffic, and a join to the
        network we are already "on" is a no-op that does not clear it.
        """
        skip_to_power_cycle = self._rejoins_without_recovery >= 1
        self._rejoins_without_recovery += 1

        if skip_to_power_cycle:
            # The previous rejoin "succeeded" but we're offline again: joining
            # an SSID we're already on is a no-op, so it never cleared the
            # wedged association. Escalate straight to bouncing the radio.
            log.info("previous rejoin did not recover; escalating to power cycle")
            return self._cycle_power()

        try:
            visible = {net.ssid for net in wifi.scan()}
        except WifiError as exc:
            log.warning("scan failed: %s", exc)
            visible = set()

        for ssid in self.config.known_ssids:
            if ssid not in visible:
                continue
            try:
                log.info("rejoining %s", ssid)
                wifi.join(ssid)
                self.stats.rejoins += 1
                self.sleep(5)
                return True
            except WifiError as exc:
                log.warning("join %s failed: %s", ssid, exc)

        log.info("no known SSID joined; cycling the radio")
        return self._cycle_power()

    def _cycle_power(self) -> bool:
        try:
            wifi.cycle_power()
            self.stats.rejoins += 1
            return True
        except WifiError as exc:
            log.warning("power cycle failed: %s", exc)
            return False

    # ---- portal ----------------------------------------------------------

    def handle_portal(self, result: connectivity.Probe) -> bool:
        ssid = wifi.current_ssid()

        # Accepting a captive portal's terms is a legal act, so it happens only
        # on networks the user listed. An unknown portal is logged, never
        # clicked through.
        if ssid not in self.config.known_ssids:
            log.info(
                "portal on %s — not in known_ssids, leaving it alone",
                ssid or "(unknown network)",
            )
            self.sleep(UNKNOWN_NETWORK_SLEEP)
            return False

        portal_url = result.portal_url
        if not portal_url:
            log.warning("portal detected on %s but no URL to work with", ssid)
            self.sleep(self.config.poll_interval_portal)
            return False

        log.info("portal on %s -> %s", ssid, portal_url)
        ctx = self.build_context(portal_url, ssid)
        if ctx is None:
            self._backoff()
            return False

        matched = candidates(ctx)
        if not matched:
            log.warning("no handler matches this portal; run `caffee recon --url %s`", portal_url)
            self.sleep(UNKNOWN_NETWORK_SLEEP)
            return False

        if self.attempt_login(ctx, matched):
            return self.verify(ssid)

        self._backoff()
        return False

    def build_context(self, portal_url: str, ssid: str | None) -> PortalContext | None:
        """Fetch the portal page and its scripts — login_method lives in the JS."""
        session = requests.Session()
        try:
            hops = recon.follow(portal_url, session)
        except requests.RequestException as exc:
            log.warning("could not reach the portal: %s", exc)
            return None

        if not hops:
            log.warning("portal at %s returned nothing", portal_url)
            return None

        final = hops[-1]
        scripts = recon.fetch_scripts(final.url, final.body, session)
        return PortalContext(
            session=session,
            portal_url=final.url,
            html=final.body,
            scripts=scripts,
            ssid=ssid,
        )

    def attempt_login(self, ctx: PortalContext, matched: list) -> bool:
        for handler in matched:
            for attempt in range(BLIP_RETRIES + 1):
                try:
                    handler.login(ctx)
                    log.info("%s: login accepted", handler.name)
                    return True
                except NetworkBlip as exc:
                    # Transport wobble, not a portal problem: the same handler
                    # is still the right one.
                    if attempt == BLIP_RETRIES:
                        log.warning("%s: giving up after blips (%s)", handler.name, exc)
                        break
                    delay = 2 ** attempt + random.random()
                    log.info("%s: blip (%s); retrying in %.1fs", handler.name, exc, delay)
                    self.sleep(delay)
                except PortalChanged as exc:
                    log.warning("%s: %s", handler.name, exc)
                    self.dump_failure(handler.name, ctx, exc)
                    break
                except LoginRejected as exc:
                    # Quota exhausted or device blocked. Nothing to retry.
                    log.error("%s: rejected (%s)", handler.name, exc)
                    self.stats.failures += 1
                    self.sleep(MAX_BACKOFF)
                    return False

        self.stats.failures += 1
        return False

    def verify(self, ssid: str | None) -> bool:
        """Trust the probe, not the portal's 200. Wi2 lies about success."""
        self.sleep(2)
        result = connectivity.probe()
        if result.status is connectivity.Status.ONLINE:
            self.stats.logins += 1
            self._login_failures = 0
            log.info("online again on %s", ssid)
            if self.config.notify_on_reconnect:
                notify(f"Reconnected to {ssid}")
            self.sleep(self.config.poll_interval_online)
            return True

        log.warning("login reported success but we are still %s", result.status.value)
        self.stats.failures += 1
        self._backoff()
        return False

    def _backoff(self) -> None:
        """Widen the gap after each failure so we never hammer a portal."""
        self._login_failures += 1
        delay = min(
            self.config.poll_interval_portal * 2 ** self._login_failures, MAX_BACKOFF
        )
        log.info("backing off %ds after %d failed attempts", delay, self._login_failures)
        self.sleep(delay)

    def dump_failure(self, name: str, ctx: PortalContext, exc: PortalChanged) -> None:
        """Save the exchange so an unsupported venue can be added later."""
        import json

        ensure_dirs()
        path = FAILURE_DIR / f"{name}-{datetime.now():%Y%m%d-%H%M%S}.json"
        body = None
        if exc.response is not None:
            body = exc.response.text[:20_000]
        try:
            path.write_text(
                json.dumps(
                    {
                        "handler": name,
                        "error": str(exc),
                        "ssid": ctx.ssid,
                        "portal_url": ctx.portal_url,
                        "response": body,
                        "html": ctx.html[:100_000],
                        "scripts": list(ctx.scripts),
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
            log.info("saved failure details to %s", path)
        except OSError as exc2:
            log.debug("could not write failure dump: %s", exc2)


def run(config: Config | None = None, once: bool = False) -> int:
    from caffee import config as config_module

    return Daemon(config or config_module.load(), once=once).run()
