"""Logging setup: console for foreground runs, rotating file always."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from caffee.paths import LOG_FILE, ensure_dirs

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def setup(verbose: bool = False, to_file: bool = True) -> None:
    ensure_dirs()
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    root.handlers.clear()

    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(logging.Formatter(_FORMAT))
    root.addHandler(console)

    if to_file:
        rotating = RotatingFileHandler(
            LOG_FILE, maxBytes=5_000_000, backupCount=3, encoding="utf-8"
        )
        rotating.setFormatter(logging.Formatter(_FORMAT))
        root.addHandler(rotating)
