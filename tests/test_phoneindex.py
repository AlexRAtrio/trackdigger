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
    start = app / "Resources" / "start.command"
    assert start.read_text().startswith("#!/bin/zsh") and "exec trackdigger" in start.read_text()
    assert os.access(start, os.X_OK) and os.access(app / "MacOS" / "TrackDigger", os.X_OK)
    assert "CFBundleExecutable" in (app / "Info.plist").read_text()
    assert "osascript" in (app / "MacOS" / "TrackDigger").read_text()
