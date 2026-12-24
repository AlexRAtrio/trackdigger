"""Local web UI: add playlists, run syncs, review matches and mark cuts on a waveform.

It binds to 127.0.0.1 by default and has no accounts: it is meant to run on your own computer.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import secrets
import signal
import threading
import time
import webbrowser
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from .. import __version__, ai, artistpics, discovery, funnel, importer, library, replace, tidy
from ..config import Settings, save_settings
from ..db import now
from ..phonesync import (
    Status,
    Syncthing,
    SyncthingError,
    install_hint,
)
from ..pipeline import Engine, Job
from ..ytauth import AuthError, client_credentials, credential_paths

HERE = Path(__file__).parent
BROWSERS = ["", "chrome", "firefox", "safari", "edge", "brave", "chromium", "opera", "vivaldi"]


REFILE_VERSION = 5  # bump to re-file the library once more after an update
MIX_RECHECK_VERSION = 1  # bump to look again at mixes cut only at silences
SMALL_FIX_VERSION = 2  # bump to have Claude re-check one-song artists once more


def create_app(
    settings: Settings,
    engine: Engine | None = None,
    syncthing: Syncthing | None = None,
    with_mcp: bool = False,
) -> FastAPI:
    engine = engine or Engine(settings)
    token = settings.mcp_token
    mcp_app = _mcp_app(engine, token) if with_mcp else None
    secret_path = f"/mcp/{token}" if token else None

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        if mcp_app is None:
            yield
        else:  # the MCP session manager lives as long as the web UI
            async with mcp_app.router.lifespan_context(mcp_app):
                yield

    app = FastAPI(
        title="TrackDigger", version=__version__, docs_url=None, redoc_url=None, lifespan=lifespan
    )
    app.state.mcp_on = mcp_app is not None
    app.state.engine = engine
    if mcp_app is not None:
        app.router.routes.extend(mcp_app.routes)  # /mcp, and /mcp/<token> for outside
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals["version"] = __version__
    templates.env.filters["mmss"] = _mmss
    templates.env.filters["clean"] = _clean
    holder = {"engine": engine, "syncthing": syncthing}

    @app.middleware("http")
    async def only_the_secret_mcp_link_from_outside(request: Request, call_next):
        # The web UI has no accounts, so it must never answer the internet. A request that came
        # through a tunnel (Tailscale Funnel, ngrok...) or names another host only gets the
        # MCP tools, and only at the secret path.
        path = request.url.path.rstrip("/")
        report_path = f"{secret_path}/report" if secret_path else None
        if secret_path and request.url.path != secret_path and path.endswith(secret_path):
            request.scope["path"] = path = secret_path  # a tunnel that keeps its mount path
        elif report_path and request.url.path != report_path and path.endswith(report_path):
            request.scope["path"] = path = report_path
        if _from_outside(request) and (
            secret_path is None or path not in (secret_path, report_path)
        ):
            return Response("Not found", status_code=404)
        return await call_next(request)

    @app.middleware("http")
    async def hide_parked_features(request: Request, call_next):
        if not holder["engine"].settings.show_recommendations and request.url.path.startswith(
            "/recommendations"
        ):
            return RedirectResponse("/", status_code=303)
        return await call_next(request)

    def eng() -> Engine:
        return holder["engine"]

    def page(request: Request, name: str, **ctx) -> HTMLResponse:
        e = eng()
        ctx.setdefault("counts", e.state.counts())
        ctx.setdefault("job", e.job)
        ctx.setdefault("discover_n", len(discovery.pending(e)))
        return templates.TemplateResponse(request, name, {"settings": e.settings, **ctx})

    # dashboard -------------------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        e = eng()
        return page(
            request,
            "home.html",
            playlists=e.state.playlists(),
            removed=e.state.removed_from_playlists(),
            failed=e.state.tracks(status="failed"),
        )

    @app.post("/playlists")
    def add_playlist(url: str = Form(...)):
        if url.strip():
            eng().add_playlist(url)
        return RedirectResponse("/", status_code=303)

    @app.post("/playlists/{playlist_id}/delete")
    def remove_playlist(playlist_id: int):
        eng().remove_playlist(playlist_id)
        return RedirectResponse("/", status_code=303)

    @app.post("/failed/clear")
    def clear_failed():
        eng().clear_failed()
        return RedirectResponse("/", status_code=303)

    @app.post("/track/{video_id}/forget")
    def forget(video_id: str, delete_file: bool = Form(False), back: str = Form("/")):
        eng().forget(video_id, delete_file=delete_file)
        return RedirectResponse(_local(back), status_code=303)

    @app.post("/track/{video_id}/skip")
    def skip(video_id: str, back: str = Form("/")):
        eng().skip(video_id)
        return RedirectResponse(_local(back), status_code=303)

    @app.post("/track/{video_id}/unskip")
    def unskip(video_id: str):
        eng().unskip(video_id)
        return RedirectResponse("/library", status_code=303)

    @app.post("/track/{video_id}/suggestions/{action}")
    def suggestions(video_id: str, action: str, back: str = Form("/review")):
        e = eng()
        if action == "apply":
            e.apply_suggestions(video_id)
        elif action == "dismiss":
            e.dismiss_suggestions(video_id)
        else:
            raise HTTPException(404)
        return RedirectResponse(_local(back), status_code=303)

    @app.post("/run", response_class=HTMLResponse)
    def run(request: Request, playlist_id: int | None = Form(None)):
        e = eng()
        if not e.job.running:
            ids = [playlist_id] if playlist_id else None
            job = e.job = Job(running=True)  # visible (and pausable) before the thread starts
            threading.Thread(target=_safe_run, args=(e, ids, job), daemon=True).start()
        return templates.TemplateResponse(request, "_job.html", {"job": e.job})

    @app.post("/job/{action}", response_class=HTMLResponse)
    def job_control(request: Request, action: str):
        e = eng()
        if action == "pause":
            e.job.pause()
        elif action == "resume":
            e.job.resume()
        elif action == "stop":
            e.job.stop()
        else:
            raise HTTPException(404)
        return templates.TemplateResponse(
            request, "_job.html", {"job": e.job, "counts": e.state.counts()}
        )

    @app.get("/job", response_class=HTMLResponse)
    def job(request: Request, poll: int = 0):
        e = eng()
        response = templates.TemplateResponse(
            request, "_job.html", {"job": e.job, "counts": e.state.counts()}
        )
        if poll and not e.job.running:
            # The run just ended: reload the page so every number on it is current.
            response.headers["HX-Refresh"] = "true"
        return response

    # review and library ----------------------------------------------------------------

    @app.get("/review", response_class=HTMLResponse)
    def review(request: Request):
        e = eng()
        return page(
            request,
            "review.html",
            tracks=e.state.tracks(status=("review", "approved")),
            suggested=e.state.with_suggestions(),
            lost=replace.to_check(e),
            mixes=[
                {**m, "track": e.state.get(m["video_id"])} for m in e.state.mixes(status="review")
            ],
            recheck=dict(RECHECK),
            ai_ready=e.ai.configured,
        )

    @app.post("/review/file-all", response_class=HTMLResponse)
    def review_file_all(request: Request):
        e = eng()
        if not e.job.running:
            job = e.job = Job(running=True)
            threading.Thread(target=_safe_file_all, args=(e, job), daemon=True).start()
        return templates.TemplateResponse(request, "_job.html", {"job": e.job})

    @app.post("/replace/{video_id}")
    def replace_choose(video_id: str, chosen: str = Form("")):
        """Use another upload of a song whose video is gone (empty: none of them fit)."""
        e = eng()
        if replace.get(e, video_id) is None:
            raise HTTPException(404)
        replace.choose(e, video_id, chosen or None)
        if chosen and not e.job.running:
            t = e.state.get(video_id)
            job = e.job = Job(running=True)
            threading.Thread(target=_safe_fetch, args=(e, [t], job), daemon=True).start()
        return RedirectResponse("/review#lost", status_code=303)

    # mixes -----------------------------------------------------------------------------

    @app.get("/mix/{video_id}", response_class=HTMLResponse)
    def mix_page(request: Request, video_id: str):
        e = eng()
        mix = e.state.get_mix(video_id)
        if not mix:
            raise HTTPException(404)
        return page(request, "mix.html", t=e.state.get(video_id), mix=mix)

    @app.post("/mix/{video_id}/split")
    async def mix_split(request: Request, video_id: str):
        e = eng()
        if e.job.running:
            raise HTTPException(409, "Wait for the current run to finish")
        form = await request.form()
        try:
            parts = json.loads(form.get("parts") or "[]")
            made = e.split_mix(video_id, parts)
        except (ValueError, KeyError) as err:
            return RedirectResponse(f"/mix/{video_id}?error={quote(str(err))}", status_code=303)
        unnamed = sum(1 for t in made if t.status == "review")
        return RedirectResponse("/review" if unnamed else "/library", status_code=303)

    @app.post("/mix/{video_id}/redetect")
    def mix_redetect(video_id: str):
        e = eng()
        if e.job.running:
            raise HTTPException(409, "Wait for the current run to finish")
        try:
            e.redetect_mix(video_id)
        except Exception as err:  # noqa: BLE001
            return RedirectResponse(f"/mix/{video_id}?error={quote(str(err))}", status_code=303)
        return RedirectResponse(f"/mix/{video_id}", status_code=303)

    @app.post("/mix/{video_id}/unsplit")
    def mix_unsplit(video_id: str):
        """Undo a split: the parts go to the trash, the recording is kept as one song."""
        e = eng()
        if e.job.running:
            raise HTTPException(409, "Wait for the current run to finish")
        t = e.unsplit_mix(video_id)
        return RedirectResponse(f"/track/{t.video_id}", status_code=303)

    @app.post("/mix/{video_id}/keep")
    def mix_keep(video_id: str):
        e = eng()
        if e.job.running:
            raise HTTPException(409, "Wait for the current run to finish")
        e.keep_mix_whole(video_id)
        return RedirectResponse("/review", status_code=303)

    @app.get("/library", response_class=HTMLResponse)
    def library_view(request: Request):
        e = eng()
        tracks = sorted(
            e.state.tracks(status="written"),
            key=lambda t: (
                library.artist_order(library.listed_artist(t.artist, t.album_artist)),
                t.album or "",
                t.track_no or 0,
                t.title or "",
            ),
        )
        from ..metadata.recs import GENRES
        from ..titles import normalize

        by_artist = e.state.artist_genres()
        genre_of: dict[str, str] = {}
        genre_counts: dict[str, int] = {}
        listed_as: dict[str, str] = {}
        artists: dict[str, int] = {}
        albums: dict[tuple[str, str], dict] = {}
        for t in tracks:
            g = t.genre or by_artist.get(normalize(t.artist)) or ""
            genre_of[t.video_id] = g
            if g:
                genre_counts[g] = genre_counts.get(g, 0) + 1
            name = listed_as[t.video_id] = library.listed_artist(t.artist, t.album_artist)
            artists[name] = artists.get(name, 0) + 1
            a = albums.setdefault(
                (name, t.album or "Singles"),
                {"artist": name, "album": t.album or "Singles", "year": None, "count": 0},
            )
            a["count"] += 1
            a["year"] = a["year"] or t.year
            a.setdefault("cover_id", t.video_id)
        skipped = e.state.tracks(status="skipped")
        return page(
            request,
            "library.html",
            tracks=tracks,
            skipped=skipped,
            artists=sorted(artists.items(), key=lambda kv: library.artist_order(kv[0])),
            listed_as=listed_as,
            various_name=library.VARIOUS_LISTED,
            genre_of=genre_of,
            genres=[(g, genre_counts[g]) for g in GENRES if g in genre_counts],
            no_genre=len(tracks) - sum(genre_counts.values()),
            various=sorted(
                (a["album"], a["count"])
                for a in albums.values()
                if a["artist"] == library.VARIOUS_LISTED
            ),
            albums=sorted(
                albums.values(),
                key=lambda a: (
                    library.artist_order(a["artist"]),
                    a["album"] == "Singles",
                    a["album"].lower(),
                ),
            ),
            q=request.query_params.get("q", ""),
        )

    def _library_file(video_id: str) -> Path:
        e = eng()
        try:
            t = e.state.get(video_id)
        except KeyError as err:
            raise HTTPException(404) from err
        path = Path(t.output_path or "")
        library_root = Path(e.settings.library).resolve()
        if not t.output_path or not path.is_file() or library_root not in path.resolve().parents:
            raise HTTPException(404, "Not in the library")
        return path

    @app.get("/library/file/{video_id}")
    def library_file(video_id: str):
        return FileResponse(_library_file(video_id), media_type="audio/mpeg")

    @app.get("/library/cover/{video_id}")
    def library_cover(video_id: str):
        path = _library_file(video_id)
        data = library.read_cover(path)
        if data:
            return Response(data, media_type="image/jpeg", headers={"Cache-Control": "max-age=300"})
        folder = path.parent / "cover.jpg"
        if folder.is_file():
            return FileResponse(folder, media_type="image/jpeg")
        return FileResponse(HERE / "static" / "mark.png", media_type="image/png")

    @app.get("/track/{video_id}", response_class=HTMLResponse)
    def track_page(request: Request, video_id: str):
        try:
            t = eng().state.get(video_id)
        except KeyError as err:
            raise HTTPException(404) from err
        from ..metadata.recs import GENRES
        from ..titles import normalize

        by_artist = eng().state.artist_genres().get(normalize(t.artist), "")
        return page(
            request,
            "track.html",
            t=t,
            cuts_json=json.dumps(t.cuts),
            genres=GENRES,
            artist_genre=by_artist,
            ai_fixes=eng().state.ai_fixes(video_id),
        )

    @app.post("/track/{video_id}/undo-ai/{fix_id}")
    def undo_ai_fix(video_id: str, fix_id: int):
        """Put back the name and genre the song had before the AI check changed them."""
        e = eng()
        fix = next((f for f in e.state.ai_fixes(video_id) if f["id"] == fix_id), None)
        if not fix:
            raise HTTPException(404)
        b = fix["before"]
        fields = {"artist": b.get("artist") or "", "title": b.get("title") or ""}
        if "genre" in b:  # a renamed mix part has no genre change to undo
            fields["genre"] = b.get("genre") or ""
        t = e.update(video_id, fields=fields)
        e.state.undo_ai_fix(fix_id)
        if t.status == "written":
            e.regroup(only={video_id})
        return RedirectResponse(f"/track/{video_id}", status_code=303)

    @app.post("/track/{video_id}")
    async def track_save(request: Request, video_id: str):
        form = await request.form()
        action = form.get("action", "save")
        e = eng()
        came_from_library = e.state.get(video_id).status == "written"
        fields = {
            k: form.get(k)
            for k in (
                "artist",
                "title",
                "album",
                "album_artist",
                "year",
                "track_no",
                "cover_url",
                "genre",
            )
            if k in form
        }
        cuts = json.loads(form.get("cuts") or "[]")
        if action == "candidate":
            e.update(video_id, candidate=int(form["candidate"]), cuts=cuts)
        elif action == "research":
            e.update(video_id, cuts=cuts)
            e.rematch(video_id, form.get("artist"), form.get("title") or "")
        elif action == "dismiss":
            e.update(video_id, cuts=cuts)
            e.dismiss_suggestions(video_id)
        elif action == "review":
            e.update(video_id, fields=fields, cuts=cuts)
            e.send_to_review(video_id)
            return RedirectResponse("/review", status_code=303)
        elif action == "skip":
            e.skip(video_id)
            return RedirectResponse("/review", status_code=303)
        else:
            e.update(video_id, fields=fields, cuts=cuts)
            if action == "approve":
                e.dismiss_suggestions(video_id)  # seen and decided on
                t = e.approve(video_id)
                if t.status == "written":
                    if came_from_library:
                        return RedirectResponse("/library", status_code=303)
                    return RedirectResponse(_next_review(e, video_id), status_code=303)
        return RedirectResponse(f"/track/{video_id}", status_code=303)

    @app.post("/track/{video_id}/retry")
    def retry(video_id: str):
        e = eng()
        t = e.state.get(video_id)
        t.status = "new"
        e.state.save(t)
        threading.Thread(target=_safe_process, args=(e, t), daemon=True).start()
        return RedirectResponse("/", status_code=303)

    @app.get("/audio/{video_id}")
    def audio_file(video_id: str):
        t = eng().state.get(video_id)
        if not t.source_path or not Path(t.source_path).exists():
            raise HTTPException(404, "Audio not downloaded yet")
        return FileResponse(t.source_path)

    # import ------------------------------------------------------------------------------

    def import_context(folder: str = "", preview: dict | None = None, error: str = "") -> dict:
        return {"folder": folder, "preview": preview, "error": error}

    @app.get("/import", response_class=HTMLResponse)
    def import_page(request: Request):
        return page(request, "import.html", **import_context())

    @app.post("/import/preview", response_class=HTMLResponse)
    def import_preview(request: Request, folder: str = Form(...)):
        path = Path(folder.strip()).expanduser()
        if not path.is_dir():
            return page(request, "import.html", **import_context(folder, error="Not a folder."))
        entries = eng().import_preview(path)
        kinds = {k: [e for e in entries if e.kind == k] for k in ("artist", "mix", "review")}
        kinds["duplicate"] = [e for e in entries if e.kind == "duplicate"]
        mixes: dict[str, list] = {}
        for e in kinds["mix"]:
            mixes.setdefault(importer.folder_key(e), []).append(e)
        summary = {
            "total": len(entries),
            "convert": sum(1 for e in entries if e.convert and e.kind != "duplicate"),
            "kinds": kinds,
            "artists": len({e.artist for e in kinds["artist"]}),
            "dest": importer.destination,
            "root": path,
            "mixes": list(mixes.items()),
        }
        return page(request, "import.html", **import_context(folder, preview=summary))

    @app.post("/import/run", response_class=HTMLResponse)
    async def import_run(request: Request):
        form = await request.form()
        folder = str(form.get("folder", ""))
        path = Path(folder.strip()).expanduser()
        e = eng()
        if not path.is_dir():
            return page(request, "import.html", **import_context(folder, error="Not a folder."))
        keep = {str(v) for v in form.getlist("keep")}
        artists = {
            str(form.get(f"folder_{i}")): str(form.get(f"name_{i}", ""))
            for i in (str(v) for v in form.getlist("own"))
        }
        if not e.job.running:
            job = e.job = Job(running=True)
            threading.Thread(
                target=_safe_import, args=(e, path, job, keep, artists), daemon=True
            ).start()
        return page(request, "import.html", **import_context(folder))

    # recommendations -------------------------------------------------------------------

    def recs_context() -> dict:
        e = eng()
        playlists = {p.id: p.title or p.url for p in e.state.playlists()}
        proposed = e.state.recommendations(status="proposed")
        groups: dict[tuple, dict] = {}
        for r in proposed:
            if r["kind"] == "similar":
                continue
            key = (r["kind"], r["artist"], r["album"] if r["kind"] == "album" else "")
            g = groups.setdefault(
                key,
                {
                    "kind": r["kind"],
                    "artist": r["artist"],
                    "album": r["album"] if r["kind"] == "album" else None,
                    "reason": r["reason"] if r["kind"] == "album" else r["reason"],
                    "items": [],
                },
            )
            g["items"].append(r)
        genres = e.state.artist_genres()
        from ..titles import normalize

        for g in groups.values():
            g["genre"] = genres.get(normalize(g["artist"]), "Other")
        ordered = sorted(groups.values(), key=lambda g: (g["genre"] == "Other", g["genre"]))
        statuses = e.state.recommendations()
        counts: dict[str, int] = {}
        for r in statuses:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        return {
            "groups": ordered,
            "genres": e.recs.genre_summary(),
            "waiting_similar": [r for r in proposed if r["kind"] == "similar"],
            "in_trial": [
                {**r, "playlist": playlists.get(r["playlist_id"], "")}
                for r in statuses
                if r["status"] == "in_trial"
            ],
            "approved": [r for r in statuses if r["status"] == "approved"],
            "rec_counts": counts,
            "yt_configured": e.auth.configured,
            "yt_credentials": client_credentials(e.settings)[2],
            "yt_credential_paths": [str(p) for p in credential_paths()],
            "yt_connected": e.auth.connected,
            "yt_error": e.auth.login_error,
            "yt_logging_in": e.auth.logging_in,
        }

    @app.get("/recommendations", response_class=HTMLResponse)
    def recommendations(request: Request):
        return page(request, "recommendations.html", **recs_context())

    @app.post("/recommendations/find", response_class=HTMLResponse)
    def recommendations_find(request: Request, genre: Annotated[str, Form()] = ""):
        e = eng()
        if not e.job.running:
            job = e.job = Job(running=True)
            threading.Thread(
                target=_safe_recommend, args=(e, job, genre or None), daemon=True
            ).start()
        return templates.TemplateResponse(request, "_job.html", {"job": e.job})

    @app.post("/recommendations/genres", response_class=HTMLResponse)
    def recommendations_genres(request: Request):
        e = eng()
        if not e.job.running:
            job = e.job = Job(running=True)
            threading.Thread(target=_safe_genres, args=(e, job), daemon=True).start()
        return templates.TemplateResponse(request, "_job.html", {"job": e.job})

    @app.post("/recommendations/act")
    def recommendations_act(
        action: str = Form(...), ids: Annotated[list[int] | None, Form()] = None
    ):
        e = eng()
        ids = ids or []
        if action == "approve":
            e.state.set_recommendations(ids, "approved", only_from=("proposed", "not_found"))
        elif action == "reject":
            e.state.set_recommendations(
                ids, "rejected", only_from=("proposed", "approved", "in_trial", "not_found")
            )
        else:
            raise HTTPException(400)
        return RedirectResponse("/recommendations", status_code=303)

    # tidy with AI ------------------------------------------------------------------------

    @app.get("/tidy", response_class=HTMLResponse)
    def tidy_page(request: Request):
        e = eng()
        if not e.job.running:
            tidy.prune(e)
        return page(
            request,
            "tidy.html",
            proposals=e.state.ai_proposals(status="proposed"),
            ai_ready=e.ai.configured,
            ai_source=e.ai.source(),
            ai_model=e.ai.model,
            env_path=str(ai.config_env()),
        )

    def _other_groups() -> list[dict]:
        groups: dict[str, list] = {}
        e = eng()
        for t in e.state.tracks(status="written"):
            if (e._genre(t) or "Other") == "Other" and t.artist != tidy.VARIOUS:
                groups.setdefault(t.artist or "Unknown Artist", []).append(t)
        return sorted(
            (
                {
                    "artist": a,
                    "count": len(ts),
                    "titles": ", ".join((t.title or t.yt_title or "?") for t in ts[:3]),
                }
                for a, ts in groups.items()
            ),
            key=lambda g: (-g["count"], g["artist"].lower()),
        )

    @app.get("/genres/ask", response_class=HTMLResponse)
    def genres_ask(request: Request):
        from ..metadata.recs import GENRES

        return page(
            request,
            "genres_ask.html",
            groups=_other_groups(),
            genres=[g for g in GENRES if g != "Other"],
        )

    @app.post("/genres/ask")
    async def genres_answer(request: Request):
        form = await request.form(max_fields=100_000)
        e = eng()
        todo = {k[2:]: v for k, v in form.items() if k.startswith("g:") and v}
        if not todo or e.job.running:
            return RedirectResponse("/genres/ask", status_code=303)
        from ..metadata.recs import GENRES

        e.state.backup("before-genres", min_age=60)
        done = 0
        for t in e.state.tracks(status="written"):
            name = t.artist or "Unknown Artist"
            genre = todo.get(name)
            if genre in GENRES and (e._genre(t) or "Other") == "Other":
                e.update(t.video_id, fields={"genre": genre})
                done += 1
        for name, genre in todo.items():
            if genre in GENRES:
                e.state.set_artist_genre(name, genre)
        await run_in_threadpool(e.regroup, None)
        return RedirectResponse(
            f"/genres/ask?done={quote(f'{done} songs updated')}", status_code=303
        )

    @app.post("/tidy/run", response_class=HTMLResponse)
    def tidy_run(request: Request):
        e = eng()
        if not e.job.running:
            job = e.job = Job(running=True)
            threading.Thread(target=_safe_tidy, args=(e, job), daemon=True).start()
        return templates.TemplateResponse(request, "_job.html", {"job": e.job})

    @app.post("/tidy/small", response_class=HTMLResponse)
    def tidy_small(request: Request):
        e = eng()
        if not e.job.running:
            job = e.job = Job(running=True)

            def go() -> None:
                try:
                    e.fix_small_artists(job)
                except RuntimeError as err:
                    job.say(str(err))
                    job.running = False

            threading.Thread(target=go, daemon=True).start()
        return templates.TemplateResponse(request, "_job.html", {"job": e.job})

    @app.post("/settings/key")
    def save_api_key(anthropic_key: str = Form(""), back: str = Form("/settings")):
        """Paste the Anthropic key in the app: it goes into the settings folder's .env."""
        key = "".join(anthropic_key.split())
        if key:
            ai.save_key("ANTHROPIC_API_KEY", key)
        target = back if back in {"/settings", "/tidy"} else "/settings"
        return RedirectResponse(f"{target}?saved=1", status_code=303)

    @app.post("/tidy/act")
    async def tidy_act(request: Request):
        # thousands of ticked proposals: lift the form parser's 1,000-field limit
        form = await request.form(max_fields=100_000)
        ids = [int(i) for i in form.getlist("ids") if str(i).isdigit()]
        action = str(form.get("action") or "")
        return await run_in_threadpool(_tidy_act, ids, action)

    def _tidy_act(ids: list[int], action: str):
        e = eng()
        if not ids:
            return RedirectResponse("/tidy", status_code=303)
        if action == "reject":
            e.state.set_ai_status(ids, "rejected")
            return RedirectResponse("/tidy", status_code=303)
        if e.job.running:
            return RedirectResponse(
                f"/tidy?error={quote('A run is in progress. Try again when it has finished.')}",
                status_code=303,
            )
        result = tidy.apply(e, list(ids))
        msg = f"Applied {result['applied']}"
        if result["skipped"]:
            from collections import Counter

            wanted = set(ids)
            why = Counter(
                p["note"] or "no reason given"
                for p in e.state.ai_proposals(status="skipped")
                if p["id"] in wanted
            )
            msg += f", skipped {result['skipped']}: " + "; ".join(
                f"{n} × {reason}" for reason, n in why.most_common()
            )
        return RedirectResponse(f"/tidy?done={quote(msg)}", status_code=303)

    @app.post("/recommendations/connect")
    def youtube_connect(request: Request):
        try:
            url = eng().auth.start_login(str(request.base_url) + "recommendations")
        except AuthError as err:
            return RedirectResponse(f"/recommendations?error={quote(str(err))}", status_code=303)
        return RedirectResponse(url, status_code=303)

    @app.post("/recommendations/disconnect")
    def youtube_disconnect():
        eng().auth.disconnect()
        return RedirectResponse("/recommendations", status_code=303)

    # phone sync ------------------------------------------------------------------------

    def sync_client() -> Syncthing | None:
        return holder["syncthing"] or Syncthing.discover()

    def phone_context() -> dict:
        st = sync_client()
        if st is None:
            status = Status("not_installed")
        else:
            status = st.status(eng().library)
            if status.state == "error":
                status.state = "not_running"
        qr = ""
        if status.my_id:
            import segno

            qr = segno.make(status.my_id, error="m").svg_inline(scale=5, dark="#e9e7ff", light=None)
        return {"sync": status, "qr": qr, "install_hint": install_hint()}

    @app.get("/phone", response_class=HTMLResponse)
    def phone(request: Request):
        return page(
            request,
            "phone.html",
            reports=eng().state.phone_reports(),
            artist_pictures=len(artistpics.existing(eng())),
            artist_count=len(artistpics.artists(eng())),
            **phone_context(),
        )

    # YouTube discovery: new playlists and new songs, always asked first ----------------

    @app.get("/alive")
    def alive():
        """Every open TrackDigger page calls this, so the Dock icon knows a tab exists."""
        app.state.tab_seen = time.time()
        return {"ok": True, "version": __version__}

    @app.post("/quit", response_class=HTMLResponse)
    def quit_everything():
        """The Quit button: stop the server (and with it the menu-bar app and the Funnel)."""
        print(f"{now()} Quit pressed on the TrackDigger page", flush=True)
        threading.Timer(0.5, lambda: os.kill(os.getpid(), signal.SIGINT)).start()
        return HTMLResponse(
            "<body style='background:#0b0820;color:#fff;font:22px system-ui;display:grid;"
            "place-items:center;height:100vh'><div>TrackDigger has stopped. "
            "You can close this tab.</div>"
        )

    @app.get("/discover", response_class=HTMLResponse)
    def discover(request: Request):
        return page(
            request,
            "discover.html",
            questions=discovery.pending(eng()),
            queued=[eng().state.get_playlist(i) for i in discovery.queued(eng())],
            watch=WATCH,
            watching=eng().settings.watch_youtube and bool(eng().settings.cookies_spec()),
        )

    @app.get("/discover/recent", response_class=HTMLResponse)
    def discover_recent(request: Request):
        e = eng()
        since = (datetime.now(UTC) - timedelta(hours=12)).isoformat(timespec="seconds")
        rows = []
        for t in e.state.recent_tracks(since):
            where = None
            if t.output_path:
                try:
                    where = str(Path(t.output_path).relative_to(e.library).parent)
                except ValueError:
                    where = t.output_path
            rows.append({"t": t, "where": where})
        return page(request, "_recent.html", rows=rows)

    @app.get("/discover/pending.json")
    def discover_pending():
        return {
            "questions": discovery.pending(eng()),
            "error": WATCH.get("error"),
            "busy": bool(eng().job.running),  # the app waits with updates while a job runs
            # background tabs are slowed down by the browser to about one call a minute
            "tab_open": time.time() - getattr(app.state, "tab_seen", 0) < 150,
        }

    @app.post("/discover/answer")
    def discover_answer(
        request: Request,
        kind: str = Form(...),
        ident: str = Form(...),
        choice: str = Form(...),
        back: str = Form("/discover"),
    ):
        e = eng()
        try:
            playlist_id = discovery.answer(e, kind, ident, choice)
        except KeyError:  # already answered (another tab, the menu-bar pop-up): nothing to do
            playlist_id = None
        except ValueError:
            raise HTTPException(400) from None
        if playlist_id is not None:
            _start_queued(e)  # now, or as soon as the sync that is running has finished
        if "application/json" in request.headers.get("accept", ""):
            return {"ok": True}
        return RedirectResponse(_local(back), status_code=303)

    @app.post("/discover/scan")
    def discover_scan():
        if not WATCH.get("checking"):
            WATCH["checking"] = True  # shown at once; the check itself takes a minute or two
            threading.Thread(target=_scan_youtube, args=(eng(),), daemon=True).start()
        return RedirectResponse("/discover", status_code=303)

    @app.post("/phone/reports/{report_id}")
    def phone_report_status(report_id: int, status: str = Form("done")):
        eng().state.set_phone_report_status(report_id, "done" if status == "done" else "open")
        return RedirectResponse("/phone#reports", status_code=303)

    if token:

        @app.post(f"/mcp/{token}/report")
        async def phone_report(request: Request):
            """The Android app's "Report a problem" (stored here for you and Claude to see) and
            "Send to Review"."""
            try:
                body = await request.json()
            except ValueError:
                raise HTTPException(400, "Expected JSON") from None
            if body.get("kind") == "review":
                # "Send to Review" from the phone: the same as the button on the Library page.
                try:
                    eng().send_to_review(str(body.get("song") or ""))
                except KeyError:
                    return {"ok": True, "found": False}  # forgotten since; don't retry forever
                return {"ok": True, "found": True}
            text = str(body.get("text") or "").strip()[:4000]
            if not text:
                raise HTTPException(400, "Empty report")
            context = body.get("context") if isinstance(body.get("context"), dict) else {}
            key = str(body.get("id") or "")[:80] or None
            eng().state.add_phone_report(key or text[:80], text, context, body.get("at"))
            return {"ok": True}

    @app.get("/phone/status", response_class=HTMLResponse)
    def phone_status(request: Request):
        return page(request, "_phone_status.html", **phone_context())

    def _phone_action(fn) -> RedirectResponse:
        try:
            st = sync_client()
            if st is None:
                raise SyncthingError("Syncthing isn't installed.")
            fn(st)
        except SyncthingError as err:
            return RedirectResponse(f"/phone?error={quote(str(err))}", status_code=303)
        return RedirectResponse("/phone", status_code=303)

    @app.post("/phone/setup")
    def phone_setup():
        return _phone_action(lambda st: st.ensure_folder(eng().library))

    @app.post("/phone/accept")
    def phone_accept(device_id: str = Form(...), name: str = Form("")):
        return _phone_action(lambda st: st.add_phone(eng().library, device_id, name))

    @app.post("/phone/remove")
    def phone_remove(device_id: str = Form(...)):
        return _phone_action(lambda st: st.remove_phone(eng().library, device_id))

    # settings --------------------------------------------------------------------------

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request):
        e = eng()
        token = e.settings.mcp_token
        return page(
            request,
            "settings.html",
            browsers=BROWSERS,
            mcp_on=bool(token) and app.state.mcp_on,
            mcp_local=f"{request.base_url}mcp",
            mcp_url=mcp_public_url(e.settings) if token else "",
            funnel=f"tailscale funnel --bg --set-path /mcp/{token} "
            f"{request.base_url}mcp/{token}".replace("localhost", "127.0.0.1"),
        )

    @app.post("/settings")
    def settings_save(
        library_dir: str = Form(...),
        cookies_browser: str = Form(""),
        cookies_profile: str = Form(""),
        auto_approve: float = Form(0.85),
        min_album_songs: int = Form(2),
        small_artist_songs: int = Form(3),
        parallel_downloads: int = Form(4),
        suggest_silence: bool = Form(False),
        suggest_sponsorblock: bool = Form(False),
        lastfm_key: str | None = Form(None),
    ):
        e = eng()
        if e.job.running:
            raise HTTPException(409, "Wait for the current run to finish")
        s = e.settings
        library_changed = Path(library_dir).expanduser() != s.library
        s.library_dir = library_dir.strip()
        s.cookies_browser = cookies_browser.strip()
        s.cookies_profile = cookies_profile.strip()
        s.auto_approve = min(max(auto_approve, 0.0), 1.0)
        s.min_album_songs = max(1, min_album_songs)
        s.small_artist_songs = min(max(small_artist_songs, 0), 20)
        s.parallel_downloads = min(max(parallel_downloads, 1), 8)
        s.suggest_silence = suggest_silence
        s.suggest_sponsorblock = suggest_sponsorblock
        if lastfm_key is not None:  # the field is hidden while Recommendations are parked
            s.lastfm_key = lastfm_key.strip()
        save_settings(s)
        if library_changed:
            e.state.close()
            holder["engine"] = Engine(s)
        return RedirectResponse("/settings?saved=1", status_code=303)

    return app


