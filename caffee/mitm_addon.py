"""mitmproxy addon: record captive-portal traffic to a JSON file.

Loaded by `mitmdump -s`, not imported by caffee itself. Configuration arrives
through environment variables because mitmdump owns the command line.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

OUT_FILE = Path(os.environ["CAFFEE_CAPTURE_FILE"])

# Hosts worth recording. Everything else is proxied but not written, so the
# capture stays readable and free of unrelated browsing.
HOST_RE = re.compile(
    os.environ.get(
        "CAFFEE_CAPTURE_HOSTS",
        r"(wi2\.ne\.jp|wi2net\.jp|captive\.apple\.com|connectivitycheck|neverssl)",
    ),
    re.IGNORECASE,
)

MAX_BODY = 200_000


def _body(content: bytes | None) -> str | None:
    if not content:
        return None
    chunk = content[:MAX_BODY]
    try:
        return chunk.decode("utf-8")
    except UnicodeDecodeError:
        return f"<binary {len(content)} bytes>"


class Recorder:
    def __init__(self) -> None:
        self.flows: list[dict] = []
        OUT_FILE.parent.mkdir(parents=True, exist_ok=True)

    def response(self, flow) -> None:
        if not HOST_RE.search(flow.request.pretty_host):
            return

        self.flows.append(
            {
                "time": datetime.now(timezone.utc).isoformat(),
                "request": {
                    "method": flow.request.method,
                    "url": flow.request.pretty_url,
                    "headers": dict(flow.request.headers),
                    "body": _body(flow.request.raw_content),
                },
                "response": {
                    "status": flow.response.status_code,
                    "headers": dict(flow.response.headers),
                    "body": _body(flow.response.raw_content),
                },
            }
        )
        # Flush every flow: a capture usually ends with Ctrl-C or a kill, and
        # losing the recording at that point defeats the purpose.
        OUT_FILE.write_text(json.dumps(self.flows, indent=2, ensure_ascii=False))
        print(
            f"[caffee] {flow.request.method} {flow.request.pretty_url} "
            f"-> {flow.response.status_code}"
        )


addons = [Recorder()]
