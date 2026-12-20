"""Turn the Tailscale Funnel for the Claude connector on and off together with TrackDigger.

The Funnel publishes only the secret path /mcp/<token>, so the phone and Claude can reach
TrackDigger while it runs, and nothing stays published after it stops.
"""

from __future__ import annotations

import logging
import subprocess

log = logging.getLogger(__name__)

CLIS = ("tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale")


def _run(args: list[str]) -> str | None:
    """Run the first tailscale CLI that works; its output, or None."""
    for cli in CLIS:
        try:
            r = subprocess.run([cli, *args], capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode == 0:
            return (r.stdout or "") + (r.stderr or "")
        log.debug("%s %s failed: %s", cli, args, r.stderr.strip())
    return None


def on(token: str, port: int) -> bool:
    path = f"/mcp/{token}"
    return (
        _run(["funnel", "--bg", f"--set-path={path}", f"http://127.0.0.1:{port}{path}"]) is not None
    )


def off(token: str) -> bool:
    return _run(["funnel", f"--set-path=/mcp/{token}", "off"]) is not None
