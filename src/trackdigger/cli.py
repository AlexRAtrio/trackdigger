"""Command line entry point. `trackdigger` alone opens the web UI."""

from __future__ import annotations

import argparse
import logging
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__
from .config import Settings, config_path, load_settings, save_settings


def _engine(settings: Settings):
    from .pipeline import Engine

    return Engine(settings)


def cmd_mcp(args, settings: Settings) -> int:
    from .mcp_server import run

    run(settings, read_only=args.read_only, http_port=args.port if args.http else None)
    return 0


def cmd_ui(args, settings: Settings) -> int:
    from .web.app import serve

    serve(
        settings,
        host=args.host,
        port=args.port,
        open_browser=not args.no_browser,
        with_mcp=settings.mcp_in_ui and not getattr(args, "no_mcp", False),
    )
    return 0


def cmd_add(args, settings: Settings) -> int:
    engine = _engine(settings)
    for url in args.urls:
        pid = engine.add_playlist(url)
        print(f"Added playlist #{pid}: {url}")
    return 0


def cmd_sync(args, settings: Settings) -> int:
    import signal
    import threading

    engine = _engine(settings)
    worker = threading.Thread(
        target=engine.run, args=(args.playlist or None,), kwargs={"on_line": print}
    )

    def stop(*_):
        print("\nStopping after the current step (Ctrl+C again to force quit)…")
        engine.job.stop()
        signal.signal(signal.SIGINT, signal.default_int_handler)

    signal.signal(signal.SIGINT, stop)
    worker.start()
    while worker.is_alive():
        worker.join(0.2)
    from . import phoneindex

    phoneindex.write(engine)
    review = engine.state.counts()["review"]
    if review:
        print(f"\n{review} song(s) need a quick review: run `trackdigger` to open the UI.")
    return 0


def cmd_import(args, settings: Settings) -> int:
    from pathlib import Path

    folder = Path(args.folder).expanduser()
    if not folder.is_dir():
        print(f"Not a folder: {folder}")
        return 1
    engine = _engine(settings)
    if args.preview:
        from . import importer

        entries = engine.import_preview(folder)
        counts: dict[str, int] = {}
        for e in entries:
            counts[e.kind] = counts.get(e.kind, 0) + 1
            print(f"{e.kind:9} {'/'.join(e.rel)}  ->  {importer.destination(e)}  ({e.reason})")
        print("\n" + ", ".join(f"{n} {k}" for k, n in sorted(counts.items())))
        return 0
    engine.job.say = print  # type: ignore[method-assign]
    engine.import_folder(folder, engine.job)
    from . import phoneindex

    phoneindex.write(engine)
    return 0


def cmd_regroup(args, settings: Settings) -> int:
    engine = _engine(settings)
    engine.job.say = print  # type: ignore[method-assign]
    moved = engine.regroup(engine.job)
    print(f"{moved} song(s) moved.")
    from . import phoneindex

    phoneindex.write(engine)
    return 0


def cmd_status(args, settings: Settings) -> int:
    engine = _engine(settings)
    print(f"Library: {settings.library}")
    for p in engine.state.playlists():
        print(f"  #{p.id} {p.title or p.url}  (last run: {p.last_run_at or 'never'})")
    for status, n in engine.state.counts().items():
        if n:
            print(f"  {status}: {n}")
    return 0


def cmd_config(args, settings: Settings) -> int:
    changed = False
    for key in ("library_dir", "cookies_browser", "cookies_profile", "auto_approve"):
        value = getattr(args, key)
        if value is not None:
            setattr(settings, key, value)
            changed = True
    if changed:
        save_settings(settings)
    print(f"Settings file: {config_path()}")
    for key, value in vars(settings).items():
        print(f"  {key} = {value!r}")
    return 0


def cmd_doctor(args, settings: Settings) -> int:
    import yt_dlp

    ok = True
    print(f"trackdigger {__version__}")
    print(f"yt-dlp {yt_dlp.version.__version__}")
    try:
        import yt_dlp_ejs  # noqa: F401

        print("yt-dlp-ejs: installed (solves YouTube's player challenge)")
    except ImportError:
        ok = False
        print(
            "yt-dlp-ejs: MISSING  -> reinstall: uv tool install --reinstall "
            "git+https://github.com/AlexRAtrio/trackdigger"
        )
    for tool, hint in (
        ("ffmpeg", "macOS: brew install ffmpeg | Windows: winget install ffmpeg"),
        (
            "deno",
            "needed by yt-dlp for YouTube. macOS: brew install deno | "
            "Windows: winget install DenoLand.Deno",
        ),
    ):
        path = shutil.which(tool)
        print(f"{tool}: {path or 'MISSING  -> ' + hint}")
        ok &= bool(path)
    print(f"library: {settings.library}")
    print(f"cookies: {settings.cookies_spec() or 'none (public and unlisted playlists only)'}")
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="trackdigger",
        description="Build an offline music library from playlists. No command opens the UI.",
    )
    p.add_argument("--version", action="version", version=f"trackdigger {__version__}")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command")

    ui = sub.add_parser("ui", help="open the web UI (default)")
    ui.add_argument("--host", default="127.0.0.1")
    ui.add_argument("--port", type=int, default=8765)
    ui.add_argument("--no-browser", action="store_true")
    ui.add_argument("--no-mcp", action="store_true", help="don't serve the Claude tools at /mcp")
    ui.set_defaults(func=cmd_ui)

    lc = sub.add_parser(
        "launcher", help="put a double-clickable TrackDigger.command on your Desktop (Mac)"
    )
    lc.add_argument("--folder", default=None, help="where to put it (default: the Desktop)")
    lc.set_defaults(func=cmd_launcher)

    mcp = sub.add_parser("mcp", help="run the MCP server so Claude can look after the library")
    mcp.add_argument("--read-only", action="store_true", help="only the tools that read")
    mcp.add_argument(
        "--http", action="store_true", help="serve on http://127.0.0.1:PORT/mcp (custom connector)"
    )
    mcp.add_argument("--port", type=int, default=8766)
    mcp.set_defaults(func=cmd_mcp)

    add = sub.add_parser("add", help="add playlist URLs to sync")
    add.add_argument("urls", nargs="+")
    add.set_defaults(func=cmd_add)

    sync = sub.add_parser("sync", help="download and file new songs from your playlists")
    sync.add_argument("--playlist", type=int, action="append", help="playlist id (repeatable)")
    sync.set_defaults(func=cmd_sync)

    imp = sub.add_parser("import", help="copy songs you already have into the library")
    imp.add_argument("folder")
    imp.add_argument(
        "--preview", action="store_true", help="show what would happen, change nothing"
    )
    imp.set_defaults(func=cmd_import)

    rg = sub.add_parser(
        "regroup", help="move filed songs to where the current folder rules put them"
    )
    rg.set_defaults(func=cmd_regroup)

    st = sub.add_parser("status", help="show playlists and track counts")
    st.set_defaults(func=cmd_status)

    cfg = sub.add_parser("config", help="show or change settings")
    cfg.add_argument("--library", dest="library_dir")
    cfg.add_argument("--cookies-browser", help='e.g. chrome, firefox, safari, edge ("" for none)')
    cfg.add_argument("--cookies-profile", help="browser profile name for a second account")
    cfg.add_argument("--auto-approve", type=float, help="confidence needed to skip review (0-1)")
    cfg.set_defaults(func=cmd_config)

    doc = sub.add_parser("doctor", help="check that ffmpeg, Deno and yt-dlp are installed")
    doc.set_defaults(func=cmd_doctor)
    return p


