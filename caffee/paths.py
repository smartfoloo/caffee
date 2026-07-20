"""Where caffee keeps its files. XDG-ish, under the user's home."""

from __future__ import annotations

import os
from pathlib import Path


def _base(env: str, default: str) -> Path:
    return Path(os.environ.get(env) or Path.home() / default)


CONFIG_DIR = _base("XDG_CONFIG_HOME", ".config") / "caffee"
STATE_DIR = _base("XDG_STATE_HOME", ".local/state") / "caffee"

CONFIG_FILE = CONFIG_DIR / "config.toml"
LOG_FILE = STATE_DIR / "caffee.log"
CAPTURE_DIR = STATE_DIR / "captures"
FAILURE_DIR = STATE_DIR / "failures"
PROXY_BACKUP = STATE_DIR / "proxy-backup.json"
LOCK_FILE = STATE_DIR / "daemon.lock"

LAUNCH_AGENT_LABEL = "com.caffee.agent"
LAUNCH_AGENT_PLIST = (
    Path.home() / "Library/LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"
)


def ensure_dirs() -> None:
    for path in (CONFIG_DIR, STATE_DIR, CAPTURE_DIR, FAILURE_DIR):
        path.mkdir(parents=True, exist_ok=True)