RECHECK = {"running": False, "done": 0, "total": 0}  # shown on the Review page
GONE = ("unavailable", "private", "removed", "terminated", "does not exist")


def _recheck_silence_mixes(engine: Engine) -> None:
    """Mixes whose cut points came only from silences: look for a real track list again
    (on the video, then on other uploads of it). Once per MIX_RECHECK_VERSION."""
    s = engine.settings
    if s.mixes_rechecked >= MIX_RECHECK_VERSION:
        return
    todo = [m for m in engine.state.mixes(status="review") if m["source"] == "silence"]
    RECHECK.update(running=bool(todo), done=0, total=len(todo))
    failed = False
    try:
        for mix in todo:
            vid = mix["video_id"]
            try:
                new = engine.redetect_mix(vid)
                print(f"Mix re-check {vid}: {new['source']}, {len(new['parts'])} parts", flush=True)
            except ValueError:
                print(f"Mix re-check {vid}: still no track list", flush=True)
            except Exception as e:  # noqa: BLE001 - one bad video must not stop the others
                gone = any(w in str(e).lower() for w in GONE)  # a deleted video: nothing to find
                failed = failed or not gone
                print(f"Mix re-check {vid} failed: {e}", flush=True)
            RECHECK["done"] += 1
    finally:
        RECHECK["running"] = False
    if not failed:
        s.mixes_rechecked = MIX_RECHECK_VERSION
        save_settings(s)


