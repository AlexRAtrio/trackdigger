import json

from trackdigger import phoneindex

URL = "https://yt.test/list=A"


def test_index_lists_written_songs_and_playlists_and_only_rewrites_on_change(engine, settings):
    settings.auto_approve = 0.0  # file everything straight away
    engine.add_playlist(URL)
    engine.run()
    written = engine.state.tracks(status="written")
    assert written

    keeper = phoneindex.Keeper(engine)
    assert keeper.check() is True
    path = engine.library / phoneindex.INDEX_NAME
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["format"] == 1
    ids = {s["id"] for s in data["songs"]}
    assert ids == {t.video_id for t in written}
    song = data["songs"][0]
    assert not song["path"].startswith("/") and (engine.library / song["path"]).exists()
    assert data["playlists"][0]["id"].startswith("yt:")
    assert set(data["playlists"][0]["songs"]) <= ids

    mtime = path.stat().st_mtime_ns
    assert keeper.check() is False  # nothing changed
    assert phoneindex.write(engine) is False  # same content, file untouched
    assert path.stat().st_mtime_ns == mtime

    t = written[0]
    t.genre = "Jazz"
    engine.state.save(t)
    assert keeper.check() is True
    data = json.loads(path.read_text(encoding="utf-8"))
    assert {s["id"]: s["genre"] for s in data["songs"]}[t.video_id] == "Jazz"

    # a trimmed song is as long as what is left of it
    t.duration, t.cuts = 208.0, [[0.0, 15.0], [200.0, 210.0]]
    engine.state.save(t)
    assert keeper.check() is True
    data = json.loads(path.read_text(encoding="utf-8"))
    assert {s["id"]: s["duration"] for s in data["songs"]}[t.video_id] == 185.0


def test_artist_pictures_only_for_matching_names_and_listed_in_the_index(engine, settings):
    from trackdigger import artistpics

    settings.auto_approve = 0.0
    engine.add_playlist(URL)
    engine.run()
    names = artistpics.artists(engine)
    assert names
    jpeg = b"\xff\xd8\xff" + b"0" * 100

    def fake_json(url, params=None):
        q = (params or {}).get("q", "")
        if q == names[0]:
            return {"data": [{"name": q.upper(), "picture_xl": "https://img.test/a.jpg"}]}
        return {"data": [{"name": "Someone Else", "picture_xl": "https://img.test/b.jpg"}]}

    engine.http.get_json = fake_json
    engine.http.get_bytes = lambda url: jpeg
    assert artistpics.fetch_missing(engine) == 1
    data = phoneindex.build(engine, report_url="https://x.test/mcp/t/report")
    assert list(data["artist_images"]) == [names[0]]
    assert (engine.library / data["artist_images"][names[0]]).read_bytes() == jpeg
    assert data["report_url"] == "https://x.test/mcp/t/report"
    # misses are remembered: no second lookup
    engine.http.get_json = lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked again"))
    assert artistpics.fetch_missing(engine) == 0


def test_combined_artist_names_are_looked_up_by_part():
    from trackdigger.artistpics import _candidates

    assert _candidates("Andrés Calamaro y Fito & Fitipaldis")[:3] == [
        "Andrés Calamaro y Fito & Fitipaldis",
        "Andrés Calamaro",
        "Fito",
    ]
    assert _candidates("Dire Straits") == ["Dire Straits"]


def test_launcher_app_is_made_executable(tmp_path):
    import os

    from trackdigger import cli

    assert cli.main(["launcher", "--folder", str(tmp_path)]) == 0
    app = tmp_path / "TrackDigger.app" / "Contents"
    exe = app / "MacOS" / "TrackDigger"
    assert os.access(exe, os.X_OK) and "exec trackdigger menubar" in exe.read_text()
    plist = (app / "Info.plist").read_text()
    assert "CFBundleExecutable" in plist and "<key>LSUIElement</key><false/>" in plist


