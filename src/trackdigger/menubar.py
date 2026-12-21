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
import threading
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


FOCUS_TAB = """
tell application "Google Chrome"
  repeat with w in windows
    set i to 0
    repeat with t in tabs of w
      set i to i + 1
      if URL of t starts with "http://127.0.0.1:PORT" then
        set active tab index of w to i
        set index of w to 1
        activate
        return "found"
      end if
    end repeat
  end repeat
end tell
return "none"
""".replace("PORT", str(PORT))


def show_ui(path: str = "") -> None:
    """Go to the TrackDigger tab that is already open; open one only if there is none."""
    chrome = False
    try:
        chrome = (
            subprocess.run(["pgrep", "-x", "Google Chrome"], capture_output=True).returncode == 0
        )
        if chrome:
            r = subprocess.run(
                ["osascript", "-e", FOCUS_TAB], capture_output=True, text=True, timeout=10
            )
            if r.stdout.strip() == "found":
                return
            print(f"focus tab: {r.stdout.strip()} {r.stderr.strip()}", flush=True)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        if _get("/discover/pending.json").get("tab_open"):
            # A tab exists but could not be selected: bring the browser forward, no new tab.
            if chrome:
                subprocess.run(["open", "-a", "Google Chrome"], check=False)
            return
    except OSError:
        pass
    subprocess.run(["open", BASE + path], check=False)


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


REPO = "https://github.com/AlexRAtrio/trackdigger"
UPDATE_LOG = Path.home() / "Library" / "Logs" / "TrackDigger-update.log"


def installed_commit() -> str:
    """The git commit this install was built from (uv records it)."""
    from importlib.metadata import PackageNotFoundError, distribution

    try:
        text = distribution("trackdigger").read_text("direct_url.json") or "{}"
        return json.loads(text).get("vcs_info", {}).get("commit_id", "")
    except (PackageNotFoundError, ValueError):
        return ""


def newer_version() -> str | None:
    """The newest commit on GitHub if it is not the one installed, else None."""
    r = subprocess.run(
        ["git", "ls-remote", REPO, "HEAD"], capture_output=True, text=True, timeout=30, check=False
    )
    latest = (r.stdout.split() or [""])[0]
    return latest if latest and latest != installed_commit() else None


def install_update(latest: str) -> bool:
    UPDATE_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(UPDATE_LOG, "ab") as log:
        r = subprocess.run(
            [
                "uv",
                "tool",
                "install",
                "--reinstall",
                "--refresh",
                "--python-preference",
                "only-managed",
                "--python",
                "3.12",
                f"git+{REPO}",
            ],
            stdout=log,
            stderr=log,
            check=False,
            timeout=900,
        )
    return r.returncode == 0


STARTING = """<!doctype html><meta charset="utf-8"><title>TrackDigger</title>
<body style="background:#0b0820;color:#fff;font:22px system-ui;display:grid;place-items:center;height:100vh">
<div>Starting TrackDigger&hellip;</div>
<script>
async function wait() {
  try { await fetch("http://127.0.0.1:PORT/discover/pending.json", {mode: "no-cors"}); location = "http://127.0.0.1:PORT/"; }
  catch (e) { setTimeout(wait, 700); }
}
wait();
</script>""".replace("PORT", str(PORT))


def open_starting_page() -> None:
    """Open a tiny local page at once; it jumps to TrackDigger by itself when the server is up."""
    page = Path.home() / ".trackdigger-starting.html"
    try:
        if time.time() - page.stat().st_mtime < 120:
            return  # a tab was opened a moment ago (a restart): never a second one
    except OSError:
        pass
    page.write_text(STARTING, encoding="utf-8")
    subprocess.run(["open", str(page)], check=False)