def _refile_once(engine: Engine) -> None:
    """Jobs to do once after an update: look again at mixes cut only at silences (at once),
    then re-file the library so artists with only a few songs move into their genre's mix (and
    back out once they have more)."""
    try:
        _recheck_silence_mixes(engine)
    except Exception as e:  # noqa: BLE001
        RECHECK["running"] = False
        print(f"Mix re-check stopped: {e}", flush=True)
    s = engine.settings
    if s.small_fixed < SMALL_FIX_VERSION and engine.ai.configured:
        time.sleep(10)  # let the app finish starting
        job = Job(running=True)
        engine.job = job
        try:
            engine.fix_small_artists(job)
            if not job.finished_ok:
                return  # stopped: it carries on at the next start
            s.small_fixed = SMALL_FIX_VERSION
            s.library_refiled = REFILE_VERSION  # it re-files the library too
            save_settings(s)
        except RuntimeError as e:
            job.running = False
            print(f"Fix small artists skipped: {e}", flush=True)
    if s.library_refiled >= REFILE_VERSION:
        return
    time.sleep(10)  # let the app finish starting
    try:
        engine.refile()
    except RuntimeError:
        return  # a sync is running: try again at the next start
    s.library_refiled = REFILE_VERSION
    save_settings(s)


def _safe_run(engine: Engine, ids: list[int] | None, job: Job) -> None:
    try:
        engine.run(ids, job=job)
    except RuntimeError as e:
        engine.job.say(str(e))
        engine.job.running = False
        return
    if not job.stop_requested:  # a yes from Discover is used up once its playlist has synced
        done = ids if ids is not None else [p.id for p in engine.state.playlists()]
        discovery.downloaded(engine, done)