START = """#!/bin/zsh
# TrackDigger: starts everything. Quit TrackDigger (Ctrl+C) or close this window to stop it all.
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
cd "$HOME"
REPO=https://github.com/AlexRAtrio/trackdigger
latest=$(git ls-remote "$REPO" HEAD 2>/dev/null | cut -f1)
saved=$(cat "$HOME/.trackdigger-installed" 2>/dev/null)
if [ -n "$latest" ] && [ "$latest" != "$saved" ]; then
  echo "Updating TrackDigger..."
  if uv tool install --reinstall --refresh --python-preference only-managed --python 3.12 \\
      "git+$REPO" >/dev/null 2>&1; then
    echo "$latest" > "$HOME/.trackdigger-installed"
  else
    echo "(update skipped)"
  fi
fi
exec trackdigger
"""

# The app only opens Terminal and runs start.command in it.
APP_EXEC = """#!/bin/zsh
DIR="$(cd "$(dirname "$0")/.." && pwd)"
osascript -e 'tell application "Terminal" to activate' \\
  -e "tell application \\"Terminal\\" to do script \\"'$DIR/Resources/start.command'\\""
"""

INFO_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>TrackDigger</string>
<key>CFBundleDisplayName</key><string>TrackDigger</string>
<key>CFBundleIdentifier</key><string>app.trackdigger.launcher</string>
<key>CFBundleExecutable</key><string>TrackDigger</string>
<key>CFBundleIconFile</key><string>TrackDigger</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleVersion</key><string>1</string>
<key>LSUIElement</key><false/>
</dict></plist>
"""


def _make_icns(png: Path, dest: Path) -> bool:
    """Build an .icns from the logo with macOS's own sips and iconutil."""
    import subprocess
    import tempfile

    if not (shutil.which("sips") and shutil.which("iconutil")):
        return False
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "TrackDigger.iconset"
        iconset.mkdir()
        for size in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                out = iconset / f"icon_{size}x{size}{'@2x' if scale == 2 else ''}.png"
                px = str(size * scale)
                subprocess.run(
                    ["sips", "-z", px, px, str(png), "--out", str(out)],
                    check=True,
                    capture_output=True,
                )
        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(dest)],
            check=True,
            capture_output=True,
        )
    return True


def cmd_launcher(args, settings) -> int:
    import os
    import stat

    folder = Path(args.folder).expanduser() if args.folder else Path.home() / "Desktop"
    app = folder / "TrackDigger.app"
    if app.exists():
        shutil.rmtree(app)
    macos, res = app / "Contents" / "MacOS", app / "Contents" / "Resources"
    macos.mkdir(parents=True)
    res.mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_text(INFO_PLIST, encoding="utf-8")
    for path, text in ((macos / "TrackDigger", APP_EXEC), (res / "start.command", START)):
        path.write_text(text, encoding="utf-8")
        os.chmod(path, path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    logo = Path(__file__).parent / "web" / "static" / "app-icon.png"
    try:
        icon = _make_icns(logo, res / "TrackDigger.icns")
    except (OSError, subprocess.SubprocessError):
        icon = False
    old = folder / "TrackDigger.command"
    if old.exists():
        old.unlink()  # the first version of the launcher, replaced by the app
    print(f"Made {app}{'' if icon else ' (without the logo: sips/iconutil not found)'}.")
    print("Double-click it to start TrackDigger. Ctrl+C or closing its Terminal window stops it.")
    print("The first time, macOS may say it can't verify it: right-click it, choose Open.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0].split("=")[0] in ("--no-browser", "--no-mcp", "--host", "--port"):
        argv.insert(0, "ui")  # `trackdigger --no-browser` means `trackdigger ui --no-browser`
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    if not args.command:
        args = parser.parse_args(["ui", *argv])
    return args.func(args, load_settings())


if __name__ == "__main__":
    raise SystemExit(main())
