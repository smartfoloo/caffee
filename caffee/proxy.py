"""System proxy set/restore for packet capture.

Safety-critical. Leaving the machine pointed at a dead proxy breaks all
networking, so the original settings are written to disk *before* anything is
changed, and restore runs from atexit, from signal handlers, and from the next
startup if a backup is found lying around (meaning a previous run was killed).
"""

from __future__ import annotations

import atexit
import json
import logging
import re
import signal
import subprocess
from dataclasses import asdict, dataclass
from types import FrameType

from caffee.errors import WifiError
from caffee.paths import PROXY_BACKUP, ensure_dirs

log = logging.getLogger(__name__)

# networksetup addresses proxies by *network service* name ("Wi-Fi"), not by
# device ("en0") — passing the device fails with "Unable to find item".
_SERVICE_RE = re.compile(
    r"^\(\d+\)\s(?P<service>.+)\n\(Hardware Port: .*, Device: (?P<device>\S*)\)$",
    re.MULTILINE,
)


def service_for_device(device: str) -> str:
    out = subprocess.run(
        ["networksetup", "-listnetworkserviceorder"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for match in _SERVICE_RE.finditer(out):
        if match.group("device") == device:
            return match.group("service").lstrip("* ")
    raise WifiError(f"no network service found for device {device!r}")


@dataclass
class ProxyState:
    """One proxy channel's settings, as reported by networksetup."""

    enabled: bool
    server: str
    port: str


@dataclass
class Backup:
    service: str
    web: ProxyState
    secure: ProxyState

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    @staticmethod
    def from_json(raw: str) -> "Backup":
        data = json.loads(raw)
        return Backup(
            service=data["service"],
            web=ProxyState(**data["web"]),
            secure=ProxyState(**data["secure"]),
        )


def _get(service: str, kind: str) -> ProxyState:
    out = subprocess.run(
        ["networksetup", f"-get{kind}", service],
        capture_output=True,
        text=True,
        check=True,
    ).stdout

    def field(name: str) -> str:
        # [^\S\n]* not \s*: \s* would eat the newline and capture the NEXT
        # line's value whenever this field is blank (an empty "Server:" line
        # would otherwise yield "Port: 0").
        match = re.search(rf"^{name}:[^\S\n]*(.*)$", out, re.MULTILINE)
        return match.group(1).strip() if match else ""

    return ProxyState(
        enabled=field("Enabled").lower() == "yes",
        server=field("Server"),
        port=field("Port"),
    )


def _set(service: str, kind: str, state: ProxyState) -> None:
    if state.server:
        subprocess.run(
            ["networksetup", f"-set{kind}", service, state.server, state.port or "0"],
            check=True,
            capture_output=True,
        )
    else:
        # Original had no server configured. Clearing it keeps the restore
        # faithful; networksetup rejects an empty server on some versions, so
        # a failure here is cosmetic only and must not abort the restore.
        subprocess.run(
            ["networksetup", f"-set{kind}", service, "", "0"],
            check=False,
            capture_output=True,
        )
    # Order matters: -set{kind} implicitly flips the proxy ON, so the state
    # call has to come second or a restore-to-disabled would leave it enabled.
    subprocess.run(
        [
            "networksetup",
            f"-set{kind}state",
            service,
            "on" if state.enabled else "off",
        ],
        check=True,
        capture_output=True,
    )


def read_backup() -> Backup | None:
    if not PROXY_BACKUP.exists():
        return None
    try:
        return Backup.from_json(PROXY_BACKUP.read_text())
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        log.error("proxy backup at %s is unreadable: %s", PROXY_BACKUP, exc)
        return None


def restore_stale_backup() -> bool:
    """Undo a proxy change left behind by a killed run. Call before capturing.

    Returns True if a stale backup was found and restored.
    """
    backup = read_backup()
    if backup is None:
        return False
    log.warning(
        "found a leftover proxy backup — a previous capture did not exit cleanly; "
        "restoring original settings for %s",
        backup.service,
    )
    _restore(backup)
    return True


def _restore(backup: Backup) -> None:
    try:
        _set(backup.service, "webproxy", backup.web)
        _set(backup.service, "securewebproxy", backup.secure)
    except subprocess.CalledProcessError as exc:
        # Do NOT delete the backup — leave it so the next run retries.
        log.error(
            "FAILED to restore proxy settings for %s: %s\n"
            "Fix manually: System Settings > Network > %s > Details > Proxies",
            backup.service,
            exc.stderr.decode() if exc.stderr else exc,
            backup.service,
        )
        return
    PROXY_BACKUP.unlink(missing_ok=True)
    log.info("restored original proxy settings for %s", backup.service)


class ProxyRedirect:
    """Context manager that points a service's HTTP(S) proxy at host:port."""

    def __init__(self, device: str, host: str, port: int):
        self.service = service_for_device(device)
        self.host = host
        self.port = port
        self._backup: Backup | None = None
        self._prev_handlers: dict[int, object] = {}

    def __enter__(self) -> "ProxyRedirect":
        ensure_dirs()
        self._backup = Backup(
            service=self.service,
            web=_get(self.service, "webproxy"),
            secure=_get(self.service, "securewebproxy"),
        )
        # Persist BEFORE mutating anything, so a hard kill is recoverable.
        PROXY_BACKUP.write_text(self._backup.to_json())

        atexit.register(self.__exit__, None, None, None)
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            self._prev_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, self._on_signal)

        target = ProxyState(enabled=True, server=self.host, port=str(self.port))
        _set(self.service, "webproxy", target)
        _set(self.service, "securewebproxy", target)
        log.info("proxy for %s -> %s:%s", self.service, self.host, self.port)
        return self

    def _on_signal(self, signum: int, frame: FrameType | None) -> None:
        self.__exit__(None, None, None)
        previous = self._prev_handlers.get(signum)
        if callable(previous):
            previous(signum, frame)
        else:
            signal.signal(signum, signal.SIG_DFL)
            signal.raise_signal(signum)

    def __exit__(self, *_exc) -> None:
        if self._backup is None:
            return
        backup, self._backup = self._backup, None  # idempotent
        _restore(backup)