def _safe_fetch(engine: Engine, tracks: list, job: Job) -> None:
    job.label, job.started_at = "Download", now()
    try:
        engine.fetch(tracks, job)
    except Exception as e:  # noqa: BLE001 - shown in the job box
        job.say(str(e))
    finally:
        job.running = False
        job.finished_at = now()


_QUEUE_LOCK = threading.Lock()


def _start_queued(engine: Engine) -> bool:
    """Download the playlists you said yes to, unless something else is running."""
    with _QUEUE_LOCK:
        if engine.job.running:
            return False
        ids = discovery.queued(engine)
        if not ids:
            return False
        job = engine.job = Job(running=True)
        threading.Thread(target=_safe_run, args=(engine, ids, job), daemon=True).start()
        return True


def _safe_genres(engine: Engine, job: Job) -> None:
    try:
        engine.scan_genres(job)
    except RuntimeError as e:
        engine.job.say(str(e))
        engine.job.running = False


def _safe_file_all(engine: Engine, job: Job) -> None:
    try:
        engine.file_all(job)
    except RuntimeError as e:
        engine.job.say(str(e))
        engine.job.running = False


def _safe_tidy(engine: Engine, job: Job) -> None:
    try:
        engine.ai_tidy(job)
    except RuntimeError as e:
        engine.job.say(str(e))
        engine.job.running = False