def refresh_app(exe: Path) -> bool:
    """Bring TrackDigger.app's launcher up to date (no need to run `trackdigger launcher`).
    True when it changed."""
    from .cli import APP_EXEC, INFO_PLIST

    try:
        if exe.parent.name != "MacOS":
            return False
        plist = exe.parent.parent / "Info.plist"
        if plist.read_text(encoding="utf-8") != INFO_PLIST:
            plist.write_text(INFO_PLIST, encoding="utf-8")
        if exe.read_text(encoding="utf-8") == APP_EXEC:
            return False
        exe.write_text(APP_EXEC, encoding="utf-8")
        return True
    except OSError:
        return False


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
        print(f"menu bar: cannot load rumps with {sys.executable}:", flush=True)
        traceback.print_exc()
        return 3

    program = app_program or str(Path(sys.argv[0]).resolve())
    if app_program and refresh_app(Path(app_program)):
        os.execv(app_program, [app_program])  # start again through the new launcher

    class Menu(rumps.App):
        def __init__(self) -> None:
            super().__init__("TrackDigger", icon=str(ICON), template=False, quit_button=None)
            self.proc: subprocess.Popen | None = None
            self.opened = False
            self.checked_item = False
            self.started = time.time()
            self.shown: tuple | None = None
            self.told = 0.0
            self.asking = False
            self.restart = False
            self.updating = False
            self.title = None
            self.status = rumps.MenuItem("Starting…")
            self.questions = rumps.MenuItem("Nothing to decide", callback=self.open_discover)
            self.login = rumps.MenuItem("Start when I log in", callback=self.toggle_login)
            self.login.state = login_item_on()
            self.menu = [
                self.status,
                rumps.MenuItem("Open TrackDigger", callback=self.clicked),
                self.questions,
                None,
                self.login,
                rumps.MenuItem("Check for updates", callback=self.update_now),
                rumps.MenuItem("Quit TrackDigger", callback=self.quit),
            ]
            self.opened = True  # the "starting" page below takes you to TrackDigger itself
            if not os.environ.pop("TRACKDIGGER_RESTARTED", None):
                open_starting_page()
            self.dock()
            # Every start looks for a newer version first, and installs it before the server
            # starts (the "Starting…" page waits for it).
            latest = self._newer()
            if latest:
                self.status.title = "Updating…"
                notify("TrackDigger", "Updating to the newest version (about a minute)…")
                threading.Thread(
                    target=self._install_and_restart, args=(latest,), daemon=True
                ).start()
            else:
                self.start_server()

        def dock(self) -> None:
            """Show TrackDigger in the Dock as well: a full menu bar can hide the TD item.
            Clicking the Dock icon opens TrackDigger; Quit there stops everything."""
            try:
                import objc
                from AppKit import NSApplication, NSImage
                from Foundation import NSProcessInfo
                from rumps.rumps import NSApp as Delegate

                NSProcessInfo.processInfo().setProcessName_("TrackDigger")
                app = NSApplication.sharedApplication()
                app.setActivationPolicy_(0)  # a regular app
                logo = NSImage.alloc().initWithContentsOfFile_(str(ICON.with_name("app-icon.png")))
                if logo is not None:
                    app.setApplicationIconImage_(logo)
                print(f"menu icon file: {ICON} exists={ICON.exists()}", flush=True)
                menu = self

                def applicationShouldHandleReopen_hasVisibleWindows_(self, app, flag):
                    menu.clicked()  # look for an update, then open TrackDigger
                    return False

                objc.classAddMethods(
                    Delegate,
                    [
                        objc.selector(
                            applicationShouldHandleReopen_hasVisibleWindows_, signature=b"Z@:@Z"
                        )
                    ],
                )
                rumps.events.before_quit.register(self.stop_server)
            except Exception:  # noqa: BLE001 - the Dock icon is an extra
                traceback.print_exc()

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
            print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} starting the server", flush=True)
            self.proc = subprocess.Popen(
                server_command(),
                stdout=log,
                stderr=log,
                stdin=subprocess.DEVNULL,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},  # log lines appear at once
            )
            remember(os.getpid(), self.proc.pid)

        def close_dialog(self) -> None:
            """A pop-up that is still open belongs to this process: close it before restarting
            or quitting, or its buttons would do nothing."""
            proc = getattr(self, "dialog_proc", None)
            if proc is not None and proc.poll() is None:
                proc.terminate()

        def stop_server(self) -> None:
            self.close_dialog()
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()  # same as Ctrl+C: turns the Funnel off too
                try:
                    self.proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    self.proc.kill()

        # menu ---------------------------------------------------------------------------
        def open_ui(self, _=None) -> None:
            show_ui()

        def open_discover(self, _=None) -> None:
            subprocess.run(["open", BASE + "/discover"], check=False)

        def toggle_login(self, item) -> None:
            item.state = not item.state
            set_login_item(bool(item.state), program)

        @staticmethod
        def _newer() -> str | None:
            try:
                latest = newer_version()
            except Exception:  # noqa: BLE001 - offline: just carry on
                traceback.print_exc()
                return None
            # an install of this very commit just failed: start as is, don't loop on it
            if latest and latest == os.environ.get("TRACKDIGGER_FAILED_UPDATE"):
                return None
            return latest

        def clicked(self, _=None) -> None:
            """You opened TrackDigger (Dock icon, app icon or the menu): look for a newer
            version first. If there is one, it is installed right away (a running sync is
            paused, keeping its progress and queue) and TrackDigger opens when it is back."""
            threading.Thread(target=self._clicked, daemon=True).start()

        def _clicked(self, quiet: bool = True) -> None:
            if self.restart or self.updating:
                open_starting_page()  # an update is already on its way
                return
            latest = self._newer()
            if not latest:
                if not quiet:
                    notify("TrackDigger", "You have the newest version.")
                show_ui()
                return
            self.restart = latest
            self.status.title = "Updating…"
            open_starting_page()  # it waits, then shows TrackDigger once it is back

        def update_now(self, _=None) -> None:
            threading.Thread(target=self._clicked, args=(False,), daemon=True).start()

        def _install_and_restart(self, latest: str) -> None:
            if self.updating:
                return  # one install at a time
            self.updating = True
            notify("TrackDigger", "Updating to the newest version (about a minute)…")
            self.stop_server()
            PIDS.unlink(missing_ok=True)
            print(f"update: installing {latest[:7]}", flush=True)
            if install_update(latest):
                print("update: installed, restarting", flush=True)
                os.environ.pop("TRACKDIGGER_FAILED_UPDATE", None)
            else:
                print("update: FAILED, starting the installed version", flush=True)
                os.environ["TRACKDIGGER_FAILED_UPDATE"] = latest
                notify(
                    "TrackDigger", "The update failed (see ~/Library/Logs/TrackDigger-update.log)."
                )
            os.environ["TRACKDIGGER_RESTARTED"] = "1"  # no new browser tab for a restart
            os.execv(program, [program])  # start again (the new version, if it installed)

        @rumps.timer(2)
        def restart_if_updated(self, _) -> None:
            if not self.restart:
                return
            try:
                if _get("/discover/pending.json").get("busy"):
                    if not getattr(self, "asked_stop", False):
                        self.asked_stop = True  # pause the sync at its next safe point
                        _post("/job/stop", {})
                    return
            except OSError:
                pass
            self.asked_stop = False
            latest, self.restart = self.restart, False
            threading.Thread(target=self._install_and_restart, args=(latest,), daemon=True).start()

        def quit(self, _=None) -> None:
            print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} Quit chosen in the menu", flush=True)
            self.status.title = "Stopping…"
            self.stop_server()
            PIDS.unlink(missing_ok=True)
            rumps.quit_application()

        def check_item(self) -> None:
            """Make sure the menu-bar item is switched on, and write where it is to the log."""
            if self.checked_item:
                return
            self.checked_item = True
            try:
                item = self._nsapp.nsstatusitem
                item.setVisible_(True)  # macOS remembers an item you dragged out of the bar
                window = item.button().window()
                print(f"python: {sys.executable}", flush=True)
                print(
                    f"menu-bar item: visible={item.isVisible()} window_visible={window.isVisible()} "
                    f"frame={window.frame()}",
                    flush=True,
                )
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            notify("TrackDigger", "Running. The logo is in the menu bar and in the Dock.")

        # polling ------------------------------------------------------------------------
        @rumps.timer(3)
        def refresh(self, _) -> None:
            self.check_item()
            if self.proc and self.proc.poll() is not None:
                if self.proc.returncode == 0:  # stopped with the Quit button on the web page
                    PIDS.unlink(missing_ok=True)
                    rumps.quit_application()
                self.status.title = "Stopped unexpectedly. See ~/Library/Logs/TrackDigger.log"
                return
            try:
                data = _get("/discover/pending.json")
            except OSError:
                waited = int(time.time() - self.started)
                self.status.title = "Starting…" if waited < 60 else "The server is not answering"
                if waited == 60 or (waited > 60 and waited % 300 < 3):
                    print(f"server not answering after {waited}s", flush=True)
                return
            n = len(data["questions"])
            self.status.title = "TrackDigger is running"
            if not self.opened:  # open the web page as soon as the server answers
                self.opened = True
                self.open_ui()
            self.questions.title = (
                f"{n} question{'s' if n != 1 else ''} waiting" if n else "Nothing to decide"
            )
            self.title = str(n) if n else None

        @rumps.timer(90)
        def ask(self, _) -> None:
            """Pop up the waiting questions, one at a time. Many at once: open the web page,
            once per set of questions (not every minute)."""
            try:
                questions = _get("/discover/pending.json")["questions"]
                if not questions:
                    self.shown = None
                    return
                if len(questions) > 3:
                    # Too many for dialogs. Tell you now and then; never open a browser tab.
                    if time.time() - self.told > 2 * 3600:
                        self.told = time.time()
                        notify(
                            "TrackDigger",
                            f"{len(questions)} questions waiting (menu bar > Discover).",
                        )
                    return
                if not self.asking:  # one dialog at a time, never on the main thread
                    self.asking = True
                    threading.Thread(target=self.dialogs, args=(questions,), daemon=True).start()
            except OSError:
                return  # the server is still starting
            except Exception:  # noqa: BLE001 - a failed pop-up must never stop the menu
                traceback.print_exc()

        def dialogs(self, questions: list[dict]) -> None:
            """Runs in its own thread: a dialog on the main thread would stop the app from
            noticing that you opened it (and from updating itself)."""
            try:
                for q in questions:
                    self.dialog(q)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            finally:
                self.asking = False

        def dialog(self, q: dict) -> None:
            labels = [list(c) for c in q["choices"][:3]]
            esc = lambda t: t.replace("\\", "\\\\").replace('"', '\\"')  # noqa: E731
            buttons = ", ".join(f'"{esc(label)}"' for _, label in reversed(labels))
            script = (
                f'display dialog "{esc(q["message"])}" with title "TrackDigger" '
                f'buttons {{{buttons}}} default button "{esc(labels[0][1])}" '
                "giving up after 900"
            )
            self.dialog_proc = subprocess.Popen(
                ["osascript", "-e", script],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            try:
                out = self.dialog_proc.communicate(timeout=1000)[0]
            except subprocess.TimeoutExpired:
                self.dialog_proc.kill()
                out = ""
            if self.dialog_proc.returncode not in (0, None):
                return  # closed by an update or quit, or cancelled: ask again later
            choice = "later"
            for value, label in labels:
                if f"button returned:{label}" in out:
                    choice = value
            _post("/discover/answer", {"kind": q["kind"], "ident": q["id"], "choice": choice})

    Menu().run()
    return 0


def main() -> int:
    return run(os.environ.get("TRACKDIGGER_APP"))
