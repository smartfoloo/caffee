"""launchd integration — the only thing that makes caffee actually automatic.

Installing the Python package creates a command and nothing else. A LaunchAgent
is what starts it at login and restarts it if it dies.

The plist pins sys.executable rather than resolving `caffee` on PATH: launchd
gives an agent a minimal environment that does not include the venv's bin
directory, so a PATH lookup would work in a terminal and fail on boot.
"""

from __future__ import annotations

import logging
import os
import plistlib
import subprocess
import sys

from caffee.paths import LAUNCH_AGENT_LABEL, LAUNCH_AGENT_PLIST, STATE_DIR, ensure_dirs

log = logging.getLogger(__name__)


def _domain() -> str:
    return f"gui/{os.getuid()}"


def plist_body() -> dict:
    return {
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": [sys.executable, "-m", "caffee.cli", "run"],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Background",
        "StandardOutPath": str(STATE_DIR / "agent.out.log"),
        "StandardErrorPath": str(STATE_DIR / "agent.err.log"),
    }


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["launchctl", *args], capture_output=True, text=True, timeout=30
    )


def install() -> int:
    ensure_dirs()
    LAUNCH_AGENT_PLIST.parent.mkdir(parents=True, exist_ok=True)

    # Unload an older copy first; bootstrap refuses a label already loaded.
    if LAUNCH_AGENT_PLIST.exists():
        _launchctl("bootout", f"{_domain()}/{LAUNCH_AGENT_LABEL}")

    with LAUNCH_AGENT_PLIST.open("wb") as handle:
        plistlib.dump(plist_body(), handle)

    proc = _launchctl("bootstrap", _domain(), str(LAUNCH_AGENT_PLIST))
    if proc.returncode != 0:
        # Older macOS, and some managed machines, only support load -w.
        proc = _launchctl("load", "-w", str(LAUNCH_AGENT_PLIST))

    if proc.returncode != 0:
        print(f"Wrote {LAUNCH_AGENT_PLIST} but launchctl failed:")
        print((proc.stderr or proc.stdout).strip())
        return 1

    print(f"Installed. caffee now starts at login and restarts if it exits.\n")
    print(f"  plist : {LAUNCH_AGENT_PLIST}")
    print(f"  log   : {STATE_DIR / 'caffee.log'}")
    print("\nCheck on it with `caffee service status`, stop it with `caffee uninstall`.")
    return 0


def uninstall() -> int:
    if not LAUNCH_AGENT_PLIST.exists():
        print("Not installed — nothing to remove.")
        return 0

    proc = _launchctl("bootout", f"{_domain()}/{LAUNCH_AGENT_LABEL}")
    if proc.returncode != 0:
        _launchctl("unload", "-w", str(LAUNCH_AGENT_PLIST))

    LAUNCH_AGENT_PLIST.unlink()
    print(f"Removed {LAUNCH_AGENT_PLIST}. caffee no longer starts at login.")
    return 0


def status() -> int:
    if not LAUNCH_AGENT_PLIST.exists():
        print("service   : not installed (`caffee install` to enable auto-start)")
        return 0

    print(f"service   : installed at {LAUNCH_AGENT_PLIST}")
    proc = _launchctl("print", f"{_domain()}/{LAUNCH_AGENT_LABEL}")
    if proc.returncode != 0:
        print("state     : loaded plist present but launchd does not know it")
        return 1

    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith(("state =", "pid =", "last exit code =")):
            print(f"{stripped}")
    return 0