def _safe_recommend(engine: Engine, job: Job, genre: str | None = None) -> None:
    try:
        engine.recommend(job, genre)
    except RuntimeError as e:
        engine.job.say(str(e))
        engine.job.running = False


def _safe_import(
    engine: Engine, folder: Path, job: Job, keep: set[str], artists: dict[str, str]
) -> None:
    try:
        engine.import_folder(folder, job, keep=keep, artists=artists)
    except RuntimeError as e:
        engine.job.say(str(e))
        engine.job.running = False


def _safe_process(engine: Engine, track) -> None:
    with contextlib.suppress(Exception):  # the error is recorded on the track
        engine.process(track)


def _next_review(engine: Engine, current: str) -> str:
    for t in engine.state.tracks(status="review"):
        if t.video_id != current:
            return f"/track/{t.video_id}"
    return "/review"


def _local(path: str) -> str:
    """Only redirect within the app."""
    return path if path.startswith("/") and not path.startswith("//") else "/"


def _clean(text: str | None) -> str:
    """Strip terminal colour codes from messages saved by older versions."""
    import re

    return re.sub(r"\x1b?\[[0-9;]*m", "", text or "").removeprefix("ERROR:").strip()


def _mmss(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    m, s = divmod(int(round(seconds)), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _share_library(settings: Settings) -> None:
    """On start, if Syncthing is installed, make sure it shares the library (send only)."""
    with contextlib.suppress(Exception):
        st = Syncthing.discover()
        if st is not None:
            st.ensure_folder(settings.library)


def serve(
    settings: Settings,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    with_mcp: bool = True,
) -> None:
    import uvicorn

    if with_mcp and not settings.mcp_token:
        settings.mcp_token = secrets.token_urlsafe(24)
        save_settings(settings)
    app = create_app(settings, with_mcp=with_mcp)
    threading.Thread(target=_share_library, args=(settings,), daemon=True).start()
    threading.Thread(target=_keep_phone_index, args=(app.state.engine,), daemon=True).start()
    threading.Thread(target=_watch_youtube, args=(app.state.engine,), daemon=True).start()
    threading.Thread(target=_refile_once, args=(app.state.engine,), daemon=True).start()
    url = f"http://{host}:{port}"
    print(f"TrackDigger is running at {url}  (Ctrl+C to stop)")
    if app.state.mcp_on:
        print(f"Claude Code on this computer: http://127.0.0.1:{port}/mcp")
        # the link holds a secret: the log only says where to find it
        print("Claude connector: on (its private link is on the Settings page)")
    if open_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    funnel_token = ""
    if app.state.mcp_on and settings.auto_funnel and settings.mcp_token:
        funnel_token = settings.mcp_token

        def _funnel_on() -> None:  # tailscale can take seconds; don't hold up the web page
            ok = funnel.on(settings.mcp_token, port)
            print(
                "Tailscale Funnel on for the Claude connector and the phone (off when you quit)."
                if ok
                else "Tailscale Funnel not started (is Tailscale installed and signed in?)."
            )

        threading.Thread(target=_funnel_on, daemon=True).start()
    # Closing the Terminal window sends SIGHUP: stop the same way as Ctrl+C, so the Funnel is
    # turned off below.
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, lambda *_: os.kill(os.getpid(), signal.SIGINT))
    try:
        # Claude keeps a stream open to /mcp; without a time limit Ctrl+C would wait forever.
        uvicorn.run(app, host=host, port=port, log_level="warning", timeout_graceful_shutdown=2)
    finally:
        if funnel_token:
            funnel.off(funnel_token)
            print("Tailscale Funnel off. TrackDigger stopped.")


WATCH: dict = {"last": None, "error": None, "fails": {}}


def _scan_youtube(engine: Engine) -> None:
    WATCH["checking"] = True
    try:
        result = discovery.scan(engine)
        error = result["error"]
        # YouTube now and then says a playlist "does not exist" and is fine the next time:
        # only speak up when the same playlist fails twice in a row.
        failed = result.get("failed_playlists") or {}
        fails = WATCH["fails"] = {name: WATCH["fails"].get(name, 0) + 1 for name in failed}
        stuck = [name for name, n in fails.items() if n >= 2]
        if not error and stuck:
            error = f"{stuck[0]}: {failed[stuck[0]]}"
        WATCH["error"] = error
    except Exception as e:  # noqa: BLE001 - shown on the Discover page
        WATCH["error"] = str(e)
    finally:
        WATCH["checking"] = False
    WATCH["last"] = time.strftime("%H:%M")


def _watch_youtube(engine: Engine, every: float = 30 * 60, tick: float = 60) -> None:
    """Look at your YouTube account now and then (not when watching is off or no browser set),
    and start the downloads you said yes to whenever nothing else is running."""
    time.sleep(45)
    last_scan = 0.0
    while True:
        try:
            _start_queued(engine)
        except Exception:  # noqa: BLE001 - try again next minute
            logging.getLogger(__name__).debug("queued downloads failed", exc_info=True)
        if time.time() - last_scan >= every:
            last_scan = time.time()
            if (
                engine.settings.watch_youtube
                and engine.settings.cookies_spec()
                and not WATCH.get("checking")
            ):
                _scan_youtube(engine)
        time.sleep(tick)


def _keep_phone_index(engine: Engine, every: float = 15.0) -> None:
    """Keep .trackdigger-library.json (for the Android player) in step with the library,
    and look up artist pictures now and then."""

    from ..phoneindex import Keeper

    token = engine.settings.mcp_token

    def link() -> str | None:
        if not (token and engine.settings.mcp_in_ui):
            return None
        name = tailscale_name()
        return f"https://{name}/mcp/{token}/report" if name else None

    # Tailscale may not be up yet when the app starts: ask again until it answers, otherwise
    # the phone's index would carry no report link and its reports would wait for ever.
    keeper = Keeper(engine, link())
    last_link = time.time()
    last_pictures = 0.0
    while True:
        if keeper.report_url is None and time.time() - last_link > 30:
            last_link = time.time()
            keeper.report_url = link()
        if time.time() - last_pictures > 6 * 3600:
            last_pictures = time.time()
            try:
                artistpics.fetch_missing(engine)
            except Exception:  # noqa: BLE001 - pictures are a nice-to-have
                logging.getLogger(__name__).debug("artist pictures failed", exc_info=True)
        keeper.check()
        time.sleep(every)


LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]", "testserver"}
PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "forwarded", "tailscale-funnel-request")