def test_discovery_asks_first_and_only_downloads_after_yes(settings, engine):
    from trackdigger import discovery

    backend = engine.backend
    backend.playlists["https://yt.test/playlist?list=PLnewnewnewnew"] = [
        {"id": "aaaaaaaaaaa", "title": "A - One"},
        {"id": "bbbbbbbbbbb", "title": "B - Two"},
    ]
    backend.list_account_playlists = lambda cookies: [
        {
            "id": "PLnewnewnewnew",
            "title": "Found today",
            "url": "https://yt.test/playlist?list=PLnewnewnewnew",
            "count": 2,
        }
    ]
    discovery.scan(engine)
    q = discovery.pending(engine)
    assert [x["kind"] for x in q] == ["playlist"] and not engine.backend.downloads
    # "watch, only new songs": today's songs are known but not downloaded
    assert discovery.answer(engine, "playlist", "PLnewnewnewnew", "new") is None
    assert discovery.pending(engine) == [] and not engine.backend.downloads
    pl = engine.state.playlists()[0]
    # a song is added on YouTube
    backend.playlists[pl.url].append({"id": "ccccccccccc", "title": "C - Three"})
    discovery.scan(engine)
    (batch,) = discovery.pending(engine)
    assert batch["kind"] == "batch" and batch["titles"] == ["C - Three"]
    assert not engine.backend.downloads  # still nothing downloaded
    # "not now" hides it for a while; "download" returns the playlist to sync
    assert discovery.answer(engine, "batch", str(batch["id"]), "later") is None
    assert discovery.pending(engine) == []
    with engine.state.tx() as c:
        c.execute("UPDATE new_batches SET snooze_until = NULL")
    (batch,) = discovery.pending(engine)
    assert discovery.answer(engine, "batch", str(batch["id"]), "download") == pl.id
    # a yes given while another sync runs is kept, and the question is not asked again
    assert discovery.queued(engine) == [pl.id]
    backend.playlists[pl.url].append({"id": "ddddddddddd", "title": "D - Four"})
    discovery.scan(engine)
    assert discovery.pending(engine) == []
    from trackdigger.pipeline import Job
    from trackdigger.web.app import _start_queued

    busy = engine.job = Job(running=True)
    assert _start_queued(engine) is False and discovery.queued(engine) == [pl.id]
    busy.running = False
    assert _start_queued(engine) is True
    import time

    for _ in range(100):
        if not engine.job.running and not discovery.queued(engine):
            break
        time.sleep(0.05)
    assert discovery.queued(engine) == []
    assert {"ccccccccccc", "ddddddddddd"} <= set(engine.backend.downloads)


def test_stop_watching_ends_the_questions(settings, engine):
    from trackdigger import discovery

    pl = engine.state.add_playlist("https://yt.test/list=A", "A")
    discovery.scan(engine)
    (batch,) = discovery.pending(engine)
    discovery.answer(engine, "batch", str(batch["id"]), "stop")
    discovery.scan(engine)
    assert discovery.pending(engine) == [] and pl.id


def test_recent_page_says_where_songs_went(settings, engine):
    from fastapi.testclient import TestClient

    from trackdigger.web.app import create_app

    engine.add_playlist("https://yt.test/list=A")
    settings.auto_approve = 0.5
    engine.run()
    app = create_app(settings, engine=engine, with_mcp=False)
    with TestClient(app) as c:
        page = c.get("/discover/recent").text
    assert "Just added" in page and ".mp3" not in page and "✅" in page


def test_quit_button_is_local_only(settings, engine, monkeypatch):
    from fastapi.testclient import TestClient

    from trackdigger.web import app as webapp
    from trackdigger.web.app import create_app

    timers = []

    class NoTimer:
        def __init__(self, *a, **k):
            timers.append(a)

        def start(self):
            pass

    monkeypatch.setattr(webapp.threading, "Timer", NoTimer)
    settings.mcp_token = "s3cret"
    app = create_app(settings, engine=engine, with_mcp=True)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        outside = {"Host": "alex-mac.tail1234.ts.net", "X-Forwarded-For": "34.1.2.3"}
        assert c.post("/quit", headers=outside).status_code == 404
        assert "stopped" in c.post("/quit").text and len(timers) == 1


def test_an_album_with_one_song_here_is_no_album_on_the_phone(engine, settings):
    settings.auto_approve = 0.0
    engine.add_playlist(URL)
    engine.run()
    t = engine.state.tracks(status="written")[0]
    t.album, t.album_artist, t.release_type = "Quelqu'un m'a dit", t.artist, "album"
    engine.state.save(t)
    song = {s["id"]: s for s in phoneindex.build(engine)["songs"]}[t.video_id]
    assert song["album"] is None  # sits with the artist's loose songs, as in the folders


def test_skip_these_songs_and_a_failed_listing_keeps_the_yes(settings, engine):
    from trackdigger import discovery

    pl = engine.state.add_playlist("https://yt.test/list=A", "A")
    discovery.scan(engine)
    (batch,) = discovery.pending(engine)
    assert "Skip these songs" in [label for _, label in batch["choices"]]
    import json

    ids = json.loads(engine.state._one("SELECT video_ids FROM new_batches")["video_ids"])
    assert ids
    assert discovery.answer(engine, "batch", str(batch["id"]), "skip") is None
    assert {engine.state.get(v).status for v in ids} == {"skipped"}
    discovery.scan(engine)
    assert discovery.pending(engine) == []  # never asked about them again
    # a yes whose sync did not complete is kept
    discovery._queue(engine.state, pl.id)
    discovery.downloaded(engine, [pl.id])
    assert discovery.queued(engine) == [pl.id]
    engine.state.mark_run(pl.id)
    discovery.downloaded(engine, [pl.id])
    assert discovery.queued(engine) == []
