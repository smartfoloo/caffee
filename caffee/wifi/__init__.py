"""OS-level wifi control.

Only darwin is implemented. The package shape leaves room for a linux.py
(nmcli) later without touching callers.
"""

import sys

if sys.platform == "darwin":
    from caffee.wifi import darwin as backend
else:  # pragma: no cover
    raise ImportError(f"caffee has no wifi backend for {sys.platform!r}")

__all__ = ["backend"]
