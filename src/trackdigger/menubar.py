# ruff: noqa: E501
"""TrackDigger in the Mac menu bar: runs the server in the background (no Terminal window),
shows its status, asks the questions from Discover as pop-up dialogs, and quits everything
cleanly. macOS only (uses the `rumps` package)."""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import time
import traceback
import urllib.parse
import urllib.request
from pathlib import Path

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
ICON = Path(__file__).parent / "web" / "static" / "menubar.png"
AGENT = Path.home() / "Library" / "LaunchAgents" / "app.trackdigger.plist"
LOG = Path.home() / "Library" / "Logs" / "TrackDigger.log"
PIDS = Path.home() / ".trackdigger-pids.json"


def _get(path: str, timeout: float = 3):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:  # noqa: S310 - localhost
        return json.loads(r.read())


def _post(path: str, data: dict) -> None:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(BASE + path, data=body, headers={"Accept": "application/json"})
    urllib.request.urlopen(req, timeout=5).read()  # noqa: S310 - localhost


def notify(title: str, message: str) -> None:
    """A macOS notification without needing an app bundle (rumps.notification does)."""
    esc = lambda t: t.replace("\\", "\\\\").replace('"', '\\"')  # noqa: E731
    script = f'display notification "{esc(message)}" with title "{esc(title)}"'
    subprocess.run(["osascript", "-e", script], check=False)


def server_command() -> list[str]:
    exe = shutil.which("trackdigger")
    base = [exe] if exe else [sys.executable, "-m", "trackdigger"]
    return [*base, "--no-browser"]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def take_over() -> None:
    """Stop a menu-bar app and server left over from an earlier start, so there is only one."""
    try:
        old = json.loads(PIDS.read_text())
    except (OSError, ValueError):
        return
    for pid in (old.get("menubar"), old.get("server")):
        if isinstance(pid, int) and pid != os.getpid() and _alive(pid):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                continue
    for _ in range(40):  # up to 10 s for them to go (the Funnel is turned off on the way)
        if not any(_alive(p) for p in old.values() if isinstance(p, int) and p != os.getpid()):
            break
        time.sleep(0.25)


def remember(menubar: int, server: int | None) -> None:
    PIDS.write_text(json.dumps({"menubar": menubar, "server": server}))


def login_item_on() -> bool:
    return AGENT.exists()


def set_login_item(on: bool, program: str) -> None:
    """Start the menu-bar app when you log in (a launchd agent; takes effect at next login)."""
    if not on:
        AGENT.unlink(missing_ok=True)
        return
    AGENT.parent.mkdir(parents=True, exist_ok=True)
    AGENT.write_bytes(
        plistlib.dumps(
            {"Label": "app.trackdigger", "ProgramArguments": [program], "RunAtLoad": True}
        )
    )


def run(app_program: str | None = None) -> int:
    try:
        import rumps
    except ImportError:
        print("The menu-bar app needs the `rumps` package (macOS only). Reinstall TrackDigger.")
        return 1

    program = app_program or str(Path(sys.argv[0]).resolve())

    class Menu(rumps.App):
        def __init__(self) -> None:
            super().__init__("TrackDigger", icon=str(ICON), template=False, quit_button=None)
            self.proc: subprocess.Popen | None = None
            self.opened = False
            self.shown: tuple | None = None
            self.title = "TD"
            self.status = rumps.MenuItem("Starting…")
            self.questions = rumps.MenuItem("Nothing to decide", callback=self.open_discover)
            self.login = rumps.MenuItem("Start when I log in", callback=self.toggle_login)
            self.login.state = login_item_on()
            self.menu = [
                self.status,
                rumps.MenuItem("Open TrackDigger", callback=self.open_ui),
                self.questions,
                None,
                self.login,
                rumps.MenuItem("Quit TrackDigger", callback=self.quit),
            ]
            self.start_server()

        # the server -------------------------------------------------------------------
        def start_server(self) -> None:
            LOG.parent.mkdir(parents=True, exist_ok=True)
            take_over()
            try:
                _get("/discover/pending.json", timeout=1)
                # something else (an older TrackDigger) still holds the port
                subprocess.run(["pkill", "-f", "trackdigger --no-browser"], check=False)
                time.sleep(2)
            except OSError:
                pass
            log = open(LOG, "ab")  # noqa: SIM115 - lives as long as the server
            self.proc = subprocess.Popen(
                server_command(), stdout=log, stderr=log, stdin=subprocess.DEVNULL
            )
            remember(os.getpid(), self.proc.pid)

        def stop_server(self) -> None:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()  # same as Ctrl+C: turns the Funnel off too
                try:
                    self.proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    self.proc.kill()

        # menu ---------------------------------------------------------------------------
        def open_ui(self, _=None) -> None:
            subprocess.run(["open", BASE])

        def open_discover(self, _=None) -> None:
            subprocess.run(["open", BASE + "/discover"])

        def toggle_login(self, item) -> None:
            item.state = not item.state
            set_login_item(bool(item.state), program)

        def quit(self, _=None) -> None:
            self.status.title = "Stopping…"
            self.stop_server()
            PIDS.unlink(missing_ok=True)
            rumps.quit_application()

        # polling ------------------------------------------------------------------------
        @rumps.timer(3)
        def refresh(self, _) -> None:
            if self.proc and self.proc.poll() is not None:
                self.status.title = "Stopped unexpectedly. See ~/Library/Logs/TrackDigger.log"
                return
            try:
                data = _get("/discover/pending.json")
            except OSError:
                self.status.title = "Starting…"
                return
            n = len(data["questions"])
            self.status.title = "TrackDigger is running"
            if not self.opened:  # open the web page as soon as the server answers
                self.opened = True
                self.open_ui()
            self.questions.title = (
                f"{n} question{'s' if n != 1 else ''} waiting" if n else "Nothing to decide"
            )
            self.title = f"TD {n}" if n else "TD"

        @rumps.timer(90)
        def ask(self, _) -> None:
            """Pop up the waiting questions, one at a time. Many at once: open the web page,
            once per set of questions (not every minute)."""
            try:
                questions = _get("/discover/pending.json")["questions"]
                if not questions:
                    self.shown = None
                    return
                signature = tuple((q["kind"], q["id"]) for q in questions)
                if len(questions) > 3:
                    if signature != self.shown:
                        self.shown = signature
                        notify(
                            "TrackDigger", f"{len(questions)} questions waiting. Opening Discover."
                        )
                        self.open_discover()
                    return
                for q in questions:
                    self.dialog(q)
            except Exception:  # noqa: BLE001 - a failed pop-up must never stop the menu
                traceback.print_exc()

        def dialog(self, q: dict) -> None:
            (v1, l1), (v2, l2), (v3, l3) = (list(c) for c in q["choices"][:3])
            # rumps.alert returns 1 for the OK button, 0 for Cancel, -1 for the third.
            result = rumps.alert(
                title="TrackDigger", message=q["message"], ok=l1, cancel=l2, other=l3
            )
            choice = {1: v1, 0: v2, -1: v3}.get(result, "later")
            _post("/discover/answer", {"kind": q["kind"], "ident": q["id"], "choice": choice})

    Menu().run()
    return 0


def main() -> int:
    return run(os.environ.get("TRACKDIGGER_APP"))