def _from_outside(request: Request) -> bool:
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].lower()
    if host.startswith("[") and "]" in host:  # [::1]:8765
        host = host[: host.index("]") + 1]
    return host not in LOCAL_HOSTS or any(h in request.headers for h in PROXY_HEADERS)


def tailscale_name() -> str | None:
    """This computer's Tailscale name (alex-mac.tailxxxx.ts.net), if Tailscale is installed."""
    import subprocess

    for cmd in ("tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        try:
            out = subprocess.run(
                [cmd, "status", "--json"], capture_output=True, text=True, timeout=5
            ).stdout
            name = (json.loads(out).get("Self") or {}).get("DNSName", "").rstrip(".")
            if name:
                return name
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
    return None


def mcp_public_url(settings: Settings, port: int = 8765) -> str:
    name = tailscale_name() or "<this-computer>.<your-tailnet>.ts.net"
    return f"https://{name}/mcp/{settings.mcp_token}"


def _mcp_app(engine: Engine, token: str = ""):
    """The MCP tools as an HTTP app sharing the web UI's engine, so Claude and the UI see
    the same jobs: at /mcp for this computer and at /mcp/<token> for a tunnel. None (with a
    printed reason) when the mcp package can't be loaded."""
    from starlette.routing import Route

    try:
        from ..mcp_server import build_server

        server = build_server(engine)
    except Exception as e:  # noqa: BLE001 - the UI must still start
        print(f"Claude tools are off: {type(e).__name__}: {e}")
        return None
    # Host checks are done by only_the_secret_mcp_link_from_outside, which also lets the
    # tunnel's own host name through to the secret path. Older mcp versions have no checks.
    try:
        from mcp.server.transport_security import TransportSecuritySettings

        off = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    except ImportError:
        off = None
    try:  # mcp 2.x
        app = server.streamable_http_app(transport_security=off)
    except TypeError:  # mcp 1.x keeps it in settings
        if off is not None and hasattr(server.settings, "transport_security"):
            server.settings.transport_security = off
        app = server.streamable_http_app()
    mcp_route = next(r for r in app.routes if getattr(r, "path", "") == "/mcp")
    if token:
        app.router.routes.append(Route(f"/mcp/{token}", endpoint=mcp_route.endpoint))
    return app
