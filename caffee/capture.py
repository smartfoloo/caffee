"""Proxy-based capture. NOT suitable for captive portals — see the warning.

Kept for authenticated-network debugging only. On an unauthenticated captive
network this actively breaks connectivity: macOS suppresses the captive-portal
popup while a system proxy is configured, and the portal blocks the proxy's own
outbound connections, so no portal appears and nothing resolves.

Use `caffee recon` instead, which talks to the portal directly and changes
nothing about the system.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from caffee import proxy
from caffee.paths import CAPTURE_DIR, ensure_dirs
from caffee.wifi import backend as wifi

log = logging.getLogger(__name__)

LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = 8080

_INSTALL_HINT = """\
mitmdump is not installed. Install it with one of:

    pipx install mitmproxy
    brew install mitmproxy
    pip install 'caffee[capture]'

Then run `caffee capture` again. On first run you also need to trust
mitmproxy's CA certificate, or HTTPS interception will fail:

    1. with the proxy active, open http://mitm.it in a browser
    2. download and install the macOS certificate
    3. Keychain Access > System > mitmproxy > Trust > Always Trust
"""


CA_CERT = Path.home() / ".mitmproxy" / "mitmproxy-ca-cert.pem"

_CA_HINT = """\
mitmproxy's CA certificate is not trusted by this Mac, so HTTPS portal traffic
cannot be decrypted (you would capture only opaque CONNECT tunnels).

Trust it once:

    sudo security add-trusted-cert -d -r trustRoot \\
        -k /Library/Keychains/System.keychain {cert}

Then re-run `caffee capture`. Pass --skip-ca-check to capture anyway.
"""


def _find_mitmdump() -> str | None:
    """Locate mitmdump, preferring the interpreter's own bin dir.

    A venv install is not on PATH unless the venv is activated, so `which`
    alone would miss it.
    """
    sibling = Path(sys.executable).parent / "mitmdump"
    if sibling.exists():
        return str(sibling)
    return shutil.which("mitmdump")


def _generate_ca(mitmdump: str, timeout: int = 20) -> bool:
    """Create ~/.mitmproxy/*.pem by starting mitmdump once and stopping it.

    `mitmdump --version` does NOT write the CA — mitmproxy only generates it
    when it actually binds a proxy server. Uses a throwaway port and never
    touches system proxy settings.
    """
    log.info("generating mitmproxy CA certificate")
    proc = subprocess.Popen(
        [mitmdump, "--listen-port", "8099", "-n"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if CA_CERT.exists():
                return True
            if proc.poll() is not None:
                break
            time.sleep(0.5)
        return CA_CERT.exists()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def _ca_is_trusted() -> bool:
    if not CA_CERT.exists():
        return False
    result = subprocess.run(
        ["security", "verify-cert", "-c", str(CA_CERT)],
        capture_output=True,
        text=True,
    )
    return result.returncode == 0


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") or "unknown"


_CAPTIVE_WARNING = """\
WARNING: proxy capture does not work on captive portals.

Setting a system proxy stops macOS showing the portal, and the portal blocks the
proxy's outbound connections — you end up with no portal and no internet.

Use `caffee recon` instead. Re-run with --i-know to proceed anyway.
"""


def capture(
    duration: int | None = None,
    skip_ca_check: bool = False,
    acknowledged: bool = False,
) -> Path:
    """Proxy the wifi interface through mitmdump and record the portal flow.

    Returns the path of the capture file.
    """
    if not acknowledged:
        raise SystemExit(_CAPTIVE_WARNING)

    ensure_dirs()

    mitmdump = _find_mitmdump()
    if not mitmdump:
        raise SystemExit(_INSTALL_HINT)

    if not skip_ca_check and not _ca_is_trusted():
        if not CA_CERT.exists():
            _generate_ca(mitmdump)
        raise SystemExit(_CA_HINT.format(cert=CA_CERT))

    # A previous run may have been killed before it could restore the proxy.
    proxy.restore_stale_backup()

    device = wifi.interface()
    ssid = wifi.current_ssid(device)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_file = CAPTURE_DIR / f"{_safe(ssid or 'nossid')}-{stamp}.json"

    addon = str(Path(__file__).with_name("mitm_addon.py"))
    env = {"CAFFEE_CAPTURE_FILE": str(out_file)}

    print(f"Capturing to {out_file}")
    print(f"Interface {device}" + (f", currently on {ssid!r}" if ssid else ""))
    print()
    print("  1. Leave this running.")
    print("  2. Forget the Wi-Fi network in System Settings, then re-join it.")
    print("  3. Complete the captive portal by hand in a browser.")
    print("  4. Press Ctrl-C here once you are back online.")
    print()

    import os

    child_env = {**os.environ, **env}

    with proxy.ProxyRedirect(device, LISTEN_HOST, LISTEN_PORT):
        args = [
            mitmdump,
            "--listen-host", LISTEN_HOST,
            "--listen-port", str(LISTEN_PORT),
            "-s", addon,
            "--set", "termlog_verbosity=warn",
            "--set", "flow_detail=0",
        ]
        try:
            subprocess.run(args, env=child_env, check=False, timeout=duration)
        except subprocess.TimeoutExpired:
            print(f"\nCapture window of {duration}s elapsed.")
        except KeyboardInterrupt:
            pass

    if out_file.exists():
        print(f"\nCaptured to {out_file}")
    else:
        print(
            "\nNo matching traffic was recorded. Either the portal was never hit, "
            "or mitmproxy's CA is not trusted so HTTPS could not be read.",
            file=sys.stderr,
        )
    return out_file
